"""Volcengine Doubao SAUC "一句话识别" (bigmodel_nostream) binary WebSocket client.

Uses Volcengine's v3 binary streaming protocol (`volc.seedasr.sauc.duration`) with
`enable_auto_lang: true` for automatic zh/en/ja/ko recognition over the same
`X-Api-Key` credential. Pure stdlib plus lazy-imported `websocket`
(`websocket-client`) so offline `-S` smoke checks stay dependency-free. No audio,
transcript text, or API keys are ever logged.
"""

from __future__ import annotations

import array
from dataclasses import dataclass
import gzip
import json
import logging
import math
import os
from pathlib import Path
import queue
import re
import select
import struct
import sys
import threading
import time
from typing import Any, Callable
import uuid


logger = logging.getLogger(__name__)

DEFAULT_VOLC_ASR_URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_nostream"
DEFAULT_VOLC_ASR_RESOURCE_ID = "volc.seedasr.sauc.duration"
DEFAULT_VOLC_ASR_MODEL = "bigmodel"
DEFAULT_CONFUSION_MAP = Path(__file__).resolve().parents[3] / "config" / "asr_corrections.json"
_PCM_CHUNK_BYTES = 6400  # 200ms at 16kHz 16-bit mono PCM
_MIN_AUDIO_SEC = 0.15
_MIN_RMS = 0.004

# Volcengine SAUC v3 binary protocol constants (matches official protocol.py)
_PROTO_V1 = 0b0001
_MSG_FULL_CLIENT_REQ = 0b0001
_MSG_AUDIO_ONLY_REQ = 0b0010
_MSG_SERVER_FULL_RESP = 0b1001
_MSG_SERVER_ERROR_RESP = 0b1111
_FLAG_POS_SEQ = 0b0001
_FLAG_NEG_WITH_SEQ = 0b0011
_SERIAL_NONE = 0b0000
_SERIAL_JSON = 0b0001
_COMPRESS_GZIP = 0b0001


def _build_header(
    msg_type: int,
    flags: int,
    serialization: int = _SERIAL_JSON,
    compression: int = _COMPRESS_GZIP,
) -> bytes:
    return bytes(
        (
            (_PROTO_V1 << 4) | 1,
            (msg_type << 4) | flags,
            (serialization << 4) | compression,
            0x00,
        )
    )


def build_full_client_request(seq: int, payload: dict[str, Any]) -> bytes:
    """Encode a SAUC v3 full client JSON request frame (gzip-compressed)."""
    header = _build_header(_MSG_FULL_CLIENT_REQ, _FLAG_POS_SEQ, _SERIAL_JSON, _COMPRESS_GZIP)
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    compressed = gzip.compress(raw)
    return header + struct.pack(">i", seq) + struct.pack(">I", len(compressed)) + compressed


def build_audio_only_request(seq: int, pcm_chunk: bytes, *, is_last: bool = False) -> bytes:
    """Encode a SAUC v3 audio-only request frame (gzip-compressed)."""
    if is_last:
        flags = _FLAG_NEG_WITH_SEQ
        wire_seq = -seq
    else:
        flags = _FLAG_POS_SEQ
        wire_seq = seq
    header = _build_header(_MSG_AUDIO_ONLY_REQ, flags, _SERIAL_JSON, _COMPRESS_GZIP)
    compressed = gzip.compress(pcm_chunk)
    return header + struct.pack(">i", wire_seq) + struct.pack(">I", len(compressed)) + compressed


@dataclass(frozen=True)
class SaucResponse:
    """Parsed SAUC v3 server binary response frame."""

    code: int = 0
    event: int = 0
    is_last_package: bool = False
    payload_sequence: int = 0
    payload_msg: dict[str, Any] | None = None


