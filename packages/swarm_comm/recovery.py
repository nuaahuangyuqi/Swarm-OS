"""主任务对账和结果交付。每个对象只保留本进程内的通信状态。"""
from time import monotonic


def live_main(state):
    return next((item["run_id"] for item in state.running_instances
                 if item["kind"] == "main_task" and item["status"] in
                 ("STARTING", "RUNNING", "STOPPING")), None)


class GroundRecovery:
    def __init__(self, service_package):
        self.service_package = service_package
        self.run = None
        self.services = {}
        self.cleaning = {}
        self.results = {}

    def update_services(self, name, state):
        self.services.pop(name, None)
        for item in state.running_instances:
            if (item["kind"] == "service" and item["status"] == "RUNNING"
                    and all(item.get(k) == v for k, v in self.service_package.items())):
                self.services[name] = item["run_id"]

    def reconcile(self, name, hello, restarted):
        self.update_services(name, hello)
        previous = hello.active_run_id or live_main(hello)
        if previous and (previous != self.run or restarted or name in self.cleaning):
            self.cleaning[name] = dict(run=previous, ack=False, request=None)
            return "REVOKE_AND_STOP", previous
        if not previous:
            self.cleaning.pop(name, None)
        # 只确认 Agent 已持有的授权，不在重连时签发新授权。
        return "KEEP_AND_SYNC", previous

    def stop(self, name, channel):
        entry = self.cleaning[name]
        # 忽略握手后紧跟的旧快照。下一次周期快照仍有残留才再次请求停止。
        if entry["request"] and monotonic() - entry["sent"] < 0.9:
            return
        run = entry["run"]
        msg = channel.send("run.stop", {"run_id": run, "reason": "RECONCILING",
                                       "force_after_ms": 2000}, run_id=run)
        entry.update(request=msg.msg_id, sent=monotonic())

    def stop_ack(self, name, msg):
        entry = self.cleaning.get(name)
        if (entry and entry["request"] == msg.reply_to and entry["run"] == msg.run_id
                and msg.payload["status"] in ("STOPPED", "NOT_FOUND")):
            entry["ack"] = True

    def sync(self, name, state):
        self.update_services(name, state)
        entry = self.cleaning.get(name)
        if not entry:
            return None
        if state.active_run_id or live_main(state):
            return "residual"
        self.cleaning.pop(name)
        return "ack_and_sync" if entry["ack"] else "sync_only"

    def begin(self, run):
        if self.cleaning or self.run is not None:
            return False
        self.run = run
        self.results.clear()
        return True

    def store(self, name, msg):
        if msg.run_id != self.run or not self.run or msg.payload["host"] != name:
            return "EXPIRED", False
        key = (msg.run_id, name)
        if key in self.results:
            return "STORED", False
        self.results[key] = msg.payload["result"]
        return "STORED", True


class PendingResults:
    """结果独立保留到收到匹配的终止回执，重连后可立即重传。"""
    def __init__(self, host):
        self.host = host
        self.items = {}

    def add(self, run, result):
        self.items.setdefault(run, dict(result=result, sent=0, attempts=0, request=None))

    def flush(self, channel, reconnect=False):
        for run, entry in self.items.items():
            if not reconnect and monotonic() - entry["sent"] < 1:
                continue
            msg = channel.send("run.result", {"host": self.host, "run_id": run,
                                              "result": entry["result"]}, run_id=run)
            entry.update(request=msg.msg_id, sent=monotonic(), attempts=entry["attempts"] + 1)

    def confirm(self, msg):
        entry = self.items.get(msg.run_id)
        if (entry and msg.reply_to == entry["request"] and msg.payload["host"] == self.host
                and msg.payload["run_id"] == msg.run_id
                and msg.payload["status"] in ("STORED", "EXPIRED")):
            del self.items[msg.run_id]
            return entry["attempts"]
        return None
