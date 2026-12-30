import asyncio
import math
import time
from contextlib import AsyncExitStack

import pytest

from swarm_agent.adapters.sim import SimAdapter
from swarm_comm.delivery import PeerSender, receipt
from swarm_comm.local import LocalHost
from swarm_common import Stream
from swarm_common.coords import LocalFrameOffset
from swarm_common.models import PeerAck
from swarm_sdk import SwarmSDK

A, B = "agt-01", "agt-02"


async def connect_sdk(stack, monkeypatch, local, run, **options):
    for key, value in local.issue(run, "agent", **options).items():
        monkeypatch.setenv(key, value)
    return await stack.enter_async_context(SwarmSDK(False))


def test_topics_queue_window_and_retry(monkeypatch):
    async def scenario():
        sent = asyncio.Queue()
        local = LocalHost(A, sent.put_nowait, lambda *_: None, lambda *_: None)
        monkeypatch.setattr("swarm_comm.delivery.ACK_TIMEOUT_S", 0.04)
        async with local.listen(), AsyncExitStack() as stack:
            sdk = await connect_sdk(stack, monkeypatch, local, "r", peers=[A, B, "ground"])
            sender = PeerSender(B, "r", [A])

            def packet(topic="x", delivery="RELIABLE"):
                msg = sender.packet(A, delivery, {}, topic)
                return msg.model_copy(update={"sender": "ground", "payload": dict(msg.payload, origin=B)})

            async def deliver(msg, expected):
                await local.deliver(msg)
                ack = await sent.get()
                body = PeerAck.model_validate(ack.payload)
                assert ack.reply_to == body.msg_id == msg.msg_id and body.peer_seq == msg.payload["peer_seq"]
                assert body.status == expected
                return body.reason

            first = packet()
            for _ in range(2):
                await deliver(first, "ACCEPTED")
            assert sdk.comm.inbox.queue.qsize() == 1
            for _ in range(99):
                await local.deliver(packet("y", "BEST_EFFORT"))
            second = packet("z")
            assert await deliver(second, "REJECTED") == "full"
            assert sdk.comm.inbox.high["r", B, A] == 1
            assert await sdk.comm.recv(topic="z", timeout=0.01) is None
            assert (await sdk.comm.recv(topic="y")).topic == "y"
            await deliver(second, "ACCEPTED")
            assert (await sdk.comm.recv(topic="z")).msg_id == second.msg_id
            assert (await sdk.comm.recv()).msg_id == first.msg_id
            assert sdk.comm.inbox.queue.qsize() == 98
            # 先到 4 后补 3，超出 W 的序号不得推进水位。
            third, fourth = packet(), packet()
            await deliver(fourth, "ACCEPTED")
            await deliver(third, "ACCEPTED")
            jump = packet()
            jump.payload["peer_seq"] = 4 + 257
            assert await deliver(jump, "REJECTED") == "window_exceeded"
            assert sdk.comm.inbox.high["r", B, A] == 4
            assert (await sdk.comm.recv(topic="x")).msg_id == fourth.msg_id
            assert (await sdk.comm.recv(topic="x")).msg_id == third.msg_id
            await sdk.comm.broadcast({}, topic="all")
            broadcast = await sent.get()
            assert broadcast.target == "broadcast" and broadcast.payload["topic"] == "all"
            task = asyncio.create_task(sdk.comm.broadcast({}, topic="notice", delivery="RELIABLE"))
            for _ in range(2):
                msg = await sent.get()
                assert msg.payload["topic"] == "notice"
                msg.payload["origin"] = A
                ack = receipt(msg, "queued" if msg.target == B else "full")
                await local.deliver(ack.model_copy(update={"sender": "ground"}))
            results = await task
            assert set(results) == {B, "ground"} and results[B].outcome == "ACCEPTED"
            assert results["ground"].outcome == "REJECTED" and results["ground"].message == "full"
            # 丢弃 B 的回执，另一目标的成功不能随 B 一起超时。
            task = asyncio.create_task(sdk.comm.broadcast({}, delivery="RELIABLE"))
            dropped = []
            for _ in range(3):
                msg = await sent.get()
                if msg.target == B:
                    dropped.append(msg)
                else:
                    msg.payload["origin"] = A
                    ack = receipt(msg, "queued")
                    await local.deliver(ack.model_copy(update={"sender": "ground"}))
            results = await task
            assert results[B].outcome == "TIMEOUT_UNKNOWN" and results["ground"].outcome == "ACCEPTED"
            assert not sdk.comm.sender.pending and sent.empty()
            assert len(dropped) == 2 and dropped[0] == dropped[1]
            sdk.stop_event.set()
            assert (await sdk.comm.send(B, {}, delivery="RELIABLE")).outcome == "NOT_SENT"
            stopped = await sdk.comm.broadcast({}, delivery="RELIABLE")
            assert {k: r.outcome for k, r in stopped.items()} == {B: "NOT_SENT", "ground": "NOT_SENT"}

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("disconnect", [True, False])
def test_domain_wait_exit(monkeypatch, disconnect):
    async def scenario():
        local = LocalHost(A, None, lambda *_: None, lambda *_: None)
        async with local.listen(), AsyncExitStack() as stack:
            sdk = await connect_sdk(stack, monkeypatch, local, "r")
            tasks = [asyncio.create_task(coro) for coro in (sdk.comm.recv(), sdk.capability.wait("vision.test"))]
            await asyncio.sleep(0.01)
            if disconnect:
                await local.clients["r"].close()
                for task in tasks:
                    with pytest.raises(ConnectionError):
                        await task
            else:
                sdk.stop_event.set()
                assert await asyncio.gather(*tasks) == [None, None]

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_capability_permissions_replay_and_loss(monkeypatch):
    async def scenario():
        local = LocalHost(A, None, lambda *_: None, lambda *_: None)
        x, y = "vision.target", "vision.pose"
        async with local.listen(), AsyncExitStack() as stack:
            sdk = await connect_sdk(stack, monkeypatch, local, "main")
            cap = sdk.capability
            for tag in (x, y):
                await cap.subscribe(tag)
            assert await cap.wait(x, timeout=0.01) is None and cap.latest(x) is None
            for i, (tag, target) in enumerate([(y, A), ("control.basic", A), (x, B)]):
                async with AsyncExitStack() as service:
                    bad = await connect_sdk(service, monkeypatch, local, f"bad{i}", kind="service",
                                            provided_capabilities=[x, "control.basic"])
                    assert (await bad.uav().arm()).error_code == 6002
                    await bad._send("capability.publish", dict(tag=tag, value={}), target=target)
                    await bad.ws.wait_closed()
                    assert bad.ws.close_code == 1008 and not local.latest
            other = await connect_sdk(stack, monkeypatch, local, "other", kind="service", provided_capabilities=[y])
            await other.capability.publish(y, {"value": 1})
            assert (await cap.wait(y)).value == {"value": 1}
            async with AsyncExitStack() as service:
                source = await connect_sdk(service, monkeypatch, local, "service", kind="service",
                                           provided_capabilities=[x])
                old = int(time.time() * 1000) - 10000
                await source._send("capability.publish", dict(tag=x, value={"detections": []}, updated_at_ms=old))
                frame = await cap.wait(x)
                assert frame.value == {"detections": []} and frame.updated_at_ms == old
                assert cap.latest(x, max_age_s=1) is None
                await cap.subscribe(x)
                assert await cap.wait(x, 0.02) is None and cap.latest(x).updated_at_ms == old
                for i in range(12):
                    await source.capability.publish(x, {"i": i})
                    await asyncio.sleep(0.1)
                assert cap.latest(x, max_age_s=1).value == {"i": 11}
                assert sdk.comm.inbox.queue.empty() and len(cap.cache) == 2
            assert (await sdk.events.get()).code == "CAPABILITY_LOST"
            assert cap.latest(x) is None and cap.latest(y).value == {"value": 1}
            replacement = await connect_sdk(stack, monkeypatch, local, "new", kind="service",
                                            provided_capabilities=[x])
            await replacement.capability.publish(x, {"i": 12})
            assert (await cap.wait(x)).value == {"i": 12}

    asyncio.run(asyncio.wait_for(scenario(), 4))


