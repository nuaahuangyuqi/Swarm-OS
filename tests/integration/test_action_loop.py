"""真实本机 IPC + 地空双通道。用当前进程的 SDK 替代算法子进程。"""
import asyncio
from contextlib import AsyncExitStack, asynccontextmanager
from unittest.mock import AsyncMock

import pytest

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
                wait = await sdk.control.wait_done(result.cmd_id, timeout=0.01)
                assert wait.wait_reason == ("UNKNOWN_CMD_ID" if outcome == "NOT_SENT" else "WAIT_TIMEOUT")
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


@pytest.mark.parametrize("resume_after_loss", [False, True])
def test_link_loss_resume_and_degraded(monkeypatch, resume_after_loss):
    """同一集中式任务先短断再长断，恢复控权须显式请求。"""

    async def scenario():
        async with lab() as env, AsyncExitStack() as stack:
            agent = env.agents[A]
            ground = env.g
            sdk = None

            async def launch(run, pkg, context):
                nonlocal sdk
                sdk = await stack.enter_async_context(sdk_for(monkeypatch, ground.local, run.run_id, "ground"))
                await sdk.signal_ready()
                await until(lambda: run.run_id in ground.local.ready)

            env.s.supervisor.launch = launch
            run = await env.s.start(CENTRAL, [A, B])
            await sdk.wait_activated()
            uav = sdk.uav(A)
            for action in (uav.arm, lambda: uav.takeoff(3)):
                cmd = await action()
                assert (await sdk.control.wait_done(cmd.cmd_id, timeout=2)).succeeded

            gate = asyncio.Event()
            connect = agent.client.connect

            @asynccontextmanager
            async def gated(url, **options):
                await gate.wait()
                async with connect(url, **options) as ws:
                    yield ws

            agent.client.connect = gated
            participant = run.participants[A]
            node = ground.server.nodes[A]
            for seconds in (3, 8):
                gate.clear()
                if seconds == 8:
                    agent.adapter.motion_delay = 20
                    land = await uav.land()
                    assert land.outcome == "ACCEPTED"
                    waiting = asyncio.create_task(sdk.control.wait_done(land.cmd_id, timeout=12))
                start = asyncio.get_running_loop().time()
                await node.control.socket.close()
                await until(lambda: agent.motion.state == "HOLDING")
                if seconds == 8:
                    await until(lambda: participant.status == "LOST")
                    assert 5000 < participant.silent_duration_ms < 5500
                    assert (await asyncio.wait_for(waiting, 0.5)).wait_reason == "DEVICE_LOST"
                await asyncio.sleep(seconds - (asyncio.get_running_loop().time() - start))
                assert not node.online and (participant.status == "LOST") == (seconds == 8)
                gate.set()
                await until(lambda: node.fresh and participant.status == "HOLDING")
                # 首帧可能早于端侧看门狗下一轮链路检查。
                await until(lambda: not agent.motion.link_lost and agent.motion.hold_feedback == "CONFIRMED")
                assert participant.status == agent.motion.state == "HOLDING"
                assert participant.has_data_gap == run.has_data_gap == (seconds == 8)
                assert (await uav.land()).outcome == "REJECTED"
                if seconds == 8 and not resume_after_loss:
                    break
                assert (await uav.resume()).outcome == "ACCEPTED"
                await until(lambda: participant.status == "ACTIVE")
            assert run.has_data_gap and participant.has_data_gap
            # 对应集中式算法正常退出，分别验证保持与显式恢复两条分支。
            env.s.exited(run, 0)
            await until(lambda: run.status != "RUNNING")
            assert run.status == ("SUCCEEDED" if resume_after_loss else "DEGRADED")
            assert run.has_data_gap

    asyncio.run(scenario())
