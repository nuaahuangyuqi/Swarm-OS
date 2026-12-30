"""组装 M2。AgentClient 负责网络与排队，本模块只处理宿主业务。"""
import asyncio
import logging
import ssl
import time
from collections import Counter, deque

from swarm_comm.client import AgentClient
from swarm_comm.local import LocalHost, local_command
from swarm_comm.recovery import PendingResults
from swarm_comm.route import Uplink
from swarm_comm.schedule import Schedule
from swarm_common import Envelope, Hello, uid
from swarm_common.models import RunResult

from .adapters.px4_bridge import Px4BridgeAdapter
from .adapters.sim import SimAdapter
from .arbitrator import MotionArbitrator
from .config import AgentConfig
from .packages import PackageStore, PrimitiveInUse
from .supervisor import ProcessSupervisor


class AgentDaemon:
    def __init__(self, config: AgentConfig, adapter=None):
        self.config = config
        if adapter is None:
            if (config.source_type, config.adapter_type) == ("sim", "sim"):
                adapter = SimAdapter(config.local_frame_offset)
            elif config.source_type in ("sim", "real") and config.adapter_type == "px4_bridge":
                adapter = Px4BridgeAdapter(config.local_frame_offset, config.adapter_config,
                                           device_id=config.device_id, agent_id=config.agent_id,
                                           source_type=config.source_type)
            else:
                raise ValueError(f"不支持的设备组合 {config.source_type} + {config.adapter_type}")
        self.adapter = adapter
        self.store = PackageStore(config.packages_dir, config.builtin_primitives_dir,
                                  self.adapter.hardware_capabilities)
        self.schedule = Schedule()
        self.motion = MotionArbitrator(self.schedule, self.adapter, self.store, self.event)
        if isinstance(adapter, Px4BridgeAdapter):
            adapter.on_fault = self._adapter_fault
            adapter.run_active = lambda: bool(self.schedule.active or self._starting_main)
            self._starting_main = False
        self.schedule.on_revoke = self.motion.revoked
        self.results = PendingResults(config.agent_id)
        self.uplink = Uplink()
        self.local = LocalHost(config.agent_id, self.forward, self.lost, self.trace,
                               on_telemetry=self.telemetry, on_control=self.control,
                               on_result=self.result, on_progress=self.progress)
        self.supervisor = ProcessSupervisor(self.local, self.exited)
        self.sync = None
        self.client = None
        self.sequences = Counter()
        self.local_seq = Counter()
        self.stream_seq = 0
        self.motion.on_status = self.action_status
        self.motion.on_state = lambda run, state, reason: self.local.participant(run, config.agent_id, state, reason)
        self.queued_starts = set()
        self.latest = None
        self.last_status = {}
        self.terminal_runs = deque(maxlen=256)
        self.reported = set()
        self.protection = None
        self.boot = uid("aboot")

    @property
    def active(self):
        return self.schedule.active

    @property
    def epoch(self):
        return self.motion.epoch

    @property
    def channel(self):
        return getattr(self.client, "control", None)

    def snapshot(self):
        state = self.schedule.snapshot(self.epoch, self.sequences)
        services = [self.store.packages[c["package_id"]].summary.provided_capabilities
                    for run, c in self.schedule.configs.items()
                    if c["kind"] == "service" and run not in self.schedule.ended_runs]
        state.effective_capabilities = self.store.effective(services)
        state.control_state = self.motion.state
        state.active_motion_source = self.motion.source
        state.device_connected = self.adapter.device_connected
        return state

    def trace(self, kind, *args):
        if kind == "welcome":
            self.queued_starts.clear()
            if args[1] == "REVOKE_AND_STOP" and self.active:
                self.schedule.revoke(self.active)
        logging.debug("%s %s", kind, args)

    def on_message(self, stage, msg):
        # 调度消费者可能正等待上一进程退出，入队时就要能被急停取消。
        if stage == "receive" and msg.msg_type == "run.start" and msg.run_id:
            self.queued_starts.add(msg.run_id)

    async def emergency(self, request):
        for run in self.queued_starts:
            if run not in self.schedule.configs:
                self.schedule.mark_ended(run)
        return await self.motion.emergency(request)

    def _adapter_fault(self, reason):
        if self.active:
            self.motion.detach(reason)
            return
        # 空闲时只报事件，也不覆盖此前撤权留下的 DETACHED。
        link_fault = reason in ("BRIDGE_DISCONNECTED", "ROS_STATE_STALE", "PX4_DISCONNECTED")
        self.event(reason, "WARN" if link_fault else "CRITICAL")

    def event(self, code, severity, run=None, detail=None):
        if self.channel and not self.channel.closed:
            self.channel.send("event.report", dict(event_id=uid("evt"), code=code, title=str(code),
                              source=self.config.agent_id, severity=severity, run_id=run or self.active, detail=detail,
                              timestamp_ms=time.time_ns() // 1_000_000), run_id=run or self.active)
        if self.sync:
            self.sync()

    def status(self, run, status):
        if run in self.terminal_runs or self.last_status.get(run) == status:
            return
        self.last_status[run] = status
        self.sequences[run] += 1
        if self.channel and not self.channel.closed:
            self.channel.send("instance.status", dict(run_id=run, host=self.config.agent_id,
                              component_role="agent", status=status, state_seq=self.sequences[run],
                              updated_at_ms=time.time_ns() // 1_000_000), run_id=run)
        if status in ("FAILED", "STOPPED", "SUCCEEDED"):
            # 进程回收前仍可能生成快照，终态序号不能回退到零。
            if len(self.terminal_runs) == self.terminal_runs.maxlen:
                self.sequences.pop(self.terminal_runs[0], None)
            self.terminal_runs.append(run)
            self.last_status.pop(run, None)

    def lost(self, run, tags):
        if run == self.active and not self.schedule.running:
            # 已报 READY 的算法若在放行前失联，不能再确认激活。
            self.schedule.revoke(run)
            self.status(run, "FAILED")
            self.local.background(self.stop(run))
        if tags:
            self.event("CAPABILITY_LOST", "ERROR", run)

    def exited(self, run, code):
        cfg = self.schedule.configs.get(run)
        if not cfg:
            return
        failed = code != 0 or cfg["kind"] == "service" or run not in self.reported
        self.reported.discard(run)
        if failed and run == self.active:
            if (self.motion.state == "ACTIVE" and self.adapter.in_air and self.adapter.armed
                    and self.adapter.device_connected and not self.adapter.rc_override
                    and not self.adapter.takeover_seen):
                token = self.motion.begin_hold("INSTANCE_EXITED")
                self.protection = asyncio.create_task(self.protect_exit(run, token))
                return
            self.motion.detach("INSTANCE_EXITED")
        self.schedule.remove(run)
        self.status(run, "FAILED" if failed else "SUCCEEDED")
        if self.sync:
            self.sync()

    async def protect_exit(self, run, token):
        await self.motion.confirm_hold(token)
        if self.active == run:
            self.motion.detach("INSTANCE_EXITED")
        if run in self.schedule.configs:
            self.schedule.remove(run)
            self.status(run, "FAILED")
            if self.sync:
                self.sync()

    def forward(self, msg):
        if not self.channel or self.channel.closed:
            return "offline"
        return self.uplink.send(msg, self.channel, getattr(self.client, "stream_channel", None))

    def sample(self, session, seq):
        # 设备断连后沿用最后的采样序号，禁止用新时间戳掩盖冻结。
        if self.adapter.device_connected or self.latest is None:
            self.latest = self.adapter.sample(session, seq)
        return self.latest.model_dump()

    async def telemetry(self, msg):
        if self.adapter.device_connected or self.latest is None:
            self.client.next_sample()
        await self.local.send(msg.run_id, "telemetry.push", self.latest.model_dump(), reply_to=msg.msg_id)

    def progress(self, progress):
        if self.channel and not self.channel.closed:
            self.channel.send("instance.progress", progress.model_dump(), run_id=progress.run_id)

    async def result(self, msg):
        result = RunResult.model_validate(msg.payload)
        if result.reported_by != self.config.agent_id:
            raise ValueError("结果来源不匹配")
        self.reported.add(msg.run_id)
        self.results.add(msg.run_id, result.model_dump())
        if self.channel and not self.channel.closed:
            self.results.flush(self.channel)
        await self.local.send(msg.run_id, "run.result_ack", {"status": "QUEUED"}, reply_to=msg.msg_id)

    def action_status(self, status, local):
        if local:
            name = self.config.agent_id
            msg = Envelope(sender=name, target=name, run_id=status.run_id,
                           msg_type="control.status", payload=status.model_dump())
            self.local.background(self.local.deliver(msg))
        elif self.channel and not self.channel.closed:
            self.channel.send("control.status", status.model_dump(), run_id=status.run_id)

    async def control(self, msg):
        received = self.local.received.get(msg.run_id, time.monotonic())
        name = self.config.agent_id
        scope = msg.run_id, name, name
        stream = msg.msg_type == "control.stream"
        try:
            cmd = local_command(msg, self.epoch, (self.stream_seq if stream else self.local_seq[scope]) + 1)
            if msg.target != name:
                raise ValueError("端侧仅允许本机控制")
        except ValueError:
            if stream:
                logging.warning("1001 INVALID_SCHEMA: control.stream %s", msg.msg_id)
                return
            return await self.local.control_result(msg, "REJECTED", error_code=1001)
        if stream:
            if not self.client.can_control(cmd.run_id, received):
                return
            self.stream_seq = cmd.seq
            self.motion.stream(cmd)
            return
        if cmd.run_id != self.active or cmd.context_epoch != self.epoch:
            # 授权检查先于历史回执查询，防止撤权后命中旧 ACK。
            ack = await self.motion.discrete(cmd, local=True)
        elif not self.client.can_control(cmd.run_id, received):
            return await self.local.control_result(msg, "REJECTED", error_code=5002)
        else:
            async def execute(command):
                self.local_seq[scope] = command.cmd_seq
                return await self.motion.discrete(command, local=True)

            ack = await self.client.ledger.dispatch(name, name, cmd, received, execute)
        await self.local.control_result(msg, ack.status, error_code=ack.error_code,
                                        reason=ack.reason, message=ack.message)

    async def start(self, cfg):
        run = cfg["run_id"]
        main = cfg["kind"] == "main_task"
        role = cfg.get("component_role")

        def reject(code):
            return dict(run_id=run, status="REJECTED", error_code=code)

        if run in self.schedule.ended_runs:
            return reject(5002)
        if run not in self.schedule.configs:
            if not all(key in cfg for key in ("grant_control", "package_id", "version", "manifest_hash")):
                return reject(1001)
            if main and self.active:
                return reject(5001)
            if main:
                if not self.adapter.device_connected:
                    return reject(2002)
                if isinstance(self.adapter, Px4BridgeAdapter):
                    if self.adapter.live_fault or not self.adapter.can_reset_run_faults():
                        return reject(2004)
                elif self.motion.safety_fault:
                    return reject(2004)
            if role:
                error = self.store.check(cfg, self.snapshot().effective_capabilities)
                if error:
                    return reject(error)
            if main:
                if isinstance(self.adapter, Px4BridgeAdapter):
                    self.adapter.reset_run_faults()
                else:
                    self.adapter.takeover_seen = False

        async def launch(run, role):
            context = {k: cfg.get(k) for k in ("inputs", "peers", "participants", "enu_origin",
                                               "capabilities", "device_profiles")}
            self.status(run, "STARTING")
            await self.supervisor.launch(run, self.store.packages[cfg["package_id"]], context)

        def cancelled():
            return (role and run not in self.local.ready) or (main and (
                not self.adapter.device_connected or self.motion.safety_fault or self.adapter.takeover_seen))

        new = run not in self.schedule.configs
        self._starting_main = main and new
        try:
            ack = await self.schedule.start(cfg, launch, cancel_check=cancelled, on_abort=self.supervisor.stop)
        except (OSError, RuntimeError, TimeoutError):
            self.schedule.mark_ended(run)
            self.status(run, "FAILED")
            return reject(5003 if main else 3003)
        finally:
            self._starting_main = False
        if new and ack["status"] == "READY":
            if main:
                self.motion.grant()
            if role:
                self.status(run, self.schedule.instance_status(run))
        elif new and run in self.last_status:
            self.status(run, "STOPPED")
        return ack

    async def stop(self, run):
        self.reported.discard(run)
        cfg = self.schedule.configs.get(run)
        if cfg and cfg.get("component_role"):
            # 立即撤权，进程退出前保留 STOPPING 槽位供 Ground 对账。
            if not self.schedule.revoke(run):
                self.schedule.mark_ended(run)
            self.status(run, "STOPPING")
            if self.sync:
                self.sync()
            started = time.monotonic_ns()
            try:
                await self.supervisor.stop(run)
            except TimeoutError:
                logging.exception("进程组回收超时 %s", run)
                self.status(run, "FAILED")
                return dict(run_id=run, status="FAILED")
            finally:
                # 断链取消调度时，supervisor 也可能已经强制回收了进程。
                if run not in self.supervisor.children:
                    self.schedule.remove(run)
                    self.status(run, "STOPPED")
                    self.event("PROCESS_REAPED", "INFO", run,
                               dict(process_exit_ms=(time.monotonic_ns() - started) / 1e6))
        else:
            self.schedule.remove(run)
        return dict(run_id=run, status="STOPPED" if cfg else "NOT_FOUND")

    async def primitive(self, body):
        package = self.store.packages.get(body["package_id"])
        error = None
        if self.active or self.adapter.in_air:
            error = 5001
        elif package is None:
            error = 4001
        elif package.summary.version != body["version"]:
            error = 4003
        else:
            try:
                await self.store.activate(body["package_id"], body["capability"], body["enabled"])
            except PrimitiveInUse:
                error = 5001
            except Exception:
                logging.exception("原语切换失败")
                error = 3001
            if self.client:
                self.client.hello.installed_packages = [s.model_dump() for s in self.store.installed]
        ack = dict(status="REJECTED" if error else "ACCEPTED",
                   effective_capabilities=self.snapshot().effective_capabilities)
        if error:
            ack["error_code"] = error
        return ack

    async def receive(self, channel, msg):
        kind, data, run = msg.msg_type, msg.payload, msg.run_id
        if kind in ("peer.msg", "peer.ack"):
            return await self.local.deliver(msg)
        if kind == "run.result_ack":
            self.results.confirm(msg)
            return
        if kind == "run.start":
            self.queued_starts.discard(run)
        if kind in ("run.start", "run.stop"):
            if not run or data.get("run_id") != run:
                ack = dict(run_id=run, status="REJECTED", error_code=1001)
            else:
                ack = await self.start(data) if kind == "run.start" else await self.stop(run)
            ack["context_epoch"] = self.epoch
        elif kind == "primitive.activate":
            ack = await self.primitive(data)
        else:
            raise ValueError(f"未知调度消息 {kind}")
        if self.sync:
            self.sync()
        channel.send(kind + "_ack", ack, reply_to=msg.msg_id, run_id=run)

    async def watch(self):
        previous = None
        while True:
            ch = self.channel
            if ch:
                await self.motion.watchdog(time.monotonic() - ch.last_seen,
                                           stale_stream=self.client.holding_epoch == self.epoch)
            if self.active and self.schedule.running and self.active in self.supervisor.children:
                self.status(self.active, "RUNNING")
            current = self.active, self.epoch, self.motion.state, self.adapter.device_connected
            if current != previous and self.sync:
                self.sync()
                previous = current
            await asyncio.sleep(0.025)

    async def run(self):
        c = self.config
        await self.adapter.connect()
        try:
            for tag, package in c.default_active_primitives.items():
                await self.store.activate(package, tag)
            hello = Hello(agent_id=c.agent_id, device_id=c.device_id, device_token=c.device_token,
                          device_type=c.device_type, adapter_type=c.adapter_type, source_type=c.source_type, agent_boot_id=self.boot,
                          last_ground_boot_id=None, hardware_capabilities=self.adapter.hardware_capabilities,
                          installed_packages=[s.model_dump() for s in self.store.installed],
                          **self.snapshot().model_dump())
            tls = ssl.create_default_context(cafile=c.tls_ca_cert) if c.tls_ca_cert else None
            self.client = AgentClient(c.ground_url, hello, schedule=self.schedule, config=c.comm_config,
                                      ssl_context=tls, execute=self.motion.discrete, telemetry=self.sample,
                                      on_message=self.on_message, on_stream=self.motion.stream,
                                      on_emergency=self.emergency)
            self.client.local = self.local
            self.client.recovery = self
            self.motion.clear_holding = self.client.clear_holding
            async with self.local.listen():
                try:
                    async with asyncio.TaskGroup() as tasks:
                        watcher = tasks.create_task(self.watch())
                        await self.client.run()
                        watcher.cancel()
                finally:
                    await self.supervisor.close()
                    if self.protection:
                        await self.protection
        finally:
            pending = set(self.motion.tasks)
            if self.active:
                self.schedule.revoke(self.active)
            pending.update(self.motion.cancellations)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            await self.adapter.disconnect()
