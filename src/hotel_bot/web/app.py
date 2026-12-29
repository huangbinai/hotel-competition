"""Single-process FastAPI app: zero-login Dashboard API, WS, Dialogue, Robot, PMS, Workflows."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import logging
import time
from typing import Any, Callable

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from ..analytics import build_dashboard_summary, seed_mock_showcase
from ..config import Settings
from ..db import Database
from ..dialogue.asr_corrector import AsrCorrector
from ..dialogue.engine import DialogueEngine
from ..dialogue.fast_channel import FastChannel
from ..dialogue.linksoul_adapter import LinkSoulAdapter
from ..dialogue.slow_channel import LlmCaller, SlowChannel
from ..knowledge import DiningVenue
from ..logging_setup import get_ring_buffer, setup_logging
from ..pms.adapter import BasePmsAdapter, CatalogAdapter, PmsValidationError, PurchaseAdapter, StaffTaskAdapter
from ..pms.bom import MAX_GUEST_COUNT
from ..pms.sources import FullHotelPms
from ..programs.composer import ProgramComposer
from ..programs.plan import MOTION_SECONDS, compile_plan
from ..programs.templates import builtins as program_templates
from ..robot.backend import HduHttpBackend, MockRobotBackend, RobotBackend
from ..robot.service import DANCE_CATALOG, GESTURE_CATALOG, HEAD_SCREEN_CATALOG, RobotService, dining_route_poi
from ..robot.ssh_tunnel import SshTunnelManager
from ..state import AppState
from ..workflows import WorkflowManager


logger = logging.getLogger(__name__)


class MotionPauseBody(BaseModel):
    paused: bool = Field(..., strict=True)
    reason: str = ""
    motion_revision: str = ""


class VoiceMuteBody(BaseModel):
    muted: bool


class EstopBody(BaseModel):
    reason: str = "dashboard_estop"
    motion_revision: str = ""


class GotoBody(BaseModel):
    poi_id: str
    lang: str = "zh"
    motion_revision: str = ""


class GotoDiningBody(BaseModel, extra="forbid"):
    dining_id: str = Field(..., min_length=1, strict=True)
    lang: str = "zh"
    motion_revision: str = ""


class CancelBody(BaseModel):
    return_origin: bool = Field(False, strict=True)
    lang: str = "zh"
    owner_id: str | None = None
    hold_id: str | None = None
    motion_revision: str = ""


class NavPauseBody(BaseModel):
    owner_id: str = Field(..., min_length=1)
    hold_id: str | None = None


class NavResumeBody(BaseModel):
    hold_id: str = Field(..., min_length=1)
    motion_revision: str = ""


class ActionBody(BaseModel):
    gesture_id: str
    lang: str = "zh"
    supervised: bool = Field(False, strict=True)


class TtsBroadcastBody(BaseModel):
    text: str = Field(..., min_length=1, max_length=300)
    lang: str = "zh"
    asset_id: str | None = None


class HeadScreenPlayBody(BaseModel):
    asset_id: str
    repeat: int | None = None
    priority: int = 100


class WhitelistUpdateBody(BaseModel):
    guest_floors: list[str]
    staff_floors: list[str]


class FloorCheckBody(BaseModel):
    role: str = "guest"
    floor: str


class DialogueTestBody(BaseModel):
    text: str = Field(..., min_length=1)
    session_id: str = "dev"


class BookingCreateBody(BaseModel):
    booking_ref: str = Field(..., min_length=1)
    guest_label: str = Field(..., min_length=1)
    room_no: str = Field(..., min_length=1)
    status: str = "reserved"
    check_in: str | None = None
    check_out: str | None = None
    guest_count: int | None = Field(None, ge=1, le=MAX_GUEST_COUNT, strict=True)


class RoomStatusBody(BaseModel):
    status: str
    guest_label: str = ""


class TaskCompleteBody(BaseModel):
    complete_cleaning: bool = Field(False, strict=True)


class TaskCreateBody(BaseModel):
    title: str = Field(..., min_length=1, max_length=80)
    detail: str = Field("", max_length=300)
    room_no: str = Field("", max_length=20)
    priority: str = "normal"
    assignee_type: str = "housekeeping"
    task_type: str = "custom"
    is_exception: bool = Field(False, strict=True)


class TaskBatchBody(BaseModel):
    task_ids: list[int] = Field(..., min_length=1, max_length=100)
    action: str
    complete_cleaning: bool = Field(False, strict=True)


class OpsRulesUpdateBody(BaseModel):
    rules: dict[str, Any]


class CatalogImportBody(BaseModel):
    content: str = Field(min_length=1, max_length=262144)
    token: str | None = Field(None, pattern=r"^[a-f0-9]{64}$")
    create_only: bool = Field(False, strict=True)


class CatalogStatusBody(BaseModel):
    active: bool = Field(strict=True)
    revision: int = Field(ge=0, strict=True)


class InventoryBody(BaseModel):
    operation: str
    revision: int = Field(ge=0, strict=True)
    quantity: int | None = Field(None, strict=True)
    safety: int | None = Field(None, strict=True)
    daily_bias: int | None = Field(None, strict=True)
    par_level: int | None = Field(None, strict=True)
    reorder_point: int | None = Field(None, strict=True)
    ewma_enabled: bool | None = Field(None, strict=True)
    reset_ewma: bool | None = Field(None, strict=True)
    unlinked_receipt: bool | None = Field(None, strict=True)


class PurchaseCreateBody(BaseModel):
    item: str
    revision: int = Field(ge=0, strict=True)
    quantity: int = Field(ge=1, le=1_000_000, strict=True)
    eta: str


class PurchaseUpdateBody(BaseModel):
    operation: str
    revision: int = Field(ge=0, strict=True)
    quantity: int | None = Field(None, ge=1, le=1_000_000, strict=True)
    eta: str | None = None


class ProgramCreateBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    theme: str = "custom"
    description: str = ""
    items: list[dict[str, Any]] = Field(default_factory=list, max_length=60)
    is_template: bool = Field(False, strict=True)
    revision: int | None = Field(None, gt=0, strict=True)


class ProgramStartBody(BaseModel):
    supervised: bool = Field(False, strict=True)
    static_mode: bool = Field(False, strict=True)
    revision: int | None = Field(None, gt=0, strict=True)


class ProgramGenerateBody(BaseModel):
    brief: str = Field(..., min_length=1, max_length=600)
    options: dict[str, Any] | None = None


class ProgramRefineBody(BaseModel):
    program_id: str = Field(..., min_length=1, max_length=80)
    revision: int = Field(..., gt=0, strict=True)
    instruction: str = Field(..., min_length=1, max_length=400)
    motion_mode: str | None = None


class ProgramReviewBody(BaseModel):
    revision: int = Field(..., gt=0, strict=True)


class ProgramApprovalBody(ProgramReviewBody):
    preview_id: str = Field(..., min_length=1, max_length=64)
    confirmed: bool = Field(..., strict=True)


class ProgramControlBody(BaseModel):
    action: str = Field(..., min_length=1, max_length=32)
    owner_id: str = Field(..., min_length=1, max_length=180)
    version: int = Field(..., ge=0, strict=True)


class ProgramStopBody(BaseModel):
    owner_id: str | None = Field(None, min_length=1, max_length=180)


class ScheduleSupervisionBody(BaseModel):
    next_run_at: str
    revision: int = Field(..., gt=0, strict=True)


class ProgramScheduleBody(BaseModel):
    program_id: str = Field(..., min_length=1)
    revision: int | None = Field(None, gt=0, strict=True)
    run_at: str | None = None
    delay_sec: float | None = None
    cron_expr: str | None = None
    fallback_static: bool = Field(False, strict=True)
    busy_wait_sec: int = Field(120, ge=0, le=300, strict=True)


class ProgramSchedulePatchBody(BaseModel):
    enabled: bool | None = None
    fallback_static: bool | None = None
    busy_wait_sec: int | None = Field(None, ge=0, le=300, strict=True)


class CheckinStartBody(BaseModel):
    guest_label: str = "宾客"
    lang: str = "zh"


class CheckinHandoffBody(BaseModel):
    reason: str = "需要前台人工协助"


class AlertResolveBody(BaseModel):
    resolution_code: str = "handled_onsite"


VALID_ALERT_RESOLUTION_CODES = frozenset({"handled_onsite", "false_alarm", "guest_assisted", "other"})


def create_app(
    settings: Settings | None = None,
    *,
    mock: bool | None = None,
    enable_voice: bool | None = None,
    llm_caller: LlmCaller | None = None,
    mock_auto_complete_nav_sec: float | None = 1.5,
) -> FastAPI:
    cfg = settings or Settings.load()
    use_mock = cfg.mock if mock is None else bool(mock)
    use_voice = (cfg.voice_enabled and not use_mock) if enable_voice is None else bool(enable_voice)
    boot_monotonic = time.monotonic()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        ring = setup_logging(cfg)
        db = Database(cfg.db_path, seed_pms=False)
        db.open()
        pois_data = cfg.load_pois()
        pois = [p for p in pois_data.get("pois", []) if isinstance(p, dict)]

        state = AppState(db, pois=pois, mock=use_mock)
        state.bind_loop(asyncio.get_running_loop())

        tunnel: SshTunnelManager | None = None
        backend: RobotBackend
        if use_mock:
            backend = MockRobotBackend(auto_complete_nav_sec=mock_auto_complete_nav_sec)
            logger.info("robot_backend_ready mode=mock auto_complete_nav_sec=%s", mock_auto_complete_nav_sec)
        else:
            if cfg.ssh_host:
                tunnel = SshTunnelManager(cfg.ssh_host, cfg.bridge_url, secrets=cfg.secret_values())
                try:
                    tunnel.start()
                except Exception:
                    logger.exception("ssh_tunnel_start_failed")
            backend = HduHttpBackend(
                cfg.bridge_url,
                cfg.bridge_token,
                secrets=cfg.secret_values(),
                lease_keepalive_sec=2.0,
            )
            logger.info("robot_backend_ready mode=real bridge_url=%s", cfg.bridge_url)

        fast = FastChannel.from_files(cfg.fast_intents_path, cfg.pois_path)
        robot = RobotService(backend, state, db, pois=pois, bindings_path=cfg.bindings_path,
                             knowledge=fast.knowledge, voice_resume_ttl_sec=cfg.voice_resume_ttl_sec,
                             nav_stop_timeout_sec=None if use_mock else cfg.nav_stop_timeout_sec,
                             nav_stop_poll_sec=None if use_mock else cfg.nav_stop_poll_sec)
        slow = SlowChannel.from_settings(cfg, llm_caller=llm_caller)
        corrector = AsrCorrector.from_file(cfg.asr_corrections_path)
        dialogue = DialogueEngine(
            fast_channel=fast,
            slow_channel=slow,
            asr_corrector=corrector,
            robot_service=robot,
            state=state,
            db=db,
        )
        pms = FullHotelPms(cfg, state)
        workflows = WorkflowManager(db, robot, state)
        workflows.start_scheduler(interval_sec=1.0)

        # HARD INVARIANT: Auto-seed realistic hotel showcase data ONLY in --mock mode on empty DB.
        if use_mock:
            seed_mock_showcase(db, state, force_reset=False, fast=fast)

        if not use_mock and cfg.llm_api_key and cfg.llm_warmup and llm_caller is None:
            slow.warmup_async()

        voice_cfg = Settings(**{**cfg.__dict__, "voice_enabled": use_voice})
        voice = LinkSoulAdapter(voice_cfg, dialogue, mode=cfg.input_mode)
        # Wire bidirectional voice <-> robot <-> OTA head-screen hooks.
        robot.set_tts_observer(voice.notify_external_tts)
        robot.set_tts_done_observer(voice.notify_external_tts_done)
        robot.set_voice_busy_checker(voice.is_voice_busy)
        voice.set_moving_checker(robot.is_navigating)
        voice.set_nav_mode_checker(robot.navigation_mode)
        voice.set_return_pause_handler(robot.pause_return_for_chat)
        voice.set_conversation_activity_observer(lambda is_fw: robot.note_chat_activity(is_farewell=is_fw))
        state.set_ota_observer(lambda _reason, lang, _sid: robot.show_ota_qr(lang, ttl_sec=15.0))
        voice_active = voice.start() if use_voice else False

        app.state.settings = cfg
        app.state.ring_buffer = ring
        app.state.db = db
        app.state.state = state
        app.state.backend = backend
        app.state.robot = robot
        app.state.dialogue = dialogue
        app.state.pms = pms
        app.state.workflows = workflows
        app.state.composer = ProgramComposer(slow, robot)
        app.state.voice = voice
        app.state.voice_active = voice_active
        app.state.mock = use_mock

        logger.info("hotel_bot_v2_started mock=%s voice_active=%s db=%s", use_mock, voice_active, cfg.db_path)
        try:
            pms.start_scheduler()
            yield
        finally:
            pms.close()
            workflows.shutdown()
            robot.shutdown()
            voice.stop()
            if tunnel is not None:
                tunnel.stop()
            db.close()
            logger.info("hotel_bot_v2_stopped")

    app = FastAPI(title="Hotel Bot V2", version="2.0.0", lifespan=lifespan)

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        robot_status = app.state.robot.get_status()
        return {
            "status": "ok",
            "version": "2.0.0",
            "mode": "mock" if app.state.mock else "real",
            "mock": bool(app.state.mock),
            "robot_online": bool(robot_status.get("online")),
            "motion_paused": bool(app.state.state.motion_paused),
            "proactive_muted": bool(app.state.state.proactive_muted),
            "voice_enabled": bool(app.state.voice_active),
            "db_ok": bool(app.state.db.ping()),
            "uptime_sec": round(time.monotonic() - boot_monotonic, 2),
        }

    @app.get("/api/state")
    def get_state(response: Response, x_dashboard_page: str = Header("", max_length=64)) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        status = app.state.robot.get_status()
        app.state.robot.refresh_wait_status()
        snap = app.state.state.snapshot()
        snap["robot_status"] = status
        snap["pms_summary"] = app.state.pms.summary()
        snap["open_alerts"] = app.state.db.list_alerts(only_open=True, limit=20)
        snap["unacked_alerts_count"] = app.state.db.count_unacked_alerts()
        snap["motion_revision"] = app.state.state.issue_dashboard_view(snap["motion_revision"], x_dashboard_page)
        return snap

    @app.get("/api/dashboard/summary")
    def dashboard_summary() -> dict[str, Any]:
        return build_dashboard_summary(
            app.state.db,
            app.state.robot,
            app.state.state,
            app.state.pms,
        )

    # --- Alerts lifecycle ---

    @app.get("/api/alerts")
    def list_alerts(
        unacknowledged_only: bool = Query(False),
        limit: int = Query(50, ge=1, le=200),
    ) -> dict[str, Any]:
        items = app.state.db.list_alerts(unacknowledged_only=unacknowledged_only, limit=limit)
        return {
            "count": len(items),
            "unacked_count": app.state.db.count_unacked_alerts(),
            "alerts": items,
        }

    @app.post("/api/alerts/{alert_id}/ack")
    def ack_alert(alert_id: int) -> dict[str, Any]:
        updated = app.state.db.ack_alert(alert_id)
        if updated is None:
            raise HTTPException(status_code=404, detail="alert_not_found")
        app.state.state.publish_event("alert", "alert_acknowledged", {"alert_id": alert_id})
        return {"ok": True, "alert": updated}

    @app.post("/api/alerts/{alert_id}/resolve")
    def resolve_alert(alert_id: int, body: AlertResolveBody | None = None) -> dict[str, Any]:
        code = (body.resolution_code if body is not None else "handled_onsite").strip()
        if code not in VALID_ALERT_RESOLUTION_CODES:
            raise HTTPException(
                status_code=400,
                detail=f"INVALID_RESOLUTION_CODE: must be one of {sorted(VALID_ALERT_RESOLUTION_CODES)}",
            )
        updated = app.state.db.resolve_alert(alert_id, resolution_code=code)
        if updated is None:
            raise HTTPException(status_code=404, detail="alert_not_found")
        app.state.state.publish_event(
            "alert",
            "alert_resolved",
            {"alert_id": alert_id, "resolution_code": code},
        )
        return {"ok": True, "alert": updated}

    # --- Mock-only demo showcase reset ---

    @app.post("/api/demo/reset")
    def reset_demo_data() -> dict[str, Any]:
        if not app.state.mock:
            raise HTTPException(status_code=403, detail="DEMO_RESET_FORBIDDEN_IN_REAL_MODE")
        app.state.workflows.stop_program()
        app.state.robot.cancel_nav(return_origin=False)
        seed_mock_showcase(app.state.db, app.state.state, force_reset=True, fast=app.state.dialogue.fast_channel)
        app.state.pms.reset_demo()
        summary = build_dashboard_summary(
            app.state.db,
            app.state.robot,
            app.state.state,
            app.state.pms,
        )
        app.state.state.publish_event("system", "demo_reset", {"seeded": True})
        return {"ok": True, "seeded": True, "summary": summary}

    def dining_routes() -> dict[str, tuple[DiningVenue, str]]:
        """Only expose guest destinations that still resolve to the 1F corridor entrance."""
        pois = {p["poi_id"]: p for p in app.state.state.pois}
        entrance = pois.get("elevator", {})
        if entrance.get("floor") != "1F" or entrance.get("colocated_with"):
            return {}
        routes = {}
        for venue in app.state.dialogue.fast_channel.knowledge.dining.values():
            poi_id = dining_route_poi(venue)
            if not poi_id or poi_id not in pois:
                continue
            poi = pois[poi_id]
            if poi.get("floor") == "1F" and (poi.get("colocated_with") or poi_id) == "elevator":
                routes[venue.key] = (venue, poi_id)
        return routes

    @app.get("/api/catalog")
    def get_catalog() -> dict[str, Any]:
        return {
            "pois": app.state.state.pois,
            "dining": [venue for venue, _ in dining_routes().values()],
            "gestures": [{**g, "duration_sec": MOTION_SECONDS[g["id"]]} for g in GESTURE_CATALOG],
            "dances": DANCE_CATALOG,
            "head_screen": HEAD_SCREEN_CATALOG,
        }

    @app.get("/api/debug/logs")
    def debug_logs(limit: int = Query(100, ge=1, le=500), level: str | None = Query(None)) -> dict[str, Any]:
        ring = getattr(app.state, "ring_buffer", None) or get_ring_buffer()
        items = ring.tail(limit, level=level)
        return {"count": len(items), "logs": items}

    @app.post("/api/voice/mute")
    def set_voice_mute(body: VoiceMuteBody) -> dict[str, Any]:
        app.state.state.proactive_muted = bool(body.muted)
        event = app.state.state.publish_event("voice", "mute_changed", {"muted": bool(body.muted)})
        return {"ok": True, "proactive_muted": app.state.state.proactive_muted, "event": event}

    @app.post("/api/robot/motion-pause")
    def set_motion_pause(body: MotionPauseBody) -> dict[str, Any]:
        if not body.paused:
            return dashboard_motion(body.motion_revision, lambda revision: change_motion_pause(body, revision),
                                    unlocking=True)
        return change_motion_pause(body)

    def change_motion_pause(body: MotionPauseBody, revision: str | None = None) -> dict[str, Any]:
        event = app.state.state.set_motion_paused(body.paused, body.reason, expected_revision=revision)
        if event is None:
            return {"ok": False, "error": "NAV_CHANGED", "detail": "安全状态已变化，请重新核实"}
        return {
            "ok": True,
            "motion_paused": app.state.state.motion_paused,
            "reason": app.state.state.motion_pause_reason,
            "event": event,
        }

    @app.post("/api/robot/estop")
    def robot_estop(body: EstopBody) -> dict[str, Any]:
        # RobotService closes the motion gate and requests the bridge stop
        # before waiting on any workflow cleanup or event persistence.
        return app.state.robot.trigger_estop(body.reason)

    @app.post("/api/robot/unlock")
    def robot_unlock(body: EstopBody) -> dict[str, Any]:
        return dashboard_motion(body.motion_revision, lambda revision: app.state.robot.clear_estop(
            body.reason, expected_revision=revision), unlocking=True)

    def dashboard_motion(revision: str, command: Callable[[str], dict[str, Any]], *,
                         unlocking: bool = False) -> dict[str, Any]:
        state = app.state.state
        if state.motion_paused and not unlocking:
            return {"ok": False, "error": "MOTION_PAUSED", "detail": state.motion_pause_reason or "移动已暂停"}
        claimed = state.claim_dashboard_motion(revision, unlocking=unlocking)
        if not claimed:
            return {"ok": False, "error": "NAV_CHANGED", "detail": "操作已过期或正在执行，请刷新并核实任务"}
        try:
            return command(claimed)
        finally:
            state.finish_dashboard_motion()

    @app.post("/api/robot/goto")
    def robot_goto(body: GotoBody) -> dict[str, Any]:
        return dashboard_motion(body.motion_revision, lambda revision: app.state.robot.goto_poi(
            body.poi_id, lang=body.lang, expected_revision=revision))

    @app.post("/api/robot/goto-dining")
    def robot_goto_dining(body: GotoDiningBody) -> dict[str, Any]:
        def dispatch(revision: str) -> dict[str, Any]:
            route = dining_routes().get(body.dining_id)
            if not route:
                return {"ok": False, "error": "INVALID_DINING_ROUTE", "detail": "餐饮目的地不可用，请刷新后核实"}
            if app.state.state.get_active_task():
                return {"ok": False, "error": "TASK_BUSY", "detail": "机器人正在执行任务，请稍后再试"}
            venue, poi_id = route
            # Jia Café has its own logical POI and arrival prompt. All other venues share the entrance.
            return app.state.robot.goto_poi(
                poi_id, dining_id=venue.key if poi_id == "elevator" else None,
                lang=body.lang, expected_revision=revision,
            )

        return dashboard_motion(body.motion_revision, dispatch)

    @app.post("/api/robot/cancel")
    def robot_cancel(body: CancelBody) -> dict[str, Any]:
        if not body.return_origin:
            return app.state.robot.cancel_nav(return_origin=False, lang=body.lang, owner_id=body.owner_id,
                                              hold_id=body.hold_id)
        if not body.owner_id:
            return {"ok": False, "error": "NAV_CHANGED", "detail": "未指定当前带路任务，已阻止返航"}
        return dashboard_motion(body.motion_revision, lambda revision: app.state.robot.cancel_nav(
            return_origin=True, lang=body.lang, owner_id=body.owner_id, hold_id=body.hold_id, expected_revision=revision))

    @app.post("/api/robot/nav/pause")
    def robot_nav_pause(body: NavPauseBody) -> dict[str, Any]:
        return app.state.robot.pause_nav(owner_id=body.owner_id, reason="dashboard", hold_id=body.hold_id)

    @app.post("/api/robot/nav/resume")
    def robot_nav_resume(body: NavResumeBody) -> dict[str, Any]:
        return dashboard_motion(body.motion_revision, lambda revision: app.state.robot.resume_nav(
            body.hold_id, expected_revision=revision))

    @app.post("/api/robot/action")
    def robot_action(body: ActionBody) -> dict[str, Any]:
        if not app.state.mock and not body.supervised:
            return {"ok": False, "error": "SUPERVISION_REQUIRED", "detail": "请先确认现场监护、2 米净空和硬件急停"}
        return app.state.robot.perform_gesture(body.gesture_id, lang=body.lang)

    @app.post("/api/robot/tts")
    def robot_tts_broadcast(body: TtsBroadcastBody) -> dict[str, Any]:
        return app.state.robot.broadcast_tts(body.text, lang=body.lang, asset_id=body.asset_id)

    @app.post("/api/robot/tts/stop")
    def robot_tts_stop() -> dict[str, Any]:
        return app.state.robot.stop_manual_tts()

    @app.get("/api/head-screen/assets")
    def list_head_screen() -> dict[str, Any]:
        return {"assets": HEAD_SCREEN_CATALOG, "last_asset_id": app.state.robot.last_head_screen}

    @app.post("/api/head-screen/play")
    def play_head_screen(body: HeadScreenPlayBody) -> dict[str, Any]:
        return app.state.robot.play_head_screen(body.asset_id, repeat=body.repeat, priority=body.priority)

    @app.get("/api/whitelist/floors")
    def get_whitelist() -> dict[str, Any]:
        return app.state.robot.get_floor_whitelist()

    @app.put("/api/whitelist/floors")
    def update_whitelist(body: WhitelistUpdateBody) -> dict[str, Any]:
        return {"ok": True, **app.state.robot.update_floor_whitelist(body.guest_floors, body.staff_floors)}

    @app.post("/api/robot/floor-check")
    def robot_floor_check(body: FloorCheckBody) -> dict[str, Any]:
        return app.state.robot.check_floor_access(body.role, body.floor)

    @app.post("/api/dialogue/test")
    def dialogue_test(body: DialogueTestBody) -> dict[str, Any]:
        return app.state.dialogue.handle_text(body.session_id, body.text).to_dict()

    @app.get("/api/dialogue/turns")
    def dialogue_turns(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
        items = app.state.db.list_dialogue_turns(limit=limit)
        return {"count": len(items), "turns": items}

    # --- Programs & Schedules ---

    @app.get("/api/programs")
    def list_programs() -> dict[str, Any]:
        return {"programs": app.state.workflows.list_programs(), "templates": program_templates(),
                "ai_available": app.state.composer.slow.program_generation_available}

    @app.get("/api/programs/templates")
    def rehearsal_templates() -> dict[str, Any]:
        """The standalone rehearsal needs no operator data or device connection."""
        return {"templates": program_templates()}

    @app.get("/api/programs/composer/resources")
    def composer_resources() -> dict[str, Any]:
        info = app.state.composer.available_resources()
        return {**info, "ai_available": app.state.composer.slow.program_generation_available}

    @app.post("/api/programs/generate")
    def generate_program(body: ProgramGenerateBody) -> dict[str, Any]:
        try:
            plan = app.state.composer.generate(body.brief, options=body.options)
            record = app.state.workflows.store_generated(plan)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "program": record}

    @app.post("/api/programs/refine")
    def refine_program(body: ProgramRefineBody) -> dict[str, Any]:
        current = app.state.db.get_program(body.program_id)
        if not current:
            raise HTTPException(status_code=404, detail="找不到该节目草稿")
        if current["revision"] != body.revision or current["review_state"] != "pending":
            raise HTTPException(status_code=409, detail="草稿已变更或已确认，请刷新后重试")
        try:
            plan = app.state.composer.refine(current, body.instruction, motion_mode=body.motion_mode)
            record = app.state.workflows.update_generated_draft(body.program_id, revision=body.revision, plan=plan)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "program": record}

    @app.post("/api/programs/{program_id}/review")
    def review_program(program_id: str, body: ProgramReviewBody) -> dict[str, Any]:
        try:
            return app.state.workflows.preview_review(program_id, body.revision)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/programs/{program_id}/approve")
    def approve_program(program_id: str, body: ProgramApprovalBody) -> dict[str, Any]:
        return app.state.workflows.confirm_review(program_id, **body.model_dump())

    @app.post("/api/programs/preview")
    def preview_program(body: ProgramCreateBody) -> dict[str, Any]:
        try:
            plan = compile_plan(body.name, body.items, body.theme, body.description)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "program": plan}

    @app.get("/api/programs/live")
    def program_live() -> dict[str, Any]:
        return {"active": app.state.workflows.program_status()}

    @app.post("/api/programs/control")
    def program_control(body: ProgramControlBody) -> dict[str, Any]:
        return app.state.workflows.control_program(**body.model_dump())

    @app.post("/api/programs")
    def create_program(body: ProgramCreateBody) -> dict[str, Any]:
        try:
            created = app.state.workflows.create_program(**body.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "program": created}

    @app.put("/api/programs/{program_id}")
    def update_program(program_id: str, body: ProgramCreateBody) -> dict[str, Any]:
        try:
            updated = app.state.workflows.update_program(program_id, **body.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if updated is None:
            raise HTTPException(status_code=404, detail="program_not_found")
        return {"ok": True, "program": updated}

    @app.delete("/api/programs/{program_id}")
    def delete_program(program_id: str, revision: int | None = Query(None, gt=0)) -> dict[str, Any]:
        res = app.state.workflows.delete_program(program_id, revision=revision)
        if not res.get("ok"):
            if res.get("error") in ("PROGRAM_RUNNING", "PROGRAM_SCHEDULED", "STALE_PROGRAM"):
                raise HTTPException(status_code=409, detail=str(res.get("detail") or res.get("error")))
            raise HTTPException(status_code=404, detail="program_not_found")
        return res

    @app.post("/api/programs/{program_id}/start")
    def start_program(program_id: str, body: ProgramStartBody | None = None) -> dict[str, Any]:
        return app.state.workflows.start_program(program_id, **(body or ProgramStartBody()).model_dump())

    @app.post("/api/programs/stop")
    def stop_program(body: ProgramStopBody | None = None) -> dict[str, Any]:
        return app.state.workflows.stop_program(body.owner_id if body else None)

    @app.get("/api/programs/runs")
    def list_program_runs(limit: int = Query(30, ge=1, le=100)) -> dict[str, Any]:
        return {"runs": app.state.workflows.list_runs(limit=limit)}

    @app.get("/api/programs/schedules")
    def list_program_schedules() -> dict[str, Any]:
        return {
            "schedules": app.state.workflows.list_schedules(),
            "scheduler": app.state.workflows.scheduler_status(),
        }

    @app.post("/api/programs/schedules")
    def create_program_schedule(body: ProgramScheduleBody) -> dict[str, Any]:
        res = app.state.workflows.schedule_program(**body.model_dump(), require_future=True)
        if not res.get("ok"):
            raise HTTPException(status_code=400, detail=str(res.get("detail") or res.get("error")))
        return res

    @app.patch("/api/programs/schedules/{schedule_id}")
    def patch_program_schedule(schedule_id: str, body: ProgramSchedulePatchBody) -> dict[str, Any]:
        res = app.state.workflows.update_schedule(schedule_id, **body.model_dump())
        if not res.get("ok"):
            status = 404 if res.get("error") == "SCHEDULE_NOT_FOUND" else 400
            raise HTTPException(status_code=status, detail=str(res.get("detail") or res.get("error")))
        return res

    @app.post("/api/programs/schedules/{schedule_id}/supervise")
    def supervise_program_schedule(schedule_id: str, body: ScheduleSupervisionBody) -> dict[str, Any]:
        return app.state.workflows.supervise_schedule(schedule_id, **body.model_dump())

    @app.delete("/api/programs/schedules/{schedule_id}")
    def delete_program_schedule(schedule_id: str) -> dict[str, Any]:
        res = app.state.workflows.delete_schedule(schedule_id)
        if not res.get("ok"):
            raise HTTPException(status_code=404, detail=str(res.get("error")))
        return res

    # --- Check-in companion ---

    @app.get("/api/checkin/sessions")
    def list_checkin_sessions() -> dict[str, Any]:
        return {"sessions": app.state.workflows.list_checkin_sessions()}

    @app.post("/api/checkin/sessions")
    def start_checkin(body: CheckinStartBody) -> dict[str, Any]:
        return app.state.workflows.start_checkin(body.guest_label, body.lang)

    @app.post("/api/checkin/sessions/{session_id}/step")
    def advance_checkin(session_id: str) -> dict[str, Any]:
        return app.state.workflows.advance_checkin(session_id)

    @app.post("/api/checkin/sessions/{session_id}/handoff")
    def handoff_checkin(session_id: str, body: CheckinHandoffBody) -> dict[str, Any]:
        return app.state.workflows.handoff_checkin(session_id, body.reason)

    @app.post("/api/checkin/sessions/{session_id}/cancel")
    def cancel_checkin(session_id: str) -> dict[str, Any]:
        return app.state.workflows.cancel_checkin(session_id)

    # --- PMS. Hold the ledger lock in the endpoint thread, never across a FastAPI yield. ---

    @app.exception_handler(PmsValidationError)
    async def pms_error(_request: Request, exc: PmsValidationError) -> JSONResponse:
        return JSONResponse(status_code=exc.http_status, content={"error": exc.code, "detail": str(exc)})

    @app.get("/api/pms/rules")
    def pms_get_rules() -> dict[str, Any]:
        return app.state.pms.get_ops_rules()

    @app.put("/api/pms/rules")
    def pms_update_rules(body: OpsRulesUpdateBody, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, BasePmsAdapter):
                raise PmsValidationError("RULES_UNSUPPORTED", "当前数据源不支持规则设置", http_status=409)
            rules = pms.update_ops_rules(body.rules)
        return {"ok": True, "rules": rules}

    @app.get("/api/pms/tasks")
    def pms_list_tasks(
        status: str | None = Query(None),
        priority: str | None = Query(None),
        assignee_type: str | None = Query(None),
        task_type: str | None = Query(None),
        origin: str | None = Query(None),
        q: str | None = Query(None),
        limit: int = Query(100, ge=1, le=500),
        offset: int = Query(0, ge=0),
    ) -> dict[str, Any]:
        return app.state.pms.task_page(
            status=status,
            priority=priority,
            assignee_type=assignee_type,
            task_type=task_type,
            origin=origin,
            q=q,
            limit=limit,
            offset=offset,
        )

    @app.post("/api/pms/tasks")
    def pms_create_task(body: TaskCreateBody, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, BasePmsAdapter):
                raise PmsValidationError("TASKS_UNSUPPORTED", "当前数据源不支持员工工单", http_status=409)
            task = pms.create_manual_task(**body.model_dump())
        return {"ok": True, "task": task}

    @app.post("/api/pms/tasks/batch")
    def pms_batch_tasks(body: TaskBatchBody, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, BasePmsAdapter):
                raise PmsValidationError("TASKS_UNSUPPORTED", "当前数据源不支持员工工单", http_status=409)
            return pms.batch_update_tasks(body.task_ids, body.action, complete_cleaning=body.complete_cleaning)

    @app.post("/api/pms/tasks/{task_id}/start")
    def pms_start_task(task_id: int, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, StaffTaskAdapter):
                raise PmsValidationError("TASKS_UNSUPPORTED", "当前数据源不支持员工工单", http_status=409)
            task = pms.start_task(task_id)
        return {"ok": True, "task": task}

    @app.post("/api/pms/tasks/{task_id}/complete")
    def pms_complete_task(
        task_id: int,
        body: TaskCompleteBody | None = None,
        x_pms_revision: str | None = Header(None),
    ) -> dict[str, Any]:
        complete_cleaning = bool(body.complete_cleaning) if body is not None else False
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, StaffTaskAdapter):
                raise PmsValidationError("TASKS_UNSUPPORTED", "当前数据源不支持员工工单", http_status=409)
            task = pms.complete_task(task_id, complete_cleaning=complete_cleaning)
        return {"ok": True, "task": task}

    @app.post("/api/pms/catalog/import")
    def import_catalog(body: CatalogImportBody, x_pms_revision: str = Header(...)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, CatalogAdapter):
                raise PmsValidationError("CATALOG_UNSUPPORTED", "当前数据源不支持耗材目录", http_status=409)
            return pms.import_catalog(**body.model_dump())

    @app.post("/api/pms/catalog/{item}/active")
    def set_item_active(item: str, body: CatalogStatusBody, x_pms_revision: str = Header(...)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, CatalogAdapter):
                raise PmsValidationError("CATALOG_UNSUPPORTED", "当前数据源不支持耗材目录", http_status=409)
            return pms.set_item_active(item, **body.model_dump())

    @app.post("/api/pms/inventory/{item}")
    def pms_inventory(item: str, body: InventoryBody, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            updated = pms.change_inventory(item, **body.model_dump(exclude_none=True))
            return {"ok": True, "inventory": updated, "forecast": pms.consumables_forecast()}

    @app.post("/api/pms/purchases")
    def create_purchase(body: PurchaseCreateBody, x_pms_revision: str = Header(...)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, PurchaseAdapter):
                raise PmsValidationError("PURCHASES_UNSUPPORTED", "当前数据源不支持在途采购", http_status=409)
            return {"ok": True, "purchase": pms.create_purchase(**body.model_dump())}

    @app.post("/api/pms/purchases/{purchase_id}")
    def update_purchase(purchase_id: int, body: PurchaseUpdateBody,
                        x_pms_revision: str = Header(...)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, PurchaseAdapter):
                raise PmsValidationError("PURCHASES_UNSUPPORTED", "当前数据源不支持在途采购", http_status=409)
            return {"ok": True, "purchase": pms.update_purchase(purchase_id, **body.model_dump(exclude_none=True))}

    @app.get("/api/pms/overview")
    def pms_overview(horizon_days: int | None = Query(None, ge=1, le=14)) -> dict[str, Any]:
        return app.state.pms.overview(horizon_days=horizon_days)

    @app.patch("/api/pms/rooms/{room_no}")
    def pms_update_room(room_no: str, body: RoomStatusBody, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            room = pms.update_room_status(room_no, body.status, body.guest_label)
        if room is None:
            raise HTTPException(status_code=404, detail="room_not_found")
        return {"ok": True, "room": room}

    @app.get("/api/pms/bookings")
    def list_bookings(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
        items = app.state.pms.overview()["bookings"][:limit]
        return {"count": len(items), "bookings": items}

    @app.post("/api/pms/bookings")
    def create_booking(body: BookingCreateBody, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            created = pms.create_booking(**body.model_dump(exclude_none=True))
        return {"ok": True, "booking": created}

    @app.post("/api/pms/bookings/{booking_id}/checkin")
    def pms_checkin(booking_id: int, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            return pms.checkin_booking(booking_id)

    @app.post("/api/pms/bookings/{booking_id}/checkout")
    def pms_checkout(booking_id: int, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            return pms.checkout_booking(booking_id)

    @app.post("/api/pms/bookings/{booking_id}/cancel")
    def pms_cancel(booking_id: int, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            return pms.cancel_booking(booking_id)

    # --- Realtime WS ---

    @app.websocket("/ws")
    async def ws_events(websocket: WebSocket) -> None:
        await websocket.accept()
        q = app.state.state.subscribe()
        try:
            await asyncio.wait_for(
                websocket.send_json({"type": "snapshot", "data": app.state.state.snapshot()}),
                timeout=5.0,
            )
            while True:
                event = await q.get()
                await asyncio.wait_for(
                    websocket.send_json({"type": "event", "data": event}),
                    timeout=5.0,
                )
        except (WebSocketDisconnect, asyncio.TimeoutError, RuntimeError, OSError):
            pass
        finally:
            app.state.state.unsubscribe(q)

    # --- Single static Vue 3 SPA ---

    dist_dir = cfg.frontend_dist_dir.resolve()
    index_file = dist_dir / "index.html"
    if index_file.is_file():
        assets_dir = dist_dir / "assets"
        if assets_dir.is_dir():
            app.mount("/assets", StaticFiles(directory=assets_dir), name="v2-frontend-assets")

        @app.get("/{full_path:path}", include_in_schema=False)
        async def spa_fallback(full_path: str):
            clean = full_path.lstrip("/")
            if clean == "api" or clean.startswith("api/") or clean == "ws":
                raise HTTPException(status_code=404, detail="not_found")
            if clean:
                candidate = (dist_dir / clean).resolve()
                if candidate != index_file and candidate.is_relative_to(dist_dir) and candidate.is_file():
                    return FileResponse(candidate)
            return FileResponse(index_file, headers={"Cache-Control": "no-store"})
    else:
        @app.get("/", response_class=HTMLResponse, include_in_schema=False)
        async def fallback_home() -> HTMLResponse:
            return HTMLResponse("<h1>Hotel Bot V2 running</h1><p>Frontend dist not built yet. Visit <a href='/docs'>/docs</a>.</p>")

    return app
