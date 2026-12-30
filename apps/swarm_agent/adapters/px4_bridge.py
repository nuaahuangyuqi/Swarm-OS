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
    percentage: float = Field(allow_inf_nan=False)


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
    MANUAL_MODES = {"MANUAL", "ALTCTL", "POSCTL", "STABILIZED", "ACRO", "RATTITUDE"}

    def __init__(self, offset, config, *, device_id, agent_id, source_type):
        self.offset = offset
        if offset and not all(map(math.isfinite, offset.model_dump().values())):
            raise ValueError("坐标偏置必须有限")
        self.calibrated = config.get("common_height_calibrated") is True
        self.jump_limit = config.get("position_jump_m", 5.0)
        self.confirm_timeout = config.get("offboard_confirm_timeout_s", 1.0)
        if not 0 < self.confirm_timeout <= 1.0:
            raise ValueError("Offboard 遥测确认时间须在 (0, 1] 秒内")
        self.stable_s = config.get("stable_airborne_s", 0.5)
        self.stable_vz = config.get("stable_max_vz_mps", 0.35)
        self.socket = config.get("bridge_socket", f"/run/swarm/px4_bridge_{device_id}.sock")
        self.state_timeout = config.get("state_timeout_ms", 1500) / 1000
        self.cmd_timeout = config.get("cmd_timeout_s", 10.0)
        self.takeoff_tolerance = config.get("takeoff_tolerance_m", 0.1) if source_type == "real" else 0.1
        self._write_lock = asyncio.Lock()
        self._enter_task = None
        self.run_active = lambda: False
        self.max_speed = config.get("max_speed_mps", 2.0)
        self.max_vertical = config.get("max_vertical_speed_mps", 1.0)
        self.max_yaw = config.get("max_yaw_rate_radps", 1.0)
        self.alt_range = config.get("takeoff_alt_range_m", [0.5, 10.0])
        limits = (self.takeoff_tolerance, self.max_speed, self.max_vertical, self.max_yaw, self.cmd_timeout,
                  self.state_timeout, self.jump_limit, self.stable_s, self.stable_vz)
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
        self._source_seq = self._updated_ms = 0
        self._expiry = self._stable_since = self._fault = None
        self._streaming = self.takeover_seen = self.control_lost = self.position_fault = False
        self.offboard_state = "OFFBOARD_IDLE"
        self.offboard_gen = 0
        self._offboard_confirmed = False
        self._confirm_timer = None
        self.on_fault = None

    @property
    def dyaw(self):
        return self.offset.dyaw_rad if self.offset else 0

    def _link_fault(self):
        if self._writer is None or self._writer.is_closing():
            return "BRIDGE_DISCONNECTED"
        state = self._state
        if (not state or not state.ros_state_fresh
                or time.monotonic() - state.ts_mono_ms / 1000 > self.state_timeout):
            return "ROS_STATE_STALE"
        if not state.px4_connected or not state.vehicle_state.connected:
            return "PX4_DISCONNECTED"

    @property
    def device_connected(self):
        return self._link_fault() is None

    @property
    def rc_override(self):
        return self.flight_mode in self.MANUAL_MODES

    @property
    def failsafe(self):
        if self._state and self._state.vehicle_state.failsafe_known:
            return self._state.vehicle_state.failsafe

    @property
    def live_fault(self):
        if self.rc_override:
            return "RC_OVERRIDE"
        if self.failsafe:
            return "FAILSAFE"

    def can_reset_run_faults(self):
        if not (self.control_lost or self.position_fault or self.takeover_seen):
            return True
        v = self._state.vehicle_state
        position_ok = self._state.odom.valid and v.health_known and v.local_position_ok
        return (not self.run_active() and v.landed and not v.in_air and not v.armed
                and not v.offboard and (not self.position_fault or position_ok))

    def reset_run_faults(self):
        self.control_lost = self.position_fault = self.takeover_seen = False
        self._fault = None

    @property
    def safety_fault(self):
        if self.live_fault:
            return self.live_fault
        if self.control_lost:
            return "CONTROL_LOST"
        if self.position_fault:
            return "POSITION_FAULT"
        if self.takeover_seen:
            return "RC_OVERRIDE"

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
        if self._enter_task:
            self._enter_task.cancel()
            await asyncio.gather(self._enter_task, return_exceptions=True)
            self._enter_task = None
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    def _set_fault(self, reason):
        if reason == self._fault:
            return
        self._fault = reason
        if not reason:
            return
        self._stable_since = None
        self.release_control()
        for future in self._pending.values():
            if not future.done():
                future.set_exception(ConnectionError(reason))
        self._pending.clear()
        logging.warning("PX4 %s", reason)
        if self.on_fault:
            self.on_fault(reason)

    def _expire(self):
        self._set_fault(self._link_fault() or self.safety_fault)

    def _reset(self):
        if self._expiry:
            self._expiry.cancel()
        if self._writer:
            self._writer.close()
        self._writer = self._state = None
        self._set_fault("BRIDGE_DISCONNECTED")

    async def _run(self):
        delay = 0.5
        while True:
            try:
                reader, self._writer = await asyncio.open_unix_connection(self.socket)
                self.session_gen += 1
                self._source_seq = self._updated_ms = 0
                self._expiry = asyncio.get_running_loop().call_later(self.state_timeout, self._expire)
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
        previous = self._state
        if previous and state.ts_mono_ms == previous.ts_mono_ms:
            # 重发只能使链路失效，不能替换样本、续期或解除保护。
            if not state.ros_state_fresh:
                previous.ros_state_fresh = False
            if not state.px4_connected or not state.vehicle_state.connected:
                previous.px4_connected = False
            self._expire()
            return
        # 事件循环滞后时，新帧可能先于超时回调到达，仍需撤销旧授权。
        if previous and now - previous.ts_mono_ms / 1000 > self.state_timeout:
            self._expire()
        self._state = state
        self._source_seq += 1
        self._updated_ms = time.time_ns() // 1_000_000
        self._expiry.cancel()
        stamp = state.ts_mono_ms / 1000
        self._expiry = asyncio.get_running_loop().call_later(
            stamp + self.state_timeout - now, self._set_fault, "ROS_STATE_STALE")
        if not self.device_connected:
            self._expire()
            return
        self._update_safety(previous)

    def _update_safety(self, previous):
        state = self._state
        v, odom = state.vehicle_state, state.odom
        controlling = self.run_active() or self.offboard_state != "OFFBOARD_IDLE"
        if controlling:
            self.takeover_seen |= self.rc_override
        if self.offboard_state != "OFFBOARD_IDLE":
            # 遥测与服务回执可乱序。仅首次确认前允许模式滞后。
            in_mode = v.offboard and self.flight_mode == "OFFBOARD"
            if in_mode:
                self._offboard_confirmed = True
                self._cancel_confirmation()
            lost_mode = self._offboard_confirmed and not in_mode
            if (lost_mode or not v.armed or not v.in_air) and not self.rc_override and not self.failsafe:
                self.control_lost = True
        if controlling and previous and self._fault is None:
            old = previous.vehicle_state
            lost = old.health_known and old.local_position_ok and v.health_known and not v.local_position_ok
            jumped = (previous.odom.valid and odom.valid
                      and math.dist(previous.odom.pos_enu, odom.pos_enu) > self.jump_limit)
            if lost or jumped or (self.offboard_state != "OFFBOARD_IDLE" and not odom.valid):
                self.position_fault = True
        self._set_fault(self.safety_fault)
        if (self.safety_fault or not v.armed or not v.in_air or not odom.valid
                or v.flight_phase in ("ground", "taking_off", "landing")
                or (v.health_known and not v.local_position_ok) or abs(odom.vel_enu[2]) > self.stable_vz):
            self._stable_since = None
        elif self._stable_since is None:
            self._stable_since = state.ts_mono_ms

    @staticmethod
    def _rotate(x, y, angle):
        c, s = math.cos(angle), math.sin(angle)
        return c*x - s*y, s*x + c*y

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
            if state.odom.valid:
                x, y, z = state.odom.pos_enu
                vx, vy, vz = state.odom.vel_enu
                x, y = self._rotate(x, y, self.dyaw)
                vx, vy = self._rotate(vx, vy, self.dyaw)
                if self.offset:
                    x += self.offset.dx_m
                    y += self.offset.dy_m
                if self.calibrated:
                    z_up = z + self.offset.dz_m if self.offset else z
                w, qx, qy, qz = state.odom.quat_wxyz
                yaw = math.atan2(2*(w*qz + qx*qy), 1 - 2*(qy*qy + qz*qz))
                pose = dict(x_e_m=x, y_n_m=y, z_up_m=z_up, z_rel_m=vehicle.relative_altitude_m,
                            yaw_rad=math.remainder(yaw + self.dyaw, math.tau))
                vel = dict(vx_e_mps=vx, vy_n_mps=vy, vz_u_mps=vz)
        gps = state.gps if state and state.gps.valid else None
        if gps and (abs(gps.lat_deg) > 90 or abs(gps.lon_deg) > 180):
            gps = None
        # Sample 序号从 1 开始，首帧前的占位数据使用独立会话。
        session_id = f"{session}-{self.session_gen}" if self._source_seq else f"{session}-waiting"
        return Sample(session_id=session_id, sample_seq=self._source_seq or 1,
                      lat_deg=gps.lat_deg if gps else None, lon_deg=gps.lon_deg if gps else None,
                      alt_amsl_m=gps.alt_amsl_m if gps else None, z_up_m=z_up,
                      rel_alt_m=vehicle.relative_altitude_m if vehicle else 0.0, enu_pose=pose, enu_vel=vel,
                      armed=self.armed, in_air=self.in_air, flight_mode=self.flight_mode,
                      flight_health=health, rc_override=self.rc_override,
                      battery_percent=min(100, max(0, state.battery.percentage)) if state and state.battery.valid else None,
                      updated_at_ms=self._updated_ms)

    async def _command(self, action, params):
        if not self.device_connected:
            raise ConnectionError("设备未连接")
        writer = self._writer
        key = uid("req")
        generation = self.offboard_gen
        future = asyncio.get_running_loop().create_future()
        try:
            timeout = max(9.5, self.cmd_timeout) if action in ("takeoff", "land") else self.cmd_timeout
            async with asyncio.timeout(timeout):
                async with self._write_lock:
                    if writer is not self._writer or not self.device_connected:
                        raise ConnectionError("设备已断连")
                    # 等待写锁期间可能已经撤权，不能补发旧的启动命令。
                    if action == "offboard_start" and generation != self.offboard_gen:
                        raise ConnectionError("Offboard 启动已撤销")
                    if self.live_fault:
                        raise ConnectionError(self.live_fault)
                    self._pending[key] = future
                    writer.write(encode(dict(type="cmd", req_id=key, action=action, params=params)))
                    await writer.drain()
                return await future
        finally:
            self._pending.pop(key, None)

    async def execute(self, action: str, params: dict, motion_token: int) -> ExecResult:
        if action not in ("arm", "disarm", "takeoff", "land", "hold"):
            return ExecResult(False, 1001, "未知动作")
        if not self.device_connected:
            return ExecResult(False, 2002, "设备未连接")
        v = self._state.vehicle_state
        if self.safety_fault:
            return ExecResult(False, 2004, self.safety_fault)
        if action == "arm" and not (v.health_known and v.armable):
            return ExecResult(False, 2003, "解锁健康检查未通过")
        if action == "disarm" and (self.in_air or not v.landed):
            return ExecResult(False, 2003, "空中禁止上锁")
        if action == "takeoff" and self.in_air:
            return ExecResult(False, 2003, "设备已在空中")
        if action == "takeoff" and not self.armed:
            return ExecResult(False, 2003, "设备未解锁")
        if action in ("hold", "land"):
            self._leave_offboard()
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

    def prepare_emergency(self):
        self._leave_offboard()

    async def _emergency(self, action):
        if not self.device_connected or self.live_fault or (self.run_active() and self.takeover_seen):
            return False
        if self.offboard_state != "OFFBOARD_IDLE":
            self._leave_offboard()
        try:
            return (await self._command(action, {})).accepted
        except OSError as exc:
            # 急停未获反馈时由仲裁器走 TIMEOUT_UNKNOWN。
            raise TimeoutError from exc

    async def emergency_hold(self):
        return await self._emergency("hold")

    async def emergency_land(self):
        return await self._emergency("land")

    async def _enter(self, session, generation):
        def current():
            return (session == self.session_gen and generation == self.offboard_gen
                    and self.offboard_state == "OFFBOARD_ENTERING")

        if not current():
            return
        try:
            ack = await self._command("offboard_start", {})
            reason = None if ack.accepted else "OFFBOARD_REJECTED"
        except (TimeoutError, OSError):
            reason = "OFFBOARD_TIMEOUT"
        if not current():
            if (not reason and session == self.session_gen and self.device_connected
                    and not self.live_fault and not self.takeover_seen and not self.control_lost
                    and self.flight_mode not in ("LAND", "RETURN_TO_LAUNCH")):
                self._stop_offboard()
            return
        if not self.device_connected:
            self._expire()
        elif reason:
            self._set_fault(reason)
        else:
            self.offboard_state = "OFFBOARD_ACTIVE"
            if not self._offboard_confirmed:
                self._confirm_timer = asyncio.get_running_loop().call_later(
                    self.confirm_timeout, self._confirmation_timeout)

    def _confirmation_timeout(self):
        if not self.device_connected:
            self._expire()
            return
        self.control_lost = True
        self._set_fault("CONTROL_LOST")

    def _cancel_confirmation(self):
        if self._confirm_timer:
            self._confirm_timer.cancel()
            self._confirm_timer = None

    def _velocity(self, frame: Stream):
        if frame.frame not in ("ENU", "BODY_FLU"):
            return False
        if not self.device_connected or not self.armed or not self.in_air or frame.mode != "velocity":
            return False
        if self.safety_fault or not self._state.odom.valid:
            return False
        if self.offboard_state == "OFFBOARD_IDLE":
            if self._stable_since is None or self._state.ts_mono_ms - self._stable_since < self.stable_s * 1000:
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
        if math.hypot(x, y) > self.max_speed or abs(z) > self.max_vertical or abs(yaw) > self.max_yaw:
            return False
        if not body:
            x, y = self._rotate(x, y, -self.dyaw)
        if self.offboard_state == "OFFBOARD_IDLE" and self._enter_task and not self._enter_task.done():
            return False
        transport = self._writer.transport
        if transport.get_write_buffer_size() >= transport.get_write_buffer_limits()[1]:
            logging.warning("UDS 写缓冲达到高水位，拒绝速度帧")
            return False
        return dict(type="cmd_vel", frame_id="base_link" if body else "odom", vx=x, vy=y, vz=z, yaw_rate=yaw)

    def can_stream(self, frame):
        return bool(self._velocity(frame))

    def send_stream(self, frame: Stream) -> bool:
        velocity = self._velocity(frame)
        if not velocity:
            return False
        if self.offboard_state == "OFFBOARD_IDLE":
            self.offboard_state = "OFFBOARD_ENTERING"
            self._enter_task = asyncio.create_task(self._enter(self.session_gen, self.offboard_gen))
        self._writer.write(encode(velocity))
        self._streaming = True
        return True

    def cancel_motion(self):
        if self._streaming and self.device_connected:
            self._writer.write(encode(dict(type="cmd_vel", frame_id="base_link", vx=0, vy=0, vz=0, yaw_rate=0)))
        self._streaming = False

    def _leave_offboard(self):
        self.cancel_motion()
        self._cancel_confirmation()
        self._offboard_confirmed = False
        self.offboard_gen += 1
        self.offboard_state = "OFFBOARD_IDLE"

    def release_control(self):
        owned = self.offboard_state != "OFFBOARD_IDLE"
        self._leave_offboard()
        # 人工或飞控已接管时，不再请求模式切换。
        if owned and self.device_connected and not (self.takeover_seen or self.live_fault or self.control_lost):
            self._stop_offboard()

    def _stop_offboard(self):
        self._writer.write(encode(dict(type="cmd", req_id=uid("req"), action="offboard_stop", params={})))
