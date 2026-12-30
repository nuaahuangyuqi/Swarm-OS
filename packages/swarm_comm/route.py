"""按实际发给每个目标的 UTF-8 字节数核算，中转失败时明确拒绝可靠请求。"""
import asyncio
from collections import Counter, defaultdict, deque
from time import monotonic

from .delivery import DELIVERY_WINDOW_S, peer_ack
from .traffic import Budget, KIB


class LinkGuard:
    """1.5 秒等待、最多重投一次。只保留本次交付期限内的连接身份。"""
    def __init__(self):
        self.bindings = {}

    def same_link(self, msg, *links):
        key = msg.run_id, msg.sender, msg.msg_id
        if key not in self.bindings:
            self.bindings[key] = links
            asyncio.get_running_loop().call_later(DELIVERY_WINDOW_S, self.bindings.pop, key, None)
        return self.bindings[key] == links


class Uplink:
    """在 IPC 到网络的入口先限流。地面中转仍独立复核。"""
    def __init__(self):
        self.guard = LinkGuard()
        self.reliable = Budget(32*KIB,10)
        self.best = Budget(256*KIB,50)

    def send(self, msg, control, stream):
        if msg.msg_type == "peer.ack":
            if not control or control.closed:
                return "offline"
            return None if control.put(msg) else "queue"
        # 旧版本机 SDK 无 topic 参数，在出站时补齐线上必填字段。
        msg.payload.setdefault("topic", "default")
        reliable = msg.payload.get("delivery") == "RELIABLE"
        link = control if reliable else stream
        if not link or link.closed:
            return "offline"
        size = len(msg.model_dump_json().encode())
        if size > (8 if reliable else 64)*KIB:
            return "oversize"
        limit = (self.reliable if reliable else self.best).admit(size)
        if limit:
            return limit
        if reliable and not self.guard.same_link(msg,control.conn_id):
            return "link_changed"
        return None if link.put(msg) else "queue"


class Router:
    @property
    def forwarded(self):
        # 实验观测端按切片读取快照。
        return list(self._forwarded)

    def __init__(self, nodes, run):
        self.nodes, self.run = nodes, run
        self.closed = False
        self.running = None
        self.guard = LinkGuard()
        self.source = defaultdict(lambda: Budget(256 * KIB, 50))
        self.reliable = defaultdict(lambda: Budget(32 * KIB, 10))
        self.total = Budget(1024 * KIB)
        self.counts = Counter()
        self.receipts = {}
        self.expiry = {}
        self._forwarded = deque(maxlen=1024)

    def close(self):
        self.closed = True
        for timer in self.expiry.values():
            timer.cancel()
        self.expiry.clear()
        self.receipts.clear()

    def expire(self, key):
        self.receipts.pop(key, None)
        self.expiry.pop(key, None)
        self.counts["receipt_expired"] += 1

    def route(self, source, msg, stream):
        if (self.closed or not self.run or msg.run_id != self.run or msg.sender != source.name
                or source.name not in self.nodes):
            self.counts["unauthorized"] += 1
            return
        if msg.msg_type == "peer.ack":
            key = (msg.sender, msg.reply_to)
            if (not stream and msg.payload.get("msg_id") == msg.reply_to
                    and self.receipts.get(key) == (msg.target, msg.payload.get("peer_seq"))):
                self.receipts.pop(key)
                self.expiry.pop(key).cancel()
                channel = self.nodes[msg.target].control
                if not channel or channel.closed:
                    self.counts["sender_offline"] += 1
                    return
                channel.put(msg.model_copy(update={"sender": "ground"}))
                self.counts["ack"] += 1
            return

        if source.name == "ground":
            msg.payload.setdefault("topic", "default")
        reliable = msg.payload.get("delivery", "BEST_EFFORT") == "RELIABLE"

        def reject(reason):
            self.counts[reason] += 1
            if reliable and type(msg.payload.get("peer_seq")) is int and msg.payload["peer_seq"] >= 1:
                source.control.send("peer.ack", peer_ack(msg, reason),
                                    run_id=self.run, reply_to=msg.msg_id)

        if reliable == stream or msg.target == source.name or (reliable and msg.target == "broadcast"):
            return reject("route")
        if msg.target == "broadcast":
            targets = [k for k in self.nodes if k != source.name and
                       (self.running is None or k in self.running)]
        else:
            targets = [msg.target]
        if reliable and (type(msg.payload.get("peer_seq")) is not int or msg.payload["peer_seq"] < 1):
            return reject("invalid")
        ceiling = (8 if reliable else 64)*KIB
        size = len(msg.model_dump_json().encode())
        if size > ceiling:
            return reject("oversize")
        limit = (self.reliable if reliable else self.source)[source.name].admit(size)
        if limit:
            return reject(limit)
        for target in targets:
            if target not in self.nodes:
                return reject("route")
            node = self.nodes[target]
            out = node.control if reliable else node.stream
            if not out or out.closed:
                reject("offline")
                continue
            packet = msg.model_copy(update={"sender": "ground", "target": target,
                                           "payload": dict(msg.payload, origin=source.name)})
            nbytes = len(packet.model_dump_json().encode())
            if nbytes > ceiling:
                reject("oversize")
                continue
            if len(out.peers) >= 100 or out.peer_bytes + nbytes > 512*KIB:
                reject("queue")
                continue
            if reliable and self.running is not None and target not in self.running:
                reject("offline")
                continue
            if reliable and not self.guard.same_link(msg,source.control.conn_id,out.conn_id):
                reject("link_changed")
                continue
            if self.total.admit(nbytes):
                reject("global")
                continue
            out.put(packet)
            self._forwarded.append((monotonic(), target, msg.msg_id, nbytes))
            self.counts["forwarded"] += 1
            if reliable:
                key = target, msg.msg_id
                # 从首次转发计时，补发复用原记录，避免重置过期时间。
                if key not in self.expiry:
                    self.receipts[key] = source.name, msg.payload["peer_seq"]
                    self.expiry[key] = asyncio.get_running_loop().call_later(
                        DELIVERY_WINDOW_S, self.expire, key)
