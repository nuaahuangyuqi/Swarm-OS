from typing import Literal

from pydantic import Field, JsonValue, model_validator

from . import AgentID, Host, Sample, Wire
from .coords import ENUOrigin, LocalFrameOffset, MapOverlay, SpatialInput
from .manifest import Capability, DecisionMode, PackageKind, Role

RunStatus = Literal["STARTING", "RUNNING", "STOPPING", "SUCCEEDED", "DEGRADED", "FAILED", "STOPPED"]


class InstalledPackageSummary(Wire):
    package_id: str
    version: str
    manifest_hash: str
    component_hashes: dict[Role, str]
    kind: PackageKind
    is_builtin: bool = False
    active_as_primitive: bool = False
    components: list[Role]
    provided_capabilities: list[Capability] = Field(default_factory=list)


class InstanceSlot(Wire):
    host: Host
    component_role: Role
    status: Literal["STARTING", "RUNNING", "STOPPING", "SUCCEEDED", "FAILED", "STOPPED", "LOST"]
    updated_at_ms: int
    state_seq: int = Field(default=0, ge=0)
    message: str | None = None


class RunParticipant(Wire):
    agent_id: AgentID
    status: Literal["ACTIVE", "HOLDING", "LOST", "DETACHED"]
    has_data_gap: bool = False
    silent_duration_ms: int = Field(default=0, ge=0)
    message: str | None = None


class RunInputs(Wire):
    spatial: SpatialInput
    params: dict[str, JsonValue] = Field(default_factory=dict)


class RunResult(Wire):
    business_success: bool | None = None
    reported_by: Host
    summary: str = ""
    metrics: dict[str, int | float | str | bool] = Field(default_factory=dict)
    overlays: list[MapOverlay] = Field(default_factory=list)


class Run(Wire):
    run_id: str
    package_id: str
    version: str
    manifest_hash: str
    component_hashes: dict[Role, str]
    kind: Literal["main_task", "service"]
    decision_mode: DecisionMode | None = None
    enu_origin: ENUOrigin | None = None
    inputs: RunInputs
    status: RunStatus = "STARTING"
    has_data_gap: bool = False
    instances: dict[Host, InstanceSlot] = Field(default_factory=dict)
    participants: dict[AgentID, RunParticipant] = Field(default_factory=dict)
    result: RunResult | None = None
    node_results: dict[Host, RunResult] = Field(default_factory=dict)
    created_at_ms: int
    ended_at_ms: int | None = None

    @model_validator(mode="after")
    def check_mode(self):
        if self.kind == "main_task" and self.decision_mode is None:
            raise ValueError("主任务必须指定 decision_mode")
        return self


class SystemEvent(Wire):
    event_id: str
    timestamp_ms: int
    severity: Literal["INFO", "WARN", "ERROR", "CRITICAL"]
    source: str
    run_id: str | None = None
    code: str | int
    title: str
    detail: str | dict | None = None


class TelemetrySnapshot(Sample):
    enu_pose: dict[str, float | None] | None
    battery_percent: float | None = Field(ge=0, le=100)


class AgentState(Wire):
    agent_id: AgentID
    device_id: str
    source_type: Literal["real", "sim"]
    adapter_type: Literal["ros1", "ros2", "mavlink", "sim"]
    local_frame_offset: LocalFrameOffset | None = None
    hardware_capabilities: list[Capability]
    installed_packages: list[InstalledPackageSummary]
    agent_online: bool
    device_connected: bool
    telemetry_freshness: Literal["FRESH", "STALE"]
    control_state: Literal["IDLE", "ACTIVE", "HOLDING", "DETACHED"]
    active_run_id: str | None = None
    active_motion_source: str | None = None
    effective_capabilities: list[Capability]
    clock_offset_ms: int | None = None
    telemetry: TelemetrySnapshot | None = None


class ActivateRequest(Wire):
    run_id: str
    context_epoch: int = Field(ge=1)


class ActivateAck(Wire):
    run_id: str
    status: Literal["ACTIVATED", "REJECTED"]
    error_code: int | None = None
    reason: str | None = None
    message: str = ""
