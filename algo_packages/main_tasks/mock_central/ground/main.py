from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        if (await sdk.receive()).msg_type != "run.activated":
            return
        metrics = {}
        for agent in sdk.peers:
            sample = await sdk.get_telemetry(target=agent)
            metrics[agent] = sample.sample_seq
            for action in ("arm", "takeoff"):
                ack = await sdk.send_discrete("control.basic", action, {}, target=agent)
                if ack.status != "ACCEPTED":
                    await sdk.report_result(f"{agent} 拒绝 {action}", business_success=False)
                    return
        await sdk.report_result("全部设备已受理起飞", metrics=metrics)
