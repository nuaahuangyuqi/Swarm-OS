"""仅故障实验中转 A 的 WS 消息。在两个真实连接之间延迟指定消息。"""
import asyncio
import json
from contextlib import asynccontextmanager
from time import monotonic

from websockets.asyncio.client import connect
from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed


class Relay:
    def __init__(self):
        self.keep_stream = False
        self.orphaned = asyncio.Event()
        self.server_closed = asyncio.Event()
        self.delay_id = None
        self.delays = []

    @asynccontextmanager
    async def start(self, ground):
        self.ground = ground
        async with serve(self.bridge, "127.0.0.1", 0) as server:
            self.url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}"
            yield

    async def bridge(self, client):
        path = client.request.path
        async with connect(self.ground + path, proxy=None) as upstream:
            delayed = None

            async def deliver_later(raw):
                start = monotonic()
                await asyncio.sleep(1.7)
                self.delays.append((monotonic() - start) * 1000)
                await client.send(raw)

            async def forward(source, destination):
                nonlocal delayed
                try:
                    async for raw in source:
                        if source is upstream and self.delay_id and path == "/ws/control":
                            if json.loads(raw)["payload"].get("cmd_id") == self.delay_id:
                                # 只扣住目标帧，双向 ping/pong 必须仍然能通过。
                                self.delay_id = None
                                delayed = asyncio.create_task(deliver_later(raw))
                                continue
                        if destination is client and self.orphaned.is_set() and path == "/ws/stream":
                            if client.close_code is not None:
                                continue
                        await destination.send(raw)
                except ConnectionClosed:
                    return

            up = asyncio.create_task(forward(client, upstream))
            down = asyncio.create_task(forward(upstream, client))
            try:
                done, _ = await asyncio.wait([up, down], return_when=asyncio.FIRST_COMPLETED)
                if path == "/ws/stream" and self.keep_stream and up in done:
                    self.keep_stream = False
                    self.orphaned.set()
                    await asyncio.wait_for(upstream.wait_closed(), 5)
                    self.server_closed.set()
            finally:
                up.cancel()
                down.cancel()
                await asyncio.gather(up, down, return_exceptions=True)
                if delayed:
                    await delayed
