"""Bonus P2: Program timeline CRUD, scheduler, 2m clearance gate, and runner."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from contextlib import suppress
from datetime import datetime
from functools import lru_cache
from typing import Any
from uuid import uuid4

import jsonschema

from .a_ws_gateway import RobotOfflineError, RobotWSGateway
from .config import CONTRACTS_DIR, HubConfig, now_iso, now_shanghai
from .d_dialogue_client import DDialogueClient
from .db import HubDatabase
from .event_bus import EventBus, make_event
from .mutex_lock import RobotMutexLock, TaskPriority

logger = logging.getLogger(__name__)


class ProgramBusyError(RuntimeError):
    """Raised when a program cannot start because the robot or runner is busy."""


@lru_cache(maxsize=1)
def load_program_schema() -> dict[str, Any]:
    path = CONTRACTS_DIR / "program_timeline.schema.json"
    return json.loads(path.read_text(encoding="utf-8"))


def _match_cron_field(field: str, value: int, *, min_val: int, max_val: int) -> bool:
    for part in field.split(","):
        part = part.strip()
        if not part:
            continue
        step = 1
        if "/" in part:
            base, step_str = part.split("/", 1)
            step = max(1, int(step_str))
        else:
            base = part
        if base == "*":
            if (value - min_val) % step == 0:
                return True
            continue
        if "-" in base:
            lo_s, hi_s = base.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            if lo <= value <= hi and (value - lo) % step == 0:
                return True
            continue
        if int(base) == value:
            return True
    return False


def cron_matches(expr: str, dt: datetime) -> bool:
    """Evaluate a standard 5-field cron expression against dt."""
    parts = expr.strip().split()
    if len(parts) != 5:
        return False
    minute_f, hour_f, dom_f, month_f, dow_f = parts
    # Convert Python Monday=0..Sunday=6 -> standard cron Sunday=0..Saturday=6
    cron_dow = (dt.weekday() + 1) % 7
    dow_match = _match_cron_field(dow_f, cron_dow, min_val=0, max_val=6) or (
        cron_dow == 0 and _match_cron_field(dow_f, 7, min_val=0, max_val=7)
    )
    return (
        _match_cron_field(minute_f, dt.minute, min_val=0, max_val=59)
        and _match_cron_field(hour_f, dt.hour, min_val=0, max_val=23)
        and _match_cron_field(dom_f, dt.day, min_val=1, max_val=31)
        and _match_cron_field(month_f, dt.month, min_val=1, max_val=12)
        and dow_match
    )


class ProgramRunner:
    """Executes P2 event timelines with mutex lock, D muting, and 2m dance clearance."""

    def __init__(
        self,
        config: HubConfig,
        db: HubDatabase,
        event_bus: EventBus,
        mutex_lock: RobotMutexLock,
        robot_gateway: RobotWSGateway,
        dialogue_client: DDialogueClient | None = None,
        *,
        scheduler_poll_sec: float = 1.0,
    ) -> None:
        self.config = config
        self.db = db
        self.event_bus = event_bus
        self.mutex_lock = mutex_lock
        self.robot_gateway = robot_gateway
        self.dialogue_client = dialogue_client
        self.scheduler_poll_sec = max(0.05, float(scheduler_poll_sec))

        self._active_task: asyncio.Task[None] | None = None
        self._active_run_id: str | None = None
        self._active_program_id: str | None = None
        self._stop_event = asyncio.Event()
        self._scheduler_task: asyncio.Task[None] | None = None
        self._fired_keys: set[str] = set()
        self._run_tasks: dict[str, asyncio.Task[None]] = {}

    @property
    def is_running(self) -> bool:
        return self._active_task is not None and not self._active_task.done()

    def validate_program(self, program: dict[str, Any]) -> dict[str, Any]:
        schema = load_program_schema()
        jsonschema.validate(instance=program, schema=schema)
        return dict(program)

    def save_program(self, program: dict[str, Any]) -> dict[str, Any]:
        validated = self.validate_program(program)
        return self.db.upsert_program(validated)

    def get_program(self, program_id: str) -> dict[str, Any] | None:
        return self.db.get_program(program_id)

    def list_programs(self) -> list[dict[str, Any]]:
        return self.db.list_programs()

    def delete_program(self, program_id: str) -> bool:
        return self.db.delete_program(program_id)

    def list_runs(self, *, program_id: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.list_program_runs(program_id=program_id, limit=limit)

    async def start_scheduler(self) -> None:
        if self._scheduler_task is None or self._scheduler_task.done():
            self._scheduler_task = asyncio.create_task(
                self._scheduler_loop(),
                name="hub-p2-scheduler",
            )

    async def stop_scheduler(self) -> None:
        if self._scheduler_task is not None:
            self._scheduler_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._scheduler_task
            self._scheduler_task = None
        if self.is_running:
            await self.stop_active_program(reason="server_shutdown")

    async def _scheduler_loop(self) -> None:
        while True:
            await asyncio.sleep(self.scheduler_poll_sec)
            try:
                await self.check_schedules_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Program scheduler tick failed")

    async def check_schedules_once(self, *, now: datetime | None = None) -> list[str]:
        """Evaluate scheduled programs once and trigger any due executions."""
        if self.is_running:
            return []
        current = now or now_shanghai()
        triggered: list[str] = []

        for prog in self.db.list_programs():
            sched = prog.get("schedule") or {}
            if not sched.get("enabled", True) or sched.get("mode") != "scheduled":
                continue

            pid = prog["program_id"]
            fire_key: str | None = None
            run_at_raw = sched.get("run_at")
            cron_raw = sched.get("cron")

            if run_at_raw:
                try:
                    target_dt = datetime.fromisoformat(str(run_at_raw))
                    if target_dt.tzinfo is None:
                        target_dt = target_dt.replace(tzinfo=current.tzinfo)
                    delta = (current - target_dt).total_seconds()
                    if 0.0 <= delta <= 60.0:
                        fire_key = f"run_at:{pid}:{run_at_raw}"
                except ValueError:
                    logger.warning("Invalid run_at for program %s: %r", pid, run_at_raw)
            elif cron_raw:
                if cron_matches(str(cron_raw), current):
                    minute_slot = current.strftime("%Y-%m-%dT%H:%M")
                    fire_key = f"cron:{pid}:{minute_slot}"

            if fire_key and fire_key not in self._fired_keys:
                self._fired_keys.add(fire_key)
                if len(self._fired_keys) > 1024:
                    self._fired_keys.clear()
                try:
                    await self.start_program(pid, trigger_source="scheduled")
                    triggered.append(pid)
                except ProgramBusyError:
                    logger.info("Scheduled program %s skipped: robot busy", pid)
                break

        return triggered

    async def start_program(
        self,
        program_id: str,
        *,
        trigger_source: str = "manual",
        time_scale: float = 1.0,
    ) -> dict[str, Any]:
        """Acquire P2 lock, mute D proactive greetings, and launch timeline execution."""
        program = self.db.get_program(program_id)
        if program is None:
            raise KeyError(f"Unknown program: {program_id}")
        if self.is_running:
            raise ProgramBusyError(f"Another program ({self._active_program_id}) is already running")

        mutex_policy = program.get("mutex_policy") or {}
        lock_task_id = f"prog_{program_id}"
        if mutex_policy.get("lock_robot", True):
            acq = await self.mutex_lock.acquire(
                lock_task_id,
                TaskPriority.PROGRAM_PERFORMING,
                "module_c",
                "program_performing",
                atomic=False,
                metadata={"program_id": program_id},
            )
            if not acq.acquired:
                raise ProgramBusyError(f"Cannot start program {program_id}: {acq.reason}")

        run_id = f"run_{uuid4().hex[:12]}"
        run = self.db.insert_program_run(
            {
                "run_id": run_id,
                "program_id": program_id,
                "trigger_source": trigger_source,
                "status": "RUNNING",
                "started_at": now_iso(),
            }
        )

        self._stop_event.clear()
        self._active_run_id = run_id
        self._active_program_id = program_id

        if self.dialogue_client is not None and mutex_policy.get("pause_proactive_dialogue", True):
            await self.dialogue_client.set_proactive_mute(
                True,
                reason="program_performing",
                program_id=program_id,
            )

        task = asyncio.create_task(
            self._execute_program(
                run_id=run_id,
                program=program,
                lock_task_id=lock_task_id,
                time_scale=max(0.01, float(time_scale)),
            ),
            name=f"hub-prog-{program_id}",
        )
        self._active_task = task
        self._run_tasks[run_id] = task
        return run

    async def wait_for_run(self, run_id: str, *, timeout: float = 10.0) -> dict[str, Any] | None:
        """Await completion of a specific run_id (primarily for deterministic testing)."""
        task = self._run_tasks.get(run_id)
        if task is not None and not task.done():
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        runs = [r for r in self.db.list_program_runs(limit=100) if r["run_id"] == run_id]
        return runs[0] if runs else None

    async def stop_active_program(self, *, reason: str = "manager_estop") -> dict[str, Any]:
        """Emergency-stop any running program, notify A, and release locks."""
        if not self.is_running:
            return {"stopped": False, "reason": "no_active_program"}

        run_id = self._active_run_id
        self._stop_event.set()

        if self.robot_gateway.is_online:
            with suppress(RobotOfflineError):
                await self.robot_gateway.send_estop(reason=reason, wait_ack=False)

        task = self._active_task
        if task is not None:
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(task, timeout=3.0)

        runs = [r for r in self.db.list_program_runs(limit=50) if r["run_id"] == run_id]
        return {"stopped": True, "run": runs[0] if runs else None}

    async def _interruptible_sleep(self, seconds: float) -> bool:
        """Sleep for seconds unless _stop_event is set. Returns True if stopped."""
        if seconds <= 0:
            return self._stop_event.is_set()
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=seconds)
            return True
        except asyncio.TimeoutError:
            return self._stop_event.is_set()

    async def _execute_program(
        self,
        *,
        run_id: str,
        program: dict[str, Any],
        lock_task_id: str,
        time_scale: float,
    ) -> None:
        program_id = program["program_id"]
        program_name = program["name"]
        mutex_policy = program.get("mutex_policy") or {}
        started_mono = time.monotonic()
        final_status = "COMPLETED"
        final_error: str | None = None

        try:
            await self.event_bus.publish(
                make_event(
                    "program_execution_event",
                    "module_c",
                    {
                        "program_id": program_id,
                        "program_name": program_name,
                        "phase": "STARTED",
                        "item_index": None,
                        "item_type": None,
                        "clearance_ok": None,
                        "min_obstacle_m": None,
                    },
                    task_id=lock_task_id,
                    status="started",
                )
            )
            await self.event_bus.publish(
                make_event(
                    "ui_screen_action",
                    "module_c",
                    {
                        "action": "SHOW_EVENT_BANNER",
                        "lang": "zh",
                        "duration_sec": 30,
                        "title": program_name,
                        "subtitle": program.get("description") or "活动表演进行中",
                        "countdown_sec": None,
                    },
                    task_id=lock_task_id,
                    status="in_progress",
                )
            )

            items = sorted(
                program.get("items") or [],
                key=lambda it: (int(it.get("order", 0)), float(it.get("offset_sec", 0.0))),
            )

            for idx, item in enumerate(items):
                if self._stop_event.is_set():
                    final_status = "STOPPED"
                    break

                target_offset = float(item.get("offset_sec", 0.0)) * time_scale
                elapsed_so_far = time.monotonic() - started_mono
                if target_offset > elapsed_so_far:
                    if await self._interruptible_sleep(target_offset - elapsed_so_far):
                        final_status = "STOPPED"
                        break

                item_type = str(item["type"])
                params = item.get("params") or {}
                duration_sec = float(item.get("duration_sec", 1.0)) * time_scale

                await self.event_bus.publish(
                    make_event(
                        "program_execution_event",
                        "module_c",
                        {
                            "program_id": program_id,
                            "program_name": program_name,
                            "phase": "ITEM_STARTED",
                            "item_index": idx,
                            "item_type": item_type,
                            "clearance_ok": None,
                            "min_obstacle_m": None,
                        },
                        task_id=lock_task_id,
                        status="in_progress",
                    )
                )

                if item_type == "speech":
                    text = str(params.get("text") or "")
                    subtitle = str(params.get("screen_subtitle") or text)
                    lang = str(params.get("lang") or "zh")
                    speed = float(params.get("speed", 1.0))
                    await self.event_bus.publish(
                        make_event(
                            "ui_screen_action",
                            "module_c",
                            {
                                "action": "SHOW_EVENT_BANNER",
                                "lang": lang if lang in {"zh", "en", "ja", "ko"} else "zh",
                                "duration_sec": max(1, int(round(float(item.get("duration_sec", 5))))),
                                "title": program_name,
                                "subtitle": subtitle,
                                "countdown_sec": None,
                            },
                            task_id=lock_task_id,
                            status="in_progress",
                        )
                    )
                    if self.robot_gateway.is_online and text:
                        with suppress(RobotOfflineError):
                            await self.robot_gateway.play_tts(
                                text,
                                program_id=program_id,
                                item_index=idx,
                                lang=lang,
                                speed=speed,
                                wait_ack=False,
                            )
                    if await self._interruptible_sleep(duration_sec):
                        final_status = "STOPPED"
                        break

                elif item_type == "expression":
                    expr_id = str(params.get("expression_id") or "smile")
                    if self.robot_gateway.is_online:
                        with suppress(RobotOfflineError):
                            await self.robot_gateway.set_expression(
                                expr_id,
                                program_id=program_id,
                                item_index=idx,
                                duration_sec=float(item.get("duration_sec", 3.0)),
                                wait_ack=False,
                            )
                    if await self._interruptible_sleep(duration_sec):
                        final_status = "STOPPED"
                        break

                elif item_type == "gesture":
                    action_id = str(params.get("action_id") or "wave_hands")
                    if self.robot_gateway.is_online:
                        with suppress(RobotOfflineError):
                            await self.robot_gateway.play_action(
                                action_id,
                                program_id=program_id,
                                item_index=idx,
                                wait_ack=False,
                            )
                    if await self._interruptible_sleep(duration_sec):
                        final_status = "STOPPED"
                        break

                elif item_type == "dance":
                    require_clr = bool(
                        params.get("require_clearance_2m", self.config.dance_require_clearance_2m)
                    )
                    dance_id = str(params.get("dance_id") or "welcome_dance_01")
                    if require_clr:
                        clearance = await self._verify_dance_clearance(
                            run_id=run_id,
                            program_id=program_id,
                            program_name=program_name,
                            lock_task_id=lock_task_id,
                            item_index=idx,
                        )
                        if not clearance["ok"]:
                            final_status = "CLEARANCE_BLOCKED"
                            final_error = clearance["reason"]
                            break

                    if self.robot_gateway.is_online:
                        ack = await self.robot_gateway.play_dance(
                            dance_id,
                            program_id=program_id,
                            item_index=idx,
                            require_clearance_2m=require_clr,
                            wait_ack=True,
                        )
                        if not ack.get("accepted", False):
                            final_status = "CLEARANCE_BLOCKED" if ack.get("reject_reason") == "CLEARANCE_BLOCKED" else "FAILED"
                            final_error = str(ack.get("reject_reason") or "dance_rejected")
                            break
                    if await self._interruptible_sleep(duration_sec):
                        final_status = "STOPPED"
                        break

                elif item_type == "countdown_photo":
                    countdown_sec = max(1, int(params.get("countdown_sec", 3)))
                    prompt_text = str(params.get("prompt_text") or "请大家看镜头，准备合影！")
                    pose_action = str(params.get("pose_action_id") or "photo_pose")
                    if self.robot_gateway.is_online:
                        with suppress(RobotOfflineError):
                            await self.robot_gateway.play_tts(
                                prompt_text,
                                program_id=program_id,
                                item_index=idx,
                                wait_ack=False,
                            )
                            await self.robot_gateway.play_action(
                                pose_action,
                                program_id=program_id,
                                item_index=idx,
                                wait_ack=False,
                            )
                    step_sec = min(1.0, max(0.02, duration_sec / countdown_sec))
                    for sec in range(countdown_sec, 0, -1):
                        if self._stop_event.is_set():
                            final_status = "STOPPED"
                            break
                        await self.event_bus.publish(
                            make_event(
                                "ui_screen_action",
                                "module_c",
                                {
                                    "action": "SHOW_COUNTDOWN",
                                    "lang": "zh",
                                    "duration_sec": max(1, countdown_sec),
                                    "title": program_name,
                                    "subtitle": prompt_text,
                                    "countdown_sec": sec,
                                },
                                task_id=lock_task_id,
                                status="in_progress",
                            )
                        )
                        if await self._interruptible_sleep(step_sec):
                            final_status = "STOPPED"
                            break
                    if final_status == "STOPPED":
                        break

        except asyncio.CancelledError:
            final_status = "STOPPED"
            final_error = "cancelled"
        except Exception as exc:
            logger.exception("Program %s execution failed", program_id)
            final_status = "FAILED"
            final_error = str(exc)
        finally:
            elapsed_ms = round((time.monotonic() - started_mono) * 1000.0, 1)
            self.db.update_program_run(
                run_id,
                status=final_status,
                finished_at=now_iso(),
                duration_ms=elapsed_ms,
                error=final_error,
            )

            if mutex_policy.get("lock_robot", True):
                await self.mutex_lock.release(lock_task_id, reason=final_status.lower())

            if self._active_run_id == run_id:
                self._active_run_id = None
                self._active_program_id = None
                self._active_task = None

            phase = (
                "COMPLETED"
                if final_status == "COMPLETED"
                else "CLEARANCE_BLOCKED"
                if final_status == "CLEARANCE_BLOCKED"
                else "STOPPED"
                if final_status == "STOPPED"
                else "FAILED"
            )
            if final_status != "CLEARANCE_BLOCKED":
                await self.event_bus.publish(
                    make_event(
                        "program_execution_event",
                        "module_c",
                        {
                            "program_id": program_id,
                            "program_name": program_name,
                            "phase": phase,
                            "item_index": None,
                            "item_type": None,
                            "clearance_ok": None,
                            "min_obstacle_m": None,
                        },
                        task_id=lock_task_id,
                        status="succeeded" if final_status == "COMPLETED" else "failed",
                        elapsed_ms=elapsed_ms,
                    )
                )

            if final_status != "CLEARANCE_BLOCKED":
                await self.event_bus.publish(
                    make_event(
                        "ui_screen_action",
                        "module_c",
                        {
                            "action": "IDLE",
                            "lang": "zh",
                            "duration_sec": 1,
                            "title": None,
                            "subtitle": None,
                            "countdown_sec": None,
                        },
                        task_id=lock_task_id,
                        status="succeeded",
                    )
                )

            if self.dialogue_client is not None and mutex_policy.get("pause_proactive_dialogue", True):
                await self.dialogue_client.set_proactive_mute(
                    False,
                    reason="program_ended",
                    program_id=program_id,
                )

    async def _verify_dance_clearance(
        self,
        *,
        run_id: str,
        program_id: str,
        program_name: str,
        lock_task_id: str,
        item_index: int,
    ) -> dict[str, Any]:
        if not self.robot_gateway.is_online:
            reason = "CLEARANCE_BLOCKED:robot_offline"
            self.db.update_program_run(run_id, clearance_ok=False, min_obstacle_m=None)
            self.db.insert_alert(
                {
                    "source_module": "module_c",
                    "category": "program_safety",
                    "code": "CLEARANCE_BLOCKED",
                    "severity": "warn",
                    "location_poi": "welcome_origin",
                    "message": f"节目《{program_name}》无法起舞：机器人离线，未能完成 2 米净空校验",
                }
            )
            await self.event_bus.publish(
                make_event(
                    "program_execution_event",
                    "module_c",
                    {
                        "program_id": program_id,
                        "program_name": program_name,
                        "phase": "CLEARANCE_BLOCKED",
                        "item_index": item_index,
                        "item_type": "dance",
                        "clearance_ok": False,
                        "min_obstacle_m": None,
                    },
                    task_id=lock_task_id,
                    status="failed",
                )
            )
            await self.event_bus.publish(
                make_event(
                    "ui_screen_action",
                    "module_c",
                    {
                        "action": "SHOW_EVENT_BANNER",
                        "lang": "zh",
                        "duration_sec": 10,
                        "title": "安全净空不足",
                        "subtitle": f"节目《{program_name}》无法起舞：机器人离线，未能完成 2 米净空校验",
                        "countdown_sec": None,
                    },
                    task_id=lock_task_id,
                    status="failed",
                )
            )
            return {"ok": False, "reason": reason}

        try:
            clr = await self.robot_gateway.check_clearance_2m(
                program_id,
                radius_m=2.0,
                wait_result=True,
            )
        except Exception as exc:
            clr = {"clearance_ok": False, "min_obstacle_m": None, "reason": str(exc)}

        min_m = clr.get("min_obstacle_m")
        clearance_ok = bool(clr.get("clearance_ok")) and (min_m is None or float(min_m) >= 2.0)
        self.db.update_program_run(run_id, clearance_ok=clearance_ok, min_obstacle_m=min_m)

        if not clearance_ok:
            reason = str(clr.get("reason") or "CLEARANCE_BLOCKED")
            msg = (
                f"节目《{program_name}》2 米安全净空不足"
                + (f"（最近障碍物 {min_m:.2f}m < 2.0m）" if min_m is not None else "")
                + "，已阻止起舞"
            )
            self.db.insert_alert(
                {
                    "source_module": "module_a",
                    "category": "program_safety",
                    "code": "CLEARANCE_BLOCKED",
                    "severity": "warn",
                    "location_poi": "welcome_origin",
                    "message": msg,
                }
            )
            await self.event_bus.publish(
                make_event(
                    "program_execution_event",
                    "module_c",
                    {
                        "program_id": program_id,
                        "program_name": program_name,
                        "phase": "CLEARANCE_BLOCKED",
                        "item_index": item_index,
                        "item_type": "dance",
                        "clearance_ok": False,
                        "min_obstacle_m": min_m,
                    },
                    task_id=lock_task_id,
                    status="failed",
                )
            )
            await self.event_bus.publish(
                make_event(
                    "ui_screen_action",
                    "module_c",
                    {
                        "action": "SHOW_EVENT_BANNER",
                        "lang": "zh",
                        "duration_sec": 10,
                        "title": "安全净空不足",
                        "subtitle": msg,
                        "countdown_sec": None,
                    },
                    task_id=lock_task_id,
                    status="failed",
                )
            )
            return {"ok": False, "reason": reason}

        await self.event_bus.publish(
            make_event(
                "program_execution_event",
                "module_c",
                {
                    "program_id": program_id,
                    "program_name": program_name,
                    "phase": "CLEARANCE_CHECKED",
                    "item_index": item_index,
                    "item_type": "dance",
                    "clearance_ok": True,
                    "min_obstacle_m": min_m,
                },
                task_id=lock_task_id,
                status="succeeded",
            )
        )
        return {"ok": True, "min_obstacle_m": min_m}
