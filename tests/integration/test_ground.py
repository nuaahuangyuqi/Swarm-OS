"""M1 + 多个 M2，使用真实双通道、IPC 和算法子进程。"""
import asyncio
import json
import socket
import shutil
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest
import uvicorn
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed, InvalidStatus

from swarm_agent.config import load_config as agent_config
from swarm_agent.daemon import AgentDaemon
from swarm_common import Envelope
from swarm_common.models import InstalledPackageSummary, SystemEvent
from swarm_ground.config import load_config
from swarm_ground.daemon import GroundDaemon
from swarm_ground.preflight import GroundError

ROOT = Path(__file__).resolve().parents[2]
A, B, C = ("agt-sim01", "agt-sim02", "agt-sim03")
CENTRAL, HYBRID, PATROL, SERVICE = ("pkg.mock.central", "pkg.mock.hybrid", "pkg.mock.patrol", "pkg.mock.perception")


async def until(check, timeout=6):
    async with asyncio.timeout(timeout):
        while not check():
            await asyncio.sleep(0.01)


class Lab:
    def __init__(self, names):
        self.config = load_config(ROOT / "configs/ground.example.yaml")
        self.config.devices = {n: "device-" + n for n in names}
        self.agents = {}
        self.tasks = []
        self.port = 0

    async def boot(self):
        self.g = GroundDaemon(self.config)
        self.s = self.g.scheduler
        self.sock = socket.socket()
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", self.port))
        self.port = self.sock.getsockname()[1]
        self.url = f"127.0.0.1:{self.port}"
        self.uv = uvicorn.Server(uvicorn.Config(self.g.app, log_level="error", ws="websockets-sansio"))
        self.serving = asyncio.create_task(self.uv.serve(sockets=[self.sock]))
        await until(lambda: self.uv.started)

    async def shutdown(self):
        self.uv.should_exit = True
        await self.serving
        self.sock.close()

    async def ready(self):
        await until(lambda: all(n.fresh and n.stream for n in self.g.server.nodes.values()))

    async def clean(self):
        await until(lambda: not self.g.link.state.cleaning)

    async def api(self, path, data=None, *, auth=True, method=None):
        def request():
            req = Request("http://" + self.url + "/api/" + path, method=method,
                          data=json.dumps(data).encode() if data is not None else None,
                          headers={"Content-Type": "application/json"})
            if auth:
                req.add_header("Authorization", "Bearer " + self.config.operator_token)
            with urlopen(req, timeout=8) as response:
                assert response.status == (201 if path in ("runs", "devices") and data is not None else 200)
                return json.load(response)
        return await asyncio.to_thread(request)


@asynccontextmanager
async def lab(names=(A, B), packages=None):
    env = Lab(names)
    if packages:
        env.config.ground_packages_dir = packages
    await env.boot()
    try:
        for name in names:
            cfg = agent_config(ROOT / "configs/agent.example.yaml")
            cfg.agent_id, cfg.device_id = name, "dev-" + name
            cfg.device_token = env.config.devices[name]
            cfg.ground_url = "ws://" + env.url
            agent = env.agents[name] = AgentDaemon(cfg)
            env.tasks.append(asyncio.create_task(agent.run()))
        await env.ready()
        yield env
    finally:
        for t in env.tasks:
            t.cancel()
        results = await asyncio.gather(*env.tasks, return_exceptions=True)
        await env.shutdown()
        assert all(isinstance(r, asyncio.CancelledError) for r in results), results
        assert not any(a.supervisor.children for a in env.agents.values())


def test_three_modes_and_c2():
    async def scenario():
        async with lab() as e:
            for package in (CENTRAL, HYBRID):
                run = await e.s.start(package, [A, B])
                assert run.status == "RUNNING"
                assert len(run.instances) == (1 if package == CENTRAL else 3)
                await until(lambda: run.status != "RUNNING")
                assert run.status == "SUCCEEDED" and run.result.business_success
                assert set(run.result.metrics) == {A, B}
                assert set(run.node_results) == set(run.instances)
                assert e.g.server.router.closed
                await e.clean()
            body = dict(package_id=PATROL, version="1.0.0", participants=[A, B])
            check = await e.api("runs/preflight", body)
            assert check["error_code"] == 3002
            assert {s["package_id"] for s in check["suggested_actions"]} == {SERVICE}
            assert not e.s.active_services
            service = await e.api("runs", dict(package_id=SERVICE, version="1.0.0", participants=[A, B]))
            assert service["status"] == "STARTING"
            await until(lambda: len(e.g.link.state.service_instances) == 2)
            assert (await e.api("runs/preflight", body))["ok"]
            result = await e.api("runs", body)
            assert result["status"] == "STARTING"
            await until(lambda: len(e.s.current_main_run.node_results) == 2)
            assert (await e.api("state"))["current_main_run"]["status"] == "RUNNING"
            stop = "runs/" + result["run_id"] + "/stop"
            assert (await e.api(stop, {"reason": "test"}))["status"] == "STOPPING"
            await until(lambda: e.s.current_main_run.status == "STOPPED")
            assert (await e.api(stop, method="POST"))["status"] == "STOPPED"
            await e.clean()
            assert service["run_id"] in e.s.active_services
            await e.s.stop(service["run_id"])

    asyncio.run(scenario())


def test_rest_and_ws():
    async def scenario():
        async with lab() as e:
            with pytest.raises(HTTPError) as error:
                await e.api("state", auth=False)
            assert error.value.code == 401
            packages = await e.api("packages")
            assert len(packages["ground_packages"]) >= 5
            patrol = next(p for p in packages["package_catalog"] if p["package_id"] == "pkg.patrol.dual_area")
            summary = next(p for p in packages["ground_packages"] if p["package_id"] == "pkg.patrol.dual_area")
            for key in ("version", "kind", "manifest_hash", "component_hashes", "components", "provided_capabilities"):
                assert patrol[key] == summary[key]
            assert patrol["name"] == "patrol_dual_area"
            assert patrol["decision_mode"] == "hybrid" and patrol["spatial_type"] == "polygon"
            assert patrol["default_params"] == {"lane_spacing_m": 5.0, "alt_rel_m": 3.0}
            assert "vision.target_detect" in patrol["required_capabilities"]
            for group in [packages["ground_packages"], *packages["agent_packages"].values()]:
                for item in group:
                    InstalledPackageSummary.model_validate(item)
            primitive = dict(package_id="pkg.builtin.waypoint", capability="control.l2_waypoint", version="1.0.0")
            for enabled in (False, True):
                reply = await e.api(f"agents/{A}/primitives", dict(primitive, enabled=enabled))
                assert reply["status"] == "ACCEPTED"
                assert "control.basic" in reply["effective_capabilities"]
                assert ("control.l2_waypoint" in reply["effective_capabilities"]) == enabled
                state_packages = (await e.api("state"))["agents"][A]["installed_packages"]
                listed_packages = (await e.api("packages"))["agent_packages"][A]
                for packages in (state_packages, listed_packages):
                    item = next(p for p in packages if p["package_id"] == primitive["package_id"])
                    assert item["active_as_primitive"] is enabled
            assert (await e.api(f"agents/{A}/clear-conflict", {}))["conflict_cleared"]
            state = await e.api("state")
            assert state["agents"][A]["telemetry_freshness"] == "FRESH"
            assert e.config.devices[A] not in json.dumps(state)
            with pytest.raises(InvalidStatus) as denied:
                await connect("ws://" + e.url + "/ws/ui", origin="http://untrusted", proxy=None)
            assert denied.value.response.status_code == 403
            for origin in e.config.allowed_origins:
                async with connect("ws://" + e.url + "/ws/ui", origin=origin, proxy=None) as ws:
                    await ws.send(e.config.operator_token)
                    snapshot = json.loads(await ws.recv())
                    assert snapshot["type"] == "ui.snapshot"
                    assert set(snapshot["data"]["agents"]) == {A, B}
                    assert set(snapshot) == {"type", "ts_ms", "data"}
                    batch = json.loads(await ws.recv())
                    assert batch["type"] == "ui.telemetry_batch"
                    assert batch["data"][A]["flight_health"] == state["agents"][A]["telemetry"]["flight_health"]
                    sample = state["agents"][A]["telemetry"]
                    for key in ("enu_pose", "battery_percent", "armed", "in_air", "rc_override", "session_id"):
                        assert batch["data"][A][key] == sample[key]
                    assert batch["data"][A]["sample_seq"] >= sample["sample_seq"]
                    start = time.monotonic()
                    for _ in range(4):
                        assert json.loads(await ws.recv())["type"] == "ui.telemetry_batch"
                    assert 5 <= 4 / (time.monotonic() - start) <= 10
                    e.g.store.event(dict(code="CHECK"))
                    event = json.loads(await asyncio.wait_for(ws.recv(), 0.1))
                    assert event["type"] == "ui.event"
                    assert SystemEvent.model_validate(event["data"]).code == "CHECK"
    asyncio.run(scenario())


