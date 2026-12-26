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

from .a_ws_gateway import RobotOfflineError, RobotWSGateway, clearance_distance
from .config import CONTRACTS_DIR, HubConfig, now_iso, now_shanghai
from .d_dialogue_client import DDialogueClient
from .db import HubDatabase
from .event_bus import EventBus, make_event
from .mutex_lock import RobotMutexLock, TaskPriority

logger = logging.getLogger(__name__)

_EXPRESSION_UNAVAILABLE_CODES = frozenset({
    "RESOURCE_UNMAPPED",
    "SERVICE_UNAVAILABLE",
    "ROS_RPC_UNAVAILABLE",
    "ACTION_STATUS_UNAVAILABLE",
    "EXPRESSION_UNAVAILABLE",
})
_EXPRESSION_SCREEN_COPY: dict[str, tuple[str, str]] = {
    "smile": ("礼貌微笑", "欢迎莅临嘉兴南湖雷迪森酒店，祝您顺心愉快！"),
    "welcome": ("热情迎宾", "欢迎光临！智能迎宾助手随时为您服务。"),
    "happy": ("开心庆祝", "欢聚南湖盛典，祝各位来宾幸福美满！"),
    "apology": ("安抚致歉", "非常抱歉让您久等，我们正在为您尽快处理。"),
    "neutral": ("默认待机", "嘉兴南湖雷迪森酒店 · 智能迎宾助手为您服务"),
    "love": ("比心祝福", "感谢您的喜爱与支持，祝您拥有美好一天！"),
    "celebrate": ("盛典欢呼", "热烈祝贺今日盛典圆满启幕，欢聚南湖共庆此刻！"),
    "wink": ("俏皮眨眼", "很高兴为您带来惊喜互动，欢迎随时与我交流！"),
    "guiding": ("引导指路", "请随我前行，正在为您指引酒店目的地。"),
    "listening": ("倾听专注", "我在认真倾听您的需求，请讲。"),
    "farewell": ("礼貌送别", "感谢光临嘉兴南湖雷迪森酒店，期待与您再次相见！"),
}


class ProgramBusyError(RuntimeError):
    """Raised when a program cannot start because the robot or runner is busy."""


class _ActionError(RuntimeError):
    def __init__(self, status: str, reason: str) -> None:
        super().__init__(reason)
        self.status = status


def _require_completed(result: dict[str, Any]) -> None:
    if result.get("accepted") is not True:
        raise _ActionError("FAILED", str(result.get("reject_reason") or "command_rejected"))
    status = result.get("status")
    if status != "COMPLETED":
        # A can still deliver its watchdog terminal before the transport closes.
        disconnected = result.get("error") == "HUB_DISCONNECTED"
        raise _ActionError(
            "STOPPED" if status == "ABORTED" and not disconnected else "FAILED",
            str(result.get("error") or status or "missing_action_result"),
        )


