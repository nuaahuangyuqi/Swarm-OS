"""仅使用回环网络，GroundServer 的业务回调由测试端提供。"""
import asyncio
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from time import monotonic

import uvicorn

from swarm_agent.config import load_config
from swarm_agent.daemon import AgentDaemon
from swarm_comm.server import GroundServer
from swarm_common import Command, Envelope, uid


async def until(predicate, timeout=4):
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


class Ground:
    def __init__(self, agent):
        self.agent = agent
        self.pending = {}
        self.results = {}
        self.events = []
        self.emergency_seq = 0
        self.node = None

    def hello(self, node, hello, restarted):
        self.node = node
        self.installed = {p["package_id"]: p for p in hello.installed_packages}
        return "KEEP_AND_SYNC", hello.active_run_id

    def connected(self, node, channel):
        pass

    def sync(self, node, channel, state):
        pass

    async def receive(self, node, channel, msg):
        if msg.msg_type == "run.result":
            self.results[msg.run_id] = msg.payload["result"]
            channel.send("run.result_ack", dict(host=node.name, status="STORED", run_id=msg.run_id),
                         reply_to=msg.msg_id, run_id=msg.run_id)
        elif msg.msg_type == "event.report":
            self.events.append(msg.payload["code"])
        elif msg.reply_to in self.pending:
            self.pending[msg.reply_to].set_result(msg)

    async def call(self, kind, run, /, **payload):
        if kind.startswith("run."):
            payload["run_id"] = run
        msg = self.node.control.send(kind, payload, run_id=run)
        future = asyncio.get_running_loop().create_future()
        self.pending[msg.msg_id] = future
        try:
            reply = await asyncio.wait_for(future, 5)
            assert reply.msg_type == kind + "_ack"
            return reply.payload
        finally:
            del self.pending[msg.msg_id]

    async def start(self, run, package=None, **changes):
        if not package:
            cfg = dict(package_id="pkg.central.test", version="1", kind="main_task",
                       manifest_hash="ground", component_hashes={}, component_role=None)
        else:
            cfg = {k: self.installed[package][k] for k in
                   ("package_id", "version", "manifest_hash", "component_hashes", "kind")}
            cfg["component_role"] = "agent"
        cfg["grant_control"] = cfg["kind"] == "main_task"
        cfg.update(changes)
        return await self.call("run.start", run, **cfg)

    def release(self, run, epoch):
        self.node.control.send("run.running", dict(run_id=run, context_epoch=epoch, started_at_ms=1),
                               run_id=run)

    async def emergency(self, epoch, action="hold"):
        self.emergency_seq += 1
        ch = self.node.control
        msg = Envelope(sender="ground", target=self.node.name, msg_type="control.emergency",
                       payload=dict(scope="DEVICE", cmd_id=uid("cmd"), action=action,
                                    emergency_seq=self.emergency_seq, context_epoch=epoch,
                                    link_session_id=ch.conn_id, expected_boot_id=self.node.boot))
        return await ch.calls.request(msg, ch, timeout_ms=400)

    async def command(self, run, epoch, action):
        self.node.cmd_seq += 1
        cmd = Command(run_id=run, context_epoch=epoch, cmd_id=uid("cmd"), cmd_seq=self.node.cmd_seq,
                      capability="control.basic", action=action, params={}, timestamp_ms=0)
        return await self.node.request(cmd)


@asynccontextmanager
async def lab():
    config = load_config(Path(__file__).resolve().parents[2] / "configs/agent.example.yaml")
    server = GroundServer({config.agent_id: config.device_token})
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        config.ground_url = f"ws://127.0.0.1:{sock.getsockname()[1]}"
        agent = AgentDaemon(config)
        ground = server.recovery = Ground(agent)
        ground.server = server
        uv = uvicorn.Server(uvicorn.Config(server.app, log_level="error", lifespan="off", ws="websockets-sansio"))
        serving = asyncio.create_task(uv.serve(sockets=[sock]))
        running = asyncio.create_task(agent.run())
        try:
            await until(lambda: ground.node and ground.node.fresh)
            yield ground, agent
        finally:
            running.cancel()
            try:
                await running
            except asyncio.CancelledError:
                pass
            finally:
                uv.should_exit = True
                await serving
            assert not agent.supervisor.children


