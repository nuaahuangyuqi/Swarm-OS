"""一个 run 对应一个子进程。绑定本机 IPC 后才向调度器报告就绪。"""
import asyncio
import json
import os
import sys

_BOOT = """
import asyncio, importlib, sys
module, name = sys.argv[1].split(":")
asyncio.run(getattr(importlib.import_module(module), name)())
"""


class ProcessSupervisor:
    def __init__(self, local, on_exit):
        self.local = local
        self.on_exit = on_exit
        self.children = {}
        self.monitors = {}
        self.stopping = set()

    async def launch(self, run, package, inputs, peers):
        env = self.local.issue(run, "agent", peers=peers, kind=package.manifest.kind)
        env["SWARM_RUN_INPUTS"] = json.dumps(inputs, ensure_ascii=False)
        try:
            proc = await asyncio.create_subprocess_exec(
                sys.executable, "-c", _BOOT, package.manifest.components.agent.entrypoint,
                cwd=package.directory, env={**os.environ, **env})
            self.children[run] = proc
            self.monitors[run] = asyncio.create_task(self._monitor(run, proc))
            async with asyncio.timeout(5):
                while run not in self.local.clients:
                    if proc.returncode is not None:
                        raise RuntimeError(f"子进程在 IPC 绑定前退出 {proc.returncode}")
                    await asyncio.sleep(0.01)
        except BaseException:
            await self.stop(run)
            raise
        finally:
            self.local.tokens.pop(env["SWARM_LOCAL_TOKEN"], None)

    async def _monitor(self, run, proc):
        code = await proc.wait()
        self.children.pop(run, None)
        self.monitors.pop(run, None)
        if run not in self.stopping:
            self.on_exit(run, code)

    async def stop(self, run):
        proc = self.children.get(run)
        if proc is None:
            return
        monitor = self.monitors[run]
        self.stopping.add(run)
        try:
            if proc.returncode is None:
                proc.terminate()
            try:
                await asyncio.wait_for(asyncio.shield(monitor), 2)
            except (TimeoutError, asyncio.CancelledError) as exc:
                if proc.returncode is None:
                    proc.kill()
                await asyncio.wait_for(asyncio.shield(monitor), 1)
                if isinstance(exc, asyncio.CancelledError):
                    raise
        finally:
            self.stopping.discard(run)

    async def close(self):
        await asyncio.gather(*(self.stop(run) for run in list(self.children)))
