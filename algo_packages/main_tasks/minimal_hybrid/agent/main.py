from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        msg = await sdk.comm.recv(topic="task", timeout=5)
        if not msg or msg.origin != "ground" or msg.data.get("action") != "sample":
            await sdk.report_result("未收到采样任务", business_success=False)
            return
        sample = await sdk.get_telemetry()
        data = {"seq": sample.sample_seq}
        reply = await sdk.comm.send("ground", data, topic="result", delivery="RELIABLE")
        await sdk.report_progress("sample", 1.0)
        await sdk.report_result("采样回传", business_success=reply.outcome == "ACCEPTED", metrics=data)
