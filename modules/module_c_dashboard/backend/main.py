"""Unified FastAPI application entrypoint mounting Hub + Module C."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.staticfiles import StaticFiles

from hub.a_ws_gateway import RobotWSGateway
from hub.b_pms_bridge import BPmsBridge
from hub.checkin_fsm import CheckinFsmManager
from hub.config import HubConfig, now_iso
from hub.d_dialogue_client import DDialogueClient
from hub.db import HubDatabase
from hub.event_bus import EventBus
from hub.head_screen_mapper import HeadScreenCoordinator
from hub.mutex_lock import RobotMutexLock
from hub.program_runner import ProgramRunner
from hub.reception import ReceptionDispatcher
from hub.whitelist_sync import WhitelistSyncManager
from modules.module_a_nav.mock_robot import MockRobotClient

from .auth import require_manager, shared_hotel
from .routes import router as module_c_router


DEFAULT_FRONTEND_DIST = Path(__file__).resolve().parent.parent / "frontend" / "dist"


def mount_frontend_dist(app: FastAPI, dist_dir: Path | None = None) -> bool:
    """Serve built Vite assets and SPA fallback when frontend/dist exists."""
    target = (dist_dir or DEFAULT_FRONTEND_DIST).resolve()
    index_file = target / "index.html"
    if not index_file.is_file():
        return False

    assets_dir = target / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="frontend-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str):
        clean = full_path.lstrip("/")
        if (
            clean == "api"
            or clean.startswith("api/")
            or clean == "ws"
            or clean.startswith("ws/")
            or clean == "pms"
            or clean.startswith("pms/")
        ):
            raise HTTPException(status_code=404, detail="not_found")
        if clean:
            candidate = (target / clean).resolve()
            if candidate != index_file and candidate.is_relative_to(target) and candidate.is_file():
                return FileResponse(candidate)
        # A cached shell can keep pointing to a previous release's hashed assets.
        return FileResponse(index_file, headers={"Cache-Control": "no-store"})

    return True


def create_app(
    config: HubConfig | None = None,
    *,
    start_background_tasks: bool = True,
    pms_http_client: httpx.AsyncClient | None = None,
    dialogue_http_client: httpx.AsyncClient | None = None,
    scheduler_poll_sec: float = 1.0,
    frontend_dist_dir: Path | None = None,
) -> FastAPI:
    """Assemble the single-process FastAPI app combining Hub and Module C."""
    cfg = config or HubConfig.from_env()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        db = HubDatabase(cfg.hub_db_path)
        db.initialize(default_guest_floors=cfg.default_floor_whitelist)

        event_bus = EventBus(db=db)
        mutex_lock = RobotMutexLock()
        robot_gateway = RobotWSGateway(cfg, event_bus, mutex_lock, db=db)
        reception = ReceptionDispatcher(robot_gateway, event_bus, mutex_lock)
        pms_bridge = BPmsBridge(
            cfg, event_bus, mutex_lock, http_client=pms_http_client,
            can_receive=reception.can_receive, on_task_claimed=reception.execute,
        )
        dialogue_client = DDialogueClient(cfg, http_client=dialogue_http_client)
        checkin_fsm = CheckinFsmManager(
            cfg,
            db,
            event_bus,
            mutex_lock,
            robot_gateway,
            dialogue_client,
        )
        whitelist_sync = WhitelistSyncManager(db, event_bus, robot_gateway)
        program_runner = ProgramRunner(
            cfg,
            db,
            event_bus,
            mutex_lock,
            robot_gateway,
            dialogue_client,
            scheduler_poll_sec=scheduler_poll_sec,
        )

        app.state.config = cfg
        app.state.db = db
        app.state.event_bus = event_bus
        app.state.mutex_lock = mutex_lock
        app.state.robot_gateway = robot_gateway
        app.state.pms_bridge = pms_bridge
        app.state.reception = reception
        reception.bridge = pms_bridge
        robot_gateway.on_checkin_interrupt = checkin_fsm.interrupt

        async def _on_nav_arrived(info: dict[str, Any]) -> None:
            await dialogue_client.notify_service_completed(
                "nav_arrived",
                session_id=str(info.get("task_id") or "nav_arrived"),
                lang=str(info.get("lang") or "zh"),
            )

        robot_gateway.on_nav_arrived = _on_nav_arrived
        app.state.dialogue_client = dialogue_client
        app.state.checkin_fsm = checkin_fsm
        app.state.whitelist_sync = whitelist_sync
        app.state.program_runner = program_runner
        head_screen = HeadScreenCoordinator(robot_gateway, enabled=cfg.head_screen_enabled)
        app.state.head_screen = head_screen
        app.state.mock_robot = None
        app.state.screen_state = {
            "action": "IDLE",
            "lang": "zh",
            "duration_sec": 1,
            "title": "嘉兴南湖雷迪森酒店",
            "subtitle": "智能迎宾助手为您服务",
            "countdown_sec": None,
            "timestamp": now_iso(),
        }

        def _on_dialogue_metric(evt: dict[str, Any]) -> None:
            db.insert_dialogue_metric(evt)

        def _on_screen_action(evt: dict[str, Any]) -> None:
            payload = dict(evt.get("payload") or {})
            payload["timestamp"] = evt.get("timestamp") or now_iso()
            payload["event_id"] = evt.get("event_id")
            app.state.screen_state = payload
            head_screen.handle_screen_action(payload)

        event_bus.register_handler("dialogue_turn_metrics", _on_dialogue_metric)
        event_bus.register_handler("ui_screen_action", _on_screen_action)

        mock_robot: MockRobotClient | None = None

        await checkin_fsm.recover()
        await pms_bridge.recover(inspect_b=start_background_tasks or pms_http_client is not None)
        expiry = None
        if start_background_tasks:
            expiry = asyncio.create_task(checkin_fsm.scan_loop(), name="hub-checkin-deadlines")
            if shared_hotel(cfg):
                await robot_gateway.hold_until_safe_heartbeat()
            await robot_gateway.start()
            await pms_bridge.start()
            await program_runner.start_scheduler()
            if cfg.mock_robot_enabled:
                connect_host = "127.0.0.1" if cfg.hub_host == "0.0.0.0" else cfg.hub_host
                mock_robot = MockRobotClient(
                    ws_url=f"ws://{connect_host}:{cfg.hub_port}/ws/robot",
                    device_id=cfg.robot_device_id,
                    token=cfg.robot_device_token,
                    heartbeat_interval_sec=cfg.robot_heartbeat_interval_sec,
                    heartbeat_timeout_sec=cfg.robot_heartbeat_timeout_sec,
                )
                app.state.mock_robot = mock_robot
                await mock_robot.start()

        try:
            yield
        finally:
            if expiry:
                expiry.cancel()
                with suppress(asyncio.CancelledError):
                    await expiry
            if mock_robot is not None:
                await mock_robot.stop()
            await head_screen.close()
            await program_runner.stop_scheduler()
            await pms_bridge.stop()
            await robot_gateway.stop()
            await dialogue_client.close()
            db.close()

    app = FastAPI(
        title="Hotel Competition Hub + Module C",
        version="0.3.0",
        lifespan=lifespan,
    )

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, exc: RequestValidationError):
        if request.scope.get("path", "").startswith(("/api/checkin/", "/api/alerts/", "/api/reception/")):
            return JSONResponse({"detail": "invalid_business_request"}, status_code=422)
        return await request_validation_exception_handler(request, exc)

    allow_origins = [origin for origin in cfg.hub_cors_origins if origin not in {"*", "null"}]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allow_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/api/health")
    async def health(request: Request) -> dict[str, Any]:
        db_ok = app.state.db.check_health()
        result = {
            "status": "ok" if db_ok else "degraded",
            "deploy_mode": cfg.deploy_mode,
            "mock_robot_enabled": cfg.mock_robot_enabled,
            "timestamp": now_iso(),
            "db_ok": db_ok,
            "robot": app.state.robot_gateway.snapshot(),
            "mutex": app.state.mutex_lock.snapshot(),
            "pms": app.state.pms_bridge.snapshot(),
        }
        if shared_hotel(cfg):
            if request.headers.get("authorization"):
                await require_manager(request)
            else:
                result.pop("mutex")
                for name in ("robot", "pms"):
                    result[name] = {"online": result[name]["online"]}
        return result

    @app.websocket("/ws/robot")
    async def robot_ws(websocket: WebSocket) -> None:
        await app.state.robot_gateway.handle_websocket(websocket)

    app.include_router(module_c_router)
    mount_frontend_dist(app, frontend_dist_dir)
    return app


app = create_app()
