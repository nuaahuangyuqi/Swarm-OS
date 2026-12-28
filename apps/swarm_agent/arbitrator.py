"""所有授权状态变化均在 Agent 事件循环上完成，不跨设备 IO 持锁。"""
import asyncio
import logging
import time
from time import monotonic

from swarm_common import Ack, Command, Stream
from swarm_comm.client import EmergencyTimeout

from .adapters.base import DeviceAdapter, ExecResult
from .packages import PackageStore, invoke


class MotionArbitrator:
    def __init__(self, schedule, adapter: DeviceAdapter, store: PackageStore, notify):
        self.schedule = schedule
        self.adapter = adapter
        self.store = store
        self.notify = notify
        self.epoch = 1
        self.state = "IDLE"
        self.source = self.plugin = self.last_stream = None
        self.motion_token = 0
        self.cancellations = set()
        self.hold_feedback = None
        self.clear_holding = None
        self.link_lost = False
        self.disconnected_since = None

    def grant(self):
        self.disconnected_since = None
        self.epoch += 1
        self.state = "ACTIVE"
        self.adapter.takeover_seen = False
        self.hold_feedback = None

    async def _cancel(self, plugin):
        try:
            await invoke(plugin.cancel)
        except Exception:
            logging.exception("原语取消失败，旧令牌已失效")

    def _interrupt(self):
        self.motion_token += 1
        self.adapter.cancel_motion()
        if self.plugin is not None:
            task = asyncio.create_task(self._cancel(self.plugin))
            self.cancellations.add(task)
            task.add_done_callback(self.cancellations.discard)
        self.source = self.plugin = self.last_stream = None
        return self.motion_token

    def revoked(self, run_id):
        self._interrupt()
        self.adapter.release_control()
        self.epoch += 1
        self.state = "IDLE"

    def detach(self, reason):
        run = self.schedule.active
        self.schedule.revoke(run)
        self.state = "DETACHED"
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
        if self.adapter.rc_override or self.adapter.takeover_seen:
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
        self.state = "ACTIVE"
        self.clear_holding(run, epoch)
        return None

    async def execute(self, action, params, motion_token):
        # 插件只能在当前根动作的授权下调用下层动作。
        if motion_token != self.motion_token or self.check(self.schedule.active, self.epoch):
            return ExecResult(False, 6001, "动作令牌或授权已失效")
        return await self.adapter.execute(action, params, motion_token)

    async def discrete(self, cmd: Command):
        if cmd.capability == "control.basic" and cmd.action == "resume":
            code = self.resume(cmd.run_id, cmd.context_epoch)
        else:
            code = self.check(cmd.run_id, cmd.context_epoch)
            if not code:
                result = await self._start(cmd)
                return Ack(cmd_id=cmd.cmd_id, status="ACCEPTED" if result.accepted else "REJECTED",
                           error_code=result.error_code, message=result.message)
        return Ack(cmd_id=cmd.cmd_id, status="REJECTED" if code else "ACCEPTED", error_code=code,
                   reason="CONTEXT_EPOCH_MISMATCH" if code == 6005 else None)

    async def _start(self, cmd) -> ExecResult:
        plugin = self.store.provider(cmd.capability)
        if plugin is None:
            return ExecResult(False, 3001, "能力未启用")
        token = self._interrupt()
        if self.cancellations:
            await asyncio.wait(self.cancellations)
        if token != self.motion_token or self.check(cmd.run_id, cmd.context_epoch):
            return ExecResult(False, 6001, "授权已失效")
        self.source, self.plugin = f"{cmd.capability}:{cmd.action}", plugin
        try:
            result = await invoke(plugin.start, cmd, token, self)
        except Exception:
            logging.exception("原语执行失败 %s", cmd.capability)
            if token == self.motion_token:
                await self.hold("PRIMITIVE_FAILED")
            return ExecResult(False, 5003, "原语执行失败")
        if token != self.motion_token:
            return ExecResult(False, 6001, "动作已被抢占")
        if isinstance(result, bool):
            result = ExecResult(result, None if result else 2003)
        if not isinstance(result, ExecResult):
            self._interrupt()
            return ExecResult(False, 5003, "原语返回类型无效")
        if not result.accepted:
            self._interrupt()
        return result

    def stream(self, frame: Stream):
        if self.check(frame.run_id, frame.context_epoch):
            return False
        source = f"stream:{frame.mode}"
        if self.source != source:
            self._interrupt()
            self.source = source
        try:
            accepted = self.adapter.send_stream(frame)
        except (KeyError, ValueError, TypeError):
            return False
        if accepted:
            self.last_stream = monotonic()
        return accepted

    async def hold(self, reason):
        if self.state == "ACTIVE":
            await self.confirm_hold(self.begin_hold(reason))

    def begin_hold(self, reason):
        # 进程退出回调中同步封锁旧动作，再异步等待设备确认。
        token = self._interrupt()
        self.state = "HOLDING"
        self.hold_feedback = "SENT"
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
                    if self.adapter.rc_override or self.adapter.takeover_seen:
                        self.detach("RC_OVERRIDE")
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
        if self.adapter.rc_override or self.adapter.takeover_seen:
            self.detach("RC_OVERRIDE")
            return
        if not self.adapter.device_connected:
            now = monotonic()
            if self.disconnected_since is None:
                self.disconnected_since = now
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
        elif stale_stream or (self.last_stream is not None and monotonic() - self.last_stream > 0.5):
            await self.hold("STREAM_STALE")

    async def emergency(self, request):
        if self.schedule.starting and self.schedule.starting not in self.schedule.ended_runs:
            self.schedule.mark_ended(self.schedule.starting)
        run = self.schedule.active
        started = time.monotonic_ns()
        if not self.schedule.revoke(run):
            self._interrupt()
            self.adapter.release_control()
        self.state = "DETACHED"
        self.notify("EMERGENCY_TRIGGERED", "CRITICAL", run,
                    dict(cmd_id=request.cmd_id, revoke_ms=(time.monotonic_ns() - started) / 1e6))
        action = self.adapter.emergency_land if request.action == "land" else self.adapter.emergency_hold
        try:
            async with asyncio.timeout(1):
                accepted = await action()
        except TimeoutError as exc:
            self.notify("EMERGENCY_TIMEOUT", "CRITICAL", run)
            raise EmergencyTimeout() from exc
        return Ack(cmd_id=request.cmd_id, status="ACCEPTED" if accepted else "REJECTED",
                   error_code=None if accepted else 2003, message="" if accepted else "设备拒绝急停")
