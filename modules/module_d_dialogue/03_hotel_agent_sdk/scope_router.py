from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from app_config import (
    CONTROL_ROUTE_NAMES,
    DEFAULT_CONFIG_PATH,
    LanguageConfig,
    LlmModelConfig,
    PromptLayoutConfig,
    ROUTE_NAME_PATTERN,
    load_project_config,
    require_dict,
    require_str,
)


logger = logging.getLogger(__name__)

_FAST_STOP_RE = re.compile(
    r"^\s*(?:停止|停一下|别说了|别讲(?:了)?|闭嘴|安静|静音|暂停|取消|算了|不用了|不要了|先停)[。！!.\s]*"
    r"|别讲.{0,8}了|停一下|停止播报|取消带我"
    r"|^\s*(?:stop|quiet|mute|cancel|shut\s+up|never\s+mind)[!.\s]*$"
    r"|^\s*(?:やめ(?:て)?|止めて|黙って|キャンセル)[!！。.\s]*$"
    r"|^\s*(?:그만|멈춰|조용히?|취소)[!！。.\s]*$",
    re.IGNORECASE,
)

_FAST_SKILL_RE = re.compile(
    r"比心|飞吻|挥手|挥挥手|招手|握手|摆手|跳舞|跳个舞|跳支舞|唱歌|放首歌|播放音乐|来首歌|表演|鞠躬|点头|抬头|转圈|抱抱"
    r"|(?:给我|帮我|一起|合个?)拍照|合影|自拍"
    r"|\b(?:wave(?:\s+hands?)?|dance|sing|play\s+music|blow\s+kiss|hand\s+heart|hug|bow|selfie)\b"
    r"|手を振|踊って|歌って|音楽を流|ハグ"
    r"|손\s*흔들|춤\s*(?:춰|추)|노래|음악\s*틀|하트",
    re.IGNORECASE,
)

_FAST_NOISE_FRAGMENT_RE = re.compile(
    r"[¡¿]"
    r"|^\s*[!！]*\s*(?:chau|chao|ciao|hola|gracias|merci|bonjour)\s*[!！.。?？]*\s*$"
    r"|^\s*(?:试试|试一下|请问|嗯+|啊+|哦+|呃+|喂+|ええ+|あ[ーぁあ]+|うーん+|어+)\s*[.。!！?？,，、]*\s*$"
    r"|^[\s.。!！?？,，、;；:：…·\-—~～()（）\[\]【】\"'“”‘’]+$",
    re.IGNORECASE,
)
_NON_FOUR_LANG_SCRIPT_RE = re.compile(
    r"[¡¿\u0370-\u052F\u0590-\u06FF\u0900-\u097F\u0E00-\u0E7F\u1E00-\u1EFF]"
)
_ACCENTED_LATIN_RE = re.compile(r"[\u00C0-\u00D6\u00D8-\u00F6\u00F8-\u00FF]")
_ALLOWED_EN_LOANWORDS_RE = re.compile(r"\b(?:caf[eé]s?|entr[eé]es?|r[eé]sum[eé]s?)\b", re.IGNORECASE)
_CJK_KANA_HANGUL_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")


