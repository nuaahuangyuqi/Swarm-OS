"""每个地面组件单独绑定 IPC，进程退出后才释放对应记录。"""
import asyncio
import json
import os
import sys

_BOOT = """
import asyncio, importlib, sys
module, name = sys.argv[1].split(":")
asyncio.run(getattr(importlib.import_module(module), name)())
"""


class GroundProcessSupervisor:
    def __init__(self, local, on_exit):
        self.local = local
        self.on_exit = on_exit
        self.children = {}
        self.monitors = {}

    async def launch(self, run, package):
        key = run.run_id
        env = self.local.issue(key, "ground", peers=list(run.participants), kind=run.kind)
        env["SWARM_RUN_INPUTS"] = run.inputs.model_dump_json()
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-c", _BOOT, package.manifest.components.ground.entrypoint,
                cwd=package.directory, env={**os.environ, **env})
            self.children[key] = proc
            self.monitors[key] = asyncio.create_task(self.monitor(run, proc))
            async with asyncio.timeout(5):
                while key not in self.local.clients:
                    if proc.returncode is not None:
                        raise RuntimeError("地面组件绑定 IPC 前退出")
                    await asyncio.sleep(0.01)
        finally:
            self.local.tokens.pop(env["SWARM_LOCAL_TOKEN"], None)

    async def monitor(self, run, proc):
        code = await proc.wait()
        self.children.pop(run.run_id)
        self.monitors.pop(run.run_id)
        self.on_exit(run, code)

    async def stop(self, key):
        proc = self.children.get(key)
        if proc is None:
            return
        monitor = self.monitors[key]
        if proc.returncode is None:
            proc.terminate()
        try:
            await asyncio.wait_for(asyncio.shield(monitor), 2)
        except TimeoutError:
            if proc.returncode is None:
                proc.kill()
            await asyncio.wait_for(asyncio.shield(monitor), 1)

    async def close(self):
        await asyncio.gather(*(self.stop(key) for key in list(self.children)))
