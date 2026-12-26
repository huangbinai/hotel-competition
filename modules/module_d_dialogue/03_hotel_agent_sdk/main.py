from __future__ import annotations

import json
import logging
import math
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
)
try:
    from linksoul_agentsdk.passive import Audio2LlmCallback, Audio2LlmResponse
except ImportError:  # Offline synthetic SDK stubs omit audio2llm unless explicitly provided.
    class Audio2LlmCallback:  # type: ignore[no-redef]
        def __init__(self, agent_sdk: AgentSdk) -> None:
            self._agent_sdk = agent_sdk

    Audio2LlmResponse = Any  # type: ignore[assignment,misc]

from app_config import load_agent_config, load_reply_route_configs
from base_handler import HandlerContext
from conversation_manager import ConversationManager
from hotel_extensions import AsrCorrector, UnifiedResponseAdapter
from hub_bridge import DialogueControlState, HubBridge
from metrics_logger import MetricsLogger, direct_guide_reply
from ota_manager import OtaReviewManager, OtaScreenServer
from route_dispatcher import build_route_dispatcher
from scope_router import ScopeRoute, ScopeRouter, is_spurious_asr_fragment, route_name
from skill_handler import SkillHandler, skill_isolation_enabled
from volc_asr import VolcRealtimeAsr, VolcRealtimeAsrSession, extract_sample_rate


logger = logging.getLogger(__name__)
COMPETITION_AGENT_CODE = "AI_AGENT_4d183159"
HOTEL_AGENT_CODE = "AI_AGENT_7f9ffc45"
ALLOWED_COMPETITION_AGENT_CODES = frozenset({COMPETITION_AGENT_CODE, HOTEL_AGENT_CODE})

