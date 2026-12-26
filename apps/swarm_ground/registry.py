from dataclasses import dataclass
from pathlib import Path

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
        return (all(item.get(k) == v for k, v in self.identity().items() if k != "component_hashes")
                and item.get("component_hashes", {}).get("agent") == self.component_hashes.get("agent"))


class PackageRegistry:
    def __init__(self, directory):
        self.packages = {}
        for path in sorted(Path(directory).rglob("manifest.yaml")):
            m = load_manifest(path)
            if m.package_id in self.packages:
                raise ValueError(f"重复的 package_id {m.package_id}")
            self.packages[m.package_id] = Package(path.parent, m, compute_manifest_hash(m),
                                                  compute_component_hashes(path.parent, m))

    def providers(self, capability):
        return [p for p in self.packages.values() if p.manifest.kind in ("service", "primitive")
                and p.manifest.components.agent
                and capability in p.manifest.components.agent.provided_capabilities]

    def valid_service(self, item):
        pkg = self.packages.get(item["package_id"])
        return bool(pkg and pkg.manifest.kind == "service" and pkg.matches(item))

    def list(self):
        return [dict(**p.identity(), manifest=p.manifest.model_dump()) for p in self.packages.values()]
