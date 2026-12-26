"""In-process workflow managers for hotel programs (with scheduler) and Yike check-in companion."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import re
import threading
import time
from typing import Any
from uuid import uuid4

from .db import Database
from .robot.service import DANCE_CATALOG, RobotService
from .state import AppState, TaskPriority, priority_label


logger = logging.getLogger(__name__)
CN_TZ = timezone(timedelta(hours=8))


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

VALID_PROGRAM_ITEM_TYPES = frozenset({"head_screen", "expression", "speech", "gesture", "dance", "countdown_photo"})
_DANCE_DURATIONS = {str(d["id"]): float(d["duration_sec"]) for d in DANCE_CATALOG}
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_ID_CARD_RE = re.compile(r"(?<!\d)\d{15}(?:\d{2}[0-9Xx])?(?!\d)")


def sanitize_guest_label(raw: str) -> str:
    """Mask accidental mobile/ID numbers in guest_label so PII never enters DB or logs."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return "宾客"
    cleaned = _ID_CARD_RE.sub("***", cleaned)
    cleaned = _PHONE_RE.sub("***", cleaned)
    return cleaned[:32] or "宾客"


def _parse_cron_field(expr: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for part in expr.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"empty cron token in {expr!r}")
        step = 1
        if "/" in token:
            base, step_raw = token.split("/", 1)
            step = int(step_raw)
            if step <= 0:
                raise ValueError(f"invalid cron step in {expr!r}")
        else:
            base = token
        if base == "*":
            start, end = low, high
        elif "-" in base:
            s_raw, e_raw = base.split("-", 1)
            start, end = int(s_raw), int(e_raw)
        else:
            start = end = int(base)
        if not (low <= start <= end <= high):
            raise ValueError(f"cron value out of range [{low}, {high}]: {expr!r}")
        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError(f"cron field matched nothing: {expr!r}")
    return values


def parse_cron_expression(cron_expr: str) -> tuple[set[int], set[int], set[int], set[int], set[int]]:
    """Parse standard 5-field cron expression: minute hour day-of-month month day-of-week (0=Sun or 7=Sun)."""
    fields = (cron_expr or "").strip().split()
    if len(fields) != 5:
        raise ValueError("cron_expr must have exactly 5 fields: min hour dom month dow")
    mins = _parse_cron_field(fields[0], 0, 59)
    hours = _parse_cron_field(fields[1], 0, 23)
    doms = _parse_cron_field(fields[2], 1, 31)
    months = _parse_cron_field(fields[3], 1, 12)
    raw_dows = _parse_cron_field(fields[4], 0, 7)
    dows = {0 if d == 7 else d for d in raw_dows}
    return mins, hours, doms, months, dows


def cron_matches(cron_expr: str, dt: datetime) -> bool:
    mins, hours, doms, months, dows = parse_cron_expression(cron_expr)
    # Python weekday(): Mon=0..Sun=6 -> cron dow: Sun=0, Mon=1..Sat=6
    cron_dow = (dt.weekday() + 1) % 7
    return (
        dt.minute in mins
        and dt.hour in hours
        and dt.day in doms
        and dt.month in months
        and cron_dow in dows
    )


def _parse_iso_dt(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CN_TZ)
    return dt


