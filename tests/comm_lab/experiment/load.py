"""E20 业务负载。IPC 发送端 B → Ground → A 等目标 → IPC 消费进程。"""
import asyncio
from collections import Counter
from contextlib import asynccontextmanager
from time import monotonic as now

from websockets.asyncio.client import connect

from swarm_common import Envelope
from swarm_comm.channel import Channel
from .mock import A, B, RUN
from .pipe_tcp import TcpRelay
from .pressure import events, urgent, send_urgent
from .run import SPAWN, lab, stats, until
from .traffic import run_consumer

BEST, REL = "BEST_EFFORT", "RELIABLE"
NAMES = [f"agt-sim{i:02}" for i in range(1, 7)]


def packet(delivery, size, dest=A, seq=1, source=B):
    msg = Envelope(sender=source, target=dest, run_id=RUN, msg_type="peer.msg",
                   payload={"delivery": delivery, "topic": "mock", "data": {"text": ""}})
    if delivery == REL:
        msg.payload["peer_seq"] = seq
    # 关闭压缩，按序列化后的实际长度设置测试帧大小。
    msg.payload["data"]["text"] = "X" * (size - len(msg.model_dump_json().encode()))
    return msg


def queue_limits():
    # 额外单测队列边界，正常压测可能先触发速率限制。
    rows = []
    for size, expected in [(1024, 100), (16384, 32)]:
        ch = Channel("ground", A, None, lambda *_: None, stream=True)
        frame = packet(BEST, size)
        for _ in range(expected):
            assert ch.put(frame)
        assert not ch.put(frame)
        rows.append((len(ch.peers), ch.peer_bytes))
    return rows


@asynccontextmanager
async def endpoints(g, directory):
    procs = []
    try:
        for name, node in g.nodes.items():
            if name == B:
                continue
            path = directory / (name + "-ipc.jsonl")
            proc = SPAWN.Process(target=run_consumer, args=(node.probe, name, path))
            proc.start()
            procs.append(proc)
            await until(lambda: path.exists() and path.stat().st_size)
        sender = g.nodes[B].probe
        async with connect(f"ws://127.0.0.1:{sender['port'].value}", proxy=None, compression=None) as ws:
            await ws.send(sender["ipc_key"])
            assert await ws.recv() == "READY"
            yield ws
            assert all(p.is_alive() for p in procs)
    finally:
        for proc in procs:
            proc.terminate()
            proc.join(2)


async def priority_sample(a, seconds):
    start = now()
    values, heartbeats = [], []
    pongs = a.control.pongs
    for i in range(seconds * 25):
        values.append(await send_urgent(a, urgent(a)))
        if a.control.pongs != pongs:
            pongs = a.control.pongs
            heartbeats.append(a.control.last_rtt_ms)
        await asyncio.sleep(max(0, start+(i+1)/25-now()))
    assert len(heartbeats) >= seconds and len(values) >= 100
    return stats(values), stats(heartbeats)


async def traffic(ws, delivery, size, rate, seconds, target):
    start = now()
    ids = set()
    for i in range(seconds * rate):
        if delivery == REL:
            ws.seq = getattr(ws,"seq",0) + 1
        msg = packet(delivery, size, target, getattr(ws,"seq",1))
        ids.add(msg.msg_id)
        await ws.send(msg.model_dump_json())
        await asyncio.sleep(max(0, start+(i+1)/rate-now()))
    return ids


async def trial(g, ws, directory, delivery, size, rate, seconds, target=A):
    router = g.router
    await asyncio.sleep(1.1)
    initial = len(router.forwarded)
    before = router.counts.copy()
    a = g.nodes[A]
    start = now()
    sample_index = len(a.samples)

    async def replies():
        seen = {}
        if delivery == REL:
            async with asyncio.timeout(seconds + 4):
                for _ in range(rate * seconds):
                    ack = Envelope.model_validate_json(await ws.recv())
                    assert ack.msg_type == "peer.ack" and ack.reply_to not in seen
                    assert ack.payload["msg_id"] == ack.reply_to and ack.payload["peer_seq"] >= 1
                    if ack.payload["status"] == "REJECTED":
                        assert ack.payload["reason"] in ("conflict", "full", "offline")
                    seen[ack.reply_to] = ack.payload["status"] == "ACCEPTED"
        return seen

    ids, (priority, heartbeats), returned = await asyncio.gather(
        traffic(ws, delivery, size, rate, seconds, target),
        priority_sample(a, seconds), replies())
    times = a.samples[sample_index:]
    await asyncio.sleep(0.35)
    delta = router.counts - before
    local = Counter(r[2] for r in events(directory/(B+"-down.jsonl"),start) if r[1]=="local_reject")
    delta.update(local)
    expected = Counter((name, mid) for _, name, mid, _ in router.forwarded[initial:])
    actual = Counter((name, row[2]) for name in NAMES if name != B
                     for row in events(directory / (name + "-ipc.jsonl"), start))
    assert expected == actual, (len(expected), len(actual))
    if delivery == REL:
        assert set(returned) == ids and not router.receipts
        assert {mid for mid, accepted in returned.items() if accepted} == {mid for _, mid in actual}
    # 节点限流按原始消息数计，全局预算按广播展开后的实际接收份数计。
    rejected = delta["rate"] + delta["bytes"] + delta["oversize"]
    copies = len(g.nodes)-1 if target == "broadcast" else 1
    assert (len(ids) - rejected) * copies == delta["forwarded"] + delta["global"], delta
    assert all(n.connections == n.streams == 1 and n.fresh for n in g.nodes.values())
    return dict(offered=len(ids), consumed=sum(actual.values()), counters=dict(delta),local=dict(local),
                priority_ms=priority, heartbeat_ms=heartbeats,
                telemetry_ms=stats([(t-s)*1000 for s, t in zip(times, times[1:])]))


