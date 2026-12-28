from typing import Literal

from pydantic import Field, JsonValue, model_validator

from . import Ack, AgentID, Command, Emergency, Host, Sample, Stream, Sync, Wire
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
    pass


class DeviceInfo(Wire):
    agent_id: AgentID
    device_type: str
    source_type: Literal["real", "sim"]
    adapter_type: str
    max_speed_mps: float | None = None
    takeoff_alt_range_m: list[float] | None = Field(default=None, min_length=2, max_length=2)


class AgentState(Wire):
    agent_id: AgentID
    device_id: str
    source_type: Literal["real", "sim"]
    new_fields = {"device_type"}
    device_type: str = "uav"
    adapter_type: str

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

    def wire(self, *, legacy=False):
        data = super().wire(legacy=legacy)
        if legacy and self.telemetry:
            data["telemetry"] = self.telemetry.wire(legacy=True)
        return data


class ActivateRequest(Wire):
    run_id: str
    context_epoch: int = Field(ge=1)


class ActivateAck(Wire):
    new_fields = {"reason"}
    run_id: str
    status: Literal["ACTIVATED", "REJECTED"]
    error_code: int | None = None
    reason: str | None = None
    message: str = ""


class Ping(Wire):
    ping_id: str
    sender_mono_ms: int


class Pong(Ping):
    server_time_ms: int | None = None


class RunStart(Wire):
    new_fields = {"participants", "capabilities", "device_profiles"}
    run_id: str
    kind: Literal["main_task", "service"]
    package_id: str
    version: str
    manifest_hash: str
    component_hashes: dict[Role, str]
    component_role: Literal["agent"] | None = None
    grant_control: bool
    enu_origin: ENUOrigin | None = None
    inputs: RunInputs | None = None
    peers: list[Host] = Field(default_factory=list)
    participants: list[AgentID] = Field(default_factory=list)
    capabilities: dict[AgentID, list[str]] = Field(default_factory=dict)
    device_profiles: dict[AgentID, DeviceInfo] = Field(default_factory=dict)

    @model_validator(mode="after")
    def check_grant(self):
        if self.grant_control != (self.kind == "main_task"):
            raise ValueError("仅主任务必须授权控制")
        if self.kind == "service" and self.component_role != "agent":
            raise ValueError("端侧服务必须指定 agent")
        return self


class RunStartAck(Wire):
    run_id: str
    status: Literal["READY", "REJECTED"]
    context_epoch: int = Field(ge=1)
    instance_status: Literal["STARTING"] | None = None
    error_code: int | None = None
    message: str = ""

    @model_validator(mode="after")
    def check_error(self):
        if (self.status == "REJECTED") != (self.error_code is not None):
            raise ValueError("仅拒绝启动时必须提供错误码")
        return self


class RunRunning(ActivateRequest):
    started_at_ms: int


class RunStop(Wire):
    run_id: str
    reason: str = ""
    force_after_ms: int = 2000


class RunStopAck(Wire):
    run_id: str
    status: Literal["STOPPED", "NOT_FOUND", "FAILED"]
    context_epoch: int = Field(ge=1)
    final_instance_status: str | None = None
    message: str = ""


class PrimitiveActivate(Wire):
    capability: str
    package_id: str
    version: str
    enabled: bool


class PrimitiveActivateAck(Wire):
    status: Literal["ACCEPTED", "REJECTED"]
    effective_capabilities: list[str]
    error_code: int | None = None
    message: str = ""


class ControlStatus(Wire):
    cmd_id: str
    run_id: str
    status: Literal["RUNNING", "SUCCEEDED", "FAILED", "CANCELLED"]
    error_code: int | None = None
    message: str = ""
    updated_at_ms: int


class InstanceStatus(InstanceSlot):
    run_id: str
    state_seq: int = Field(ge=0)


class InstanceProgress(Wire):
    run_id: str
    host: Host
    stage: str = Field(min_length=1)
    progress: float | None = Field(default=None, ge=0, le=1)
    message: str = ""
    updated_at_ms: int


class RunResultRequest(Wire):
    run_id: str
    host: Host
    result: RunResult


class RunResultAck(Wire):
    run_id: str
    host: Host
    status: Literal["STORED", "EXPIRED"]


class PeerMessage(Wire):
    topic: str = Field(min_length=1)
    data: dict
    delivery: Literal["BEST_EFFORT", "RELIABLE"] = "BEST_EFFORT"
    peer_seq: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def check_seq(self):
        if (self.delivery == "RELIABLE") != (self.peer_seq is not None):
            raise ValueError("仅可靠消息必须提供 peer_seq")
        return self


class RoutedPeerMessage(PeerMessage):
    # 仅 Ground 转发后的下行帧携带已鉴权的原始宿主。
    origin: Host


class PeerAck(Wire):
    msg_id: str
    peer_seq: int = Field(ge=1)
    status: Literal["ACCEPTED", "REJECTED"]
    reason: Literal["full", "offline", "window_exceeded", "conflict"] | None = None


class ControlAck(Ack):
    # 本地构造 Ack 可自动打时间戳，接收线上 ACK 时该字段必填。
    timestamp_ms: int = Field()


PAYLOAD_MODELS = {
    "sys.ping": Ping, "sys.pong": Pong,
    "run.start": RunStart, "run.start_ack": RunStartAck,
    "run.activate": ActivateRequest, "run.activate_ack": ActivateAck,
    "run.running": RunRunning, "run.stop": RunStop, "run.stop_ack": RunStopAck,
    "primitive.activate": PrimitiveActivate, "primitive.activate_ack": PrimitiveActivateAck,
    "control.discrete": Command, "control.ack": ControlAck, "control.stream": Stream,
    "control.emergency": Emergency, "control.emergency_ack": ControlAck, "control.status": ControlStatus,
    "instance.status": InstanceStatus, "instance.progress": InstanceProgress,
    "agent.telemetry": Sample, "agent.state_sync": Sync, "event.report": SystemEvent,
    "run.result": RunResultRequest, "run.result_ack": RunResultAck,
    "peer.msg": PeerMessage, "peer.ack": PeerAck,
}
