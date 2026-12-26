"""Thin LinkSoul + Volcengine 2.0 SAUC voice adapter with echo guard, TTS state tracking, and error recovery.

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

        # Echo guard / TTS state tracking matching verified V1 M13.5 behavior.
        self._state_lock = threading.RLock()
        self._turn_lock = threading.Lock()
        self.tts_state: str | None = None
        self.tts_state_updated_at: float | None = None
        self._last_reply_chars: int = 0
        self._tts_echo_guard_until: float = 0.0
        self._last_pose: tuple[float, float, float] | None = None
        self._moving_until: float = 0.0
        self._active_asr_sessions: dict[str, list[Any]] = {}

    @property
    def ignore_while_speaking(self) -> bool:
        return bool(getattr(self.settings, "ignore_while_speaking", True))

    def arm_tts_echo_guard(self, sec: float = 2.0) -> None:
        with self._state_lock:
            self._tts_echo_guard_until = max(
                self._tts_echo_guard_until,
                self._clock() + max(0.0, float(sec)),
            )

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
                    self.arm_tts_echo_guard(1.5)
                elif previous == "playing" and tts_state in ("finished", "idle", "interrupted"):
                    self.arm_tts_echo_guard(1.2)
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
        """Process one finalized voice utterance with mute/echo-guard/interrupt rules.

        Returns one of: 'replied' | 'interrupted' | 'ignored_empty' | 'ignored_noise'
        | 'ignored_muted' | 'ignored_echo' | 'error'.
        """
        if not text or not str(text).strip():
            return "ignored_empty"

        with self._turn_lock:
            cleaned = self.engine.asr_corrector.normalize(str(text))
            if not cleaned:
                return "ignored_empty"

            is_interrupt = self.engine.fast_channel.is_interrupt_command(cleaned)
            # Safety rule: stop/cancel commands ALWAYS bypass echo-guard so guests can interrupt speech.
            if not is_interrupt:
                if self.engine.state.proactive_muted:
                    logger.info("voice_request_muted event_id=%s", event_id)
                    return "ignored_muted"
                if self._is_tts_actively_playing() or (captured_during_tts and self.ignore_while_speaking):
                    logger.info(
                        "voice_request_ignored_while_speaking event_id=%s captured=%s",
                        event_id,
                        captured_during_tts,
                    )
                    return "ignored_echo"

            # Pre-check noise without interrupting ongoing playback.
            fast_preview = self.engine.fast_channel.match(cleaned, session_id=agent_id)
            if fast_preview is not None and fast_preview.intent == "noise":
                logger.debug("voice_noise_ignored event_id=%s", event_id)
                return "ignored_noise"

            item_id = item_id_factory() if callable(item_id_factory) else uuid4().hex
            try:
                response.on_interrupt(event_id, "chat", None)
                if fast_preview is not None and fast_preview.intent == "stop_speech":
                    # Stop speech immediately without triggering a new long utterance.
                    with self._state_lock:
                        self.tts_state = "interrupted"
                        self.tts_state_updated_at = self._clock()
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

                with self._state_lock:
                    self._last_reply_chars = len(result.reply)
                self.arm_tts_echo_guard(2.0)
                return "replied"
            except Exception:
                logger.exception("voice_dispatch_failed event_id=%s", event_id)
                return "error"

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
        engine = self.engine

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
                                if not raw_text or not raw_text.strip():
                                    return
                                normalized = engine.asr_corrector.normalize(raw_text)
                                if hasattr(response, "on_asr_final") and response.on_asr_final(event_id, normalized) is False:
                                    return
                                logger.info("voice_audio_commit asr_ms=%.1f", asr_ms)
                                adapter.process_text_event(
                                    agent_id,
                                    event_id,
                                    normalized,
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