async def stop_control(directory, requested, count=8):
    """在中转入口按多个来源注入合规 P3 流量。下行经过真实 TCP、IPC、接收队列。"""
    pipe = TcpRelay()
    sources = [f"agt-sim{i:02}" for i in range(2,2+count)]
    async with lab(directory,[A,*sources],pipe,pressure=True,sndbuf=requested) as g:
        a = g.nodes[A]
        path = directory / (A+"-up.jsonl")
        ipc = directory / (A+"-ipc.jsonl")
        proc = SPAWN.Process(target=run_consumer,args=(a.probe,A,ipc))
        proc.start()
        try:
            await until(lambda: ipc.exists() and ipc.stat().st_size)
            await asyncio.sleep(0.55)
            before = a.control.pongs
            start = now()
            pipe.modes[3] = 1
            try:
                for seq in range(1,9):
                    for source in sources:
                        g.router.route(g.nodes[source],packet(REL,7900,A,seq,source),False)
                    until_next = now()+0.26
                    while not a.control.paused and now()<until_next:
                        await asyncio.sleep(0.002)
                    if a.control.paused:
                        break
                triggered = a.control.paused
                sent = len(g.router.forwarded)
                for source in sources:
                    g.router.route(g.nodes[source],packet(REL,700,A,seq+1,source),False)
                waiting = len(a.control.peers)
                assert waiting >= 1 and len(g.router.forwarded) > sent
                probe = asyncio.create_task(send_urgent(a,urgent(a)))
                await asyncio.sleep(0.005)
                if triggered and a.control.paused:
                    assert len(a.control.peers) == waiting
                await asyncio.sleep(0.245)
            finally:
                pipe.modes[3] = 0
            duration = await probe
            await until(lambda: not a.control.paused and not a.control.peers)
            await until(lambda: sum(r[1]=="consumed" for r in events(ipc)) == len(g.router.forwarded))
            await until(lambda: not g.router.receipts and a.control.pongs>before)
            assert a.connections == 1 and a.fresh
            samples = [await send_urgent(a, urgent(a)) for _ in range(100)]
            logs = events(path)
            options = [r[3:] for r in logs if r[1:3]==["socket","control"]]
            assert len(options)==1 and options[0][0]
            high = [r for r in logs if r[1]=="control.high"]
            if triggered:
                assert high and any(r[1]=="control.drained" for r in logs)
            return dict(requested=requested, nodelay=options[0][0], sndbuf=options[0][1],
                        triggered=triggered, high_count=len(high), queued=waiting if triggered else 0, recovery=stats(samples),
                        urgent_ms=round(duration,3), frames=len(g.router.forwarded),
                        pongs=a.control.pongs-before, seconds=round(now()-start,3),
                        peak_bytes=max((r[3] for r in logs if r[1].startswith("control.")),default=None),
                        reconnects=a.connections-1,counters=dict(g.router.counts))
        finally:
            proc.terminate()
            proc.join(2)


async def e20(directory):
    rows = {"queue_bounds":queue_limits()}
    for label, size in [("default",None),("8k",8192),("16k",16384),("32k",32768)]:
        rows[label] = await stop_control(directory/label,size)
        print(label, rows[label],flush=True)
    for label,size in (("8k",8192),("16k",16384),("32k",32768)):
        if not rows[label]["triggered"]:
            extra = await stop_control(directory/(label+"-extra"),size,count=12)
            rows[label+"_extra"] = extra
            assert extra["triggered"], "增强组未触发背压"
    path = directory/"traffic"
    async with lab(path,NAMES,pressure=True) as g, endpoints(g,path) as ws:
        cases = [("baseline",BEST,1024,10,5,A),
                 ("best_rate",BEST,1024,100,4,A),
                 ("rel_rate",REL,1024,30,4,A),
                 ("best_bytes",BEST,16384,30,4,A),
                 ("rel_bytes",REL,7200,9,4,A),
                 ("rel_oversize",REL,8193,1,4,A),
                 ("best_oversize",BEST,65537,1,4,A),
                 ("global",BEST,16000,15,4,"broadcast")]
        for name,*args in cases:
            row = await trial(g,ws,path,*args)
            rows[name] = row
            print(name,row,flush=True)
            if name!="baseline":
                assert row["counters"][name.split("_")[-1]] > 0
        source, rel = g.router.source[B],g.router.reliable[B]
        rows["peak"] = [source.peak_count,source.peak,rel.peak_count,rel.peak,g.router.total.peak]
        assert source.peak_count <= 50 and source.peak <= 262144 and g.router.total.peak <= 1048576
        assert rel.peak_count <= 10 and rel.peak <= 32768
    return rows
