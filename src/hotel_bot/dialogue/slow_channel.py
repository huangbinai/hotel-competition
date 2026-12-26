"""Single-pass Slow Channel LLM with byte-stable Prefix Cache and native tools."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable

from ..config import Settings
from ..robot.service import GESTURE_RESOURCES
from .models import ToolCall


logger = logging.getLogger(__name__)
_MARKDOWN_STRIP_RE = re.compile(r"[*#`|\[\]]+")
_MULTI_SPACE_RE = re.compile(r"\s+")

LlmCaller = Callable[[list[dict[str, Any]], list[dict[str, Any]]], tuple[str, list[ToolCall], int | None]]


def sanitize_spoken_text(text: str) -> str:
    """Strip stray Markdown symbols and collapse newlines for clean TTS speech."""
    cleaned = _MARKDOWN_STRIP_RE.sub("", text or "")
    cleaned = cleaned.replace("\r", " ").replace("\n", " ")
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()


def build_tools(guidable_pois: list[str]) -> list[dict[str, Any]]:
    """Build the 5 native OpenAI tool definitions dispatched directly in-process."""
    gesture_ids = sorted(GESTURE_RESOURCES.keys())
    return [
        {
            "type": "function",
            "function": {
                "name": "guide_to",
                "description": "当客人明确要求带路前往1楼可导览点位时调用（restaurant 会带至1楼电梯口，luggage 会带至前台）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "poi_id": {"type": "string", "enum": guidable_pois},
                    },
                    "required": ["poi_id"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "cancel_guide",
                "description": "当客人要求取消当前带路返航原点，或要求原地停住等待时调用。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "mode": {"type": "string", "enum": ["return_origin", "stop_hold"]},
                    },
                    "required": ["mode"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "perform_gesture",
                "description": "当客人明确要求机器人做礼仪动作或表演迎宾舞时调用（执行前底层自动校验2m安全净空）。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "gesture_id": {"type": "string", "enum": gesture_ids},
                    },
                    "required": ["gesture_id"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "trigger_ota",
                "description": "当客人表达好评、满意或想了解线上评价打卡时调用，触发前台/屏幕 OTA 提示。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reason": {"type": "string"},
                    },
                    "required": ["reason"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "escalate_staff",
                "description": "当需要前台人工介入（投诉、紧急求助、未收录信息或复杂预订需求）时调用。",
                "parameters": {
                    "type": "object",
                    "properties": {
                        "reason": {"type": "string"},
                    },
                    "required": ["reason"],
                },
            },
        },
    ]


class SlowChannel:
    """Unified single-LLM handler with byte-identical system Prefix Cache."""

    def __init__(
        self,
        *,
        system_prompt: str,
        knowledge_text: str,
        language_directives: dict[str, str],
        timeout_replies: dict[str, str],
        mock_notice: dict[str, str],
        guidable_pois: list[str],
        settings: Settings | None = None,
        llm_caller: LlmCaller | None = None,
    ) -> None:
        self._system_message = (
            f"{system_prompt.strip()}\n\n"
            "<hotel_knowledge>\n"
            f"{knowledge_text.strip()}\n"
            "</hotel_knowledge>"
        )
        self._lang_directives = dict(language_directives)
        self._timeout_replies = dict(timeout_replies)
        self._mock_notice = dict(mock_notice)
        self.tools = build_tools(guidable_pois)
        self._settings = settings
        self._llm_caller = llm_caller
        self._client: Any | None = None

    @property
    def system_message(self) -> str:
        """Byte-identical system prompt used across all turns and languages."""
        return self._system_message

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        llm_caller: LlmCaller | None = None,
    ) -> "SlowChannel":
        prompts = settings.load_prompts()
        pois_data = settings.load_pois()
        guidable = [
            str(p["poi_id"])
            for p in pois_data.get("pois", [])
            if isinstance(p, dict) and p.get("poi_id") and p.get("poi_id") != "charging_station"
        ]
        return cls(
            system_prompt=str(prompts.get("system_prompt") or ""),
            knowledge_text=settings.load_knowledge_text(),
            language_directives=dict(prompts.get("language_directives") or {}),
            timeout_replies=dict(prompts.get("timeout_replies") or {}),
            mock_notice=dict(prompts.get("mock_notice") or {}),
            guidable_pois=guidable,
            settings=settings,
            llm_caller=llm_caller,
        )

    def build_messages(
        self,
        user_text: str,
        *,
        lang: str,
        history: list[dict[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        """Keep messages[0] byte-identical across all turns; inject lang directive into user turn."""
        messages: list[dict[str, Any]] = [{"role": "system", "content": self._system_message}]
        for turn in history or []:
            role = turn.get("role")
            content = turn.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                messages.append({"role": role, "content": content})
        directive = self._lang_directives.get(lang) or self._lang_directives.get("zh") or ""
        user_content = f"{directive}\n\n{user_text}" if directive else user_text
        messages.append({"role": "user", "content": user_content})
        return messages

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if self._settings is None or not self._settings.llm_api_key:
            return None
        from openai import OpenAI

        self._client = OpenAI(
            api_key=self._settings.llm_api_key,
            base_url=self._settings.llm_base_url,
            timeout=self._settings.llm_timeout_sec,
        )
        return self._client

    def _call_openai(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> tuple[str, list[ToolCall], int | None]:
        client = self._get_client()
        assert client is not None and self._settings is not None
        resp = client.chat.completions.create(
            model=self._settings.llm_model,
            messages=messages,
            tools=tools,
            tool_choice="auto",
            temperature=self._settings.llm_temperature,
            max_tokens=self._settings.llm_max_tokens,
            extra_body={"thinking": {"type": "disabled"}},
        )
        choice = resp.choices[0].message
        text = str(choice.content or "")
        calls: list[ToolCall] = []
        for raw_call in getattr(choice, "tool_calls", None) or []:
            fn = getattr(raw_call, "function", None)
            if fn is None:
                continue
            try:
                args = json.loads(fn.arguments or "{}")
            except ValueError:
                args = {}
            if not isinstance(args, dict):
                args = {}
            calls.append(ToolCall(name=str(fn.name), arguments=args))

        cached_tokens: int | None = None
        usage = getattr(resp, "usage", None)
        details = getattr(usage, "prompt_tokens_details", None)
        if details is not None and getattr(details, "cached_tokens", None) is not None:
            cached_tokens = int(details.cached_tokens)
        return text, calls, cached_tokens

    def respond(
        self,
        user_text: str,
        *,
        lang: str,
        history: list[dict[str, str]] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> tuple[str, list[ToolCall], int | None]:
        messages = self.build_messages(user_text, lang=lang, history=history)
        if self._llm_caller is not None:
            raw_text, calls, cached = self._llm_caller(messages, self.tools)
        elif self._settings is not None and self._settings.llm_api_key:
            try:
                raw_text, calls, cached = self._call_openai(messages, self.tools)
            except Exception:
                logger.exception("slow_channel_llm_failed lang=%s", lang)
                fallback = self._timeout_replies.get(lang) or self._timeout_replies.get("zh") or ""
                if on_delta and fallback:
                    on_delta(fallback)
                return fallback, [], None
        else:
            notice = self._mock_notice.get(lang) or self._mock_notice.get("zh") or ""
            if on_delta and notice:
                on_delta(notice)
            return notice, [], None

        reply = sanitize_spoken_text(raw_text)
        if on_delta and reply:
            on_delta(reply)
        return reply, calls, cached
