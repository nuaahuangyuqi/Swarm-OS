"""E17 真实 IPC 消费端对照实验。故障注入只在 Ground 中转时发生。"""
import asyncio
import json
from time import monotonic as now

from websockets.asyncio.client import connect

from swarm_common import Envelope, uid
from swarm_comm.delivery import Inbox, receipt, PeerSender
from swarm_comm.route import Router
from .mock import A, B, RUN
from .pressure import events
from .restart import spawn, kill
from .run import lab, until
from .traffic import Trace


class TestRouter(Router):
    def __init__(self, nodes, trace):
        super().__init__(nodes, RUN)
        self.trace = trace
        self.cases = {}
        self.injected = set()
        self.sent = {}

    def route(self, source, msg, stream):
        key = msg.reply_to or msg.msg_id
        if msg.msg_type == "peer.msg":
            self.cases[key] = msg.payload["data"]["case"]
            assert self.sent.setdefault(key,msg.model_dump_json()) == msg.model_dump_json()
        case = self.cases[key]
        fault = case.split("-")[0]
        self.trace("route", case, msg.msg_type, key)
        if case == "both":
            self.trace("drop",case,msg.msg_type,key)
            return
        if case == "late-ack":
            # 首次回执跨过 1.5 秒边界，丢弃补发，确保只能靠原路由确认。
            if msg.msg_type == "peer.ack":
                self.trace("delay", case, msg.msg_type, key, 1530)
                asyncio.get_running_loop().call_later(1.53, super().route, source, msg, stream)
                return
            if key in self.injected:
                self.trace("drop", case, msg.msg_type, key)
                return
            self.injected.add(key)
        if case == "ack-retry" and msg.msg_type == "peer.msg" and key in self.injected:
            timer = self.expiry[msg.target, key]
            super().route(source, msg, stream)
            assert self.expiry[msg.target, key] is timer
            return
        if key not in self.injected:
            if (fault=="message" and msg.msg_type=="peer.msg") or (fault=="ack" and msg.msg_type=="peer.ack"):
                self.injected.add(key)
                self.trace("drop", case, msg.msg_type, key)
                return
            if fault=="twice":
                self.injected.add(key)
                self.trace("repeat", case, msg.msg_type, key)
                super().route(source, msg, stream)
        super().route(source, msg, stream)


def client(options):
    return connect(f"ws://127.0.0.1:{options['port'].value}", proxy=None, compression=None)


async def receiver(options, path):
    inbox = Inbox(capacity=1)
    log = Trace(path)
    async with client(options) as ws:
        await ws.send(options["ipc_key"])
        assert await ws.recv() == "READY"
        log("ready")
        async for raw in ws:
            msg = Envelope.model_validate_json(raw)
            assert msg.target == B and msg.run_id == RUN
            case = msg.payload["data"]["case"]
            status = inbox.accept(msg)
            log(case, msg.msg_id, status, inbox.queue.qsize())
            await ws.send(receipt(msg, status).model_dump_json())
            if case != "fill" and status == "queued":
                inbox.queue.get_nowait()


async def sender(options, path, exited):
    log = Trace(path)
    async with client(options) as ws:
        await ws.send(options["ipc_key"])
        assert await ws.recv() == "READY"
        sender = PeerSender(A,RUN,[A,B])

        async def read():
            async for raw in ws:
                sender.resolve(Envelope.model_validate_json(raw))

        async def send(name):
            msg = sender.packet(B,"RELIABLE",dict(case=name))
            start = now()
            result, reason, attempts = await sender.reliable(ws,msg,lambda: not ws.close_code,
                                retry_once=not name.endswith("-first"))
            log(name, msg.msg_id, reason, attempts, round(1000*(now()-start),2))

        reader = asyncio.create_task(read())
        try:
            for name in ("message-first","ack-first","message-retry","ack-retry","both"):
                await send(name)
            # 序号 6 首次丢失时，7、8 已经成功入队。
            await asyncio.gather(send("message-gap"),send("later1"),send("later2"))
            for name in ("late-ack","twice","fill","full"):
                await send(name)
            await until(exited.is_set)
            await send("exit")
        finally:
            reader.cancel()
            await asyncio.gather(reader,return_exceptions=True)


