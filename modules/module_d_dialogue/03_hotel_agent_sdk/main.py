from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
from pathlib import Path
from typing import Any

from linksoul_agentsdk import (
    AgentAuthCallback,
    AgentParam,
    AgentSdk,
    IdGenerator,
)
from linksoul_agentsdk.passive import (
    Asr2LlmCallback,
    Asr2LlmResponse,
    AsrVideo2VlmCallback,
    AsrVideo2VlmResponse,
    Audio2LlmCallback,
    Audio2LlmResponse,
)

from app_config import load_agent_config, load_reply_route_configs
from base_handler import HandlerContext
from conversation_manager import ConversationManager
from hotel_extensions import AsrCorrector, UnifiedResponseAdapter
from hub_bridge import DialogueControlState, HubBridge
from metrics_logger import MetricsLogger
from multilingual_asr import SenseVoiceAsr, extract_sample_rate
from ota_manager import OtaReviewManager, OtaScreenServer
from route_dispatcher import build_route_dispatcher
from scope_router import ScopeRoute, ScopeRouter, route_name
from skill_handler import SkillHandler


logger = logging.getLogger(__name__)

_STREAMING_DELTA_EVENT_TYPES = (
    "agentsdk.llm_response.item.delta",
    "agentsdk.vlm_response.item.delta",
)


def _load_dotenv_if_present(env_path: Path | None = None) -> None:
    """Load local .env variables without overriding already-exported shell vars."""
    p = env_path or (Path(__file__).resolve().parent / ".env")
    if not p.exists():
        return
    for raw_line in p.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = val


