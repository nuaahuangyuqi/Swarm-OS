import asyncio
import time
from pathlib import Path

import pytest

from algo_packages.main_tasks.patrol_dual_area.ground.main import prepare
from algo_packages.main_tasks.patrol_dual_area.ground.planner import plan, summarize
from swarm_common.coords import ENUOrigin, MapOverlay
from swarm_common.manifest import load_manifest, compute_component_hashes, compute_manifest_hash
from swarm_common.models import RunInputs
from swarm_sdk.ctx import RunContext
from test_swarm_agent import command, flying

ROOT = Path(__file__).resolve().parents[2] / "algo_packages"
RECTANGLE = [(0, 0), (20, 0), (20, 12), (0, 12)]


@pytest.mark.parametrize("path,roles", [
    ("main_tasks/minimal_centralized", {"ground"}),
    ("main_tasks/minimal_distributed", {"agent"}),
    ("main_tasks/minimal_hybrid", {"ground", "agent"}),
    ("services/minimal_service", {"agent"}),
    ("primitives/minimal_primitive", {"agent"}),
    ("main_tasks/patrol_dual_area", {"ground", "agent"}),
])
def test_manifests(path, roles):
    root = ROOT / path
    manifest = load_manifest(root / "manifest.yaml")
    hashes = compute_component_hashes(root, manifest)
    assert set(hashes) == roles == {name for name, component in manifest.components if component}
    for digest in [compute_manifest_hash(manifest), *hashes.values()]:
        assert digest.startswith("sha256:") and len(digest) == 23
    if root.name.startswith("minimal_"):
        assert manifest.package_id == "pkg.template." + root.name


def test_sweep_and_outcome():
    left, right = plan(RECTANGLE, 4)
    assert max(x for x, y in left[0]) == min(x for x, y in right[0]) == 10
    assert max(x for x, y in left[1]) < min(x for x, y in right[1])
    for region, path in (left, right):
        assert len(region) == 4
        assert [y for x, y in path] == [2, 2, 6, 6, 10, 10]
        assert path[0][0] < path[1][0] and path[2][0] > path[3][0] and path[4][0] < path[5][0]
    triangle = plan([(0, 0), (6, 4), (0, 8)], 1)
    for _, path in triangle:
        assert all(0 <= x <= 6 - 1.5 * abs(y - 4) for x, y in path)
    with pytest.raises(ValueError):
        plan([(0, 0), (1, 1), (2, 2)], 1)
    for spacing in (0, -1, float("nan"), 1e-8):
        with pytest.raises(ValueError):
            plan(RECTANGLE, spacing)
    for result in ({}, {"success": False}, {"success": "true"}, {"success": True}):
        ok, metrics = summarize(["a", "b"], {"a": {"success": True}, "b": result})
        assert ok == (result.get("success") is True)
        assert all(type(value) is int for value in metrics.values())


def test_geographic_roundtrip():
    origin = ENUOrigin(lat_deg=30.0, lon_deg=120.0)
    points = [dict(lat_deg=y, lon_deg=x) for x, y in
              [(120, 30), (120.0002, 30), (120.0002, 30.0001), (120, 30.0001)]]
    inputs = RunInputs.model_validate(dict(spatial=dict(frame="WGS84", type="polygon", points=points),
                                           params=dict(alt_rel_m=3, lane_spacing_m=4)))
    ctx = RunContext("r", "ground", "ground", "main_task", ("a", "b"), ("a", "b"), inputs, origin, {}, {})
    tasks, layers = prepare(ctx)
    assert len(layers) == 4
    for layer in layers:
        overlay = MapOverlay.model_validate(layer)
        assert overlay.frame == "WGS84"
        if overlay.geometry_type == "polyline":
            task = tasks[overlay.source]
            assert task["frame"] == "LOCAL_ENU"
            for point, target in zip(overlay.points, task["waypoints"], strict=True):
                assert ctx.wgs84_to_enu(**point) == pytest.approx((target["x_e_m"], target["y_n_m"]), abs=1e-6)


