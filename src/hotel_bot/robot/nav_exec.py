"""Navigation leg execution, polling, arrival, and return loops."""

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
    GUIDE_TIMEOUT_PROMPTS,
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


class RobotNavExecMixin:
    """Navigation leg execution, polling, arrival, and return loops."""

    def _send_leg(
        self, owner: str, leg: _RouteLeg, stop: threading.Event, *, first: bool = False,
        resume: _GuestWait | None = None, generation: int | None = None,
        safety_epoch: int | None = None,
    ) -> int:
        """Register before I/O. All outbound, tour and return submissions share this cancellation fence."""
        target = self._target_poi_for_id(leg.poi_id)
        kiosk_epoch = self.state.safety_epoch if leg.kiosk_return else None
        changed = RobotBackendError("NAV_CHANGED", "原带路已停止或被替换")
        previous_destination = None
        if not self.state.can_run_under_owner(owner) or stop.is_set():
            raise changed
        with self._nav_lock:
            if (self._closing or (generation is not None and generation != self._stop_generation)
                    or (safety_epoch is not None and safety_epoch != self.state.safety_epoch)):
                raise changed
            if (self._idle_braking or self._chat_braking is not None or self._nav_submitting is not None
                    or self._arrival_inflight is not None):
                raise RobotBackendError("CHANNEL_BUSY", "上一段导航仍在确认中")
            if stop.is_set() or (not first and self._nav_stop_event is not stop):
                raise changed
            if self._guest_wait is not resume or (resume and resume.phase != "GUEST_RESUMING"):
                raise changed
            if resume:
                # A refused redirect must restore the actual stop and receipts of
                # the held leg, including a completed arrival on its way back.
                prior = self.state.get_active_task() or {}
                previous_destination = {key: prior.get(key) for key in self._destination_patch(resume.leg)}
            self._expired_voice_session = None
            self._nav_owner_id = owner
            self._nav_leg = leg
            self._nav_map_id, self._nav_waypoint_id = leg.map_id, leg.waypoint_id
            self._nav_submitting = self._nav_stop_event = stop
            self._submission_tid = None
            self._nav_target_poi = target
            self._nav_task_id = None
            self._nav_in_motion = False
            self._return_pause_event = threading.Event()
            self._return_continue.clear()
            self._leg_wake_event = threading.Event()
            self._chat_activity_event = threading.Event()
            self._chat_farewell_hint = False
            if resume and leg is not resume.leg:
                self.state.update_active_task(owner, self._destination_patch(leg), unless_stopped=stop)
        patch = {"poi_id": leg.poi_id, "target_poi": target, "task_id": None,
                 "phase": "GUEST_RESUMING" if resume else "STARTING"}
        if leg.stops:
            patch["tour_index"] = leg.index
        if leg.returning:
            patch.update(dining_id=None, dining_name=None, dining_floor=None)
        tid = None
        planned = False
        try:
            if not self.state.update_active_task(owner, patch, unless_stopped=stop):
                raise changed
            plan = self._route_plan(leg)
            goal, mid, revision, wid = plan.goal, plan.map_id, plan.revision, plan.waypoint_id
            if leg.kiosk_return:
                try:
                    self.check_kiosk_return(owner, map_id=mid)
                except SafetyDenied as exc:
                    raise RobotBackendError(exc.code, exc.message) from exc
            with self._nav_lock:
                if self._nav_stop_event is not stop or stop.is_set():
                    raise changed
                self._nav_map_id, self._nav_waypoint_id = mid, wid
                if mid:
                    # A pause retains the exact confirmed stop, not a blanket licence
                    # to follow a modified point. Every resume replans on the latest grid.
                    self._nav_leg = replace(leg, map_id=mid, map_revision="", waypoint_id=wid,
                                            confirmed_target=plan.target)
            planned = True
            res = self._navigate_with_reconcile(target, goal, reason=f"pre_nav_{target}", stop=stop, owner=owner,
                                                resume=resume, map_id=mid, map_revision=revision,
                                                kiosk_epoch=kiosk_epoch, kiosk_valid=leg.kiosk_return if not resume else None)
            if type(res.get("task_id")) is int:
                tid = res["task_id"]
            if res.get("accepted") is False and res.get("error") == "UPSTREAM_REJECTED":
                raise RobotBackendError("UPSTREAM_REJECTED", "底盘拒绝了导航请求")
            if tid is None or tid <= 0 or res.get("ok") is not True or res.get("accepted") is not True:
                raise RobotBackendError("NAV_UNCONFIRMED", "未收到有效的导航回执")
        except Exception as exc:
            rejected = not planned or isinstance(exc, RobotBackendError) and exc.code in (
                "MAP_CHANGED", "CHANNEL_BUSY", "NAV_CHANGED", "INVALID_BINDING", "POI_UNBOUND", "VOICE_EXPIRED",
                "RETURN_EXPIRED",
                "UPSTREAM_REJECTED", "MOTION_NOT_AUTHORIZED", "ESTOP_LATCHED", "FLOOR_UNCONFIRMED",
                "LEASE_REQUIRED", "LEASE_EXPIRED",
            )
            self._retire_submission(owner, stop, tid, resume=resume, rejected=rejected,
                                    previous_destination=previous_destination)
            if not isinstance(exc, RobotBackendError):
                logger.exception("nav_submit_unexpected_error poi=%s", leg.poi_id)
                if not planned:
                    raise RobotBackendError("MAP_UNAVAILABLE", "地图预检异常，已阻止派发") from exc
                raise RobotBackendError("NAV_UNCONFIRMED", "导航回执异常，已启动停车核查") from exc
            raise
        runnable = self.state.can_run_under_owner(owner) and not self.state.motion_paused
        with self._nav_lock:
            accepted = runnable and not self._closing and not stop.is_set() and self._nav_stop_event is stop and self._guest_wait is resume
            if accepted:
                self._forget_wait_locked()
                if self._latest_stop is not None and not (
                        self._latest_stop.return_origin and self._latest_stop.generation == generation and leg.returning):
                    self._latest_stop = None
                self._nav_task_id = tid
                self._nav_in_motion = True
                self._nav_submitting = None
                self._submission_tid = None
        if not accepted:
            self._retire_submission(owner, stop, tid, resume=resume)
            raise changed
        phase = "RETURNING_ORIGIN" if leg.returning else "NAVIGATING"
        # Keep the original guidance through its return only. An early cancel,
        # a redirection or a new route cannot inherit another service's receipts.
        guidance = (self.state.get_active_task() or {}).get("lift_guidance") if leg.returning else self._lift_guidance(leg)
        if leg.returning and guidance and not guidance["arrived"]:
            guidance = None
        destination = self._destination_patch(leg)
        destination["map_revision"] = revision or None
        if leg.returning:
            destination["arrival_task"] = (self.state.get_active_task() or {}).get("arrival_task")
        if not self.state.update_active_task(owner, {**destination, "task_id": tid, "phase": phase, "hold_id": None,
                                                     "map_id": mid or None, "lift_guidance": guidance,
                                                     "pause_reason": None, "paused_returning": False,
                                                     "resume_authority": None, "voice_remaining_sec": 0,
                                                     "ending_route": False}, unless_stopped=stop):
            if not stop.is_set():
                self._best_effort_cancel_runaway(tid, "owner_changed")
            raise changed
        if not stop.is_set():
            self._safe_head_screen("hotel_expr_guiding", layer=HeadScreenPriority.WORKFLOW, source="nav")
            # Never republish the phase from before a pause that overtook the screen RPC.
            self.state.update_active_task(owner, {}, emit_event=True, unless_stopped=stop)
        return tid

    def _retire_submission(self, owner: str, stop: threading.Event, tid: int | None, *,
                           resume: _GuestWait | None = None, rejected: bool = False,
                           previous_destination: dict[str, Any] | None = None) -> None:
        """A reserved ID is still actionable after the sending HTTP client has timed out."""
        with self._nav_lock:
            current = self._nav_stop_event is stop and self.state.can_run_under_owner(owner)
            wait = self._guest_wait if current else None
            if self._nav_submitting is stop:
                tid = self._submission_tid or tid
            if current:
                tid = self._nav_task_id or tid
                if wait is resume and resume is not None and rejected:
                    # Authoritative refusal, no ambiguous delivery. Keep the route and the original expiry.
                    self._nav_submitting = self._nav_task_id = None
                    stop.set()
                    resume.phase = "WAITING_GUEST"
                    restore = previous_destination or self._destination_patch(resume.leg)
                    self._nav_leg = resume.leg
                    self._nav_map_id, self._nav_waypoint_id = resume.leg.map_id, resume.leg.waypoint_id
                    self._nav_target_poi = self._target_poi_for_id(resume.leg.poi_id)
                    self.state.update_active_task(owner, {"phase": resume.phase, **restore, **self._authority_locked(resume)})
                elif (wait is None or wait is resume) and not rejected and (self._nav_leg is not None or resume is not None):
                    # Unknown delivery requires a stop, never another dispatch. A recovered
                    # resume gets a new dashboard-only hold even after confirmed cancellation.
                    leg = self._nav_leg or resume.leg
                    self._forget_wait_locked()
                    stop.set()
                    parent = self._latest_stop
                    wait = self._guest_wait = self._latest_stop = _GuestWait(
                        owner, leg, None, "receipt_unknown",
                        end_route=resume is None or self.state.motion_paused or self._closing, takeover=True,
                    )
                    if (parent and parent.owner == owner and parent.return_origin and leg.returning
                            and not parent.completion.done()):
                        # Unknown receipt for a cancellation-triggered return: the
                        # original speaker must hear the result of the second brake.
                        wait.token, wait.completion = parent.token, parent.completion
                    self.state.update_active_task(owner, {"phase": wait.phase, "hold_id": wait.token,
                                                         "pause_reason": wait.reason, **self._authority_locked(wait)})
                if wait is not None or rejected:
                    # There is no longer a sender for a later brake to wait on.
                    # Publish this under the same lock that chose the settling owner.
                    self._nav_submitting = None
                    self._submission_tid = None
        if current and wait is resume and resume is not None and rejected:
            self.refresh_wait_status(expected=resume)
            self.state.update_active_task(owner, {}, emit_event=True, unless_stopped=resume.obsolete)
            return
        try:
            if wait is not None:
                if tid is None and not rejected:
                    # A backend without pre-reservation may still show the just-issued job.
                    try:
                        active = self._stop_rpc("health", time.monotonic() + self.nav_stop_timeout_sec)
                        if type(active.get("active_pnc_task_id")) is int:
                            tid = active["active_pnc_task_id"]
                    except RobotBackendError:
                        logger.exception("nav_uncertain_health_failed")
                if wait.settling and tid is not None and not rejected:
                    # Never let a live task ID disappear into an already-settling wait.
                    try:
                        self._cancel_and_confirm(tid)
                    except RobotBackendError:
                        logger.exception("settling_wait_cancel_unconfirmed task_id=%s", tid)
                        self.state.latch_emergency_pause("迟到的导航回执未能确认取消，请现场核实")
                        self.db.record_alert("CRITICAL", "NAV_STOP_UNCONFIRMED", "迟到导航未确认停稳")
                else:
                    self._finish_guest_stop(wait, tid)
            elif tid is not None and not rejected:
                try:
                    self._cancel_and_confirm(tid)
                except RobotBackendError:
                    logger.exception("late_navigation_stop_unconfirmed task_id=%s", tid)
                    self.state.set_motion_paused(True, "迟到的导航回执未能确认取消，请现场核实")
                    self.db.record_alert("CRITICAL", "NAV_STOP_UNCONFIRMED", "迟到导航未确认停稳")
        finally:
            with self._nav_lock:
                if self._nav_submitting is stop:
                    self._nav_submitting = None
                    self._submission_tid = None
                if self._nav_stop_event is stop and self._guest_wait is None:
                    self._nav_leg = None
                    self._nav_owner_id = None
                    self._nav_stop_event = None

    def _best_effort_cancel_runaway(self, task_id: int, reason: str) -> bool:
        """Ensure the physical robot never keeps moving unsupervised after abnormal leg exit."""
        try:
            self._cancel_and_confirm(task_id)
            return True
        except RobotBackendError as exc:
            logger.error("nav_runaway_cancel_failed task_id=%s reason=%s detail=%s", task_id, reason, exc.detail)
            return False

    def _reconcile_orphaned_pnc_task(self, *, reason: str = "orphan_reconcile") -> tuple[int | None, bool]:
        """Reconcile any stale active_pnc_task_id lingering on hdu_bridge after abnormal exits."""
        try:
            health = self.backend.health()
        except RobotBackendError as exc:
            logger.warning("orphan_pnc_health_failed reason=%s code=%s detail=%s", reason, exc.code, exc.detail)
            return None, False
        if (not isinstance(health, dict) or health.get("ok") is not True or health.get("cached")
                or "active_pnc_task_id" not in health or health.get("pnc_pending") is not False):
            return None, False
        orphan_tid = health["active_pnc_task_id"]
        if orphan_tid is None:
            return None, True
        if type(orphan_tid) is not int or orphan_tid <= 0:
            return None, False
        logger.warning("reconciling_orphaned_pnc_task task_id=%s reason=%s", orphan_tid, reason)
        ok = self._best_effort_cancel_runaway(orphan_tid, reason)
        logger.info("reconciled_orphaned_pnc_task task_id=%s reason=%s ok=%s", orphan_tid, reason, ok)
        return orphan_tid, ok

    def _navigate_with_reconcile(
        self,
        target_poi: str,
        goal: dict[str, Any] | None,
        *,
        reason: str,
        stop: threading.Event,
        owner: str,
        resume: _GuestWait | None = None, map_id: str = "", map_revision: str = "",
        kiosk_epoch: int | None = None, kiosk_valid: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        def authorize() -> None:
            if map_id and self._map_workspace.revision(map_id) != map_revision:
                raise RobotBackendError("MAP_CHANGED", "地图在发车前已更新，已取消派发")
            if kiosk_valid is not None and not kiosk_valid():
                raise RobotBackendError("RETURN_EXPIRED", "陪护返航许可已失效，请现场核实")
            with self._nav_lock:
                if (self._closing or stop.is_set() or self.state.motion_paused or self.state.privacy_session_id or self.state.checkin_waiting
                        or kiosk_epoch is not None and (self.state.safety_epoch != kiosk_epoch or self.state.proactive_muted)
                        or not self.state.can_run_under_owner(owner)
                        or self._nav_stop_event is not stop or self._guest_wait is not resume):
                    raise RobotBackendError("NAV_CHANGED", "带路任务已停止")
                if resume and resume.resumed_by_voice and not self._voice_remaining_locked(resume):
                    raise RobotBackendError("VOICE_EXPIRED", "语音续带权限已过期")

        def reserved(tid: int) -> None:
            with self._nav_lock:
                if self._nav_submitting is stop:
                    self._submission_tid = tid
                    if self._nav_stop_event is stop:
                        self._nav_task_id = tid

        authorize()
        if kiosk_epoch is not None:
            # Never cancel an unexpected controller task to make room for an unattended return.
            try:
                self._require_idle_controller(self.backend.health())
            except (SafetyDenied, RobotBackendError) as exc:
                raise RobotBackendError("CHANNEL_BUSY", "返航前未确认底盘空闲") from exc
            except Exception as exc:
                logger.exception("checkin_return_controller_unavailable")
                raise RobotBackendError("CHANNEL_BUSY", "返航前底盘状态异常") from exc
        elif not resume and not self._reconcile_orphaned_pnc_task(reason=reason)[1]:
            raise RobotBackendError("STOP_UNCONFIRMED", "上一个导航任务尚未确认结束")
        authorize()
        # A busy or ambiguous response is never permission to send a second goal.
        submit = getattr(self.backend, "navigate_interruptible", None)
        if callable(submit):
            if isinstance(self.backend, HduHttpBackend):
                return submit(target_poi, goal, stop=stop, reserved=reserved, authorize=authorize)
            return submit(target_poi, goal, stop=stop, reserved=reserved)
        return self.backend.navigate(target_poi, goal)

    def _best_effort_stop_tts(self, trace_id: str) -> None:
        stop_fn = getattr(self.backend, "stop_tts", None)
        if not callable(stop_fn):
            return
        try:
            stop_fn(trace_id)
        except RobotBackendError as exc:
            logger.debug("arrival_tts_stop_failed trace_id=%s detail=%s", trace_id, exc.detail)

    def _wait_for_tts_done(
        self,
        tts_result: dict[str, Any],
        stop_event: threading.Event,
    ) -> str | None:
        """Wait (cancellably) for AimDK arrival TTS to complete before dwell/return."""
        trace_id = tts_result.get("trace_id") if isinstance(tts_result, dict) else None
        try:
            if not tts_result.get("ok"):
                return
            if not isinstance(trace_id, str) or not trace_id.strip():
                return
            initial_status = str(tts_result.get("status") or tts_result.get("tts_status") or "").upper()
            if initial_status in ("FINISHED", "COMPLETED", "STOPPED", "ABORTED", "FAILED"):
                return
            if self.arrival_tts_wait_max_sec <= 0:
                return

            status_fn = getattr(self.backend, "aimdk_tts_status", None) or getattr(self.backend, "tts_status", None)
            if not callable(status_fn):
                return

            with self._nav_lock:
                is_own_stop = stop_event is self._nav_stop_event

            def _wait_poll_slice(wait_sec: float) -> bool:
                if is_own_stop:
                    woke = self._tts_wake_event.wait(wait_sec)
                    if woke:
                        self._tts_wake_event.clear()
                    return stop_event.is_set()
                slice_deadline = time.monotonic() + wait_sec
                while not stop_event.is_set():
                    if self._tts_wake_event.is_set():
                        self._tts_wake_event.clear()
                        return stop_event.is_set()
                    rem_slice = slice_deadline - time.monotonic()
                    if rem_slice <= 0:
                        return stop_event.is_set()
                    if stop_event.wait(min(0.02, rem_slice)):
                        return True
                return True

            deadline = time.monotonic() + self.arrival_tts_wait_max_sec
            while not stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning("arrival_tts_wait_timeout trace_id=%s max_sec=%.1f", trace_id, self.arrival_tts_wait_max_sec)
                    self._best_effort_stop_tts(trace_id)
                    return "timeout"
                self._tts_wake_event.clear()
                if stop_event.is_set():
                    self._best_effort_stop_tts(trace_id)
                    return
                self._renew_lease_if_supported()
                try:
                    reply = status_fn(trace_id)
                except RobotBackendError as exc:
                    if exc.code in ("POLL_RATE_LIMITED", "TASK_PENDING"):
                        wait_sec = min(self.arrival_tts_poll_interval_sec, max(0.005, deadline - time.monotonic()))
                        if _wait_poll_slice(wait_sec):
                            self._best_effort_stop_tts(trace_id)
                            return
                        continue
                    if exc.code == "TASK_NOT_ACTIVE":
                        return
                    logger.warning("arrival_tts_status_failed trace_id=%s code=%s detail=%s", trace_id, exc.code, exc.detail)
                    return
                state_str = str(reply.get("tts_status") or reply.get("status") or "").upper()
                if state_str in ("FINISHED", "COMPLETED", "STOPPED", "ABORTED", "CANCELLED", "FAILED"):
                    if reply.get("trace_id") != trace_id or (
                            state_str in ("FINISHED", "COMPLETED") and not _consistent_tts_receipt(reply)):
                        return "unconfirmed"
                    return _arrival_receipt(reply)
                wait_sec = min(self.arrival_tts_poll_interval_sec, max(0.005, deadline - time.monotonic()))
                if _wait_poll_slice(wait_sec):
                    self._best_effort_stop_tts(trace_id)
                    return
            if stop_event.is_set():
                self._best_effort_stop_tts(trace_id)
        finally:
            if tts_result.get("ok"):
                self._fire_tts_done_observer()

    def _wait_for_arrival_gesture_done(
        self,
        gesture_result: dict[str, Any],
        stop_event: threading.Event,
    ) -> str | None:
        """Wait cancellably for an arrival .mcap action to finish via action_status polling."""
        if not gesture_result.get("ok"):
            return
        cmd_id = gesture_result.get("cmd_id")
        if not isinstance(cmd_id, str) or not cmd_id.strip():
            return
        initial_status = str(gesture_result.get("status") or "").upper()
        if initial_status in ("COMPLETED", "FAILED", "ABORTED"):
            with self._nav_lock:
                self._arrival_gesture_active = False
            return
        if self.arrival_gesture_wait_max_sec <= 0:
            return
        status_fn = getattr(self.backend, "action_status", None)
        if not callable(status_fn):
            return

        duration_ms = gesture_result.get("duration_ms")
        dur_cap = (float(duration_ms) / 1000.0 + 1.5) if isinstance(duration_ms, (int, float)) else self.arrival_gesture_wait_max_sec
        max_wait = min(self.arrival_gesture_wait_max_sec, max(0.05, dur_cap))
        deadline = time.monotonic() + max_wait
        poll_step = 0.05 if self.state.mock else 0.4

        while not stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning("arrival_gesture_wait_timeout cmd_id=%s max_sec=%.2f", cmd_id, max_wait)
                return "timeout"
            self._renew_lease_if_supported()
            try:
                reply = status_fn(cmd_id)
            except RobotBackendError as exc:
                if exc.code in ("POLL_RATE_LIMITED", "TASK_PENDING"):
                    if stop_event.wait(min(poll_step, max(0.005, deadline - time.monotonic()))):
                        return
                    continue
                if exc.code in ("ACTION_NOT_FOUND", "TASK_NOT_ACTIVE"):
                    return "unconfirmed"
                logger.warning("arrival_gesture_status_failed cmd_id=%s code=%s detail=%s", cmd_id, exc.code, exc.detail)
                return
            state_str = str(reply.get("status") or "").upper()
            if state_str in ("COMPLETED", "FAILED", "ABORTED"):
                if (reply.get("cmd_id") != cmd_id or reply.get("cached") or reply.get("ok") is not True
                        or reply.get("error") or reply.get("accepted", True) is not True):
                    return "unconfirmed"
                with self._nav_lock:
                    self._arrival_gesture_active = False
                return _arrival_receipt(reply)
            if stop_event.wait(min(poll_step, max(0.005, deadline - time.monotonic()))):
                return

    def _wait_cancellable_with_lease(self, stop_event: threading.Event, duration_sec: float) -> bool:
        """Wait for duration_sec while periodically keeping HDU lease alive. Returns True if cancelled."""
        if duration_sec <= 0:
            return stop_event.is_set()
        deadline = time.monotonic() + duration_sec
        step = 1.5 if duration_sec > 1.5 else duration_sec
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return stop_event.is_set()
            if stop_event.wait(min(step, remaining)):
                return True
            if time.monotonic() < deadline:
                self._renew_lease_if_supported()

    def _poll_leg_until_terminal(
        self,
        task_id: int,
        stop_event: threading.Event,
        *,
        poi_id: str = "",
        lang: str = "zh",
        pause_event: threading.Event | None = None,
        wake_event: threading.Event | None = None,
    ) -> str:
        """Poll pnc/state with hard timeout, transient error tolerance, pause-for-chat, and stall recovery."""
        now = time.monotonic()
        leg_deadline = now + self.nav_leg_timeout_sec
        consecutive_errors = 0
        waiter = wake_event if wake_event is not None else stop_event

        anchor_pose: tuple[float, float] | None = None
        progress_pose: tuple[float, float] | None = None
        progress_at: float = now
        last_stall_warn_at: float | None = None
        pnc_paused_since: float | None = None
        last_paused_warn_at: float | None = None
        seen_active_pnc_state: bool = False
        idle_poll_count: int = 0
        # A local bridge check need not trigger another telemetry RPC or lease renewal.
        next_check = min(0.5, self.nav_poll_interval_sec)
        next_safety = now + self.nav_poll_interval_sec
        if self.nav_stall_enabled:
            try:
                init_tel = self.state.read_telemetry(self.backend.telemetry)
                anchor_pose = _extract_pose_xy(init_tel)
                progress_pose = anchor_pose
            except RobotBackendError:
                anchor_pose = None
                progress_pose = None

        while not stop_event.is_set() and not self.state.motion_paused:
            if pause_event is not None and pause_event.is_set():
                return "CHAT_PAUSED"
            now = time.monotonic()
            if now >= leg_deadline:
                logger.warning("nav_leg_timeout task_id=%s poi=%s timeout_sec=%.1f", task_id, poi_id, self.nav_leg_timeout_sec)
                return "TIMEOUT"

            wait_sec = min(next_check, max(0.005, next_safety - now), max(0.005, leg_deadline - now))
            if waiter.wait(wait_sec):
                if stop_event.is_set():
                    return "CANCELLED"
                if pause_event is not None and pause_event.is_set():
                    return "CHAT_PAUSED"
            if stop_event.is_set():
                return "CANCELLED"
            if pause_event is not None and pause_event.is_set():
                return "CHAT_PAUSED"
            if self.state.motion_paused:
                return "PAUSED"

            now = time.monotonic()
            if now >= leg_deadline:
                logger.warning("nav_leg_timeout task_id=%s poi=%s timeout_sec=%.1f", task_id, poi_id, self.nav_leg_timeout_sec)
                return "TIMEOUT"

            safety_due = now >= next_safety
            if safety_due:
                self._renew_lease_if_supported()
                next_safety = now + self.nav_poll_interval_sec
            if safety_due and (self.nav_stall_enabled or self._nav_map_id):
                try:
                    tel = self.state.read_telemetry(self.backend.telemetry)
                    pose_xy = _extract_pose_xy(tel)
                    if self._nav_map_id and str(tel.get("map_id") or "") != self._nav_map_id:
                        return "MAP_CHANGED"
                except RobotBackendError:
                    pose_xy = None
                if self.nav_stall_enabled and pose_xy is not None:
                    progress_pose = pose_xy
                    if anchor_pose is None:
                        anchor_pose = pose_xy
                        progress_at = now
                    elif math.hypot(pose_xy[0] - anchor_pose[0], pose_xy[1] - anchor_pose[1]) >= self.nav_stall_move_eps_m:
                        if last_stall_warn_at is not None:
                            self._safe_clear_head_screen("nav_stall")
                        anchor_pose = pose_xy
                        progress_at = now
                        last_stall_warn_at = None
                    else:
                        stalled_sec = now - progress_at
                        if stalled_sec >= self.nav_stall_abort_sec:
                            logger.warning(
                                "nav_stalled_abort task_id=%s poi=%s stalled_sec=%.2f",
                                task_id,
                                poi_id,
                                stalled_sec,
                            )
                            return "STALLED"
                        if stalled_sec >= self.nav_stall_warn_sec and (
                            last_stall_warn_at is None or (now - last_stall_warn_at) >= self.nav_stall_warn_cooldown_sec
                        ):
                            last_stall_warn_at = now
                            self.state.publish_event(
                                "nav",
                                "stall_warn",
                                {"task_id": task_id, "poi_id": poi_id, "lang": lang, "stalled_sec": round(stalled_sec, 2)},
                            )
                            self._safe_head_screen(
                                "hotel_expr_apology",
                                layer=HeadScreenPriority.WORKFLOW,
                                source="nav_stall",
                                ttl_sec=8.0,
                            )
                            self.play_tts(stall_warn_prompt_text(lang), lang=lang, is_interrupted=True)

            next_check = self.nav_poll_interval_sec
            try:
                reply = self.backend.pnc_state(task_id)
                consecutive_errors = 0
            except RobotBackendError as exc:
                if exc.code in ("POLL_RATE_LIMITED", "TASK_PENDING"):
                    continue
                consecutive_errors += 1
                logger.warning(
                    "nav_poll_failed task_id=%s attempt=%d/%d code=%s detail=%s",
                    task_id,
                    consecutive_errors,
                    self.nav_poll_max_consecutive_errors,
                    exc.code,
                    exc.detail,
                )
                if consecutive_errors >= self.nav_poll_max_consecutive_errors:
                    return "POLL_FAILED"
                continue

            hint_ms = reply.get("next_check_in_ms", reply.get("next_poll_in_ms"))
            if type(hint_ms) in (float, int) and math.isfinite(hint_ms) and hint_ms > 0:
                next_check = min(next_check, max(0.05, hint_ms / 1000))
            state_str = str(reply.get("state") or "").upper()
            if state_str.startswith("PNCSERVICESTATE_"):
                state_str = "SUCCEEDED" if state_str == "PNCSERVICESTATE_SUCCESS" else state_str[len("PNCSERVICESTATE_"):]
            if stop_event.is_set():
                return "CANCELLED"
            if pause_event is not None and pause_event.is_set():
                return "CHAT_PAUSED"
            if state_str in ("SUCCEEDED", "COMPLETED", "ARRIVED"):
                if (reply.get("ok") is not True or reply.get("error")
                        or type(reply.get("task_id")) is not int or reply["task_id"] != task_id):
                    logger.warning("nav_arrival_receipt_mismatch task_id=%s poi=%s", task_id, poi_id)
                    return "POLL_FAILED"
                if reply.get("cached"):
                    continue
                logger.info("nav_terminal_received task_id=%s", task_id)
                return "SUCCEEDED"
            if state_str in ("CANCELLED", "CANCELED"):
                return "CANCELLED"
            if state_str in ("FAILED", "ABORTED", "UNDEFINED"):
                return "FAILED"
            if state_str == "PAUSED":
                seen_active_pnc_state = True
                idle_poll_count = 0
                if pnc_paused_since is None:
                    pnc_paused_since = now
                paused_sec = now - pnc_paused_since
                if paused_sec >= self.nav_stall_abort_sec:
                    logger.warning(
                        "nav_pnc_paused_abort task_id=%s poi=%s paused_sec=%.2f",
                        task_id,
                        poi_id,
                        paused_sec,
                    )
                    return "STALLED"
                if paused_sec >= self.nav_stall_warn_sec:
                    # A controller pause of unknown origin is not permission to move.
                    if last_paused_warn_at is None or (now - last_paused_warn_at) >= self.nav_stall_warn_cooldown_sec:
                        last_paused_warn_at = now
                        self.state.publish_event(
                            "nav",
                            "stall_warn",
                            {
                                "task_id": task_id,
                                "poi_id": poi_id,
                                "lang": lang,
                                "stalled_sec": round(paused_sec, 2),
                                "pnc_state": "PAUSED",
                            },
                        )
                        self._safe_head_screen(
                            "hotel_expr_apology",
                            layer=HeadScreenPriority.WORKFLOW,
                            source="nav_stall",
                            ttl_sec=8.0,
                        )
                        self.play_tts(stall_warn_prompt_text(lang), lang=lang, is_interrupted=True)
                continue

            if pnc_paused_since is not None:
                pnc_paused_since = None
                if last_paused_warn_at is not None:
                    last_paused_warn_at = None
                    self._safe_clear_head_screen("nav_stall")

            if state_str == "RUNNING":
                seen_active_pnc_state = True
                idle_poll_count = 0
            elif state_str == "IDLE":
                if seen_active_pnc_state:
                    logger.warning("nav_pnc_dropped_to_idle task_id=%s poi=%s", task_id, poi_id)
                    return "FAILED"
                if reply.get("cached") is False:
                    idle_poll_count += 1
                    if idle_poll_count >= 2:
                        logger.warning(
                            "nav_pnc_idle_unregistered task_id=%s poi=%s polls=%d",
                            task_id,
                            poi_id,
                            idle_poll_count,
                        )
                        return "FAILED"
        if stop_event.is_set():
            return "CANCELLED"
        if pause_event is not None and pause_event.is_set():
            return "CHAT_PAUSED"
        return "PAUSED" if self.state.motion_paused else "CANCELLED"

    def _handle_abnormal_leg_exit(
        self,
        owner_id: str,
        task_id: int,
        poi_id: str,
        lang: str,
        outcome: str,
        stop_event: threading.Event,
    ) -> None:
        """An abnormal poll result is not physical evidence of a stop."""
        self._request_stop(session_id=None, reason="leg_exit", owner_id=owner_id, end=True,
                           expected_leg=stop_event, terminal_reason=outcome)

    def _report_abnormal_leg(self, task_id: int | None, leg: _RouteLeg, outcome: str) -> None:
        """Only called after the stop has been confirmed. Empty returns need no guest farewell."""
        poi_id, lang = leg.poi_id, leg.lang
        if outcome == "MAP_CHANGED":
            self.db.record_alert("WARN", "NAV_MAP_CHANGED", "地图边界或停靠点已变化，原路线已停止，请重新确认目的地")
        if outcome == "STALLED":
            self.db.record_alert(
                "WARN",
                "NAV_STALLED",
                f"导航前往 {poi_id} 通道持续受阻超过 {self.nav_stall_abort_sec:.0f}s，已自动停止",
            )
            self.state.publish_event(
                "nav",
                "stalled",
                {"task_id": task_id, "poi_id": poi_id, "lang": lang, "status": outcome},
            )
        elif outcome == "TIMEOUT":
            self.db.record_alert(
                "WARN",
                "NAV_LEG_TIMEOUT",
                f"导航前往 {poi_id} 超时（>{self.nav_leg_timeout_sec:.0f}s），已取消并释放任务锁",
            )
            self.state.publish_event(
                "nav",
                "ended",
                {"task_id": task_id, "poi_id": poi_id, "status": outcome},
            )
        else:
            self.state.publish_event(
                "nav",
                "ended",
                {"task_id": task_id, "poi_id": poi_id, "status": outcome},
            )
        if (not leg.returning and leg.custom_goal is None and outcome in ("STALLED", "TIMEOUT")
                and not self.state.motion_paused and not self.state.privacy_session_id and not self.state.proactive_muted):
            text = (stall_abort_prompt_text(lang) if outcome == "STALLED"
                    else GUIDE_TIMEOUT_PROMPTS.get(lang, GUIDE_TIMEOUT_PROMPTS["zh"]))
            self.play_tts(text, lang=lang, is_interrupted=outcome == "STALLED")

    def _wait_return_paused_chat(self, owner_id: str, stop_event: threading.Event) -> bool:
        """Hold in RETURN_PAUSED while guest chats; returns True when ready to resume returning."""
        max_deadline = time.monotonic() + self.return_chat_max_hold_sec
        quiet_since: float | None = None
        poll_step = 0.05 if self.state.mock else 0.15

        while not stop_event.is_set() and not self.state.motion_paused:
            if self._return_continue.is_set():
                return True
            if not self.state.can_run_under_owner(owner_id):
                return False
            now = time.monotonic()
            if now >= max_deadline:
                return True
            self._renew_lease_if_supported()

            if self._is_voice_busy():
                quiet_since = None
            else:
                if quiet_since is None:
                    quiet_since = now
                with self._nav_lock:
                    last_act = self._chat_last_activity_at
                    farewell = self._chat_farewell_hint
                    chat_ev = self._chat_activity_event
                    if chat_ev is not None:
                        chat_ev.clear()
                anchor = max(quiet_since, last_act)
                target_idle = self.return_chat_farewell_sec if farewell else self.return_chat_idle_sec
                if (now - anchor) >= target_idle:
                    return True
                rem_idle = max(0.005, target_idle - (now - anchor))
                rem_max = max(0.005, max_deadline - now)
                wait_sec = min(poll_step, rem_idle, rem_max)
                self._return_continue.wait(wait_sec)
                continue

            rem_max = max(0.005, max_deadline - now)
            self._return_continue.wait(min(poll_step, rem_max))
        return False

    def _run_return_to_origin_loop(
        self,
        owner_id: str,
        initial_task_id: int | None,
        lang: str,
        stop_event: threading.Event,
        *,
        from_poi: str | None = None,
    ) -> None:
        """Unified return-to-origin loop supporting pause-for-chat -> idle/farewell auto-resume."""
        current_task_id = initial_task_id
        first_leg = True

        while not stop_event.is_set() and not self.state.motion_paused:
            if not self.state.can_run_under_owner(owner_id):
                return

            if current_task_id is None:
                try:
                    if not self._stop_arrival_gesture("nav_returning_origin", route=stop_event):
                        raise SafetyDenied("STOP_UNCONFIRMED", "到点动作停止未确认")
                    if not self._stop_manual_motion():
                        raise SafetyDenied("STOP_UNCONFIRMED", "手动动作停止未确认")
                    self._check_restart()
                    current_task_id = self._send_leg(
                        owner_id, _RouteLeg("welcome_origin", lang, False, returning=True), stop_event,
                    )
                except (SafetyDenied, RobotBackendError) as exc:
                    if not stop_event.is_set():
                        logger.warning("auto_return_origin_skipped err=%s", exc)
                        self.state.publish_event("nav", "return_denied", {"code": exc.code, "lang": lang})
                        self.db.record_alert("WARN", "NAV_RETURN_DENIED", "返航复检或下发未通过，请现场核实")
                        if self._return_continue.is_set() and not stop_event.is_set():
                            self.play_tts({
                                "zh": "抱歉，我暂时回不了迎宾处，请联系现场工作人员。",
                                "en": "I couldn’t return. Please ask staff to check.",
                                "ja": "戻れませんでした。係員にご確認ください。",
                                "ko": "복귀하지 못했습니다. 직원에게 확인을 요청해 주세요.",
                            }.get(lang, "抱歉，我暂时回不了迎宾处，请联系现场工作人员。"), lang=lang, is_interrupted=False)
                        self._safe_clear_head_screen("nav", "nav_stall")
                        self.state.release_task(owner_id, unless_stopped=stop_event)
                    return
                if not stop_event.is_set() and self.navigation_mode() == "returning":
                    payload = {"task_id": current_task_id, "lang": lang}
                    if from_poi and first_leg:
                        payload["from_poi"] = from_poi
                    self.state.publish_event("nav", "returning_origin" if first_leg else "return_resumed", payload)
            with self._nav_lock:
                if self._nav_stop_event is not stop_event or stop_event.is_set():
                    return
                pause_event = self._return_pause_event
                wake_event = self._leg_wake_event

            first_leg = False
            if current_task_id is None:
                self._safe_clear_head_screen("nav", "nav_stall")
                self.state.release_task(owner_id, unless_stopped=stop_event)
                return

            ret_outcome = self._poll_leg_until_terminal(
                current_task_id,
                stop_event,
                poi_id="welcome_origin",
                lang=lang,
                pause_event=pause_event,
                wake_event=wake_event,
            )
            with self._nav_lock:
                if pause_event is not None and pause_event.is_set():
                    # The pause may arrive after the poll returned success but before
                    # we commit arrival. The braking owner now decides the outcome.
                    ret_outcome = "CHAT_PAUSED"

            if stop_event.is_set() or not self.state.can_run_under_owner(owner_id):
                if not stop_event.is_set() and ret_outcome not in ("SUCCEEDED", "CANCELLED", "CHAT_PAUSED"):
                    self._best_effort_cancel_runaway(current_task_id, ret_outcome)
                return

            if ret_outcome == "CHAT_PAUSED":
                # The poll can see the pause request while the cancel receipt is still pending.
                while not stop_event.is_set() and not wake_event.wait(0.05):
                    if not self.state.can_run_under_owner(owner_id):
                        return
                should_resume = self._wait_return_paused_chat(owner_id, stop_event)
                if not should_resume or stop_event.is_set() or self.state.motion_paused:
                    if self.state.motion_paused and not stop_event.is_set() and self.state.can_run_under_owner(owner_id):
                        self._safe_clear_head_screen("nav", "nav_stall")
                        self.state.release_task(owner_id, unless_stopped=stop_event)
                    return
                if not self.state.can_run_under_owner(owner_id):
                    return
                current_task_id = None
                continue

            if ret_outcome == "SUCCEEDED":
                if not self._confirm_arrival_stop(owner_id, current_task_id, "welcome_origin", lang, stop_event):
                    return
                if not self._commit_arrival_state(owner_id, stop_event, clear_leg=True):
                    return
                self.state.publish_event(
                    "nav",
                    "returned_origin",
                    {"task_id": current_task_id, "poi_id": "welcome_origin", "status": ret_outcome, "lang": lang},
                )
                self._safe_clear_head_screen("nav", "nav_stall")
                self.state.release_task(owner_id, unless_stopped=stop_event)
                return

            self._handle_abnormal_leg_exit(owner_id, current_task_id, "welcome_origin", lang, ret_outcome, stop_event)
            return

    def _retire_arrival(self, stop_event: threading.Event, *, task_id: int | None = None) -> None:
        with self._nav_lock:
            if self._arrival_inflight is not stop_event:
                return
            self._arrival_inflight = None
            wait = self._guest_wait if self._nav_stop_event is stop_event else None
        if wait is not None:
            stopped = self._stop_arrival_gesture("guest_wait", route=stop_event)
            self._finish_guest_stop(wait, task_id, None if stopped else
                                    RobotBackendError("STOP_UNCONFIRMED", "到点动作停止未确认，请现场核实"))

    def _confirm_arrival_stop(
        self,
        owner: str,
        tid: int,
        poi: str,
        lang: str,
        stop: threading.Event,
    ) -> bool:
        """A successful PNC reply starts the wheel check. Only newer evidence authorizes arrival."""
        try:
            sample = self._cancel_and_confirm(None)
            self._check_telemetry(sample)
            if self._nav_map_id and str(sample.get("map_id") or "") != self._nav_map_id:
                raise RobotBackendError("MAP_CHANGED", "到站时定位地图已变化")
        except Exception as exc:
            logger.exception("arrival_stop_unconfirmed task_id=%s", tid)
            self._handle_abnormal_leg_exit(owner, tid, poi, lang, getattr(exc, "code", "STOP_UNCONFIRMED"), stop)
            return False
        if self.state.motion_paused or self.state.privacy_session_id or self.state.checkin_waiting:
            self._handle_abnormal_leg_exit(owner, tid, poi, lang, "PAUSED", stop)
            return False
        with self._nav_lock:
            if stop.is_set() or self._nav_stop_event is not stop or not self.state.can_run_under_owner(owner):
                return False
        return True

    def _commit_arrival_state(
        self,
        owner: str,
        stop: threading.Event,
        *,
        next_leg: _RouteLeg | None = None,
        clear_leg: bool = False,
        mark_arrival_inflight: bool = False,
    ) -> bool:
        with self._nav_lock:
            if (stop.is_set() or not self.state.can_run_under_owner(owner)
                    or (self._nav_stop_event is not None and self._nav_stop_event is not stop)):
                return False
            if self._nav_stop_event is stop:
                self._nav_in_motion = False
                if clear_leg:
                    self._nav_leg = None
                elif next_leg is not None:
                    self._nav_leg = next_leg
                if mark_arrival_inflight:
                    self._arrival_inflight = stop
        return True

    def _perform_stop_arrival(
        self,
        owner_id: str,
        task_id: int,
        poi_id: str,
        lang: str,
        stop_event: threading.Event,
        *,
        tour_index: int | None = None,
        total_stops: int | None = None,
        dining: DiningVenue | None = None,
        leg: _RouteLeg | None = None,
        next_leg: _RouteLeg | None = None,
        clear_leg: bool = False,
        mark_arrival_inflight: bool = False,
    ) -> bool:
        """Run independent arrival channels only after a fresh receipt and verified stop."""
        started = time.monotonic()
        if not self._confirm_arrival_stop(owner_id, task_id, poi_id, lang, stop_event):
            return False
        if not self._commit_arrival_state(
            owner_id,
            stop_event,
            next_leg=next_leg,
            clear_leg=clear_leg,
            mark_arrival_inflight=mark_arrival_inflight,
        ):
            return False
        active = self.state.get_active_task() or {}
        guidance = active.get("lift_guidance")
        custom = bool(leg and leg.custom_goal is not None)
        cues = leg.arrival if custom else None
        expression = cues.expression if cues else "hotel_expr_welcome"
        if custom:
            if cues:
                prompt, lang = cues.speech, cues.lang
            else:
                prompt = {"zh": "已到达目的地。", "en": "We have arrived at your destination.",
                          "ja": "目的地に到着しました。", "ko": "목적지에 도착했습니다."}.get(lang, "已到达目的地。")
                if leg.waypoint_id and leg.custom_label and leg.custom_label != "地图选点" and lang == "zh":
                    prompt = f"已到达{leg.custom_label}。"
            gesture = cues.gesture if cues else ""
        else:
            if poi_id == "restaurant" and self._knowledge:
                dining = self._knowledge.dining["restaurant"]
            prompt = arrival_prompt_text(poi_id, lang, self._pois, dining=dining)
            gesture = ARRIVAL_GESTURE_ACTION_BY_POI.get(poi_id, "")
        if not self.arrival_gesture_enabled:
            gesture = ""
        receipt = {
            "speech": "pending" if prompt else "disabled",
            "expression": "pending" if expression else "disabled",
            "gesture": "pending" if gesture else "disabled",
        }
        patch: dict[str, Any] = {"phase": "ARRIVED"}
        if custom:
            patch["arrival_task"] = dict(receipt)
        if guidance:
            guidance["arrived"] = True
            patch["lift_guidance"] = dict(guidance)
        if not self.state.update_active_task(owner_id, patch, emit_event=True, unless_stopped=stop_event):
            return False
        arrived_payload: dict[str, Any] = {"task_id": task_id, "poi_id": poi_id, "lang": lang}
        if dining:
            arrived_payload.update(dining_id=dining.key, dining_name=dining.name, dining_floor=dining.floor)
        if tour_index is not None and total_stops is not None:
            arrived_payload.update(tour_index=tour_index, total_stops=total_stops)
        self.state.publish_event("nav", "arrived", arrived_payload)
        if tour_index is not None and total_stops is not None:
            self.state.publish_event("nav", "tour_stop_arrived", dict(arrived_payload))

        receipt_lock = threading.Lock()

        def current() -> bool:
            return (not stop_event.is_set() and self.state.can_run_under_owner(owner_id)
                    and not self.state.motion_paused and not self.state.privacy_session_id)

        def report(channel: str, outcome: str) -> None:
            with receipt_lock:
                receipt[channel] = outcome
                changes = {}
                if custom:
                    changes["arrival_task"] = dict(receipt)
                if guidance and channel in ("speech", "gesture"):
                    guidance[channel] = outcome
                    changes["lift_guidance"] = dict(guidance)
                if changes:
                    self.state.update_active_task(owner_id, changes, unless_stopped=stop_event)

        def submitted(channel: str) -> None:
            logger.info("arrival_channel_submit task_id=%s channel=%s elapsed_ms=%.1f",
                        task_id, channel, (time.monotonic() - started) * 1000)

        def screen() -> str:
            if not current():
                return "interrupted"
            if not expression:
                self._safe_clear_head_screen("nav_stall", "nav")
                return "disabled"
            self._safe_clear_head_screen("nav_stall")
            if not current():
                return "interrupted"
            submitted("expression")
            result = self.play_head_screen(expression, layer=HeadScreenPriority.WORKFLOW, source="nav",
                                           ttl_sec=self.arrival_screen_hold_sec if leg and not leg.auto_return else None)
            if result.get("deferred"):
                return "deferred"
            return "shown" if result.get("ok") is True else "failed"

        def speak() -> str:
            def authorize() -> None:
                if self._closing or not current():
                    raise RobotBackendError("CANCELLED", "到点播报已取消")

            if self._is_voice_busy() and not self._is_nav_departure_cue_only():
                self._wait_voice_idle(stop_event, self.aimdk_voice_yield_max_sec)
            if not current():
                return "interrupted"
            submitted("speech")
            reply = self.play_tts(prompt, lang=lang, is_interrupted=True, require_receipt=True, authorize=authorize)
            trace = reply.get("trace_id")
            if trace and _playback_uncertain(reply):
                self._best_effort_stop_tts(trace)
            valid = _consistent_tts_receipt(reply) and isinstance(trace, str) and bool(trace.strip())
            wait = (self.arrival_tts_wait_max_sec > 0 and valid
                    and _arrival_receipt(reply, waiting=True) in ("running", "awaiting"))
            if wait:
                report("speech", _arrival_receipt(reply, waiting=True))
                self.state.update_active_task(owner_id, {"phase": "SPEAKING_ARRIVAL"},
                                              emit_event=True, unless_stopped=stop_event)
                return self._wait_for_tts_done(reply, stop_event) or "unconfirmed"
            if reply.get("ok") or not reply.get("error"):
                self._fire_tts_done_observer()
            outcome = _arrival_receipt(reply)
            return "unconfirmed" if outcome == "completed" and not valid else outcome

        def move() -> str:
            if not current():
                return "interrupted"
            submitted("gesture")
            if gesture in ARRIVAL_GESTURE_ACTION_BY_POI.values():
                reply = self.play_arrival_mcap(GESTURE_RESOURCES[gesture][1], stop_event=stop_event)
            else:
                # Standard actions always use the full 2 m tier and the current route owner.
                reply = self.perform_gesture(gesture, lang=lang, owner_id=owner_id, cancel_event=stop_event)
            uncertain = _playback_uncertain(reply)
            if not uncertain and not reply.get("ok"):
                return _arrival_receipt(reply)
            status = str(reply.get("status") or "").upper()
            if not uncertain and status in ("COMPLETED", "FAILED", "ABORTED"):
                outcome = _arrival_receipt(reply)
                if outcome != "unconfirmed":
                    return outcome
                uncertain = True
            with self._nav_lock:
                if self._nav_stop_event is stop_event:
                    self._arrival_gesture_active = True
            if uncertain:
                return "unconfirmed"
            if self.arrival_gesture_wait_max_sec > 0 and reply.get("cmd_id"):
                report("gesture", _arrival_receipt(reply, waiting=True))
                return self._wait_for_arrival_gesture_done(reply, stop_event) or "unconfirmed"
            return "unconfirmed"

        def run_channel(channel: str, run: Callable[[], str]) -> None:
            try:
                outcome = run()
            except Exception:
                logger.exception("arrival_channel_failed task_id=%s channel=%s", task_id, channel)
                outcome = "unconfirmed"
            if channel == "gesture" and outcome == "unconfirmed":
                # An exception can also escape before move() has registered
                # the active command. Keep cancellation responsible for it.
                with self._nav_lock:
                    if self._nav_stop_event is stop_event:
                        self._arrival_gesture_active = True
            report(channel, outcome)

        # Each channel owns its own wait. A slow head screen or another speaker
        # cannot postpone the gesture, and no late reply can outlive this owner.
        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="hotel-arrival") as pool:
            pending = [pool.submit(run_channel, "expression", screen)]
            if prompt:
                pending.append(pool.submit(run_channel, "speech", speak))
            if gesture:
                pending.append(pool.submit(run_channel, "gesture", move))
            for future in pending:
                future.result()
        if not current():
            self._stop_arrival_gesture("arrival_cancelled", route=stop_event)
            return False
        if custom:
            self.state.record_waypoint_arrival(owner_id, stop_event, {
                **receipt, "map_id": leg.map_id, "waypoint_id": leg.waypoint_id or None,
            })
        if gesture and receipt["gesture"] in ("timeout", "unconfirmed", "running", "awaiting"):
            # The standard hotel workflow may still need to display lift
            # directions during dwell. Stop its gesture before handing off.
            if not custom and self._stop_arrival_gesture("arrival_unconfirmed", route=stop_event):
                return current()
            self.db.record_alert("WARN", "ARRIVAL_ACTION_UNCONFIRMED", "到点动作结束未确认，已取消后续路线，请核实")
            self._request_stop(session_id=None, reason="arrival_unconfirmed", owner_id=owner_id,
                               end=True, expected_leg=stop_event)
            return False
        return True

    def _dwell_and_defer_voice(
        self,
        owner_id: str,
        stop_event: threading.Event,
        dwell_sec: float,
        *,
        extend_with_chat: bool,
    ) -> bool:
        """Dwell cancellably and yield to active LinkSoul speech. Returns True if still active to continue."""
        dwell_started = time.monotonic()
        dwell_cap = dwell_started + max(dwell_sec, self.return_chat_max_hold_sec)
        if not self.state.update_active_task(
            owner_id,
            {"phase": "DWELLING", "dwell_sec": dwell_sec},
            emit_event=True, unless_stopped=stop_event,
        ):
            return False
        if self._wait_cancellable_with_lease(stop_event, dwell_sec):
            self._stop_arrival_gesture("dwell_cancelled", route=stop_event)
            return False

        if extend_with_chat and dwell_sec > 0:
            while not stop_event.is_set() and not self.state.motion_paused and self.state.can_run_under_owner(owner_id):
                now = time.monotonic()
                if now >= dwell_cap:
                    break
                with self._nav_lock:
                    last_act = self._chat_last_activity_at
                if last_act <= dwell_started:
                    break
                rem_after_chat = (last_act + dwell_sec) - now
                if rem_after_chat <= 0:
                    break
                if self._wait_cancellable_with_lease(stop_event, min(rem_after_chat, dwell_cap - now)):
                    self._stop_arrival_gesture("dwell_cancelled", route=stop_event)
                    return False

        if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
            self._stop_arrival_gesture("dwell_interrupted", route=stop_event)
            return False

        if self._is_voice_busy() and self.return_voice_defer_max_sec > 0:
            self.state.update_active_task(
                owner_id,
                {"phase": "WAITING_CONVERSATION"},
                emit_event=True, unless_stopped=stop_event,
            )
            defer_deadline = time.monotonic() + self.return_voice_defer_max_sec
            idle_ok = self._wait_voice_idle(stop_event, self.return_voice_defer_max_sec)
            if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
                self._stop_arrival_gesture("conversation_defer_interrupted", route=stop_event)
                return False
            if idle_ok:
                grace = min(1.0, max(0.0, defer_deadline - time.monotonic()))
                if grace > 0.05 and not self.state.mock:
                    if self._wait_cancellable_with_lease(stop_event, grace):
                        self._stop_arrival_gesture("conversation_grace_cancelled", route=stop_event)
                        return False
                    if self._is_voice_busy():
                        rem = max(0.0, defer_deadline - time.monotonic())
                        if rem > 0:
                            self._wait_voice_idle(stop_event, rem)

        if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
            self._stop_arrival_gesture("return_interrupted", route=stop_event)
            return False
        return True

    def _monitor_tour_worker(
        self,
        owner_id: str,
        first_task_id: int,
        stops: tuple[str, ...],
        lang: str,
        auto_return: bool,
        stop_event: threading.Event,
        start_index: int = 0,
    ) -> None:
        """Execute a sequential multi-point 1F lobby tour across stops, then optionally auto-return."""
        try:
            current_task_id: int | None = first_task_id
            total_stops = len(stops)

            for idx in range(start_index, total_stops):
                stop_poi = stops[idx]
                if idx > start_index:
                    if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
                        self._stop_arrival_gesture("tour_interrupted", route=stop_event)
                        if self.state.motion_paused and self.state.can_run_under_owner(owner_id):
                            self._safe_clear_head_screen("nav", "nav_stall")
                            self.state.release_task(owner_id, unless_stopped=stop_event)
                        return

                    with self._nav_lock:
                        if self._nav_stop_event is not stop_event or stop_event.is_set():
                            return

                    try:
                        if not self._stop_arrival_gesture("tour_next_leg", route=stop_event):
                            raise SafetyDenied("STOP_UNCONFIRMED", "到点动作停止未确认")
                        self._check_restart()
                    except SafetyDenied as exc:
                        if stop_event.is_set():
                            return
                        logger.warning("tour_leg_denied idx=%d poi=%s code=%s msg=%s", idx, stop_poi, exc.code, exc.message)
                        if exc.code == "CLEARANCE_BLOCKED":
                            self._safe_head_screen(
                                "hotel_banner_clearance_warn",
                                layer=HeadScreenPriority.SAFETY,
                                source="safety_clearance",
                                ttl_sec=6.0,
                            )
                        self.db.record_alert(
                            "WARN",
                            exc.code,
                            f"多点位导览第 {idx + 1} 站（{stop_poi}）触发安全拦截: {exc.message}",
                        )
                        self.state.publish_event(
                            "safety",
                            "goto_denied",
                            {"poi_id": stop_poi, "code": exc.code, "message": exc.message, "tour_index": idx},
                        )
                        self.play_tts(tour_safety_apology_text(exc.message, lang), lang=lang, is_interrupted=True)
                        self._safe_clear_head_screen("nav", "nav_stall")
                        self.state.release_task(owner_id, unless_stopped=stop_event)
                        return
                    except RobotBackendError as exc:
                        if stop_event.is_set():
                            return
                        logger.error("tour_leg_telemetry_failed idx=%d poi=%s code=%s detail=%s", idx, stop_poi, exc.code, exc.detail)
                        self._safe_clear_head_screen("nav", "nav_stall")
                        self.state.release_task(owner_id, unless_stopped=stop_event)
                        return

                    try:
                        leg = _RouteLeg(stop_poi, lang, auto_return, stops=stops, index=idx)
                        new_tid = self._send_leg(owner_id, leg, stop_event)
                    except RobotBackendError as exc:
                        if not stop_event.is_set():
                            logger.error("tour_leg_navigate_failed idx=%d poi=%s code=%s detail=%s",
                                         idx, stop_poi, exc.code, exc.detail)
                            self._safe_clear_head_screen("nav", "nav_stall")
                            self.state.release_task(owner_id, unless_stopped=stop_event)
                        return
                    if not stop_event.is_set() and self.state.can_run_under_owner(owner_id):
                        self.play_tts(
                            tour_transition_prompt_text(stop_poi, lang, self._pois),
                            lang=lang,
                            is_interrupted=True,
                        )
                    current_task_id = new_tid

                if current_task_id is None:
                    self._safe_clear_head_screen("nav", "nav_stall")
                    self.state.release_task(owner_id, unless_stopped=stop_event)
                    return

                with self._nav_lock:
                    wake_ev = self._leg_wake_event
                outcome = self._poll_leg_until_terminal(
                    current_task_id,
                    stop_event,
                    poi_id=stop_poi,
                    lang=lang,
                    wake_event=wake_ev,
                )
                next_leg = (
                    _RouteLeg(stops[idx + 1], lang, auto_return, stops=stops, index=idx + 1)
                    if idx + 1 < total_stops
                    else None
                )
                arrival_tid: int | None = None
                if outcome == "SUCCEEDED":
                    with self._nav_lock:
                        if self._nav_stop_event is stop_event and not stop_event.is_set():
                            # Claim arrival handoff so concurrent stop requests wait here
                            # instead of running a second _cancel_and_confirm in parallel,
                            # while keeping _nav_in_motion=True until stop is confirmed.
                            self._arrival_inflight = stop_event
                            arrival_tid = current_task_id
                try:
                    if stop_event.is_set() or not self.state.can_run_under_owner(owner_id):
                        if not stop_event.is_set() and outcome not in ("SUCCEEDED", "CANCELLED"):
                            self._best_effort_cancel_runaway(current_task_id, outcome)
                        return

                    if outcome != "SUCCEEDED":
                        self._handle_abnormal_leg_exit(owner_id, current_task_id, stop_poi, lang, outcome, stop_event)
                        return

                    if not self._perform_stop_arrival(
                        owner_id,
                        current_task_id,
                        stop_poi,
                        lang,
                        stop_event,
                        tour_index=idx,
                        total_stops=total_stops,
                        next_leg=next_leg,
                        clear_leg=next_leg is None,
                        mark_arrival_inflight=True,
                    ):
                        return
                    arrival_tid = None
                finally:
                    self._retire_arrival(stop_event, task_id=arrival_tid)

                if stop_event.is_set():
                    return
                if idx < total_stops - 1:
                    if self.state.motion_paused:
                        self._stop_arrival_gesture("dwell_interrupted")
                        self._safe_clear_head_screen("nav", "nav_stall")
                        self.state.release_task(owner_id, unless_stopped=stop_event)
                        return
                    if not self._dwell_and_defer_voice(
                        owner_id,
                        stop_event,
                        self.tour_stop_dwell_sec,
                        extend_with_chat=False,
                    ):
                        if self.state.motion_paused and self.state.can_run_under_owner(owner_id):
                            self._safe_clear_head_screen("nav", "nav_stall")
                            self.state.release_task(owner_id, unless_stopped=stop_event)
                        return

            self.state.publish_event(
                "nav",
                "tour_completed",
                {"poi_ids": list(stops), "lang": lang},
            )

            if not auto_return or self.state.motion_paused or stops[-1] == "welcome_origin":
                self._safe_head_screen(
                    "hotel_expr_welcome",
                    layer=HeadScreenPriority.WORKFLOW,
                    source="nav",
                    ttl_sec=self.arrival_screen_hold_sec,
                )
                self.state.release_task(owner_id, unless_stopped=stop_event)
                return

            if not self._dwell_and_defer_voice(
                owner_id,
                stop_event,
                self.return_dwell_sec,
                extend_with_chat=True,
            ):
                if self.state.motion_paused and self.state.can_run_under_owner(owner_id):
                    self._safe_clear_head_screen("nav", "nav_stall")
                    self.state.release_task(owner_id, unless_stopped=stop_event)
                return

            self._run_return_to_origin_loop(
                owner_id,
                None,
                lang,
                stop_event,
                from_poi=stops[-1],
            )
        except Exception:
            logger.exception("tour_monitor_failed owner=%s stops=%s", owner_id, stops)
            with self._nav_lock:
                if self._nav_stop_event is not stop_event or stop_event.is_set():
                    return
                active_tid = self._nav_task_id if self._nav_owner_id == owner_id else None
                was_moving = self._nav_in_motion if self._nav_owner_id == owner_id else False
            if active_tid is not None and was_moving:
                self._handle_abnormal_leg_exit(owner_id, active_tid, stop_poi, lang, "MONITOR_ERROR", stop_event)
                return
            self._stop_arrival_gesture("tour_monitor_error")
            self._safe_clear_head_screen("nav", "nav_stall")
            self.state.release_task(owner_id, unless_stopped=stop_event)
        finally:
            ended = not self.state.can_run_under_owner(owner_id)
            with self._nav_lock:
                if ended and self._nav_stop_event is stop_event:
                    self._nav_leg = None
                    self._nav_owner_id = None
                    self._nav_task_id = None
                    self._nav_target_poi = None
                    self._nav_in_motion = False
                    self._nav_stop_event = None
                    self._return_pause_event = None
                    self._leg_wake_event = None
                    self._chat_activity_event = None

    def _monitor_nav_worker(
        self,
        owner_id: str,
        task_id: int,
        leg: _RouteLeg,
        stop_event: threading.Event,
    ) -> None:
        """Use the accepted trip's purpose, even when both trips end at the welcome area."""
        poi_id, lang, auto_return = leg.poi_id, leg.lang, leg.auto_return
        try:
            if leg.returning:
                self._run_return_to_origin_loop(owner_id, task_id, lang, stop_event)
                return

            with self._nav_lock:
                wake_ev = self._leg_wake_event
            outcome = self._poll_leg_until_terminal(
                task_id,
                stop_event,
                poi_id=poi_id,
                lang=lang,
                wake_event=wake_ev,
            )
            arrival_tid: int | None = None
            with self._nav_lock:
                arrival = self._checkin_arrival if poi_id == "self_checkin" else None
                arrived_leg = self._nav_leg
                voice_session = arrived_leg.voice_session if arrived_leg else None
                if self._nav_stop_event is stop_event and not stop_event.is_set() and outcome == "SUCCEEDED":
                    self._arrival_inflight = stop_event
                    arrival_tid = task_id

            try:
                if stop_event.is_set() or not self.state.can_run_under_owner(owner_id):
                    return
                if outcome != "SUCCEEDED":
                    self._handle_abnormal_leg_exit(owner_id, task_id, poi_id, lang, outcome, stop_event)
                    return
                if arrival is not None:
                    # A route receipt alone is insufficient. No gesture, duplicate
                    # greeting or return timer while waiting for the guest's answer.
                    if not self._confirm_arrival_stop(owner_id, task_id, poi_id, lang, stop_event):
                        return
                    if not self._commit_arrival_state(
                        owner_id, stop_event, clear_leg=True, mark_arrival_inflight=True,
                    ):
                        return
                    arrival_tid = None
                    if not self.state.update_active_task(owner_id, {"phase": "ARRIVED", "auto_return": auto_return},
                                                         unless_stopped=stop_event):
                        return
                    self.state.publish_event("nav", "arrived", {"task_id": task_id, "poi_id": poi_id, "lang": lang})
                    self._safe_clear_head_screen("nav", "nav_stall")
                    if not arrival(owner_id, stop_event, lang, voice_session):
                        self.state.release_task(owner_id, unless_stopped=stop_event)
                    return
                if not self._perform_stop_arrival(
                    owner_id, task_id, poi_id, lang, stop_event,
                    dining=leg.dining, leg=arrived_leg, clear_leg=True, mark_arrival_inflight=True,
                ):
                    return
                arrival_tid = None
            finally:
                self._retire_arrival(stop_event, task_id=arrival_tid)

            if not auto_return or self.state.motion_paused:
                if self.state.motion_paused and not stop_event.is_set() and self.state.can_run_under_owner(owner_id):
                    self._safe_clear_head_screen("nav", "nav_stall")
                self.state.release_task(owner_id, unless_stopped=stop_event)
                return

            if not self._dwell_and_defer_voice(
                owner_id,
                stop_event,
                self.return_dwell_sec,
                extend_with_chat=True,
            ):
                if self.state.motion_paused and not stop_event.is_set() and self.state.can_run_under_owner(owner_id):
                    self._safe_clear_head_screen("nav", "nav_stall")
                    self.state.release_task(owner_id, unless_stopped=stop_event)
                return

            self._run_return_to_origin_loop(
                owner_id,
                None,
                lang,
                stop_event,
                from_poi=poi_id,
            )
        except Exception:
            logger.exception("nav_arrival_monitor_failed owner=%s poi=%s", owner_id, poi_id)
            with self._nav_lock:
                if self._nav_stop_event is not stop_event or stop_event.is_set():
                    return
                active_tid = self._nav_task_id if self._nav_owner_id == owner_id else None
                was_moving = self._nav_in_motion if self._nav_owner_id == owner_id else False
            if active_tid is not None and was_moving:
                self._handle_abnormal_leg_exit(owner_id, active_tid, poi_id, lang, "MONITOR_ERROR", stop_event)
                return
            self._stop_arrival_gesture("monitor_error")
            self._safe_clear_head_screen("nav", "nav_stall")
            self.state.release_task(owner_id, unless_stopped=stop_event)
        finally:
            ended = not self.state.can_run_under_owner(owner_id)
            with self._nav_lock:
                if ended and self._nav_stop_event is stop_event:
                    self._nav_leg = None
                    self._nav_owner_id = None
                    self._nav_task_id = None
                    self._nav_target_poi = None
                    self._nav_in_motion = False
                    self._nav_stop_event = None
                    self._return_pause_event = None
                    self._leg_wake_event = None
                    self._chat_activity_event = None
