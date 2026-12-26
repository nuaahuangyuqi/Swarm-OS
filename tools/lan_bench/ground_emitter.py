# /// script
# requires-python = ">=3.12"
# dependencies = ["fastapi==0.168.4", "uvicorn==0.58.0", "websockets==15.0.1", "pydantic==2.14.4"]
# ///
import argparse
import asyncio
import json
import time
from pathlib import Path

import uvicorn

from journal import Journal, clock_ms
from swarm_common import Command, Emergency, Envelope, Stream, uid
from swarm_comm.config import CommConfig
from swarm_comm.server import GroundServer
from swarm_comm.transport import MeasuredProtocol


def downlink(node, run):
    return Stream(context_epoch=node.epoch, run_id=run, seq=node.down_seq, mode="velocity",
                  frame="ENU", timestamp_ms=clock_ms(),
                  payload=dict(vx_mps=0, vy_mps=0, vz_mps=0, yaw_rate_radps=0)).model_dump()


async def request(node, run, log, emergency=False):
    start = time.monotonic_ns()
    cmd_id = uid("cmd")
    if emergency:
        ch = node.control
        if not ch or ch.closed or node.conflict:
            log.trace("rpc", node.name, cmd_id, "NOT_SENT", 0)
            return
        payload = Emergency(scope="TASK", context_epoch=node.epoch, cmd_id=cmd_id, action="hold",
                            link_session_id=ch.conn_id, expected_boot_id=node.boot,
                            emergency_seq=1, target_run_id=run)
        msg = Envelope(sender="ground", target=node.name, run_id=run,
                       msg_type="control.emergency", payload=payload.model_dump())
        result = await ch.calls.request(msg, ch, node.config.rpc_timeout_ms)
    else:
        node.cmd_seq += 1
        cmd = Command(context_epoch=node.epoch, cmd_id=cmd_id, cmd_seq=node.cmd_seq, run_id=run,
                      capability="mock.counter", action="count", params={}, timestamp_ms=clock_ms())
        result = await node.request(cmd)
    log.trace("rpc", node.name, cmd_id, result.outcome, (time.monotonic_ns() - start) / 1e6)


async def sample(server, ground, args, log):
    nodes = ground.nodes.values()
    while not all(node.fresh for node in nodes):
        if server.should_exit:
            return
        await asyncio.sleep(0.05)
    await asyncio.sleep(args.warmup)
    log.trace("begin", *ground.nodes)
    start = time.monotonic()
    tick = 0
    async with asyncio.TaskGroup() as tasks:
        while time.monotonic() - start < args.duration and not server.should_exit:
            for node in nodes:
                tasks.create_task(request(node, args.trial_id, log))
            tick += 1
            await asyncio.sleep(start + min(tick / args.cmd_hz, args.duration) - time.monotonic())
    log.trace("end")
    if not server.should_exit:
        await asyncio.gather(*(request(node, args.trial_id, log, emergency=True) for node in nodes))


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--devices", type=Path, required=True)
    parser.add_argument("--ssl-cert")
    parser.add_argument("--ssl-key")
    parser.add_argument("--sndbuf", type=int)
    parser.add_argument("--cmd-hz", type=float, default=10)
    parser.add_argument("--stream-hz", type=float, default=20)
    parser.add_argument("--warmup", type=float, default=1)
    parser.add_argument("--duration", type=float, default=10)
    parser.add_argument("--trial-id", required=True)
    parser.add_argument("--out-dir", type=Path, required=True)
    args = parser.parse_args()
    if bool(args.ssl_cert) != bool(args.ssl_key):
        parser.error("--ssl-cert 和 --ssl-key 须同时提供")
    if min(args.duration, args.stream_hz, args.cmd_hz) <= 0 or args.warmup < 0:
        parser.error("采样时长和频率须为正，预热时间须非负")
    devices = json.loads(args.devices.read_text())
    if not isinstance(devices, dict) or not devices or not all(isinstance(t, str) and t for t in devices.values()):
        parser.error("--devices 需要非空的 Agent ID 到 token 的映射")
    log = Journal(args.out_dir, "ground", args.trial_id)
    ground = GroundServer(devices, args.trial_id, make_stream=downlink, on_message=log.message,
                          on_trace=log.trace, config=CommConfig(sndbuf=args.sndbuf, stream_hz=args.stream_hz))
    server = uvicorn.Server(uvicorn.Config(ground.app, host=args.host, port=args.port,
                            ws=MeasuredProtocol, ssl_certfile=args.ssl_cert, ssl_keyfile=args.ssl_key))
    task = asyncio.create_task(server.serve())
    try:
        while not server.started and not task.done():
            await asyncio.sleep(0.05)
        if server.started:
            await sample(server, ground, args, log)
    finally:
        server.should_exit = True
        await task


if __name__ == "__main__":
    asyncio.run(main())
