import asyncio
import shutil
import time
from pathlib import Path

import pytest

from swarm_agent.config import load_config
from swarm_agent.daemon import AgentDaemon
from swarm_common import Command, Stream, uid

CONFIG = Path(__file__).resolve().parents[2] / "configs/agent.example.yaml"
BASIC = "pkg.builtin.basic_motion"


def command(agent, action, **params):
    return Command(run_id="r", context_epoch=agent.epoch, cmd_seq=1, cmd_id=uid("cmd"),
                   capability="control.basic", action=action, params=params, timestamp_ms=0)


async def flying():
    agent = AgentDaemon(load_config(CONFIG))
    await agent.adapter.connect()
    await agent.store.activate(BASIC, "control.basic")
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
    shutil.copytree(config.builtin_primitives_dir / "basic_motion", clone)
    manifest = clone / "manifest.yaml"
    manifest.write_text(manifest.read_text().replace(BASIC, "pkg.test.conflict"))
    config.packages_dir = tmp_path
    agent = AgentDaemon(config)
    assert len(agent.store.installed) == 2
    assert all(s.manifest_hash.startswith("sha256:") and "agent" in s.component_hashes
               for s in agent.store.installed)
    asyncio.run(agent.store.activate(BASIC, "control.basic"))
    with pytest.raises(ValueError, match="多个"):
        asyncio.run(agent.store.activate("pkg.test.conflict", "control.basic"))


def test_primitives_locked_and_watchdog():
    async def scenario():
        agent = await flying()
        motion = agent.motion
        request = dict(package_id=BASIC, version="1.0.0", capability="control.basic", enabled=False)
        assert (await agent.primitive(request))["error_code"] == 5001
        first = motion.motion_token
        assert agent.adapter.last_token == first
        assert (await motion.discrete(command(agent, "goto_enu", x_e_m=5, y_n_m=1, z_up_m=3))).status == "ACCEPTED"
        assert not await motion.execute("land", {}, first)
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
        plugin = agent.store.plugins[BASIC]

        def block(cmd, token, ctx):
            time.sleep(0.45)
            return True

        plugin.start = block
        start = time.monotonic()
        running = asyncio.create_task(motion.discrete(command(agent, "land")))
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
