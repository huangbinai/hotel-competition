"""Gestures, dances, TTS, head screen, and voice/observer hooks."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
import json
import logging
import math
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from ..db import Database
from ..config import Settings
from ..knowledge import DiningVenue, HotelKnowledge, spoken_floor
from ..state import AppState, TaskPriority, priority_label
from .backend import HduHttpBackend, MCAP_ACTION_META, RobotBackend, RobotBackendError
from .head_screen import HeadScreenCoordinator, HeadScreenPriority
from .library import ResourceLibrary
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
from .waypoint_tasks import WaypointTask, public_text

logger = logging.getLogger("hotel_bot.robot.service")


class RobotActionsMixin:
    """Gestures, dances, TTS, head screen, and voice/observer hooks."""

    def _backend_play_head_screen(self, asset_id: str, repeat: int, priority: int) -> dict[str, Any]:
        return self.backend.play_head_screen(asset_id, repeat=repeat, priority=priority)

    def _on_head_screen_played(self, asset_id: str, repeat: int, source: str, layer: int) -> None:
        self.last_head_screen = asset_id
        self.state.publish_event(
            "head_screen",
            "played",
            {"asset_id": asset_id, "repeat": repeat, "source": source, "layer": layer},
        )

    def set_tts_observer(self, cb: Callable[[str, str], None] | None) -> None:
        """Register callback(text, lang) fired before AimDK TTS so voice echo guard arms."""
        with self._nav_lock:
            self._tts_observer = cb

    def set_checkin_arrival(self, callback: Callable[[str, threading.Event, str, str | None], bool] | None) -> None:
        with self._nav_lock:
            self._checkin_arrival = callback

    def accept_kiosk_arrival(
        self, owner: str, stop: threading.Event, task: dict[str, Any], on_preempt: Callable[[str], None],
    ) -> bool:
        # The workflow holds the task transition lock. A concurrent voice brake
        # either owns this route first, or finds an already stationary companion.
        with self._nav_lock:
            if self._nav_stop_event is not stop or self._guest_wait or self._nav_in_motion:
                return False
            if not self.state.accept_kiosk_arrival(owner, stop, task, on_preempt):
                return False
            self._arrival_inflight = None
            self._nav_owner_id = self._nav_stop_event = self._nav_task_id = self._nav_target_poi = None
            self._return_pause_event = self._leg_wake_event = self._chat_activity_event = None
            return True

    def set_tts_done_observer(self, cb: Callable[[], None] | None) -> None:
        """Register callback() fired once AimDK arrival TTS finishes/cancels."""
        with self._nav_lock:
            self._tts_done_observer = cb

    def set_voice_busy_checker(self, cb: Callable[[], bool] | None) -> None:
        """Register callback() returning True while LinkSoul voice channel is actively busy."""
        with self._nav_lock:
            self._voice_busy_checker = cb

    def set_nav_cue_checker(self, cb: Callable[[], bool] | None) -> None:
        """Register callback() returning True when active LinkSoul speech is only a nav departure cue."""
        with self._nav_lock:
            self._nav_cue_checker = cb

    def notify_external_tts_activity(self) -> None:
        """Wake any active AimDK TTS status poll immediately (never marks AimDK TTS complete by itself)."""
        self._tts_wake_event.set()

    def on_external_tts_finished(self) -> None:
        """Alias for notify_external_tts_activity()."""
        self.notify_external_tts_activity()

    def _fire_tts_done_observer(self) -> None:
        with self._nav_lock:
            cb = self._tts_done_observer
        if cb is not None:
            try:
                cb()
            except Exception:
                logger.exception("tts_done_observer_failed")

    def _is_voice_busy(self) -> bool:
        with self._nav_lock:
            checker = self._voice_busy_checker
        if checker is None:
            return False
        try:
            return bool(checker())
        except Exception:
            logger.exception("voice_busy_checker_failed")
            return False

    def checkin_voice_idle(self) -> bool:
        """An uncertain voice state permits neither an optional announcement nor a silent departure."""
        with self._nav_lock:
            checker = self._voice_busy_checker
        try:
            return checker is None or not checker()
        except Exception:
            logger.exception("checkin_voice_state_unknown")
            return False

    def _is_nav_departure_cue_only(self) -> bool:
        with self._nav_lock:
            checker = self._nav_cue_checker
        if checker is None:
            return False
        try:
            return bool(checker())
        except Exception:
            logger.exception("nav_cue_checker_failed")
            return False

    def _renew_lease_if_supported(self) -> None:
        ensure = getattr(self.backend, "ensure_lease", None)
        if not callable(ensure):
            return
        try:
            ensure()
        except Exception:
            logger.debug("lease_renew_best_effort_failed", exc_info=True)

    def _wait_voice_idle(self, stop_event: threading.Event, max_sec: float) -> bool:
        """Wait cancellably for LinkSoul voice channel to become idle, up to max_sec."""
        if max_sec <= 0:
            return not self._is_voice_busy()
        deadline = time.monotonic() + max_sec
        poll_step = 0.05 if self.state.mock else 0.2
        while not stop_event.is_set():
            if not self._is_voice_busy():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self._renew_lease_if_supported()
            if stop_event.wait(min(poll_step, remaining)):
                return False
        return False

    def _safe_head_screen(
        self,
        asset_id: str,
        *,
        layer: int | HeadScreenPriority = HeadScreenPriority.WORKFLOW,
        source: str = "nav",
        ttl_sec: float | None = None,
    ) -> None:
        if asset_id not in HEAD_SCREEN_MAP:
            return
        try:
            self.play_head_screen(asset_id, layer=layer, source=source, ttl_sec=ttl_sec)
        except Exception:
            logger.exception("head_screen_best_effort_failed asset=%s source=%s", asset_id, source)

    def _safe_clear_head_screen(self, *sources: str, through_seq: int | None = None) -> None:
        try:
            self._head_screen.clear_sources(list(sources), through_seq=through_seq)
        except Exception:
            logger.exception("head_screen_clear_best_effort_failed sources=%s", sources)

    def _stop_arrival_gesture(self, reason: str, *, route: threading.Event | None = None) -> bool:
        # A concurrent dwell worker must not clear the flag before its receipt.
        with self._gesture_stop_lock:
            with self._nav_lock:
                if route is not None and self._nav_stop_event is not route:
                    return False
                if not self._arrival_gesture_active:
                    return True
            try:
                reply = self.backend.stop_aimdk(reason, include_tts=False)
                if (reply.get("ok") is not True or reply.get("error") or reply.get("cached")
                        or reply.get("accepted", True) is not True):
                    logger.error("arrival_gesture_stop_unconfirmed reason=%s", reason)
                    return False
            except Exception:
                logger.exception("stop_arrival_gesture_failed reason=%s", reason)
                return False
            with self._nav_lock:
                self._arrival_gesture_active = False
            return True

    def perform_gesture(
        self,
        gesture_id: str,
        *,
        lang: str = "zh",
        priority: TaskPriority | int = TaskPriority.NAV,
        owner_id: str | None = None,
        cancel_event: threading.Event | None = None,
        expected_revision: str | None = None,
        dashboard_shortcut: bool = False,
    ) -> dict[str, Any]:
        if expected_revision is not None and self.motion_revision != expected_revision:
            return self._stale_request()
        with self._nav_lock:
            generation = self._stop_generation
            safety_epoch = self.state.safety_epoch
        program = priority == TaskPriority.PROGRAM
        synced = gesture_id.startswith("sync_")
        spec = GESTURE_RESOURCES.get(gesture_id)
        if synced and program and owner_id:
            spec = self.library.resolve(gesture_id)
        if gesture_id in self.library.blocked():
            return {"ok": False, "error": "RESOURCE_MISSING", "detail": "机器人上缺少该动作，请重新同步"}
        if spec is None:
            return {"ok": False, "error": "UNKNOWN_GESTURE", "detail": "动作未登记或尚未通过节目核验"}
        kind, resource_id, min_clearance = spec
        if program:
            min_clearance = DEFAULT_MOTION_CLEARANCE_M
        try:
            self._check_motion_interlocks(require_clearance_m=min_clearance)
        except SafetyDenied as exc:
            logger.warning("gesture_denied id=%s code=%s msg=%s", gesture_id, exc.code, exc.message)
            if exc.code == "CLEARANCE_BLOCKED" and not program:
                self._safe_head_screen(
                    "hotel_banner_clearance_warn",
                    layer=HeadScreenPriority.SAFETY,
                    source="safety_clearance",
                    ttl_sec=6.0,
                )
            self.state.publish_event(
                "safety",
                "gesture_denied",
                {"gesture_id": gesture_id, "code": exc.code, "message": exc.message},
            )
            return {"ok": False, "error": exc.code, "detail": exc.message, "min_obstacle_m": exc.min_obstacle_m}
        except RobotBackendError as exc:
            logger.error("gesture_telemetry_failed id=%s code=%s detail=%s", gesture_id, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        # Allow gestures while parked in DWELLING / WAITING_CONVERSATION / RETURN_PAUSED
        # without clobbering active_task or breaking auto-return.
        effective_owner = owner_id
        parked_revision = None
        if effective_owner is None:
            observed_revision = self.motion_revision
            active_now = self.state.get_active_task()
            with self._nav_lock:
                moving_now = self._nav_in_motion
            if (
                isinstance(active_now, dict)
                and active_now.get("kind") == "nav"
                and str(active_now.get("phase") or "").upper() in ("DWELLING", "WAITING_CONVERSATION", "RETURN_PAUSED")
                and not moving_now
            ):
                effective_owner = str(active_now.get("owner_id") or "")
                parked_revision = observed_revision
                self.note_chat_activity(is_farewell=False)

        reused_owner = bool(effective_owner and self.state.can_run_under_owner(effective_owner))
        if parked_revision is not None and not reused_owner:
            return self._stale_request()
        if program and owner_id and not reused_owner:
            return {"ok": False, "error": "OWNER_LOST", "detail": "演出已被中止"}
        temp_owner: str | None = None
        if not reused_owner:
            temp_owner = effective_owner or f"action:{gesture_id}:{uuid4().hex[:8]}"
            acquired, blocking = self.state.acquire_task(
                {"kind": "action", "gesture_id": gesture_id, "action_kind": kind, "lang": lang},
                priority,
                owner_id=temp_owner,
                on_preempt=lambda reason: self.abort_actions(reason, include_tts=False),
                reason=f"preempted_by_gesture_{gesture_id}",
                expected_revision=expected_revision,
                expected_safety_epoch=safety_epoch,
            )
            if not acquired:
                return self._busy_response(blocking)

        try:
            is_mcap = kind == "action" and isinstance(resource_id, str) and resource_id.endswith(".mcap")
            # Only play_arrival_mcap, called by the arrival workflow, may
            # request the reduced radius. A manual pointing cue needs 2 m.
            clearance_tier = "standard"
            duration_ms = ARRIVAL_GESTURE_META.get(resource_id, (gesture_id, 8000))[1] if is_mcap else None

            def authorize() -> None:
                if synced and self.library.resolve(gesture_id) != spec:
                    raise RobotBackendError("RESOURCE_CHANGED", "动作核验已失效，请重新同步")
                with self._nav_lock:
                    if (self._closing or self.state.motion_paused or self.state.privacy_session_id
                            or self.state.checkin_waiting or safety_epoch != self.state.safety_epoch
                            or not self.state.can_run_under_owner(temp_owner or effective_owner)
                            or generation != self._stop_generation or (cancel_event and cancel_event.is_set())
                            or (reused_owner and expected_revision is not None and self.motion_revision != expected_revision)
                            or (parked_revision is not None and (parked_revision != self.motion_revision
                                or self._nav_in_motion or self._nav_submitting is not None))):
                        raise RobotBackendError("CANCELLED", "动作下发前已取消")

            with self._action_dispatch:
                authorize()
                res = self.backend.play_action(
                    kind,
                    gesture_id,
                    clearance_m=min_clearance,
                    resource_id=resource_id,
                    clearance_tier=clearance_tier,
                    duration_ms=duration_ms,
                    **({"authorize": authorize} if isinstance(self.backend, HduHttpBackend) else {}),
                )
                if res.get("cached") or "ok" not in res:
                    return {"ok": False, "error": "ACTION_UNCONFIRMED", "detail": "动作回执未确认"}
                if (res.get("ok") is not True or res.get("error") or res.get("accepted") is False
                        or res.get("status") in ("FAILED", "ABORTED")):
                    return {"ok": False, "error": res.get("error") or "ACTION_REJECTED", "detail": "机器人未接受动作"}
                if owner_id is None and not program:
                    # The device can keep playing after the transient task slot
                    # is released. Publish its identity in actual dispatch order.
                    with self._nav_lock:
                        if dashboard_shortcut:
                            self._quick_action_id = res.get("cmd_id")
                        self._manual_motion_id = res.get("cmd_id") if res.get("status") != "COMPLETED" else None
                        cancelled = (self._closing or self.state.motion_paused or self.state.safety_epoch != safety_epoch
                                     or generation != self._stop_generation or (cancel_event and cancel_event.is_set()))
                    if cancelled:
                        self._stop_manual_motion()
                        return {"ok": False, "error": "CANCELLED", "detail": "下发期间动作已取消"}
        except RobotBackendError as exc:
            logger.error("gesture_failed id=%s code=%s detail=%s", gesture_id, exc.code, exc.detail)
            if (owner_id is None and not program and exc.attempted_id
                    and _playback_uncertain({"error": exc.code})):
                if not self._stop_manual_motion(exc.attempted_id):
                    return {"ok": False, "error": "STOP_UNCONFIRMED", "detail": "快捷动作停止未确认，请立即现场核实"}
            return {"ok": False, "error": exc.code, "detail": exc.detail}
        finally:
            if temp_owner is not None:
                self.state.release_task(temp_owner)

        try:
            self.state.publish_event(
                "robot",
                "gesture_started",
                {"gesture_id": gesture_id, "kind": kind, "lang": lang, "cmd_id": res.get("cmd_id")},
            )
        except Exception:
            logger.exception("gesture_start_notification_failed")
        return {"ok": True, "gesture_id": gesture_id, "kind": kind, "cmd_id": res.get("cmd_id"),
                "status": res.get("status", "STARTED"), "duration_ms": duration_ms}

    @property
    def quick_action_id(self) -> str | None:
        with self._nav_lock:
            return self._quick_action_id

    def _stop_manual_motion(self, attempted_id: str | None = None) -> bool:
        with self._manual_stop_lock:
            with self._nav_lock:
                # A second request can time out without ever reaching the HDU.
                # Its ID cannot replace the earlier, acknowledged motion.
                targets = {attempted_id} if attempted_id else self._uncertain_motion_ids.copy()
                if not attempted_id and self._manual_motion_id:
                    targets.add(self._manual_motion_id)
            failed = False
            while targets:
                cmd_id = targets.pop()
                try:
                    res = self.backend.stop_action(cmd_id)
                    if (res.get("ok") is not True or res.get("cmd_id") != cmd_id or res.get("error") or res.get("cached")
                            or not (res.get("stopped") is True or res.get("inactive") is True)):
                        raise RobotBackendError("STOP_UNCONFIRMED", "快捷动作停止未确认")
                except Exception:
                    logger.exception("manual_motion_stop_unconfirmed")
                    failed = True
                    self.state.latch_emergency_pause("快捷动作停止未确认，请立即现场核实")
                    with self._nav_lock:
                        self._uncertain_motion_ids.add(cmd_id)
                        if cmd_id == attempted_id and self._manual_motion_id and self._manual_motion_id != cmd_id:
                            targets.add(self._manual_motion_id)
                    continue
                with self._nav_lock:
                    self._uncertain_motion_ids.discard(cmd_id)
                    if self._manual_motion_id == cmd_id:
                        self._manual_motion_id = None
            if failed:
                try:
                    self.db.record_alert("CRITICAL", "ACTION_STOP_UNCONFIRMED", "快捷动作停止未确认，请立即现场核实")
                except Exception:
                    logger.exception("manual_motion_stop_alert_failed")
                return False
            with self._nav_lock:
                return not self._uncertain_motion_ids and (attempted_id is not None or self._manual_motion_id is None)

    def play_arrival_mcap(self, path: str, *, stop_event: threading.Event | None = None) -> dict[str, Any]:
        """Play arrival pointing gesture with 0.5m tiered clearance (cancellable settle retry on MOTION_UNSAFE/CHANNEL_BUSY)."""
        safety_epoch = self.state.safety_epoch

        def authorize() -> None:
            if (self._closing or self.state.privacy_session_id or self.state.checkin_waiting or self.state.motion_paused
                    or safety_epoch != self.state.safety_epoch or (stop_event is not None and stop_event.is_set())):
                raise RobotBackendError("CANCELLED", "到点动作已取消")

        deadline = time.monotonic() + self.arrival_mcap_settle_max_sec
        retry_step = 0.05 if self.state.mock else 0.15
        while True:
            if stop_event is not None and stop_event.is_set():
                return {"ok": False, "skipped": True, "error": "CANCELLED", "detail": "cancelled before arrival mcap"}
            try:
                self._check_motion_interlocks(require_clearance_m=ARRIVAL_GESTURE_CLEARANCE_M)
                if path not in ARRIVAL_GESTURE_BY_POI.values() or path not in ARRIVAL_GESTURE_META:
                    return {"ok": False, "skipped": True, "error": "UNKNOWN_GESTURE", "detail": "未登记的指引手势"}
                action_id, duration_ms = ARRIVAL_GESTURE_META[path]
                if stop_event is not None and stop_event.is_set():
                    return {"ok": False, "skipped": True, "error": "CANCELLED", "detail": "cancelled before arrival mcap"}
                with self._action_dispatch:
                    authorize()
                    res = self.backend.play_mcap(
                        path,
                        clearance_m=ARRIVAL_GESTURE_CLEARANCE_M,
                        action_id=action_id,
                        duration_ms=duration_ms,
                        **({"authorize": authorize} if isinstance(self.backend, HduHttpBackend) else {}),
                    )
                if res.get("cached") or "ok" not in res:
                    return {"ok": False, "error": "ACTION_UNCONFIRMED"}
                if res.get("ok") is not True or res.get("accepted") is False or res.get("error"):
                    return {"ok": False, "error": res.get("error") or "ACTION_REJECTED"}
                return {
                    "ok": True,
                    "skipped": False,
                    "action_id": action_id,
                    "cmd_id": res.get("cmd_id"),
                    "status": res.get("status", "STARTED"),
                    "duration_ms": duration_ms,
                }
            except SafetyDenied as exc:
                logger.info("arrival_mcap_skipped code=%s msg=%s path=%s", exc.code, exc.message, path)
                return {"ok": False, "skipped": True, "error": exc.code, "detail": exc.message}
            except RobotBackendError as exc:
                remaining = deadline - time.monotonic()
                if exc.code in ("MOTION_UNSAFE", "CHANNEL_BUSY") and remaining > 0:
                    logger.info("arrival_mcap_settle_retry code=%s remaining=%.2fs path=%s", exc.code, remaining, path)
                    wait_sec = min(retry_step, remaining)
                    if stop_event is not None:
                        if stop_event.wait(wait_sec):
                            return {"ok": False, "skipped": True, "error": "CANCELLED", "detail": "cancelled during settle"}
                    else:
                        time.sleep(wait_sec)
                    continue
                logger.warning("arrival_mcap_failed code=%s detail=%s", exc.code, exc.detail)
                return {"ok": False, "skipped": True, "error": exc.code, "detail": exc.detail}

    def abort_actions(self, reason: str = "STOP", *, include_tts: bool = True) -> dict[str, Any]:
        """Abort in-flight aimdk action and optionally TTS."""
        try:
            res = self.backend.stop_aimdk(reason, include_tts=include_tts)
            if res.get("ok") is not True or res.get("accepted") is False or res.get("error"):
                return {**res, "ok": False, "error": res.get("error") or "STOP_UNCONFIRMED"}
            return res
        except RobotBackendError as exc:
            logger.warning("abort_actions_failed reason=%s detail=%s", reason, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def play_tts(self, text: str, *, lang: str = "zh", is_interrupted: bool = False,
                 require_receipt: bool = False, authorize: Callable[[], None] | None = None) -> dict[str, Any]:
        """TTS is never blocked by motion_paused. Fires registered echo-guard observer."""
        if self._speech_closed.is_set():
            return {"ok": False, "error": "SERVICE_CLOSED", "detail": "语音服务已关闭"}

        def before_send() -> None:
            if authorize is not None:
                authorize()
            if self._speech_closed.is_set():
                raise RobotBackendError("SERVICE_CLOSED", "语音服务已关闭")

        with self._nav_lock:
            observer = self._tts_observer
        if observer is not None:
            try:
                observer(text, lang)
            except Exception:
                logger.exception("tts_observer_failed lang=%s", lang)
        try:
            before_send()
            if isinstance(self.backend, HduHttpBackend):
                res = self.backend.play_tts(text, lang=lang, is_interrupted=is_interrupted, authorize=before_send)
            else:
                res = self.backend.play_tts(text, lang=lang, is_interrupted=is_interrupted)
            return {"ok": not require_receipt, **res}
        except RobotBackendError as exc:
            self._fire_tts_done_observer()
            logger.error("tts_failed code=%s detail=%s", exc.code, exc.detail)
            result = {"ok": False, "error": exc.code, "detail": exc.detail}
            if authorize is not None and exc.attempted_id and _playback_uncertain(result):
                result["trace_id"] = exc.attempted_id
            return result

    def play_checkin_prompt(
        self, text: str, lang: str, *, stop: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Use the same trace-bound playback confirmation as other arrival prompts."""
        revision = self.motion_revision

        def authorize() -> None:
            if (self._closing or self.state.proactive_muted or (stop is not None and stop.is_set())
                    or (stop is None and revision != self.motion_revision)):
                raise RobotBackendError("CANCELLED", "陪护提示已取消")

        if stop is not None and stop.is_set():
            return {"ok": False, "error": "CANCELLED"}
        receipt = self.play_tts(text, lang=lang, is_interrupted=True, require_receipt=True, authorize=authorize)
        trace = receipt.get("trace_id")
        if trace and _playback_uncertain(receipt):
            self._best_effort_stop_tts(trace)
        valid = _consistent_tts_receipt(receipt) and isinstance(trace, str) and bool(trace.strip())
        if valid and _arrival_receipt(receipt, waiting=True) in ("running", "awaiting"):
            result = self._wait_for_tts_done(receipt, stop or threading.Event())
            if result == "completed" and not (stop and stop.is_set()):
                return {**receipt, "status": "COMPLETED", "tts_status": "COMPLETED"}
        elif receipt.get("ok") or not receipt.get("error"):
            self._fire_tts_done_observer()
        if valid and _arrival_receipt(receipt) == "completed" and not (stop and stop.is_set()):
            return receipt
        return {**receipt, "ok": False, "error": receipt.get("error") or "PLAYBACK_UNCONFIRMED"}

    def broadcast_tts(self, text: str, *, lang: str = "zh", asset_id: str | None = None) -> dict[str, Any]:
        """Manual dashboard TTS broadcast with privacy, length, language, and busy-task guards."""
        from ..dialogue.privacy import private_text
        from .waypoint_tasks import public_text
        raw = str(text or "").strip()
        if not 1 <= len(raw) <= 300:
            return {"ok": False, "error": "INVALID_TEXT", "detail": "请输入 1 到 300 字的播报内容"}
        if lang not in ("zh", "en", "ja", "ko"):
            return {"ok": False, "error": "INVALID_LANG", "detail": "仅支持中/英/日/韩四种语种"}
        if any(ord(c) < 32 for c in raw):
            return {"ok": False, "error": "INVALID_TEXT", "detail": "播报内容包含不支持的控制字符，请重新输入"}
        try:
            clean = public_text(raw, limit=300)
        except ValueError as exc:
            detail = str(exc)
            if "隐私" in detail or "号码" in detail or "手机" in detail or "证件" in detail:
                return {"ok": False, "error": "PRIVACY_BLOCKED", "detail": "播报内容疑似包含手机号、证件号或个人隐私信息，请改用通用称谓"}
            return {"ok": False, "error": "INVALID_TEXT", "detail": "播报内容包含不支持的控制字符，请重新输入"}
        if not clean or private_text(clean) != clean:
            return {"ok": False, "error": "PRIVACY_BLOCKED", "detail": "播报内容疑似包含手机号、证件号或个人隐私信息，请改用通用称谓"}
        clean_asset = str(asset_id or "").strip()
        if clean_asset and clean_asset not in HEAD_SCREEN_MAP:
            return {"ok": False, "error": "UNKNOWN_ASSET", "detail": f"未知头屏素材: {clean_asset}"}
        cancelled = threading.Event()
        with self._nav_lock:
            epoch = self.state.safety_epoch
            if self._uncertain_tts_ids:
                return {"ok": False, "error": "STOP_UNCONFIRMED", "detail": "上一次播报停止未确认，请先重试停止"}
            if (self._closing or self._manual_tts_pending is not None or self.state.privacy_session_id
                    or self.state.get_active_task()):
                return {"ok": False, "error": "TASK_BUSY", "detail": "当前有其他任务或播报，请空闲后再播报"}
            self._manual_tts_pending = cancelled

        def invalid() -> bool:
            return bool(cancelled.is_set() or self._closing or epoch != self.state.safety_epoch
                        or self.state.privacy_session_id or self.state.get_active_task())

        def authorize() -> None:
            if invalid():
                raise RobotBackendError("CANCELLED", "播报已取消或任务状态已变化")

        screen_ok: bool | None = None
        try:
            if clean_asset:
                scr = self.play_head_screen(clean_asset, source="manual", ttl_sec=12.0)
                screen_ok = bool(scr.get("ok"))
            res = self.play_tts(clean, lang=lang, is_interrupted=False, require_receipt=True, authorize=authorize)
            trace_id = res.get("trace_id")
            if (not _consistent_tts_receipt(res) or not isinstance(trace_id, str) or not trace_id.strip()
                    or _arrival_receipt(res, waiting=True) not in ("running", "awaiting", "completed")):
                if isinstance(trace_id, str) and trace_id and _playback_uncertain(res):
                    with self._nav_lock:
                        self._uncertain_tts_ids.add(trace_id)
                    stopped = self._stop_manual_trace(trace_id)
                    if not stopped["ok"]:
                        return stopped
                return {**res, "ok": False, "error": res.get("error") or "TTS_UNCONFIRMED"}
            with self._nav_lock:
                self._manual_tts_trace_id = trace_id
                interrupted = invalid()
                if not interrupted:
                    self._manual_tts_pending = None
            if interrupted:
                stopped = self._stop_manual_trace(trace_id)
                return {**stopped, "ok": False, "error": stopped.get("error") or "CANCELLED",
                        "detail": stopped.get("detail") or "播报已取消"}
        finally:
            with self._nav_lock:
                if self._manual_tts_pending is cancelled:
                    self._manual_tts_pending = None
        try:
            self.state.publish_event(
                "robot",
                "manual_tts",
                {"lang": lang, "length": len(clean), "asset_id": clean_asset},
            )
        except Exception:
            logger.exception("manual_tts_notification_failed")
        return {**res, "lang": lang, "asset_id": clean_asset, "screen_ok": screen_ok}

    def stop_manual_tts(self) -> dict[str, Any]:
        """Stop the most recent manual TTS broadcast (never interrupts active navigation/program)."""
        with self._nav_lock:
            pending = self._manual_tts_pending
            if pending is not None:
                pending.set()
            targets = self._uncertain_tts_ids.copy()
            if self._manual_tts_trace_id:
                targets.add(self._manual_tts_trace_id)
        results = [self._stop_manual_trace(trace_id) for trace_id in sorted(targets)]
        for result in results:
            if not result["ok"]:
                return result
        if results and pending is None:
            return results[-1]
        return {"ok": True, "stopped": False, "trace_id": "",
                "detail": "已请求取消，正在等待播报回执" if pending is not None else "当前无手动播报"}

    def _stop_manual_trace(self, trace_id: str) -> dict[str, Any]:
        with self._manual_tts_stop_lock:
            with self._nav_lock:
                if self._manual_tts_trace_id != trace_id and trace_id not in self._uncertain_tts_ids:
                    return {"ok": True, "stopped": False, "trace_id": trace_id}
            try:
                result = self.backend.stop_tts(trace_id)
            except RobotBackendError as exc:
                logger.warning("manual_tts_stop_failed code=%s detail=%s", exc.code, exc.detail)
                with self._nav_lock:
                    self._uncertain_tts_ids.add(trace_id)
                return {"ok": False, "error": exc.code, "detail": exc.detail}
            if (result.get("ok") is not True or result.get("stopped") is not True or result.get("error")
                    or result.get("cached") or result.get("trace_id") != trace_id):
                with self._nav_lock:
                    self._uncertain_tts_ids.add(trace_id)
                return {"ok": False, "error": "STOP_UNCONFIRMED", "detail": "播报停止未确认，请重试"}
            with self._nav_lock:
                self._uncertain_tts_ids.discard(trace_id)
                current = self._manual_tts_trace_id == trace_id
                if current:
                    self._manual_tts_trace_id = ""
        if current:
            self._fire_tts_done_observer()
        return {"ok": True, "stopped": True, "trace_id": trace_id}

    def play_head_screen(
        self,
        asset_id: str,
        *,
        repeat: int | None = None,
        priority: int = 100,
        layer: int | HeadScreenPriority | None = None,
        source: str = "manual",
        ttl_sec: float | None = None,
    ) -> dict[str, Any]:
        item = HEAD_SCREEN_MAP.get(asset_id)
        if item is None:
            return {"ok": False, "error": "UNKNOWN_ASSET", "detail": f"未知头屏素材: {asset_id}"}
        raw_repeat = item["default_repeat"] if repeat is None else repeat
        if isinstance(raw_repeat, bool) or int(raw_repeat) not in (-1, 1):
            return {"ok": False, "error": "INVALID_REPEAT", "detail": "repeat 必须为 -1 或 1"}
        effective_repeat = int(raw_repeat)
        eff_layer = HeadScreenPriority.WORKFLOW if layer is None else layer
        clean_source = str(source or "manual").strip() or "manual"
        try:
            if clean_source == "manual" and asset_id == "hotel_expr_neutral":
                return self._head_screen.clear_sources(["manual", "ota", "dialogue"])
            return self._head_screen.set_slot(
                clean_source,
                asset_id,
                repeat=effective_repeat,
                wire_priority=priority,
                layer=eff_layer,
                ttl_sec=ttl_sec,
            )
        except RobotBackendError as exc:
            logger.warning("head_screen_failed asset=%s source=%s detail=%s", asset_id, clean_source, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def clear_head_screen_source(self, source: str) -> dict[str, Any]:
        try:
            return self._head_screen.clear_source(source)
        except RobotBackendError as exc:
            logger.warning("head_screen_clear_failed source=%s detail=%s", source, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def show_ota_qr(self, lang: str = "zh", *, ttl_sec: float = 15.0) -> dict[str, Any]:
        norm = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        return self.play_head_screen(
            f"hotel_ota_qr_{norm}",
            repeat=-1,
            layer=HeadScreenPriority.OTA,
            source="ota",
            ttl_sec=ttl_sec,
        )
