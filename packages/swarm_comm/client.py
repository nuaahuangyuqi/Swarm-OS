"""独立模拟节点，控制连接重建时重新绑定 stream，单独断流只换 stream。"""
import asyncio
import logging
from inspect import isawaitable
import ssl
import time

from pydantic import ValidationError
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from swarm_common import Hello, Welcome, Envelope, Command, Stream, State, Ack, Emergency, uid
from swarm_common.models import ActivateRequest, RunRunning
from .channel import Channel, periodic, serve
from .rpc import Ledger, reject
from .traffic import EmergencyGate
from .transport import noop, stamp_freshness, check_freshness, watchdog
from .config import CommConfig


class EmergencyTimeout(Exception):
    """设备可能已执行，不能伪造确定回执。"""


class AgentClient:
    def __init__(self, url, hello: Hello, *, execute, telemetry, config=CommConfig(),
                 ssl_context=None, on_trace=noop, on_message=noop, on_stream=noop,
                 on_emergency=noop, supports_reason=True, schedule=None, legacy=False):
        self.url = self.stream_url = url.rstrip("/")
        self.hello, self.name = hello, hello.agent_id
        self.state = State(**hello.model_dump(include=set(State.model_fields)))
        self.execute, self.telemetry = execute, telemetry
        self.config, self.ssl_context = config, ssl_context
        self.trace, self.log = on_trace, on_message
        self.on_stream, self.on_emergency = on_stream, on_emergency
        self.legacy = legacy
        self.supports_reason = supports_reason and not legacy
        # M2 显式传入与调度处理器共享的 Schedule，旧 M4 客户端没有激活协议。
        self.schedule = schedule
        self.recovery = self.local = None
        if schedule is not None and schedule.on_revoke is None:
            schedule.on_revoke = self._on_revoke
        self.compression = "deflate"
        self.session = uid("sample")
        self.seq = self.state_seq = self.received_seq = 0
        self.ledger = Ledger()
        self.stream_epoch = None
        self.holding_epoch = None
        self.sync = None

    @property
    def context(self):
        if self.recovery:
            return self.recovery.active, self.recovery.epoch
        return self.state.active_run_id, self.state.context_epoch

    def _on_revoke(self, run_id):
        active, epoch = self.context
        if active != run_id:
            return
        if self.recovery:
            self.recovery.active = None
            # 兼容 active 的 setter 已经推进 epoch 的恢复对象。
            if self.recovery.epoch == epoch:
                self.recovery.epoch += 1
        else:
            self.state.active_run_id = None
            self.state.active_motion_source = None
            self.state.control_state = "IDLE"
            self.state.context_epoch += 1

    def can_control(self, run_id, received=None):
        if self.schedule is None:
            return True
        # 按本机收帧时间判断，放行前入队的控制不能因异步调度延迟而生效。
        since = self.schedule.running_since
        return (self.schedule.active == run_id and since is not None
                and (received is None or received >= since))

    def clear_holding(self, run_id, epoch):
        if not run_id or self.context != (run_id, epoch) or self.holding_epoch != epoch:
            return False
        self.holding_epoch = None
        if self.sync:
            self.sync()
        return True

    def connect(self, url, **options):
        if self.ssl_context is not None:
            options["ssl"] = self.ssl_context
        return connect(url, proxy=None, **options)

    def stamp(self, data, generated):
        stamp_freshness(data, self.control, generated)

    def usable(self, msg):
        return check_freshness(msg, self.control, self.config, self.trace)

    def next_sample(self):
        self.seq += 1
        return self.telemetry(self.session, self.seq)

    async def streams(self, link):
        while True:
            try:
                async with self.connect(self.stream_url + "/ws/stream", compression=self.compression,
                                        close_timeout=0.4) as ws:
                    ch = Channel(self.name, "ground", ws.send, self.log, stream=True)
                    self.stream_channel = ch
                    bind = Envelope(sender=self.name, target="ground", msg_type="stream.bind",
                                    payload={"link_session_id": link})
                    await ws.send(bind.model_dump_json())

                    def sample():
                        if not self.control.last_peer_ping:
                            return
                        generated = time.monotonic()
                        data = self.next_sample()
                        if self.legacy:
                            data.pop("flight_health", None)
                        self.stamp(data, generated)
                        ch.send("agent.telemetry", data)

                    async def receive(msg):
                        if self.local and msg.msg_type == "peer.msg":
                            return await self.local.deliver(msg)
                        if msg.msg_type != "control.stream":
                            logging.warning("1001 INVALID_SCHEMA: unexpected stream frame")
                            return
                        usable = self.usable(msg)
                        try:
                            frame = Stream.model_validate(msg.payload)
                        except ValidationError:
                            logging.warning("1001 INVALID_SCHEMA: control.stream %s", msg.msg_id)
                            return
                        run, epoch = self.context
                        if (not self.can_control(run, msg._arrived)
                                or msg.run_id != run or frame.run_id != run
                                or frame.context_epoch != epoch):
                            self.trace("stream.context_reject", msg.msg_id)
                            return
                        if self.stream_epoch != epoch:
                            self.stream_epoch, self.received_seq = epoch, 0
                        if frame.seq <= self.received_seq:
                            return
                        if not usable:
                            if self.holding_epoch != epoch:
                                self.holding_epoch = epoch
                                self.trace("hold",epoch,self.received_seq)
                                self.sync()
                            return
                        if self.holding_epoch == epoch:
                            self.trace("held",epoch,self.received_seq)
                            return
                        self.received_seq = frame.seq

                        self.on_stream(frame)

                    jobs = [periodic(1 / self.config.telemetry_hz, sample),
                            watchdog(ch, ws.transport, self.trace, self.config)]
                    await serve(ch, ws.recv, receive, *jobs)
            except (ConnectionClosed, OSError, TimeoutError):
                await asyncio.sleep(self.config.stream_retry_s)

    def invalid_payload(self, ch, msg):
        # 在创建控制任务之前拒绝，避免触发幂等记录、急停和撤权。
        cmd_id = msg.payload.get("cmd_id")
        if msg.msg_type in ("control.discrete", "control.emergency"):
            if not isinstance(cmd_id, str):
                cmd_id = msg.msg_id
            kind = "control.ack" if msg.msg_type == "control.discrete" else "control.emergency_ack"
            ack = Ack(cmd_id=cmd_id, status="REJECTED", error_code=1001, message="INVALID_SCHEMA")
            ch.send(kind, ack.wire(), reply_to=msg.msg_id, run_id=msg.run_id)
        elif msg.msg_type == "run.start" and msg.run_id:
            ch.send("run.start_ack", dict(run_id=msg.run_id, status="REJECTED", error_code=1001,
                    context_epoch=self.context[1]), reply_to=msg.msg_id, run_id=msg.run_id)

    async def command(self, ch, msg, received):
        try:
            await self._command(ch, msg, received)
        except EmergencyTimeout:
            raise
        except Exception:
            logging.exception("控制派发失败 %s", msg.msg_id)
            await self.send_ack(ch, msg, self.failure(msg))

    @staticmethod
    def failure(msg):
        return Ack(cmd_id=msg.payload["cmd_id"], status="REJECTED", error_code=5003)

    async def _command(self, ch, msg, received):
        cmd = Command.model_validate(msg.payload)

        def check():
            active, epoch = self.context
            if (self.schedule and ch is self.control and not ch.closed
                    and msg.run_id == cmd.run_id == self.schedule.starting):
                return reject(cmd, 5002)
            if ch is not self.control or ch.closed or not active or msg.run_id != active or cmd.run_id != active:
                return reject(cmd, 6001)
            if not self.can_control(active, received):
                return reject(cmd, 5002)
            if cmd.context_epoch != epoch:
                return reject(cmd, 6005, "CONTEXT_EPOCH_MISMATCH")

        ack = check()
        if not ack:
            await self.before_dispatch(cmd)
            ack = check()
        if not ack:
            ack = await self.ledger.dispatch(msg.sender, self.name, cmd, received, self.execute)
        await self.send_ack(ch, msg, ack)

    async def before_dispatch(self, command):
        pass

    async def send_ack(self, ch, msg, ack):
        ch.send("control.ack", ack.wire(supports_reason=self.supports_reason),
                reply_to=msg.msg_id, run_id=msg.run_id)

    async def emergency(self, ch, gate, msg, received):
        try:
            await self._emergency(ch, gate, msg, received)
        except EmergencyTimeout:
            self.trace("urgent", msg.payload["cmd_id"], self.context[0], "TIMEOUT_UNKNOWN")
        except Exception:
            logging.exception("紧急控制派发失败 %s", msg.msg_id)
            ch.send("control.emergency_ack", self.failure(msg).wire(supports_reason=self.supports_reason),
                    reply_to=msg.msg_id, run_id=msg.run_id)

    async def _emergency(self, ch, gate, msg, received):
        result = None
        payload = Emergency.model_validate(msg.payload)
        reason = gate.check(payload, *self.context, received, commit=False)
        if reason == "accepted":
            await self.before_dispatch(payload)
            if ch.closed or ch is not self.control:
                return
            reason = gate.check(payload, *self.context, received)
            if reason == "accepted":
                if self.schedule and self.schedule.starting:
                    self.schedule.mark_ended(self.schedule.starting)
                result = self.on_emergency(payload)
                if isawaitable(result):
                    result = await result
                if result is False or (isinstance(result, Ack) and result.status == "REJECTED"):
                    reason = "rejected"
        accepted = reason == "accepted"
        self.trace("urgent", payload.cmd_id, self.context[0], reason)
        reasons = {"epoch": "CONTEXT_EPOCH_MISMATCH", "sequence": "STALE_SEQUENCE",
                   "ttl": "TTL_EXPIRED"}
        if isinstance(result, Ack):
            ack = result
        else:
            ack = Ack(cmd_id=payload.cmd_id, status="ACCEPTED" if accepted else "REJECTED",
                      reason=reasons.get(reason), message=reason,
                      error_code=6005 if not accepted and result is None else None)
        ch.send("control.emergency_ack", ack.wire(supports_reason=self.supports_reason), reply_to=msg.msg_id, run_id=msg.run_id)

    async def run(self):
        await self.connect_loop()

    async def handle_other(self, ch, msg):
        if msg.msg_type == "run.running":
            body = RunRunning.model_validate(msg.payload)
            if (not self.schedule or ch is not self.control or ch.closed
                    or msg.run_id != body.run_id or self.context != (body.run_id, body.context_epoch)):
                return
            has_child = self.schedule.configs.get(body.run_id, {}).get("component_role")
            if has_child and self.local and body.run_id not in self.local.ready:
                return
            if not self.schedule.release(body.run_id):
                return
            if has_child and self.local:
                try:
                    await self.local.send(body.run_id, "run.activated", body.model_dump())
                except ConnectionClosed:
                    # 子进程由宿主监控回收，IPC 断开不应造成地空重连。
                    logging.warning("放行时本机 IPC 已断开 %s", body.run_id)
                    return
            if self.sync:
                self.sync()
            return
        if self.schedule and msg.msg_type == "run.activate":
            request = ActivateRequest.model_validate(msg.payload)
            active, epoch = self.context
            if msg.run_id != request.run_id or request.run_id != active:
                ack = dict(run_id=request.run_id, status="REJECTED", error_code=5002)
            elif request.context_epoch != epoch:
                ack = dict(run_id=active, status="REJECTED", error_code=6005,
                           reason="CONTEXT_EPOCH_MISMATCH")
            else:
                ack = self.schedule.activate(active)
            if self.legacy:
                ack.pop("reason", None)
            ch.send("run.activate_ack", ack, reply_to=msg.msg_id, run_id=msg.run_id)
            if ack["status"] == "ACTIVATED" and self.sync:
                self.sync()
            return
        if self.recovery:
            return await self.recovery.receive(ch, msg)
        if self.local and msg.msg_type in ("peer.msg", "peer.ack"):
            return await self.local.deliver(msg)
        raise ValueError("控制帧类型错误")

    async def connect_loop(self):
        retry = 0
        while True:
            try:
                async with self.connect(self.url + "/ws/control") as ws:
                    if self.recovery or self.schedule:
                        state = self.recovery.snapshot() if self.recovery else self.state
                        self.hello = self.hello.model_copy(update=state.model_dump())
                    hello = Envelope(sender=self.name, target="ground", msg_type="agent.hello",
                                     payload=self.hello.wire(legacy=self.legacy))
                    await ws.send(hello.model_dump_json())
                    response = Envelope.model_validate_json(await asyncio.wait_for(ws.recv(), 5))
                    if (response.sender, response.target, response.msg_type, response.reply_to) != (
                            "ground", self.name, "ground.hello_ack", hello.msg_id):
                        raise ValueError("握手响应不匹配")
                    ack = Welcome.model_validate(response.payload)
                    if not ack.accepted:
                        self.trace("hello_rejected", ack.reason)
                        return
                    if self.recovery:
                        self.recovery.trace("welcome", ack.ground_boot_id, ack.reconcile_action, ack.expected_run_id)
                    else:
                        if ack.reconcile_action != "KEEP_AND_SYNC" or ack.expected_run_id != self.context[0]:
                            raise ValueError("运行上下文不匹配")
                    self.hello.last_ground_boot_id = ack.ground_boot_id
                    retry = 0
                    self.control = ch = Channel(self.name, "ground", ws.send, self.log, on_invalid=self.invalid_payload)
                    gate = EmergencyGate(ack.link_session_id, self.hello.agent_boot_id)

                    def sync():
                        self.state_seq += 1
                        state = self.recovery.snapshot() if self.recovery else self.state
                        if (not self.schedule and state.control_state == "ACTIVE"
                                and state.context_epoch == self.holding_epoch):
                            state = state.model_copy(update={"control_state":"HOLDING"})
                        ch.send("agent.state_sync", dict(**state.model_dump(), state_seq=self.state_seq))

                    self.sync = sync
                    if self.recovery:
                        self.recovery.sync = sync
                        sync()
                        self.recovery.results.flush(ch, reconnect=True)

                    async def snapshots():
                        if self.recovery:
                            await asyncio.sleep(1)
                        await periodic(1, sync)

                    pending = asyncio.Queue()

                    async def dispatch():
                        while True:
                            await self.handle_other(ch, await pending.get())

                    async with asyncio.TaskGroup() as jobs:
                        inflight = set()

                        def start_control(coro):
                            task = jobs.create_task(coro)
                            inflight.add(task)
                            task.add_done_callback(inflight.discard)

                        async def receive(msg):
                            if msg.msg_type == "control.stream":
                                logging.warning("忽略当前控制通道未处理的帧 %s", msg.msg_type)
                                return
                            if msg.msg_type == "control.emergency":
                                start_control(self.emergency(ch, gate, msg, time.monotonic()))
                            elif msg.msg_type == "control.discrete":
                                start_control(self.command(ch, msg, time.monotonic()))
                            elif msg.msg_type in ("run.start", "run.stop", "run.activate", "primitive.activate"):
                                # 立即失效，耗时的进程回收仍按队列顺序执行。
                                if (msg.msg_type == "run.stop" and self.schedule and msg.run_id
                                        and msg.run_id == msg.payload.get("run_id")):
                                    if not self.schedule.revoke(msg.run_id):
                                        self.schedule.mark_ended(msg.run_id)
                                pending.put_nowait(msg)
                            else:
                                await self.handle_other(ch, msg)

                        try:
                            tasks = [dispatch(), periodic(ack.heartbeat_interval_ms / 1000, ch.ping),
                                     snapshots(), self.streams(ack.link_session_id)]
                            if self.recovery:
                                tasks.append(periodic(0.25, lambda: self.recovery.results.flush(ch)))
                            tasks.append(watchdog(ch, ws.transport, self.trace, self.config))
                            await serve(ch, ws.recv, receive, *tasks)
                        except (ConnectionClosed, OSError, TimeoutError):
                            pass
                        finally:
                            for task in inflight:
                                task.cancel()
                            # 启动授权不能跨控制连接继承，已运行任务仍走原断联保护。
                            if self.schedule and self.schedule.active and not self.schedule.running:
                                run = self.schedule.active
                                self.schedule.revoke(run)
                                if self.recovery:
                                    await self.recovery.stop(run)
            except ssl.SSLCertVerificationError:
                raise
            except (ConnectionClosed, OSError, TimeoutError):
                pass
            except (ValueError, ExceptionGroup) as exc:
                if isinstance(exc, ExceptionGroup) and exc.subgroup(ssl.SSLCertVerificationError):
                    raise
                logging.warning("控制协议异常，退避重连", exc_info=True)
            if self.recovery:
                self.recovery.sync = None
            delays = self.config.backoff_s
            await asyncio.sleep(delays[min(retry, len(delays) - 1)])
            retry += 1
