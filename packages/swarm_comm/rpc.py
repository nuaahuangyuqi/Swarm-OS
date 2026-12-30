"""离散请求的配对、断开清理与执行端幂等。"""
import asyncio
import logging
import json
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Literal

from swarm_common import Envelope, Command, Ack


@dataclass(frozen=True)
class RpcResult:
    outcome: Literal["ACCEPTED", "REJECTED", "NOT_SENT", "TIMEOUT_UNKNOWN"]
    ack: Ack | None = None
    error_code: int | None = None
    message: str = ""


@dataclass
class Pending:
    request: Envelope
    future: asyncio.Future
    writing: bool = False


class Calls:
    def __init__(self):
        self.pending: dict[str, Pending] = {}
        self.late = self.mismatch = 0

    async def request(self, msg, channel, timeout_ms=1500):
        if channel.closed:
            return RpcResult("NOT_SENT")
        item = Pending(msg, asyncio.get_running_loop().create_future())
        self.pending[msg.msg_id] = item
        try:
            channel.put(msg)
            async with asyncio.timeout(timeout_ms / 1000):
                return await item.future
        except TimeoutError:
            return self.uncertain(item)
        finally:
            self.pending.pop(msg.msg_id, None)

    @staticmethod
    def uncertain(item):
        # 进入底层写操作后，即使 send 抛错也无法保证对端未收到。
        return RpcResult("TIMEOUT_UNKNOWN" if item.writing else "NOT_SENT")

    def before_write(self, msg):
        if msg.msg_type not in ("control.discrete", "control.emergency"):
            return True
        item = self.pending.get(msg.msg_id)
        if not item or item.future.done():
            return False
        item.writing = True
        return True

    def resolve(self, msg):
        item = self.pending.get(msg.reply_to)
        if not item or item.future.done():
            self.late += 1
            return
        req = item.request
        ack = Ack.model_validate(msg.payload)
        expected_ack = "control.ack" if req.msg_type == "control.discrete" else "control.emergency_ack"
        if (msg.msg_type != expected_ack or not item.writing or req.target != msg.sender or req.run_id != msg.run_id
                or req.payload["cmd_id"] != ack.cmd_id):
            self.mismatch += 1
            return
        item.future.set_result(RpcResult(ack.status, ack, ack.error_code, ack.message))

    def disconnect(self):
        for item in self.pending.values():
            if not item.future.done():
                item.future.set_result(self.uncertain(item))
        self.pending.clear()


def reject(cmd, code, reason=None):
    return Ack(reason=reason, cmd_id=cmd.cmd_id, status="REJECTED", error_code=code)


class Ledger:
    """单个 Agent，按 Run 隔离。检查与占用水位之间没有 await。"""
    def __init__(self):
        self.active = {}
        self.cache = OrderedDict()
        self.watermark = OrderedDict()

    def clear_run(self, run_id):
        for records in (self.watermark, self.cache):
            for key in list(records):
                if key[0] == run_id:
                    del records[key]

    async def dispatch(self, sender, target, cmd: Command, received, execute):
        key = cmd.run_id, cmd.cmd_id
        # 固化参数，避免插件修改字典后改写历史指纹；区分 JSON 的 true 与 1。
        fingerprint = (cmd.run_id, cmd.capability, cmd.action, json.dumps(cmd.params, sort_keys=True))
        if key in self.active:
            original, future = self.active[key]
            return await asyncio.shield(future) if fingerprint == original else reject(cmd, 1001)
        if key in self.cache:
            original, ack = self.cache[key]
            self.cache.move_to_end(key)
            return ack if fingerprint == original else reject(cmd, 1001)
        scope = cmd.run_id, sender, target
        if cmd.cmd_seq <= self.watermark.get(scope, 0):
            return reject(cmd, 6005, "STALE_SEQUENCE")
        if (time.monotonic() - received) * 1000 > cmd.ttl_ms:
            return reject(cmd, 6005, "TTL_EXPIRED")
        self.watermark[scope] = cmd.cmd_seq
        self.watermark.move_to_end(scope)
        if len(self.watermark) > 256:
            self.watermark.popitem(last=False)
        future = asyncio.get_running_loop().create_future()
        self.active[key] = fingerprint, future
        try:
            try:
                ack = await execute(cmd)
            except Exception:
                logging.exception("控制执行失败 %s", cmd.cmd_id)
                ack = reject(cmd, 5003)
            self.cache[key] = fingerprint, ack
            if len(self.cache) > 128:
                self.cache.popitem(last=False)
            future.set_result(ack)
            return ack
        finally:
            self.active.pop(key)
            if not future.done():
                future.cancel()
