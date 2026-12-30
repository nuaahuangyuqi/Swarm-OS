import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import Field, model_validator

from . import Wire
from .coords import SpatialType

Capability = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$")]
DecisionMode = Literal["centralized", "hybrid", "distributed"]
PackageKind = Literal["main_task", "service", "primitive"]
Role = Literal["ground", "agent"]


class ManifestInputs(Wire):
    spatial_type: SpatialType
    default_params: dict = Field(default_factory=dict)


class Component(Wire):
    entrypoint: str = Field(min_length=1)
    required_capabilities: list[Capability] = Field(default_factory=list)
    provided_capabilities: list[Capability] = Field(default_factory=list)
    shared_files: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_entrypoint(self):
        module, _, attr = self.entrypoint.partition(":")
        if not attr.isidentifier() or not all(part.isidentifier() for part in module.split(".")):
            raise ValueError("入口必须为 module:attr")
        return self


class Components(Wire):
    ground: Component | None = None
    agent: Component | None = None


class PackageManifest(Wire):
    manifest_version: str
    package_id: str
    name: str
    version: str
    kind: PackageKind
    decision_mode: DecisionMode | None = None
    inputs: ManifestInputs
    components: Components
    shared_files: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_contract(self):
        if not (self.components.ground or self.components.agent):
            raise ValueError("至少需要一个组件入口")
        if self.kind == "main_task" and self.decision_mode is None:
            raise ValueError("主任务必须指定 decision_mode")
        if self.kind == "primitive" and self.components.ground:
            raise ValueError("原语只允许 agent 组件")
        if self.kind != "main_task" and self.decision_mode is not None:
            raise ValueError("服务和原语不能指定 decision_mode")
        if self.decision_mode is not None:
            expected = {"centralized": {"ground"}, "hybrid": {"ground", "agent"},
                        "distributed": {"agent"}}[self.decision_mode]
            if {role for role, component in self.components if component} != expected:
                raise ValueError("决策模式与组件组合不匹配")
        if self.kind != "main_task" and self.inputs.spatial_type != "none":
            raise ValueError("服务和原语不接受空间输入")
        if self.kind == "service":
            for _, component in self.components:
                if component:
                    tags = component.required_capabilities + component.provided_capabilities
                    if any(tag.startswith("control.") for tag in tags):
                        raise ValueError("服务不能声明 control.*")
        return self


def load_manifest(path: Path) -> PackageManifest:
    return PackageManifest.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def compute_manifest_hash(manifest: PackageManifest) -> str:
    data = json.dumps(manifest.model_dump(mode="json"), sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(data.encode()).hexdigest()[:16]


def compute_component_hashes(package_dir: Path, manifest: PackageManifest) -> dict[str, str]:
    root = package_dir.resolve()
    hashes = {}
    for role, component in manifest.components:
        if component is None:
            continue
        # module:main 可以指单文件或含 __init__.py 的组件包。
        module = component.entrypoint.split(":")[0]
        path = root / (module if module.endswith(".py") else module.replace(".", "/"))
        if not path.resolve().is_relative_to(root):
            raise ValueError("入口超出包目录")
        if path.is_dir():
            files = set(path.rglob("*.py"))
        else:
            entry = path.with_suffix(".py")
            if not entry.is_file():
                continue
            # 并列 ground.py / agent.py 不能互相污染摘要。
            if entry.parent == root:
                files = {entry}
            else:
                files = set(entry.parent.rglob("*.py"))
        for name in manifest.shared_files + component.shared_files:
            file = root / name
            resolved = file.resolve()
            if (Path(name).is_absolute() or ".." in Path(name).parts or not resolved.is_relative_to(root)
                    or {"__pycache__", ".venv"}.intersection(Path(name).parts + resolved.relative_to(root).parts)
                    or file.suffix != ".py" or resolved.suffix != ".py" or not file.is_file()):
                raise ValueError(f"无效的共享源码路径: {name}")
            files.add(file)
        digest = hashlib.sha256()
        file_count = 0
        for file in sorted(files, key=lambda f: f.relative_to(root).as_posix()):
            relative = file.relative_to(root)
            if {"__pycache__", ".venv"}.intersection(relative.parts):
                continue
            if file.suffix != ".py" or not file.resolve().is_relative_to(root):
                raise ValueError(f"无效的包内源码路径: {relative}")
            file_count += 1
            data = file.read_bytes().replace(b"\r\n", b"\n")
            digest.update(relative.as_posix().encode() + b"\0")
            digest.update(len(data).to_bytes(8, "big"))
            digest.update(data)
        if not file_count:
            raise ValueError(f"组件目录无源码: {path}")
        hashes[role] = "sha256:" + digest.hexdigest()[:16]
    return hashes
