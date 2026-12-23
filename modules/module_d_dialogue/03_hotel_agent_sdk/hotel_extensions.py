from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterator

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

_YOUQUAN_RE = re.compile(
    r"(?:油|由|有|邮|优|游|尤)(?:全|钱|拳|权|泉|船)包[厢箱]|邮箱包[厢箱]"
)
_VIP12_YOUQUAN_RE = re.compile(
    r"(VIP\s*12\s*)(?:全|邮箱|油钱|由钱|有钱|邮钱|优钱|游船|油全|由全|有全|油拳|游权|尤全|邮泉)(?:包[厢箱])",
    re.IGNORECASE,
)
_KO_TRUMP_FRONT_RE = re.compile(
    r"트럼프(?=(?:는|은|가|이|에|에서|로|으로)?\s*(?:어디|몇\s*층|위치|안내|체크인|체크아웃|문의|로비|1층))"
)


class AsrCorrector:
    """Apply deterministic homophone corrections for hotel & Jiaxing proper nouns."""

    def __init__(self, pairs: list[tuple[str, str]]) -> None:
        # Longest wrong-variant first to avoid partial overlaps.
        self._pairs = sorted(pairs, key=lambda x: len(x[0]), reverse=True)
        self._rules: list[tuple[re.Pattern[str] | str, str]] = [
            (re.compile(re.escape(wrong), re.IGNORECASE) if wrong.isascii() else wrong, target)
            for wrong, target in self._pairs
        ]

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
        for pattern, target in self._rules:
            if isinstance(pattern, re.Pattern):
                corrected = pattern.sub(lambda _m, t=target: t, corrected)
            elif pattern in corrected:
                corrected = corrected.replace(pattern, target)
        corrected = _YOUQUAN_RE.sub("由拳包厢", corrected)
        corrected = _VIP12_YOUQUAN_RE.sub(r"\1由拳包厢", corrected)
        corrected = _KO_TRUMP_FRONT_RE.sub("프런트", corrected)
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
        self._item: tuple[str, str] | None = None
        self._item_done = False
        self._done = False
        self._failed = False
        self._emitted_chunks: list[str] = []
        self._appended_suffix: str = ""
        self._on_before_done: Callable[[str], str | None] | None = None
        self._sanitizer = _StreamingSpeechSanitizer()
        self._first_delta_at: float | None = None

    @property
    def first_delta_at(self) -> float | None:
        return self._first_delta_at

    def begin_reply(self, event_id: str, item_id: str) -> None:
        """Separate the answer from a closed waiting item, even with a reused ID."""
        if self._done or (self._item and (not self._item_done or self._item[0] != event_id)):
            self._failed = True
            return
        self._item = (event_id, item_id)
        self._item_done = False
        self._emitted_chunks.clear()
        self._appended_suffix = ""
        self._sanitizer = _StreamingSpeechSanitizer()
        self._first_delta_at = None

    def completed_body(self, event_id: str, item_id: str) -> str:
        """Only successful SDK text callbacks count. They do not prove audio playback."""
        if self._failed or not self._done or not self._item_done or self._item != (event_id, item_id):
            return ""
        return "".join(self._emitted_chunks).strip()

    @property
    def can_send_fallback(self) -> bool:
        return not (self._failed or self._item_done or self._done or self._emitted_chunks)

    @property
    def appended_suffix(self) -> str:
        return self._appended_suffix

    def set_before_done_hook(self, hook: Callable[[str], str | None] | None) -> None:
        self._on_before_done = hook

    def on_interrupt(self, event_id: str, interrupt_type: str, interrupt_tips: str | None) -> None:
        if self._raw.on_interrupt(event_id, interrupt_type, interrupt_tips) is False:
            self._failed = True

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
        if self._failed:
            return
        if self._item is None or (self._item_done and self._item != (event_id, item_id)):
            self.begin_reply(event_id, item_id)
        if self._done or self._item_done or self._item != (event_id, item_id):
            self._failed = True
            return
        clean = self._sanitizer.feed(text_delta)
        if not clean:
            return
        self._emit_body(event_id, item_id, clean)

    def _send(self, method: str, *args: str) -> None:
        try:
            if getattr(self._raw, f"on_{self._mode}_{method}")(*args) is False:
                self._failed = True
        except Exception:
            # A handler may catch the SDK exception and try to finish the stream again.
            self._failed = True
            raise

    def _emit_body(self, event_id: str, item_id: str, clean: str) -> None:
        self._send("item_delta", event_id, item_id, clean)
        if not self._failed:
            if self._first_delta_at is None:
                self._first_delta_at = time.perf_counter()
            self._emitted_chunks.append(clean)

    def on_vlm_item_done(self, event_id: str, item_id: str) -> None:
        if self._item is None:
            self.begin_reply(event_id, item_id)
        if self._item != (event_id, item_id):
            self._failed = True
            return
        if self._item_done or self._done:
            return
        if not self._sanitizer.finish():
            self._failed = True
        hook = self._on_before_done
        self._on_before_done = None
        body = "".join(self._emitted_chunks).strip()
        if hook is not None and body and not self._failed:
            try:
                suffix = hook(body)
            except Exception:  # noqa: BLE001
                self._failed = True
                logger.exception("on_before_done_hook_failed")
                suffix = None
            if suffix:
                clean_suffix = _sanitize_speech_text(suffix)
                if clean_suffix:
                    self._send("item_delta", event_id, item_id, clean_suffix)
                    if not self._failed:
                        self._appended_suffix = clean_suffix

        self._item_done = True
        self._send("item_done", event_id, item_id)

    def on_vlm_done(self, event_id: str) -> None:
        if self._done:
            return
        if not self._item_done or self._item is None or self._item[0] != event_id:
            self._failed = True
            return
        try:
            self._send("done", event_id)
        finally:
            self._done = True


