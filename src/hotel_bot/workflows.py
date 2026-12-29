"""In-process workflow managers for hotel programs (with scheduler) and Yike check-in companion."""

from __future__ import annotations

from datetime import datetime
import logging
import threading
import time
from typing import Any
from uuid import uuid4

from .db import Database, now_iso
from .guest_labels import sanitize_guest_label
from .robot.service import RobotService
from .programs.manager import ProgramManager
from .programs.schedules import cron_matches, parse_cron_expression
from .state import AppState, TaskPriority, priority_label


logger = logging.getLogger(__name__)


def _screen_layer(name: str, fallback: int) -> int:
    try:
        from .robot.head_screen import HeadScreenPriority
        return int(getattr(HeadScreenPriority, name))
    except ImportError:
        return fallback

CHECKIN_STEPS = ("welcome_kiosk", "scan_id", "face_verify", "take_card", "completed")
CHECKIN_HEAD_SCREEN: dict[str, str] = {
    "welcome_kiosk": "hotel_expr_welcome",
    "scan_id": "hotel_expr_guiding",
    "face_verify": "hotel_expr_listening",  # Strict zero-motion privacy hold
    "take_card": "hotel_expr_smile",
    "completed": "hotel_expr_happy",
}
CHECKIN_PROMPTS: dict[str, dict[str, str]] = {
    "welcome_kiosk": {
        "zh": "已来到自助入住机旁，请在屏幕点击“有预订入住”。",
        "en": "We are at the self check-in kiosk. Please tap Check-in on the screen.",
        "ja": "セルフチェックイン機に到着しました。画面のチェックインを押してください。",
        "ko": "셀프 체크인 기기에 도착했습니다. 화면에서 체크인을 눌러 주세요.",
    },
    "scan_id": {
        "zh": "请将身份证平放在感应区读取，如多次失败请点击人工转接。",
        "en": "Please place your ID card flat on the reader.",
        "ja": "身分証を読み取り部に平らに置いてください。",
        "ko": "신분증을 리더기에 평평하게 올려 주세요.",
    },
    "face_verify": {
        "zh": "请正对摄像头完成实名核验，我会原地静候并保护您的隐私。",
        "en": "Please look at the camera for verification. I will wait quietly for your privacy.",
        "ja": "カメラをご覧になり本人確認をお済ませください。",
        "ko": "카메라를 바라보며 본인 확인을 진행해 주세요.",
    },
    "take_card": {
        "zh": "核验完成，请在出卡口取走房卡，祝您入住愉快！",
        "en": "Verification complete. Please collect your room key card. Enjoy your stay!",
        "ja": "確認が完了しました。カードをお受け取りください。ごゆっくりお過ごしください。",
        "ko": "확인이 완료되었습니다. 객실 키를 수령해 주세요. 즐거운 투숙 되세요.",
    },
    "completed": {
        "zh": "自助入住陪护已完成，有需要随时叫我。",
        "en": "Self check-in assistance is complete. Let me know if you need anything.",
        "ja": "セルフチェックインのご案内が完了しました。",
        "ko": "셀프 체크인 안내가 완료되었습니다.",
    },
}
CHECKIN_TIMEOUT_PROMPTS: dict[str, str] = {
    "zh": "自助入住陪护已超时自动结束，如需继续办理或人工协助，请随时联系一楼前台。",
    "en": "Self check-in assistance has timed out. Please contact the first-floor front desk anytime if you need help.",
    "ja": "セルフチェックイン案内はタイムアウトにより終了いたしました。必要な際は1階フロントへお声がけください。",
    "ko": "셀프 체크인 안내가 시간 초과로 종료되었습니다. 도움이 필요하시면 1층 프런트에 문의해 주세요.",
}

