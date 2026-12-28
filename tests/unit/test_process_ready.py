import asyncio
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from swarm_agent.supervisor import ProcessSupervisor
from swarm_comm.local import LocalHost
from swarm_ground.supervisor import GroundProcessSupervisor


@pytest.mark.parametrize("role", ["ground", "agent"])
@pytest.mark.parametrize("failure", ["timeout", "cancel", "exit", "spawn_cancel"])
def test_unready_child_is_reaped(tmp_path, monkeypatch, role, failure):
    (tmp_path / "worker.py").write_text("""
import asyncio
from swarm_sdk import SwarmSDK

async def main():
    async with SwarmSDK(auto_wait=False):
        await asyncio.sleep(0.05 if EXIT else 30)
""".replace("EXIT", str(failure == "exit")))

    async def scenario():
        ground = role == "ground"
        local = LocalHost("ground" if ground else "agt-01", None, Mock(), Mock())
        supervisor = (GroundProcessSupervisor if ground else ProcessSupervisor)(local, Mock())
        supervisor.ready_timeout = 0.8
        component = SimpleNamespace(entrypoint="worker:main")
        manifest = SimpleNamespace(components=SimpleNamespace(**{role: component}), kind="main_task")
        package = SimpleNamespace(directory=tmp_path, manifest=manifest)
        run = SimpleNamespace(run_id="r", kind="main_task", instances=["ground"]) if ground else "r"
        spawn = asyncio.create_subprocess_exec
        created, release = asyncio.Event(), asyncio.Event()
        children = []

        async def delayed_spawn(*args, **kwargs):
            child = await spawn(*args, **kwargs)
            children.append(child)
            created.set()
            if failure == "spawn_cancel":
                await release.wait()
            return child

        monkeypatch.setattr(asyncio, "create_subprocess_exec", delayed_spawn)
        async with local.listen():
            task = asyncio.create_task(supervisor.launch(run, package, {}))
            await created.wait()
            if failure != "spawn_cancel":
                while "r" not in local.clients:
                    if task.done():
                        await task
                        pytest.fail("IPC 绑定前启动已返回")
                    await asyncio.sleep(0.001)
                assert not local.ready and not task.done()
            if failure in ("cancel", "spawn_cancel"):
                task.cancel()
                release.set()
                expected = asyncio.CancelledError
            else:
                expected = TimeoutError if failure == "timeout" else RuntimeError
            with pytest.raises(expected):
                await task
            assert children[0].returncode is not None
            assert not supervisor.children and not supervisor.monitors
        assert not local.tokens and not local.clients and not local.ready

    asyncio.run(asyncio.wait_for(scenario(), 4))
