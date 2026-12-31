"""Single-pass Slow Channel LLM with byte-stable Prefix Cache, time awareness, stream timeout, and native tools."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import queue
import re
import threading
import time
from typing import Any, Callable

from ..config import Settings
from ..robot.service import GESTURE_RESOURCES
from .models import ToolCall


logger = logging.getLogger(__name__)
CN_TZ = timezone(timedelta(hours=8))
_WEEKDAY_ZH = ("星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日")
_MARKDOWN_STRIP_RE = re.compile(r"[*#`|\[\]]+")
_MULTI_SPACE_RE = re.compile(r"\s+")
_SENTENCE_BREAK_RE = re.compile(r"(?:[。！？!?;；\n]|(?<!\d)\.(?!\d))")
_SOFT_COMMA_RE = re.compile(r"[，,]")

LlmCaller = Callable[[list[dict[str, Any]], list[dict[str, Any]]], tuple[str, list[ToolCall], int | None]]
NowProvider = Callable[[], datetime]


def _default_beijing_now() -> datetime:
    return datetime.now(CN_TZ)


def format_beijing_time_context(dt: datetime) -> str:
    cn_dt = dt.astimezone(CN_TZ) if dt.tzinfo is not None else dt.replace(tzinfo=CN_TZ)
    weekday = _WEEKDAY_ZH[cn_dt.weekday()]
    return f"当前北京时间：{cn_dt.strftime('%Y-%m-%d')} {weekday} {cn_dt.strftime('%H:%M')}"


def sanitize_spoken_text(text: str) -> str:
    """Strip stray Markdown symbols and collapse newlines for clean TTS speech."""
    cleaned = _MARKDOWN_STRIP_RE.sub("", text or "")
    cleaned = cleaned.replace("\r", " ").replace("\n", " ")
    return _MULTI_SPACE_RE.sub(" ", cleaned).strip()


class SentenceSmoother:
    """Buffers token deltas and flushes sanitized spoken clauses for low-latency TTS."""

    def __init__(self, on_delta: Callable[[str], None] | None, *, soft_comma_min_chars: int = 36) -> None:
        self._on_delta = on_delta
        self._soft_comma_min_chars = max(12, int(soft_comma_min_chars))
        self._buf = ""
        self.emitted_chunks: list[str] = []

    def feed(self, token: str) -> None:
        if not token:
            return
        self._buf += token
        self._drain()

    def _drain(self) -> None:
        while self._buf:
            match = _SENTENCE_BREAK_RE.search(self._buf)
            if match is not None:
                cut = match.end()
                piece = self._buf[:cut]
                self._buf = self._buf[cut:]
                self._emit(piece)
                continue
            if len(self._buf) >= self._soft_comma_min_chars:
                comma = _SOFT_COMMA_RE.search(self._buf, pos=self._soft_comma_min_chars // 2)
                if comma is not None:
                    cut = comma.end()
                    piece = self._buf[:cut]
                    self._buf = self._buf[cut:]
                    self._emit(piece)
                    continue
            break

    def flush(self) -> str:
        if self._buf:
            piece = self._buf
            self._buf = ""
            self._emit(piece)
        return sanitize_spoken_text(" ".join(self.emitted_chunks))

    def _emit(self, raw_piece: str) -> None:
        cleaned = sanitize_spoken_text(raw_piece)
        if not cleaned:
            return
        self.emitted_chunks.append(cleaned)
        if self._on_delta is not None:
            self._on_delta(cleaned)


def build_tools(guidable_pois: list[str]) -> list[dict[str, Any]]:
    """Build model tools. Navigation stop and resume commands stay local."""
    gesture_ids = sorted(GESTURE_RESOURCES.keys())
    return [
        {
            "type": "function",
            "function": {
                "name": "guide_to",
                "description": "仅在客人明确要求带路到已标定点位时调用。ballroom 仅用于四季国际宴会厅，年代厅只用 niandai 带到步行指引点，不能用 restroom 代替。禾城会客厅只用 hecheng 带到走廊入口。restaurant 仅用于嘉咖啡西餐厅。其他餐饮指引（含曜大堂吧）由本地按具体名称匹配，不得替换成 restaurant 或 elevator。泛称先澄清，未标定场所不可替代。elevator 和 restaurant 只到一楼电梯通道入口，luggage 到前台咨询。仅输出工具调用。",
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
                "name": "perform_gesture",
                "description": "当客人明确要求机器人做礼仪动作或表演迎宾舞时调用（执行前底层自动校验2m安全净空）。调用时只返回工具调用，不先输出承诺文本。",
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


def _extract_cached_tokens(usage: Any) -> int | None:
    if usage is None:
        return None
    details = usage.get("prompt_tokens_details") if isinstance(usage, dict) else getattr(usage, "prompt_tokens_details", None)
    if details is None:
        return None
    val = details.get("cached_tokens") if isinstance(details, dict) else getattr(details, "cached_tokens", None)
    if isinstance(val, int) and not isinstance(val, bool):
        return val
    return None


class SlowChannel:
    """Unified single-LLM handler with byte-identical system Prefix Cache, streaming, and warmup."""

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
        now_fn: NowProvider | None = None,
        business_timeout_sec: float | None = None,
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
        self._now_fn: NowProvider = now_fn or _default_beijing_now
        self._client: Any | None = None
        self._client_lock = threading.Lock()
        self._stream_enabled = bool(getattr(settings, "llm_stream", True)) if settings is not None else True
        if business_timeout_sec is not None:
            self.business_timeout_sec = max(0.05, float(business_timeout_sec))
        else:
            base = float(getattr(settings, "llm_timeout_sec", 8.0)) if settings is not None else 8.0
            self.business_timeout_sec = max(base, 10.0)

    @property
    def system_message(self) -> str:
        """Byte-identical system prompt used across all turns, languages, and timestamps."""
        return self._system_message

    def timeout_reply(self, lang: str) -> str:
        return self._timeout_replies.get(lang) or self._timeout_replies.get("zh") or ""

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        llm_caller: LlmCaller | None = None,
        now_fn: NowProvider | None = None,
        business_timeout_sec: float | None = None,
    ) -> "SlowChannel":
        prompts = settings.load_prompts()
        pois_data = settings.load_pois()
        guidable = [
            str(p["poi_id"])
            for p in pois_data.get("pois", [])
            if isinstance(p, dict) and p.get("poi_id") and p.get("poi_id") != "charging_station"
            and p.get("guide_targets") and p.get("floor") == "1F"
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
            now_fn=now_fn,
            business_timeout_sec=business_timeout_sec,
        )

    def build_messages(
        self,
        user_text: str,
        *,
        lang: str,
        history: list[dict[str, str]] | None = None,
    ) -> list[dict[str, Any]]:
        """Keep messages[0] byte-identical across all turns; inject Beijing time & lang directive into latest user turn."""
        messages: list[dict[str, Any]] = [{"role": "system", "content": self._system_message}]
        for turn in history or []:
            role = turn.get("role")
            content = turn.get("content")
            if role in ("user", "assistant") and isinstance(content, str) and content.strip():
                messages.append({"role": role, "content": content})

        time_ctx = format_beijing_time_context(self._now_fn())
        directive = self._lang_directives.get(lang) or self._lang_directives.get("zh") or ""
        header = f"{time_ctx}\n{directive}" if directive else time_ctx
        messages.append({"role": "user", "content": f"{header}\n\n{user_text}"})
        return messages

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if self._settings is None or not self._settings.llm_api_key:
            return None
        with self._client_lock:
            if self._client is None:
                from openai import OpenAI

                self._client = OpenAI(
                    api_key=self._settings.llm_api_key,
                    base_url=self._settings.llm_base_url,
                    timeout=self._settings.llm_timeout_sec,
                )
        return self._client

    @property
    def program_generation_available(self) -> bool:
        key = self._settings.llm_api_key.strip() if self._settings else ""
        return self._llm_caller is not None or bool(key and not key.startswith(("offline-", "fixture-")))

    def draft_program_json(self, messages: list[dict[str, Any]]) -> str:
        """Use the configured chat client without hotel dialogue tools or their dispatcher."""
        if not self.program_generation_available:
            raise ValueError("尚未配置酒店大模型，请使用模板或手动编排")
        if self._llm_caller is not None:
            text, tools, _ = self._llm_caller(messages, [])
        else:
            client = self._get_client()
            assert client is not None and self._settings is not None
            reply = client.with_options(timeout=45.0, max_retries=0).chat.completions.create(
                model=self._settings.llm_model, messages=messages, temperature=0.35,
                max_tokens=3200, stream=False, response_format={"type": "json_object"},
                extra_body={"thinking": {"type": "disabled"}},
            )
            choice = reply.choices[0]
            if choice.finish_reason == "length":
                raise ValueError("模型输出超长，请缩短节目后重新生成")
            text = choice.message.content
            tools = getattr(choice.message, "tool_calls", None)
        if tools or not isinstance(text, str) or not text.strip():
            raise ValueError("未取得有效节目草稿，请调整描述后重试")
        return text

    def warmup(self) -> dict[str, Any]:
        """Pre-warm TLS pool and Ark Prefix Cache with exact byte-identical system prompt + tools."""
        started = time.perf_counter()
        if self._settings is None or not self._settings.llm_api_key:
            return {"ok": False, "skipped": True, "reason": "no_api_key"}
        key = self._settings.llm_api_key.strip()
        if key.startswith(("offline-", "fixture-")):
            return {"ok": False, "skipped": True, "reason": "offline_key"}
        if not self._settings.llm_base_url.startswith(("https://", "http://127.0.0.1")):
            return {"ok": False, "skipped": True, "reason": "unsupported_base_url"}

        client = self._get_client()
        if client is None:
            return {"ok": False, "skipped": True, "reason": "no_client"}
        messages = [
            {"role": "system", "content": self._system_message},
            {"role": "user", "content": "您好"},
        ]
        resp = client.chat.completions.create(
            model=self._settings.llm_model,
            messages=messages,
            tools=self.tools,
            tool_choice="none",
            temperature=0.0,
            max_tokens=1,
            stream=False,
            extra_body={"thinking": {"type": "disabled"}},
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000, 1)
        cached = _extract_cached_tokens(getattr(resp, "usage", None))
        logger.info("slow_channel_warmup_done elapsed_ms=%.1f cached_tokens=%s", elapsed_ms, cached)
        return {"ok": True, "skipped": False, "elapsed_ms": elapsed_ms, "cached_tokens": cached}

    def warmup_async(self) -> threading.Thread | None:
        """Warm up Prefix Cache in background without delaying startup."""
        if self._settings is None or not getattr(self._settings, "llm_warmup", True):
            return None
        if not self._settings.llm_api_key or self._settings.llm_api_key.strip().startswith(("offline-", "fixture-")):
            return None

        def _worker() -> None:
            try:
                self.warmup()
            except Exception:
                logger.exception("slow_channel_warmup_failed")

        t = threading.Thread(target=_worker, name="hotel-llm-warmup", daemon=True)
        t.start()
        return t

    def _parse_tool_calls(self, raw_calls: list[Any]) -> list[ToolCall]:
        calls: list[ToolCall] = []
        for raw_call in raw_calls:
            fn = getattr(raw_call, "function", None)
            if fn is None:
                continue
            name = str(getattr(fn, "name", "") or "").strip()
            if not name:
                continue
            raw_args = getattr(fn, "arguments", "") or "{}"
            try:
                args = json.loads(raw_args)
            except ValueError:
                args = {}
            if not isinstance(args, dict):
                args = {}
            calls.append(ToolCall(name=name, arguments=args))
        return calls

    def _call_openai_stream(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        on_delta: Callable[[str], None],
    ) -> tuple[str, list[ToolCall], int | None]:
        """Iterate streaming response via daemon queue with strict business timeout on first & idle chunks."""
        client = self._get_client()
        assert client is not None and self._settings is not None
        req: dict[str, Any] = {
            "model": self._settings.llm_model,
            "messages": messages,
            "tools": tools,
            "tool_choice": "auto",
            "temperature": self._settings.llm_temperature,
            "max_tokens": self._settings.llm_max_tokens,
            "stream": True,
            "extra_body": {"thinking": {"type": "disabled"}},
        }
        if self._settings.llm_base_url.startswith("https://"):
            req["stream_options"] = {"include_usage": True}

        ev_queue: queue.Queue[tuple[str, Any]] = queue.Queue()
        stop_flag = threading.Event()
        stream_lock = threading.Lock()
        active_stream: Any = None

        def _take_stream() -> Any:
            nonlocal active_stream
            with stream_lock:
                stream, active_stream = active_stream, None
                return stream

        def _close_stream(stream: Any) -> None:
            close = getattr(stream, "close", None)
            if callable(close):
                try:
                    close()
                except Exception:
                    logger.exception("slow_channel_stream_close_failed")

        def _worker() -> None:
            nonlocal active_stream
            try:
                stream = client.chat.completions.create(**req)
                with stream_lock:
                    active_stream = stream
                    if stop_flag.is_set():
                        # The business deadline may have elapsed during create().
                        # Even the first next() can block on network I/O.
                        return
                for chunk in stream:
                    if stop_flag.is_set():
                        return
                    ev_queue.put(("chunk", chunk))
                if not stop_flag.is_set():
                    ev_queue.put(("done", None))
            except Exception as exc:
                if not stop_flag.is_set():
                    ev_queue.put(("error", exc))
                else:
                    logger.debug("slow_channel_stream_interrupted", exc_info=True)
            finally:
                _close_stream(_take_stream())

        worker = threading.Thread(target=_worker, name="hotel-llm-stream", daemon=True)
        worker.start()

        smoother = SentenceSmoother(on_delta)
        raw_parts: list[str] = []
        tool_acc: dict[int, dict[str, str]] = {}
        cached_tokens: int | None = None
        got_first = False
        completed = False

        try:
            while True:
                try:
                    kind, payload = ev_queue.get(timeout=self.business_timeout_sec)
                except queue.Empty as exc:
                    phase = "stream_idle" if got_first else "stream_first_chunk"
                    raise TimeoutError(
                        f"SlowChannel {phase} timed out after {self.business_timeout_sec:.2f}s"
                    ) from exc

                if kind == "done":
                    completed = True
                    break
                if kind == "error":
                    raise payload

                chunk = payload
                got_first = True
                usage_cached = _extract_cached_tokens(getattr(chunk, "usage", None))
                if usage_cached is not None:
                    cached_tokens = usage_cached
                choices = getattr(chunk, "choices", None) or []
                if not choices:
                    continue
                delta = getattr(choices[0], "delta", None)
                if delta is None:
                    continue
                content = getattr(delta, "content", None)
                if isinstance(content, str) and content:
                    raw_parts.append(content)
                    smoother.feed(content)
                for tc in getattr(delta, "tool_calls", None) or []:
                    idx = int(getattr(tc, "index", 0) or 0)
                    slot = tool_acc.setdefault(idx, {"name": "", "arguments": ""})
                    fn = getattr(tc, "function", None)
                    if fn is not None:
                        if getattr(fn, "name", None):
                            slot["name"] += str(fn.name)
                        if getattr(fn, "arguments", None):
                            slot["arguments"] += str(fn.arguments)
        finally:
            stop_flag.set()
            if not completed:
                # The reader or the cancelling caller closes the stream, never
                # both. A stuck transport close must not stall voice fallback.
                stream = _take_stream()
                if stream is not None:
                    closer = threading.Thread(target=_close_stream, args=(stream,), name="hotel-llm-close", daemon=True)
                    try:
                        closer.start()
                    except RuntimeError:
                        logger.exception("slow_channel_close_thread_unavailable")
                        _close_stream(stream)
                    else:
                        closer.join(timeout=0.05)

        smoother.flush()
        full_text = sanitize_spoken_text("".join(raw_parts))
        calls: list[ToolCall] = []
        for idx in sorted(tool_acc):
            slot = tool_acc[idx]
            name = slot["name"].strip()
            if not name:
                continue
            try:
                args = json.loads(slot["arguments"] or "{}")
            except ValueError:
                args = {}
            if not isinstance(args, dict):
                args = {}
            calls.append(ToolCall(name=name, arguments=args))
        return full_text, calls, cached_tokens

    def _call_openai(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
    ) -> tuple[str, list[ToolCall], int | None]:
        client = self._get_client()
        assert client is not None and self._settings is not None
        resp = client.with_options(timeout=self.business_timeout_sec, max_retries=0).chat.completions.create(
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
        calls = self._parse_tool_calls(list(getattr(choice, "tool_calls", None) or []))
        cached_tokens = _extract_cached_tokens(getattr(resp, "usage", None))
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
        already_streamed = False
        if self._llm_caller is not None:
            raw_text, calls, cached = self._llm_caller(messages, self.tools)
        elif self._settings is not None and self._settings.llm_api_key:
            try:
                if on_delta is not None and self._stream_enabled:
                    raw_text, calls, cached = self._call_openai_stream(messages, self.tools, on_delta)
                    already_streamed = True
                else:
                    raw_text, calls, cached = self._call_openai(messages, self.tools)
            except Exception:
                logger.exception("slow_channel_llm_failed lang=%s", lang)
                fallback = self.timeout_reply(lang)
                if on_delta and fallback:
                    on_delta(fallback)
                return fallback, [], None
        else:
            notice = self._mock_notice.get(lang) or self._mock_notice.get("zh") or ""
            if on_delta and notice:
                on_delta(notice)
            return notice, [], None

        reply = sanitize_spoken_text(raw_text)
        if on_delta and reply and not already_streamed:
            smoother = SentenceSmoother(on_delta)
            smoother.feed(reply)
            smoother.flush()
        return reply, calls, cached
