"""Agent 侧只连接本机 UDS。ROS 与 MAVSDK 由伴生进程和驱动管理。"""
import asyncio
import json
import logging
import math
import time
from typing import Literal

from pydantic import Field
from swarm_common import FlightHealth, Sample, Stream, Wire, uid
from swarm_common.models import DeviceInfo

from .base import ExecResult


class Vehicle(Wire):
    connected: bool
    armed: bool
    in_air: bool
    landed: bool
    offboard: bool
    failsafe: bool
    failsafe_known: bool
    armable: bool
    health_known: bool
    local_position_ok: bool
    global_position_ok: bool
    home_position_ok: bool
    flight_mode: str
    status: str
    relative_altitude_m: float = Field(allow_inf_nan=False)
    flight_phase: Literal["ground", "taking_off", "airborne", "landing", ""]


class Odom(Wire):
    valid: bool
    pos_enu: list[float] = Field(min_length=3, max_length=3)
    vel_enu: list[float] = Field(min_length=3, max_length=3)
    quat_wxyz: list[float] = Field(min_length=4, max_length=4)


class GPS(Wire):
    valid: bool
    lat_deg: float
    lon_deg: float
    alt_amsl_m: float


class Battery(Wire):
    valid: bool
    percentage: float = Field(ge=0, le=100)


class StateFrame(Wire):
    type: Literal["state"]
    ts_mono_ms: int
    ros_state_fresh: bool
    px4_connected: bool
    vehicle_state: Vehicle
    odom: Odom
    gps: GPS
    battery: Battery


class CommandAck(Wire):
    type: Literal["cmd_ack"]
    req_id: str
    accepted: bool
    message: str


def encode(frame):
    return (json.dumps(frame, allow_nan=False) + "\n").encode()


