"""第二批 E12 和 E21。每一轮创建独立的 Ground、Agent 和 TCP 中转进程。"""
import asyncio
import json
import platform
import time
from pathlib import Path
from time import monotonic as now

from swarm_common import Envelope, Emergency, uid
from .mock import A, B, RUN
from .pipe_tcp import TcpRelay
from .run import lab, stats, until


def events(path, start=0):
    with path.open() as f:
        rows = [json.loads(line) for line in f if line.endswith("\n")]
    return [r for r in rows if r[0] >= start]


def urgent(node, **changes):
    node.emergency_seq = getattr(node, "emergency_seq", 0) + 1
    fields = dict(scope="TASK", context_epoch=node.epoch, cmd_id=uid("cmd"), action="hold", emergency_seq=node.emergency_seq,
                  expected_boot_id=node.boot, target_run_id=RUN, link_session_id=node.control.conn_id)
    payload = Emergency(**(fields | changes))
    return Envelope(sender="ground", target=node.name, msg_type="control.emergency",
                    payload=payload.model_dump())


async def send_urgent(node, msg, expected="accepted"):
    start = now()
    result = await node.control.calls.request(msg, node.control)
    ms = (now() - start) * 1000
    assert result.ack and result.ack.message == expected, (result, expected, msg.msg_id)
    reason = {"epoch":"CONTEXT_EPOCH_MISMATCH", "sequence":"STALE_SEQUENCE", "ttl":"TTL_EXPIRED"}
    if expected in reason:
        assert result.ack.error_code == 6005 and result.ack.reason == reason[expected]
    assert (result.outcome == "ACCEPTED") == (expected == "accepted")
    return ms


async def e21(directory):
    from .batch4 import config, stop
    from .restart import R2, recorded
    from .run import counts
    from swarm_common import Ack
    async with lab(directory, [A,B], interfaces=True) as ground:
        a = ground.nodes[A]
        rec = ground.recovery
        path = directory / (A + "-down.jsonl")
        epochs = [a.epoch]

        async def change(run, start):
            kind, payload = ("run.start",config(run,None)) if start else ("run.stop",stop(run))
            ack = await rec.call(A,kind,payload)
            assert ack["context_epoch"] == a.epoch
            epochs.append(a.epoch)
            return ack

        rec.phase(RUN,"STARTING")
        first = await change(RUN, True)
        await change(RUN, True)
        rec.phase(RUN,"RUNNING")
        old, link = urgent(a), a.control
        await link.socket.close(1012)
        await until(lambda: a.control and a.control is not link and a.fresh and a.stream)
        assert a.epoch == 2
        await send_urgent(a, old, "link")
        await send_urgent(a, urgent(a, expected_boot_id=uid("aboot")), "boot")
        good = urgent(a)
        await send_urgent(a, good)
        await send_urgent(a, good.model_copy(update={"msg_id":uid("msg")}), "sequence")
        await send_urgent(a, urgent(a, ttl_ms=80, reason="test-queue"), "ttl")
        await send_urgent(a, urgent(a,target_run_id=R2), "run")
        bound = urgent(a)
        device = urgent(a,scope="DEVICE",target_run_id=None)
        current = a.control
        queued = urgent(a,scope="DEVICE",target_run_id=None,reason="test-queue")
        job = asyncio.create_task(send_urgent(a,queued,"epoch"))
        cmd = a.command(queue_ms=200)
        work = asyncio.create_task(a.request(cmd))
        await until(lambda: sum(r[1]=="waiting" and r[2] in (queued.payload["cmd_id"],cmd.cmd_id)
                              for r in events(path)) == 2)
        await change(RUN,False)
        await change(RUN,False)
        rec.phase(RUN,"STOPPED")
        idle = urgent(a,scope="DEVICE",target_run_id=None)
        rec.phase(R2,"STARTING")
        await change(R2,True)
        rec.phase(R2,"RUNNING")
        assert epochs == [1,2,2,3,3,4]
        await job
        assert (await work).ack.error_code == 6001 and not counts(directory,A)
        await send_urgent(a,bound,"epoch")
        await send_urgent(a,device,"epoch")
        await send_urgent(a,idle,"epoch")
        await send_urgent(a,urgent(a,target_run_id=R2))
        await send_urgent(a,urgent(a,scope="DEVICE",target_run_id=None))
        current.send("test.old_ack",first,run_id=RUN)
        await until(lambda: recorded(directory,"ground","start_ack"))
        assert a.epoch == 4 and a.control is current
        from .mock import stream
        stale = a.stream.send("control.stream",stream(99999,2) | {"run_id": R2},run_id=R2)
        await until(lambda: any(r[1:]==["stream.context_reject", stale.msg_id] for r in events(path)))
        valid = a.command().model_copy(update={"run_id":R2})
        assert (await a.request(valid)).outcome == "ACCEPTED"
        replay = valid.model_copy(update={"context_epoch":2})
        ack = (await a.request(replay)).ack
        assert ack.reason=="CONTEXT_EPOCH_MISMATCH" and ack.error_code==6005
        assert "reason" not in ack.wire(supports_reason=False)
        assert Ack.model_validate(ack.wire(supports_reason=False)).reason is None
        assert sum(counts(directory,A).values()) == 1
        await change(R2,False)
        return dict(epochs=epochs, control_reconnect_epoch=2, late_ack_epoch=4,
                    previous_task="rejected", device_old="rejected", idle_old="rejected",
                    stale_stream="rejected", queued_rechecked=2, stale_replay=ack.reason,
                    outcomes=[r[-1] for r in events(path) if r[1]=="urgent"])


