"""One owner, one immutable program snapshot and one director mailbox per performance."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any
from uuid import uuid4

from ..db import now_iso
from ..robot.head_screen import HeadScreenPriority
from ..robot.backend import RobotBackendError
from ..robot.service import RobotService
from ..state import TaskPriority
from .composer import Resources
from .plan import has_motion, layers_of, static_step, track_windows
from .playback import CueError, Interrupted, Playback, SAFETY_ERRORS


logger = logging.getLogger(__name__)
COMMANDS = {
    "running": {"pause", "skip", "replay"},
    "paused": {"resume", "skip", "replay"},
    "waiting": {"confirm"},
    "blocked": {"retry", "skip"},
    "failed": {"retry", "skip"},
}
STATIC_ERRORS = {"CLEARANCE_BLOCKED", "CLEARANCE_UNAVAILABLE"}


def _lines(item: dict[str, Any]) -> list[str]:
    if item["type"] == "countdown_photo":
        return [item["prompt_text"]] if item.get("prompt_text") else []
    parts = sorted((s for s in layers_of(item) if s.get("text")), key=lambda s: track_windows(s)["speech"][0])
    return [s["text"] for s in parts]


class ProgramRun:
    def __init__(
        self, robot: RobotService, program: dict[str, Any], *, mock_limit: float, schedule_id: str | None,
        static_mode: bool = False, auto_static_on_clearance: bool = False, only_if_idle: bool = False,
    ) -> None:
        self.robot = robot
        self.state = robot.state
        self.db = robot.db
        self.plan = program
        self.original = program["items"]
        self.items = list(self.original)
        self.pid = program["program_id"]
        self.owner = f"program:{self.pid}:{uuid4().hex[:12]}"
        self.schedule_id = schedule_id
        self.only_if_idle = only_if_idle or schedule_id is not None
        self.mock_limit = mock_limit if self.state.mock else None
        self.thread = threading.Thread(target=self._run, name=f"hotel-prog-{self.pid}", daemon=True)
        self._condition = threading.Condition()
        self._cancel = threading.Event()
        self._stop = False
        self._reason = ""
        self._command = ""
        self._index = 0
        self._version = 0
        self._phase = "starting"
        self._error = ""
        self._cue_start = 0.0
        self._static = False
        self._auto_static_on_clearance = bool(auto_static_on_clearance)
        if static_mode:
            self._set_static()
        self._skipped = False
        self._steps: list[dict[str, Any]] = []
        self._started = time.monotonic()
        self._run_id = 0
        self._warning = False
        self._may_have_output = False
        self.abort_error = ""

    def _set_static(self) -> None:
        self.items[self._index:] = [static_step(item) for item in self.original[self._index:]]
        self._static = True

    def _duration(self) -> float:
        return round(sum(s["estimated_sec"] for s in self.items), 2)

    def start(self, *, expected_safety_epoch: int | None = None) -> dict[str, Any]:
        safety_changed = {"ok": False, "error": "SAFETY_CHANGED", "detail": "安全状态已变化，请重新核对后开演"}
        payload = {
            "kind": "program", "program_id": self.pid, "name": self.plan["name"], "status": "starting",
            "step_number": 0, "total_steps": len(self.items), "progress_pct": 0,
            "duration_sec": self._duration(), "revision": self.plan["revision"], "static_mode": self._static,
            "schedule_id": self.schedule_id, "owner_id": self.owner, "version": 0, "controls": [],
            "remaining_sec": self._duration(), "next_label": self.items[0]["label"],
        }
        try:
            acquired, blocking = self.state.acquire_task(
                payload, TaskPriority.PROGRAM, owner_id=self.owner, on_preempt=self.request_stop,
                reason=f"program_started:{self.pid}", only_if_idle=self.only_if_idle,
                expected_safety_epoch=expected_safety_epoch,
            )
        except Exception:
            # AppState installs the owner before persisting the first event.
            # A full disk must not strand an owner without a worker to stop it.
            if self.state.can_run_under_owner(self.owner):
                self._release()
            raise
        if not acquired:
            if self.state.motion_paused or (
                expected_safety_epoch is not None and self.state.safety_epoch != expected_safety_epoch
            ):
                return safety_changed
            return {"ok": False, "error": "TASK_BUSY", "detail": "当前正在执行同级或更高优先级任务", "blocking_task": blocking}
        try:
            # Both the acquisition event and the run record can block after
            # installation. A pause may have preempted us and already cleared.
            self._ensure_owner(expected_safety_epoch)
            self.state.set_program_muted(True)
            self._run_id = self.db.record_program_run(self.pid, self.plan["name"], "running", schedule_id=self.schedule_id)
            self._ensure_owner(expected_safety_epoch)
            self.thread.start()
        except Interrupted:
            self._release()
            if self._run_id:
                status = "missed" if self.schedule_id else "stopped"
                self.db.update_program_run(self._run_id, [], status, safety_changed["detail"])
                return {**safety_changed, "run_id": self._run_id}
            return safety_changed
        except Exception:
            self._release()
            if self._run_id:
                self.db.update_program_run(self._run_id, [], "failed", "执行线程未能启动")
            raise
        return {"ok": True, **payload, "run_id": self._run_id, "status": "started"}

    def _release(self) -> None:
        self.state.set_program_muted(False)
        try:
            self.state.release_task(self.owner)
        except Exception:
            # release_task clears ownership before publishing its event.
            logger.exception("program_release_event_failed run_id=%s", self._run_id)

    def request_stop(self, reason: str = "手动结束演出") -> None:
        # Called from AppState's preemption transition. Never join or make an
        # HTTP request while that transition is locked.
        with self._condition:
            self._stop = True
            self._reason = reason
            self._cancel.set()
            self._condition.notify_all()

    def control(self, action: str, owner_id: str, version: int) -> dict[str, Any]:
        with self._condition:
            if self._stop or self.owner != owner_id or self._version != version or not self.state.can_run_under_owner(self.owner):
                return {"ok": False, "error": "STALE_CONTROL", "detail": "演出状态已变化，请核对当前环节"}
            if self._command or action not in self._allowed():
                return {"ok": False, "error": "INVALID_CONTROL", "detail": "当前环节无法执行此操作"}
            self._command = action
            self._cancel.set()
            self._condition.notify_all()
            return {"ok": True, "accepted": True, "action": action, "owner_id": self.owner}

    def _allowed(self) -> list[str]:
        if self._phase == "inventory_failed":
            return ["retry"]
        allowed = set(COMMANDS.get(self._phase, set()))
        if self._phase == "waiting" and self.items[self._index].get("wait_mode") == "optional":
            allowed.add("skip")
        if self._phase == "blocked" and self._error in STATIC_ERRORS:
            allowed.add("static")
        return sorted(allowed)

    def _ensure_owner(self, expected_safety_epoch: int | None = None) -> None:
        if (self._stop or self.state.motion_paused or not self.state.can_run_under_owner(self.owner)
                or (expected_safety_epoch is not None and self.state.safety_epoch != expected_safety_epoch)):
            raise Interrupted

    def _publish(self, patch: dict[str, Any]) -> None:
        self.state.update_active_task(self.owner, patch, emit_event=True)

    def _phase_change(self, phase: str, error: CueError | None = None) -> None:
        with self._condition:
            self._ensure_owner()
            self._phase = phase
            self._version += 1
            self._error = error.code if error else ""
            item = self.items[self._index]
            following = self.items[self._index + 1:]
            self._cue_start = time.monotonic()
            self._publish({
                "run_id": self._run_id, "status": phase, "version": self._version, "controls": self._allowed(),
                "step_index": self._index, "step_number": self._index + 1, "step_label": item["label"],
                "step_type": item["type"], "next_label": following[0]["label"] if following else "",
                "wait_mode": item.get("wait_mode"), "wait_role": item.get("wait_role"),
                "step_duration_sec": item["estimated_sec"], "countdown_left": None, "static_mode": self._static,
                "speech_index": 0,
                "duration_sec": self._duration(),
                "remaining_sec": round(sum(s["estimated_sec"] for s in following) + item["estimated_sec"], 2),
                "progress_pct": round(100 * self._index / len(self.items), 1),
                "error": self._error, "detail": error.detail if error else "",
                "min_obstacle_m": error.distance if error else None,
                "last_result": self._steps[-1] if self._steps else None,
            })

    def snapshot(self) -> dict[str, Any] | None:
        with self._condition:
            info = self.state.get_active_task()
            if not info or info.get("owner_id") != self.owner:
                return None
            elapsed = 0.0
            if self._phase == "running":
                duration = info["step_duration_sec"]
                elapsed = max(0, time.monotonic() - self._cue_start)
                if self.mock_limit is not None and duration > self.mock_limit:
                    elapsed *= duration / self.mock_limit
                fraction = min(0.99, elapsed / duration) if duration else 0
                info["remaining_sec"] = round(max(0, info["remaining_sec"] - min(duration, elapsed)), 1)
                info["awaiting_completion"] = bool(duration and elapsed > duration + 0.75)
                info["progress_pct"] = round(100 * (self._index + fraction) / len(self.items), 1)
            # Script text belongs only to live reads, never to the task event log.
            index = info.get("step_index")
            if index is not None and 0 <= index < len(self.items):
                item = self.items[index]
                following = self.items[index + 1:]
                lines = _lines(item)
                position = info.get("speech_index", 0)
                info["current_line"] = lines[position] if position < len(lines) else ""
                info["next_line"] = (lines[position + 1] if position + 1 < len(lines)
                                     else next((later[0] for s in following if (later := _lines(s))), ""))
                info["wait_elapsed_sec"] = int(time.monotonic() - self._cue_start) if self._phase == "waiting" else 0
                info["step_remaining_sec"] = round(max(0, item["estimated_sec"] - elapsed), 1)
                info["photo_next"] = bool(following and following[0]["type"] == "countdown_photo")
                until = info["step_remaining_sec"]
                for pos, cue in enumerate(following, index + 2):
                    if (cue["type"] in ("wait", "countdown_photo")
                            or any(part.get("handoff_role") == "host" for part in layers_of(cue))):
                        info["handoff"] = {"step_number": pos, "label": cue["label"], "in_sec": round(until, 1)}
                        break
                    until += cue["estimated_sec"]
            info["mock"] = self.mock_limit is not None
            if self._stop or self._command or self._phase == "transition":
                info["controls"] = []
                info["transitioning"] = True
            return info

    def _take_command(self, *, wait: bool = False) -> str:
        with self._condition:
            if wait:
                ready = self._condition.wait_for(lambda: self._command or self._stop, timeout=600)
                if not ready:
                    self.request_stop("等待现场操作超时，已结束演出")
            self._ensure_owner()
            command = self._command
            self._command = ""
            self._phase = "transition"
            self._cancel = threading.Event()
            return command

    def _abort(self, reason: str) -> None:
        if not self._may_have_output:
            return
        try:
            result = self.robot.abort_actions(reason=reason, include_tts=True)
            confirmed = result.get("ok") is True and not result.get("error")
        except Exception:
            logger.exception("program_abort_failed run_id=%s", self._run_id)
            confirmed = False
        if not confirmed:
            self.abort_error = "机器人未确认停止，请现场确认停稳，必要时使用硬件急停"
            self.state.set_motion_paused(True, self.abort_error)
            self.db.record_alert("CRITICAL", "PROGRAM_STOP_UNCONFIRMED", self.abort_error)
            raise Interrupted
        self._may_have_output = False

    def _save_step(
        self, started_at: str, started: float, status: str, channels: dict[str, str], error: CueError | None = None,
    ) -> None:
        inventory = "inventory" in channels
        step = self.original[self._index]
        planned = 0 if inventory else self.items[self._index]["estimated_sec"]
        elapsed = round(time.monotonic() - started, 2)
        result = {
            "step_number": self._index + 1, "step_type": "inventory" if inventory else step["type"],
            "label": "演出前素材核对" if inventory else step["label"], "status": status,
            "started_at": started_at, "elapsed_sec": elapsed, "planned_sec": planned,
            "run_elapsed_sec": round(time.monotonic() - self._started, 2),
            "mock": self.mock_limit is not None, "revision": self.plan["revision"],
            "wait_mode": step.get("wait_mode"), "wait_role": step.get("wait_role"),
            "delta_sec": round(elapsed - planned, 2) if (
                self.mock_limit is None and planned and status in ("completed", "static")
            ) else None,
            "error": error.code if error else "", "detail": error.detail if error else "",
            "channels": dict(channels), "static_mode": self._static,
        }
        self._steps.append(result)
        self.db.update_program_run(self._run_id, self._steps)
        self.state.publish_event("program", "step_finished", {"program_id": self.pid, "run_id": self._run_id, **result})

    def _clear_warning(self) -> None:
        if self._warning:
            result = self.robot.clear_head_screen_source("program_clearance")
            if not result.get("ok"):
                logger.warning("program_warning_clear_failed run_id=%s error=%s", self._run_id, result.get("error"))
            self._warning = False

    def _verify_inventory(self) -> None:
        # Re-check selected assets on the worker in both live and mock modes so
        # execution stays aligned with preflight and approval checks.
        while True:
            self._ensure_owner()
            started_at, started = now_iso(), time.monotonic()
            try:
                resources = Resources.for_robot(self.robot)
                resources.check({"items": self.items[self._index:]}, offset=self._index)
                self._ensure_owner()
                return
            except RobotBackendError:
                logger.exception("program_inventory_unavailable run_id=%s", self._run_id)
                error = CueError("INVENTORY_UNAVAILABLE", "无法核对设备素材，请检查连接后重试")
            except ValueError as exc:
                error = CueError("ASSET_UNAVAILABLE", str(exc))
            self._ensure_owner()
            self._save_step(started_at, started, "failed", {"inventory": "failed"}, error)
            self._phase_change("inventory_failed", error)
            self.db.record_alert("WARN", error.code, error.detail)
            self._take_command(wait=True)

    def _direct(self) -> None:
        while self._index < len(self.items):
            self._ensure_owner()
            item = self.items[self._index]
            waiting = item["type"] == "wait"
            self._phase_change("waiting" if waiting else "running")
            started_at, started = now_iso(), time.monotonic()
            self.state.publish_event("program", "step_started", {
                "program_id": self.pid, "run_id": self._run_id, "name": self.plan["name"],
                "step_index": self._index, "step_number": self._index + 1, "total_steps": len(self.items),
                "step_type": item["type"], "step_label": item["label"],
            })
            playback = Playback(self.robot, self.owner, self._cancel, self._publish, mock_limit=self.mock_limit)
            if self._static and has_motion(self.original[self._index]):
                playback.details["motion"] = "omitted"
            error = None
            try:
                if not waiting:
                    if self._static and has_motion(item):
                        raise CueError("STATIC_MOTION_FORBIDDEN", "静态模式下禁止执行动作")
                    # Once a cue is being played, a manual stop must always
                    # request the device-wide stop acknowledgement, including
                    # during a screen-only opening. Preflight and waits are idle.
                    self._may_have_output = True
                    playback.play(item)
            except Interrupted:
                if self._stop or not self.state.can_run_under_owner(self.owner):
                    self._save_step(started_at, started, "stopped", playback.details)
                    raise
            except CueError as exc:
                error = exc
            except Exception as exc:
                self._save_step(started_at, started, "failed", playback.details,
                                CueError("UNEXPECTED_ERROR", f"{type(exc).__name__}，请查看服务日志"))
                raise
            try:
                command = self._take_command(wait=waiting)
            except Interrupted:
                self._save_step(started_at, started, "stopped", playback.details)
                raise
            if command in ("pause", "replay", "skip") or error:
                try:
                    self._abort(f"program_{command or 'step_failed'}")
                except Interrupted:
                    self._save_step(started_at, started, "failed", playback.details,
                                    CueError("STOP_UNCONFIRMED", self.abort_error))
                    raise
                if item["type"] == "countdown_photo" or error or any(s.get("screen_end") == "timed" for s in layers_of(item)):
                    cleared = self.robot.clear_head_screen_source("program")
                    if not cleared.get("ok"):
                        logger.warning("program_screen_reset_failed run_id=%s error=%s", self._run_id, cleared.get("error"))
                        error = error or CueError("SCREEN_RESET_FAILED", "中断后头屏未能恢复，请核对后重试")
                        command = ""
            if error and (not command or error.code in SAFETY_ERRORS):
                if error.code == "STOP_UNCONFIRMED":
                    self.abort_error = error.detail
                    self.state.set_motion_paused(True, error.detail)
                    self.db.record_alert("CRITICAL", "PROGRAM_STOP_UNCONFIRMED", f"第 {self._index + 1} 步 · {error.detail}")
                    self._save_step(started_at, started, "failed", playback.details, error)
                    raise Interrupted(error.detail)
                if error.code in STATIC_ERRORS and self._auto_static_on_clearance and not self._static:
                    self.db.record_alert(
                        "WARN",
                        f"PROGRAM_{error.code}_STATIC",
                        f"第 {self._index + 1} 步 · {error.detail}，已按排期策略自动降级为静态演出",
                    )
                    self._save_step(started_at, started, "degraded", playback.details, error)
                    self._set_static()
                    self._verify_inventory()
                    continue
                phase = "blocked" if error.code in SAFETY_ERRORS else "failed"
                self._save_step(started_at, started, phase, playback.details, error)
                self._phase_change(phase, error)
                self.db.record_alert("WARN", f"PROGRAM_{error.code}", f"第 {self._index + 1} 步 · {error.detail}")
                if error.code in STATIC_ERRORS:
                    self._warning = True
                    warning = self.robot.play_head_screen(
                        "hotel_banner_clearance_warn", layer=HeadScreenPriority.SAFETY,
                        source="program_clearance", ttl_sec=6.0,
                    )
                    if not warning.get("ok"):
                        logger.warning("program_safety_screen_failed run_id=%s error=%s", self._run_id, warning.get("error"))
                        self._publish({"detail": f"{error.detail}。安全提示屏未能显示，请人工引导宾客。"})
                command = self._take_command(wait=True)
                self._clear_warning()
                if command == "static":
                    self._set_static()
                    self._verify_inventory()
                if command != "skip":
                    continue
                started_at, started = now_iso(), time.monotonic()
                playback.details = {}
            self._may_have_output = False
            if command == "pause":
                self._save_step(started_at, started, "paused", playback.details)
                self._phase_change("paused")
                command = self._take_command(wait=True)
                if command == "resume":
                    continue
                started_at, started = now_iso(), time.monotonic()
                playback.details = {}
            if command == "replay":
                self._save_step(started_at, started, "replayed", playback.details)
                continue
            if command == "skip":
                self._skipped = True
                outcome = "skipped"
            else:
                outcome = "static" if playback.details.get("motion") == "omitted" else "completed"
            self._save_step(started_at, started, outcome, playback.details)
            self._index += 1

    def _run(self) -> None:
        status, detail = "completed", ""
        try:
            self._verify_inventory()
            self._direct()
            if self._skipped:
                status, detail = "partial", "演出已结束，含人工跳过的环节"
            elif self._static:
                status, detail = "degraded", "演出已按静态模式完成"
        except Interrupted:
            status, detail = "stopped", self._reason or "演出已中止"
        except CueError as exc:
            status, detail = "failed", exc.detail
            self.db.record_alert("WARN", exc.code, detail)
        except Exception as exc:
            logger.exception("program_run_failed run_id=%s", self._run_id)
            status, detail = "failed", f"{type(exc).__name__}，请查看服务日志"
        finally:
            try:
                if status in ("failed", "stopped") and not self.abort_error:
                    try:
                        self._abort(f"program_{status}")
                    except Interrupted:
                        status, detail = "failed", self.abort_error
                if self.abort_error:
                    status, detail = "failed", self.abort_error
                self._clear_warning()
                cleared = self.robot.clear_head_screen_source("program")
                if not cleared.get("ok") and not self.abort_error:
                    status, detail = "failed", "演出结束时头屏未能恢复，请检查头屏连接"
            except Exception:
                logger.exception("program_cleanup_failed run_id=%s", self._run_id)
                status, detail = "failed", "停止或恢复头屏异常，请现场确认"
            finally:
                try:
                    if self._steps:
                        # Paused or blocked runs may end long after the last
                        # playback receipt. Keep that elapsed time separate.
                        self._steps[-1] = {**self._steps[-1], "run_total_sec": round(time.monotonic() - self._started, 2)}
                    self.db.update_program_run(self._run_id, self._steps, status, detail)
                except Exception:
                    logger.exception("program_result_persist_failed run_id=%s", self._run_id)
                    status, detail = "failed", "演出记录保存异常，请检查数据库"
                finally:
                    self._release()
            try:
                self.state.publish_event("program", "run_finished", {
                    "program_id": self.pid, "run_id": self._run_id, "name": self.plan["name"],
                    "owner_id": self.owner, "status": status, "detail": detail,
                })
            except Exception:
                logger.exception("program_final_event_failed run_id=%s", self._run_id)
