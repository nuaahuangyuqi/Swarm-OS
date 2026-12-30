import asyncio
import logging
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

from swarm_comm.channel import Channel
from swarm_comm.local import LocalHost, local_command
from swarm_comm.realtime import RealtimeStateStore
from swarm_comm.server import GroundServer
from swarm_comm.transport import noop
from swarm_common import Envelope

from . import api
from .link import GroundLink, now_ms
from .preflight import GroundError
from .registry import PackageRegistry
from .scheduler import RunScheduler, TERMINAL


class GroundDaemon:
    def __init__(self, config):
        self.config = config
        self.registry = PackageRegistry(config.ground_packages_dir)
        self.server = GroundServer(config.devices, config=config.comm_config)
        self.app = self.server.app
        self.store = RealtimeStateStore(self.server.nodes, config.operator_token,
                                        config.allowed_origins, snapshot_provider=self.snapshot)
        self.server.on_event = self.store.event
        self.link = GroundLink(self.server, self.registry, self.store)
        self.server.recovery = self.link
        self.local = LocalHost("ground", self.forward, noop, noop, on_control=self.control,
                               on_telemetry=self.telemetry, on_result=self.result,
                               on_progress=lambda data: self.scheduler.record_progress("ground", data))
        # 复用与远端相同的 Channel 队列和 Router 限流规则。
        self.channel = Channel("ground", "ground", self.deliver, noop)
        self.ground_node = SimpleNamespace(name="ground", control=self.channel, stream=self.channel)
        self.scheduler = RunScheduler(self.registry, self.link, self.local, self.ground_node)
        self.link.scheduler = self.scheduler
        self.app.router.lifespan_context = self.lifespan
        api.mount(self)

    @asynccontextmanager
    async def lifespan(self, app):
        self.store.event(dict(code="GROUND_RESTARTED", severity="WARN", timestamp_ms=now_ms()))
        async with self.local.listen():
            async with asyncio.TaskGroup() as group:
                writer = group.create_task(self.channel.writer())
                monitor = group.create_task(self.scheduler.monitor())
                try:
                    yield
                finally:
                    monitor.cancel()
                    self.channel.close()
                    writer.cancel()
                    if self.server.router:
                        self.server.router.close()
                    try:
                        for task in self.scheduler.starting.values():
                            task.cancel()
                        await asyncio.gather(*self.scheduler.starting.values(), return_exceptions=True)
                        results = await asyncio.gather(*self.scheduler.cleanup, return_exceptions=True)
                        for result in results:
                            if isinstance(result, Exception):
                                logging.error("停机清理失败", exc_info=result)
                    finally:
                        await self.scheduler.supervisor.close()

    def snapshot(self):
        run = self.scheduler.current_main_run
        return dict(agents=self.link.views(), current_main_run=run.model_dump() if run else None,
                    active_services={k: v.model_dump() for k, v in self.scheduler.active_services.items()},
                    recent_events=list(self.store.recent_events))

    async def deliver(self, raw):
        await self.local.deliver(Envelope.model_validate_json(raw))

    def forward(self, msg):
        router = self.server.router
        if not router or router.closed or msg.run_id != router.run:
            return "offline"
        stream = msg.msg_type == "peer.msg" and msg.payload.get("delivery") != "RELIABLE"
        router.route(self.ground_node, msg, stream)

    async def telemetry(self, msg):
        run = self.scheduler.find(msg.run_id)
        if run and run.status in TERMINAL:
            run = None
        if run and msg.target == "ground" and msg.payload.get("all") is True:
            now = time.monotonic()
            payload = {}
            for name in run.participants:
                node = self.server.nodes.get(name)
                if node is None:
                    continue
                age = int((now - node.last_sample) * 1000) if node.latest and node.last_sample else None
                online = node.online and not node.control.closed
                payload[name] = dict(agent_id=name, sample=node.latest, online=online,
                                     fresh=online and age is not None and node.fresh, telemetry_age_ms=age)
        elif run and msg.target in run.participants:
            node = self.server.nodes.get(msg.target)
            payload = (node and node.latest) or {"sample": None}
        else:
            payload = {} if msg.payload.get("all") else {"sample": None}
        await self.local.send(msg.run_id, "telemetry.push", payload, reply_to=msg.msg_id)

    async def result(self, msg):
        # 地面组件与远端上报共用来源、任务有效期及首份结果检查。
        request = msg.model_copy(update={"payload": dict(host="ground", run_id=msg.run_id, result=msg.payload)})
        try:
            status = self.scheduler.record("ground", request)
        except ValueError:
            logging.warning("1001 INVALID_SCHEMA: run.result %s", msg.msg_id)
            status = "EXPIRED"
        await self.local.send(msg.run_id, "run.result_ack", {"status": status}, reply_to=msg.msg_id)

    async def control(self, msg):
        run = self.scheduler.find(msg.run_id)
        try:
            data = local_command(msg, 1, 1)
        except ValueError:
            if msg.msg_type == "control.stream":
                logging.warning("1001 INVALID_SCHEMA: control.stream %s", msg.msg_id)
                return
            return await self.local.control_result(msg, "REJECTED", error_code=1001)
        try:
            if msg.msg_type == "control.stream":
                self.link.stream(msg.target, run, data)
                return
            reply = await self.link.command(msg.target, run, data.capability, data.action,
                                            data.params, data.ttl_ms, data.cmd_id)
        except GroundError as exc:
            if msg.msg_type != "control.stream":
                await self.local.control_result(msg, "REJECTED", error_code=exc.body["error_code"], message=str(exc))
            return
        ack = reply.ack
        await self.local.control_result(msg, reply.outcome, error_code=ack.error_code if ack else reply.error_code,
                                        reason=ack.reason if ack else None, message=ack.message if ack else reply.message)