def test_two_origins_and_velocity_frames():
    def send(adapter, mode, payload, frame="ENU", z_mode="REL_HOME"):
        return adapter.send_stream(Stream(mode=mode, frame=frame, payload=payload, z_mode=z_mode,
                                          seq=1, timestamp_ms=0, run_id="r", context_epoch=1))

    for offset in (LocalFrameOffset(), LocalFrameOffset(dx_m=2, dy_m=-1, dz_m=3, dyaw_rad=math.pi/2)):
        adapter = SimAdapter(offset)
        adapter.device_connected = adapter.armed = True
        point = dict(x_e_m=7, y_n_m=4, z_rel_m=2, z_up_m=8)
        assert send(adapter, "position", point)
        assert (adapter.x, adapter.y, adapter.z) == (7-offset.dx_m, 4-offset.dy_m, 2)
        assert adapter.sample("s", 1).z_up_m == 2 + offset.dz_m
        assert send(adapter, "position", point, z_mode="SWARM_ENU")
        assert adapter.z == 8 - offset.dz_m
        with pytest.raises(ValueError, match="位置流只支持 ENU"):
            send(adapter, "position", point, frame="BODY_FLU")
        adapter.common_height = False
        assert adapter.sample("s", 2).z_up_m is None
        assert not send(adapter, "position", point, z_mode="SWARM_ENU")
        assert send(adapter, "position", point)
        velocity = dict(vx_mps=1, vy_mps=0, vz_mps=0)
        assert not send(adapter, "l0_raw", velocity)
        assert send(adapter, "velocity", velocity) and adapter.velocity == (1, 0, 0)
        assert send(adapter, "velocity", velocity, frame="BODY_FLU")
        assert adapter.velocity == pytest.approx((math.cos(offset.dyaw_rad), math.sin(offset.dyaw_rad), 0))


