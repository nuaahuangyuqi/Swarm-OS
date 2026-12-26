"""一个宿主的调度状态。调用方串行处理请求，进程就绪后才登记授权。"""
from swarm_common import State


class Schedule:
    def __init__(self):
        self.active = None
        self.configs = {}
        self.capabilities = {"telemetry.pose"}

    def snapshot(self, epoch):
        instances = [dict(run_id=run, kind=cfg["kind"], status="RUNNING",
                          component_role=cfg["component_role"], package_id=cfg["package_id"],
                          version=cfg["version"], manifest_hash=cfg["manifest_hash"])
                     for run, cfg in self.configs.items() if cfg.get("component_role")]
        return State(context_epoch=epoch, control_state="ACTIVE" if self.active else "IDLE", active_run_id=self.active,
                     active_motion_source=None, device_connected=True, running_instances=instances,
                     effective_capabilities=sorted(self.capabilities))

    async def start(self, cfg, launch):
        run = cfg["run_id"]
        ready = dict(run_id=run, status="READY")
        reject = dict(run_id=run, status="REJECTED", error_code=1001)
        if run in self.configs:
            return ready if self.configs[run] == cfg else reject
        main = cfg["kind"] == "main_task"
        role = cfg.get("component_role")
        if (cfg["kind"] not in ("main_task", "service") or cfg["grant_control"] is not main
                or (main and (self.active or role not in (None, "agent")))
                or (not main and role != "service")):
            return reject
        if role:
            await launch(run, role)
        self.configs[run] = cfg
        if main:
            self.active = run
        else:
            self.capabilities.add(cfg["capability"])
        return ready

    def remove(self, run):
        cfg = self.configs.pop(run, None)
        if cfg and cfg["kind"] == "service":
            self.capabilities.discard(cfg["capability"])
        if run == self.active:
            self.active = None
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
