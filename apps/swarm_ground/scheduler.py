"""单事件循环调度。启动预检与建 Run 共用原语切换锁，启动阶段的网络和进程等待在锁外。"""
import asyncio
import logging
import time
from collections import deque

from swarm_common import new_run_id
from swarm_common.models import DeviceInfo, InstanceSlot, Run, RunParticipant, RunInputs, RunResult
from swarm_common.states import evaluate_run_status
from swarm_comm.route import Router

from .link import now_ms
from .manual import PACKAGE as MANUAL_PACKAGE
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
        self.service_grace = {}
        self.ended_services = deque(maxlen=128)
        self.terminal_status = {}
        self.epochs = {}
        self.starting = {}
        self.cleanup = set()
        self.stopping = {}
        self.lost_since = {}
        self.progress = {}

    def find(self, key):
        run = self.current_main_run
        return run if run and key == run.run_id else self.active_services.get(key)

    def uses_device(self, name):
        runs = [self.current_main_run, *self.active_services.values()]
        return any(run and run.status not in TERMINAL and name in run.participants for run in runs)

    def check(self, package_id, participants, inputs=None, enu_origin=None, version=None):
        pkg = self.registry.packages.get(package_id)
        if (pkg and pkg.manifest.kind == "main_task" and self.current_main_run
                and self.current_main_run.status not in TERMINAL):
            raise GroundError(5001, "已有主任务", active_run_id=self.current_main_run.run_id)
        return preflight(self.registry, self.link.views(), package_id, participants, inputs, enu_origin, version)

    def event(self, run, reason=""):
        if run.status in TERMINAL:
            self.terminal_status[run.run_id] = run.status
            if len(self.terminal_status) > 128:
                self.terminal_status.pop(next(iter(self.terminal_status)))
        self.link.store.event(dict(code="RUN_STATUS", timestamp_ms=now_ms(), status=run.status, reason=reason,
                                   run_id=run.run_id, package_id=run.package_id))

    async def start(self, package_id, participants, inputs=None, enu_origin=None, version=None, *, wait=True):
        async with self.lock:
            parsed, origin, hashes = self.check(package_id, participants, inputs, enu_origin, version)
            pkg = self.registry.packages[package_id]
            run = make_run(new_run_id(), pkg, participants, parsed, origin)
            run.component_hashes = hashes
            if run.kind == "main_task":
                self.current_main_run = run
                self.epochs.clear()
                self.link.state.run = run.run_id
                self.link.state.results.clear()
            else:
                self.active_services[run.run_id] = run
            self.event(run)
            views = self.link.views()
            context = dict(
                participants=list(run.participants), inputs=run.inputs.model_dump(),
                enu_origin=origin.model_dump() if origin else None,
                capabilities={n: views[n]["effective_capabilities"] for n in run.participants},
                device_profiles={n: DeviceInfo(agent_id=n, device_type=views[n]["device_type"],
                                               source_type=views[n]["source_type"],
                                               adapter_type=views[n]["adapter_type"]).model_dump()
                                 for n in run.participants})
            links = {n: self.link.nodes[n].control for n in run.participants}
            task = asyncio.create_task(self.startup(run, pkg, context, links))
            self.starting[run.run_id] = task
            if not wait:
                return run.model_dump()
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if asyncio.current_task().cancelling() or not task.cancelled():
                # 手动任务没有独立的 REST 停止入口，浏览器消失时不能遗留授权。
                if run.status == "STARTING" or package_id == MANUAL_PACKAGE:
                    self.finish(run, "STOPPED")
                raise
        if run.run_id in self.stopping:
            await asyncio.shield(self.stopping[run.run_id])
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

    async def startup(self, run, pkg, context, links):
        key = run.run_id
        main = run.kind == "main_task"
        identity = dict(pkg.identity(), component_hashes=run.component_hashes)

        async def prepare(name):
            reply = await self.link.rpc(name, "run.start", key, **identity,
                                        component_role="agent" if name in run.instances else None,
                                        grant_control=main, **context,
                                        peers=[h for h in run.instances if h != name])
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
                jobs.append(self.supervisor.launch(run, pkg, context))
            await self.phase(jobs)
            if central and "ground" in run.instances:
                await self.supervisor.launch(run, pkg, context)
            if main and pkg.manifest.components.agent:
                await self.phase(activate(name) for name in run.participants)
            if run.status != "STARTING":
                return
            if "ground" in run.instances and key not in self.local.ready:
                raise GroundError(5003, "地面组件已断开")
            if any(i.status not in ("STARTING", "RUNNING") for i in run.instances.values()):
                raise GroundError(5003, "启动期间实例失效")
            if main:
                for name in run.participants:
                    node = self.link.nodes[name]
                    if (not node.online or node.control is not links[name] or links[name].closed
                            or node.conflict or node.epoch != self.epochs[name]
                            or name in self.link.state.cleaning):
                        raise GroundError(5003, f"{name} 放行前授权已失效")
                nodes = {name: self.link.nodes[name] for name in run.participants if name in run.instances}
                if "ground" in run.instances:
                    nodes["ground"] = self.ground_node
                self.link.server.router = Router(nodes, key)
            run.status = "RUNNING"
            if not main:
                # READY 可越过较早的状态快照。首帧确认前最多等两个同步周期。
                self.service_grace[key] = {name: time.monotonic() + 2 for name in run.participants}
            for item in run.instances.values():
                if item.status == "STARTING":
                    item.status = "RUNNING"
            self.event(run)
            if main:
                # 从最终复核到全部通知入队无 await，取消和重连无法插入中间。
                notice = dict(run_id=key, started_at_ms=now_ms())
                for name, channel in links.items():
                    channel.send("run.running", dict(notice, context_epoch=self.epochs[name]), run_id=key)
                if "ground" in run.instances:
                    await self.local.send(key, "run.activated", notice)
        except Exception as exc:
            if not isinstance(exc, GroundError):
                logging.exception("启动异常 %s", key)
            if main:
                code = exc.body["error_code"] if isinstance(exc, GroundError) else 5003
                self.link.store.event(dict(code="START_FAILED", severity="ERROR", run_id=key,
                                           message="主任务启动失败", error_code=code))
            self.finish(run, "FAILED")
        finally:
            self.starting.pop(key, None)

    def finish(self, run, status, reason=""):
        if run.status in TERMINAL or (run.status == "STOPPING" and status != "STOPPED"):
            return
        key = run.run_id
        if key in self.stopping:
            return self.stopping[key]
        if status == "STOPPED" and key in self.link.emergencies:
            # 等所有 P0 回执结算，再由最后一个急停请求统一撤权。
            self.link.emergencies[key]["stop"] = True
            return
        # 服务可能先收到实例 FAILED 再收到启动拒绝，统一在终结处报告一次。
        if run.kind == "service" and run.status == "STARTING" and status == "FAILED":
            self.link.store.event(dict(code="START_FAILED", severity="ERROR", run_id=key,
                                       message="服务启动失败", error_code=3003))
        self.link.clear_sequences(run_id=key)
        starting = self.starting.pop(key, None)
        if starting and starting != asyncio.current_task():
            starting.cancel()
        if run.kind == "main_task":
            if self.link.server.router:
                self.link.server.router.close()
            self.link.reconcile(run)
        elif status != "STOPPED":
            self.active_services.pop(key, None)
            self.service_grace.pop(key, None)
            self.ended_services.append(key)
        self.lost_since.pop(key, None)
        for host in run.instances:
            self.progress.pop((key, host), None)
        for item in run.instances.values():
            if item.status in ("STARTING", "RUNNING"):
                item.status = "STOPPING"
        run.status = "STOPPING" if status == "STOPPED" else status
        if run.status in TERMINAL:
            run.ended_at_ms = now_ms()
        self.event(run, reason)
        task = asyncio.create_task(self.reap(run, starting, reason))
        if run.status == "STOPPING":
            self.stopping[key] = task
        self.cleanup.add(task)
        task.add_done_callback(self.cleanup.discard)
        return task

    async def reap(self, run, starting, reason):
        started = time.monotonic()
        if starting:
            await asyncio.gather(starting, return_exceptions=True)
        jobs = [self.supervisor.stop(run.run_id)]
        if run.kind == "service":
            jobs.extend(self.link.rpc(n, "run.stop", run.run_id, reason=reason or "finished", force_after_ms=2000)
                        for n in run.participants)
        for result in await asyncio.gather(*jobs, return_exceptions=True):
            if isinstance(result, Exception):
                logging.error("任务清理失败 %s", run.run_id, exc_info=result)
                self.link.store.event(dict(code="CLEANUP_ERROR", severity="ERROR", run_id=run.run_id, message="任务清理失败"))
        ground = run.instances.get("ground")
        if ground and run.run_id not in self.supervisor.children:
            if ground.status == "STOPPING":
                ground.status = "STOPPED"
            self.link.store.event(dict(code="PROCESS_REAPED", run_id=run.run_id, source="ground",
                                       timestamp_ms=now_ms(), process_exit_ms=(time.monotonic() - started) * 1000))
        if run.status == "STOPPING":
            # 本地回收完成才释放主任务锁，远端未确认的设备仍由 cleaning 隔离。
            self.stopping.pop(run.run_id)
            if run.run_id in self.supervisor.children:
                raise RuntimeError("地面进程未回收，保留 STOPPING")
            self._stopped(run)

    def _stopped(self, run):
        self.link.clear_sequences(run_id=run.run_id)
        if run.kind == "service":
            self.active_services.pop(run.run_id, None)
            self.service_grace.pop(run.run_id, None)
            self.ended_services.append(run.run_id)
        run.status = "STOPPED"
        run.ended_at_ms = now_ms()
        self.event(run)

    async def stop(self, key, reason="", *, wait=True):
        run = self.find(key)
        if not run:
            if not wait and key in self.terminal_status:
                return dict(run_id=key, status=self.terminal_status[key])
            raise GroundError(5002, "任务未运行")
        if run.status not in TERMINAL:
            cleanup = self.finish(run, "STOPPED", reason)
            if wait:
                group = self.link.emergencies.get(key)
                if group:
                    await group["done"].wait()
                    cleanup = self.stopping.get(key)
                if cleanup:
                    await asyncio.shield(cleanup)
        return run if wait else dict(run_id=key, status=run.status)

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
            if (run.status == "RUNNING" and run.package_id == info["package_id"]
                    and run.component_hashes["agent"] == info["component_hashes"]["agent"]):
                run.participants.setdefault(name, RunParticipant(agent_id=name, status="ACTIVE")).status = "ACTIVE"
                run.instances.setdefault(name, slot(name)).status = "RUNNING"

    def record_progress(self, host, progress):
        run = self.find(progress.run_id)
        if run and run.status in ("STARTING", "RUNNING") and host in run.instances and progress.host == host:
            self.progress[run.run_id, host] = progress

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
        # 回收超时后 monitor 仍会通知退出。急停等待回执期间不得提前释放主任务锁。
        if (run.status == "STOPPING" and run.run_id not in self.stopping
                and run.run_id not in self.link.emergencies and run.run_id not in self.supervisor.children):
            self._stopped(run)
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

    def check_services(self, name, reconnect=False):
        # 同机其他服务的快照不能替代本服务。重连后也要识别离线期间消失的实例。
        for key, service in list(self.active_services.items()):
            if service.status != "RUNNING" or name not in service.instances:
                continue
            grace = self.service_grace.get(key, {})
            present = (name, key) in self.link.state.service_instances
            if not present and not reconnect and time.monotonic() < grace.get(name, 0):
                continue
            grace.pop(name, None)
            if not present:
                service.instances[name].status = "FAILED"
                self.finish(service, "FAILED")

    def participant(self, run, name, status, reason=None):
        item = run.participants[name]
        if item.status != status:
            item.status = status
            self.local.participant(run.run_id, name, status, reason)
            self.link.store.event(dict(code="PARTICIPANT_STATE_CHANGED", source=name, run_id=run.run_id,
                                       severity="WARN" if status != "ACTIVE" else "INFO", status=status))

    def observe(self, node, state):
        self.check_services(node.name)
        run = self.current_main_run
        if not run or node.name not in run.participants:
            return
        item = run.instances.get(node.name)
        if run.status in TERMINAL or run.status == "STOPPING":
            if item and item.status == "STOPPING" and node.name not in self.link.state.cleaning:
                item.status = "STOPPED"
            return
        if run.status == "STARTING" and state.active_run_id != run.run_id:
            return
        if state.active_run_id == run.run_id and state.control_state in ("ACTIVE", "HOLDING"):
            self.participant(run, node.name, state.control_state)
        elif state.control_state == "DETACHED" or (run.status == "RUNNING" and not state.active_run_id
                                                  and (not item or item.status != "SUCCEEDED")):
            self.participant(run, node.name, "DETACHED")
        if item and item.status == "LOST":
            match = next((i for i in state.running_instances if i["run_id"] == run.run_id), None)
            item.status = match["status"] if match else "FAILED"

    def evaluate(self, run, now):
        for name, participant in run.participants.items():
            node = self.link.nodes[name]
            if node.control:
                self.link.last_seen[name] = node.control.last_seen
            participant.silent_duration_ms = int(1000 * max(0, now - self.link.last_seen[name]))
            if participant.silent_duration_ms > 5000:
                participant.has_data_gap = run.has_data_gap = True
                self.participant(run, name, "LOST", "LINK_LOST")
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

    async def monitor(self):
        while True:
            await asyncio.sleep(0.05)
            for run in [self.current_main_run, *self.active_services.values()]:
                if run and run.status == "STARTING" and any(
                        not self.link.nodes[n].online for n in run.participants):
                    self.finish(run, "FAILED")
                if not run or run.status != "RUNNING":
                    continue
                self.evaluate(run, time.monotonic())
