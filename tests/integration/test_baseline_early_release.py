"""T01：两机共用一次真实巡检启动，按单调时钟记录放行前后的事件。"""
import asyncio
import time

import pytest

from test_ground import A, B, PATROL, SERVICE, lab, until


@pytest.fixture(scope="module")
def timeline():
    async def scenario():
        async with lab((A, B)) as env:
            service = await env.s.start(SERVICE, [A, B])
            assert service.status == "RUNNING"
            await until(lambda: len(env.g.link.state.service_instances) == 2)
            events = []
            a_executed = asyncio.Event()
            a, b = env.agents[A], env.agents[B]

            def record(host, event, detail, effective=False):
                run = env.s.current_main_run
                events.append(dict(t_ns=time.monotonic_ns(), host=host, event=event,
                                   detail=detail, effective=effective, run=run.status,
                                   instance=run.instances[A].status,
                                   local_a=(a.schedule.instance_status(run.run_id)
                                            if a.active == run.run_id else None),
                                   all_active=a.schedule.activated and b.schedule.activated))

            async def delay_activation(channel, msg):
                if msg.msg_type == "run.activate":
                    record(B, "blocked", msg.msg_type)
                    # 修复后 A 应保持静默，仍须在 3 秒 RPC 超时前让 B 继续。
                    try:
                        await asyncio.wait_for(a_executed.wait(), timeout=1)
                    except TimeoutError:
                        pass
                    record(B, "released", msg.msg_type)
                await handle(channel, msg)

            handle = b.client.handle_other
            b.client.handle_other = delay_activation

            async def receive(msg):
                record(A, "ipc.in", msg.msg_type)
                await on_control(msg)

            async def send(key, kind, payload, *, reply_to=None):
                if key != service.run_id:
                    record(A, "ipc.out", (kind, payload.get("status")))
                await local_send(key, kind, payload, reply_to=reply_to)

            on_control, local_send = a.local.on_control, a.local.send
            a.local.on_control, a.local.send = receive, send

            for name, agent in env.agents.items():
                async def execute(action, params, motion_token, host=name, original=agent.adapter.execute):
                    ok = await original(action, params, motion_token)
                    record(host, "execute", action, ok)
                    if host == A and ok:
                        a_executed.set()
                    return ok

                def stream(frame, host=name, original=agent.adapter.send_stream):
                    ok = original(frame)
                    record(host, "stream", frame.mode, ok)
                    return ok

                agent.adapter.execute = execute
                agent.adapter.send_stream = stream

            run = await env.s.start(PATROL, [A, B])
            assert run.status == "RUNNING", events
            record("ground", "started", run.run_id)
            await until(lambda: len(run.node_results) == 2)
            assert a.adapter.armed and b.adapter.armed, events
            await env.s.stop(run.run_id)
            await env.clean()
            await env.s.stop(service.run_id)
            return events

    return asyncio.run(scenario())


def test_legacy_early_release(timeline):
    blocked, released = [e["t_ns"] for e in timeline if e["event"] in ("blocked", "released")]
    assert blocked < released
    # 两机独立收包，A 也可能在 B 收到激活请求前就解锁。
    # T06 修复后此断言应翻转。以仿真 Adapter 成功解锁为准，不能只看 IPC 请求。
    assert any(e["host"] == A and e["effective"] and e["detail"] == "arm"
               and e["t_ns"] < released and not e["all_active"]
               and e["run"] == "STARTING" and e["local_a"] == "RUNNING"
               for e in timeline), timeline


@pytest.mark.xfail(strict=True, reason="T06 启动屏障未实现")
def test_no_motion_before_all_ready(timeline):
    assert not [e for e in timeline if e["effective"] and not e["all_active"]], timeline