class Px4BridgeAdapter:
    hardware_capabilities = ["telemetry.pose", "control.basic", "control.l1_velocity"]
    rc_override = False  # 当前驱动没有独立接管信号，不能据此判断接管安全。
    takeover_seen = False

    def __init__(self, offset, config, *, device_id, agent_id, source_type):
        self.offset = offset
        self.socket = config.get("bridge_socket", f"/run/swarm/px4_bridge_{device_id}.sock")
        self.state_timeout = config.get("state_timeout_ms", 1500) / 1000
        self.cmd_timeout = config.get("cmd_timeout_s", 5.0)
        self.max_speed = config.get("max_speed_mps", 2.0)
        self.max_vertical = config.get("max_vertical_speed_mps", 1.0)
        self.max_yaw = config.get("max_yaw_rate_radps", 1.0)
        self.alt_range = config.get("takeoff_alt_range_m", [0.5, 10.0])
        limits = (self.max_speed, self.max_vertical, self.max_yaw, self.cmd_timeout, self.state_timeout)
        if not all(math.isfinite(n) and n > 0 for n in limits) or self.state_timeout > 1.5:
            raise ValueError("速度和超时须为有限正数，状态超时不得超过 1500 ms")
        if len(self.alt_range) != 2 or not 0.5 <= self.alt_range[0] <= self.alt_range[1] <= 20:
            raise ValueError("无效起飞高度范围")
        self.device_profile = DeviceInfo(agent_id=agent_id, device_type="uav", source_type=source_type,
                                         adapter_type="px4_bridge", max_speed_mps=self.max_speed,
                                         takeoff_alt_range_m=self.alt_range)
        self.session_gen = 0
        self._task = self._writer = self._state = None
        self._pending = {}
        self._last_state = 0.0
        self._streaming = False

    @property
    def device_connected(self):
        state = self._state
        return (self._writer is not None and not self._writer.is_closing() and state is not None
                and state.ros_state_fresh and state.px4_connected and state.vehicle_state.connected
                and time.monotonic() - self._last_state <= self.state_timeout)

    @property
    def armed(self):
        return self._state is not None and self._state.vehicle_state.armed

    @property
    def in_air(self):
        return self._state is not None and self._state.vehicle_state.in_air

    @property
    def flight_mode(self):
        return self._state.vehicle_state.flight_mode.upper().removeprefix("FLIGHTMODE.") if self._state else ""

    @property
    def in_safe_hold(self):
        return self.device_connected and self.flight_mode == "HOLD" and not self._state.vehicle_state.offboard

    async def connect(self):
        if self._task is None:
            self._task = asyncio.create_task(self._run())

    async def disconnect(self):
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def _reset(self):
        if self._writer:
            self._writer.close()
        self._writer = self._state = None
        self._streaming = False
        for future in self._pending.values():
            if not future.done():
                future.set_exception(ConnectionError("BRIDGE_DISCONNECTED"))
        self._pending.clear()

    async def _run(self):
        delay = 0.5
        while True:
            try:
                reader, self._writer = await asyncio.open_unix_connection(self.socket)
                self.session_gen += 1
                delay = 0.5
                while raw := await reader.readline():
                    try:
                        self._receive(raw)
                    except (ValueError, OverflowError, RecursionError) as exc:
                        logging.warning("Bridge 非法帧 %s", type(exc).__name__)
            except (OSError, ValueError) as exc:
                logging.warning("BRIDGE_DISCONNECTED %s", exc)
            finally:
                self._reset()
            await asyncio.sleep(delay)
            delay = min(2, delay * 2)

    def _receive(self, raw):
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("需要对象")
        if data.get("type") == "cmd_ack":
            ack = CommandAck.model_validate(data)
            future = self._pending.get(ack.req_id)
            if future and not future.done():
                future.set_result(ack)
            return
        state = StateFrame.model_validate(data)
        odom, gps = state.odom, state.gps
        if not all(math.isfinite(n) for n in (*odom.pos_enu, *odom.vel_enu, *odom.quat_wxyz,
                                               gps.lat_deg, gps.lon_deg, gps.alt_amsl_m)):
            raise ValueError("非有限遥测")
        # 重复推送同一 ROS 快照不得续期。本机 UDS 两端共用单调时钟。
        if self._state and state.ts_mono_ms < self._state.ts_mono_ms:
            return
        now = time.monotonic()
        if state.ts_mono_ms > int(now * 1000):
            raise ValueError("状态时间超前")
        self._state = state
        self._last_state = state.ts_mono_ms / 1000

    def sample(self, session: str, seq: int) -> Sample:
        state = self._state
        vehicle = state.vehicle_state if state else None
        pose = health = z_up = None
        vel = {}
        if vehicle and self.device_connected:
            health = FlightHealth(flight_phase=vehicle.flight_phase or None, landed=vehicle.landed,
                                  offboard=vehicle.offboard, failsafe=vehicle.failsafe if vehicle.failsafe_known else None)
            if vehicle.health_known:
                for name in ("armable", "local_position_ok", "global_position_ok", "home_position_ok"):
                    setattr(health, name, getattr(vehicle, name))
            if state.odom.valid and not (self.offset and (self.offset.dx_m or self.offset.dy_m or self.offset.dyaw_rad)):
                x, y, z = state.odom.pos_enu
                vx, vy, vz = state.odom.vel_enu
                if self.offset:
                    z_up = z + self.offset.dz_m
                pose = dict(x_e_m=x, y_n_m=y, z_up_m=z_up, z_rel_m=vehicle.relative_altitude_m, yaw_rad=None)
                vel = dict(vx_e_mps=vx, vy_n_mps=vy, vz_u_mps=vz)
        gps = state.gps if state and state.gps.valid else None
        return Sample(session_id=f"{session}-{self.session_gen}", sample_seq=seq,
                      lat_deg=gps.lat_deg if gps else None, lon_deg=gps.lon_deg if gps else None,
                      alt_amsl_m=gps.alt_amsl_m if gps else None, z_up_m=z_up,
                      rel_alt_m=vehicle.relative_altitude_m if vehicle else 0.0, enu_pose=pose, enu_vel=vel,
                      armed=self.armed, in_air=self.in_air, flight_mode=self.flight_mode,
                      flight_health=health, rc_override=self.rc_override,
                      battery_percent=state.battery.percentage if state and state.battery.valid else None,
                      updated_at_ms=time.time_ns() // 1_000_000)

    async def _command(self, action, params):
        if not self.device_connected:
            raise ConnectionError("设备未连接")
        writer = self._writer
        key = uid("req")
        future = self._pending[key] = asyncio.get_running_loop().create_future()
        try:
            async with asyncio.timeout(self.cmd_timeout):
                writer.write(encode(dict(type="cmd", req_id=key, action=action, params=params)))
                await writer.drain()
                return await future
        finally:
            self._pending.pop(key, None)

    async def execute(self, action: str, params: dict, motion_token: int) -> ExecResult:
        if action not in ("arm", "disarm", "takeoff", "land", "hold", "offboard_start", "offboard_stop"):
            return ExecResult(False, 1001, "未知动作")
        if not self.device_connected:
            return ExecResult(False, 2002, "设备未连接")
        if action == "disarm" and self.in_air:
            return ExecResult(False, 2003, "空中禁止上锁")
        if action == "takeoff" and not self.armed:
            return ExecResult(False, 2003, "设备未解锁")
        payload = {}
        if action == "takeoff":
            height = params.get("alt_rel_m", params.get("altitude_rel_m", params.get("altitude_m", 2)))
            if type(height) not in (float, int) or not self.alt_range[0] <= height <= self.alt_range[1]:
                return ExecResult(False, 1001, "起飞高度超限")
            payload["altitude_m"] = height
        try:
            ack = await self._command(action, payload)
        except (TimeoutError, OSError) as exc:
            return ExecResult(False, 2002, f"命令结果未知 {type(exc).__name__}")
        return ExecResult(ack.accepted, None if ack.accepted else 2003, ack.message)

    async def _emergency(self, action):
        try:
            return (await self._command(action, {})).accepted
        except OSError as exc:
            # 急停未获反馈时由仲裁器走 TIMEOUT_UNKNOWN。
            raise TimeoutError from exc

    async def emergency_hold(self):
        return await self._emergency("hold")

    async def emergency_land(self):
        return await self._emergency("land")

    def send_stream(self, frame: Stream) -> bool:
        if not self.device_connected or not self.armed or not self.in_air or frame.mode != "velocity":
            return False
        body = frame.frame == "BODY_FLU"
        keys = ("vx_f_mps", "vy_l_mps", "vz_u_mps") if body else ("vx_e_mps", "vy_n_mps", "vz_u_mps")
        p = frame.payload
        if "vx_mps" in p:
            keys = ("vx_mps", "vy_mps", "vz_mps")
        x, y, z = (p.get(k) for k in keys)
        yaw = p.get("yaw_rate_radps", 0)
        if not all(type(n) in (int, float) and abs(n) < 1000 for n in (x, y, z, yaw)):
            return False
        if not body and self.offset and self.offset.dyaw_rad:
            # 非零偏航需要 T31 的逆旋转，不能直接当成本地 odom。
            return False
        if math.hypot(x, y) > self.max_speed or abs(z) > self.max_vertical or abs(yaw) > self.max_yaw:
            return False
        self._writer.write(encode(dict(type="cmd_vel", frame_id="base_link" if body else "odom",
                                       vx=x, vy=y, vz=z, yaw_rate=yaw)))
        self._streaming = True
        return True

    def cancel_motion(self):
        if self._streaming and self.device_connected:
            self._writer.write(encode(dict(type="cmd_vel", frame_id="base_link", vx=0, vy=0, vz=0, yaw_rate=0)))
        self._streaming = False

    def release_control(self):
        self.cancel_motion()
        if self.device_connected and self._state.vehicle_state.offboard:
            self._writer.write(encode(dict(type="cmd", req_id=uid("req"), action="offboard_stop", params={})))
