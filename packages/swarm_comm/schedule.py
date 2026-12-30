"""一个宿主的调度状态。调用方串行处理请求，进程就绪后才登记授权。"""
from collections import deque
from inspect import isawaitable
from time import monotonic

from swarm_common import State


class Schedule:
    def __init__(self, *, on_revoke=None):
        self.on_revoke = on_revoke
        self.active = None
        self.configs = {}
        self.activated = False
        self.running_since = None
        self.ended_runs = deque(maxlen=128)
        self.generation = 0
        self.starting = None
        self.capabilities = {"telemetry.pose"}

    def snapshot(self, epoch, sequences=None):
        instances = [dict(run_id=run, kind=cfg["kind"], status=self.instance_status(run),
                          package_id=cfg["package_id"], version=cfg["version"],
                          state_seq=sequences.get(run, 0) if sequences is not None else 0)
                     for run, cfg in self.configs.items() if cfg.get("component_role")]
        return State(context_epoch=epoch, control_state="ACTIVE" if self.active else "IDLE", active_run_id=self.active,
                     active_motion_source=None, device_connected=True, running_instances=instances,
                     effective_capabilities=sorted(self.capabilities))

    def instance_status(self, run):
        if run in self.ended_runs:
            return "STOPPING"
        if run == self.active and not self.running:
            return "STARTING"
        return "RUNNING"

    def mark_ended(self, run_id):
        if run_id in self.ended_runs:
            self.ended_runs.remove(run_id)
        self.ended_runs.append(run_id)
        if run_id in (self.starting, self.active):
            self.generation += 1

    def revoke(self, run_id):
        if not run_id or run_id != self.active:
            return False
        self.mark_ended(run_id)
        self.active = None
        self.activated = False
        self.running_since = None
        # 同步通知版本号持有者，不能等后台回收进程后再更新。
        if self.on_revoke is not None:
            self.on_revoke(run_id)
        return True

    def activate(self, run_id):
        if not run_id or run_id != self.active or run_id in self.ended_runs:
            return dict(run_id=run_id, status="REJECTED", error_code=5002)
        self.activated = True
        return dict(run_id=run_id, status="ACTIVATED")

    @property
    def running(self):
        return self.running_since is not None

    def release(self, run_id):
        # activate 只确认准备，集中式也必须等到 Ground 的全局放行。
        if (not run_id or self.active != run_id or not self.activated
                or self.running or run_id in self.ended_runs):
            return False
        self.running_since = monotonic()
        return True

    async def start(self, cfg, launch, *, cancel_check=None, on_abort=None):
        run = cfg["run_id"]
        ready = dict(run_id=run, status="READY")
        reject = dict(run_id=run, status="REJECTED", error_code=1001)
        expired = dict(reject, error_code=5002)
        if run in self.ended_runs:
            return expired
        main = cfg["kind"] == "main_task"
        role = cfg.get("component_role")
        # 旧 IPC 启动和退出通知均读取原角色，只有对外快照统一为 agent。
        if run in self.configs:
            return ready if self.configs[run] == cfg else reject
        if (cfg["kind"] not in ("main_task", "service") or cfg["grant_control"] is not main
                or (main and (self.active or role not in (None, "agent")))
                or (not main and role not in ("agent", "service"))):
            return reject
        generation = self.generation
        if role:
            self.starting = run
            try:
                await launch(run, role)
            finally:
                self.starting = None
        if ((main and generation != self.generation) or run in self.ended_runs
                or (cancel_check and cancel_check())):
            self.mark_ended(run)
            if role and on_abort:
                cleanup = on_abort(run)
                if isawaitable(cleanup):
                    await cleanup
            return expired
        self.configs[run] = cfg
        if main:
            self.active = run
            self.activated = role is None
        elif cfg.get("capability"):
            self.capabilities.add(cfg["capability"])
        return ready

    def remove(self, run):
        cfg = self.configs.pop(run, None)
        if not self.revoke(run):
            self.mark_ended(run)
        if cfg and cfg["kind"] == "service" and cfg.get("capability"):
            if not any(c.get("capability") == cfg["capability"] for c in self.configs.values()):
                self.capabilities.discard(cfg["capability"])
        return bool(cfg)

    def primitive(self, payload, in_air):
        ok = self.active is None and not in_air
        if ok:
            update = self.capabilities.add if payload["enabled"] else self.capabilities.discard
            update(payload["capability"])
        result = dict(status="ACCEPTED" if ok else "REJECTED",
                      effective_capabilities=sorted(self.capabilities))
        if not ok:
            result["error_code"] = 5001
        return result
