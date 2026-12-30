"""每个地面组件单独绑定 IPC，进程退出后才释放对应记录。"""
import asyncio
import logging

from swarm_comm.local import spawn_component


class GroundProcessSupervisor:
    def __init__(self, local, on_exit):
        self.local = local
        self.on_exit = on_exit
        self.ready_timeout = 5
        self.children = {}
        self.monitors = {}

    async def launch(self, run, package, context):
        key = run.run_id
        env = self.local.issue(key, "ground", kind=run.kind,
                               peers=[h for h in run.instances if h != "ground"], **context)
        try:
            proc = await spawn_component(package.manifest.components.ground.entrypoint, package.directory, env)
            self.children[key] = proc
            self.monitors[key] = asyncio.create_task(self.monitor(run, proc))
            await self.local.wait_ready(key, proc, self.ready_timeout)
        except BaseException:
            await self.stop(key)
            raise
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
        except (TimeoutError, asyncio.CancelledError) as exc:
            if proc.returncode is None:
                proc.kill()
            await asyncio.wait_for(asyncio.shield(monitor), 1)
            if isinstance(exc, asyncio.CancelledError):
                raise

    async def close(self):
        keys = list(self.children)
        results = await asyncio.gather(*(self.stop(key) for key in keys), return_exceptions=True)
        for key, result in zip(keys, results):
            if isinstance(result, BaseException):
                logging.error("地面进程回收失败 %s", key, exc_info=result)
