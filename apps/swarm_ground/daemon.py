import asyncio
import time
from contextlib import asynccontextmanager
from types import SimpleNamespace

from swarm_comm.channel import Channel
from swarm_comm.local import LocalHost
from swarm_comm.realtime import RealtimeStateStore
from swarm_comm.server import GroundServer
from swarm_comm.transport import noop
from swarm_common import Ack, Envelope, Stream
from swarm_common.models import RunResult

from . import api
from .link import GroundLink, now_ms
from .preflight import GroundError
from .registry import PackageRegistry
from .scheduler import RunScheduler


class GroundDaemon:
    def __init__(self, config):
        self.config = config
        self.registry = PackageRegistry(config.ground_packages_dir)
        self.server = GroundServer(config.devices, config=config.comm_config)
        self.app = self.server.app
        self.store = RealtimeStateStore(self.server.nodes, config.operator_token,
                                        config.allowed_origins, snapshot_provider=self.snapshot)
        self.link = GroundLink(self.server, self.registry, self.store)
        self.server.recovery = self.link
        self.local = LocalHost("ground", self.forward, noop, noop, on_control=self.control,
                               on_telemetry=self.telemetry, on_result=self.result)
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
                    for task in self.scheduler.starting.values():
                        task.cancel()
                    await asyncio.gather(*self.scheduler.starting.values(), return_exceptions=True)
                    await asyncio.gather(*self.scheduler.cleanup)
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
        if not run or msg.target not in run.participants:
            raise ValueError("遥测目标不属于本任务")
        sample = self.server.nodes[msg.target].latest
        if sample:
            await self.local.send(msg.run_id, "telemetry.push", sample, reply_to=msg.msg_id)

    async def result(self, msg):
        run = self.scheduler.find(msg.run_id)
        result = RunResult.model_validate(msg.payload)
        if not run or result.reported_by != "ground":
            raise ValueError("地面结果来源不匹配")
        run.result = run.node_results.setdefault("ground", result)
        await self.local.send(msg.run_id, "run.result_ack", {"status": "STORED"}, reply_to=msg.msg_id)

    async def control(self, msg):
        run, data = self.scheduler.find(msg.run_id), msg.payload
        if msg.msg_type == "control.stream":
            try:
                node = self.link.authorized(msg.target, run)
            except GroundError:
                return
            if node.stream and not node.stream.closed and node.control.last_peer_ping:
                node.down_seq += 1
                frame = Stream(context_epoch=node.epoch, seq=node.down_seq, run_id=run.run_id,
                               mode=data["mode"], frame=data["frame"], payload=data["payload"],
                               timestamp_ms=now_ms()).model_dump()
                self.server.stamp(node, frame, node.control, time.monotonic())
                node.stream.send("control.stream", frame, run_id=run.run_id)
            return
        cmd_id = data["cmd_id"]
        try:
            if msg.msg_type == "control.resume":
                data = dict(action="resume", capability="control.basic", params={})
            reply = await self.link.command(msg.target, run, data["capability"], data["action"],
                                            data["params"], data.get("ttl_ms", 1000), cmd_id)
        except GroundError as exc:
            ack = Ack(cmd_id=cmd_id, status="REJECTED", error_code=exc.body["error_code"])
        else:
            if reply.outcome == "TIMEOUT_UNKNOWN":
                return
            ack = reply.ack or Ack(cmd_id=cmd_id, status="REJECTED", error_code=2001)
        await self.local.send(msg.run_id, "control.ack", ack.wire(), reply_to=msg.msg_id)
