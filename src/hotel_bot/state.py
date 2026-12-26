"""Unified in-process runtime state with live event fan-out."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import threading
from typing import Any

from .db import Database


CN_TZ = timezone(timedelta(hours=8))


def _now_iso() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


class AppState:
    """Single shared state object owned by the V2 process."""

    def __init__(self, db: Database, *, pois: list[dict[str, Any]] | None = None, mock: bool = False) -> None:
        self.db = db
        self.pois = list(pois or [])
        self.mock = mock
        self._lock = threading.RLock()
        self.motion_paused: bool = False
        self.motion_pause_reason: str = ""
        self.active_task: dict[str, Any] | None = None
        self.proactive_muted: bool = False
        self.last_ota_event: dict[str, Any] | None = None
        self.robot_telemetry: dict[str, Any] = {}
        self.started_at: str = _now_iso()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._listeners: set[asyncio.Queue[dict[str, Any]]] = set()

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        with self._lock:
            self._listeners.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._listeners.discard(q)

    def set_motion_paused(self, paused: bool, reason: str = "") -> dict[str, Any]:
        with self._lock:
            self.motion_paused = bool(paused)
            self.motion_pause_reason = reason.strip() if paused else ""
        event = self.publish_event(
            "safety",
            "motion_pause_changed",
            {"paused": self.motion_paused, "reason": self.motion_pause_reason},
        )
        return event

    def set_active_task(self, task: dict[str, Any] | None) -> None:
        with self._lock:
            self.active_task = task
        self.publish_event("robot", "active_task_changed", {"active_task": task})

    def update_telemetry(self, telemetry: dict[str, Any]) -> None:
        with self._lock:
            self.robot_telemetry = dict(telemetry)

    def trigger_ota(self, reason: str, *, lang: str = "zh", session_id: str = "") -> dict[str, Any]:
        payload = {
            "reason": reason,
            "lang": lang,
            "session_id": session_id,
            "ts": _now_iso(),
        }
        with self._lock:
            self.last_ota_event = payload
        return self.publish_event("ota", "ota_triggered", payload)

    def publish_event(self, category: str, name: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = payload or {}
        event_id = self.db.record_event(category, name, body)
        event = {
            "id": event_id,
            "ts": _now_iso(),
            "category": category,
            "name": name,
            "payload": body,
        }
        with self._lock:
            listeners = list(self._listeners)
            loop = self._loop
        if loop is not None and not loop.is_closed():
            for q in listeners:
                def _put(queue: asyncio.Queue[dict[str, Any]] = q, item: dict[str, Any] = event) -> None:
                    if queue.full():
                        try:
                            queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    try:
                        queue.put_nowait(item)
                    except asyncio.QueueFull:
                        pass
                loop.call_soon_threadsafe(_put)
        return event

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "mock": self.mock,
                "started_at": self.started_at,
                "motion_paused": self.motion_paused,
                "motion_pause_reason": self.motion_pause_reason,
                "proactive_muted": self.proactive_muted,
                "active_task": dict(self.active_task) if self.active_task else None,
                "robot_telemetry": dict(self.robot_telemetry),
                "last_ota_event": dict(self.last_ota_event) if self.last_ota_event else None,
                "pois": self.pois,
                "recent_events": self.db.list_events(limit=25),
            }
