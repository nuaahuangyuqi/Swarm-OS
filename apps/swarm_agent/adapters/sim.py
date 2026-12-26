"""简化 ENU 仿真。单调时间积分速度，位置目标即时到达。"""
import math
import time
from typing import Literal

from swarm_common import Sample, Stream
from swarm_common.coords import LocalFrameOffset


class SimAdapter:
    hardware_capabilities = ["telemetry.pose", "control.l0_raw"]

    def __init__(self, offset=None):
        self.offset = offset or LocalFrameOffset()
        self.device_connected = False
        self.armed = self.in_air = False
        self.rc_override = self.takeover_seen = False
        self.flight_mode = "IDLE"
        self.x = self.y = self.z = 0.0
        self.velocity = (0.0, 0.0, 0.0)
        self.battery_percent = 100.0
        self.emergency_behavior = "accept"
        self.updated = time.monotonic()
        self.last_token = None

    async def connect(self):
        self.set_connected(True)

    async def disconnect(self):
        self.set_connected(False)

    def set_connected(self, connected: bool):
        self._step()
        self.device_connected = connected
        if not connected:
            self.velocity = (0, 0, 0)

    def set_rc_override(self, active: bool):
        self.rc_override = active
        self.takeover_seen |= active
        if active:
            self.velocity = (0, 0, 0)

    def set_emergency_behavior(self, mode: Literal["accept", "reject", "timeout"]):
        self.emergency_behavior = mode

    def _step(self):
        now = time.monotonic()
        dt = now - self.updated
        self.updated = now
        if self.armed and self.device_connected:
            vx, vy, vz = self.velocity
            self.x += vx * dt
            self.y += vy * dt
            self.z = max(0, self.z + vz * dt)
            self.in_air = self.z > 0
            self.battery_percent = max(0, self.battery_percent - dt * 0.01)

    def sample(self, session, seq):
        self._step()
        offset = self.offset
        vx, vy, vz = self.velocity
        pose = dict(x_e_m=self.x + offset.dx_m, y_n_m=self.y + offset.dy_m,
                    z_rel_m=self.z, z_up_m=self.z + offset.dz_m, yaw_rad=offset.dyaw_rad)
        return Sample(session_id=session, sample_seq=seq, rel_alt_m=self.z, z_up_m=pose["z_up_m"],
                      enu_pose=pose, enu_vel=dict(vx_e_mps=vx, vy_n_mps=vy, vz_u_mps=vz),
                      armed=self.armed, in_air=self.in_air, flight_mode=self.flight_mode,
                      rc_override=self.rc_override, battery_percent=self.battery_percent,
                      updated_at_ms=time.time_ns() // 1_000_000)

    def _position(self, p):
        x = float(p["x_e_m"]) - self.offset.dx_m
        y = float(p["y_n_m"]) - self.offset.dy_m
        z = float(p["z_up_m"]) - self.offset.dz_m
        if z < 0 or not all(map(math.isfinite, (x, y, z))):
            raise ValueError("无效 ENU 位置")
        self.x, self.y, self.z = x, y, z
        self.velocity = (0, 0, 0)
        self.in_air = z > 0

    async def execute(self, action, params, motion_token):
        if not self.device_connected or self.rc_override or self.takeover_seen:
            return False
        self._step()
        if action == "arm":
            self.armed = True
        elif action == "disarm" and not self.in_air:
            self.armed = False
        elif action == "takeoff" and self.armed:
            height = float(params.get("altitude_rel_m", params.get("altitude_m", 2)))
            if not math.isfinite(height) or height <= 0:
                return False
            self.z = height
            self.in_air = True
        elif action == "goto_enu" and self.armed:
            self._position(params)
        elif action == "land":
            self.z = 0
            self.in_air = False
        elif action != "hold":
            return False
        self.last_token = motion_token
        self.velocity = (0, 0, 0)
        self.flight_mode = action.upper()
        return True

    def cancel_motion(self):
        self._step()
        self.velocity = (0, 0, 0)

    def send_stream(self, frame: Stream):
        if not self.armed or not self.device_connected or self.rc_override or self.takeover_seen:
            return False
        self._step()
        p = frame.payload
        if frame.mode == "position":
            if frame.frame != "ENU":
                return False
            self._position(p)
        else:
            # 仿真 l0_raw 采用与速度流相同的三轴输入。
            if frame.frame == "BODY_FLU":
                f, l, z = (float(p[k]) for k in ("vx_f_mps", "vy_l_mps", "vz_u_mps"))
                yaw = self.offset.dyaw_rad
                x = math.cos(yaw) * f - math.sin(yaw) * l
                y = math.sin(yaw) * f + math.cos(yaw) * l
            else:
                x, y, z = (float(p[k]) for k in ("vx_e_mps", "vy_n_mps", "vz_u_mps"))
            if not all(map(math.isfinite, (x, y, z))):
                return False
            self.velocity = (x, y, z)
        self.flight_mode = frame.mode.upper()
        return True

    async def _emergency(self, land):
        if not self.device_connected or self.rc_override or self.emergency_behavior == "reject":
            return False
        if self.emergency_behavior == "timeout":
            raise TimeoutError("设备反馈超时")
        self._step()
        self.velocity = (0, 0, 0)
        self.flight_mode = "LAND" if land else "HOLD"
        if land:
            self.z = 0
            self.in_air = False
        return True

    async def emergency_hold(self):
        return await self._emergency(False)

    async def emergency_land(self):
        return await self._emergency(True)