def test_real_packages_and_three_branches():
    async def scenario():
        async with lab() as (g, a):
            assert a.epoch == 1
            for changes in [dict(manifest_hash="bad"), dict(component_hashes={"agent": "bad"})]:
                assert (await g.start("bad", "pkg.mock.perception", **changes))["error_code"] == 4003
            assert (await g.start("s1", "pkg.mock.perception"))["context_epoch"] == 1
            await until(lambda: "vision.target" in a.local.latest)
            assert a.active is None and a.local.latest["vision.target"][1]["denied"] == 6002
            assert (await g.start("r1", "pkg.mock.patrol"))["status"] == "READY"
            assert a.active == "r1" and a.epoch == 2 and not a.schedule.activated
            assert "r1" in a.local.ready
            assert not a.adapter.armed and len(a.supervisor.children) == 2
            assert (await g.call("run.activate", "r1", context_epoch=2))["status"] == "ACTIVATED"
            assert (await g.command("r1", 2, "arm")).error_code == 5002
            g.release("r1", 2)
            await until(lambda: "r1" in g.results and not a.results.items)
            result = g.results["r1"]
            assert result["business_success"] and a.adapter.armed
            assert result["metrics"]["service_error"] == 6002 and result["metrics"]["sample_seq"] > 0
            assert (await g.call("run.stop", "s1"))["status"] == "STOPPED"
            assert (await g.call("run.stop", "r0"))["status"] == "NOT_FOUND"
            assert a.active == "r1" and a.epoch == 2
            assert (await g.call("run.stop", "r1"))["context_epoch"] == 3
            assert (await g.start("r1", "pkg.mock.patrol"))["error_code"] == 5002
            assert (await g.start("r2"))["context_epoch"] == 4
            assert not a.supervisor.children and a.active == "r2"
            assert (await g.command("r2", 4, "arm")).error_code == 5002
            g.release("r2", 4)
            assert (await g.command("r2", 4, "takeoff")).outcome == "ACCEPTED"
            assert (await g.call("run.stop", "r2"))["context_epoch"] == 5

    asyncio.run(scenario())


def test_start_cancel_and_emergency():
    async def scenario():
        async with lab() as (g, a):
            await g.start("s", "pkg.mock.perception")
            original = a.supervisor.launch
            ready, release = asyncio.Event(), asyncio.Event()

            async def delayed(*args):
                await original(*args)
                ready.set()
                await release.wait()

            a.supervisor.launch = delayed
            for run in ("stop", "emergency"):
                ready.clear()
                release.clear()
                starting = asyncio.create_task(g.start(run, "pkg.mock.patrol"))
                await asyncio.wait_for(ready.wait(), 3)
                child = a.supervisor.children[run]
                if run == "stop":
                    stopping = asyncio.create_task(g.call("run.stop", run))
                    await until(lambda: run in a.schedule.ended_runs)
                else:
                    assert (await g.emergency(1)).outcome == "ACCEPTED"
                release.set()
                assert (await starting)["error_code"] == 5002
                if run == "stop":
                    await stopping
                assert child.returncode is not None and a.active is None and a.epoch == 1

    asyncio.run(scenario())


def test_stop_latency_and_emergency_receipts():
    async def scenario():
        async with lab() as (g, a):
            await g.start("s", "pkg.mock.perception")
            await g.start("r")
            original = a.supervisor.stop
            entered = asyncio.Event()

            async def slow_stop(run):
                entered.set()
                await asyncio.sleep(0.8)
                await original(run)

            a.supervisor.stop = slow_stop
            stopping = asyncio.create_task(g.call("run.stop", "s"))
            await asyncio.wait_for(entered.wait(), 2)
            queued = asyncio.create_task(g.start("queued"))
            await until(lambda: "queued" in a.queued_starts)
            pongs = g.node.control.pongs
            start = monotonic()
            assert (await g.emergency(2)).outcome == "ACCEPTED"
            assert monotonic() - start < 0.05 and a.active is None and a.epoch == 3
            await until(lambda: g.node.control.pongs > pongs)
            assert not stopping.done()
            await stopping
            assert (await queued)["error_code"] == 5002 and a.active is None
            a.adapter.set_emergency_behavior("reject")
            reply = await g.emergency(3)
            assert reply.outcome == "REJECTED" and reply.error_code == 2003
            a.adapter.set_emergency_behavior("timeout")
            assert (await g.emergency(3)).outcome == "TIMEOUT_UNKNOWN"
            assert a.epoch == 3 and "EMERGENCY_TIMEOUT" in g.events

    asyncio.run(scenario())


