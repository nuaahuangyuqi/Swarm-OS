"""一个经过认证的浏览器连接独占一个单机 Run。"""
import asyncio
import math
import secrets
import time
from contextlib import suppress
from typing import Annotated, Literal

from fastapi import WebSocket, WebSocketDisconnect
from pydantic import Field, ValidationError, model_validator

from swarm_common import AgentID, Stream, Wire, uid

from .preflight import GroundError

PACKAGE = "pkg.builtin.manual_control"
LEASE_SECONDS = 5
STREAM_TIMEOUT = 0.35
Axis = Annotated[float, Field(ge=-1, le=1, allow_inf_nan=False)]


async def send_json(ws, data):
    async with asyncio.timeout(0.5):
        await ws.send_json(data)


class Sticks(Wire):
    forward: Axis
    left: Axis
    up: Axis
    yaw: Axis

    def velocity(self):
        # BODY_FLU 正方向为前、左、上，正偏航向左。斜推也受水平合速度限制。
        scale = max(1.0, math.hypot(self.forward, self.left))
        return dict(vx_f_mps=self.forward / scale, vy_l_mps=self.left / scale,
                    vz_u_mps=self.up * 0.5, yaw_rate_radps=self.yaw * 0.5)


class Claim(Wire):
    token: str = Field(repr=False)
    agent_id: AgentID


