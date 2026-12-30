"""协同收发共用 M4 的重传、去重与入队确认。"""
import asyncio

from websockets.exceptions import ConnectionClosed

from swarm_comm.delivery import Inbox, PeerSender, receipt
from swarm_comm.rpc import RpcResult
from swarm_common.models import RoutedPeerMessage


class PeerMessage(RoutedPeerMessage):
    msg_id: str


class Comm:
    def __init__(self, sdk):
        self.sdk = sdk
        self.sender = PeerSender(sdk.host, sdk.run_id, sdk.ctx.peers)
        self.inbox = Inbox(capacity=100, window=256)

    async def accept(self, msg):
        if msg.sender != "ground":
            raise ValueError("协同消息必须由 Ground 转发")
        RoutedPeerMessage.model_validate(msg.payload)
        status = self.inbox.accept(msg)
        if msg.payload.get("delivery") == "RELIABLE":
            await self.sdk.ws.send(receipt(msg, status).model_dump_json())

    async def send(self, target, data, *, topic="default", delivery="BEST_EFFORT"):
        if delivery == "BEST_EFFORT":
            self.sdk._check_connection()
            if self.sdk.is_stopping:
                raise asyncio.CancelledError
            return await self.send_packet(self.sender.packet(target, delivery, data, topic))
        ws = self.sdk.ws
        attempted = False

        def current():
            return self.sdk.ws is ws and not self.sdk.is_stopping and ws.close_code is None

        async def deliver():
            nonlocal attempted
            if not current():
                return RpcResult("NOT_SENT")
            packet = self.sender.packet(target, delivery, data, topic)
            # reliable 在首次写入之前不让出事件循环。
            attempted = True
            result, _, _ = await self.sender.reliable(ws, packet, current)
            return result

        if not ws or self.sdk.disconnected or not current():
            return RpcResult("NOT_SENT")
        try:
            result = await self.sdk._wait(deliver())
        except ConnectionError:
            result = None
        return result or RpcResult("TIMEOUT_UNKNOWN" if attempted else "NOT_SENT")

    async def send_packet(self, packet):
        self.sdk._check_connection()
        if self.sdk.is_stopping:
            raise asyncio.CancelledError
        try:
            await self.sdk.ws.send(packet.model_dump_json())
        except ConnectionClosed as exc:
            raise ConnectionError("IPC 已关闭") from exc
        return packet.msg_id

    async def broadcast(self, data, *, topic="default", delivery="BEST_EFFORT"):
        if delivery != "RELIABLE":
            return await self.send("broadcast", data, topic=topic, delivery=delivery)
        # 分别等待各目标，停止时保留已返回的单机结果。
        peers = sorted(self.sender.members)
        results = await asyncio.gather(*(self.send(peer, data, topic=topic, delivery=delivery) for peer in peers))
        return dict(zip(peers, results))

    async def receive_envelope(self, topic=None, timeout=None):
        queue = self.inbox.queue
        self.sdk._check_connection()
        try:
            async with asyncio.timeout(timeout):
                while not self.sdk.is_stopping:
                    msg = queue.take(topic)
                    if msg is not None:
                        return msg
                    await self.sdk._wait(queue.changed.wait())
        except TimeoutError:
            return None
        self.sdk._check_connection()

    async def recv(self, *, topic=None, timeout=None) -> PeerMessage | None:
        msg = await self.receive_envelope(topic, timeout)
        if msg is not None:
            return PeerMessage(msg_id=msg.msg_id, **msg.payload)