def test_e23_activation_timeout():
    async def scenario():
        async with lab((A, B, C)) as e:
            blocked = e.agents[C].client
            original = blocked.handle_other
            times = {}
            revoked, reaped = {}, {}
            from unittest.mock import AsyncMock, Mock
            for agent in e.agents.values():
                agent.adapter.execute = AsyncMock(wraps=agent.adapter.execute)
                agent.adapter.send_stream = Mock(wraps=agent.adapter.send_stream)

            async def omit_activation(ch, msg):
                if msg.msg_type == "run.activate":
                    times["activation"] = time.monotonic()
                    return
                await original(ch, msg)

            blocked.handle_other = omit_activation
            for name, agent in e.agents.items():
                def revoke(key, host=name, callback=agent.schedule.on_revoke):
                    callback(key)
                    revoked[host] = time.monotonic()

                async def stop(key, host=name, callback=agent.supervisor.stop):
                    await callback(key)
                    reaped[host] = time.monotonic()

                agent.schedule.on_revoke = revoke
                agent.supervisor.stop = stop
            ground_stop = e.s.supervisor.stop

            async def timed_ground_stop(key):
                await ground_stop(key)
                times["ground"] = time.monotonic()

            e.s.supervisor.stop = timed_ground_stop
            finish = e.s.finish

            def record(run, status):
                times["failed"] = time.monotonic()
                return finish(run, status)

            e.s.finish = record
            run = await e.s.start(HYBRID, [A, B, C])
            assert run.status == "FAILED"
            await until(lambda: len(reaped) == 3 and "ground" in times and not e.s.supervisor.children)
            await e.clean()
            failure = times["failed"]
            decision = failure - times["activation"]
            assert 2.9 < decision < 3.5
            for name, agent in e.agents.items():
                agent.adapter.execute.assert_not_called()
                agent.adapter.send_stream.assert_not_called()
                assert failure <= revoked[name] <= reaped[name] < failure + 3.5
                assert agent.active is None and not agent.supervisor.children
            assert 0 <= times["ground"] - failure < 3.5
            print("E23 ms", round(decision * 1000, 2), "ground", round((times["ground"]-failure)*1000, 2),
                  {k: (round((revoked[k]-failure)*1000, 2), round((reaped[k]-failure)*1000, 2))
                   for k in revoked})

    asyncio.run(scenario())


def test_e24_to_e26_cancel_reconcile_replay():
    async def scenario():
        async with lab() as e:
            agent = e.agents[A]
            original = agent.client.handle_other
            waiting, release = asyncio.Event(), asyncio.Event()

            async def late(ch, msg):
                if msg.msg_type == "run.activate":
                    waiting.set()
                    await release.wait()
                await original(ch, msg)

            agent.client.handle_other = late
            task = asyncio.create_task(e.s.start(HYBRID, [A, B]))
            await asyncio.wait_for(waiting.wait(), 3)
            run = e.s.current_main_run
            assert run.status == "STARTING"
            with pytest.raises(GroundError) as conflict:
                await e.s.start(CENTRAL, [B])
            assert conflict.value.body["error_code"] == 5001
            await e.s.stop(run.run_id)
            await task
            await until(lambda: B not in e.g.link.state.cleaning and not agent.active)
            assert A in e.g.link.state.cleaning
            with pytest.raises(GroundError) as busy:
                await e.s.start(CENTRAL, [A])
            assert busy.value.body["error_code"] == 2003
            other = await e.s.start(CENTRAL, [B])
            assert other.status == "RUNNING" and agent.supervisor.children
            release.set()
            await e.clean()
            assert run.status == "STOPPED"
            await until(lambda: other.status == "SUCCEEDED")
            replay = await e.g.link.rpc(A, "run.start", run.run_id, **e.g.registry.packages[HYBRID].identity(),
                                       component_role="agent", grant_control=True)
            assert replay["error_code"] == 5002 and agent.active is None

    asyncio.run(scenario())


def test_e27_e28_emergency_during_stop():
    async def scenario():
        async with lab() as e:
            agent = e.agents[A]
            service = await e.s.start(SERVICE, [A])
            run = await e.s.start(PATROL, [A])
            await until(lambda: run.result is not None)
            original = agent.supervisor.stop
            entered, release = asyncio.Event(), asyncio.Event()

            async def slow(key):
                if key == service.run_id:
                    entered.set()
                    await release.wait()
                await original(key)

            agent.supervisor.stop = slow
            stop = asyncio.create_task(e.s.stop(service.run_id))
            await asyncio.wait_for(entered.wait(), 2)
            try:
                start = time.monotonic()
                reply = await e.g.link.emergency(A, "TASK", "hold", run.run_id)
                assert reply["outcome"] == "ACCEPTED" and time.monotonic() - start < 0.05
                assert not stop.done() and agent.active is None
            finally:
                release.set()
            await stop
            await e.clean()
            agent.adapter.set_emergency_behavior("reject")
            body = dict(scope="DEVICE", action="hold")
            assert (await e.api(f"agents/{A}/emergency", body))["error_code"] == 2003
            agent.adapter.set_emergency_behavior("timeout")
            assert (await e.g.link.emergency(A, "DEVICE", "hold"))["outcome"] == "TIMEOUT_UNKNOWN"

    asyncio.run(scenario())


def test_e31_restart_service_recovery():
    async def scenario():
        async with lab() as e:
            agent = e.agents[A]
            services = [await e.s.start(SERVICE, [A]) for _ in range(2)]
            run = await e.s.start(PATROL, [A])
            await until(lambda: run.result is not None)
            await e.shutdown()
            original = agent.supervisor.stop
            waiting, release = asyncio.Event(), asyncio.Event()

            async def slow(key):
                if key == run.run_id:
                    waiting.set()
                    await release.wait()
                await original(key)

            agent.supervisor.stop = slow
            await e.boot()
            await asyncio.wait_for(waiting.wait(), 5)
            try:
                await e.ready()
                assert set(e.s.active_services) == {s.run_id for s in services}
                assert len(e.g.link.state.service_instances) == 2
                assert A in e.g.link.state.cleaning and agent.active is None
                assert run.run_id in agent.supervisor.children
            finally:
                release.set()
            await e.clean()
            assert run.run_id not in agent.supervisor.children
            assert len(agent.supervisor.children) == 2 and e.s.current_main_run is None

    asyncio.run(scenario())


