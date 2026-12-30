from dataclasses import dataclass, field
from pathlib import Path

import yaml

from swarm_comm.config import CommConfig
from swarm_common.coords import LocalFrameOffset


@dataclass
class AgentConfig:
    agent_id: str
    device_id: str
    device_token: str = field(repr=False)
    source_type: str
    adapter_type: str
    ground_url: str
    packages_dir: Path
    builtin_primitives_dir: Path
    default_active_primitives: dict[str, str]
    comm_config: CommConfig
    tls_ca_cert: str | None = None
    local_frame_offset: LocalFrameOffset | None = None
    device_type: str = "uav"
    adapter_config: dict = field(default_factory=dict)


def load_config(path: Path | str) -> AgentConfig:
    path = Path(path).resolve()
    base = path.parent.parent if path.parent.name == "configs" else path.parent
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["comm_config"] = CommConfig(**data.get("comm_config", {}))
    if data.get("tls_ca_cert"):
        data["tls_ca_cert"] = str((path.parent / data["tls_ca_cert"]).resolve())
    for key in ("packages_dir", "builtin_primitives_dir"):
        data[key] = (base / data[key]).resolve()
    if data.get("local_frame_offset") is not None:
        data["local_frame_offset"] = LocalFrameOffset(**data["local_frame_offset"])
    return AgentConfig(**data)
