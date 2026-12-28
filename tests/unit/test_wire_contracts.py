import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from swarm_common import Command, Envelope, FlightHealth, Hello, Sample, Stream, Welcome, new_run_id
from swarm_common.models import (AgentState, InstanceProgress, PAYLOAD_MODELS, RunStart,
                                 TelemetrySnapshot)
from swarm_comm.channel import Channel
from swarm_comm.delivery import receipt

FIXTURES = Path(__file__).parents[1] / "fixtures/contracts/target"
AGENT = "agt-sim01"


def fixture(name):
    return Envelope.model_validate_json((FIXTURES / (name + ".json")).read_bytes())


@pytest.mark.parametrize("path", sorted(FIXTURES.glob("*.json")), ids=lambda p: p.stem)
def test_frozen_frames(path):
    msg = fixture(path.stem)
    msg.check_run_id()
    models = {**PAYLOAD_MODELS, "agent.hello": Hello, "ground.hello_ack": Welcome}
    model = models[msg.msg_type]
    # 无效凭据和旧 epoch 属于业务拒绝，结构仍合法。
    if path.stem in ("control.discrete.bad.request", "run.start.bad.request"):
        with pytest.raises(ValidationError):
            model.model_validate(msg.payload)
        return
    data = model.model_validate(msg.payload)
    assert data.model_dump(exclude_unset=True) == msg.payload
    assert model.model_validate_json(data.model_dump_json()) == data
    if msg.reply_to:
        assert msg.reply_to == fixture(path.stem.replace("response", "request")).msg_id


def test_identity_and_legacy():
    raw = fixture("ground.hello.request").payload
    del raw["device_type"]
    hello = Hello(**raw)
    assert hello.device_type == "uav" and hello.last_ground_boot_id is None
    legacy = hello.wire(legacy=True)
    assert "device_type" not in legacy and legacy["active_run_id"] is None
    for key in ("active_run_id", "active_motion_source"):
        with pytest.raises(ValidationError):
            Hello(**{k: v for k, v in raw.items() if k != key})
    state = AgentState(agent_id=AGENT, device_id="dev-a", source_type="real", adapter_type="custom",
                       hardware_capabilities=[], installed_packages=[], agent_online=True,
                       device_connected=True, telemetry_freshness="FRESH", control_state="IDLE",
                       effective_capabilities=[])
    assert state.device_type == "uav" and "device_type" not in state.wire(legacy=True)
    assert re.fullmatch(r"run-\d{8}-\d{6}-[0-9a-f]{4}", new_run_id())
    start = RunStart(**fixture("run.start.request").payload)
    assert not start.new_fields.intersection(start.wire(legacy=True))
    assert RunStart(**start.wire(legacy=True)).participants == []
    for key in start.new_fields:
        with pytest.raises(ValidationError):
            RunStart(**dict(start.model_dump(), **{key: None}))


@pytest.mark.parametrize("model", [Sample, TelemetrySnapshot])
def test_telemetry(model):
    raw = dict(session_id="s", sample_seq=1, rel_alt_m=0, z_up_m=None, enu_vel={}, armed=False,
               in_air=False, flight_mode="", rc_override=False, updated_at_ms=0)
    with pytest.raises(ValidationError):
        model(**raw)
    assert model(**raw, enu_pose=None).battery_percent is None
    assert set(FlightHealth().model_dump().values()) == {None}
    for battery in (0, 100, None):
        sample = model(**raw, enu_pose={"yaw_rad": None}, battery_percent=battery,
                       flight_health={"landed": False})
        assert sample.flight_health.landed is False and sample.flight_health.failsafe is None
        assert "flight_health" not in sample.wire(legacy=True)
        assert model.model_validate_json(sample.model_dump_json()) == sample
    for battery in (-0.1, 100.1, "50", True):
        with pytest.raises(ValidationError):
            model(**raw, enu_pose=None, battery_percent=battery)


