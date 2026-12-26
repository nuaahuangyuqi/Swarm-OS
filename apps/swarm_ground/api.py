import secrets
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from swarm_common import AgentID, Wire

from .preflight import GroundError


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
                       allow_methods=["GET", "POST"], allow_headers=["Authorization", "Content-Type"])

    def authenticate(authorization: str = Header("")):
        if not secrets.compare_digest(authorization.encode(), f"Bearer {config.operator_token}".encode()):
            raise HTTPException(401, "无效的操作员凭据", headers={"WWW-Authenticate": "Bearer"})

    @app.exception_handler(GroundError)
    async def failure(request, exc):
        return JSONResponse(exc.body, status_code=409)

    api = APIRouter(prefix="/api", dependencies=[Depends(authenticate)])
    scheduler, link = ground.scheduler, ground.link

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