def test_disconnect_and_takeover():
    async def scenario():
        async with lab() as (g, a):
            for run in ("device", "pilot"):
                epoch = (await g.start(run))["context_epoch"]
                g.release(run, epoch)
                assert (await g.command(run, epoch, "arm")).outcome == "ACCEPTED"
                assert (await g.command(run, epoch, "takeoff")).outcome == "ACCEPTED"
                if run == "device":
                    a.adapter.set_connected(False)
                    await until(lambda: not g.node.sync.device_connected)
                    assert g.node.online and not g.node.fresh and a.active == run
                    await until(lambda: a.motion.state == "DETACHED")
                    a.adapter.set_connected(True)
                else:
                    g.server.available = lambda node: False
                    await g.node.control.socket.close()
                    await until(lambda: a.motion.state == "HOLDING")
                    assert not g.node.online and a.adapter.flight_mode == "HOLD"
                    a.adapter.set_rc_override(True)
                    a.adapter.set_rc_override(False)
                    await until(lambda: a.motion.state == "DETACHED")
                    g.server.available = lambda node: True
                    await until(lambda: g.node.online and g.node.sync.control_state == "DETACHED")
                await until(lambda: a.motion.state == "DETACHED")
                assert (await g.command(run, epoch, "resume")).outcome == "REJECTED"
                assert a.active is None and a.epoch == epoch + 1
                await g.call("run.stop", run)

    asyncio.run(scenario())


def test_service_crash_and_explicit_resume():
    async def scenario():
        async with lab() as (g, a):
            toggle = dict(package_id="pkg.builtin.waypoint", capability="control.l2_waypoint", version="1.0.0")
            off = await g.call("primitive.activate", None, **toggle, enabled=False)
            assert "control.basic" in off["effective_capabilities"]
            assert "control.l2_waypoint" not in off["effective_capabilities"]
            on = await g.call("primitive.activate", None, **toggle, enabled=True)
            assert "control.l2_waypoint" in on["effective_capabilities"]
            await g.start("s", "pkg.mock.perception")
            await until(lambda: "vision.target" in a.local.latest)
            await g.start("r")
            g.release("r", 2)
            a.supervisor.children["s"].kill()
            await until(lambda: "CAPABILITY_LOST" in g.events and "s" not in a.schedule.configs)
            assert "vision.target" not in a.snapshot().effective_capabilities
            assert a.active == "r" and a.epoch == 2
            for action in ("arm", "takeoff"):
                assert (await g.command("r", 2, action)).outcome == "ACCEPTED"
            a.client.holding_epoch = 2
            await until(lambda: a.motion.state == "HOLDING")
            assert (await g.command("r", 2, "land")).error_code == 6003
            assert (await g.command("r", 2, "resume")).outcome == "ACCEPTED"
            assert a.client.holding_epoch is None and a.motion.state == "ACTIVE"
            assert (await g.emergency(2, "land")).outcome == "ACCEPTED"
            assert not a.adapter.in_air and a.epoch == 3

    asyncio.run(scenario())


def test_stopping_visible_until_process_exit():
    async def scenario():
        async with lab() as (g, a):
            await g.start("s", "pkg.mock.perception")
            await g.start("r", "pkg.mock.patrol")
            await g.call("run.activate", "r", context_epoch=2)
            g.release("r", 2)
            await until(lambda: "r" in g.results)
            original = a.supervisor.stop
            release = asyncio.Event()

            async def delayed(run):
                await release.wait()
                await original(run)

            def status(run):
                return next((i["status"] for i in g.node.sync.running_instances if i["run_id"] == run), None)

            a.supervisor.stop = delayed
            for run in ("s", "r"):
                release.clear()
                child = a.supervisor.children[run]
                stopping = asyncio.create_task(g.call("run.stop", run))
                try:
                    await until(lambda: status(run) == "STOPPING")
                    assert child.returncode is None
                    assert "vision.target" not in g.node.sync.effective_capabilities
                    context = g.node.sync.active_run_id, g.node.sync.context_epoch
                    assert context == (("r", 2) if run == "s" else (None, 3))
                finally:
                    release.set()
                assert (await stopping)["status"] == "STOPPED"
                assert child.returncode is not None
                await until(lambda: status(run) is None)

    asyncio.run(scenario())


def test_stale_stream_on_ground_clears_transport_hold():
    async def scenario():
        async with lab() as (g, a):
            await g.start("r")
            g.release("r", 2)
            await until(lambda: g.node.sync.active_run_id == "r" and a.schedule.running)
            # 缺少有效的心跳回显，通信层会先锁住当前 epoch。
            locked = asyncio.Event()
            a.client.trace = lambda event, *args: locked.set() if event == "hold" else None
            g.node.stream.send("control.stream", dict(run_id="r", context_epoch=2, seq=1,
                               mode="velocity", frame="ENU", payload={}, timestamp_ms=0), run_id="r")
            await asyncio.wait_for(locked.wait(), 2)
            await until(lambda: a.client.holding_epoch is None
                        and g.node.sync.control_state == "ACTIVE")
            assert a.motion.state == "ACTIVE" and a.adapter.flight_mode == "IDLE"

    asyncio.run(scenario())