_DIALOGUE_LOGGERS = {
    "controlled_policy", "hotel_extensions", "scope_router", "skill_handler",
    "llm_client", "route_dispatcher", "volc_asr",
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
    route_ms: float | None = None,
    first_delta_ms: float | None = None,
    asr_ms: float | None = None,
    prompt_tokens: int | None = None,
    cached_tokens: int | None = None,
) -> None:
    parts = [f"conversation_turn intent={intent} elapsed_ms={elapsed_ms:.1f} reply_chars={len(assistant_text)}"]
    if asr_ms is not None:
        parts.append(f"asr_ms={asr_ms:.1f}")
    if route_ms is not None:
        parts.append(f"route_ms={route_ms:.1f}")
    if first_delta_ms is not None:
        parts.append(f"first_delta_ms={first_delta_ms:.1f}")
    if prompt_tokens is not None:
        parts.append(f"prompt_tokens={prompt_tokens}")
    if cached_tokens is not None:
        parts.append(f"cached_tokens={cached_tokens}")
    logger.info(" ".join(parts))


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
    """Shared dialogue core for Landison Hotel Jiaxing Nanhu."""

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
        self.tts_state_updated_at: float | None = None
        self._last_reply_chars: int = 0
        self._tts_echo_guard_until: float = 0.0
        self._last_pose: tuple[float, float, float] | None = None
        self._moving_until: float = 0.0
        self._turn_lock = threading.Lock()

    def _ignore_while_speaking_enabled(self) -> bool:
        ignore_flag = os.getenv("HOTEL_IGNORE_WHILE_SPEAKING", "true").strip().lower()
        return ignore_flag not in {"false", "0", "no", "off"}

    def _arm_tts_echo_guard(self, sec: float = 2.0) -> None:
        self._tts_echo_guard_until = max(
            getattr(self, "_tts_echo_guard_until", 0.0),
            time.monotonic() + max(0.0, float(sec)),
        )

    def is_speaking_or_echo_guard(self) -> bool:
        if not self._ignore_while_speaking_enabled():
            return False
        if self._is_tts_actively_playing():
            return True
        return time.monotonic() < getattr(self, "_tts_echo_guard_until", 0.0)

    def _is_robot_moving(self) -> bool:
        flag = os.getenv("HOTEL_IGNORE_WHILE_MOVING", "true").strip().lower()
        if flag in {"false", "0", "no", "off"}:
            return False
        return time.monotonic() < getattr(self, "_moving_until", 0.0)

    def _is_tts_actively_playing(self) -> bool:
        if self.tts_state != "playing":
            return False
        if not self._ignore_while_speaking_enabled():
            logger.info("tts_barge_in_allowed")
            self.tts_state = "interrupted"
            self.tts_state_updated_at = time.monotonic()
            return False
        updated_at = getattr(self, "tts_state_updated_at", None)
        if updated_at is None:
            return True
        raw_max = os.getenv("HOTEL_TTS_PLAYING_MAX_SEC", "8.0").strip()
        try:
            max_sec = max(1.0, float(raw_max))
        except ValueError:
            max_sec = 8.0
        last_chars = getattr(self, "_last_reply_chars", 0)
        guard_sec = min(max_sec, max(2.0, last_chars * 0.16 + 1.5)) if last_chars > 0 else max_sec
        elapsed = time.monotonic() - updated_at
        if elapsed > guard_sec:
            logger.info("tts_state_stale_cleared elapsed_s=%.2f guard_s=%.2f", elapsed, guard_sec)
            self.tts_state = "idle_timeout"
            self.tts_state_updated_at = time.monotonic()
            return False
        return True

    def warmup_async(self) -> threading.Thread | None:
        """Warm up LLM imports, TLS pool, and Ark Prefix Cache in background after SDK init."""
        flag = os.getenv("HOTEL_LLM_WARMUP", "true").strip().lower()
        if flag in {"0", "false", "no", "off"}:
            return None

        def _worker() -> None:
            started_at = time.perf_counter()
            try:
                handlers = getattr(self.route_dispatcher, "_handlers", {}) or {}
                business = handlers.get("business")
                general = handlers.get("general")
                if business is not None and getattr(business, "llm", None) is not None:
                    warmup_msgs = (
                        business.build_warmup_messages()
                        if callable(getattr(business, "build_warmup_messages", None))
                        else None
                    )
                    business.llm.warmup(warmup_msgs)
                if general is not None and getattr(general, "llm", None) is not None:
                    general.llm.warmup(None)
                elapsed_ms = (time.perf_counter() - started_at) * 1000
                logger.info("llm_warmup_completed elapsed_ms=%.1f", elapsed_ms)
            except Exception as exc:  # noqa: BLE001
                logger.warning("llm_warmup_failed error=%s", type(exc).__name__)

        thread = threading.Thread(target=_worker, name="hotel-llm-warmup", daemon=True)
        thread.start()
        return thread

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
            px, py = pose.get("x"), pose.get("y")
            if (
                isinstance(px, (int, float)) and isinstance(py, (int, float))
                and not isinstance(px, bool) and not isinstance(py, bool)
                and math.isfinite(px) and math.isfinite(py)
            ):
                now = time.monotonic()
                prev = getattr(self, "_last_pose", None)
                if prev is not None:
                    ox, oy, ots = prev
                    if 0.0 <= (now - ots) <= 5.0 and math.hypot(px - ox, py - oy) >= 0.12:
                        self._moving_until = max(getattr(self, "_moving_until", 0.0), now + 3.0)
                self._last_pose = (float(px), float(py), now)
            logger.info("robot_pose x=%s y=%s yaw=%s", px, py, pose.get("yaw"))
        elif state_name == "tts_status":
            tts = json.loads(state_value)
            tts_state = tts.get("state")
            if isinstance(tts_state, str) and tts_state:
                previous = self.tts_state
                self.tts_state = tts_state
                self.tts_state_updated_at = time.monotonic()
                if tts_state == "playing":
                    self._arm_tts_echo_guard(1.5)
                elif previous == "playing" and tts_state in ("finished", "idle", "interrupted"):
                    self._arm_tts_echo_guard(1.2)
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
        asr_ms: float | None = None,
        normalized_text: str | None = None,
        captured_during_tts: bool = False,
    ) -> None:
        lock = getattr(self, "_turn_lock", None)
        if lock is None:
            lock = threading.Lock()
            self._turn_lock = lock
        with lock:
            self._handle_text_request_locked(
                agent_id=agent_id,
                event_id=event_id,
                raw_text=raw_text,
                param=param,
                response=response,
                trigger_type=trigger_type,
                asr_ms=asr_ms,
                normalized_text=normalized_text,
                captured_during_tts=captured_during_tts,
            )

    def _handle_text_request_locked(
        self,
        *,
        agent_id: str,
        event_id: str,
        raw_text: str,
        param: Any,
        response: UnifiedResponseAdapter,
        trigger_type: str = "asr2llm",
        asr_ms: float | None = None,
        normalized_text: str | None = None,
        captured_during_tts: bool = False,
    ) -> None:
        if not raw_text or not raw_text.strip():
            logger.info("asr_text_empty")
            return

        if trigger_type == "proactive_vision" and self.control_state.proactive_muted:
            self.metrics.clear_guide()
            logger.info("proactive_dialogue_muted")
            return

        started_at = time.perf_counter()
        text = normalized_text if normalized_text is not None else self.asr_corrector.normalize(raw_text.strip())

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
        route_ms = (time.perf_counter() - started_at) * 1000
        logger.info("scope_route_decided route=%s route_ms=%.1f", current_route, route_ms)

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

        if getattr(guide, "nav_control", None) is not None:
            cancelled, cancel_reason, spoken = self.metrics.dispatch_nav_cancel_sync(
                session_id=agent_id,
                event_id=event_id,
                guide_turn=guide,
                timeout_sec=2.0,
            )
            logger.info(
                "nav_cancel_sync action=%s cancelled=%s reason=%s",
                guide.nav_control, cancelled, cancel_reason or "ok",
            )
            response.on_interrupt(event_id, "chat", None)
            response.on_vlm_item_delta(event_id, item_id, spoken)
            response.on_vlm_item_done(event_id, item_id)
            response.on_vlm_done(event_id)
            self._arm_tts_echo_guard(2.0)
            body = response.completed_body(event_id, item_id)
            if body:
                self._last_reply_chars = len(body)
                self.conversation.add_turn(agent_id, user_text=text, assistant_text=body)
            self.metrics.record(
                session_id=agent_id, event_id=event_id, user_text=raw_text, normalized_text=text,
                route="business", assistant_text=body, elapsed_ms=(time.perf_counter() - started_at) * 1000,
                reply_succeeded=bool(body),
                trigger_type=trigger_type, guide_turn=guide, mute=self.control_state.guide_mute_state,
                nav_dispatched_sync=True,
            )
            return

        if route_result.route is ScopeRoute.STOP:
            logger.info("stop_intent_received")
            response.on_interrupt(event_id, "chat", None)
            return

        if self._is_tts_actively_playing() or (captured_during_tts and self._ignore_while_speaking_enabled()):
            logger.info(
                "request_ignored_while_speaking route=%s echo_capture=%s",
                current_route, captured_during_tts,
            )
            return

        if self._is_robot_moving():
            logger.info("request_ignored_while_moving route=%s", current_route)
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
        if getattr(guide, "dispatch_ready", False) and current_route in {"business", "rag_llm"}:
            dispatched, reject_reason, spoken = self.metrics.dispatch_guide_sync(
                session_id=agent_id,
                event_id=event_id,
                user_text=raw_text,
                normalized_text=text,
                trigger_type=trigger_type,
                guide_turn=guide,
                mute=self.control_state.guide_mute_state,
                timeout_sec=2.0,
            )
            logger.info(
                "guide_sync_dispatch poi=%s dispatched=%s reason=%s",
                guide.poi, dispatched, reject_reason or "ok",
            )
            response.on_vlm_item_delta(event_id, item_id, spoken)
            response.on_vlm_item_done(event_id, item_id)
            response.on_vlm_done(event_id)
            self._arm_tts_echo_guard(2.0)
            body = response.completed_body(event_id, item_id)
            if body:
                self._last_reply_chars = len(body)
                self.conversation.add_turn(agent_id, user_text=text, assistant_text=body)
            self.metrics.record(
                session_id=agent_id, event_id=event_id, user_text=raw_text, normalized_text=text,
                route=current_route, assistant_text=body,
                elapsed_ms=(time.perf_counter() - started_at) * 1000,
                reply_succeeded=bool(body),
                trigger_type=trigger_type, guide_turn=guide,
                mute=self.control_state.guide_mute_state,
                nav_dispatched_sync=True,
            )
            return
        if guide.reply and current_route in {"business", "rag_llm"}:
            response.on_vlm_item_delta(event_id, item_id, guide.reply)
            response.on_vlm_item_done(event_id, item_id)
            response.on_vlm_done(event_id)
            self._arm_tts_echo_guard(2.0)
            body = response.completed_body(event_id, item_id)
            if body:
                self._last_reply_chars = len(body)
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
        if body:
            self._last_reply_chars = len(body)
            self._arm_tts_echo_guard(2.0)
        if body and not reply_failed:
            self.conversation.add_turn(agent_id, user_text=text, assistant_text=body)
        elif body and send_fallback:
            self.conversation.add_failed_turn(agent_id, user_text=text, assistant_text=body)
        elapsed_ms = (time.perf_counter() - started_at) * 1000
        first_delta_at = getattr(response, "first_delta_at", None)
        first_delta_ms = (first_delta_at - started_at) * 1000 if first_delta_at is not None else None
        handler_obj = (getattr(self.route_dispatcher, "_handlers", None) or {}).get(current_route)
        llm_usage = getattr(getattr(handler_obj, "llm", None), "last_usage", None)
        usage_dict = llm_usage if isinstance(llm_usage, dict) else {}
        log_conversation(
            agent_id=agent_id,
            event_id=event_id,
            user_text=text,
            intent=current_route,
            assistant_text=body,
            elapsed_ms=elapsed_ms,
            route_ms=route_ms,
            first_delta_ms=first_delta_ms,
            asr_ms=asr_ms,
            prompt_tokens=usage_dict.get("prompt_tokens"),
            cached_tokens=usage_dict.get("cached_tokens"),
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
            raw_text=text if isinstance(text, str) else "",
            trigger_type="asr2llm",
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


class HotelAudio2LlmCallback(Audio2LlmCallback):
    """Handles `audio2llm` mode (输入=原始音频, 图像=关, 输出=文本) using Volcengine SAUC multilingual ASR (bigmodel_nostream)."""

    def __init__(
        self,
        agent_sdk: AgentSdk,
        engine: HotelDialogueEngine,
        asr: VolcRealtimeAsr,
    ) -> None:
        super().__init__(agent_sdk)
        self._engine = engine
        self._asr = asr
        self._sessions: dict[str, list[Any]] = {}
        self._lock = threading.Lock()

    def _cleanup_stale(self) -> list[VolcRealtimeAsrSession]:
        now = time.monotonic()
        expired: list[VolcRealtimeAsrSession] = []
        for key in list(self._sessions):
            entry = self._sessions[key]
            ts, sess = entry[0], entry[1]
            if now - ts > 60.0:
                self._sessions.pop(key, None)
                expired.append(sess)
        return expired

    def _get_or_create_session(self, event_id: str, param: AgentParam) -> VolcRealtimeAsrSession:
        sr = extract_sample_rate(param, default=16000)
        with self._lock:
            expired = self._cleanup_stale()
            item = self._sessions.get(event_id)
            if item is None:
                sess = self._asr.create_session(sample_rate=sr)
                sess.start()
                captured = self._engine.is_speaking_or_echo_guard()
                self._sessions[event_id] = [time.monotonic(), sess, captured]
            else:
                if self._engine.tts_state == "playing" and self._engine._ignore_while_speaking_enabled():
                    item[2] = True
                sess = item[1]
        for old in expired:
            old.abort()
        return sess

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
            captured = self._engine.is_speaking_or_echo_guard()
            with self._lock:
                expired = self._cleanup_stale()
                previous = self._sessions.pop(event_id, None)
                sess = self._asr.create_session(sample_rate=sr)
                self._sessions[event_id] = [time.monotonic(), sess, captured]
            for old in expired:
                old.abort()
            if previous is not None:
                previous[1].abort()
            sess.start()
            if buf:
                sess.append(buf)
            logger.info("audio_request_start sr=%d init_bytes=%d", sr, len(buf) if buf else 0)
            return

        if flag == 1:
            if buf:
                sess = self._get_or_create_session(event_id, param)
                sess.append(buf)
            return

        if flag == 2:
            with self._lock:
                item = self._sessions.pop(event_id, None)
            if item is not None:
                sess = item[1]
                captured_during_tts = bool(item[2])
            else:
                sess = self._asr.create_session(
                    sample_rate=extract_sample_rate(param, default=16000),
                )
                captured_during_tts = self._engine.is_speaking_or_echo_guard()
            try:
                raw_text, asr_ms, total_bytes = sess.finish(final_chunk=buf)
                logger.info(
                    "audio_request_commit total_bytes=%d asr_ms=%.1f has_text=%s",
                    total_bytes, asr_ms, bool(raw_text),
                )
                if not raw_text or not raw_text.strip():
                    logger.info("audio_asr_empty")
                    return
                if is_spurious_asr_fragment(raw_text):
                    logger.info("audio_asr_fragment_ignored")
                    return
                normalized = self._engine.asr_corrector.normalize(raw_text)
                if response.on_asr_final(event_id, normalized) is False:
                    self._engine.metrics.clear_guide()
                    return
            except Exception:
                self._engine.metrics.clear_guide()
                raise
            self._engine.handle_text_request(
                agent_id=agent_id,
                event_id=event_id,
                raw_text=raw_text,
                param=param,
                response=UnifiedResponseAdapter(response, mode="llm"),
                trigger_type="audio2llm",
                asr_ms=asr_ms,
                normalized_text=normalized,
                captured_during_tts=captured_during_tts,
            )

    def on_face_info(self, agent_id: str, event_id: str, param: AgentParam) -> None:
        return None

    def on_video_frame(self, agent_id, event_id, flag, buf, is_key_frame, local_ts, param) -> None:
        return None

    def on_state(self, agent_id: str, event_id: str, state_name: str, state_value: str) -> None:
        self._engine.handle_state(agent_id, event_id, state_name, state_value)


def _hotel_input_mode() -> str:
    mode = (os.getenv("HOTEL_INPUT_MODE", "asr2llm") or "asr2llm").strip().lower()
    if mode not in ("asr2llm", "audio2llm"):
        raise ValueError("HOTEL_INPUT_MODE must be asr2llm or audio2llm")
    return mode


def _is_valid_llm_url(raw: str) -> bool:
    try:
        url = urlsplit(raw)
        if url.username is not None or url.password is not None or url.query or url.fragment:
            return False
        return url.scheme == "https" and bool(url.hostname)
    except ValueError:
        return False


def _validate_competition_config(agent_code: str) -> None:
    """Reject legacy application settings before starting any listeners or SDK client."""
    mode = _hotel_input_mode()
    if agent_code not in ALLOWED_COMPETITION_AGENT_CODES:
        raise ValueError("AGIBOT_AGENT_CODE must match the dedicated hotel agent")
    if not skill_isolation_enabled():
        raise ValueError("Hotel competition requires HOTEL_SKILL_ISOLATION=true")
    if os.getenv("OTA_SCREEN_HOST", "").strip() not in ("", "127.0.0.1"):
        raise ValueError("OTA_SCREEN_HOST must be 127.0.0.1")
    kb_provider = os.getenv("HOTEL_KB_PROVIDER", "").strip().lower()
    if kb_provider != "inline_context":
        raise ValueError("HOTEL_KB_PROVIDER must be inline_context")
    for key in ("SCOPE_ROUTER_LLM_API_KEY", "GENERAL_CHAT_LLM_API_KEY", "BUSINESS_LLM_API_KEY"):
        if not os.getenv(key, "").strip():
            raise ValueError(f"{key} is required for the hotel AI service")
    if mode == "audio2llm" and not os.getenv("VOLC_ASR_API_KEY", "").strip():
        raise ValueError("VOLC_ASR_API_KEY is required when HOTEL_INPUT_MODE=audio2llm")
    if not _is_valid_llm_url(os.getenv("HOTEL_LLM_BASE_URL", "").strip()):
        raise ValueError("HOTEL_LLM_BASE_URL must use HTTPS")
    kb_rel = os.getenv("HOTEL_KB_INLINE_PATH", "").strip() or "config/hotel_knowledge_full.md"
    kb_path = Path(kb_rel)
    if not kb_path.is_absolute():
        kb_path = Path(__file__).resolve().parent / kb_path
    if not kb_path.is_file() or not kb_path.read_text(encoding="utf-8").strip():
        raise ValueError("HOTEL_KB_INLINE_PATH must point to a non-empty hotel knowledge file")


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

    sdk = AgentSdk.create(
        url=agent_config.sdk_url,
        app_id=agent_config.app_id,
        app_key=agent_config.app_key,
        app_secret=agent_config.app_secret,
    )
    input_mode = _hotel_input_mode()
    sdk.register_auth(MyAuth())
    # LinkSoul v1.5.0 supports one passive callback per client.
    if input_mode == "audio2llm":
        asr = VolcRealtimeAsr.from_env()
        sdk.register_audio2_llm(HotelAudio2LlmCallback(sdk, engine, asr))
    else:
        sdk.register_asr2_llm(HotelAsr2LlmCallback(sdk, engine))

    try:
        sdk.initialize()
        if input_mode == "audio2llm":
            logger.info(
                "application_initialized agent_code=%s mode=audio2llm asr_provider=volcengine skill_isolation=%s",
                agent_config.agent_code, skill_isolation_enabled(),
            )
        else:
            logger.info(
                "application_initialized agent_code=%s mode=asr2llm skill_isolation=%s",
                agent_config.agent_code, skill_isolation_enabled(),
            )
        if not any(
            os.getenv(k, "").strip().startswith(("offline-", "fixture-"))
            for k in ("SCOPE_ROUTER_LLM_API_KEY", "GENERAL_CHAT_LLM_API_KEY", "BUSINESS_LLM_API_KEY")
        ):
            engine.warmup_async()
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
