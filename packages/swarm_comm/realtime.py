"""单进程内存状态和只读观察端。每个观察端独立写出，慢端不能阻塞通信。"""
import asyncio
import secrets
from collections import deque
from contextlib import suppress
from time import monotonic, time_ns

from fastapi import WebSocket, WebSocketDisconnect

from swarm_common import uid
from swarm_common.models import SystemEvent


def frame(kind, data):
    return dict(type=kind, ts_ms=time_ns() // 1_000_000, data=data)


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
        self.dropped = deque(maxlen=256)
        self.closing = set()

    def telemetry(self):
        batch = {}
        for name, node in self.agents.items():
            sample = node.latest or {}
            batch[name] = dict(agent_online=node.online, device_connected=bool(node.sync and node.sync.device_connected),
                               telemetry_freshness="FRESH" if node.fresh else "STALE",
                               control_state=node.sync.control_state if node.sync else "IDLE",
                               rtt_ms=node.control.last_rtt_ms if node.online else None,
                               rel_alt_m=sample.get("rel_alt_m"), z_up_m=sample.get("z_up_m"),
                               flight_mode=sample.get("flight_mode"), flight_health=sample.get("flight_health"),
                               enu_pose=sample.get("enu_pose"), battery_percent=sample.get("battery_percent"),
                               armed=sample.get("armed"), in_air=sample.get("in_air"),
                               rc_override=sample.get("rc_override"), sample_seq=sample.get("sample_seq"),
                               session_id=sample.get("session_id"))
        return batch

    def snapshot(self):
        if self.snapshot_provider:
            return self.snapshot_provider()
        agents = self.telemetry()
        for name, node in self.agents.items():
            agents[name].update(telemetry=node.latest, state=node.sync.model_dump() if node.sync else None)
        return dict(agents=agents, current_main_run=self.current_main_run,
                    active_services=self.active_services, recent_events=list(self.recent_events))

    def event(self, body):
        # 地面调度和实验事件的业务字段归入 detail，端侧正式事件沿用原 ID 和时间。
        fields = {k: v for k, v in body.items() if k in SystemEvent.model_fields}
        extra = {k: v for k, v in body.items() if k not in SystemEvent.model_fields and k != "recorded"}
        if extra:
            detail = fields.get("detail")
            if isinstance(detail, str):
                extra["detail"] = detail
            elif detail:
                extra.update(detail)
            fields["detail"] = extra
        fields.setdefault("event_id", uid("evt"))
        fields.setdefault("timestamp_ms", time_ns() // 1_000_000)
        fields.setdefault("source", "ground")
        fields.setdefault("severity", "INFO")
        fields.setdefault("title", body.get("message") or str(body["code"]))
        item = SystemEvent.model_validate(fields).model_dump()
        self.recent_events.append(item)
        for ws, queue in list(self.clients.items()):
            if queue.full():
                self.disconnect(ws, "queue")
            else:
                queue.put_nowait(item)

    def disconnect(self, ws, reason):
        if ws in self.clients:
            self.clients.pop(ws)
            transport = ws.scope.get("transport")
            if transport is None:
                self.dropped.append((reason, 0))
                task = asyncio.create_task(self.close_slow(ws))
                self.closing.add(task)
                task.add_done_callback(self.closing.discard)
                return
            self.dropped.append((reason, transport.get_write_buffer_size()))
            transport.abort()

    @staticmethod
    async def close_slow(ws):
        with suppress(WebSocketDisconnect, RuntimeError, OSError):
            await ws.close(1013)

    async def observe(self, ws: WebSocket):
        if ws.headers.get("origin") not in self.origins:
            return await ws.close(1008)
        await ws.accept()
        try:
            token = await asyncio.wait_for(ws.receive_text(), 2)
            if not secrets.compare_digest(token.encode(), self.token.encode()):
                return await ws.close(1008)
            queue = asyncio.Queue(maxsize=128)
            self.clients[ws] = queue
            await asyncio.wait_for(ws.send_json(frame("ui.snapshot", self.snapshot())), 0.5)
            deadline = monotonic() + 0.125
            while ws in self.clients:
                # 事件随到随发。到下一批遥测的时间独立计时，避免持续事件挤掉遥测。
                try:
                    async with asyncio.timeout_at(deadline):
                        if monotonic() >= deadline:
                            raise TimeoutError
                        event = await queue.get()
                    packet = frame("ui.event", event)
                except TimeoutError:
                    packet = frame("ui.telemetry_batch", self.telemetry())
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