class Request(Wire):
    seq: int = Field(ge=1)
    action: Literal["heartbeat", "release", "arm", "disarm", "takeoff", "hold", "land", "velocity", "resume"]
    sticks: Sticks | None = None
    alt_rel_m: float | None = Field(default=None, ge=0.5, le=10, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_action(self):
        if (self.action == "velocity") != (self.sticks is not None):
            raise ValueError("仅速度流需要四轴输入")
        if (self.action == "takeoff") != (self.alt_rel_m is not None):
            raise ValueError("仅起飞需要指定高度")
        return self


def blocked(node, action):
    t = node.latest
    if not node.fresh or not t or not node.sync or not node.sync.device_connected:
        return "设备未连接或遥测过期"
    if t["rc_override"]:
        return "遥控器已接管"
    health = t.get("flight_health") or {}
    state = node.sync.control_state
    if action == "resume":
        if state != "HOLDING" or health.get("failsafe") or not t["armed"] or not t["in_air"]:
            return "尚未满足保护悬停恢复条件"
        return
    if state == "HOLDING":
        return "机载端已进入保护悬停，请检查链路并手动恢复控制"
    if state != "ACTIVE":
        return f"当前控制状态为 {state}，未获动作授权"
    if action == "velocity":
        if "control.l1_velocity" not in node.sync.effective_capabilities:
            return "设备未提供速度控制能力"
        if not t["armed"] or not t["in_air"] or health.get("flight_phase") in ("ground", "taking_off", "landing"):
            return "请在起飞完成后启用摇杆"
        if health.get("local_position_ok") is False or not t.get("enu_pose"):
            return "本地定位无效"
    if action in ("arm", "takeoff", "velocity") and health.get("failsafe"):
        return "飞控保护已触发"
    if action in ("arm", "disarm", "release", "takeoff") and (t["in_air"] or health.get("landed") is False):
        return "请先确认已着陆"
    if action in ("arm", "release") and t["armed"]:
        return "已解锁，请先上锁"
    if action in ("disarm", "takeoff", "hold", "land") and not t["armed"]:
        return "设备未解锁"
    # PX4 在 taking_off 阶段可能尚未将 in_air 置真。
    lifting = health.get("flight_phase") == "taking_off" and health.get("landed") is False
    if action in ("hold", "land") and not (t["in_air"] or lifting):
        return "设备未在空中"
    if action == "arm" and health.get("armable") is False:
        return "飞控暂不允许解锁"


class Session:
    def __init__(self, ground, name, run):
        self.link = ground.link
        self.name = name
        self.run = run
        self.streaming = False
        self.offboard_seen = False
        self.history = []
        self.last_sample = None
        self.pending = None

    def status(self, status):
        if status.run_id != self.run.run_id:
            return
        item = next((entry for entry in self.history if entry["cmd_id"] == status.cmd_id), None)
        if not item or item["status"] not in (None, "RUNNING"):
            return
        item.update(status=status.status, message=status.message, error_code=status.error_code)
        if status.status != "RUNNING" and self.pending is item:
            self.pending = None
            # 动作回报可能比遥测更早到达，等待下一帧再允许操作。
            self.last_sample = self.link.nodes[self.name].latest

    async def command(self, req):
        # 执行状态可能先于 ACK 到达，分别记录，不能用受理覆盖终态。
        item = dict(cmd_id=uid("cmd"), action=req.action, outcome=None, status=None)
        if req.alt_rel_m is not None:
            item["alt_rel_m"] = req.alt_rel_m
        self.pending = item
        self.history = [item, *self.history[:19]]
        params = {"alt_rel_m": req.alt_rel_m} if req.action == "takeoff" else {}
        try:
            reply = await self.link.command(self.name, self.run, "control.basic", req.action, params,
                                            cmd_id=item["cmd_id"])
            item["outcome"] = reply.outcome
        finally:
            if item["outcome"] != "ACCEPTED" and self.pending is item:
                self.pending = None
        if not item["status"]:
            item.update(message=reply.message, error_code=reply.error_code)
        if reply.outcome == "TIMEOUT_UNKNOWN":
            item["message"] = "受理结果未知，请人工核对遥测，勿重复下发"
            return item["message"]
        return ""

    def velocity(self, node, sticks):
        payload = sticks.velocity()
        moving = any(payload.values())
        if moving and not self.streaming:
            return "启用摇杆时请先回中"
        if self.link.identity[self.name]["adapter_type"] == "px4_bridge":
            health = node.latest.get("flight_health") or {}
            confirmed = health.get("offboard") and node.latest["flight_mode"] == "OFFBOARD"
            if not confirmed and (moving or self.offboard_seen):
                return "未确认 OFFBOARD，请核对飞控状态"
            self.offboard_seen = bool(confirmed)
        frame = Stream(mode="velocity", frame="BODY_FLU", payload=payload, run_id=self.run.run_id,
                       seq=1, context_epoch=node.epoch, timestamp_ms=0)
        if not self.link.stream(self.name, self.run, frame):
            return "速度通道未就绪"
        self.streaming = True
        return ""

    async def center(self, node):
        # 流与普通悬停走不同连接。等零速帧发出后再探测一次流通道，
        # 避免悬停先到、迟到的速度帧又抢占悬停。超时走断连保护。
        channel = node.stream
        if not channel or channel.closed:
            raise GroundError(2001, "速度通道中断")
        if self.velocity(node, Sticks(forward=0, left=0, up=0, yaw=0)):
            raise GroundError(2001, "速度通道中断")
        async with asyncio.timeout(STREAM_TIMEOUT):
            while not channel.queue.empty():
                await asyncio.sleep(0.005)
                if channel.closed or node.stream is not channel:
                    raise GroundError(2001, "速度通道中断")
            channel.ping()
            if not channel.pings or channel.closed:
                raise GroundError(2001, "速度通道探测失败")
            probe = next(reversed(channel.pings))
            while probe in channel.pings:
                await asyncio.sleep(0.005)
                if channel.closed or node.stream is not channel:
                    raise GroundError(2001, "速度通道中断")
        self.streaming = False
        self.offboard_seen = False

    async def serve(self, ws):
        seq = 0
        error = ""
        while self.run.status == "RUNNING":
            busy = bool(self.pending) or self.last_sample is self.link.nodes[self.name].latest
            started = time.monotonic()
            await send_json(ws, dict(run_id=self.run.run_id, seq=seq, history=self.history,
                                    busy=busy, error=error, streaming=self.streaming))
            raw = await asyncio.wait_for(ws.receive_text(), STREAM_TIMEOUT if self.streaming else LEASE_SECONDS)
            try:
                req = Request.model_validate_json(raw)
            except ValidationError:
                if self.streaming:
                    raise
                error = "单机请求参数无效"
                continue
            if self.streaming and (req.seq != seq + 1 or req.action not in ("velocity", "hold", "land")):
                await send_json(ws, {"error": "摇杆输入中断，请核对悬停状态"})
                return
            if req.seq != seq + 1:
                error = "请求序号无效"
                continue
            seq = req.seq
            node = self.link.authorized(self.name, self.run)
            error = ""
            if req.action == "heartbeat":
                continue
            # 等待浏览器输入期间，上一动作可能已经完成并收到新遥测。
            busy = bool(self.pending) or self.last_sample is node.latest
            protect = req.action in ("hold", "land")
            error = "上一动作尚未确认" if busy and not protect else blocked(node, req.action)
            if not error and req.action == "velocity":
                if self.streaming and time.monotonic() - started > STREAM_TIMEOUT:
                    raise TimeoutError
                error = self.velocity(node, req.sticks)
            if self.streaming and node.sync and node.sync.control_state == "HOLDING":
                # 机载端已拦截过期流。保留原会话，必须显式恢复，绝不重播旧输入。
                self.streaming = False
                self.offboard_seen = False
                continue
            if error and self.streaming:
                await send_json(ws, {"error": error})
                return
            if error or req.action == "velocity":
                continue
            if self.streaming:
                await self.center(node)
            if req.action == "release":
                await self.link.scheduler.stop(self.run.run_id, "操作者释放")
                await send_json(ws, {"released": True})
                return
            error = await self.command(req)

    async def lost(self):
        # 急停等待回执时临时进入 STOPPING，若被拒绝可能恢复 RUNNING。
        while group := self.link.emergencies.get(self.run.run_id):
            await group["done"].wait()
        if self.run.status != "RUNNING":
            return
        node = self.link.nodes[self.name]
        t = node.latest or {}
        action = self.pending and self.pending["action"]
        if not action and t is self.last_sample and self.history:
            last = self.history[0]
            if last["status"] == "SUCCEEDED":
                action = last["action"]
        self.link.store.event(dict(code="MANUAL_LOST", source=self.name, severity="WARN",
                                   run_id=self.run.run_id, message="单机控制连接中断，请核对飞行状态"))
        try:
            # 不打断降落，不抢回遥控器，不自动上锁。
            if (node.epoch == self.link.scheduler.epochs.get(self.name)
                    and t.get("rc_override") is False and action != "land"
                    and (t.get("in_air") or action == "takeoff" or (t.get("armed") and not node.fresh))):
                await self.link.emergency(self.name, "TASK", "hold", target_run_id=self.run.run_id)
        finally:
            if self.run.status == "RUNNING":
                self.link.scheduler.finish(self.run, "STOPPED", "单机控制连接中断")


def mount_manual(ground):
    @ground.app.websocket("/ws/manual")
    async def manual(ws: WebSocket):
        if ws.headers.get("origin") not in ground.config.allowed_origins:
            await ws.close()
            return
        await ws.accept()
        try:
            raw = await asyncio.wait_for(ws.receive_text(), LEASE_SECONDS)
            claim = Claim.model_validate_json(raw)
            if not secrets.compare_digest(claim.token.encode(), ground.config.operator_token.encode()):
                await ws.close(code=1008)
                return
            run = await ground.scheduler.start(PACKAGE, [claim.agent_id], version="0.1.0")
            session = None
            try:
                if run.status != "RUNNING":
                    await send_json(ws, {"error": "单机任务启动失败，请查看事件日志"})
                    await ws.close()
                    return
                session = Session(ground, claim.agent_id, run)
                ground.link.manual = session
                await session.serve(ws)
            finally:
                if session is None:
                    ground.scheduler.finish(run, "STOPPED", "单机会话未建立")
                else:
                    if ground.link.manual is session:
                        ground.link.manual = None
                    await asyncio.shield(session.lost())
        except GroundError as exc:
            with suppress(WebSocketDisconnect, RuntimeError, TimeoutError):
                await send_json(ws, {"error": exc.body["message"]})
        except (ValidationError, TimeoutError):
            with suppress(WebSocketDisconnect, RuntimeError):
                await ws.close(code=1008)
            return
        except WebSocketDisconnect:
            return
        # 前端收到终态后也会主动关闭连接。
        with suppress(WebSocketDisconnect, RuntimeError):
            await ws.close()