def parse_sauc_response(raw: bytes) -> SaucResponse:
    """Decode a SAUC v3 binary server response frame."""
    if len(raw) < 4:
        return SaucResponse(code=-1)

    header_words = raw[0] & 0x0F
    msg_type = raw[1] >> 4
    flags = raw[1] & 0x0F
    serialization = raw[2] >> 4
    compression = raw[2] & 0x0F

    payload = raw[header_words * 4 :]
    payload_sequence = 0
    is_last_package = False
    event = 0
    code = 0

    if flags & 0x01:
        if len(payload) < 4:
            return SaucResponse(code=-1)
        payload_sequence = struct.unpack(">i", payload[:4])[0]
        payload = payload[4:]
    if flags & 0x02:
        is_last_package = True
    if flags & 0x04:
        if len(payload) < 4:
            return SaucResponse(code=-1)
        event = struct.unpack(">i", payload[:4])[0]
        payload = payload[4:]

    if msg_type == _MSG_SERVER_FULL_RESP:
        if len(payload) < 4:
            return SaucResponse(code=-1)
        payload_size = struct.unpack(">I", payload[:4])[0]
        payload = payload[4 : 4 + payload_size]
    elif msg_type == _MSG_SERVER_ERROR_RESP:
        if len(payload) < 8:
            return SaucResponse(code=-1)
        code = struct.unpack(">i", payload[:4])[0]
        payload_size = struct.unpack(">I", payload[4:8])[0]
        payload = payload[8 : 8 + payload_size]

    payload_msg: dict[str, Any] | None = None
    if payload:
        if compression == _COMPRESS_GZIP:
            try:
                payload = gzip.decompress(payload)
            except Exception:  # noqa: BLE001
                logger.warning("volc_asr_decompress_failed")
                return SaucResponse(
                    code=code,
                    event=event,
                    is_last_package=is_last_package,
                    payload_sequence=payload_sequence,
                )
        if serialization == _SERIAL_JSON:
            try:
                parsed = json.loads(payload.decode("utf-8"))
                if isinstance(parsed, dict):
                    payload_msg = parsed
            except Exception:  # noqa: BLE001
                logger.warning("volc_asr_json_decode_failed")

    return SaucResponse(
        code=code,
        event=event,
        is_last_package=is_last_package,
        payload_sequence=payload_sequence,
        payload_msg=payload_msg,
    )


def _extract_result_text(payload_msg: dict[str, Any] | None) -> str:
    if not isinstance(payload_msg, dict):
        return ""
    result = payload_msg.get("result")
    if not isinstance(result, dict):
        return ""
    text = result.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()
    utterances = result.get("utterances")
    if isinstance(utterances, list):
        parts = [
            item["text"].strip()
            for item in utterances
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip()
        ]
        if parts:
            return "".join(parts).strip()
    return ""


def load_default_keywords(
    confusion_map_path: Path | str | None = None,
    *,
    extra: tuple[str, ...] = (),
    limit: int = 50,
) -> tuple[str, ...]:
    """Load canonical hotel proper nouns for optional corpus context hotwords."""
    path = Path(confusion_map_path) if confusion_map_path else DEFAULT_CONFUSION_MAP
    seen: set[str] = set()
    words: list[str] = []

    def _add(raw: str) -> None:
        item = raw.strip()
        if item and item not in seen and len(words) < limit:
            seen.add(item)
            words.append(item)

    for seed in ("嘉兴南湖雷迪森酒店", "嘉咖啡西餐厅"):
        _add(seed)
    if path.is_file():
        try:
            mapping = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(mapping, dict):
                for key in mapping:
                    if isinstance(key, str):
                        _add(key)
        except Exception:  # noqa: BLE001 - keywords are best-effort hints.
            logger.warning("volc_asr_keywords_load_failed")
    for item in extra:
        _add(item)
    return tuple(words)


def extract_sample_rate(param: Any, default: int = 16000) -> int:
    """Read sample rate from LinkSoul AgentParam without crashing on missing accessors."""
    for attr in ("get_ext_param", "to_dict", "as_dict"):
        try:
            getter = getattr(param, attr, None)
            data = getter() if callable(getter) else None
        except Exception:  # noqa: BLE001
            continue
        if not isinstance(data, dict):
            continue
        for key in ("sampleRate", "sample_rate", "rate"):
            value = data.get(key)
            if isinstance(value, str) and re.fullmatch(r"[0-9]{4,5}", value.strip()):
                value = int(value)
            if isinstance(value, int) and 8000 <= value <= 48000:
                return value
    return default


def strip_wav_header(audio_bytes: bytes, default_sr: int = 16000) -> tuple[bytes, int]:
    """Strip a RIFF/WAVE header if present and return raw 16-bit little-endian PCM + rate."""
    if len(audio_bytes) >= 44 and audio_bytes[:4] == b"RIFF" and audio_bytes[8:12] == b"WAVE":
        sr = int.from_bytes(audio_bytes[24:28], "little")
        rate = sr if 8000 <= sr <= 48000 else default_sr
        offset = 12
        while offset + 8 <= len(audio_bytes):
            chunk_id = audio_bytes[offset : offset + 4]
            chunk_size = int.from_bytes(audio_bytes[offset + 4 : offset + 8], "little")
            data_start = offset + 8
            if chunk_id == b"data":
                return audio_bytes[data_start : data_start + chunk_size], rate
            offset = data_start + chunk_size + (chunk_size % 2)
        return audio_bytes[44:], rate
    return audio_bytes, default_sr


