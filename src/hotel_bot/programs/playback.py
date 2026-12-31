"""Cancellable HDU cue playback. Only RobotService may issue hardware commands."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import partial
import logging
import threading
import time
from typing import Any, Callable

from ..robot.backend import RobotBackendError
from ..robot.head_screen import HeadScreenPriority
from ..robot.service import RobotService, SafetyDenied
from ..state import TaskPriority
from .plan import EXPRESSIONS, has_motion, layers_of, speech_seconds, track_windows


logger = logging.getLogger(__name__)
NUMERALS = {
    "zh": "零 一 二 三 四 五 六 七 八 九 十".split(),
    "en": "zero one two three four five six seven eight nine ten".split(),
    "ja": "ゼロ いち に さん よん ご ろく なな はち きゅう じゅう".split(),
    "ko": "영 하나 둘 셋 넷 다섯 여섯 일곱 여덟 아홉 열".split(),
}
SAFETY_ERRORS = frozenset({
    "CLEARANCE_BLOCKED", "CLEARANCE_UNAVAILABLE", "MOTION_PAUSED", "MOTION_UNSAFE", "TELEMETRY_UNAVAILABLE",
    "ESTOP_ACTIVE", "ESTOP_LATCHED", "ESTOP_UNCONFIRMED", "ROBOT_CHARGING", "CHARGING_UNCONFIRMED",
    "LOW_BATTERY", "NON_1F_FLOOR", "FLOOR_UNCONFIRMED", "LOCALIZATION_UNAVAILABLE", "MOTION_NOT_AUTHORIZED",
    "STOP_UNCONFIRMED",
})
SUCCESS = {"FINISHED", "COMPLETED", "SUCCEEDED"}
IN_PROGRESS = {"STARTED", "QUEUED", "PLAYING", "RUNNING", "ACCEPTED", "PENDING"}


class Interrupted(Exception):
    """The director or a higher priority safety task interrupted the cue."""


class CueError(Exception):
    def __init__(self, code: str, detail: str, distance: float | None = None):
        self.code = code
        self.detail = detail
        self.distance = distance
        super().__init__(detail)


@dataclass
class Pending:
    key: str
    deadline: float


@dataclass
class Scheduled:
    channel: str
    trigger: str
    delay: float
    action: Callable[[], None]
    scope: str


def check_receipt(res: dict[str, Any], channel: str) -> str:
    status = str(res.get("tts_status") or res.get("status") or "STARTED").upper()
    if res.get("ok") is not True or res.get("error") or res.get("accepted") is False or status not in SUCCESS | IN_PROGRESS:
        code = str(res.get("error") or f"{channel.upper()}_FAILED")
        title = {"screen": "头屏", "speech": "语音", "motion": "动作"}[channel]
        raise CueError(code, str(res.get("detail") or f"{title}执行失败（{code}）"), res.get("min_obstacle_m"))
    return status


class Playback:
    def __init__(
        self, robot: RobotService, owner_id: str, cancel: threading.Event,
        publish: Callable[[dict[str, Any]], None], *, mock_limit: float | None,
    ):
        self.robot = robot
        self.owner = owner_id
        self.cancel = cancel
        self.publish = publish
        self.mock_limit = mock_limit
        self.pending: dict[str, Pending] = {}
        self._events: dict[str, float] = {}
        self._receipts = threading.Lock()
        self._scope: dict[str, str] = {}
        self._speech_order: dict[str, int] = {}
        self.speaking = False
        self.details: dict[str, str] = {}

    def check(self) -> None:
        if self.cancel.is_set() or self.robot.state.motion_paused or not self.robot.state.can_run_under_owner(self.owner):
            raise Interrupted

    def _screen(self, asset_id: str, event: str = "screen_start") -> None:
        self.check()
        res = self.robot.play_head_screen(asset_id, layer=HeadScreenPriority.PROGRAM, source="program")
        check_receipt(res, "screen")
        if res.get("deferred"):
            raise CueError("SCREEN_OCCUPIED", "安全提示正在占用头屏，请安全确认后重试")
        if isinstance(res.get("result"), dict):
            check_receipt(res["result"], "screen")
        with self._receipts:
            self._events[self._scope["screen"] + event] = time.monotonic()
            self.details["screen"] = "accepted"

    def _clear_screen(self) -> None:
        self.check()
        check_receipt(self.robot.clear_head_screen_source("program"), "screen")

    def _observe(self, channel: str, status: str) -> None:
        # A queued or merely accepted request is not yet audible. Very short
        # phrases can go straight to FINISHED between two status reads.
        line = None
        with self._receipts:
            now = time.monotonic()
            if channel == "speech" and (status in {"PLAYING", "RUNNING"} or status in SUCCESS):
                event = self._scope[channel] + "speech_start"
                if event not in self._events:
                    self._events[event] = now
                    if len(self._speech_order) > 1:
                        line = self._speech_order[self._scope[channel]]
            if status in SUCCESS:
                self._events.setdefault(self._scope[channel] + f"{channel}_end", now)
        if line is not None:
            self.publish({"speech_index": line})

    def _track(self, channel: str, result: dict[str, Any], timeout: float) -> None:
        self.check()
        status = check_receipt(result, channel)
        self._observe(channel, status)
        if status in SUCCESS:
            self._complete(channel)
            return
        key = result.get("trace_id" if channel == "speech" else "cmd_id")
        if not isinstance(key, str) or not key:
            raise CueError("RECEIPT_MISSING", "未收到机器人指令编号，请确认现场状态")
        with self._receipts:
            self.pending[channel] = Pending(key, time.monotonic() + timeout)
            self.details[channel] = "started"

    def _complete(self, channel: str) -> None:
        with self._receipts:
            self.pending.pop(channel, None)
            self.details[channel] = "completed"
        if channel == "speech" and self.speaking:
            self.robot.program_speech_finished()
            self.speaking = False

    def _speak(self, text: str, lang: str) -> None:
        self.check()
        self.speaking = True
        res = self.robot.play_tts(text, lang=lang, is_interrupted=True, authorize=self.check)
        self._track("speech", res, max(10, speech_seconds(text, lang) * 2 + 5))

    def _move(self, gid: str, seconds: float) -> None:
        self.check()
        res = self.robot.perform_gesture(
            gid, priority=TaskPriority.PROGRAM, owner_id=self.owner, cancel_event=self.cancel,
        )
        self._track("motion", res, max(20, seconds * 1.6 + 8))

    def _poll(self) -> None:
        for channel, command in list(self.pending.items()):
            self.check()
            if time.monotonic() >= command.deadline:
                self.details[channel] = "failed"
                raise CueError(f"{channel.upper()}_TIMEOUT", "机器人未在预期时间内确认完成，已请求停止")
            try:
                result = self.robot.program_channel_status(channel, command.key)
                key = result.get("trace_id" if channel == "speech" else "cmd_id")
                if key != command.key:
                    raise CueError("RECEIPT_MISMATCH", "收到不同指令的回执，已停止推进")
                status = check_receipt(result, channel)
                self._observe(channel, status)
                if status in SUCCESS:
                    self._complete(channel)
            except RobotBackendError as exc:
                if exc.code in ("POLL_RATE_LIMITED", "TASK_PENDING"):
                    continue
                if channel == "motion" and exc.code in ("STOP_UNCONFIRMED", "INTERRUPTED"):
                    self.details[channel] = "blocked"
                    raise CueError("STOP_UNCONFIRMED", "动作停止尚未确认，请保持距离，必要时立即使用硬件急停") from exc
                self.details[channel] = "failed"
                raise
            except CueError:
                self.details[channel] = "failed"
                raise

    def _execute(self, channel: str, action: Callable[[], None]) -> None:
        try:
            action()
        except (CueError, SafetyDenied, RobotBackendError) as exc:
            with self._receipts:
                self.details[channel] = "blocked" if exc.code in SAFETY_ERRORS else "failed"
            raise
        except Interrupted:
            with self._receipts:
                self.details[channel] = "interrupted"
            raise
        except Exception:
            with self._receipts:
                self.details[channel] = "failed"
            logger.exception("program_channel_exception channel=%s", channel)
            raise

    def _start_channels(self, actions: list[tuple[str, Callable[[], None]]]) -> None:
        if len(actions) == 1:
            self._execute(*actions[0])
        elif actions:
            # Starts are concurrent. Join every submission before aborting or
            # handing the stage to another owner, even when one channel fails.
            with ThreadPoolExecutor(max_workers=len(actions), thread_name_prefix="hotel-cue") as pool:
                futures = [pool.submit(self._execute, channel, action) for channel, action in actions]
            failures = [exc for future in futures if (exc := future.exception()) is not None]
            if failures:
                # Collect every outcome even if another channel has already
                # failed. The director must see a safety block first.
                for exc in failures:
                    if getattr(exc, "code", None) in SAFETY_ERRORS:
                        raise exc
                raise next((exc for exc in failures if not isinstance(exc, Interrupted)), failures[0])

    def _group(self, parts: list[dict[str, Any]], estimated: float, countdown: int = 0) -> None:
        """One clock, three physical output queues. Receipt events belong to one layer only."""
        self.check()
        if any(s.get("gesture_id") for s in parts):
            self.robot.check_program_motion()
        simulated = self.mock_limit is not None
        scale = min(1.0, self.mock_limit / estimated) if self.mock_limit is not None and estimated else 1.0
        lanes: dict[str, list[Scheduled]] = {"screen": [], "speech": [], "motion": []}
        simulated_lengths: dict[str, float] = {}
        windows = [track_windows(s) for s in parts]
        # Sequence by clip position, independent of insertion order. A screen
        # owns its lane through its cut and optional clear, never beyond the next clip.
        for channel, queue in lanes.items():
            order = sorted((w[channel][0], i) for i, w in enumerate(windows) if channel in w)
            if channel == "speech":
                self._speech_order = {f"{index}:": pos for pos, (_, index) in enumerate(order)}
            for _, i in order:
                s = parts[i]
                scope = f"{i}:"
                trigger = s.get(f"{channel}_trigger", "time")
                trigger = trigger if trigger == "time" else scope + trigger
                offset = s.get(f"{channel}_delay_sec", 0)
                if channel == "screen":
                    asset = s.get("asset_id") or EXPRESSIONS[s["expression_id"]]
                    queue.append(Scheduled(channel, trigger, offset, partial(self._screen, asset), scope))
                    cut = s.get("expression_delay_sec", 0)
                    if cut:
                        expression = EXPRESSIONS[s["expression_id"]]
                        queue.append(Scheduled(channel, scope + "screen_start", cut,
                                               partial(self._screen, expression, "expression_start"), scope))
                    anchor = scope + ("expression_start" if cut else "screen_start")
                    hold = max(s["duration_sec"] - cut, 1 if cut else 0)
                    release = self._clear_screen if s.get("screen_end") == "timed" else self.check
                    queue.append(Scheduled(channel, anchor, hold, release, scope))
                elif channel == "speech":
                    queue.append(Scheduled(channel, trigger, offset, partial(self._speak, s["text"], s["lang"]), scope))
                    simulated_lengths[scope + "speech_end"] = s["speech_sec"] * scale
                else:
                    queue.append(Scheduled(channel, trigger, offset, partial(self._move, s["gesture_id"], s["motion_sec"]), scope))
                    simulated_lengths[scope + "motion_end"] = s["motion_sec"] * scale
        if countdown:
            self.publish({"countdown_left": countdown})
            lang = parts[0]["lang"]
        start = time.monotonic()
        self._events = {"time": start}
        minimum = estimated if simulated else max(s["duration_sec"] for s in parts)
        tick = 1
        counting = bool(countdown)
        next_poll = 0.0
        next_safety = start + (0.03 if simulated else 0.35)
        while True:
            self.check()
            now = time.monotonic()
            if now >= next_safety and ("motion" in self.pending or not simulated):
                if "motion" in self.pending:
                    self.robot.check_program_motion()
                elif not simulated:
                    self.robot.check_program_output()
                next_safety = now + (0.03 if simulated else 0.35)
            if self.pending and now >= next_poll:
                self._poll()
                next_poll = now + (0.01 if simulated else 0.2)
            # A slow status read or a still-speaking previous number can leave
            # the one-shot screen ahead of the voice. Stop before dispatching
            # a delayed pose or a burst of catch-up numbers.
            elapsed = time.monotonic() - start
            if counting and tick >= countdown and elapsed >= countdown * scale:
                # A long photo pose or a late completion receipt must not
                # leave the photographer's shutter prompt on screen.
                self.publish({"countdown_left": 0})
                counting = False
            if not simulated and tick < countdown and elapsed - tick > 0.85:
                self.details["speech"] = "failed"
                raise CueError("COUNTDOWN_LATE", "倒计时播报延迟，已停止本次合影，请重新就位")
            # A late receipt blocks only the affected lane. Never replace a
            # pending cmd_id / trace_id or release a follower on an estimate.
            heads = [queue[0] for channel, queue in lanes.items() if queue and channel not in self.pending]
            due = [(self._events[task.trigger] + task.delay * scale, task)
                   for task in heads if task.trigger in self._events]
            if heads and not due and not self.pending:
                raise CueError("TRIGGER_MISSING", "未收到跟随轨道的回执，已停止推进")
            earliest = min((when for when, _ in due), default=float("inf"))
            if time.monotonic() >= earliest:
                actions = []
                for when, task in due:
                    if when == earliest:
                        lanes[task.channel].pop(0)
                        self._scope[task.channel] = task.scope
                        actions.append((task.channel, task.action))
                if any(channel == "motion" for channel, _ in actions):
                    self.robot.check_program_motion()
                    next_safety = 0
                before = set(self._events) if simulated else None
                self._start_channels(actions)
                if before is not None:
                    for event in self._events.keys() - before:
                        self._events[event] = earliest + simulated_lengths.get(event, 0)
                next_poll = 0
                continue
            if tick < countdown and elapsed >= tick * scale and "speech" not in self.pending:
                remaining = countdown - tick
                self.publish({"countdown_left": remaining})
                self._execute("speech", lambda: self._speak(NUMERALS[lang][remaining], lang))
                tick += 1
                next_poll = 0
                continue
            if not self.pending and not any(lanes.values()) and tick >= countdown:
                if time.monotonic() >= start + minimum * scale:
                    return
            self.cancel.wait(0.005 if simulated else 0.04)

    def play(self, step: dict[str, Any]) -> None:
        try:
            self.check()
            if not has_motion(step):
                self.robot.check_program_output()
            if step["type"] == "countdown_photo":
                lang = step["lang"]
                if has_motion(step):
                    self.robot.check_program_motion()
                if step["prompt_text"]:
                    self._group([{"text": step["prompt_text"], "lang": lang, "speech_sec": step["prompt_sec"],
                                  "duration_sec": 0}], step["prompt_sec"])
                seconds = step["countdown_sec"]
                photo = {**step, "duration_sec": seconds, "text": NUMERALS[lang][seconds], "speech_sec": 1}
                self._group([photo], step["estimated_sec"] - step["prompt_sec"], seconds)
            else:
                self._group(layers_of(step), step["estimated_sec"])
        except SafetyDenied as exc:
            if has_motion(step):
                self.details["motion"] = "blocked"
            raise CueError(exc.code, exc.message, exc.min_obstacle_m) from exc
        except RobotBackendError as exc:
            raise CueError(exc.code, exc.detail or exc.code) from exc
        finally:
            for channel in self.pending:
                if self.details[channel] == "started":
                    self.details[channel] = "interrupted"
            if self.speaking:
                self.robot.program_speech_finished()
                self.speaking = False
