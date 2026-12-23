"""Standardized event bus with SQLite persistence and async fan-out."""

from __future__ import annotations

import asyncio
import inspect
import logging
import json

from jsonschema import Draft202012Validator
from typing import Any, Awaitable, Callable
from uuid import uuid4

from .config import CONTRACTS_DIR, now_iso
from .db import HubDatabase

logger = logging.getLogger(__name__)
_DEFS = json.loads((CONTRACTS_DIR / "events.schema.json").read_text(encoding="utf-8"))["$defs"]
_RESTRICTED = {name: Draft202012Validator(_DEFS[name]) for name in
               ("checkin_fsm_event", "pms_task_event", "front_desk_assist")}

VALID_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "dialogue_turn_metrics",
        "nav_task_event",
        "pms_task_event",
        "checkin_fsm_event",
        "elevator_task_event",
        "program_execution_event",
        "robot_health_alert",
        "front_desk_assist",
        "ui_screen_action",
    }
)

VALID_SOURCE_MODULES: frozenset[str] = frozenset(
    {
        "module_a",
        "module_b",
        "module_c",
        "module_d",
        "hub",
    }
)

EventHandler = Callable[[dict[str, Any]], Awaitable[None] | None]


def make_event(
    event_type: str,
    source_module: str,
    payload: dict[str, Any],
    *,
    event_id: str | None = None,
    session_id: str | None = None,
    task_id: str | None = None,
    status: str | None = None,
    elapsed_ms: float | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Construct a contract-compliant event envelope."""
    return {
        "event_id": event_id or f"evt_{uuid4().hex[:16]}",
        "event_type": event_type,
        "source_module": source_module,
        "timestamp": timestamp or now_iso(),
        "session_id": session_id,
        "task_id": task_id,
        "status": status,
        "elapsed_ms": elapsed_ms,
        "payload": dict(payload),
    }


class EventBus:
    """In-process async event bus backed by HubDatabase for idempotent persistence."""

    def __init__(self, db: HubDatabase | None = None) -> None:
        self.db = db
        self._subscribers: dict[asyncio.Queue[dict[str, Any]], str | None] = {}
        self._handlers: dict[str, list[EventHandler]] = {}

    def validate_event(self, event: dict[str, Any]) -> dict[str, Any]:
        """Validate envelope fields against contracts/events.schema.json."""
        if not isinstance(event, dict):
            raise ValueError("Event must be a dict")
        event_type = event.get("event_type")
        if event_type not in VALID_EVENT_TYPES:
            raise ValueError(f"Unsupported event_type: {event_type!r}")
        source_module = event.get("source_module")
        if source_module not in VALID_SOURCE_MODULES:
            raise ValueError(f"Unsupported source_module: {source_module!r}")
        payload = event.get("payload")
        if not isinstance(payload, dict):
            raise ValueError("Event payload must be a dict")

        if event_type in _RESTRICTED and not _RESTRICTED[event_type].is_valid(payload):
            raise ValueError("invalid_business_event")
        return {
            "event_id": str(event.get("event_id") or f"evt_{uuid4().hex[:16]}"),
            "event_type": event_type,
            "source_module": source_module,
            "timestamp": str(event.get("timestamp") or now_iso()),
            "session_id": event.get("session_id"),
            "task_id": event.get("task_id"),
            "status": event.get("status"),
            "elapsed_ms": event.get("elapsed_ms"),
            "payload": dict(payload),
        }

    def stage(self, event: dict[str, Any], committed: list) -> None:
        """Join the caller's write transaction. Fan out only after it commits."""
        normalized = self.validate_event(event)
        if self.db is None or not self.db.insert_event(normalized):
            raise RuntimeError("business_event_conflict")
        committed.append(normalized)

    def stage_assist(self, committed: list, *, task_id: str, reason: str,
                     session_id: str | None = None) -> None:
        key = f"{session_id or task_id}:assist"
        severity = "urgent" if session_id else "warn"
        message = ("入住引导已中断，请前台核对机具流程并接手。" if session_id else
                   "接待未确认完成，请前台核对派单并确认机器人状态。")
        if not self.db.insert_alert({
            "alert_id": key, "dedupe_key": key, "task_id": task_id, "session_id": session_id,
            "source_module": "hub", "category": "front_desk_assist", "severity": severity,
            "code": reason, "location_poi": "self_checkin" if session_id else None, "message": message,
        }):
            with self.db.transaction() as conn:
                if not conn.execute("SELECT 1 FROM alerts WHERE dedupe_key=?", (key,)).fetchone():
                    raise RuntimeError("assist_not_persisted")
            return
        self.stage(make_event("front_desk_assist", "hub", {
            "alert_id": key, "reason": reason, "reason_code": reason, "severity": severity,
            "acknowledged": False, "location_poi": "self_checkin" if session_id else None,
        }, task_id=task_id, session_id=session_id, event_id=key, status="escalated"), committed)

    async def broadcast_committed(self, committed: list) -> None:
        for event in committed:
            await self.publish(event, persist=False)

    def subscribe(
        self,
        event_type: str | None = None,
        maxsize: int = 256,
    ) -> asyncio.Queue[dict[str, Any]]:
        """Create a bounded subscription queue optionally filtered by event_type."""
        if event_type is not None and event_type not in VALID_EVENT_TYPES:
            raise ValueError(f"Unsupported event_type filter: {event_type!r}")
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=max(1, maxsize))
        self._subscribers[queue] = event_type
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove a subscriber queue."""
        self._subscribers.pop(queue, None)

    def register_handler(self, event_type: str, handler: EventHandler) -> None:
        """Register an in-process callback for an event_type or '*' wildcard."""
        if event_type != "*" and event_type not in VALID_EVENT_TYPES:
            raise ValueError(f"Unsupported handler event_type: {event_type!r}")
        self._handlers.setdefault(event_type, []).append(handler)

    async def publish(
        self,
        event: dict[str, Any],
        *,
        persist: bool = True,
    ) -> tuple[dict[str, Any], bool]:
        """Validate, persist idempotently, and broadcast an event.

        Returns (normalized_event, is_new). Duplicate event_id is ignored cleanly.
        """
        normalized = self.validate_event(event)
        if persist and self.db is not None:
            inserted = self.db.insert_event(normalized)
            if not inserted:
                return normalized, False

        for queue, filter_type in list(self._subscribers.items()):
            if filter_type is not None and filter_type != normalized["event_type"]:
                continue
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(normalized)
            except asyncio.QueueFull:
                logger.warning("Dropping event %s for saturated subscriber queue", normalized["event_id"])

        handlers = [
            *self._handlers.get(normalized["event_type"], ()),
            *self._handlers.get("*", ()),
        ]
        for handler in handlers:
            try:
                result = handler(normalized)
                if inspect.isawaitable(result):
                    await result
            except Exception:
                logger.exception("Event handler failed for %s", normalized["event_type"])

        return normalized, True
