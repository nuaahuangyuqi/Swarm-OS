from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        samples = {}
        for agent in sdk.ctx.participants:
            reply = await sdk.comm.send(agent, {"action": "sample"}, topic="task", delivery="RELIABLE")
            if reply.outcome != "ACCEPTED":
                await sdk.report_result(f"{agent} 分发失败", business_success=False)
                return
        while len(samples) < len(sdk.ctx.participants) and not sdk.is_stopping:
            msg = await sdk.comm.recv(topic="result", timeout=5)
            if msg is None:
                break
            if msg.origin in sdk.ctx.participants:
                samples[msg.origin] = msg.data["seq"]
                await sdk.report_progress("collect", len(samples) / len(sdk.ctx.participants))
        ok = len(samples) == len(sdk.ctx.participants)
        await sdk.report_result("混合式采样汇总", business_success=ok, metrics=samples)
