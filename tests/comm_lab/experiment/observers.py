"""观察端验收。独立 TCP 转发进程停读一条连接，另一条继续接收。"""
import asyncio
import json
import socket
from time import monotonic as now, time_ns

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from .mock import A, B, RUN
from .pipe_tcp import TcpRelay
from .recovery import SERVICE
from .run import stats, until
from .traffic import Trace


def client(url, origin):
    return connect(url+"/ws/ui", origin=origin, compression=None, proxy=None, close_timeout=0.2,
                   max_size=12*1024*1024)


async def snapshot(ws, store):
    await ws.send(store.token)
    packet = json.loads(await asyncio.wait_for(ws.recv(), 1.5))
    assert packet["type"] == "ui.snapshot"
    return packet["data"]


async def access(g):
    store = g.recovery.store
    for origin, token in ((store.origin,"invalid"), ("http://invalid.local",store.token), (None,store.token)):
        async with client(g.url,origin) as ws:
            try:
                await ws.send(token)
                await asyncio.wait_for(ws.recv(),1)
            except ConnectionClosed:
                assert ws.close_code == 1008
            else:
                raise AssertionError("未鉴权的客户端收到数据")
    assert not store.clients


async def pressure(g, fast, received, batches, trace):
    store = g.recovery.store
    pipe = TcpRelay()
    async with pipe.start(g.url), client(pipe.url,store.origin) as slow:
        await snapshot(slow,store)
        server = next(ws for ws in store.clients if ws is not fast)
        transport = server.scope["transport"]
        sock = transport.get_extra_info("socket")
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8192)
        transport.set_write_buffer_limits(high=16384, low=4096)
        pipe.modes[3] = 1
        nodes = [g.nodes[A],g.nodes[B]]
        before = [(n.seq,n.control.pongs,n.missing) for n in nodes]
        times = []
        peak = 0
        batch_count = len(batches)

        async def commands():
            for _ in range(50):
                start = now()
                replies = await asyncio.gather(*(n.request(n.command()) for n in nodes))
                assert all(ack.outcome == "ACCEPTED" for ack in replies)
                times.append(1000*(now()-start))
                await asyncio.sleep(0.04)

        async def flood():
            nonlocal peak
            for index in range(0,540,10):
                nodes[0].control.send("test.events",dict(start=index,end=index+10,size=8192),run_id=RUN)
                for _ in range(5):
                    await asyncio.sleep(0.006)
                    peak = max(peak,transport.get_write_buffer_size())
            await until(lambda: len(received)==540 and server not in store.clients)

        try:
            await asyncio.gather(flood(),commands())
        finally:
            pipe.modes[3] = 0
        assert peak >= 16384, peak
        assert len(store.dropped)==1 and fast in store.clients
        assert received == list(range(540))
        recent = [x["detail"]["index"] for x in store.recent_events]
        assert recent == list(range(40,540))
        assert len(batches) - batch_count >= 10
        progress = {}
        for n,(seq,pongs,missing) in zip(nodes,before):
            assert n.seq > seq+30 and n.control.pongs > pongs+2 and n.missing==missing
            progress[n.name] = dict(samples=n.seq-seq, pongs=n.control.pongs-pongs)
        trace("slow",peak,store.dropped,progress)
        return dict(peak_bytes=peak, dropped=store.dropped, events=len(received),
                    recent=[len(recent),recent[0],recent[-1]], progress=progress,
                    batches=len(batches)-batch_count, dual_rpc_ms=stats(times))


async def observe(g, directory, service_test):
    store = g.recovery.store
    await access(g)
    trace = Trace(directory/"ui.jsonl")
    received, batches, losses, age = [], [], [], []
    async with client(g.url,store.origin) as ws:
        start = now()
        initial = await snapshot(ws,store)
        first_ms = round((now()-start)*1000,3)
        assert set(initial["agents"]) == set(g.nodes)
        assert initial["current_main_run"]["run_id"] == RUN and initial["current_main_run"]["status"] == "RUNNING"
        assert set(initial["active_services"]) == {SERVICE} and initial["recent_events"]
        assert all(v["state"]["active_run_id"]==RUN for v in initial["agents"].values())
        trace("snapshot",first_ms,sorted(initial["agents"]),initial["current_main_run"],list(initial["active_services"]))
        fast = next(iter(store.clients))

        async def read():
            async for raw in ws:
                frame = json.loads(raw)
                p = frame["data"]
                t = now()
                if frame["type"] == "ui.telemetry_batch":
                    assert set(p)==set(g.nodes)
                    for item in p.values():
                        assert item["flight_mode"] == "MOCK" and "flight_health" in item
                        assert item["rtt_ms"] is not None
                    batches.append(t)
                    trace("batch", frame["ts_ms"], p[A]["rel_alt_m"], p[B]["rel_alt_m"])
                else:
                    assert frame["type"]=="ui.event"
                    delay = time_ns()/1e6 - p["timestamp_ms"]
                    trace("event",p["code"],(p["detail"] or {}).get("index"),round(delay,3))
                    if p["code"]=="CAPABILITY_LOST":
                        losses.append((t,delay))
                    if p["code"]=="MOCK":
                        received.append(p["detail"]["index"])
                        age.append(delay)

        reader = asyncio.create_task(read())
        try:
            await until(lambda: len(batches)>=2)
            service = await service_test(g,directory)
            await until(lambda: losses)
            await until(lambda: len(batches)>=5)
            critical = losses[0]
            assert critical[0] < next(t for t in batches if t>critical[0]-critical[1]/1000)
            assert critical[1] < 100
            slow = await pressure(g,fast,received,batches,trace)
            await until(lambda: len(batches)>=105, 16)
            assert not reader.done()
            durations = [(b-a)*1000 for a,b in zip(batches,batches[1:])]
            rate = len(durations)/(batches[-1]-batches[0])
            assert 5<=rate<=10 and max(durations)<200
            async with client(g.url,store.origin) as fresh:
                snap = await snapshot(fresh,store)
                assert [x["detail"]["index"] for x in snap["recent_events"]] == list(range(40,540))
                assert not snap["active_services"]
            ui = dict(denied=3,snapshot_ms=first_ms,critical_ms=round(critical[1],3),
                      hz=round(rate,3),interval_ms=stats(durations), event_ms=stats(age),slow=slow)
            return service,ui
        finally:
            reader.cancel()
            await asyncio.gather(reader,return_exceptions=True)
            trace.file.close()