class WorkflowManager(ProgramManager):
    """Runs hotel programs (priority mutex + scheduler + clean abort) and check-in companion sessions."""

    def __init__(
        self,
        db: Database,
        robot: RobotService,
        state: AppState,
        *,
        checkin_idle_timeout_sec: float = 120.0,
        mock_max_step_sec: float = 1.5,
    ) -> None:
        super().__init__(db, robot, state, mock_max_step_sec=mock_max_step_sec)
        self.checkin_idle_timeout_sec = max(0.05, float(checkin_idle_timeout_sec))

        self._checkin_lock = threading.RLock()
        self._checkin_activity: dict[str, float] = {}
        self._checkin_owner_by_sid: dict[str, str] = {}

        self._sched_stop = threading.Event()
        self._sched_thread: threading.Thread | None = None
        self._last_tick_at: str | None = None
        self._sched_interval_sec: float = 1.0

    # --- Scheduler lifecycle ---

    def start_scheduler(self, interval_sec: float = 1.0) -> None:
        with self._lock:
            if self._sched_thread is not None and self._sched_thread.is_alive():
                return
            self._sched_interval_sec = max(0.1, float(interval_sec))
            self._sched_stop.clear()
            t = threading.Thread(
                target=self._scheduler_loop,
                args=(self._sched_interval_sec,),
                name="hotel-workflow-scheduler",
                daemon=True,
            )
            self._sched_thread = t
            t.start()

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
        self._sched_stop.set()
        sched = self._sched_thread
        if sched is not None and sched.is_alive():
            sched.join(timeout=1.5)
        self.shutdown_programs()

    def tick_schedules(self, now: datetime | None = None) -> list[dict[str, Any]]:
        self.check_checkin_timeouts()
        return super().tick_schedules(now)

    # --- Check-in companion (Yike kiosk) ---

    def _preempt_checkin(self, session_id: str, reason: str) -> None:
        with self._checkin_lock:
            self._checkin_activity.pop(session_id, None)
            self._checkin_owner_by_sid.pop(session_id, None)
        sess = self.db.get_checkin_session(session_id)
        if sess is not None and sess.get("status") == "active":
            self.db.upsert_checkin_session(
                session_id=session_id,
                guest_label=sess["guest_label"],
                lang=sess["lang"],
                step=sess["step"],
                status="cancelled",
                retries=int(sess["retries"]),
            )
            self.state.publish_event("checkin", "preempted", {"session_id": session_id, "reason": reason})
        try:
            self.robot.clear_head_screen_source("checkin")
        except Exception:
            pass

    def check_checkin_timeouts(self, *, now_mono: float | None = None) -> list[str]:
        """Auto-close active check-in sessions that exceeded idle timeout."""
        now = time.monotonic() if now_mono is None else float(now_mono)
        expired_sids: list[str] = []
        with self._checkin_lock:
            for sid, last_ts in list(self._checkin_activity.items()):
                if (now - last_ts) >= self.checkin_idle_timeout_sec:
                    expired_sids.append(sid)
                    self._checkin_activity.pop(sid, None)
                    owner_id = self._checkin_owner_by_sid.pop(sid, None)
                    if owner_id:
                        self.state.release_task(owner_id)
        timed_out: list[str] = []
        for sid in expired_sids:
            sess = self.db.get_checkin_session(sid)
            if sess is None or sess.get("status") != "active":
                continue
            self.db.upsert_checkin_session(
                session_id=sid,
                guest_label=sess["guest_label"],
                lang=sess["lang"],
                step=sess["step"],
                status="timed_out",
                retries=int(sess["retries"]),
            )
            timed_out.append(sid)
            if not self.state.proactive_muted:
                prompt = CHECKIN_TIMEOUT_PROMPTS.get(sess["lang"], CHECKIN_TIMEOUT_PROMPTS["zh"])
                self.robot.play_tts(prompt, lang=sess["lang"], is_interrupted=True)
            try:
                self.robot.clear_head_screen_source("checkin")
            except Exception:
                pass
            self.state.publish_event("checkin", "timed_out", {"session_id": sid, "step": sess["step"]})
        return timed_out

    def list_checkin_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        self.check_checkin_timeouts()
        return self.db.list_checkin_sessions(limit=limit)

    def start_checkin(self, guest_label: str = "宾客", lang: str = "zh") -> dict[str, Any]:
        self.check_checkin_timeouts()
        sid = f"chk_{uuid4().hex[:8]}"
        effective_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        safe_label = sanitize_guest_label(guest_label)
        owner_id = f"checkin:{sid}"

        acquired, blocking = self.state.acquire_task(
            {
                "kind": "checkin",
                "owner_id": owner_id,
                "session_id": sid,
                "step": CHECKIN_STEPS[0],
                "lang": effective_lang,
            },
            TaskPriority.CHECKIN,
            owner_id=owner_id,
            on_preempt=lambda reason: self._preempt_checkin(sid, reason),
            reason=f"checkin_started:{sid}",
        )
        if not acquired:
            b_prio = int((blocking or {}).get("priority") or int(TaskPriority.CHECKIN))
            return {
                "ok": False,
                "error": "TASK_BUSY",
                "detail": f"当前正在执行更高或同级任务（{priority_label(b_prio)}）",
                "blocking_task": blocking,
            }

        session = self.db.upsert_checkin_session(
            session_id=sid,
            guest_label=safe_label,
            lang=effective_lang,
            step=CHECKIN_STEPS[0],
            status="active",
        )
        with self._checkin_lock:
            self._checkin_activity[sid] = time.monotonic()
            self._checkin_owner_by_sid[sid] = owner_id

        try:
            self.robot.play_head_screen(
                CHECKIN_HEAD_SCREEN[CHECKIN_STEPS[0]],
                layer=_screen_layer("WORKFLOW", 2),
                source="checkin",
            )
        except Exception:
            pass
        prompt = CHECKIN_PROMPTS[CHECKIN_STEPS[0]][effective_lang]
        self.robot.play_tts(prompt, lang=effective_lang, is_interrupted=True)
        self.state.publish_event("checkin", "started", {"session_id": sid, "lang": effective_lang})
        return {"ok": True, "session": session, "prompt": prompt}

    def advance_checkin(self, session_id: str) -> dict[str, Any]:
        self.check_checkin_timeouts()
        sess = self.db.get_checkin_session(session_id)
        if sess is None:
            return {"ok": False, "error": "SESSION_NOT_FOUND"}
        if sess.get("status") != "active":
            return {
                "ok": False,
                "error": "SESSION_NOT_ACTIVE",
                "detail": f"当前陪护会话状态为 {sess.get('status')}，无法继续推进",
                "session": sess,
            }
        cur_step = sess["step"]
        idx = CHECKIN_STEPS.index(cur_step) if cur_step in CHECKIN_STEPS else 0
        next_idx = min(idx + 1, len(CHECKIN_STEPS) - 1)
        next_step = CHECKIN_STEPS[next_idx]
        status = "completed" if next_step == "completed" else "active"
        updated = self.db.upsert_checkin_session(
            session_id=session_id,
            guest_label=sess["guest_label"],
            lang=sess["lang"],
            step=next_step,
            status=status,
            retries=int(sess["retries"]),
        )
        with self._checkin_lock:
            owner_id = self._checkin_owner_by_sid.get(session_id)
            if status == "completed":
                self._checkin_activity.pop(session_id, None)
                self._checkin_owner_by_sid.pop(session_id, None)
            else:
                self._checkin_activity[session_id] = time.monotonic()

        if status == "completed":
            if owner_id:
                self.state.release_task(owner_id)
        elif owner_id:
            self.state.update_active_task(owner_id, {"step": next_step}, emit_event=True)

        # Privacy rule: face_verify enforces strict zero-motion hold (head-screen + quiet TTS only).
        screen_asset = CHECKIN_HEAD_SCREEN.get(next_step)
        if screen_asset:
            try:
                self.robot.play_head_screen(
                    screen_asset,
                    layer=_screen_layer("WORKFLOW", 2),
                    source="checkin",
                    ttl_sec=6.0 if next_step == "completed" else None,
                )
            except Exception:
                pass
        prompt = CHECKIN_PROMPTS[next_step].get(sess["lang"], CHECKIN_PROMPTS[next_step]["zh"])
        self.robot.play_tts(prompt, lang=sess["lang"], is_interrupted=True)
        self.state.publish_event(
            "checkin",
            "step_changed",
            {"session_id": session_id, "step": next_step, "status": status, "privacy_hold": next_step == "face_verify"},
        )
        return {"ok": True, "session": updated, "prompt": prompt, "privacy_hold": next_step == "face_verify"}

    def handoff_checkin(self, session_id: str, reason: str = "需要前台人工协助") -> dict[str, Any]:
        sess = self.db.get_checkin_session(session_id)
        if sess is None:
            return {"ok": False, "error": "SESSION_NOT_FOUND"}
        if sess.get("status") != "active":
            return {"ok": False, "error": "SESSION_NOT_ACTIVE", "session": sess}
        updated = self.db.upsert_checkin_session(
            session_id=session_id,
            guest_label=sess["guest_label"],
            lang=sess["lang"],
            step=sess["step"],
            status="handoff",
            retries=int(sess["retries"]) + 1,
        )
        with self._checkin_lock:
            self._checkin_activity.pop(session_id, None)
            owner_id = self._checkin_owner_by_sid.pop(session_id, None)
        if owner_id:
            self.state.release_task(owner_id)
        try:
            self.robot.play_head_screen(
                "hotel_expr_apology",
                layer=_screen_layer("WORKFLOW", 2),
                source="checkin",
                ttl_sec=10.0,
            )
        except Exception:
            pass
        self.db.record_alert("WARN", "CHECKIN_HANDOFF", f"自助入住陪护转人工：{reason}")
        self.state.publish_event("checkin", "handoff", {"session_id": session_id, "reason": reason})
        return {"ok": True, "session": updated}

    def cancel_checkin(self, session_id: str) -> dict[str, Any]:
        sess = self.db.get_checkin_session(session_id)
        if sess is None:
            return {"ok": False, "error": "SESSION_NOT_FOUND"}
        if sess.get("status") != "active":
            return {"ok": False, "error": "SESSION_NOT_ACTIVE", "session": sess}
        updated = self.db.upsert_checkin_session(
            session_id=session_id,
            guest_label=sess["guest_label"],
            lang=sess["lang"],
            step=sess["step"],
            status="cancelled",
            retries=int(sess["retries"]),
        )
        with self._checkin_lock:
            self._checkin_activity.pop(session_id, None)
            owner_id = self._checkin_owner_by_sid.pop(session_id, None)
        if owner_id:
            self.state.release_task(owner_id)
        try:
            self.robot.clear_head_screen_source("checkin")
        except Exception:
            pass
        self.state.publish_event("checkin", "cancelled", {"session_id": session_id})
        return {"ok": True, "session": updated}
