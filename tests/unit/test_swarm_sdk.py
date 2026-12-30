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
                               payload={"origin": "agt-02", "topic": "default", "data": {"x": 1}})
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
                with pytest.raises(ValueError):
                    ctx.enu_to_wgs84(0, 10000000)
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


def test_wait_results_and_lru(monkeypatch):
    from swarm_common.models import ControlStatus

    async def scenario():
        a, b = "agt-01", "agt-02"
        local = LocalHost("ground", None, None, None)
        local.url = "unused"
        for key, value in local.issue("run", "ground").items():
            monkeypatch.setenv(key, value)
        sdk = SwarmSDK(False)
        control = sdk.control

        def update(key, status, sender=a):
            control.update(sender, ControlStatus(run_id="run", cmd_id=key, status=status, updated_at_ms=1))

        async def accept(kind, body, response, *, target):
            if body["action"] == "arm":
                update(body["cmd_id"], "SUCCEEDED")
            return dict(cmd_id=body["cmd_id"], outcome="ACCEPTED")

        sdk._send = accept
        first = (await sdk.uav(a).land()).cmd_id
        other = (await sdk.uav(b).land()).cmd_id
        waiting = [asyncio.create_task(control.wait_done(first)) for _ in range(2)]
        assert (await control.wait_done(first, timeout=0.001)).wait_reason == "WAIT_TIMEOUT"
        update(first, "FAILED", b)
        update(first, "RUNNING")
        assert all(not task.done() for task in waiting)
        unrelated = asyncio.create_task(control.wait_done(other))
        control.participant(a, "LOST")
        assert all(r.wait_reason == "DEVICE_LOST" and r.status == "UNKNOWN" for r in await asyncio.gather(*waiting))
        assert not unrelated.done()
        control.participant(b, "DETACHED")
        assert (await unrelated).wait_reason == "DEVICE_DETACHED"
        control.participant(a, "ACTIVE")
        waiting = [asyncio.create_task(control.wait_done(first)) for _ in range(2)]
        await asyncio.sleep(0)
        update(first, "FAILED")
        update(first, "RUNNING")
        update(first, "SUCCEEDED")
        control.participant(a, "DETACHED")
        results = await asyncio.gather(*waiting)
        assert results[0] == results[1] == await control.wait_done(first)
        assert results[0].status == "FAILED" and results[0].action_finished and not results[0].succeeded
        control.participant(a, "ACTIVE")
        ids = [(await sdk.uav(a).arm()).cmd_id for _ in range(255)]
        assert (await control.wait_done(first)).status == "FAILED"
        await sdk.uav(a).arm()
        assert len(control.finished) == 256 and first in control.finished
        update(ids[0], "RUNNING")
        update(ids[0], "FAILED")
        result = await control.wait_done(ids[0])
        assert result.wait_reason == "UNKNOWN_CMD_ID" and result.status == "UNKNOWN"
        assert (await control.wait_done(ids[-1])).succeeded

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_stop_and_connection_loss(monkeypatch):
    import signal
    import pytest

    async def scenario():
        local = LocalHost("agt-01", None, lambda *_: None, lambda *_: None)

        async def accept(msg):
            await local.control_result(msg, "ACCEPTED")

        local.on_control = accept
        async with local.listen():
            for mode in ("stop", "signal", "disconnect"):
                for key, value in local.issue(mode, "agent").items():
                    monkeypatch.setenv(key, value)
                async with SwarmSDK(False) as sdk:
                    assert await sdk.sleep(0)
                    key = (await sdk.uav().arm()).cmd_id
                    tasks = [asyncio.create_task(coro) for coro in (
                        sdk.sleep(10), sdk.wait_activated(), sdk.events.get(),
                        sdk.control.wait_done(key), sdk.control.wait_done(key))]
                    await asyncio.sleep(0.01)
                    if mode == "disconnect":
                        await local.clients[mode].close()
                        for task in tasks:
                            with pytest.raises(ConnectionError):
                                await task
                        with pytest.raises(ConnectionError):
                            await sdk.uav().hold()
                    else:
                        if mode == "signal":
                            signal.raise_signal(signal.SIGTERM)
                        else:
                            sdk.stop_event.set()
                        sleep, activated, event, *results = await asyncio.gather(*tasks)
                        assert not sleep and not activated and event is None
                        assert all(r.wait_reason == "SDK_STOPPING" and r.status == "UNKNOWN" for r in results)
                    assert sdk.is_stopping

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_capability_lost_isolates_closed_client(monkeypatch):
    from unittest.mock import AsyncMock, Mock
    from websockets.exceptions import ConnectionClosed
    from swarm_common.models import SystemEvent

    async def scenario():
        lost = Mock()
        local = LocalHost("agt-01", None, lost, lambda *_: None)
        async with local.listen():
            local.clients["closed"] = AsyncMock()
            local.clients["closed"].send.side_effect = ConnectionClosed(None, None)
            for key, value in local.issue("main", "agent").items():
                monkeypatch.setenv(key, value)
            async with SwarmSDK(False) as sdk:
                for key, value in local.issue("service", "agent", kind="service", provided_capabilities=["vision.target"]).items():
                    monkeypatch.setenv(key, value)
                async with SwarmSDK(False) as service:
                    await service.publish_capability("vision.target", {})
                event = await sdk.events.get()
                assert sdk.events.maxsize > 0 and isinstance(event, SystemEvent)
                assert event.code == "CAPABILITY_LOST" and event.detail == {"tags": ["vision.target"]}
                lost.assert_called_once_with("service", ["vision.target"])

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_uncertain_limit_preserves_accepted():
    from types import SimpleNamespace
    from swarm_sdk.control import Control

    async def scenario():
        async def send(kind, data, response, target):
            if data["action"] == "hold":
                raise TimeoutError
            return dict(cmd_id=data["cmd_id"], outcome="ACCEPTED")

        control = Control(SimpleNamespace(host="ground", _send=send))
        accepted = await control.call("control.basic", "land")
        unknown = [await control.call("control.basic", "hold") for _ in range(257)]
        assert accepted.cmd_id in control.active and len(control.active) == 257
        assert unknown[0].cmd_id not in control.active and unknown[-1].cmd_id in control.active

    asyncio.run(scenario())