def test_e29_e30_detached_and_e32_plugin_event():
    async def scenario():
        async with lab() as e:
            await e.s.start(SERVICE, [A, B])
            agent = e.agents[A]
            await e.g.link.rpc(A, "primitive.activate", package_id="pkg.builtin.waypoint",
                               capability="control.l2_waypoint", version="1.0.0", enabled=True)
            run = await e.s.start(PATROL, [A, B])
            await until(lambda: len(run.node_results) == 2)
            for name in (A, B):
                assert (await e.g.link.command(name, run, "control.basic", "takeoff", {})).outcome == "ACCEPTED"
            plugin = agent.store.plugins["pkg.builtin.waypoint"]
            original = plugin.start

            def slow(*args):
                time.sleep(0.45)

            plugin.start = slow
            reply = await e.g.link.command(A, run, "control.l2_waypoint", "goto", {})
            assert reply.error_code == 5003
            await until(lambda: any(i["code"] == "PRIMITIVE_FAILED" for i in e.g.store.recent_events))
            plugin.start = original
            assert (await e.api(f"agents/{A}/resume", {"run_id": run.run_id}))["outcome"] == "ACCEPTED"
            disconnected = time.monotonic()
            agent.adapter.set_connected(False)
            await until(lambda: run.participants[A].status == "DETACHED")
            assert time.monotonic() - disconnected >= 1.5
            await until(lambda: any(event["code"] == "DEVICE_DISCONNECTED" and event["severity"] == "CRITICAL"
                                    for event in e.g.store.recent_events))
            assert e.g.server.nodes[A].online and not e.g.server.nodes[A].fresh
            agent.adapter.set_connected(True)
            await until(lambda: e.g.server.nodes[A].fresh)
            with pytest.raises(HTTPError) as denied:
                await e.api(f"agents/{A}/resume", {})
            assert denied.value.code == 409 and json.load(denied.value)["error_code"] == 2004

            node = e.g.server.nodes[B]
            peer = e.agents[B]
            e.g.server.available = lambda n: n.name != B
            await node.control.socket.close()
            await until(lambda: peer.motion.state == "HOLDING")
            peer.adapter.set_rc_override(True)
            peer.adapter.set_rc_override(False)
            await until(lambda: peer.motion.state == "DETACHED")
            e.g.server.available = lambda n: True
            await until(lambda: node.online and node.fresh and node.sync.control_state == "DETACHED")
            with pytest.raises(HTTPError) as denied:
                await e.api(f"agents/{B}/resume", {})
            assert denied.value.code == 409 and json.load(denied.value)["error_code"] == 2004
            await until(lambda: run.status == "FAILED")
            assert not run.has_data_gap

    asyncio.run(scenario())


@pytest.mark.parametrize("delayed", ["run.start_ack", "run.activate_ack"])
def test_e24_late_success_and_e25_slow_process(delayed):
    async def scenario():
        async with lab() as e:
            agent = e.agents[A]
            ch = agent.client.control
            put = ch.put
            held = []
            original_stop = agent.supervisor.stop
            release = asyncio.Event()

            def intercept(msg):
                if msg.msg_type == delayed:
                    held.append(msg)
                    return True
                return put(msg)

            async def slow(run):
                await release.wait()
                await original_stop(run)

            ch.put = intercept
            agent.supervisor.stop = slow
            launching = asyncio.create_task(e.s.start(HYBRID, [A, B]))
            await until(lambda: held)
            old = e.s.current_main_run
            assert held[0].payload["status"] in ("READY", "ACTIVATED")
            await e.s.stop(old.run_id)
            await launching
            try:
                await until(lambda: B not in e.g.link.state.cleaning and old.run_id in agent.supervisor.children
                            and any(i["status"] == "STOPPING" for i in e.g.server.nodes[A].sync.running_instances))
                assert A in e.g.link.state.cleaning
                with pytest.raises(GroundError) as denied:
                    await e.s.start(CENTRAL, [A])
                assert denied.value.body["error_code"] == 2003
                new = await e.s.start(CENTRAL, [B])
                put(held[0])
                await until(lambda: new.status == "SUCCEEDED")
                assert old.status == "STOPPED" and not agent.active
                assert e.s.current_main_run is new and A in e.g.link.state.cleaning
            finally:
                release.set()
            await e.clean()
            assert old.run_id not in agent.supervisor.children

    asyncio.run(scenario())


def test_separate_cli_processes(tmp_path, monkeypatch):
    """独立安装、分节点预部署、冷启动对账与同版本源码漂移。"""
    import os
    import signal
    import sys
    from urllib.error import URLError

    import yaml

    monkeypatch.delenv("PYTHONPATH", raising=False)
    package = "pkg.external.survey"
    body = dict(package_id=package, version="0.1.0", participants=[A, B])
    service = dict(body, package_id="pkg.template.minimal_service")
    env = Lab((A, B))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env.url = f"127.0.0.1:{port}"
    processes = []

    async def launch(name):
        module = "swarm_ground" if name == "ground" else "swarm_agent"
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", module, "--config", str(tmp_path / name / "configs/node.yaml"),
            cwd=tmp_path, start_new_session=True)
        processes.append(proc)
        return proc

    async def shutdown(proc):
        proc.send_signal(signal.SIGINT)
        try:
            await asyncio.wait_for(proc.wait(), 6)
        except TimeoutError:
            os.killpg(proc.pid, signal.SIGKILL)
            await proc.wait()
            raise
        # 算法子进程继承宿主进程组，宿主退出后该组应消失。
        with pytest.raises(ProcessLookupError):
            os.killpg(proc.pid, 0)

    async def wait_state(check):
        async with asyncio.timeout(15):
            while True:
                try:
                    state = await env.api("state")
                except URLError as exc:
                    if not isinstance(exc.reason, ConnectionRefusedError):
                        raise
                else:
                    if check(state):
                        return state
                await asyncio.sleep(0.05)

    def ready(state):
        return set(state["agents"]) == {A, B} and all(
            a["telemetry_freshness"] == "FRESH" and not a["reconciling"] for a in state["agents"].values())

    async def scenario():
        for name, template in [("ground", "ground"), (A, "agent"), (B, "agent02")]:
            root = tmp_path / name
            (root / "configs").mkdir(parents=True)
            cfg = yaml.safe_load((ROOT / f"configs/{template}.example.yaml").read_text())
            if name == "ground":
                cfg["listen_port"] = port
            else:
                cfg["ground_url"] = "ws://" + env.url
                (root / "algo_packages/builtin_primitives").mkdir(parents=True)
            (root / "configs/node.yaml").write_text(yaml.safe_dump(cfg))
            for src in ("main_tasks/minimal_hybrid", "services/minimal_service"):
                dst = root / "algo_packages" / Path(src).name
                shutil.copytree(ROOT / "algo_packages" / src, dst,
                                ignore=shutil.ignore_patterns("agent" if name == "ground" else "ground", "__pycache__"))
            manifest = root / "algo_packages/minimal_hybrid/manifest.yaml"
            manifest.write_text(manifest.read_text().replace("pkg.template.minimal_hybrid", package))
            if name != "ground":
                entry = manifest.parent / "agent/main.py"
                entry.write_text(entry.read_text().replace("采样回传", "外部采样"))
        try:
            ground = await launch("ground")
            await launch(A)
            second = await launch(B)
            await wait_state(ready)
            key = (await env.api("runs", service))["run_id"]
            await wait_state(lambda s: s["active_services"].get(key, {}).get("status") == "RUNNING")
            await shutdown(ground)
            await launch("ground")
            await wait_state(lambda s: ready(s) and key in s["active_services"] and all(
                "vision.target_detect" in a["effective_capabilities"] for a in s["agents"].values()))
            assert (await env.api("runs/preflight", body))["ok"]
            run_id = (await env.api("runs", body))["run_id"]
            state = await wait_state(lambda s: ready(s) and s["current_main_run"]["status"] == "SUCCEEDED")
            run = state["current_main_run"]
            assert run["run_id"] == run_id and run["result"]["business_success"]
            assert set(run["node_results"]) == {"ground", A, B}
            assert all(run["node_results"][n]["summary"] == "外部采样" for n in (A, B))
            await env.api(f"runs/{key}/stop", {})
            await wait_state(lambda s: key not in s["active_services"] and ready(s))
            await shutdown(second)
            await wait_state(lambda s: not s["agents"][B]["agent_online"])
            source = tmp_path / B / "algo_packages/minimal_hybrid/agent/main.py"
            source.write_text(source.read_text() + "\n# 同版本变更\n")
            await launch(B)
            await wait_state(ready)
            with pytest.raises(HTTPError) as error:
                await env.api("runs/preflight", body)
            assert json.load(error.value)["error_code"] == 4003
        finally:
            async with asyncio.TaskGroup() as cleanup:
                for proc in reversed(processes):
                    if proc.returncode is None:
                        cleanup.create_task(shutdown(proc))

    asyncio.run(scenario())


