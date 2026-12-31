"""In-process workflow managers for hotel programs (with scheduler) and Yike check-in companion."""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime
import logging
import math
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from .checkin import (
    CHECKIN_HEAD_SCREEN, HELP_REASONS, LANG_LABELS, LANGUAGES, PROMPTS, STEP_LABELS, classify, contains_kiosk_details,
    is_kiosk_request, is_kiosk_stop,
)
from .db import Database, now_iso
from .guest_labels import sanitize_guest_label
from .robot.backend import RobotBackendError
from .robot.service import RobotService, SafetyDenied
from .programs.manager import ProgramManager
from .programs.schedules import cron_matches, parse_cron_expression
from .state import AppState, TaskPriority, priority_label


logger = logging.getLogger(__name__)
_PROMPT_GRACE_SEC = 30
_ASR_GRACE_SEC = 5


@dataclass
class _Companion:
    sid: str
    last_active: float
    voice_session: str | None
    mode: str
    quick_sec: float
    assisted_sec: float
    presenting: int | None = None
    voice_delivery: object | None = None
    offer_delivery: object | None = None
    offer_until: float = 0.0
    offer_delivered_at: float = 0.0
    offer_revision: str | None = None
    prompt_key: str = "welcome_kiosk"
    welcome_key: str = "welcome_kiosk"
    mode_before_privacy: str | None = None
    prompt_unconfirmed: bool = False
    departure_revision: str | None = None
    return_pending: bool = False
    prompt_stop: threading.Event = field(default_factory=threading.Event)

    @property
    def owner(self) -> str:
        return f"checkin:{self.sid}"

    @property
    def idle_sec(self) -> float:
        return self.assisted_sec if self.mode == "assisted" else self.quick_sec

    @property
    def deadline(self) -> float:
        # Give the guest their full reply window after local playback. A
        # stalled screen/speaker must not keep the ordinary guard indefinitely.
        return self.last_active + self.idle_sec + (_PROMPT_GRACE_SEC if self.presenting else 0)

    def remaining(self, now: float) -> float:
        return self.deadline - now


@dataclass(frozen=True)
class _IdleKiosk:
    revision: str
    voice_session: str | None
    since: float
    ticket_sid: str | None = None
    ticket_announced: bool = False


@dataclass(frozen=True)
class _KioskReturn:
    revision: str
    map_id: str
    map_revision: str
    silent: bool
    expires_at: float


_FOLLOW_UP_SEC = 180
_STAFF_REMINDER_SEC = 60


