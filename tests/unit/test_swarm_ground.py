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
    assert reg.providers("control.basic")[0].manifest.kind == "primitive"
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
                assert ws.send_json.await_args.args[0]["msg_type"] == "ui.snapshot"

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
