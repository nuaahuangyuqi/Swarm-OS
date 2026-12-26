import asyncio
import json

from swarm_common import Envelope
from swarm_comm.local import LocalHost
from swarm_sdk import SwarmSDK


def test_peer_sequences_and_inputs(monkeypatch):
    async def scenario():
        messages = asyncio.Queue()
        local = LocalHost("agt-01", messages.put_nowait, lambda *_: None, lambda *_: None)
        async with local.listen():
            env = local.issue("r1", "agent", peers=["ground", "agt-02"])
            env["SWARM_RUN_INPUTS"] = json.dumps({"params": {"height": 5}})
            for key, value in env.items():
                monkeypatch.setenv(key, value)
            async with SwarmSDK() as sdk:
                assert sdk.peers == ["ground", "agt-02"] and sdk.inputs["params"]["height"] == 5
                for target, seq in [("ground", 1), ("agt-02", 1), ("ground", 2)]:
                    mid = await sdk.send_peer(target, {"case": seq}, delivery="RELIABLE")
                    msg = await messages.get()
                    assert msg.target == target and msg.payload["peer_seq"] == seq and msg.msg_id == mid
                await sdk.send_peer("ground", {})
                assert "peer_seq" not in (await messages.get()).payload
                msg = Envelope(sender="ground", target="agt-01", run_id="r1", msg_type="peer.msg",
                               payload={"origin": "agt-02", "data": {"x": 1}})
                await local.deliver(msg)
                assert await sdk.receive() == msg

    asyncio.run(asyncio.wait_for(scenario(), 3))