def window_cases():
    inbox = Inbox(capacity=1)
    origin = PeerSender(A,RUN,[A,B])
    def frame(seq):
        msg = origin.packet(B,"RELIABLE",dict(value=1))
        msg.payload.update(origin=A,peer_seq=seq)
        return msg.model_copy(update={"sender":"ground"})
    def accept(msg, status):
        assert inbox.accept(msg) == status
        if status=="queued":
            inbox.queue.get_nowait()
    first = frame(1)
    assert inbox.accept(first)=="queued"
    edge = frame(257)
    assert inbox.accept(edge)=="full"
    assert inbox.high[RUN,A,B]==1
    inbox.queue.get_nowait()
    accept(frame(258),"jump")
    assert inbox.high[RUN,A,B]==1
    accept(first,"duplicate")
    accept(edge,"queued")
    accept(first,"stale")
    inside = frame(2)
    accept(inside,"queued")
    accept(inside.model_copy(update={"msg_id":uid("msg")}),"conflict")
    changed = inside.model_copy(deep=True)
    changed.payload["data"]["value"]=3
    accept(changed,"conflict")
    for seq in range(3,257):
        accept(frame(seq),"queued")
    assert len(inbox.seen[RUN,A,B])==256
    accept(frame(258),"queued")
    accept(inside,"stale")
    return dict(window=256,jump="rejected",full_advanced=False,conflicts=2,evicted="stale")


def run_receiver(*args):
    asyncio.run(receiver(*args))


def run_sender(*args):
    asyncio.run(sender(*args))


async def e17(directory):
    from .run import SPAWN
    source_path, dest_path = directory/"sender.jsonl", directory/"receiver.jsonl"
    async with lab(directory, [A,B], pressure=True) as g:
        g.router = router = TestRouter(g.nodes, g.trace)
        exited = SPAWN.Event()
        dst = spawn(run_receiver, g.nodes[B].probe, dest_path)
        src = None
        try:
            await until(lambda: dest_path.exists() and dest_path.stat().st_size)
            src = spawn(run_sender, g.nodes[A].probe, source_path, exited)
            await until(lambda: source_path.exists() and len(events(source_path)) == 12, 19)
            kill(dst)
            await until(lambda: any(row[1]=="ipc_exit" for row in events(directory/(B+"-down.jsonl"))))
            exited.set()
            await until(lambda: not src.is_alive())
            src.join()
            assert src.exitcode == 0 and dst.exitcode != 0
            assert all(n.connections == 1 and n.fresh for n in g.nodes.values())
            assert len(router.injected) == 7 and not router.receipts and not router.expiry
            assert router.counts["receipt_expired"] == 1  # 仅 ack-first 无回执且禁用补发
            inbound = events(dest_path)
            results = {}
            for stamp, name, mid, status, attempts, elapsed in events(source_path):
                arrived = [r for r in inbound if r[1]==name and r[2]==mid]
                queued = [r[0] for r in arrived if r[3]=="queued"]
                if status in ("queued","duplicate"):
                    assert queued and queued[0] < stamp
                results[name] = {"status":status, "sends":attempts, "queued":len(queued),
                                 "deliveries":len(arrived), "ms":elapsed}
            expected = {"message-first":("TIMEOUT_UNKNOWN",1,0,0), "ack-first":("TIMEOUT_UNKNOWN",1,1,1),
                        "message-retry":("queued",2,1,1), "ack-retry":("queued",2,1,2),
                        "late-ack":("queued",2,1,1),
                        "twice":("queued",1,1,2), "fill":("queued",1,1,1),
                        "full":("full",1,0,1), "exit":("offline",1,0,0)}
            expected.update({"both":("TIMEOUT_UNKNOWN",2,0,0),"message-gap":("queued",2,1,1),
                             "later1":("queued",1,1,1),"later2":("queued",1,1,1)})
            order = [r[1] for r in inbound if r[1] in ("message-gap","later1","later2")]
            assert order[-1]=="message-gap" and len(order)==3
            actual = {k:(r["status"],r["sends"],r["queued"],r["deliveries"]) for k,r in results.items()}
            assert expected == actual, actual
            # 重复包线上仍只确认 ACCEPTED，去重事实由实际接收端日志核验。
            assert [r[3] for r in inbound if r[1] == "ack-retry"] == ["queued", "duplicate"]
            report = dict(cases=results, window=window_cases(), order=order, processes=[src.pid,dst.pid], pending=len(router.receipts))
        finally:
            if src:
                kill(src)
            kill(dst)
    report["broadcast"] = await broadcast_faults(directory/"broadcast")
    report["reconnect"] = await reconnect_faults(directory/"reconnect")
    return report


