"""MAVSDK Offboard velocity stream with a 300 ms watchdog."""

import asyncio
import logging

from mavsdk.offboard import VelocityBodyYawspeed

from .frame_transform import ros_body_to_mavsdk, ros_odom_to_mavsdk_body


class OffboardStream:
    def __init__(self, system, command_store, yaw_getter):
        self._system = system
        self._commands = command_store
        self._yaw_getter = yaw_getter
        self._active = False
        self._task = None
        self._lock = None
        self._generation = 0
        self._needs_stop = False
        self._logger = logging.getLogger("drone_px4_node.offboard")

    @property
    def active(self) -> bool:
        """True while setpoints are being streamed to PX4."""
        return self._active

    def _mutex(self):
        # Noetic 的 Python 3.8 必须在 MAVSDK 事件循环内创建锁。
        if self._lock is None:
            self._lock = asyncio.Lock()
        return self._lock

    async def start(self) -> None:
        generation = self._generation
        async with self._mutex():
            if generation != self._generation:
                raise RuntimeError("offboard start superseded")
            if self._active:
                return
            if self._needs_stop:
                await self._stop_locked()
            await self._zero()
            if generation != self._generation:
                raise RuntimeError("offboard start superseded")
            self._needs_stop = True
            try:
                await self._system.offboard.start()
            except (asyncio.CancelledError, Exception):
                await self._stop_locked()
                raise
            if generation != self._generation:
                await self._stop_locked()
                raise RuntimeError("offboard start superseded")
            self._active = True
            self._task = asyncio.create_task(self._run())

    async def _zero(self):
        await self._system.offboard.set_velocity_body(VelocityBodyYawspeed(0.0, 0.0, 0.0, 0.0))

    async def stop(self) -> None:
        # 先使在途启动失效，再等 RPC 返回。
        self._generation += 1
        async with self._mutex():
            await self._stop_locked()

    async def _stop_locked(self):
        self._active = False
        task, self._task = self._task, None
        if task and task is not asyncio.current_task():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self._needs_stop:
            try:
                await self._zero()
            except Exception as exc:
                self._logger.warning("failed to send zero velocity before offboard stop: %s", exc)
            finally:
                await self._system.offboard.stop()
                self._needs_stop = False

    async def _run(self) -> None:
        try:
            await self._stream()
        except Exception:
            self._logger.exception("offboard setpoint failed")
            try:
                await self.stop()
            except Exception:
                self._logger.exception("offboard cleanup failed")

    async def _stream(self):
        while self._active:
            command, fresh = self._commands.get()
            if not fresh:
                command.x = command.y = command.z = command.yaw_rate = 0.0
            yaw = self._yaw_getter()
            if command.frame_id == "odom":
                velocity = ros_odom_to_mavsdk_body(command.x, command.y, command.z, command.yaw_rate, yaw)
            else:
                velocity = ros_body_to_mavsdk(command.x, command.y, command.z, command.yaw_rate)
            await self._system.offboard.set_velocity_body(
                VelocityBodyYawspeed(
                    velocity.forward_m_s,
                    velocity.right_m_s,
                    velocity.down_m_s,
                    velocity.yaw_speed_deg_s,
                )
            )
            await asyncio.sleep(0.05)
