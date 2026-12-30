"""每个算法进程对应一个本机连接，只有读协程接收 WebSocket 消息。"""
import asyncio
import json
import logging
import os
import signal
import threading
import time

from pydantic import Field
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from swarm_common import Envelope, Sample, Wire
from swarm_common.models import RunResult, ControlStatus, SystemEvent, InstanceProgress
from .capability import Capability, CapabilityData
from .comm import Comm, PeerMessage, RpcResult
from .control import Control, ControlResult, UAV, WaitResult
from .ctx import RunContext


class TelemetryView(Wire):
    agent_id: str
    sample: Sample | None
    online: bool
    fresh: bool
    telemetry_age_ms: int | None = Field(ge=0)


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
        self.ws = None
        self.reader = None
        self.pending = {}
        self.comm = Comm(self)
        self.capability = Capability(self)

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
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)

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
                if msg.msg_type == "peer.msg":
                    await self.comm.accept(msg)
                    continue
                if msg.msg_type == "peer.ack":
                    self.comm.sender.resolve(msg)
                    continue
                if msg.msg_type == "capability.data":
                    if msg.sender != self.host:
                        raise ValueError("观测来源不匹配")
                    self.capability.update(CapabilityData.model_validate(msg.payload))
                    continue
                if msg.msg_type == "control.status":
                    self.control.update(msg.sender, ControlStatus.model_validate(msg.payload))
                    continue
                if msg.msg_type == "event.push":
                    try:
                        event = SystemEvent.model_validate(msg.payload)
                    except ValueError:
                        logging.warning("1001 INVALID_SCHEMA: event.push %s", msg.msg_id)
                        continue
                    if msg.sender != self.host or event.run_id not in (None, self.run_id):
                        raise ValueError("事件绑定不匹配")
                    detail = event.detail
                    if not isinstance(detail, dict) or (
                            event.code == "PARTICIPANT_STATE_CHANGED" and
                            not all(isinstance(detail.get(k), str) for k in ("agent_id", "status"))) or (
                            event.code == "CAPABILITY_LOST" and
                            (not isinstance(detail.get("tags"), list) or
                             not all(isinstance(tag, str) for tag in detail["tags"]))):
                        logging.warning("1001 INVALID_SCHEMA: event.push.detail %s", msg.msg_id)
                        continue
                    if event.code == "PARTICIPANT_STATE_CHANGED":
                        self.control.participant(event.detail["agent_id"], event.detail["status"])
                    elif event.code == "CAPABILITY_LOST":
                        self.capability.lost(event.detail["tags"])
                    if self.events.full():
                        self.events.get_nowait()
                    self.events.put_nowait(event)
                    continue
                pending = self.pending.get(msg.reply_to)
                if pending and msg.msg_type == pending[0] and msg.sender == self.host:
                    if not pending[1].done():
                        pending[1].set_result(msg.payload)
                elif msg.msg_type not in ("control.ack", "telemetry.push", "run.result_ack"):
                    raise ValueError(f"未知 IPC 消息 {msg.msg_type}")
        except ConnectionClosed:
            pass
        finally:
            self.disconnected = not self.is_stopping
            self.stop_event.set()

    async def receive(self) -> Envelope:
        msg = await self.comm.receive_envelope()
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

    async def get_telemetry(self, *, target=None) -> Sample | None:
        body = await self._send("telemetry.get", {}, "telemetry.push", target=target)
        if body == {"sample": None}:
            return None
        return Sample.model_validate(body)

    async def get_telemetry_all(self) -> dict[str, TelemetryView]:
        if self.host != "ground":
            raise ValueError("全队遥测仅支持地面组件")
        body = await self._send("telemetry.get", {"all": True}, "telemetry.push")
        return {name: TelemetryView.model_validate(view) for name, view in body.items()}

    async def report_progress(self, stage, progress=None, message=""):
        data = InstanceProgress(run_id=self.run_id, host=self.host, stage=stage, progress=progress,
                                message=message, updated_at_ms=time.time_ns() // 1_000_000)
        await self._send("instance.progress", data.model_dump())

    def uav(self, target=None):
        return UAV(self.control, target)

    async def send_discrete(self, capability, action, params, *, ttl_ms=1000, target=None) -> ControlResult:
        return await self.control.call(capability, action, params, ttl_ms=ttl_ms, target=target)

    async def request_resume(self, *, target=None) -> ControlResult:
        return await self.control.resume(target=target)

    async def send_stream(self, mode, frame, payload, *, target=None):
        await self.control.stream(mode, frame, payload, target=target)

    async def publish_capability(self, tag, value):
        await self.capability.publish(tag, value)

    async def subscribe_capability(self, tag):
        await self.capability.subscribe(tag)

    async def send_peer(self, target, data, *, delivery="BEST_EFFORT"):
        # 旧接口只返回消息 ID，与 comm.send 共用序号空间。
        packet = self.comm.sender.packet(target, delivery, data)
        return await self.comm.send_packet(packet)

    async def report_result(self, summary, *, business_success=None, metrics=None, overlays=None):
        result = RunResult(reported_by=self.host, summary=summary, business_success=business_success,
                           metrics=metrics or {}, overlays=overlays or [])
        ack = await self._send("run.result", result.model_dump(), "run.result_ack")
        return ack["status"]
