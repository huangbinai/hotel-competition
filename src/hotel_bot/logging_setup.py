"""Transparent observability: console + rotating file + in-memory ring buffer.

Never swallows tracebacks or stderr; only masks secret values.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta, timezone
import logging
from logging.handlers import RotatingFileHandler
import threading
from typing import Any
import weakref

from .config import Settings, redact_text


CN_TZ = timezone(timedelta(hours=8))
_secrets_lock = threading.Lock()
_runtime_secrets: list[str] = []
_active_filters: weakref.WeakSet["SecretMaskingFilter"] = weakref.WeakSet()


class SecretMaskingFilter(logging.Filter):
    """Mask configured secret strings inside formatted messages while preserving tracebacks."""

    def __init__(self, secrets: list[str] | tuple[str, ...] = ()) -> None:
        super().__init__()
        self._lock = threading.Lock()
        self._secrets = list(dict.fromkeys(s for s in secrets if s and len(s) >= 4))

    def get_secrets(self) -> list[str]:
        with self._lock:
            return list(self._secrets)

    def update_secrets(self, secrets: list[str] | tuple[str, ...]) -> None:
        with self._lock:
            self._secrets = list(dict.fromkeys(s for s in secrets if s and len(s) >= 4))

    def add_secret(self, secret: str) -> None:
        clean = (secret or "").strip()
        if len(clean) < 4:
            return
        with self._lock:
            if clean not in self._secrets:
                self._secrets.append(clean)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            with self._lock:
                secrets = list(self._secrets)
            rendered = record.getMessage()
            masked = redact_text(rendered, secrets)
            if masked != rendered:
                record.msg = masked
                record.args = ()
        except Exception:
            pass
        return True


class RedactingFormatter(logging.Formatter):
    """Mask configured secrets across formatted messages, tracebacks, and stack traces."""

    def __init__(self, fmt: str, secret_filter: SecretMaskingFilter) -> None:
        super().__init__(fmt)
        self._secret_filter = secret_filter

    def format(self, record: logging.LogRecord) -> str:
        rendered = super().format(record)
        return redact_text(rendered, self._secret_filter.get_secrets())


class RingBufferHandler(logging.Handler):
    """Thread-safe in-memory log buffer exposed at GET /api/debug/logs."""

    def __init__(self, capacity: int = 500, secrets: list[str] | tuple[str, ...] = ()) -> None:
        super().__init__()
        self._buf: deque[dict[str, Any]] = deque(maxlen=max(50, capacity))
        self._lock = threading.Lock()
        self._secrets = list(dict.fromkeys(s for s in secrets if s))

    def set_secrets(self, secrets: list[str] | tuple[str, ...]) -> None:
        with self._lock:
            self._secrets = list(dict.fromkeys(s for s in secrets if s))

    def add_secret(self, secret: str) -> None:
        clean = (secret or "").strip()
        if len(clean) < 4:
            return
        with self._lock:
            if clean not in self._secrets:
                self._secrets.append(clean)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            ts = datetime.fromtimestamp(record.created, tz=CN_TZ).isoformat(timespec="milliseconds")
            with self._lock:
                secrets = list(self._secrets)
            msg = redact_text(record.getMessage(), secrets)
            exc_text = None
            if record.exc_info:
                formatter = self.formatter or logging.Formatter()
                exc_text = redact_text(formatter.formatException(record.exc_info), secrets)
            entry = {
                "ts": ts,
                "level": record.levelname,
                "logger": record.name,
                "message": msg,
                "traceback": exc_text,
            }
            with self._lock:
                self._buf.append(entry)
        except Exception:
            self.handleError(record)

    def tail(self, limit: int = 100, *, level: str | None = None) -> list[dict[str, Any]]:
        min_level = getattr(logging, level.upper(), None) if level else None
        with self._lock:
            items = list(self._buf)
        if isinstance(min_level, int):
            items = [item for item in items if getattr(logging, item["level"], 0) >= min_level]
        return items[-max(1, min(limit, 500)) :]


_ring_handler: RingBufferHandler | None = None


def get_ring_buffer() -> RingBufferHandler:
    global _ring_handler
    if _ring_handler is None:
        _ring_handler = RingBufferHandler()
    return _ring_handler


def register_runtime_secret(secret: str) -> None:
    """Thread-safely register a runtime secret across all active log filters and ring buffer."""
    clean = (secret or "").strip()
    if len(clean) < 4:
        return
    with _secrets_lock:
        if clean not in _runtime_secrets:
            _runtime_secrets.append(clean)
        filters = list(_active_filters)
        ring = _ring_handler
    for filt in filters:
        filt.add_secret(clean)
    if ring is not None:
        ring.add_secret(clean)


def setup_logging(settings: Settings) -> RingBufferHandler:
    """Attach console, rotating file, and ring-buffer handlers to the root logger."""
    with _secrets_lock:
        secrets = list(dict.fromkeys([*settings.secret_values(), *_runtime_secrets]))
    level = getattr(logging, settings.log_level.upper(), logging.INFO)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    mask_filter = SecretMaskingFilter(secrets)
    fmt = RedactingFormatter("%(asctime)s %(levelname)s [%(name)s] %(message)s", mask_filter)
    with _secrets_lock:
        _active_filters.add(mask_filter)

    ring = get_ring_buffer()
    ring.set_secrets(secrets)
    ring.setFormatter(fmt)
    ring.setLevel(level)
    for existing_filter in list(ring.filters):
        if isinstance(existing_filter, SecretMaskingFilter):
            ring.removeFilter(existing_filter)
            with _secrets_lock:
                _active_filters.discard(existing_filter)

    # Keep setup idempotent across app restarts in tests.
    for handler in list(root_logger.handlers):
        if getattr(handler, "_hotel_bot_managed", False):
            root_logger.removeHandler(handler)
            if handler is not ring:
                handler.close()

    console = logging.StreamHandler()
    console.setFormatter(fmt)
    console.setLevel(level)
    console.addFilter(mask_filter)
    console._hotel_bot_managed = True  # type: ignore[attr-defined]
    root_logger.addHandler(console)

    settings.runtime_dir.mkdir(parents=True, exist_ok=True)
    file_handler = RotatingFileHandler(
        settings.log_path,
        maxBytes=5 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(fmt)
    file_handler.setLevel(level)
    file_handler.addFilter(mask_filter)
    file_handler._hotel_bot_managed = True  # type: ignore[attr-defined]
    root_logger.addHandler(file_handler)

    ring.addFilter(mask_filter)
    ring._hotel_bot_managed = True  # type: ignore[attr-defined]
    root_logger.addHandler(ring)
    return ring
