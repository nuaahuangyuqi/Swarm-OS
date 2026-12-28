from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        await sdk.capability.subscribe("vision.target")
        observation = sdk.capability.latest("vision.target") or await sdk.capability.wait("vision.target")
        if observation is None:
            return
        target = observation.value
        ack = await sdk.send_discrete("control.basic", "arm", {})
        await sdk.report_result("巡检准备", business_success=ack.status == "ACCEPTED",
                                metrics=dict(service_error=target["denied"],
                                             sample_seq=target["seq"]))
        while True:
            await sdk.receive()