def pcm16_rms(pcm_bytes: bytes) -> float:
    """Compute normalized RMS amplitude [0, 1] for signed 16-bit little-endian PCM."""
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return 0.0
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    total = sum(v * v for v in samples)
    return math.sqrt(total / len(samples)) / 32768.0


def _pcm16_stats(pcm_bytes: bytes) -> tuple[int, int, int, int]:
    usable = len(pcm_bytes) - (len(pcm_bytes) % 2)
    if usable <= 0:
        return 0, 0, 0, 0
    samples = array.array("h")
    samples.frombytes(pcm_bytes[:usable])
    if sys.byteorder != "little":
        samples.byteswap()
    return sum(v * v for v in samples), len(samples), max(abs(min(samples)), abs(max(samples))), samples.count(0)


def _is_meaningful_transcript(text: str) -> bool:
    """Reject bare punctuation or stray single ASCII noise tokens."""
    core = re.sub(r"[\s\.,!?;:'\"`~\-\(\)\[\]{}。，！？；：、…—·《》「」『』]+", "", text)
    if not core:
        return False
    if len(core) == 1 and core.isascii():
        return False
    return True


def _close_ws_fast(ws: Any) -> None:
    """Close WebSocket without waiting on the default 3-second close handshake."""
    try:
        ws.close(timeout=0)
    except TypeError:
        try:
            ws.close()
        except Exception:  # noqa: BLE001
            pass
    except Exception:  # noqa: BLE001
        pass


def _default_ws_factory(url: str, *, header: list[str], timeout: float) -> Any:
    import websocket  # Lazy import so offline -S smoke checks need no third-party deps.

    return websocket.create_connection(url, header=header, timeout=timeout)


@dataclass(frozen=True)
class VolcRealtimeAsrConfig:
    api_key: str
    url: str = DEFAULT_VOLC_ASR_URL
    resource_id: str = DEFAULT_VOLC_ASR_RESOURCE_ID
    model_name: str = DEFAULT_VOLC_ASR_MODEL
    enable_auto_lang: bool = True
    language: str = ""
    enable_ddc: bool = False
    timeout_seconds: float = 8.0
    keywords: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.api_key.strip():
            raise ValueError("VOLC_ASR_API_KEY is required for Volcengine SAUC ASR")
        if not self.resource_id.strip():
            raise ValueError("VOLC_ASR_RESOURCE_ID is required for Volcengine SAUC ASR")