async def stream_case(directory, a, b, pipe, direction, mode):
    up = direction == 0
    source = directory / (A + ("-down.jsonl" if up else "-up.jsonl"))
    sink = directory / (A + ("-up.jsonl" if up else "-down.jsonl"))
    a.probe["padding"].value = 0 if mode == "slow" else 8192
    await asyncio.sleep(0.6)
    start = now()
    initial = a.stream
    before, pongs = b.seq, a.control.pongs
    trigger = None
    times = []

    async def measure():
        while True:
            times.append(await send_urgent(a, urgent(a)))
            await asyncio.sleep(0.05)

    worker = asyncio.create_task(measure())
    try:
        pipe.modes[direction] = {"base": 0, "short": 1, "long": 1, "slow": 2}[mode]
        if mode in ("short", "long"):
            trigger = "stream.high" if mode == "short" else "stream.abort"
            await until(lambda: any(r[1] == trigger for r in events(source, start)), 4)
            if mode == "short":
                await asyncio.sleep(0.25)
        else:
            await asyncio.sleep(2 if mode == "slow" else 1.2)
        pipe.modes[direction] = 0
        released = now()
        if mode == "long":
            await until(lambda: a.stream and a.stream is not initial, 6)
        await until(lambda: any(r[1] == "sample" and r[4] and r[0]-r[3]/1000 > released
                               for r in events(sink, released)), 5)
        await asyncio.sleep(0.35)
    finally:
        pipe.modes[direction] = 0
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
        if not worker.cancelled():
            worker.result()

    buffer = [r for r in events(source, start) if r[1].startswith("stream.")]
    frames = [r for r in events(sink, start) if r[1] == "sample"]
    valid = [r for r in frames if r[4]]
    first_new = next(r for r in valid if r[0]-r[3]/1000 > released)
    recovery = (first_new[0]-released)*1000
    old = [r for r in frames if r[3] > 800]
    stale_used = sum(r[4] for r in old)
    assert not stale_used and valid and b.fresh and b.seq > before and a.control.pongs > pongs
    assert a.connections == b.connections == b.streams == 1
    assert all(r[-1] <= 1 for r in buffer)
    if mode == "short":
        assert any(r[1] == "stream.drained" and r[4] >= 200 for r in buffer) and a.stream is initial, buffer
    if mode == "long":
        assert any(r[1] == "stream.abort" and r[4] >= 1000 for r in buffer)
    if mode == "slow":
        assert old, "没有造成陈旧帧，不计通过"
    fresh = [r for r in frames if r[3] <= 800]
    held = False
    if not up and any(not r[4] for r in frames):
        await until(lambda: a.sync.control_state=="HOLDING")
        records = events(sink,start)
        last = next(r[3] for r in records if r[1]=="hold")
        retained = [r[3] for r in records if r[1]=="held"]
        assert retained and all(seq==last for seq in retained)
        a.control.send("test.resume", dict(context_epoch=a.epoch), run_id=RUN)
        await until(lambda: a.sync.control_state=="ACTIVE" and any(
            r[1]=="resumed" and r[3]==last for r in events(sink,start)))
        await until(lambda: a.metrics[0] > last)
        held = True
    return dict(hold_until_resume=held, fresh=len(fresh), fresh_blocked=sum(not r[4] for r in fresh),
                bare_blocked=sum(not r[5] for r in fresh), bare_missed=sum(r[5] for r in old),
                pressure=buffer, frames=len(frames), oldest_ms=max(r[3] for r in frames),
                suppressed=len(frames)-len(valid), older_than_800ms=len(old), stale_used=stale_used,
                rebound=a.stream is not initial, recovery_ms=round(recovery, 2),
                urgent=stats(times), b_frames=b.seq-before, pongs=a.control.pongs-pongs)


async def e12(directory):
    pipe = TcpRelay()
    results = {}
    async with lab(directory, [A, B], pipe, pressure=True) as g:
        a, b = g.nodes.values()
        await asyncio.sleep(1)
        for direction, name in enumerate(["up", "down"]):
            for mode in ("base", "short", "long", "slow"):
                label = name + "_" + mode
                row = await stream_case(directory, a, b, pipe, direction, mode)
                results[label] = row
                print(label, row, flush=True)
    return results


