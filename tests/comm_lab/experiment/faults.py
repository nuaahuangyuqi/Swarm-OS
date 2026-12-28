"""第一批故障断言。对照接收端 CSV 检查实际计数，不能仅看调用端结果。"""
import asyncio
import time

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from swarm_common import Hello, Envelope, uid
from .mock import A, B, STATE
from .relay import Relay
from .run import lab, launch, until, counts, stats

now = time.monotonic


async def freeze(a, b):
    initial, peer = a.seq, b.seq
    previous = a.duplicates
    a.freeze.set()
    start = now()
    await until(lambda: not a.fresh, 2.1)
    stale_ms = (now() - start) * 1000
    assert a.online and a.sync.device_connected and a.seq <= initial + 1
    await asyncio.sleep(max(0, start + 2 - now()))
    assert not a.fresh and a.online and a.duplicates - previous >= 35
    assert b.fresh and b.seq - peer >= 35
    a.freeze.clear()
    await until(lambda: a.fresh)
    return dict(stale_ms=round(stale_ms, 1), frozen_samples=a.duplicates - previous,
                b_advanced=b.seq - peer)


async def delayed_sample(node):
    node.delay_next = asyncio.get_running_loop().create_future()
    return await asyncio.wait_for(node.delay_next, 1)


def release(node, saved):
    before = node.stale_callbacks
    current = node.seq, node.last_sample, node.session
    node.sample(*saved)
    assert node.stale_callbacks == before + 1
    assert (node.seq, node.last_sample, node.session) == current


async def reconnect(a, relay):
    saved = await delayed_sample(a)
    session = a.session
    old, stream, _ = saved
    start = now()
    await stream.socket.close(1012)
    await until(lambda: a.stream and a.stream is not stream and a.last_sample > start)
    stream_ms = (a.last_sample - start) * 1000
    assert a.control is old and a.session == session and stream.closed
    release(a, saved)

    saved = await delayed_sample(a)
    relay.keep_stream = True
    start = now()
    await old.socket.close(1012)
    await until(relay.orphaned.is_set)
    assert not saved[1].closed and not relay.server_closed.is_set()
    await until(lambda: relay.server_closed.is_set() and a.stream and a.last_sample > start)
    assert a.control.conn_id != old.conn_id and saved[1].closed and a.session == session
    release(a, saved)
    return dict(stream_ms=round(stream_ms, 2), control_ms=round((a.last_sample-start)*1000, 2),
                stale_callbacks_rejected=a.stale_callbacks)


async def disconnect(a, directory):
    # 挂起写协程，制造确认在写入前断线的请求。
    old = a.control
    old.writable.clear()
    commands = [a.command() for _ in range(3)]
    jobs = [asyncio.create_task(a.request(cmd)) for cmd in commands]
    await until(lambda: len(old.calls.pending) == 3 and old.queue.qsize() >= 2)
    a.reject_next = 3
    start = now()
    await old.socket.close(1012)
    results = await asyncio.gather(*jobs)
    assert all(r.outcome == "NOT_SENT" for r in results)
    assert old.queue.empty() and not old.calls.pending
    await until(lambda: a.control and a.control is not old and a.last_sample > start, 12)
    times = [start] + a.attempts[-4:]
    waits = [round(t - s, 3) for s, t in zip(times, times[1:])]
    assert all(abs(actual - expected) < 0.5 for actual, expected in zip(waits, [0.5, 1, 2, 4]))
    assert not a.reject_next and not set(counts(directory, A)).intersection(c.cmd_id for c in commands)
    return dict(not_sent=len(results), backoff_s=waits, recovery_ms=round((a.last_sample-times[-1])*1000, 2))


async def idempotency(a, directory):
    before = counts(directory, A)
    cmd = a.command(work_ms=150)
    conflict = cmd.model_copy(update={"params": {"work_ms": 1}})
    first, second, bad = await asyncio.gather(a.request(cmd), a.request(cmd), a.request(conflict))
    assert first.outcome == "ACCEPTED" and first == second == await a.request(cmd)
    assert bad.outcome == "REJECTED" and bad.ack.error_code == 1001
    assert (await a.request(conflict)).ack.error_code == 1001
    same_seq = cmd.model_copy(update={"cmd_id": uid("cmd")})
    duplicate = (await a.request(same_seq)).ack
    assert duplicate.error_code == 6005 and duplicate.reason == "STALE_SEQUENCE"
    fillers = [a.command() for _ in range(129)]
    for other in fillers:
        assert (await a.request(other)).outcome == "ACCEPTED"
    assert (await a.request(cmd)).ack.error_code == 6005
    lost = a.command(drop_ack=True)
    assert (await a.request(lost)).outcome == "TIMEOUT_UNKNOWN"
    delta = counts(directory, A) - before
    assert delta == {c.cmd_id: 1 for c in [cmd, *fillers, lost]}
    return dict(executions=len(delta), original_count=delta[cmd.cmd_id],
                conflicts_1001=2, replays_6005=2, dropped_ack_count=delta[lost.cmd_id])