class VolcRealtimeAsrSession:
    """One per-utterance streaming session over Volcengine SAUC v3 bigmodel_nostream."""

    def __init__(
        self,
        config: VolcRealtimeAsrConfig,
        *,
        sample_rate: int = 16000,
        ws_factory: Callable[..., Any] = _default_ws_factory,
    ) -> None:
        self._config = config
        self._sample_rate = sample_rate
        self._ws_factory = ws_factory
        self._queue: queue.Queue[tuple[str, bytes]] = queue.Queue()
        # Serialize ingestion and the corresponding unbounded queue write. The
        # sender never holds this lock across network I/O or a thread join.
        self._state_lock = threading.RLock()
        self._ack_event = threading.Event()
        self._done_event = threading.Event()
        self._abort_event = threading.Event()
        self._started = False
        self._finished = False
        self._first_chunk = True
        self._total_bytes = 0
        self._sum_sq = 0
        self._sample_count = 0
        self._peak = 0
        self._zero_samples = 0
        self._latest_text = ""
        self._final_text = ""
        self._sent_final = False
        self._error_code = ""
        self._ws: Any = None
        self._worker: threading.Thread | None = None
        self._reader: threading.Thread | None = None
        self._pending_pcm = bytearray()

    @property
    def total_bytes(self) -> int:
        with self._state_lock:
            return self._total_bytes

    @property
    def final_confirmed(self) -> bool:
        """Only an explicit, non-empty final response can authorize movement."""
        with self._state_lock:
            return bool(self._sent_final and self._final_text and not self._error_code and not self._abort_event.is_set())

    def _build_full_client_payload(self) -> dict[str, Any]:
        audio: dict[str, Any] = {
            "format": "pcm",
            "codec": "raw",
            "rate": self._sample_rate,
            "bits": 16,
            "channel": 1,
        }
        request: dict[str, Any] = {
            "model_name": self._config.model_name,
            "enable_itn": True,
            "enable_punc": True,
            "enable_ddc": self._config.enable_ddc,
            "show_utterances": True,
        }
        lang = self._config.language.strip()
        if lang:
            audio["language"] = lang
        elif self._config.enable_auto_lang:
            request["enable_auto_lang"] = True

        # Volcengine forbids combining corpus/context with enable_auto_lang.
        if not request.get("enable_auto_lang") and self._config.keywords:
            context_obj = {"hotwords": [{"word": w} for w in self._config.keywords]}
            request["corpus"] = {
                "context": json.dumps(context_obj, ensure_ascii=False),
            }

        return {
            "user": {"uid": "hotel-dialogue-d"},
            "audio": audio,
            "request": request,
        }

    def start(self) -> None:
        with self._state_lock:
            if self._started or self._finished:
                return
            worker = threading.Thread(target=self._run_sender, name="volc-asr-send", daemon=True)
            worker.start()
            self._worker = worker
            self._started = True

    def _ingest_chunk(self, chunk: bytes | None) -> bytes:
        if not chunk:
            return b""
        data = bytes(chunk)
        if self._first_chunk:
            self._first_chunk = False
            data, detected_sr = strip_wav_header(data, default_sr=self._sample_rate)
            if detected_sr != self._sample_rate:
                self._sample_rate = detected_sr
        if not data:
            return b""
        self._pending_pcm.extend(data)
        usable = len(self._pending_pcm) - (len(self._pending_pcm) % 2)
        if usable <= 0:
            return b""
        ready = bytes(self._pending_pcm[:usable])
        del self._pending_pcm[:usable]
        sum_sq, count, peak, zeros = _pcm16_stats(ready)
        with self._state_lock:
            self._total_bytes += len(ready)
            self._sum_sq += sum_sq
            self._sample_count += count
            self._peak = max(self._peak, peak)
            self._zero_samples += zeros
        return ready

    def append(self, chunk: bytes | None) -> None:
        if not chunk:
            return
        with self._state_lock:
            if self._finished:
                return
            self.start()
            ready = self._ingest_chunk(chunk)
            if ready:
                self._queue.put(("chunk", ready))

    def signal_stats(self) -> dict[str, float]:
        """Return aggregate signal measurements only. No PCM or transcript is retained here."""
        with self._state_lock:
            count = self._sample_count
            return {
                "duration_ms": count * 1000 / self._sample_rate,
                "rms": math.sqrt(self._sum_sq / max(count, 1)) / 32768.0,
                "peak": self._peak / 32768.0,
                "zero_fraction": self._zero_samples / max(count, 1),
            }

    def _send_binary(self, ws: Any, frame: bytes) -> None:
        ws.send_binary(frame)

    def _sanitize_error_detail(self, exc: BaseException) -> str:
        msg = str(exc) or ""
        key = self._config.api_key.strip()
        if key:
            msg = msg.replace(key, "***")
        return msg[:180]

    def _handle_server_frame(self, raw: Any) -> bool:
        """Process one binary server frame. Returns True when stream reached terminal state."""
        if not raw:
            return True
        if not isinstance(raw, (bytes, bytearray)):
            return False
        resp = parse_sauc_response(bytes(raw))
        if resp.code != 0:
            with self._state_lock:
                self._error_code = str(resp.code)
            err_msg = ""
            if isinstance(resp.payload_msg, dict):
                raw_msg = resp.payload_msg.get("message") or resp.payload_msg.get("error") or ""
                if isinstance(raw_msg, str):
                    err_msg = raw_msg[:180]
            logger.warning("volc_asr_server_error code=%s msg=%s", resp.code, err_msg)
            self._ack_event.set()
            self._done_event.set()
            return True
        self._ack_event.set()
        text = _extract_result_text(resp.payload_msg)
        if text:
            with self._state_lock:
                self._latest_text = text
        if resp.is_last_package:
            with self._state_lock:
                # Keep partial text available for braking, but never promote it on an empty tail.
                self._final_text = text
            self._done_event.set()
            return True
        return False

    def _is_recv_ready(self, ws: Any) -> bool:
        """Non-blocking readiness check on the single I/O thread (SSL-safe)."""
        has_pending = getattr(ws, "has_pending_recv", None)
        if callable(has_pending):
            try:
                return bool(has_pending())
            except Exception:  # noqa: BLE001
                return False
        sock = getattr(ws, "sock", None)
        if sock is None:
            return False
        pending_fn = getattr(sock, "pending", None)
        if callable(pending_fn):
            try:
                if pending_fn() > 0:
                    return True
            except Exception:  # noqa: BLE001
                return False
        fileno_fn = getattr(sock, "fileno", None)
        if not callable(fileno_fn):
            return False
        try:
            fd = fileno_fn()
            if not isinstance(fd, int) or fd < 0:
                return False
            readable, _, _ = select.select([sock], [], [], 0.0)
            return bool(readable)
        except Exception:  # noqa: BLE001
            return False

    def _drain_readable(self, ws: Any) -> bool:
        """Drain immediately available server frames on the single I/O thread.

        Returns True when stream terminated (last package, server error, or close).
        """
        while not self._abort_event.is_set() and not self._done_event.is_set():
            if not self._is_recv_ready(ws):
                return False
            try:
                raw = ws.recv()
            except Exception as exc:  # noqa: BLE001
                exc_name = type(exc).__name__
                if "Timeout" in exc_name or exc_name == "SSLWantReadError":
                    return False
                detail = self._sanitize_error_detail(exc)
                with self._state_lock:
                    self._error_code = exc_name
                if self._abort_event.is_set():
                    logger.debug("volc_asr_recv_aborted exc=%s detail=%s", exc_name, detail)
                elif not self._done_event.is_set():
                    logger.warning("volc_asr_recv_closed exc=%s detail=%s", exc_name, detail)
                self._done_event.set()
                return True
            if self._handle_server_frame(raw):
                return True
        return True

    def _wait_for_ack_and_final(self, ws: Any, *, deadline: float, wait_for_final: bool) -> bool:
        """Read synchronously on the single I/O thread until ACK (or final package)."""
        while not self._abort_event.is_set() and not self._done_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            try:
                ws.settimeout(min(0.5, max(0.05, remaining)))
            except Exception:  # noqa: BLE001
                pass
            try:
                raw = ws.recv()
            except Exception as exc:  # noqa: BLE001
                exc_name = type(exc).__name__
                if "Timeout" in exc_name or exc_name == "SSLWantReadError":
                    continue
                detail = self._sanitize_error_detail(exc)
                with self._state_lock:
                    self._error_code = exc_name
                if self._abort_event.is_set():
                    logger.debug("volc_asr_recv_aborted exc=%s detail=%s", exc_name, detail)
                elif not self._done_event.is_set():
                    logger.warning("volc_asr_recv_closed exc=%s detail=%s", exc_name, detail)
                self._done_event.set()
                return True
            terminal = self._handle_server_frame(raw)
            if terminal:
                return True
            if not wait_for_final and self._ack_event.is_set():
                return True
        return self._done_event.is_set()

    def _run_sender(self) -> None:
        """Single-threaded SSL-safe I/O loop: coalesces PCM chunks and interleaves non-blocking recv."""
        ws = None
        seq = 1
        try:
            if self._abort_event.is_set():
                logger.debug("volc_asr_aborted_before_connect")
                return
            headers = [
                f"X-Api-Key: {self._config.api_key}",
                f"X-Api-Resource-Id: {self._config.resource_id}",
                f"X-Api-Request-Id: {uuid.uuid4()}",
            ]
            ws = self._ws_factory(
                self._config.url,
                header=headers,
                timeout=self._config.timeout_seconds,
            )
            with self._state_lock:
                if self._abort_event.is_set():
                    logger.debug("volc_asr_aborted_during_connect")
                    return
                self._ws = ws

            self._send_binary(ws, build_full_client_request(seq, self._build_full_client_payload()))
            seq += 1
            ack_deadline = time.monotonic() + self._config.timeout_seconds
            self._wait_for_ack_and_final(ws, deadline=ack_deadline, wait_for_final=False)
            if not self._ack_event.is_set():
                with self._state_lock:
                    if not self._error_code:
                        self._error_code = "full_request_timeout"
                if self._abort_event.is_set():
                    logger.debug("volc_asr_ack_aborted")
                else:
                    logger.warning("volc_asr_ack_timeout")
                return
            if self._abort_event.is_set() or self._done_event.is_set():
                return
            try:
                ws.settimeout(self._config.timeout_seconds)
            except Exception:  # noqa: BLE001
                pass

            pending_send = bytearray()
            last_send_at = time.monotonic()
            final_seen = False

            while not self._abort_event.is_set() and not self._done_event.is_set():
                try:
                    kind, data = self._queue.get(timeout=0.02)
                except queue.Empty:
                    kind, data = "", b""

                # Drain immediately queued items without blocking so bursts coalesce cleanly.
                pending_items: list[tuple[str, bytes]] = [(kind, data)] if kind else []
                while len(pending_items) < 64:
                    try:
                        pending_items.append(self._queue.get_nowait())
                    except queue.Empty:
                        break

                for item_kind, item_data in pending_items:
                    if item_data:
                        pending_send.extend(item_data)
                    if item_kind == "final":
                        final_seen = True

                if self._drain_readable(ws):
                    break

                if final_seen:
                    if pending_send:
                        parts = [
                            bytes(pending_send[offset : offset + _PCM_CHUNK_BYTES])
                            for offset in range(0, len(pending_send), _PCM_CHUNK_BYTES)
                        ]
                        pending_send.clear()
                        for part in parts[:-1]:
                            self._send_binary(ws, build_audio_only_request(seq, part, is_last=False))
                            seq += 1
                            if self._drain_readable(ws):
                                return
                        last_chunk = parts[-1]
                    else:
                        last_chunk = b""
                    if self._done_event.is_set() or self._abort_event.is_set():
                        return
                    self._send_binary(ws, build_audio_only_request(seq, last_chunk, is_last=True))
                    with self._state_lock:
                        self._sent_final = True
                    final_deadline = time.monotonic() + self._config.timeout_seconds
                    self._wait_for_ack_and_final(ws, deadline=final_deadline, wait_for_final=True)
                    break

                now = time.monotonic()
                while len(pending_send) >= _PCM_CHUNK_BYTES:
                    part = bytes(pending_send[:_PCM_CHUNK_BYTES])
                    del pending_send[:_PCM_CHUNK_BYTES]
                    self._send_binary(ws, build_audio_only_request(seq, part, is_last=False))
                    seq += 1
                    last_send_at = now
                    if self._drain_readable(ws):
                        break
                if self._done_event.is_set() or self._abort_event.is_set():
                    break
                if pending_send and (len(pending_send) >= 3200 or (now - last_send_at) >= 0.12):
                    part = bytes(pending_send)
                    pending_send.clear()
                    self._send_binary(ws, build_audio_only_request(seq, part, is_last=False))
                    seq += 1
                    last_send_at = now
                self._drain_readable(ws)
        except Exception as exc:  # noqa: BLE001
            exc_name = type(exc).__name__
            detail = self._sanitize_error_detail(exc)
            with self._state_lock:
                self._error_code = exc_name
            is_expected_abort = self._abort_event.is_set() and (
                isinstance(exc, (BrokenPipeError, ConnectionError, OSError, EOFError))
                or "WebSocketConnectionClosed" in exc_name
                or "WebSocketException" in exc_name
                or "ConnectionClosed" in exc_name
            )
            if is_expected_abort:
                logger.debug("volc_asr_transport_aborted error=%s detail=%s seq=%d", exc_name, detail, seq)
            else:
                logger.warning("volc_asr_transport_failed error=%s detail=%s seq=%d", exc_name, detail, seq)
        finally:
            self._done_event.set()
            if ws is not None:
                _close_ws_fast(ws)
            with self._state_lock:
                if self._ws is ws:
                    self._ws = None

    def finish(
        self,
        final_chunk: bytes | None = None,
        *,
        timeout: float | None = None,
    ) -> tuple[str, float, int]:
        """Flush final audio with negative-seq marker and return (text, asr_ms, total_bytes)."""
        started = time.perf_counter()
        with self._state_lock:
            if self._finished:
                return "", 0.0, self._total_bytes
            ready = self._ingest_chunk(final_chunk) if final_chunk else b""
            total_bytes = self._total_bytes
            signal = self.signal_stats()
            silent = signal["duration_ms"] < _MIN_AUDIO_SEC * 1000 or signal["rms"] < _MIN_RMS
            if not silent:
                # The final packet may contain the entire utterance.
                self.start()
                self._queue.put(("final", ready))
            self._finished = True
        if silent:
            logger.info("volc_asr_short_or_silent bytes=%d", total_bytes)
            self.abort()
            return "", 0.0, total_bytes

        wait_sec = self._config.timeout_seconds if timeout is None else max(0.5, float(timeout))
        done = self._done_event.wait(timeout=wait_sec)
        if done:
            # Brief join lets fast/in-memory transports finish closing without blocking on slow close handshakes.
            if self._worker is not None and self._worker.is_alive():
                self._worker.join(timeout=0.05)
        else:
            self.abort()

        elapsed_ms = (time.perf_counter() - started) * 1000
        with self._state_lock:
            text = (self._final_text or self._latest_text).strip()
            error_code = self._error_code

        if not _is_meaningful_transcript(text):
            logger.info("volc_asr_empty bytes=%d asr_ms=%.1f err=%s", total_bytes, elapsed_ms, error_code)
            return "", elapsed_ms, total_bytes
        logger.info("volc_asr_done bytes=%d asr_ms=%.1f chars=%d", total_bytes, elapsed_ms, len(text))
        return text, elapsed_ms, total_bytes

    def abort(self, *, wait_timeout: float = 1.0) -> None:
        with self._state_lock:
            self._abort_event.set()
            self._done_event.set()
            self._ack_event.set()
            ws = self._ws
            self._finished = True
            worker = self._worker
        if ws is not None:
            _close_ws_fast(ws)
        if wait_timeout > 0 and worker is not None and worker is not threading.current_thread() and worker.is_alive():
            worker.join(timeout=wait_timeout)


