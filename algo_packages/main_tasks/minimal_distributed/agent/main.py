from swarm_sdk import SwarmSDK


async def main():
    async with SwarmSDK() as sdk:
        peers = set(sdk.ctx.peers)
        sample = await sdk.get_telemetry()
        sent = True
        for peer in sdk.ctx.peers:
            reply = await sdk.comm.send(peer, {"seq": sample.sample_seq}, topic="sample", delivery="RELIABLE")
            if reply.outcome != "ACCEPTED":
                sent = False
        await sdk.report_progress("sent", 0.5)
        received = {}
        while peers and not sdk.is_stopping:
            msg = await sdk.comm.recv(topic="sample", timeout=5)
            if msg is None:
                break
            if msg.origin in peers:
                received[msg.origin] = msg.data["seq"]
                peers.remove(msg.origin)
        await sdk.report_progress("received", 1.0)
        await sdk.report_result("交换采样序号", business_success=sent and not peers, metrics=received)
