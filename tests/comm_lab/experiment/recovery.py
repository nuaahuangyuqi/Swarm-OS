"""第三批的模拟任务、服务及故障开关，状态通过握手和实际消息同步。"""
from contextlib import asynccontextmanager

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from swarm_common import State
from swarm_comm.recovery import GroundRecovery, PendingResults
from .traffic import Trace

PACKAGE = dict(package_id="pkg.mock.observer", version="1.0", manifest_hash="mock-v1")
SERVICE = "run-20261224-120000-0003"
CAPABILITY = "mock.observation"


class AgentState:
    def __init__(self, name, directory, options):
        self._active = None
        self.epoch = 1
        self.observation = None
        self.options = options
        self.results = PendingResults(name)
        self.trace = Trace(directory / (name + ".jsonl"))
        self.sync = None

    @property
    def active(self):
        return self._active

    @active.setter
    def active(self, run):
        if run != self._active:
            self.epoch += 1
            self._active = run

    def snapshot(self):
        instances = []
        caps = ["telemetry.pose"]
        if self.active:
            instances.append(dict(kind="main_task", run_id=self.active, status="RUNNING",
                                  package_id="pkg.mock.counter", version="1.0", state_seq=1))
        if self.observation is not None:
            caps.append(CAPABILITY)
            instances.append(dict(kind="service", run_id=SERVICE, status="RUNNING", state_seq=1,
                                  package_id=PACKAGE["package_id"], version=PACKAGE["version"]))
        return State(context_epoch=self.epoch, control_state="ACTIVE" if self.active else "IDLE", active_run_id=self.active,
                     active_motion_source=None, device_connected=True, running_instances=instances,
                     effective_capabilities=caps)

    @asynccontextmanager
    async def listen(self):
        # 独立 Mock 服务持有这个本机连接。进程退出时清空最后一帧。
        async def service(ws):
            if await ws.recv() != self.options["key"]:
                await ws.close(1008)
                return
            try:
                async for raw in ws:
                    first = self.observation is None
                    self.observation = int(raw)
                    if first:
                        self.trace("service_ready", self.observation)
                        if self.sync:
                            self.sync()
            except ConnectionClosed:
                pass
            finally:
                self.observation = None
                self.trace("cache_cleared", self.observation)
                if self.sync:
                    self.sync()

        async with serve(service, "127.0.0.1", 0) as server:
            self.options["port"].value = server.sockets[0].getsockname()[1]
            yield

    async def receive(self, ch, msg):
        run = msg.run_id
        if msg.msg_type == "run.start":
            assert msg.payload["grant_control"] and self.active in (None, run)
            self.active = run
            self.trace("grant", run)
            ch.send("run.start_ack", {"run_id": run, "context_epoch": self.epoch, "status": "READY"},
                    reply_to=msg.msg_id, run_id=run)
            self.sync()
        elif msg.msg_type == "run.stop":
            found = self.active == run
            if found:
                self.active = None
            self.trace("stop", run, found)
            ch.send("run.stop_ack", {"run_id": run, "context_epoch": self.epoch, "status": "STOPPED" if found else "NOT_FOUND"},
                    reply_to=msg.msg_id, run_id=run)
            # 模拟变化通知缺失，让丢停止回执的用例确实等到下一次周期快照。
            if not self.options["periodic_only"].is_set():
                self.sync()
        elif msg.msg_type == "test.finish":
            assert run == self.active
            self.results.add(run, {"reported_by": self.results.host, "summary": msg.payload["value"], "business_success": True})
            self.results.flush(ch)
        elif msg.msg_type == "run.result_ack":
            attempts = self.results.confirm(msg)
            if attempts:
                self.trace("confirmed", run, msg.payload["status"], attempts)
        else:
            raise ValueError(msg.msg_type)


class RecoveryExperiment:
    def __init__(self, ground, directory):
        self.ground = ground
        self.state = GroundRecovery(dict(package_id=PACKAGE["package_id"], version=PACKAGE["version"]))
        self.trace = Trace(directory / "ground.jsonl")
        self.hold = set()
        self.fault = None
        self.trace("boot", ground.boot)

    def begin(self, run, participants=None):
        nodes = [self.ground.nodes[k] for k in (participants or self.ground.nodes)]
        if not all(n.online for n in nodes) or not self.state.begin(run):
            self.trace("blocked", run)
            return False
        for n in nodes:
            n.control.send("run.start", dict(run_id=run, kind="main_task", grant_control=True,
                           package_id="pkg.mock.counter", version="1.0", manifest_hash="mock-v1",
                           component_hashes={}, component_role=None), run_id=run)
        return True

    def hello(self, node, hello, restarted):
        # 摘要随握手安装清单传输，不再写入运行实例。
        assert any(all(item.get(k) == v for k, v in PACKAGE.items()) for item in hello.installed_packages)
        action, expected = self.state.reconcile(node.name, hello, restarted)
        self.trace("hello", node.name, hello.agent_boot_id, action, expected,
                   hello.effective_capabilities, hello.running_instances)
        return action, expected

    def connected(self, node, ch):
        if node.name in self.state.cleaning:
            self.state.stop(node.name, ch)

    def sync(self, node, ch, state):
        result = self.state.sync(node.name, state)
        if result == "residual":
            self.state.stop(node.name, ch)
        elif result:
            self.trace("clean", node.name, result, state.active_run_id, state.running_instances)

    async def receive(self, node, ch, msg):
        name = node.name
        if msg.msg_type == "run.start_ack":
            self.trace("start_ack", name, msg.run_id)
        elif msg.msg_type == "run.stop_ack":
            if self.fault == ("drop_stop_ack", name):
                self.trace("dropped_stop_ack", name)
                self.fault = None
                return
            self.state.stop_ack(name, msg)
            self.trace("stop_ack", name, msg.run_id)
        elif msg.msg_type == "run.result":
            if self.fault == ("cut_result", name):
                self.fault = None
                self.hold.add(name)
                self.trace("cut_result", name, msg.run_id)
                ch.close()
                await ch.socket.close(1012)
                return
            status, inserted = self.state.store(name, msg)
            self.trace("result", name, msg.run_id, status, inserted, msg.payload["result"]["summary"])
            if self.fault == ("drop_result_ack", name):
                self.fault = None
                self.trace("dropped_result_ack", name, msg.run_id)
                return
            ch.send("run.result_ack", dict(run_id=msg.run_id, host=name, status=status),
                    run_id=msg.run_id, reply_to=msg.msg_id)
