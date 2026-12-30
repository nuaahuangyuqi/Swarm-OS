import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Header
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import Field, field_validator, model_validator
from starlette.exceptions import HTTPException

from swarm_common import AgentID, Wire
from swarm_common.models import PrimitiveActivate

from .config import validate_token
from .scheduler import TERMINAL
from .manual import PACKAGE, mount_manual
from .preflight import GroundError


class DeviceUpdate(Wire):
    device_id: str | None = Field(default=None, min_length=1)
    device_type: str | None = Field(default=None, min_length=1)
    source_type: Literal["sim", "real"] | None = None
    device_token: str | None = Field(default=None, exclude=True, repr=False)

    @field_validator("device_token")
    @classmethod
    def valid_token(cls, value):
        return validate_token(value)

    @model_validator(mode="after")
    def nonempty(self):
        if not self.model_fields_set or any(getattr(self, k) is None for k in self.model_fields_set):
            raise ValueError("请提供有效的设备字段")
        return self


class DeviceCreate(DeviceUpdate):
    agent_id: AgentID
    device_token: str = Field(exclude=True, repr=False)
    device_type: str = Field(default="uav", min_length=1)
    source_type: Literal["sim", "real"] = "sim"


class Start(Wire):
    package_id: str
    version: str
    participants: list[AgentID]
    inputs: dict | None = None
    enu_origin: dict | None = None

    @field_validator("package_id")
    @classmethod
    def regular_package(cls, value):
        if value == PACKAGE:
            raise ValueError("请通过单机控制申请")
        return value


class Reason(Wire):
    reason: str = ""


class EmergencyRequest(Wire):
    scope: Literal["DEVICE", "TASK"]
    action: Literal["land", "hold"]
    target_run_id: str | None = Field(default=None, min_length=1)
    reason: str | None = None

    @model_validator(mode="after")
    def check_target(self):
        if (self.scope == "TASK") != (self.target_run_id is not None):
            raise ValueError("仅任务级急停必须提供 target_run_id")
        return self


class Resume(Wire):
    run_id: str | None = Field(default=None, min_length=1)