async def late_delivery(a, relay, directory):
    rows = []
    for mode in ("relay", "queue", "ack"):
        cmd = a.command(**{"relay": {}, "queue": {"queue_ms": 1100}, "ack": {"ack_ms": 1700}}[mode])
        if mode == "relay":
            relay.delay_id = cmd.cmd_id
        late = a.control.calls.late
        pongs = a.control.pongs
        peer = a.metrics[1]
        start = now()
        result = await a.request(cmd)
        elapsed = (now() - start) * 1000
        at_return = counts(directory, A)[cmd.cmd_id]
        if mode == "queue":
            assert result.outcome == "REJECTED" and result.ack.error_code == 6005
            assert result.ack.reason == "TTL_EXPIRED"
        else:
            assert result.outcome == "TIMEOUT_UNKNOWN" and 1490 <= elapsed < 1700
            await until(lambda: a.control.calls.late > late, 1)
        final = counts(directory, A)[cmd.cmd_id]
        assert at_return == int(mode == "ack") and final == int(mode != "queue")
        received = a.control.pongs - pongs
        if mode == "relay":
            assert received >= 3 and a.metrics[1] > peer, "延迟注入影响了心跳"
        rows.append(dict(mode=mode, cmd_id=cmd.cmd_id, outcome=result.outcome, pongs=received,
                         ms=round(elapsed, 2), at_return=at_return, final=final))
    assert len(relay.delays) == 1 and relay.delays[0] >= 1690
    return rows


async def concurrent(nodes, directory):
    async def batch(node):
        calls = node.control.calls
        late = calls.late
        before = counts(directory, node.name)
        times, arrived = [], []
        commands = [node.command(ack_ms=1700 if i % 10 == 0 else (20-i)*6) for i in range(20)]

        async def one(i, cmd):
            start = now()
            result = await node.request(cmd)
            if i % 10 == 0:
                assert result.outcome == "TIMEOUT_UNKNOWN"
            else:
                assert result.outcome == "ACCEPTED" and result.ack.cmd_id == cmd.cmd_id
                arrived.append(i)
                times.append((now()-start)*1000)

        await asyncio.gather(*(one(i, cmd) for i, cmd in enumerate(commands)))
        await until(lambda: calls.late == late + 2, 1)
        assert arrived != sorted(arrived) and not calls.pending and not calls.mismatch
        assert counts(directory, node.name) - before == {cmd.cmd_id: 1 for cmd in commands}
        return times

    times = []
    for _ in range(10):
        for group in await asyncio.gather(*(batch(node) for node in nodes)):
            times.extend(group)
    return dict(requests=400, matched=stats(times), late=400-len(times), mismatch=0, pending=0)


async def identity(g, a, directory):
    async def refused(path, msg, reason="AUTH_FAILED"):
        async with connect(g.url + path, proxy=None) as ws:
            await ws.send(msg.model_dump_json())
            if path == "/ws/control":
                reply = Envelope.model_validate_json(await asyncio.wait_for(ws.recv(), 1))
                assert reply.msg_type == "ground.hello_ack" and reply.reply_to == msg.msg_id
                assert reply.payload["accepted"] is False and reply.payload["reason"] == reason
            try:
                await asyncio.wait_for(ws.recv(), 1)
            except ConnectionClosed as exc:
                assert exc.rcvd and exc.rcvd.code == 1008
                return
            raise AssertionError("错误身份被接受")

    def hello(token, sender, boot):
        data = Hello(**STATE.model_dump(), agent_id=A, device_token=token, device_id="dev-01",
                     source_type="sim", adapter_type="sim", agent_boot_id=boot,
                     last_ground_boot_id=g.boot, hardware_capabilities=[], installed_packages=[])
        return Envelope(sender=sender, target="ground", msg_type="agent.hello", payload=data.model_dump())

    old, stream, boot = a.control, a.stream, a.boot
    await refused("/ws/control", hello("invalid", A, uid("aboot")))
    await refused("/ws/control", hello(a.token, B, uid("aboot")))
    await refused("/ws/stream", Envelope(sender=A, target="ground", msg_type="stream.bind",
                                          payload={"link_session_id": uid("link")}))
    assert a.control is old and a.stream is stream and a.fresh
    assert (await a.request(a.command())).outcome == "ACCEPTED"
    a.process.terminate()
    a.process.join(2)
    await until(lambda: not a.control)
    launch(g.url, a, directory)
    await until(lambda: a.fresh and a.boot != boot)
    assert not a.conflict and (await a.request(a.command())).outcome == "ACCEPTED"
    await refused("/ws/control", hello(a.token, A, boot), "DUPLICATE_AGENT_CONFLICT")
    assert a.conflict and "DUPLICATE_AGENT_CONFLICT" in g.events
    blocked = a.command()
    assert (await a.request(blocked)).outcome == "NOT_SENT"
    assert not counts(directory, A)[blocked.cmd_id]
    return dict(invalid_rejected=3, restart=True, conflict_blocked=True)


async def faults(directory):
    relay = Relay()
    results = {}
    async with lab(directory, [A, B], relay) as g:
        a, b = g.nodes.values()
        for name, case, args in [
            ("freeze", freeze, (a, b)), ("E13", reconnect, (a, relay)),
            ("disconnect", disconnect, (a, directory)), ("dedup", idempotency, (a, directory)),
            ("E11", late_delivery, (a, relay, directory)), ("E19", concurrent, ([a,b], directory)),
            ("E18", identity, (g,a,directory))]:
            results[name] = await case(*args)
            assert b.connections == b.streams == 1 and b.fresh
            print(name, results[name], flush=True)
    return results
