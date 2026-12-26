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

from .config import Settings, redact_text


CN_TZ = timezone(timedelta(hours=8))


class SecretMaskingFilter(logging.Filter):
    """Mask configured secret strings inside formatted messages while preserving tracebacks."""

    def __init__(self, secrets: list[str] | tuple[str, ...] = ()) -> None:
        super().__init__()
        self._secrets = list(secrets)

    def update_secrets(self, secrets: list[str] | tuple[str, ...]) -> None:
        self._secrets = list(secrets)

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            masked = redact_text(rendered, self._secrets)
            if masked != rendered:
                record.msg = masked
                record.args = ()
        except Exception:
            pass
        return True


class RingBufferHandler(logging.Handler):
    """Thread-safe in-memory log buffer exposed at GET /api/debug/logs."""

    def __init__(self, capacity: int = 500, secrets: list[str] | tuple[str, ...] = ()) -> None:
        super().__init__()
        self._buf: deque[dict[str, Any]] = deque(maxlen=max(50, capacity))
        self._lock = threading.Lock()
        self._secrets = list(secrets)

    def set_secrets(self, secrets: list[str] | tuple[str, ...]) -> None:
        self._secrets = list(secrets)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            ts = datetime.fromtimestamp(record.created, tz=CN_TZ).isoformat(timespec="milliseconds")
            msg = redact_text(record.getMessage(), self._secrets)
            exc_text = None
            if record.exc_info:
                formatter = self.formatter or logging.Formatter()
                exc_text = redact_text(formatter.formatException(record.exc_info), self._secrets)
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


def setup_logging(settings: Settings) -> RingBufferHandler:
    """Attach console, rotating file, and ring-buffer handlers to the root logger."""
    secrets = settings.secret_values()
    level = getattr(logging, settings.log_level.upper(), logging.INFO)

    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    fmt = logging.Formatter("%(asctime)s %(levelname)s [%(name)s] %(message)s")
    mask_filter = SecretMaskingFilter(secrets)

    ring = get_ring_buffer()
    ring.set_secrets(secrets)
    ring.setFormatter(fmt)
    ring.setLevel(level)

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
