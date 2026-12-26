"""按线协议标识对账。所有时间差都来自 Ground 本机。"""
import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from pathlib import Path


def stats(values, percentiles):
    if not values:
        return {}
    values = sorted(values)
    return {f"P{p}" if p < 100 else "Max": round(values[math.ceil(p * len(values) / 100) - 1], 3)
            for p in percentiles}


def difference(left, right):
    return sum((left - right).values()) + sum((right - left).values())


def verify(directory):
    def events(host):
        with (directory / f"{host}.jsonl").open() as file:
            return [json.loads(line) for line in file]

    ground = events("ground")
    begin, = [e for e in ground if e["event"] == "begin"]
    end, = [e for e in ground if e["event"] == "end"]
    trial = begin["trial"]
    agents = begin["values"]
    sent, received = Counter(), Counter()
    executed, expected = Counter(), Counter()
    requests, replies, outcomes = Counter(), Counter(), Counter()
    telemetry, message_ids = Counter(), Counter()
    times = defaultdict(list)
    blocked = reconnects = mismatches = timeouts = 0
    latency = []
    fields = ("sender", "target", "kind", "msg_id", "reply_to", "cmd_id", "session_id", "sample_seq", "status")

    for host in ["ground", *agents]:
        connections = Counter()
        for event in ground if host == "ground" else events(host):
            kind, data = event["event"], event["values"]
            mismatches += event["trial"] != trial
            if kind == "start":
                mismatches += data != [host]
            elif kind == "socket":
                connections[data[0]] += 1
            elif kind == "blocked":
                blocked += 1
            elif kind in ("count", "emergency"):
                executed[host, data[0], kind] += 1
            elif kind == "rpc":
                target, cmd, status, elapsed = data
                outcomes[target, cmd, status] += 1
                timeouts += status == "TIMEOUT_UNKNOWN"
                if status in ("ACCEPTED", "REJECTED"):
                    latency.append(elapsed)
        if host != "ground":
            reconnects += sum(max(0, n - 1) for n in connections.values())

        with (directory / f"{host}.csv").open(newline="") as file:
            for row in csv.DictReader(file):
                key = tuple(row[k] for k in fields)
                src, dst, kind, mid, reply, cmd, session, seq, status = key
                writing = row["stage"] == "write"
                mismatches += row["trial"] != trial or (src if writing else dst) != host
                if writing:
                    sent[key] += 1
                    message_ids[mid] += 1
                else:
                    received[key] += 1
                if host != "ground":
                    continue
                if kind == "agent.telemetry":
                    telemetry[src, session, seq] += 1
                    t = int(row["mono_ns"])
                    if begin["mono_ns"] <= t <= end["mono_ns"]:
                        times[src].append(t)
                elif kind in ("control.discrete", "control.emergency"):
                    emergency = kind == "control.emergency"
                    ack = "control.emergency_ack" if emergency else "control.ack"
                    requests[dst, cmd, mid, ack] += 1
                    expected[dst, cmd, "emergency" if emergency else "count"] += 1
                elif kind in ("control.ack", "control.emergency_ack"):
                    replies[src, cmd, reply, kind] += 1
                    outcomes[src, cmd, status] -= 1

    mismatches += difference(sent, received) + difference(requests, replies)
    mismatches += sum(abs(n) for n in outcomes.values())
    mismatches += difference(expected, executed)
    mismatches += sum(n - 1 for counts in (telemetry, message_ids) for n in counts.values())
    duplicates = sum(n - 1 for n in executed.values())
    intervals = []
    for agent in agents:
        stamps = times[agent]
        mismatches += len(stamps) < 2 or not any(k[0] == agent and k[2] == "count" for k in expected)
        intervals.extend((b - a) / 1e6 for a, b in zip(stamps, stamps[1:]))
    return dict(trial=trial, agents=agents, rpc=sum(e["event"] == "rpc" for e in ground),
                timeouts=timeouts, duplicates=duplicates, mismatches=mismatches,
                rpc_ms=stats(latency, [50, 95, 99, 100]), telemetry_interval_ms=stats(intervals, [99, 100]),
                freshness_blocked=blocked, reconnects=reconnects)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        report = verify(args.directory)
    except (OSError, ValueError, KeyError) as error:
        parser.error(f"日志缺失或格式错误，需一轮完整采样。{error}")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(int(bool(report["mismatches"] or report["duplicates"] or report["timeouts"])))
