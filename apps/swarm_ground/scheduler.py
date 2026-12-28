"""单事件循环调度。锁只覆盖预检和建 Run，网络和进程等待都在锁外。"""
import asyncio
import logging
import time
from collections import deque

from swarm_common import new_run_id
from swarm_common.models import InstanceSlot, Run, RunParticipant, RunInputs, RunResult
from swarm_common.states import evaluate_run_status
from swarm_comm.route import Router

from .link import now_ms
from .preflight import GroundError, preflight
from .supervisor import GroundProcessSupervisor

TERMINAL = {"STOPPED", "FAILED", "SUCCEEDED", "DEGRADED"}


def slot(host):
    return InstanceSlot(host=host, component_role="ground" if host == "ground" else "agent",
                        status="STARTING", updated_at_ms=now_ms())


def make_run(key, pkg, names, inputs, origin):
    hosts = ["ground"] if pkg.manifest.components.ground else []
    if pkg.manifest.components.agent:
        hosts.extend(names)
    return Run(run_id=key, **pkg.identity(), decision_mode=pkg.manifest.decision_mode, inputs=inputs,
               enu_origin=origin, created_at_ms=now_ms(), instances={h: slot(h) for h in hosts},
               participants={n: RunParticipant(agent_id=n, status="ACTIVE") for n in names})


