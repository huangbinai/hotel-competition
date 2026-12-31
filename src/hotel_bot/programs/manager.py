"""Application-layer ownership for programs, schedules and operator commands."""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
import threading
import time
from typing import Any
from uuid import uuid4

from ..db import Database
from ..robot.backend import RobotBackendError
from ..robot.service import RobotService
from ..state import AppState
from .plan import compile_plan, compile_record, number, safe_text
from .composer import Resources
from .preflight import inspect_program
from .runner import ProgramRun
from .schedules import _parse_iso_dt, hotel_time, next_time, overlaps, parse_cron_expression, repeats_too_soon, stamp


logger = logging.getLogger(__name__)
GRACE_SEC = 60
SUPERVISION_WINDOW_SEC = 600


def denied(code: str, detail: str) -> dict[str, Any]:
    return {"ok": False, "error": code, "detail": detail}


def reserved_seconds(plan: dict[str, Any], fallback: bool, buffer_sec: int) -> float:
    length = plan.get("duration_sec", 0)
    if fallback and plan.get("has_motion"):
        length = plan.get("fallback_duration_sec", length)
    return round(length + buffer_sec, 2)


class ProgramManager:
    def __init__(self, db: Database, robot: RobotService, state: AppState, *, mock_max_step_sec: float) -> None:
        self.db, self.robot, self.state = db, robot, state
        self._mock_max_step_sec = max(0.05, float(mock_max_step_sec))
        self._lock = threading.RLock()
        self._run: ProgramRun | None = None
        self._closing = False
        self._supervision: dict[str, tuple[str, int]] = {}
        self._reviews: dict[str, tuple[str, int, float]] = {}
        self._deferred_schedules: dict[str, str] = {}

    @staticmethod
    def _display(record: dict[str, Any]) -> dict[str, Any]:
        try:
            plan = compile_record(record)
            plan["archived"] = bool(record.get("archived", 0))
            return plan
        except ValueError as exc:
            # Never expose arbitrary legacy JSON or unvalidated guest data to the editor.
            try:
                name = safe_text(record["name"], "节目名称", 80, required=True)
            except ValueError:
                name = "待修复的旧节目"
            return {
                **{k: record[k] for k in ("program_id", "revision", "is_template", "review_state", "updated_at")},
                "archived": bool(record.get("archived", 0)),
                "name": name, "theme": "custom", "description": "", "invalid": str(exc),
                "duration_sec": 0, "has_wait": False, "has_motion": False, "items": [],
            }

    def list_programs(self) -> list[dict[str, Any]]:
        return [self._display(row) for row in self.db.list_programs()]

    def store_generated(self, plan: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            record = self._save(f"prog_{uuid4().hex[:12]}", plan, review_state="pending")
        self.state.publish_event("program", "program_generated", {"program_id": record["program_id"]})
        return record

    def update_generated_draft(self, program_id: str, *, revision: int, plan: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            current = self.db.get_program(program_id)
            if not current:
                raise ValueError("找不到该节目草稿")
            if current["revision"] != revision or current["review_state"] != "pending":
                raise ValueError("草稿已变更或已确认，请刷新后重试")
            record = self._save(program_id, plan, is_template=False, review_state="pending")
        self.state.publish_event("program", "program_refined", {"program_id": program_id, "revision": record["revision"]})
        return record

    def _copies_unreviewed(self, plan: dict[str, Any]) -> bool:
        def content(items: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
            # Grouping, titles and regenerated display estimates must not
            # turn a pending copy into an independently approved program.
            parts = []
            for step in items:
                layers = step.get("layers") if step.get("type") == "parallel" else [step]
                if not isinstance(layers, list) or not all(isinstance(s, dict) for s in layers):
                    return None
                for layer in layers:
                    # Old pending drafts have no wait metadata. A change of
                    # operator role must not turn an unreviewed copy into a manual show.
                    if layer.get("type") == "wait":
                        parts.append({"type": "wait"})
                    else:
                        parts.append({k: v for k, v in layer.items()
                                      if k not in ("label", "speech_sec", "motion_sec", "estimated_sec", "prompt_sec",
                                                   "handoff_role")})
            return parts
        target = content(plan["items"])
        return any(row["review_state"] == "pending" and isinstance(row.get("items"), list)
                   and all(isinstance(step, dict) for step in row["items"]) and content(row["items"]) == target
                   for row in self.db.list_programs())

    def preview_review(self, program_id: str, revision: int) -> dict[str, Any]:
        with self._lock:
            record = self.db.get_program(program_id)
            if not record or record["revision"] != revision or record["review_state"] != "pending":
                return denied("STALE_REVIEW", "草稿已变更，请重新打开待确认的版本")
            plan = compile_record(record)
            now = time.monotonic()
            self._reviews = {k: row for k, row in self._reviews.items() if row[2] > now}
            if len(self._reviews) >= 64:
                self._reviews.pop(next(iter(self._reviews)))
            token = uuid4().hex
            self._reviews[token] = (program_id, revision, now + 900)
            return {"ok": True, "program": plan, "preview_id": token, "static_items": plan["static_items"]}

    def confirm_review(self, program_id: str, *, revision: int, preview_id: str, confirmed: bool) -> dict[str, Any]:
        if confirmed is not True:
            return denied("REVIEW_REQUIRED", "请人工检查每个环节后再确认")
        with self._lock:
            review = self._reviews.pop(preview_id, None)
            record = self.db.get_program(program_id)
            if (not review or review[:2] != (program_id, revision) or review[2] <= time.monotonic()
                    or not record or record["revision"] != revision or record["review_state"] != "pending"):
                return denied("STALE_REVIEW", "预览已过期或节目已变更，请重新预览")
            plan = compile_record(record)
        # Hardware inventory reads cannot hold up a stop or a concurrent edit.
        try:
            Resources.for_robot(self.robot).check(plan)
        except RobotBackendError:
            logger.exception("review_inventory_failed id=%s", program_id)
            return denied("INVENTORY_UNAVAILABLE", "无法核对设备素材，请检查连接后重新预览")
        except ValueError as exc:
            return denied("ASSET_UNAVAILABLE", str(exc))
        with self._lock:
            current = self.db.get_program(program_id)
            if not current or current["revision"] != revision or current["review_state"] != "pending":
                return denied("STALE_REVIEW", "节目已变更，请重新预览")
            approved = self._save(program_id, plan, is_template=record["is_template"], review_state="approved")
        self.state.publish_event("program", "program_approved", {"program_id": program_id, "revision": approved["revision"]})
        return {"ok": True, "program": approved}

    def _save(
        self, pid: str, plan: dict[str, Any], *, is_template: bool = False, review_state: str = "manual",
    ) -> dict[str, Any]:
        record = self.db.upsert_program(
            program_id=pid, name=plan["name"], theme=plan["theme"], description=plan["description"],
            items=plan["items"], is_template=is_template, review_state=review_state,
        )
        return compile_record(record)

    def create_program(
        self, *, name: str, items: list[dict[str, Any]], theme: str = "custom", description: str = "",
        is_template: bool = False, revision: int | None = None,
    ) -> dict[str, Any]:
        plan = compile_plan(name, items, theme, description, native=self.robot.library.available())
        with self._lock:
            review = "pending" if self._copies_unreviewed(plan) else "manual"
            if review == "pending" and is_template:
                raise ValueError("未确认的 AI 草稿不可另存为模板")
            record = self._save(f"prog_{uuid4().hex[:12]}", plan, is_template=is_template, review_state=review)
        self.state.publish_event("program", "program_created", {"program_id": record["program_id"]})
        return record

    def update_program(
        self, program_id: str, *, name: str, items: list[dict[str, Any]], theme: str = "custom",
        description: str = "", is_template: bool = False, revision: int | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            old = self.db.get_program(program_id)
            if not old:
                return None
            if revision is not None and old["revision"] != revision:
                raise ValueError("节目已被其他操作员修改，请重新打开后再保存")
            if self._run and self._run.thread.is_alive() and self._run.pid == program_id:
                raise ValueError("演出进行中，请复制为副本或结束后编辑")
            if self._scheduled(program_id):
                raise ValueError("此节目有待执行排期，请先取消排期或另存副本")
            plan = compile_plan(name, items, theme, description, native=self.robot.library.available())
            review = "pending" if old["review_state"] != "manual" or self._copies_unreviewed(plan) else "manual"
            if review == "pending" and (is_template or revision != old["revision"]):
                raise ValueError("AI 节目须在当前版本中编辑并重新预览确认")
            record = self._save(program_id, plan, is_template=is_template, review_state=review)
        self.state.publish_event("program", "program_updated", {"program_id": program_id})
        return record

    def _scheduled(self, pid: str) -> bool:
        return any(s["enabled"] and s["program_id"] == pid for s in self.db.list_program_schedules())

    def delete_program(self, program_id: str, *, revision: int | None = None) -> dict[str, Any]:
        with self._lock:
            if revision is not None:
                current = self.db.get_program(program_id)
                if current and current["revision"] != revision:
                    return denied("STALE_PROGRAM", "节目已被修改，请刷新后重新核对再删除")
            if self._run and self._run.thread.is_alive() and self._run.pid == program_id:
                return denied("PROGRAM_RUNNING", "该节目正在演出，请先停止后再删除")
            if self._scheduled(program_id):
                return denied("PROGRAM_SCHEDULED", "请先取消此节目的待执行排期")
            if not self.db.delete_program(program_id):
                return denied("PROGRAM_NOT_FOUND", "节目不存在")
        self.state.publish_event("program", "program_deleted", {"program_id": program_id})
        return {"ok": True, "program_id": program_id}

    def archive_program(self, program_id: str, *, archived: bool, revision: int | None = None) -> dict[str, Any]:
        with self._lock:
            current = self.db.get_program(program_id)
            if not current:
                return denied("PROGRAM_NOT_FOUND", "节目不存在")
            if revision is not None and current["revision"] != revision:
                return denied("STALE_PROGRAM", "节目已被修改，请刷新后重试")
            if archived:
                if self._run and self._run.thread.is_alive() and self._run.pid == program_id:
                    return denied("PROGRAM_RUNNING", "该节目正在演出，请先停止后再归档")
                if self._scheduled(program_id):
                    return denied("PROGRAM_SCHEDULED", "请先取消此节目的待执行排期再归档")
            updated = self.db.set_program_archived(program_id, archived)
            if not updated:
                return denied("PROGRAM_NOT_FOUND", "节目不存在")
        self.state.publish_event("program", "program_updated", {"program_id": program_id, "archived": archived})
        return {"ok": True, "program": self._display(updated)}

    def restore_default_programs(self) -> dict[str, Any]:
        with self._lock:
            restored = self.db.restore_seed_programs()
        if restored:
            self.state.publish_event("program", "program_created", {"restored": restored})
        return {"ok": True, "restored": restored, "programs": self.list_programs()}

    def _playable(self, pid: str) -> dict[str, Any]:
        record = self.db.get_program(pid)
        if not record:
            return denied("PROGRAM_NOT_FOUND", "找不到此节目")
        if record.get("archived"):
            return denied("PROGRAM_ARCHIVED", "该节目已归档，请先恢复后再演出或排期")
        if record["review_state"] not in ("manual", "approved"):
            return denied("REVIEW_REQUIRED", "AI 草稿须由工作人员预览并确认后才能演出或排期")
        if record["is_template"]:
            return denied("TEMPLATE_ONLY", "请先从模板创建节目")
        try:
            return compile_record(record)
        except ValueError as exc:
            return denied("INVALID_PROGRAM", str(exc))

    def preflight_program(self, program_id: str, *, revision: int, static_mode: bool = False) -> dict[str, Any]:
        plan = self._playable(program_id)
        if "error" in plan:
            return plan
        if plan["revision"] != revision:
            return denied("STALE_PROGRAM", "节目内容已变化，请刷新后重新核对")
        # Device reads must never block stop, cancellation or another operator's edit.
        report = inspect_program(self.robot, plan, static_mode)
        current = self.db.get_program(program_id)
        if not current or current["revision"] != revision:
            return denied("STALE_PROGRAM", "检查期间节目发生变化，请刷新后重新核对")
        return report

    def start_program(
        self, program_id: str, *, supervised: bool = False, revision: int | None = None,
        schedule_id: str | None = None, static_mode: bool = False,
        auto_static_on_clearance: bool = False, only_if_idle: bool = False,
        expected_safety_epoch: int | None = None,
    ) -> dict[str, Any]:
        safety_epoch = self.state.safety_epoch if expected_safety_epoch is None else expected_safety_epoch
        with self._lock:
            plan = self._playable(program_id)
            if "error" in plan:
                return plan
            if self._closing or self.state.motion_paused:
                return denied("MOTION_PAUSED", self.state.motion_pause_reason or "看板已暂停运动")
            if self.state.privacy_session_id:
                return denied("CHECKIN_PRIVACY", "核验静候中，现场确认结束前不能开始演出")
            if self.state.checkin_waiting:
                return denied("TASK_BUSY", "自助入住静候中，请先结束陪护再开始演出")
            if revision is not None and plan["revision"] != revision:
                return denied("STALE_PROGRAM", "节目内容已变化，请重新预览")
            if not self.state.mock and plan["has_motion"] and not static_mode and (supervised is not True or revision != plan["revision"]):
                return denied("SUPERVISION_REQUIRED", "含肢体动作，须确认本场有人现场监护并可随时硬件急停")
            if self._run and self._run.thread.is_alive():
                return denied("PROGRAM_ALREADY_RUNNING", "已有节目正在演出或收尾")
            if schedule_id and self.state.get_active_task():
                return denied("TASK_BUSY", "机器人正在服务其他宾客，已跳过本场排期")
            run = ProgramRun(self.robot, plan, mock_limit=self._mock_max_step_sec, schedule_id=schedule_id,
                             static_mode=static_mode, auto_static_on_clearance=auto_static_on_clearance,
                             only_if_idle=only_if_idle)
            result = run.start(expected_safety_epoch=safety_epoch)
            if result["ok"]:
                self._run = run
            return result

    def program_status(self) -> dict[str, Any] | None:
        run = self._run
        return run.snapshot() if run else None

    def program_cues(self) -> dict[str, Any] | None:
        info = self.program_status()
        if not info:
            return None
        # Only these fields belong on an auxiliary display. Never forward control
        # tokens, device state, the operator's event history or arbitrary errors.
        keys = ("name", "status", "step_number", "total_steps", "step_label", "step_type", "next_label",
                "current_line", "next_line", "remaining_sec", "step_remaining_sec", "handoff", "wait_mode",
                "wait_role", "wait_elapsed_sec", "static_mode", "photo_next", "mock", "transitioning")
        cues = {key: info[key] for key in keys if key in info}
        if info["status"] == "running" and not info.get("transitioning") and info.get("step_type") == "countdown_photo":
            cues["countdown_left"] = info.get("countdown_left")
        return cues

    def control_program(self, *, action: str, owner_id: str, version: int) -> dict[str, Any]:
        run = self._run
        if not run or not run.thread.is_alive():
            return denied("NO_PROGRAM", "演出已结束")
        return run.control(action, owner_id, version)

    def stop_program(self, owner_id: str | None = None) -> dict[str, Any]:
        with self._lock:
            run = self._run
            if owner_id and (not run or owner_id != run.owner):
                return denied("STALE_CONTROL", "请核对当前场次后再结束")
            running = bool(run and run.thread.is_alive())
            if run and running:
                run.request_stop()
        if run and running and run.thread is not threading.current_thread():
            run.thread.join(timeout=1.5)
            if run.thread.is_alive():
                return denied("STOP_PENDING", "已请求停止，尚未收到确认，请现场核实停稳")
            if run.abort_error:
                return denied("STOP_UNCONFIRMED", run.abort_error)
        return {"ok": True, "stopped": True, "was_running": running}

    def shutdown_programs(self) -> None:
        with self._lock:
            self._closing = True
        self.stop_program()
        run = self._run
        if run and run.thread.is_alive():
            run.thread.join()

    def list_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        return self.db.list_program_runs(limit)

    def schedule_program(
        self, *, program_id: str, run_at: str | None = None, delay_sec: float | None = None,
        cron_expr: str | None = None, now: datetime | None = None, require_future: bool = False,
        revision: int | None = None, fallback_static: bool = False, busy_wait_sec: int = 120, buffer_sec: int = 0,
    ) -> dict[str, Any]:
        current = hotel_time(now)
        if type(buffer_sec) is not int or not 0 <= buffer_sec <= 1800:
            return denied("INVALID_BUFFER", "现场等待与转场预留需为 0 到 1800 秒的整数")
        if type(busy_wait_sec) is not int or not 0 <= busy_wait_sec <= 300:
            return denied("INVALID_BUSY_WAIT", "忙碌顺延时间需在 0 到 300 秒之间")
        if sum((bool(run_at), delay_sec is not None, bool(cron_expr))) != 1:
            return denied("INVALID_SCHEDULE", "请只指定一种演出时间")
        spec: dict[str, Any] = {"schedule_type": "cron" if cron_expr else "once", "run_at": None, "cron_expr": None}
        try:
            if cron_expr:
                spec["cron_expr"] = cron_expr.strip()
                parse_cron_expression(cron_expr)
                due = next_time(spec, current.replace(second=0, microsecond=0) + timedelta(minutes=1))
                if due is None:
                    raise ValueError("排期没有有效日期")
            else:
                due = _parse_iso_dt(run_at) if run_at else current + timedelta(
                    seconds=number(delay_sec, 0, 366 * 86400, "延迟秒数")
                )
                if require_future and run_at and due <= current:
                    return denied("PAST_SCHEDULE", "请选择未来的北京时间")
                spec["run_at"] = stamp(due)
        except (ValueError, OverflowError, TypeError):
            return denied("INVALID_CRON" if cron_expr else "INVALID_RUN_AT",
                          "重复演出时间无效，请检查日期与星期" if cron_expr else "排期时间无效，请检查日期和时间")
        with self._lock:
            plan = self._playable(program_id)
            if "error" in plan:
                return plan
            if revision is not None and revision != plan["revision"]:
                return denied("STALE_PROGRAM", "节目内容已变化，请重新核对后安排演出")
            candidate = {**spec, "duration_sec": reserved_seconds(plan, fallback_static, buffer_sec)}
            if repeats_too_soon(spec, due, candidate["duration_sec"]):
                return denied("SCHEDULE_CONFLICT", "重复间隔短于节目与转场预留时间")
            for existing in self.list_schedules():
                if existing["enabled"] and overlaps(candidate, existing, current):
                    return denied("SCHEDULE_CONFLICT", f"与《{existing['program_name']}》的演出时段重叠，请调整时间")
            record = self.db.upsert_program_schedule(
                schedule_id=f"sched_{uuid4().hex[:12]}", program_id=program_id, **spec, next_run_at=stamp(due),
                fallback_static=bool(fallback_static), busy_wait_sec=int(busy_wait_sec), buffer_sec=buffer_sec,
            )
        self.state.publish_event("program", "schedule_created", {"schedule_id": record["schedule_id"]})
        return {"ok": True, "schedule": record}

    def update_schedule(
        self,
        schedule_id: str,
        *,
        enabled: bool | None = None,
        fallback_static: bool | None = None,
        busy_wait_sec: int | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        if busy_wait_sec is not None and (type(busy_wait_sec) is not int or not 0 <= busy_wait_sec <= 300):
            return denied("INVALID_BUSY_WAIT", "忙碌顺延时间需在 0 到 300 秒之间")
        current = hotel_time(now)
        with self._lock:
            rows = self.list_schedules()
            row = next((s for s in rows if s["schedule_id"] == schedule_id), None)
            if not row:
                return denied("SCHEDULE_NOT_FOUND", "排期不存在")
            next_due: str | None = None
            update_next = False
            resuming = enabled is True and not row["enabled"]
            if resuming or (row["enabled"] and enabled is not False and fallback_static is True and not row["fallback_static"]):
                plan = self._playable(row["program_id"])
                if "error" in plan:
                    return plan
                if row["schedule_type"] == "once":
                    if not row.get("run_at"):
                        return denied("INVALID_SCHEDULE", "单次排期缺少开场时间")
                    due = _parse_iso_dt(row["run_at"])
                    if due <= current:
                        return denied("PAST_SCHEDULE", "该单次排期已过期，请重新安排")
                else:
                    due = next_time(row, current.replace(second=0, microsecond=0) + timedelta(minutes=1))
                    if due is None:
                        return denied("INVALID_CRON", "排期没有有效日期")
                fallback = row["fallback_static"] if fallback_static is None else fallback_static
                reserved = reserved_seconds(plan, fallback, row.get("buffer_sec", 0))
                candidate = {**row, "duration_sec": reserved, "reserved_sec": reserved}
                if repeats_too_soon(row, due, reserved):
                    return denied("SCHEDULE_CONFLICT", "重复间隔短于节目与转场预留时间")
                for other in rows:
                    if other["schedule_id"] != schedule_id and other["enabled"] and overlaps(candidate, other, current):
                        return denied("SCHEDULE_CONFLICT", f"与《{other['program_name']}》的演出时段重叠，请调整时间")
                if resuming:
                    next_due = stamp(due)
                    update_next = True
            if enabled is False:
                self._supervision.pop(schedule_id, None)
                self._deferred_schedules.pop(schedule_id, None)
            updated = self.db.update_program_schedule_settings(
                schedule_id,
                enabled=enabled,
                next_run_at=next_due,
                update_next_run=update_next,
                fallback_static=fallback_static,
                busy_wait_sec=busy_wait_sec,
            )
            if not updated:
                return denied("SCHEDULE_NOT_FOUND", "排期不存在")
        self.state.publish_event("program", "schedule_updated", {"schedule_id": schedule_id})
        return {"ok": True, "schedule": updated}

    def _due(self, row: dict[str, Any]) -> datetime:
        if row.get("next_run_at"):
            return _parse_iso_dt(row["next_run_at"])
        # Legacy rows lack a persisted due time. Resume from the last known
        # occurrence instead of silently forgetting an outage or replaying it.
        anchor = _parse_iso_dt(row["last_fired_at"] or row["created_at"])
        due = next_time(row, anchor.replace(second=0, microsecond=0) + timedelta(minutes=1))
        if due is None:
            raise ValueError("旧排期没有可用的演出日期")
        self.db.initialize_program_due(row["schedule_id"], stamp(due))
        row["next_run_at"] = stamp(due)
        return due

    def list_schedules(self) -> list[dict[str, Any]]:
        with self._lock:
            programs = {p["program_id"]: p for p in self.list_programs()}
            rows = self.db.list_program_schedules()
            for row in rows:
                plan = programs.get(row["program_id"], {})
                if row["enabled"] and not row.get("next_run_at"):
                    try:
                        self._due(row)
                    except (ValueError, TypeError, OverflowError, AttributeError):
                        logger.exception("invalid_legacy_schedule id=%s", row["schedule_id"])
                        row.update(enabled=False, last_status="missed", last_detail="旧排期格式无效，请重新安排")
                row.update(
                    program_name=plan.get("name", "已删除节目"), duration_sec=plan.get("duration_sec", 0),
                    reserved_sec=reserved_seconds(plan, row.get("fallback_static", False), row.get("buffer_sec", 0)),
                    has_wait=plan.get("has_wait", False), revision=plan.get("revision"),
                    has_motion=bool(plan.get("has_motion", False)),
                    needs_supervision=bool(not self.state.mock and plan.get("has_motion")),
                    supervised=self._supervision.get(row["schedule_id"]) == (row["next_run_at"], plan.get("revision")),
                    waiting_for_idle=row["schedule_id"] in self._deferred_schedules,
                )
            return rows

    def supervise_schedule(self, sid: str, *, next_run_at: str, revision: int) -> dict[str, Any]:
        with self._lock:
            row = next((s for s in self.list_schedules() if s["schedule_id"] == sid and s["enabled"]), None)
            if not row or row["next_run_at"] != next_run_at or row["revision"] != revision:
                return denied("STALE_SCHEDULE", "排期已变化，请刷新后核对")
            delta = (_parse_iso_dt(next_run_at) - hotel_time()).total_seconds()
            if not 0 < delta <= SUPERVISION_WINDOW_SEC:
                return denied("SUPERVISION_WINDOW", "请在开场前 10 分钟内现场确认本场监护")
            self._supervision[sid] = (next_run_at, revision)
            self.state.publish_event("program", "schedule_supervised", {"schedule_id": sid})
            return {"ok": True, "schedule_id": sid}

    def delete_schedule(self, schedule_id: str) -> dict[str, Any]:
        with self._lock:
            self._supervision.pop(schedule_id, None)
            self._deferred_schedules.pop(schedule_id, None)
            if not self.db.delete_program_schedule(schedule_id):
                return denied("SCHEDULE_NOT_FOUND", "排期不存在")
        self.state.publish_event("program", "schedule_deleted", {"schedule_id": schedule_id})
        return {"ok": True, "schedule_id": schedule_id}

    def tick_schedules(self, now: datetime | None = None) -> list[dict[str, Any]]:
        # Reading and claiming an occurrence may span a pause and resume.
        # Its authorization dates from this tick, never the end of the write.
        safety_epoch = self.state.safety_epoch
        current = hotel_time(now)
        fired: list[dict[str, Any]] = []
        with self._lock:
            if self._closing:
                return []
            for row in self.db.list_program_schedules():
                if not row["enabled"]:
                    continue
                try:
                    result = self._fire(row, current, safety_epoch)
                    if result:
                        fired.append(result)
                except Exception:
                    logger.exception("schedule_dispatch_failed id=%s", row["schedule_id"])
                    # Disable a malformed schedule only if it is still the exact
                    # row inspected here. Another scheduler or an operator may
                    # already have consumed, changed or paused it.
                    with self.db.transaction(immediate=True):
                        if self.db.claim_schedule(row, stamp(current), None):
                            detail = "排期异常已停用，请查看服务日志"
                            self.db.finish_schedule(row["schedule_id"], stamp(current), "missed", detail)
                            self.db.record_alert("WARN", "SCHEDULE_MISSED", detail)
        return fired

    def _fire(self, row: dict[str, Any], current: datetime, safety_epoch: int) -> dict[str, Any] | None:
        sid, pid = row["schedule_id"], row["program_id"]
        once = row["schedule_type"] == "once"
        last = row["last_fired_at"]
        if last and (once or _parse_iso_dt(last).replace(second=0, microsecond=0) >= current.replace(second=0, microsecond=0)):
            return None
        due = self._due(row)
        if current < due:
            return None
        elapsed = (current - due).total_seconds()
        busy_wait = max(0, min(300, int(row.get("busy_wait_sec") or 0)))
        robot_busy = bool(
            self.state.get_active_task() is not None
            or self.state.checkin_waiting
            or self.state.privacy_session_id
            or (self._run and self._run.thread.is_alive())
        )
        if robot_busy:
            if 0 <= elapsed < busy_wait:
                if self._deferred_schedules.get(sid) != stamp(due):
                    self._deferred_schedules[sid] = stamp(due)
                    try:
                        self.state.publish_event("program", "schedule_deferred", {
                            "schedule_id": sid, "program_id": pid, "busy_wait_sec": busy_wait,
                        })
                    except Exception:
                        logger.exception("schedule_deferred_notification_failed id=%s", sid)
                return None
        was_deferred = self._deferred_schedules.pop(sid, None) == stamp(due)
        following = None if once else next_time(row, current.replace(second=0, microsecond=0) + timedelta(minutes=1))
        future = stamp(following) if following else None
        # Persist the claim before a side effect. A crash must never replay a performance.
        if not self.db.claim_schedule(row, stamp(due), future):
            return None
        try:
            return self._dispatch_claimed(row, due, robot_busy, elapsed,
                                          max(GRACE_SEC, busy_wait + 15) if was_deferred else GRACE_SEC, safety_epoch)
        except Exception:
            logger.exception("claimed_schedule_dispatch_failed id=%s", sid)
            detail = "本场排期执行异常，未自动补播，请核对演出记录"
            self.db.finish_schedule(sid, stamp(due), "missed", detail)
            self.db.record_alert("WARN", "SCHEDULE_MISSED", detail)
            return None

    def _dispatch_claimed(self, row: dict[str, Any], due: datetime, robot_busy: bool,
                          elapsed: float, effective_grace: float, safety_epoch: int) -> dict[str, Any]:
        sid, pid = row["schedule_id"], row["program_id"]
        armed = self._supervision.pop(sid, None)
        plan = self._playable(pid)
        use_static_fallback = False
        if robot_busy:
            res = denied("TASK_BUSY", "机器人持续忙碌超过顺延窗口，已跳过本场排期")
        elif elapsed >= effective_grace:
            res = denied("SCHEDULE_EXPIRED", "已错过开场时间，为避免扰客不自动补播")
        elif "error" in plan:
            res = plan
        else:
            is_supervised = armed == (stamp(due), plan["revision"])
            use_static_fallback = bool(
                row.get("fallback_static") and not self.state.mock and plan["has_motion"] and not is_supervised
            )
            res = self.start_program(
                pid, supervised=is_supervised,
                revision=plan["revision"], schedule_id=sid,
                static_mode=use_static_fallback,
                auto_static_on_clearance=bool(row.get("fallback_static")),
                expected_safety_epoch=safety_epoch,
            )
        if res["ok"] and use_static_fallback:
            status = "started_static"
            detail = "未确认现场监护，已按排期策略自动降级为静态演出（仅语音与头屏）"
        else:
            status = "started" if res["ok"] else "missed"
            detail = res.get("detail", "")
        try:
            self.db.finish_schedule(sid, stamp(due), status, detail)
            if not res["ok"]:
                title = plan.get("name", "排期节目")
                if not res.get("run_id"):
                    self.db.record_program_run(pid, title, "missed", detail, ts=stamp(due), schedule_id=sid)
                self.db.record_alert("WARN", "SCHEDULE_MISSED", f"《{title}》未开演 · {detail}")
            self.state.publish_event("program", "schedule_triggered", {
                "schedule_id": sid, "program_id": pid, "ok": res["ok"], "error": res.get("error"), "detail": detail,
            })
        except Exception:
            logger.exception("schedule_result_persist_failed id=%s status=%s", sid, status)
        return {"schedule_id": sid, "program_id": pid, "result": res}
