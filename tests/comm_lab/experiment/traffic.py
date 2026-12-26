"""第二批实验的流量记录、帧年龄观测及本机 IPC。"""
import asyncio
import json
from contextlib import asynccontextmanager
from time import monotonic

from swarm_comm.transport import stamp_freshness, check_freshness
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from swarm_common import Envelope
from .mock import RUN
from swarm_comm.delivery import Inbox, receipt, local_refusal


class Trace:
    def __init__(self, path):
        self.file = path.open("a", buffering=1)

    def __call__(self, event, *values):
        print(json.dumps([monotonic(), event, *values]), file=self.file)


def stamp(data, control, generated, padding=None):
    stamp_freshness(data, control, generated)
    if padding is not None:
        data["_probe"] = [generated, "." * padding]


def usable(msg, control, trace=None):
    data = msg.payload
    probe = data.pop("_probe", None)

    def observe(event, msg_id, ok, bound, local_ms, received):
        if trace and probe:
            raw = control.age_bound(data.get("echo_ping_id"), 0, received, margin_ms=0)
            trace("sample", data.get("sample_seq", data.get("seq")),
                  round((received-probe[0])*1000, 3), ok, raw is not None and raw <= 800,
                  bound, local_ms)

    return check_freshness(msg, control, trace=observe)


class LocalPeer:
    """Agent 的本机 WS 端点。只有远端消费进程真正入队才会生成交付回执。"""
    def __init__(self, options, agent):
        self.options, self.agent = options, agent
        self.client = None
        self.connected = False

    @asynccontextmanager
    async def listen(self):
        async with serve(self.handle, "127.0.0.1", 0, compression=None) as server:
            self.options["port"].value = server.sockets[0].getsockname()[1]
            yield

    async def handle(self, ws):
        if await ws.recv() != self.options["ipc_key"] or self.connected:
            await ws.close(1008)
            return
        self.client, self.connected = ws, True
        await ws.send("READY")
        try:
            async for raw in ws:
                msg = Envelope.model_validate_json(raw)
                if msg.sender != self.agent.name or msg.run_id != RUN:
                    await ws.close(1008)
                    return
                reason = self.agent.uplink.send(msg,self.agent.control,self.agent.stream_channel)
                if reason:
                    self.agent.trace("local_reject",reason,msg.msg_id)
                    if msg.payload.get("delivery")=="RELIABLE":
                        await ws.send(local_refusal(msg,reason).model_dump_json())
        except ConnectionClosed:
            return
        finally:
            self.client = None
            self.agent.trace("ipc_exit")

    async def deliver(self, msg):
        if self.client:
            try:
                await self.client.send(msg.model_dump_json())
                return
            except ConnectionClosed:
                self.client = None
        if msg.msg_type == "peer.msg" and msg.payload["delivery"] == "RELIABLE":
            self.agent.control.put(receipt(msg, "offline"))


async def consume(options, name, path):
    inbox = Inbox()
    trace = Trace(path)

    async def drain():
        while True:
            msg = await inbox.queue.get()
            trace("consumed", msg.msg_id)

    async with connect(f"ws://127.0.0.1:{options['port'].value}", proxy=None, compression=None) as ws:
        await ws.send(options["ipc_key"])
        assert await ws.recv() == "READY"
        trace("ready")
        worker = asyncio.create_task(drain())
        try:
            async for raw in ws:
                msg = Envelope.model_validate_json(raw)
                assert msg.target == name and msg.run_id == RUN
                if msg.msg_type == "peer.ack":
                    continue
                if msg.payload["delivery"] == "RELIABLE":
                    status = inbox.accept(msg)
                    await ws.send(receipt(msg, status).model_dump_json())
                elif not inbox.queue.full():
                    inbox.queue.put_nowait(msg)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


def run_consumer(*args):
    asyncio.run(consume(*args))