def test_dynamic_device_lifecycle():
    async def scenario():
        async with lab(()) as e:
            path = "devices/" + C
            secret, rotated = "dynamic-secret-1", "dynamic-secret-2"
            body = dict(agent_id=C, device_token=secret, device_id="planned", source_type="real",
                        device_type="uav")

            async def denied(status, url, data=None, **kwargs):
                with pytest.raises(HTTPError) as error:
                    await e.api(url, data, **kwargs)
                assert error.value.code == status
                detail = error.value.read().decode()
                assert secret not in detail and rotated not in detail and "device_token" not in detail
                error_body = json.loads(detail)
                if status == 409:
                    assert error_body["error_code"] is None and error_body["reason"] == "DEVICE_EXISTS"
                if status == 401:
                    assert error_body["reason"] == "UNAUTHORIZED"

            await denied(401, "devices", body, auth=False)
            await denied(422, "devices", dict(body, agent_id="bad"))
            await denied(422, "devices", dict(body, device_token=" "))
            assert await e.api("devices", body) == dict(agent_id=C, device_id="planned", source_type="real",
                                                        device_type="uav", registered=True)
            await denied(422, path, {}, method="PUT")
            await denied(409, "devices", body)
            assert await e.api(path, {"device_type": "lab-2"}, method="PUT") == dict(
                agent_id=C, updated=True, token_rotated=False)
            view = (await e.api("state"))["agents"][C]
            assert not view["agent_online"] and view["device_id"] == "planned"
            assert view["device_type"] == "lab-2" and view["source_type"] == "real"

            cfg = agent_config(ROOT / "configs/agent.example.yaml")
            cfg.agent_id, cfg.device_token, cfg.ground_url = C, secret, "ws://" + e.url
            agent = e.agents[C] = AgentDaemon(cfg)
            e.tasks.append(asyncio.create_task(agent.run()))
            await e.ready()
            node = e.g.server.nodes[C]
            assert e.g.link.views()[C]["device_id"] == cfg.device_id

            async def check_public():
                state = await e.api("state")
                async with connect("ws://" + e.url + "/ws/ui", origin=e.config.allowed_origins[0], proxy=None) as ws:
                    await ws.send(e.config.operator_token)
                    snapshot = json.loads(await ws.recv())
                    assert snapshot["type"] == "ui.snapshot" and C in snapshot["data"]["agents"]
                    for payload in (state, snapshot):
                        for value in ("device_token", secret, rotated):
                            assert value not in json.dumps(payload)

            await check_public()
            control, stream = node.control, node.stream
            await e.api(path, {"device_type": "lab-3"}, method="PUT")
            assert node.control is control and node.stream is stream
            await e.api(path + "/disconnect", {})
            assert control.closed and stream.closed
            await e.ready()
            assert node.control is not control and node.stream is not stream
            assert e.g.link.metadata[C]["device_type"] == "lab-3"

            control, stream = node.control, node.stream
            assert await e.api(path, {"device_token": rotated}, method="PUT") == dict(
                agent_id=C, updated=True, token_rotated=True)
            assert control.closed and stream.closed and not node.online
            async with connect("ws://" + e.url + "/ws/control", proxy=None) as ws:
                hello = Envelope(sender=C, target="ground", msg_type="agent.hello", payload=agent.client.hello.model_dump())
                await ws.send(hello.model_dump_json())
                reply = Envelope.model_validate_json(await ws.recv())
                assert reply.msg_type == "ground.hello_ack" and reply.reply_to == hello.msg_id
                assert reply.payload["accepted"] is False and reply.payload["reason"] == "AUTH_FAILED"
                with pytest.raises(ConnectionClosed):
                    await ws.recv()
                assert ws.close_code == 1008
            agent.client.hello.device_token = rotated
            await e.ready()
            await check_public()
            control, stream = node.control, node.stream
            assert await e.api(path, method="DELETE") == dict(agent_id=C, deleted=True)
            assert control.closed and stream.closed and C not in (await e.api("state"))["agents"]
            await denied(404, path, {"device_token": secret}, method="PUT")
            await denied(404, path + "/disconnect", {})
            await denied(404, path, method="DELETE")

    asyncio.run(scenario())


def test_delete_busy_device():
    async def scenario():
        async with lab((A,)) as e:
            async def blocked():
                with pytest.raises(HTTPError) as error:
                    await e.api("devices/" + A, method="DELETE")
                body = json.load(error.value)
                assert error.value.code == 409 and body["error_code"] == 5001 and body["reason"] == "DEVICE_BUSY"
                assert e.g.server.nodes[A].online

            service = await e.s.start(SERVICE, [A])
            await blocked()
            await until(lambda: "vision.target" in e.g.link.views()[A]["effective_capabilities"])
            run = await e.s.start(PATROL, [A])
            await e.s.stop(service.run_id)
            assert run.status == "RUNNING" and not e.s.active_services
            await blocked()
            await e.s.stop(run.run_id)
            await e.clean()
            # 断开后模拟清理，避免周期 state_sync 在断言前解除清理状态。
            await e.api("devices/" + A + "/disconnect", {})
            e.g.link.state.cleaning[A] = dict(run=run.run_id, request=None, ack=False)
            with pytest.raises(HTTPError) as error:
                await e.api("devices/" + A, method="DELETE")
            assert error.value.code == 409 and json.load(error.value)["error_code"] == 5001

    asyncio.run(scenario())


