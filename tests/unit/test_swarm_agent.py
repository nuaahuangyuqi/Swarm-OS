import asyncio
import shutil
import time
from pathlib import Path

import pytest

from swarm_agent.config import load_config
from swarm_agent.daemon import AgentDaemon
from swarm_common import Command, Stream, uid

CONFIG = Path(__file__).resolve().parents[2] / "configs/agent.example.yaml"
WAYPOINT = "pkg.builtin.waypoint"


def command(agent, action, capability="control.basic", **params):
    return Command(run_id="r", context_epoch=agent.epoch, cmd_seq=1, cmd_id=uid("cmd"),
                   capability=capability, action=action, params=params, timestamp_ms=0)


async def flying():
    agent = AgentDaemon(load_config(CONFIG))
    await agent.adapter.connect()
    await agent.store.activate(WAYPOINT, "control.l2_waypoint")
    agent.motion.notify = lambda *_: None
    agent.motion.clear_holding = lambda *_: True
    await agent.start(dict(run_id="r", kind="main_task", component_role=None,
                           grant_control=True, package_id="central", version="1", manifest_hash="hash"))
    assert agent.schedule.release("r")
    for action in ("arm", "takeoff"):
        ack = await agent.motion.discrete(command(agent, action))
        assert ack.status == "ACCEPTED"
    return agent


def test_packages_and_activation(tmp_path):
    config = load_config(CONFIG)
    clone = tmp_path / "copy"
    shutil.copytree(config.builtin_primitives_dir / "waypoint", clone)
    manifest = clone / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace(WAYPOINT, "pkg.test.conflict").replace("control.l2_waypoint", "control.basic"))
    config.packages_dir = tmp_path
    agent = AgentDaemon(config)
    assert len(agent.store.installed) == 2
    assert all(s.manifest_hash.startswith("sha256:") and "agent" in s.component_hashes
               for s in agent.store.installed)
    asyncio.run(agent.store.activate(WAYPOINT, "control.l2_waypoint"))
    with pytest.raises(ValueError):
        asyncio.run(agent.store.activate("pkg.test.conflict", "control.basic", False))
    assert "control.basic" in agent.store.effective()
    with pytest.raises(ValueError, match="多个"):
        asyncio.run(agent.store.activate("pkg.test.conflict", "control.basic"))


def test_primitives_locked_and_watchdog():
    async def scenario():
        agent = await flying()
        motion = agent.motion
        request = dict(package_id=WAYPOINT, version="1.0.0", capability="control.l2_waypoint", enabled=False)
        assert (await agent.primitive(request))["error_code"] == 5001
        first = motion.motion_token
        assert agent.adapter.last_token == first
        assert (await motion.discrete(command(agent, "goto_enu"))).error_code == 1001
        goto = command(agent, "goto", "control.l2_waypoint", x_e_m=5, y_n_m=1, z_up_m=3)
        assert (await motion.discrete(goto)).status == "ACCEPTED"
        assert not await motion.execute_basic("land", {}, first)
        assert agent.adapter.sample("x", 1).enu_pose["x_e_m"] == 5
        await motion.watchdog(2)
        assert motion.state == "ACTIVE"
        await motion.watchdog(2.01)
        assert motion.state == "HOLDING" and agent.adapter.flight_mode == "HOLD"
        assert motion.resume("r", 1) == 6005
        assert motion.resume("r", 2) == 2003
        await motion.watchdog(0)
        assert (await motion.discrete(command(agent, "resume"))).status == "ACCEPTED"
        frame = Stream(context_epoch=agent.epoch, run_id="r", seq=1, mode="velocity", frame="ENU",
                       payload=dict(vx_e_mps=1, vy_n_mps=0, vz_u_mps=0), timestamp_ms=0)
        assert not motion.stream(frame.model_copy(update={"context_epoch": 1}))
        assert motion.stream(frame)
        motion.last_stream -= 0.51
        await motion.watchdog(0)
        assert motion.state == "HOLDING" and not motion.stream(frame)
        agent.schedule.revoke("r")
        assert (await agent.primitive(request))["error_code"] == 5001

    asyncio.run(scenario())


def test_blocking_plugin_timeout():
    async def scenario():
        agent = await flying()
        motion = agent.motion
        plugin = agent.store.plugins[WAYPOINT]

        def block(cmd, token, ctx):
            time.sleep(0.45)
            return True

        plugin.start = block
        start = time.monotonic()
        running = asyncio.create_task(motion.discrete(command(agent, "goto", "control.l2_waypoint")))
        await asyncio.sleep(0.05)
        assert time.monotonic() - start < 0.2 and not running.done()
        assert (await running).error_code == 5003
        assert motion.state == "HOLDING" and agent.adapter.in_air

    asyncio.run(scenario())


def test_failed_protective_hold_detaches():
    async def scenario():
        agent = await flying()
        agent.adapter.set_emergency_behavior("reject")
        await agent.motion.watchdog(2.1)
        assert agent.motion.state == "DETACHED" and agent.active is None
        assert agent.epoch == 3 and agent.motion.resume("r", 2) == 6001

    asyncio.run(scenario())


