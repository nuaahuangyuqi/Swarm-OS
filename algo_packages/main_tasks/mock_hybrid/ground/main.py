import asyncio

from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        if (await sdk.receive()).msg_type != "run.activated":
            return
        for agent in sdk.peers:
            await sdk.send_peer(agent, {"action": "sample"})
        replies = {}
        async with asyncio.timeout(5):
            while len(replies) < len(sdk.peers):
                msg = await sdk.receive()
                if msg.msg_type == "peer.msg":
                    replies[msg.payload["origin"]] = msg.payload["data"]["seq"]
        await sdk.report_result("协同采样完成", metrics=replies)
