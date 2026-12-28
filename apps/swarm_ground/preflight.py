"""只读预检。返回的输入快照在创建 Run 时复用。"""
from pydantic import ValidationError

from swarm_common.coords import ENUOrigin
from swarm_common.models import RunInputs


class GroundError(Exception):
    def __init__(self, code, message, **details):
        super().__init__(message)
        self.body = dict(ok=False, error_code=code, message=message, **details)


def preflight(registry, agents, package_id, agent_ids, inputs=None, enu_origin=None):
    if not agent_ids or len(set(agent_ids)) != len(agent_ids):
        raise GroundError(1001, "设备列表为空或有重复")
    for name in agent_ids:
        view = agents.get(name)
        if not view or not view["agent_online"]:
            raise GroundError(2001, "设备代理离线", agent_id=name)
        if view["conflict"] or view["reconciling"]:
            raise GroundError(2003, "设备身份冲突或清理未完成", agent_id=name)
        if not view["device_connected"] or view["telemetry_freshness"] != "FRESH":
            raise GroundError(2002, "设备断连或遥测过期", agent_id=name)
        if view["telemetry"]["rc_override"]:
            raise GroundError(2004, "飞手已接管", agent_id=name)

    pkg = registry.packages.get(package_id)
    if not pkg:
        raise GroundError(4001, "算法包未注册")
    m = pkg.manifest
    if m.kind == "primitive":
        raise GroundError(1001, "原语须通过设备激活接口启用")
    installed = {name: {p["package_id"]: p for p in agents[name]["installed_packages"]} for name in agent_ids}
    hashes = pkg.component_hashes.copy()
    if m.components.ground and "ground" not in hashes:
        raise GroundError(4002, "缺少地面组件")
    if m.components.agent:
        for name in agent_ids:
            item = installed[name].get(package_id)
            if not item or "agent" not in item["components"]:
                raise GroundError(4002, "缺少端侧组件", agent_id=name)
            digest = item.get("component_hashes", {}).get("agent")
            if not pkg.matches(item) or hashes.get("agent", digest) != digest:
                raise GroundError(4003, "版本或摘要不一致", agent_id=name)
            # Ground 无端侧源码时，首台执行节点提供本次 Run 的参考摘要。
            hashes["agent"] = digest

    raw = dict(inputs or {})
    raw.setdefault("spatial", dict(type="none", frame="LOCAL_ENU", points=[]))
    try:
        parsed = RunInputs.model_validate(raw)
    except ValidationError as exc:
        raise GroundError(1002 if exc.errors()[0]["loc"][0] == "spatial" else 1001, "空间输入或参数无效") from exc
    if parsed.spatial.type != m.inputs.spatial_type:
        raise GroundError(1002, "空间输入类型与清单不符")
    parsed.params = {**m.inputs.default_params, **parsed.params}
    origin = None
    if parsed.spatial.frame == "WGS84":
        first = agents[agent_ids[0]]["telemetry"]
        try:
            origin = ENUOrigin.model_validate(enu_origin if enu_origin is not None else
                                              dict(lat_deg=first["lat_deg"], lon_deg=first["lon_deg"]))
        except ValidationError as exc:
            raise GroundError(1002, "需要有效的 WGS84 原点") from exc

    # 仅集中式由地面组件代参与设备声明能力。其他模式按端侧组件核验。
    component = m.components.ground if m.decision_mode == "centralized" else m.components.agent
    required = set(component.required_capabilities) if component else set()
    suggestions = []
    for name in agent_ids:
        for tag in sorted(required.difference(agents[name]["effective_capabilities"])):
            choices = registry.providers(tag, installed[name])
            if not choices:
                raise GroundError(3001, "缺少可用能力", agent_id=name, capability=tag)
            for choice in choices:
                provider = choice.manifest
                suggestions.append(dict(agent_id=name, capability=tag, package_id=provider.package_id,
                                        version=provider.version, action="run.start" if provider.kind == "service"
                                        else "primitive.activate"))
    if suggestions:
        raise GroundError(3002, "需先启动服务或激活原语", suggested_actions=suggestions)
    return parsed, origin, hashes
