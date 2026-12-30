"""所有授权状态变化均在 Agent 事件循环上完成，不跨设备 IO 持锁。"""
import asyncio
import logging
import sys
import time
from time import monotonic

from swarm_common import Ack, Command, Stream
from swarm_common.models import ControlStatus
from swarm_comm.client import EmergencyTimeout

from .adapters.base import DeviceAdapter, ExecResult
from .packages import PackageStore, invoke


BASIC = {"arm", "disarm", "takeoff", "land", "hold"}


class MotionArbitrator:
    def __init__(self, schedule, adapter: DeviceAdapter, store: PackageStore, notify):
        self.schedule = schedule
        self.adapter = adapter
        self.store = store
        self.notify = notify
        self.epoch = 1
        self.state = "IDLE"
        self.source = self.stream_plugin = self.last_stream = None
        self.motion_token = 0
        self.cancellations = set()
        self.tasks = set()
        self.plugins = []
        self.current = None
        self.local = False
        self.on_status = None
        self.on_state = None
        self.starting = False
        self.early_finish = None
        self.hold_feedback = None
        self.clear_holding = None
        self.link_lost = False
        self.disconnected_since = None
        self._emergency_revoke = False

    @property
    def safety_fault(self):
        if self.adapter.rc_override:
            return "RC_OVERRIDE"
        return getattr(self.adapter, "safety_fault", None)

    def grant(self):
        self.disconnected_since = None
        self.epoch += 1
        self._state("ACTIVE", self.schedule.active)
        self.adapter.takeover_seen = False
        self.hold_feedback = None

    def _state(self, state, run, reason=None):
        self.state = state
        if self.on_state and run:
            self.on_state(run, state, reason)

    async def _cancel(self, plugin):
        try:
            await invoke(plugin.cancel)
        except Exception:
            logging.exception("原语取消失败，旧令牌已失效")

    def _interrupt(self):
        if self.current and not self.starting:
            self._report("CANCELLED")
        self.current = self.early_finish = None
        self.starting = False
        self.motion_token += 1
        self._cancel_tasks()
        self.adapter.cancel_motion()
        for plugin in self.plugins:
            task = asyncio.create_task(self._cancel(plugin))
            self.cancellations.add(task)
            task.add_done_callback(self.cancellations.discard)
        self.plugins.clear()
        self.source = self.stream_plugin = self.last_stream = None
        return self.motion_token

    def _release(self):
        # PX4 的 hold/land 服务内置停流，其他适配器仍需先释放控制。
        if self._emergency_revoke and hasattr(self.adapter, "prepare_emergency"):
            self.adapter.prepare_emergency()
        else:
            self.adapter.release_control()

    def revoked(self, run_id):
        self._interrupt()
        self._release()
        self.epoch += 1
        self.state = "IDLE"

    def detach(self, reason):
        if reason == "FAILSAFE" and self.current and not self.starting:
            self.finish(self.motion_token, "FAILED", "飞控保护已触发")
        run = self.schedule.active
        self.schedule.revoke(run)
        self._state("DETACHED", run, reason)
        self.notify(reason, "CRITICAL", run)

    def check(self, run, epoch):
        if run and run == self.schedule.starting:
            return 5002
        if not run or run != self.schedule.active:
            return 6001
        if epoch != self.epoch:
            return 6005
        if not self.schedule.running:
            return 5002
        if not self.adapter.device_connected:
            return 2002
        if self.safety_fault or self.adapter.takeover_seen:
            return 2004
        if self.state != "ACTIVE":
            return 6003

    def resume(self, run, epoch):
        code = self.check(run, epoch)
        if code != 6003 or self.state != "HOLDING":
            return code or 6003
        if (self.link_lost or not self.adapter.armed or not self.adapter.in_safe_hold
                or self.hold_feedback != "CONFIRMED"):
            return 2003
        self._state("ACTIVE", self.schedule.active)
        self.clear_holding(run, epoch)
        return None

    def is_valid(self, motion_token):
        return (motion_token == self.motion_token and self.source is not None
                and self.check(self.schedule.active, self.epoch) is None)

    def get_telemetry(self):
        return self.adapter.sample("motion", 1)

    def _cancel_tasks(self):
        for task in self.tasks:
            if task is not asyncio.current_task():
                task.cancel()
        self.tasks.clear()

    def spawn(self, motion_token, coro):
        task = asyncio.ensure_future(coro)
        if not self.is_valid(motion_token):
            task.cancel()
            return
        self.tasks.add(task)
        task.add_done_callback(lambda done: self._completed(motion_token, done))

    def _completed(self, token, task):
        self.tasks.discard(task)
        if task.cancelled():
            return
        error = task.exception()
        if token != self.motion_token or self.source is None:
            return
        if error:
            logging.error("托管动作失败", exc_info=error)
            if self.current:
                self._report("FAILED", str(error), 5003)
                self.current = None
            self._protect()
        elif not self.tasks and not self.starting and self.current:
            self.finish(token, "SUCCEEDED")

    def _protect(self):
        token = self.begin_hold("PRIMITIVE_FAILED")
        task = asyncio.create_task(self.confirm_hold(token))
        self.cancellations.add(task)
        task.add_done_callback(self.cancellations.discard)

    def _report(self, status, message="", code=None):
        cmd = self.current
        if self.on_status:
            self.on_status(ControlStatus(run_id=cmd.run_id, cmd_id=cmd.cmd_id, status=status,
                                         error_code=code, message=message,
                                         updated_at_ms=time.time_ns() // 1_000_000), self.local)

    def finish(self, motion_token, status, message=""):
        if status not in ("SUCCEEDED", "FAILED"):
            raise ValueError("原语终态无效")
        if motion_token != self.motion_token or not self.current:
            return
        if self.starting:
            self.early_finish = self.early_finish or (status, message)
            return
        self._report(status, message, 2003 if status == "FAILED" else None)
        if status == "FAILED":
            self.adapter.cancel_motion()
        self.current = self.source = None
        self._cancel_tasks()

    async def execute_basic(self, action, params, motion_token):
        if (action not in BASIC or "control.basic" not in self.adapter.hardware_capabilities
                or not self.is_valid(motion_token)):
            return False
        result = await self.adapter.execute(action, params, motion_token)
        return self.is_valid(motion_token) and result.accepted

    async def call_primitive(self, capability, action, params, motion_token):
        if not self.is_valid(motion_token) or not self.current:
            return False
        plugin = self.store.provider(capability)
        if plugin is None or plugin is self.store.provider(self.current.capability):
            return False
        if plugin not in self.plugins:
            self.plugins.append(plugin)
        cmd = self.current.model_copy(update=dict(capability=capability, action=action, params=params))
        result = await invoke(plugin.start, cmd, motion_token, self)
        return self.is_valid(motion_token) and bool(result)

    def send_stream(self, mode, frame, payload, motion_token, *, z_mode="REL_HOME"):
        if not self.is_valid(motion_token):
            return False
        stream = Stream(mode=mode, frame=frame, z_mode=z_mode, payload=payload, run_id=self.schedule.active,
                        seq=1, context_epoch=self.epoch, timestamp_ms=time.time_ns() // 1_000_000)
        return self._supported(stream) and self._route(stream, motion_token)

    async def discrete(self, cmd: Command, *, local=False):
        if cmd.capability == "control.basic" and cmd.action == "resume":
            code = self.resume(cmd.run_id, cmd.context_epoch)
            if not code:
                self.current, self.local = cmd, local
                self.finish(self.motion_token, "SUCCEEDED")
        else:
            code = self.check(cmd.run_id, cmd.context_epoch)
            if not code:
                result = await self._start(cmd, local)
                return Ack(cmd_id=cmd.cmd_id, status="ACCEPTED" if result.accepted else "REJECTED",
                           error_code=result.error_code, message=result.message)
        return Ack(cmd_id=cmd.cmd_id, status="REJECTED" if code else "ACCEPTED", error_code=code,
                   reason="CONTEXT_EPOCH_MISMATCH" if code == 6005 else None)

    async def _start(self, cmd, local) -> ExecResult:
        basic = cmd.capability == "control.basic"
        if basic and cmd.action not in BASIC:
            return ExecResult(False, 1001, "未知基础动作")
        plugin = None if basic else self.store.provider(cmd.capability)
        if (basic and cmd.capability not in self.adapter.hardware_capabilities) or (not basic and plugin is None):
            return ExecResult(False, 3001, "能力未启用")
        token = self._interrupt()
        if self.cancellations:
            await asyncio.wait(self.cancellations)
        if token != self.motion_token or self.check(cmd.run_id, cmd.context_epoch):
            return ExecResult(False, 6001, "授权已失效")
        self.source = f"{cmd.capability}:{cmd.action}"
        self.current, self.local, self.starting = cmd, local, True
        try:
            if basic:
                result = await self.adapter.execute(cmd.action, cmd.params, token)
            else:
                self.plugins.append(plugin)
                result = await invoke(plugin.start, cmd, token, self)
        except Exception:
            logging.exception("动作启动失败 %s", cmd.capability)
            if token == self.motion_token:
                await self.hold("PRIMITIVE_FAILED")
            return ExecResult(False, 5003, "动作启动失败")
        if token != self.motion_token:
            return ExecResult(False, 6001, "动作已被抢占")
        if not self.is_valid(token):
            self._interrupt()
            return ExecResult(False, 6001, "动作授权已失效")
        if isinstance(result, bool):
            result = ExecResult(result, None if result else 2003)
        if not isinstance(result, ExecResult):
            result = ExecResult(False, 5003, "原语返回类型无效")
        if not result.accepted:
            self._interrupt()
            return result
        self.starting = False
        if basic:
            self.spawn(token, self._monitor(cmd, token))
        elif self.early_finish:
            self.finish(token, *self.early_finish)
        elif not self.tasks:
            self.finish(token, "SUCCEEDED")
        return result

    async def _monitor(self, cmd, token):
        action, params = cmd.action, cmd.params
        height = params.get("alt_rel_m", params.get("altitude_rel_m", params.get("altitude_m", 2)))
        deadline = monotonic() + (60 if action in ("takeoff", "land") else 1)
        profile = self.adapter.device_profile
        px4_sim = profile and profile.source_type == "sim" and profile.adapter_type == "px4_bridge"
        hold_since = last_sample = None
        while token == self.motion_token and self.current is cmd:
            sample = self.get_telemetry()
            health = sample.flight_health
            phase = health.flight_phase if health else None
            if health and health.failsafe:
                self.finish(token, "FAILED", "飞控保护已触发")
                return
            if not self.adapter.device_connected:
                hold_since = last_sample = None
                await asyncio.sleep(0.02)
                continue
            if not self.is_valid(token):
                break
            if action == "takeoff":
                airborne = sample.in_air and (not phase or phase == "airborne")
                error = abs(sample.rel_alt_m - height)
                done = airborne and error <= getattr(self.adapter, "takeoff_tolerance", 0.1)
                # SITL 到达高度容差后可能提前转入 HOLD。只用连续的新遥测确认稳定悬停。
                if (px4_sim and not done and airborne and phase == "airborne" and sample.armed
                        and health.landed is False and health.local_position_ok is not False
                        and self.adapter.in_safe_hold and not self.safety_fault
                        and abs(sample.enu_vel.get("vz_u_mps", float("inf"))) <= 0.15):
                    key = sample.session_id, sample.sample_seq
                    if key != last_sample:
                        now = monotonic()
                        if last_sample is None or last_sample[0] != key[0]:
                            hold_since = now
                        last_sample = key
                        if now - hold_since >= 2:
                            detail = f"目标 {height:.2f} m，稳定悬停 {sample.rel_alt_m:.2f} m"
                            self.finish(token, "FAILED", f"起飞高度偏差超限，{detail}")
                            return
                else:
                    hold_since = last_sample = None
            elif action == "land":
                landed = health.landed if health else None
                done = (not sample.in_air and (not phase or phase == "ground") and landed is not False
                        and ((phase == "ground" and landed is True) or abs(sample.rel_alt_m) <= 0.1))
            elif action == "hold":
                done = self.adapter.in_safe_hold
            else:
                done = sample.armed == (action == "arm")
            if done:
                if action == "land":
                    self.adapter.release_control()
                self.finish(token, "SUCCEEDED")
                return
            if monotonic() >= deadline:
                self.finish(token, "FAILED", "动作确认超时")
                return
            await asyncio.sleep(0.02)
        if token == self.motion_token and self.current:
            self._interrupt()

    @staticmethod
    def _stream_tag(frame):
        if frame.mode == "l0_raw":
            return "control.l0_attitude" if "q_wxyz" in frame.payload else "control.l0_rate_thrust"
        return "control.l1_" + frame.mode

    def _supported(self, frame):
        # 在抢占前拒绝不支持的帧，避免无效输入打断当前动作。
        if frame.mode == "position":
            if frame.frame != "ENU":
                return False
            if frame.z_mode == "SWARM_ENU" and self.get_telemetry().z_up_m is None:
                self.notify(1003, "WARN", frame.run_id, {"reason": "COORDINATE_FRAME_UNSUPPORTED"})
                return False
        if frame.mode == "l0_raw":
            tag = self._stream_tag(frame)
            return tag in self.adapter.hardware_capabilities or self.store.provider(tag) is not None
        return True

    def _route(self, frame, token):
        tag = self._stream_tag(frame)
        plugin = self.store.provider(tag)
        # 同一个 L1 插件经 ctx 下发同模式输出时直达底层，避免递归。
        if plugin and plugin is not self.stream_plugin:
            if plugin not in self.plugins:
                self.plugins.append(plugin)
            previous, self.stream_plugin = self.stream_plugin, plugin
            try:
                return plugin.on_stream(frame, token, self)
            finally:
                self.stream_plugin = previous
        if frame.mode == "l0_raw" and tag not in self.adapter.hardware_capabilities:
            return False
        return self.adapter.send_stream(frame)

    def _can_stream(self, frame):
        # 预检不产生输出，拒帧不能撤销旧动作或改变控制源。
        if not self._supported(frame):
            return False
        tag = self._stream_tag(frame)
        if tag not in self.adapter.hardware_capabilities and not self.store.provider(tag):
            return False
        if frame.mode in ("velocity", "position"):
            if not self.adapter.armed or frame.frame not in ("BODY_FLU", "ENU"):
                return False
            check = getattr(self.adapter, "can_stream", None)
            if check and frame.mode == "velocity":
                if not check(frame):
                    return False
            else:
                p = frame.payload
                if frame.mode == "position":
                    keys = ("x_e_m", "y_n_m", "z_rel_m" if frame.z_mode == "REL_HOME" else "z_up_m")
                elif "vx_mps" in p:
                    keys = ("vx_mps", "vy_mps", "vz_mps")
                elif frame.frame == "BODY_FLU":
                    keys = ("vx_f_mps", "vy_l_mps", "vz_u_mps")
                else:
                    keys = ("vx_e_mps", "vy_n_mps", "vz_u_mps")
                values = [p.get(k) for k in keys] + [p.get("yaw_rate_radps", 0)]
                if not all(type(n) in (int, float) and abs(n) <= sys.float_info.max for n in values):
                    return False
                if frame.mode == "position":
                    offset = getattr(self.adapter, "offset", None)
                    ground = offset.dz_m if offset and frame.z_mode == "SWARM_ENU" else 0
                    if values[2] < ground:
                        return False
        return True

    def stream(self, frame: Stream):
        if self.check(frame.run_id, frame.context_epoch) or not self._can_stream(frame):
            return False
        source = f"stream:{frame.mode}"
        if self.source != source:
            self._interrupt()
            self.source = source
        try:
            accepted = self._route(frame, self.motion_token)
        except (KeyError, ValueError, TypeError):
            accepted = False
        except Exception:
            logging.exception("流原语执行失败")
            self._protect()
            return False
        if accepted:
            self.last_stream = monotonic()
        elif self.last_stream is None:
            self.source = None
        return accepted

    async def hold(self, reason, detail=None):
        if self.state == "ACTIVE":
            await self.confirm_hold(self.begin_hold(reason, detail))

    def begin_hold(self, reason, detail=None):
        # 进程退出回调中同步封锁旧动作，再异步等待设备确认。
        token = self._interrupt()
        self._state("HOLDING", self.schedule.active, reason)
        self.hold_feedback = "SENT"
        if detail:
            self.notify(reason, "WARN", self.schedule.active, detail)
        else:
            self.notify(reason, "ERROR" if reason == "PRIMITIVE_FAILED" else "WARN")
        return token

    async def confirm_hold(self, token):
        if token != self.motion_token:
            return
        try:
            async with asyncio.timeout(1):
                accepted = await self.adapter.emergency_hold()
                if token != self.motion_token:
                    return
                if not accepted:
                    self.detach("HOLD_REJECTED")
                    return
                self.hold_feedback = "ACCEPTED"
                while token == self.motion_token:
                    if self.safety_fault or self.adapter.takeover_seen:
                        self.detach(self.safety_fault or "RC_OVERRIDE")
                        return
                    if not self.adapter.armed:
                        self.detach("DISARMED")
                        return
                    if self.adapter.device_connected and self.adapter.in_safe_hold:
                        self.hold_feedback = "CONFIRMED"
                        return
                    await asyncio.sleep(0.02)
        except TimeoutError:
            if token == self.motion_token:
                self.detach("HOLD_TIMEOUT")

    async def watchdog(self, link_age, *, stale_stream=False):
        self.link_lost = link_age > 2.0
        if not self.schedule.active:
            return
        if self.safety_fault or self.adapter.takeover_seen:
            self.detach(self.safety_fault or "RC_OVERRIDE")
            return
        if not self.adapter.device_connected:
            now = monotonic()
            if self.disconnected_since is None:
                self.disconnected_since = now
                if not (self.current and self.current.capability == "control.basic" and not self.starting):
                    self._interrupt()
            elif now - self.disconnected_since > 1.5:
                self.detach("DEVICE_DISCONNECTED")
            return
        self.disconnected_since = None
        if self.state == "HOLDING" and not self.adapter.armed:
            self.detach("DISARMED")
        elif not (self.adapter.armed and self.adapter.in_air):
            if stale_stream and self.state == "ACTIVE":
                self.clear_holding(self.schedule.active, self.epoch)
            return
        elif self.link_lost:
            await self.hold("LINK_LOST")
        elif stale_stream:
            await self.hold("STREAM_STALE", {"reason": "速度帧未通过时效校验"})
        elif self.last_stream is not None and monotonic() - self.last_stream > 0.5:
            await self.hold("STREAM_STALE", {"reason": "连续超过 500 ms 未接受速度帧",
                                             "gap_ms": round((monotonic() - self.last_stream) * 1000)})

    async def emergency(self, request):
        if self.schedule.starting and self.schedule.starting not in self.schedule.ended_runs:
            self.schedule.mark_ended(self.schedule.starting)
        run = self.schedule.active
        started = time.monotonic_ns()
        # revoke 同步回调 revoked；紧急动作自身负责退出 Offboard。
        pilot = bool(run and self.adapter.takeover_seen)
        self._emergency_revoke = True
        try:
            if not self.schedule.revoke(run):
                self._interrupt()
                self._release()
        finally:
            self._emergency_revoke = False
        self._state("DETACHED", run, "EMERGENCY_TRIGGERED")
        self.notify("EMERGENCY_TRIGGERED", "CRITICAL", run,
                    dict(cmd_id=request.cmd_id, revoke_ms=(time.monotonic_ns() - started) / 1e6))
        action = self.adapter.emergency_land if request.action == "land" else self.adapter.emergency_hold
        try:
            async with asyncio.timeout(1):
                accepted = not pilot and await action()
        except TimeoutError as exc:
            self.notify("EMERGENCY_TIMEOUT", "CRITICAL", run)
            raise EmergencyTimeout() from exc
        return Ack(cmd_id=request.cmd_id, status="ACCEPTED" if accepted else "REJECTED",
                   error_code=None if accepted else 2003, message="" if accepted else "设备拒绝急停")
