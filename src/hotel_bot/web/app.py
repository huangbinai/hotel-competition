"""Single-process FastAPI app: zero-login Dashboard API, WS, Dialogue, Robot, PMS, Workflows."""

from __future__ import annotations

import asyncio
from contextlib import ExitStack, asynccontextmanager
import logging
import time
from typing import Annotated, Any, Callable, Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from websockets.exceptions import ConnectionClosed
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, StringConstraints

from ..analytics import build_dashboard_summary, seed_mock_showcase
from ..checkin import HELP_REASONS
from ..config import Settings
from ..db import Database
from ..dialogue.asr_corrector import AsrCorrector
from ..dialogue.engine import DialogueEngine
from ..dialogue.fast_channel import FastChannel
from ..dialogue.linksoul_adapter import LinkSoulAdapter
from ..dialogue.slow_channel import LlmCaller, SlowChannel
from ..floor_access import Scenario, ZONES, recent_simulations, record_simulation, run_scenario
from ..knowledge import DiningVenue
from ..logging_setup import get_ring_buffer, setup_logging
from ..pms.adapter import BasePmsAdapter, CatalogAdapter, PmsValidationError, PurchaseAdapter, StaffTaskAdapter
from ..pms.bom import MAX_GUEST_COUNT
from ..pms.sources import FullHotelPms
from ..programs.composer import ProgramComposer
from ..programs.plan import MOTION_SECONDS, compile_plan
from ..programs.templates import builtins as program_templates
from ..robot.backend import HduHttpBackend, MockRobotBackend, RobotBackend, RobotBackendError
from ..robot.map_workspace import MapWorkspaceService
from ..robot.service import (
    ARRIVAL_GESTURE_ACTION_BY_POI, ARRIVAL_GESTURE_CLEARANCE_M, DANCE_CATALOG, GESTURE_CATALOG,
    HEAD_SCREEN_CATALOG, RobotService, arrival_prompt_text, dining_route_poi,
)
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


class MapSelection(BaseModel, extra="forbid", allow_inf_nan=False):
    map_id: str = Field("", max_length=96)
    map_revision: str = Field("", max_length=64)


class GotoBody(MapSelection):
    hold_id: str = ""
    poi_id: str
    lang: str = "zh"
    motion_revision: str = ""


class GotoDiningBody(MapSelection):
    hold_id: str = ""
    dining_id: str = Field(..., min_length=1, strict=True)
    lang: str = "zh"
    motion_revision: str = ""


class GotoPoseBody(MapSelection):
    hold_id: str = ""
    auto_return: bool = Field(False, strict=True)
    x: float
    y: float
    yaw: float = 0.0
    label: str = ""
    waypoint_id: str = ""
    lang: str = "zh"
    motion_revision: str = ""


class MapPointCheckBody(MapSelection):
    x: float
    y: float
    yaw: float | None = None


class MapWaypointBody(BaseModel, extra="forbid", allow_inf_nan=False):
    arrival: dict[str, str] | None = None
    name: str = Field(..., min_length=1, max_length=48)
    x: float
    y: float
    yaw: float = 0.0
    poi_id: str = ""
    category: str = "custom"
    note: str = Field("", max_length=120)
    enabled: bool = True


class MapWaypointUpdateBody(BaseModel, extra="forbid", allow_inf_nan=False):
    arrival: dict[str, str] | None = None
    name: str | None = Field(None, min_length=1, max_length=48)
    x: float | None = None
    y: float | None = None
    yaw: float | None = None
    poi_id: str | None = None
    category: str | None = None
    note: str | None = Field(None, max_length=120)
    enabled: bool | None = None


class MapZonePoint(BaseModel, extra="forbid", allow_inf_nan=False):
    x: float
    y: float


class MapZoneBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=48)
    zone_type: Literal["wall", "forbidden"] = "wall"
    points: list[MapZonePoint] = Field(..., min_length=2, max_length=200)
    enabled: bool = True


class MapZoneUpdateBody(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=48)
    zone_type: Literal["wall", "forbidden"] | None = None
    points: list[MapZonePoint] | None = Field(None, min_length=2, max_length=200)
    enabled: bool | None = None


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


FloorName = Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^([1-9][0-9]{0,2}[Ff]|[Bb][1-9][0-9]?)$")]


class WhitelistUpdateBody(BaseModel):
    guest_floors: list[FloorName] = Field(min_length=1)
    staff_floors: list[FloorName] = Field(min_length=1)


class FloorCheckBody(BaseModel):
    role: Literal["guest", "staff"] = "guest"
    floor: FloorName


class FloorScenarioBody(BaseModel, extra="forbid"):
    scenario: Scenario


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


class CatalogDeleteBody(BaseModel):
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


