"""Thin LinkSoul + Volcengine 2.0 SAUC voice adapter with echo guard, moving rejection, and error recovery.

Supports both `audio2llm` (raw PCM -> VolcRealtimeAsr) and `asr2llm` callbacks selected
via `HOTEL_INPUT_MODE`. Degrades gracefully when --no-voice, --mock, or SDK/credentials
are absent.
"""

from __future__ import annotations

from contextlib import nullcontext
from difflib import SequenceMatcher
import json
import logging
import math
import re
from dataclasses import dataclass, field, replace
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from ..checkin import is_kiosk_stop
from ..config import Settings
from .engine import DialogueEngine
from .privacy import private_text


logger = logging.getLogger(__name__)
_SDK_CREATION_LOCK = threading.Lock()


@dataclass(frozen=True)
class _RouteContext:
    generation: int
    owner: str
    revision: str
    captured_at: float = field(compare=False)
    checkin: bool = False


_ECHO_PUNCT_RE = re.compile(r"[\s.,!?;:'\"`~\-\(\)\[\]{}。，！？；：、…—·《》「」『』]+")
_DEPARTURE_CUE_PHRASING_RE = re.compile(
    r"(?:带您(?:前往|到|去|走一段)|先返回迎宾原点|我(?:先|这就)回迎宾处|请(?:随|跟)我来|"
    r"\b(?:i\s+will\s+guide\s+you\s+to|let\s+me\s+guide\s+you\s+to|"
    r"(?:returning|i['’]ll\s+head\s+back)\s+to\s+the\s+welcome\s+(?:origin|area)|please\s+follow\s+me|"
    r"guide\s+you\s+on\s+a\s+lobby\s+tour|guide\s+you\s+sequentially)\b|"
    r"(?:まで|前まで|順に)ご案内(?:いた)?します|承ります。ご案内いたします|ウェルカム原点へ戻ります|ロビーに戻ります|"
    r"안내해\s*드리겠습니다|모셔다드릴게요|환영\s*위치로\s*돌아가겠습니다|로비 안내 공간으로 돌아갈게요)",
    re.IGNORECASE,
)


def _dialogue_screen_layer() -> int:
    try:
        from ..robot.head_screen import HeadScreenPriority
        return int(HeadScreenPriority.DIALOGUE)
    except ImportError:
        return 4


def _emit_llm_delta(response: Any, event_id: str, item_id: str, chunk: str) -> bool:
    fn = getattr(response, "on_llm_item_delta", None) or getattr(response, "on_vlm_item_delta", None)
    if callable(fn):
        return fn(event_id, item_id, chunk) is not False
    raise AttributeError("response object missing on_llm_item_delta / on_vlm_item_delta")


def _emit_llm_item_done(response: Any, event_id: str, item_id: str) -> bool:
    fn = getattr(response, "on_llm_item_done", None) or getattr(response, "on_vlm_item_done", None)
    if callable(fn):
        return fn(event_id, item_id) is not False
    raise AttributeError("response object missing on_llm_item_done / on_vlm_item_done")


def _emit_llm_done(response: Any, event_id: str) -> bool:
    fn = getattr(response, "on_llm_done", None) or getattr(response, "on_vlm_done", None)
    if callable(fn):
        return fn(event_id) is not False
    raise AttributeError("response object missing on_llm_done / on_vlm_done")