def queue_checks():
    from swarm_comm.channel import Channel
    from swarm_comm.route import Uplink
    from swarm_common import Ack
    from .load import BEST, REL, packet
    from .traffic import usable
    from pydantic import ValidationError

    ch = Channel("ground",A,None,lambda *_:None)
    def frame(kind):
        return Envelope(sender="ground",target=A,msg_type=kind,payload={})
    kinds = ["control.emergency", "sys.pong", "peer.ack", "peer.msg"]
    for kind in reversed(kinds):
        assert ch.put(frame(kind))
    assert [ch.pop_next().msg_type for _ in range(4)] == kinds
    for _ in range(100):
        assert ch.put(frame("peer.ack"))
    assert not ch.put(frame("peer.ack"))
    for _ in range(50):
        ch.put(frame("sys.pong"))
    ch.put(frame("peer.msg"))
    ch.pause_peers(True)
    assert all(ch.pop_next().msg_type!="peer.msg" for _ in range(20))
    ch.pause_peers(False)
    rank = next(i for i in range(1,25) if ch.pop_next().msg_type=="peer.msg")
    assert rank == 17
    ch.close()

    # P2 和 P3 同时等待时，第 17 次先服务 P2，P3 已经等了 17 次。
    waits = [15, 16, 17]
    for count in waits:
        ch = Channel("ground", A, None, lambda *_: None)
        ch.put(frame("peer.msg"))
        ch.put(frame("peer.ack"))
        for _ in range(20):
            ch.put(frame("sys.pong"))
        for _ in range(count):
            assert ch.pop_next().msg_type != "peer.msg"
        assert ch.waits[3] == count
        for kind in ("control.emergency", "control.emergency_ack"):
            ch.put(frame(kind))
            assert ch.pop_next().msg_type == kind
        assert ch.waits[3] == count
        assert any(ch.pop_next().msg_type == "peer.msg" for _ in range(3))
        ch.close()

    up = Uplink()
    control = Channel(A,"ground",None,lambda *_:None)
    stream = Channel(A,"ground",None,lambda *_:None,stream=True)
    for i in range(10):
        assert up.send(packet(REL,1024,seq=i+1),control,stream) is None
    assert up.send(packet(REL,1024,seq=11),control,stream)=="rate"
    assert up.send(packet(BEST,1024),control,stream) is None
    assert up.send(packet(REL,8193,seq=12),control,stream)=="oversize"
    assert up.send(packet(BEST,65537),control,stream)=="oversize"
    control.recent_ping_ids.append(("here",now()))
    check = frame("agent.telemetry")
    check.payload.update(echo_ping_id="old",echo_age_ms=0)
    assert not usable(check,control)
    check.payload.update(echo_ping_id="here",echo_age_ms=-1)
    assert not usable(check,control)
    check.payload["echo_age_ms"] = 0
    check._arrived = now()-0.11
    assert not usable(check,control)
    ack = Ack(cmd_id=uid("cmd"),status="ACCEPTED")
    assert "reason" not in ack.wire()
    try:
        Ack.model_validate(ack.wire() | {"unexpected":True})
    except ValidationError:
        pass
    else:
        raise AssertionError("回执接受了未知字段")
    return dict(priority=kinds, ack_cap=100, p3_rank=rank, p0_first_at_p3_waits=waits, independent=True,
                invalid_echo_rejected=2, queued_stale_rejected=True, strict_ack=True)


async def queue_order(directory):
    """只暂停写协程。先排入普通消息，再排优先消息，核对接收端处理时刻。"""
    async with lab(directory, [A], pressure=True) as ground:
        node = ground.nodes[A]
        node.control.writable.clear()
        commands = [node.command() for _ in range(50)]
        jobs = [asyncio.create_task(node.request(cmd)) for cmd in commands]
        await until(lambda: node.control.queue.qsize() >= len(commands))
        last = urgent(node)
        priority = asyncio.create_task(send_urgent(node, last))
        await until(lambda: len(node.control.urgent) == 1)
        node.control.writable.set()
        elapsed = await priority
        replies = await asyncio.gather(*jobs)
        assert all(r.outcome == "ACCEPTED" for r in replies)
        stamp = next(row[0] for row in events(directory / (A+"-down.jsonl"))
                     if row[1] == "urgent" and row[2] == last.payload["cmd_id"])
        times = [int(row.split(",")[0])/1e9 for row in (directory/(A+".csv")).read_text().splitlines()
                 if ",count," in row]
        assert len(times) == len(commands) and stamp < min(times)
        return {"checks":queue_checks(),"enqueued_rank":len(commands)+1, "handled_rank":1,
                "normal_received":len(times), "urgent_ms_including_pause":round(elapsed, 2)}


async def run(group, trials):
    output = Path("results") / (time.strftime("%Y%m%d-%H%M%S") + "-" + group)
    print(output, flush=True)
    report = dict(machine=platform.platform(), group=group, trials=[])
    for i in range(trials):
        directory = output / str(i+1)
        if group == "e20":
            from .load import e20
            row = await e20(directory)
        else:
            row = await {"e12": e12, "e21": e21, "order": queue_order}[group](directory)
        report["trials"].append(row)
        (output / "summary.json").write_text(json.dumps(report, indent=2))
        print(group, i+1, "DONE", row if group == "e21" else "", flush=True)
