from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        samples = await sdk.get_telemetry_all()
        held = {}
        for agent in sdk.ctx.participants:
            view = samples[agent]
            held[agent] = False
            if view.online and view.fresh and view.sample:
                command = await sdk.uav(agent).hold()
                if command.outcome == "ACCEPTED":
                    result = await sdk.control.wait_done(command.cmd_id, timeout=3)
                    held[agent] = result.status == "SUCCEEDED"
            await sdk.report_progress("hold", len(held) / len(sdk.ctx.participants))
        await sdk.report_result("集中式悬停确认", business_success=all(held.values()), metrics=held)
