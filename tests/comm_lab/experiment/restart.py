"""第三批实验。测试进程只注入故障、发起任务并核对各进程记录。"""
import asyncio
import json
import os
import platform
import secrets
import socket
import sys
import time
from pathlib import Path
from time import monotonic as now

import uvicorn
from websockets.asyncio.client import connect

from .agent import run_agent
from .ground import Ground
from .mock import A, B, RUN
from .pressure import events
from .recovery import CAPABILITY, SERVICE, RecoveryExperiment
from .run import SPAWN, counts, lab, launch, service_options, until

R2 = "run-20261224-120000-0002"


def kill(proc):
    if proc.is_alive():
        proc.kill()
    proc.join(3)
    assert proc.exitcode is not None


def spawn(target, *args):
    proc = SPAWN.Process(target=target, args=args)
    proc.start()
    return proc


def observe(options):
    async def publish():
        url = f"ws://127.0.0.1:{options['port'].value}"
        async with connect(url, proxy=None) as ws:
            await ws.send(options["key"])
            while True:
                await ws.send("42")
                await asyncio.sleep(0.1)
    asyncio.run(publish())


def recorded(directory, name, event):
    path = directory / f"{name}.jsonl"
    return [row for row in events(path) if row[1] == event] if path.exists() else []


def active(node, run):
    return node.fresh and node.sync.active_run_id == run


def ground_server(directory, port, tokens, restart, pipe):
    """真实 Ground 子进程。父进程只传静态凭据和启动参数，不恢复业务内存。"""
    async def start():
        g = Ground(tokens, directory)
        for name, node in g.nodes.items():
            node.token = tokens[name]
        g.recovery = rec = RecoveryExperiment(g, directory)
        if restart == "lost":
            rec.fault = ("drop_stop_ack", A)
        server = uvicorn.Server(uvicorn.Config(g.app, host="127.0.0.1", port=port, workers=1,
                                  ws="websockets-sansio", log_level="warning"))
        task = asyncio.create_task(server.serve())
        await until(lambda: server.started)
        pipe.send((os.getpid(), g.boot))
        a, b = g.nodes.values()
        if not restart:
            await until(lambda: a.fresh and b.fresh, 10)
            assert rec.begin(RUN)
            await until(lambda: active(a, RUN) and active(b, RUN) and A in rec.state.services, 10)
            pipe.send([a.boot, b.boot, a.session, b.session])
        else:
            await until(lambda: len(rec.state.cleaning) == 2 and a.online and b.online, 8)
            assert not rec.begin(R2)
            await until(lambda: not rec.state.cleaning, 6)
            assert rec.state.services == {A: SERVICE}
            assert all(n.sync.active_run_id is None for n in (a, b))
            assert a.epoch == b.epoch == 3
            assert rec.begin(R2)
            await until(lambda: active(a, R2) and active(b, R2))
            assert a.epoch == b.epoch == 4
            pipe.send([a.boot, b.boot, a.session, b.session])
        await task
    asyncio.run(start())


async def read_pipe(pipe):
    if not await asyncio.to_thread(pipe.poll, 12):
        raise TimeoutError("Ground 未按时完成对账")
    return pipe.recv()