def test_defaults_and_bounds():
    data = fixture("control.discrete.request").payload
    data.pop("params", None)
    assert Command(**data).params == {}
    stream = Stream(context_epoch=1, run_id="r", seq=1, mode="velocity", frame="ENU",
                    timestamp_ms=0, payload={})
    assert stream.z_mode == "REL_HOME" and "z_mode" not in stream.wire(legacy=True)
    progress = dict(run_id="r", host=AGENT, stage="working", updated_at_ms=0)
    for value in (None, 0, 1, 0.4):
        assert InstanceProgress(**progress, progress=value).progress == value
    for value in (-0.1, 1.1, "1", True):
        with pytest.raises(ValidationError):
            InstanceProgress(**progress, progress=value)
    ch = Channel("ground", AGENT, None, lambda *args: None)
    ch.ping()
    assert type(ch.pop_next().payload["sender_mono_ms"]) is int
    with pytest.raises(ValueError, match="run_id"):
        ch.send("run.stop", {"run_id": "other"}, run_id="r")


@pytest.mark.parametrize("kind,body", [
    ("sys.ping", dict(ping_id="p", sender_mono_ms=1)),
    ("sys.pong", dict(ping_id="p", sender_mono_ms=1, server_time_ms=None)),
    ("run.running", dict(run_id="r", context_epoch=1, started_at_ms=0)),
    ("run.stop", dict(run_id="r")),
    ("run.stop_ack", dict(run_id="r", context_epoch=1, status="NOT_FOUND")),
    ("primitive.activate", dict(package_id="p", version="1", capability="a.b", enabled=True)),
    ("primitive.activate_ack", dict(status="ACCEPTED", effective_capabilities=[])),
    ("control.status", dict(cmd_id="c", run_id="r", status="FAILED", updated_at_ms=0)),
    ("instance.status", dict(run_id="r", host=AGENT, component_role="agent", status="RUNNING",
                             updated_at_ms=0, state_seq=1)),
    ("instance.progress", dict(run_id="r", host=AGENT, stage="init", updated_at_ms=0)),
    ("run.result", dict(run_id="r", host=AGENT, result=dict(reported_by=AGENT))),
    ("run.result_ack", dict(run_id="r", host=AGENT, status="STORED")),
    ("peer.msg", dict(topic="pose", data={}, delivery="RELIABLE", peer_seq=1)),
    ("peer.ack", dict(msg_id="msg-012345abcdef", peer_seq=1, status="ACCEPTED")),
])
def test_payload_roundtrip(kind, body):
    model = PAYLOAD_MODELS[kind]
    item = model(**body)
    assert model.model_validate_json(item.model_dump_json()) == item
    with pytest.raises(ValidationError):
        model(**body, extra_key=None)
    for key, field in model.model_fields.items():
        if field.is_required():
            with pytest.raises(ValidationError):
                model(**{k: v for k, v in body.items() if k != key})


def test_peer_receipts():
    msg = Envelope(sender="ground", target=AGENT, msg_type="peer.msg", run_id="r",
                   payload=dict(origin="ground", topic="pose", data={}, delivery="RELIABLE", peer_seq=2))
    for status in ("queued", "duplicate", "full", "jump", "stale", "conflict", "offline"):
        ack = receipt(msg, status)
        body = PAYLOAD_MODELS["peer.ack"](**ack.payload)
        assert body.msg_id == ack.reply_to == msg.msg_id and body.peer_seq == 2
        assert (body.status == "ACCEPTED") == (status in ("queued", "duplicate"))


def test_channel_legacy_and_instance_sequence():
    ch = Channel("ground", AGENT, None, lambda *args: None, legacy=True)
    start = fixture("run.start.request")
    ch.put(start)
    assert not RunStart.new_fields.intersection(ch.pop_next().payload)
    raw = fixture("ground.hello.request").payload
    instance = dict(run_id="r", kind="service", package_id="pkg.test.service", version="1", status="RUNNING")
    raw["running_instances"] = [instance]
    with pytest.raises(ValidationError):
        Hello(**raw)
    instance["state_seq"] = 3
    assert Hello(**raw).running_instances == [instance]


def test_peer_offline_rejection():
    from types import SimpleNamespace
    from swarm_comm.route import Router

    channel = Channel("ground", AGENT, None, lambda *args: None)
    node = SimpleNamespace(name=AGENT, control=channel)
    router = Router({AGENT: node, "agt-02": SimpleNamespace(control=None)}, "r")
    msg = Envelope(sender=AGENT, target="agt-02", run_id="r", msg_type="peer.msg",
                   payload=dict(topic="pose", data={}, delivery="RELIABLE", peer_seq=1))
    router.route(node, msg, False)
    ack = channel.pop_next()
    assert ack.reply_to == msg.msg_id
    assert ack.payload == dict(msg_id=msg.msg_id, peer_seq=1, status="REJECTED", reason="offline")
