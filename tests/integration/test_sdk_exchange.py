"""用三个 SDK 连接真实宿主，覆盖协同、地空进度和结果确认。"""
import asyncio
import time
from contextlib import AsyncExitStack
from unittest.mock import Mock

import pytest

from swarm_common import Envelope
from swarm_common.coords import LocalFrameOffset
from swarm_sdk import SwarmSDK
from test_ground import A, B, HYBRID, lab, until


def test_hybrid_exchange(monkeypatch, caplog):
    async def scenario():
        async with lab() as env, AsyncExitStack() as stack:
            sdks = {}
            ground = env.g

            async def connect(local, key, role, peers):
                for name, value in local.issue(key, role, peers=peers, participants=[A, B]).items():
                    monkeypatch.setenv(name, value)
                sdk = await stack.enter_async_context(SwarmSDK(auto_wait=False))
                sdks[local.name] = sdk
                await sdk.signal_ready()
                await until(lambda: key in local.ready)

            async def launch(run, package, context):
                await connect(ground.local, run.run_id, "ground", [A, B])

            env.s.supervisor.launch = launch
            for agent in env.agents.values():
                async def launch_agent(key, package, context, local=agent.local):
                    await connect(local, key, "agent", context["peers"])
                agent.supervisor.launch = launch_agent

            run = await env.s.start(HYBRID, [A, B])
            assert run.status == "RUNNING"
            await asyncio.gather(*(sdk.wait_activated() for sdk in sdks.values()))
            g, a, b = sdks["ground"], sdks[A], sdks[B]
            results = await a.comm.broadcast({"n": 2}, topic="check", delivery="RELIABLE")
            assert {k: v.outcome for k, v in results.items()} == {"ground": "ACCEPTED", B: "ACCEPTED"}
            for sdk in (g, b):
                msg = await sdk.comm.recv(topic="check", timeout=1)
                assert msg.data == {"n": 2} and msg.origin == A
            assert (await g.comm.send(A, {}, delivery="RELIABLE")).outcome == "ACCEPTED"
            assert (await a.comm.recv(timeout=1)).origin == "ground"
            await b.comm.send(A, {"i": 1}, topic="best")
            assert (await a.comm.recv(timeout=1)).topic == "best"

            for sdk in (a, g):
                key = run.run_id, sdk.host
                for i, value in enumerate((0, 0.5, 1, None)):
                    await sdk.report_progress(str(i), value, "working")
                    await until(lambda: key in env.s.progress and env.s.progress[key].stage == str(i))
                    assert env.s.progress[key].progress == value
                for value in (-0.1, 1.1):
                    with pytest.raises(ValueError):
                        await sdk.report_progress("bad", value)
                invalid = env.s.progress[key].model_dump()
                await sdk._send("instance.progress", dict(invalid, progress=1.1))
                await sdk.report_progress("final", 1)
                await until(lambda: env.s.progress[key].stage == "final")
            assert len(env.s.progress) == 2 and "1001 INVALID_SCHEMA: instance.progress" in caplog.text

            views = await g.get_telemetry_all()
            assert set(views) == {A, B} and all(v.online and v.fresh and v.sample for v in views.values())
            node = ground.server.nodes[B]
            with monkeypatch.context() as patch:
                patch.setattr(node, "sample", lambda *_: None)
                patch.setattr(node, "last_sample", time.monotonic() - 2)
                stale = (await g.get_telemetry_all())[B]
                assert stale.online and not stale.fresh and stale.telemetry_age_ms >= 2000
                patch.setattr(node, "latest", None)
                empty = (await g.get_telemetry_all())[B]
                assert empty.sample is empty.telemetry_age_ms is None and not empty.fresh
                assert await asyncio.wait_for(g.get_telemetry(target=B), 0.5) is None
                patch.setattr(node.control, "last_seen", time.monotonic() - 6)
                offline = (await g.get_telemetry_all())[B]
                assert not offline.online and not offline.fresh
            agent = env.agents[A]
            agent.adapter.offset = LocalFrameOffset(dz_m=2)
            assert (await a.uav().arm()).outcome == "ACCEPTED"
            await until(lambda: ground.server.nodes[A].control.last_peer_ping)
            point = dict(x_e_m=1, y_n_m=2, z_rel_m=3, z_up_m=9)
            await g.control.stream("position", "ENU", point, target=A, z_mode="SWARM_ENU")
            await until(lambda: agent.adapter.z == 7)
            await a.control.stream("position", "ENU", point)
            await until(lambda: agent.adapter.z == 3)
            agent.adapter.common_height = False
            denied = Mock(wraps=agent.local.control_result)
            agent.local.control_result = denied
            token = agent.motion.motion_token
            await a.control.stream("position", "ENU", point, z_mode="SWARM_ENU")
            await until(lambda: any(item["code"] == 1003 for item in ground.store.recent_events))
            await a.control.stream("l0_raw", "ENU", dict(vx_mps=3, vy_mps=0, vz_mps=0))
            await a.get_telemetry()
            assert agent.motion.motion_token == token and agent.adapter.velocity == (0, 0, 0)
            assert agent.adapter.z == 3
            denied.assert_not_called()
            assert await a.report_result("sample") == "QUEUED"
            await until(lambda: A in run.node_results and not agent.results.items)
            assert run.node_results[A].business_success is None
            assert await g.report_result("ground") == "STORED"
            assert await g.report_result("repeat", business_success=True) == "STORED"
            assert run.result.summary == "ground" and run.result.business_success is None
            old = Envelope(sender=B, target="ground", run_id="old", msg_type="run.result",
                           payload=dict(host=B, run_id="old", result=dict(reported_by=B, business_success=True)))
            channel = Mock()
            await ground.link.receive(node, channel, old)
            assert channel.send.call_args.args[1]["status"] == "EXPIRED" and B not in run.node_results

    asyncio.run(asyncio.wait_for(scenario(), 12))
