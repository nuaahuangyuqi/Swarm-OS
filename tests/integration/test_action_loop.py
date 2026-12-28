"""真实本机 IPC + 地空双通道。用当前进程的 SDK 替代算法子进程。"""
import asyncio
from contextlib import AsyncExitStack
from unittest.mock import AsyncMock

from swarm_comm.rpc import RpcResult
from swarm_common import uid
from swarm_sdk import SwarmSDK
from test_ground import A, B, CENTRAL, lab, until


def sdk_for(monkeypatch, local, run, role):
    for key, value in local.issue(run, role).items():
        monkeypatch.setenv(key, value)
    return SwarmSDK(auto_wait=False)


def test_action_paths(monkeypatch):
    async def scenario():
        async with lab() as env, AsyncExitStack() as stack:
            agent = env.agents[A]
            ground = env.g
            plugin = "pkg.builtin.waypoint"
            tag = "control.l2_waypoint"
            await agent.store.activate(plugin, tag)

            async def launch(run, pkg, context):
                nonlocal sdk
                sdk = await stack.enter_async_context(sdk_for(monkeypatch, ground.local, run.run_id, "ground"))
                await sdk.signal_ready()
                await until(lambda: run.run_id in ground.local.ready)

            sdk = None
            env.s.supervisor.launch = launch
            run = await env.s.start(CENTRAL, [A, B])
            await sdk.wait_activated()
            await until(lambda: agent.schedule.running)
            local = await stack.enter_async_context(sdk_for(monkeypatch, agent.local, run.run_id, "agent"))
            agent.adapter.motion_delay = 0.12
            for client, target in [(sdk, A), (local, None)]:
                uav = client.uav(target)

                async def done(result):
                    assert result.outcome == "ACCEPTED"
                    status = await client.control.wait_done(result.cmd_id, timeout=1)
                    assert status.succeeded and status.action_finished

                bad = await client.control.call("control.basic", "arm", [], target=target)
                assert bad.error_code == 1001 and bad.outcome == "REJECTED"
                assert (await client.control.wait_done(bad.cmd_id)).wait_reason == "UNKNOWN_CMD_ID"
                await done(await uav.arm())
                takeoff = await uav.takeoff(3)
                assert (await client.control.wait_done(takeoff.cmd_id, timeout=0.01)).wait_reason == "WAIT_TIMEOUT"
                await done(takeoff)
                await done(await client.control.call(tag, "goto", dict(x_e_m=2, y_n_m=1, z_up_m=3), target=target))
                land = await uav.land()
                await done(await uav.hold())
                assert (await client.control.wait_done(land.cmd_id, timeout=1)).status == "CANCELLED"
                await agent.motion.hold("TEST")
                await done(await uav.resume())
                await client.control.stream("velocity", "ENU", dict(vx_mps=1, vy_mps=0, vz_mps=0), target=target)
                await until(lambda: agent.adapter.velocity[0] == 1)
                await done(await uav.land())
                await done(await uav.disarm())
            assert (await sdk.uav(B).arm()).outcome == "ACCEPTED"
            assert ground.link.cmd_seq[run.run_id, "ground", B] == 1
            assert ground.link.cmd_seq[run.run_id, "ground", A] > 1
            assert agent.local_seq[run.run_id, A, A] > 1
            for outcome in ("NOT_SENT", "TIMEOUT_UNKNOWN"):
                request = AsyncMock(return_value=RpcResult(outcome))
                monkeypatch.setattr(ground.server.nodes[A], "request", request)
                result = await sdk.uav(A).arm()
                assert result.outcome == outcome
                request.assert_awaited_once()
                assert (await sdk.control.wait_done(result.cmd_id)).wait_reason == "UNKNOWN_CMD_ID"
            local_seq = agent.local_seq[run.run_id, A, A]
            body = dict(cmd_id=uid("cmd"), capability="control.basic", action="arm")
            for _ in range(2):
                assert (await local._send("control.discrete", body, "control.ack"))["outcome"] == "ACCEPTED"
            assert agent.local_seq[run.run_id, A, A] == local_seq + 1
            conflict = await local._send("control.discrete", dict(body, params={"a": 1}), "control.ack")
            assert conflict["error_code"] == 1001
            assert (run.run_id, body["cmd_id"]) in agent.client.ledger.cache
            original = agent.local.on_control

            async def queued(msg):
                await asyncio.sleep(0.03)
                await original(msg)

            agent.local.on_control = queued
            expired = await local.control.call("control.basic", "disarm", ttl_ms=5)
            assert expired.reason == "TTL_EXPIRED" and expired.error_code == 6005 and agent.adapter.armed
            agent.local.on_control = original
            agent.motion.detach("TEST")
            await until(lambda: all(c.control.devices.get(A) == "DETACHED" for c in (sdk, local)))

    asyncio.run(asyncio.wait_for(scenario(), 15))
