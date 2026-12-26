"""M0 公共契约与 M4 v1.2 线协议。"""
import secrets
import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .errors import ErrorCode, RejectReason

AgentID = Annotated[str, StringConstraints(pattern=r"^agt-[a-z0-9_-]{2,24}$")]
Host = AgentID | Literal["ground"]
MsgID = Annotated[str, StringConstraints(pattern=r"^msg-[0-9a-f]{12}$")]


def uid(prefix, size=6):
    return prefix + "-" + secrets.token_hex(size)


class Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Envelope(Wire):
    schema_version: Literal["1.0"] = "1.0"
    msg_id: MsgID = Field(default_factory=lambda: uid("msg"))
    reply_to: MsgID | None = None
    msg_type: str
    timestamp_ms: int = Field(default_factory=lambda: time.time_ns() // 1_000_000)
    sender: Host
    target: Host | Literal["broadcast"]
    run_id: str | None = None
    payload: dict


class State(Wire):
    context_epoch: int = Field(ge=1)
    control_state: Literal["IDLE", "ACTIVE", "DETACHED", "HOLDING"]
    active_run_id: str | None
    active_motion_source: str | None
    device_connected: bool
    effective_capabilities: list[str]
    running_instances: list[dict]


class Hello(State):
    agent_id: AgentID
    device_token: str = Field(repr=False)
    device_id: str
    source_type: Literal["sim", "real"]
    adapter_type: str
    agent_boot_id: str
    last_ground_boot_id: str | None
    hardware_capabilities: list[str]
    installed_packages: list[dict]
    clock_offset_ms: int | None = None


class Welcome(Wire):
    accepted: bool
    ground_boot_id: str
    link_session_id: str
    reconcile_action: Literal["KEEP_AND_SYNC", "REVOKE_AND_STOP"]
    expected_run_id: str | None
    server_time_ms: int
    heartbeat_interval_ms: int = 500
    reason: str | None = None


class Sync(State):
    state_seq: int


class TimedFrame(Wire):
    echo_ping_id: str | None = None
    echo_age_ms: int | None = Field(default=None, ge=0)


class Sample(TimedFrame):
    session_id: str
    sample_seq: int = Field(ge=1)
    lat_deg: float | None = None
    lon_deg: float | None = None
    rel_alt_m: float
    z_up_m: float | None
    alt_amsl_m: float | None = None
    enu_pose: dict[str, float]
    enu_vel: dict[str, float]
    armed: bool
    in_air: bool
    flight_mode: str
    rc_override: bool
    battery_percent: float
    updated_at_ms: int


class Stream(TimedFrame):
    context_epoch: int = Field(ge=1)
    run_id: str
    seq: int
    mode: Literal["velocity", "position", "l0_raw"]
    frame: Literal["ENU", "BODY_FLU"]
    timestamp_ms: int
    payload: dict


class Command(Wire):
    context_epoch: int = Field(ge=1)
    cmd_id: str = Field(pattern=r"^cmd-[0-9a-f]{12}$")
    cmd_seq: int = Field(ge=1)
    ttl_ms: int = Field(default=1000, gt=0)
    run_id: str
    capability: str
    action: str
    params: dict
    timestamp_ms: int


class Ack(Wire):
    cmd_id: str
    status: Literal["ACCEPTED", "REJECTED"]
    error_code: int | None = None
    reason: str | None = None
    message: str = ""
    timestamp_ms: int = Field(default_factory=lambda: time.time_ns() // 1_000_000)

    def wire(self, *, supports_reason=True):
        # 严格旧版连 reason:null 都会拒绝。
        return self.model_dump(exclude=set() if supports_reason and self.reason else {"reason"})


class Emergency(Wire):
    scope: Literal["TASK", "DEVICE"]
    context_epoch: int = Field(ge=1)
    cmd_id: str
    action: Literal["hold", "land"]
    link_session_id: str
    expected_boot_id: str
    emergency_seq: int = Field(gt=0)
    ttl_ms: int = Field(default=1000, gt=0)
    target_run_id: str | None = None
    reason: str | None = None
