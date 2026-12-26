import asyncio

from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        await sdk.subscribe_capability("vision.target")
        target = (await sdk.receive()).payload["value"]
        blocked = False
        while True:
            ack = await sdk.send_discrete("control.basic", "arm", {})
            if ack.error_code not in (5002, 6001):
                break
            blocked = True
            await asyncio.sleep(0.05)
        await sdk.report_result("巡检准备", business_success=ack.status == "ACCEPTED",
                                metrics=dict(gated=blocked, service_error=target["denied"],
                                             sample_seq=target["seq"]))
        while True:
            await sdk.receive()
