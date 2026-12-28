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
            env["SWARM_RUN_INPUTS"] = json.dumps(dict(json.loads(env["SWARM_RUN_INPUTS"]), params={"height": 5}))
            for key, value in env.items():
                monkeypatch.setenv(key, value)
            async with SwarmSDK(auto_wait=False) as sdk:
                await sdk.signal_ready()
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


def test_context_and_lifecycle(monkeypatch):
    import os
    import pytest

    async def scenario():
        name = "agt-01"
        local = LocalHost(name, None, lambda *_: None, lambda *_: None)
        async with local.listen():
            for kind, auto in [("main_task", True), ("main_task", False), ("service", True)]:
                env = local.issue("run", "agent", kind=kind, participants=[name], peers=["ground"],
                                  inputs=dict(spatial=dict(frame="LOCAL_ENU", type="none", points=[]),
                                              params=dict(height=4)),
                                  enu_origin=dict(lat_deg=30, lon_deg=120),
                                  capabilities={name: ["control.basic"]},
                                  device_profiles={name: dict(agent_id=name, source_type="sim",
                                                              device_type="uav", adapter_type="sim")})
                for key, value in env.items():
                    monkeypatch.setenv(key, value)
                sdk = SwarmSDK(auto_wait=auto)
                assert "SWARM_LOCAL_TOKEN" not in os.environ
                ctx = sdk.ctx
                assert (ctx.run_id, ctx.host, ctx.role, ctx.kind) == ("run", name, "agent", kind)
                assert ctx.participants == (name,) and ctx.peers == ("ground",)
                assert ctx.has_capability("control.basic") and not ctx.has_capability("vision.target", name)
                assert ctx.capabilities_of(name) == frozenset({"control.basic"})
                assert ctx.device_info().agent_id == name and ctx.device_info(name).device_type == "uav"
                assert ctx.enu_origin.lon_deg == 120
                xy = ctx.wgs84_to_enu(30.001, 120.001)
                assert xy == pytest.approx((96.49, 110.85), abs=0.05)
                assert ctx.enu_to_wgs84(*xy) == pytest.approx((30.001, 120.001))
                with pytest.raises(AttributeError):
                    ctx.host = "other"
                ctx.inputs.params.clear()
                assert ctx.inputs.params["height"] == 4

                async def use():
                    async with sdk:
                        if not auto:
                            assert "run" in local.clients and "run" not in local.ready
                            await sdk.signal_ready("initialized")
                            await sdk.wait_activated()
                        if kind == "service":
                            await sdk.wait_activated()

                task = asyncio.create_task(use())
                if kind == "main_task":
                    while "run" not in local.ready:
                        await asyncio.sleep(0.001)
                    assert not task.done()
                    await local.send("run", "run.activated", dict(run_id="run", context_epoch=2))
                await task
                while local.clients:
                    await asyncio.sleep(0.001)
                assert not local.ready and not local.tokens

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_wait_disconnect(monkeypatch):
    import pytest

    async def scenario():
        local = LocalHost("ground", None, lambda *_: None, lambda *_: None)
        async with local.listen():
            for key, value in local.issue("run", "ground").items():
                monkeypatch.setenv(key, value)
            async with SwarmSDK(auto_wait=False) as sdk:
                with pytest.raises(ValueError):
                    sdk.ctx.enu_to_wgs84(0, 0)
                await sdk.signal_ready()
                waiting = asyncio.create_task(sdk.wait_activated())
                await local.clients["run"].close()
                with pytest.raises(ConnectionError):
                    await waiting
                assert sdk.is_stopping

    asyncio.run(asyncio.wait_for(scenario(), 2))
