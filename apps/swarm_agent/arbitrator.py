"""所有授权状态变化均在 Agent 事件循环上完成，不跨设备 IO 持锁。"""
import asyncio
import logging
from time import monotonic

from swarm_common import Ack, Command, Stream
from swarm_comm.client import EmergencyTimeout

from .adapters.base import DeviceAdapter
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

    def grant(self):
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
        self.epoch += 1
        self.state = "IDLE"

    def detach(self, reason):
        run = self.schedule.active
        self.schedule.revoke(run)
        self.state = "DETACHED"
        self.notify(reason, "CRITICAL", run)

    def check(self, run, epoch):
        if not run or run != self.schedule.active:
            return 6001
        if epoch != self.epoch:
            return 6005
        if not self.schedule.activated:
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
        if (self.link_lost or not self.adapter.armed or self.adapter.flight_mode != "HOLD"
                or self.hold_feedback != "CONFIRMED"):
            return 2003
        self.state = "ACTIVE"
        self.clear_holding(run, epoch)
        return None

    async def execute(self, action, params, motion_token):
        # 插件只能在当前根动作的授权下调用下层动作。
        if motion_token != self.motion_token or self.check(self.schedule.active, self.epoch):
            return False
        return await self.adapter.execute(action, params, motion_token)

    async def discrete(self, cmd: Command):
        if cmd.capability == "control.basic" and cmd.action == "resume":
            code = self.resume(cmd.run_id, cmd.context_epoch)
        else:
            code = self.check(cmd.run_id, cmd.context_epoch)
            if not code:
                code = await self._start(cmd)
        return Ack(cmd_id=cmd.cmd_id, status="REJECTED" if code else "ACCEPTED", error_code=code,
                   reason="CONTEXT_EPOCH_MISMATCH" if code == 6005 else None)

    async def _start(self, cmd):
        plugin = self.store.provider(cmd.capability)
        if plugin is None:
            return 3001
        token = self._interrupt()
        if self.cancellations:
            await asyncio.wait(self.cancellations)
        if token != self.motion_token or self.check(cmd.run_id, cmd.context_epoch):
            return 6001
        self.source, self.plugin = f"{cmd.capability}:{cmd.action}", plugin
        try:
            accepted = await invoke(plugin.start, cmd, token, self)
        except Exception:
            logging.exception("原语执行失败 %s", cmd.capability)
            if token == self.motion_token:
                await self.hold("PRIMITIVE_FAILED")
            return 5003
        if token != self.motion_token:
            return 6001
        if not accepted:
            self._interrupt()
            return 2003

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
        if self.state != "ACTIVE":
            return
        token = self._interrupt()
        self.state = "HOLDING"
        self.hold_feedback = "SENT"
        self.notify(reason, "ERROR" if reason == "PRIMITIVE_FAILED" else "WARN")
        try:
            async with asyncio.timeout(1):
                accepted = await self.adapter.emergency_hold()
                if token != self.motion_token:
                    return
                if not accepted:
                    self.detach("HOLD_REJECTED")
                    return
                self.hold_feedback = "ACCEPTED"
                while self.adapter.flight_mode != "HOLD":
                    await asyncio.sleep(0.02)
                    if token != self.motion_token:
                        return
                self.hold_feedback = "CONFIRMED"
        except TimeoutError:
            if token == self.motion_token:
                self.detach("HOLD_TIMEOUT")

    async def watchdog(self, link_age, *, stale_stream=False):
        self.link_lost = link_age > 2.0
        if not self.schedule.active:
            return
        if not self.adapter.device_connected:
            self.detach("DEVICE_DISCONNECTED")
        elif self.adapter.rc_override or self.adapter.takeover_seen:
            self.detach("RC_OVERRIDE")
        elif self.state == "HOLDING" and self.hold_feedback == "CONFIRMED" and not self.adapter.armed:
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
        self.schedule.revoke(run)
        self.state = "DETACHED"
        self.notify("EMERGENCY_TRIGGERED", "CRITICAL", run)
        action = self.adapter.emergency_land if request.action == "land" else self.adapter.emergency_hold
        try:
            async with asyncio.timeout(1):
                accepted = await action()
        except TimeoutError as exc:
            self.notify("EMERGENCY_TIMEOUT", "CRITICAL", run)
            raise EmergencyTimeout() from exc
        return Ack(cmd_id=request.cmd_id, status="ACCEPTED" if accepted else "REJECTED",
                   error_code=None if accepted else 2003)
