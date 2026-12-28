from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        await sdk.subscribe_capability("vision.target")
        target = (await sdk.receive()).payload["value"]
        ack = await sdk.send_discrete("control.basic", "arm", {})
        await sdk.report_result("巡检准备", business_success=ack.status == "ACCEPTED",
                                metrics=dict(service_error=target["denied"],
                                             sample_seq=target["seq"]))
        while True:
            await sdk.receive()