def test_manifest_only_ground(tmp_path):
    source = ROOT / "algo_packages"
    for path in source.rglob("manifest.yaml"):
        dest = tmp_path / path.relative_to(source)
        dest.parent.mkdir(parents=True)
        shutil.copyfile(path, dest)

    async def scenario():
        async with lab(packages=tmp_path) as e:
            assert e.g.registry.packages[PATROL].component_hashes == {}
            body = dict(package_id=PATROL, version="1.0.0", participants=[A, B])
            check = await e.api("runs/preflight", body)
            assert check["error_code"] == 3002 and check["locked_enu_origin"] is None
            assert check["missing_capabilities"] == [dict(agent_id=n, capability="vision.target") for n in (A, B)]
            assert check["suggested_actions"] == [dict(agent_id=n, package_id=SERVICE, version="1.0.0",
                                                       action_type="start_service") for n in (A, B)]
            assert not e.s.active_services and e.s.current_main_run is None
            packages = e.g.link.installed[A]
            e.g.link.installed[A] = [p for p in packages if p["package_id"] != SERVICE]
            assert (await denied_api(e, 409, "runs/preflight", body))["error_code"] == 3001
            e.g.link.installed[A] = packages
            with pytest.raises(GroundError) as error:
                e.s.check(PATROL, [A, B])
            assert error.value.body["error_code"] == 3002
            assert {s["package_id"] for s in error.value.body["detail"]["suggested_actions"]} == {SERVICE}
            installed = next(p for p in e.g.link.installed[B] if p["package_id"] == SERVICE)
            hashes = installed["component_hashes"]
            original = hashes["agent"]
            hashes["agent"] = "sha256:0000000000000000"
            with pytest.raises(GroundError) as mismatch:
                await e.s.start(SERVICE, [A, B])
            assert mismatch.value.body["error_code"] == 4003 and not e.s.active_services
            hashes["agent"] = original
            service = await e.s.start(SERVICE, [A, B])
            assert service.status == "RUNNING" and service.component_hashes == hashes
            await until(lambda: len(e.g.link.state.service_instances) == 2)
            assert all(a.schedule.configs[service.run_id]["component_hashes"] == hashes
                       for a in e.agents.values())
            e.s.check(PATROL, [A, B])
            await e.s.stop(service.run_id)

    asyncio.run(scenario())


def test_conflict_ack_before_close():
    async def scenario():
        async with lab((A,)) as e:
            node = e.g.server.nodes[A]
            node.conflict = True
            hello = Envelope(sender=A, target="ground", msg_type="agent.hello",
                             payload=e.agents[A].client.hello.model_dump())
            async with connect("ws://" + e.url + "/ws/control", proxy=None) as ws:
                await ws.send(hello.model_dump_json())
                reply = Envelope.model_validate_json(await ws.recv())
                assert reply.msg_type == "ground.hello_ack" and reply.reply_to == hello.msg_id
                assert reply.payload["accepted"] is False
                assert reply.payload["reason"] == "DUPLICATE_AGENT_CONFLICT"
                event = SystemEvent.model_validate(e.g.store.recent_events[-1])
                assert event.code == "DUPLICATE_AGENT_CONFLICT" and event.severity == "CRITICAL" and event.source == A
                with pytest.raises(ConnectionClosed):
                    await ws.recv()
                assert ws.close_code == 1008

    asyncio.run(scenario())


@pytest.mark.parametrize("package", [CENTRAL, HYBRID, PATROL])
def test_startup_gate_and_context(package):
    from swarm_common import Command, Stream, uid

    async def scenario():
        async with lab() as e:
            if package == PATROL:
                service = await e.s.start(SERVICE, [A, B])
                await until(lambda: all("vision.target" in v["effective_capabilities"]
                                        for v in e.g.link.views().values()))
            a, b = e.agents[A], e.agents[B]
            blocked, proceed = asyncio.Event(), asyncio.Event()
            notices = []
            for local in [e.g.local, a.local, b.local]:
                async def capture(key, kind, body, *, reply_to=None, send=local.send, host=local.name):
                    if kind == "run.activated":
                        notices.append((host, body))
                    await send(key, kind, body, reply_to=reply_to)

                local.send = capture

            if package == CENTRAL:
                original = e.g.local.wait_ready

                async def delay(*args):
                    blocked.set()
                    await proceed.wait()
                    await original(*args)

                e.g.local.wait_ready = delay
            else:
                original = b.client.handle_other

                async def delay(ch, msg):
                    if msg.msg_type == "run.activate":
                        blocked.set()
                        await proceed.wait()
                    await original(ch, msg)

                b.client.handle_other = delay

            task = asyncio.create_task(e.s.start(package, [A, B], inputs=dict(params={"height": 7})))
            try:
                await asyncio.wait_for(blocked.wait(), 3)
                await until(lambda: a.schedule.activated)
                run = e.s.current_main_run
                key = run.run_id
                assert run.status == "STARTING" and not notices
                for name, agent in e.agents.items():
                    cfg = agent.schedule.configs[key]
                    assert cfg["participants"] == [A, B]
                    assert cfg["peers"] == [h for h in run.instances if h != name]
                    assert cfg["inputs"]["params"]["height"] == 7
                    assert all("control.basic" in cfg["capabilities"][n] for n in [A, B])
                    assert all(cfg["device_profiles"][n]["agent_id"] == n for n in [A, B])
                    assert not agent.schedule.running and not agent.client.can_control(key)
                    cmd = Command(context_epoch=agent.epoch, cmd_id=uid("cmd"), cmd_seq=1, run_id=key,
                                  capability="control.basic", action="arm", timestamp_ms=0)
                    assert (await agent.motion.discrete(cmd)).error_code == 5002
                    assert (await e.g.server.nodes[name].request(cmd)).error_code == 5002
                    frame = Stream(context_epoch=agent.epoch, run_id=key, seq=1, mode="velocity",
                                   frame="ENU", payload=dict(vx_e_mps=1, vy_n_mps=0, vz_u_mps=0), timestamp_ms=0)
                    assert not agent.motion.stream(frame) and not agent.adapter.armed
                assert not notices
            finally:
                proceed.set()
            assert (await task).status == "RUNNING"
            await until(lambda: len(notices) == len(run.instances))
            assert {host for host, _ in notices} == set(run.instances)
            assert len({data["started_at_ms"] for _, data in notices}) == 1
            for host, data in notices:
                assert data["run_id"] == key
                assert data.get("context_epoch") == (None if host == "ground" else e.s.epochs[host])
            await e.s.stop(key)
            if package == PATROL:
                await e.s.stop(service.run_id)

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["disconnect", "emergency", "cancel"])
def test_interrupted_start_never_releases(failure):
    async def scenario():
        async with lab() as e:
            agent = e.agents[B]
            blocked, proceed = asyncio.Event(), asyncio.Event()
            original = agent.client.handle_other
            releases = []

            async def delay(ch, msg):
                if msg.msg_type == "run.activate":
                    blocked.set()
                    await proceed.wait()
                await original(ch, msg)

            agent.client.handle_other = delay
            for node in e.g.server.nodes.values():
                def trace(stage, msg):
                    if stage == "enqueue" and msg.msg_type == "run.running":
                        releases.append(msg)
                node.control.trace = trace

            task = asyncio.create_task(e.s.start(HYBRID, [A, B]))
            try:
                await asyncio.wait_for(blocked.wait(), 3)
                await until(lambda: e.agents[A].schedule.activated)
                if failure == "disconnect":
                    await e.g.server.nodes[A].control.socket.close()
                    await until(lambda: not e.agents[A].active)
                elif failure == "emergency":
                    assert (await e.g.link.emergency(A, "DEVICE", "hold"))["outcome"] == "ACCEPTED"
                else:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
            finally:
                proceed.set()
            if not task.cancelled():
                assert (await task).status in ("STOPPED", "FAILED")
            await until(lambda: not e.s.supervisor.children and all(
                not a.active and not a.supervisor.children for a in e.agents.values()))
            assert not releases and all(not a.schedule.running for a in e.agents.values())

    asyncio.run(scenario())


