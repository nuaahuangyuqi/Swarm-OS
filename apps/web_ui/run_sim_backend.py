"""本地模拟联调，所有服务共用一个进程。"""
import asyncio
import os
import sys
from dataclasses import replace
from pathlib import Path


sys.dont_write_bytecode = True
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"  # 算法子进程也不写缓存

import uvicorn
from swarm_agent.adapters.sim import SimAdapter
from swarm_agent.config import load_config as agent_config
from swarm_agent.daemon import AgentDaemon
from swarm_ground.config import load_config as ground_config
from swarm_ground.daemon import GroundDaemon

UI = Path(__file__).resolve().parent
CONFIGS = UI.parents[1] / "configs"
HOST = "127.0.0.1"


async def main():
    config = ground_config(CONFIGS / "ground.example.yaml")
    config.listen_host = HOST
    config.listen_port = 8765
    agent = agent_config(CONFIGS / "agent.example.yaml")
    ground = GroundDaemon(config)
    server = uvicorn.Server(uvicorn.Config(ground.app, host=HOST, port=8765,
                                           ws="websockets-sansio", access_log=False))
    async with asyncio.TaskGroup() as group:
        serving = group.create_task(server.serve())
        while not server.started:
            if serving.done():
                raise RuntimeError("Ground 启动失败")
            await asyncio.sleep(0.05)

        agents = []
        for i in (1, 2):
            name = f"agt-sim0{i}"
            cfg = replace(agent, agent_id=name, device_id=f"dev-sim0{i}",
                          device_token=config.devices[name], ground_url=f"ws://{HOST}:8765")
            sim = SimAdapter(cfg.local_frame_offset)
            sim.x = -10 if i == 1 else 10  # 分开初始点位
            agents.append(group.create_task(AgentDaemon(cfg, sim).run()))

        try:
            await serving
        finally:
            for task in agents:
                task.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