class RunScheduler:
    def __init__(self, registry, link, local, ground_node):
        self.registry, self.link, self.local = registry, link, local
        self.ground_node = ground_node
        self.supervisor = GroundProcessSupervisor(local, self.exited)
        self.lock = asyncio.Lock()
        self.current_main_run = None
        self.active_services = {}
        self.ended_services = deque(maxlen=128)
        self.epochs = {}
        self.starting = {}
        self.cleanup = set()
        self.lost_since = {}

    def find(self, key):
        run = self.current_main_run
        return run if run and key == run.run_id else self.active_services.get(key)

    def uses_device(self, name):
        runs = [self.current_main_run, *self.active_services.values()]
        return any(run and run.status not in TERMINAL and name in run.participants for run in runs)

    def check(self, package_id, agent_ids, inputs=None, enu_origin=None):
        pkg = self.registry.packages.get(package_id)
        if pkg and pkg.manifest.kind == "main_task" and self.link.state.run:
            raise GroundError(5001, "已有主任务")
        return preflight(self.registry, self.link.views(), package_id, agent_ids, inputs, enu_origin)

    def event(self, run):
        self.link.store.event(dict(code="RUN_STATUS", timestamp_ms=now_ms(), status=run.status,
                                   run_id=run.run_id, package_id=run.package_id))

    async def start(self, package_id, agent_ids, inputs=None, enu_origin=None):
        async with self.lock:
            parsed, origin, hashes = self.check(package_id, agent_ids, inputs, enu_origin)
            pkg = self.registry.packages[package_id]
            run = make_run(new_run_id(), pkg, agent_ids, parsed, origin)
            run.component_hashes = hashes
            if run.kind == "main_task":
                self.current_main_run = run
                self.epochs.clear()
                self.link.state.run = run.run_id
                self.link.state.results.clear()
            else:
                self.active_services[run.run_id] = run
            self.event(run)
            task = asyncio.create_task(self.startup(run, pkg))
            self.starting[run.run_id] = task
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if not task.cancelled():
                raise
        return run

    async def phase(self, jobs):
        # 一个节点失败就取消其余等待，迟到的回执不会再次放行。
        tasks = [asyncio.create_task(job) for job in jobs]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    async def startup(self, run, pkg):
        key = run.run_id
        main = run.kind == "main_task"
        identity = dict(pkg.identity(), component_hashes=run.component_hashes)

        async def prepare(name):
            reply = await self.link.rpc(name, "run.start", key, **identity,
                                        component_role="agent" if name in run.instances else None,
                                        grant_control=main, inputs=run.inputs.model_dump(),
                                        peers=[h for h in run.instances if h != name],
                                        enu_origin=run.enu_origin.model_dump() if run.enu_origin else None)
            if reply["status"] != "READY":
                raise GroundError(reply.get("error_code", 5003), f"{name} 启动被拒绝")
            if main and run.status == "STARTING":
                self.epochs[name] = reply["context_epoch"]

        async def activate(name):
            reply = await self.link.rpc(name, "run.activate", key, context_epoch=self.epochs[name])
            if reply["status"] != "ACTIVATED":
                raise GroundError(reply.get("error_code", 5003), f"{name} 激活被拒绝")

        try:
            jobs = [prepare(name) for name in run.participants]
            central = run.decision_mode == "centralized"
            if "ground" in run.instances and not central:
                jobs.append(self.supervisor.launch(run, pkg))
            await self.phase(jobs)
            if central and "ground" in run.instances:
                await self.supervisor.launch(run, pkg)
            if main and pkg.manifest.components.agent:
                await self.phase(activate(name) for name in run.participants)
            if run.status != "STARTING":
                return
            if any(i.status in ("FAILED", "LOST") for i in run.instances.values()):
                raise GroundError(5003, "启动期间实例失效")
            if main:
                for name in run.participants:
                    node = self.link.nodes[name]
                    if not node.online or node.conflict or node.epoch != self.epochs[name]:
                        raise GroundError(5003, f"{name} 放行前授权已失效")
                nodes = {name: self.link.nodes[name] for name in run.participants if name in run.instances}
                if "ground" in run.instances:
                    nodes["ground"] = self.ground_node
                self.link.server.router = Router(nodes, key)
            run.status = "RUNNING"
            for item in run.instances.values():
                if item.status == "STARTING":
                    item.status = "RUNNING"
            self.event(run)
            if "ground" in run.instances:
                await self.local.send(key, "run.activated", {})
        except Exception as exc:
            if not isinstance(exc, GroundError):
                logging.exception("启动异常 %s", key)
            self.link.store.event(dict(code="START_FAILED", run_id=key, message=str(exc),
                                       error_code=exc.body["error_code"] if isinstance(exc, GroundError) else 5003))
            self.finish(run, "FAILED")
        finally:
            self.starting.pop(key, None)

    def finish(self, run, status):
        if run.status in TERMINAL:
            return
        key = run.run_id
        starting = self.starting.pop(key, None)
        if starting and starting != asyncio.current_task():
            starting.cancel()
        if run.kind == "main_task":
            if self.link.server.router:
                self.link.server.router.close()
            self.link.reconcile(run)
        else:
            self.active_services.pop(key, None)
            self.ended_services.append(key)
        self.lost_since.pop(key, None)
        for item in run.instances.values():
            if item.status in ("STARTING", "RUNNING"):
                item.status = "STOPPING"
        run.status = status
        run.ended_at_ms = now_ms()
        self.event(run)
        task = asyncio.create_task(self.reap(run, starting))
        self.cleanup.add(task)
        task.add_done_callback(self.cleanup.discard)
        return task

    async def reap(self, run, starting):
        if starting:
            await asyncio.gather(starting, return_exceptions=True)
        jobs = [self.supervisor.stop(run.run_id)]
        if run.kind == "service":
            jobs.extend(self.link.rpc(n, "run.stop", run.run_id, reason="finished", force_after_ms=2000)
                        for n in run.participants)
        for result in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(result, Exception):
                self.link.store.event(dict(code="CLEANUP_ERROR", run_id=run.run_id, message=str(result)))
        ground = run.instances.get("ground")
        if ground and ground.status == "STOPPING" and run.run_id not in self.supervisor.children:
            ground.status = "STOPPED"

    async def stop(self, key):
        run = self.find(key)
        if not run:
            raise GroundError(5002, "任务未运行")
        if run.status not in TERMINAL:
            run.status = "STOPPING"
            self.event(run)
            cleanup = self.finish(run, "STOPPED")
            if run.kind == "service":
                await asyncio.shield(cleanup)
        return run

    def recover_services(self, name):
        for (host, key), info in self.link.state.service_instances.items():
            if host != name or key in self.ended_services:
                continue
            run = self.active_services.get(key)
            if run is None:
                pkg = self.registry.packages[info["package_id"]]
                inputs = RunInputs(spatial=dict(frame="LOCAL_ENU", type="none", points=[]))
                run = make_run(key, pkg, [], inputs, None)
                run.component_hashes["agent"] = info["component_hashes"]["agent"]
                run.status = "RUNNING"
                self.active_services[key] = run
            if (run.package_id == info["package_id"]
                    and run.component_hashes["agent"] == info["component_hashes"]["agent"]):
                run.participants.setdefault(name, RunParticipant(agent_id=name, status="ACTIVE")).status = "ACTIVE"
                run.instances.setdefault(name, slot(name)).status = "RUNNING"

    def record(self, host, msg):
        run = self.find(msg.run_id)
        if (not run or run.status in TERMINAL or host not in run.instances
                or msg.payload.get("host") != host or msg.payload.get("run_id") != msg.run_id):
            return "EXPIRED"
        result = RunResult.model_validate(msg.payload["result"])
        if result.reported_by != host:
            return "EXPIRED"
        if run.kind == "main_task":
            status, new = self.link.state.store(host, msg)
            if not new:
                return status
        run.node_results.setdefault(host, result)
        if host == "ground" or ("ground" not in run.instances and run.result is None):
            run.result = run.node_results[host]
        return "STORED"

    def exited(self, run, code):
        item = run.instances["ground"]
        item.status = "STOPPED" if item.status == "STOPPING" else "FAILED" if code else "SUCCEEDED"
        item.updated_at_ms = now_ms()
        if run.status == "STARTING":
            self.finish(run, "FAILED")

    def instance(self, name, msg):
        run = self.find(msg.run_id)
        data = msg.payload
        if not run or name not in run.instances or data["host"] != name or data["run_id"] != msg.run_id:
            return
        item = run.instances[name]
        if data["state_seq"] > item.state_seq:
            item.status = data["status"]
            item.state_seq = data["state_seq"]
            item.updated_at_ms = now_ms()
            if item.status == "FAILED" or (run.status == "STARTING" and item.status == "SUCCEEDED"):
                self.finish(run, "FAILED")

    def observe(self, node, state):
        # 同机其他服务的快照不能替代本服务。重连后也要识别离线期间消失的实例。
        for key, service in list(self.active_services.items()):
            if (service.status == "RUNNING" and node.name in service.instances
                    and (node.name, key) not in self.link.state.service_instances):
                service.instances[node.name].status = "FAILED"
                self.finish(service, "FAILED")
        run = self.current_main_run
        if not run or node.name not in run.participants:
            return
        item = run.instances.get(node.name)
        if run.status in TERMINAL:
            if item and item.status == "STOPPING" and node.name not in self.link.state.cleaning:
                item.status = "STOPPED"
            return
        if state.active_run_id == run.run_id and state.control_state in ("ACTIVE", "HOLDING"):
            run.participants[node.name].status = state.control_state
        elif state.control_state == "DETACHED" or (run.status == "RUNNING" and not state.active_run_id
                                                  and (not item or item.status != "SUCCEEDED")):
            run.participants[node.name].status = "DETACHED"
        if item and item.status == "LOST":
            match = next((i for i in state.running_instances if i["run_id"] == run.run_id), None)
            item.status = match["status"] if match else "FAILED"

    async def monitor(self):
        while True:
            await asyncio.sleep(0.05)
            for run in [self.current_main_run, *self.active_services.values()]:
                if not run or run.status != "RUNNING":
                    continue
                now = time.monotonic()
                for name, participant in run.participants.items():
                    node = self.link.nodes[name]
                    if node.control:
                        self.link.last_seen[name] = node.control.last_seen
                    participant.silent_duration_ms = int(1000 * max(0, now - self.link.last_seen[name]))
                    if not node.online:
                        participant.has_data_gap = run.has_data_gap = True
                    if participant.silent_duration_ms > 5000:
                        participant.status = "LOST"
                        item = run.instances.get(name)
                        if item and item.status in ("STARTING", "RUNNING"):
                            item.status = "LOST"
                if run.participants and all(p.status == "LOST" for p in run.participants.values()):
                    self.lost_since.setdefault(run.run_id, now)
                else:
                    self.lost_since.pop(run.run_id, None)
                status = evaluate_run_status(run.status, run.instances, run.participants,
                                             all_lost_duration_s=now - self.lost_since.get(run.run_id, now))
                if status in TERMINAL:
                    self.finish(run, status)