class _SdkStreamingDeltaLogFilter(logging.Filter):
    """Hide successful per-chunk SDK logs while preserving failures and lifecycle logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno > logging.INFO:
            return True
        message = record.getMessage()
        return not any(event_type in message for event_type in _STREAMING_DELTA_EVENT_TYPES)


def log_conversation(
    *,
    agent_id: str,
    event_id: str,
    user_text: str,
    intent: str,
    assistant_text: str,
    elapsed_ms: float,
) -> None:
    logger.info(
        "conversation_user_input agent_id=%s event_id=%s user_text=%s",
        agent_id,
        event_id,
        json.dumps(user_text, ensure_ascii=False),
    )
    logger.info(
        "conversation_intent agent_id=%s event_id=%s intent=%s elapsed_ms=%.1f",
        agent_id,
        event_id,
        intent,
        elapsed_ms,
    )
    logger.info(
        "conversation_robot_response agent_id=%s event_id=%s assistant_text=%s",
        agent_id,
        event_id,
        json.dumps(assistant_text, ensure_ascii=False),
    )


class MyAuth(AgentAuthCallback):
    def on_auth_state(self, app_id: str, code: int, msg: str) -> None:
        if code == 0:
            logger.info("agent_auth_succeeded app_id=%s", app_id)
        else:
            logger.error("agent_auth_failed app_id=%s code=%s message=%s", app_id, code, msg)


def load_llm_waiting_replies(config_path: str = "config.json") -> dict[str, tuple[str, ...]]:
    return {
        route.name: route.waiting_replies
        for route in load_reply_route_configs(config_path)
    }


def load_llm_timeout_replies(config_path: str = "config.json") -> dict[str, str]:
    return {
        route.name: route.timeout_reply_text
        for route in load_reply_route_configs(config_path)
    }


def build_llm_waiting_reply(replies: tuple[str, ...]) -> str | None:
    if not replies:
        return None
    return random.choice(replies)


def get_llm_waiting_replies(
    replies_by_route: dict[str, tuple[str, ...]],
    route: str,
) -> tuple[str, ...]:
    return replies_by_route.get(route, ())


class HotelDialogueEngine:
    """Shared dialogue core for Landison Hotel Jiaxing Nanhu (Audio2LLM / ASR2LLM / VLM)."""

    def __init__(
        self,
        config_path: str = "config.json",
        ota_manager: OtaReviewManager | None = None,
        *,
        hub_bridge: HubBridge | None = None,
        control_state: DialogueControlState | None = None,
        metrics: MetricsLogger | None = None,
    ) -> None:
        self.scope_router = ScopeRouter.from_config_file(config_path=config_path)
        self.route_dispatcher = build_route_dispatcher(config_path=config_path)
        self.skill_handler = SkillHandler(config_path=config_path)
        self.llm_waiting_replies = load_llm_waiting_replies(config_path)
        self.llm_timeout_replies = load_llm_timeout_replies(config_path)
        self.conversation = ConversationManager.from_config_file(config_path)
        self.asr_corrector = AsrCorrector.from_file()
        self.hub_bridge = hub_bridge
        self.control_state = control_state or DialogueControlState()
        self.metrics = metrics or MetricsLogger(
            hub_bridge=hub_bridge,
            auto_hub_bridge=(hub_bridge is None),
        )
        self.ota_manager = ota_manager or OtaReviewManager.from_env(hub_bridge=hub_bridge)
        self.tts_state: str | None = None

    def close(self) -> None:
        for component in (self.scope_router, self.route_dispatcher, self.skill_handler):
            try:
                component.close()
            except Exception:  # noqa: BLE001
                logger.exception("llm_client_close_failed")
        self.conversation.clear()

    def handle_state(self, agent_id: str, event_id: str, state_name: str, state_value: str) -> None:
        logger.debug("agent_state_received state_name=%s", state_name)
        if state_name == "robot_pose":
            pose = json.loads(state_value)
            logger.info("robot_pose x=%s y=%s yaw=%s", pose.get("x"), pose.get("y"), pose.get("yaw"))
        elif state_name == "tts_status":
            tts = json.loads(state_value)
            tts_state = tts.get("state")
            if isinstance(tts_state, str) and tts_state:
                previous = self.tts_state
                self.tts_state = tts_state
                logger.info("tts_state_changed previous=%s current=%s", previous, self.tts_state)
        elif state_name == "robot_form":
            logger.info("robot_form value=%s", state_value)

    def handle_text_request(
        self,
        *,
        agent_id: str,
        event_id: str,
        raw_text: str,
        param: Any,
        response: UnifiedResponseAdapter,
        trigger_type: str = "asr2llm",
    ) -> None:
        if not raw_text or not raw_text.strip():
            logger.info("asr_text_empty agent_id=%s event_id=%s", agent_id, event_id)
            return

        if trigger_type == "proactive_vision" and self.control_state.proactive_muted:
            logger.info("proactive_dialogue_muted agent_id=%s event_id=%s", agent_id, event_id)
            return

        started_at = time.perf_counter()
        text = self.asr_corrector.normalize(raw_text.strip())
        self.ota_manager.note_user_turn(agent_id)
        history = self.conversation.get_history(agent_id)

        route_result = self.scope_router.classify(
            text,
            session_id=agent_id,
            event_id=event_id,
            history=history,
        )
        current_route = route_name(route_result.route)
        logger.info(
            "scope_route_decided agent_id=%s event_id=%s result=%s",
            agent_id,
            event_id,
            route_result.to_dict(),
        )

        item_id = IdGenerator.generate_item_id()
        if route_result.route is ScopeRoute.TIMEOUT:
            timeout_reply = self.scope_router.config.timeout_reply_text
            response.on_interrupt(event_id, "chat", None)
            response.on_vlm_item_delta(event_id, item_id, timeout_reply)
            response.on_vlm_item_done(event_id, item_id)
            response.on_vlm_done(event_id)
            self.conversation.add_failed_turn(agent_id, user_text=text, assistant_text=timeout_reply)
            elapsed_ms = (time.perf_counter() - started_at) * 1000
            log_conversation(
                agent_id=agent_id,
                event_id=event_id,
                user_text=text,
                intent=current_route,
                assistant_text=timeout_reply,
                elapsed_ms=elapsed_ms,
            )
            self.metrics.record(
                session_id=agent_id,
                event_id=event_id,
                user_text=raw_text,
                normalized_text=text,
                route=current_route,
                assistant_text=timeout_reply,
                elapsed_ms=elapsed_ms,
                wakeup_to_first_audio_ms=elapsed_ms,
                trigger_type=trigger_type,
            )
            return

        if route_result.route is ScopeRoute.NOISE:
            logger.info("noise_input_ignored agent_id=%s event_id=%s", agent_id, event_id)
            return

        if route_result.route is ScopeRoute.STOP:
            logger.info("stop_intent_received agent_id=%s event_id=%s", agent_id, event_id)
            response.on_interrupt(event_id, "chat", None)
            return

        if self.tts_state == "playing":
            logger.info(
                "request_ignored_while_speaking agent_id=%s event_id=%s route=%s",
                agent_id,
                event_id,
                current_route,
            )
            return

        if route_result.route is ScopeRoute.SKILL:
            response.on_interrupt(event_id, "chat", None)
            skill_result = self.skill_handler.handle(
                text,
                history=history,
                session_id=agent_id,
                param=param,
                event_id=event_id,
                response=response,
                item_id=item_id,
            )
            if skill_result.history_text:
                self.conversation.add_turn(agent_id, user_text=text, assistant_text=skill_result.history_text)
            elapsed_ms = (time.perf_counter() - started_at) * 1000
            log_conversation(
                agent_id=agent_id,
                event_id=event_id,
                user_text=text,
                intent=current_route,
                assistant_text=skill_result.assistant_text,
                elapsed_ms=elapsed_ms,
            )
            self.metrics.record(
                session_id=agent_id,
                event_id=event_id,
                user_text=raw_text,
                normalized_text=text,
                route=current_route,
                assistant_text=skill_result.assistant_text,
                elapsed_ms=elapsed_ms,
                wakeup_to_first_audio_ms=elapsed_ms,
                trigger_type=trigger_type,
            )
            return

        response.on_interrupt(event_id, "chat", None)
        llm_waiting_reply = build_llm_waiting_reply(
            get_llm_waiting_replies(self.llm_waiting_replies, current_route)
        )
        if llm_waiting_reply:
            response.on_vlm_item_delta(event_id, item_id, llm_waiting_reply)
            response.on_vlm_item_done(event_id, item_id)

        item_id = IdGenerator.generate_item_id()
        if hasattr(response, "set_before_done_hook"):
            response.set_before_done_hook(
                lambda emitted_text: self.ota_manager.evaluate_and_trigger(
                    session_id=agent_id,
                    user_text=text,
                    emitted_reply=emitted_text,
                    route=current_route,
                )[0]
            )
        reply_text = self.route_dispatcher.dispatch(
            route_result.route,
            HandlerContext(
                user_text=text,
                session_id=agent_id,
                param=param,
                event_id=event_id,
                response=response,
                item_id=item_id,
                history=history,
            ),
        )
        if reply_text:
            extra_suffix = getattr(response, "appended_suffix", "") or ""
            full_reply = (reply_text + extra_suffix).strip()
            self.conversation.add_turn(agent_id, user_text=text, assistant_text=full_reply)
            assistant_text = full_reply
        else:
            timeout_reply = self.llm_timeout_replies[current_route]
            response.on_vlm_item_delta(event_id, item_id, timeout_reply)
            response.on_vlm_item_done(event_id, item_id)
            response.on_vlm_done(event_id)
            self.conversation.add_failed_turn(agent_id, user_text=text, assistant_text=timeout_reply)
            assistant_text = timeout_reply

        spoken_text = "\n".join(part for part in (llm_waiting_reply, assistant_text) if part)
        elapsed_ms = (time.perf_counter() - started_at) * 1000
        log_conversation(
            agent_id=agent_id,
            event_id=event_id,
            user_text=text,
            intent=current_route,
            assistant_text=spoken_text,
            elapsed_ms=elapsed_ms,
        )
        self.metrics.record(
            session_id=agent_id,
            event_id=event_id,
            user_text=raw_text,
            normalized_text=text,
            route=current_route,
            assistant_text=spoken_text,
            elapsed_ms=elapsed_ms,
            wakeup_to_first_audio_ms=elapsed_ms,
            trigger_type=trigger_type,
        )


class HotelAudio2LlmCallback(Audio2LlmCallback):
    """Handles `audio2llm` mode (输入=原始音频, 图像=关, 输出=文本) using local SenseVoice ASR."""

    def __init__(
        self,
        agent_sdk: AgentSdk,
        engine: HotelDialogueEngine,
        asr: SenseVoiceAsr,
    ) -> None:
        super().__init__(agent_sdk)
        self._engine = engine
        self._asr = asr
        self._buffers: dict[str, tuple[float, int, bytearray]] = {}
        self._lock = threading.Lock()

    def _cleanup_stale(self) -> None:
        now = time.monotonic()
        stale = [k for k, (ts, _, _) in self._buffers.items() if now - ts > 60.0]
        for k in stale:
            self._buffers.pop(k, None)

    def on_request(
        self,
        agent_id: str,
        event_id: str,
        flag: int,
        buf: bytes | None,
        param: AgentParam,
        response: Audio2LlmResponse,
    ) -> None:
        if flag == 0:
            sr = extract_sample_rate(param, default=16000)
            with self._lock:
                self._cleanup_stale()
                self._buffers[event_id] = (time.monotonic(), sr, bytearray())
            if buf:
                with self._lock:
                    self._buffers[event_id][2].extend(buf)
            logger.info(
                "audio_request_start agent_id=%s event_id=%s sr=%d init_bytes=%d",
                agent_id,
                event_id,
                sr,
                len(buf) if buf else 0,
            )
            return

        if flag == 1:
            if buf:
                with self._lock:
                    entry = self._buffers.get(event_id)
                    if entry is None:
                        sr = extract_sample_rate(param, default=16000)
                        entry = (time.monotonic(), sr, bytearray())
                        self._buffers[event_id] = entry
                    entry[2].extend(buf)
            return

        if flag == 2:
            with self._lock:
                entry = self._buffers.pop(event_id, None)
            if entry is None:
                audio_bytes = bytes(buf) if buf else b""
                sr = extract_sample_rate(param, default=16000)
            else:
                _, sr, ba = entry
                if buf:
                    ba.extend(buf)
                audio_bytes = bytes(ba)

            logger.info(
                "audio_request_commit agent_id=%s event_id=%s sr=%d total_bytes=%d head_hex=%s",
                agent_id,
                event_id,
                sr,
                len(audio_bytes),
                audio_bytes[:8].hex(),
            )
            raw_text, lang, _ = self._asr.transcribe_pcm(audio_bytes, sample_rate=sr)
            if not raw_text:
                logger.info("audio_asr_empty agent_id=%s event_id=%s", agent_id, event_id)
                return

            normalized = self._engine.asr_corrector.normalize(raw_text)
            response.on_asr_final(event_id, normalized)
            self._engine.handle_text_request(
                agent_id=agent_id,
                event_id=event_id,
                raw_text=normalized,
                param=param,
                response=UnifiedResponseAdapter(response, mode="llm"),
                trigger_type="audio2llm",
            )

    def on_face_info(self, agent_id: str, event_id: str, param: AgentParam) -> None:
        return None

    def on_video_frame(self, agent_id, event_id, flag, buf, is_key_frame, local_ts, param) -> None:
        return None

    def on_state(self, agent_id: str, event_id: str, state_name: str, state_value: str) -> None:
        self._engine.handle_state(agent_id, event_id, state_name, state_value)


class HotelAsr2LlmCallback(Asr2LlmCallback):
    """Handles `asr2llm` mode (输入=ASR识别结果, 图像=关, 输出=文本)."""

    def __init__(self, agent_sdk: AgentSdk, engine: HotelDialogueEngine) -> None:
        super().__init__(agent_sdk)
        self._engine = engine

    def on_request(
        self,
        agent_id: str,
        event_id: str,
        text: str,
        param: AgentParam,
        response: Asr2LlmResponse,
    ) -> None:
        self._engine.handle_text_request(
            agent_id=agent_id,
            event_id=event_id,
            raw_text=text,
            param=param,
            response=UnifiedResponseAdapter(response, mode="llm"),
        )

    def on_face_info(self, agent_id: str, event_id: str, param: AgentParam) -> None:
        return None

    def on_video_frame(self, agent_id, event_id, flag, buf, is_key_frame, local_ts, param) -> None:
        return None

    def on_state(self, agent_id: str, event_id: str, state_name: str, state_value: str) -> None:
        self._engine.handle_state(agent_id, event_id, state_name, state_value)


class HotelAsrVideo2VlmCallback(AsrVideo2VlmCallback):
    """Handles `asr_video2vlm` mode (输入=ASR识别结果, 图像=开, 输出=文本)."""

    def __init__(self, agent_sdk: AgentSdk, engine: HotelDialogueEngine) -> None:
        super().__init__(agent_sdk)
        self._engine = engine

    def on_request(
        self,
        agent_id: str,
        event_id: str,
        flag: int,
        text: str | None,
        buf: bytes | None,
        param: AgentParam,
        response: AsrVideo2VlmResponse,
    ) -> None:
        if flag == 3 and text:
            self._engine.handle_text_request(
                agent_id=agent_id,
                event_id=event_id,
                raw_text=text,
                param=param,
                response=UnifiedResponseAdapter(response, mode="vlm"),
            )

    def on_face_info(self, agent_id: str, event_id: str, param: AgentParam) -> None:
        return None

    def on_video_frame(self, agent_id, event_id, flag, buf, is_key_frame, local_ts, param) -> None:
        return None

    def on_state(self, agent_id: str, event_id: str, state_name: str, state_value: str) -> None:
        self._engine.handle_state(agent_id, event_id, state_name, state_value)


def main() -> None:
    _load_dotenv_if_present()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    logging.getLogger("linksoul_agentsdk.client").addFilter(_SdkStreamingDeltaLogFilter())

    agent_config = load_agent_config("config.json")
    hub_bridge = HubBridge.from_env()
    control_state = DialogueControlState()
    ota_manager = OtaReviewManager.from_env(hub_bridge=hub_bridge)
    ota_server: OtaScreenServer | None = None
    if os.getenv("OTA_SCREEN_ENABLED", "true").strip().lower() not in ("0", "false", "no", "off"):
        ota_host = os.getenv("OTA_SCREEN_HOST", "127.0.0.1").strip() or "127.0.0.1"
        ota_port = int(os.getenv("OTA_SCREEN_PORT", "8765"))
        ota_server = OtaScreenServer(
            ota_manager,
            host=ota_host,
            port=ota_port,
            control_state=control_state,
        )
        ota_server.start()

    engine = HotelDialogueEngine(
        "config.json",
        ota_manager=ota_manager,
        hub_bridge=hub_bridge,
        control_state=control_state,
    )
    asr = SenseVoiceAsr(num_threads=4)

    sdk = AgentSdk.create(
        url=agent_config.sdk_url,
        app_id=agent_config.app_id,
        app_key=agent_config.app_key,
        app_secret=agent_config.app_secret,
    )
    sdk.register_auth(MyAuth())
    # Support audio2llm (multilingual ZH/EN/JA/KO SenseVoice ASR) + asr2llm + asr_video2vlm.
    sdk.register_audio2_llm(HotelAudio2LlmCallback(sdk, engine, asr))
    sdk.register_asr2_llm(HotelAsr2LlmCallback(sdk, engine))
    sdk.register_asr_video2_vlm(HotelAsrVideo2VlmCallback(sdk, engine))

    try:
        sdk.initialize()
        logger.info(
            "application_initialized agent_code=%s modes=audio2llm,asr2llm,asr_video2vlm",
            agent_config.agent_code,
        )
        while True:
            time.sleep(3)
    except KeyboardInterrupt:
        logger.info("application_stopping")
    finally:
        try:
            if ota_server is not None:
                ota_server.stop()
            ota_manager.close()
            engine.close()
            hub_bridge.stop()
        finally:
            sdk.release()


if __name__ == "__main__":
    main()