async def broadcast_faults(directory):
    """真实接收者 A 回执、B 入队后异常退出，C 启动前不可用，最后断开本地发送端。"""
    from .batch4 import C, GROUND, config, stop
    from .restart import recorded
    async with lab(directory,[A,B,C],interfaces=True) as g:
        rec = g.recovery
        rec.phase(RUN,"STARTING")
        for target in (A,B):
            assert (await rec.call(target,"run.start",config(RUN,"agent")))["status"]=="READY"
        await until(lambda: rec.running=={A,B})
        rec.phase(RUN,"RUNNING")
        local = rec.processes.local
        env = local.issue(RUN,GROUND)
        peer = PeerSender(GROUND,RUN,[A,B,C])
        async with connect(local.url,proxy=None) as ws:
            await ws.send(json.dumps(dict(host=GROUND,run=RUN,role=GROUND,token=env["SWARM_LOCAL_TOKEN"])))
            assert await ws.recv()=="READY"
            async def replies():
                async for raw in ws:
                    peer.resolve(Envelope.model_validate_json(raw))
            reader = asyncio.create_task(replies())
            try:
                task = asyncio.create_task(peer.broadcast(ws,dict(case="partial",exit_before_ack=B),
                        rec.running,lambda: rec.state.run==RUN and ws.close_code is None))
                await until(lambda: B not in rec.running and g.router.counts["ack"]==1)
                rec.phase(RUN,"FAILED")
                results = await task
                assert results[C].message == "offline"
                outcomes = {k:r.outcome for k,r in results.items()}
                assert outcomes == {A:"ACCEPTED",B:"TIMEOUT_UNKNOWN",C:"REJECTED"}
                assert [r[1] for r in g.router.forwarded]==[A,B]
                for host in (A,B):
                    assert len(recorded(directory,host+"-worker","inbox"))==1
            finally:
                reader.cancel()
                await asyncio.gather(reader,return_exceptions=True)
        closed = await peer.broadcast(ws,dict(case="closed"),[A],lambda: ws.close_code is None)
        assert closed[A].outcome=="NOT_SENT" and not peer.pending
        for target in (A,B):
            await rec.call(target,"run.stop",stop(RUN))
        return dict(partial=outcomes,offline=results[C].message,closed=closed[A].outcome, forwarded=len(g.router.forwarded))


async def reconnect_faults(directory):
    """接收方先真实入队，再丢掉 ACK，分别重建源端和目标端的 control。"""
    async with lab(directory,[A,B],pressure=True) as g:
        g.router = router = TestRouter(g.nodes,g.trace)
        dest = directory/"receiver.jsonl"
        proc = spawn(run_receiver,g.nodes[B].probe,dest)
        outcomes = {}
        try:
            await until(lambda: dest.exists() and dest.stat().st_size)
            async with client(g.nodes[A].probe) as ws:
                await ws.send(g.nodes[A].probe["ipc_key"])
                assert await ws.recv()=="READY"
                peer = PeerSender(A,RUN,[A,B])

                async def read():
                    async for raw in ws:
                        peer.resolve(Envelope.model_validate_json(raw))
                reader = asyncio.create_task(read())
                try:
                    for name in (A,B):
                        case = "ack-link-"+name
                        msg = peer.packet(B,"RELIABLE",dict(case=case))
                        task = asyncio.create_task(peer.reliable(ws,msg,lambda: ws.close_code is None))
                        await until(lambda: msg.msg_id in router.injected)
                        node = g.nodes[name]
                        link = node.control
                        await link.socket.close(1012)
                        await until(lambda: node.control is not link and node.fresh)
                        result, _, _ = await task
                        assert result.outcome=="TIMEOUT_UNKNOWN"
                        assert sum(r[1]==case for r in events(dest))==1
                        assert sum(r[2]==msg.msg_id for r in router.forwarded)==1
                        outcomes[name] = result.outcome
                finally:
                    reader.cancel()
                    await asyncio.gather(reader,return_exceptions=True)
            assert router.counts["link_changed"]==1
            assert any(r[1:3]==["local_reject","link_changed"] for r in events(directory/(A+"-down.jsonl")))
            return outcomes
        finally:
            kill(proc)
