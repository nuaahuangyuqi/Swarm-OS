"""独立模拟节点，控制连接重建时重新绑定 stream，单独断流只换 stream。"""
import asyncio
import ssl
import time

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from swarm_common import Hello, Welcome, Envelope, Command, Stream, State, Ack, Emergency, uid
from .channel import Channel, periodic, serve
from .rpc import Ledger, reject
from .traffic import EmergencyGate
from .transport import noop, stamp_freshness, check_freshness, watchdog
from .config import CommConfig


class AgentClient:
    def __init__(self, url, hello: Hello, *, execute, telemetry, config=CommConfig(),
                 ssl_context=None, on_trace=noop, on_message=noop, on_stream=noop,
                 on_emergency=noop, supports_reason=True):
        self.url = self.stream_url = url.rstrip("/")
        self.hello, self.name = hello, hello.agent_id
        self.state = State(**hello.model_dump(include=set(State.model_fields)))
        self.execute, self.telemetry = execute, telemetry
        self.config, self.ssl_context = config, ssl_context
        self.trace, self.log = on_trace, on_message
        self.on_stream, self.on_emergency = on_stream, on_emergency
        self.supports_reason = supports_reason
        self.recovery = self.local = None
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
                        self.stamp(data, generated)
                        ch.send("agent.telemetry", data)

                    async def receive(msg):
                        if self.local and msg.msg_type == "peer.msg":
                            return await self.local.deliver(msg)
                        if msg.msg_type != "control.stream":
                            raise ValueError("下行帧类型错误")
                        run, epoch = self.context
                        if (msg.run_id != run or msg.payload["run_id"] != run
                                or msg.payload.get("context_epoch") != epoch):
                            self.trace("stream.context_reject", msg.msg_id)
                            return
                        if self.stream_epoch != epoch:
                            self.stream_epoch, self.received_seq = epoch, 0
                        if msg.payload["seq"] <= self.received_seq:
                            return
                        if not self.usable(msg):
                            if self.holding_epoch != epoch:
                                self.holding_epoch = epoch
                                self.trace("hold",epoch,self.received_seq)
                                self.sync()
                            return
                        if self.holding_epoch == epoch:
                            self.trace("held",epoch,self.received_seq)
                            return
                        frame = Stream.model_validate(msg.payload)
                        self.received_seq = frame.seq

                        self.on_stream(frame)

                    jobs = [periodic(1 / self.config.telemetry_hz, sample),
                            watchdog(ch, ws.transport, self.trace, self.config)]
                    await serve(ch, ws.recv, receive, *jobs)
            except (ConnectionClosed, OSError, TimeoutError):
                await asyncio.sleep(self.config.stream_retry_s)

    async def command(self, ch, msg, received):
        cmd = Command.model_validate(msg.payload)

        def check():
            active, epoch = self.context
            if ch is not self.control or ch.closed or not active or msg.run_id != active or cmd.run_id != active:
                return reject(cmd, 6001)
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
        payload = Emergency.model_validate(msg.payload)
        reason = gate.check(payload, *self.context, received, commit=False)
        if reason == "accepted":
            await self.before_dispatch(payload)
            if ch.closed or ch is not self.control:
                return
            reason = gate.check(payload, *self.context, received)
            if reason == "accepted":
                self.on_emergency(payload)
        accepted = reason == "accepted"
        self.trace("urgent", payload.cmd_id, self.context[0], reason)
        reasons = {"epoch": "CONTEXT_EPOCH_MISMATCH", "sequence": "STALE_SEQUENCE",
                   "ttl": "TTL_EXPIRED"}
        ack = Ack(cmd_id=payload.cmd_id, status="ACCEPTED" if accepted else "REJECTED",
                  reason=reasons.get(reason), message=reason, error_code=None if accepted else 6005)
        ch.send("control.emergency_ack", ack.wire(supports_reason=self.supports_reason), reply_to=msg.msg_id, run_id=msg.run_id)

    async def run(self):
        await self.connect_loop()

    async def handle_other(self, ch, msg):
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
                    if self.recovery:
                        self.hello = self.hello.model_copy(update=self.recovery.snapshot().model_dump())
                    hello = Envelope(sender=self.name, target="ground", msg_type="agent.hello",
                                     payload=self.hello.model_dump())
                    await ws.send(hello.model_dump_json())
                    response = Envelope.model_validate_json(await asyncio.wait_for(ws.recv(), 5))
                    if (response.sender, response.target, response.msg_type, response.reply_to) != (
                            "ground", self.name, "ground.hello_ack", hello.msg_id):
                        raise ValueError("握手响应不匹配")
                    ack = Welcome.model_validate(response.payload)
                    if not ack.accepted:
                        return
                    if self.recovery:
                        self.recovery.trace("welcome", ack.ground_boot_id, ack.reconcile_action, ack.expected_run_id)
                    else:
                        if ack.reconcile_action != "KEEP_AND_SYNC" or ack.expected_run_id != self.context[0]:
                            raise ValueError("运行上下文不匹配")
                    self.hello.last_ground_boot_id = ack.ground_boot_id
                    retry = 0
                    self.control = ch = Channel(self.name, "ground", ws.send, self.log)
                    gate = EmergencyGate(ack.link_session_id, self.hello.agent_boot_id)

                    def sync():
                        self.state_seq += 1
                        state = self.recovery.snapshot() if self.recovery else self.state
                        if state.context_epoch == self.holding_epoch:
                            state = state.model_copy(update={"control_state":"HOLDING"})
                        ch.send("agent.state_sync", dict(**state.model_dump(), state_seq=self.state_seq))
                        ch.send("event.report", {"event_id": uid("evt"), "pongs": ch.pongs,
                                                "stream_seq": self.received_seq})

                    self.sync = sync
                    if self.recovery:
                        self.recovery.sync = sync
                        sync()
                        self.recovery.results.flush(ch, reconnect=True)

                    async def snapshots():
                        if self.recovery:
                            await asyncio.sleep(1)
                        await periodic(1, sync)

                    async with asyncio.TaskGroup() as jobs:
                        async def receive(msg):
                            if msg.msg_type == "control.emergency":
                                jobs.create_task(self.emergency(ch, gate, msg, time.monotonic()))
                            elif msg.msg_type == "control.discrete":
                                jobs.create_task(self.command(ch, msg, time.monotonic()))
                            else:
                                await self.handle_other(ch, msg)

                        try:
                            tasks = [periodic(ack.heartbeat_interval_ms / 1000, ch.ping),
                                     snapshots(), self.streams(ack.link_session_id)]
                            if self.recovery:
                                tasks.append(periodic(0.25, lambda: self.recovery.results.flush(ch)))
                            tasks.append(watchdog(ch, ws.transport, self.trace, self.config))
                            await serve(ch, ws.recv, receive, *tasks)
                        except (ConnectionClosed, OSError, TimeoutError):
                            pass
            except ssl.SSLCertVerificationError:
                raise
            except (ConnectionClosed, OSError, TimeoutError):
                pass
            if self.recovery:
                self.recovery.sync = None
            delays = self.config.backoff_s
            await asyncio.sleep(delays[min(retry, len(delays) - 1)])
            retry += 1
