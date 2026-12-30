import hashlib
import json

import pytest
from pydantic import ValidationError

from swarm_common.coords import SpatialInput
from swarm_common.errors import ErrorCode, RejectReason
from swarm_common.manifest import PackageManifest, compute_component_hashes, compute_manifest_hash, load_manifest
from swarm_common.models import InstanceSlot, RunParticipant, RunResult
from swarm_common.states import aggregate_effective_capabilities, evaluate_run_status


def test_codes_and_result():
    assert [c.value for c in ErrorCode] == [
        1001, 1002, 1003, 2001, 2002, 2003, 2004, 3001, 3002, 3003, 4001, 4002, 4003,
        5001, 5002, 5003, 6001, 6002, 6003, 6004, 6005]
    assert set(RejectReason) == {"CONTEXT_EPOCH_MISMATCH", "STALE_SEQUENCE", "TTL_EXPIRED"}
    assert RunResult(reported_by="ground").business_success is None


def test_coordinates():
    a, b, c = [dict(x_e_m=i, y_n_m=i * i) for i in range(3)]
    for kind, points in [("none", [a]), ("point", []), ("polyline", [a]),
                         ("polygon", [a, b]), ("polygon", [a, b, c, a]),
                         ("point", [{"lat_deg": 1, "lon_deg": 2}]), ("point", [[1, 2]])]:
        with pytest.raises(ValidationError):
            SpatialInput(frame="LOCAL_ENU", type=kind, points=points)
    SpatialInput(frame="LOCAL_ENU", type="polygon", points=[a, b, c])
    SpatialInput(frame="WGS84", type="point", points=[dict(lat_deg=30, lon_deg=120)])


BASE = dict(manifest_version="1.0", package_id="pkg.test.view", name="观察", version="1.0",
            kind="service", inputs=dict(spatial_type="none"),
            components=dict(agent=dict(entrypoint="view.agent:main")))


def test_manifest_rules():
    for field in ("required_capabilities", "provided_capabilities"):
        for tag in ("control.basic", "bad.tag.name", "Bad.tag"):
            with pytest.raises(ValidationError):
                PackageManifest(**dict(BASE, components=dict(agent={"entrypoint": "a:main", field: [tag]})))
    for change in [dict(components={}), dict(kind="main_task"), dict(inputs=dict(spatial_type="point")),
                   dict(kind="primitive", inputs=dict(spatial_type="polygon"))]:
        with pytest.raises(ValidationError):
            PackageManifest(**dict(BASE, **change))


