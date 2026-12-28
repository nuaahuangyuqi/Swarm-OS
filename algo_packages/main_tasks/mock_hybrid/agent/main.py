from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        msg = await sdk.receive()
        if msg.msg_type == "peer.msg" and msg.payload["origin"] == "ground":
            sample = await sdk.get_telemetry()
            await sdk.send_peer("ground", {"seq": sample.sample_seq})
            await sdk.report_result("采样完成", business_success=True, metrics={"seq": sample.sample_seq})
