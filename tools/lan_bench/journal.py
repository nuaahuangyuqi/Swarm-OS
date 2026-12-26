"""两端相同的日志格式。只记录对账字段，不写凭据和业务载荷。"""
import csv
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "packages"))


def clock_ms():
    return time.time_ns() // 1_000_000


class Journal:
    def __init__(self, directory, name, trial):
        directory.mkdir(parents=True, exist_ok=True)
        self.trial = trial
        self.events = (directory / f"{name}.jsonl").open("x", buffering=1)
        self.frames = (directory / f"{name}.csv").open("x", buffering=1)
        self.writer = csv.writer(self.frames)
        self.writer.writerow(["trial", "mono_ns", "stage", "sender", "target", "kind",
                              "msg_id", "reply_to", "cmd_id", "session_id", "sample_seq", "status"])
        self.trace("start", name)

    def message(self, stage, msg):
        if stage not in ("write", "receive") or msg.msg_type not in (
                "control.discrete", "control.ack", "control.emergency",
                "control.emergency_ack", "agent.telemetry", "control.stream"):
            return
        data = msg.payload
        self.writer.writerow([self.trial, time.monotonic_ns(), stage, msg.sender, msg.target,
                              msg.msg_type, msg.msg_id, msg.reply_to, data.get("cmd_id"),
                              data.get("session_id"), data.get("sample_seq"), data.get("status")])

    def trace(self, event, *values):
        if event == "socket":
            side, nodelay, size = values
            print(f"{side} TCP_NODELAY={nodelay} SO_SNDBUF={size}", flush=True)
        if event == "freshness":
            if values[1]:
                return
            event = "blocked"
        print(json.dumps(dict(trial=self.trial, mono_ns=time.monotonic_ns(),
                              event=event, values=values)), file=self.events)
