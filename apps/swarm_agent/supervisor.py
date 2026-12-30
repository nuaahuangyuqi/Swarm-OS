"""一个 run 对应一个子进程。收到 instance.ready 后才向调度器报告就绪。"""
import asyncio
import os
import signal
from contextlib import suppress

from swarm_comm.local import spawn_component


class ProcessSupervisor:
    def __init__(self, local, on_exit):
        self.local = local
        self.on_exit = on_exit
        self.ready_timeout = 5
        self.children = {}
        self.monitors = {}
        self.stopping = {}

    async def launch(self, run, package, context):
        manifest = package.manifest
        allowed = manifest.components.agent.provided_capabilities if manifest.kind == "service" else ()
        env = self.local.issue(run, "agent", kind=manifest.kind, provided_capabilities=allowed, **context)
        try:
            proc = await spawn_component(package.manifest.components.agent.entrypoint, package.directory, env,
                                         start_new_session=True)
            self.children[run] = proc
            self.monitors[run] = asyncio.create_task(self._monitor(run, proc))
            await self.local.wait_ready(run, proc, self.ready_timeout)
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
            self._signal(proc, signal.SIGKILL)
            self.on_exit(run, code)

    @staticmethod
    def _signal(proc, sig):
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, sig)

    async def stop(self, run):
        task = self.stopping.get(run)
        if task is None:
            if run not in self.children:
                return
            task = asyncio.create_task(self._stop(self.children[run], self.monitors[run]))
            self.stopping[run] = task
            task.add_done_callback(lambda _: self.stopping.pop(run, None))
        await asyncio.shield(task)

    async def _stop(self, proc, monitor):
        self._signal(proc, signal.SIGTERM)
        try:
            await asyncio.wait_for(asyncio.shield(monitor), 2)
        except TimeoutError:
            self._signal(proc, signal.SIGKILL)
            await asyncio.wait_for(asyncio.shield(monitor), 1)
        else:
            # 组长退出不代表忽略 SIGTERM 的孙进程也已退出。
            self._signal(proc, signal.SIGKILL)

    async def close(self):
        await asyncio.gather(*(self.stop(run) for run in list(self.children)))
