"""每个宿主独立监听回环地址。一次性凭据同时绑定宿主、任务和组件。"""
import asyncio
import json
import os
import secrets
import sys
from contextlib import asynccontextmanager

from pydantic import ValidationError
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from swarm_common import Envelope, Host, Wire
from .delivery import receipt, local_refusal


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
                 on_result=None, on_telemetry=None):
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

    @asynccontextmanager
    async def listen(self):
        async with serve(self.handle, "127.0.0.1", 0, compression=None) as server:
            self.url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            yield

    def issue(self, run, role, *, peers=None, kind=None, participants=None, inputs=None,
              enu_origin=None, capabilities=None, device_profiles=None):
        if kind is None:
            kind = "service" if role == "service" else "main_task"
        if kind not in ("service", "main_task"):
            raise ValueError("无效的进程包类型")
        token = secrets.token_urlsafe(32)
        self.tokens[token] = (self.name, run, role, kind)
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
            kind = binding[3]
            del self.tokens[token]
        except (ValueError, TimeoutError, ConnectionClosed, AttributeError, TypeError):
            return await ws.close(1008)
        self.clients[run] = ws
        self.trace("bound", run, role)
        try:
            await ws.send("READY")
            async for raw in ws:
                msg = Envelope.model_validate_json(raw)
                if msg.sender != self.name or msg.run_id != run:
                    self.trace("wrong_binding", run)
                    return await ws.close(1008)
                if msg.payload.get("run_id", run) != run:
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
                    await self.send(run, "control.ack", dict(cmd_id=msg.payload.get("cmd_id", msg.msg_id),
                                    status="REJECTED", error_code=6002), reply_to=msg.msg_id)
                elif msg.msg_type == "run.result" and self.on_result:
                    await self.on_result(msg)
                elif msg.msg_type == "telemetry.get" and self.on_telemetry:
                    await self.on_telemetry(msg)
                elif (kind == "main_task" and self.on_control and msg.msg_type in
                      ("control.discrete", "control.stream", "control.resume")):
                    await self.on_control(msg)
                elif kind == "service" and msg.msg_type == "capability.publish":
                    tag = msg.payload["tag"]
                    self.latest[tag] = (run, msg.payload["value"])
                    self.trace("publish", tag, msg.payload["value"])
                    for subscriber, key in list(self.subscriptions):
                        if tag == key:
                            await self.push(subscriber, tag)
                elif kind == "main_task" and msg.msg_type == "capability.subscribe":
                    tag = msg.payload["tag"]
                    self.subscriptions.add((run, tag))
                    self.trace("subscribe", run, tag, tag in self.latest)
                    await self.push(run, tag)
                elif kind == "main_task" and msg.msg_type in ("peer.msg", "peer.ack"):
                    refused = self.forward(msg)
                    if refused and msg.payload.get("delivery")=="RELIABLE":
                        await ws.send(local_refusal(msg,refused).model_dump_json())
                else:
                    return await ws.close(1008)
        except ConnectionClosed:
            pass
        finally:
            self.ready.discard(run)
            self.clients.pop(run, None)
            self.subscriptions = {x for x in self.subscriptions if x[0] != run}
            lost = [tag for tag, (owner, _) in self.latest.items() if owner == run]
            for tag in lost:
                del self.latest[tag]
            self.trace("unbound", run, lost)
            if lost:
                for target in list(self.clients):
                    await self.send(target, "event.report", dict(code="CAPABILITY_LOST", tags=lost))
            self.on_lost(run, lost)

    async def send(self, run, kind, payload, *, reply_to=None):
        msg = Envelope(sender=self.name, target=self.name, run_id=run, reply_to=reply_to, msg_type=kind, payload=payload)
        await self.clients[run].send(msg.model_dump_json())

    async def push(self, run, tag):
        if tag in self.latest and run in self.clients:
            owner, value = self.latest[tag]
            await self.send(run, "capability.data", dict(tag=tag, source=owner, value=value))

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
