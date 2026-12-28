"""独立 Mock 算法进程。只通过环境变量获取本机通信身份。"""
import asyncio
import json
import os
import sys
from pathlib import Path

from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

from swarm_common import Envelope
from swarm_comm.delivery import Inbox, PeerSender, receipt
from .traffic import Trace


async def work():
    host, run, role, url, token = [os.environ.pop("SWARM_" + key) for key in
                                   ("HOST", "RUN_ID", "COMPONENT_ROLE", "LOCAL_ENDPOINT", "LOCAL_TOKEN")]
    log = Trace(Path(sys.argv[1]) / f"{host}-worker.jsonl")
    hello = dict(host=host, run=run, role=role, token=token)
    inbox = Inbox()
    sender = PeerSender(host,run,json.loads(os.environ.pop("SWARM_PEERS")))
    jobs = set()
    labels = {}

    async def transmit(p):
        case, target, delivery = p["case"], p["target"], p["delivery"]
        data = dict(case=case)
        def current():
            return ws.close_code is None
        if delivery=="RELIABLE" and target=="broadcast":
            replies = await sender.broadcast(ws,data,p.get("live",sender.members),current)
            log("results",case,{k:r.outcome for k,r in replies.items()})
            return
        packet = sender.packet(target,delivery,data)
        if delivery=="RELIABLE":
            result, _, _ = await sender.reliable(ws,packet,current)
            log("results",case,{target:result.outcome})
        else:
            await ws.send(packet.model_dump_json())

    def sent(msg):
        if msg.payload["delivery"]=="RELIABLE":
            labels[msg.msg_id] = msg.payload["data"]["case"],msg.target
        log("send",msg.payload["data"]["case"],msg.msg_id,msg.target,msg.payload.get("peer_seq"))
    sender.on_packet = sent

    async def forbidden(label, endpoint=url, **changes):
        async with connect(endpoint, proxy=None) as bad:
            await bad.send(json.dumps(dict(hello, **changes)))
            await bad.wait_closed()
            assert bad.close_code == 1008
            log("denied", run, label)

    if role == "agent":
        await forbidden("other_endpoint", os.environ["TEST_OTHER_ENDPOINT"], host="ground")
        await forbidden("missing", token=None)
        await forbidden("host", host="ground")
        await forbidden("run", run=run+"-other")
        await forbidden("role", role="service")
    async with connect(url, proxy=None, compression=None) as ws:
        await ws.send(json.dumps(hello))
        assert await ws.recv() == "READY"
        await forbidden("replay")
        log("ready", run, os.getpid())
        async for raw in ws:
            msg = Envelope.model_validate_json(raw)
            assert msg.run_id == run and msg.target == host
            p = msg.payload
            if msg.msg_type == "test.send":
                task = asyncio.create_task(transmit(p))
                jobs.add(task)
                task.add_done_callback(jobs.discard)
            elif msg.msg_type == "peer.msg":
                status = inbox.accept(msg)
                log("inbox", p["data"]["case"], msg.msg_id, status, p["origin"])
                if p["data"].get("exit_before_ack")==host:
                    os._exit(13)
                if p.get("delivery") == "RELIABLE":
                    await ws.send(receipt(msg, status).model_dump_json())
                if status == "queued":
                    inbox.queue.get_nowait()
            elif msg.msg_type == "peer.ack":
                pending = sender.pending.get(msg.reply_to)
                if pending:
                    meta = labels.pop(msg.reply_to)
                    log("ack",meta[0],msg.reply_to,meta[1],p.get("reason", p["status"]))
                sender.resolve(msg)
            elif msg.msg_type in ("test.publish", "test.subscribe"):
                if msg.msg_type == "test.publish":
                    p["value"] = {"reading": p["value"]}
                kind = msg.msg_type.replace("test.", "capability.")
                await ws.send(Envelope(sender=host, target=host, run_id=run, msg_type=kind,
                                       payload=p).model_dump_json())
            elif msg.msg_type == "capability.data":
                log("data", run, p["tag"], p["value"]["reading"])
            elif msg.msg_type == "event.push":
                log("event", run, p["code"])
            elif msg.msg_type == "test.exit":
                os._exit(12)
            else:
                raise ValueError(msg.msg_type)
    if role == "agent":
        # 原连接已释放，再用相同令牌尝试，排除只因已有连接而被拒绝。
        await asyncio.sleep(0.04)
        await forbidden("replay_closed")


if __name__ == "__main__":
    try:
        asyncio.run(work())
    except ConnectionClosed:
        pass
