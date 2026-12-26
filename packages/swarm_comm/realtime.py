"""单进程内存状态和只读观察端。每个观察端独立写出，慢端不能阻塞通信。"""
import asyncio
import secrets
from collections import deque
from time import monotonic

from fastapi import WebSocket, WebSocketDisconnect


class RealtimeStateStore:
    def __init__(self, agents, token, origin, snapshot_provider=None):
        self.agents = agents
        self.current_main_run = None
        self.active_services = {}
        self.recent_events = deque(maxlen=500)
        self.token, self.origin = token, origin
        self.origins = {origin} if isinstance(origin, str) else set(origin)
        self.snapshot_provider = snapshot_provider
        self.clients = {}
        self.dropped = []

    def telemetry(self):
        return {k: dict(sample=node.latest, rtt_ms=node.control.last_rtt_ms if node.online else None)
                for k, node in self.agents.items()}

    def snapshot(self):
        if self.snapshot_provider:
            return self.snapshot_provider()
        agents = self.telemetry()
        for name, node in self.agents.items():
            agents[name].update(online=node.online, state=node.sync.model_dump() if node.sync else None)
        return dict(agents=agents, current_main_run=self.current_main_run,
                    active_services=self.active_services, recent_events=list(self.recent_events))

    def event(self, body):
        item = dict(body, recorded=monotonic())
        self.recent_events.append(item)
        for ws, queue in list(self.clients.items()):
            if queue.full():
                self.disconnect(ws, "queue")
            else:
                queue.put_nowait(item)

    def disconnect(self, ws, reason):
        if ws in self.clients:
            self.clients.pop(ws)
            transport = ws.scope["transport"]
            self.dropped.append((reason, transport.get_write_buffer_size()))
            transport.abort()

    async def observe(self, ws: WebSocket):
        await ws.accept()
        if ws.headers.get("origin") not in self.origins:
            return await ws.close(1008)
        try:
            token = await asyncio.wait_for(ws.receive_text(), 2)
            if not secrets.compare_digest(token.encode(), self.token.encode()):
                return await ws.close(1008)
            queue = asyncio.Queue(maxsize=128)
            self.clients[ws] = queue
            await ws.send_json(dict(msg_type="ui.snapshot", payload=self.snapshot()))
            deadline = monotonic() + 0.125
            while ws in self.clients:
                # 事件随到随发。到下一批遥测的时间独立计时，避免持续事件挤掉遥测。
                try:
                    async with asyncio.timeout_at(deadline):
                        if monotonic() >= deadline:
                            raise TimeoutError
                        event = await queue.get()
                    packet = dict(msg_type="ui.event", payload=event)
                except TimeoutError:
                    packet = dict(msg_type="ui.telemetry_batch", payload=self.telemetry())
                    deadline = monotonic() + 0.125
                await asyncio.wait_for(ws.send_json(packet), 0.5)
        except TimeoutError:
            if ws in self.clients:
                self.disconnect(ws, "write_timeout")
            else:
                await ws.close(1008)
        except (OSError, WebSocketDisconnect):
            pass
        finally:
            self.clients.pop(ws, None)
