"""正式 SDK、双机真实算法进程，宿主和适配器沿用仿真实验环境。"""
import asyncio
import shutil
import time

import pytest

import test_ground
from test_ground import A, B, ROOT, lab, until
from swarm_common.coords import MapOverlay
from swarm_ground.preflight import GroundError

PATROL = "pkg.patrol.dual_area"
SERVICE = "pkg.template.minimal_service"
WAYPOINT = "pkg.builtin.waypoint"
TAG = "vision.target_detect"


def test_split_deployment(tmp_path, monkeypatch):
    ground, agent = tmp_path / "ground", tmp_path / "agent"
    for mode in ("centralized", "distributed", "hybrid"):
        name = "minimal_" + mode
        src = ROOT / "algo_packages/main_tasks" / name
        shutil.copytree(src, ground / name, ignore=shutil.ignore_patterns("agent"))
        if mode != "centralized":
            shutil.copytree(src, agent / name, ignore=shutil.ignore_patterns("ground"))

    load = test_ground.agent_config

    def config(path):
        cfg = load(path)
        cfg.packages_dir = agent
        return cfg

    monkeypatch.setattr(test_ground, "agent_config", config)

    async def scenario():
        async with lab(packages=ground) as env:
            for mode, hosts in [("centralized", {"ground"}), ("distributed", {A, B}), ("hybrid", {"ground", A, B})]:
                package = "pkg.template.minimal_" + mode
                assert "agent" not in env.g.registry.packages[package].component_hashes
                if mode == "centralized":
                    assert all(package not in a.store.packages for a in env.agents.values())
                run = await env.s.start(package, [A, B])
                assert set(run.instances) == hosts
                assert (run.run_id in env.s.supervisor.children) == ("ground" in hosts)
                await until(lambda: run.status != "RUNNING")
                assert run.status == "SUCCEEDED"
                assert set(run.node_results) == hosts
                assert all(result.business_success for result in run.node_results.values())
                if mode == "distributed":
                    assert set(run.node_results[A].metrics) == {B}
                    assert set(run.node_results[B].metrics) == {A}
                else:
                    assert set(run.result.metrics) == {A, B}
                await env.clean()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", [None, "waypoint", "takeoff"])
def test_patrol(failure):
    async def scenario():
        async with lab() as env:
            points = [dict(x_e_m=x, y_n_m=y) for x, y in [(0, 0), (24, 0), (24, 12), (0, 12)]]
            inputs = dict(spatial=dict(type="polygon", frame="LOCAL_ENU", points=points))
            with pytest.raises(GroundError) as error:
                env.s.check(PATROL, [A, B], inputs)
            assert error.value.body["error_code"] == 3002
            actions = error.value.body["detail"]["suggested_actions"]
            assert {(a["agent_id"], a["package_id"]) for a in actions} == {
                (name, pkg) for name in (A, B) for pkg in (SERVICE, WAYPOINT)}
            for action in actions:
                if action["action_type"] == "activate_primitive":
                    await env.api(f"agents/{action['agent_id']}/primitives", dict(
                        capability="control.l2_waypoint", enabled=True, package_id=WAYPOINT, version=action["version"]))
            times = []

            def trace(event, *args):
                if event == "publish" and args[0] == TAG:
                    times.append(time.monotonic())

            env.agents[A].local.trace = trace
            service = await env.s.start(SERVICE, [A, B])
            await until(lambda: len(times) >= 5)
            assert 8 <= 4 / (times[4] - times[0]) <= 12
            assert env.agents[A].local.latest[TAG][1]["detections"]
            env.s.check(PATROL, [A, B], inputs)
            adapter = env.agents[B].adapter
            if failure == "waypoint":
                adapter.send_stream = lambda frame: False
            elif failure == "takeoff":
                from swarm_agent.adapters.base import ExecResult

                execute = adapter.execute

                async def reject_takeoff(action, params, token):
                    if action == "takeoff":
                        return ExecResult(False, 2003, "模拟起飞拒执")
                    return await execute(action, params, token)

                adapter.execute = reject_takeoff
            run = await env.s.start(PATROL, [A, B], inputs)
            assert len(run.participants) == 2 and set(run.instances) == {"ground", A, B}
            await until(lambda: run.status != "RUNNING", timeout=10)
            assert run.status == "SUCCEEDED"
            assert set(run.node_results) == set(run.instances)
            assert run.result.business_success is (failure is None)
            assert run.node_results[B].business_success is (failure is None)
            assert run.result.metrics["succeeded_agents"] == (1 if failure else 2)
            assert run.result.metrics["detection_count"] > 0
            assert len(run.result.overlays) == 4
            for layer in run.result.overlays:
                MapOverlay.model_validate(layer.model_dump())
            for name, agent in env.agents.items():
                assert not agent.adapter.in_air
                if name == B and failure == "takeoff":
                    assert not agent.adapter.armed and not run.node_results[name].metrics["land_ok"]
                else:
                    assert run.node_results[name].metrics["land_ok"]
            assert service.status == "RUNNING" and service.run_id in env.s.active_services
            children = [agent.supervisor.children[service.run_id] for agent in env.agents.values()]
            await env.s.stop(service.run_id)
            assert all(child.returncode == 0 for child in children)
            await until(lambda: all(TAG not in agent.local.latest for agent in env.agents.values()))

    asyncio.run(scenario())
