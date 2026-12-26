"""Thin LinkSoul + Volcengine 2.0 SAUC voice adapter with echo guard, moving rejection, and error recovery.

Supports both `audio2llm` (raw PCM -> VolcRealtimeAsr) and `asr2llm` callbacks selected
via `HOTEL_INPUT_MODE`. Degrades gracefully when --no-voice, --mock, or SDK/credentials
are absent.
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from ..config import Settings
from .engine import DialogueEngine


logger = logging.getLogger(__name__)


def _dialogue_screen_layer() -> int:
    try:
        from ..robot.head_screen import HeadScreenPriority
        return int(HeadScreenPriority.DIALOGUE)
    except ImportError:
        return 4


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
        self._sdk: Any | None = None
        self.active = False

        # Echo guard, TTS state tracking & moving rejection matching verified V1 M13.5 behavior.
        self._state_lock = threading.RLock()
        self._turn_lock = threading.Lock()
        self.tts_state: str | None = None
        self.tts_state_updated_at: float | None = None
        self._last_reply_chars: int = 0
        self._tts_echo_guard_until: float = 0.0
        self._turn_in_progress: bool = False
        self._linksoul_busy_until: float = 0.0
        self._last_pose: tuple[float, float, float] | None = None
        self._moving_until: float = 0.0
        self._moving_checker: Callable[[], bool] | None = None
        self._nav_mode_checker: Callable[[], str] | None = None
        self._return_pause_handler: Callable[[str], dict[str, Any]] | None = None
        self._chat_activity_observer: Callable[[bool], None] | None = None
        self._active_asr_sessions: dict[str, list[Any]] = {}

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

        CRITICAL: Updates ONLY `_tts_echo_guard_until`, NEVER `_linksoul_busy_until`, so
        RobotService arrival dwell never mistakes its own AimDK echo guard for LinkSoul speech.
        """
        guard_sec = self._dynamic_echo_guard_sec(text)
        with self._state_lock:
            self._last_reply_chars = len((text or "").strip())
        self.arm_tts_echo_guard(guard_sec)
        logger.debug("voice_external_tts_echo_guard lang=%s chars=%d sec=%.2f", lang, len(text or ""), guard_sec)

    def notify_external_tts_done(self) -> None:
        """Tighten echo-guard tail to <=1.2s once AimDK finishes local TTS playback."""
        with self._state_lock:
            tail = self._clock() + 1.2
            if self._tts_echo_guard_until > tail:
                self._tts_echo_guard_until = tail

    def is_voice_busy(self) -> bool:
        """Return True ONLY when LinkSoul itself is processing a turn or actively speaking."""
        if self._is_tts_actively_playing():
            return True
        with self._state_lock:
            return self._turn_in_progress or (self._clock() < self._linksoul_busy_until)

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
                if mode in ("outbound", "returning", "return_paused", "dwelling", "idle"):
                    return mode
            except Exception:
                logger.debug("voice_nav_mode_checker_failed")
        return "outbound" if self.is_robot_moving() else "idle"

    def _invoke_return_pause(self, reason: str) -> None:
        with self._state_lock:
            handler = self._return_pause_handler
        if callable(handler):
            try:
                handler(reason)
            except Exception:
                logger.exception("voice_return_pause_handler_failed reason=%s", reason)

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

    def _is_tts_actively_playing(self) -> bool:
        with self._state_lock:
            if self.tts_state != "playing":
                return False
            if not self.ignore_while_speaking:
                self.tts_state = "interrupted"
                self.tts_state_updated_at = self._clock()
                return False
            updated_at = self.tts_state_updated_at
            if updated_at is None:
                return True
            max_sec = max(1.0, float(getattr(self.settings, "tts_playing_max_sec", 8.0)))
            last_chars = self._last_reply_chars
            guard_sec = min(max_sec, max(2.0, last_chars * 0.16 + 1.5)) if last_chars > 0 else max_sec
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
                elif previous == "playing" and tts_state in ("finished", "idle", "interrupted"):
                    with self._state_lock:
                        self._linksoul_busy_until = now
                        # Tighten echo guard to the post-speech 1.2s tail instead of keeping a stale longer window.
                        self._tts_echo_guard_until = now + 1.2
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

    def process_text_event(
        self,
        agent_id: str,
        event_id: str,
        text: str,
        response: Any,
        *,
        captured_during_tts: bool = False,
        item_id_factory: Callable[[], str] | None = None,
    ) -> str:
        """Process one finalized voice utterance with noise/mute/echo/moving guards.

        Uses strictly non-consuming FastChannel predicates so pending_guide state is
        never double-consumed before `engine.handle_text()`.
        Returns one of: 'replied' | 'interrupted' | 'ignored_empty' | 'ignored_noise'
        | 'ignored_muted' | 'ignored_echo' | 'ignored_moving' | 'error'.
        """
        if not text or not str(text).strip():
            return "ignored_empty"

        with self._turn_lock:
            cleaned = self.engine.asr_corrector.normalize(str(text))
            if not cleaned:
                return "ignored_empty"

            # 1. Pure non-consuming noise/non-4-lang filter BEFORE interrupting playback.
            if self.engine.fast_channel.is_noise_text(cleaned):
                logger.debug("voice_noise_ignored event_id=%s", event_id)
                return "ignored_noise"

            is_interrupt = self.engine.fast_channel.is_interrupt_command(cleaned)
            is_stop_speech = self.engine.fast_channel.is_stop_speech_command(cleaned)

            # 2. Safety rule: stop/cancel commands ALWAYS bypass mute, echo guard, and moving guard.
            if not is_interrupt:
                if self.engine.state.proactive_muted:
                    logger.info("voice_request_muted event_id=%s", event_id)
                    return "ignored_muted"
                if self.is_speaking_or_echo_guard() or (captured_during_tts and self.ignore_while_speaking):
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
                nav_mode = self._get_nav_mode()
                if nav_mode == "outbound":
                    logger.info("voice_request_ignored_while_moving mode=outbound event_id=%s", event_id)
                    return "ignored_moving"
                if nav_mode == "returning":
                    if not self.engine.fast_channel.is_valid_return_interception(cleaned):
                        logger.info("voice_return_chatter_ignored event_id=%s", event_id)
                        return "ignored_moving"
                    self._invoke_return_pause("guest_voice_intercept")
                elif nav_mode == "idle":
                    with self._state_lock:
                        pose_moving = self._clock() < self._moving_until
                    if pose_moving:
                        logger.info("voice_request_ignored_while_moving mode=idle_pose event_id=%s", event_id)
                        return "ignored_moving"

            item_id = item_id_factory() if callable(item_id_factory) else uuid4().hex
            with self._state_lock:
                self._turn_in_progress = True
            try:
                response.on_interrupt(event_id, "chat", None)
                if is_stop_speech:
                    # Stop speech immediately without triggering a new long utterance.
                    now = self._clock()
                    with self._state_lock:
                        self.tts_state = "interrupted"
                        self.tts_state_updated_at = now
                        self._linksoul_busy_until = now
                    return "interrupted"

                emitted_chunks: list[str] = []

                def _emit(chunk: str) -> None:
                    if chunk:
                        emitted_chunks.append(chunk)
                        response.on_vlm_item_delta(event_id, item_id, chunk)

                result = self.engine.handle_text(agent_id, cleaned, on_delta=_emit)
                if result.channel == "noise" or not result.reply.strip():
                    return "ignored_noise"

                if not emitted_chunks and result.reply.strip():
                    _emit(result.reply.strip())
                response.on_vlm_item_done(event_id, item_id)
                response.on_vlm_done(event_id)

                guard_sec = self._dynamic_echo_guard_sec(result.reply)
                now = self._clock()
                with self._state_lock:
                    self._last_reply_chars = len(result.reply)
                    self._linksoul_busy_until = max(self._linksoul_busy_until, now + guard_sec)
                self.arm_tts_echo_guard(guard_sec)

                is_farewell = (
                    self.engine.fast_channel.is_farewell_only(cleaned)
                    and result.intent not in ("guide", "guide_offer")
                )
                self._notify_chat_activity(is_farewell)
                return "replied"
            except Exception:
                logger.exception("voice_dispatch_failed event_id=%s", event_id)
                return "error"
            finally:
                with self._state_lock:
                    self._turn_in_progress = False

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
    ) -> str:
        """Filter spurious/non-4-lang ASR output BEFORE invoking response.on_asr_final()."""
        if not raw_text or not raw_text.strip():
            return "ignored_empty"
        if self.engine.fast_channel.is_noise_text(raw_text):
            logger.info("voice_audio_noise_rejected_before_asr_final event_id=%s", event_id)
            return "ignored_noise"
        normalized = self.engine.asr_corrector.normalize(raw_text)
        if self.engine.fast_channel.is_noise_text(normalized):
            logger.info("voice_audio_noise_rejected_after_norm event_id=%s", event_id)
            return "ignored_noise"
        if hasattr(response, "on_asr_final") and response.on_asr_final(event_id, normalized) is False:
            return "ignored_asr_final"
        logger.info("voice_audio_commit asr_ms=%.1f", asr_ms)
        return self.process_text_event(
            agent_id,
            event_id,
            normalized,
            response,
            captured_during_tts=captured_during_tts,
            item_id_factory=item_id_factory,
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

    def start(self) -> bool:
        if not self.settings.voice_enabled:
            logger.info("voice_adapter_disabled reason=config_or_flag")
            return False
        missing = [name for name, val in self._required_credentials() if not val]
        if missing:
            logger.warning("voice_adapter_skipped mode=%s missing_credentials=%s", self.mode, ",".join(missing))
            return False
        try:
            from linksoul_agentsdk import AgentSdk, Asr2LlmCallback, Audio2LlmCallback, IdGenerator
        except ImportError:
            logger.warning(
                "voice_adapter_skipped reason=linksoul_agentsdk_not_installed "
                "(use unified .venv containing linksoul-agentsdk to enable live voice)"
            )
            return False

        adapter = self

        try:
            sdk = AgentSdk.create(
                url="wss://open.agibot.com/api/V1/open-portal/app/wss/agent-sdk",
                app_id=self.settings.agibot_app_id,
                app_key=self.settings.agibot_app_key,
                app_secret=self.settings.agibot_app_secret,
            )

            if self.mode == "audio2llm":
                from .volc_asr import VolcRealtimeAsr, VolcRealtimeAsrConfig, extract_sample_rate, load_default_keywords

                asr_cfg = VolcRealtimeAsrConfig(
                    api_key=self.settings.volc_asr_api_key,
                    url=self.settings.volc_asr_url,
                    keywords=load_default_keywords(self.settings.asr_corrections_path),
                )
                asr = VolcRealtimeAsr(asr_cfg)

                class _AudioCallback(Audio2LlmCallback):  # type: ignore[misc]
                    def __init__(self, sdk_inst: Any) -> None:
                        super().__init__(sdk_inst)
                        self._lock = threading.Lock()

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
                        try:
                            sr = extract_sample_rate(param, default=16000)
                            if flag == 0:
                                captured = adapter.is_speaking_or_echo_guard()
                                with self._lock:
                                    stale = self._gc_locked()
                                    prev = adapter._active_asr_sessions.pop(event_id, None)
                                    sess = asr.create_session(sample_rate=sr)
                                    adapter._active_asr_sessions[event_id] = [adapter._clock(), sess, captured]
                                for old in stale:
                                    old.abort()
                                if prev is not None:
                                    prev[1].abort()
                                sess.start()
                                if buf:
                                    sess.append(buf)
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
                                        logger.debug("voice_listening_head_screen_failed")
                                return

                            if flag == 1:
                                if not buf:
                                    return
                                with self._lock:
                                    entry = adapter._active_asr_sessions.get(event_id)
                                    if entry is None:
                                        sess = asr.create_session(sample_rate=sr)
                                        sess.start()
                                        captured = adapter.is_speaking_or_echo_guard()
                                        adapter._active_asr_sessions[event_id] = [adapter._clock(), sess, captured]
                                    else:
                                        if adapter.tts_state == "playing" and adapter.ignore_while_speaking:
                                            entry[2] = True
                                        sess = entry[1]
                                sess.append(buf)
                                return

                            if flag == 2:
                                with self._lock:
                                    entry = adapter._active_asr_sessions.pop(event_id, None)
                                if entry is not None:
                                    sess = entry[1]
                                    captured = bool(entry[2])
                                else:
                                    sess = asr.create_session(sample_rate=sr)
                                    captured = adapter.is_speaking_or_echo_guard()
                                try:
                                    raw_text, asr_ms, _ = sess.finish(final_chunk=buf)
                                except Exception:
                                    sess.abort()
                                    raise
                                adapter.handle_audio_commit(
                                    agent_id,
                                    event_id,
                                    raw_text,
                                    asr_ms,
                                    response,
                                    captured_during_tts=captured,
                                    item_id_factory=IdGenerator.generate_item_id,
                                )
                        except Exception:
                            logger.exception("voice_audio_callback_failed event_id=%s flag=%s", event_id, flag)
                            with self._lock:
                                broken = adapter._active_asr_sessions.pop(event_id, None)
                            if broken is not None:
                                try:
                                    broken[1].abort()
                                except Exception:
                                    pass

                    def on_face_info(self, agent_id, event_id, param):
                        return None

                    def on_video_frame(self, *args, **kwargs):
                        return None

                    def on_state(self, agent_id, event_id, state_name, state_value):
                        adapter.handle_state(agent_id, event_id, state_name, state_value)

                sdk.register_audio2_llm(_AudioCallback(sdk))
            else:
                class _AsrCallback(Asr2LlmCallback):  # type: ignore[misc]
                    def on_request(self, agent_id, event_id, text, param, response):
                        try:
                            if not text or not str(text).strip():
                                return
                            adapter.process_text_event(
                                agent_id,
                                event_id,
                                str(text),
                                response,
                                captured_during_tts=adapter.is_speaking_or_echo_guard(),
                                item_id_factory=IdGenerator.generate_item_id,
                            )
                        except Exception:
                            logger.exception("voice_asr_callback_failed event_id=%s", event_id)

                    def on_face_info(self, agent_id, event_id, param):
                        return None

                    def on_video_frame(self, *args, **kwargs):
                        return None

                    def on_state(self, agent_id, event_id, state_name, state_value):
                        adapter.handle_state(agent_id, event_id, state_name, state_value)

                sdk.register_asr2_llm(_AsrCallback(sdk))

            sdk.initialize()
            self._sdk = sdk
            self.active = True
            logger.info("voice_adapter_started mode=%s agent_code=%s", self.mode, self.settings.agibot_agent_code)
            return True
        except Exception:
            logger.exception("voice_adapter_start_failed")
            return False

    def stop(self) -> None:
        for entry in list(self._active_asr_sessions.values()):
            try:
                entry[1].abort()
            except Exception:
                pass
        self._active_asr_sessions.clear()

        sdk = self._sdk
        self._sdk = None
        self.active = False
        if sdk is not None:
            close_fn = getattr(sdk, "release", None) or getattr(sdk, "close", None) or getattr(sdk, "uninitialize", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    logger.exception("voice_adapter_stop_failed")