def test_adapter_result_and_release():
    from unittest.mock import Mock
    from swarm_agent.adapters.base import ExecResult

    async def scenario():
        agent = await flying()
        adapter, motion = agent.adapter, agent.motion
        adapter.release_control = Mock(wraps=adapter.release_control)
        adapter.cancel_motion = Mock(wraps=adapter.cancel_motion)
        assert adapter.device_profile is None
        result = await adapter.execute("disarm", {}, 1)
        assert isinstance(result, ExecResult) and not result.accepted
        ack = await motion.discrete(command(agent, "disarm"))
        assert ack.status == "REJECTED" and ack.error_code == result.error_code == 2003
        assert ack.message == result.message and ack.message
        ack = await motion.discrete(command(agent, "takeoff", altitude_rel_m=-1))
        assert ack.error_code == 1001 and ack.message
        assert adapter.control_active and adapter.cancel_motion.called
        adapter.release_control.assert_not_called()
        agent.schedule.revoke("r")
        adapter.release_control.assert_called_once()
        assert not adapter.control_active and adapter.velocity == (0, 0, 0)

    asyncio.run(scenario())


def test_hold_transitions_and_resume_conditions():
    async def scenario():
        agent = await flying()
        adapter, motion = agent.adapter, agent.motion
        adapter.hold_mode = "BRAKE"
        adapter.set_emergency_behavior("unconfirmed")
        sent = asyncio.Event()
        allow = asyncio.Event()
        original = adapter.emergency_hold

        async def delayed():
            sent.set()
            await allow.wait()
            return await original()

        adapter.emergency_hold = delayed
        await motion.watchdog(2.0)
        assert motion.state == "ACTIVE"
        task = asyncio.create_task(motion.watchdog(2.01))
        await sent.wait()
        assert motion.hold_feedback == "SENT" and motion.state == "HOLDING"
        allow.set()
        await asyncio.sleep(0)
        assert motion.hold_feedback == "ACCEPTED" and adapter.flight_mode == "BRAKE"
        adapter.in_safe_hold = True
        await task
        assert motion.hold_feedback == "CONFIRMED" and motion.resume("r", 2) == 2003
        await motion.watchdog(0)
        assert motion.resume("other", 2) == 6001
        assert motion.resume("r", 1) == 6005
        for field in ("armed", "device_connected", "rc_override", "takeover_seen", "in_safe_hold"):
            old = getattr(adapter, field)
            setattr(adapter, field, not old)
            assert motion.resume("r", 2) and motion.state == "HOLDING"
            setattr(adapter, field, old)
        assert motion.resume("r", 2) is None and motion.state == "ACTIVE"
        assert motion.resume("r", 2) == 6003
        adapter.set_emergency_behavior("accept")
        await motion.watchdog(0, stale_stream=True)
        adapter.armed = False
        await motion.watchdog(0)
        assert motion.state == "DETACHED" and not agent.active

    asyncio.run(asyncio.wait_for(scenario(), 3))


@pytest.mark.parametrize("case", ["reject", "unconfirmed", "timeout", "device", "pilot"])
def test_protection_failure_releases(case, monkeypatch):
    from unittest.mock import Mock

    async def scenario():
        agent = await flying()
        motion, adapter = agent.motion, agent.adapter
        motion.notify = Mock()
        adapter.release_control = Mock(wraps=adapter.release_control)
        monkeypatch.setattr("swarm_agent.arbitrator.monotonic", lambda: 10.0)
        if case == "device":
            adapter.set_connected(False)
            await motion.watchdog(0)
            monkeypatch.setattr("swarm_agent.arbitrator.monotonic", lambda: 11.5)
            await motion.watchdog(0)
            assert agent.active and motion.state == "ACTIVE"
            monkeypatch.setattr("swarm_agent.arbitrator.monotonic", lambda: 11.51)
        elif case == "pilot":
            adapter.set_rc_override(True)
            adapter.set_rc_override(False)
        else:
            adapter.set_emergency_behavior(case)
            motion.last_stream = 9.5
            await motion.watchdog(0)
            assert motion.state == "ACTIVE"
            motion.last_stream = 9.49
        await motion.watchdog(0)
        assert motion.state == "DETACHED" and not agent.active and motion.source is None
        assert motion.notify.call_args.args[1] == "CRITICAL"
        adapter.release_control.assert_called_once()
        assert motion.resume("r", 2) == 6001

    asyncio.run(scenario())


def test_ledger_scope_and_fingerprint():
    from unittest.mock import AsyncMock
    from swarm_comm.rpc import Ledger
    from swarm_common import Ack

    async def scenario():
        agent = await flying()
        ledger = Ledger()
        cmd = command(agent, "arm")
        execute = AsyncMock(return_value=Ack(cmd_id=cmd.cmd_id, status="ACCEPTED"))

        async def dispatch(**updates):
            return await ledger.dispatch("ground", "agt-01", cmd.model_copy(update=updates),
                                         time.monotonic(), execute)

        ack = await dispatch()
        assert await dispatch(cmd_seq=99, timestamp_ms=1, ttl_ms=42, context_epoch=7) == ack
        assert (await dispatch(params={"x": 1})).error_code == 1001
        assert (await dispatch(cmd_id=uid("cmd"))).reason == "STALE_SEQUENCE"
        assert (await dispatch(run_id="other")).status == "ACCEPTED"
        assert execute.await_count == 2

    asyncio.run(scenario())