class VolcRealtimeAsr:
    """Factory creating streaming Volcengine SAUC v3 bigmodel_nostream sessions."""

    def __init__(
        self,
        config: VolcRealtimeAsrConfig,
        *,
        ws_factory: Callable[..., Any] = _default_ws_factory,
    ) -> None:
        self.config = config
        self._ws_factory = ws_factory

    @classmethod
    def from_env(
        cls,
        confusion_map_path: Path | str | None = None,
        *,
        ws_factory: Callable[..., Any] = _default_ws_factory,
    ) -> "VolcRealtimeAsr":
        api_key = os.getenv("VOLC_ASR_API_KEY", "").strip()
        url = os.getenv("VOLC_ASR_URL", DEFAULT_VOLC_ASR_URL).strip() or DEFAULT_VOLC_ASR_URL
        resource_id = (
            os.getenv("VOLC_ASR_RESOURCE_ID", DEFAULT_VOLC_ASR_RESOURCE_ID).strip()
            or DEFAULT_VOLC_ASR_RESOURCE_ID
        )
        model_name = os.getenv("VOLC_ASR_MODEL", DEFAULT_VOLC_ASR_MODEL).strip() or DEFAULT_VOLC_ASR_MODEL
        language = os.getenv("VOLC_ASR_LANGUAGE", "").strip()
        auto_lang_raw = os.getenv("VOLC_ASR_AUTO_LANG", "true").strip().lower()
        enable_auto_lang = (not language) and (auto_lang_raw not in {"0", "false", "no", "off"})
        raw_timeout = os.getenv("VOLC_ASR_TIMEOUT_SEC", "8.0").strip()
        try:
            timeout_seconds = max(1.0, float(raw_timeout))
        except ValueError:
            timeout_seconds = 8.0
        keywords: tuple[str, ...] = ()
        if not enable_auto_lang:
            extra_raw = os.getenv("VOLC_ASR_EXTRA_KEYWORDS", "")
            extra = tuple(item.strip() for item in extra_raw.split(",") if item.strip())
            keywords = load_default_keywords(confusion_map_path, extra=extra)
        config = VolcRealtimeAsrConfig(
            api_key=api_key,
            url=url,
            resource_id=resource_id,
            model_name=model_name,
            enable_auto_lang=enable_auto_lang,
            language=language,
            timeout_seconds=timeout_seconds,
            keywords=keywords,
        )
        return cls(config, ws_factory=ws_factory)

    def create_session(self, *, sample_rate: int = 16000) -> VolcRealtimeAsrSession:
        return VolcRealtimeAsrSession(
            self.config,
            sample_rate=sample_rate,
            ws_factory=self._ws_factory,
        )