_THINK_OPEN = "<think>"
_THINK_CLOSE = "</think>"
_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CITATION_REF_RE = re.compile(r"##\d+\$\$|\[ID:\d+\]")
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

    def finish(self) -> bool:
        # feed() holds only an unfinished control marker or a hidden thought.
        # A truncated marker must not be read aloud or validate an earlier fragment.
        complete = not self._in_think and not self._buffer
        self._buffer = ""
        self._in_think = False
        return complete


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
    cleaned = _CITATION_REF_RE.sub("", cleaned)
    return _strip_tts_markdown(cleaned)


def _strip_tts_markdown(chunk: str) -> str:
    # Keep natural punctuation; strip Markdown formatting tokens unsuitable for TTS.
    for ch in ("*", "#", "`"):
        if ch in chunk:
            chunk = chunk.replace(ch, "")
    return chunk


_CLAUSE_FLUSH_RE = re.compile(r"[。！？；，、!?;]|(?<!\d)[.,](?!\d)(?=\s|$)")
_HAS_CJK_OR_KANA_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]")


def _join_without_hard_newline(buf: str, part: str) -> str:
    """Replace line breaks so TTS does not pause unnaturally, preserving spaces between Latin words."""
    normalized = part.replace("\r\n", "\n").replace("\r", "\n")
    if "\n" not in normalized:
        return buf + normalized
    segments = normalized.split("\n")
    out = buf
    for idx, seg in enumerate(segments):
        if idx > 0:
            if out and out[-1].isascii() and (out[-1].isalnum() or out[-1] in ".,!?;:"):
                out += " "
        out += seg
    return out


def _find_tts_flush_pos(buf: str) -> int:
    """Return index (exclusive) to flush a natural clause chunk, or 0 to keep buffering."""
    if len(buf) < 4:
        return 0
    # Prefer flushing right after a natural clause/sentence boundary.
    last_end = 0
    for match in _CLAUSE_FLUSH_RE.finditer(buf):
        end = match.end()
        if end >= 4:
            last_end = end
    if last_end:
        # Include trailing space after ASCII punctuation so words stay cleanly separated.
        if last_end < len(buf) and buf[last_end] == " ":
            last_end += 1
        return last_end
    limit = 28 if _HAS_CJK_OR_KANA_RE.search(buf) else 56
    if len(buf) >= limit:
        if not _HAS_CJK_OR_KANA_RE.search(buf):
            space_idx = buf.rfind(" ", 20)
            if space_idx != -1:
                return space_idx + 1
        return len(buf)
    return 0


def iter_smooth_tts_chunks(chunks: Iterator[str]) -> Iterator[str]:
    """Merge tiny streaming LLM deltas into smooth clause-sized TTS chunks and remove hard newlines."""
    buf = ""
    passthrough = False
    for raw in chunks:
        if not raw:
            continue
        if passthrough:
            yield raw
            if "</think>" in raw.lower():
                passthrough = False
            continue
        if "<think" in raw.lower():
            if buf:
                yield buf
                buf = ""
            passthrough = "</think>" not in raw.lower()
            yield raw
            continue
        buf = _join_without_hard_newline(buf, raw)
        if "<think" in buf.lower():
            passthrough = "</think>" not in buf.lower()
            yield buf
            buf = ""
            continue
        cut = _find_tts_flush_pos(buf)
        if cut > 0:
            emit, buf = buf[:cut], buf[cut:]
            if emit:
                yield emit
    if buf:
        yield buf
