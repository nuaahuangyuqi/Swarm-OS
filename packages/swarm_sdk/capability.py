"""每个标签只保留最新观测，等待者共享下一次更新通知。"""
import asyncio
import time

from swarm_comm.local import CapabilityData, CapabilityPublish


class Capability:
    def __init__(self, sdk):
        self.sdk = sdk
        self.cache = {}
        self.changed = {}

    async def publish(self, tag, value):
        data = CapabilityPublish(tag=tag, value=value)
        await self.sdk._send("capability.publish", data.model_dump(exclude_none=True))

    async def subscribe(self, tag):
        await self.sdk._send("capability.subscribe", dict(tag=tag))

    def update(self, data: CapabilityData):
        # 重订阅重放同一帧不能让旧数据变新。发布者和 SDK 均在同一宿主。
        previous = self.cache.get(data.tag)
        if previous and previous[0] == data:
            return
        received = time.monotonic()
        age = time.time() - data.updated_at_ms / 1000
        # 墙钟回拨或时间戳早于本机单调时钟起点时，保留数据但不保证新鲜度。
        sampled = received - age if 0 <= age <= received else None
        self.cache[data.tag] = data, sampled
        self._wake(data.tag)

    def _wake(self, tag):
        for event in self.changed.pop(tag, ()):
            event.set()

    def lost(self, tags):
        for tag in tags:
            self.cache.pop(tag, None)
            self._wake(tag)

    def latest(self, tag, max_age_s=None) -> CapabilityData | None:
        entry = self.cache.get(tag)
        if entry is None:
            return None
        if max_age_s is not None and (entry[1] is None or time.monotonic() - entry[1] > max_age_s):
            return None
        return entry[0].model_copy(deep=True)

    async def wait(self, tag, timeout=None) -> CapabilityData | None:
        self.sdk._check_connection()
        event = asyncio.Event()
        waiters = self.changed.setdefault(tag, set())
        waiters.add(event)
        try:
            if await self.sdk._wait(event.wait(), timeout):
                return self.latest(tag)
        finally:
            waiters.discard(event)
            if not waiters and self.changed.get(tag) is waiters:
                del self.changed[tag]