def test_stopping_holds_lock_until_ground_reaped():
    async def scenario():
        async with lab() as e:
            service = await e.s.start(SERVICE, [A])
            run = await e.s.start(PATROL, [A])
            await until(lambda: run.result is not None)
            entered, release = asyncio.Event(), asyncio.Event()
            original = e.s.supervisor.stop

            async def delayed(key):
                if key == run.run_id:
                    entered.set()
                    await release.wait()
                await original(key)

            e.s.supervisor.stop = delayed
            stop = asyncio.create_task(e.s.stop(run.run_id))
            try:
                await asyncio.wait_for(entered.wait(), 2)
                await e.clean()
                assert run.status == "STOPPING" and run.ended_at_ms is None
                assert not stop.done() and e.g.server.router.closed
                with pytest.raises(GroundError) as busy:
                    e.s.check(CENTRAL, [B])
                assert busy.value.body["error_code"] == 5001
                # run.stop 已撤权，旧任务范围急停不能变成设备级指令。
                reply = await e.g.link.emergency(A, "TASK", "land", run.run_id)
                assert reply["outcome"] == "REJECTED" and reply["error_code"] == 6005
                assert (await e.g.link.emergency(A, "DEVICE", "hold"))["outcome"] == "ACCEPTED"
                assert run.status == "STOPPING"
            finally:
                release.set()
            await stop
            assert run.status == "STOPPED" and run.ended_at_ms
            e.s.check(CENTRAL, [B])
            await e.s.stop(service.run_id)

    asyncio.run(scenario())


def test_emergency_measurements_and_unknown_not_retried():
    async def scenario():
        async with lab((A,)) as e:
            service = await e.s.start(SERVICE, [A])
            run = await e.s.start(PATROL, [A])
            await until(lambda: run.result is not None)
            agent = e.agents[A]
            link = e.g.link
            with pytest.raises(GroundError) as error:
                await link.emergency(A, "TASK", "hold", "stale")
            assert error.value.body["error_code"] == 6001 and agent.active == run.run_id
            assert (await link.emergency(B, "DEVICE", "hold"))["outcome"] == "NOT_SENT"
            calls = []

            async def timeout():
                calls.append(agent.active)
                assert agent.motion.state == "DETACHED" and not agent.adapter.control_active
                raise TimeoutError

            agent.adapter.emergency_hold = timeout
            reply = await e.api(f"agents/{A}/emergency", dict(scope="TASK", action="hold", target_run_id=run.run_id))
            assert reply["outcome"] == "TIMEOUT_UNKNOWN" and calls == [None]
            await until(lambda: run.status == "STOPPED" and run.run_id not in agent.supervisor.children)
            await e.clean()
            events = list(e.g.store.recent_events)
            for event in events:
                SystemEvent.model_validate(event)
            decision = next(x["detail"] for x in events if x["code"] == "EMERGENCY_DECISION" and x["detail"]["agent_id"] == A)
            assert decision["outcome"] == "TIMEOUT_UNKNOWN" and decision["decision_ms"] >= 0
            revoked = next(x for x in events if x["code"] == "EMERGENCY_TRIGGERED")
            assert revoked["detail"]["cmd_id"] == decision["cmd_id"]
            assert revoked["detail"]["revoke_ms"] >= 0
            reaped = next(x for x in events if x["code"] == "PROCESS_REAPED" and x["source"] == A)
            assert reaped["run_id"] == run.run_id and reaped["detail"]["process_exit_ms"] >= 0
            assert any(x["code"] == "EMERGENCY_TIMEOUT" and x.get("source") == A
                       and x["severity"] == "CRITICAL" for x in events)
            assert calls == [None] and agent.motion.state == "DETACHED"
            await e.s.stop(service.run_id)

    asyncio.run(scenario())


async def denied_api(e, status, path, data=None, **kwargs):
    with pytest.raises(HTTPError) as error:
        await e.api(path, data, **kwargs)
    assert error.value.code == status
    body = json.load(error.value)
    assert set(body) == {"error_code", "reason", "message", "detail"}
    assert e.config.operator_token not in json.dumps(body)
    return body


def test_rest_preflight_and_double_start():
    async def scenario():
        async with lab((A,)) as e:
            body = dict(package_id=CENTRAL, version="1.0.0", participants=[A])
            for path in ("runs", "runs/preflight"):
                assert (await denied_api(e, 409, path, dict(body, version="bad")))["error_code"] == 4003
                bad = dict(body, operator_token=e.config.operator_token)
                assert (await denied_api(e, 422, path, bad))["error_code"] == 1001
            for frame, code in (("BAD", 1003), ("LOCAL_ENU", 1002)):
                spatial = dict(type="point", frame=frame, points=[])
                err = await denied_api(e, 422, "runs/preflight", dict(body, inputs=dict(spatial=spatial)))
                assert err["error_code"] == code
            origin = dict(lat_deg=30.0, lon_deg=120.0, alt_amsl_m=5.0)
            spatial = dict(type="none", frame="WGS84", points=[])
            check = await e.api("runs/preflight", dict(body, inputs=dict(spatial=spatial), enu_origin=origin))
            assert check["locked_enu_origin"] == origin and not check["missing_capabilities"]
            assert (await denied_api(e, 404, "runs/stale/stop", {}))["reason"] == "RUN_NOT_ACTIVE"
            assert e.s.current_main_run is None
            gate = asyncio.Event()
            original = e.s.startup

            async def delayed(*args):
                await gate.wait()
                await original(*args)

            e.s.startup = delayed
            replies = await asyncio.gather(e.api("runs", body), e.api("runs", body), return_exceptions=True)
            success, = [r for r in replies if isinstance(r, dict)]
            conflict, = [r for r in replies if isinstance(r, HTTPError)]
            assert conflict.code == 409 and json.load(conflict)["error_code"] == 5001
            assert success["status"] == (await e.api("state"))["current_main_run"]["status"] == "STARTING"
            stop = await e.api("runs/" + success["run_id"] + "/stop", method="POST")
            assert stop["status"] == "STOPPING"
            await until(lambda: e.s.current_main_run.status == "STOPPED")
            assert not e.agents[A].active

    asyncio.run(scenario())


def test_rest_emergency_isolation_and_resume():
    async def scenario():
        async with lab() as e:
            path = f"agents/{A}/emergency"
            body = dict(scope="DEVICE", action="hold", reason="test")
            for invalid in (dict(body, scope="TASK"), dict(body, target_run_id="run"), dict(body, action="go")):
                assert (await denied_api(e, 422, path, invalid))["error_code"] == 1001
            for action in ("emergency", "resume"):
                err = await denied_api(e, 404, f"agents/{C}/{action}", body if action == "emergency" else {})
                assert err["reason"] == "AGENT_NOT_FOUND"
            err = await denied_api(e, 409, f"agents/{A}/resume", method="POST")
            assert err["error_code"] == 6001
            created = await e.api("devices", dict(agent_id=C, device_token="new-secret"))
            assert created == dict(agent_id=C, device_id="dev-sim03", source_type="sim", device_type="uav", registered=True)
            assert (await e.api(f"agents/{C}/emergency", body))["outcome"] == "NOT_SENT"
            service = await e.s.start(SERVICE, [A, B])
            await until(lambda: len(e.g.link.state.service_instances) == 2)
            run = await e.s.start(PATROL, [A, B])
            await until(lambda: len(run.node_results) == 2)
            assert (await denied_api(e, 409, f"agents/{A}/resume", {}))["error_code"] == 6003
            primitive = dict(package_id="pkg.builtin.waypoint", version="1.0.0",
                             capability="control.l2_waypoint", enabled=False)
            assert (await denied_api(e, 409, f"agents/{A}/primitives", primitive))["error_code"] == 5001
            e.agents[B].adapter.set_emergency_behavior("reject")
            task = dict(body, scope="TASK", target_run_id=run.run_id)
            results = await asyncio.gather(e.api(path, task), e.api(f"agents/{B}/emergency", task))
            assert [(r["agent_id"], r["outcome"]) for r in results] == [(A, "ACCEPTED"), (B, "REJECTED")]
            assert results[0]["cmd_id"] != results[1]["cmd_id"]
            assert results[1]["error_code"] == 2003
            await until(lambda: run.status == "STOPPED")
            await e.s.stop(service.run_id)

    asyncio.run(scenario())


