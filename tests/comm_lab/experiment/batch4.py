"""第四批联调。每轮用同一组真实连接依次切换任务、路由消息和观察状态。"""
import asyncio
import json
import platform
import sys
import time
from pathlib import Path
from time import monotonic as now

from .mock import A, B, RUN
from .observers import observe
from .recovery import CAPABILITY, SERVICE
from .restart import R2, recorded
from .run import lab, until

C, GROUND = "agt-sim03", "ground"
NAMES = [A, B, C]
BEST, REL = "BEST_EFFORT", "RELIABLE"


def config(run, role):
    service = role == "service"
    cfg = dict(run_id=run, kind="service" if service else "main_task", package_id="pkg.mock.observer",
               version="1.0", manifest_hash="mock-v1", component_hashes={},
               component_role=role, grant_control=not service)
    if role == "agent":
        cfg["inputs"] = dict(peers=[GROUND,A,B])
    if service:
        cfg["capability"] = CAPABILITY
    return cfg


def stop(run):
    return dict(run_id=run, reason="finished", force_after_ms=2000)


async def scheduling(g, directory):
    rec = g.recovery
    a = g.nodes[A]
    primitive = dict(capability="mock.filter", package_id="pkg.mock.filter", version="1.0", enabled=True)
    for enabled in (True, False):
        ack = await rec.call(A, "primitive.activate", dict(primitive, enabled=enabled))
        assert ack["status"] == "ACCEPTED" and ("mock.filter" in a.sync.effective_capabilities) == enabled
    a.control.send("test.in_air", {"value":True})
    assert (await rec.call(A,"primitive.activate",primitive))["error_code"] == 5001
    a.control.send("test.in_air", {"value":False})

    rec.phase(R2, "STARTING")
    assert (await rec.call(A,"run.start",config(R2,None)))["status"] == "READY"
    rec.phase(R2, "RUNNING")
    await until(lambda: a.sync.active_run_id == R2)
    assert not a.sync.running_instances
    assert not recorded(directory,A+"-ipc","spawn")
    assert (await rec.call(A,"primitive.activate",primitive))["error_code"] == 5001
    assert (await rec.call(A,"run.stop",stop(R2)))["status"] == "STOPPED"
    assert (await rec.call(A,"run.stop",stop(R2)))["status"] == "NOT_FOUND"
    rec.phase(R2, "STOPPED")
    await until(lambda: a.sync.active_run_id is None)
    assert rec.store.current_main_run["run_id"] == R2

    rec.phase(RUN,"STARTING")
    await rec.processes.start(RUN, GROUND, [GROUND,A,B])
    rec.running.add(GROUND)
    for host, role in [(A,"agent"), (B,"agent"), (C,None)]:
        cfg = config(RUN, role)
        for _ in range(2):
            assert (await rec.call(host,"run.start",cfg))["status"] == "READY"
        await until(lambda: g.nodes[host].sync.active_run_id == RUN)
        assert g.nodes[host].epoch == (4 if host==A else 2)
        assert len(g.nodes[host].sync.running_instances) == int(role is not None)
    rec.phase(RUN,"RUNNING")
    assert rec.running == {GROUND,A,B}
    assert (await rec.call(A,"run.start",dict(config(RUN,"agent"),version="2.0")))["error_code"] == 1001
    service = config(SERVICE,"service")
    assert (await rec.call(A,"run.start",dict(service,grant_control=True)))["status"] == "REJECTED"
    for _ in range(2):
        assert (await rec.call(A,"run.start",service))["status"] == "READY"
    await until(lambda: CAPABILITY in a.sync.effective_capabilities and SERVICE in rec.store.active_services)
    assert a.epoch == 4 and a.sync.active_run_id == RUN
    assert set(rec.store.active_services) == {SERVICE}
    for seq in (1, 2):
        a.control.send("test.stale", {"seq":seq}, run_id=RUN)
    await until(lambda: rec.stale == 2)
    assert rec.instances[RUN,A]["status"] == "RUNNING"
    pids = {}
    for host, expected in ((A,2),(B,1),(C,0),(GROUND,1)):
        rows = recorded(directory,host+"-ipc","spawn")
        assert len(rows) == expected
        await until(lambda: len(recorded(directory,host+"-worker","ready")) == expected)
        pids[host] = [row[-1] for row in rows]
        assert pids[host] == [r[-1] for r in recorded(directory,host+"-worker","ready")]
    for host in (A,B):
        denied = [r[-1] for r in recorded(directory,host+"-worker","denied") if r[2] == RUN]
        assert denied == ["other_endpoint","missing","host","run","role","replay"]
    return dict(processes=pids, stale_ignored=rec.stale, conflicting_start=1001,
                primitive_refused=["in_air","busy"], ipc_rejections=sum(
                len(recorded(directory,h+"-ipc","denied")) for h in (A,B,GROUND)))