class WorkflowManager(ProgramManager):
    """Runs hotel programs (priority mutex + scheduler + clean abort) and check-in companion sessions."""

    def __init__(
        self,
        db: Database,
        robot: RobotService,
        state: AppState,
        *,
        checkin_idle_timeout_sec: float | None = None,
        checkin_task: Callable[[str, str, int | None], dict] | None = None,
        clock: Callable[[], float] = time.monotonic,
        mock_max_step_sec: float = 1.5,
    ) -> None:
        super().__init__(db, robot, state, mock_max_step_sec=mock_max_step_sec)
        self.checkin_idle_timeout_sec = (max(0.05, float(checkin_idle_timeout_sec))
                                         if checkin_idle_timeout_sec is not None else None)

        self._clock = clock
        self._companion: _Companion | None = None
        self._idle_kiosk: _IdleKiosk | None = None
        self._ticket = checkin_task
        self._ticket_lock = threading.Lock()
        self._screen_lock = threading.Lock()
        self._last_ticket_sync = -float("inf")
        self._restore_privacy(db.recover_checkins())
        robot.set_checkin_arrival(self._arrived)

        self._sched_stop = threading.Event()
        self._sched_thread: threading.Thread | None = None
        self._last_tick_at: str | None = None
        self._sched_interval_sec: float = 1.0

    # --- Scheduler lifecycle ---

    def start_scheduler(self, interval_sec: float = 1.0) -> None:
        with self._lock:
            if self._closing or (self._sched_thread is not None and self._sched_thread.is_alive()):
                return
            self._sched_interval_sec = max(0.1, float(interval_sec))
            self._sched_stop.clear()
            t = threading.Thread(
                target=self._scheduler_loop,
                args=(self._sched_interval_sec,),
                name="hotel-workflow-scheduler",
                daemon=True,
            )
            t.start()
            self._sched_thread = t

    def _scheduler_loop(self, interval_sec: float) -> None:
        while not self._sched_stop.wait(interval_sec):
            try:
                self.tick_schedules()
                self._last_tick_at = now_iso()
            except Exception:
                logger.exception("workflow_scheduler_tick_failed")

    def scheduler_status(self) -> dict[str, Any]:
        thread = self._sched_thread
        return {
            "running": bool(thread is not None and thread.is_alive()),
            "last_tick_at": self._last_tick_at,
            "interval_sec": self._sched_interval_sec,
        }

    def shutdown(self) -> None:
        with self._lock:
            self._closing = True
            self._sched_stop.set()
            sched = self._sched_thread
        if sched is not None and sched is not threading.current_thread() and sched.is_alive():
            sched.join(timeout=1.5)
        self.robot.set_checkin_arrival(None)
        self.shutdown_programs()
        with self.state.task_transition():
            if self._companion:
                self._preempt_checkin(self._companion.sid, "shutdown")

    def tick_schedules(self, now: datetime | None = None) -> list[dict[str, Any]]:
        self.check_checkin_timeouts()
        if self._clock() - self._last_ticket_sync >= 5.0:
            self.sync_checkin_tasks()
        self._notify_waiting_guest()
        return super().tick_schedules(now)

    # The task transition mutex is the single writer for a conversation. No
    # screen, speech or PMS call is needed to acquire/release the motion gate.
    def _arrived(self, owner: str, stop: threading.Event, lang: str, voice: str | None) -> bool:
        return self.start_checkin(lang=lang, arrival=(owner, stop), voice_session=voice)["ok"]

    def _restore_privacy(self, sid: str | None) -> None:
        saved = self.db.get_checkin_session(sid) if sid else None
        self.state.set_privacy_session(sid, stop_unconfirmed=bool(saved and saved["stop_unconfirmed"]))

    def update_checkin_settings(self, **settings: Any) -> dict:
        with self.state.task_transition():
            result = self.db.update_checkin_settings(**settings)
            if result is None:
                return {"ok": False, "error": "SETTINGS_CHANGED", "detail": "其他看板已更新设置，请核对后再保存",
                        "settings": self.db.checkin_settings()}
            self.state.publish_event("checkin", "settings_changed", result)
            return {"ok": True, "settings": result}

    def start_checkin(
        self, guest_label: str = "宾客", lang: str = "zh", *,
        arrival: tuple[str, threading.Event] | None = None, voice_session: str | None = None,
        only_if_idle: bool = False, expected_revision: str | None = None,
        mode: str | None = None, follow_up: bool = False,
        after_release: list[Callable[[], Any]] | None = None,
    ) -> dict[str, Any]:
        safety_epoch = self.state.safety_epoch
        lang = lang if lang in LANGUAGES else "zh"
        with self.state.task_transition():
            if self._closing:
                return {"ok": False, "error": "SHUTTING_DOWN"}
            if self.state.privacy_session_id:
                return {"ok": False, "error": "CHECKIN_PRIVACY", "detail": "请先现场确认上次核验已经结束"}
            if self.state.motion_paused:
                return {"ok": False, "error": "MOTION_PAUSED", "detail": "全局运动暂停期间不能启动新陪护"}
            settings = self.db.checkin_settings()
            current = _Companion(
                f"chk_{uuid4().hex}", self._clock(), voice_session, mode or settings["default_mode"],
                self.checkin_idle_timeout_sec or settings["quick_sec"],
                self.checkin_idle_timeout_sec or settings["assisted_sec"],
            )
            if not arrival:
                current.prompt_key = current.welcome_key = "manual_start"
            elif current.mode == "assisted":
                current.prompt_key = current.welcome_key = "assisted"
            current.presenting = None if follow_up else 1
            task = {"kind": "checkin", "owner_id": current.owner, "session_id": current.sid, "step": "welcome_kiosk",
                    "lang": lang, "privacy_hold": False, "checkin_version": 1, "quiet_hold": True,
                    "mode": current.mode, "idle_sec": current.idle_sec}

            def preempt(reason: str) -> None:
                self._preempt_checkin(current.sid, reason)

            try:
                if arrival:
                    route = self.state.get_active_task() or {}
                    task.update(return_on_end=route.get("auto_return") is True,
                                map_id=route.get("map_id"), map_revision=route.get("map_revision"))
                    if not self.robot.accept_kiosk_arrival(*arrival, task, preempt):
                        return {"ok": False, "error": "NAV_CHANGED"}
                else:
                    acquired, blocking = self.state.acquire_task(
                        task, TaskPriority.CHECKIN, owner_id=current.owner, on_preempt=preempt,
                        reason="checkin_started", only_if_idle=only_if_idle, expected_revision=expected_revision,
                        expected_safety_epoch=safety_epoch,
                    )
                    if not acquired:
                        prio = (blocking or {}).get("priority", TaskPriority.CHECKIN)
                        return {"ok": False, "error": "TASK_BUSY", "blocking_task": blocking,
                                "detail": f"机器人正在执行{priority_label(prio)}，请稍后重试"}
                    if not follow_up:
                        try:
                            self.robot.confirm_checkin_wait()
                        except SafetyDenied as exc:
                            self.state.release_task(current.owner)
                            return {"ok": False, "error": exc.code, "detail": exc.message}
                        if self.state.motion_paused or not self.state.can_run_under_owner(current.owner):
                            self.state.release_task(current.owner)
                            return {"ok": False, "error": "MOTION_PAUSED", "detail": "安全状态已变化，请现场核实"}
                sess = self.db.upsert_checkin_session(session_id=current.sid, guest_label=sanitize_guest_label(guest_label),
                                                      lang=lang, step="welcome_kiosk", status="active")
            except Exception:
                self.state.release_task(current.owner)
                raise
            self._companion = current
            self._idle_kiosk = None
            if arrival:
                self.state.update_active_task(current.owner, {}, emit_event=True)
            self.state.publish_event("checkin", "started", {"session_id": current.sid, "lang": lang,
                "mode": current.mode, "idle_sec": current.idle_sec,
                "source": "arrival" if arrival else "follow_up" if follow_up else "dashboard"})
            if follow_up:
                return {"ok": True, "task": task, "revision": self.state.motion_revision}
        if after_release is not None:
            after_release.append(lambda: self._present_checkin(sess, current.prompt_key, speak=True))
            return {"ok": True, "session": sess, "prompt_key": current.prompt_key, "privacy_hold": sess["privacy_hold"]}
        return self._present_checkin(sess, current.prompt_key, speak=True)

    def _write_checkin(
        self, sess: dict, *, step: str, status: str, hold: bool, reason: str | None = None,
        lang: str | None = None, retries: int | None = None,
    ) -> dict:
        """The session is also the durable delivery request. Never commit an unlinked alert."""
        with self.db.transaction(immediate=True):
            alert_id = None
            if reason:
                alert_id = self.db.record_alert("WARN", "CHECKIN_HANDOFF",
                                                f"一楼自助入住机 · {HELP_REASONS[reason]}，请在员工工单接手")
            return self.db.upsert_checkin_session(
                session_id=sess["session_id"], guest_label=sess["guest_label"], lang=lang or sess["lang"],
                step=step, status=status, retries=sess["retries"] if retries is None else retries,
                privacy_hold=hold, help_reason=reason, alert_id=alert_id,
                stop_unconfirmed=self.state.unconfirmed_privacy_session == sess["session_id"],
            )

    def _save_checkin(
        self, sess: dict, *, step: str | None = None, status: str = "active", lang: str | None = None,
        retries: int | None = None, reason: str | None = None,
        departure: str | None = None, prompt_key: str | None = None,
        mode: str | None = None, refresh_idle: bool = True, presenting: bool = False,
    ) -> dict:
        """Commit a single transition. The caller has checked owner, version and lifetime."""
        current = self._companion
        assert current and sess["session_id"] == current.sid
        step = step or sess["step"]
        # If storage failed after the gate closed, the previous row can still
        # say "scan_id". Only the explicit face_verify -> take_card transition
        # may release a live hold. Terminal sessions require staff confirmation.
        held = sess["privacy_hold"] or self.state.privacy_session_id == current.sid
        verified_end = sess["step"] == "face_verify" and step == "take_card" and status == "active"
        hold = (held and not verified_end) or step == "face_verify" or reason == "verification"
        if hold and self.state.privacy_session_id != current.sid:
            # Close the gate and check for in-flight motion before any event or
            # storage failure can interrupt the transition. A failed check must
            # not prevent a simultaneous front desk request from being saved.
            try:
                self.robot.enter_checkin_privacy(current.sid)
            except SafetyDenied:
                # RobotService has already latched the pause and reported the failure.
                logger.warning("checkin_requires_onsite_stop_confirmation session_id=%s", current.sid)
        try:
            updated = self._write_checkin(sess, step=step, status=status, hold=hold, reason=reason,
                                          lang=lang, retries=retries)
        except Exception:
            if hold:
                self.state.latch_emergency_pause("隐私静候状态未能保存，请现场核实")
            raise
        if not hold and self.state.privacy_session_id == current.sid:
            self.state.set_privacy_session(None)
        current.prompt_stop.set()
        if status == "active":
            if current.presenting and (self.state.get_active_task() or {}).get("return_on_end"):
                # A new turn can supersede local playback before its receipt arrives.
                # A stale receipt must never grant a departure to the newer turn.
                current.prompt_unconfirmed = True
            current.prompt_stop = threading.Event()
            current.voice_delivery = None
            if refresh_idle:
                current.last_active = self._clock()
            current.mode = mode or current.mode
            current.presenting = updated["version"] if presenting else None
            current.prompt_key = prompt_key or step
            self.state.update_active_task(current.owner, {
                "step": step, "lang": updated["lang"], "privacy_hold": hold, "checkin_version": updated["version"],
                "mode": current.mode, "idle_sec": current.idle_sec,
            }, emit_event=True)
        else:
            self._companion = None
            if departure is None:
                released = self.state.release_task(current.owner)
                if released and not hold and status in ("timed_out", "handoff"):
                    # No task, voice authorization, pending command or lock survives here.
                    # A later pickup report may start a *new* conversation while still idle.
                    now = self._clock()
                    since = min(now, current.deadline) if status == "timed_out" else now
                    self._idle_kiosk = _IdleKiosk(
                        self.state.motion_revision, current.voice_session, since,
                        current.sid if status == "handoff" else None,
                    )
            else:
                current.departure_revision = self.state.release_for_departure(current.owner, departure)
        event = "step_changed" if status in ("active", "completed") else status
        self.state.publish_event("checkin", event, {
            "session_id": current.sid, "step": step, "status": status, "privacy_hold": hold,
            "return_pending": current.return_pending and departure is not None,
            **({"reason": HELP_REASONS[reason], "alert_id": updated["alert_id"]} if reason else {}),
        })
        return updated

    def _checkin_prompt(self, sid: str, key: str, lang: str) -> tuple[str, str]:
        if self.state.unconfirmed_privacy_session != sid:
            return key, PROMPTS[key][lang]
        message = PROMPTS["stop_unconfirmed"][lang]
        if key in ("handoff", "pending", "staff_accepted", "staff_finished"):
            message += " " + PROMPTS[key][lang]
        return "blocked", message

    def _present_checkin(self, sess: dict, prompt_key: str, *, speak: bool, delivery: object | None = None) -> dict:
        """Only dashboard/arrival prompts use AimDK. A voice turn is spoken once by the SDK."""
        sid, lang = sess["session_id"], sess["lang"]
        key, prompt = self._checkin_prompt(sid, prompt_key, lang)
        result = {"ok": True, "session": sess, "privacy_hold": sess["privacy_hold"],
                  "prompt": prompt, "prompt_key": key}
        if key == "blocked":
            result.update(ok=False, error="STOP_UNCONFIRMED", detail=self._checkin_prompt(sid, prompt_key, "zh")[1])
        # Capture this version's cancellation event before screen I/O. A newer
        # turn installs its own event, which must never authorize this prompt.
        with self.state.task_transition():
            current = self._companion
            prompt_stop = current.prompt_stop if current and current.sid == sid else None
        with self._screen_lock:
            active = self.state.get_active_task() or {}
            if sess["status"] == "active":
                if active.get("session_id") != sid or active.get("checkin_version") != sess["version"]:
                    return {"ok": False, "error": "SESSION_CHANGED", "detail": "陪护已更新，请刷新核对"}
            elif active:
                return result
            screen = "handoff" if sess["status"] == "handoff" else sess["step"]
            try:
                if sess["status"] in ("cancelled", "timed_out"):
                    self.robot.clear_head_screen_source("checkin")
                else:
                    self.robot.play_head_screen(CHECKIN_HEAD_SCREEN[screen], layer=2, source="checkin",
                                                ttl_sec=None if sess["status"] == "active" else 6.0)
            except Exception:
                logger.exception("checkin_screen_failed step=%s", screen)
            # A slow screen RPC may finish after a cancel, stop or newer guest turn.
            latest = self.state.get_active_task() or {}
            if sess["status"] == "active" and (
                latest.get("session_id") != sid or latest.get("checkin_version") != sess["version"]
            ):
                self.robot.clear_head_screen_source("checkin")
                return {"ok": False, "error": "SESSION_CHANGED", "detail": "陪护已更新，请刷新核对"}
            if sess["status"] != "active" and latest:
                return result
            if speak:
                result["spoken"] = False
            if speak and not self.state.proactive_muted:
                try:
                    receipt = self.robot.play_checkin_prompt(result["prompt"], lang, stop=prompt_stop)
                    result["spoken"] = bool(receipt.get("ok") is True and receipt.get("accepted", True) is True
                                            and not receipt.get("error") and
                                            (receipt.get("status") or receipt.get("tts_status")) in ("FINISHED", "COMPLETED"))
                except Exception:
                    logger.exception("checkin_prompt_failed step=%s", sess["step"])
        if sess["status"] == "active":
            expired = False
            with self.state.task_transition():
                latest = self.state.get_active_task() or {}
                current = self._companion
                if (not current or current.sid != sid or latest.get("session_id") != sid
                        or latest.get("checkin_version") != sess["version"]):
                    return {"ok": False, "error": "SESSION_CHANGED", "detail": "陪护已更新，请刷新核对",
                            "spoken": result.get("spoken")}
                was_presenting = current.presenting == sess["version"]
                if was_presenting:
                    # A late receipt must respect the same deadline as the scheduler.
                    now = self._clock()
                    current.last_active = min(now, current.last_active + _PROMPT_GRACE_SEC)
                    current.presenting = None
                    if current.remaining(now) <= 0:
                        self._save_checkin(sess, status="timed_out")
                        expired = True
                if not expired:
                    if result.get("spoken") is True:
                        current.prompt_unconfirmed = False
                    elif result.get("spoken") is False:
                        current.prompt_unconfirmed = True
                        self.state.publish_event("checkin", "prompt_unconfirmed", {"session_id": sid, "step": sess["step"]})
                    self._add_timing(sess, current)
                    if was_presenting:
                        self.state.publish_event("checkin", "waiting", {
                            "session_id": sid, "idle_sec": current.idle_sec, "privacy_hold": sess["privacy_hold"],
                            "return_on_end": sess["return_on_end"],
                        })
            if expired:
                self._clear_expired_screen()
                return {"ok": False, "error": "SESSION_NOT_ACTIVE", "detail": "本次陪护已超时结束"}
        if result.get("spoken") and delivery is not None:
            self.mark_checkin_offer_delivered(delivery)
        return result

    def _preempt_checkin(self, sid: str, reason: str) -> None:
        # Called under AppState's transition lock, including an E-stop. A global
        # unlock must never double as confirmation that the face check has ended.
        if self._companion and self._companion.sid == sid:
            sess = self.db.get_checkin_session(sid)
            if sess and sess["status"] == "active":
                self._save_checkin(sess, status="cancelled")
            self._companion = None
            self.state.release_task(f"checkin:{sid}")
            self.robot.clear_head_screen_source("checkin")

    def check_checkin_timeouts(self, *, now_mono: float | None = None) -> list[str]:
        with self.state.task_transition():
            current = self._companion
            now = self._clock() if now_mono is None else now_mono
            if not current:
                return []
            # A failed cancellation write during P0/P1 preemption leaves the
            # owner revoked. Retry it before admitting another conversation.
            if not self.state.can_run_under_owner(current.owner):
                self._preempt_checkin(current.sid, "owner_revoked")
                return []
            if current.remaining(now) > 0 or current.return_pending:
                return []
            sess = self.db.get_checkin_session(current.sid)
            if not sess or sess["status"] != "active":
                return []
            plan = self._plan_kiosk_return(current, sess, silent=True)
            if plan is None:
                self._save_checkin(sess, status="timed_out")
        if plan is not None:
            result = self._finish_kiosk_return(current, sess, plan, lang=sess["lang"], now_mono=now)
            return [current.sid] if result.get("session") else []
        self._clear_expired_screen()
        return [current.sid]

    def _plan_kiosk_return(
        self, current: _Companion, sess: dict, *, silent: bool, revision: str | None = None,
    ) -> _KioskReturn | None:
        """Reserve exactly one read-only check. Manual starts and follow-ups have no arrival authority."""
        revision = revision or self.state.motion_revision
        task = self.state.get_active_task() or {}
        if (self._closing or self._sched_stop.is_set() or current.return_pending
                or current.presenting or current.prompt_unconfirmed or current.offer_delivery is not None
                or self.state.privacy_session_id or sess["privacy_hold"] or self.state.motion_paused
                or self.state.proactive_muted or task.get("owner_id") != current.owner
                or task.get("return_on_end") is not True or task.get("checkin_version") != sess["version"]
                or revision != self.state.motion_revision):
            return None
        current.return_pending = True
        # A stalled scheduler or device read must not launch a return long after the decision.
        expires_at = (current.deadline if silent else self._clock()) + _ASR_GRACE_SEC
        return _KioskReturn(revision, task.get("map_id") or "", task.get("map_revision") or "", silent, expires_at)

    def _finish_kiosk_return(
        self, current: _Companion, sess: dict, plan: _KioskReturn, *, lang: str,
        is_current: Callable[[], bool] | None = None,
        now_mono: float | None = None,
    ) -> dict:
        # A slow telemetry read must not block a face report, help, stop or staff takeover.
        denied = None
        try:
            if (now_mono if now_mono is not None else self._clock()) >= plan.expires_at:
                denied = "RETURN_EXPIRED"
            elif plan.silent and not self.robot.checkin_voice_idle():
                denied = "VOICE_BUSY"
            else:
                self.robot.check_kiosk_return(current.owner)
                if plan.silent and not self.robot.checkin_voice_idle():
                    denied = "VOICE_BUSY"
        except (SafetyDenied, RobotBackendError) as exc:
            denied = exc.code
            logger.warning("checkin_return_preflight_denied code=%s", denied)
        except Exception:
            logger.exception("checkin_return_preflight_failed")
            denied = "TELEMETRY_UNAVAILABLE"

        with self.state.task_transition():
            active = self.state.get_active_task() or {}
            if (self._companion is not current or active.get("owner_id") != current.owner
                    or active.get("checkin_version") != sess["version"]):
                current.return_pending = False
                return {"ok": False, "error": "SESSION_CHANGED"}
            if self._clock() >= plan.expires_at:
                denied = "RETURN_EXPIRED"
            if denied == "VOICE_BUSY" and plan.silent:
                # Preserve this exact capture's owner until its final transcript.
                # Silence never extends the authorization for a short elevator answer.
                current.return_pending = False
                return {"ok": False, "error": "VOICE_BUSY"}
            if (self._closing or self._sched_stop.is_set() or self.state.motion_paused
                    or self.state.privacy_session_id or self.state.proactive_muted
                    or current.prompt_unconfirmed or current.offer_delivery is not None
                    or active.get("return_on_end") is not True or self.state.motion_revision != plan.revision
                    or (is_current and not is_current())):
                denied = "NAV_CHANGED"
            completed = not plan.silent and sess["step"] == "elevator_offer"
            status = "timed_out" if plan.silent else "completed" if completed else "cancelled"
            try:
                saved = self._save_checkin(
                    sess, step="completed" if completed else sess["step"], status=status, lang=lang,
                    departure=None if denied else plan.revision,
                )
            except Exception:
                # Never let the next scheduler tick replay a failed departure commit.
                self.state.invalidate_motion_requests()
                raise
            finally:
                current.return_pending = False

        self._clear_expired_screen()
        nav = None

        def still_valid() -> bool:
            return (self._clock() < plan.expires_at and not self._closing and not self._sched_stop.is_set()
                    and (not is_current or is_current()) and (not plan.silent or self.robot.checkin_voice_idle()))

        if not denied and current.departure_revision:
            try:
                nav = self.robot.goto_poi(
                    "welcome_origin", lang=lang, auto_return=False, expected_revision=current.departure_revision,
                    map_id=plan.map_id, map_revision=plan.map_revision, kiosk_return=still_valid,
                )
            except Exception:
                logger.exception("checkin_return_dispatch_failed")
                denied = "NAV_UNCONFIRMED"
        accepted = bool(nav and nav.get("ok") and nav.get("phase") == "RETURNING_ORIGIN"
                        and not nav.get("already_returning"))
        payload = {"session_id": current.sid, "trigger": "timeout" if plan.silent else "declined"}
        if accepted:
            self.state.publish_event("checkin", "return_started", {**payload, "task_id": nav["task_id"]})
        else:
            code = denied or (nav or {}).get("error") or "NAV_CHANGED"
            self.state.publish_event("checkin", "return_blocked", {**payload, "code": code})
            if code != "NAV_CHANGED":
                self.db.record_alert("WARN", "NAV_RETURN_DENIED", "入住陪护已结束，返航未确认，请现场核实")
        key = "returning" if accepted else "completed"
        return {"ok": True, "session": saved, "privacy_hold": saved["privacy_hold"],
                "prompt": PROMPTS[key][lang], "prompt_key": key, "return_started": accepted}

    def _clear_expired_screen(self) -> None:
        # No timeout announcement beside an operating kiosk, even in quick mode.
        with self._screen_lock:
            if not self.state.checkin_waiting:
                self.robot.clear_head_screen_source("checkin")

    def _add_timing(self, sess: dict, current: _Companion) -> None:
        task = self.state.get_active_task() or {}
        sess.update(mode=current.mode, idle_sec=current.idle_sec, quiet_hold=True,
                    prompt_unconfirmed=current.prompt_unconfirmed,
                    return_on_end=bool(task.get("return_on_end") and not self.state.privacy_session_id
                                       and not self.state.proactive_muted and not current.prompt_unconfirmed
                                       and not current.presenting and not self.state.motion_paused),
                    remaining_sec=None if current.presenting else max(0, math.ceil(current.remaining(self._clock()))))

    def list_checkin_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        # Reads (including a dashboard refresh at zero) must never dispatch motion.
        with self.state.task_transition():
            sessions = self.db.list_checkin_sessions(limit=limit)
            current = self._companion
            if current:
                for sess in sessions:
                    if sess["session_id"] == current.sid and sess["status"] == "active":
                        self._add_timing(sess, current)
                        sess["prompt"] = self._checkin_prompt(current.sid, current.prompt_key, sess["lang"])[1]
        for sess in sessions:
            if sess["help_reason"]:
                sess["help_label"] = HELP_REASONS.get(sess["help_reason"], "请求协助")
        return sessions

    def release_privacy(self, session_id: str, version: int) -> dict:
        with self.state.task_transition():
            if (self.state.privacy_session_id != session_id
                    or not self.db.release_checkin_privacy(session_id, version)):
                return {"ok": False, "error": "SESSION_CHANGED", "detail": "静候状态已变化，请刷新核对"}
            self._restore_privacy(self.db.pending_privacy_session())
            self.state.publish_event("checkin", "privacy_released", {"session_id": session_id})
            return {"ok": True, "session": self.db.get_checkin_session(session_id)}

    def sync_checkin_tasks(self) -> None:
        """Recover an undelivered ticket or missed acknowledgement without re-opening finished work."""
        with self._ticket_lock:
            self._last_ticket_sync = self._clock()
            for sess in self.db.pending_checkin_requests():
                sid = sess["session_id"]
                try:
                    detail = (f"{HELP_REASONS[sess['help_reason']]} · {STEP_LABELS[sess['step']]} · "
                              f"{LANG_LABELS[sess['lang']]}。请到一楼自助入住机旁协助，处理后在此结单。")
                    if self._ticket:
                        task = self._ticket(sid, detail, sess["task_id"])
                    else:
                        task = self.db.ensure_checkin_task("embedded_sqlite", sid, detail)
                    if self.db.sync_checkin_task(sid, task):
                        self.state.publish_event("checkin", "ticket_updated", {
                            "session_id": sid, "task_id": task["id"], "task_status": task["status"],
                            "alert_id": sess["alert_id"],
                        })
                except Exception:
                    logger.exception("checkin_ticket_sync_failed session_id=%s", sid)

    def _notify_waiting_guest(self) -> None:
        """One update at the original idle kiosk, never after a new task or restart."""
        idle = self._idle_kiosk
        if not idle:
            return
        elapsed = self._clock() - idle.since
        if not idle.ticket_sid:
            if elapsed >= _FOLLOW_UP_SEC or self.state.motion_revision != idle.revision:
                with self.state.task_transition():
                    if self._idle_kiosk is idle:
                        self._idle_kiosk = None
            return
        if not idle.ticket_announced:
            return
        sess = self.db.get_checkin_session(idle.ticket_sid)
        if (not sess or elapsed > _STAFF_REMINDER_SEC + 10 or sess["task_status"] in ("completed", "cancelled")
                or not sess["task_id"] or self.state.motion_revision != idle.revision):
            key = None
        elif sess["task_status"] == "in_progress":
            key = "staff_accepted"
        elif elapsed >= _STAFF_REMINDER_SEC:
            key = "unclaimed"
        else:
            return
        with self.state.task_transition():
            if self._idle_kiosk is not idle:
                return
            self._idle_kiosk = None
        if not key:
            return
        with self._screen_lock:
            latest = self.db.get_checkin_session(idle.ticket_sid)
            if not latest or (latest["task_id"], latest["task_status"]) != (sess["task_id"], sess["task_status"]):
                return
            def still_idle() -> bool:
                return not (self._closing or self.state.proactive_muted or self.state.motion_paused
                            or self.state.privacy_session_id or not self.robot.checkin_voice_idle()
                            or self.state.get_active_task() or self.state.motion_revision != idle.revision)

            def authorize() -> None:
                if not still_idle():
                    raise RobotBackendError("CANCELLED", "自助机旁已开始新的服务")

            if not still_idle():
                return
            response = self.robot.play_tts(
                PROMPTS[key][sess["lang"]], lang=sess["lang"], is_interrupted=False, authorize=authorize,
            )
            if not response.get("ok") or response.get("accepted") is False:
                logger.warning("checkin_notice_unconfirmed key=%s session_id=%s", key, idle.ticket_sid)

    def discard_checkin_notice(self, revision: str) -> None:
        """Never address a prior guest after a new conversation has started."""
        idle = self._idle_kiosk
        if not idle or not idle.ticket_sid:
            return
        with self.state.task_transition():
            if self._idle_kiosk is idle and idle.revision == revision:
                self._idle_kiosk = None

    def idle_kiosk_turn(self, voice: str, text: str, revision: str) -> str | None:
        """A personal detail stays local even when it cannot start a new session."""
        idle = self._idle_kiosk
        if (not idle or idle.revision != revision
                or self.state.motion_revision != revision or not 0 <= self._clock() - idle.since < _FOLLOW_UP_SEC):
            return None
        if not idle.ticket_sid and idle.voice_session in (None, voice):
            command = classify(text, "welcome_kiosk")
            if is_kiosk_request(text, command):
                return command
        return "protect_details" if contains_kiosk_details(text) else None

    def is_kiosk_follow_up(self, voice: str, text: str, revision: str) -> bool:
        return self.idle_kiosk_turn(voice, text, revision) is not None

    def follow_up_task(
        self, voice: str, text: str, lang: str, revision: str, captured_at: float | None,
        is_current: Callable[[], bool] | None,
    ) -> tuple[dict, str] | None:
        with self.state.task_transition():
            idle = self._idle_kiosk
            if (not idle or self.idle_kiosk_turn(voice, text, revision) in (None, "protect_details")
                    or (captured_at is not None and captured_at < idle.since)
                    or (is_current and not is_current())):
                return None
            result = self.start_checkin(lang=lang, voice_session=voice, only_if_idle=True,
                                        expected_revision=revision, follow_up=True)
            return (result["task"], result["revision"]) if result["ok"] else None

    def mark_checkin_offer_delivered(self, delivery: object) -> None:
        with self.state.task_transition():
            current = self._companion
            if (current and delivery is not None and current.offer_delivery is delivery
                    and current.offer_revision == self.state.motion_revision):
                current.offer_delivery = None
                current.offer_delivered_at = self._clock()
                current.offer_until = current.offer_delivered_at + 20.0

    def invalidate_checkin_offer(self, *, failed_delivery: object | None = None) -> None:
        """An interrupted/failed question or safety request cannot authorize a later short answer."""
        with self.state.task_transition():
            current = self._companion
            if not current or failed_delivery is not None and current.voice_delivery is not failed_delivery:
                return
            current.offer_delivery = None
            current.offer_until = 0.0
            current.offer_revision = None
            if failed_delivery is not None and not current.prompt_unconfirmed:
                current.prompt_unconfirmed = True
                self.state.publish_event("checkin", "prompt_unconfirmed", {
                    "session_id": current.sid, "step": (self.state.get_active_task() or {}).get("step"),
                })

    def advance_checkin(self, session_id: str, *, version: int | None = None, confirmed: bool = False) -> dict:
        """A staff step is guidance only. Only a reported card pickup creates an elevator offer."""
        return self._checkin_command(session_id, "staff_next", version=version, confirmed=confirmed)

    def handoff_checkin(self, session_id: str, reason: str = "staff_request", *, version: int | None = None) -> dict:
        # Legacy callers supplied free text. Never copy it into logs, events or tickets.
        reason = reason if reason in HELP_REASONS else "staff_request"
        if version is not None and self.state.privacy_session_id == session_id and not self.state.get_active_task():
            return self._help_while_held(session_id, reason, version=version)
        return self._checkin_command(session_id, "help", version=version, reason=reason)

    def held_voice_prompt(
        self, text: str, lang: str, *, revision: str, is_current: Callable[[], bool] | None,
    ) -> tuple[str, str] | None:
        """A stranded guest may still ask for staff, without reviving the old conversation."""
        sid = self.state.privacy_session_id
        if not sid or self.state.motion_revision != revision:
            return None
        command = classify(text, "face_verify")
        if command not in ("help", "id_read_help", *HELP_REASONS):
            sess = self.db.get_checkin_session(sid)
            key = "staff_finished" if sess and sess["task_status"] == "completed" else "privacy_closed"
            return self._checkin_prompt(sid, key, lang)
        reason = {"help": "guest_request", "id_read_help": "id_read"}.get(command, command)
        result = self._help_while_held(sid, reason, revision=revision, is_current=is_current)
        if result.get("error") == "SESSION_CHANGED":
            return None
        return self._checkin_prompt(sid, result.get("prompt_key", "privacy_closed"), lang)

    def _help_while_held(
        self, sid: str, reason: str, *, version: int | None = None, revision: str | None = None,
        is_current: Callable[[], bool] | None = None,
    ) -> dict:
        with self.state.task_transition():
            sess = self.db.get_checkin_session(sid)
            if (not sess or self.state.privacy_session_id != sid or not sess["privacy_hold"] or self._companion
                    or (revision is not None and revision != self.state.motion_revision)
                    or (version is not None and version != sess["version"])
                    or (is_current is not None and not is_current())):
                return {"ok": False, "error": "SESSION_CHANGED", "detail": "静候状态已变化，请刷新核对"}
            if sess["status"] in ("cancelled", "timed_out"):
                sess = self._write_checkin(sess, step=sess["step"], status="handoff", hold=True, reason=reason)
                self.state.invalidate_motion_requests()
                self.state.publish_event("checkin", "handoff", {
                    "session_id": sid, "step": sess["step"], "status": "handoff", "privacy_hold": True,
                    "reason": HELP_REASONS[reason], "alert_id": sess["alert_id"],
                })
            elif sess["task_status"] == "completed":
                return {"ok": False, "error": "SESSION_NOT_ACTIVE", "prompt_key": "staff_finished",
                        "detail": "前台已结单，如需继续协助请直接联系现场工作人员"}
            elif sess["status"] != "handoff" or sess["task_status"] == "cancelled":
                return {"ok": False, "error": "SESSION_NOT_ACTIVE", "detail": "请直接联系一楼前台"}
        saved, prompt = self._handoff_result(sess)
        return {"ok": True, "session": saved, "prompt_key": prompt, "privacy_hold": True}

    def _handoff_result(self, sess: dict) -> tuple[dict, str]:
        self.sync_checkin_tasks()
        saved = self.db.get_checkin_session(sess["session_id"]) or sess
        with self.state.task_transition():
            idle = self._idle_kiosk
            if idle and idle.ticket_sid == saved["session_id"]:
                self._idle_kiosk = (replace(idle, ticket_announced=True)
                                    if saved["task_id"] and saved["task_status"] == "dispatched" else None)
        if not saved["task_id"]:
            return saved, "pending"
        if saved["task_status"] == "in_progress":
            return saved, "staff_accepted"
        if saved["task_status"] == "completed":
            return saved, "staff_finished" if saved["privacy_hold"] else "completed"
        return saved, "handoff"

    def cancel_checkin(self, session_id: str, *, version: int | None = None) -> dict:
        return self._checkin_command(session_id, "cancel", version=version)

    def guide_checkin(
        self, session_id: str, *, version: int, revision: str,
        after_release: list[Callable[[], Any]] | None = None,
    ) -> dict:
        return self._checkin_command(
            session_id, "elevator", version=version, revision=revision, after_release=after_release,
        )

    def repeat_checkin(self, session_id: str, *, version: int) -> dict:
        return self._checkin_command(session_id, "repeat", version=version)

    def assist_checkin(self, session_id: str, *, version: int, command: str, confirmed: bool) -> dict:
        if command not in ("face_start", "card_taken", "stay", "quick"):
            return {"ok": False, "error": "INVALID_COMMAND", "detail": "未知陪护操作"}
        if command == "card_taken" and not confirmed:
            return {"ok": False, "error": "CONFIRM_REQUIRED", "detail": "请先向宾客确认已取卡"}
        return self._checkin_command(session_id, command, version=version)

    def checkin_voice(
        self, task: dict | None, voice_session: str, text: str, lang: str, *, revision: str,
        delivery: object | None = None, captured_at: float | None = None,
        is_current: Callable[[], bool] | None = None,
    ) -> dict:
        command = classify(text, task["step"] if task else "welcome_kiosk")
        if task and is_kiosk_stop(text):
            # The text-only local dialogue path does not pass through the audio adapter.
            revoked = self.state.veto_checkin_return(revision)
            if revoked:
                revision = revoked
                self.state.publish_event("checkin", "return_cancelled", {})
        # Standalone Japanese kanji contain no kana for script detection.
        if task and task.get("lang") == "ja" and text.strip(" 。.!！") in ("次", "顔認証", "本人確認", "顔認証完了", "本人確認完了", "認証完了"):
            lang = "ja"
        return self._checkin_command(
            task["session_id"] if task else "", command, version=task["checkin_version"] if task else None,
            voice_session=voice_session, follow_up_text=text,
            lang=lang, revision=revision, delivery=delivery, captured_at=captured_at, is_current=is_current,
        )

    def _checkin_command(
        self, sid: str, command: str, *, version: int | None = None, voice_session: str | None = None,
        lang: str | None = None, confirmed: bool = False, reason: str | None = None,
        revision: str | None = None, delivery: object | None = None, captured_at: float | None = None,
        is_current: Callable[[], bool] | None = None, follow_up_text: str | None = None,
        after_release: list[Callable[[], Any]] | None = None,
    ) -> dict:
        voice = voice_session is not None
        with self.state.task_transition():
            # Claim a new conversation and commit its first report in one transition.
            # A scheduler tick just before or after a pickup must give the same result.
            if voice_session and follow_up_text and revision is not None:
                previous = self._companion
                if (sid and previous and previous.sid == sid and 0 <= self._clock() - previous.deadline < _FOLLOW_UP_SEC
                        and (captured_at is None or captured_at >= previous.deadline)
                        and previous.voice_session in (None, voice_session) and not self.state.privacy_session_id
                        and revision == self.state.motion_revision and self.state.can_run_under_owner(previous.owner)
                        and command in ("card_taken", "card_ready", "instructions", "card_instructions", "assist", "id_read", "id_done")
                        and is_kiosk_request(follow_up_text, command) and (not is_current or is_current())):
                    prior = self.db.get_checkin_session(sid)
                    if (prior and prior["status"] == "active" and prior["version"] == version
                            and (command != "id_done" or prior["step"] == "welcome_kiosk")):
                        self._save_checkin(prior, status="timed_out")
                        sid, revision = "", self.state.motion_revision
                if not sid:
                    follow_up = self.follow_up_task(voice_session, follow_up_text, lang or "zh", revision, captured_at, is_current)
                    if not follow_up:
                        return {"ok": False, "error": "SESSION_CHANGED", "detail": "陪护已结束"}
                    task, revision = follow_up
                    sid, version = task["session_id"], task["checkin_version"]
                    command = classify(follow_up_text, task["step"])
            current = self._companion
            sess = self.db.get_checkin_session(sid)
            if sess is None:
                return {"ok": False, "error": "SESSION_NOT_FOUND", "detail": "未找到陪护记录"}
            if (not current or current.sid != sid or sess["status"] != "active"
                    or not self.state.can_run_under_owner(current.owner)):
                return {"ok": False, "error": "SESSION_NOT_ACTIVE", "detail": "本次陪护已结束"}
            if ((version is not None and version != sess["version"])
                    or (revision is not None and revision != self.state.motion_revision)
                    or (is_current is not None and not is_current())):
                return {"ok": False, "error": "SESSION_CHANGED", "detail": "陪护进度已更新，请刷新核对"}
            if voice and (not voice_session or current.voice_session not in (None, voice_session)):
                return {"ok": False, "error": "OTHER_SESSION", "detail": "另一段对话正在使用陪护"}
            # Check expiry under the same lock as the transition. A current
            # report of danger or a request for staff can still close the
            # session safely before the scheduler ticks, never revive it.
            now = self._clock()
            expired = current.remaining(now) <= 0
            same_voice = voice and current.voice_session == voice_session
            if (expired and voice and now < current.deadline + _ASR_GRACE_SEC
                    and (current.return_pending and captured_at is None or captured_at is not None
                         and max(current.last_active, current.deadline - _ASR_GRACE_SEC) <= captured_at < current.deadline)
                    and (command in ("wait", "stay", "face_start", "instructions", "assist", "card_instructions")
                         or command in ("card_taken", "card_ready") and sess["step"] not in ("face_verify", "elevator_offer")
                         or command == "yes" and current.prompt_key == "welcome_kiosk")):
                # A guest already speaking at the deadline can request more time or
                # protection. Never use a late utterance to authorize movement.
                expired = False
            if current.return_pending and voice and command == "cancel":
                return {"ok": False, "error": "SESSION_CHANGED"}
            if (not expired and voice and command == "unknown" and sess["step"] == "welcome_kiosk"
                    and current.mode == "quick" and not self.state.privacy_session_id):
                # Background speech cannot reset the timer, bind a guest, or elicit a repeated prompt.
                return {"ok": True, "session": sess, "ignored": True}
            if voice and command != "unknown":
                current.voice_session = voice_session
            step, retries = sess["step"], sess["retries"]
            if not voice and command == "elevator" and step != "elevator_offer":
                return {"ok": False, "error": "CONFIRM_REQUIRED", "detail": "请先确认宾客已取卡并询问是否需要带路"}
            lang = lang if lang in LANGUAGES and command != "unknown" else sess["lang"]
            next_step, status, prompt = step, "active", None
            depart = False
            mode = current.mode
            if not voice and command in ("card_taken", "quick", "stay") and (sess["privacy_hold"] or step == "elevator_offer"):
                return {"ok": False, "error": "INVALID_STEP", "detail": "请先核对当前核验或带路状态"}
            if not voice and command in ("quick", "stay") and current.presenting:
                return {"ok": False, "error": "PROMPT_IN_PROGRESS", "detail": "请等本次讲解结束后再切换时长"}
            if self.state.unconfirmed_privacy_session == sid and voice and command == "face_done":
                # Only an on-site staff confirmation can clear an unverified stop.
                command = "wait"
            if (self.state.privacy_session_id == sid and not sess["privacy_hold"]
                    and command not in ("help", "cancel", "end_here", "id_read_help") and command not in HELP_REASONS):
                # The prior attempt closed the gate but its database write failed.
                # Recover the missing step first, never accept a stale unlock or departure.
                command = "face_start"
            first_read_failure = command == "id_read" and step in ("welcome_kiosk", "scan_id") and not retries
            if command == "help":
                reason = reason or "guest_request"
            elif command == "id_read_help":
                reason = "id_read"
            elif command in HELP_REASONS and not first_read_failure:
                reason = command
            elif command in ("cancel", "end_here"):
                status, prompt = "cancelled", "end_here" if command == "end_here" else "completed"
                if self.state.privacy_session_id:
                    prompt = "privacy_closed"
                if step == "elevator_offer":
                    next_step, status = "completed", "completed"
            elif expired:
                status, prompt = "timed_out", "timed_out"
                if (command == "face_start" or (step == "scan_id" and command == "staff_next")
                        or (step == "scan_id" and command == "id_done")):
                    # Close the motion gate before releasing the task owner.
                    next_step, prompt = "face_verify", "privacy_closed"
            elif command in ("wait", "stay") or (
                command == "yes" and step == "welcome_kiosk" and current.prompt_key == "welcome_kiosk"
            ):
                prompt = "wait"
                mode = "assisted"
            elif command == "quick":
                mode, prompt = "quick", "wait"
            elif command == "repeat":
                prompt = current.welcome_key if step == "welcome_kiosk" else step
                if current.prompt_key in ("id_placed", "retry") or step == "welcome_kiosk" and current.prompt_key == "wait":
                    prompt = current.prompt_key
            elif first_read_failure:
                next_step, retries, prompt = "scan_id", 1, "retry"
            elif command == "card_taken" and step not in ("face_verify", "elevator_offer"):
                next_step = "elevator_offer"
            elif command == "id_done" and step == "welcome_kiosk":
                # Placing an ID alone gives no evidence that the kiosk opened a face check.
                prompt = "id_placed"
            elif command == "face_start" or (command == "id_done" and step == "scan_id"):
                next_step = "face_verify"
            elif command in ("card_ready", "card_instructions") and step in ("welcome_kiosk", "scan_id", "take_card"):
                next_step = "take_card"
            elif command == "face_done" and step in ("welcome_kiosk", "scan_id", "face_verify"):
                next_step = "take_card"
            elif command == "instructions" and step in ("welcome_kiosk", "scan_id", "take_card"):
                next_step = "scan_id"
            elif command == "staff_next":
                if step == "welcome_kiosk":
                    next_step = "scan_id"
                elif step == "scan_id":
                    next_step = "face_verify"
                elif step == "face_verify":
                    if not confirmed:
                        return {"ok": False, "error": "CONFIRM_REQUIRED", "detail": "请现场确认核验已结束"}
                    next_step = "take_card"
                elif step == "take_card":
                    if not confirmed:
                        return {"ok": False, "error": "CONFIRM_REQUIRED", "detail": "请先向宾客确认已取卡"}
                    next_step = "elevator_offer"
                else:
                    return {"ok": False, "error": "CONFIRM_REQUIRED", "detail": "请确认是否需要电梯口带路"}
            elif step == "welcome_kiosk" and command in ("yes", "next", "assist"):
                next_step = "scan_id"
            elif step == "scan_id" and command == "next":
                next_step = "face_verify"
            elif step == "elevator_offer":
                # Short assent is single-use, same conversation, and valid only
                # after the SDK accepted the question. A named request is explicit.
                fresh = (same_voice and current.offer_revision == revision
                         and current.offer_delivery is None and self._clock() < current.offer_until
                         and (captured_at is None or captured_at >= current.offer_delivered_at))
                if command == "elevator" or command == "yes" and fresh:
                    depart = True
                    next_step, status = "completed", "completed"
                else:
                    prompt = "offer_again"
            else:
                prompt = "privacy" if step == "face_verify" else "clarify"

            if reason:
                status, prompt = "handoff", "handoff"
            mode_only = not voice and status == "active" and command in ("quick", "stay")
            if mode_only:
                prompt = current.prompt_key
            if step == "elevator_offer":
                current.offer_delivery, current.offer_until = None, 0.0
            prompt = prompt or next_step
            if prompt == "elevator_offer":
                mode = "quick"
            elif next_step == "face_verify":
                if step != "face_verify" or command in ("wait", "stay"):
                    current.mode_before_privacy = mode
                mode = "assisted"
            elif step == "face_verify" and next_step == "take_card":
                mode = current.mode_before_privacy or mode
            elif (first_read_failure or command in ("assist", "instructions", "card_instructions")
                  or next_step == "scan_id" and step == "welcome_kiosk"):
                mode = "assisted"
            refresh = mode_only or (command != "unknown" and prompt not in ("clarify", "offer_again", "privacy"))
            plan = (self._plan_kiosk_return(current, sess, silent=False, revision=revision)
                    if voice and command == "cancel" and not expired else None)
            if plan is None:
                saved = self._save_checkin(sess, step=next_step, status=status, lang=lang, reason=reason,
                                           retries=retries, departure=revision if depart else None, prompt_key=prompt,
                                           mode=mode, refresh_idle=refresh, presenting=not voice and refresh and not mode_only)
                if voice and status == "active":
                    current.voice_delivery = delivery
            if mode_only:
                self._add_timing(saved, current)
                return {"ok": True, "session": saved, "privacy_hold": saved["privacy_hold"]}
            if prompt == "elevator_offer":
                current.offer_delivery = delivery or object()
                current.offer_revision = self.state.motion_revision
            offered = current.offer_delivery if prompt == "elevator_offer" else None

        if plan is not None:
            return self._finish_kiosk_return(current, sess, plan, lang=lang, is_current=is_current)
        if prompt == "timed_out":
            self._clear_expired_screen()
            return {"ok": False, "error": "SESSION_NOT_ACTIVE", "detail": "本次陪护已超时结束"}
        if reason:
            saved, prompt = self._handoff_result(saved)
        if depart:
            self.robot.clear_head_screen_source("checkin")
            if is_current and not is_current():
                return {"ok": False, "error": "SESSION_CHANGED", "session": saved}
            nav = (self.robot.goto_poi("elevator", lang=lang, expected_revision=current.departure_revision)
                   if current.departure_revision else
                   {"ok": False, "error": "NAV_CHANGED", "detail": "陪护结束期间安全状态有变化，未派发带路"})
            prompt = "guide" if nav.get("ok") else "blocked"
            result = {"ok": bool(nav.get("ok")), "session": saved, "navigation": nav, "prompt": PROMPTS[prompt][lang],
                      "prompt_key": prompt, "privacy_hold": False}
            if not nav.get("ok"):
                result.update(error=nav.get("error"), detail=nav.get("detail"))
            if not voice and not self.state.proactive_muted:
                if after_release is not None:
                    spoken_prompt, spoken_lang = result["prompt"], lang

                    def _speak_after_guide() -> None:
                        self.robot.play_tts(spoken_prompt, lang=spoken_lang, is_interrupted=True)

                    after_release.append(_speak_after_guide)
                else:
                    self.robot.play_tts(result["prompt"], lang=lang, is_interrupted=True)
            return result
        result = self._present_checkin(saved, prompt, speak=not voice and status != "cancelled"
                                       and command not in ("quick", "stay"), delivery=offered)
        if result["ok"] and offered and voice and delivery is None:
            self.mark_checkin_offer_delivered(offered)
        return result
