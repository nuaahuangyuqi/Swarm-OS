import asyncio

from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK(auto_wait=False) as sdk:
        await sdk.signal_ready()
        denied = await sdk.send_discrete("control.basic", "arm", {})
        while True:
            sample = await sdk.get_telemetry()
            await sdk.publish_capability("vision.target", dict(
                x=sample.enu_pose["x_e_m"], seq=sample.sample_seq, denied=denied.error_code))
            await asyncio.sleep(0.1)
