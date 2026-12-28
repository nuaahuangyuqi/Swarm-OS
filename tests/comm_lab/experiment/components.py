"""启动真实的本机 Mock 子进程，将 Agent 调度消息接到 IPC。"""
import asyncio
import os
import json
import sys
import time
from collections import Counter
from contextlib import asynccontextmanager

from swarm_common import Envelope, uid
from swarm_comm.local import LocalHost
from swarm_comm.schedule import Schedule
from .recovery import AgentState, CAPABILITY
from .run import until
from .traffic import Trace


class Components:
    def __init__(self, host, directory, forward, on_lost):
        self.directory = directory
        self.trace = Trace(directory / f"{host}-ipc.jsonl")
        self.local = LocalHost(host, forward, on_lost, self.trace)
        self.children = {}
        self.other_endpoint = None

    @asynccontextmanager
    async def listen(self):
        async with self.local.listen():
            try:
                yield
            finally:
                for run in list(self.children):
                    await self.stop(run)
        self.trace.file.close()

    async def start(self, run, role, members=()):
        env = self.local.issue(run, role, provided_capabilities=[CAPABILITY] if role == "service" else [])
        env["SWARM_PEERS"] = json.dumps(list(members))
        if self.other_endpoint:
            env["TEST_OTHER_ENDPOINT"] = self.other_endpoint
        proc = await asyncio.create_subprocess_exec(sys.executable, "-m", "experiment.worker",
                    str(self.directory), env={**os.environ, **env})
        self.children[run] = proc
        self.trace("spawn", run, proc.pid)
        await until(lambda: run in self.local.clients or proc.returncode is not None, 3)
        if proc.returncode is not None:
            raise RuntimeError(f"Mock 进程启动失败 {proc.returncode}")

    async def stop(self, run):
        proc = self.children.pop(run, None)
        if proc:
            ws = self.local.clients.get(run)
            if ws:
                await ws.close()
            try:
                await asyncio.wait_for(proc.wait(), 2)
            except TimeoutError:
                proc.kill()
                await proc.wait()
            self.trace("exit", run, proc.pid, proc.returncode)
            await until(lambda: run not in self.local.clients)


class InterfaceAgent(AgentState):
    def __init__(self, agent, directory, options):
        super().__init__(agent.name, directory, options)
        self.agent = agent
        self.schedule = Schedule()
        self.processes = Components(agent.name, directory, self.forward, self.lost)
        self.processes.other_endpoint = options["other_endpoint"]
        self.local = self.processes.local
        self.sequences = Counter()
        self.in_air = False

    def listen(self):
        return self.processes.listen()

    def snapshot(self):
        return self.schedule.snapshot(self.epoch)

    def forward(self, msg):
        return self.agent.uplink.send(msg,self.agent.control,self.agent.stream_channel)

    def status(self, run, role, status, seq=None):
        if seq is None:
            self.sequences[run] += 1
            seq = self.sequences[run]
        self.agent.control.send("instance.status", dict(run_id=run, host=self.agent.name,
                    component_role=role, state_seq=seq, status=status, updated_at_ms=time.time_ns() // 1_000_000), run_id=run)

    def event(self, run, code, **detail):
        body = dict(event_id=uid("evt"), timestamp_ms=time.time_ns() // 1_000_000,
                    source=self.agent.name, severity="WARN" if code == "CAPABILITY_LOST" else "INFO",
                    code=code, title=code, run_id=run, detail=detail)
        self.agent.control.send("event.report", body, run_id=run)

    def lost(self, run, tags):
        cfg = self.schedule.configs.get(run)
        if not cfg:
            return
        self.schedule.remove(run)
        self.active = self.schedule.active
        self.status(run, cfg["component_role"], "FAILED")
        self.sync()
        if tags:
            self.event(run, "CAPABILITY_LOST", tags=tags)

    async def receive(self, ch, msg):
        p, run, kind = msg.payload, msg.run_id, msg.msg_type
        if kind in ("peer.msg", "peer.ack"):
            return await self.local.deliver(msg)
        if kind == "run.start":
            assert p["run_id"] == run
            new = run not in self.schedule.configs
            # 线协议只传执行节点，旧 Mock 的 IPC 角色与能力由本地服务夹具补齐。
            if p["kind"] == "service":
                p = dict(p, capability=CAPABILITY)
            async def launch(run, role):
                await self.processes.start(run, "service" if p["kind"] == "service" else role, p.get("peers", []))
            ack = await self.schedule.start(p, launch)
            if new and ack["status"] == "READY" and p.get("component_role"):
                self.status(run, p["component_role"], "STARTING")
                self.status(run, p["component_role"], "RUNNING")
        elif kind == "run.stop":
            assert run == p["run_id"]
            cfg = self.schedule.configs.get(run)
            found = self.schedule.remove(run)
            await self.processes.stop(run)
            if cfg and cfg.get("component_role"):
                self.status(run, cfg["component_role"], "STOPPED")
            ack = dict(run_id=run, status="STOPPED" if found else "NOT_FOUND")
        elif kind == "primitive.activate":
            ack = self.schedule.primitive(p, self.in_air)
        elif kind == "test.in_air":
            self.in_air = p["value"]
            return
        elif kind == "test.old_ack":
            ch.send("run.start_ack", p, reply_to=msg.msg_id, run_id=run)
            return
        elif kind == "test.stale":
            self.status(run, "agent", "FAILED", p["seq"])
            return
        elif kind == "test.cross_run":
            bad = Envelope(msg_type="peer.msg", run_id=run, sender=self.agent.name, target=p["target"],
                           payload=dict(topic="default", delivery="RELIABLE", peer_seq=1, data=dict(case="cross_run")))
            self.forward(bad)
            return
        elif kind == "test.events":
            for i in range(p["start"], p["end"]):
                self.event(run, "MOCK", index=i, note="x"*p["size"])
            return
        else:
            return await self.local.send(run, kind, p)
        self.active = self.schedule.active
        if kind in ("run.start", "run.stop"):
            ack["context_epoch"] = self.epoch
        self.sync()
        ch.send(kind+"_ack", ack, reply_to=msg.msg_id, run_id=run)
