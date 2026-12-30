"""M0 公共契约与 M4 v1.2 线协议。"""
import secrets
import time
from typing import Annotated, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from .errors import ErrorCode, RejectReason

AgentID = Annotated[str, StringConstraints(pattern=r"^agt-[a-z0-9_-]{2,24}$")]
Host = AgentID | Literal["ground"]
MsgID = Annotated[str, StringConstraints(pattern=r"^msg-[0-9a-f]{12}$")]


def uid(prefix, size=6):
    return prefix + "-" + secrets.token_hex(size)


def new_run_id() -> str:
    return time.strftime("run-%Y%m%d-%H%M%S-") + secrets.token_hex(2)


class Wire(BaseModel):
    new_fields: ClassVar[set[str]] = set()

    def wire(self, *, legacy=False):
        # 仅省略旧端不认识的键，保留必填的显式 null。
        return self.model_dump(exclude=self.new_fields if legacy else set())

    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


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

    def check_run_id(self):
        key = "target_run_id" if self.msg_type == "control.emergency" else "run_id"
        run = self.payload.get(key)
        if self.run_id is not None and run is not None and self.run_id != run:
            raise ValueError("信封与载荷 run_id 不一致")


class RunningInstance(Wire):
    run_id: str
    kind: Literal["main_task", "service"]
    package_id: str
    version: str
    status: Literal["STARTING", "RUNNING", "STOPPING", "SUCCEEDED", "FAILED", "STOPPED", "LOST"]
    state_seq: int = Field(ge=0)


class State(Wire):
    context_epoch: int = Field(ge=1)
    control_state: Literal["IDLE", "ACTIVE", "DETACHED", "HOLDING"]
    active_run_id: str | None
    active_motion_source: str | None
    device_connected: bool
    effective_capabilities: list[str]
    running_instances: list[dict]

    @model_validator(mode="after")
    def check_instances(self):
        for item in self.running_instances:
            RunningInstance.model_validate(item)
        return self


class Hello(State):
    new_fields = {"device_type"}
    device_type: str = "uav"
    agent_id: AgentID
    device_token: str = Field(repr=False)
    device_id: str
    source_type: Literal["sim", "real"]
    adapter_type: str
    agent_boot_id: str
    last_ground_boot_id: str | None = None
    hardware_capabilities: list[str]
    installed_packages: list[dict]
    clock_offset_ms: int | None = None

    @model_validator(mode="after")
    def check_packages(self):
        from .models import InstalledPackageSummary

        for item in self.installed_packages:
            InstalledPackageSummary.model_validate(item)
        return self


class Welcome(Wire):
    new_fields = {"reason"}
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


class FlightHealth(Wire):
    flight_phase: Literal["ground", "taking_off", "airborne", "landing", ""] | None = None
    landed: bool | None = None
    offboard: bool | None = None
    armable: bool | None = None
    failsafe: bool | None = None
    local_position_ok: bool | None = None
    global_position_ok: bool | None = None
    home_position_ok: bool | None = None


class Sample(TimedFrame):
    new_fields = {"flight_health"}
    session_id: str
    sample_seq: int = Field(ge=1)
    lat_deg: float | None = Field(None, ge=-90, le=90)
    lon_deg: float | None = Field(None, ge=-180, le=180)
    rel_alt_m: float
    z_up_m: float | None
    alt_amsl_m: float | None = None
    enu_pose: dict[str, float | None] | None
    enu_vel: dict[str, float]
    armed: bool
    in_air: bool
    flight_mode: str
    rc_override: bool
    battery_percent: float | None = Field(default=None, ge=0, le=100)
    flight_health: FlightHealth | None = None
    updated_at_ms: int


class Stream(TimedFrame):
    new_fields = {"z_mode"}
    z_mode: Literal["REL_HOME", "SWARM_ENU"] = "REL_HOME"
    context_epoch: int = Field(ge=1)
    run_id: str
    seq: int = Field(ge=1)
    mode: Literal["velocity", "position", "l0_raw"]
    frame: Literal["ENU", "BODY_FLU"]
    timestamp_ms: int
    payload: dict

    @model_validator(mode="after")
    def check_frame(self):
        if self.mode == "position" and self.frame != "ENU":
            raise ValueError("位置流只支持 ENU")
        return self


class Command(Wire):
    context_epoch: int = Field(ge=1)
    cmd_id: str = Field(pattern=r"^cmd-[0-9a-f]{12}$")
    cmd_seq: int = Field(ge=1)
    ttl_ms: int = Field(default=1000, gt=0)
    run_id: str
    capability: str
    action: str
    params: dict = Field(default_factory=dict)
    timestamp_ms: int


class Ack(Wire):
    cmd_id: str
    status: Literal["ACCEPTED", "REJECTED"]
    error_code: int | None = None
    reason: str | None = None
    message: str = ""
    timestamp_ms: int = Field(default_factory=lambda: time.time_ns() // 1_000_000)

    def wire(self, *, supports_reason=True, legacy=False):
        # 严格旧版连 reason:null 都会拒绝。
        return self.model_dump(exclude=set() if not legacy and supports_reason and self.reason else {"reason"})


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

    @model_validator(mode="after")
    def check_target(self):
        if (self.scope == "TASK") != (self.target_run_id is not None):
            raise ValueError("仅任务级急停必须提供 target_run_id")
        return self
