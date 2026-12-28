import asyncio
import json
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import WebSocketDisconnect
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from swarm_common import Ack, Envelope, Hello, Welcome
from swarm_common.models import ActivateAck
from swarm_comm.client import AgentClient, EmergencyTimeout
from swarm_comm.local import LocalHost
from swarm_comm.realtime import RealtimeStateStore
from swarm_comm.recovery import GroundRecovery
from swarm_comm.route import Router
from swarm_comm.schedule import Schedule
from swarm_comm.traffic import EmergencyGate

AGENT = "agt-01"
CFG = dict(run_id="r1", kind="main_task", component_role="agent", grant_control=True,
           package_id="pkg.demo.test", manifest_hash="hash", version="1")


def client(handler, schedule=None):
    hello = Hello(agent_id=AGENT, device_id="a", device_token="token", source_type="sim",
                  adapter_type="sim", agent_boot_id="boot", last_ground_boot_id=None,
                  active_run_id="r1", context_epoch=1, control_state="ACTIVE", active_motion_source=None,
                  hardware_capabilities=[], effective_capabilities=[], installed_packages=[],
                  running_instances=[], device_connected=True)
    return AgentClient("ws://localhost", hello, execute=None, telemetry=None, on_emergency=handler, schedule=schedule)


def message(kind, **payload):
    return Envelope(sender="ground", target=AGENT, run_id="r1", msg_type=kind, payload=payload)


def emergency(epoch=1):
    return message("control.emergency", scope="DEVICE", context_epoch=epoch, cmd_id="cmd",
                   action="hold", link_session_id="link", expected_boot_id="boot", emergency_seq=1)


def test_stop_does_not_block_reader():
    async def scenario():
        started, stopped, received = asyncio.Event(), asyncio.Event(), asyncio.Event()
        schedule = Schedule()
        await schedule.start(CFG, AsyncMock())
        schedule.activate("r1")
        agent = client(lambda payload: received.set(), schedule)
        agent.streams = lambda link: asyncio.Event().wait()

        async def stop(ch, msg):
            started.set()
            await asyncio.sleep(0.25)
            schedule.remove(msg.run_id)
            stopped.set()

        agent.handle_other = stop
        sockets = asyncio.Queue()

        async def ground(ws):
            await sockets.put(ws)
            await ws.wait_closed()

        async with serve(ground, "127.0.0.1", 0) as server:
            agent.url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            task = asyncio.create_task(agent.run())
            try:
                ws = await sockets.get()
                hello = Envelope.model_validate_json(await ws.recv())
                welcome = Welcome(accepted=True, ground_boot_id="g", link_session_id="link",
                                  reconcile_action="KEEP_AND_SYNC", expected_run_id="r1", server_time_ms=0)
                reply = message("ground.hello_ack", **welcome.model_dump())
                reply.reply_to = hello.msg_id
                await ws.send(reply.model_dump_json())
                await ws.send(message("run.stop", run_id="r1").model_dump_json())
                await started.wait()
                assert agent.context == (None, 2)
                agent.sync()
                while True:
                    frame = Envelope.model_validate_json(await ws.recv())
                    if frame.msg_type == "agent.state_sync" and frame.payload["active_run_id"] is None:
                        assert frame.payload["context_epoch"] == 2
                        assert frame.payload["control_state"] == "IDLE"
                        break
                start = monotonic()
                await ws.send(emergency(epoch=2).model_dump_json())
                await received.wait()
                assert monotonic() - start < 0.05
                await ws.send(message("sys.ping", ping_id="test", sender_mono_ms=1).model_dump_json())
                while Envelope.model_validate_json(await ws.recv()).msg_type != "sys.pong":
                    pass
                assert not stopped.is_set()
                await stopped.wait()
                assert agent.context == (None, 2)
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("result", [True, None, False, EmergencyTimeout(),
                                    Ack(cmd_id="cmd", status="REJECTED", error_code=2003)])
def test_emergency_ack(result):
    agent = client(AsyncMock(side_effect=result) if isinstance(result, Exception) else AsyncMock(return_value=result))
    agent.control = Mock(closed=False)
    asyncio.run(agent.emergency(agent.control, EmergencyGate("link", "boot"), emergency(), monotonic()))
    if isinstance(result, EmergencyTimeout):
        agent.control.send.assert_not_called()
    else:
        kind, payload = agent.control.send.call_args.args
        assert kind == "control.emergency_ack"
        if isinstance(result, Ack):
            assert payload == result.wire()
        else:
            assert payload["status"] == ("REJECTED" if result is False else "ACCEPTED")
    agent.holding_epoch = 1
    assert not agent.clear_holding("r0", 1) and not agent.clear_holding("r1", 2)
    assert agent.clear_holding("r1", 1) and agent.holding_epoch is None


