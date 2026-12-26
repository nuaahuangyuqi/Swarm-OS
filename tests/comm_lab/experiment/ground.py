"""本机 Ground 的模拟业务、审计和故障注入。"""
import secrets

from swarm_common import Command, uid
from swarm_comm.channel import now
from swarm_comm.server import GroundServer, NodeSession
from .mock import Audit, clock_ms, stream, RUN
from .traffic import stamp, usable


class Node(NodeSession):
    def __init__(self, name, token, config):
        super().__init__(name, token, config)
        self.samples, self.attempts = [], []
        self.reject_next = 0
        self.delay_next = None

    def sample(self, control, channel, data):
        if self.delay_next is not None:
            self.delay_next.set_result((control, channel, data))
            self.delay_next = None
            return
        if super().sample(control, channel, data):
            self.samples.append(self.last_sample)
            return True

    def command(self, **params):
        self.cmd_seq += 1
        return Command(context_epoch=self.epoch, cmd_id=uid("cmd"), cmd_seq=self.cmd_seq, run_id=RUN,
                       capability="mock.counter", action="count", params=params, timestamp_ms=clock_ms())


class Ground(GroundServer):
    session_class = Node

    def __init__(self, names, directory):
        super().__init__({name: secrets.token_hex(16) for name in names}, RUN,
                         on_message=Audit(directory, "ground"), make_stream=self.downlink)

    @staticmethod
    def downlink(node, run):
        return dict(stream(node.down_seq, node.epoch), run_id=run)

    def available(self, node):
        node.attempts.append(now())
        if node.reject_next:
            node.reject_next -= 1
            return False
        return not self.recovery or node.name not in self.recovery.hold

    def stamp(self, node, data, control, generated):
        stamp(data, control, generated, node.probe["padding"].value if self.router else None)

    def usable(self, node, msg, control):
        if not usable(msg, control, node.trace if self.router else None):
            return False
        if self.recovery and node.session != msg.payload.get("session_id") and node.delay_next is None:
            self.recovery.trace("first_sample", node.name, msg.payload["session_id"], msg.payload["sample_seq"])
        return True
