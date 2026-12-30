"""对接 GroundServer 的业务回调。请求按连接、消息 ID、类型和 Run 配对。"""
import asyncio
import time
from collections import Counter
from contextlib import suppress

from fastapi import WebSocketDisconnect
from swarm_common import Command, Emergency, Envelope, uid
from swarm_comm.recovery import GroundRecovery, live_main
from swarm_comm.transport import noop
from swarm_common.models import ControlStatus, InstanceProgress
from swarm_comm.rpc import RpcResult

from .preflight import GroundError


def now_ms():
    return time.time_ns() // 1_000_000


class GroundLink:
    def __init__(self, server, registry, store):
        self.manual = None
        self.server = server
        self.nodes = server.nodes
        self.metadata = {}
        self.trace = next((node.trace for node in self.nodes.values()), noop)
        self.store = store
        self.state = GroundRecovery(service_packages=registry.valid_service)
        self.pending = {}
        self.hello_instances = {}
        self.installed = {}
        self.identity = {}
        self.last_seen = {}
        self.emergency_seq = Counter()
        self.emergencies = {}
        self.cmd_seq = Counter()
        self.scheduler = None
        self.server.on_event = self.on_event

    def on_event(self, event):
        if event["code"] == "AGENT_OFFLINE":
            self.fail_offline(event["source"])
        self.store.event(event)

    def fail_offline(self, name):
        # 同名节点可能已重连，只唤醒旧通道的请求。
        for channel, request, future in self.pending.values():
            if request.target == name and channel.closed and not future.done():
                future.set_exception(GroundError(2001, "Agent 离线", agent_id=name))

    def clear_sequences(self, *, run_id=None, agent_id=None):
        for key in list(self.cmd_seq):
            if key[0] == run_id or key[2] == agent_id:
                del self.cmd_seq[key]

    def register(self, name, token, metadata):
        if name in self.nodes:
            raise GroundError(None, "代理 ID 已登记", reason="DEVICE_EXISTS", agent_id=name)
        node = self.server.session_class(name, token, self.server.config)
        node.trace = self.trace
        self.nodes[name] = node
        self.metadata[name] = metadata

    async def disconnect(self, node, *, remove=False, reason=""):
        # 首次 await 前解除旧通道引用，避免重连覆盖或旧回调写入新会话。
        channels = [ch for ch in (node.control, node.stream) if ch and not ch.closed]
        node.control = node.stream = None
        if channels:
            self.store.event(dict(code="AGENT_OFFLINE", source=node.name, title="代理连接已断开", reason=reason))
        for ch in channels:
            ch.close()
        self.fail_offline(node.name)
        if remove:
            self.clear_sequences(agent_id=node.name)
            name = node.name
            for cache in (self.nodes, self.installed, self.identity, self.last_seen, self.metadata,
                          self.emergency_seq, self.state.services):
                cache.pop(name, None)
            for key in list(self.state.service_instances):
                if key[0] == name:
                    del self.state.service_instances[key]
        for ch in channels:
            with suppress(WebSocketDisconnect, OSError):
                await ch.socket.close(1000)

    def views(self):
        result = {}
        for name, node in self.nodes.items():
            state = node.sync.model_dump() if node.sync else dict(
                active_run_id=None, control_state="IDLE", running_instances=[],
                effective_capabilities=[], device_connected=False)
            identity = self.metadata.get(name, {}) | self.identity.get(name, {})
            result[name] = dict(state, **identity, agent_id=name, context_epoch=node.epoch,
                                agent_online=node.online, telemetry=node.latest,
                                telemetry_freshness="FRESH" if node.fresh else "STALE",
                                reconciling=name in self.state.cleaning, conflict=node.conflict,
                                installed_packages=self.installed.get(name, []),
                                rtt_ms=node.control.last_rtt_ms if node.online else None)
        return result

    def recovery_snapshot(self, name, state):
        # 实例快照不携带摘要。只关联当前连接握手上报的同包同版本。
        installed = {(p["package_id"], p["version"]): p for p in self.installed.get(name, [])}
        instances = []
        for item in state.running_instances:
            if item["kind"] == "service":
                package = installed.get((item["package_id"], item["version"]))
                if not package or package["kind"] != "service":
                    continue
                run = self.scheduler.active_services.get(item["run_id"])
                if run and (run.package_id != package["package_id"]
                            or run.component_hashes.get("agent") != package["component_hashes"].get("agent")):
                    continue
                item = {**item, **package}
            instances.append(item)
        return state.model_copy(update={"running_instances": instances})

    def hello(self, node, hello, restarted):
        self.installed[node.name] = hello.model_dump(include={"installed_packages"})["installed_packages"]
        self.identity[node.name] = hello.model_dump(include={"device_id", "device_type", "adapter_type", "source_type",
                                                          "hardware_capabilities", "agent_boot_id"})
        self.last_seen[node.name] = time.monotonic()
        # 新连接必须重新收到状态和有效遥测，不能沿用上一连接的就绪判据。
        node.sync = None
        node.last_sample = 0
        pending = self.state.cleaning.get(node.name)
        action, expected = self.state.reconcile(node.name, self.recovery_snapshot(node.name, hello), restarted)
        if pending and node.name not in self.state.cleaning:
            self.state.cleaning[node.name] = pending
        self.scheduler.recover_services(node.name)
        self.hello_instances[node.name] = hello.running_instances
        self.scheduler.check_services(node.name, reconnect=True)
        return action, expected

    def stop_orphans(self, channel, instances):
        for item in instances:
            key = item["run_id"]
            if item["kind"] == "service" and key in self.scheduler.ended_services:
                channel.send("run.stop", dict(run_id=key, reason="service ended", force_after_ms=2000), run_id=key)

    def connected(self, node, channel):
        self.fail_offline(node.name)
        self.stop_orphans(channel, self.hello_instances.pop(node.name, ()))
        if node.name in self.state.cleaning:
            self.state.stop(node.name, channel)

    def sync(self, node, channel, state):
        name = node.name
        previous = state.active_run_id or live_main(state)
        if previous and previous != self.state.run and name not in self.state.cleaning:
            self.state.cleaning[name] = dict(run=previous, request=None, ack=False)
        outcome = self.state.sync(name, self.recovery_snapshot(name, state))
        if outcome == "residual":
            self.state.stop(name, channel)
        self.stop_orphans(channel, state.running_instances)
        self.scheduler.recover_services(name)
        self.scheduler.observe(node, state)

    def reconcile(self, run):
        self.state.run = None
        for name in run.participants:
            node = self.nodes.get(name)
            self.state.cleaning[name] = dict(run=run.run_id, request=None, ack=False)
            if node and node.control and not node.control.closed:
                self.state.stop(name, node.control)

    async def receive(self, node, channel, msg):
        name = node.name
        if msg.msg_type == "run.stop_ack":
            self.state.stop_ack(name, msg)
        if msg.msg_type == "control.status":
            run = self.scheduler.find(msg.run_id)
            status = ControlStatus.model_validate(msg.payload)
            if (run and name in run.participants and msg.sender == name and msg.target == "ground"
                    and status.run_id == run.run_id):
                if self.manual:
                    self.manual.status(status)
                await self.scheduler.local.deliver(msg)
        elif msg.msg_type == "instance.status":
            self.scheduler.instance(name, msg)
        elif msg.msg_type == "instance.progress":
            progress = InstanceProgress.model_validate(msg.payload)
            if msg.run_id == progress.run_id:
                self.scheduler.record_progress(name, progress)
        elif msg.msg_type == "event.report":
            self.store.event(dict(msg.payload, source=name))
        elif msg.msg_type == "run.result":
            status = self.scheduler.record(name, msg)
            channel.send("run.result_ack", dict(run_id=msg.run_id, host=name, status=status),
                         run_id=msg.run_id, reply_to=msg.msg_id)
        elif (msg.msg_type in ("run.start_ack", "run.activate_ack") and msg.reply_to not in self.pending
              and msg.payload.get("status") in ("READY", "ACTIVATED")
              and msg.run_id != self.state.run and msg.run_id not in self.scheduler.active_services):
            # 迟到的成功回执只触发原 run 的幂等清理，不能影响新任务。
            channel.send("run.stop", dict(run_id=msg.run_id, reason="LATE_ACK", force_after_ms=2000),
                         run_id=msg.run_id)
        elif msg.reply_to in self.pending:
            link, request, future = self.pending[msg.reply_to]
            if (channel is link and msg.run_id == request.run_id and not future.done()
                    and msg.msg_type == request.msg_type + "_ack"
                    and msg.payload.get("run_id") == request.run_id):
                if request.msg_type == "primitive.activate" and msg.payload["status"] == "ACCEPTED":
                    if node.sync:
                        node.sync.effective_capabilities = msg.payload["effective_capabilities"]
                    for package in self.installed[name]:
                        if package["package_id"] == request.payload["package_id"]:
                            package["active_as_primitive"] = request.payload["enabled"]
                            break
                future.set_result(msg.payload)

    async def rpc(self, name, kind, /, run_id=None, **payload):
        node = self.nodes.get(name)
        if not node or not node.online or node.control.closed:
            raise GroundError(2001, "Agent 离线", agent_id=name)
        if run_id:
            payload["run_id"] = run_id
        channel = node.control
        msg = channel.send(kind, payload, run_id=run_id)
        future = asyncio.get_running_loop().create_future()
        self.pending[msg.msg_id] = channel, msg, future
        timeout = {"run.start": 5, "run.activate": 3, "run.stop": 3.5}.get(kind, 1.5)
        try:
            return await asyncio.wait_for(future, timeout)
        except TimeoutError as exc:
            raise GroundError(5003, f"{kind} 超时", agent_id=name) from exc
        finally:
            del self.pending[msg.msg_id]

    def authorized(self, name, run, *, require_online=True):
        node = self.nodes.get(name)
        if run and run.status == "STARTING":
            raise GroundError(5002, "主任务尚未放行")
        if (not run or run is not self.scheduler.current_main_run or run.run_id != self.state.run
                or run.status != "RUNNING" or name not in run.participants or node is None
                or name in self.state.cleaning or node.conflict or node.epoch != self.scheduler.epochs.get(name)
                or (require_online and (not node.online or node.control.closed))):
            raise GroundError(6001, "当前设备未获本任务授权")
        return node

    def stream(self, name, run, data):
        node = self.authorized(name, run)
        if not node.stream or node.stream.closed or not node.control.last_peer_ping:
            return False
        node.down_seq += 1
        frame = data.model_dump()
        frame.update(context_epoch=node.epoch, seq=node.down_seq, timestamp_ms=now_ms())
        self.server.stamp(node, frame, node.control, time.monotonic())
        node.stream.send("control.stream", frame, run_id=run.run_id)
        return True

    async def command(self, name, run, capability, action, params, ttl_ms=1000, cmd_id=None):
        node = self.authorized(name, run, require_online=False)
        if not node.online or node.control.closed:
            return RpcResult("NOT_SENT")
        scope = run.run_id, "ground", name
        self.cmd_seq[scope] += 1
        cmd = Command(cmd_id=cmd_id or uid("cmd"), cmd_seq=self.cmd_seq[scope], run_id=run.run_id,
                      context_epoch=node.epoch, timestamp_ms=now_ms(), ttl_ms=ttl_ms,
                      capability=capability, action=action, params=params)
        return await node.request(cmd)

    async def emergency(self, name, scope, action, target_run_id=None, reason=None):
        started = time.monotonic()
        node = self.nodes.get(name)
        run = self.scheduler.current_main_run
        involved = (run is not None and run.status in ("STARTING", "RUNNING", "STOPPING")
                    and name in run.participants)
        if scope == "TASK" and (not involved or target_run_id != run.run_id):
            raise GroundError(6001, "急停任务不匹配")

        cmd_id = uid("cmd")

        def record(outcome):
            self.store.event(dict(code="EMERGENCY_DECISION", timestamp_ms=now_ms(), agent_id=name,
                                  run_id=run.run_id if involved else None, cmd_id=cmd_id, scope=scope,
                                  outcome=outcome, decision_ms=(time.monotonic() - started) * 1000))

        if not node or not node.online or node.control.closed or node.conflict:
            if involved:
                self.scheduler.finish(run, "STOPPED", reason or "emergency_offline")
            record("NOT_SENT")
            return dict(agent_id=name, cmd_id=cmd_id, outcome="NOT_SENT", error_code=2001, message="急停未发送")
        ch = node.control
        self.emergency_seq[name] += 1
        target = target_run_id if scope == "TASK" else None
        body = Emergency(scope=scope, action=action, target_run_id=target, cmd_id=cmd_id, reason=reason,
                         link_session_id=ch.conn_id, expected_boot_id=node.boot,
                         context_epoch=node.epoch, emergency_seq=self.emergency_seq[name])
        msg = Envelope(sender="ground", target=name, run_id=target,
                       msg_type="control.emergency", payload=body.model_dump())
        # P0 先发，避免普通 stop 抢先改变授权版本。等待期间禁止启动提交和 P3 抢占。
        # 同一任务多机急停共享停机判据，回执仍逐机返回。最后一机明确拒执前不可恢复运行。
        if involved and run.status in ("STARTING", "RUNNING"):
            self.emergencies[run.run_id] = dict(pending=set(), stop=run.status == "STARTING", done=asyncio.Event())
            run.status = "STOPPING"
            self.scheduler.event(run)
        group = self.emergencies.get(run.run_id) if involved else None
        if group:
            group["pending"].add(cmd_id)
        reply = None
        try:
            reply = await ch.calls.request(msg, ch, node.config.rpc_timeout_ms)
        finally:
            if group:
                group["pending"].remove(cmd_id)
                if reply is None or reply.outcome in ("ACCEPTED", "TIMEOUT_UNKNOWN", "NOT_SENT") or reply.error_code == 2003:
                    group["stop"] = True
                if not group["pending"]:
                    del self.emergencies[run.run_id]
                    try:
                        if group["stop"]:
                            self.scheduler.finish(run, "STOPPED")
                        elif run.status == "STOPPING" and run.run_id not in self.scheduler.stopping:
                            run.status = "RUNNING"
                            self.scheduler.event(run)
                    finally:
                        group["done"].set()
        record(reply.outcome)
        message = reply.message
        if reply.outcome == "TIMEOUT_UNKNOWN":
            message = "急停结果未知，请立即核对设备遥测"
            self.store.event(dict(code="EMERGENCY_TIMEOUT", severity="CRITICAL", agent_id=name,
                                  timestamp_ms=now_ms(), message=message, cmd_id=cmd_id))
        return dict(agent_id=name, cmd_id=cmd_id, outcome=reply.outcome, error_code=reply.error_code,
                    message=message or (reply.ack.reason if reply.ack else None) or reply.outcome)
