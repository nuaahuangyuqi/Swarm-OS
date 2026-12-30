"""本地预部署清单与进程内原语。只加载配置或调度明确选中的插件。"""
import asyncio
import importlib.util
import inspect
import sys
from dataclasses import dataclass
from pathlib import Path

from swarm_common.manifest import PackageManifest, compute_component_hashes, compute_manifest_hash, load_manifest
from swarm_common.models import InstalledPackageSummary
from swarm_common.states import aggregate_effective_capabilities


@dataclass
class Package:
    directory: Path
    manifest: PackageManifest
    summary: InstalledPackageSummary


async def invoke(func, *args, timeout=0.3):
    # 超时不会强杀后台线程。设备输出仍须通过仲裁器的令牌检查。
    async with asyncio.timeout(timeout):
        if inspect.iscoroutinefunction(func):
            return await func(*args)
        return await asyncio.to_thread(func, *args)


def load_plugin(package):
    module, factory = package.manifest.components.agent.entrypoint.split(":")
    root = package.directory.resolve()
    path = root / (module if module.endswith(".py") else module.replace(".", "/"))
    path = path / "__init__.py" if path.is_dir() else path.with_suffix(".py")
    if not path.resolve().is_relative_to(root) or not path.is_file():
        raise ValueError("无效的原语入口路径")
    if compute_component_hashes(root, package.manifest) != package.summary.component_hashes:
        raise ValueError("原语源码摘要已变化")
    # 目录包需要注册父模块才能解析相对导入。按源码摘要隔离不同版本。
    digest = package.summary.component_hashes["agent"].split(":")[-1]
    name = f"_swarm_primitive_{package.summary.package_id.replace('.', '_')}_{digest}"
    spec = importlib.util.spec_from_file_location(name, path)
    plugin = importlib.util.module_from_spec(spec)
    sys.modules[name] = plugin
    try:
        spec.loader.exec_module(plugin)
        return getattr(plugin, factory)()
    except BaseException:
        sys.modules.pop(name, None)
        raise


class PrimitiveInUse(ValueError):
    pass


class PackageStore:
    def __init__(self, packages_dir, builtin_primitives_dir, hardware):
        self.hardware = hardware
        self.packages = {}
        self.plugins = {}
        builtin = Path(builtin_primitives_dir).resolve()
        paths = set(Path(packages_dir).resolve().rglob("manifest.yaml")) | set(builtin.rglob("manifest.yaml"))
        for path in sorted(paths):
            manifest = load_manifest(path)
            component = manifest.components.agent
            if not component:
                continue
            if manifest.package_id in self.packages:
                raise ValueError(f"重复包 {manifest.package_id}")
            # Agent 不要求部署同包的 Ground 源码。
            local = manifest.model_copy(update={"components": manifest.components.model_copy(update={"ground": None})})
            hashes = compute_component_hashes(path.parent, local)
            if "agent" not in hashes:
                continue
            summary = InstalledPackageSummary(
                package_id=manifest.package_id, version=manifest.version, kind=manifest.kind,
                manifest_hash=compute_manifest_hash(manifest),
                component_hashes=hashes,
                is_builtin=path.is_relative_to(builtin), components=["agent"],
                provided_capabilities=component.provided_capabilities)
            self.packages[manifest.package_id] = Package(path.parent, manifest, summary)

    @property
    def installed(self):
        return [p.summary for p in self.packages.values()]

    def check(self, cfg, capabilities):
        package = self.packages.get(cfg["package_id"])
        if not package:
            return 4001
        item = package.summary
        if cfg["kind"] != item.kind:
            return 1001
        if "agent" not in cfg.get("component_hashes", {}):
            return 4002
        if (cfg.get("version") != item.version or cfg.get("manifest_hash") != item.manifest_hash
                or cfg["component_hashes"]["agent"] != item.component_hashes["agent"]):
            return 4003
        if not set(package.manifest.components.agent.required_capabilities).issubset(capabilities):
            return 3001

    def effective(self, services=()):
        return aggregate_effective_capabilities(
            self.hardware, services, ((name, self.packages[name].summary.provided_capabilities)
                                      for name in self.plugins))

    def provider(self, tag):
        for name, plugin in self.plugins.items():
            if tag in self.packages[name].summary.provided_capabilities:
                return plugin

    async def activate(self, package_id, capability, enabled=True):
        package = self.packages[package_id]
        item = package.summary
        if "control.basic" in item.provided_capabilities:
            raise ValueError("control.basic 仅由适配器提供")
        if item.kind != "primitive" or capability not in item.provided_capabilities:
            raise ValueError("原语与能力不匹配")
        if enabled and package_id not in self.plugins:
            aggregate_effective_capabilities(self.hardware, (), (
                (name, self.packages[name].summary.provided_capabilities)
                for name in [*self.plugins, package_id]))
            if not set(package.manifest.components.agent.required_capabilities).issubset(self.effective()):
                raise ValueError("缺少下层能力")
            self.plugins[package_id] = await invoke(load_plugin, package, timeout=1)
        elif not enabled and package_id in self.plugins:
            remaining = set(self.hardware)
            for name in self.plugins:
                if name != package_id:
                    remaining.update(self.packages[name].summary.provided_capabilities)
            for name in self.plugins:
                if name != package_id and not remaining.issuperset(
                        self.packages[name].manifest.components.agent.required_capabilities):
                    raise PrimitiveInUse("其他激活原语依赖此能力")
            await invoke(self.plugins[package_id].reset)
            del self.plugins[package_id]
        item.active_as_primitive = enabled