class ResourceReviewBody(BaseModel, extra="forbid", strict=True):
    key: str = Field(pattern=r"^(sync_(dance|action)|res_8_[0-9]{1,10})_[0-9a-f]{24}$")
    revision: str = Field(pattern=r"^[0-9a-f]{32}$")
    approve: bool
    compatible: bool = False
    supervised_test: bool = False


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


class ProgramArchiveBody(BaseModel):
    archived: bool = Field(..., strict=True)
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
    buffer_sec: int = Field(0, ge=0, le=1800, strict=True)


class ProgramSchedulePatchBody(BaseModel):
    enabled: bool | None = None
    fallback_static: bool | None = None
    busy_wait_sec: int | None = Field(None, ge=0, le=300, strict=True)


class CheckinStartBody(BaseModel, extra="forbid"):
    mode: Literal["quick", "assisted"] | None = None
    confirm_preempt: bool = Field(False, strict=True)
    owner_id: str = Field("", max_length=160)
    motion_revision: str = Field("", max_length=160)
    guest_label: str = Field("宾客", max_length=64)
    lang: Literal["zh", "en", "ja", "ko"] = "zh"


class CheckinCommandBody(BaseModel, extra="forbid"):
    version: int = Field(..., strict=True, ge=1)


class CheckinSettingsBody(BaseModel, extra="forbid"):
    default_mode: Literal["quick", "assisted"]
    quick_sec: int = Field(..., strict=True, ge=15, le=60)
    assisted_sec: int = Field(..., strict=True, ge=45, le=120)
    revision: int = Field(..., strict=True, ge=1)


class CheckinStepBody(CheckinCommandBody):
    confirmed: bool = Field(False, strict=True)


class CheckinAssistBody(CheckinStepBody):
    command: Literal["face_start", "card_taken", "stay", "quick"]


class CheckinHandoffBody(CheckinCommandBody):
    reason: Literal["guest_request", "staff_request", "id_read", "verification", "card", "booking", "payment", "kiosk"] = "staff_request"


