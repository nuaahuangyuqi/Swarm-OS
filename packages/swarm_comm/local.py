"""每个宿主独立监听回环地址。一次性凭据同时绑定宿主、任务和组件。"""
import asyncio
import json
import logging
import os
import secrets
import sys
import time
from contextlib import asynccontextmanager

from pydantic import ValidationError
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from swarm_common import Command, Envelope, Host, Stream, Wire, uid
from swarm_common.models import InstanceProgress, PeerAck, PeerMessage, SystemEvent
from .delivery import receipt, local_refusal


def local_command(msg, epoch, seq):
    data = msg.payload.copy()
    if data.pop("run_id", msg.run_id) != msg.run_id or data.pop("target", msg.target) != msg.target:
        raise ValueError("控制绑定不匹配")
    if msg.msg_type == "control.resume":
        if data.keys() - {"cmd_id", "ttl_ms", "context_epoch"}:
            raise ValueError("恢复请求字段无效")
        data.update(capability="control.basic", action="resume")
    if data.keys() & {"timestamp_ms", "cmd_seq", "seq"}:
        raise ValueError("序号和时间戳由宿主生成")
    data.setdefault("context_epoch", epoch)
    data.update(run_id=msg.run_id, timestamp_ms=msg.timestamp_ms)
    if msg.msg_type == "control.stream":
        return Stream(**data, seq=seq)
    return Command(**data, cmd_seq=seq)


class CapabilityPublish(Wire):
    tag: str
    value: dict
    updated_at_ms: int | None = None


class CapabilityData(CapabilityPublish):
    updated_at_ms: int


class InstanceReady(Wire):
    run_id: str
    host: Host
    message: str = ""


_BOOT = """
import asyncio, importlib, sys
module, name = sys.argv[1].split(":")
asyncio.run(getattr(importlib.import_module(module), name)())
"""


async def spawn_component(entrypoint, directory, env):
    # 取消可能落在系统已创建进程、调用方尚未拿到句柄的窗口。
    spawning = asyncio.create_task(asyncio.create_subprocess_exec(
        sys.executable, "-c", _BOOT, entrypoint, cwd=directory, env={**os.environ, **env}))
    try:
        return await asyncio.shield(spawning)
    except asyncio.CancelledError:
        proc = await spawning
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        raise


