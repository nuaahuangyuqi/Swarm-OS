"""Ground 双通道会话。可选回调负责业务和观测。"""
import asyncio
import logging
import secrets
import time
from collections import deque
from contextlib import suppress

from pydantic import ValidationError
from fastapi import FastAPI, WebSocket, WebSocketDisconnect

from swarm_common import Envelope, Hello, Welcome, Sample, Sync, uid
from .channel import Channel, periodic, serve, now
from .rpc import RpcResult
from .config import CommConfig
from .transport import watchdog, stamp_freshness, check_freshness, noop


class NodeSession:
    def __init__(self, name, token, config):
        self.name, self.token, self.config = name, token, config
        self.trace = noop
        self.control = self.stream = None
        self.boot = self.session = None
        self.epoch = 0
        self.history = deque(maxlen=3)
        self.conflict = False
        self.connections = self.streams = self.stale_callbacks = 0
        self.seq = self.cmd_seq = self.down_seq = 0
        self.last_sample = self.last_sync = 0
        self.duplicates = self.missing = 0
        self.latest = None
        self.sync = None

    @property
    def online(self):
        return bool(not self.conflict and self.control and not self.control.closed and now() - self.control.last_seen <= 5)

    @property
    def fresh(self):
        return bool(self.online and self.sync and self.sync.device_connected
                    and now() - self.last_sample < 1.5)

    def register(self, boot):
        if boot != self.boot:
            self.history.append((boot, now()))
            if len(self.history) == 3:
                first, takeover, last = self.history
                if first[0] == last[0] and last[1] - takeover[1] <= 10:
                    self.conflict = True
            if not self.conflict:
                self.boot = boot
                self.epoch = 0  # 新启动实例重新建立上下文，同一实例只允许递增。
                self.session = self.sync = None
                self.seq = self.cmd_seq = self.down_seq = 0
                self.last_sample = 0
                self.latest = None
        return not self.conflict

    def sample(self, control, channel, data):
        if (self.control is not control or self.stream is not channel
                or channel.closed or control.closed):
            self.stale_callbacks += 1
            return
        if data.session_id != self.session:
            self.session, self.seq = data.session_id, 0
        if data.sample_seq <= self.seq:
            self.duplicates += 1
            return
        self.missing += data.sample_seq - self.seq - 1
        self.seq = data.sample_seq
        self.last_sample = now()
        self.latest = data.model_dump()
        return True

    async def request(self, cmd):
        channel = self.control
        if not channel or channel.closed or self.conflict:
            return RpcResult("NOT_SENT")
        msg = Envelope(sender="ground", target=self.name, run_id=cmd.run_id,
                       msg_type="control.discrete", payload=cmd.model_dump())
        return await channel.calls.request(msg, channel, self.config.rpc_timeout_ms)