@pytest.mark.parametrize("mode", ["REL_HOME", "SWARM_ENU", "demo"])
def test_managed_motion(mode):
    async def scenario():
        agent = await flying()
        motion = agent.motion
        if mode == "demo":
            await agent.store.activate("pkg.template.minimal_primitive", "control.l2_demo")
            cmd = command(agent, "hold_position", "control.l2_demo")
        else:
            tag = "control.l2_waypoint"
            z = "z_rel_m" if mode == "REL_HOME" else "z_up_m"
            points = [{"x_e_m": x, "y_n_m": 1, z: 2} for x in (3, 5)]
            for invalid in (dict(waypoints=[]), dict(waypoints=points, z_mode="BAD"),
                            dict(waypoints=[{}]), dict(waypoints=[dict(points[0], x_e_m=float("nan"))])):
                bad = command(agent, "follow_waypoints", tag, **invalid)
                assert (await motion.discrete(bad)).status == "REJECTED"
            cmd = command(agent, "follow_waypoints", tag, waypoints=points, z_mode=mode)
        outcomes = {}
        motion.on_status = lambda status, local: outcomes.update({status.cmd_id: status.status})
        start = time.monotonic()
        assert (await motion.discrete(cmd)).status == "ACCEPTED"
        assert time.monotonic() - start < 0.3 and motion.tasks
        await asyncio.gather(*motion.tasks)
        assert outcomes[cmd.cmd_id] == "SUCCEEDED"
        if mode != "demo":
            assert agent.adapter.x == 5
        second = command(agent, cmd.action, cmd.capability, **cmd.params)
        assert (await motion.discrete(second)).status == "ACCEPTED"
        token = motion.motion_token
        await asyncio.sleep(0.02)
        assert (await motion.discrete(command(agent, "hold"))).status == "ACCEPTED"
        assert outcomes[second.cmd_id] == "CANCELLED"
        assert not motion.send_stream("position", "ENU", {}, token)
        await asyncio.sleep(0.12)
        assert not motion.tasks and agent.adapter.in_safe_hold
        if mode != "demo":
            assert agent.adapter.x == 3

    asyncio.run(asyncio.wait_for(scenario(), 3))


def test_patrol_waits_for_each_action():
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, Mock
    from algo_packages.main_tasks.patrol_dual_area.agent.main import execute

    async def scenario():
        events = []

        async def send(action):
            events.append(action)
            return SimpleNamespace(outcome="ACCEPTED", cmd_id=action)

        async def wait(cmd_id, *, timeout):
            await asyncio.sleep(0)
            events.append("done:" + cmd_id)
            return SimpleNamespace(status="SUCCEEDED")

        uav = SimpleNamespace(arm=lambda: send("arm"), takeoff=lambda height: send("takeoff"),
                              land=lambda: send("land"))
        control = SimpleNamespace(call=lambda tag, action, task: send(action), wait_done=wait)
        cap = SimpleNamespace(subscribe=AsyncMock(), latest=Mock(return_value=None))
        sdk = SimpleNamespace(uav=lambda: uav, control=control, capability=cap, is_stopping=False,
                              sleep=asyncio.sleep, report_progress=AsyncMock(),
                              get_telemetry=AsyncMock(return_value=SimpleNamespace(in_air=True)))
        task = dict(frame="LOCAL_ENU", z_mode="REL_HOME", waypoints=[{}], alt_rel_m=3)
        assert await execute(sdk, task) == (True, 0, True)
        assert events == ["arm", "done:arm", "takeoff", "done:takeoff",
                          "follow_waypoints", "done:follow_waypoints", "land", "done:land"]
        cap.latest.assert_called_with("vision.target_detect", max_age_s=0.5)

    asyncio.run(scenario())


@pytest.mark.parametrize("timeout", [True, False])
def test_patrol_cleanup(timeout):
    from types import SimpleNamespace as NS
    from unittest.mock import AsyncMock, Mock
    from algo_packages.main_tasks.patrol_dual_area.agent.main import execute

    async def scenario():
        async def wait(cmd_id, timeout):
            if cmd_id == "takeoff":
                assert timeout == 60
                if fail_takeoff:
                    return NS(status="UNKNOWN")
            return NS(status="SUCCEEDED")

        fail_takeoff = timeout
        uav = Mock()
        for action in ("arm", "takeoff", "land"):
            setattr(uav, action, AsyncMock(return_value=NS(outcome="ACCEPTED", cmd_id=action)))
        sdk = NS(uav=lambda: uav, is_stopping=False, capability=NS(subscribe=AsyncMock()),
                 control=NS(wait_done=wait, call=AsyncMock(side_effect=RuntimeError("patrol"))),
                 get_telemetry=AsyncMock(return_value=NS(in_air=True)))
        task = dict(frame="LOCAL_ENU", z_mode="REL_HOME", waypoints=[{}], alt_rel_m=3)
        if fail_takeoff:
            assert await execute(sdk, task) == (False, 0, True)
        else:
            with pytest.raises(RuntimeError, match="patrol"):
                await execute(sdk, task)
        uav.land.assert_awaited_once()

    asyncio.run(scenario())


def test_waypoint_goto_validation():
    from types import SimpleNamespace as NS
    from unittest.mock import Mock
    from algo_packages.builtin_primitives.waypoint.agent.main import Waypoint

    manifest = load_manifest(ROOT / "builtin_primitives/waypoint/manifest.yaml")
    assert "telemetry.pose" in manifest.components.agent.required_capabilities
    ctx = Mock()
    for xyz in ((float("nan"), 1, 2), (1, float("inf"), 2), (1, 1, -1)):
        cmd = NS(action="goto", params=dict(zip(("x_e_m", "y_n_m", "z_rel_m"), xyz)))
        assert not asyncio.run(Waypoint().start(cmd, 1, ctx))
    ctx.send_stream.assert_not_called()