def test_hashes(tmp_path):
    components = {role: dict(entrypoint=f"{role}.main:main") for role in ("ground", "agent")}
    path = tmp_path / "manifest.yaml"
    path.write_text("# comment\n" + json.dumps(dict(BASE, components=components, shared_files=["common.py"])))
    manifest = load_manifest(path)
    canonical = json.dumps(manifest.model_dump(), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    assert compute_manifest_hash(manifest) == "sha256:" + hashlib.sha256(canonical.encode()).hexdigest()[:16]
    for role in components:
        (tmp_path / role).mkdir()
        (tmp_path / role / "main.py").write_bytes(b"pass\r\n")
    shared = tmp_path / "common.py"
    shared.write_text("pass")
    before = compute_component_hashes(tmp_path, manifest)
    for name in (".venv", "__pycache__"):
        folder = tmp_path / "agent" / name
        folder.mkdir()
        (folder / "ignore.py").write_text("ignored")
    (tmp_path / "agent/main.py").write_bytes(b"pass\n")
    assert compute_component_hashes(tmp_path, manifest) == before
    (tmp_path / "agent/helper.py").write_text("x = 1")
    after = compute_component_hashes(tmp_path, manifest)
    assert after["agent"] != before["agent"] and after["ground"] == before["ground"]
    shared.write_text("x = 2")
    final = compute_component_hashes(tmp_path, manifest)
    assert all(final[r] != after[r] for r in components)


@pytest.mark.parametrize("slot,devices,seconds,expected", [
    ("FAILED", ["DETACHED"], 0, "FAILED"),
    ("FAILED", ["ACTIVE"], 0, "FAILED"),
    ("RUNNING", ["LOST"], 15, "FAILED"),
    ("RUNNING", ["DETACHED"], 0, "FAILED"),
    ("SUCCEEDED", ["LOST"], 1, "FAILED"),
    ("SUCCEEDED", ["ACTIVE", "LOST"], 1, "DEGRADED"),
    ("SUCCEEDED", ["HOLDING"], 0, "DEGRADED"),
    ("SUCCEEDED", ["ACTIVE"], 0, "SUCCEEDED"),
    ("RUNNING", ["LOST"], 14.99, "RUNNING"),
])
def test_priority(slot, devices, seconds, expected):
    slots = {"ground": InstanceSlot(host="ground", component_role="ground", status=slot, updated_at_ms=0)}
    peers = [RunParticipant(agent_id=f"agt-0{i}", status=s) for i, s in enumerate(devices)]
    assert evaluate_run_status("RUNNING", slots, peers, all_lost_duration_s=seconds) == expected
    starting = "FAILED" if expected == "FAILED" else "STARTING"
    assert evaluate_run_status("STARTING", slots, peers, all_lost_duration_s=seconds) == starting
    assert evaluate_run_status("STARTING", slots, peers, stop_requested=True) == "STOPPING"
    assert evaluate_run_status("RUNNING", slots, peers, stop_requested=True) == "STOPPING"
    assert evaluate_run_status("STOPPING", slots, peers) == ("STOPPING" if slot == "RUNNING" else "STOPPED")


def test_capabilities():
    providers = [("p1", ["control.basic"])]
    assert aggregate_effective_capabilities(["gps.fix"], [["vision.map"]], providers) == [
        "control.basic", "gps.fix", "vision.map"]
    with pytest.raises(ValueError):
        aggregate_effective_capabilities([], [], providers + [("p2", ["control.basic"])])
    with pytest.raises(ValueError):
        aggregate_effective_capabilities(["control.basic"], [], providers)


def test_wire_limits():
    from swarm_common import Sample, Stream

    sample = dict(session_id="s", sample_seq=1, rel_alt_m=1, z_up_m=None, enu_pose=None,
                  enu_vel={}, armed=False, in_air=False, flight_mode="", rc_override=False, updated_at_ms=0)
    Sample(**sample, lat_deg=90, lon_deg=-180)
    for change in (dict(lat_deg=-91), dict(lon_deg=181), dict(rel_alt_m=float("nan")),
                   dict(enu_vel={"x": float("inf")})):
        with pytest.raises(ValidationError):
            Sample(**dict(sample, **change))
    stream = dict(seq=1, context_epoch=1, timestamp_ms=0, run_id="r", payload={}, mode="position", frame="ENU")
    Stream(**stream)
    for change in (dict(seq=0), dict(frame="BODY_FLU")):
        with pytest.raises(ValidationError):
            Stream(**dict(stream, **change))


def test_component_paths(tmp_path):
    agent = tmp_path / "agent"
    agent.mkdir()
    (agent / "agent.py").write_text("pass")
    manifest = PackageManifest(**dict(BASE, components=dict(agent=dict(entrypoint="agent.agent:main"))))
    helper = agent / "helper.py"
    helper.write_text("x=1")
    before = compute_component_hashes(tmp_path, manifest)
    helper.write_text("x=2")
    assert before != compute_component_hashes(tmp_path, manifest)
    for name in ("missing.py", "../outside.py", ".venv/file.py", "__pycache__/file.py", "agent"):
        manifest.shared_files = [name]
        with pytest.raises(ValueError):
            compute_component_hashes(tmp_path, manifest)
    for change in (dict(kind="primitive", components=dict(ground=dict(entrypoint="g:main"))),
                   dict(decision_mode="distributed"), dict(kind="primitive", decision_mode="distributed"),
                   dict(components=dict(agent=dict(entrypoint="agent"))),
                   dict(components=dict(agent=dict(entrypoint="../agent:main")))):
        with pytest.raises(ValidationError):
            PackageManifest(**dict(BASE, **change))
