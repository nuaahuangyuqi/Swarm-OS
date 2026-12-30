from swarm_sdk import SwarmSDK


async def main():
    # 仅持有主任务生命周期，所有动作由地面站操作者明确触发。
    async with SwarmSDK() as sdk:
        await sdk.stop_event.wait()