def is_spurious_asr_fragment(text: str) -> bool:
    """Return True for obvious stray punctuation/foreign-noise/empty-starter ASR fragments."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    if _FAST_NOISE_FRAGMENT_RE.search(cleaned) or _NON_FOUR_LANG_SCRIPT_RE.search(cleaned):
        return True
    if not _CJK_KANA_HANGUL_RE.search(cleaned) and _ACCENTED_LATIN_RE.search(
        _ALLOWED_EN_LOANWORDS_RE.sub("", cleaned)
    ):
        return True
    return False


_ZH_GENERAL_UNIT = r"(?:你好|您好|嗨|哈喽|早上好|下午好|晚上好|谢谢(?:你|您|啦|呀)?(?:带路|帮忙|服务)?|感谢(?:你|您)?|多谢|辛苦了|再见|拜拜|服务真好)"
_FAST_GENERAL_RE = re.compile(
    rf"^\s*{_ZH_GENERAL_UNIT}(?:[，,。!！\s]*{_ZH_GENERAL_UNIT})*[，,。!！\s]*$"
    r"|^\s*(?:hello|hi|hey|good\s+(?:morning|afternoon|evening)|thank(?:s|\s+you)(?:\s+(?:very|so)\s+much)?|goodbye|bye)(?:[,.\s!]+(?:thank(?:s|\s+you)(?:\s+(?:very|so)\s+much)?|goodbye|bye))*[!.,\s]*$"
    r"|^\s*(?:こんにちは|おはよう(?:ございます)?|こんばんは|ありがとう(?:ございます|ございました)?|とても助かりました|助かりました|さようなら)(?:[!！。、\s]*(?:ありがとう(?:ございます|ございました)?|とても助かりました|助かりました|さようなら))*[!！。、\s]*$"
    r"|^\s*(?:안녕하세요|감사합니다|고맙습니다|안내해\s*줘서\s*(?:정말\s*)?감사합니다|안녕히\s*계세요)(?:[!！。,\s]*(?:감사합니다|고맙습니다|안녕히\s*계세요))*[!！。,\s]*$",
    re.IGNORECASE,
)


def _resolve_fast_route_flag(llm_client: TextLlmClient | None, fast_route: bool | None) -> bool:
    if fast_route is not None:
        return bool(fast_route)
    raw = os.getenv("HOTEL_FAST_ROUTE", "").strip().lower()
    if raw in {"true", "1", "yes", "on"}:
        return True
    if raw in {"false", "0", "no", "off"}:
        return False
    return llm_client is None


class ScopeRoute(str, Enum):
    SKILL = "skill"
    STOP = "stop"
    NOISE = "noise"
    TIMEOUT = "timeout"


class TextLlmClient(Protocol):
    """Minimal adapter expected by ScopeRouter.

    Real projects can wrap OpenAI-compatible APIs, private model services,
    customer Agents, or any other classifier behind this callable interface.
    """

    def build_messages(
        self,
        text: str,
        *,
        history: list[dict[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        ...

    def complete_message(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ...


@dataclass(frozen=True)
class ScopeRouteResult:
    route: ScopeRoute | str
    raw_output: Any | None = None

    def to_dict(self) -> dict[str, Any]:
        result = {
            "route": route_name(self.route),
        }
        return result


@dataclass(frozen=True)
class ScopeRouterConfig:
    """Typed schema loaded from config.json."""

    llm: LlmModelConfig
    system_prompt: str
    user_prompt: str
    timeout_reply_text: str
    reply_routes: tuple[tuple[str, str], ...]
    control_routes: tuple[tuple[str, str], ...]
    language: LanguageConfig
    prompt_layout: PromptLayoutConfig

    def __post_init__(self) -> None:
        if not self.system_prompt.strip():
            raise ValueError("router.system_prompt must not be empty")
        if not self.user_prompt.strip():
            raise ValueError("router.user_prompt must not be empty")
        if not self.timeout_reply_text.strip():
            raise ValueError("router.timeout_reply_text must not be empty")
        if not self.reply_routes:
            raise ValueError("router.reply_routes must not be empty")
        if {name for name, _ in self.control_routes} != {
            ScopeRoute.SKILL.value,
            ScopeRoute.STOP.value,
            ScopeRoute.NOISE.value,
        }:
            raise ValueError("router.control_routes must define skill, stop, and noise")

    @classmethod
    def from_file(cls, config_path: str | Path = DEFAULT_CONFIG_PATH) -> "ScopeRouterConfig":
        return cls.from_project_config(load_project_config(config_path))

    @classmethod
    def from_project_config(cls, payload: dict[str, Any]) -> "ScopeRouterConfig":
        reply_routes = _load_reply_route_descriptions(payload)
        language = LanguageConfig.from_project_config(payload)
        prompt_layout = PromptLayoutConfig.from_project_config(payload)
        return cls.from_dict(
            require_dict(payload, "scope_router"),
            language=language,
            prompt_layout=prompt_layout,
            reply_routes=reply_routes,
        )

    @classmethod
    def from_dict(
        cls,
        payload: dict[str, Any],
        *,
        language: LanguageConfig,
        prompt_layout: PromptLayoutConfig,
        reply_routes: tuple[tuple[str, str], ...],
    ) -> "ScopeRouterConfig":
        llm_payload = require_dict(payload, "llm")
        user_prompt = require_str(payload, "user_prompt")
        control_routes_payload = require_dict(payload, "control_routes")
        control_routes = tuple(
            (name, require_str(control_routes_payload, name))
            for name in (
                ScopeRoute.SKILL.value,
                ScopeRoute.STOP.value,
                ScopeRoute.NOISE.value,
            )
        )
        return cls(
            llm=LlmModelConfig.from_dict(llm_payload),
            system_prompt=require_str(payload, "system_prompt"),
            user_prompt=user_prompt,
            timeout_reply_text=require_str(payload, "timeout_reply_text"),
            reply_routes=reply_routes,
            control_routes=control_routes,
            language=language,
            prompt_layout=prompt_layout,
        )


class ScopeRouter:
    """Classifies ASR text into configured reply routes or control routes.

    Developers usually only need to replace ScopeRouterConfig and the llm_client
    adapter. AgentSDK event handling code can keep calling classify(text).
    """

    def __init__(
        self,
        llm_client: TextLlmClient | None = None,
        config: ScopeRouterConfig | None = None,
        *,
        fast_route: bool | None = None,
    ) -> None:
        self._config = config or load_scope_router_config()
        self._llm_client = llm_client or self._create_default_llm_client(self._config)
        self._fast_route = _resolve_fast_route_flag(llm_client, fast_route)

    @classmethod
    def from_config_file(
        cls,
        llm_client: TextLlmClient | None = None,
        config_path: str | Path = DEFAULT_CONFIG_PATH,
    ) -> "ScopeRouter":
        return cls(llm_client, ScopeRouterConfig.from_file(config_path))

    @property
    def config(self) -> ScopeRouterConfig:
        return self._config

    def classify(
        self,
        user_text: str,
        *,
        session_id: str | None = None,
        event_id: str | None = None,
        history: list[dict[str, str]] | None = None,
    ) -> ScopeRouteResult:
        normalized_text = user_text.strip()
        if not normalized_text:
            return ScopeRouteResult(
                route=ScopeRoute.NOISE,
            )

        if self._fast_route:
            fast_result = self._try_fast_route(normalized_text)
            if fast_result is not None:
                return fast_result

        try:
            messages = self._llm_client.build_messages(
                normalized_text,
                history=history,
            )
            raw_output = self._llm_client.complete_message(
                messages,
                tools=self._route_tools(),
                tool_choice="required",
            )
        except TimeoutError:
            logger.info(
                "scope_router_timeout session_id=%s event_id=%s",
                session_id,
                event_id,
            )
            return ScopeRouteResult(route=ScopeRoute.TIMEOUT)
        except Exception as exc:  # noqa: BLE001 - sample code keeps router isolated.
            logger.exception(
                "scope_router_llm_failed session_id=%s event_id=%s error=%s",
                session_id,
                event_id,
                exc,
            )
            return self._fallback(
                reason="router_llm_failed",
                session_id=session_id,
                event_id=event_id,
            )

        return self._parse_tool_call(
            raw_output,
            session_id=session_id,
            event_id=event_id,
        )

    def build_prompt(
        self,
        user_text: str,
    ) -> str:
        """Returns the rendered user prompt for backward-compatible debugging."""

        build_user_prompt = getattr(self._llm_client, "build_user_prompt", None)
        if callable(build_user_prompt):
            return build_user_prompt(user_text)
        return user_text

    def _try_fast_route(self, text: str) -> ScopeRouteResult | None:
        if is_spurious_asr_fragment(text):
            logger.info("scope_route_fast_noise")
            return ScopeRouteResult(route=ScopeRoute.NOISE)
        if len(text) < 2:
            return None
        if _FAST_STOP_RE.search(text):
            logger.info("scope_route_fast_matched route=stop")
            return ScopeRouteResult(route=ScopeRoute.STOP)
        if _FAST_SKILL_RE.search(text):
            logger.info("scope_route_fast_matched route=skill")
            return ScopeRouteResult(route=ScopeRoute.SKILL)
        reply_routes = {name for name, _ in self._config.reply_routes}
        if "general" in reply_routes and _FAST_GENERAL_RE.search(text):
            logger.info("scope_route_fast_matched route=general")
            return ScopeRouteResult(route="general")
        if "business" in reply_routes:
            logger.info("scope_route_fast_matched route=business")
            return ScopeRouteResult(route="business")
        return None

    def close(self) -> None:
        close = getattr(self._llm_client, "close", None)
        if callable(close):
            close()

    def _parse_tool_call(
        self,
        raw_output: dict[str, Any],
        *,
        session_id: str | None,
        event_id: str | None,
    ) -> ScopeRouteResult:
        if not isinstance(raw_output, dict):
            return self._fallback(
                reason="invalid_router_message",
                raw_output=raw_output,
                session_id=session_id,
                event_id=event_id,
            )
        tool_calls = raw_output.get("tool_calls")
        if not isinstance(tool_calls, list) or len(tool_calls) != 1:
            return self._fallback(
                reason="router_must_call_exactly_one_tool",
                raw_output=raw_output,
                session_id=session_id,
                event_id=event_id,
            )
        tool_call = tool_calls[0]
        if not isinstance(tool_call, dict):
            return self._fallback(
                reason="invalid_router_tool_call",
                raw_output=raw_output,
                session_id=session_id,
                event_id=event_id,
            )
        function = tool_call.get("function")
        if not isinstance(function, dict):
            return self._fallback(
                reason="router_tool_call_missing_function",
                raw_output=raw_output,
                session_id=session_id,
                event_id=event_id,
            )
        try:
            arguments = json.loads(function.get("arguments") or "{}")
        except (TypeError, json.JSONDecodeError):
            return self._fallback(
                reason="invalid_router_tool_arguments",
                raw_output=raw_output,
                session_id=session_id,
                event_id=event_id,
            )
        if not isinstance(arguments, dict):
            return self._fallback(
                reason="router_tool_arguments_must_be_empty",
                raw_output=raw_output,
                session_id=session_id,
                event_id=event_id,
            )
        if arguments:
            logger.warning(
                "scope_router_ignoring_extra_tool_args session_id=%s event_id=%s args=%s",
                session_id,
                event_id,
                arguments,
            )
        route = parse_scope_route(
            function.get("name"),
            allowed_reply_routes={name for name, _ in self._config.reply_routes},
        )
        if route is None:
            return self._fallback(
                reason="unknown_router_route",
                raw_output=raw_output,
                session_id=session_id,
                event_id=event_id,
            )
        if route is ScopeRoute.TIMEOUT:
            return self._fallback(
                reason="reserved_timeout_route",
                raw_output=raw_output,
                session_id=session_id,
                event_id=event_id,
            )
        return ScopeRouteResult(
            route=route,
            raw_output=raw_output,
        )

    def _route_tools(self) -> list[dict[str, Any]]:
        routes = (*self._config.reply_routes, *self._config.control_routes)
        return [_route_tool(name, description) for name, description in routes]

    def _fallback(
        self,
        *,
        reason: str,
        session_id: str | None,
        event_id: str | None,
        raw_output: Any | None = None,
    ) -> ScopeRouteResult:
        logger.info(
            "scope_router_fallback session_id=%s event_id=%s reason=%s",
            session_id,
            event_id,
            reason,
        )
        return ScopeRouteResult(
            route=ScopeRoute.TIMEOUT,
            raw_output=raw_output,
        )

    @staticmethod
    def _create_default_llm_client(config: ScopeRouterConfig) -> TextLlmClient:
        from llm_client import LlmClient

        return LlmClient.from_config(config)


def load_scope_router_config(
    config_path: str | Path = DEFAULT_CONFIG_PATH,
) -> ScopeRouterConfig:
    return ScopeRouterConfig.from_file(config_path)


def parse_scope_route(
    value: Any,
    allowed_reply_routes: set[str] | None = None,
) -> ScopeRoute | str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().lower()
    known_route = None
    for route in ScopeRoute:
        if route.value == normalized:
            known_route = route
            break
    if known_route in {
        ScopeRoute.SKILL,
        ScopeRoute.STOP,
        ScopeRoute.NOISE,
        ScopeRoute.TIMEOUT,
    }:
        return known_route
    if allowed_reply_routes is None:
        return known_route
    if normalized not in allowed_reply_routes:
        return None
    return known_route or normalized


def route_name(route: ScopeRoute | str) -> str:
    if isinstance(route, ScopeRoute):
        return route.value
    return route


def _route_tool(name: str, description: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
        },
    }


def _load_reply_route_descriptions(
    payload: dict[str, Any],
) -> tuple[tuple[str, str], ...]:
    configured_routes = require_dict(payload, "reply_routes")
    routes: list[tuple[str, str]] = []
    for name, route_payload in configured_routes.items():
        if not isinstance(name, str) or ROUTE_NAME_PATTERN.fullmatch(name) is None:
            raise ValueError(f"Invalid reply route name: {name}")
        if name in CONTROL_ROUTE_NAMES:
            raise ValueError(f"Control route cannot be configured as a reply route: {name}")
        if not isinstance(route_payload, dict):
            raise ValueError(f"Config field must be an object: reply_routes.{name}")
        routes.append((name, require_str(route_payload, "description")))
    if not routes:
        raise ValueError("Config field reply_routes must not be empty")
    return tuple(routes)