@pytest.mark.parametrize("cause", ["stop", "emergency", "context"])
def test_abort_launch(cause):
    schedule = Schedule()
    cleanup = AsyncMock()

    async def launch(run, role):
        if cause == "stop":
            schedule.mark_ended(run)
        elif cause == "emergency":
            agent = client(AsyncMock(return_value=True), schedule)
            agent.control = Mock(closed=False)
            await agent.emergency(agent.control, EmergencyGate("link", "boot"), emergency(), monotonic())

    ack = asyncio.run(schedule.start(CFG, launch, cancel_check=lambda: cause == "context", on_abort=cleanup))
    assert ack["error_code"] == 5002 and not schedule.active and not schedule.configs
    cleanup.assert_awaited_once_with("r1")


def test_activation_revoke_replay():
    schedule = Schedule()
    launch = AsyncMock()
    assert asyncio.run(schedule.start(CFG, launch))["status"] == "READY"
    assert not schedule.activated and schedule.snapshot(1).running_instances[0]["status"] == "STARTING"
    service = dict(CFG, kind="service", run_id="s1", grant_control=False, capability="vision.map")
    assert asyncio.run(schedule.start(service, launch))["status"] == "READY"
    assert not schedule.revoke("s1") and not schedule.revoke("r0")
    assert schedule.remove("s1") and schedule.active == "r1"
    for _ in range(2):
        assert ActivateAck(**schedule.activate("r1")).status == "ACTIVATED"
    assert schedule.activated and schedule.snapshot(1).running_instances[0]["status"] == "STARTING"
    assert schedule.release("r1") and not schedule.release("r1")
    assert schedule.snapshot(1).running_instances[0]["status"] == "RUNNING"
    assert schedule.revoke("r1") and schedule.activate("r1")["error_code"] == 5002
    schedule.remove("r1")
    for i in range(127):
        schedule.mark_ended(str(i))
    assert len(schedule.ended_runs) == 128
    assert asyncio.run(schedule.start(CFG, launch))["error_code"] == 5002
    schedule.mark_ended("next")
    assert "r1" not in schedule.ended_runs
    assert asyncio.run(schedule.start(CFG, launch))["status"] == "READY"
    # 重启后本地去重表为空，旧连接隔离由地空会话完成。
    assert asyncio.run(Schedule().start(CFG, launch))["status"] == "READY"


@pytest.mark.parametrize("auto_increment", [True, False])
def test_revoke_updates_recovery_once(auto_increment):
    class Recovery:
        epoch = 7
        _active = "r1"

        @property
        def active(self):
            return self._active

        @active.setter
        def active(self, value):
            self._active = value
            if auto_increment:
                self.epoch += 1

    schedule = Schedule()
    asyncio.run(schedule.start(CFG, AsyncMock()))
    agent = client(None, schedule)
    agent.recovery = Recovery()
    assert not schedule.revoke("s1") and not schedule.revoke("r0")
    assert agent.context == ("r1", 7)
    assert schedule.revoke("r1")
    assert agent.context == (None, 8)
    assert schedule.snapshot(agent.recovery.epoch).context_epoch == 8
    assert not schedule.revoke("r1")
    schedule.remove("r1")
    assert agent.context == (None, 8)


def test_control_gate_checks_epoch():
    schedule = Schedule()
    asyncio.run(schedule.start(CFG, AsyncMock()))
    agent = client(None, schedule)
    agent.control = Mock(closed=False)
    cmd = message("control.discrete", cmd_id="cmd-123456abcdef", cmd_seq=1, context_epoch=1,
                  run_id="r1", capability="control.basic", action="hold", params={}, timestamp_ms=0)
    asyncio.run(agent.command(agent.control, cmd, monotonic()))
    assert agent.control.send.call_args.args[1]["error_code"] == 5002
    for epoch in (2, 1, 1):
        request = message("run.activate", run_id="r1", context_epoch=epoch)
        asyncio.run(agent.handle_other(agent.control, request))
        name, data = agent.control.send.call_args.args
        assert name == "run.activate_ack"
        assert ActivateAck(**data).status == ("ACTIVATED" if epoch == 1 else "REJECTED")
        assert not agent.can_control("r1")
    asyncio.run(agent.handle_other(agent.control, message("run.running", run_id="r1",
                                                        context_epoch=1, started_at_ms=0)))
    assert agent.can_control("r1")


def test_recover_services():
    rules = [dict(package_id=name, manifest_hash="ok") for name in ("a", "b")]
    recovery = GroundRecovery(service_packages=rules)
    items = [dict(rule, run_id=run, kind="service", status="RUNNING")
             for run, rule in zip(("s1", "s2"), rules)]
    state = SimpleNamespace(active_run_id=None, running_instances=items)
    recovery.reconcile(AGENT, state, restarted=True)
    assert set(recovery.service_instances) == {(AGENT, "s1"), (AGENT, "s2")}
    items[0]["manifest_hash"] = "bad"
    recovery.sync(AGENT, state)
    assert recovery.services == {AGENT: "s2"}


