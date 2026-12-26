"""独立的本机 TCP 转发进程，直接限制 socket 读取，不解析消息。"""
import asyncio
import multiprocessing
import socket
from contextlib import asynccontextmanager
from urllib.parse import urlsplit


def relay_process(port, modes, ready):
    async def copy(reader, writer, index):
        while True:
            # 0 正常，1 停读，2 每 100 ms 仅放行 256 字节
            while modes[index] == 1:
                await asyncio.sleep(0.005)
            slow = modes[index] == 2
            if slow:
                await asyncio.sleep(0.1)
            data = await reader.read(256 if slow else 32768)
            if not data:
                return
            writer.write(data)
            await writer.drain()

    async def bridge(client, to_client, base):
        server, to_server = await asyncio.open_connection("127.0.0.1", port, limit=1024)
        for writer in (to_client, to_server):
            sock = writer.get_extra_info("socket")
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8192)
        tasks = [asyncio.create_task(copy(client, to_server, base)),
                 asyncio.create_task(copy(server, to_client, base+1))]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            for writer in (to_client, to_server):
                writer.transport.abort()

    async def serve():
        servers = [await asyncio.start_server(
            lambda r, w, i=i: bridge(r, w, i), "127.0.0.1", 0, limit=1024)
            for i in (0, 2)]
        ready.send([s.sockets[0].getsockname()[1] for s in servers])
        await asyncio.Event().wait()

    asyncio.run(serve())


class TcpRelay:
    def __init__(self):
        self.ctx = multiprocessing.get_context("spawn")
        self.modes = self.ctx.Array("i", 4, lock=False)

    @asynccontextmanager
    async def start(self, url):
        reader, writer = self.ctx.Pipe(duplex=False)
        proc = self.ctx.Process(target=relay_process, args=(urlsplit(url).port, self.modes, writer))
        proc.start()
        try:
            if not await asyncio.to_thread(reader.poll, 5):
                raise TimeoutError("本机 TCP 中转未启动")
            stream, control = reader.recv()
            self.stream_url = f"ws://127.0.0.1:{stream}"
            self.url = f"ws://127.0.0.1:{control}"
            yield
        finally:
            proc.terminate()
            proc.join(2)
            reader.close()
            writer.close()
