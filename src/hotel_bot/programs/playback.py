"""Cancellable HDU cue playback. Only RobotService may issue hardware commands."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import logging
import threading
import time
from typing import Any, Callable

from ..robot.backend import RobotBackendError
from ..robot.head_screen import HeadScreenPriority
from ..robot.service import RobotService, SafetyDenied
from ..state import TaskPriority
from .plan import EXPRESSIONS, MOTION_SECONDS, speech_seconds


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
            self._events[event] = time.monotonic()
            self.details["screen"] = "accepted"

    def _clear_screen(self) -> None:
        self.check()
        check_receipt(self.robot.clear_head_screen_source("program"), "screen")

    def _observe(self, channel: str, status: str) -> None:
        # A queued or merely accepted request is not yet audible. Very short
        # phrases can go straight to FINISHED between two status reads.
        with self._receipts:
            now = time.monotonic()
            if channel == "speech" and (status in {"PLAYING", "RUNNING"} or status in SUCCESS):
                self._events.setdefault("speech_start", now)
            if status in SUCCESS:
                self._events.setdefault(f"{channel}_end", now)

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
        res = self.robot.play_tts(text, lang=lang, is_interrupted=True)
        self._track("speech", res, max(10, speech_seconds(text, lang) * 2 + 5))

    def _move(self, gid: str) -> None:
        self.check()
        res = self.robot.perform_gesture(
            gid, priority=TaskPriority.PROGRAM, owner_id=self.owner, cancel_event=self.cancel,
        )
        self._track("motion", res, max(20, MOTION_SECONDS[gid] * 1.6 + 8))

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

    def _group(
        self, *, estimated: float, hold: float = 0, lang: str = "zh", text: str = "",
        screen: str = "", expression: str = "", delay: float = 0, gesture: str = "", countdown: int = 0,
        motion_delay: float = 0, speech_delay: float = 0, screen_delay: float = 0,
        screen_trigger: str = "time", speech_trigger: str = "time", motion_trigger: str = "time",
        timed_screen: bool = False,
    ) -> None:
        self.check()
        if gesture:
            self.robot.check_program_motion()
        # Only the cue clock and verified receipts can release scheduled work.
        # Event times are local to this group, including on replay and retries.
        upcoming: list[Scheduled] = []
        if screen:
            upcoming.append(Scheduled("screen", screen_trigger, screen_delay, lambda: self._screen(screen)))
        if expression:
            upcoming.append(Scheduled("screen", "screen_start", delay,
                                      lambda: self._screen(expression, "expression_start")))
        if timed_screen:
            anchor = "expression_start" if expression else "screen_start"
            upcoming.append(Scheduled("screen", anchor, hold - delay, self._clear_screen))
        if text:
            upcoming.append(Scheduled("speech", speech_trigger, speech_delay, lambda: self._speak(text, lang)))
        if gesture:
            upcoming.append(Scheduled("motion", motion_trigger, motion_delay, lambda: self._move(gesture)))
        if countdown:
            self.publish({"countdown_left": countdown})
            upcoming.append(Scheduled("speech", "time", 0, lambda: self._speak(NUMERALS[lang][countdown], lang)))

        start = time.monotonic()
        self._events = {"time": start}
        simulated = self.mock_limit is not None
        scale = min(1.0, self.mock_limit / estimated) if self.mock_limit is not None and estimated else 1.0
        # The in-memory device immediately returns FINISHED. Space synchronous
        # replies on its compressed clock, where one OS tick can span several
        # scheduled events. Polled receipts and real devices keep their timestamps.
        simulated_lengths = {}
        if simulated and not countdown:
            if text:
                simulated_lengths["speech_end"] = speech_seconds(text, lang) * scale
            if gesture:
                simulated_lengths["motion_end"] = MOTION_SECONDS[gesture] * scale
        tick = 1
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
            if not simulated and tick < countdown and elapsed - tick > 0.85:
                self.details["speech"] = "failed"
                raise CueError("COUNTDOWN_LATE", "倒计时播报延迟，已停止本次合影，请重新就位")
            due = [(self._events[task.trigger] + task.delay * scale, task)
                   for task in upcoming if task.trigger in self._events]
            if upcoming and not due and not self.pending:
                raise CueError("TRIGGER_MISSING", "未收到跟随轨道的回执，已停止推进")
            earliest = min((when for when, _ in due), default=float("inf"))
            if time.monotonic() >= earliest:
                actions = []
                for when, task in due:
                    if when == earliest:
                        upcoming.remove(task)
                        actions.append((task.channel, task.action))
                if any(channel == "motion" for channel, _ in actions):
                    if motion_trigger != "time" or motion_delay:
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
            if not self.pending and not upcoming and tick >= countdown:
                until = self._events.get("screen_start", start) + hold * scale
                if expression:
                    until = max(until, self._events["expression_start"] + scale)
                if simulated:
                    until = max(until, start + estimated * scale)
                if time.monotonic() >= until:
                    return
            self.cancel.wait(0.005 if simulated else 0.04)

    def play(self, step: dict[str, Any]) -> None:
        lang = step.get("lang", "zh")
        gesture = step.get("gesture_id", "")
        screen = step.get("asset_id", "")
        text = step.get("text", "")
        expression = EXPRESSIONS.get(step.get("expression_id", ""), "") if step["type"] == "scene" else ""
        try:
            if not gesture:
                self.check()
                self.robot.check_program_output()
            if step["type"] == "countdown_photo":
                prompt = step["prompt_text"]
                if gesture:
                    self.robot.check_program_motion()
                if prompt:
                    self._group(estimated=speech_seconds(prompt, lang), lang=lang, text=prompt)
                seconds = step["countdown_sec"]
                delay = step["motion_delay_sec"] if gesture else 0
                self._group(
                    estimated=max(seconds, MOTION_SECONDS.get(gesture, 0) + delay), hold=seconds, lang=lang,
                    screen=screen, gesture=gesture, countdown=seconds, motion_delay=delay,
                )
                self.publish({"countdown_left": 0})
            else:
                delay = step.get("expression_delay_sec", 0)
                if expression and not screen:
                    screen, expression = expression, ""
                screen_delay = step.get("screen_delay_sec", 0)
                hold = max(step["duration_sec"], delay + 1 if expression else 0)
                if screen and not (gesture or text or hold):
                    hold = 2.0
                self._group(
                    estimated=step["estimated_sec"], hold=hold, lang=lang, text=text,
                    screen=screen, expression=expression, delay=delay, gesture=gesture,
                    screen_delay=screen_delay, speech_delay=step.get("speech_delay_sec", 0),
                    motion_delay=step.get("motion_delay_sec", 0),
                    screen_trigger=step.get("screen_trigger", "time"), speech_trigger=step.get("speech_trigger", "time"),
                    motion_trigger=step.get("motion_trigger", "time"), timed_screen=step.get("screen_end") == "timed",
                )
        except SafetyDenied as exc:
            if gesture:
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
