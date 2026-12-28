"""M4 本机实验入口。每轮独立启动，正常负载与故障场景分开采样。"""
import argparse
import asyncio
import json
import math
import multiprocessing
import os
import platform
import secrets
import socket
import subprocess
import sys
import time
from collections import Counter
from contextlib import asynccontextmanager, AsyncExitStack
from pathlib import Path

import uvicorn

from swarm_comm.config import CommConfig
from .agent import Agent
from .ground import Ground
from .mock import A, B, RUN

now = time.monotonic
SPAWN = multiprocessing.get_context("spawn")


async def until(condition, timeout=5):
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


def stats(values):
    vals = sorted(values)
    result = {"n": len(vals), "max_ms": round(vals[-1], 3)}
    if len(vals) >= 100:
        for p in (50, 95, 99):
            result[f"p{p}_ms"] = round(vals[math.ceil(p * len(vals) / 100) - 1], 3)
    return result


def counts(directory, name):
    with (directory / f"{name}.csv").open() as file:
        return Counter(row[2] for line in file if (row := line.strip().split(","))[1] == "count")


def memory(pids):
    output = subprocess.check_output(["ps", "-o", "pid=,rss=", "-p", ",".join(map(str, pids))],
                                     text=True)
    usage = {int(pid): round(int(kb) / 1024, 1) for pid, kb in
             (line.split() for line in output.splitlines())}
    return [usage[pid] for pid in pids]


def run_agent(metrics, *args):
    # 从接收端进程读取实际计数，不占用线上事件协议。
    agent = Agent(*args)

    def record(frame):
        metrics[0] = frame.seq
        metrics[1] = agent.control.pongs

    agent.on_stream = record
    asyncio.run(agent.run())


def launch(url, node, directory):
    node.freeze = SPAWN.Event()
    node.metrics = SPAWN.Array("q", 2)
    node.process = SPAWN.Process(target=run_agent, args=(
        node.metrics, url, node.name, node.token, directory, node.freeze, getattr(node, "probe", None), getattr(node, "recovery_options", None)))
    node.process.start()


def service_options():
    return dict(port=SPAWN.Value("i", 0), key=secrets.token_hex(16), periodic_only=SPAWN.Event())


@asynccontextmanager
async def lab(directory, names, relay=None, pressure=False, recovery=False, interfaces=False, sndbuf=None):
    if interfaces:
        pressure = recovery = True
    directory.mkdir(parents=True)
    ground = Ground(names, directory)
    async with AsyncExitStack() as stack:
        sock = stack.enter_context(socket.socket())
        sock.bind(("127.0.0.1", 0))
        ground.url = f"ws://127.0.0.1:{sock.getsockname()[1]}"
        protocol = "websockets-sansio"
        if recovery:
            from .recovery import RecoveryExperiment
            if not interfaces:
                ground.recovery = RecoveryExperiment(ground, directory)
            for node in ground.nodes.values():
                node.recovery_options = service_options()
                node.recovery_options["interfaces"] = interfaces
        if pressure:
            from swarm_comm.transport import MeasuredProtocol
            from .traffic import Trace
            from swarm_comm.route import Router
            protocol = MeasuredProtocol
            ground.router = Router(ground.nodes, RUN)
            ground.trace = Trace(directory / "ground.jsonl")
        if interfaces:
            from .interfaces import InterfaceGround
            ground.recovery = InterfaceGround(ground, directory)
            await stack.enter_async_context(ground.recovery.listen())
            for node in ground.nodes.values():
                node.recovery_options["other_endpoint"] = ground.recovery.processes.local.url
        server = uvicorn.Server(uvicorn.Config(ground.app, log_level="warning", ws=protocol,
                                ws_per_message_deflate=not pressure, workers=1, timeout_graceful_shutdown=2))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            await until(lambda: server.started)
            if relay:
                await stack.enter_async_context(relay.start(ground.url))
            for node in ground.nodes.values():
                url = relay.url if relay and node.name == A else ground.url
                if pressure:
                    node.probe = dict(sndbuf=sndbuf, port=SPAWN.Value("i", 0), ipc_key=secrets.token_hex(16),
                                      padding=SPAWN.Value("i", 0), stream_url=(
                                          relay.stream_url if relay and node.name == A else ground.url))
                    node.config = CommConfig(sndbuf=sndbuf)
                    node.trace = Trace(directory / (node.name+"-up.jsonl"))
                launch(url, node, directory)
                await until(lambda: node.fresh and node.control.pongs)
            yield ground
        finally:
            for node in ground.nodes.values():
                if hasattr(node, "process"):
                    if node.process.is_alive():
                        node.process.terminate()
                    node.process.join(2)
                    if node.process.is_alive():
                        node.process.kill()
                        node.process.join()
                    node.process.close()
            server.should_exit = True
            await task
            ground.log.file.close()
            if recovery:
                ground.recovery.trace.file.close()
            if pressure:
                ground.router.close()
                ground.trace.file.close()
                for node in ground.nodes.values():
                    if hasattr(node, "trace"):
                        node.trace.file.close()
    # 断开应用回调对共享对象的引用，避免下一轮创建信号量时才触发上一轮清理。
    for node in ground.nodes.values():
        node.freeze = None
        if pressure:
            node.probe = None
        if recovery:
            node.recovery_options = None


