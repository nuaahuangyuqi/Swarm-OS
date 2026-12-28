from dataclasses import dataclass
from typing import Protocol

from swarm_common import Sample, Stream
from swarm_common.models import DeviceInfo


@dataclass(frozen=True)
class ExecResult:
    accepted: bool
    error_code: int | None = None
    message: str = ""

    def __bool__(self):
        return self.accepted


class DeviceAdapter(Protocol):
    device_connected: bool
    rc_override: bool
    takeover_seen: bool
    armed: bool
    in_air: bool
    flight_mode: str
    in_safe_hold: bool
    device_profile: DeviceInfo | None
    hardware_capabilities: list[str]

    async def connect(self) -> None: ...
    async def disconnect(self) -> None: ...
    def sample(self, session: str, seq: int) -> Sample: ...
    async def execute(self, action: str, params: dict, motion_token: int) -> ExecResult: ...
    def release_control(self) -> None: ...
    def cancel_motion(self) -> None: ...
    def send_stream(self, frame: Stream) -> bool: ...
    async def emergency_hold(self) -> bool: ...
    async def emergency_land(self) -> bool: ...
