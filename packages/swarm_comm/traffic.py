"""M4 第二批。滑动一秒的业务预算、控制会话校验和流式背压。"""
import asyncio
from collections import deque
from time import monotonic

KIB = 1024


class Budget:
    def __init__(self, byte_limit, rate=None):
        self.byte_limit, self.rate = byte_limit, rate
        self.entries = deque()
        self.used = self.peak = self.peak_count = 0

    def admit(self, size):
        t = monotonic()
        while self.entries and t - self.entries[0][0] >= 1:
            self.used -= self.entries.popleft()[1]
        if self.rate and len(self.entries) >= self.rate:
            return "rate"
        if self.used + size > self.byte_limit:
            return "bytes"
        self.entries.append((t, size))
        self.used += size
        self.peak = max(self.peak, self.used)
        self.peak_count = max(self.peak_count, len(self.entries))
        return None


class EmergencyGate:
    """每次 control 握手重建。动作只交给外部模拟处理器。"""
    def __init__(self, link, boot):
        self.link, self.boot = link, boot
        self.seq = 0

    def check(self, payload, run, epoch, received, *, commit=True):
        if payload.link_session_id != self.link:
            return "link"
        if payload.expected_boot_id != self.boot:
            return "boot"
        if payload.context_epoch != epoch:
            return "epoch"
        if payload.scope == "TASK" and (not run or payload.target_run_id != run):
            return "run"
        if payload.emergency_seq <= self.seq:
            return "sequence"
        if (monotonic() - received) * 1000 > payload.ttl_ms:
            return "ttl"
        if commit:
            self.seq = payload.emergency_seq
        return "accepted"


async def monitor(channel, transport, record, *, rebuild):
    """独立于 writer 观察应用层写缓冲，写协程阻塞时也能触发断开。"""
    low, high = transport.get_write_buffer_limits()
    since = None
    peak = 0
    while True:
        await asyncio.sleep(0.01)
        t = monotonic()
        size = transport.get_write_buffer_size()
        peak = max(size, peak)
        slow = channel.writing_since and t - channel.writing_since > 0.1
        if since is None and (size >= high or slow):
            since = channel.writing_since or t
            if not rebuild:
                channel.pause_peers(True)
            record("high", size, 0)
        if since is None:
            continue
        if size <= low and not slow:
            if not rebuild:
                channel.pause_peers(False)
            record("drained", peak, t - since)
            since, peak = None, 0
        elif rebuild and t - since >= 1:
            record("abort", peak, t - since)
            transport.abort()
            return
