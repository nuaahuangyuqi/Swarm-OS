"""主任务对账和结果交付。每个对象只保留本进程内的通信状态。"""
from time import monotonic


def live_main(state):
    return next((item["run_id"] for item in state.running_instances
                 if item["kind"] == "main_task" and item["status"] in
                 ("STARTING", "RUNNING", "STOPPING")), None)


class GroundRecovery:
    def __init__(self, service_package=None, *, service_packages=None):
        rules = service_packages if service_packages is not None else service_package
        if isinstance(rules, dict):
            rules = [rules]
        self.service_packages = rules or []
        self.service_instances = {}
        self.run = None
        self.services = {}
        self.cleaning = {}
        self.results = {}

    def matches_service(self, item):
        rules = self.service_packages
        if callable(rules):
            return rules(item)
        return any(all(item.get(k) == v for k, v in rule.items()) for rule in rules)

    def update_services(self, name, state):
        for key in list(self.service_instances):
            if key[0] == name:
                del self.service_instances[key]
        runs = []
        for item in state.running_instances:
            if (item["kind"] == "service" and item["status"] == "RUNNING"
                    and self.matches_service(item)):
                self.service_instances[name, item["run_id"]] = item
                runs.append(item["run_id"])
        # 兼容单服务调用方的按设备视图。
        self.services.pop(name, None)
        if runs:
            self.services[name] = runs[0] if len(runs) == 1 else runs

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
        self.items.setdefault(run, dict(result=result, sent=0, attempts=0, requests=set()))

    def flush(self, channel, reconnect=False):
        for run, entry in self.items.items():
            if not reconnect and monotonic() - entry["sent"] < 1:
                continue
            msg = channel.send("run.result", {"host": self.host, "run_id": run,
                                              "result": entry["result"]}, run_id=run)
            entry["requests"].add(msg.msg_id)
            entry.update(sent=monotonic(), attempts=entry["attempts"] + 1)

    def confirm(self, msg):
        entry = self.items.get(msg.run_id)
        if (entry and msg.reply_to in entry["requests"] and msg.payload["host"] == self.host
                and msg.payload["run_id"] == msg.run_id
                and msg.payload["status"] in ("STORED", "EXPIRED")):
            del self.items[msg.run_id]
            return entry["attempts"]
        return None
