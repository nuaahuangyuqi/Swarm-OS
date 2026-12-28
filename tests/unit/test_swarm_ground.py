import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import WebSocketDisconnect

from swarm_common import State
from swarm_ground.config import load_config
from swarm_ground.daemon import GroundDaemon
from swarm_ground.preflight import GroundError, preflight

ROOT = Path(__file__).resolve().parents[2]
NAME = "agt-sim01"


@pytest.fixture
def ground():
    return GroundDaemon(load_config(ROOT / "configs/ground.example.yaml"))


def view():
    return dict(agent_online=True, device_connected=True, conflict=False, reconciling=False,
                telemetry_freshness="FRESH", telemetry={"rc_override": False}, installed_packages=[],
                effective_capabilities=["control.basic", "telemetry.pose"])


@pytest.mark.parametrize("field,value,code", [
    ("agent_online", False, 2001), ("device_connected", False, 2002), ("conflict", True, 2003),
    ("reconciling", True, 2003), ("telemetry_freshness", "STALE", 2002),
    ("telemetry", {"rc_override": True}, 2004), ("effective_capabilities", [], 3001)])
def test_readiness(ground, field, value, code):
    data = dict(view(), **{field: value})
    with pytest.raises(GroundError) as error:
        preflight(ground.registry, {NAME: data}, "pkg.mock.central", [NAME])
    assert error.value.body["error_code"] == code
    assert not ground.scheduler.active_services and ground.scheduler.current_main_run is None


def test_registry_hashes_and_inputs(ground):
    reg = ground.registry
    assert reg.providers("vision.target")[0].manifest.kind == "service"
    assert reg.providers("control.l2_waypoint")[0].manifest.kind == "primitive"
    name = "pkg.mock.hybrid"
    pkg = reg.packages[name]
    assert set(pkg.component_hashes) == {"ground", "agent"}
    data = view()

    def check(**inputs):
        return preflight(reg, {NAME: data}, name, [NAME], inputs)

    with pytest.raises(GroundError) as error:
        check()
    assert error.value.body["error_code"] == 4002
    item = dict(pkg.identity(), components=["agent"])
    for change in (dict(version="0"), dict(manifest_hash="bad"), dict(component_hashes={"agent": "bad"})):
        data["installed_packages"] = [dict(item, **change)]
        with pytest.raises(GroundError) as error:
            check()
        assert error.value.body["error_code"] == 4003
    data["installed_packages"] = [item]
    with pytest.raises(GroundError) as error:
        check(spatial=dict(type="point", frame="LOCAL_ENU", points=[]))
    assert error.value.body["error_code"] == 1002
    with pytest.raises(GroundError) as error:
        check(params=[])
    assert error.value.body["error_code"] == 1001
    assert check(params={"height": 3})[0].params == {"height": 3}


@pytest.mark.parametrize("ack", [True, False])
def test_only_clean_sync_unlocks(ground, ack):
    link = ground.link
    node = ground.server.nodes[NAME]
    ch = Mock()
    link.state.cleaning[NAME] = dict(run="r", ack=False, request="stop", sent=0)
    if ack:
        link.state.stop_ack(NAME, Mock(run_id="r", reply_to="stop", payload={"status": "STOPPED"}))
    assert NAME in link.state.cleaning
    state = State(context_epoch=2, control_state="ACTIVE", active_run_id="r",
                  active_motion_source=None, device_connected=True, effective_capabilities=[], running_instances=[])
    link.sync(node, ch, state)
    assert NAME in link.state.cleaning
    state.active_run_id = None
    for status in ("STARTING", "RUNNING", "STOPPING"):
        state.running_instances = [dict(kind="main_task", status=status, run_id="r")]
        link.sync(node, ch, state)
        assert NAME in link.state.cleaning
    state.running_instances = []
    link.sync(node, ch, state)
    assert NAME not in link.state.cleaning


def test_bearer_and_origins(ground):
    async def scenario():
        for token, status in [("", 401), ("Bearer invalid", 401), ("Bearer " + ground.config.operator_token, 200)]:
            send = AsyncMock()
            scope = dict(type="http", http_version="1.1", method="GET", scheme="http", path="/api/state",
                         headers=[(b"authorization", token.encode())], query_string=b"")
            await ground.app(scope, AsyncMock(), send)
            assert send.await_args_list[0].args[0]["status"] == status
        for origin in [*ground.config.allowed_origins, "bad"]:
            ws = AsyncMock(headers={"origin": origin})
            ws.receive_text.return_value = ground.config.operator_token
            ws.send_json.side_effect = WebSocketDisconnect()
            await ground.store.observe(ws)
            if origin == "bad":
                ws.close.assert_awaited_once_with(1008)
            else:
                assert ws.send_json.await_args.args[0]["type"] == "ui.snapshot"

    asyncio.run(scenario())


