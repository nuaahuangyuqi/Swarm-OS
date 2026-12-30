from dataclasses import dataclass
from pathlib import Path

import yaml
from pydantic import TypeAdapter

from swarm_comm.config import CommConfig
from swarm_common import AgentID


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


def validate_token(value):
    if not isinstance(value, str) or not value or not value.isascii() or any(c.isspace() for c in value):
        raise ValueError("凭据必须是非空且不含空白的 ASCII 字符串")
    return value


def load_config(path: str | Path) -> GroundConfig:
    path = Path(path).resolve()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    base = path.parent.parent if path.parent.name == "configs" else path.parent
    data["ground_packages_dir"] = (base / data["ground_packages_dir"]).resolve()
    data["comm_config"] = CommConfig(**data.get("comm_config", {}))
    validate_token(data.get("operator_token"))
    agent_id = TypeAdapter(AgentID)
    for name, token in data["devices"].items():
        agent_id.validate_python(name, strict=True)
        validate_token(token)
    if bool(data.get("ssl_certfile")) != bool(data.get("ssl_keyfile")):
        raise ValueError("TLS 证书与密钥必须成对配置")
    return GroundConfig(**data)
