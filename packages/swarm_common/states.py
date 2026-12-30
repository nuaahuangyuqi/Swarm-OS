"""M0 §6.2 只判断下一状态，计时和进程回收由宿主负责。"""
from collections.abc import Iterable, Mapping

from .models import InstanceSlot, RunParticipant, RunStatus


def evaluate_run_status(current_status: RunStatus,
                        instances: Mapping[str, InstanceSlot] | Iterable[InstanceSlot],
                        participants: Mapping[str, RunParticipant] | Iterable[RunParticipant],
                        *, stop_requested=False, all_lost_duration_s=0.0) -> RunStatus:
    if current_status in ("SUCCEEDED", "DEGRADED", "FAILED", "STOPPED"):
        return current_status
    if isinstance(instances, Mapping):
        instances = instances.values()
    if isinstance(participants, Mapping):
        participants = participants.values()
    slots = {item.status for item in instances}
    devices = {item.status for item in participants}
    live = slots & {"STARTING", "RUNNING", "STOPPING"}

    if stop_requested or current_status == "STOPPING":
        return "STOPPING" if current_status != "STOPPING" or live else "STOPPED"
    if "FAILED" in slots:
        return "FAILED"

    online = slots - {"LOST"}
    if (devices == {"LOST"} and all_lost_duration_s >= 15.0
            or devices == {"DETACHED"}
            or online and not live and devices and not devices & {"ACTIVE", "HOLDING"}):
        return "FAILED"
    # 只有 Ground 收齐激活回执后才能放行，实例状态不能替代启动屏障。
    if current_status == "STARTING":
        return "STARTING"
    if online == {"SUCCEEDED"} and devices & {"LOST", "DETACHED", "HOLDING"}:
        return "DEGRADED"
    if slots == {"SUCCEEDED"} and devices <= {"ACTIVE"}:
        return "SUCCEEDED"
    return "RUNNING"


def aggregate_effective_capabilities(
    hardware: Iterable[str],
    running_services: Iterable[Iterable[str]],
    active_primitives: Iterable[tuple[str, Iterable[str]]],
) -> list[str]:
    capabilities = set(hardware)
    providers = {}
    for tags in running_services:
        for tag in tags:
            if tag.startswith("control."):
                raise ValueError(f"服务不能提供 {tag}")
            capabilities.add(tag)
    for package, tags in active_primitives:
        for tag in tags:
            if tag.startswith("control."):
                if (tag in capabilities and providers.get(tag) != package
                        and (tag in providers or not tag.startswith("control.l1_"))):
                    raise ValueError(f"{tag} 存在多个激活提供者")
                providers[tag] = package
            capabilities.add(tag)
    return sorted(capabilities)