def mount(ground):
    app = ground.app
    config = ground.config
    app.add_middleware(CORSMiddleware, allow_origins=config.allowed_origins,
                       allow_methods=["GET", "POST", "PUT", "DELETE"], allow_headers=["Authorization", "Content-Type"])

    def authenticate(authorization: str = Header("")):
        if not secrets.compare_digest(authorization.encode(), f"Bearer {config.operator_token}".encode()):
            raise HTTPException(401, headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        reason = {401: "UNAUTHORIZED", 404: "AGENT_NOT_FOUND"}.get(exc.status_code, "HTTP_ERROR")
        return JSONResponse(dict(error_code=None, reason=reason, message=str(exc.detail), detail=None),
                            status_code=exc.status_code, headers=exc.headers)

    @app.exception_handler(GroundError)
    async def failure(request, exc):
        code = exc.body["error_code"]
        if code in (1001, 1002, 1003):
            status = 422
        elif code in (4001, 5002):
            status = 404
        elif code in (3003, 5003):
            status = 503
        else:
            status = 409
        return JSONResponse(exc.body, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        # 所有路径均禁止回显校验器携带的原始输入。
        if any(error["loc"][:2] == ("body", "enu_origin") for error in exc.errors()):
            return await failure(request, GroundError(1002, "原点参数无效"))
        return await failure(request, GroundError(1001, "请求参数无效"))

    @app.exception_handler(Exception)
    async def internal_error(request, exc):
        return JSONResponse(GroundError(5003, "内部执行异常").body, status_code=500)

    api = APIRouter(prefix="/api", dependencies=[Depends(authenticate)])
    scheduler, link = ground.scheduler, ground.link

    def device(agent_id):
        if agent_id not in link.nodes:
            raise HTTPException(404, "未知设备")
        return link.nodes[agent_id]

    @api.post("/devices", status_code=201)
    async def register(body: DeviceCreate):
        metadata = body.model_dump(exclude={"agent_id"})
        metadata["device_id"] = body.device_id or "dev-" + body.agent_id.removeprefix("agt-")
        link.register(body.agent_id, body.device_token, metadata)
        return dict(agent_id=body.agent_id, registered=True, **metadata)

    @api.put("/devices/{agent_id}")
    async def update(agent_id: AgentID, body: DeviceUpdate):
        node = device(agent_id)
        link.metadata.setdefault(agent_id, {}).update(body.model_dump(exclude_unset=True))
        rotated = body.device_token is not None and body.device_token != node.token
        if rotated:
            node.token = body.device_token
            await link.disconnect(node)
        return dict(agent_id=agent_id, updated=True, token_rotated=rotated)

    @api.post("/devices/{agent_id}/disconnect")
    async def disconnect(agent_id: AgentID, body: Reason = Reason()):
        await link.disconnect(device(agent_id), reason=body.reason)
        return dict(agent_id=agent_id, disconnected=True)

    @api.delete("/devices/{agent_id}")
    async def remove(agent_id: AgentID):
        node = device(agent_id)
        if agent_id in link.state.cleaning or scheduler.uses_device(agent_id):
            raise GroundError(5001, "设备正在执行任务、运行服务或清理中", reason="DEVICE_BUSY", agent_id=agent_id)
        await link.disconnect(node, remove=True)
        return dict(agent_id=agent_id, deleted=True)

    @api.get("/state")
    async def state():
        return ground.snapshot()

    @api.get("/packages")
    async def packages():
        return dict(ground_packages=ground.registry.list(), package_catalog=ground.registry.catalog(), agent_packages={
            name: link.installed.get(name, []) for name, node in link.nodes.items() if node.online})

    @api.post("/runs/preflight")
    async def check(body: Start):
        try:
            _, origin, _ = scheduler.check(**body.model_dump())
        except GroundError as exc:
            if exc.body["error_code"] != 3002:
                raise
            return dict(ok=False, error_code=3002, locked_enu_origin=None, message=str(exc), **exc.body["detail"])
        return dict(ok=True, error_code=None, locked_enu_origin=origin, missing_capabilities=[],
                    suggested_actions=[], message="预检通过")

    @api.post("/runs", status_code=201)
    async def start(body: Start):
        return await scheduler.start(**body.model_dump(), wait=False)

    @api.post("/runs/{run_id}/stop")
    async def stop(run_id: str, body: Reason = Reason()):
        run = scheduler.current_main_run
        if run and run.run_id == run_id and run.package_id == PACKAGE and run.status not in TERMINAL:
            raise GroundError(5001, "请在单机面板释放控制权或使用安全控制")
        return await scheduler.stop(run_id, body.reason, wait=False)

    @api.post("/agents/{agent_id}/emergency")
    async def emergency(agent_id: AgentID, body: EmergencyRequest):
        device(agent_id)
        return await link.emergency(agent_id, **body.model_dump())

    @api.post("/agents/{agent_id}/resume")
    async def resume(agent_id: AgentID, body: Resume = Resume()):
        node = device(agent_id)
        run = scheduler.current_main_run
        if (node.sync and node.sync.control_state == "DETACHED") or (node.latest and node.latest["rc_override"]):
            raise GroundError(2004, "已脱离控制或飞手接管", control_state=node.sync.control_state if node.sync else None)
        if (not run or run.package_id == PACKAGE or run.status != "RUNNING"
                or (body.run_id is not None and body.run_id != run.run_id)):
            raise GroundError(6001, "当前设备未获本任务授权")
        result = await link.command(agent_id, run, "control.basic", "resume", {})
        if result.outcome == "REJECTED":
            raise GroundError(result.error_code or 2003, result.message or "恢复条件不满足")
        if result.outcome == "NOT_SENT":
            raise GroundError(2001, "恢复指令未发送")
        return dict(agent_id=agent_id, outcome=result.outcome, error_code=result.error_code, message=result.message)

    @api.post("/agents/{agent_id}/primitives")
    async def primitive(agent_id: AgentID, body: PrimitiveActivate):
        async with scheduler.lock:
            node = device(agent_id)
            if node.conflict or agent_id in link.state.cleaning:
                raise GroundError(2003, "设备冲突或正在清理")
            if scheduler.uses_device(agent_id):
                raise GroundError(5001, "设备已被任务占用")
            reply = await link.rpc(agent_id, "primitive.activate", None, **body.model_dump())
        if reply["status"] != "ACCEPTED":
            raise GroundError(reply.get("error_code") or 5003, "原语切换失败")
        return dict(agent_id=agent_id, status=reply["status"], effective_capabilities=reply["effective_capabilities"])

    @api.post("/agents/{agent_id}/clear-conflict")
    async def clear(agent_id: AgentID):
        device(agent_id)
        ground.server.clear_conflict(agent_id)
        return dict(agent_id=agent_id, conflict_cleared=True)

    mount_manual(ground)
    app.include_router(api)
    app.websocket("/ws/ui")(ground.store.observe)
