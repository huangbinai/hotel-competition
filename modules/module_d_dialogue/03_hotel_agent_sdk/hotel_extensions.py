from __future__ import annotations

import json
import logging
import re
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

_LOCAL_CONFUSION_MAP = Path(__file__).resolve().parent / "config" / "asr_confusion_map.json"
_FALLBACK_CONFUSION_MAP = (
    Path(__file__).resolve().parent.parent
    / "云端知识库"
    / "03_语音识别热词与纠错"
    / "asr_confusion_map.json"
)
DEFAULT_CONFUSION_MAP = (
    _LOCAL_CONFUSION_MAP if _LOCAL_CONFUSION_MAP.exists() else _FALLBACK_CONFUSION_MAP
)


class AsrCorrector:
    """Apply deterministic homophone corrections for hotel & Jiaxing proper nouns."""

    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        # Longest wrong-variant first to avoid partial overlaps.
        self._pairs = sorted(pairs, key=lambda x: len(x[0]), reverse=True)

    @classmethod
    def from_file(cls, path: Path | str = DEFAULT_CONFUSION_MAP) -> "AsrCorrector":
        p = Path(path)
        if not p.exists():
            logger.warning("asr_confusion_map_missing path=%s", p)
            return cls([])
        raw: dict[str, list[str]] = json.loads(p.read_text(encoding="utf-8"))
        pairs: list[tuple[str, str]] = []
        for target, variants in raw.items():
            for wrong in variants:
                if wrong and target and wrong != target:
                    pairs.append((wrong, target))
        logger.info("asr_corrector_loaded rules=%d path=%s", len(pairs), p)
        return cls(pairs)

    def normalize(self, text: str) -> str:
        corrected = text
        for wrong, target in self._pairs:
            if wrong in corrected:
                corrected = corrected.replace(wrong, target)
        if corrected != text:
            logger.info("asr_corrected raw=%s normalized=%s", text, corrected)
        return corrected


class UnifiedResponseAdapter:
    """Uniform response wrapper supporting both Asr2LlmResponse and AsrVideo2VlmResponse.

    Also supports an optional `on_before_done(emitted_text) -> suffix | None` hook
    used by OtaReviewManager to deterministically append OTA speech & trigger the
    lobby incentive screen right before closing the streaming TTS item.
    """

    def __init__(self, raw_response: Any, mode: str) -> None:
        self._raw = raw_response
        self._mode = mode  # "llm" or "vlm"
        self._emitted_chunks: list[str] = []
        self._appended_suffix: str = ""
        self._on_before_done: Callable[[str], str | None] | None = None
        self._sanitizer = _StreamingSpeechSanitizer()

    @property
    def appended_suffix(self) -> str:
        return self._appended_suffix

    def set_before_done_hook(self, hook: Callable[[str], str | None] | None) -> None:
        self._on_before_done = hook

    def on_interrupt(self, event_id: str, interrupt_type: str, interrupt_tips: str | None) -> None:
        self._raw.on_interrupt(event_id, interrupt_type, interrupt_tips)

    def on_skill(
        self,
        event_id: str,
        item_id: str,
        skill_type: str,
        skill_name: str,
        skill_param: Any,
    ) -> None:
        self._raw.on_skill(event_id, item_id, skill_type, skill_name, skill_param)

    def on_vlm_item_delta(self, event_id: str, item_id: str, text_delta: str) -> None:
        clean = self._sanitizer.feed(text_delta)
        if not clean:
            return
        self._emit_delta(event_id, item_id, clean)

    def _emit_delta(self, event_id: str, item_id: str, clean: str) -> None:
        self._emitted_chunks.append(clean)
        if self._mode == "llm":
            self._raw.on_llm_item_delta(event_id, item_id, clean)
        else:
            self._raw.on_vlm_item_delta(event_id, item_id, clean)

    def on_vlm_item_done(self, event_id: str, item_id: str) -> None:
        tail = self._sanitizer.flush()
        if tail:
            self._emit_delta(event_id, item_id, tail)
        hook = self._on_before_done
        self._on_before_done = None
        if hook is not None:
            try:
                suffix = hook("".join(self._emitted_chunks))
            except Exception:  # noqa: BLE001
                logger.exception("on_before_done_hook_failed")
                suffix = None
            if suffix:
                clean_suffix = _sanitize_speech_text(suffix)
                if clean_suffix:
                    self._appended_suffix = clean_suffix
                    self._emit_delta(event_id, item_id, clean_suffix)

        if self._mode == "llm":
            self._raw.on_llm_item_done(event_id, item_id)
        else:
            self._raw.on_vlm_item_done(event_id, item_id)

    def on_vlm_done(self, event_id: str) -> None:
        if self._mode == "llm":
            self._raw.on_llm_done(event_id)
        else:
            self._raw.on_vlm_done(event_id)