def test_rest_primitive_recheck_and_failed_service():
    async def scenario():
        async with lab((A,)) as e:
            package = e.g.registry.packages[CENTRAL]
            package.manifest.components.ground.required_capabilities.append("control.l2_waypoint")
            body = dict(package_id=CENTRAL, version="1.0.0", participants=[A])
            primitive = dict(package_id="pkg.builtin.waypoint", version="1.0.0", capability="control.l2_waypoint")
            path = f"agents/{A}/primitives"
            await e.api(path, dict(primitive, enabled=False))
            check = await e.api("runs/preflight", body)
            assert check["suggested_actions"] == [dict(action_type="activate_primitive", agent_id=A,
                                                       package_id=primitive["package_id"], version="1.0.0")]
            await e.api(path, dict(primitive, enabled=True))
            assert (await e.api("runs/preflight", body))["ok"]

            async def fail(*args):
                raise RuntimeError("test launch failure")

            e.agents[A].supervisor.launch = fail
            service = await e.api("runs", dict(body, package_id=SERVICE))
            key = service["run_id"]
            await until(lambda: key not in e.s.active_services)
            events = (await e.api("state"))["recent_events"]
            failures = [x for x in events if x["run_id"] == key and x["code"] == "START_FAILED"]
            assert len(failures) == 1 and failures[0]["detail"]["error_code"] == 3003
            assert (await e.api(f"runs/{key}/stop", {}))["status"] == "FAILED"

    asyncio.run(scenario())


def test_frozen_sample_blocks_preflight():
    async def scenario():
        async with lab() as e:
            node = e.g.server.nodes[A]
            pongs = node.control.pongs
            sample = e.agents[A].latest
            e.agents[A].adapter.sample = lambda session, seq: sample
            await until(lambda: not node.fresh and node.control.pongs > pongs)
            view = (await e.api("state"))["agents"][A]
            assert view["agent_online"] and view["device_connected"]
            assert view["telemetry_freshness"] == "STALE"
            assert view["telemetry"]["sample_seq"] == sample.sample_seq
            with pytest.raises(GroundError) as error:
                e.s.check(CENTRAL, [A, B])
            assert error.value.body["error_code"] == 2002 and not e.s.current_main_run

    asyncio.run(scenario())


def test_service_loss_and_run_isolation():
    async def scenario():
        async with lab() as e:
            agent = e.agents[A]
            service = await e.s.start(SERVICE, [A])
            await until(lambda: "vision.target" in agent.local.latest)
            first = await e.s.start(PATROL, [A])
            await until(lambda: A in first.node_results)
            with pytest.raises(GroundError) as conflict:
                await e.s.start(CENTRAL, [A])
            assert conflict.value.body["error_code"] == 5001
            agent.supervisor.children[service.run_id].kill()
            await until(lambda: service.status == "FAILED" and any(
                event["code"] == "CAPABILITY_LOST" and event["run_id"] == service.run_id
                for event in e.g.store.recent_events))
            assert "vision.target" not in agent.local.latest
            assert "vision.target" not in agent.snapshot().effective_capabilities
            assert first.status == "RUNNING" and agent.active == first.run_id
            router = e.g.server.router
            await e.s.stop(first.run_id)
            await e.clean()
            assert router.closed and not router.receipts and not router.expiry
            assert first.run_id not in agent.local.clients
            second = await e.s.start(HYBRID, [A, B])
            assert second.run_id != first.run_id
            current = e.g.server.router
            assert current is not router and current.run == second.run_id
            old = Envelope(sender=A, target=B, run_id=first.run_id, msg_type="peer.msg",
                           payload=dict(topic="old", delivery="RELIABLE", peer_seq=1, data={}))
            current.route(e.g.server.nodes[A], old, False)
            assert current.counts["unauthorized"] == 1 and not any(row[2] == old.msg_id for row in current.forwarded)
            await until(lambda: second.status == "SUCCEEDED")
            assert not any(key[0] == first.run_id for key in e.s.progress)

    asyncio.run(scenario())


def test_emergency_preempts_blocked_primitive():
    async def scenario():
        async with lab((A,)) as e:
            agent = e.agents[A]
            await e.api(f"agents/{A}/primitives", dict(package_id="pkg.builtin.waypoint",
                        capability="control.l2_waypoint", version="1.0.0", enabled=True))
            await e.s.start(SERVICE, [A])
            run = await e.s.start(PATROL, [A])
            await until(lambda: run.result is not None)
            entered = asyncio.Event()
            loop = asyncio.get_running_loop()
            residual = []

            def blocked(cmd, token, ctx):
                loop.call_soon_threadsafe(entered.set)
                time.sleep(0.45)
                residual.append(ctx.send_stream("velocity", "ENU", {}, token))
                return True

            agent.store.plugins["pkg.builtin.waypoint"].start = blocked
            request = asyncio.create_task(e.g.link.command(A, run, "control.l2_waypoint", "goto", {}))
            await asyncio.wait_for(entered.wait(), 2)
            result = await e.g.link.emergency(A, "TASK", "hold", run.run_id)
            assert result["outcome"] == "ACCEPTED" and not request.done()
            assert agent.active is None and agent.motion.state == "DETACHED"
            assert (await request).outcome == "REJECTED"
            await until(lambda: residual)
            assert residual == [False]

    asyncio.run(scenario())


