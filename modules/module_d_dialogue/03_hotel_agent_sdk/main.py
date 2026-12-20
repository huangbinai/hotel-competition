from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
from metrics_logger import MetricsLogger, direct_guide_reply
from multilingual_asr import SenseVoiceAsr, extract_sample_rate
from ota_manager import OtaReviewManager, OtaScreenServer
from route_dispatcher import build_route_dispatcher
from scope_router import ScopeRoute, ScopeRouter, route_name
from skill_handler import SkillHandler, skill_isolation_enabled


logger = logging.getLogger(__name__)
COMPETITION_AGENT_CODE = "AI_AGENT_4d183159"

_DIALOGUE_LOGGERS = {
    "hotel_extensions", "multilingual_asr", "scope_router", "skill_handler",
    "llm_client", "knowledge_retriever", "route_dispatcher",
    "handlers.business_handler", "handlers.general_chat_handler",
}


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


class _DialoguePrivacyFilter(logging.Filter):
    """Keep component locations only. SDK frames can contain whole turns."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "linksoul_agentsdk" or record.name.startswith("linksoul_agentsdk."):
            if record.levelno < logging.WARNING:
                return False
            record.msg = "sdk_warning_or_error"
        elif record.name in _DIALOGUE_LOGGERS:
            # Derive the label from code metadata without formatting the payload.
            record.msg = f"dialogue_component_event function={record.funcName} line={record.lineno}"
        else:
            return True
        record.args = ()
        record.exc_info = record.exc_text = record.stack_info = None
        return True


def _install_dialogue_log_filters() -> None:
    privacy = _DialoguePrivacyFilter()
    for name in _DIALOGUE_LOGGERS | {"linksoul_agentsdk.client"}:
        logging.getLogger(name).addFilter(privacy)
    # SDK child loggers propagate directly to handlers, bypassing parent filters.
    for handler in logging.getLogger().handlers:
        handler.addFilter(privacy)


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
        "conversation_turn intent=%s elapsed_ms=%.1f reply_chars=%d",
        intent, elapsed_ms, len(assistant_text),
    )


class MyAuth(AgentAuthCallback):
    def on_auth_state(self, app_id: str, code: int, msg: str) -> None:
        if code == 0:
            logger.info("agent_auth_succeeded")
        else:
            logger.error("agent_auth_failed code=%s", code)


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
            logger.info("robot_form_updated")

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
            self.metrics.clear_guide()
            logger.info("asr_text_empty")
            return

        if trigger_type == "proactive_vision" and self.control_state.proactive_muted:
            self.metrics.clear_guide()
            logger.info("proactive_dialogue_muted")
            return

        started_at = time.perf_counter()
        text = self.asr_corrector.normalize(raw_text.strip())
        guide = self.metrics.begin_guide(
            session_id=agent_id, event_id=event_id, user_text=raw_text, normalized_text=text,
            trigger_type=trigger_type, mute=self.control_state.guide_mute_state,
        )
        self.ota_manager.note_user_turn(agent_id)
        history = self.conversation.get_history(agent_id)

        route_result = self.scope_router.classify(
            text,
            session_id=agent_id,
            event_id=event_id,
            history=history,
        )
        current_route = route_name(route_result.route)
        logger.info("scope_route_decided route=%s", current_route)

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
                reply_succeeded=False,
                guide_turn=guide,
                trigger_type=trigger_type,
            )
            return

        if route_result.route is ScopeRoute.NOISE:
            logger.info("noise_input_ignored")
            return

        if route_result.route is ScopeRoute.STOP:
            logger.info("stop_intent_received")
            response.on_interrupt(event_id, "chat", None)
            return

        if self.tts_state == "playing":
            logger.info("request_ignored_while_speaking route=%s", current_route)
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
            if not skill_result.skill_sent:
                self.conversation.add_failed_turn(
                    agent_id, user_text=text, assistant_text=skill_result.assistant_text,
                )
            elif skill_result.history_text:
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
                reply_succeeded=skill_result.skill_sent and bool(response.completed_body(event_id, item_id)),
                guide_turn=guide,
                trigger_type=trigger_type,
            )
            return

        response.on_interrupt(event_id, "chat", None)
        if guide.reply and current_route in {"business", "rag_llm"}:
            response.on_vlm_item_delta(event_id, item_id, guide.reply)
            response.on_vlm_item_done(event_id, item_id)
            response.on_vlm_done(event_id)
            body = response.completed_body(event_id, item_id)
            if body:
                self.conversation.add_turn(agent_id, user_text=text, assistant_text=body)
            self.metrics.record(
                session_id=agent_id, event_id=event_id, user_text=raw_text, normalized_text=text,
                route=current_route, assistant_text=body, elapsed_ms=(time.perf_counter() - started_at) * 1000,
                reply_succeeded=bool(body),
                trigger_type=trigger_type, guide_turn=guide, mute=self.control_state.guide_mute_state,
            )
            return
        llm_waiting_reply = build_llm_waiting_reply(
            get_llm_waiting_replies(self.llm_waiting_replies, current_route)
        )
        if llm_waiting_reply:
            response.on_vlm_item_delta(event_id, item_id, llm_waiting_reply)
            response.on_vlm_item_done(event_id, item_id)

        item_id = IdGenerator.generate_item_id()
        response.begin_reply(event_id, item_id)
        # A fallback sentence or a partial stream is not a successful guide reply.
        reply_failed = False
        ota_triggered = False

        def note_failure() -> None:
            nonlocal reply_failed
            reply_failed = True

        def before_done(body: str) -> str | None:
            nonlocal ota_triggered
            if reply_failed:
                return None
            suffix, ota_triggered = self.ota_manager.evaluate_and_trigger(
                session_id=agent_id, user_text=text, emitted_reply=body, route=current_route,
            )
            return suffix

        response.set_before_done_hook(before_done)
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
                on_reply_failure=note_failure,
                guide_ack=(
                    direct_guide_reply(raw_text, text)
                    if guide.direct_allowed and current_route in {"business", "rag_llm"} else ""
                ),
            ),
        )
        if not (reply_text and reply_text.strip()):
            note_failure()
        send_fallback = reply_failed and response.can_send_fallback
        if send_fallback:
            response.on_vlm_item_delta(event_id, item_id, self.llm_timeout_replies[current_route])
            response.on_vlm_item_done(event_id, item_id)
            response.on_vlm_done(event_id)

        body = response.completed_body(event_id, item_id)
        if body and not reply_failed:
            self.conversation.add_turn(agent_id, user_text=text, assistant_text=body)
        elif body and send_fallback:
            self.conversation.add_failed_turn(agent_id, user_text=text, assistant_text=body)
        elapsed_ms = (time.perf_counter() - started_at) * 1000
        log_conversation(
            agent_id=agent_id,
            event_id=event_id,
            user_text=text,
            intent=current_route,
            assistant_text=body,
            elapsed_ms=elapsed_ms,
        )
        self.metrics.record(
            session_id=agent_id,
            event_id=event_id,
            user_text=raw_text,
            normalized_text=text,
            route=current_route,
            assistant_text=body if not reply_failed else "",
            elapsed_ms=elapsed_ms,
            ota_triggered=bool(ota_triggered),
            reply_succeeded=bool(body) and not reply_failed,
            guide_turn=guide, mute=self.control_state.guide_mute_state,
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
                "audio_request_start sr=%d init_bytes=%d",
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
            try:
                if entry is None:
                    audio_bytes = bytes(buf) if buf else b""
                    sr = extract_sample_rate(param, default=16000)
                else:
                    _, sr, ba = entry
                    if buf:
                        ba.extend(buf)
                    audio_bytes = bytes(ba)

                logger.info(
                    "audio_request_commit sr=%d total_bytes=%d",
                    sr,
                    len(audio_bytes),
                )
                raw_text, _, _ = self._asr.transcribe_pcm(audio_bytes, sample_rate=sr)
                if not raw_text or not raw_text.strip():
                    self._engine.metrics.clear_guide()
                    logger.info("audio_asr_empty")
                    return
                normalized = self._engine.asr_corrector.normalize(raw_text)
                if response.on_asr_final(event_id, normalized) is False:
                    self._engine.metrics.clear_guide()
                    return
            except Exception:
                # A committed but lost user turn still interrupts a pending confirmation.
                self._engine.metrics.clear_guide()
                raise
            self._engine.handle_text_request(
                agent_id=agent_id,
                event_id=event_id,
                raw_text=raw_text,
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
        if flag == 3:
            self._engine.handle_text_request(
                agent_id=agent_id,
                event_id=event_id,
                raw_text=text or "",
                param=param,
                response=UnifiedResponseAdapter(response, mode="vlm"),
            )

    def on_face_info(self, agent_id: str, event_id: str, param: AgentParam) -> None:
        return None

    def on_video_frame(self, agent_id, event_id, flag, buf, is_key_frame, local_ts, param) -> None:
        return None

    def on_state(self, agent_id: str, event_id: str, state_name: str, state_value: str) -> None:
        self._engine.handle_state(agent_id, event_id, state_name, state_value)


def _validate_competition_config(agent_code: str) -> None:
    """Reject legacy application settings before starting any listeners or SDK client."""
    if agent_code != COMPETITION_AGENT_CODE:
        raise ValueError("AGIBOT_AGENT_CODE must match the dedicated hotel agent")
    if os.getenv("OTA_SCREEN_HOST", "").strip() not in ("", "127.0.0.1"):
        raise ValueError("OTA_SCREEN_HOST must be 127.0.0.1")
    if os.getenv("HOTEL_KB_PROVIDER", "").strip().lower() != "ragflow_local":
        raise ValueError("HOTEL_KB_PROVIDER must be ragflow_local")
    if not any(
        item.strip()
        for key in ("RAGFLOW_FAQ_DATASET_IDS", "RAGFLOW_DOC_DATASET_IDS")
        for item in os.getenv(key, "").split(",")
    ):
        raise ValueError("Configure the dedicated hotel RAGFlow datasets before startup")
    for key in ("RAGFLOW_API_KEY", "SCOPE_ROUTER_LLM_API_KEY", "GENERAL_CHAT_LLM_API_KEY", "BUSINESS_LLM_API_KEY"):
        if not os.getenv(key, "").strip():
            raise ValueError(f"{key} is required for the local hotel AI services")
    for key in ("HOTEL_LLM_BASE_URL", "RAGFLOW_BASE_URL", "RERANK_BASE_URL"):
        try:
            url = urlsplit(os.getenv(key, "").strip())
            local = (url.scheme == "http" and url.hostname == "127.0.0.1" and url.port
                     and url.username is None and not url.query and not url.fragment)
        except ValueError:
            local = False
        if not local:
            raise ValueError(f"{key} must use a local HTTP endpoint on 127.0.0.1 with an explicit port")


def main() -> None:
    _load_dotenv_if_present()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    _install_dialogue_log_filters()

    agent_config = load_agent_config("config.json")
    _validate_competition_config(agent_config.agent_code)
    # The cloud Hub is not on this host. Never inherit the legacy localhost:8080 defaults.
    for key in ("DIALOGUE_METRICS_PUSH_URL", "HUB_NAV_REQUEST_URL", "OTA_SCREEN_WEBHOOK_URL"):
        os.environ.setdefault(key, "")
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
    # LinkSoul v1.5.0 supports one passive callback per client.
    sdk.register_audio2_llm(HotelAudio2LlmCallback(sdk, engine, asr))

    try:
        sdk.initialize()
        logger.info(
            "application_initialized agent_code=%s mode=audio2llm skill_isolation=%s",
            agent_config.agent_code, skill_isolation_enabled(),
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