def test_late_status_and_malformed_events(monkeypatch):
    from swarm_common.models import ControlStatus

    async def scenario():
        async def control(msg):
            await local.control_result(msg, "TIMEOUT_UNKNOWN")

        local = LocalHost(A, None, lambda *_: None, lambda *_: None, on_control=control)
        async with local.listen(), AsyncExitStack() as stack:
            sdk = await connect_sdk(stack, monkeypatch, local, "r")
            await local.event("r", "CAPABILITY_LOST", None)
            await local.event("r", "PARTICIPANT_STATE_CHANGED", {"status": "LOST"})
            result = await sdk.control.call("control.basic", "hold")
            assert result.outcome == "TIMEOUT_UNKNOWN" and sdk.events.empty()
            status = ControlStatus(cmd_id=result.cmd_id, run_id="r", status="SUCCEEDED", updated_at_ms=1)
            await local.send("r", "control.status", status.model_dump())
            assert (await sdk.control.wait_done(result.cmd_id)).succeeded
            sdk.stop_event.set()
            assert (await sdk.comm.send(B, {}, delivery="RELIABLE")).outcome == "NOT_SENT"
            assert not sdk.comm.sender.seq

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_reader_failure_preserves_body_exception(monkeypatch):
    async def scenario():
        local = LocalHost(A, None, lambda *_: None, lambda *_: None)
        async with local.listen():
            with pytest.raises(RuntimeError, match="business"):
                async with AsyncExitStack() as stack:
                    sdk = await connect_sdk(stack, monkeypatch, local, "r")
                    await local.clients["r"].send("bad frame")
                    await sdk.stop_event.wait()
                    raise RuntimeError("business")

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_capability_clock_rollback(monkeypatch):
    from swarm_comm.local import CapabilityData
    from swarm_sdk.capability import Capability

    cap = Capability(None)
    tag = "vision.test"
    data = CapabilityData(tag=tag, value={}, updated_at_ms=100000)
    monkeypatch.setattr(time, "time", lambda: 110)
    cap.update(data)
    monkeypatch.setattr(time, "time", lambda: 90)
    cap.update(data)
    assert cap.latest(tag, 1) is None
    cap.update(data.model_copy(update={"updated_at_ms": 101000}))
    assert cap.latest(tag) and cap.latest(tag, 1) is None
    cap.update(data.model_copy(update={"updated_at_ms": 89900}))
    assert cap.latest(tag, 1)