def test_manual_control():
    async def scenario():
        async with lab((A,)) as e:
            def socket():
                return connect("ws://" + e.url + "/ws/manual", origin=e.config.allowed_origins[0], proxy=None)

            with pytest.raises(HTTPError) as error:
                await e.api("runs", dict(package_id="pkg.builtin.manual_control", version="0.1.0", participants=[A]))
            assert error.value.code == 422
            claim = json.dumps(dict(token=e.config.operator_token, agent_id=A))
            async with socket() as ws:
                await ws.send(json.dumps(dict(token="invalid", agent_id=A)))
                with pytest.raises(ConnectionClosed):
                    await ws.recv()
            async with socket() as ws:
                await ws.send(claim)
                first = json.loads(await ws.recv())
                assert first.get("run_id"), first
                async with socket() as other:
                    await other.send(claim)
                    assert "error" in json.loads(await other.recv())
                with pytest.raises(GroundError):
                    await e.s.start(CENTRAL, [A])
                seq = 0

                async def send(action, **kwargs):
                    nonlocal seq
                    seq += 1
                    await ws.send(json.dumps(dict(seq=seq, action=action, **kwargs)))
                    return json.loads(await ws.recv())

                async def execute(action, **kwargs):
                    result = await send(action, **kwargs)
                    assert not result["error"], result
                    async with asyncio.timeout(6):
                        while result["busy"]:
                            await asyncio.sleep(0.05)
                            result = await send("heartbeat")
                    item = result["history"][0]
                    assert item["outcome"] == "ACCEPTED" and item["status"] == "SUCCEEDED", item

                await until(lambda: e.g.link.nodes[A].sync.control_state == "ACTIVE")
                neutral = dict(forward=0, left=0, up=0, yaw=0)
                move = dict(forward=1, left=1, up=-1, yaw=1)
                await ws.send(json.dumps(dict(seq=1, action="velocity", sticks=dict(move, yaw=2))))
                assert json.loads(await ws.recv())["error"]
                assert (await send("velocity", sticks=neutral))["error"]
                await ws.send(json.dumps(dict(seq=seq+1, action="takeoff", alt_rel_m=20)))
                assert json.loads(await ws.recv())["error"]
                assert (await send("takeoff", alt_rel_m=2))["error"]
                await execute("arm")
                await until(lambda: e.g.link.nodes[A].latest["armed"])
                assert (await send("release"))["error"]
                await execute("takeoff", alt_rel_m=2)
                await until(lambda: e.g.link.nodes[A].latest["in_air"])
                assert (await send("disarm"))["error"]
                assert (await send("velocity", sticks=move))["error"]
                adapter = e.agents[A].adapter
                from unittest.mock import Mock
                adapter.send_stream = Mock(wraps=adapter.send_stream)
                assert (await send("velocity", sticks=neutral))["streaming"]
                await until(lambda: adapter.flight_mode == "VELOCITY")
                assert (await send("velocity", sticks=move))["streaming"]
                await until(lambda: adapter.velocity[2] < 0)
                frame = adapter.send_stream.call_args.args[0]
                assert frame.frame == "BODY_FLU"
                assert frame.payload == pytest.approx(dict(vx_f_mps=2**-0.5, vy_l_mps=2**-0.5,
                                                          vz_u_mps=-0.5, yaw_rate_radps=0.5))
                await send("velocity", sticks=neutral)
                await until(lambda: adapter.velocity == (0, 0, 0))
                await execute("hold")
                assert adapter.in_safe_hold
                assert (await send("resume"))["error"]
                await send("velocity", sticks=neutral)
                await until(lambda: adapter.flight_mode == "VELOCITY")
                await e.agents[A].motion.hold("STREAM_STALE")
                await until(lambda: e.g.link.nodes[A].sync.control_state == "HOLDING")
                result = await send("velocity", sticks=move)
                assert not result["streaming"] and "保护悬停" in result["error"]
                assert "接管" not in result["error"] and adapter.in_safe_hold
                assert (await send("velocity", sticks=move))["error"]
                await execute("resume")
                await until(lambda: e.g.link.nodes[A].sync.control_state == "ACTIVE")
                assert adapter.in_safe_hold and adapter.velocity == (0, 0, 0)
                await execute("land")
                await until(lambda: not e.g.link.nodes[A].latest["in_air"])
                await execute("disarm")
                await until(lambda: not e.g.link.nodes[A].latest["armed"])
                assert (await send("release"))["released"]
            await e.clean()
            assert (await e.api(f"runs/{first['run_id']}/stop", {}))["status"] == "STOPPED"
            assert not any(key[0] == first["run_id"] for key in e.g.link.cmd_seq)
            async with socket() as ws:
                await ws.send(claim)
                assert json.loads(await ws.recv()).get("run_id")
                seq = 0
                await until(lambda: e.g.link.nodes[A].sync.control_state == "ACTIVE")
                await execute("arm")
                await until(lambda: e.g.link.nodes[A].latest["armed"])
                await execute("takeoff", alt_rel_m=2)
                await until(lambda: e.g.link.nodes[A].latest["in_air"])
                await send("velocity", sticks=neutral)
                await send("velocity", sticks=move)
                await until(lambda: e.agents[A].adapter.velocity[2] < 0)
                with pytest.raises(ConnectionClosed):
                    await asyncio.wait_for(ws.recv(), 2)
            await until(lambda: e.s.current_main_run.status == "STOPPED")
            assert e.agents[A].adapter.in_safe_hold
            await e.clean()

    asyncio.run(scenario())


def test_manual_heartbeat_timeout(monkeypatch):
    async def scenario():
        async with lab((A,)) as e:
            monkeypatch.setattr("swarm_ground.manual.LEASE_SECONDS", 0.5)
            async with connect("ws://" + e.url + "/ws/manual", origin=e.config.allowed_origins[0], proxy=None) as ws:
                await ws.send(json.dumps(dict(token=e.config.operator_token, agent_id=A)))
                assert json.loads(await ws.recv())["run_id"]
                with pytest.raises(ConnectionClosed):
                    await asyncio.wait_for(ws.recv(), 2)
                await until(lambda: e.s.current_main_run.status == "STOPPED")
                await e.clean()
                assert not e.agents[A].adapter.armed

    asyncio.run(scenario())


def test_stop_waits_for_all_emergency_replies():
    from swarm_comm.rpc import RpcResult

    async def scenario():
        async with lab() as e:
            run = await e.s.start(CENTRAL, [A, B])
            link = e.g.link
            gates = {name: asyncio.Event() for name in (A, B)}
            sent = set()

            async def request(msg, ch, timeout):
                assert msg.msg_type == "control.emergency"
                sent.add(msg.target)
                await gates[msg.target].wait()
                return RpcResult("REJECTED", error_code=6005)

            for name in gates:
                link.nodes[name].control.calls.request = request
            tasks = [asyncio.create_task(link.emergency(name, "TASK", "hold", run.run_id)) for name in gates]
            await until(lambda: len(sent) == 2)
            assert (await e.api(f"runs/{run.run_id}/stop", {}))["status"] == "STOPPING"
            stop = asyncio.create_task(e.s.stop(run.run_id))
            gates[A].set()
            await tasks[0]
            assert not stop.done() and not link.state.cleaning and link.state.run == run.run_id
            assert all(agent.active == run.run_id for agent in e.agents.values())
            gates[B].set()
            await tasks[1]
            assert (await asyncio.wait_for(stop, 5)).status == "STOPPED"
            await e.clean()
            assert all(not agent.active for agent in e.agents.values())

    asyncio.run(scenario())


def test_manual_cancel_at_running():
    from swarm_ground.manual import PACKAGE

    async def scenario():
        async with lab((A,)) as e:
            original = e.s.local.send
            reached = asyncio.Event()

            async def pause(key, kind, data):
                if kind == "run.activated":
                    reached.set()
                    await asyncio.Event().wait()
                await original(key, kind, data)

            e.s.local.send = pause
            task = asyncio.create_task(e.s.start(PACKAGE, [A]))
            await asyncio.wait_for(reached.wait(), 5)
            run = e.s.current_main_run
            assert run.status == "RUNNING"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await until(lambda: run.status == "STOPPED")
            await e.clean()
            assert not e.agents[A].active and not e.s.supervisor.children

    asyncio.run(scenario())


@pytest.mark.parametrize("action", ["hold", "land"])
def test_manual_protection_preempts_takeoff(action):
    async def scenario():
        async with lab((A,)) as e:
            async with connect("ws://" + e.url + "/ws/manual", origin=e.config.allowed_origins[0], proxy=None) as ws:
                await ws.send(json.dumps(dict(token=e.config.operator_token, agent_id=A)))
                assert json.loads(await ws.recv())["run_id"]
                await until(lambda: e.g.link.nodes[A].sync.control_state == "ACTIVE")

                async def send(seq, kind, **params):
                    await ws.send(json.dumps(dict(seq=seq, action=kind, **params)))
                    return json.loads(await ws.recv())

                await send(1, "arm")
                await until(lambda: e.g.link.nodes[A].latest["armed"] and not e.g.link.manual.pending
                            and e.g.link.manual.last_sample is not e.g.link.nodes[A].latest)
                adapter = e.agents[A].adapter
                adapter.motion_delay = 10
                result = await send(2, "takeoff", alt_rel_m=2)
                assert result["busy"] and result["history"][0]["action"] == "takeoff"
                adapter.z = 0.6
                await until(lambda: e.g.link.nodes[A].latest["in_air"])
                adapter.motion_delay = 0
                result = await send(3, action)
                assert not result["error"] and result["history"][0]["outcome"] == "ACCEPTED"
                assert result["history"][0]["action"] == action
                await until(lambda: not e.g.link.manual.pending)
            await until(lambda: e.s.current_main_run.status == "STOPPED")
            await e.clean()

    asyncio.run(scenario())
