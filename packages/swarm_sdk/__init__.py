"""每个算法进程对应一个本机连接，只有读协程接收 WebSocket 消息。"""
import asyncio
import json
import os
import signal
import threading
from collections import Counter

from pydantic import Field
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from swarm_common import Envelope, Sample, Wire
from swarm_common.models import RunResult, ControlStatus, SystemEvent
from .control import Control, ControlResult, UAV, WaitResult
from .ctx import RunContext


class Activated(Wire):
    run_id: str
    context_epoch: int | None = Field(default=None, ge=1)
    started_at_ms: int | None = None


class EventQueue(asyncio.Queue):
    """与其他 SDK 等待接口共享退出信号。"""
    def __init__(self, sdk):
        super().__init__(maxsize=256)
        self.sdk = sdk

    async def get(self):
        return await self.sdk._wait(super().get())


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
        self.disconnected = False
        self.events = EventQueue(self)
        self.control = Control(self)
        self.previous_signal = None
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
            if threading.current_thread() is threading.main_thread():
                loop = asyncio.get_running_loop()
                self.previous_signal = signal.signal(signal.SIGTERM, lambda *_: loop.call_soon_threadsafe(self.stop_event.set))
            self.reader = asyncio.create_task(self._read())
            if self.auto_wait:
                await self.signal_ready()
                if self.ctx.kind == "main_task" and not await self.wait_activated():
                    raise asyncio.CancelledError
        except BaseException:
            self._stop()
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

    def _check_connection(self):
        if self.disconnected:
            raise ConnectionError("IPC 已关闭")

    async def _wait(self, awaitable, timeout=None):
        # 每个等待者只取消自己的任务，停止信号广播给所有等待者。
        task = asyncio.ensure_future(awaitable)
        stop = asyncio.create_task(self.stop_event.wait())
        try:
            done, _ = await asyncio.wait((task, stop), timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
            self._check_connection()
            return task.result() if task in done else None
        finally:
            stop.cancel()
            task.cancel()

    async def sleep(self, seconds):
        await self._wait(asyncio.sleep(seconds))
        return not self.is_stopping

    async def wait_activated(self, timeout=None):
        if self.ctx.kind == "main_task":
            return bool(await self._wait(self.activated.wait(), timeout))
        self._check_connection()
        return not self.is_stopping

    def _stop(self):
        self.stop_event.set()
        if self.previous_signal is not None:
            signal.signal(signal.SIGTERM, self.previous_signal)
            self.previous_signal = None

    async def __aexit__(self, *exc):
        self._stop()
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
                if msg.msg_type == "control.status":
                    self.control.update(msg.sender, ControlStatus.model_validate(msg.payload))
                    continue
                if msg.msg_type == "event.push":
                    event = SystemEvent.model_validate(msg.payload)
                    if msg.sender != self.host or event.run_id not in (None, self.run_id):
                        raise ValueError("事件绑定不匹配")
                    if event.code == "PARTICIPANT_STATE_CHANGED":
                        self.control.participant(event.detail["agent_id"], event.detail["status"])
                    if self.events.full():
                        self.events.get_nowait()
                    self.events.put_nowait(event)
                    continue
                pending = self.pending.get(msg.reply_to)
                if pending and msg.msg_type == pending[0] and msg.sender == self.host:
                    if not pending[1].done():
                        pending[1].set_result(msg.payload)
                elif msg.msg_type != "control.ack":
                    self.messages.put_nowait(msg)
        except ConnectionClosed:
            pass
        finally:
            self.disconnected = not self.is_stopping
            self.stop_event.set()

    async def receive(self) -> Envelope:
        msg = await self._wait(self.messages.get())
        if msg is None:
            raise asyncio.CancelledError
        return msg

    async def _send(self, kind, payload, response=None, *, target=None):
        self._check_connection()
        if self.is_stopping:
            raise asyncio.CancelledError
        msg = Envelope(sender=self.host, target=target or self.host, run_id=self.run_id,
                       msg_type=kind, payload=payload)
        if response:
            future = asyncio.get_running_loop().create_future()
            self.pending[msg.msg_id] = response, future
        try:
            await self.ws.send(msg.model_dump_json())
            if not response:
                return msg.msg_id
            body = await self._wait(future, 2)
            if body is None:
                if self.is_stopping:
                    raise asyncio.CancelledError
                raise TimeoutError("本机请求超时")
            return body
        except ConnectionClosed as exc:
            raise ConnectionError("IPC 已关闭") from exc
        finally:
            self.pending.pop(msg.msg_id, None)

    async def get_telemetry(self, *, target=None) -> Sample:
        return Sample.model_validate(await self._send("telemetry.get", {}, "telemetry.push", target=target))

    def uav(self, target=None):
        return UAV(self.control, target)

    async def send_discrete(self, capability, action, params, *, ttl_ms=1000, target=None) -> ControlResult:
        return await self.control.call(capability, action, params, ttl_ms=ttl_ms, target=target)

    async def request_resume(self, *, target=None) -> ControlResult:
        return await self.control.resume(target=target)

    async def send_stream(self, mode, frame, payload, *, target=None):
        await self.control.stream(mode, frame, payload, target=target)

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
