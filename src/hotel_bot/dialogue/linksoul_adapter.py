"""Thin LinkSoul + Volcengine 2.0 SAUC voice adapter (zero legacy module imports).

Supports both `audio2llm` (raw PCM -> VolcRealtimeAsr) and `asr2llm` callbacks.
Degrades gracefully when --no-voice, --mock, or SDK/credentials are absent.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

from ..config import Settings
from .engine import DialogueEngine


logger = logging.getLogger(__name__)


class LinkSoulAdapter:
    """Connects LinkSoul AgentSDK voice callbacks directly to DialogueEngine."""

    def __init__(self, settings: Settings, engine: DialogueEngine, *, mode: str = "audio2llm") -> None:
        self.settings = settings
        self.engine = engine
        self.mode = mode
        self._sdk: Any | None = None
        self.active = False

    def start(self) -> bool:
        if not self.settings.voice_enabled:
            logger.info("voice_adapter_disabled reason=config_or_flag")
            return False
        missing = [
            name
            for name, val in (
                ("AGIBOT_APP_ID", self.settings.agibot_app_id),
                ("AGIBOT_APP_KEY", self.settings.agibot_app_key),
                ("AGIBOT_APP_SECRET", self.settings.agibot_app_secret),
                ("VOLC_ASR_API_KEY", self.settings.volc_asr_api_key),
            )
            if not val
        ]
        if missing:
            logger.warning("voice_adapter_skipped missing_credentials=%s", ",".join(missing))
            return False
        try:
            from linksoul_agentsdk import AgentSdk, Asr2LlmCallback, Audio2LlmCallback, IdGenerator
        except ImportError:
            logger.warning(
                "voice_adapter_skipped reason=linksoul_agentsdk_not_installed "
                "(use unified .venv containing linksoul-agentsdk to enable live voice)"
            )
            return False

        engine = self.engine
        state = self.engine.state

        def _dispatch_text(agent_id: str, event_id: str, text: str, response: Any) -> None:
            if state.proactive_muted:
                logger.info("voice_request_muted event_id=%s", event_id)
                return
            item_id = IdGenerator.generate_item_id()
            response.on_interrupt(event_id, "chat", None)
            engine.handle_text(
                agent_id,
                text,
                on_delta=lambda chunk: response.on_vlm_item_delta(event_id, item_id, chunk),
            )
            response.on_vlm_item_done(event_id, item_id)
            response.on_vlm_done(event_id)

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
                        self._sessions: dict[str, tuple[float, Any]] = {}
                        self._lock = threading.Lock()

                    def _gc(self) -> list[Any]:
                        now = time.monotonic()
                        stale: list[Any] = []
                        for k in list(self._sessions):
                            ts, sess = self._sessions[k]
                            if now - ts > 60.0:
                                self._sessions.pop(k, None)
                                stale.append(sess)
                        return stale

                    def on_request(self, agent_id, event_id, flag, buf, param, response):
                        sr = extract_sample_rate(param, default=16000)
                        if flag == 0:
                            with self._lock:
                                stale = self._gc()
                                prev = self._sessions.pop(event_id, None)
                                sess = asr.create_session(sample_rate=sr)
                                self._sessions[event_id] = (time.monotonic(), sess)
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
                                entry = self._sessions.get(event_id)
                                if entry is None:
                                    sess = asr.create_session(sample_rate=sr)
                                    sess.start()
                                    self._sessions[event_id] = (time.monotonic(), sess)
                                else:
                                    sess = entry[1]
                            sess.append(buf)
                            return
                        if flag == 2:
                            with self._lock:
                                entry = self._sessions.pop(event_id, None)
                            sess = entry[1] if entry is not None else asr.create_session(sample_rate=sr)
                            raw_text, asr_ms, _ = sess.finish(final_chunk=buf)
                            if not raw_text or not raw_text.strip():
                                return
                            normalized = engine.asr_corrector.normalize(raw_text)
                            if hasattr(response, "on_asr_final") and response.on_asr_final(event_id, normalized) is False:
                                return
                            logger.info("voice_audio_commit asr_ms=%.1f", asr_ms)
                            _dispatch_text(agent_id, event_id, normalized, response)

                    def on_face_info(self, agent_id, event_id, param):
                        return None

                    def on_video_frame(self, *args, **kwargs):
                        return None

                    def on_state(self, agent_id, event_id, state_name, state_value):
                        logger.debug("voice_state name=%s", state_name)

                sdk.register_audio2_llm(_AudioCallback(sdk))
            else:
                class _AsrCallback(Asr2LlmCallback):  # type: ignore[misc]
                    def on_request(self, agent_id, event_id, text, param, response):
                        if not text or not str(text).strip():
                            return
                        _dispatch_text(agent_id, event_id, str(text), response)

                    def on_face_info(self, agent_id, event_id, param):
                        return None

                    def on_video_frame(self, *args, **kwargs):
                        return None

                    def on_state(self, agent_id, event_id, state_name, state_value):
                        logger.debug("voice_state name=%s", state_name)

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
        sdk = self._sdk
        self._sdk = None
        self.active = False
        if sdk is not None:
            close_fn = getattr(sdk, "close", None) or getattr(sdk, "uninitialize", None)
            if callable(close_fn):
                try:
                    close_fn()
                except Exception:
                    logger.exception("voice_adapter_stop_failed")