async def cold_start(directory, mode):
    directory.mkdir(parents=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    tokens = {n: secrets.token_hex(16) for n in (A, B)}
    options = {n: service_options() for n in tokens}
    freezes = {n: SPAWN.Event() for n in tokens}
    children = []

    def boot(restart):
        reader, writer = SPAWN.Pipe(duplex=False)
        process = spawn(ground_server, directory, port, tokens, restart, writer)
        writer.close()
        children.append(process)
        return process, reader

    try:
        old, pipe = boot(None)
        old_pid, old_boot = await read_pipe(pipe)
        for name in tokens:
            options[name]["periodic_only"].set()
            children.append(spawn(run_agent, f"ws://127.0.0.1:{port}", name, tokens[name],
                                  directory, freezes[name], None, options[name]))
        await until(lambda: options[A]["port"].value)
        service = spawn(observe, options[A])
        children.append(service)
        original = await read_pipe(pipe)
        pipe.close()
        kill(old)
        start = now()
        new, pipe = boot(mode)
        new_pid, new_boot = await read_pipe(pipe)
        restored = await read_pipe(pipe)
        pipe.close()
        assert old_pid != new_pid and old_boot != new_boot and original == restored
        assert all(p.is_alive() for p in children[1:])
        assert len(recorded(directory, "ground", "blocked")) == 1
        assert len(recorded(directory, "ground", "dropped_stop_ack")) == int(mode=="lost")
        hello = recorded(directory, "ground", "hello")[-2:]
        assert all(r[4:6] == ["REVOKE_AND_STOP", RUN] for r in hello)
        clean = recorded(directory, "ground", "clean")
        paths = {r[2]: r[3] for r in clean}
        assert paths == {A: "sync_only" if mode=="lost" else "ack_and_sync", B: "ack_and_sync"}
        assert all(not r[4] and not any(i["kind"]=="main_task" for i in r[5]) for r in clean)
        assert len(recorded(directory, "ground", "stop_ack")) == (1 if mode=="lost" else 2)
        for name in (A, B):
            assert [r[2] for r in recorded(directory, name, "grant")] == [RUN, R2]
            assert recorded(directory, name, "grant")[-1][0] >= max(r[0] for r in clean)
        return dict(ground_pids=[old_pid,new_pid], boot_ids=[old_boot,new_boot],
                    agents_preserved=True, service_pid=service.pid, blocked=True, paths=paths,
                    clean_ms=round(1000*(max(r[0] for r in clean)-start),2))
    finally:
        for proc in reversed(children):
            kill(proc)


async def e14(directory):
    return {mode: await cold_start(directory/mode, mode) for mode in ("ack","lost")}


async def begin(g):
    assert g.recovery.begin(RUN)
    await until(lambda: all(active(n, RUN) for n in g.nodes.values()))


async def e15(directory):
    async with lab(directory, [A, B], recovery=True) as g:
        a,b = g.nodes.values()
        await begin(g)
        old_boot, old_session, old_link = a.boot, a.session, a.control
        original_b = b.boot, b.session, b.control
        old_pid = a.process.pid
        accepted = []
        done = asyncio.Event()

        async def continuous():
            while not done.is_set():
                cmd = b.command()
                assert (await b.request(cmd)).outcome == "ACCEPTED"
                accepted.append(cmd.cmd_seq)
                await asyncio.sleep(0.05)

        for _ in range(3):
            cmd = a.command()
            assert (await a.request(cmd)).outcome == "ACCEPTED"
        traffic = asyncio.create_task(continuous())
        try:
            first = a.seq
            await old_link.socket.close(1012)
            await until(lambda: a.control is not old_link and active(a, RUN) and a.seq > first)
            assert a.epoch == 2
            assert (a.boot, a.session, a.cmd_seq) == (old_boot, old_session, 3)
            assert (await a.request(cmd)).outcome == "ACCEPTED"
            count_before = len(accepted)
            b_seq = b.seq
            kill(a.process)
            await until(lambda: not a.control)
            launch(g.url, a, directory)
            await until(lambda: a.boot != old_boot and a.fresh and a.session != old_session)
            during = len(accepted) - count_before
            assert during > 0 and old_pid != a.process.pid
            assert a.epoch == 1 and b.epoch == 2
            assert a.cmd_seq == 0 and a.sync.active_run_id is None
            assert (await a.request(cmd)).ack.error_code == 6001
            assert (b.boot, b.session, b.control) == original_b and b.seq > b_seq
        finally:
            done.set()
            await traffic
        assert accepted == list(range(1,len(accepted)+1))
        assert b.missing == b.duplicates == 0
        for name, total in ((A, 3), (B, len(accepted))):
            executions = counts(directory, name)
            assert len(executions) == total and sum(executions.values()) == total
        first_samples = [r[-1] for r in recorded(directory, "ground", "first_sample") if r[2] == A]
        assert first_samples == [1,1]
        return dict(a_pids=[old_pid,a.process.pid], a_boot_ids=[old_boot,a.boot],
                    a_session_ids=[old_session,a.session], first_samples=first_samples,
                    retained_seq=3, reset_seq=a.cmd_seq, old_command=6001, b_requests=len(accepted),
                    b_during_restart=during, b_gaps=b.missing)


async def e16(directory):
    async with lab(directory, [A, B], recovery=True) as g:
        a = g.nodes[A]
        await begin(g)
        service = spawn(observe, a.recovery_options)
        try:
            await until(lambda: A in g.recovery.state.services and CAPABILITY in a.sync.effective_capabilities)
            g.recovery.hold.add(A)
            await a.control.socket.close(1012)
            await until(lambda: not a.control)
            kill(service)
            await until(lambda: recorded(directory, A, "cache_cleared"))
            assert a.control is None and recorded(directory,A,"cache_cleared")[-1][2] is None
            g.recovery.hold.clear()
            await until(lambda: active(a, RUN) and A not in g.recovery.state.services
                        and CAPABILITY not in a.sync.effective_capabilities)
            hello = [r for r in recorded(directory, "ground", "hello") if r[2] == A][-1]
            assert a.epoch == 2
            assert CAPABILITY not in hello[6] and all(i["kind"] != "service" for i in hello[7])
            assert [i["kind"] for i in a.sync.running_instances] == ["main_task"]
            return dict(service_pid=service.pid, cache_cleared=True, after=hello[6],
                        services=g.recovery.state.services, main_preserved=True)
        finally:
            kill(service)


async def result_case(directory, mode):
    async with lab(directory, [A, B], recovery=True) as g:
        a,b = g.nodes.values()
        await begin(g)
        rec = g.recovery
        rec.fault = ("drop_result_ack" if mode=="lost_ack" else "cut_result", A)
        a.control.send("test.finish", {"value":"A-R1"}, run_id=RUN)
        if mode != "lost_ack":
            await until(lambda: A in rec.hold and a.control is None)
            if mode == "replaced":
                b.control.send("run.stop", {"run_id": RUN, "reason":"finished"}, run_id=RUN)
                await until(lambda: b.sync.active_run_id is None)
                rec.state.run = None
                assert rec.begin(R2,[B])
                await until(lambda: active(b,R2))
                b.control.send("test.finish", {"value":"B-R2"}, run_id=R2)
                await until(lambda: recorded(directory,B,"confirmed"))
            rec.hold.clear()
        await until(lambda: recorded(directory,A,"confirmed"))
        ack = recorded(directory,A,"confirmed")[-1]
        status = "EXPIRED" if mode=="replaced" else "STORED"
        assert ack[2:] == [RUN,status,2]
        await asyncio.sleep(1.4)
        rows = recorded(directory,"ground","result")
        a_rows = [r for r in rows if r[2] == A]
        assert len(a_rows) == (2 if mode=="lost_ack" else 1)
        assert sum(r[5] for r in a_rows) == int(mode!="replaced")
        expected = (R2,B) if mode=="replaced" else (RUN,A)
        assert list(rec.state.results) == [expected]
        value = rec.state.results[expected]["summary"]
        assert value == ("B-R2" if mode=="replaced" else "A-R1")
        assert rec.fault is None and len(recorded(directory,A,"confirmed")) == 1
        assert a.epoch == (3 if mode=="replaced" else 2)
        return dict(epoch=a.epoch, ack=status, attempts=ack[-1], writes=sum(r[5] for r in a_rows),
                    retained=value, links=a.connections, retries_after_ack=0)


async def e22(directory):
    return {k: await result_case(directory/k,k) for k in ("same","replaced","lost_ack")}


async def run(suite, trials):
    cases = dict(e14=e14,e15=e15,e16=e16,e22=e22)
    if suite in ("batch3","e17"):
        from .delivery import e17
        cases["e17"] = e17
    root = Path("results")/(time.strftime("%Y%m%d-%H%M%S")+"-"+suite)
    print(root, flush=True)
    report = dict(machine=platform.platform(), python=sys.version.split()[0], trials=[])
    for index in range(1,trials+1):
        data = {}
        report["trials"].append(data)
        for key in (sorted(cases) if suite=="batch3" else [suite]):
            start = now()
            async with asyncio.timeout(45):
                data[key] = await cases[key](root/str(index)/key)
            data[key]["seconds"] = round(now()-start,3)
            (root/"summary.json").write_text(json.dumps(report,indent=2))
            print("PASS", index, key, data[key], flush=True)
