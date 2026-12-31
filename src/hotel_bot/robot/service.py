"""Safety-gated robot service facade composing cohesive robot mixins."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import logging
import math
from pathlib import Path
import threading
import time
from typing import Any, Callable

from ..db import Database
from ..config import Settings
from ..knowledge import DiningVenue, HotelKnowledge
from ..state import AppState
from .actions import RobotActionsMixin
from .backend import HduHttpBackend, MCAP_ACTION_META, RobotBackend, RobotBackendError
from .head_screen import HeadScreenCoordinator, HeadScreenPriority
from .library import ResourceLibrary
from .nav_exec import RobotNavExecMixin
from .nav_routing import RobotNavRoutingMixin
from .nav_state import RobotNavStateMixin
from .prompts import (
    DEFAULT_MOTION_CLEARANCE_M,
    ARRIVAL_GESTURE_CLEARANCE_M,
    LOW_BATTERY_THRESHOLD_PCT,
    GESTURE_RESOURCES,
    ARRIVAL_GESTURE_ACTION_BY_POI,
    ARRIVAL_GESTURE_BY_POI,
    ARRIVAL_GESTURE_META,
    LOBBY_BAR_ARRIVAL_PROMPTS,
    ARRIVAL_PROMPTS,
    TOUR_SAFETY_APOLOGY_PROMPTS,
    STALL_WARN_PROMPTS,
    STALL_ABORT_PROMPTS,
    TOUR_TRANSITION_PROMPTS,
    GESTURE_CATALOG,
    DANCE_CATALOG,
    HEAD_SCREEN_CATALOG,
    HEAD_SCREEN_MAP,
    PHOTO_CLIPS,
    _extract_battery_min_pct,
    localized_poi_name,
    _extract_pose_xy,
    stall_warn_prompt_text,
    stall_abort_prompt_text,
    tour_safety_apology_text,
    tour_transition_prompt_text,
    dining_route_poi,
    arrival_prompt_text,
    _playback_uncertain,
    _arrival_receipt,
    _consistent_tts_receipt,
    SafetyDenied,
    _RouteLeg,
    _RoutePlan,
    _GuestWait,
)
from .safety import RobotSafetyMixin
from .waypoint_tasks import WaypointTask, public_text


logger = logging.getLogger(__name__)


class RobotService(
    RobotSafetyMixin,
    RobotNavStateMixin,
    RobotNavRoutingMixin,
    RobotNavExecMixin,
    RobotActionsMixin,
):
    """Thread-safe service enforcing hard motion safety gates on A3-Ultra."""

    def __init__(
        self,
        backend: RobotBackend,
        state: AppState,
        db: Database,
        *,
        pois: list[dict[str, Any]],
        knowledge: HotelKnowledge | None = None,
        bindings_path: str = "",
        map_workspace: Any | None = None,
        auto_return_origin: bool = True,
        return_dwell_sec: float = 3.0,
        tour_stop_dwell_sec: float | None = None,
        arrival_gesture_enabled: bool = True,
        nav_poll_interval_sec: float | None = None,
        nav_leg_timeout_sec: float = 300.0,
        nav_poll_max_consecutive_errors: int = 3,
        nav_stall_enabled: bool | None = None,
        nav_stall_warn_sec: float = 12.0,
        nav_stall_warn_cooldown_sec: float = 15.0,
        nav_stall_abort_sec: float = 40.0,
        nav_stall_move_eps_m: float = 0.15,
        arrival_tts_wait_max_sec: float = 15.0,
        arrival_tts_poll_interval_sec: float | None = None,
        arrival_mcap_settle_max_sec: float = 1.5,
        arrival_gesture_wait_max_sec: float = 10.0,
        aimdk_voice_yield_max_sec: float = 1.5,
        return_voice_defer_max_sec: float = 15.0,
        arrival_screen_hold_sec: float = 8.0,
        return_chat_idle_sec: float = 10.0,
        return_chat_farewell_sec: float = 3.0,
        return_chat_max_hold_sec: float = 60.0,
        nav_stop_timeout_sec: float | None = None,
        nav_stop_poll_sec: float | None = None,
        voice_resume_ttl_sec: float = 180.0,
        voice_idle_sec: float = 90.0,
        voice_clock: Callable[[], float] = time.monotonic,
        auto_monitor: bool = True,
    ) -> None:
        self.backend = backend
        self.state = state
        self.db = db
        self.library = ResourceLibrary(backend, db, state.mock, GESTURE_RESOURCES)
        self._pois = {str(p["poi_id"]): p for p in pois if p.get("poi_id")}
        self._knowledge = knowledge
        self._map_workspace = map_workspace
        self._binding_map_id: str | None = None
        self._bindings = self._load_bindings(bindings_path)
        self.last_head_screen = "hotel_expr_neutral"
        self.auto_return_origin = bool(auto_return_origin)
        self.return_dwell_sec = max(0.0, float(return_dwell_sec))
        self.tour_stop_dwell_sec = (
            max(0.0, float(tour_stop_dwell_sec))
            if tour_stop_dwell_sec is not None
            else (0.05 if state.mock else 0.8)
        )
        self.arrival_gesture_enabled = bool(arrival_gesture_enabled)
        self.nav_poll_interval_sec = (
            float(nav_poll_interval_sec)
            if nav_poll_interval_sec is not None
            else (0.2 if state.mock else 1.5)
        )
        self.nav_leg_timeout_sec = max(0.01, float(nav_leg_timeout_sec))
        self.nav_poll_max_consecutive_errors = max(1, int(nav_poll_max_consecutive_errors))
        self.nav_stall_enabled = (not state.mock) if nav_stall_enabled is None else bool(nav_stall_enabled)
        self.nav_stall_warn_sec = max(0.01, float(nav_stall_warn_sec))
        self.nav_stall_warn_cooldown_sec = max(0.01, float(nav_stall_warn_cooldown_sec))
        self.nav_stall_abort_sec = max(self.nav_stall_warn_sec, float(nav_stall_abort_sec))
        self.nav_stall_move_eps_m = max(0.0, float(nav_stall_move_eps_m))
        self.arrival_tts_wait_max_sec = max(0.0, float(arrival_tts_wait_max_sec))
        self.arrival_tts_poll_interval_sec = (
            max(0.005, float(arrival_tts_poll_interval_sec))
            if arrival_tts_poll_interval_sec is not None
            else (0.05 if state.mock else 0.5)
        )
        self.arrival_mcap_settle_max_sec = max(0.0, float(arrival_mcap_settle_max_sec))
        self.arrival_gesture_wait_max_sec = max(0.0, float(arrival_gesture_wait_max_sec))
        self.aimdk_voice_yield_max_sec = max(0.0, float(aimdk_voice_yield_max_sec))
        self.return_voice_defer_max_sec = max(0.0, float(return_voice_defer_max_sec))
        self.arrival_screen_hold_sec = max(0.0, float(arrival_screen_hold_sec))
        self.return_chat_idle_sec = max(0.01, float(return_chat_idle_sec))
        self.return_chat_farewell_sec = max(0.01, float(return_chat_farewell_sec))
        self.return_chat_max_hold_sec = max(self.return_chat_farewell_sec, float(return_chat_max_hold_sec))
        self.auto_monitor = bool(auto_monitor)
        self.nav_stop_timeout_sec = nav_stop_timeout_sec if nav_stop_timeout_sec is not None else (0.08 if state.mock else 3.0)
        self.nav_stop_poll_sec = nav_stop_poll_sec if nav_stop_poll_sec is not None else (0.005 if state.mock else 0.2)
        self.voice_resume_ttl_sec = voice_resume_ttl_sec
        self.voice_idle_sec = voice_idle_sec
        for value in (self.nav_stop_timeout_sec, self.nav_stop_poll_sec, self.voice_resume_ttl_sec, self.voice_idle_sec):
            if not math.isfinite(value) or value <= 0:
                raise ValueError("导航计时参数必须是有限正数")
        self._voice_clock = voice_clock

        self._nav_lock = threading.RLock()
        self._closing = False
        self._speech_closed = threading.Event()
        self._estop_lock = threading.Lock()
        self._estop_pending = 0
        self._checkin_arrival: Callable[[str, threading.Event, str, str | None], bool] | None = None
        self._action_dispatch = threading.RLock()
        self._nav_stop_event: threading.Event | None = None
        self._nav_monitor_thread: threading.Thread | None = None
        self._nav_owner_id: str | None = None
        self._nav_leg: _RouteLeg | None = None
        self._guest_wait: _GuestWait | None = None
        self._latest_stop: _GuestWait | None = None
        self._expired_voice_session: str | None = None
        self._stop_workers: set[threading.Thread] = set()
        self._wait_timers: set[threading.Thread] = set()
        # Remains set until even a late navigate response has been dealt with.
        self._nav_submitting: threading.Event | None = None
        self._submission_tid: int | None = None
        self._arrival_inflight: threading.Event | None = None
        self._chat_braking: threading.Event | None = None
        self._idle_braking = False
        self._nav_preflights = 0
        self._stop_generation = 0
        self._nav_task_id: int | None = None
        self._uncancelled_nav_task_id: int | None = None
        self._nav_target_poi: str | None = None
        self._nav_map_id = ""
        self._nav_waypoint_id = ""
        if self._map_workspace is not None:
            self._map_workspace.on_change = self._map_changed
        self._nav_in_motion: bool = False
        self._arrival_gesture_active: bool = False
        self._gesture_stop_lock = threading.Lock()
        self._return_pause_event: threading.Event | None = None
        self._return_continue = threading.Event()
        self._leg_wake_event: threading.Event | None = None
        self._chat_activity_event: threading.Event | None = None
        self._chat_last_activity_at: float = 0.0
        self._chat_farewell_hint: bool = False
        self._tts_observer: Callable[[str, str], None] | None = None
        self._tts_done_observer: Callable[[], None] | None = None
        self._manual_tts_trace_id: str = ""
        self._manual_tts_pending: threading.Event | None = None
        self._uncertain_tts_ids: set[str] = set()
        self._manual_tts_stop_lock = threading.Lock()
        self._manual_motion_id: str | None = None
        self._uncertain_motion_ids: set[str] = set()
        self._manual_stop_lock = threading.Lock()
        self._quick_action_id: str | None = None
        self.state.set_pause_observer(self._stop_manual_motion)
        self._voice_busy_checker: Callable[[], bool] | None = None
        self._nav_cue_checker: Callable[[], bool] | None = None
        self._tts_wake_event = threading.Event()
        self._head_screen = HeadScreenCoordinator(
            self._backend_play_head_screen,
            on_played=self._on_head_screen_played,
        )

    @property
    def motion_revision(self) -> str:
        return self.state.motion_revision

    @staticmethod
    def _stale_request() -> dict[str, Any]:
        return {"ok": False, "error": "NAV_CHANGED", "returning_origin": False,
                "detail": "任务或运动状态已变化，请刷新看板后核实"}

    def program_channel_status(self, channel: str, identifier: str) -> dict[str, Any]:
        """Read only the command that was actually submitted by the program."""
        if channel == "speech":
            return self.backend.tts_status(identifier)
        if channel == "motion":
            return self.backend.action_status(identifier)
        raise ValueError("未知演出通道")

    def program_speech_finished(self) -> None:
        self._fire_tts_done_observer()

    def shutdown(self) -> None:
        with self._nav_lock:
            if self._closing:
                return
            self._closing = True
            self._stop_generation += 1
            owner = self._nav_owner_id
            thread = self._nav_monitor_thread
        # Retain the route and its cancellation token until the sender (or
        # arrival worker) has reconciled even a delayed device receipt.
        if owner:
            try:
                result = self._request_stop(session_id=None, reason="shutdown", owner_id=owner,
                                            end=True, emergency=True)
                if result.get("error") == "GUEST_STOPPING":
                    pending = self.stop_feedback(result["stop_id"])
                    if pending is not None:
                        pending.result(timeout=self.nav_stop_timeout_sec)
            except TimeoutError:
                logger.warning("shutdown_nav_stop_pending")
                self.state.latch_emergency_pause("服务关闭时停车尚未确认，请现场核实")
            except Exception:
                logger.exception("shutdown_nav_stop_failed")
                self.state.latch_emergency_pause("服务关闭时停车异常，请现场核实")
        with self._nav_lock:
            workers = list(self._stop_workers | self._wait_timers)
            for event in (self._nav_stop_event, self._leg_wake_event, self._chat_activity_event, self._tts_wake_event):
                if event is not None:
                    event.set()
        self._stop_manual_motion()
        try:
            self.stop_manual_tts()
        except Exception:
            logger.exception("shutdown_manual_tts_stop_failed")
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=1.0)
        for worker in workers:
            if worker is not threading.current_thread() and worker.is_alive():
                worker.join(timeout=self.nav_stop_timeout_sec + 0.1)
        # A brake worker may still need to announce an unconfirmed stop
        # during shutdown. Close the output gates before the transport.
        self._speech_closed.set()
        self._head_screen.shutdown()
        close_fn = getattr(self.backend, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                logger.exception("robot_backend_close_failed")

    def get_status(self) -> dict[str, Any]:
        observation = self.library.begin_observation()
        try:
            health = self.backend.health()
            self.library.observe_connection(
                (health.get("inventory_instance") or "") if health.get("online", True) is True else "",
                observation=observation, skill_connected=health.get("skill_status_connected") is True,
            )
            tel = self.state.read_telemetry(self.backend.telemetry)
            online = health.get("online", True) is True and tel.get("online", True) is True
            if not online:
                self.library.observe_connection("", observation=observation)
            return {"online": online, "health": health, "telemetry": tel, "last_head_screen": self.last_head_screen}
        except RobotBackendError as exc:
            self.library.observe_connection("", observation=observation)
            return {"online": False, "error": exc.code, "detail": exc.detail, "last_head_screen": self.last_head_screen}


__all__ = [
    "RobotService",
    "DEFAULT_MOTION_CLEARANCE_M",
    "ARRIVAL_GESTURE_CLEARANCE_M",
    "LOW_BATTERY_THRESHOLD_PCT",
    "GESTURE_RESOURCES",
    "ARRIVAL_GESTURE_ACTION_BY_POI",
    "ARRIVAL_GESTURE_BY_POI",
    "ARRIVAL_GESTURE_META",
    "LOBBY_BAR_ARRIVAL_PROMPTS",
    "ARRIVAL_PROMPTS",
    "TOUR_SAFETY_APOLOGY_PROMPTS",
    "STALL_WARN_PROMPTS",
    "STALL_ABORT_PROMPTS",
    "TOUR_TRANSITION_PROMPTS",
    "GESTURE_CATALOG",
    "DANCE_CATALOG",
    "HEAD_SCREEN_CATALOG",
    "HEAD_SCREEN_MAP",
    "PHOTO_CLIPS",
    "_extract_battery_min_pct",
    "localized_poi_name",
    "_extract_pose_xy",
    "stall_warn_prompt_text",
    "stall_abort_prompt_text",
    "tour_safety_apology_text",
    "tour_transition_prompt_text",
    "dining_route_poi",
    "arrival_prompt_text",
    "_playback_uncertain",
    "_arrival_receipt",
    "_consistent_tts_receipt",
    "SafetyDenied",
    "_RouteLeg",
    "_RoutePlan",
    "_GuestWait",
]
