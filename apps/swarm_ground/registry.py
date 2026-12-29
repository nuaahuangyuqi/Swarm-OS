from dataclasses import dataclass
from pathlib import Path

from swarm_common.models import InstalledPackageSummary
from swarm_common.manifest import PackageManifest, compute_component_hashes, compute_manifest_hash, load_manifest


@dataclass
class Package:
    directory: Path
    manifest: PackageManifest
    manifest_hash: str
    component_hashes: dict[str, str]

    def identity(self):
        return dict(package_id=self.manifest.package_id, kind=self.manifest.kind, version=self.manifest.version,
                    manifest_hash=self.manifest_hash, component_hashes=self.component_hashes)

    def matches(self, item):
        digest = item.get("component_hashes", {}).get("agent")
        return (self.manifest.components.agent is not None and "agent" in item.get("components", [])
                and bool(digest) and self.component_hashes.get("agent", digest) == digest
                and all(item.get(k) == v for k, v in self.identity().items() if k != "component_hashes"))


class PackageRegistry:
    def __init__(self, directory):
        self.packages = {}
        for path in sorted(Path(directory).rglob("manifest.yaml")):
            m = load_manifest(path)
            if m.package_id in self.packages:
                raise ValueError(f"重复的 package_id {m.package_id}")
            self.packages[m.package_id] = Package(path.parent, m, compute_manifest_hash(m),
                                                  compute_component_hashes(path.parent, m))

    def providers(self, capability, installed=None):
        return [p for p in self.packages.values() if p.manifest.kind in ("service", "primitive")
                and p.manifest.components.agent
                and capability in p.manifest.components.agent.provided_capabilities
                and (installed is None or p.matches(installed.get(p.manifest.package_id, {})))]

    def valid_service(self, item):
        pkg = self.packages.get(item["package_id"])
        return bool(pkg and pkg.manifest.kind == "service" and pkg.matches(item))

    def catalog(self):
        entries = []
        for summary in self.list():
            manifest = self.packages[summary.package_id].manifest
            required = {tag for role in summary.components
                        for tag in getattr(manifest.components, role).required_capabilities}
            entries.append(dict(**summary.model_dump(exclude={"is_builtin", "active_as_primitive"}),
                                name=manifest.name, decision_mode=manifest.decision_mode,
                                spatial_type=manifest.inputs.spatial_type, default_params=manifest.inputs.default_params,
                                required_capabilities=sorted(required)))
        return entries

    def list(self):
        summaries = []
        for pkg in self.packages.values():
            parts = pkg.manifest.components
            roles = [role for role in ("ground", "agent") if getattr(parts, role)]
            tags = {tag for role in roles for tag in getattr(parts, role).provided_capabilities}
            summaries.append(InstalledPackageSummary(
                **pkg.identity(), components=roles, provided_capabilities=sorted(tags),
                is_builtin="builtin_primitives" in pkg.directory.parts))
        return summaries
