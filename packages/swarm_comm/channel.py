"""每条连接独占一个写协程。两端共享心跳、路由身份和队列规则。"""
import asyncio
import logging
import time
from collections import deque

from pydantic import ValidationError

from swarm_common import Envelope, uid
from swarm_common.models import PAYLOAD_MODELS, RoutedPeerMessage
from .rpc import Calls

now = time.monotonic


async def periodic(period, callback):
    deadline = now()
    while True:
        callback()
        deadline += period
        if deadline < now():
            deadline = now() + period
        await asyncio.sleep(deadline - now())


class Channel:
    def __init__(self, local, remote, write, trace, *, stream=False, on_invalid=None, legacy=False):
        self.local, self.remote = local, remote
        self.write, self.trace = write, trace
        self.conn_id = uid("stream" if stream else "link", 16)
        self.queue = asyncio.Queue(maxsize=1 if stream else 0)
        self.urgent = deque()
        self.critical = deque()
        self.ack_count = 0
        self.waits = [0]*4
        self.paused = False
        self.pause_count = 0
        self.stream = stream
        self.on_invalid = on_invalid
        self.legacy = legacy
        self.peers = deque()
        self.peer_bytes = 0
        self.ready = asyncio.Event()
        self.writing_since = None
        self.last_peer_ping = None
        self.recent_ping_ids = deque(maxlen=12)
        self.calls = Calls()
        self.closed = False
        self.last_seen = now()
        self.pings = {}
        self.pongs = self.overwrites = self.max_depth = 0
        self.last_rtt_ms = 0
        self.writable = asyncio.Event()
        self.writable.set()

    def put(self, msg):
        if self.closed:
            return
        msg.check_run_id()
        if self.legacy and msg.msg_type in ("control.stream", "run.start"):
            fields = PAYLOAD_MODELS[msg.msg_type].new_fields
            msg.payload = {k: v for k, v in msg.payload.items() if k not in fields}
        if msg.msg_type == "peer.msg":
            size = len(msg.model_dump_json().encode())
            if len(self.peers) >= 100 or self.peer_bytes + size > 512 * 1024:
                return False
            self.peers.append((msg, size))
            self.peer_bytes += size
        elif msg.msg_type in ("control.emergency", "control.emergency_ack"):
            self.urgent.append(msg)
        elif (msg.msg_type in ("sys.ping", "sys.pong", "control.ack", "ground.hello_ack")
              or msg.msg_type.startswith("run.") and msg.msg_type.endswith("_ack")):
            self.critical.append(msg)
        else:
            if msg.msg_type == "peer.ack":
                if self.ack_count >= 100:
                    return False
                self.ack_count += 1
            if self.queue.full():
                self.queue.get_nowait()
                self.overwrites += 1
            self.queue.put_nowait(msg)
            self.max_depth = max(self.max_depth, self.queue.qsize())
        self.ready.set()
        self.trace("enqueue", msg)
        return True

    def send(self, kind, payload, *, reply_to=None, run_id=None):
        msg = Envelope(sender=self.local, target=self.remote, msg_type=kind,
                       payload=payload, reply_to=reply_to, run_id=run_id)
        self.put(msg)
        return msg

    def pause_peers(self, paused):
        if self.paused == paused:
            return
        self.paused = paused
        if paused:
            self.pause_count += 1
        elif self.peers:
            self.ready.set()

    def pop_next(self):
        # P0 始终优先。只有 P1–P3 之间的调度才计入防饥饿等待次数。
        if self.urgent:
            return self.urgent.popleft()
        pending = (False, bool(self.critical), not self.queue.empty(),
                   bool(self.peers) and not self.paused)
        available = [i for i, ready in enumerate(pending) if ready]
        if not available:
            return None
        oldest = max(available, key=self.waits.__getitem__)
        level = oldest if self.waits[oldest] >= 16 else available[0]
        self.waits = [v+1 if pending[i] and i != level else 0 for i,v in enumerate(self.waits)]
        if level == 1:
            return self.critical.popleft()
        if level == 2:
            msg = self.queue.get_nowait()
            if msg.msg_type == "peer.ack":
                self.ack_count -= 1
            return msg
        msg, size = self.peers.popleft()
        self.peer_bytes -= size
        return msg

    async def writer(self):
        while not self.closed:
            await self.ready.wait()
            await self.writable.wait()
            if self.closed:
                return
            msg = self.pop_next()
            if msg is None:
                self.ready.clear()
                continue
            if not self.closed and self.calls.before_write(msg):
                self.trace("write", msg)
                self.writing_since = now()
                await self.write(msg.model_dump_json())
                self.writing_since = None

    def ping(self):
        t = now()
        self.pings = {k: v for k, v in self.pings.items() if t - v[0] <= 5}
        msg = self.send("sys.ping", {"ping_id": uid("ping"), "sender_mono_ms": int(t * 1000)})
        self.pings[msg.msg_id] = t, msg.payload["ping_id"]
        self.recent_ping_ids.append((msg.payload["ping_id"], t))

    def echo(self, generated):
        if not self.last_peer_ping:
            return None, None
        ping, received = self.last_peer_ping
        return ping, int((generated - received)*1000)

    def age_bound(self, ping, age_ms, received, margin_ms=2):
        # 仅使用本机时间间隔，向下取整的发送端等待时长不能包含发送队列时间。
        sent = next((t for key,t in self.recent_ping_ids if key == ping), None)
        if sent is None or type(age_ms) is not int or age_ms < 0:
            return None
        bound = (received - sent)*1000 - age_ms + margin_ms
        return bound if bound >= 0 else None

    def receive(self, raw):
        try:
            msg = Envelope.model_validate_json(raw)
        except ValidationError:
            logging.warning("1001 INVALID_SCHEMA: envelope")
            return
        peer = msg.msg_type in ("peer.msg", "peer.ack")
        routed = peer and self.local == "ground"
        if msg.sender != self.remote or (not routed and msg.target != self.local):
            raise ValueError("连接身份不符")
        try:
            msg.check_run_id()
            model = PAYLOAD_MODELS.get(msg.msg_type)
            if msg.msg_type == "peer.msg" and self.remote == "ground":
                model = RoutedPeerMessage
            # 流数据由消费端在移除实验探针后校验。
            if model and not (self.stream and msg.msg_type in ("agent.telemetry", "control.stream")):
                model.model_validate(msg.payload)
        except ValueError:
            logging.warning("1001 INVALID_SCHEMA: %s %s", msg.msg_type, msg.msg_id)
            if self.on_invalid:
                self.on_invalid(self, msg)
            return
        self.trace("receive", msg)
        self.last_seen = now()
        if msg.msg_type == "sys.ping":
            self.last_peer_ping = msg.payload["ping_id"], now()
            self.send("sys.pong", msg.payload, reply_to=msg.msg_id)
        elif msg.msg_type == "sys.pong":
            match = self.pings.pop(msg.reply_to, None)
            if match and match[1] == msg.payload["ping_id"]:
                self.pongs += 1
                self.last_rtt_ms = (now() - match[0]) * 1000
        elif msg.msg_type in ("control.ack", "control.emergency_ack"):
            self.calls.resolve(msg)
        else:
            return msg

    def close(self):
        self.closed = True
        self.calls.disconnect()
        self.urgent.clear()
        self.critical.clear()
        self.ack_count = 0
        self.peers.clear()
        self.peer_bytes = 0
        while not self.queue.empty():
            self.queue.get_nowait()
        self.writable.set()
        self.ready.set()


async def serve(channel, read, on_message, *jobs):
    """一个连接的读写和定时任务同生共死，退出时收回所有任务。"""
    async def reader():
        while not channel.closed:
            async with asyncio.timeout(None if channel.stream else 5):
                raw = await read()
            msg = channel.receive(raw)
            if msg:
                if channel.stream and msg.msg_type in ("agent.telemetry", "control.stream"):
                    msg._arrived = now()
                    if latest.full():
                        latest.get_nowait()
                        channel.skipped += 1
                    latest.put_nowait(msg)
                else:
                    await on_message(msg)

    async def consume():
        while True:
            await on_message(await latest.get())

    if channel.stream:
        latest = asyncio.Queue(maxsize=1)
        channel.skipped = 0
        jobs = (*jobs, consume())
    tasks = [asyncio.create_task(job) for job in (reader(), channel.writer(), *jobs)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            task.result()
    finally:
        channel.close()
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
