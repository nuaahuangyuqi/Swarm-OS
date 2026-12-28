"""模拟业务与本机故障注入。"""
import asyncio
import os

from swarm_common import Hello, Emergency, uid
from swarm_comm.client import AgentClient
from swarm_comm.config import CommConfig
from swarm_comm.route import Uplink
from .mock import STATE, Audit, telemetry
from .traffic import LocalPeer, Trace, stamp, usable


class Agent(AgentClient):
    def __init__(self, url, name, token, directory, freeze, probe=None, recovery=None):
        installed = []
        if recovery:
            from .recovery import PACKAGE
            installed.append(dict(**PACKAGE, kind="service", components=["agent"], component_hashes={"agent": "mock-v1"}))
        hello = Hello(**STATE.model_dump(), agent_id=name, device_token=token,
                           device_id="dev-" + name[4:], source_type="sim", adapter_type="sim",
                           agent_boot_id=uid("aboot"), last_ground_boot_id=None,
                           hardware_capabilities=STATE.effective_capabilities, installed_packages=installed)
        audit = Audit(directory, name)
        super().__init__(url, hello, execute=audit.execute, telemetry=telemetry, on_message=audit,
                         supports_reason=os.getenv("M4_ACK_REASON", "1") != "0",
                         config=CommConfig(sndbuf=probe["sndbuf"] if probe else None))
        self.freeze = freeze
        if recovery and recovery.get("interfaces"):
            from .components import InterfaceAgent
            self.recovery = InterfaceAgent(self, directory, recovery)
        elif recovery:
            from .recovery import AgentState
            self.recovery = AgentState(name, directory, recovery)
        self.probe = probe
        if probe:
            self.trace = Trace(directory / (name + "-down.jsonl"))
            self.local = self.recovery.local if recovery else LocalPeer(probe, self)
            self.uplink = Uplink()
            self.stream_url = probe["stream_url"]
            self.compression = None

    def next_sample(self):
        if self.freeze.is_set() and self.seq:
            return telemetry(self.session, self.seq)
        return super().next_sample()

    def stamp(self, data, generated):
        stamp(data, self.control, generated, self.probe["padding"].value if self.probe else None)

    def usable(self, msg):
        return usable(msg, self.control, self.trace if self.probe else None)

    async def before_dispatch(self, command):
        if isinstance(command, Emergency):
            delay = 150 if command.reason == "test-queue" else 0
        else:
            delay = command.params.get("queue_ms")
        if delay:
            self.trace("waiting", command.cmd_id)
            await asyncio.sleep(delay / 1000)

    async def send_ack(self, ch, msg, ack):
        options = msg.payload["params"]
        if delay := options.get("ack_ms"):
            await asyncio.sleep(delay / 1000)
        if not options.get("drop_ack"):
            await super().send_ack(ch, msg, ack)

    async def handle_other(self, ch, msg):
        if self.probe and msg.msg_type == "test.resume":
            if (msg.run_id,msg.payload["context_epoch"]) == self.context:
                self.holding_epoch = None
                self.trace("resumed",self.context[1],self.received_seq)
                self.sync()
            return
        await super().handle_other(ch, msg)

    async def run(self):
        if self.recovery:
            async with self.recovery.listen():
                await self.connect_loop()
        elif self.probe:
            async with self.local.listen():
                await self.connect_loop()
        else:
            await self.connect_loop()


def run_agent(*args):
    asyncio.run(Agent(*args).run())