def test_device_metadata_and_session_cleanup(ground):
    link = ground.link
    name = "agt-new"
    link.register(name, "private-key", dict(device_id="planned", endpoint="lab"))
    node = ground.server.nodes[name]
    assert node.trace is ground.server.nodes[NAME].trace
    assert link.views()[name]["device_id"] == "planned"
    link.identity[name] = dict(device_id="reported")
    link.installed[name], link.last_seen[name] = [], 123
    assert link.views()[name]["device_id"] == "reported"
    assert link.views()[name]["endpoint"] == "lab"
    assert name not in ground.config.devices
    asyncio.run(link.disconnect(node, remove=True))
    for cache in (link.nodes, link.identity, link.installed, link.metadata, link.last_seen):
        assert name not in cache
    assert name not in ground.store.telemetry()


@pytest.mark.parametrize("status,busy", [("STARTING", True), ("RUNNING", True), ("STOPPING", True),
                                         ("STOPPED", False), ("FAILED", False), ("SUCCEEDED", False)])
def test_device_participation(ground, status, busy):
    ground.scheduler.current_main_run = Mock(status=status, participants={NAME: object()})
    assert ground.scheduler.uses_device(NAME) is busy
    assert not ground.scheduler.uses_device("agt-other")


@pytest.mark.parametrize("mode,roles", [
    ("centralized", {"ground"}), ("hybrid", {"ground", "agent"}), ("distributed", {"agent"}),
])
def test_component_capabilities(tmp_path, mode, roles):
    import json
    from pydantic import ValidationError
    from swarm_common.manifest import PackageManifest
    from swarm_ground.registry import PackageRegistry

    components = {role: dict(entrypoint=role + ":main", required_capabilities=[role + ".only"])
                  for role in ("ground", "agent")}
    manifest = dict(manifest_version="1", package_id="pkg.test.mode", name="test", version="1",
                    kind="main_task", decision_mode=mode, inputs=dict(spatial_type="none"))
    for choice in ({"ground"}, {"agent"}, {"ground", "agent"}):
        manifest["components"] = {role: components[role] for role in choice}
        if choice != roles:
            with pytest.raises(ValidationError):
                PackageManifest(**manifest)
        else:
            (tmp_path / "manifest.yaml").write_text(json.dumps(manifest))
    if "ground" in roles:
        (tmp_path / "ground.py").write_text("pass")
    reg = PackageRegistry(tmp_path)
    pkg = reg.packages[manifest["package_id"]]
    data = view()
    if "agent" in roles:
        item = dict(pkg.identity(), components=["agent"], component_hashes={"agent": "remote"})
        data["installed_packages"] = [item]
    data["effective_capabilities"] = ["ground.only" if "agent" in roles else "agent.only"]
    with pytest.raises(GroundError) as error:
        preflight(reg, {NAME: data}, pkg.manifest.package_id, [NAME])
    assert error.value.body["error_code"] == 3001
    data["effective_capabilities"] = ["agent.only" if "agent" in roles else "ground.only"]
    _, _, hashes = preflight(reg, {NAME: data}, pkg.manifest.package_id, [NAME])
    assert set(hashes) == roles and "agent" not in pkg.component_hashes