async def baseline(directory, warm, duration, names):
    async with lab(directory, names) as ground:
        nodes = list(ground.nodes.values())
        pids = [os.getpid()] + [n.process.pid for n in nodes]
        expected = {n.name: Counter() for n in nodes}
        latency = {n.name: [] for n in nodes}
        memory_samples = []

        async def call(node, measured):
            cmd = node.command()
            start = now()
            result = await node.request(cmd)
            assert result.outcome == "ACCEPTED", (node.name, cmd.cmd_id, result)
            if measured:
                latency[node.name].append((now() - start) * 1000)
            expected[node.name][cmd.cmd_id] += 1

        async def load(seconds, measured):
            start = now()
            for i in range(seconds * 2):
                await asyncio.gather(*(call(node, measured) for node in nodes))
                if measured and i % 120 == 0:
                    rss = await asyncio.to_thread(memory, pids)
                    memory_samples.append(rss)
                    print(f"{directory.name} {i//2}/{seconds}s RSS MiB {rss}", flush=True)
                await asyncio.sleep(max(0, start + (i + 1) / 2 - now()))

        await load(warm, False)
        for node in nodes:
            node.samples.clear()
        start = now()
        await load(duration, True)
        elapsed = now() - start
        memory_samples.append(await asyncio.to_thread(memory, pids))
        summary = {"seconds": round(elapsed, 3), "warmup": warm, "rss_G_A_B_MiB": memory_samples,
                   "rpc": stats([v for samples in latency.values() for v in samples])}
        for node in nodes:
            intervals = [(t - s) * 1000 for s, t in zip(node.samples, node.samples[1:])]
            channel = node.control
            assert counts(directory, node.name) == expected[node.name]
            assert node.fresh and node.connections == node.streams == 1
            assert node.missing == node.duplicates == node.stream.overwrites == 0
            assert not channel.calls.pending and not channel.calls.mismatch and not channel.calls.late
            assert node.process.is_alive() and node.metrics[0] >= (duration + warm - 1.5) * 19
            assert len(node.samples) >= duration * 19
            assert min(node.metrics[1], channel.pongs) >= (warm + duration) * 1.7 - 2
            summary[node.name] = dict(rpc=stats(latency[node.name]), telemetry=stats(intervals),
                samples=len(node.samples), downstream_seq=node.metrics[0], missed=node.missing,
                pongs=[channel.pongs, node.metrics[1]], executions_including_warmup=sum(expected[node.name].values()),
                max_queue=[channel.max_depth, node.stream.max_depth], pending=len(channel.calls.pending))
        assert summary["rpc"].get("p99_ms", 0) <= 50
        assert all(summary[name]["telemetry"].get("p99_ms", 0) <= 100 for name in names)
        return summary


async def main():
    if not __debug__:
        raise RuntimeError("请开启 Python 断言后运行实验")
    parser = argparse.ArgumentParser(description="all 跑第一批全套；第二批单独选择 e12、e20 或 e21，第三、四批用 batch3、batch4。")
    parser.add_argument("--trials", type=int, default=3, help="第二至四批重复次数")
    parser.add_argument("suite", choices=["batch4", "batch3", "e14", "e15", "e16", "e17", "e22", "e12", "e20", "e21", "order", "smoke", "single", "baseline", "faults", "stability", "all"],
                        default="all", nargs="?")
    args = parser.parse_args()
    suite = args.suite
    if args.trials < 1:
        parser.error("--trials 至少为 1")
    if suite == "batch4":
        from .batch4 import run
        return await run(args.trials)
    if suite in ("batch3", "e14", "e15", "e16", "e17", "e22"):
        from .restart import run
        return await run(suite, args.trials)
    if suite in ("e12", "e20", "e21", "order"):
        from .pressure import run
        return await run(suite, args.trials)
    base = Path("results") / (time.strftime("%Y%m%d-%H%M%S") + "-" + suite)
    base.mkdir(parents=True)
    print(base, flush=True)
    result = {"machine": platform.platform(), "python": sys.version.split()[0]}
    for group in (["single", "baseline", "faults", "stability"] if suite == "all" else [suite]):
        trials = args.trials if group == "faults" else (3 if group in ("single", "baseline") else 1)
        for trial in range(1, trials + 1):
            label = f"{group}-{trial}"
            directory = base / label
            if group == "faults":
                from .faults import faults
                row = await faults(directory)
            else:
                duration = {"single": 60, "baseline": 60, "smoke": 4, "stability": 1800}[group]
                names = [A] if group == "single" else [A, B]
                row = await baseline(directory, 1 if group == "smoke" else 10, duration, names)
            result[label] = row
            (base / "summary.json").write_text(json.dumps(result, ensure_ascii=False, indent=2))
            print("PASS", label, row, flush=True)
