import asyncio

from swarm_sdk import SwarmSDK

TAG = "vision.target_detect"


async def completed(sdk, reply, timeout):
    if reply.outcome != "ACCEPTED":
        return False
    result = await sdk.control.wait_done(reply.cmd_id, timeout=timeout)
    return result.status == "SUCCEEDED"


async def patrol(sdk, task):
    reply = await sdk.control.call("control.l2_waypoint", "follow_waypoints", task)
    if reply.outcome != "ACCEPTED":
        return False, 0
    count, last = 0, None
    async with asyncio.TaskGroup() as group:
        waiter = group.create_task(sdk.control.wait_done(reply.cmd_id, timeout=180))
        while not waiter.done() and not sdk.is_stopping:
            obs = sdk.capability.latest(TAG, max_age_s=0.5)
            if obs and obs.updated_at_ms != last:
                count += len(obs.value["detections"])
                last = obs.updated_at_ms
            await sdk.report_progress("patrolling", message=f"检测次数 {count}")
            await sdk.sleep(0.1)
    return waiter.result().status == "SUCCEEDED", count


async def execute(sdk, task):
    if task.get("frame") != "LOCAL_ENU" or task.get("z_mode") != "REL_HOME" or not task.get("waypoints"):
        return False, 0, False
    await sdk.capability.subscribe(TAG)
    uav = sdk.uav()
    if not await completed(sdk, await uav.arm(), 10):
        return False, 0, False
    takeoff = await uav.takeoff(task["alt_rel_m"])
    if not await completed(sdk, takeoff, 30):
        # 明确拒执且遥测确认仍在地面，解除本次解锁。未知交付不盲目补发。
        if takeoff.outcome == "REJECTED" and not sdk.is_stopping:
            sample = await sdk.get_telemetry()
            if sample and not sample.in_air:
                await completed(sdk, await uav.disarm(), 5)
        return False, 0, False
    ok, count = await patrol(sdk, task)
    # 航点失败也要尝试降落。停止后不再发起新动作。
    landed = not sdk.is_stopping and await completed(sdk, await uav.land(), 30)
    return ok and landed, count, landed


async def main():
    async with SwarmSDK() as sdk:
        msg = await sdk.comm.recv(topic="patrol_task", timeout=10)
        ok, count, landed = False, 0, False
        if msg and msg.origin == "ground":
            ok, count, landed = await execute(sdk, msg.data)
        if sdk.is_stopping:
            return
        data = dict(success=ok, detection_count=count, land_ok=landed)
        reply = await sdk.comm.send("ground", data, topic="agent_done", delivery="RELIABLE")
        await sdk.report_result("单机巡检完成" if ok else "单机巡检失败",
                                business_success=ok and reply.outcome == "ACCEPTED",
                                metrics=dict(detection_count=count, land_ok=landed))