_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_RAGFLOW_REF_RE = re.compile(r"##\d+\$\$|\[ID:\d+\]")
_PARTIAL_REF_SUFFIX_RE = re.compile(r"(?:##\d*\$?|#|\[(?:I(?:D(?::\d*)?)?)?)$")


class _StreamingSpeechSanitizer:
    """Statefully strip <think> blocks, RAGFlow citations, and Markdown across chunks."""

    def __init__(self) -> None:
        self._in_think = False
        self._buffer = ""

    def feed(self, chunk: str) -> str:
        if not chunk:
            return ""
        self._buffer += chunk
        output: list[str] = []

        while self._buffer:
            if self._in_think:
                end_idx = self._buffer.lower().find(_THINK_CLOSE)
                if end_idx != -1:
                    self._buffer = self._buffer[end_idx + len(_THINK_CLOSE) :]
                    self._in_think = False
                    continue
                keep = _partial_tag_suffix_len(self._buffer.lower(), _THINK_CLOSE)
                self._buffer = self._buffer[-keep:] if keep else ""
                break

            start_idx = self._buffer.lower().find(_THINK_OPEN)
            if start_idx != -1:
                if start_idx > 0:
                    output.append(_sanitize_speech_text(self._buffer[:start_idx]))
                self._buffer = self._buffer[start_idx + len(_THINK_OPEN) :]
                self._in_think = True
                continue

            hold = max(
                _partial_tag_suffix_len(self._buffer.lower(), _THINK_OPEN),
                _partial_ref_suffix_len(self._buffer),
            )
            if hold > 0:
                emit_part = self._buffer[:-hold]
                self._buffer = self._buffer[-hold:]
                if emit_part:
                    output.append(_sanitize_speech_text(emit_part))
                break

            output.append(_sanitize_speech_text(self._buffer))
            self._buffer = ""
            break

        return "".join(output)

    def flush(self) -> str:
        if self._in_think:
            self._buffer = ""
            self._in_think = False
            return ""
        if not self._buffer:
            return ""
        rest = _sanitize_speech_text(self._buffer)
        self._buffer = ""
        return rest


def _partial_tag_suffix_len(text: str, tag: str) -> int:
    max_len = min(len(text), len(tag) - 1)
    for size in range(max_len, 0, -1):
        if text.endswith(tag[:size]):
            return size
    return 0


def _partial_ref_suffix_len(text: str) -> int:
    match = _PARTIAL_REF_SUFFIX_RE.search(text)
    return len(match.group(0)) if match else 0


def _sanitize_speech_text(chunk: str) -> str:
    cleaned = _THINK_BLOCK_RE.sub("", chunk)
    cleaned = _RAGFLOW_REF_RE.sub("", cleaned)
    return _strip_tts_markdown(cleaned)


def _strip_tts_markdown(chunk: str) -> str:
    # Keep natural punctuation; strip Markdown formatting tokens unsuitable for TTS.
    for ch in ("*", "#", "`"):
        if ch in chunk:
            chunk = chunk.replace(ch, "")
    return chunk