class CheckinGuideBody(CheckinStepBody):
    motion_revision: str = Field(..., min_length=1, max_length=160)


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

    def initialize(app: FastAPI, cleanup: ExitStack) -> None:
        ring = setup_logging(cfg)
        db = Database(cfg.db_path, seed_pms=False)
        db.open()
        cleanup.callback(db.close)
        pois_data = cfg.load_pois()
        pois = [p for p in pois_data.get("pois", []) if isinstance(p, dict)]

        state = AppState(db, pois=pois, mock=use_mock)
        state.bind_loop(asyncio.get_running_loop())

        backend: RobotBackend
        if use_mock:
            backend = MockRobotBackend(auto_complete_nav_sec=mock_auto_complete_nav_sec)
            logger.info("robot_backend_ready mode=mock auto_complete_nav_sec=%s", mock_auto_complete_nav_sec)
        else:
            if cfg.ssh_host:
                tunnel = SshTunnelManager(cfg.ssh_host, cfg.bridge_url, secrets=cfg.secret_values())
                cleanup.callback(tunnel.stop)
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

        def _live_map_id() -> str | None:
            if use_mock:
                return None
            try:
                tel = backend.telemetry()
                raw = tel.get("map_id")
                return str(raw).strip() if raw not in (None, "") else None
            except Exception:
                logger.exception("live_map_id_unavailable")
                return None

        fast = FastChannel.from_files(cfg.fast_intents_path, cfg.pois_path)
        map_workspace = MapWorkspaceService(
            db=db,
            bindings_path=cfg.bindings_path,
            root_dir=cfg.root,
            live_map_id_provider=None if use_mock else _live_map_id,
            bridge_reader=None if use_mock else getattr(backend, "read_maps", None),
            simulation=use_mock,
            **({"mapping_rpc_url": "", "live_root": cfg.root / "runtime" / "mock_maps"} if use_mock else {}),
        )
        pms = FullHotelPms(cfg, state)
        cleanup.callback(pms.close)
        robot = RobotService(backend, state, db, pois=pois, bindings_path=cfg.bindings_path,
                             map_workspace=map_workspace,
                             knowledge=fast.knowledge, voice_resume_ttl_sec=cfg.voice_resume_ttl_sec,
                             nav_stop_timeout_sec=None if use_mock else cfg.nav_stop_timeout_sec,
                             nav_stop_poll_sec=None if use_mock else cfg.nav_stop_poll_sec)
        cleanup.callback(robot.shutdown)
        app.state.map_workspace = map_workspace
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
        workflows = WorkflowManager(db, robot, state, checkin_task=pms.checkin_task)
        cleanup.callback(workflows.shutdown)
        dialogue.checkin = workflows

        # HARD INVARIANT: Auto-seed realistic hotel showcase data ONLY in --mock mode on empty DB.
        if use_mock:
            seed_mock_showcase(db, state, force_reset=False, fast=fast)
        workflows.start_scheduler(interval_sec=1.0)

        if not use_mock and cfg.llm_api_key and cfg.llm_warmup and llm_caller is None:
            slow.warmup_async()

        voice_cfg = Settings(**{**cfg.__dict__, "voice_enabled": use_voice})
        voice = LinkSoulAdapter(voice_cfg, dialogue, mode=cfg.input_mode)
        cleanup.callback(voice.stop)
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

        pms.start_scheduler()
        logger.info("hotel_bot_v2_started mock=%s voice_active=%s db=%s", use_mock, voice_active, cfg.db_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Unwind partially initialized services too. One failed cleanup must
        # never skip the robot brake, tunnel teardown or database close.
        with ExitStack() as cleanup:
            initialize(app, cleanup)
            yield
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
    def get_state(
        response: Response, x_dashboard_page: str = Header("", max_length=64),
        x_dashboard_read: int = Header(0, ge=0, le=2**53 - 1),
    ) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        status = app.state.robot.get_status()
        app.state.robot.refresh_wait_status()
        snap = app.state.state.snapshot()
        task = snap.get("active_task") or {}
        # The restaurant is a named POI in the original voice flow. Keep its
        # route identity intact while allowing the panel to survive a catalog outage.
        if task.get("kind") == "nav" and task.get("poi_id") == "restaurant" and task.get("target_poi") == "elevator":
            route = dining_routes().get("restaurant")
            if route and route[1] == "restaurant":
                task.update(dining_name=route[0].name, dining_floor=route[0].floor)
        # Only the live, no-store response contains the public template. Neither
        # arbitrary labels nor dialogue text are used as an announcement preview.
        guide = task.get("lift_guidance")
        if task.get("kind") == "nav" and guide and not task.get("custom_label"):
            destination = guide["destination"]
            if destination == "elevator":
                guide["prompt"] = arrival_prompt_text("elevator", guide["lang"])
            else:
                route = dining_routes().get(destination)
                if route and route[0].floor > 1:
                    venue, poi_id = route
                    guide.update(name=venue.name, floor=venue.floor,
                                 prompt=arrival_prompt_text(poi_id, guide["lang"], dining=venue))
                else:
                    task.pop("lift_guidance")
        snap["robot_status"] = status
        snap["motion_safety"] = app.state.robot.motion_safety(status, snap)
        snap["pms_summary"] = app.state.pms.summary()
        snap["checkin_attention"] = [
            {**item, "help_label": HELP_REASONS.get(item["help_reason"], "请到自助机旁协助")}
            for item in app.state.db.checkin_attention()
        ]
        with app.state.db.transaction():
            snap["open_alerts"] = app.state.db.list_alerts(only_open=True, limit=20)
            snap["unacked_alerts_count"] = app.state.db.count_unacked_alerts()
        snap["motion_revision"] = app.state.state.issue_dashboard_view(
            snap["motion_revision"], x_dashboard_page, x_dashboard_read,
        )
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
        with app.state.db.transaction():
            items = app.state.db.list_alerts(unacknowledged_only=unacknowledged_only, limit=limit)
            return {
                "count": len(items),
                "unacked_count": app.state.db.count_unacked_alerts(),
                "alerts": items,
            }

    @app.post("/api/alerts/{alert_id}/ack")
    def ack_alert(alert_id: int) -> dict[str, Any]:
        if app.state.db.checkin_alert_pending(alert_id):
            raise HTTPException(status_code=409, detail="请在员工工单中接手入住求助")
        updated = app.state.db.ack_alert(alert_id)
        if updated is None:
            raise HTTPException(status_code=404, detail="alert_not_found")
        app.state.state.publish_event("alert", "alert_acknowledged", {"alert_id": alert_id})
        return {"ok": True, "alert": updated}

    @app.post("/api/alerts/{alert_id}/resolve")
    def resolve_alert(alert_id: int, body: AlertResolveBody | None = None) -> dict[str, Any]:
        if app.state.db.checkin_alert_pending(alert_id):
            raise HTTPException(status_code=409, detail="请在员工工单中接手并完成入住求助")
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
        # Stop only the task observed at reset. Do not hold the transition
        # lock while a program thread or navigation monitor is winding down.
        state = app.state.state
        revision = state.motion_revision
        task = state.get_active_task() or {}
        if task.get("kind") == "program":
            stopped = app.state.workflows.stop_program(task.get("owner_id"))
        elif not task or task.get("kind") == "nav":
            stopped = app.state.robot.cancel_nav(
                return_origin=False, owner_id=task.get("owner_id"), expected_revision=revision,
            )
        else:
            stopped = {"ok": False}
        with app.state.state.task_transition():
            active = state.get_active_task()
            if (state.privacy_session_id or app.state.db.pending_checkin_requests()
                    or (active or {}).get("kind") == "checkin"):
                raise HTTPException(status_code=409, detail="请先结束陪护、处理求助并现场确认核验已结束")
            if active or stopped.get("ok") is not True or stopped.get("stop_unconfirmed"):
                raise HTTPException(status_code=409, detail="任务仍在执行或停止未确认，请核实停稳后再重置")
            seed_mock_showcase(app.state.db, app.state.state, force_reset=True, fast=app.state.dialogue.fast_channel)
            app.state.pms.reset_demo()
            app.state.state.clear_recent_dispatches()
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
        library = app.state.robot.library
        blocked = library.blocked()
        additional = [dict(id=k, label=r["name"], kind=r["kind"], duration_sec=r["seconds"], package="package" in r,
                           clearance_m=2.0, program_only=True) for k, r in library.available().items()]
        return {
            "pois": app.state.state.pois,
            "dining": [venue for venue, _ in dining_routes().values()],
            "gestures": [{**g, "duration_sec": MOTION_SECONDS[g["id"]],
                          "arrival_clearance_m": (ARRIVAL_GESTURE_CLEARANCE_M
                                                  if g["id"] in ARRIVAL_GESTURE_ACTION_BY_POI.values()
                                                  else g["clearance_m"])} for g in GESTURE_CATALOG if g["id"] not in blocked],
            "dances": [d for d in DANCE_CATALOG if d["id"] not in blocked],
            "program_only": additional,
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
        if not body.paused:
            try:
                health = app.state.robot.backend.health()
            except RobotBackendError as exc:
                return {"ok": False, "error": exc.code, "detail": exc.detail}
            if health.get("estop_latched") is True or health.get("estop") is True:
                return {"ok": False, "error": "ESTOP_LATCHED", "detail": "安全急停仍处于锁定状态，请使用「解除安全锁定」"}
        event = app.state.state.set_motion_paused(body.paused, body.reason, expected_revision=revision)
        if event is None:
            return {"ok": False, "error": "NAV_CHANGED", "detail": "安全状态已变化，请重新核实"}
        payload = event.get("payload") or {}
        return {
            "ok": True,
            "motion_paused": payload.get("paused", body.paused),
            "reason": payload.get("reason", ""),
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
                         unlocking: bool = False,
                         after_release: list[Callable[[], Any]] | None = None) -> dict[str, Any]:
        state = app.state.state
        if state.motion_paused and not unlocking:
            return {"ok": False, "error": "MOTION_PAUSED", "detail": state.motion_pause_reason or "移动已暂停"}
        claimed = state.claim_dashboard_motion(revision, unlocking=unlocking)
        if not claimed:
            return {"ok": False, "error": "NAV_CHANGED", "detail": "操作已过期或正在执行，请刷新并核实任务"}
        try:
            result = command(claimed)
        finally:
            state.finish_dashboard_motion()
        if after_release:
            for hook in after_release:
                hook_result = hook()
                if isinstance(hook_result, dict):
                    result = hook_result
        return result

    def dashboard_dispatch(body: GotoBody | GotoDiningBody | GotoPoseBody,
                           command: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
        def dispatch(revision: str) -> dict[str, Any]:
            if (not app.state.state.mock or body.map_id or body.map_revision) and not (
                    body.map_id and body.map_revision):
                return {"ok": False, "error": "MAP_CHANGED", "detail": "请刷新地图后重新确认目的地"}
            return command(revision)

        return dashboard_motion(body.motion_revision, dispatch)

    @app.post("/api/robot/goto")
    def robot_goto(body: GotoBody) -> dict[str, Any]:
        return dashboard_dispatch(body, lambda revision: app.state.robot.goto_poi(
            body.poi_id, lang=body.lang, expected_revision=revision, hold_id=body.hold_id,
            map_id=body.map_id, map_revision=body.map_revision))

    @app.post("/api/robot/goto-dining")
    def robot_goto_dining(body: GotoDiningBody) -> dict[str, Any]:
        def dispatch(revision: str) -> dict[str, Any]:
            route = dining_routes().get(body.dining_id)
            if not route:
                return {"ok": False, "error": "INVALID_DINING_ROUTE", "detail": "餐饮目的地不可用，请刷新后核实"}
            if app.state.state.get_active_task() and not body.hold_id:
                return {"ok": False, "error": "TASK_BUSY", "detail": "机器人正在执行任务，请稍后再试"}
            venue, poi_id = route
            # Jia Café has its own logical POI and arrival prompt. All other venues share the entrance.
            return app.state.robot.goto_poi(
                poi_id, dining_id=venue.key if poi_id == "elevator" else None,
                lang=body.lang, expected_revision=revision, hold_id=body.hold_id,
                map_id=body.map_id, map_revision=body.map_revision,
            )

        return dashboard_dispatch(body, dispatch)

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
        return app.state.robot.perform_gesture(body.gesture_id, lang=body.lang, dashboard_shortcut=True)

    @app.get("/api/robot/action/status")
    def quick_action_status(response: Response, cmd_id: str = Query(pattern=r"^[a-f0-9]{12,16}$")) -> dict[str, Any]:
        """Only read the last shortcut's own receipt, including on older bridges."""
        response.headers["Cache-Control"] = "no-store"
        if cmd_id != app.state.robot.quick_action_id:
            return {"ok": False, "error": "ACTION_NOT_FOUND"}
        try:
            receipt = app.state.robot.program_channel_status("motion", cmd_id)
        except RobotBackendError as exc:
            if exc.code in ("TASK_PENDING", "POLL_RATE_LIMITED"):
                return {"ok": True, "cmd_id": cmd_id, "status": "PENDING"}
            if exc.code in ("INTERRUPTED", "STOP_UNCONFIRMED"):
                return {"ok": False, "cmd_id": cmd_id, "error": "STOP_UNCONFIRMED"}
            logger.exception("quick_action_receipt_unavailable")
            return {"ok": False, "error": "ACTION_STATUS_UNAVAILABLE"}
        status = receipt.get("status")
        if (app.state.robot.quick_action_id != cmd_id or receipt.get("cmd_id") != cmd_id
                or receipt.get("ok") is not True or receipt.get("error")
                or status not in ("STARTED", "COMPLETED", "ABORTED", "FAILED")):
            return {"ok": False, "error": "ACTION_STATUS_UNAVAILABLE"}
        return {"ok": True, "cmd_id": cmd_id, "status": status}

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
        return {**app.state.robot.get_floor_whitelist(), "zones": [zone.display() for zone in ZONES]}

    @app.put("/api/whitelist/floors")
    def update_whitelist(body: WhitelistUpdateBody) -> dict[str, Any]:
        return {"ok": True, **app.state.robot.update_floor_whitelist(body.guest_floors, body.staff_floors)}

    @app.post("/api/robot/floor-check")
    def robot_floor_check(body: FloorCheckBody) -> dict[str, Any]:
        # Preserve the original `ok` (personal whitelist) independently of the robot policy.
        check = app.state.robot.check_floor_access(body.role, body.floor)
        record = record_simulation(
            app.state.db, scenario="manual", role=body.role, floor=check["floor"], authorized=check["ok"],
        )
        return {**check, "record": record}

    @app.post("/api/floor-access/simulate")
    def simulate_floor_access(body: FloorScenarioBody) -> dict[str, Any]:
        return run_scenario(app.state.db, body.scenario)

    @app.get("/api/floor-access/records")
    def floor_access_records(limit: int = Query(50, ge=1, le=100)) -> dict[str, Any]:
        return {"records": recent_simulations(app.state.db, limit)}

    # --- 1F Lobby SLAM Map Workspace & Pose Dispatch ---

    @app.get("/api/map/list")
    def list_robot_maps() -> dict[str, Any]:
        return app.state.map_workspace.list_maps()

    def read_workspace(map_id: str | None) -> dict[str, Any]:
        try:
            data = app.state.map_workspace.get_workspace(map_id)
        except FileNotFoundError as exc:
            raise HTTPException(status_code=404, detail="未找到这张地图的有效底图") from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if map_id and not data["capabilities"]["editable"] and map_id != data["active_map_id"]:
            raise HTTPException(status_code=404, detail="未找到这张地图的有效底图")
        return data

    @app.get("/api/map/workspace")
    def get_map_workspace(map_id: str | None = None) -> dict[str, Any]:
        return read_workspace(map_id)

    @app.get("/api/map/image")
    def get_map_image(map_id: str | None = None, v: str | None = None) -> Response:
        data = read_workspace(map_id)
        if not data["capabilities"]["editable"] or (v is not None and v != data["map_revision"]):
            raise HTTPException(status_code=409, detail="地图不可用或已更新，请刷新")
        try:
            png = app.state.map_workspace.get_map_image_png(data["map_id"], expected_revision=data["map_revision"])
        except (ValueError, FileNotFoundError) as exc:
            raise HTTPException(status_code=409, detail="地图不可用或已更新，请刷新") from exc
        return Response(content=png, media_type="image/png", headers={"Cache-Control": "private, no-cache"})

    @app.post("/api/map/check-point")
    def check_map_point(body: MapPointCheckBody) -> dict[str, Any]:
        return app.state.robot.check_map_point(**body.model_dump())

    @app.post("/api/robot/goto-pose")
    def robot_goto_pose(body: GotoPoseBody) -> dict[str, Any]:
        return dashboard_dispatch(body, lambda revision: app.state.robot.goto_pose(
            **body.model_dump(exclude={"motion_revision"}), expected_revision=revision))

    def edit_map(method: Callable[..., Any], *args: Any, map_id: str | None, revision: str | None,
                 key: str = "") -> dict[str, Any]:
        if (map_id or revision or not app.state.state.mock) and not (map_id and revision):
            raise HTTPException(status_code=409, detail="请刷新地图后再编辑")
        try:
            mid = map_id or app.state.map_workspace.active_map_id
            result = method(*args, map_id=mid, expected_revision=revision)
            if method.__name__ == "reset_defaults":
                return result
            return {"ok": True, **({key: result} if key else {}), "workspace": read_workspace(mid)}
        except (KeyError, FileNotFoundError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=409 if "地图已更新" in str(exc) else 400, detail=str(exc)) from exc

    @app.post("/api/map/waypoints")
    def create_map_waypoint(body: MapWaypointBody, map_id: str | None = None,
                            revision: str | None = None) -> dict[str, Any]:
        return edit_map(app.state.map_workspace.create_waypoint, body.model_dump(),
                        map_id=map_id, revision=revision, key="waypoint")

    @app.put("/api/map/waypoints/{waypoint_id:path}")
    def update_map_waypoint(waypoint_id: str, body: MapWaypointUpdateBody, map_id: str | None = None,
                            revision: str | None = None) -> dict[str, Any]:
        payload = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None or k == "arrival"}
        return edit_map(app.state.map_workspace.update_waypoint, waypoint_id, payload,
                        map_id=map_id, revision=revision, key="waypoint")

    @app.delete("/api/map/waypoints/{waypoint_id:path}")
    def delete_map_waypoint(waypoint_id: str, map_id: str | None = None, revision: str | None = None) -> dict[str, Any]:
        return edit_map(app.state.map_workspace.delete_waypoint, waypoint_id, map_id=map_id, revision=revision)

    @app.post("/api/map/zones")
    def create_map_zone(body: MapZoneBody, map_id: str | None = None, revision: str | None = None) -> dict[str, Any]:
        return edit_map(app.state.map_workspace.create_zone, body.model_dump(), map_id=map_id, revision=revision, key="zone")

    @app.put("/api/map/zones/{zone_id:path}")
    def update_map_zone(zone_id: str, body: MapZoneUpdateBody, map_id: str | None = None,
                        revision: str | None = None) -> dict[str, Any]:
        return edit_map(app.state.map_workspace.update_zone, zone_id, body.model_dump(exclude_none=True),
                        map_id=map_id, revision=revision, key="zone")

    @app.delete("/api/map/zones/{zone_id:path}")
    def delete_map_zone(zone_id: str, map_id: str | None = None, revision: str | None = None) -> dict[str, Any]:
        return edit_map(app.state.map_workspace.delete_zone, zone_id, map_id=map_id, revision=revision)

    @app.post("/api/map/reset")
    def reset_map_workspace(map_id: str | None = None, revision: str | None = None) -> dict[str, Any]:
        return edit_map(app.state.map_workspace.reset_defaults, map_id=map_id, revision=revision)

    @app.get("/api/map/export-topology")
    def export_map_topology(map_id: str | None = None, revision: str | None = None) -> dict[str, Any]:
        data = read_workspace(map_id)
        if not data["capabilities"]["editable"] or (revision and data["map_revision"] != revision):
            raise HTTPException(status_code=409, detail="地图不可用或已更新，请刷新")
        try:
            return app.state.map_workspace.export_topology_info(data["map_id"], expected_revision=data["map_revision"])
        except FileNotFoundError as exc:
            raise HTTPException(status_code=409, detail="地图不可用或已更新，请刷新") from exc
        except ValueError as exc:
            raise HTTPException(status_code=409 if "地图已更新" in str(exc) else 400, detail=str(exc)) from exc

    @app.post("/api/dialogue/test")
    def dialogue_test(body: DialogueTestBody) -> dict[str, Any]:
        return app.state.dialogue.handle_text(body.session_id, body.text).to_dict()

    @app.get("/api/dialogue/turns")
    def dialogue_turns(limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
        items = app.state.db.list_dialogue_turns(limit=limit)
        return {"count": len(items), "turns": items}

    # --- Programs & Schedules ---

    @app.get("/api/programs/resources")
    def program_resources() -> dict[str, Any]:
        return app.state.robot.library.view()

    @app.post("/api/programs/resources/sync")
    def sync_program_resources() -> dict[str, Any]:
        try:
            return app.state.robot.library.sync()
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @app.post("/api/programs/resources/review")
    def review_program_resource(body: ResourceReviewBody) -> dict[str, Any]:
        try:
            result = app.state.robot.library.review(**body.model_dump())
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        app.state.state.publish_event("program", "resource_reviewed", {"key": body.key, "approved": body.approve})
        return result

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
            plan = compile_plan(body.name, body.items, body.theme, body.description,
                                native=app.state.robot.library.available())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "program": plan}

    @app.get("/api/programs/live")
    def program_live(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return {"active": app.state.workflows.program_status()}

    @app.get("/api/programs/cues")
    def program_cues(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return {"active": app.state.workflows.program_cues()}

    @app.get("/api/programs/{program_id}/preflight")
    def program_preflight(program_id: str, response: Response, revision: int = Query(gt=0),
                          static_mode: bool = False) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return app.state.workflows.preflight_program(program_id, revision=revision, static_mode=static_mode)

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

    @app.post("/api/programs/{program_id}/archive")
    def archive_program(program_id: str, body: ProgramArchiveBody) -> dict[str, Any]:
        res = app.state.workflows.archive_program(program_id, archived=body.archived, revision=body.revision)
        if not res.get("ok"):
            if res.get("error") in ("PROGRAM_RUNNING", "PROGRAM_SCHEDULED", "STALE_PROGRAM"):
                raise HTTPException(status_code=409, detail=str(res.get("detail") or res.get("error")))
            raise HTTPException(status_code=404, detail="program_not_found")
        return res

    @app.post("/api/programs/restore-defaults")
    def restore_default_programs() -> dict[str, Any]:
        return app.state.workflows.restore_default_programs()

    @app.post("/api/programs/{program_id}/start")
    def start_program(program_id: str, body: ProgramStartBody | None = None) -> dict[str, Any]:
        return app.state.workflows.start_program(program_id, only_if_idle=True, **(body or ProgramStartBody()).model_dump())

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
    def list_checkin_sessions(response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        return {"sessions": app.state.workflows.list_checkin_sessions(), "settings": app.state.db.checkin_settings()}

    @app.put("/api/checkin/settings")
    def update_checkin_settings(body: CheckinSettingsBody) -> dict[str, Any]:
        if body.quick_sec >= body.assisted_sec:
            raise HTTPException(status_code=422, detail="按需陪护时间须长于快速引导")
        return app.state.workflows.update_checkin_settings(**body.model_dump())

    @app.post("/api/checkin/sessions")
    def start_checkin(body: CheckinStartBody) -> dict[str, Any]:
        state = app.state.state
        task = state.get_active_task() or {}
        if not body.confirm_preempt:
            if task.get("kind") == "nav":
                return {"ok": False, "error": "CONFIRM_REQUIRED", "detail": "请先确认停止当前带路并切换至入住伴随"}
            # Recheck under the task mutex. A route can start after the read above.
            return app.state.workflows.start_checkin(body.guest_label, body.lang, mode=body.mode, only_if_idle=True)

        deferred: list[Callable[[], Any]] = []

        def switch(revision: str) -> dict[str, Any]:
            current = state.get_active_task() or {}
            if (not body.owner_id or current.get("kind") != "nav" or current.get("owner_id") != body.owner_id
                    or current.get("ending_route") or current.get("phase") not in (
                        "NAVIGATING", "RETURNING_ORIGIN", "RETURN_PAUSED", "ARRIVED",
                        "SPEAKING_ARRIVAL", "DWELLING", "WAITING_CONVERSATION")):
                return {"ok": False, "error": "NAV_CHANGED", "detail": "原路线已变更或正在待客，请重新核实"}
            # The preemption callback must confirm a full stop before the task can transfer.
            return app.state.workflows.start_checkin(
                body.guest_label, body.lang, mode=body.mode, expected_revision=revision,
                after_release=deferred,
            )

        return dashboard_motion(body.motion_revision, switch, after_release=deferred)

    @app.post("/api/checkin/sessions/{session_id}/step")
    def advance_checkin(session_id: str, body: CheckinStepBody) -> dict[str, Any]:
        return app.state.workflows.advance_checkin(session_id, version=body.version, confirmed=body.confirmed)

    @app.post("/api/checkin/sessions/{session_id}/assist")
    def assist_checkin(session_id: str, body: CheckinAssistBody) -> dict[str, Any]:
        return app.state.workflows.assist_checkin(session_id, **body.model_dump())

    @app.post("/api/checkin/sessions/{session_id}/repeat")
    def repeat_checkin(session_id: str, body: CheckinCommandBody) -> dict[str, Any]:
        return app.state.workflows.repeat_checkin(session_id, version=body.version)

    @app.post("/api/checkin/sessions/{session_id}/handoff")
    def handoff_checkin(session_id: str, body: CheckinHandoffBody) -> dict[str, Any]:
        return app.state.workflows.handoff_checkin(session_id, body.reason, version=body.version)

    @app.post("/api/checkin/sessions/{session_id}/cancel")
    def cancel_checkin(session_id: str, body: CheckinCommandBody) -> dict[str, Any]:
        return app.state.workflows.cancel_checkin(session_id, version=body.version)

    @app.post("/api/checkin/sessions/{session_id}/release-privacy")
    def release_checkin_privacy(session_id: str, body: CheckinStepBody) -> dict[str, Any]:
        if not body.confirmed:
            return {"ok": False, "error": "CONFIRM_REQUIRED", "detail": "请现场确认核验已结束"}
        return app.state.workflows.release_privacy(session_id, body.version)

    @app.post("/api/checkin/sessions/{session_id}/guide")
    def guide_checkin(session_id: str, body: CheckinGuideBody) -> dict[str, Any]:
        if not body.confirmed:
            return {"ok": False, "error": "CONFIRM_REQUIRED", "detail": "请先确认宾客需要电梯口带路"}
        deferred: list[Callable[[], Any]] = []
        return dashboard_motion(
            body.motion_revision,
            lambda revision: app.state.workflows.guide_checkin(
                session_id, version=body.version, revision=revision, after_release=deferred,
            ),
            after_release=deferred,
        )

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
            result = pms.batch_update_tasks(body.task_ids, body.action, complete_cleaning=body.complete_cleaning)
        app.state.workflows.sync_checkin_tasks()
        return result

    @app.post("/api/pms/tasks/{task_id}/start")
    def pms_start_task(task_id: int, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, StaffTaskAdapter):
                raise PmsValidationError("TASKS_UNSUPPORTED", "当前数据源不支持员工工单", http_status=409)
            task = pms.start_task(task_id)
        if task["task_type"] == "checkin_help":
            app.state.workflows.sync_checkin_tasks()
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
        if task["task_type"] == "checkin_help":
            app.state.workflows.sync_checkin_tasks()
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

    @app.post("/api/pms/catalog/{item}/delete")
    def delete_catalog_item(item: str, body: CatalogDeleteBody, x_pms_revision: str = Header(...)) -> dict[str, Any]:
        with app.state.pms.write(x_pms_revision) as pms:
            if not isinstance(pms, CatalogAdapter):
                raise PmsValidationError("CATALOG_UNSUPPORTED", "当前数据源不支持耗材目录", http_status=409)
            return pms.delete_item(item, revision=body.revision)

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

    @app.post("/api/pms/simulate-today")
    def pms_simulate_today(x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        overview = app.state.pms.regenerate_daily_simulation(x_pms_revision)
        return {"ok": True, "overview": overview}

    @app.get("/api/pms/simulation")
    def pms_simulation(horizon_days: int = 3) -> dict[str, Any]:
        with app.state.pms.daily_simulation() as (simulation, today):
            return simulation.overview(today, horizon_days)

    @app.get("/api/pms/simulation/{item}/history")
    def pms_simulation_history(item: str, days: int = 30, x_pms_revision: str = Header(...)) -> dict[str, Any]:
        with app.state.pms.daily_simulation() as (simulation, today):
            return simulation.history(today, item, days, x_pms_revision)

    @app.get("/api/pms/simulation/{item}/validation")
    def pms_simulation_validation(item: str, days: int = 30, x_pms_revision: str = Header(...)) -> dict[str, Any]:
        with app.state.pms.daily_simulation() as (simulation, today):
            return simulation.validation(today, item, days, x_pms_revision)

    @app.get("/api/pms/simulation/export.csv")
    def pms_simulation_export(x_pms_revision: str = Header(...)) -> Response:
        with app.state.pms.daily_simulation() as (simulation, today):
            data = simulation.export(today, x_pms_revision)
            return Response("\ufeff" + data, media_type="text/csv", headers={
                "Content-Disposition": f'attachment; filename="supply-simulation-{today.isoformat()}.csv"',
                "Cache-Control": "no-store",
            })

    @app.get("/api/pms/forecast/{item}/validation")
    def pms_forecast_validation(item: str, days: int = 30, example: bool = False,
                                x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        return app.state.pms.validate_forecast(item, days=days, example=example, expected=x_pms_revision)

    @app.get("/api/pms/inventory/{item}/history")
    def pms_stock_history(item: str, days: int = 14, x_pms_revision: str | None = Header(None)) -> dict[str, Any]:
        return app.state.pms.stock_history(item, days=days, expected=x_pms_revision)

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

        async def relay() -> None:
            initial = await asyncio.to_thread(app.state.state.snapshot)
            await asyncio.wait_for(
                websocket.send_json({"type": "snapshot", "data": initial}),
                timeout=5.0,
            )
            while True:
                event = await q.get()
                await asyncio.wait_for(
                    websocket.send_json({"type": "event", "data": event}),
                    timeout=5.0,
                )

        # A front desk tablet can disconnect while the companion is waiting
        # quietly. Do not retain its queue until the next hotel event.
        try:
            async with asyncio.TaskGroup() as tasks:
                sender = tasks.create_task(relay())
                while (await websocket.receive())["type"] != "websocket.disconnect":
                    continue
                sender.cancel()
        except* (WebSocketDisconnect, ConnectionClosed, asyncio.TimeoutError, OSError, RuntimeError):
            logger.debug("dashboard_websocket_disconnected", exc_info=True)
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
