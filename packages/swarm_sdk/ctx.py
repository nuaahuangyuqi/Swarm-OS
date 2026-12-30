"""启动时的只读设备、任务和坐标快照。"""
import json
import math
import os
from dataclasses import dataclass
from types import MappingProxyType
from typing import Mapping

from swarm_common.coords import ENUOrigin, LocalENUPoint, WGS84Point
from swarm_common.models import DeviceInfo, RunInputs


@dataclass(frozen=True, slots=True)
class RunContext:
    run_id: str
    host: str
    role: str
    kind: str
    participants: tuple[str, ...]
    peers: tuple[str, ...]
    _inputs: RunInputs
    _origin: ENUOrigin | None
    _capabilities: Mapping[str, frozenset[str]]
    _profiles: Mapping[str, DeviceInfo]

    @classmethod
    def from_env(cls):
        env = os.environ
        origin = json.loads(env.get("SWARM_ENU_ORIGIN", "null"))
        caps = json.loads(env["SWARM_CAPABILITIES"])
        profiles = json.loads(env["SWARM_DEVICE_PROFILES"])
        return cls(env["SWARM_RUN_ID"], env["SWARM_HOST"], env["SWARM_COMPONENT_ROLE"],
                   env["SWARM_PACKAGE_KIND"], tuple(json.loads(env["SWARM_PARTICIPANTS"])),
                   tuple(json.loads(env["SWARM_PEERS"])), RunInputs.model_validate_json(env["SWARM_RUN_INPUTS"]),
                   ENUOrigin.model_validate(origin) if origin is not None else None,
                   MappingProxyType({k: frozenset(v) for k, v in caps.items()}),
                   MappingProxyType({k: DeviceInfo.model_validate(v) for k, v in profiles.items()}))

    # 不暴露含可变列表、字典的内部模型。
    @property
    def inputs(self) -> RunInputs:
        return self._inputs.model_copy(deep=True)

    @property
    def enu_origin(self) -> ENUOrigin | None:
        return self._origin.model_copy() if self._origin else None

    def capabilities_of(self, agent_id: str) -> frozenset[str]:
        return self._capabilities[agent_id]

    def has_capability(self, tag, target=None) -> bool:
        return tag in self.capabilities_of(target or self.host)

    def device_info(self, agent_id=None) -> DeviceInfo:
        return self._profiles[agent_id or self.host].model_copy(deep=True)

    def _scale(self):
        # 小范围场地采用 WGS84 原点处的卯酉圈和子午圈曲率半径。
        if self._origin is None or abs(self._origin.lat_deg) == 90:
            raise ValueError("需要有效的非极点 ENU 原点")
        lat = math.radians(self._origin.lat_deg)
        e2 = 0.00669437999014
        d = 1 - e2 * math.sin(lat) ** 2
        east = 6378137 * math.cos(lat) / math.sqrt(d)
        north = 6378137 * (1 - e2) / d ** 1.5
        return east, north

    def wgs84_to_enu(self, lat_deg, lon_deg):
        east, north = self._scale()
        point = WGS84Point(lat_deg=lat_deg, lon_deg=lon_deg)
        delta = (point.lon_deg - self._origin.lon_deg + 180) % 360 - 180
        return math.radians(delta) * east, math.radians(point.lat_deg - self._origin.lat_deg) * north

    def enu_to_wgs84(self, x_e_m, y_n_m):
        east, north = self._scale()
        point = LocalENUPoint(x_e_m=x_e_m, y_n_m=y_n_m)
        lat = self._origin.lat_deg + math.degrees(point.y_n_m / north)
        lon = self._origin.lon_deg + math.degrees(point.x_e_m / east)
        result = WGS84Point(lat_deg=lat, lon_deg=(lon + 180) % 360 - 180)
        return result.lat_deg, result.lon_deg
