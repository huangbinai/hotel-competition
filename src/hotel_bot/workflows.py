"""In-process workflow managers for hotel programs and Yike self check-in companion."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any
from uuid import uuid4

from .db import Database
from .robot.service import RobotService
from .state import AppState


logger = logging.getLogger(__name__)

CHECKIN_STEPS = ("welcome_kiosk", "scan_id", "face_verify", "take_card", "completed")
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


class WorkflowManager:
    """Runs hotel programs (with mutex + proactive mute) and check-in companion sessions."""

    def __init__(self, db: Database, robot: RobotService, state: AppState) -> None:
        self.db = db
        self.robot = robot
        self.state = state
        self._stop_event = threading.Event()
        self._prog_thread: threading.Thread | None = None
        self._lock = threading.Lock()

    # --- Programs ---

    def list_programs(self) -> list[dict[str, Any]]:
        return self.db.list_programs()

    def create_program(
        self,
        *,
        name: str,
        theme: str = "custom",
        description: str = "",
        items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        pid = f"prog_{uuid4().hex[:8]}"
        return self.db.upsert_program(
            program_id=pid,
            name=name.strip(),
            theme=theme.strip() or "custom",
            description=description.strip(),
            items=items,
        )

    def start_program(self, program_id: str) -> dict[str, Any]:
        program = self.db.get_program(program_id)
        if program is None:
            return {"ok": False, "error": "PROGRAM_NOT_FOUND"}
        if self.state.motion_paused:
            return {"ok": False, "error": "MOTION_PAUSED", "detail": self.state.motion_pause_reason or "看板已开启暂停运动"}

        with self._lock:
            if self._prog_thread is not None and self._prog_thread.is_alive():
                return {"ok": False, "error": "PROGRAM_ALREADY_RUNNING"}
            self._stop_event.clear()
            self.state.proactive_muted = True
            self.state.set_active_task({"kind": "program", "program_id": program_id, "name": program["name"]})
            t = threading.Thread(
                target=self._run_program_worker,
                args=(program,),
                name=f"hotel-prog-{program_id}",
                daemon=True,
            )
            self._prog_thread = t
            t.start()
        return {"ok": True, "program_id": program_id, "name": program["name"], "status": "started"}

    def _run_program_worker(self, program: dict[str, Any]) -> None:
        pid = program["program_id"]
        name = program["name"]
        final_status = "completed"
        detail = ""
        try:
            for item in program.get("items") or []:
                if self._stop_event.is_set() or self.state.motion_paused:
                    final_status = "stopped"
                    detail = "已停止或开启暂停运动"
                    break
                kind = str(item.get("type") or "")
                if kind == "head_screen" and item.get("asset_id"):
                    self.robot.play_head_screen(str(item["asset_id"]))
                elif kind == "speech" and item.get("text"):
                    self.robot.play_tts(str(item["text"]), lang="zh")
                elif kind in ("gesture", "dance") and item.get("gesture_id"):
                    res = self.robot.perform_gesture(str(item["gesture_id"]))
                    if not res.get("ok"):
                        final_status = "blocked"
                        detail = str(res.get("detail") or res.get("error") or "")
                        break
                wait_sec = float(item.get("duration_sec") or 0.5)
                if self._stop_event.wait(min(max(wait_sec, 0.05), 3.0)):
                    final_status = "stopped"
                    detail = "手动停止"
                    break
        except Exception as exc:
            logger.exception("program_run_failed id=%s", pid)
            final_status = "failed"
            detail = f"{type(exc).__name__}: {exc}"
        finally:
            self.state.proactive_muted = False
            self.state.set_active_task(None)
            self.db.record_program_run(pid, name, final_status, detail)
            self.state.publish_event(
                "program",
                "run_finished",
                {"program_id": pid, "name": name, "status": final_status, "detail": detail},
            )

    def stop_program(self) -> dict[str, Any]:
        self._stop_event.set()
        self.state.proactive_muted = False
        if self.state.active_task and self.state.active_task.get("kind") == "program":
            self.state.set_active_task(None)
        return {"ok": True, "stopped": True}

    def list_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.db.list_program_runs(limit=limit)

    # --- Check-in companion (Yike kiosk) ---

    def list_checkin_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.db.list_checkin_sessions(limit=limit)

    def start_checkin(self, guest_label: str = "贵宾", lang: str = "zh") -> dict[str, Any]:
        sid = f"chk_{uuid4().hex[:8]}"
        effective_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        session = self.db.upsert_checkin_session(
            session_id=sid,
            guest_label=guest_label.strip() or "贵宾",
            lang=effective_lang,
            step=CHECKIN_STEPS[0],
            status="active",
        )
        prompt = CHECKIN_PROMPTS[CHECKIN_STEPS[0]][effective_lang]
        self.robot.play_tts(prompt, lang=effective_lang)
        self.state.publish_event("checkin", "started", {"session_id": sid, "lang": effective_lang})
        return {"ok": True, "session": session, "prompt": prompt}

    def advance_checkin(self, session_id: str) -> dict[str, Any]:
        sess = self.db.get_checkin_session(session_id)
        if sess is None:
            return {"ok": False, "error": "SESSION_NOT_FOUND"}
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
        prompt = CHECKIN_PROMPTS[next_step].get(sess["lang"], CHECKIN_PROMPTS[next_step]["zh"])
        self.robot.play_tts(prompt, lang=sess["lang"])
        self.state.publish_event("checkin", "step_changed", {"session_id": session_id, "step": next_step, "status": status})
        return {"ok": True, "session": updated, "prompt": prompt}

    def handoff_checkin(self, session_id: str, reason: str = "需要前台人工协助") -> dict[str, Any]:
        sess = self.db.get_checkin_session(session_id)
        if sess is None:
            return {"ok": False, "error": "SESSION_NOT_FOUND"}
        updated = self.db.upsert_checkin_session(
            session_id=session_id,
            guest_label=sess["guest_label"],
            lang=sess["lang"],
            step=sess["step"],
            status="handoff",
            retries=int(sess["retries"]) + 1,
        )
        self.db.record_alert("WARN", "CHECKIN_HANDOFF", f"自助入住陪护转人工：{reason}")
        self.state.publish_event("checkin", "handoff", {"session_id": session_id, "reason": reason})
        return {"ok": True, "session": updated}

    def cancel_checkin(self, session_id: str) -> dict[str, Any]:
        sess = self.db.get_checkin_session(session_id)
        if sess is None:
            return {"ok": False, "error": "SESSION_NOT_FOUND"}
        updated = self.db.upsert_checkin_session(
            session_id=session_id,
            guest_label=sess["guest_label"],
            lang=sess["lang"],
            step=sess["step"],
            status="cancelled",
            retries=int(sess["retries"]),
        )
        self.state.publish_event("checkin", "cancelled", {"session_id": session_id})
        return {"ok": True, "session": updated}