def _result_timeout(duration_sec: float) -> float:
    # A uses its own clock (including 12s simulated dances). time_scale only
    # affects the presentation timeline, never the receipt deadline.
    return max(30.0, duration_sec + 5.0)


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
        self._start_lock = asyncio.Lock()
        self._stop_reason: str | RobotOfflineError | None = None
        self._manager_stop_ack: asyncio.Future[bool] | None = None
        self._run_stop_ack: asyncio.Future[bool] | None = None
        self._executing = False
        self.robot_gateway.on_program_interrupt = self._request_stop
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
        scale = max(0.01, float(time_scale))
        ready = asyncio.Event()
        run_id = f"run_{uuid4().hex[:12]}"
        lock_task_id = f"prog_{program_id}_{run_id}"
        # Reserve the runner before the first await. A per-run lease also avoids
        # treating concurrent starts of the same program as a lease renewal.
        async with self._start_lock:
            if self.is_running:
                raise ProgramBusyError(f"Another program ({self._active_program_id}) is already running")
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

            try:
                run = self.db.insert_program_run(
                    {
                        "run_id": run_id,
                        "program_id": program_id,
                        "trigger_source": trigger_source,
                        "status": "RUNNING",
                        "started_at": now_iso(),
                    }
                )
            except Exception:
                await self.mutex_lock.release(lock_task_id, reason="start_failed")
                raise

            self._stop_reason = None
            self._run_stop_ack = None
            self._active_run_id = run_id
            self._active_program_id = program_id
            task = asyncio.create_task(
                self._execute_program(
                    run_id=run_id, program=program, lock_task_id=lock_task_id,
                    time_scale=scale, ready=ready,
                ),
                name=f"hub-prog-{program_id}",
            )
            self._active_task = task
            self._run_tasks[run_id] = task
        try:
            await ready.wait()
        except asyncio.CancelledError:
            if self._active_run_id == run_id:
                await self.stop_active_program(reason="start_cancelled")
            raise
        if task.done():
            await task
            return await self.wait_for_run(run_id) or run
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
        async with self._start_lock:
            task = self._active_task
            if task is None:
                return {"stopped": False, "reason": "no_active_program"}
            run_id = self._active_run_id
            self._request_stop(reason)
        await asyncio.shield(task)
        runs = [r for r in self.db.list_program_runs(limit=50) if r["run_id"] == run_id]
        return {"stopped": True, "run": runs[0] if runs else None}

    async def manager_estop(self, *, manager: str) -> tuple[bool, bool]:
        """Reserve P1 before cancelling P2. Send once, independently of D cleanup."""
        async with self._start_lock:
            task = self._active_task
            run_id = self._active_run_id
            receipt = self._manager_stop_ack
            owner = receipt is None or receipt.done()
            if owner:
                receipt = asyncio.get_running_loop().create_future()
                self._manager_stop_ack = receipt
                if task is not None:
                    self._run_stop_ack = receipt
                await self.mutex_lock.acquire(
                    f"manual_estop_{uuid4().hex[:8]}", TaskPriority.MANUAL_OVERRIDE,
                    "module_c", "manual_estop", atomic=False, force=True,
                    metadata={"manager": manager, "explicit_estop": True},
                )
        if owner:
            accepted = False
            try:
                accepted = await self._estop("manager_estop")
            finally:
                receipt.set_result(accepted)
                if self._manager_stop_ack is receipt:
                    self._manager_stop_ack = None
        accepted = await asyncio.shield(receipt)
        if task is None:
            return False, accepted
        await asyncio.shield(task)
        run = await self.wait_for_run(run_id)
        return bool(run and run["status"] == "STOPPED"), accepted

    def _request_stop(self, reason: str | RobotOfflineError) -> None:
        # A task cancelled before its first step cannot run its cleanup.
        if self._active_task is not None and self._stop_reason is None:
            self._stop_reason = reason
            if self._executing:
                self._active_task.cancel()

    async def _estop(self, reason: str) -> bool:
        if not self.robot_gateway.is_online:
            return False
        try:
            ack = await asyncio.wait_for(self.robot_gateway.send_estop(reason=reason), timeout=1.0)
            if ack.get("accepted") is True:
                return True
            logger.warning("Program stop rejected by A: %s", ack.get("reject_reason"))
        except Exception as exc:
            logger.warning("Program stop not confirmed by A: %r", exc)
        return False

    @staticmethod
    async def _set_mute(client: DDialogueClient, muted: bool, program_id: str) -> None:
        # An externally owned client may close before the runner is shut down.
        if getattr(getattr(client, "_client", None), "is_closed", False):
            raise RuntimeError("dialogue_client_closed")
        async with asyncio.timeout(3.0):
            result = await client.set_proactive_mute(
                muted, reason="program_performing" if muted else "program_ended", program_id=program_id,
            )
        # Both directions need an explicit acknowledgement for this exact program.
        if (not isinstance(result, dict) or result.get("ok") is not True
                or result.get("proactive_muted") is not muted
                or result.get("program_id") != program_id):
            raise _ActionError("FAILED", "dialogue_mute_failed" if muted else "dialogue_restore_failed")

    async def _execute_program(
        self,
        *,
        run_id: str,
        program: dict[str, Any],
        lock_task_id: str,
        time_scale: float,
        ready: asyncio.Event,
    ) -> None:
        program_id = program["program_id"]
        program_name = program["name"]
        mutex_policy = program.get("mutex_policy") or {}
        # Restore through the same client that received the mute request.
        dialogue = self.dialogue_client
        muting: asyncio.Task[None] | None = None
        started_mono = time.monotonic()
        final_status = "FAILED"
        final_error: str | None = None
        stop_robot = False

        try:
            self._executing = True
            if self._stop_reason is not None:
                raise asyncio.CancelledError
            if mutex_policy.get("pause_proactive_dialogue", True):
                if dialogue is None:
                    raise _ActionError("FAILED", "dialogue_client_missing")
                # Stop must reach A immediately. Keep the original request alive
                # and join it before unmuting so a late response cannot undo restore.
                muting = asyncio.create_task(self._set_mute(dialogue, True, program_id), name=f"hub-mute-{run_id}")
                await asyncio.shield(muting)
            ready.set()
            started_mono = time.monotonic()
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
                target_offset = float(item.get("offset_sec", 0.0)) * time_scale
                elapsed_so_far = time.monotonic() - started_mono
                if target_offset > elapsed_so_far:
                    await asyncio.sleep(target_offset - elapsed_so_far)

                item_type = str(item["type"])
                params = item.get("params") or {}
                duration_sec = float(item["duration_sec"])
                action = {
                    "program_id": program_id,
                    "item_index": idx,
                    "result_timeout_sec": _result_timeout(duration_sec),
                }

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
                    _require_completed(await self.robot_gateway.play_tts(text, lang=lang, speed=speed, **action))

                elif item_type == "expression":
                    expr_id = str(params.get("expression_id") or "smile")
                    expr_res = await self.robot_gateway.set_expression(expr_id, duration_sec=duration_sec, **action)
                    expr_code = str(expr_res.get("reject_reason") or expr_res.get("error") or "").upper()
                    if (
                        (expr_res.get("accepted") is not True or expr_res.get("status") != "COMPLETED")
                        and expr_code in _EXPRESSION_UNAVAILABLE_CODES
                    ):
                        title, subtitle = _EXPRESSION_SCREEN_COPY.get(
                            expr_id, (program_name, "欢迎莅临嘉兴南湖雷迪森酒店！")
                        )
                        await self.event_bus.publish(
                            make_event(
                                "ui_screen_action",
                                "module_c",
                                {
                                    "action": "SHOW_EVENT_BANNER",
                                    "lang": "zh",
                                    "duration_sec": max(1, int(round(duration_sec))),
                                    "title": title,
                                    "subtitle": subtitle,
                                    "countdown_sec": None,
                                    "expression_id": expr_id,
                                },
                                task_id=lock_task_id,
                                status="in_progress",
                            )
                        )
                        await self.event_bus.publish(
                            make_event(
                                "program_execution_event",
                                "module_c",
                                {
                                    "program_id": program_id,
                                    "program_name": program_name,
                                    "phase": "ITEM_DEGRADED",
                                    "item_index": idx,
                                    "item_type": item_type,
                                    "expression_id": expr_id,
                                    "reason": "expression_screen_fallback",
                                    "clearance_ok": None,
                                    "min_obstacle_m": None,
                                },
                                task_id=lock_task_id,
                                status="in_progress",
                            )
                        )
                        await asyncio.sleep(max(0.05, min(duration_sec, 1.5) * time_scale))
                    else:
                        _require_completed(expr_res)

                elif item_type == "gesture":
                    action_id = str(params.get("action_id") or "wave_hands")
                    _require_completed(await self.robot_gateway.play_action(action_id, **action))

                elif item_type == "dance":
                    # Real A3-Ultra dances run up to 64s; align timeout with HDU MOTION_TIMEOUT_MS (75s).
                    action["result_timeout_sec"] = _result_timeout(max(duration_sec, 70.0))
                    clearance = await self._verify_dance_clearance(
                        run_id=run_id,
                        program_id=program_id,
                        program_name=program_name,
                        lock_task_id=lock_task_id,
                        item_index=idx,
                    )
                    if not clearance["ok"]:
                        raise _ActionError("CLEARANCE_BLOCKED", clearance["reason"])
                    dance_id = str(params.get("dance_id") or "welcome_dance_01")
                    result = await self.robot_gateway.play_dance(dance_id, require_clearance_2m=True, **action)
                    reason = result.get("reject_reason") or result.get("error")
                    if reason in ("CLEARANCE_BLOCKED", "CLEARANCE_UNAVAILABLE"):
                        # The on-board second check supersedes the earlier scan.
                        await self._report_clearance(
                            run_id, program_id, program_name, lock_task_id, idx,
                            {"clearance_ok": False, "reason": reason},
                        )
                        raise _ActionError("CLEARANCE_BLOCKED", reason)
                    _require_completed(result)

                elif item_type == "countdown_photo":
                    countdown_sec = max(1, int(params.get("countdown_sec", 3)))
                    prompt_text = str(params.get("prompt_text") or "请大家看镜头，准备合影！")
                    pose_action = str(params.get("pose_action_id") or "photo_pose")
                    # Both commands share an item index, but A has one action slot.
                    _require_completed(await self.robot_gateway.play_tts(prompt_text, **action))
                    _require_completed(await self.robot_gateway.play_action(pose_action, **action))
                    step_sec = min(1.0, max(0.02, duration_sec * time_scale / countdown_sec))
                    for sec in range(countdown_sec, 0, -1):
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
                        await asyncio.sleep(step_sec)
            final_status = "COMPLETED"

        except asyncio.CancelledError:
            disconnected = isinstance(self._stop_reason, RobotOfflineError)
            final_status = "FAILED" if disconnected else "STOPPED"
            final_error = str(self._stop_reason or "cancelled")
            stop_robot = not disconnected
        except _ActionError as exc:
            final_status = exc.status
            final_error = str(exc)
        except TimeoutError as exc:
            final_error = str(exc) or ("action_timeout" if ready.is_set() else "dialogue_mute_timeout")
            stop_robot = ready.is_set()
        except RobotOfflineError as exc:
            final_error = str(exc)
        except ValueError as exc:
            # A malformed/mismatched terminal cannot confirm that A stopped moving.
            final_error = str(exc)
            stop_robot = ready.is_set()
        except Exception as exc:
            logger.exception("Program %s execution failed", program_id)
            final_error = str(exc)
        finally:
            self._executing = False
            try:
                lease = self.mutex_lock.current_lease()
                if stop_robot and lease is not None and lease.task_id == lock_task_id:
                    if not await self._estop(final_error or "program_stopped"):
                        final_error = f"{final_error} (estop_unconfirmed)"
                elif stop_robot and self._run_stop_ack is not None:
                    if not await asyncio.shield(self._run_stop_ack):
                        final_error = f"{final_error} (estop_unconfirmed)"
                if muting is not None and dialogue is not None:
                    await asyncio.gather(muting, return_exceptions=True)
                    try:
                        await self._set_mute(dialogue, False, program_id)
                    except Exception as exc:
                        logger.warning("D restore unconfirmed for %s: %s", program_id, type(exc).__name__)
                        final_error = f"{final_error or ''} dialogue_restore_unconfirmed".strip()
                        if final_status == "COMPLETED":
                            final_status = "FAILED"
                        self.db.insert_alert({
                            "source_module": "hub", "category": "program_safety",
                            "code": "D_RESTORE_UNCONFIRMED", "severity": "warn",
                            "message": "节目结束后未确认恢复主动问候，请检查 D 静音状态。",
                        })
                elapsed_ms = round((time.monotonic() - started_mono) * 1000.0, 1)
                self.db.update_program_run(
                    run_id, status=final_status, finished_at=now_iso(), duration_ms=elapsed_ms, error=final_error,
                )
                if final_status != "CLEARANCE_BLOCKED":
                    await self._publish_end(program_id, program_name, lock_task_id, final_status, elapsed_ms)
            finally:
                await self.mutex_lock.release(lock_task_id, reason=final_status.lower())
                self._run_tasks.pop(run_id, None)
                self._active_run_id = None
                self._active_program_id = None
                self._active_task = None
                self._stop_reason = None
                self._run_stop_ack = None
                # A start that failed during mute must return its persisted outcome.
                ready.set()

    async def _publish_end(
        self, program_id: str, program_name: str, lock_task_id: str, final_status: str, elapsed_ms: float,
    ) -> None:
        status = {"COMPLETED": "succeeded", "STOPPED": "cancelled"}.get(final_status, "failed")
        await self.event_bus.publish(
            make_event(
                "program_execution_event",
                "module_c",
                {
                    "program_id": program_id,
                    "program_name": program_name,
                    "phase": final_status,
                    "item_index": None,
                    "item_type": None,
                    "clearance_ok": None,
                    "min_obstacle_m": None,
                },
                task_id=lock_task_id,
                status=status,
                elapsed_ms=elapsed_ms,
            )
        )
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

        return await self._report_clearance(run_id, program_id, program_name, lock_task_id, item_index, clr)

    async def _report_clearance(
        self,
        run_id: str,
        program_id: str,
        program_name: str,
        lock_task_id: str,
        item_index: int,
        clr: dict[str, Any],
    ) -> dict[str, Any]:
        min_m = clearance_distance(clr.get("min_obstacle_m"))
        clearance_ok = clr.get("clearance_ok") is True and min_m is not None and min_m >= 2.0
        self.db.update_program_run(run_id, clearance_ok=clearance_ok, min_obstacle_m=min_m)

        if not clearance_ok:
            reason = str(clr.get("reason") or "CLEARANCE_BLOCKED")
            msg = (
                f"节目《{program_name}》2 米安全净空不足"
                + (f"（最近障碍物 {min_m:.2f}m）" if min_m is not None else "（未取得有效净空读数）")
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
