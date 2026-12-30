"""每个 SDK 实例只属于一个 Run。交付回执和动作终态独立到达。"""
import asyncio
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal

from swarm_common import Wire, uid
from swarm_common.models import ControlStatus


class ControlResult(Wire):
    outcome: Literal["ACCEPTED", "REJECTED", "NOT_SENT", "TIMEOUT_UNKNOWN"]
    cmd_id: str
    error_code: int | None = None
    reason: str | None = None
    message: str = ""

    @property
    def status(self):
        """兼容原 send_discrete 调用方。"""
        return self.outcome


@dataclass(frozen=True)
class WaitResult:
    cmd_id: str
    status: Literal["SUCCEEDED", "FAILED", "CANCELLED", "UNKNOWN"]
    wait_reason: Literal["ACTION_TERMINATED", "WAIT_TIMEOUT", "DEVICE_LOST",
                         "DEVICE_DETACHED", "SDK_STOPPING", "UNKNOWN_CMD_ID"]
    error_code: int | None = None
    message: str = ""

    @property
    def succeeded(self):
        return self.status == "SUCCEEDED"

    @property
    def action_finished(self):
        return self.wait_reason == "ACTION_TERMINATED"


class Control:
    def __init__(self, sdk):
        self.sdk = sdk
        self.active = {}
        self.uncertain = OrderedDict()
        self.finished = OrderedDict()
        self.devices = {}

    async def call(self, capability, action, params=None, *, target=None, ttl_ms=1000):
        return await self._request("control.discrete", target, capability=capability, action=action,
                                   params={} if params is None else params, ttl_ms=ttl_ms)

    async def resume(self, *, target=None):
        return await self._request("control.resume", target, run_id=self.sdk.run_id)

    async def stream(self, mode, frame, payload, *, z_mode="REL_HOME", target=None):
        if z_mode not in ("REL_HOME", "SWARM_ENU"):
            raise ValueError("未知高度基准")
        if mode == "position" and frame != "ENU":
            raise ValueError("位置流只支持 ENU")
        await self.sdk._send("control.stream", dict(mode=mode, frame=frame, payload=payload,
                                                    z_mode=z_mode), target=target)

    async def _request(self, kind, target, **data):
        cmd_id = uid("cmd")
        # 先占位，避免快速动作的终态早于 ACK 被丢弃。
        self.active[cmd_id] = (target or self.sdk.host, asyncio.get_running_loop().create_future())
        try:
            body = await self.sdk._send(kind, dict(cmd_id=cmd_id, **data), "control.ack", target=target)
        except TimeoutError:
            result = ControlResult(cmd_id=cmd_id, outcome="TIMEOUT_UNKNOWN")
        except BaseException:
            self.active.pop(cmd_id, None)
            self.finished.pop(cmd_id, None)
            raise
        else:
            result = ControlResult.model_validate(body)
            if result.cmd_id != cmd_id:
                raise ValueError("控制回执 ID 不匹配")
        if result.outcome in ("REJECTED", "NOT_SENT"):
            self.active.pop(cmd_id, None)
            self.finished.pop(cmd_id, None)
        elif result.outcome == "TIMEOUT_UNKNOWN" and cmd_id in self.active:
            # 超时记录单独限容，不能挤掉已受理、仍在执行的动作。
            self.uncertain[cmd_id] = None
            if len(self.uncertain) > 256:
                oldest, _ = self.uncertain.popitem(last=False)
                _, waiter = self.active.pop(oldest)
                if not waiter.done():
                    waiter.set_result(WaitResult(oldest, "UNKNOWN", "UNKNOWN_CMD_ID"))
        return result

    def update(self, sender, status: ControlStatus):
        key = status.cmd_id
        if (status.run_id != self.sdk.run_id or status.status == "RUNNING"
                or key not in self.active or self.active[key][0] != sender):
            return
        self.uncertain.pop(key, None)
        _, future = self.active.pop(key)
        self.finished[key] = WaitResult(key, status.status, "ACTION_TERMINATED",
                                        status.error_code, status.message)
        if len(self.finished) > 256:
            self.finished.popitem(last=False)
        if not future.done():
            future.set_result(self.finished[key])

    def participant(self, agent, status):
        self.devices[agent] = status
        if status in ("LOST", "DETACHED"):
            for key, (target, future) in self.active.items():
                if agent == target and not future.done():
                    future.set_result(WaitResult(key, "UNKNOWN", "DEVICE_" + status))

    async def wait_done(self, cmd_id, *, timeout=None) -> WaitResult:
        self.sdk._check_connection()
        if cmd_id in self.finished:
            self.finished.move_to_end(cmd_id)
            return self.finished[cmd_id]
        if cmd_id not in self.active:
            return WaitResult(cmd_id, "UNKNOWN", "UNKNOWN_CMD_ID")
        if self.sdk.is_stopping:
            return WaitResult(cmd_id, "UNKNOWN", "SDK_STOPPING")
        target, future = self.active[cmd_id]
        state = self.devices.get(target)
        if state in ("LOST", "DETACHED"):
            return WaitResult(cmd_id, "UNKNOWN", "DEVICE_" + state)
        if future.done():
            # 失联后恢复，旧等待者仍拿到失联原因，新等待者继续等执行终态。
            future = asyncio.get_running_loop().create_future()
            self.active[cmd_id] = target, future
        result = await self.sdk._wait(asyncio.shield(future), timeout)
        if result is not None:
            return result
        reason = "SDK_STOPPING" if self.sdk.is_stopping else "WAIT_TIMEOUT"
        return WaitResult(cmd_id, "UNKNOWN", reason)


class UAV:
    def __init__(self, control, target):
        self.control = control
        self.target = target

    def _basic(self, action, **params):
        return self.control.call("control.basic", action, params, target=self.target)

    def arm(self):
        return self._basic("arm")

    def disarm(self):
        return self._basic("disarm")

    def takeoff(self, alt_rel_m):
        return self._basic("takeoff", alt_rel_m=alt_rel_m)

    def land(self):
        return self._basic("land")

    def hold(self):
        return self._basic("hold")

    def resume(self):
        return self.control.resume(target=self.target)