def test_managed_primitive_and_stream(monkeypatch):
    from unittest.mock import AsyncMock, Mock

    async def scenario():
        agent = await flying()
        motion, plugin = agent.motion, agent.store.plugins[WAYPOINT]
        await asyncio.sleep(0)
        statuses = []
        motion.on_status = lambda status, local: statuses.append(status.status)
        motion.notify = Mock()
        velocity = Mock()
        velocity.on_stream.return_value = True
        sub = Mock(start=AsyncMock(return_value=True), cancel=AsyncMock())
        providers = {plugin.capability: plugin, "control.l1_velocity": velocity, "control.sub": sub}
        monkeypatch.setattr(agent.store, "provider", providers.get)
        stream = Stream(context_epoch=agent.epoch, run_id="r", seq=1, mode="velocity",
                        frame="ENU", payload={}, timestamp_ms=0)
        assert motion.stream(stream)
        velocity.on_stream.assert_called_once_with(stream, motion.motion_token, motion)
        gate = asyncio.Event()
        cancelled = asyncio.Event()

        async def worker(token, ctx):
            try:
                await gate.wait()
                raise RuntimeError("test failure")
            finally:
                cancelled.set()

        async def start(cmd, token, ctx):
            assert ctx.is_valid(token) and ctx.get_telemetry().in_air
            assert await ctx.call_primitive("control.sub", "start", {}, token)
            assert await ctx.execute_basic("hold", {}, token)
            assert ctx.send_stream("velocity", "ENU", {}, token)
            ctx.spawn(token, worker(token, ctx))
            return True

        plugin.start = start
        action = command(agent, "goto", plugin.capability)
        assert (await motion.discrete(action)).status == "ACCEPTED"
        token = motion.motion_token
        await asyncio.sleep(0)
        assert (await motion.discrete(command(agent, "hold"))).status == "ACCEPTED"
        await cancelled.wait()
        assert not motion.is_valid(token) and not motion.send_stream("velocity", "ENU", {}, token)
        assert not await motion.execute_basic("land", {}, token)
        assert not await motion.call_primitive("control.sub", "start", {}, token)
        motion.finish(token, "FAILED")
        await asyncio.sleep(0)
        assert statuses == ["CANCELLED", "SUCCEEDED"]
        assert (await motion.discrete(command(agent, "goto", plugin.capability))).status == "ACCEPTED"
        gate.set()
        while motion.state == "ACTIVE":
            await asyncio.sleep(0)
        assert statuses[-1] == "FAILED" and motion.state == "HOLDING"
        motion.notify.assert_called_with("PRIMITIVE_FAILED", "ERROR")

    asyncio.run(asyncio.wait_for(scenario(), 2))


def test_flight_phase_and_managed_completion(monkeypatch):
    from swarm_common import FlightHealth

    async def scenario():
        agent = await flying()
        await asyncio.sleep(0)
        motion = agent.motion
        reports = asyncio.Queue()
        motion.on_status = lambda status, local: reports.put_nowait(status)
        health = FlightHealth(flight_phase="taking_off")
        sample = agent.adapter.sample

        def telemetry(session, seq):
            return sample(session, seq).model_copy(update={"flight_health": health})

        monkeypatch.setattr(agent.adapter, "sample", telemetry)
        for action, phase, final in (("takeoff", "taking_off", "airborne"), ("land", "landing", "ground")):
            health.flight_phase = phase
            cmd = command(agent, action)
            assert (await motion.discrete(cmd)).status == "ACCEPTED"
            await asyncio.sleep(0.04)
            assert reports.empty()
            health.flight_phase = final
            assert (await reports.get()).status == "SUCCEEDED"
        health.failsafe = True
        await motion.discrete(command(agent, "takeoff"))
        assert (await reports.get()).status == "FAILED"
        health.failsafe = False
        plugin = agent.store.plugins[WAYPOINT]

        async def start(cmd, token, ctx):
            async def work():
                await asyncio.sleep(0)
                if cmd.action == "explicit":
                    ctx.finish(token, "FAILED", "unreachable")
                    ctx.finish(token, "SUCCEEDED")
            ctx.spawn(token, work())
            return True

        plugin.start = start
        for action, expected in (("explicit", "FAILED"), ("implicit", "SUCCEEDED")):
            cmd = command(agent, action, plugin.capability)
            assert (await motion.discrete(cmd)).status == "ACCEPTED"
            status = await reports.get()
            assert status.cmd_id == cmd.cmd_id and status.status == expected
        await motion.discrete(command(agent, "implicit", plugin.capability))
        agent.schedule.revoke("r")
        assert (await reports.get()).status == "CANCELLED"
        await asyncio.sleep(0)
        assert reports.empty()

    asyncio.run(asyncio.wait_for(scenario(), 2))