class LocalHost:
    def __init__(self, name, forward, on_lost, trace, *, on_control=None,
                 on_result=None, on_telemetry=None, on_progress=None):
        self.on_progress = on_progress
        self.on_control = on_control
        self.on_result = on_result
        self.on_telemetry = on_telemetry
        self.name = name
        self.forward = forward
        self.on_lost = on_lost
        self.trace = trace
        self.tokens = {}
        self.clients = {}
        self.ready = set()
        self.latest = {}
        self.subscriptions = set()
        self.notifications = set()
        self.received = {}

    @asynccontextmanager
    async def listen(self):
        async with serve(self.handle, "127.0.0.1", 0, compression=None) as server:
            self.url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            yield

    def issue(self, run, role, *, peers=None, kind=None, participants=None, inputs=None,
              enu_origin=None, capabilities=None, device_profiles=None, provided_capabilities=()):
        if kind is None:
            kind = "service" if role == "service" else "main_task"
        if kind not in ("service", "main_task"):
            raise ValueError("无效的进程包类型")
        token = secrets.token_urlsafe(32)
        self.tokens[token] = (self.name, run, role, kind, frozenset(provided_capabilities))
        env = dict(SWARM_LOCAL_ENDPOINT=self.url, SWARM_HOST=self.name, SWARM_RUN_ID=run,
                    SWARM_COMPONENT_ROLE=role, SWARM_LOCAL_TOKEN=token)
        if inputs is None:
            inputs = dict(spatial=dict(type="none", frame="LOCAL_ENU", points=[]))
        env.update(SWARM_PACKAGE_KIND=kind, SWARM_PEERS=json.dumps(list(peers or [])),
                   SWARM_PARTICIPANTS=json.dumps(list(participants or [])),
                   SWARM_RUN_INPUTS=json.dumps(inputs), SWARM_ENU_ORIGIN=json.dumps(enu_origin),
                   SWARM_CAPABILITIES=json.dumps(capabilities or {}),
                   SWARM_DEVICE_PROFILES=json.dumps(device_profiles or {}))
        return env

    async def wait_ready(self, run, proc, timeout):
        async with asyncio.timeout(timeout):
            while run not in self.ready:
                if proc.returncode is not None:
                    raise RuntimeError(f"{run} 子进程就绪前退出 {proc.returncode}")
                await asyncio.sleep(0.01)
            if proc.returncode is not None or run not in self.clients:
                raise RuntimeError(f"{run} 子进程已失效")

    async def handle(self, ws):
        try:
            hello = json.loads(await asyncio.wait_for(ws.recv(), 2))
            token = hello.get("token")
            run, role = hello.get("run"), hello.get("role")
            binding = self.tokens.get(token)
            if (not binding or binding[:3] != (hello.get("host"), run, role) or run in self.clients):
                self.trace("denied", run)
                return await ws.close(1008)
            kind, allowed = binding[3:]
            del self.tokens[token]
        except (ValueError, TimeoutError, ConnectionClosed, AttributeError, TypeError):
            return await ws.close(1008)
        self.clients[run] = ws
        self.trace("bound", run, role)
        try:
            await ws.send("READY")
            async for raw in ws:
                received = time.monotonic()
                msg = Envelope.model_validate_json(raw)
                if msg.sender != self.name or msg.run_id != run:
                    self.trace("wrong_binding", run)
                    return await ws.close(1008)
                if msg.payload.get("run_id", run) != run and not msg.msg_type.startswith("control."):
                    return await ws.close(1008)
                if msg.msg_type == "instance.ready":
                    try:
                        ready = InstanceReady.model_validate(msg.payload)
                    except ValidationError:
                        return await ws.close(1008)
                    if ready.host != self.name or msg.target != self.name:
                        return await ws.close(1008)
                    self.ready.add(run)
                elif kind == "service" and msg.msg_type.startswith("control."):
                    await self.control_result(msg, "REJECTED", error_code=6002)
                elif msg.msg_type == "instance.progress" and self.on_progress:
                    try:
                        progress = InstanceProgress.model_validate(msg.payload)
                    except ValidationError:
                        logging.warning("1001 INVALID_SCHEMA: instance.progress %s", msg.msg_id)
                        continue
                    if progress.host != self.name or msg.target != self.name:
                        return await ws.close(1008)
                    self.on_progress(progress)
                elif msg.msg_type == "run.result" and self.on_result:
                    if msg.target != self.name:
                        return await ws.close(1008)
                    await self.on_result(msg)
                elif msg.msg_type == "telemetry.get" and self.on_telemetry:
                    if (self.name != "ground" and msg.target != self.name) or (
                            kind == "service" and (msg.target != self.name or msg.payload.get("all"))):
                        return await ws.close(1008)
                    await self.on_telemetry(msg)
                elif (kind == "main_task" and self.on_control and msg.msg_type in
                      ("control.discrete", "control.stream", "control.resume")):
                    # 同一连接串行分派，计时包含宿主校验和回调排队。
                    self.received[run] = received
                    try:
                        await self.on_control(msg)
                    finally:
                        self.received.pop(run, None)
                elif kind == "service" and msg.msg_type == "capability.publish":
                    try:
                        data = CapabilityPublish.model_validate(msg.payload)
                    except ValidationError:
                        return await ws.close(1008)
                    tag = data.tag
                    if msg.target != self.name or tag.startswith("control.") or tag not in allowed:
                        self.trace("denied", run, tag)
                        return await ws.close(1008)
                    updated = data.updated_at_ms if data.updated_at_ms is not None else time.time_ns() // 1_000_000
                    self.latest[tag] = (run, data.value, updated)
                    self.trace("publish", tag, data.value)
                    for subscriber, key in list(self.subscriptions):
                        if tag == key:
                            await self.push(subscriber, tag)
                elif kind == "main_task" and msg.msg_type == "capability.subscribe":
                    if msg.target != self.name or not isinstance(msg.payload.get("tag"), str):
                        return await ws.close(1008)
                    tag = msg.payload["tag"]
                    self.subscriptions.add((run, tag))
                    self.trace("subscribe", run, tag, tag in self.latest)
                    await self.push(run, tag)
                elif kind == "main_task" and msg.msg_type in ("peer.msg", "peer.ack"):
                    try:
                        if msg.msg_type == "peer.msg":
                            PeerMessage.model_validate(msg.payload)
                        else:
                            ack = PeerAck.model_validate(msg.payload)
                            if ack.msg_id != msg.reply_to:
                                return await ws.close(1008)
                    except ValidationError:
                        return await ws.close(1008)
                    refused = self.forward(msg)
                    if refused and msg.payload.get("delivery") == "RELIABLE":
                        await ws.send(local_refusal(msg, refused).model_dump_json())
                else:
                    return await ws.close(1008)
        except ConnectionClosed:
            pass
        finally:
            self.ready.discard(run)
            self.clients.pop(run, None)
            self.subscriptions = {x for x in self.subscriptions if x[0] != run}
            lost = [tag for tag, (owner, _, _) in self.latest.items() if owner == run]
            for tag in lost:
                del self.latest[tag]
            self.trace("unbound", run, lost)
            try:
                if lost:
                    for target in list(self.clients):
                        await self.event(target, "CAPABILITY_LOST", dict(tags=lost), "WARN")
            finally:
                self.on_lost(run, lost)

    async def control_result(self, msg, outcome, *, error_code=None, reason=None, message=""):
        cmd_id = msg.payload.get("cmd_id")
        body = dict(cmd_id=cmd_id if isinstance(cmd_id, str) else msg.msg_id, outcome=outcome,
                    error_code=error_code, reason=reason, message=message)
        await self.send(msg.run_id, "control.ack", body, reply_to=msg.msg_id)

    async def event(self, run, code, detail, severity="INFO"):
        event = SystemEvent(event_id=uid("evt"), timestamp_ms=time.time_ns() // 1_000_000,
                            severity=severity, source=self.name, run_id=run, code=code, title=code, detail=detail)
        if run in self.clients:
            try:
                await self.send(run, "event.push", event.model_dump())
            except ConnectionClosed:
                pass

    def participant(self, run, agent, status, reason=None):
        if run in self.clients:
            detail = dict(agent_id=agent, status=status, reason=reason)
            self.background(self.event(run, "PARTICIPANT_STATE_CHANGED", detail))

    def background(self, coro):
        task = asyncio.create_task(coro)
        self.notifications.add(task)
        task.add_done_callback(self.notifications.discard)

    async def send(self, run, kind, payload, *, reply_to=None):
        msg = Envelope(sender=self.name, target=self.name, run_id=run, reply_to=reply_to, msg_type=kind, payload=payload)
        await self.clients[run].send(msg.model_dump_json())

    async def push(self, run, tag):
        if tag in self.latest and run in self.clients:
            _, value, updated = self.latest[tag]
            try:
                await self.send(run, "capability.data", dict(tag=tag, value=value, updated_at_ms=updated))
            except ConnectionClosed:
                self.subscriptions.discard((run, tag))

    async def deliver(self, msg):
        ws = self.clients.get(msg.run_id)
        if ws:
            try:
                await ws.send(msg.model_dump_json())
                return
            except ConnectionClosed:
                pass
        if msg.msg_type == "peer.msg" and msg.payload.get("delivery") == "RELIABLE":
            self.forward(receipt(msg, "offline"))
