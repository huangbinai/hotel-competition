"""Shared models and language detection for the V2 dialogue engine."""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any


_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_LATIN_RE = re.compile(r"[a-zA-Z]")


def detect_language(text: str) -> str:
    """Detect zh / en / ja / ko with priority on script-distinctive characters."""
    cleaned = (text or "").strip()
    if not cleaned:
        return "zh"
    if _KANA_RE.search(cleaned):
        return "ja"
    if _HANGUL_RE.search(cleaned):
        return "ko"
    if _CJK_RE.search(cleaned):
        return "zh"
    if _LATIN_RE.search(cleaned):
        return "en"
    return "zh"


@dataclass(frozen=True)
class FastMatchResult:
    """Result from the deterministic Fast Channel."""

    intent: str  # Also includes emergency, clarify and information_only, which never start a guide.
    reply: str
    lang: str
    poi_id: str | None = None
    gesture_id: str | None = None
    faq_id: str | None = None
    dining_id: str | None = None  # Source-backed onward directions. Never a physical POI.
    return_origin: bool = False  # Local instruction to return alone, never inferred from the destination.


@dataclass(frozen=True)
class ToolCall:
    """Normalized tool call emitted by the Slow Channel LLM."""

    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass
class DialogueReply:
    """Unified response returned by DialogueEngine.handle_text()."""

    channel: str  # fast | slow | noise
    intent: str
    lang: str
    user_text: str
    normalized_text: str
    reply: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_results: list[dict[str, Any]] = field(default_factory=list)
    elapsed_ms: float = 0.0
    cached_tokens: int | None = None
    faq_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "intent": self.intent,
            "lang": self.lang,
            "user_text": self.user_text,
            "normalized_text": self.normalized_text,
            "reply": self.reply,
            "tool_calls": self.tool_calls,
            "tool_results": self.tool_results,
            "elapsed_ms": round(self.elapsed_ms, 2),
            "cached_tokens": self.cached_tokens,
            "faq_id": self.faq_id,
        }