class LinkSoulAdapter:
    """Connects LinkSoul AgentSDK voice callbacks directly to DialogueEngine."""

    def __init__(
        self,
        settings: Settings,
        engine: DialogueEngine,
        *,
        mode: str | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.settings = settings
        self.engine = engine
        raw_mode = (mode or getattr(settings, "input_mode", "audio2llm") or "audio2llm").strip().lower()
        self.mode = raw_mode if raw_mode in ("audio2llm", "asr2llm") else "audio2llm"
        self._clock = clock
        self._lifecycle_lock = threading.Lock()
        self._sdk: Any | None = None
        self.active = False

        # Echo guard, TTS state tracking & moving rejection matching verified V1 M13.5 behavior.
        self._state_lock = threading.RLock()
        self._turn_lock = threading.Lock()
        # SDK output callbacks may not run concurrently. Never hold this lock
        # for recognition, dialogue, braking, telemetry or motion authorization.
        self._output_lock = threading.RLock()
        self._feedback_round = ""
        self._feedback_final = ""
        self._feedback_item: tuple[Any, str, str] | None = None
        self._turn_generation = 0
        self._control_events: dict[tuple[str, str, str], float] = {}
        self.tts_state: str | None = None
        self.tts_state_updated_at: float | None = None
        self._tts_ended_at: float | None = None
        self._last_reply_chars: int = 0
        self._last_reply_text: str = ""
        self._tts_echo_guard_until: float = 0.0
        self._external_tts_guard_until: float = 0.0
        self._bot_reply_tts_until: float = 0.0
        self._turn_in_progress = 0
        self._linksoul_busy_until: float = 0.0
        self._last_reply_was_nav_cue: bool = False
        self._last_pose: tuple[float, float, float] | None = None
        self._moving_until: float = 0.0
        self._moving_checker: Callable[[], bool] | None = None
        self._nav_mode_checker: Callable[[], str] | None = None
        self._return_pause_handler: Callable[[str], dict[str, Any]] | None = None
        self._chat_activity_observer: Callable[[bool], None] | None = None
        self._active_asr_sessions: dict[tuple[str, str], list[Any]] = {}
        self._asr_lock = threading.RLock()
        self._asr_generation = 0
        self._finishing_asr: dict[tuple[str, str], Any] = {}
        self._finishing_checkin_audio: dict[object, str] = {}
        self._checkin_audio_reply: tuple[str, str, object] | None = None
        self._greet_signal_seen = False

        robot_svc = getattr(engine, "robot_service", None)
        set_nav_cue = getattr(robot_svc, "set_nav_cue_checker", None)
        if callable(set_nav_cue):
            set_nav_cue(self.is_nav_departure_cue_only)

    @property
    def ignore_while_speaking(self) -> bool:
        return bool(getattr(self.settings, "ignore_while_speaking", True))

    def _dynamic_echo_guard_sec(self, text: str) -> float:
        max_sec = max(2.0, float(getattr(self.settings, "tts_playing_max_sec", 8.0)))
        return min(max_sec, max(2.0, len((text or "").strip()) * 0.18 + 1.8))

    def arm_tts_echo_guard(self, sec: float = 2.0) -> None:
        with self._state_lock:
            self._tts_echo_guard_until = max(
                self._tts_echo_guard_until,
                self._clock() + max(0.0, float(sec)),
            )

    def notify_external_tts(self, text: str, lang: str = "zh") -> None:
        """Called by RobotService whenever AimDK plays local TTS so voice input suppresses echo.

        CRITICAL: Updates ONLY `_tts_echo_guard_until` and `_external_tts_guard_until`, NEVER
        `_linksoul_busy_until`, so RobotService arrival dwell never mistakes its own AimDK
        echo guard for LinkSoul speech.
        """
        guard_sec = self._dynamic_echo_guard_sec(text)
        now = self._clock()
        with self._state_lock:
            clean = (text or "").strip()
            self._last_reply_chars = len(clean)
            self._last_reply_text = clean
            self._last_reply_was_nav_cue = False
            self._external_tts_guard_until = max(
                self._external_tts_guard_until,
                now + max(0.0, float(guard_sec)),
            )
        self.arm_tts_echo_guard(guard_sec)
        logger.debug("voice_external_tts_echo_guard lang=%s chars=%d sec=%.2f", lang, len(text or ""), guard_sec)

    def notify_external_tts_done(self) -> None:
        """Tighten echo-guard tail to <=1.2s once AimDK finishes local TTS playback."""
        with self._state_lock:
            tail = self._clock() + 1.2
            if self._tts_echo_guard_until > tail:
                self._tts_echo_guard_until = tail
            if self._external_tts_guard_until > tail:
                self._external_tts_guard_until = tail

    def _is_bot_or_external_tts_active(self) -> bool:
        """Return True when our own bot reply TTS or AimDK external TTS guard is active."""
        now = self._clock()
        with self._state_lock:
            return (now < self._bot_reply_tts_until) or (now < self._external_tts_guard_until)

    def _has_active_nav(self, nav_mode: str | None = None) -> bool:
        """Return True when robot is in outbound/returning/return_paused/dwelling/SPEAKING_ARRIVAL."""
        mode = nav_mode if nav_mode is not None else self._get_nav_mode()
        if mode != "idle":
            return True
        active = self.engine.state.get_active_task()
        return bool(
            isinstance(active, dict)
            and str(active.get("kind") or "") == "nav"
        )

    def _route_context(self) -> _RouteContext:
        """Bind movement-authorizing audio to the route and latest stop at capture time."""
        with self._state_lock:
            generation = self._turn_generation
        active = self.engine.state.get_active_task() or {}
        return _RouteContext(generation, str(active.get("owner_id") or ""),
                             self.engine.state.motion_revision, self._clock(),
                             active.get("kind") == "checkin" or bool(self.engine.state.privacy_session_id))

    def _current_capture(self, captured: _RouteContext) -> bool:
        return captured == self._route_context() and 0 <= self._clock() - captured.captured_at < 60

    def _remember_speech(self, text: str, *, navigation: bool = False) -> None:
        now = self._clock()
        guard = self._dynamic_echo_guard_sec(text)
        with self._state_lock:
            self._last_reply_chars = len(text)
            self._last_reply_text = text.strip()
            self._last_reply_was_nav_cue = navigation
            self._linksoul_busy_until = max(self._linksoul_busy_until, now + guard)
            self._bot_reply_tts_until = max(self._bot_reply_tts_until, now + guard + 2.0)
            self._tts_echo_guard_until = max(self._tts_echo_guard_until, now + guard)

    def _safety_output(self, send: Callable[[], None], *, fallback: Callable[[], None]) -> None:
        """A stalled regular SDK callback must not hold up the next voice brake."""
        finished = threading.Event()

        def guarded() -> None:
            try:
                with self._output_lock:
                    send()
            except Exception:
                logger.exception("voice_safety_feedback_failed")
                fallback()
            finally:
                finished.set()

        threading.Thread(target=guarded, name="hotel-voice-safety", daemon=True).start()
        # Fast callbacks usually finish inline from the SDK's perspective. A stuck
        # callback never owns the input thread or a navigation/telemetry lock.
        finished.wait(0.02)

    def _send_stop_reply(self, result: Any, event_id: str, response: Any, cleaned: str,
                         report_asr: bool, item_id_factory: Callable[[], str] | None,
                         current: Callable[[], bool], offer_delivery: object | None = None) -> str:
        """Merge duplicates on the service round, not the most recent SDK event.

        For a pending stop keep a single SDK item open. The completion callback
        supplies its last delta and closes the item exactly once.
        """
        service = self.engine.robot_service
        outcome = result.tool_results[0] if result.tool_results else {}
        token = outcome.get("stop_id")
        future = service.stop_feedback(token) if token else None
        urgent = result.intent == "emergency"
        item_id = item_id_factory() if callable(item_id_factory) else uuid4().hex

        def valid() -> bool:
            if token:
                return future is not None and service.stop_feedback(token) is future
            return current()

        def fallback() -> None:
            # A rejected SDK transcript isn't permission to abandon the final warning.
            # Run local speech outside all SDK locks and only for this stop round.
            def speak() -> None:
                try:
                    with self._output_lock:
                        if not valid() or (token and self._feedback_final == token):
                            return
                        if token:
                            self._feedback_final = token
                            self._feedback_round = token
                            self._feedback_item = None
                    message = result.reply
                    if future:
                        final = self.engine.stop_reply(result.intent, result.lang, future.result())
                        message = (result.reply + " " + final) if urgent and outcome.get("error") == "GUEST_STOPPING" else (
                            result.reply if urgent else final)
                    if valid():
                        spoken = service.play_tts(message, lang=result.lang, is_interrupted=True)
                        if not spoken.get("ok"):
                            logger.error("voice_stop_local_feedback_rejected intent=%s code=%s", result.intent, spoken.get("error"))
                except Exception:
                    logger.exception("voice_stop_local_feedback_failed")

            def enqueue(*_: Any) -> None:
                threading.Thread(target=speak, name="hotel-local-stop-tts", daemon=True).start()
            if future is not None:
                future.add_done_callback(enqueue)
            else:
                enqueue()

        def send() -> None:
            if not valid():
                return
            if token and self._feedback_round == token:
                if urgent and self._feedback_item:
                    # Upgrade the still-open item instead of creating two callbacks
                    # competing to finish the same safety round.
                    previous, event, item = self._feedback_item
                    self._remember_speech(result.reply)
                    _emit_llm_delta(previous, event, item, result.reply)
                    return
                if not urgent:
                    return
            if report_asr and hasattr(response, "on_asr_final"):
                if response.on_asr_final(event_id, cleaned) is False:
                    logger.warning("voice_safety_asr_rejected intent=%s", result.intent)
                    if token:
                        self._feedback_round = token
                    fallback()
                    return
            if not valid():
                return
            response.on_interrupt(event_id, "chat", None)
            if not valid():
                return
            if token:
                self._feedback_round = token
                self._feedback_item = (response, event_id, item_id)
            pending = outcome.get("error") == "GUEST_STOPPING" and future is not None
            accepted = True

            def finish(final: dict[str, Any], *, delayed: bool = False) -> None:
                if not valid() or (token and self._feedback_final == token):
                    return
                message = (self.engine.stop_reply(result.intent, result.lang, final, offer_change=current())
                           if delayed or result.intent == "stop_hold" and token else result.reply.strip())
                if not valid():
                    return
                self._remember_speech(message)
                delivered = _emit_llm_delta(response, event_id, item_id, message) and accepted
                if not valid():
                    return
                delivered = _emit_llm_item_done(response, event_id, item_id) and delivered
                if not valid():
                    return
                delivered = _emit_llm_done(response, event_id) and delivered
                if not delivered:
                    logger.warning("voice_safety_output_rejected intent=%s", result.intent)
                    fallback()
                    return
                if token:
                    self._feedback_final = token
                    self._feedback_item = None
                    if offer_delivery is not None and current() and valid() and result.intent == "stop_hold":
                        self.engine.mark_change_delivered(offer_delivery, message)
                if delayed:
                    logger.info("voice_stop_feedback intent=%s ok=%s", result.intent, final.get("ok"))

            if not pending:
                finish(outcome)
            elif future.done() and not urgent:
                finish(future.result(), delayed=True)
            elif valid():
                text = result.reply.strip()
                self._remember_speech(text)
                accepted = _emit_llm_delta(response, event_id, item_id, text)
                future.add_done_callback(lambda done: self._safety_output(
                    lambda: finish(done.result(), delayed=True), fallback=fallback,
                ))

        self._safety_output(send, fallback=fallback)
        return "replied"

    def is_voice_busy(self) -> bool:
        """Include kiosk speech still being recognized, before the dialogue turn starts."""
        if self._is_tts_actively_playing():
            return True
        with self._state_lock:
            if self._turn_in_progress or self._clock() < self._linksoul_busy_until:
                return True
        with self._asr_lock:
            if not self._finishing_checkin_audio and not self._active_asr_sessions:
                return False
            revision = self.engine.state.motion_revision
            return revision in self._finishing_checkin_audio.values() or any(
                entry[3].checkin and entry[3].revision == revision for entry in self._active_asr_sessions.values()
            )

    def is_nav_departure_cue_only(self) -> bool:
        """Return True when the active/recent LinkSoul utterance is only a successful nav departure cue."""
        with self._state_lock:
            if self._turn_in_progress:
                return False
            return bool(self._last_reply_was_nav_cue)

    def set_moving_checker(self, cb: Callable[[], bool] | None) -> None:
        """Attach external motion-status predicate (e.g. `robot.is_navigating`)."""
        with self._state_lock:
            self._moving_checker = cb

    def set_nav_mode_checker(self, cb: Callable[[], str] | None) -> None:
        """Attach mode-aware nav checker (`outbound|returning|return_paused|dwelling|idle`)."""
        with self._state_lock:
            self._nav_mode_checker = cb

    def set_return_pause_handler(self, cb: Callable[[str], dict[str, Any]] | None) -> None:
        """Attach handler invoked to synchronously brake an empty return for guest conversation."""
        with self._state_lock:
            self._return_pause_handler = cb

    def set_conversation_activity_observer(self, cb: Callable[[bool], None] | None) -> None:
        """Attach observer notified with `is_farewell` after each non-noise spoken reply."""
        with self._state_lock:
            self._chat_activity_observer = cb

    def _get_nav_mode(self) -> str:
        with self._state_lock:
            checker = self._nav_mode_checker
        if callable(checker):
            try:
                mode = str(checker() or "idle")
                if mode in ("outbound", "returning", "return_paused", "arrival", "dwelling", "idle",
                            "guest_stopping", "stop_unconfirmed", "waiting_guest", "guest_resuming"):
                    return mode
            except Exception:
                logger.debug("voice_nav_mode_checker_failed")
        return "outbound" if self.is_robot_moving() else "idle"

    def _invoke_return_pause(self, reason: str) -> dict[str, Any] | None:
        with self._state_lock:
            handler = self._return_pause_handler
        if callable(handler):
            try:
                return handler(reason)
            except Exception:
                logger.exception("voice_return_pause_handler_failed reason=%s", reason)
                return {"ok": False, "error": "STOP_UNCONFIRMED", "stop_unconfirmed": True}
        return None

    def _notify_chat_activity(self, is_farewell: bool) -> None:
        with self._state_lock:
            obs = self._chat_activity_observer
        if callable(obs):
            try:
                obs(is_farewell)
            except Exception:
                logger.debug("voice_chat_activity_observer_failed")

    def is_robot_moving(self) -> bool:
        """Return True if pose telemetry or RobotService reports active navigation."""
        with self._state_lock:
            if self._clock() < self._moving_until:
                return True
            checker = self._moving_checker
        if callable(checker):
            try:
                return bool(checker())
            except Exception:
                logger.debug("voice_moving_checker_failed")
        return False

    def _is_tts_actively_playing(self, *, require_guard: bool = False) -> bool:
        with self._state_lock:
            if self.tts_state != "playing":
                return False
            if not require_guard and not self.ignore_while_speaking:
                self.tts_state = "interrupted"
                self.tts_state_updated_at = self._clock()
                return False
            updated_at = self.tts_state_updated_at
            if updated_at is None:
                return True
            base_max = max(1.0, float(getattr(self.settings, "tts_playing_max_sec", 8.0)))
            last_chars = self._last_reply_chars
            if last_chars > 0:
                dynamic_cap = max(base_max, min(30.0, last_chars * 0.22 + 3.0))
                guard_sec = min(dynamic_cap, max(2.0, last_chars * 0.22 + 2.5))
            else:
                guard_sec = base_max
            elapsed = self._clock() - updated_at
            if elapsed > guard_sec:
                logger.info("voice_tts_state_stale_cleared elapsed_s=%.2f guard_s=%.2f", elapsed, guard_sec)
                self.tts_state = "idle_timeout"
                self.tts_state_updated_at = self._clock()
                return False
            return True

    def is_speaking_or_echo_guard(self) -> bool:
        if not self.ignore_while_speaking:
            return False
        if self._is_tts_actively_playing():
            return True
        with self._state_lock:
            return self._clock() < self._tts_echo_guard_until

    def _capture_overlaps_speech(self, context: _RouteContext) -> bool:
        """The kiosk prompts quote commands. Overlap cannot authorize a step or a departure."""
        if self._is_tts_actively_playing(require_guard=context.checkin):
            return True
        if not context.checkin:
            return False
        with self._state_lock:
            return self._clock() < max(self._tts_echo_guard_until, self._external_tts_guard_until)

    def handle_state(self, agent_id: str, event_id: str, state_name: str, state_value: Any) -> None:
        """Update TTS echo guard and pose awareness from LinkSoul on_state callbacks."""
        try:
            payload = json.loads(state_value) if isinstance(state_value, str) else (
                state_value if isinstance(state_value, dict) else {}
            )
        except ValueError:
            logger.debug("voice_state_unparseable name=%s", state_name)
            return

        if state_name == "tts_status":
            tts_state = payload.get("state")
            if isinstance(tts_state, str) and tts_state:
                now = self._clock()
                with self._state_lock:
                    previous = self.tts_state
                    self.tts_state = tts_state
                    self.tts_state_updated_at = now
                if tts_state == "playing":
                    with self._state_lock:
                        self._linksoul_busy_until = max(self._linksoul_busy_until, now + 1.5)
                    self.arm_tts_echo_guard(1.5)
                elif tts_state in ("finished", "idle", "interrupted", "failed"):
                    with self._state_lock:
                        self._last_reply_was_nav_cue = False
                        if previous == "playing" or tts_state == "failed":
                            self._linksoul_busy_until = now
                            self._tts_ended_at = now
                            is_bot_reply = now < self._bot_reply_tts_until
                            self._bot_reply_tts_until = 0.0
                            # Bot-emitted replies keep a 1.0s echo tail; unsolicited short wake-up acks
                            # ("我在呢") and failed TTS only need a 0.15s tail so immediate requests aren't dropped.
                            tail_sec = 0.15 if tts_state == "failed" else (1.0 if is_bot_reply else 0.15)
                            self._tts_echo_guard_until = now + tail_sec
                    if tts_state in ("failed", "interrupted") and self.engine.checkin:
                        with self._state_lock:
                            reply = self._checkin_audio_reply
                        if reply and reply[:2] == (agent_id, event_id):
                            self.engine.checkin.invalidate_checkin_offer(failed_delivery=reply[2])
                        elif not reply or not event_id:
                            self.engine.checkin.invalidate_checkin_offer()
                    notify_fn = getattr(
                        getattr(self.engine, "robot_service", None),
                        "notify_external_tts_activity",
                        None,
                    )
                    if callable(notify_fn):
                        try:
                            notify_fn()
                        except Exception:
                            logger.debug("voice_notify_external_tts_activity_failed")
                logger.info("voice_tts_state_changed previous=%s current=%s", previous, tts_state)
        elif state_name == "robot_pose":
            px, py = payload.get("x"), payload.get("y")
            if (
                isinstance(px, (int, float))
                and isinstance(py, (int, float))
                and not isinstance(px, bool)
                and not isinstance(py, bool)
                and math.isfinite(px)
                and math.isfinite(py)
            ):
                now = self._clock()
                with self._state_lock:
                    prev = self._last_pose
                    if prev is not None:
                        ox, oy, ots = prev
                        if 0.0 <= (now - ots) <= 5.0 and math.hypot(px - ox, py - oy) >= 0.12:
                            self._moving_until = max(self._moving_until, now + 3.0)
                    self._last_pose = (float(px), float(py), now)
        else:
            logger.debug("voice_state name=%s", state_name)

    def _moving_change(self, text: str, mode: str) -> bool:
        return (mode in ("outbound", "returning", "return_paused")
                and bool(self.engine.fast_channel.change_command(text, outbound=mode == "outbound")))

    def process_text_event(
        self,
        agent_id: str,
        event_id: str,
        text: str,
        response: Any,
        *,
        captured_during_tts: bool = False,
        item_id_factory: Callable[[], str] | None = None,
        report_asr: bool = False,
        captured_route: _RouteContext | None = None,
        brake_only: bool = False,
    ) -> str:
        """Handle a voice utterance. An incomplete transcript can only brake or request help.

        Uses strictly non-consuming FastChannel predicates so pending_guide state is
        never double-consumed before `engine.handle_text()`.
        Returns one of: 'replied' | 'interrupted' | 'ignored_empty' | 'ignored_noise'
        | 'ignored_muted' | 'ignored_echo' | 'ignored_moving' | 'error'.
        """
        if not text or not str(text).strip():
            return "ignored_empty"

        cleaned = self.engine.asr_corrector.normalize(private_text(str(text)))
        if not cleaned:
            return "ignored_empty"
        if self.engine.fast_channel.is_noise_text(cleaned):
            logger.debug("voice_noise_ignored event_id=%s", event_id)
            return "ignored_noise"

        nav_mode = self._get_nav_mode()
        control = self.engine.fast_channel.navigation_control(cleaned, active=self._has_active_nav(nav_mode))
        urgent = self.engine.fast_channel.is_emergency(cleaned)
        change = not urgent and self._moving_change(cleaned, nav_mode)
        explicit_brake = control == "stop_hold"
        if change:
            if captured_route is not None and not self._current_capture(captured_route):
                if not explicit_brake:
                    return "ignored_superseded"
                brake_only = True
            control = "stop_hold"
        if control == "cancel_return" and self.engine.state.proactive_muted:
            brake_only = True
        context = self._route_context()
        private_turn = bool((captured_route and captured_route.checkin) or context.checkin or (
            self.engine.checkin and not context.owner
            and self.engine.checkin.is_kiosk_follow_up(agent_id, cleaned, context.revision)
        ))
        companion = private_turn and not urgent
        transcript = "自助入住陪护" if private_turn else cleaned
        if companion and context.checkin and is_kiosk_stop(cleaned):
            # Bare "stop" normally interrupts speech. At a kiosk it must also
            # veto the pending return, even if the audio is partial or muted.
            capture = captured_route or context
            revoked = self.engine.state.veto_checkin_return(capture.revision)
            if revoked:
                captured_route = replace(capture, revision=revoked)
                self.engine.state.publish_event("checkin", "return_cancelled", {})
            control = None
        if companion and control != "stop_speech":
            # During stationary assistance "wait" is a conversation turn, not
            # a route brake. Require a current, final, non-echo transcript.
            control = None
        if brake_only and not urgent:
            if control not in ("stop_hold", "wake_hold", "cancel_return", "end_here") or not self._has_active_nav(nav_mode):
                logger.info("voice_partial_ignored mode=%s", nav_mode)
                return "ignored_partial"
            if control in ("cancel_return", "end_here"):
                control = "stop_hold"
        priority_stop = urgent or control in ("stop_hold", "wake_hold", "cancel_return", "end_here")
        resuming = control in ("resume_guide", "resume_return") and not urgent
        if resuming and (nav_mode in ("outbound", "returning", "arrival", "dwelling", "guest_resuming")
                         or (nav_mode == "return_paused" and control != "resume_return")):
            # "Keep going" must not start a timed conversation stop on the return leg.
            return "ignored_moving"
        if not priority_stop or control in ("cancel_return", "end_here") and not urgent:
            if captured_route is not None and not self._current_capture(captured_route):
                if control != "end_here" or not self._has_active_nav(nav_mode):
                    return "ignored_superseded"
                # A stale final stop can brake, but must not retire a newer route.
                control, brake_only = "stop_hold", True
            captured_route = captured_route or self._route_context()
        guarded = self.is_speaking_or_echo_guard() or captured_during_tts
        command = cleaned if priority_stop else self.engine.fast_channel.escort_command(
            cleaned, waiting=nav_mode == "waiting_guest",
        )
        explicit_guide = not priority_stop and not resuming and self.engine.fast_channel.is_explicit_guide_command(command)
        confirmation = not priority_stop and not resuming and (
            self.engine.fast_channel.is_guide_confirmation(cleaned)
            or self.engine.fast_channel.redirect_answer(cleaned) == "yes"
        )
        if (confirmation and not explicit_guide and nav_mode == "returning"
                and not self.engine.fast_channel.is_valid_return_interception(cleaned)):
            # Acknowledgements from passers-by aren't actionable confirmation events.
            return "ignored_moving"
        if guarded and (priority_stop or resuming or explicit_guide or confirmation):
            with self._state_lock:
                previous = _ECHO_PUNCT_RE.sub("", self._last_reply_text).casefold()
            heard = _ECHO_PUNCT_RE.sub("", cleaned).casefold()
            may_depart = resuming or explicit_guide or confirmation or change or (
                control == "cancel_return" and (nav_mode != "waiting_guest"
                                                or self.engine.fast_channel.can_return_from_voice_wait(cleaned))
            )
            if (heard and (heard == previous or (may_depart and heard in previous))) or (
                urgent and self._looks_like_echo(cleaned)
            ):
                logger.info("voice_control_echo_ignored mode=%s", nav_mode)
                return "ignored_echo"
        with self._state_lock:
            # Never discard a brake or rescue because
            # the SDK reused an earlier event id, even within the same conversation.
            if not urgent and (companion or change or resuming or control in ("cancel_return", "end_here") or explicit_guide or confirmation) and event_id:
                now = self._clock()
                # Do not consume the same confirmation again after arrival changes the task kind.
                key = (agent_id, event_id, "guide" if companion or change else control or "guide")
                stale = captured_route is not None and captured_route.generation != self._turn_generation
                if stale or key in self._control_events:
                    # A repeated destination alone must not brake the next leg.
                    # A compound request that explicitly says stop can still brake.
                    if control != "end_here" and not (change and explicit_brake):
                        return "ignored_superseded" if stale else "ignored_duplicate"
                    control, brake_only = "stop_hold", True
                else:
                    self._control_events[key] = now
                    if len(self._control_events) > 2048:
                        self._control_events.pop(next(iter(self._control_events)))
            if priority_stop:
                self._turn_generation += 1
            generation = self._turn_generation

        def current() -> bool:
            with self._state_lock:
                return generation == self._turn_generation

        # A previous model call, SDK output rejection or a broken speaker must never delay braking.
        with nullcontext() if priority_stop else self._turn_lock:
            if not priority_stop and not current():
                return "ignored_superseded"
            nav_mode = self._get_nav_mode()
            if not priority_stop and not self._current_capture(captured_route):
                return "ignored_superseded"
            is_stop_speech = control == "stop_speech"
            if not priority_stop and nav_mode in ("guest_stopping", "stop_unconfirmed"):
                return "ignored_moving"
            if not priority_stop and not is_stop_speech:
                if self.engine.state.proactive_muted:
                    logger.info("voice_request_muted event_id=%s", event_id)
                    return "ignored_muted"
                if (self.is_speaking_or_echo_guard() or (captured_during_tts and (companion or self.ignore_while_speaking))
                        or (companion and self._capture_overlaps_speech(captured_route))):
                    exempt_echo = resuming and nav_mode in ("waiting_guest", "return_paused", "idle")
                    if companion:
                        exempt_echo = False
                    elif explicit_guide:
                        exempt_echo = not self._is_same_target_echo(command)
                    elif nav_mode == "waiting_guest" and not resuming:
                        # Allow a guest to ask a question immediately after either kind of stop.
                        exempt_echo = not self._looks_like_echo(cleaned)
                    elif (
                        nav_mode == "returning"
                        and not self._is_bot_or_external_tts_active()
                        and self.engine.fast_channel.is_valid_return_interception(cleaned)
                        and not self._looks_like_echo(cleaned)
                    ):
                        exempt_echo = True
                    if not exempt_echo:
                        logger.info(
                            "voice_request_ignored_while_speaking event_id=%s captured=%s",
                            event_id,
                            captured_during_tts,
                        )
                        return "ignored_echo"

                # Mode-aware moving guard:
                # - outbound: ignore chatter so guided escort is never hijacked mid-route.
                # - returning: filter ambient chatter strictly; brake on genuine guest engagement.
                # - dwelling / return_paused: allow speech even if residual pose displacement is warm.
                # - idle: fall back to pose-based moving guard.
                if nav_mode in ("outbound", "guest_stopping", "guest_resuming", "stop_unconfirmed"):
                    logger.info("voice_request_ignored_while_moving mode=%s event_id=%s", nav_mode, event_id)
                    return "ignored_moving"
                if nav_mode == "returning":
                    if not self.engine.fast_channel.is_valid_return_interception(cleaned):
                        logger.info("voice_return_chatter_ignored event_id=%s", event_id)
                        return "ignored_moving"
                    if not self.engine.fast_channel.is_return_origin_command(cleaned):
                        braked = self._invoke_return_pause("guest_voice_intercept")
                        if braked and braked.get("stop_unconfirmed") and not braked.get("intercept_superseded"):
                            warning = self.engine.return_stop_warning(cleaned, braked)
                            return self._send_stop_reply(warning, event_id, response, cleaned, report_asr,
                                                         item_id_factory, current)
                        # This turn may itself have changed RETURNING_ORIGIN to
                        # RETURN_PAUSED. Never adopt an unrelated route's revision.
                        after = self._route_context()
                        if after.owner == captured_route.owner and self._get_nav_mode() == "return_paused":
                            captured_route = after
                elif nav_mode == "idle" and not companion:
                    with self._state_lock:
                        pose_moving = self._clock() < self._moving_until
                    if pose_moving:
                        logger.info("voice_request_ignored_while_moving mode=idle_pose event_id=%s", event_id)
                        return "ignored_moving"

            with self._state_lock:
                self._turn_in_progress += 1
                self._last_reply_was_nav_cue = False
            offer_delivery = object()
            try:
                result = None
                if priority_stop:
                    logger.info("voice_priority_control_received mode=%s intent=%s", nav_mode, "emergency" if urgent else control)
                    result = self.engine.handle_text(agent_id, cleaned, brake_only=brake_only, async_stop=True,
                                                     captured_revision=captured_route.revision if captured_route else None,
                                                     checkin_capture=private_turn, change_brake=change,
                                                     offer_delivery=offer_delivery)
                    logger.info("voice_priority_control_handled intent=%s elapsed_ms=%.1f ok=%s",
                                result.intent, result.elapsed_ms, all(r.get("ok") for r in result.tool_results))
                    return self._send_stop_reply(result, event_id, response, transcript, report_asr, item_id_factory,
                                                 current, offer_delivery)
                item_id = item_id_factory() if callable(item_id_factory) else uuid4().hex
                with self._output_lock:
                    if not current():
                        return "ignored_superseded"
                    if report_asr and hasattr(response, "on_asr_final") and response.on_asr_final(event_id, transcript) is False:
                        return "ignored_asr_final"
                    if not current():
                        return "ignored_superseded"
                    response.on_interrupt(event_id, "chat", None)
                if is_stop_speech and not urgent:
                    # Stop speech immediately without triggering a new long utterance.
                    now = self._clock()
                    self.engine.fast_channel.pop_pending_guide(agent_id, now=now)
                    self.engine.discard_change()
                    if companion and self.engine.checkin:
                        self.engine.checkin.invalidate_checkin_offer()
                    with self._state_lock:
                        self.tts_state = "interrupted"
                        self.tts_state_updated_at = now
                        self._linksoul_busy_until = now
                        self._bot_reply_tts_until = 0.0
                    return "interrupted"

                emitted_chunks: list[str] = []
                accepted = True

                def _emit(chunk: str) -> None:
                    nonlocal accepted
                    with self._output_lock:
                        if chunk and current():
                            emitted_chunks.append(chunk)
                            accepted = _emit_llm_delta(response, event_id, item_id, chunk) and accepted

                if result is None:
                    if not current() or not self._current_capture(captured_route):
                        return "ignored_superseded"
                    if companion:
                        with self._state_lock:
                            self._checkin_audio_reply = (agent_id, event_id, offer_delivery)
                    result = self.engine.handle_text(agent_id, cleaned, on_delta=_emit, is_current=current,
                                                     captured_revision=captured_route.revision,
                                                     offer_delivery=offer_delivery,
                                                     checkin_capture=private_turn,
                                                     captured_at=captured_route.captured_at)
                if not current():
                    return "ignored_superseded"
                if result.channel == "noise" or not result.reply.strip():
                    return "ignored_noise"

                if not emitted_chunks and result.reply.strip():
                    _emit(result.reply.strip())
                is_nav_cue = (
                    result.intent in ("guide", "guide_to", "resume_guide", "resume_return")
                    and any(
                        isinstance(r, dict)
                        and r.get("ok") is True
                        and r.get("already_here") is not True
                        for r in (result.tool_results or [])
                    )
                )
                with self._output_lock:
                    if not current():
                        return "ignored_superseded"
                    accepted = _emit_llm_item_done(response, event_id, item_id) and accepted
                    if not current():
                        return "ignored_superseded"
                    accepted = _emit_llm_done(response, event_id) and accepted
                    if current():
                        self._remember_speech(result.reply, navigation=is_nav_cue)
                        if companion and not accepted and self.engine.checkin:
                            self.engine.checkin.invalidate_checkin_offer(failed_delivery=offer_delivery)
                            logger.warning("voice_checkin_reply_rejected")
                            return "error"
                        if result.intent == "checkin_elevator_offer":
                            if self.engine.checkin:
                                self.engine.checkin.mark_checkin_offer_delivered(offer_delivery)
                        if result.intent in ("guide_offer", "redirect_offer"):
                            if not accepted:
                                logger.warning("voice_guide_offer_rejected")
                                return "error"
                            if self._current_capture(captured_route):
                                if result.intent == "redirect_offer":
                                    self.engine.mark_change_delivered(offer_delivery, result.reply)
                                else:
                                    self.engine.fast_channel.mark_offer_delivered(agent_id, offer_delivery, now=self._clock())

                is_farewell = (
                    self.engine.fast_channel.is_farewell_only(cleaned)
                    and result.intent not in ("guide", "guide_offer")
                )
                self._notify_chat_activity(is_farewell)
                return "replied"
            except Exception:
                logger.exception("voice_dispatch_failed event_id=%s", event_id)
                if companion and self.engine.checkin:
                    self.engine.checkin.invalidate_checkin_offer(failed_delivery=offer_delivery)
                return "error"
            finally:
                with self._state_lock:
                    self._turn_in_progress -= 1

    def _is_same_target_echo(self, cleaned: str) -> bool:
        """Suppress guide command as echo ONLY during an active departure cue targeting the same POI."""
        if not self._is_bot_or_external_tts_active():
            return False
        with self._state_lock:
            last_reply_raw = self._last_reply_text
            was_nav_cue = self._last_reply_was_nav_cue
        is_departure = bool(was_nav_cue or _DEPARTURE_CUE_PHRASING_RE.search(last_reply_raw))
        if not is_departure:
            return False

        probe_sid = f"__same_target_probe_{uuid4().hex[:8]}"
        try:
            fast = self.engine.fast_channel.match(
                cleaned,
                session_id=probe_sid,
                now=self._clock(),
                is_navigating=True,
            )
        finally:
            self.engine.fast_channel.pop_pending_guide(probe_sid)
        if fast is None:
            return False

        if fast.intent == "guide" and fast.poi_id:
            reply_pois: set[str] = set()
            matched_fn = getattr(self.engine.fast_channel, "_matched_guide_pois", None)
            if callable(matched_fn):
                try:
                    reply_pois = set(matched_fn(last_reply_raw.lower(), last_reply_raw))
                except Exception:
                    reply_pois = set()
            if fast.poi_id in reply_pois:
                return True
            if fast.poi_id == "welcome_origin" and any(
                kw in last_reply_raw.lower()
                for kw in ("迎宾原点", "迎宾处", "welcome origin", "welcome area", "ウェルカム原点",
                           "ロビーのお迎えの場所", "환영 위치", "로비 안내 공간")
            ):
                return True
            if was_nav_cue and not reply_pois:
                active = self.engine.state.get_active_task()
                if isinstance(active, dict) and active.get("kind") == "nav":
                    if fast.poi_id in (active.get("poi_id"), active.get("target_poi")):
                        return True
        return False

    def _looks_like_echo(self, cleaned: str) -> bool:
        stripped = _ECHO_PUNCT_RE.sub("", (cleaned or "").strip())
        if len(stripped) < 5:
            return False
        with self._state_lock:
            last_reply_raw = self._last_reply_text
        last_stripped = _ECHO_PUNCT_RE.sub("", last_reply_raw.strip())
        if not last_stripped:
            return False

        # Exempt explicit interrupt or fast guest command intents so e.g. "带我去前台"
        # is NEVER dropped simply because a prior reply mentioned "前台".
        if self.engine.fast_channel.is_interrupt_command(cleaned):
            return False
        probe_sid = f"__echo_probe_{uuid4().hex[:8]}"
        try:
            fast = self.engine.fast_channel.match(cleaned, session_id=probe_sid, now=self._clock())
        finally:
            self.engine.fast_channel.pop_pending_guide(probe_sid)
        if fast is not None and fast.intent in (
            "guide",
            "guide_offer",
            "gesture",
            "cancel_return",
            "stop_hold",
            "stop_speech",
        ):
            return False

        s_low = stripped.lower()
        l_low = last_stripped.lower()
        if s_low in l_low:
            return True
        sm = SequenceMatcher(None, s_low, l_low)
        if sm.ratio() >= 0.65:
            return True
        contiguous = sum(block.size for block in sm.get_matching_blocks() if block.size >= 2)
        return (contiguous / len(s_low)) >= 0.65

    def _resolve_commit_captured(self, started_captured: bool, text_for_echo_check: str) -> bool:
        if not started_captured:
            return False
        if self._is_tts_actively_playing():
            return True
        now = self._clock()
        with self._state_lock:
            ended_at = self._tts_ended_at
        if ended_at is not None and (now - ended_at) < 0.35:
            return True
        norm = self.engine.asr_corrector.normalize(text_for_echo_check)
        if self._looks_like_echo(norm):
            return True
        return False

    def _note_greet_signal(self) -> None:
        """LinkSoul owns stranger greetings. Discard recognition data at both SDK entry points."""
        with self._state_lock:
            if self._greet_signal_seen:
                return
            self._greet_signal_seen = True
        logger.warning("收到灵心迎宾信号，本地不回复。若需平台迎宾，请将灵心「用户信息识别」设为「系统自动回应」。")

    def handle_audio_commit(
        self,
        agent_id: str,
        event_id: str,
        raw_text: str,
        asr_ms: float,
        response: Any,
        *,
        captured_during_tts: bool = False,
        item_id_factory: Callable[[], str] | None = None,
        captured_route: _RouteContext | None = None,
        final_confirmed: bool = True,
    ) -> str:
        """Filter spurious/non-4-lang ASR output BEFORE invoking response.on_asr_final()."""
        if not raw_text or not raw_text.strip():
            logger.info("voice_audio_empty_asr mode=%s asr_ms=%.1f captured=%s",
                        self._get_nav_mode(), asr_ms, captured_during_tts)
            return "ignored_empty"
        if self.engine.fast_channel.is_noise_text(raw_text):
            logger.info("voice_audio_noise_rejected_before_asr_final event_id=%s", event_id)
            return "ignored_noise"
        normalized = self.engine.asr_corrector.normalize(private_text(raw_text))
        if self.engine.fast_channel.is_noise_text(normalized):
            logger.info("voice_audio_noise_rejected_after_norm event_id=%s", event_id)
            return "ignored_noise"
        nav_mode = self._get_nav_mode()
        priority = (self.engine.fast_channel.is_emergency(normalized) or self._moving_change(normalized, nav_mode)
                    or self.engine.fast_channel.navigation_control(
                        normalized, active=self._has_active_nav(nav_mode),
                    ) in ("stop_hold", "wake_hold", "cancel_return", "end_here"))
        if captured_route is None:
            captured_route = self._route_context()
        logger.info("voice_audio_commit asr_ms=%.1f", asr_ms)
        return self.process_text_event(
            agent_id,
            event_id,
            normalized,
            response,
            captured_during_tts=captured_during_tts,
            item_id_factory=item_id_factory,
            report_asr=final_confirmed,
            captured_route=captured_route,
            brake_only=not final_confirmed,
        )

    def _required_credentials(self) -> list[tuple[str, str]]:
        creds: list[tuple[str, str]] = [
            ("AGIBOT_APP_ID", self.settings.agibot_app_id),
            ("AGIBOT_APP_KEY", self.settings.agibot_app_key),
            ("AGIBOT_APP_SECRET", self.settings.agibot_app_secret),
        ]
        if self.mode == "audio2llm":
            creds.append(("VOLC_ASR_API_KEY", self.settings.volc_asr_api_key))
        return creds

    def _build_audio_callback(
        self,
        sdk_inst: Any,
        asr: Any,
        *,
        base_cls: type = object,
        item_id_factory: Callable[[], str] | None = None,
    ) -> Any:
        from .volc_asr import extract_sample_rate

        adapter = self
        generation = self._asr_generation
        id_factory = item_id_factory or (lambda: uuid4().hex)

        class _AudioCallback(base_cls):  # type: ignore[misc, valid-type]
            def __init__(self, sdk_ref: Any) -> None:
                if base_cls is not object:
                    super().__init__(sdk_ref)
                self._lock = adapter._asr_lock

            def _gc_locked(self) -> list[Any]:
                now = adapter._clock()
                stale: list[Any] = []
                for k in list(adapter._active_asr_sessions):
                    entry = adapter._active_asr_sessions[k]
                    if now - entry[0] > 60.0:
                        adapter._active_asr_sessions.pop(k, None)
                        stale.append(entry[1])
                return stale

            def on_request(self, agent_id, event_id, flag, buf, param, response):
                if generation != adapter._asr_generation:
                    return
                key = (agent_id, event_id)
                finishing = None
                sess = None
                stale = []
                try:
                    sr = extract_sample_rate(param, default=16000)
                    if flag == 0:
                        init_bytes = len(buf) if buf else 0
                        route = adapter._route_context()
                        captured = adapter._capture_overlaps_speech(route)
                        reused = False
                        with self._lock:
                            if generation != adapter._asr_generation:
                                return
                            stale = self._gc_locked()
                            existing = adapter._active_asr_sessions.get(key)
                            if existing is not None and init_bytes == 0 and existing[1].total_bytes > 0:
                                existing[0] = adapter._clock()
                                existing[2] = captured or (existing[3].checkin and existing[2])
                                sess = existing[1]
                                reused = True
                            else:
                                sess = asr.create_session(sample_rate=sr)
                                if existing is not None:
                                    stale.append(existing[1])
                                previous_final = adapter._finishing_asr.pop(key, None)
                                if previous_final is not None:
                                    stale.append(previous_final)
                                adapter._active_asr_sessions[key] = [
                                    adapter._clock(), sess, captured, route,
                                ]
                                sess.start()
                                if buf:
                                    sess.append(buf)
                        adapter._abort_sessions(stale, blocking=False)
                        stale.clear()
                        with self._lock:
                            active = adapter._active_asr_sessions.get(key)
                            if generation != adapter._asr_generation or not active or active[1] is not sess:
                                return
                        logger.info(
                            "voice_audio_start sr=%d init_bytes=%d captured=%s reused=%s",
                            sr,
                            init_bytes,
                            captured,
                            reused,
                        )
                        if (
                            not adapter.engine.state.proactive_muted
                            and not captured
                            and not adapter.is_robot_moving()
                        ):
                            try:
                                adapter.engine.robot_service.play_head_screen(
                                    "hotel_expr_listening",
                                    layer=_dialogue_screen_layer(),
                                    source="dialogue",
                                    ttl_sec=8.0,
                                )
                            except Exception:
                                logger.exception("voice_listening_head_screen_failed")
                        return

                    if flag == 1:
                        if not buf:
                            return
                        with self._lock:
                            if generation != adapter._asr_generation or key in adapter._finishing_asr:
                                return
                            entry = adapter._active_asr_sessions.get(key)
                            if entry is None:
                                sess = asr.create_session(sample_rate=sr)
                                sess.start()
                                route = adapter._route_context()
                                captured = adapter._capture_overlaps_speech(route)
                                adapter._active_asr_sessions[key] = [
                                    adapter._clock(), sess, captured, route,
                                ]
                            else:
                                if adapter._capture_overlaps_speech(entry[3]):
                                    entry[2] = True
                                sess = entry[1]
                            sess.append(buf)
                        return

                    if flag == 2:
                        with self._lock:
                            if generation != adapter._asr_generation or key in adapter._finishing_asr:
                                return
                            entry = adapter._active_asr_sessions.pop(key, None)
                            captured_route = entry[3] if entry is not None else adapter._route_context()
                            sess = entry[1] if entry is not None else asr.create_session(sample_rate=sr)
                            adapter._finishing_asr[key] = sess
                            if captured_route.checkin:
                                finishing = object()
                                adapter._finishing_checkin_audio[finishing] = captured_route.revision
                        if entry is not None:
                            started_captured = bool(entry[2])
                        else:
                            started_captured = adapter._capture_overlaps_speech(captured_route)
                        if captured_route.checkin and buf:
                            started_captured |= adapter._capture_overlaps_speech(captured_route)
                        raw_text, asr_ms, total_bytes = sess.finish(final_chunk=buf)
                        with self._lock:
                            if generation != adapter._asr_generation or adapter._finishing_asr.get(key) is not sess:
                                return
                        captured = (started_captured if captured_route.checkin
                                    else adapter._resolve_commit_captured(started_captured, raw_text))
                        confirmed = getattr(sess, "final_confirmed", False) is True
                        # The global motion lock also permits a stationary microphone check on site.
                        if adapter._has_active_nav() or adapter.engine.state.motion_paused:
                            stats = getattr(sess, "signal_stats", None)
                            signal = {k: round(v, 5) for k, v in stats().items()} if callable(stats) else {}
                            logger.info("voice_nav_audio mode=%s bytes=%s captured=%s has_text=%s final=%s signal=%s",
                                        adapter._get_nav_mode(), total_bytes, captured, bool(raw_text.strip()), confirmed, signal)
                        # Echo checks and signal diagnostics may yield to a
                        # replacement session or a full SDK shutdown.
                        with self._lock:
                            if generation != adapter._asr_generation or adapter._finishing_asr.get(key) is not sess:
                                return
                        adapter.handle_audio_commit(
                            agent_id,
                            event_id,
                            raw_text,
                            asr_ms,
                            response,
                            captured_during_tts=captured,
                            item_id_factory=id_factory,
                            captured_route=captured_route,
                            final_confirmed=confirmed,
                        )
                except Exception:
                    logger.exception("voice_audio_callback_failed event_id=%s flag=%s", event_id, flag)
                    with self._lock:
                        active = adapter._active_asr_sessions.get(key)
                        if active is not None and active[1] is sess:
                            adapter._active_asr_sessions.pop(key)
                    if sess is not None:
                        try:
                            sess.abort()
                        except Exception:
                            logger.exception("voice_broken_session_abort_failed event_id=%s", event_id)
                finally:
                    if stale:
                        adapter._abort_sessions(stale)
                    if flag == 2:
                        with self._lock:
                            if sess is not None and adapter._finishing_asr.get(key) is sess:
                                adapter._finishing_asr.pop(key)
                            adapter._finishing_checkin_audio.pop(finishing, None)

            def on_face_info(self, agent_id, event_id, param):
                return None

            def on_video_frame(self, *args, **kwargs):
                return None

            def on_greet_signal(self, agent_id, event_id, param, response):
                if generation == adapter._asr_generation:
                    adapter._note_greet_signal()

            def on_state(self, agent_id, event_id, state_name, state_value):
                if generation == adapter._asr_generation:
                    adapter.handle_state(agent_id, event_id, state_name, state_value)

            def on_robot_online(self, agent_id, *args):
                logger.info("voice_robot_online")

            def on_robot_offline(self, agent_id, *args):
                logger.warning("voice_robot_offline")

        return _AudioCallback(sdk_inst)

    def _build_asr_callback(
        self,
        sdk_inst: Any,
        *,
        base_cls: type = object,
        item_id_factory: Callable[[], str] | None = None,
    ) -> Any:
        adapter = self
        id_factory = item_id_factory or (lambda: uuid4().hex)

        generation = self._asr_generation

        class _AsrCallback(base_cls):  # type: ignore[misc, valid-type]
            def __init__(self, sdk_ref: Any) -> None:
                if base_cls is not object:
                    super().__init__(sdk_ref)

            def on_request(self, agent_id, event_id, text, param, response):
                try:
                    if generation != adapter._asr_generation or not text or not str(text).strip():
                        return
                    adapter.process_text_event(
                        agent_id,
                        event_id,
                        str(text),
                        response,
                        captured_during_tts=adapter.is_speaking_or_echo_guard(),
                        item_id_factory=id_factory,
                    )
                except Exception:
                    logger.exception("voice_asr_callback_failed event_id=%s", event_id)

            def on_face_info(self, agent_id, event_id, param):
                return None

            def on_video_frame(self, *args, **kwargs):
                return None

            def on_greet_signal(self, agent_id, event_id, param, response):
                if generation == adapter._asr_generation:
                    adapter._note_greet_signal()

            def on_state(self, agent_id, event_id, state_name, state_value):
                if generation == adapter._asr_generation:
                    adapter.handle_state(agent_id, event_id, state_name, state_value)

            def on_robot_online(self, agent_id, *args):
                logger.info("voice_robot_online")

            def on_robot_offline(self, agent_id, *args):
                logger.warning("voice_robot_offline")

        return _AsrCallback(sdk_inst)

    def start(self) -> bool:
        with self._lifecycle_lock:
            if self._sdk is not None:
                return self.active
            return self._start_locked()

    def _start_locked(self) -> bool:
        if not self.settings.voice_enabled:
            logger.info("voice_adapter_disabled reason=config_or_flag")
            return False
        missing = [name for name, val in self._required_credentials() if not val]
        if missing:
            logger.warning("voice_adapter_skipped mode=%s missing_credentials=%s", self.mode, ",".join(missing))
            return False
        try:
            from linksoul_agentsdk import AgentAuthCallback, AgentSdk, IdGenerator
            from linksoul_agentsdk.passive import Asr2LlmCallback, Audio2LlmCallback
        except ImportError:
            logger.warning(
                "voice_adapter_skipped reason=linksoul_agentsdk_not_installed "
                "(use unified .venv containing linksoul-agentsdk to enable live voice)"
            )
            return False

        try:
            # AgentSdk.create reuses an existing instance by app ID. Never
            # replace another adapter's callbacks or release its connection.
            with _SDK_CREATION_LOCK:
                if AgentSdk.get(self.settings.agibot_app_id) is not None:
                    logger.error("voice_adapter_skipped reason=app_id_already_in_use")
                    return False
                sdk = self._sdk = AgentSdk.create(
                    url="wss://open.agibot.com/api/V1/open-portal/app/wss/agent-sdk",
                    app_id=self.settings.agibot_app_id,
                    app_key=self.settings.agibot_app_key,
                    app_secret=self.settings.agibot_app_secret,
                )

            class _AuthCallback(AgentAuthCallback):  # type: ignore[misc]
                def on_auth_state(self, app_id: str, code: int, msg: str) -> None:
                    if code == 0:
                        logger.info("voice_auth_succeeded")
                    else:
                        logger.error("voice_auth_failed code=%s msg=%s", code, msg)

            sdk.register_auth(_AuthCallback())

            if self.mode == "audio2llm":
                from .volc_asr import VolcRealtimeAsr, VolcRealtimeAsrConfig, load_default_keywords

                asr_cfg = VolcRealtimeAsrConfig(
                    api_key=self.settings.volc_asr_api_key,
                    url=self.settings.volc_asr_url,
                    keywords=load_default_keywords(self.settings.asr_corrections_path),
                )
                asr = VolcRealtimeAsr(asr_cfg)
                sdk.register_audio2_llm(
                    self._build_audio_callback(
                        sdk,
                        asr,
                        base_cls=Audio2LlmCallback,
                        item_id_factory=IdGenerator.generate_item_id,
                    )
                )
            else:
                sdk.register_asr2_llm(
                    self._build_asr_callback(
                        sdk,
                        base_cls=Asr2LlmCallback,
                        item_id_factory=IdGenerator.generate_item_id,
                    )
                )

            sdk.initialize()
            self.active = True
            logger.info("voice_adapter_started mode=%s agent_code=%s", self.mode, self.settings.agibot_agent_code)
            return True
        except Exception:
            logger.exception("voice_adapter_start_failed")
            self._stop_locked()
            return False

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._stop_locked()

    @staticmethod
    def _abort_sessions(sessions: list[Any], *, blocking: bool = True) -> None:
        for session in sessions:
            try:
                if not blocking:
                    try:
                        session.abort(wait_timeout=0.05)
                    except TypeError:
                        session.abort()
                else:
                    session.abort()
            except Exception:
                logger.exception("voice_session_abort_failed")

    def _stop_locked(self) -> None:
        with self._asr_lock:
            self._asr_generation += 1
            sessions = [entry[1] for entry in self._active_asr_sessions.values()]
            sessions.extend(self._finishing_asr.values())
            self._active_asr_sessions.clear()
            self._finishing_asr.clear()
            self._finishing_checkin_audio.clear()
        with self._state_lock:
            self._turn_generation += 1
            self._checkin_audio_reply = None
        self._abort_sessions(sessions)

        sdk = self._sdk
        self.active = False
        if sdk is not None:
            try:
                close_fn = getattr(sdk, "release", None) or getattr(sdk, "close", None) or getattr(sdk, "uninitialize", None)
                if callable(close_fn):
                    close_fn()
            except Exception:
                logger.exception("voice_adapter_stop_failed")
            finally:
                self._sdk = None