class WorkflowManager:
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
        self.db = db
        self.robot = robot
        self.state = state
        self.checkin_idle_timeout_sec = max(0.05, float(checkin_idle_timeout_sec))
        self._mock_max_step_sec = max(0.05, float(mock_max_step_sec))

        self._lock = threading.RLock()
        self._prog_thread: threading.Thread | None = None
        self._prog_stop_event: threading.Event | None = None
        self._prog_owner_id: str | None = None

        self._checkin_lock = threading.RLock()
        self._checkin_activity: dict[str, float] = {}
        self._checkin_owner_by_sid: dict[str, str] = {}

        self._sched_stop = threading.Event()
        self._sched_thread: threading.Thread | None = None

    # --- Scheduler lifecycle ---

    def start_scheduler(self, interval_sec: float = 1.0) -> None:
        with self._lock:
            if self._sched_thread is not None and self._sched_thread.is_alive():
                return
            self._sched_stop.clear()
            t = threading.Thread(
                target=self._scheduler_loop,
                args=(max(0.1, float(interval_sec)),),
                name="hotel-workflow-scheduler",
                daemon=True,
            )
            self._sched_thread = t
            t.start()

    def _scheduler_loop(self, interval_sec: float) -> None:
        while not self._sched_stop.wait(interval_sec):
            try:
                self.tick_schedules()
            except Exception:
                logger.exception("workflow_scheduler_tick_failed")

    def shutdown(self) -> None:
        self._sched_stop.set()
        self.stop_program()
        sched = self._sched_thread
        if sched is not None and sched.is_alive():
            sched.join(timeout=1.5)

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
        clean_name, validated_items = self._validate_program_fields(name, items)
        pid = f"prog_{uuid4().hex[:8]}"
        return self.db.upsert_program(
            program_id=pid,
            name=clean_name,
            theme=theme.strip() or "custom",
            description=description.strip(),
            items=validated_items,
        )

    def _validate_program_fields(
        self,
        name: str,
        items: list[dict[str, Any]],
    ) -> tuple[str, list[dict[str, Any]]]:
        clean_name = name.strip()
        if not clean_name:
            raise ValueError("节目名称不能为空")
        validated_items: list[dict[str, Any]] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise ValueError(f"第 {idx + 1} 项步骤格式无效")
            kind = str(item.get("type") or "").strip()
            if kind not in VALID_PROGRAM_ITEM_TYPES:
                raise ValueError(f"第 {idx + 1} 项步骤类型无效: {kind!r}")
            dur = float(item.get("duration_sec") or 0.5)
            if dur < 0:
                raise ValueError(f"第 {idx + 1} 项步骤时长不能为负")
            validated_items.append(dict(item))
        return clean_name, validated_items

    def update_program(
        self,
        program_id: str,
        *,
        name: str,
        theme: str = "custom",
        description: str = "",
        items: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        if self.db.get_program(program_id) is None:
            return None
        clean_name, validated_items = self._validate_program_fields(name, items)
        updated = self.db.upsert_program(
            program_id=program_id,
            name=clean_name,
            theme=theme.strip() or "custom",
            description=description.strip(),
            items=validated_items,
        )
        self.state.publish_event("program", "program_updated", {"program_id": program_id, "name": clean_name})
        return updated

    def delete_program(self, program_id: str) -> dict[str, Any]:
        if self.db.get_program(program_id) is None:
            return {"ok": False, "error": "PROGRAM_NOT_FOUND"}
        active = self.state.get_active_task()
        if active and active.get("kind") == "program" and active.get("program_id") == program_id:
            return {"ok": False, "error": "PROGRAM_RUNNING", "detail": "该节目正在演出，请先停止后再删除"}
        self.db.delete_program(program_id)
        self.state.publish_event("program", "program_deleted", {"program_id": program_id})
        return {"ok": True, "program_id": program_id}

    def _preempt_program(self, owner_id: str, reason: str) -> None:
        with self._lock:
            if self._prog_owner_id != owner_id:
                return
            stop_ev = self._prog_stop_event
        if stop_ev is not None:
            stop_ev.set()
        self.robot.abort_actions(reason=f"program_preempted:{reason}", include_tts=True)

    def start_program(self, program_id: str) -> dict[str, Any]:
        program = self.db.get_program(program_id)
        if program is None:
            return {"ok": False, "error": "PROGRAM_NOT_FOUND"}
        if self.state.motion_paused:
            return {
                "ok": False,
                "error": "MOTION_PAUSED",
                "detail": self.state.motion_pause_reason or "看板已开启暂停运动",
            }

        with self._lock:
            if self._prog_thread is not None and self._prog_thread.is_alive():
                return {"ok": False, "error": "PROGRAM_ALREADY_RUNNING", "detail": "已有节目正在演出"}

            items = list(program.get("items") or [])
            owner_id = f"program:{program_id}:{uuid4().hex[:8]}"
            stop_event = threading.Event()
            task_payload = {
                "kind": "program",
                "owner_id": owner_id,
                "program_id": program_id,
                "name": program["name"],
                "step_index": 0,
                "step_number": 0,
                "total_steps": len(items),
                "step_type": "",
                "step_label": "",
                "progress_pct": 0,
                "status": "starting",
            }
            acquired, blocking = self.state.acquire_task(
                task_payload,
                TaskPriority.PROGRAM,
                owner_id=owner_id,
                on_preempt=lambda reason: self._preempt_program(owner_id, reason),
                reason=f"program_started:{program_id}",
            )
            if not acquired:
                b_prio = int((blocking or {}).get("priority") or int(TaskPriority.PROGRAM))
                return {
                    "ok": False,
                    "error": "TASK_BUSY",
                    "detail": f"当前正在执行更高或同级任务（{priority_label(b_prio)}）",
                    "blocking_task": blocking,
                }

            self.state.set_program_muted(True)
            self._prog_stop_event = stop_event
            self._prog_owner_id = owner_id
            t = threading.Thread(
                target=self._run_program_worker,
                args=(program, owner_id, stop_event),
                name=f"hotel-prog-{program_id}",
                daemon=True,
            )
            self._prog_thread = t
            t.start()

        return {
            "ok": True,
            "program_id": program_id,
            "owner_id": owner_id,
            "name": program["name"],
            "total_steps": len(items),
            "status": "started",
        }

    def _effective_step_duration(self, item: dict[str, Any]) -> float:
        raw = item.get("duration_sec")
        kind = str(item.get("type") or "")
        gid = str(item.get("gesture_id") or "")
        if self.state.mock:
            val = float(raw) if raw is not None else 0.25
            return min(max(val, 0.02), self._mock_max_step_sec)
        # Real HDU mode: respect real dance durations when item duration_sec is unset or stubbed.
        if kind == "dance" and gid in _DANCE_DURATIONS and (raw is None or float(raw) <= 2.0):
            return _DANCE_DURATIONS[gid]
        val = float(raw) if raw is not None else 1.0
        return min(max(val, 0.1), 75.0)

    def _run_program_worker(
        self,
        program: dict[str, Any],
        owner_id: str,
        stop_event: threading.Event,
    ) -> None:
        pid = program["program_id"]
        name = program["name"]
        items = list(program.get("items") or [])
        total = len(items)
        final_status = "completed"
        detail = ""
        try:
            for idx, item in enumerate(items):
                if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
                    final_status = "stopped"
                    detail = "已停止或开启暂停运动"
                    break
                kind = str(item.get("type") or "")
                label = str(item.get("label") or kind or f"步骤 {idx + 1}")
                progress_pct = round((idx / max(1, total)) * 100)
                self.state.update_active_task(
                    owner_id,
                    {
                        "step_index": idx,
                        "step_number": idx + 1,
                        "total_steps": total,
                        "step_type": kind,
                        "step_label": label,
                        "progress_pct": progress_pct,
                        "status": "running",
                    },
                    emit_event=True,
                )
                self.state.publish_event(
                    "program",
                    "step_started",
                    {
                        "program_id": pid,
                        "name": name,
                        "step_index": idx,
                        "step_number": idx + 1,
                        "total_steps": total,
                        "step_type": kind,
                        "step_label": label,
                    },
                )

                params = item.get("params") if isinstance(item.get("params"), dict) else {}
                asset_id = item.get("asset_id") or params.get("asset_id") or params.get("expression_id")
                speech_text = item.get("text") or params.get("text")
                gesture_id = item.get("gesture_id") or params.get("gesture_id") or params.get("action_id") or params.get("dance_id")

                if kind in ("head_screen", "expression") and asset_id:
                    self.robot.play_head_screen(
                        str(asset_id),
                        layer=_screen_layer("PROGRAM", 1),
                        source="program",
                    )
                elif kind == "countdown_photo":
                    self.robot.play_head_screen(
                        str(asset_id or "hotel_photo_countdown_321"),
                        repeat=1,
                        layer=_screen_layer("PROGRAM", 1),
                        source="program",
                    )
                    if speech_text:
                        self.robot.play_tts(
                            str(speech_text),
                            lang=str(item.get("lang") or params.get("lang") or "zh"),
                            is_interrupted=True,
                        )
                elif kind == "speech" and speech_text:
                    self.robot.play_tts(
                        str(speech_text),
                        lang=str(item.get("lang") or params.get("lang") or "zh"),
                        is_interrupted=True,
                    )
                elif kind in ("gesture", "dance") and gesture_id:
                    res = self.robot.perform_gesture(
                        str(gesture_id),
                        priority=TaskPriority.PROGRAM,
                        owner_id=owner_id,
                    )
                    if not res.get("ok"):
                        final_status = "blocked"
                        detail = str(res.get("detail") or res.get("error") or "")
                        break

                wait_sec = self._effective_step_duration(item)
                if stop_event.wait(wait_sec):
                    final_status = "stopped"
                    detail = "手动停止"
                    break
            else:
                self.state.update_active_task(
                    owner_id,
                    {"progress_pct": 100, "status": "completed"},
                    emit_event=False,
                )
        except Exception as exc:
            logger.exception("program_run_failed id=%s", pid)
            final_status = "failed"
            detail = f"{type(exc).__name__}: {exc}"
        finally:
            if final_status in ("stopped", "failed"):
                self.robot.abort_actions(reason=f"program_{final_status}", include_tts=True)
            self.state.set_program_muted(False)
            self.state.release_task(owner_id)
            with self._lock:
                if self._prog_owner_id == owner_id:
                    self._prog_owner_id = None
                    self._prog_stop_event = None
                    self._prog_thread = None
            try:
                self.robot.clear_head_screen_source("program")
            except Exception:
                pass
            self.db.record_program_run(pid, name, final_status, detail)
            self.state.publish_event(
                "program",
                "run_finished",
                {"program_id": pid, "name": name, "status": final_status, "detail": detail},
            )

    def stop_program(self) -> dict[str, Any]:
        with self._lock:
            stop_ev = self._prog_stop_event
            thread = self._prog_thread
            owner_id = self._prog_owner_id
        was_running = bool(thread is not None and thread.is_alive())
        if stop_ev is not None:
            stop_ev.set()
        if was_running or owner_id is not None:
            self.robot.abort_actions(reason="program_stopped", include_tts=True)
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.5)
        self.state.set_program_muted(False)
        if owner_id is not None:
            self.state.release_task(owner_id)
        return {"ok": True, "stopped": True, "was_running": was_running}

    def list_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.db.list_program_runs(limit=limit)

    # --- Program schedules (one-shot & cron) ---

    def schedule_program(
        self,
        *,
        program_id: str,
        run_at: str | None = None,
        delay_sec: float | None = None,
        cron_expr: str | None = None,
    ) -> dict[str, Any]:
        program = self.db.get_program(program_id)
        if program is None:
            return {"ok": False, "error": "PROGRAM_NOT_FOUND"}
        has_oneshot = bool(run_at) or (delay_sec is not None)
        has_cron = bool(cron_expr and cron_expr.strip())
        if has_oneshot == has_cron:
            return {"ok": False, "error": "INVALID_SCHEDULE", "detail": "请指定一次性时间(run_at/delay_sec)或5段cron_expr之一"}

        eff_run_at: str | None = None
        eff_cron: str | None = None
        if has_cron:
            eff_cron = cron_expr.strip()  # type: ignore[union-attr]
            try:
                parse_cron_expression(eff_cron)
            except ValueError as exc:
                return {"ok": False, "error": "INVALID_CRON", "detail": str(exc)}
            sched_type = "cron"
        else:
            sched_type = "once"
            if run_at:
                try:
                    dt = _parse_iso_dt(run_at)
                except ValueError as exc:
                    return {"ok": False, "error": "INVALID_RUN_AT", "detail": str(exc)}
                eff_run_at = dt.isoformat(timespec="seconds")
            else:
                delay = float(delay_sec or 0.0)
                if delay < 0:
                    return {"ok": False, "error": "INVALID_DELAY", "detail": "delay_sec 不能为负"}
                eff_run_at = (datetime.now(CN_TZ) + timedelta(seconds=delay)).isoformat(timespec="seconds")

        sid = f"sched_{uuid4().hex[:8]}"
        record = self.db.upsert_program_schedule(
            schedule_id=sid,
            program_id=program_id,
            schedule_type=sched_type,
            run_at=eff_run_at,
            cron_expr=eff_cron,
            enabled=True,
        )
        self.state.publish_event("program", "schedule_created", {"schedule": record})
        return {"ok": True, "schedule": record}

    def list_schedules(self) -> list[dict[str, Any]]:
        return self.db.list_program_schedules()

    def delete_schedule(self, schedule_id: str) -> dict[str, Any]:
        removed = self.db.delete_program_schedule(schedule_id)
        if not removed:
            return {"ok": False, "error": "SCHEDULE_NOT_FOUND"}
        self.state.publish_event("program", "schedule_deleted", {"schedule_id": schedule_id})
        return {"ok": True, "schedule_id": schedule_id}

    def tick_schedules(self, now: datetime | None = None) -> list[dict[str, Any]]:
        """Evaluate due one-shot and cron program schedules plus check-in timeouts."""
        current = now or datetime.now(CN_TZ)
        if current.tzinfo is None:
            current = current.replace(tzinfo=CN_TZ)
        current_iso = current.isoformat(timespec="seconds")
        current_minute = current.strftime("%Y-%m-%dT%H:%M")

        self.check_checkin_timeouts()

        fired: list[dict[str, Any]] = []
        for sched in self.db.list_program_schedules():
            if not sched.get("enabled"):
                continue
            sid = sched["schedule_id"]
            pid = sched["program_id"]
            stype = sched["schedule_type"]
            should_fire = False
            disable_after = False
            if stype == "once" and sched.get("run_at"):
                try:
                    due_dt = _parse_iso_dt(str(sched["run_at"]))
                except ValueError:
                    continue
                if current >= due_dt and not sched.get("last_fired_at"):
                    should_fire = True
                    disable_after = True
            elif stype == "cron" and sched.get("cron_expr"):
                last_fired = str(sched.get("last_fired_at") or "")
                if last_fired.startswith(current_minute):
                    continue
                try:
                    if cron_matches(str(sched["cron_expr"]), current):
                        should_fire = True
                except ValueError:
                    continue

            if should_fire:
                self.db.mark_schedule_fired(sid, current_iso, disable=disable_after)
                res = self.start_program(pid)
                fired.append({"schedule_id": sid, "program_id": pid, "result": res})
                self.state.publish_event(
                    "program",
                    "schedule_triggered",
                    {"schedule_id": sid, "program_id": pid, "ok": bool(res.get("ok")), "error": res.get("error")},
                )
        return fired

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
