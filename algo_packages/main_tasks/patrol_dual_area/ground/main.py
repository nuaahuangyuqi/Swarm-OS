import math

from swarm_sdk import SwarmSDK

from .planner import overlays, plan, summarize


def local_point(x, y):
    return dict(x_e_m=x, y_n_m=y)


def prepare(ctx):
    inputs = ctx.inputs
    spatial = inputs.spatial
    alt = inputs.params["alt_rel_m"]
    if len(ctx.participants) != 2 or type(alt) not in (int, float) or not math.isfinite(alt) or alt <= 0:
        raise ValueError("巡检需要两台设备和有效的相对高度")
    if spatial.frame == "WGS84":
        points = [ctx.wgs84_to_enu(**p) for p in spatial.points]

        def convert(x, y):
            lat, lon = ctx.enu_to_wgs84(x, y)
            return dict(lat_deg=lat, lon_deg=lon)
    else:
        points = [(p["x_e_m"], p["y_n_m"]) for p in spatial.points]
        convert = local_point

    tasks, layers = {}, []
    plans = plan(points, inputs.params["lane_spacing_m"])
    for agent, (region, path) in zip(ctx.participants, plans):
        # 指令统一使用米制 ENU，图层回到输入坐标系。
        tasks[agent] = dict(frame="LOCAL_ENU", z_mode="REL_HOME", alt_rel_m=alt,
                            waypoints=[local_point(x, y) for x, y in path])
        layers.extend(overlays(agent, region, path, spatial.frame, convert))
    return tasks, layers


async def main():
    async with SwarmSDK() as sdk:
        try:
            tasks, layers = prepare(sdk.ctx)
        except ValueError as exc:
            await sdk.report_result(str(exc), business_success=False)
            return
        reports = {}
        for agent, task in tasks.items():
            reply = await sdk.comm.send(agent, task, topic="patrol_task", delivery="RELIABLE")
            if reply.outcome != "ACCEPTED":
                reports[agent] = {"success": False}
        while len(reports) < len(tasks) and not sdk.is_stopping:
            msg = await sdk.comm.recv(topic="agent_done", timeout=255)
            if msg is None:
                break
            if msg.origin in tasks and msg.origin not in reports:
                reports[msg.origin] = msg.data
                await sdk.report_progress("patrolling", len(reports) / len(tasks))
        ok, metrics = summarize(tasks, reports)
        await sdk.report_result("双机巡检完成" if ok else "双机巡检失败", business_success=ok,
                                metrics=metrics, overlays=layers)
