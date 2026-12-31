"""Navigation pause/resume/redirect/cancel state machine."""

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
    STOP_FAILED_PROMPTS,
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


class RobotNavStateMixin:
    """Navigation pause/resume/redirect/cancel state machine."""

    def navigation_mode(self) -> str:
        """Keep an explicit guest wait distinct from the timed return conversation."""
        active = self.state.get_active_task()
        phase = str((active or {}).get("phase") or "").upper() if isinstance(active, dict) else ""
        active_kind = str((active or {}).get("kind") or "") if isinstance(active, dict) else ""

        with self._nav_lock:
            if self._guest_wait is not None:
                return self._guest_wait.phase.lower()
            if self._chat_braking is not None or self._idle_braking:
                return "guest_stopping"
            if self._nav_preflights and not active_kind:
                return "outbound"
            in_motion = self._nav_in_motion
            returning = bool(self._nav_leg and self._nav_leg.returning)

        if in_motion:
            return "returning" if returning else "outbound"

        if active_kind == "nav":
            if phase == "RETURNING_ORIGIN":
                return "returning"
            if phase == "RETURN_PAUSED":
                return "return_paused"
            if phase in ("ARRIVED", "SPEAKING_ARRIVAL"):
                return "arrival"
            if phase in ("DWELLING", "WAITING_CONVERSATION"):
                return "dwelling"
            if phase in ("STARTING", "NAVIGATING"):
                return "returning" if returning else "outbound"
        return "idle"

    def is_navigating(self) -> bool:
        """Return True while the robot is actively moving in an outbound or return leg."""
        return self.navigation_mode() in ("outbound", "returning", "guest_stopping", "stop_unconfirmed")

    def note_chat_activity(self, *, is_farewell: bool = False) -> None:
        """Record guest conversation activity to refresh RETURN_PAUSED / DWELLING timers."""
        with self._nav_lock:
            self._chat_last_activity_at = time.monotonic()
            self._chat_farewell_hint = bool(is_farewell)
            ev = self._chat_activity_event
        if ev is not None:
            ev.set()

    def continue_return(self, *, expected_revision: str | None = None) -> dict[str, Any]:
        """Only shorten a confirmed conversation pause. The original worker owns departure."""
        with self._nav_lock:
            if expected_revision is not None and expected_revision != self.motion_revision:
                return self._stale_request()
            active = self.state.get_active_task() or {}
            if (self._guest_wait or not self._nav_leg or not self._nav_leg.returning
                    or not self._nav_owner_id or active.get("owner_id") != self._nav_owner_id
                    or active.get("phase") != "RETURN_PAUSED" or self.state.motion_paused
                    or self._nav_stop_event is None or self._nav_stop_event.is_set()
                    or self._return_continue.is_set() or self._nav_submitting is not None):
                return {"ok": False, "error": "NAV_CHANGED", "detail": "当前没有可提前结束的返航咨询"}
            self._return_continue.set()
            self.state.invalidate_motion_requests()
            return {"ok": True, "phase": "RETURN_PAUSED", "checking_return": True}

    def _stop_rpc(self, method: str, deadline: float, *args: Any) -> dict[str, Any]:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RobotBackendError("STOP_UNCONFIRMED", "确认停车已超时")
        fn = getattr(self.backend, method)
        if isinstance(self.backend, HduHttpBackend):
            # Socket timeouts are per blocking operation. A slow body can keep
            # producing bytes indefinitely, so also bound the whole RPC here.
            # Only idempotent brakes and read-only probes are allowed on this path.
            limit = min(remaining, 1.9 if method == "cancel_nav" else 1.0, self.backend.timeout)
            result: Future[dict[str, Any]] = Future()

            def invoke() -> None:
                try:
                    result.set_result(fn(*args, timeout=limit))
                except Exception as exc:
                    result.set_exception(exc)

            try:
                threading.Thread(target=invoke, daemon=True, name=f"hotel-stop-{method}").start()
            except RuntimeError:
                logger.exception("nav_stop_thread_failed method=%s", method)
                # Thread exhaustion must not prevent a physical brake. The
                # backend still applies its per-operation socket timeout.
                invoke()
            try:
                return result.result(timeout=max(0, min(limit, deadline - time.monotonic())))
            except TimeoutError as exc:
                raise RobotBackendError("BRIDGE_TIMEOUT", "停车核查通信超时") from exc
        return fn(*args)

    @staticmethod
    def _fresh_wheels(sample: dict[str, Any], health: dict[str, Any], *, after: float = 0) -> bool:
        stamp, now = sample.get("velocity_sample_ms"), health.get("velocity_clock_ms")
        return (sample.get("ok") is True and sample.get("stationary") is True and not sample.get("cached")
                and health.get("ok") is True and not health.get("cached")
                and type(stamp) in (int, float) and math.isfinite(stamp) and stamp > after
                and type(now) in (int, float) and math.isfinite(now) and 0 <= now - stamp <= 500)

    def _cancel_and_confirm(self, task_id: int | None) -> dict[str, Any]:
        """Use bridge acquisition time, never an HTTP read timestamp, as wheel evidence."""
        started = time.monotonic()
        deadline = started + self.nav_stop_timeout_sec
        marker = None
        last_error = None
        for attempt in range(2):
            try:
                if task_id is not None:
                    receipt = self._stop_rpc("cancel_nav", deadline, task_id)
                    if (receipt.get("ok") is not True or receipt.get("accepted") is not True
                            or receipt.get("task_id") != task_id or receipt.get("error") or receipt.get("cached")):
                        raise RobotBackendError("STOP_UNCONFIRMED", "未收到本次导航的取消确认")
                else:
                    receipt = self._stop_rpc("health", deadline)
                    if receipt.get("ok") is not True or receipt.get("cached"):
                        raise RobotBackendError("STOP_UNCONFIRMED", "导航桥接状态未确认")
                marker = receipt.get("velocity_clock_ms")
                if type(marker) not in (int, float) or not math.isfinite(marker):
                    raise RobotBackendError("STOP_UNCONFIRMED", "桥接未提供停车时间标记")
                break
            except RobotBackendError as exc:
                logger.warning("nav_stop_request_failed task_id=%s code=%s attempt=%d", task_id, exc.code, attempt + 1)
                if attempt or time.monotonic() >= deadline:
                    raise
                # The upstream controller may not know this reserved number yet.
                # Do not spend both attempts while the same submission is pending.
                if task_id is not None:
                    while time.monotonic() < deadline:
                        try:
                            probe = self._stop_rpc("health", deadline)
                        except RobotBackendError:
                            logger.warning("nav_stop_pending_probe_failed task_id=%s", task_id, exc_info=True)
                            break
                        if probe.get("pnc_pending") is not True:
                            break
                        time.sleep(max(0, min(self.nav_stop_poll_sec, deadline - time.monotonic())))
        pending = receipt.get("pnc_pending") is not False
        while time.monotonic() < deadline:
            try:
                if pending:
                    # A late start can invalidate every sample taken during the pending
                    # interval, even if no active task is visible at the next poll.
                    health = self._stop_rpc("health", deadline)
                    settled = health.get("velocity_clock_ms")
                    if (health.get("ok") is True and not health.get("cached")
                            and health.get("active_pnc_task_id", "unknown") is None
                            and health.get("pnc_pending") is False and type(settled) in (int, float)
                            and math.isfinite(settled)):
                        marker = max(marker, settled)
                        pending = False
                if not pending:
                    sample = self.state.read_telemetry(lambda: self._stop_rpc("fresh_telemetry", deadline))
                    health = self._stop_rpc("health", deadline)
                    pending = health.get("pnc_pending") is not False or health.get("active_pnc_task_id", "unknown") is not None
                    if (not pending and self._fresh_wheels(sample, health, after=marker)
                            and health.get("active_action_cmd_id", "unknown") is None and time.monotonic() <= deadline):
                        logger.info("nav_stop_confirmed task_id=%s elapsed_ms=%.1f sample_age_ms=%.1f",
                                    task_id, (time.monotonic() - started) * 1000,
                                    health["velocity_clock_ms"] - sample["velocity_sample_ms"])
                        return sample
            except RobotBackendError as exc:
                last_error = exc
                logger.warning("nav_stop_probe_failed task_id=%s code=%s", task_id, exc.code)
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(min(self.nav_stop_poll_sec, remaining))
        raise RobotBackendError("STOP_UNCONFIRMED", "尚未确认底盘停稳，请现场核实，必要时使用硬件急停") from last_error

    def _forget_wait_locked(self) -> None:
        if self._guest_wait is not None:
            self._guest_wait.obsolete.set()
            self._guest_wait.stop_checked.set()
            self._guest_wait = None

    def _voice_remaining_locked(self, wait: _GuestWait) -> float:
        if not wait.session_id or wait.voice_expired or wait.end_route:
            return 0.0
        now = self._voice_clock()
        remaining = min(wait.voice_started + self.voice_resume_ttl_sec, wait.voice_last + self.voice_idle_sec) - now
        if remaining <= 0:
            wait.voice_expired = True
            return 0.0
        return remaining

    def _authority_locked(self, wait: _GuestWait) -> dict[str, Any]:
        remaining = self._voice_remaining_locked(wait)
        authority = ("none" if wait.end_route else "staff_takeover" if wait.takeover else
                     "dashboard" if not wait.session_id else "expired" if not remaining else "voice")
        return {"resume_authority": authority, "voice_remaining_sec": math.ceil(remaining),
                "ending_route": wait.end_route, "paused_returning": wait.leg.returning}

    def _watch_voice_wait(self, wait: _GuestWait) -> None:
        """Wait for the earlier deadline. A chat may extend idle time, never the absolute limit."""
        while not wait.obsolete.is_set():
            with self._nav_lock:
                if self._guest_wait is not wait:
                    return
                remaining = self._voice_remaining_locked(wait)
            if not remaining:
                # A resume in progress owns its own refusal/receipt handling. If it
                # rolls back to a wait it checks the deadline again before returning.
                self.refresh_wait_status(expected=wait)
                return
            wait.obsolete.wait(min(remaining, threading.TIMEOUT_MAX))

    def _clear_held_route_locked(self) -> None:
        self._forget_wait_locked()
        self._nav_owner_id = self._nav_leg = self._nav_target_poi = None
        self._nav_stop_event = self._return_pause_event = self._leg_wake_event = self._chat_activity_event = None

    def refresh_wait_status(self, *, expected: _GuestWait | None = None) -> None:
        """Expire only a confirmed, voice-owned wait. This path never sends a robot command."""
        with self._nav_lock:
            wait = self._guest_wait
            if wait is None or (expected is not None and expected is not wait):
                return
            authority = self._authority_locked(wait)
            if (authority["resume_authority"] != "expired" or wait.phase != "WAITING_GUEST"
                    or not wait.stop_checked.is_set() or self._nav_in_motion or self._nav_submitting is not None
                    or self._nav_task_id is not None or self._uncancelled_nav_task_id is not None
                    or self._nav_owner_id != wait.owner or not self.state.can_run_under_owner(wait.owner)):
                self.state.update_active_task(wait.owner, authority, unless_stopped=wait.obsolete)
                return
            wait.phase = "ENDED"
            self._expired_voice_session = wait.session_id
            self._latest_stop = None
            self._clear_held_route_locked()
        # The retained AppState owner still blocks dispatch until release_task
        # invalidates the old revision. Event persistence is outside the motion lock.
        if self.state.release_task(wait.owner):
            self.state.publish_event("nav", "guest_wait_expired", {"poi_id": wait.leg.poi_id})

    def owns_voice_hold(self, session_id: str, hold_id: str) -> bool:
        with self._nav_lock:
            wait = self._guest_wait
            return bool(wait and wait.session_id == session_id and wait.token == hold_id
                        and self._voice_remaining_locked(wait) > 0)

    def verified_redirect_revision(self, session_id: str, hold_id: str, source_revision: str) -> str | None:
        """Bind a proposed change to the exact transition that stopped the old leg."""
        with self._nav_lock:
            wait = self._guest_wait
            if (not wait or wait.token != hold_id or wait.session_id != session_id
                    or wait.source_phase not in ("NAVIGATING", "RETURNING_ORIGIN", "RETURN_PAUSED")
                    or source_revision not in (wait.source_revision, wait.stopped_revision) or wait.phase != "WAITING_GUEST"
                    or wait.takeover or not self._voice_remaining_locked(wait)
                    or not wait.stop_checked.is_set() or self._nav_in_motion
                    or wait.generation != self._stop_generation or wait.safety_epoch != self.state.safety_epoch
                    or self.state.motion_paused or wait.stopped_revision != self.motion_revision):
                return None
            return wait.stopped_revision

    def notify_voice_activity(self, session_id: str, hold_id: str, *, expired: bool = False) -> None:
        with self._nav_lock:
            wait = self._guest_wait
            if not wait or wait.session_id != session_id or wait.token != hold_id:
                return
            if expired:
                wait.voice_expired = True
            elif self._voice_remaining_locked(wait) > 0:
                wait.voice_last = self._voice_clock()
        self.refresh_wait_status(expected=wait)

    def _wait_denied_locked(self, wait: _GuestWait) -> dict[str, Any]:
        result = self._authority_locked(wait)
        self.state.update_active_task(wait.owner, result, unless_stopped=wait.obsolete)
        if self.state.motion_paused and wait.phase == "GUEST_STOPPING":
            # The monitor may start braking just before the global pause handler.
            # A global stop cannot be released by resuming a guest wait.
            return {"ok": False, "error": "MOTION_PAUSED", "returning_origin": False,
                    "detail": self.state.motion_pause_reason or "看板已开启暂停运动", **result}
        expired = result["resume_authority"] == "expired" and wait.phase == "WAITING_GUEST"
        return {"ok": False, "error": "VOICE_EXPIRED" if expired else "WAIT_RESTRICTED",
                "returning_origin": False, "detail": "等待已超时，请重新发起带路" if expired else "请由现场工作人员通过看板继续",
                **result}

    def stop_feedback(self, token: str) -> Future[dict[str, Any]] | None:
        """Only the latest round can notify the speaker, including after a delayed receipt."""
        with self._nav_lock:
            wait = self._latest_stop
            return wait.completion if wait and wait.token == token else None

    def _stop_worker(self, target: Callable[[], Any], *, timer: bool = False) -> None:
        workers = self._wait_timers if timer else self._stop_workers

        def run() -> None:
            try:
                target()
            except Exception:
                logger.exception("nav_wait_timer_failed" if timer else "nav_brake_worker_failed")
            finally:
                with self._nav_lock:
                    workers.discard(threading.current_thread())

        worker = threading.Thread(target=run, daemon=True, name="hotel-nav-wait" if timer else "hotel-nav-brake")
        try:
            with self._nav_lock:
                workers.add(worker)
                worker.start()
        except RuntimeError:
            logger.exception("nav_worker_start_failed timer=%s", timer)
            with self._nav_lock:
                workers.discard(worker)
            if not timer:
                run()

    def defer_stop_notification(self, callback: Callable[[], Any]) -> None:
        """Track asynchronous stop logging so shutdown can drain it before closing SQLite."""
        self._stop_worker(callback)

    @staticmethod
    def _pending_stop(wait: _GuestWait) -> dict[str, Any]:
        return {"ok": False, "error": "GUEST_STOPPING", "phase": "GUEST_STOPPING", "hold_id": wait.token,
                "stop_id": wait.token, "detail": "正在确认停车，请保持距离", "returning_origin": False}

    def _finish_guest_stop(
        self, wait: _GuestWait, task_id: int | None, error: RobotBackendError | None = None,
        *, confirmed_by_chat: bool = False,
    ) -> dict[str, Any]:
        with self._nav_lock:
            if self._guest_wait is not wait:
                return {"ok": False, "error": "NAV_CHANGED", "detail": "原带路任务已结束"}
            if wait.settling:
                return self._pending_stop(wait)
            wait.settling = True
        if error is None and not confirmed_by_chat:
            try:
                self._cancel_and_confirm(task_id)
            except RobotBackendError as exc:
                error = exc
            except Exception:
                logger.exception("nav_stop_confirmation_failed task_id=%s", task_id)
                error = RobotBackendError("STOP_UNCONFIRMED", "停车确认异常，请立即现场核实")
        if error:
            logger.error("nav_guest_stop_unconfirmed task_id=%s code=%s detail=%s", task_id, error.code, error.detail)
        return_error = None
        if not error and wait.return_origin:
            # Stay on the original owner until the return preflight is over. A
            # second brake or a change of safety epoch vetoes this departure.
            wait.stop_checked.set()
            try:
                self._check_restart(wait)
            except (SafetyDenied, RobotBackendError) as exc:
                return_error = exc.code
                logger.warning("cancel_return_denied code=%s", exc.code)
            except Exception:
                logger.exception("cancel_return_preflight_failed")
                return_error = "RETURN_CHECK_FAILED"
        with self._nav_lock:
            if self._guest_wait is not wait or not self.state.can_run_under_owner(wait.owner):
                return {"ok": False, "error": "NAV_CHANGED", "detail": "原带路任务已结束"}
            self._nav_in_motion = error is not None
            self._uncancelled_nav_task_id = self._nav_task_id = task_id if error else None
            wait.stop_checked.set()
            # A delayed receipt may outlive the entire grant. Report the verified
            # stop using this same completion, without publishing a stale wait.
            expired = (not error and not wait.end_route and wait.session_id is not None
                       and not wait.takeover and not self._voice_remaining_locked(wait))
            if expired:
                self._expired_voice_session = wait.session_id
                wait.end_route = True
                wait.return_origin = False
            end = wait.end_route
            leg = wait.leg
            returning = (not error and end and wait.return_origin and not return_error and not self.state.motion_paused
                         and self.state.safety_epoch == wait.safety_epoch and self._stop_generation == wait.generation)
            wait.phase = "STOP_UNCONFIRMED" if error else "ENDED" if end else "WAITING_GUEST"
            if error and end:
                # Preserve the task on screen even when the global movement gate must latch.
                self.state.latch_emergency_pause("取消导航未确认，请立即现场核实")
            if end and not error:
                self._clear_held_route_locked()
                if returning:
                    self.state.update_active_task(wait.owner, {
                        "phase": "STARTING", "poi_id": "welcome_origin", "target_poi": "welcome_origin",
                        "task_id": None, "hold_id": None, "ending_route": False, "paused_returning": True,
                    })
            else:
                patch = {"phase": wait.phase, "pause_reason": wait.reason, "hold_id": wait.token,
                         "task_id": self._nav_task_id, "poi_id": leg.poi_id, **self._authority_locked(wait),
                         "target_poi": self._target_poi_for_id(leg.poi_id)}
                if leg.stops:
                    patch["tour_index"] = leg.index
                self.state.update_active_task(wait.owner, patch, unless_stopped=wait.obsolete)
                if wait.phase == "WAITING_GUEST":
                    wait.stopped_revision = self.motion_revision
        result = {"ok": not error, "phase": wait.phase, "returning_origin": False, "stop_id": wait.token,
                  "was_idle": False, "cancelled_task_id": task_id, "poi_id": leg.poi_id}
        if return_error:
            result["return_error"] = return_error
        if error:
            result.update(error=error.code, detail=error.detail, stop_unconfirmed=True, hold_id=wait.token)
        elif not end:
            result.update(paused=True, hold_id=wait.token, **self._authority_snapshot(wait))
        if returning:
            try:
                ret = self._start_route(wait.owner, _RouteLeg("welcome_origin", leg.lang, False, map_id=leg.map_id,
                                                              returning=True),
                                        generation=wait.generation, safety_epoch=wait.safety_epoch)
                result["returning_origin"] = bool(ret.get("ok"))
                if ret.get("ok"):
                    result.update(phase="RETURNING_ORIGIN", task_id=ret["task_id"])
                else:
                    result["return_error"] = ret.get("error")
                    result["detail"] = ret.get("detail")
                    active = self.state.get_active_task() or {}
                    if (ret.get("stop_unconfirmed") or ret.get("error") == "STOP_UNCONFIRMED"
                            or active.get("phase") in ("GUEST_STOPPING", "STOP_UNCONFIRMED")):
                        result.update(ok=False, stop_unconfirmed=True, error="STOP_UNCONFIRMED",
                                      detail="返航回执异常，停车尚未确认，请立即现场核实")
            except Exception:
                logger.exception("cancel_return_submission_failed")
                self.state.latch_emergency_pause("返航状态异常，请现场核实")
                result.update(ok=False, stop_unconfirmed=True, error="STOP_UNCONFIRMED")
        if result.get("return_error") and not result.get("stop_unconfirmed"):
            result.update(ok=False, stopped=True, error=result["return_error"],
                          detail="已停稳，返航未启动。" + (result.get("detail") or "返航安全复检未通过，请现场核实"))
            try:
                self.db.record_alert("WARN", "NAV_RETURN_DENIED", "已原地停车，返航复检或下发未通过，请现场核实")
                self.state.publish_event("nav", "return_denied", {"code": result["return_error"]})
            except Exception:
                logger.exception("nav_return_denied_notification_failed")
        if not returning and (error or not end) and not wait.completion.done():
            # The in-memory task is already final. Deliver safety feedback before
            # an event subscriber or a slow database can delay the notification.
            wait.completion.set_result(result)
        if wait.terminal_reason and not error:
            try:
                self._report_abnormal_leg(task_id, leg, wait.terminal_reason)
            except Exception:
                logger.exception("nav_abnormal_status_failed task_id=%s", task_id)
        try:
            if end and not error and not returning:
                self.state.release_task(wait.owner)
            elif not returning:
                self.state.update_active_task(wait.owner, {}, emit_event=True, unless_stopped=wait.obsolete)
        except Exception:
            logger.exception("nav_stop_state_notification_failed")
        if error:
            code = "NAV_CANCEL_FAILED" if end else "NAV_STOP_UNCONFIRMED"
            try:
                self.db.record_alert("CRITICAL", code, "导航停车未确认，请立即现场核实")
            except Exception:
                logger.exception("nav_stop_alert_persist_failed code=%s", code)
            if wait.terminal_reason in ("TIMEOUT", "STALLED") and wait.reason == "leg_exit":
                try:
                    self.play_tts(STOP_FAILED_PROMPTS.get(leg.lang, STOP_FAILED_PROMPTS["zh"]),
                                  lang=leg.lang, is_interrupted=True)
                except Exception:
                    logger.exception("nav_stop_warning_failed task_id=%s", task_id)
        if not wait.completion.done():
            wait.completion.set_result(result)
        if not error and not end and wait.session_id and not wait.takeover:
            with self._nav_lock:
                if self._guest_wait is wait:
                    self._stop_worker(lambda: self._watch_voice_wait(wait), timer=True)
        if not result["returning_origin"] and self.stop_feedback(wait.token) is wait.completion:
            self._safe_clear_head_screen("nav", "nav_stall")
        try:
            if error and end:
                self.state.publish_event("safety", "motion_pause_changed", {"paused": True, "reason": self.state.motion_pause_reason})
            if error or not wait.terminal_reason:
                self.state.publish_event("nav", "guest_wait_expired" if expired else result["phase"].lower(),
                                         {"task_id": task_id, "poi_id": leg.poi_id, "reason": wait.reason})
        except Exception:
            logger.exception("nav_stop_event_persist_failed")
        return wait.completion.result()

    def _authority_snapshot(self, wait: _GuestWait) -> dict[str, Any]:
        with self._nav_lock:
            return self._authority_locked(wait)

    def _request_stop(
        self, *, session_id: str | None, reason: str, owner_id: str | None, end: bool = False,
        return_origin: bool = False, hold_id: str | None = None, emergency: bool = False, asynchronous: bool = False,
        expected_revision: str | None = None, preempt: bool = False, confirmed_voice_return: bool = False,
        terminal_reason: str | None = None, expected_leg: threading.Event | None = None,
    ) -> dict[str, Any]:
        with self._nav_lock:
            active = self.state.get_active_task() or {}
            owner = self._nav_owner_id
            source_revision = self.motion_revision
            if expected_revision is not None and expected_revision != source_revision:
                if end and not return_origin and not emergency and session_id is not None:
                    # A route change between ASR and this lock can only reduce
                    # permission to braking, never end an unrelated route.
                    end, reason = False, "guest_request"
                else:
                    return self._stale_request()
            unregistered = (active.get("kind") == "nav" and active.get("phase") == "STARTING"
                            and active.get("owner_id") != owner)
            if owner_id is not None and owner_id != (active.get("owner_id") if unregistered else owner):
                return {"ok": False, "error": "NAV_CHANGED", "detail": "带路任务已变化，请刷新"}
            previous = self._guest_wait
            if expected_leg is not None and (expected_leg is not self._nav_stop_event or expected_leg.is_set()):
                return self._stale_request()
            if preempt and previous is not None and not self.state.motion_paused:
                return self._wait_denied_locked(previous)
            if hold_id is not None and session_id is None and (not previous or previous.token != hold_id):
                return {"ok": False, "error": "NAV_CHANGED", "detail": "等待编号已失效，请刷新"}
            if not preempt or self.state.motion_paused:
                self._stop_generation += 1
            self.state.invalidate_motion_requests()
            generation = self._stop_generation
            if previous is not None:
                if previous.phase == "GUEST_STOPPING":
                    previous.return_origin = False
                    # A second explicit "end here" may strengthen a brake from
                    # the same live conversation. It can never add a return.
                    if emergency or (end and (session_id is None or (
                            not return_origin and session_id == previous.session_id
                            and hold_id == previous.token and self._voice_remaining_locked(previous) > 0))):
                        previous.end_route = True
                        previous.session_id = None
                    elif reason == "dashboard" and previous.session_id:
                        previous.session_id = None
                        previous.takeover = True
                        previous.reason = "dashboard"
                    self.state.update_active_task(previous.owner, {"pause_reason": previous.reason,
                                                                   **self._authority_locked(previous)})
                    return {**self._pending_stop(previous), "duplicate": True}
                if end and session_id is not None and not emergency and (
                    session_id != previous.session_id or previous.token != hold_id
                    or not self._voice_remaining_locked(previous)
                ):
                    if previous.phase == "WAITING_GUEST":
                        return self._wait_denied_locked(previous)
                    # A stop vetoes a restart even if the speaker cannot end the saved route.
                    end = False
                if (not end and previous.phase == "WAITING_GUEST"
                        and not (reason == "dashboard" and session_id is None and previous.session_id)):
                    return {"ok": True, "paused": True, "phase": previous.phase, "hold_id": previous.token,
                            "stop_id": previous.token, "already_waiting": True, "returning_origin": False,
                            "poi_id": previous.leg.poi_id, **self._authority_locked(previous)}
                # Only a fresh, explicit cancellation by the original voice session
                # may request a return from a verified outbound wait. Never a retry.
                return_origin = bool(
                    end and return_origin and confirmed_voice_return and session_id and expected_revision
                    and previous.phase == active.get("phase") == "WAITING_GUEST"
                    and previous.source_phase == "NAVIGATING" and previous.stop_checked.is_set()
                    and previous.session_id == session_id and previous.token == hold_id
                    and not previous.takeover and self._voice_remaining_locked(previous) > 0
                    and not self._nav_in_motion and self._nav_task_id is None
                    and self._uncancelled_nav_task_id is None and previous.safety_epoch == self.state.safety_epoch
                    and not self.state.motion_paused and active.get("kind") == "nav"
                )
                end = end or previous.end_route
            stop = self._nav_stop_event
            leg = self._nav_leg
            if not owner or not stop or active.get("owner_id") != owner:
                if self._nav_preflights or (active.get("kind") == "nav"
                                            and active.get("phase") == "STARTING"):
                    return {"ok": True, "departure_vetoed": True, "returning_origin": False, "phase": "ENDED"}
                return {"ok": False, "error": "NO_ACTIVE_LEG", "detail": "当前没有行进中的路线"}
            if leg is None:
                # The last stop has already been reached. Prevent the pending return.
                leg = _RouteLeg(active["poi_id"], active.get("lang", "zh"), False)
                end, return_origin = True, False
            stop.set()
            for ev in (self._leg_wake_event, self._chat_activity_event, self._tts_wake_event):
                if ev:
                    ev.set()
            submitting = self._nav_submitting is stop
            arriving = self._arrival_inflight is stop
            chat_braking = self._chat_braking is stop
            task_id = self._nav_task_id if self._nav_in_motion or submitting else self._uncancelled_nav_task_id
            # Cancelling an escort to the welcome area must not restart the same journey.
            allowed_return = (end and return_origin and not emergency and not submitting and not arriving
                              and leg.poi_id != "welcome_origin"
                              and (active.get("phase") == "NAVIGATING" or previous is not None))
            now = self._voice_clock()
            wait = _GuestWait(owner, leg, session_id, reason, generation=generation, safety_epoch=self.state.safety_epoch, end_route=end,
                              return_origin=allowed_return, voice_started=now, voice_last=now, terminal_reason=terminal_reason,
                              source_phase=str(active.get("phase") or ""), source_revision=source_revision)
            if previous is not None:
                wait.voice_started, wait.voice_last = previous.voice_started, previous.voice_last
                if session_id is None:
                    wait.takeover = previous.takeover or bool(previous.session_id)
                    wait.reason = "dashboard"
                else:
                    wait.voice_expired = previous.voice_expired
                    wait.session_id, wait.reason, wait.takeover = previous.session_id, previous.reason, previous.takeover
            self._forget_wait_locked()
            self._guest_wait = self._latest_stop = wait
            self.state.update_active_task(owner, {"phase": wait.phase, "pause_reason": wait.reason,
                                                 "hold_id": wait.token, **self._authority_locked(wait)})

        def brake() -> None:
            if submitting and task_id is not None:
                try:
                    self._stop_rpc("cancel_nav", time.monotonic() + self.nav_stop_timeout_sec, task_id)
                except RobotBackendError as exc:
                    logger.warning("nav_early_stop_pending task_id=%s code=%s detail=%s", task_id, exc.code, exc.detail)
            if submitting or arriving or chat_braking:
                # The sender, arrival worker or return brake transfers its result to this round.
                self.state.update_active_task(owner, {}, emit_event=True, unless_stopped=wait.stop_checked)
                return
            gesture_stopped = self._stop_arrival_gesture("nav_brake", route=stop)
            manual_stopped = self._stop_manual_motion()
            actions_stopped = gesture_stopped and manual_stopped
            self._finish_guest_stop(wait, task_id, None if actions_stopped or task_id is not None else
                                    RobotBackendError("STOP_UNCONFIRMED", "到点动作停止未确认，请现场核实"))

        if asynchronous:
            self._stop_worker(brake)
            # Keep fast mock/loopback replies synchronous. Slow operations use completion callbacks.
            if not submitting and not arriving and not chat_braking:
                try:
                    return wait.completion.result(timeout=0.035)
                except TimeoutError:
                    pass
        else:
            brake()
        if wait.completion.done():
            return wait.completion.result()
        return self._pending_stop(wait)

    def pause_nav(
        self, *, session_id: str | None = None, reason: str = "guest_request", owner_id: str | None = None,
        asynchronous: bool = False, hold_id: str | None = None,
    ) -> dict[str, Any]:
        result = self._request_stop(session_id=session_id, reason=reason, owner_id=owner_id, asynchronous=asynchronous,
                                    hold_id=hold_id)
        if result.get("error") == "NO_ACTIVE_LEG" and session_id is not None:
            return self._check_idle_stop()
        return result

    def resume_nav(self, hold_id: str, *, session_id: str | None = None,
                   expected_revision: str | None = None) -> dict[str, Any]:
        """Only an explicit, current wait may authorize a fresh leg. No timer or model calls this."""
        return self._resume_wait(hold_id, session_id=session_id, expected_revision=expected_revision)

    def redirect_nav(self, poi_id: str, *, lang: str, dining_id: str | None, session_id: str,
                     hold_id: str, expected_revision: str, expected_map_revision: str = "") -> dict[str, Any]:
        """Change destination in place, without opening an idle gap or granting a new hold."""
        if not session_id or not hold_id or not expected_revision:
            return self._stale_request()
        leg = self._guest_leg(poi_id, lang, dining_id, auto_return=None, escort_to_origin=True)
        if isinstance(leg, dict):
            return leg
        poi = self._pois[poi_id]
        target = poi.get("colocated_with") or poi_id
        if (not poi.get("guide_targets") or poi.get("floor") != "1F" or target == "charging_station"
                or self._pois.get(target, {}).get("floor") != "1F"):
            return {"ok": False, "error": "INVALID_BINDING", "detail": "无法确认一楼带路点位"}
        return self._resume_wait(hold_id, session_id=session_id, expected_revision=expected_revision,
                                 destination=replace(leg, map_revision=expected_map_revision))

    def _resume_wait(self, hold_id: str, *, session_id: str | None, expected_revision: str | None,
                     destination: _RouteLeg | None = None) -> dict[str, Any]:
        self.refresh_wait_status()
        with self._nav_lock:
            wait = self._guest_wait
            if wait is None or wait.phase != "WAITING_GUEST" or wait.end_route:
                if wait is None and session_id and session_id == self._expired_voice_session:
                    return {"ok": False, "error": "VOICE_EXPIRED", "route_retained": False,
                            "detail": "语音等待已过期，原路线已在原地结束"}
                return {"ok": False, "error": "NO_GUEST_WAIT", "detail": "当前没有可继续的带路任务"}
            if wait.session_id and not self._voice_remaining_locked(wait):
                return self._wait_denied_locked(wait)
            if session_id is not None and (session_id != wait.session_id or hold_id != wait.token
                                           or wait.takeover):
                return self._wait_denied_locked(wait)
            if expected_revision is not None and expected_revision != self.motion_revision:
                return self._stale_request()
            if not hold_id or wait.token != hold_id:
                return {"ok": False, "error": "NAV_CHANGED", "detail": "等待编号已失效，请刷新"}
            leg = wait.leg
            if destination and (session_id is None or destination.custom_goal is not None or
                                (destination.poi_id, destination.dining, destination.returning)
                                != (leg.poi_id, leg.dining, leg.returning)):
                if (self.state.get_active_task() or {}).get("kind") != "nav":
                    return self._wait_denied_locked(wait)
                # A dashboard redirect is a newly confirmed itinerary. A voice
                # change between hotel stops keeps the guest's original tour policy.
                keep_policy = (session_id is not None and "welcome_origin" not in (leg.poi_id, destination.poi_id)
                               and leg.custom_goal is None and destination.custom_goal is None)
                leg = replace(destination, voice_session=session_id,
                              map_id=leg.map_id if session_id is not None else destination.map_id,
                              auto_return=leg.auto_return if keep_policy else destination.auto_return)
            wait.phase = "GUEST_RESUMING"
            wait.resumed_by_voice = session_id is not None
            self.state.update_active_task(wait.owner, {"phase": wait.phase}, unless_stopped=wait.obsolete)
        self.state.update_active_task(wait.owner, {}, emit_event=True, unless_stopped=wait.obsolete)
        try:
            self._check_restart(wait)
        except Exception as exc:
            if isinstance(exc, (SafetyDenied, RobotBackendError)):
                code, detail = exc.code, str(exc)
            else:
                logger.exception("nav_resume_preflight_failed")
                code, detail = "RESUME_CHECK_FAILED", "续带安全复检异常，请现场核实"
            with self._nav_lock:
                if self._guest_wait is not wait:
                    return {"ok": False, "error": "NAV_CHANGED", "detail": "原任务已变更，请刷新"}
                wait.phase = "WAITING_GUEST"
                self.state.update_active_task(wait.owner, {"phase": wait.phase, **self._authority_locked(wait)})
            self.refresh_wait_status(expected=wait)
            self.state.update_active_task(wait.owner, {}, emit_event=True, unless_stopped=wait.obsolete)
            if code == "ESTOP_ACTIVE":
                self.state.set_motion_paused(True, "检测到急停，原带路任务已终止")
            return {"ok": False, "error": code, "detail": detail, "route_retained": not wait.obsolete.is_set(),
                    "resume_stage": "preflight" if not wait.obsolete.is_set() else "ended"}
        result = self._start_route(wait.owner, leg, resume=wait)
        if result.get("ok") and leg is not wait.leg:
            if leg.waypoint_id or not leg.custom_goal:
                self.state.record_dispatch(leg.waypoint_id if leg.custom_goal else
                                           leg.dining.key if leg.dining else leg.poi_id,
                                           map_id=leg.map_id if leg.custom_goal else "")
        return result

    def pause_return_for_chat(self, reason: str = "guest_voice_intercept") -> dict[str, Any]:
        """Synchronously brake an empty return leg to welcome_origin and hold in RETURN_PAUSED."""
        active = self.state.get_active_task()
        active_kind = str((active or {}).get("kind") or "") if isinstance(active, dict) else ""
        active_phase = str((active or {}).get("phase") or "").upper() if isinstance(active, dict) else ""
        active_mode = str((active or {}).get("mode") or "").lower() if isinstance(active, dict) else ""

        with self._nav_lock:
            owner_id = self._nav_owner_id
            task_id = self._nav_task_id
            in_motion = self._nav_in_motion
            target_poi = self._nav_target_poi
            pause_ev = self._return_pause_event
            wake_ev = self._leg_wake_event
            stop = self._nav_stop_event
            leg = self._nav_leg

            is_returning = (
                owner_id is not None
                and self._guest_wait is None and stop is not None and not stop.is_set() and leg is not None
                and leg.returning and active.get("owner_id") == owner_id and in_motion
                and self._nav_submitting is None and task_id is not None
                and target_poi == "welcome_origin"
                and not (pause_ev is not None and pause_ev.is_set())
                and not (active_mode == "tour" and active_phase in ("STARTING", "NAVIGATING"))
                and (active_kind == "nav" or active_phase == "RETURNING_ORIGIN")
            )
            if not is_returning:
                return {"ok": False, "paused": False, "reason": "not_returning"}

            self._chat_last_activity_at = time.monotonic()
            self._chat_farewell_hint = False
            self._chat_braking = stop
            self.state.update_active_task(owner_id, {"phase": "GUEST_STOPPING", "paused_returning": True,
                                                     "pause_reason": reason}, unless_stopped=stop)
            if pause_ev is not None:
                pause_ev.set()

        error = None
        try:
            self._cancel_and_confirm(task_id)
        except RobotBackendError as exc:
            error = exc
        except Exception:
            logger.exception("return_chat_confirmation_failed task_id=%s", task_id)
            error = RobotBackendError("STOP_UNCONFIRMED", "返航停车未确认，请立即现场核实")
        with self._nav_lock:
            if self._chat_braking is stop:
                self._chat_braking = None
            if self._nav_stop_event is not stop:
                return {"ok": False, "paused": False, "error": "NAV_CHANGED"}
            wait = self._guest_wait
            if wait is None and stop.is_set():
                return {"ok": False, "paused": False, "error": "NAV_CHANGED"}
            if wait is None and error:
                stop.set()
                wait = self._guest_wait = self._latest_stop = _GuestWait(owner_id, leg, None, reason)
                if wake_ev:
                    wake_ev.set()
            if wait is None:
                self._nav_in_motion = False
                self._nav_task_id = None
        if wait is not None:
            result = self._finish_guest_stop(wait, task_id, error, confirmed_by_chat=error is None)
            return {**result, "paused": False, "intercept_superseded": wait.reason != reason}

        self.state.update_active_task(
            owner_id,
            {"phase": "RETURN_PAUSED", "pause_reason": reason, "task_id": None, "paused_returning": True},
            emit_event=True, unless_stopped=stop,
        )
        self._safe_clear_head_screen("nav", "nav_stall")
        self.state.publish_event(
            "nav",
            "return_paused",
            {"task_id": task_id, "reason": reason},
        )
        if wake_ev is not None:
            wake_ev.set()
        return {"ok": True, "paused": True, "task_id": task_id}

    @staticmethod
    def _is_yieldable_nav_task(task: dict[str, Any]) -> bool:
        """Return True for P4 nav states that may seamlessly yield to a new guest goto_poi."""
        if not isinstance(task, dict):
            return False
        if task.get("kind") != "nav":
            return False
        phase = str(task.get("phase") or "").upper()
        return phase in ("DWELLING", "WAITING_CONVERSATION", "RETURNING_ORIGIN", "RETURN_PAUSED")

    def _preempt_nav(self, owner_id: str, reason: str) -> None:
        """Higher priority tasks also wait for the original owner's confirmed stop."""
        result = self._request_stop(session_id=None, reason="preempt", owner_id=owner_id, end=True,
                                    emergency=self.state.motion_paused, preempt=True)
        if result.get("error") == "NAV_CHANGED" and self.state.motion_paused:
            # Global pause between acquiring an owner and entering _send_leg.
            # The safety epoch vetoes that sender even if the lock is later lifted.
            with self._nav_lock:
                unsubmitted = self._nav_owner_id != owner_id and self._nav_submitting is None
            if unsubmitted:
                self.state.release_task(owner_id)
        if not result.get("ok"):
            logger.warning("nav_preempt_stopping reason=%s code=%s", reason, result.get("error"))

    def _busy_response(self, blocking: dict[str, Any] | None) -> dict[str, Any]:
        b_kind = str((blocking or {}).get("kind") or "task")
        b_prio = int((blocking or {}).get("priority") or int(TaskPriority.NAV))
        label = priority_label(b_prio)
        return {
            "ok": False,
            "error": "TASK_BUSY",
            "detail": f"当前正在执行更高或同级任务 {b_kind}（{label}），请稍后再试",
            "blocking_task": blocking,
        }

    def cancel_nav(
        self, *, return_origin: bool = True, lang: str = "zh", owner_id: str | None = None,
        session_id: str | None = None, hold_id: str | None = None, emergency: bool = False,
        asynchronous: bool = False, expected_revision: str | None = None, confirmed_voice_return: bool = False,
    ) -> dict[str, Any]:
        """End a route. Only an explicit, uninterrupted outbound cancellation may return."""
        result = self._request_stop(session_id=session_id, owner_id=owner_id, hold_id=hold_id,
                                    reason="emergency" if emergency else "cancel", end=True,
                                    return_origin=return_origin, emergency=emergency, asynchronous=asynchronous,
                                    expected_revision=expected_revision, confirmed_voice_return=confirmed_voice_return)
        if not asynchronous and self.state.motion_paused and result.get("error") in ("GUEST_STOPPING", "NO_ACTIVE_LEG"):
            # The monitor can observe the global gate before preemption reaches
            # this leg. Join its brake outside both task and navigation locks.
            with self._nav_lock:
                wait = self._latest_stop
                same_brake = wait is not None and wait.terminal_reason == "PAUSED" and (
                    result.get("stop_id") == wait.token or (
                        result["error"] == "NO_ACTIVE_LEG" and wait.phase == "ENDED"
                        and self.state.can_run_under_owner(wait.owner) and self._nav_owner_id is None
                    )
                )
            if wait is not None and same_brake:
                try:
                    return wait.completion.result(timeout=self.nav_stop_timeout_sec)
                except TimeoutError:
                    return self._pending_stop(wait)
        if result.get("error") != "NO_ACTIVE_LEG":
            return result
        return self._check_idle_stop()