def test_monitor_loss_thresholds_and_latched_gap(ground):
    from swarm_common.models import RunInputs
    from swarm_ground.scheduler import make_run

    async def scenario():
        scheduler, link = ground.scheduler, ground.link
        pkg = ground.registry.packages["pkg.mock.central"]
        other = "agt-sim02"
        run = make_run("r", pkg, [NAME, other], RunInputs(spatial=dict(type="none", frame="LOCAL_ENU", points=[])), None)
        run.status = run.instances["ground"].status = "RUNNING"
        scheduler.current_main_run = run
        link.state.run = run.run_id
        link.last_seen[NAME] = 0
        link.last_seen[other] = 4
        participant = run.participants[NAME]
        for now in (2.1, 4.9, 5.0):
            scheduler.evaluate(run, now)
            assert not run.has_data_gap and not participant.has_data_gap
        scheduler.evaluate(run, 5.01)
        assert participant.status == "LOST" and participant.has_data_gap and run.has_data_gap
        state = State(context_epoch=1, control_state="HOLDING", active_run_id="r", active_motion_source=None,
                      device_connected=True, effective_capabilities=[], running_instances=[])
        scheduler.observe(link.nodes[NAME], state)
        link.last_seen[NAME] = 6
        scheduler.evaluate(run, 6)
        assert participant.status == "HOLDING" and participant.has_data_gap and run.has_data_gap
        scheduler.evaluate(run, 10)
        assert run.participants[other].status == "LOST" and participant.status == "HOLDING"
        scheduler.evaluate(run, 12)
        assert scheduler.lost_since["r"] == 12
        scheduler.evaluate(run, 26.99)
        assert run.status == "RUNNING"
        scheduler.evaluate(run, 27)
        assert run.status == "FAILED" and participant.status == "LOST"
        await asyncio.gather(*scheduler.cleanup)

    asyncio.run(scenario())


@pytest.mark.parametrize("change", ["missing", "version", "hash", "manifest"])
def test_handshake_replaces_service_evidence(ground, change):
    from swarm_common import Hello

    async def scenario():
        link, scheduler = ground.link, ground.scheduler
        node = link.nodes[NAME]
        pkg = ground.registry.packages["pkg.mock.perception"]
        package = dict(pkg.identity(), components=["agent"])
        items = [dict(run_id=key, kind="service", status="RUNNING", package_id=pkg.manifest.package_id,
                      version=pkg.manifest.version, state_seq=2) for key in ("s1", "s2")]
        hello = Hello(agent_id=NAME, device_id="dev", device_token="test", source_type="sim",
                      adapter_type="sim", agent_boot_id="boot", active_motion_source=None,
                      context_epoch=1, control_state="IDLE", active_run_id=None, device_connected=True,
                      hardware_capabilities=[], effective_capabilities=[], installed_packages=[package],
                      running_instances=items)
        link.hello(node, hello, False)
        assert set(scheduler.active_services) == {"s1", "s2"}
        hello.running_instances = items[1:]
        link.hello(node, hello, False)
        assert set(link.state.service_instances) == {(NAME, "s2")}
        assert set(scheduler.active_services) == {"s2"}
        if change == "missing":
            hello.installed_packages = []
        elif change == "version":
            hello.installed_packages = [dict(package, version="wrong")]
        elif change == "hash":
            hello.installed_packages = [dict(package, component_hashes={"agent": "wrong"})]
        else:
            hello.installed_packages = [dict(package, manifest_hash="wrong")]
        link.hello(node, hello, True)
        assert link.installed[NAME] == hello.installed_packages
        assert not link.state.service_instances and not link.state.services and not scheduler.active_services
        await asyncio.gather(*scheduler.cleanup)

    asyncio.run(scenario())


def test_ui_event_ring_and_slow_clients(ground):
    from swarm_common.models import SystemEvent

    async def scenario():
        store = ground.store
        origin = ground.config.allowed_origins[0]
        invalid = AsyncMock(headers={"origin": origin})
        invalid.receive_text.return_value = "invalid"
        await store.observe(invalid)
        invalid.close.assert_awaited_once_with(1008)
        invalid.send_json.assert_not_called()

        transport = Mock()
        ws = AsyncMock(headers={"origin": origin}, scope={"transport": transport})
        ws.receive_text.return_value = store.token

        async def blocked(packet):
            await asyncio.Event().wait()

        ws.send_json.side_effect = blocked
        await asyncio.wait_for(store.observe(ws), 1)
        transport.abort.assert_called_once()
        assert store.dropped[-1][0] == "write_timeout"
        store.clients[ws] = asyncio.Queue(maxsize=128)
        fast = Mock()
        store.clients[fast] = asyncio.Queue(maxsize=128)
        for index in range(501):
            store.event(dict(code=index))
            assert store.clients[fast].get_nowait()["code"] == index
        assert ws not in store.clients and store.dropped[-1][0] == "queue"
        assert [SystemEvent.model_validate(x).code for x in store.recent_events] == list(range(1, 501))

    asyncio.run(scenario())
