"""M4 v1.2 可靠协同。单个 Run 内按来源和目标去重，不重试控制请求。"""
import asyncio
import hashlib
import json
from collections import Counter, defaultdict

from websockets.exceptions import ConnectionClosed

from swarm_common import Envelope
from swarm_common.models import PeerAck, PeerMessage
from .rpc import RpcResult

ACK_TIMEOUT_S = 1.5
MAX_ATTEMPTS = 2
# 首发、一次补发，加上 100 ms 调度余量。中转记录和连接绑定共用此期限。
DELIVERY_WINDOW_S = ACK_TIMEOUT_S * MAX_ATTEMPTS + 0.1


class TopicQueue(asyncio.Queue):
    """在同一有界队列中按主题取首条，其他消息的相对顺序保持不变。"""
    def __init__(self, capacity):
        super().__init__(maxsize=capacity)
        self.changed = asyncio.Event()

    def put_nowait(self, item):
        super().put_nowait(item)
        self.changed.set()
        self.changed = asyncio.Event()

    def take(self, topic):
        for msg in self._queue:
            if topic is None or msg.payload["topic"] == topic:
                self._queue.remove(msg)
                self.task_done()
                return msg


class Inbox:
    """只登记成功入队的消息。每个序号空间保留最近 W 个位置，允许补齐空洞。"""
    def __init__(self, capacity=100, window=256):
        self.queue = TopicQueue(capacity)
        self.window = window
        self.high = Counter()
        self.seen = defaultdict(dict)

    def accept(self, msg):
        if msg.payload.get("delivery") != "RELIABLE":
            if self.queue.full():
                return "full"
            self.queue.put_nowait(msg)
            return "queued"
        key = msg.run_id, msg.payload["origin"], msg.target
        seq = msg.payload.get("peer_seq")
        high = self.high[key]
        if type(seq) is not int or seq < 1 or seq > high + self.window:
            return "jump"
        if seq <= high - self.window:
            return "stale"
        records = self.seen[key]
        raw = json.dumps(msg.payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
        fingerprint = msg.msg_id, hashlib.sha256(raw.encode()).digest()
        if seq in records:
            return "duplicate" if records[seq] == fingerprint else "conflict"
        if any(mid == msg.msg_id for mid, _ in records.values()):
            return "conflict"
        if self.queue.full():
            return "full"
        self.queue.put_nowait(msg)
        if seq > high:
            self.high[key] = seq
            for expired in range(high-self.window+1, seq-self.window+1):
                records.pop(expired, None)
        records[seq] = fingerprint
        return "queued"


def peer_ack(msg, status):
    accepted = status in ("queued", "duplicate")
    if status in ("jump", "stale"):
        reason = "window_exceeded"
    elif status in ("offline", "link_changed", "route"):
        reason = "offline"
    elif status in ("conflict", "invalid", "oversize"):
        reason = "conflict"
    elif accepted:
        reason = None
    elif status in ("full", "queue", "global", "rate", "bytes"):
        reason = "full"
    else:
        raise ValueError(f"未知协同回执状态: {status}")
    return PeerAck(msg_id=msg.msg_id, peer_seq=msg.payload["peer_seq"],
                   status="ACCEPTED" if accepted else "REJECTED",
                   reason=reason).model_dump(exclude_none=True)


def receipt(msg, status):
    data = peer_ack(msg, status)
    return Envelope(sender=msg.target, target=msg.payload["origin"], run_id=msg.run_id,
                    msg_type="peer.ack", reply_to=msg.msg_id, payload=data)


def local_refusal(msg, status):
    return Envelope(sender="ground", target=msg.sender, run_id=msg.run_id, msg_type="peer.ack",
                    reply_to=msg.msg_id, payload=peer_ack(msg, status))


class PeerSender:
    """一个业务进程对应一个 Run。单读协程调用 resolve，多个发送协程可并发等待。"""
    def __init__(self, host, run, members):
        self.host, self.run = host, run
        self.members = set(members) - {host}
        self.seq = Counter()
        self.pending = {}
        self.on_packet = None

    def packet(self, target, delivery, data, topic="default"):
        payload = dict(topic=topic, delivery=delivery, data=data)
        if delivery == "RELIABLE":
            if target == "broadcast":
                raise ValueError("可靠广播必须按宿主拆分")
            payload["peer_seq"] = self.seq[target] + 1
        PeerMessage.model_validate(payload)
        msg = Envelope(sender=self.host, target=target, run_id=self.run, msg_type="peer.msg",
                        payload=payload)
        if delivery == "RELIABLE":
            self.seq[target] += 1
        if self.on_packet:
            self.on_packet(msg)
        return msg

    def resolve(self, ack):
        pending = self.pending.get(ack.reply_to)
        if not pending:
            return
        seq, future = pending
        if (not future.done() and ack.msg_type == "peer.ack" and
                ack.run_id == self.run and ack.target == self.host and ack.sender == "ground"):
            body = PeerAck.model_validate(ack.payload)
            if body.msg_id == ack.reply_to and body.peer_seq == seq:
                future.set_result(body)

    async def reliable(self, ws, msg, current, *, retry_once=True):
        if (msg.msg_type != "peer.msg" or msg.payload.get("delivery") != "RELIABLE"
                or msg.run_id != self.run or msg.sender != self.host):
            raise ValueError("只能补发本任务的可靠协同消息")
        raw = msg.model_dump_json()
        future = asyncio.get_running_loop().create_future()
        self.pending[msg.msg_id] = msg.payload["peer_seq"], future
        sends = 0
        try:
            for _ in range(MAX_ATTEMPTS if retry_once else 1):
                if not current():
                    break
                try:
                    await ws.send(raw)
                    sends += 1
                    ack = await asyncio.wait_for(asyncio.shield(future), ACK_TIMEOUT_S)
                    accepted = ack.status == "ACCEPTED"
                    reason = ack.reason or ("queued" if accepted else "REJECTED")
                    if not accepted and sends > 1:
                        # 第二次被拒绝不能证明第一次没有入队。
                        break
                    outcome = "ACCEPTED" if accepted else "REJECTED"
                    code = 1001 if reason == "conflict" else None
                    return RpcResult(outcome, error_code=code, message=reason), reason, sends
                except TimeoutError:
                    continue
                except (OSError, ConnectionClosed):
                    break
            outcome = "TIMEOUT_UNKNOWN" if sends else "NOT_SENT"
            return RpcResult(outcome), outcome, sends
        finally:
            self.pending.pop(msg.msg_id)

    async def broadcast(self, ws, data, live, current, topic="default"):
        async def single(target):
            if target not in live:
                return target, RpcResult("REJECTED", message="offline")
            packet = self.packet(target, "RELIABLE", data, topic)
            result, _, _ = await self.reliable(ws, packet, current)
            return target, result
        return dict(await asyncio.gather(*(single(target) for target in sorted(self.members))))
