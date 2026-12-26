from dataclasses import dataclass
from pathlib import Path

import yaml

from swarm_comm.config import CommConfig


@dataclass
class GroundConfig:
    listen_host: str
    listen_port: int
    operator_token: str
    allowed_origins: list[str]
    ground_packages_dir: Path
    devices: dict[str, str]
    comm_config: CommConfig
    ssl_certfile: str | None = None
    ssl_keyfile: str | None = None


def load_config(path: str | Path) -> GroundConfig:
    path = Path(path).resolve()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    base = path.parent.parent if path.parent.name == "configs" else path.parent
    data["ground_packages_dir"] = (base / data["ground_packages_dir"]).resolve()
    data["comm_config"] = CommConfig(**data.get("comm_config", {}))
    if not data["operator_token"]:
        raise ValueError("operator_token 不能为空")
    return GroundConfig(**data)