def test_ipc():
    async def scenario():
        inbox = asyncio.Queue()
        local = LocalHost(AGENT, Mock(), Mock(), Mock(), on_control=inbox.put,
                          on_telemetry=inbox.put, on_result=inbox.put)
        async with local.listen():
            for kind in ("main_task", "service"):
                env = local.issue(kind, "agent", peers=["ground"], kind=kind)
                assert json.loads(env["SWARM_PEERS"]) == ["ground"]
                async with connect(local.url, proxy=None) as ws:
                    await ws.send(json.dumps(dict(host=AGENT, run=kind, role="agent",
                                                  token=env["SWARM_LOCAL_TOKEN"])))
                    assert await ws.recv() == "READY"
                    types = ["control.discrete", "telemetry.get", "run.result"]
                    if kind == "main_task":
                        types += ["control.stream", "control.resume"]
                    for name in types:
                        msg = Envelope(sender=AGENT, target=AGENT, run_id=kind, msg_type=name, payload={})
                        await ws.send(msg.model_dump_json())
                        if kind == "service" and name == "control.discrete":
                            ack = Envelope.model_validate_json(await ws.recv())
                            assert ack.payload["error_code"] == 6002 and ack.reply_to == msg.msg_id
                        else:
                            assert await inbox.get() == msg

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_closed_router():
    router = Router({AGENT: Mock()}, "r1")
    router.close()
    router.route(SimpleNamespace(name=AGENT), Envelope(sender=AGENT, target="ground", run_id="r1",
                 msg_type="peer.msg", payload={}), True)
    assert router.closed and not router.forwarded and router.counts["unauthorized"] == 1


@pytest.mark.parametrize("origins", [{"a", "b"}, ["a", "b"], ("a", "b")])
def test_origins(origins):
    store = RealtimeStateStore({}, "token", origins, snapshot_provider=lambda: {"agents": {AGENT: {}}})
    for origin in ("a", "b", "bad"):
        ws = AsyncMock(headers={"origin": origin})
        ws.receive_text.return_value = "token"
        ws.send_json.side_effect = WebSocketDisconnect()
        asyncio.run(store.observe(ws))
        if origin == "bad":
            ws.close.assert_awaited_once_with(1008)
        else:
            frame = ws.send_json.call_args.args[0]
            assert frame["type"] == "ui.snapshot" and isinstance(frame["ts_ms"], int)
            assert frame["data"] == store.snapshot()


def test_release_is_bound_to_current_activation():
    async def scenario():
        schedule = Schedule()
        await schedule.start(CFG, AsyncMock())
        agent = client(None, schedule)
        agent.control = Mock(closed=False)
        agent.local = SimpleNamespace(ready={"r1"}, send=AsyncMock())

        async def release(run="r1", epoch=1, channel=None):
            msg = message("run.running", run_id=run, context_epoch=epoch, started_at_ms=42)
            msg.run_id = run
            await agent.handle_other(channel or agent.control, msg)

        await release()
        assert not schedule.running
        schedule.activate("r1")
        await release("r2")
        await release(epoch=2)
        await release(channel=Mock(closed=False))
        agent.control.closed = True
        await release()
        assert not schedule.running
        agent.local.send.assert_not_awaited()
        agent.control.closed = False
        queued_at = monotonic()
        await release()
        await release()
        assert schedule.running and agent.can_control("r1", monotonic())
        assert not agent.can_control("r1", queued_at)
        cmd = message("control.discrete", cmd_id="cmd-123456abcdef", cmd_seq=1, context_epoch=1,
                      run_id="r1", capability="control.basic", action="arm", timestamp_ms=0)
        await agent.command(agent.control, cmd, queued_at)
        assert agent.control.send.call_args.args[1]["error_code"] == 5002
        schedule.revoke("r1")
        await release()
        assert not schedule.running
        agent.local.send.assert_awaited_once_with("r1", "run.activated",
                                                 dict(run_id="r1", context_epoch=1, started_at_ms=42))

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["epoch", "run", "link", "boot", "sequence", "ttl", "channel"])
def test_emergency_rechecks_before_dispatch(change):
    async def scenario():
        handler = AsyncMock()
        agent = client(handler)
        ch = agent.control = Mock(closed=False)
        gate = EmergencyGate("link", "boot")
        request = emergency()
        request.payload.update(scope="TASK", target_run_id="r1")

        async def delay(payload):
            if change == "epoch":
                agent.state.context_epoch += 1
            elif change == "run":
                agent.state.active_run_id = "r2"
            elif change == "link":
                gate.link = "new-link"
            elif change == "boot":
                gate.boot = "new-boot"
            elif change == "sequence":
                gate.seq = 1
            elif change == "ttl":
                await asyncio.sleep(0.01)
            else:
                agent.control = Mock(closed=False)

        if change == "ttl":
            request.payload["ttl_ms"] = 1
        agent.before_dispatch = delay
        await agent.emergency(ch, gate, request, monotonic())
        handler.assert_not_awaited()
        if change == "channel":
            ch.send.assert_not_called()
        else:
            ack = ch.send.call_args.args[1]
            assert ack["status"] == "REJECTED" and ack["message"] == change

    asyncio.run(scenario())