class GroundServer:
    session_class = NodeSession

    def __init__(self, devices, run_id=None, *, config=CommConfig(), on_trace=noop,
                 on_message=noop, on_sample=noop, make_stream=None):
        self.app = FastAPI()
        self.boot = uid("gboot")
        self.router = self.recovery = None
        self.run_id, self.config = run_id, config
        self.log, self.on_sample, self.make_stream = on_message, on_sample, make_stream
        self.nodes = {name: self.session_class(name, token, config) for name, token in devices.items()}
        for node in self.nodes.values():
            node.trace = on_trace
        self.events = deque(maxlen=500)
        self.on_event = noop
        self.app.websocket("/ws/control")(self.control)
        self.app.websocket("/ws/stream")(self.stream)

    def clear_conflict(self, agent_id):
        node = self.nodes[agent_id]
        node.history.clear()
        node.conflict = False

    def available(self, node):
        return True

    def stamp(self, node, data, control, generated):
        stamp_freshness(data, control, generated)

    def usable(self, node, msg, control):
        return check_freshness(msg, control, node.config, node.trace)

    @staticmethod
    async def close_previous(channel):
        if channel and not channel.closed:
            channel.close()
            with suppress(WebSocketDisconnect, OSError, RuntimeError):
                await channel.socket.close(1000)

    async def reject_hello(self, ws, msg, reason):
        ack = Welcome(accepted=False, reason=reason, ground_boot_id=self.boot, link_session_id="",
                      reconcile_action="REVOKE_AND_STOP", expected_run_id=None,
                      server_time_ms=time.time_ns() // 1_000_000)
        reply = Envelope(sender="ground", target=msg.sender, msg_type="ground.hello_ack",
                         reply_to=msg.msg_id, payload=ack.wire(legacy="device_type" not in msg.payload))
        await ws.send_text(reply.model_dump_json())
        await ws.close(1008)

    async def control(self, ws: WebSocket):
        await ws.accept()
        try:
            msg = Envelope.model_validate_json(await asyncio.wait_for(ws.receive_text(), 5))
            hello = Hello.model_validate(msg.payload)
            node = self.nodes.get(hello.agent_id)
            if (not node or msg.msg_type != "agent.hello" or msg.target != "ground"
                    or msg.sender != node.name or not secrets.compare_digest(node.token.encode(), hello.device_token.encode())):
                await self.reject_hello(ws, msg, "AUTH_FAILED")
                return
            if not self.available(node):
                await ws.close(1013)
                return
            restarted = node.boot is not None and node.boot != hello.agent_boot_id
            if not node.register(hello.agent_boot_id):
                await asyncio.gather(self.close_previous(node.control), self.close_previous(node.stream))
                self.events.append("DUPLICATE_AGENT_CONFLICT")
                self.on_event(dict(code="DUPLICATE_AGENT_CONFLICT", severity="CRITICAL",
                                   source=node.name, title="重复代理身份冲突"))
                await self.reject_hello(ws, msg, "DUPLICATE_AGENT_CONFLICT")
                return
        except (ValueError, TimeoutError):
            await ws.close(1008)
            return
        except WebSocketDisconnect:
            return

        node.epoch = max(node.epoch, hello.context_epoch)
        old, previous = node.control, node.stream
        ch = Channel("ground", node.name, ws.send_text, self.log,
                     legacy="device_type" not in hello.model_fields_set)
        node.control, node.stream = ch, None
        ch.socket = ws
        node.connections += 1
        try:
            await self.close_previous(previous)
            await self.close_previous(old)
            if node.control is not ch:
                return
            action, expected = ("KEEP_AND_SYNC", self.run_id)
            if self.recovery:
                action, expected = self.recovery.hello(node, hello, restarted)
            ack = Welcome(accepted=True, ground_boot_id=self.boot, link_session_id=ch.conn_id,
                          reconcile_action=action, expected_run_id=expected,
                          heartbeat_interval_ms=int(self.config.heartbeat_s * 1000),
                          server_time_ms=time.time_ns() // 1_000_000)
            ch.send("ground.hello_ack", ack.model_dump(exclude={"reason"}), reply_to=msg.msg_id)
            if self.recovery:
                self.recovery.connected(node, ch)

            async def receive(frame):
                if node.conflict or ch is not node.control:
                    return
                if frame.msg_type in ("run.start_ack", "run.stop_ack"):
                    node.epoch = max(node.epoch, frame.payload["context_epoch"])
                if self.router and frame.msg_type in ("peer.msg", "peer.ack"):
                    self.router.route(node, frame, False)
                elif frame.msg_type == "agent.state_sync":
                    state = Sync.model_validate(frame.payload)
                    if state.context_epoch < node.epoch:
                        return
                    node.epoch = state.context_epoch
                    if not node.sync or state.state_seq > node.sync.state_seq:
                        node.sync, node.last_sync = state, now()
                        if self.recovery:
                            self.recovery.sync(node, ch, state)
                elif self.recovery:
                    await self.recovery.receive(node, ch, frame)

            jobs = [periodic(self.config.heartbeat_s, ch.ping)]
            if "transport" in ws.scope:
                jobs.append(watchdog(ch, ws.scope["transport"], node.trace, node.config))
            await serve(ch, ws.receive_text, receive, *jobs)
        except (WebSocketDisconnect, TimeoutError):
            pass
        except ValueError:
            await ws.close(1008)
        finally:
            ch.close()
            if node.control is ch:
                node.control = None
                self.on_event(dict(code="AGENT_OFFLINE", severity="WARN", source=node.name, title="代理控制连接断开"))

    async def stream(self, ws: WebSocket):
        await ws.accept()
        try:
            msg = Envelope.model_validate_json(await asyncio.wait_for(ws.receive_text(), 5))
            node = self.nodes.get(msg.sender)
            if (not node or not node.control or node.control.closed or node.conflict or msg.target != "ground"
                    or msg.msg_type != "stream.bind"
                    or msg.payload.get("link_session_id") != node.control.conn_id):
                await ws.close(1008)
                return
        except (ValueError, TimeoutError):
            await ws.close(1008)
            return
        except WebSocketDisconnect:
            return

        control = node.control
        ch = Channel("ground", node.name, ws.send_text, self.log, stream=True, legacy=control.legacy)
        old = node.stream
        ch.socket = ws
        node.stream = ch
        node.streams += 1

        def send():
            if self.make_stream and node.control is control and node.stream is ch and not node.conflict:
                run = self.recovery.state.run if self.recovery else self.run_id
                if self.recovery and (not run or self.recovery.state.cleaning or
                                      not node.sync or node.sync.active_run_id != run):
                    return
                if not control.last_peer_ping:
                    return
                generated = now()
                node.down_seq += 1
                data = self.make_stream(node, run)
                self.stamp(node, data, control, generated)
                ch.send("control.stream", data, run_id=run)

        async def receive(msg):
            if node.conflict:
                return
            if self.router and msg.msg_type == "peer.msg":
                if ch is node.stream and control is node.control:
                    self.router.route(node, msg, True)
                return
            if msg.msg_type != "agent.telemetry":
                raise ValueError("遥测类型错误")
            if ch is not node.stream or control is not node.control:
                node.stale_callbacks += 1
                return
            if not self.usable(node, msg, control):
                return
            try:
                data = Sample.model_validate(msg.payload)
            except ValidationError:
                logging.warning("1001 INVALID_SCHEMA: agent.telemetry %s", msg.msg_id)
                return
            if node.sample(control, ch, data):
                self.on_sample(node, data)

        try:
            await self.close_previous(old)
            jobs = [periodic(1 / self.config.stream_hz, send)]
            if "transport" in ws.scope:
                jobs.append(watchdog(ch, ws.scope["transport"], node.trace, node.config))
            await serve(ch, ws.receive_text, receive, *jobs)
        except (WebSocketDisconnect, TimeoutError):
            pass
        except ValueError:
            await ws.close(1008)
        finally:
            ch.close()
            if node.stream is ch:
                node.stream = None