async def peers(g, directory):
    rec = g.recovery
    def logs(name, key):
        return recorded(directory,name+"-worker",key)

    cases = [
        ("down",GROUND,A,REL,[A]), ("up",A,GROUND,REL,[GROUND]),
        ("ab",A,B,REL,[B]), ("ba",B,A,BEST,[A]),
        ("stream_up",B,GROUND,BEST,[GROUND]), ("stream_down",GROUND,B,BEST,[B]),
        ("broadcast",A,"broadcast",BEST,[GROUND,B]),
        ("fanout",GROUND,"broadcast",REL,[A,B]),
        ("no_instance",B,C,REL,[]),
        ("invalid",A,"agt-unknown",REL,[]),
    ]
    results = {}
    for case, source, target, kind, dest in cases:
        p = dict(case=case, target=target, delivery=kind)
        if source == GROUND:
            await rec.dispatch(p)
        else:
            g.nodes[source].control.send("test.send",p,run_id=RUN)
        if kind == REL:
            await until(lambda: any(r[2]==case for r in logs(source,"results")), 1.5)
            outcome = next(r[3] for r in logs(source,"results") if r[2]==case)
            assert outcome == ({k:"ACCEPTED" for k in dest} if dest else {target:"REJECTED"})
        else:
            await until(lambda: all(any(r[2]==case for r in logs(k,"inbox")) for k in dest))
        results[case] = dict(receivers=dest, delivery=kind)
    g.nodes[A].control.send("test.cross_run",dict(target=B),run_id=R2)
    await until(lambda: g.router.counts["unauthorized"] == 1)
    await asyncio.sleep(0.15)
    assert not g.router.receipts and not g.router.expiry
    assert sum(len(logs(k,"inbox")) for k in [GROUND,*NAMES]) == sum(len(row[-1]) for row in cases)
    for case,source,target,kind,dest in cases:
        sent = [r for r in logs(source,"send") if r[2]==case]
        if case == "fanout":
            assert {r[4] for r in sent} == {A,B} and len({r[3] for r in sent}) == 2
        else:
            assert len(sent)==1
        mids = {r[3] for r in sent}
        targets = [t for _,t,mid,_ in g.router.forwarded if mid in mids]
        assert sorted(targets) == sorted(dest)
        for host in [GROUND,*NAMES]:
            rows = [r for r in logs(host,"inbox") if r[2]==case]
            assert len(rows) == int(host in dest)
            if rows:
                row = rows[0]
                assert row[3] in mids and row[4:] == ["queued",source]
                if kind == REL:
                    assert any(z[3]==row[3] and z[4]==host and z[0]>row[0] for z in logs(source,"ack"))
    return dict(cases=results, counters=dict(g.router.counts), pending=len(g.router.receipts))


async def observation(g, directory):
    a = g.nodes[A]
    local = A+"-ipc"
    worker = A+"-worker"
    for value in (10,20):
        a.control.send("test.publish",dict(tag=CAPABILITY,value=value),run_id=SERVICE)
    await until(lambda: len(recorded(directory,local,"publish")) == 2)
    a.control.send("test.subscribe",dict(tag=CAPABILITY),run_id=RUN)
    await until(lambda: recorded(directory,worker,"data"))
    a.control.send("test.publish",dict(tag=CAPABILITY,value=30),run_id=SERVICE)
    await until(lambda: len(recorded(directory,worker,"data")) == 2)
    a.control.send("test.exit",{},run_id=SERVICE)
    await until(lambda: recorded(directory,worker,"event") and CAPABILITY not in a.sync.effective_capabilities)
    assert recorded(directory,worker,"event")[-1][3]=="CAPABILITY_LOST"
    assert a.sync.active_run_id == RUN and not g.recovery.store.active_services
    assert g.recovery.instances[SERVICE,A]["status"]=="FAILED"
    a.control.send("test.subscribe",dict(tag=CAPABILITY),run_id=RUN)
    await until(lambda: len(recorded(directory,local,"subscribe")) == 2)
    assert recorded(directory,local,"subscribe")[-1][-1] is False
    assert (await g.recovery.call(A,"run.stop",stop(SERVICE)))["status"]=="NOT_FOUND"
    assert recorded(directory,local,"exit")[-1][-1] == 12
    values = [r[4] for r in recorded(directory,worker,"data")]
    assert values == [20,30]
    return dict(published=[10,20,30], received=values, cache_cleared=True, service_exit=12)


async def finish(g, directory):
    rec = g.recovery
    for name in NAMES:
        assert (await rec.call(name,"run.stop",stop(RUN)))["status"] == "STOPPED"
    await until(lambda: not (rec.running - {GROUND}) and all(n.sync.active_run_id is None for n in g.nodes.values()))
    await rec.processes.stop(RUN)
    rec.phase(RUN,"STOPPED")
    assert not rec.running and not rec.pending
    for name in (A,B):
        replay = recorded(directory,name+"-worker","denied")[-1]
        assert replay[3] == "replay_closed" and replay[0] > recorded(directory,name+"-ipc","unbound")[-1][0]
        assert recorded(directory,name+"-ipc","exit")[-1][-1] == 0
    g.nodes[A].control.send("test.cross_run",dict(target=B),run_id=RUN)
    await until(lambda: g.router.counts["unauthorized"] == 2)
    assert rec.store.current_main_run["status"] == "STOPPED"
    assert all(n.online and n.sync.active_run_id is None and not n.sync.running_instances
               and n.connections == n.streams == 1 for n in g.nodes.values())


async def run(trials):
    root = Path("results")/(time.strftime("%Y%m%d-%H%M%S")+"-batch4")
    print(root, flush=True)
    report = dict(machine=platform.platform(), python=sys.version.split()[0], trials=[])
    for index in range(1,trials+1):
        directory = root/str(index)
        data = {}
        start = now()
        async with asyncio.timeout(75), lab(directory,NAMES,interfaces=True) as g:
            for test in (scheduling,peers):
                data[test.__name__] = await test(g,directory)
                print("PASS", index, test.__name__, data[test.__name__], flush=True)
            data["observation"], data["ui"] = await observe(g,directory,observation)
            print("PASS",index,"observation",data["observation"],flush=True)
            print("PASS",index,"ui",data["ui"],flush=True)
            await finish(g,directory)
            data["cleanup"] = dict(replay_after_close=2, inactive_rejected=1, active_workers=0)
            print("PASS",index,"cleanup",data["cleanup"],flush=True)
        data["seconds"] = round(now()-start,3)
        report["trials"].append(data)
        (root/"summary.json").write_text(json.dumps(report,indent=2))
