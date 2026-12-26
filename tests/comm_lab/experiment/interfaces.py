"""第四批 Ground 适配。复用双通道和中转器，地面业务进程也要入队后才确认。"""
import asyncio
import secrets
from contextlib import asynccontextmanager

from swarm_common import Envelope
from swarm_comm.channel import Channel
from swarm_comm.realtime import RealtimeStateStore
from .components import Components
from .recovery import RecoveryExperiment


class InterfaceGround(RecoveryExperiment):
    name = "ground"

    def __init__(self, g, directory):
        super().__init__(g, directory)
        self.store = RealtimeStateStore(g.nodes, secrets.token_urlsafe(24), "http://127.0.0.1:8000")
        g.app.websocket("/ws/ui")(self.store.observe)
        self.processes = Components(self.name, directory, self.forward, self.lost)
        self.pending = {}
        self.instances = {}
        self.stale = 0
        self.running = set()
        self.router = g.router
        self.router.nodes = {**g.nodes, self.name: self}
        self.router.running = self.running
        self.router.run = None
        self.control = Channel(self.name, self.name, self.local_write, self.log)
        self.stream = Channel(self.name, self.name, self.local_write, self.log, stream=True)

    def log(self, stage, msg):
        self.trace(stage, msg.msg_type, msg.msg_id)

    async def local_write(self, raw):
        await self.processes.local.deliver(Envelope.model_validate_json(raw))

    async def dispatch(self, payload):
        live = [k for k in self.running if k==self.name or self.ground.nodes[k].online]
        await self.processes.local.send(self.state.run, "test.send", dict(payload,live=live))

    def lost(self, run, tags):
        self.running.discard(self.name)

    def forward(self, msg):
        stream = msg.msg_type == "peer.msg" and msg.payload.get("delivery") != "RELIABLE"
        self.router.route(self, msg, stream)

    @asynccontextmanager
    async def listen(self):
        async with self.processes.listen():
            writers = [asyncio.create_task(ch.writer()) for ch in (self.control, self.stream)]
            try:
                yield
            finally:
                for task in writers:
                    task.cancel()
                await asyncio.gather(*writers, return_exceptions=True)

    def phase(self, run, status):
        if status == "STARTING":
            self.running.clear()
            self.store.current_main_run = dict(run_id=run, participants=list(self.ground.nodes))
        self.store.current_main_run["status"] = status
        self.state.run = self.router.run = run if status in ("STARTING", "RUNNING") else None
        self.store.event(dict(code="RUN_STATE", run_id=run, status=status))

    async def call(self, name, kind, payload):
        run = payload.get("run_id")
        request = self.ground.nodes[name].control.send(kind, payload, run_id=run)
        future = asyncio.get_running_loop().create_future()
        self.pending[request.msg_id] = future
        try:
            ack = await asyncio.wait_for(future, 3.5 if kind == "run.stop" else 1.5)
            assert (ack.msg_type, ack.sender, ack.run_id) == (kind+"_ack", name, run)
            self.trace("rpc", name, kind, run, request.msg_id, ack.payload)
            return ack.payload
        finally:
            self.pending.pop(request.msg_id)

    async def receive(self, node, ch, msg):
        p, name, run = msg.payload, node.name, msg.run_id
        if msg.msg_type.endswith("_ack") and msg.reply_to in self.pending:
            self.pending[msg.reply_to].set_result(msg)
        elif msg.msg_type == "instance.status":
            assert p["host"] == name and p["run_id"] == run
            key = run, name
            if p["state_seq"] <= self.instances.get(key, {}).get("state_seq", 0):
                self.stale += 1
                self.trace("stale", name, run, p)
                return
            self.instances[key] = p
            self.trace("status", name, run, p)
            if p["component_role"] == "service":
                if p["status"] == "RUNNING":
                    self.store.active_services[run] = p
                else:
                    self.store.active_services.pop(run, None)
            elif run == self.router.run:
                if p["status"] == "RUNNING":
                    self.running.add(name)
                else:
                    self.running.discard(name)
            self.store.event(dict(code="INSTANCE", **p))
        elif msg.msg_type == "event.report":
            self.store.event(dict(host=name, run_id=run, **p))
            self.trace("event", name, p["code"], p.get("index"))
        else:
            await super().receive(node, ch, msg)
