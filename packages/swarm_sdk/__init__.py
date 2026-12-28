"""每个算法进程对应一个本机连接，只有读协程接收 WebSocket 消息。"""
import asyncio
import json
import os
from collections import Counter

from pydantic import Field
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from swarm_common import Ack, Envelope, Sample, Wire, uid
from swarm_common.models import RunResult
from .ctx import RunContext


class Activated(Wire):
    run_id: str
    context_epoch: int | None = Field(default=None, ge=1)
    started_at_ms: int | None = None


class SwarmSDK:
    def __init__(self, auto_wait: bool = True):
        self.token = os.environ.pop("SWARM_LOCAL_TOKEN")
        self.endpoint = os.environ["SWARM_LOCAL_ENDPOINT"]
        self.ctx = RunContext.from_env()
        self.host, self.run_id, self.role = self.ctx.host, self.ctx.run_id, self.ctx.role
        self.peers = list(self.ctx.peers)
        self.inputs = self.ctx.inputs.model_dump()
        self.auto_wait = auto_wait
        self.ready = False
        self.activated = asyncio.Event()
        self.stop_event = asyncio.Event()
        self.reader = None
        self.pending = {}
        self.messages = asyncio.Queue()
        self.peer_seq = Counter()

    async def __aenter__(self):
        self.ws = await connect(self.endpoint, proxy=None, compression=None)
        try:
            await self.ws.send(json.dumps(dict(host=self.host, run=self.run_id, role=self.role, token=self.token)))
            if await asyncio.wait_for(self.ws.recv(), 2) != "READY":
                raise ConnectionError("IPC 握手失败")
            self.reader = asyncio.create_task(self._read())
            if self.auto_wait:
                await self.signal_ready()
                if self.ctx.kind == "main_task":
                    await self.wait_activated()
        except BaseException:
            await self.ws.close()
            if self.reader:
                await self.reader
            raise
        return self

    @property
    def is_stopping(self):
        return self.stop_event.is_set()

    async def signal_ready(self, message=""):
        if not self.ready:
            await self._send("instance.ready", dict(run_id=self.run_id, host=self.host, message=message))
            self.ready = True

    async def wait_activated(self):
        if self.ctx.kind == "main_task":
            await self.activated.wait()
        if self.is_stopping:
            raise ConnectionError("IPC 已关闭")

    async def __aexit__(self, *exc):
        await self.ws.close()
        await self.reader

    async def _read(self):
        try:
            async for raw in self.ws:
                msg = Envelope.model_validate_json(raw)
                if msg.run_id != self.run_id or msg.target != self.host:
                    raise ValueError("IPC 消息绑定不匹配")
                if msg.msg_type == "run.activated":
                    body = Activated.model_validate(msg.payload)
                    if (msg.sender != self.host or body.run_id != self.run_id
                            or (self.role == "agent") != (body.context_epoch is not None)):
                        raise ValueError("放行通知绑定不匹配")
                    self.activated.set()
                    continue
                pending = self.pending.get(msg.reply_to)
                if pending and msg.msg_type == pending[0]:
                    if not pending[1].done():
                        pending[1].set_result(msg.payload)
                else:
                    self.messages.put_nowait(msg)
        except ConnectionClosed as exc:
            raise ConnectionError("IPC 已关闭") from exc
        finally:
            self.stop_event.set()
            self.activated.set()
            for _, future in self.pending.values():
                if not future.done():
                    future.set_exception(ConnectionError("IPC 已关闭"))
            self.messages.put_nowait(None)

    async def receive(self) -> Envelope:
        msg = await self.messages.get()
        if msg is None:
            self.messages.put_nowait(None)
            raise ConnectionError("IPC 已关闭")
        return msg

    async def _send(self, kind, payload, response=None, *, target=None):
        msg = Envelope(sender=self.host, target=target or self.host, run_id=self.run_id,
                       msg_type=kind, payload=payload)
        if not response:
            await self.ws.send(msg.model_dump_json())
            return msg.msg_id
        future = asyncio.get_running_loop().create_future()
        self.pending[msg.msg_id] = response, future
        try:
            await self.ws.send(msg.model_dump_json())
            return await asyncio.wait_for(future, 2)
        finally:
            self.pending.pop(msg.msg_id, None)

    async def get_telemetry(self, *, target=None) -> Sample:
        return Sample.model_validate(await self._send("telemetry.get", {}, "telemetry.push", target=target))

    async def send_discrete(self, capability, action, params, *, ttl_ms=1000, target=None) -> Ack:
        body = dict(cmd_id=uid("cmd"), capability=capability, action=action, params=params, ttl_ms=ttl_ms)
        return Ack.model_validate(await self._send("control.discrete", body, "control.ack", target=target))

    async def request_resume(self, *, target=None) -> Ack:
        return Ack.model_validate(await self._send("control.resume", dict(cmd_id=uid("cmd")), "control.ack", target=target))

    async def send_stream(self, mode, frame, payload, *, target=None):
        await self._send("control.stream", dict(mode=mode, frame=frame, payload=payload), target=target)

    async def publish_capability(self, tag, value):
        await self._send("capability.publish", dict(tag=tag, value=value))

    async def subscribe_capability(self, tag):
        await self._send("capability.subscribe", dict(tag=tag))

    async def send_peer(self, target, data, *, delivery="BEST_EFFORT"):
        body = dict(data=data, delivery=delivery)
        if delivery == "RELIABLE":
            if target == "broadcast":
                raise ValueError("可靠消息须逐个指定目标")
            self.peer_seq[target] += 1
            body["peer_seq"] = self.peer_seq[target]
        return await self._send("peer.msg", body, target=target)

    async def report_result(self, summary, *, business_success=True, metrics=None, overlays=None):
        result = RunResult(reported_by=self.host, summary=summary, business_success=business_success,
                           metrics=metrics or {}, overlays=overlays or [])
        await self._send("run.result", result.model_dump(), "run.result_ack")
