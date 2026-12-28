"""一个 run 对应一个子进程。收到 instance.ready 后才向调度器报告就绪。"""
import asyncio

from swarm_comm.local import spawn_component


class ProcessSupervisor:
    def __init__(self, local, on_exit):
        self.local = local
        self.on_exit = on_exit
        self.ready_timeout = 5
        self.children = {}
        self.monitors = {}
        self.stopping = set()

    async def launch(self, run, package, context):
        manifest = package.manifest
        allowed = manifest.components.agent.provided_capabilities if manifest.kind == "service" else ()
        env = self.local.issue(run, "agent", kind=manifest.kind, provided_capabilities=allowed, **context)
        try:
            proc = await spawn_component(package.manifest.components.agent.entrypoint, package.directory, env)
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
