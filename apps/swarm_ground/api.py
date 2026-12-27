import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import Field, field_validator

from swarm_common import AgentID, Wire

from .preflight import GroundError


class DeviceUpdate(Wire):
    device_id: str | None = None
    adapter_type: str | None = None
    source_type: Literal["sim", "real"] | None = None
    endpoint: str | None = None
    device_token: str | None = Field(default=None, exclude=True, repr=False)

    @field_validator("device_token")
    @classmethod
    def valid_token(cls, value):
        # GroundServer 使用 compare_digest 比较字符串，只支持 ASCII。
        if not value or not value.strip() or not value.isascii():
            raise ValueError("需要非空 ASCII 凭据")
        return value


class DeviceCreate(DeviceUpdate):
    agent_id: AgentID
    device_token: str = Field(exclude=True, repr=False)


class Start(Wire):
    package_id: str
    agent_ids: list[AgentID]
    inputs: dict | None = None
    enu_origin: dict | None = None


class EmergencyRequest(Wire):
    scope: Literal["DEVICE", "TASK"]
    action: Literal["land", "hold"]
    run_id: str | None = None


class PrimitiveRequest(Wire):
    package_id: str
    capability: str
    version: str
    enabled: bool


def mount(ground):
    app = ground.app
    config = ground.config
    app.add_middleware(CORSMiddleware, allow_origins=config.allowed_origins,
                       allow_methods=["GET", "POST", "PUT", "DELETE"], allow_headers=["Authorization", "Content-Type"])

    def authenticate(authorization: str = Header("")):
        if not secrets.compare_digest(authorization.encode(), f"Bearer {config.operator_token}".encode()):
            raise HTTPException(401, "无效的操作员凭据", headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(GroundError)
    async def failure(request, exc):
        return JSONResponse(exc.body, status_code=409)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, exc):
        # 默认 422 可能包含整个输入对象，不能回显设备凭据。
        if request.url.path.startswith("/api/devices"):
            return JSONResponse({"detail": "设备参数无效，请检查代理 ID、类型和非空 ASCII 凭据"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    api = APIRouter(prefix="/api", dependencies=[Depends(authenticate)])
    scheduler, link = ground.scheduler, ground.link

    def device(agent_id):
        if agent_id not in link.nodes:
            raise HTTPException(404, "未知设备")
        return link.nodes[agent_id]

    @api.post("/devices")
    async def register(body: DeviceCreate):
        link.register(body.agent_id, body.device_token, body.model_dump(exclude={"agent_id"}, exclude_unset=True))
        return {"ok": True}

    @api.put("/devices/{agent_id}")
    async def update(agent_id: AgentID, body: DeviceUpdate):
        node = device(agent_id)
        link.metadata.setdefault(agent_id, {}).update(body.model_dump(exclude_unset=True))
        if body.device_token is not None and body.device_token != node.token:
            node.token = body.device_token
            await link.disconnect(node)
        return {"ok": True}

    @api.post("/devices/{agent_id}/disconnect")
    async def disconnect(agent_id: AgentID):
        await link.disconnect(device(agent_id))
        return {"ok": True}

    @api.delete("/devices/{agent_id}")
    async def remove(agent_id: AgentID):
        node = device(agent_id)
        if agent_id in link.state.cleaning or scheduler.uses_device(agent_id):
            raise GroundError(5001, "设备正在执行任务、运行服务或清理中", agent_id=agent_id)
        await link.disconnect(node, remove=True)
        return {"ok": True}

    @api.get("/state")
    async def state():
        return ground.snapshot()

    @api.get("/packages")
    async def packages():
        return dict(packages=ground.registry.list(), installed_packages={
            name: link.installed.get(name, []) for name, node in link.nodes.items() if node.online})

    @api.post("/runs/preflight")
    async def check(body: Start):
        try:
            scheduler.check(**body.model_dump())
        except GroundError as exc:
            return exc.body
        return {"ok": True}

    @api.post("/runs")
    async def start(body: Start):
        return await scheduler.start(**body.model_dump())

    @api.post("/runs/{run_id}/stop")
    async def stop(run_id: str):
        return await scheduler.stop(run_id)

    @api.post("/agents/{agent_id}/emergency")
    async def emergency(agent_id: str, body: EmergencyRequest):
        return await link.emergency(agent_id, **body.model_dump())

    @api.post("/agents/{agent_id}/resume")
    async def resume(agent_id: str):
        result = await link.command(agent_id, scheduler.current_main_run, "control.basic", "resume", {})
        return result.ack.wire() if result.ack else dict(status=result.outcome)

    @api.post("/agents/{agent_id}/primitives")
    async def primitive(agent_id: str, body: PrimitiveRequest):
        return await link.rpc(agent_id, "primitive.activate", None, **body.model_dump())

    @api.post("/agents/{agent_id}/clear-conflict")
    async def clear(agent_id: str):
        if agent_id not in link.nodes:
            raise HTTPException(404, "未知设备")
        ground.server.clear_conflict(agent_id)
        return {"ok": True}

    app.include_router(api)
    app.websocket("/ws/ui")(ground.store.observe)