def test_bad_frames_are_isolated(caplog):
    async def scenario():
        async with lab() as (g, agent):
            epoch = (await g.start("r"))["context_epoch"]
            g.release("r", epoch)
            ch, stream = g.node.control, g.node.stream
            before = ch.pongs, agent.client.control.pongs
            received = asyncio.Queue()
            ch.trace = lambda stage, msg: received.put_nowait(msg) if (
                stage == "receive" and msg.msg_type in ("control.ack", "control.emergency_ack")) else None
            cmd = dict(cmd_id=uid("cmd"), cmd_seq=1, context_epoch=epoch, run_id="r",
                       action="arm", capability="control.basic", timestamp_ms=0)
            for kind, payload in [
                ("control.discrete", dict(cmd, params=[])),
                ("control.discrete", dict(cmd, run_id="other")),
                ("control.emergency", dict(cmd_id=uid("cmd"), scope="TASK")),
            ]:
                msg = Envelope(sender="ground", target=g.node.name, msg_type=kind, run_id="r", payload=payload)
                # 直接注入线帧，绕过发送端一致性检查。
                await ch.socket.send_text(msg.model_dump_json())
                reply = await asyncio.wait_for(received.get(), 1)
                assert reply.reply_to == msg.msg_id and reply.payload["cmd_id"] == payload["cmd_id"]
                assert reply.msg_type == ("control.ack" if kind == "control.discrete" else "control.emergency_ack")
                assert reply.payload["status"] == "REJECTED" and reply.payload["error_code"] == 1001
                assert reply.payload["message"] == "INVALID_SCHEMA"
            stream.send("control.stream", dict(run_id="r", context_epoch=epoch, seq="bad"), run_id="r")
            await until(lambda: "INVALID_SCHEMA: control.stream" in caplog.text)
            await until(lambda: ch.pongs > before[0] and agent.client.control.pongs > before[1])
            assert not agent.adapter.armed and agent.client.holding_epoch is None
            assert (await g.command("r", epoch, "arm")).outcome == "ACCEPTED"
            assert g.node.control is ch and g.node.stream is stream
            assert g.node.connections == g.node.streams == 1
            await g.call("run.stop", "r")

    asyncio.run(scenario())


def test_airborne_process_crash_protects_before_detach():
    async def scenario():
        async with lab() as (g, a):
            await g.start("s", "pkg.mock.perception")
            await g.start("r", "pkg.mock.patrol")
            await g.call("run.activate", "r", context_epoch=2)
            g.release("r", 2)
            await until(lambda: "r" in g.results)
            assert (await g.command("r", 2, "takeoff")).outcome == "ACCEPTED"
            token = a.motion.motion_token
            observed = []
            hold = a.adapter.emergency_hold

            async def track_hold():
                observed.append((a.active, a.motion.motion_token, a.motion.state))
                return await hold()

            a.adapter.emergency_hold = track_hold
            a.supervisor.children["r"].kill()
            await until(lambda: "r" not in a.schedule.configs)
            assert len(observed) == 1 and observed[0][0] == "r" and observed[0][1] > token
            assert observed[0][2] == "HOLDING" and a.adapter.in_safe_hold
            assert not a.active and a.motion.state == "DETACHED" and a.epoch == 3
            a.client.holding_epoch = a.epoch
            a.sync()
            await until(lambda: g.node.sync.context_epoch == 3)
            assert g.node.sync.control_state == "DETACHED" and "s" in a.supervisor.children
            await g.call("run.stop", "s")

    asyncio.run(scenario())


def test_activation_ipc_close_does_not_disconnect_control():
    async def scenario():
        from websockets.exceptions import ConnectionClosed
        async with lab() as (g, a):
            await g.start("s", "pkg.mock.perception")
            await g.start("r", "pkg.mock.patrol")
            await g.call("run.activate", "r", context_epoch=2)
            ch = g.node.control
            original = a.local.send
            closed = asyncio.Event()

            async def fail(run, kind, data, **kwargs):
                if kind == "run.activated":
                    closed.set()
                    a.supervisor.children[run].kill()
                    raise ConnectionClosed(None, None)
                await original(run, kind, data, **kwargs)

            a.local.send = fail
            g.release("r", 2)
            await asyncio.wait_for(closed.wait(), 2)
            before = ch.pongs
            await until(lambda: not a.active and ch.pongs > before)
            assert g.node.control is ch and g.node.connections == 1
            assert (await g.call("run.stop", "s"))["status"] == "STOPPED"

    asyncio.run(scenario())
