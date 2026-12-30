"""只读预检。返回的输入快照在创建 Run 时复用。"""
from pydantic import ValidationError

from swarm_common.errors import ErrorCode
from swarm_common.coords import ENUOrigin
from swarm_common.models import RunInputs


class GroundError(Exception):
    def __init__(self, code, message, *, reason=None, **details):
        super().__init__(message)
        self.body = dict(error_code=code, reason=reason or ErrorCode(code).name,
                         message=message, detail=details or None)


def preflight(registry, agents, package_id, agent_ids, inputs=None, enu_origin=None, version=None):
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
        if (view["telemetry"].get("flight_health") or {}).get("failsafe") is True:
            raise GroundError(2004, "飞控保护已触发", agent_id=name)
        if view["telemetry"]["rc_override"]:
            raise GroundError(2004, "飞手已接管", agent_id=name)

    pkg = registry.packages.get(package_id)
    if not pkg:
        raise GroundError(4001, "算法包未注册")
    m = pkg.manifest
    if version is not None and version != m.version:
        raise GroundError(4003, "请求版本与登记版本不一致")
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
        loc = exc.errors()[0]["loc"]
        if loc == ("spatial", "frame") and isinstance(raw["spatial"].get("frame"), str):
            raise GroundError(1003, "不支持的坐标系") from exc
        raise GroundError(1002 if loc[:1] == ("spatial",) else 1001, "空间输入或参数无效") from exc
    if parsed.spatial.type != m.inputs.spatial_type:
        raise GroundError(1002, "空间输入类型与清单不符")
    parsed.params = {**m.inputs.default_params, **parsed.params}
    origin = None
    if enu_origin is not None or parsed.spatial.frame == "WGS84":
        first = agents[agent_ids[0]]["telemetry"]
        try:
            origin = ENUOrigin.model_validate(enu_origin if enu_origin is not None else
                                              dict(lat_deg=first.get("lat_deg"), lon_deg=first.get("lon_deg"),
                                                   alt_amsl_m=first.get("alt_amsl_m")))
        except ValidationError as exc:
            raise GroundError(1002, "需要有效的 WGS84 原点") from exc

    # 仅集中式由地面组件代参与设备声明能力。其他模式按端侧组件核验。
    component = m.components.ground if m.decision_mode == "centralized" else m.components.agent
    required = set(component.required_capabilities) if component else set()
    missing, suggestions = [], []
    for name in agent_ids:
        for tag in sorted(required.difference(agents[name]["effective_capabilities"])):
            choices = registry.providers(tag, installed[name])
            if not choices:
                raise GroundError(3001, "缺少可用能力", agent_id=name, capability=tag)
            missing.append(dict(agent_id=name, capability=tag))
            for choice in choices:
                provider = choice.manifest
                action = "start_service" if provider.kind == "service" else "activate_primitive"
                suggestion = dict(agent_id=name, package_id=provider.package_id,
                                  version=provider.version, action_type=action)
                if suggestion not in suggestions:
                    suggestions.append(suggestion)
    if suggestions:
        raise GroundError(3002, "需先启动服务或激活原语", missing_capabilities=missing, suggested_actions=suggestions)
    return parsed, origin, hashes
