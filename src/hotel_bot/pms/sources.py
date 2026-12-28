"""Hot-switch registered data sources without redirecting a write to another hotel's ledger."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import date, timedelta
import json
import logging
from pathlib import Path
import re
from threading import Lock, RLock
from typing import Any, Iterator, Protocol
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from ..config import Settings
from ..db import Database, now_iso
from .adapter import (
    BasePmsAdapter, EmbeddedPmsAdapter, PmsAdapter, PmsValidationError, VALID_BOOKING_STATUSES,
    VALID_ROOM_STATUSES, booking_dates, conflict, hotel_today,
)

logger = logging.getLogger(__name__)
ROOM_LABELS = {"twin": "标准间", "king": "大床房", "family": "亲子房", "suite": "套房", "accessible": "无障碍房"}


class SnapshotError(ValueError):
    """Static validation messages suitable for logs, without provider data."""


class PmsReader(Protocol):
    def overview(self, today: date | None = None) -> dict: ...


def demo_rooms() -> list[tuple[str, int, str, str, str]]:
    """Only the totals and floor range come from the hotel. All room assignments are synthetic."""
    kinds = ["twin"] * 125 + ["king"] * 82 + ["family"] * 8 + ["suite"] * 9 + ["accessible"]
    rooms = []
    for i in range(len(kinds)):
        floor = 14 + i // 25
        kind = kinds[(i * 83) % len(kinds)]
        rooms.append((f"{floor}{1 + i % 25:02d}", floor, kind, ROOM_LABELS[kind], "vacant_clean"))
    return rooms


class DemoPmsAdapter(EmbeddedPmsAdapter):
    mode = "demo_225"
    label = "全店模拟"

    def __init__(self, path: Path, state: Any) -> None:
        db = Database(path, seed_rooms=demo_rooms())
        db.open()
        super().__init__(db, state=state, owns_db=True)
        with db.transaction(immediate=True):
            if db.count_bookings():
                return
            today = hotel_today()
            for i, room in enumerate(db.list_rooms()):
                no = room["room_no"]
                if i % 10 < 6:
                    db.update_room_status(no, "occupied", "宾客")
                    status, start = "checked_in", today - timedelta(days=1)
                elif i % 10 == 6:
                    status, start = "reserved", today + timedelta(days=i % 3)
                else:
                    if i % 10 == 7:
                        db.update_room_status(no, "dirty")
                    elif i == 8:
                        db.update_room_status(no, "maintenance")
                    continue
                db.create_booking(booking_ref=f"DEMO-{no}", room_no=no, guest_label="宾客", status=status,
                                  check_in=start.isoformat(), check_out=(start + timedelta(days=2 + i % 3)).isoformat())


def parse_snapshot(data: Any) -> tuple[list[dict], list[dict]]:
    """Map only allowlisted non-personal fields. Reject inconsistent snapshots as a unit."""
    if not isinstance(data, dict) or not isinstance(data.get("rooms"), list) or not data["rooms"] \
            or not isinstance(data.get("bookings"), list):
        raise SnapshotError("expected rooms and bookings")
    rooms: dict[str, dict] = {}
    for r in data["rooms"]:
        if not isinstance(r, dict):
            raise SnapshotError("invalid room")
        no, kind, status, floor = r.get("room_no"), r.get("room_type"), r.get("status"), r.get("floor")
        if (not isinstance(no, str) or not re.fullmatch(r"[0-9A-Za-z-]{1,8}", no) or no in rooms
                or type(floor) is not int or kind not in ROOM_LABELS or status not in VALID_ROOM_STATUSES):
            raise SnapshotError("unknown room, type, floor or status")
        rooms[no] = dict(room_no=no, room_type=kind, floor=floor, label=ROOM_LABELS[kind],
                         status=status, guest_label="")
    bookings: list[dict] = []
    intervals: dict[str, list[tuple[str, str]]] = {}
    occupied: Counter[str] = Counter()
    for i, b in enumerate(data["bookings"], 1):
        if not isinstance(b, dict):
            raise SnapshotError("invalid booking")
        no, status = b.get("room_no"), b.get("status")
        if (no not in rooms or status not in VALID_BOOKING_STATUSES
                or not isinstance(b.get("check_in"), str) or not isinstance(b.get("check_out"), str)):
            raise SnapshotError("invalid booking or missing dates")
        start, end = booking_dates(b["check_in"], b["check_out"], hotel_today())
        if status in {"reserved", "checked_in"}:
            if rooms[no]["status"] == "maintenance":
                raise SnapshotError("maintenance room has active bookings")
            intervals.setdefault(no, []).append((start, end))
        if status == "checked_in":
            occupied[no] += 1
        # No external names, membership, identifiers or notes enter the public console.
        bookings.append(dict(id=i, booking_ref=f"EXT-{i:04d}", guest_label="宾客", room_no=no,
                             check_in=start, check_out=end, status=status, created_at=""))
    for no, room in rooms.items():
        periods = sorted(intervals.get(no, []))
        if occupied[no] != int(room["status"] == "occupied") or any(
            a[1] > b[0] for a, b in zip(periods, periods[1:])
        ):
            raise SnapshotError("inconsistent occupancy or overlapping stays")
    return list(rooms.values()), bookings


class HttpPmsAdapter(BasePmsAdapter):
    mode = "external_http"
    label = "外部房态 · 只读"

    def __init__(self, cfg: Settings, state: Any, *, transport: httpx.BaseTransport | None = None) -> None:
        db = Database(cfg.runtime_dir / "pms-external-stock.sqlite3", seed_rooms=[])
        db.open()
        super().__init__(db, state=state, owns_db=True)
        self._url = cfg.pms_snapshot_url
        self._token = cfg.pms_token
        self._transport = transport
        self._cache: tuple[list[dict], list[dict]] | None = None

    def refresh(self) -> None:
        try:
            url = urlsplit(self._url)
            if (not url.hostname or url.username or url.password or url.query or url.fragment
                    or not (url.scheme == "https" or (url.scheme == "http" and url.hostname in {"127.0.0.1", "::1", "localhost"}))):
                raise SnapshotError("expected HTTPS snapshot URL without credentials or query")
            headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
            with httpx.Client(timeout=3, trust_env=False, transport=self._transport) as client:
                with client.stream("GET", self._url, headers=headers) as res:
                    res.raise_for_status()
                    buf = bytearray()
                    for chunk in res.iter_bytes():
                        if len(buf) + len(chunk) > 4 * 1024 * 1024:
                            raise SnapshotError("oversized PMS snapshot")
                        buf.extend(chunk)
            snapshot = parse_snapshot(json.loads(buf))
        except (ValueError, TypeError, httpx.HTTPError, httpx.InvalidURL, RecursionError) as exc:
            # Keep the full stack. Third-party exception messages can contain raw headers or personal data.
            if isinstance(exc, SnapshotError):
                logger.exception("PMS snapshot rejected")
            else:
                reason = type(exc).__name__
                if isinstance(exc, httpx.HTTPStatusError):
                    reason += f" HTTP {exc.response.status_code}"
                elif isinstance(exc, json.JSONDecodeError):
                    reason += f" line={exc.lineno} column={exc.colno}"
                elif isinstance(exc, PmsValidationError):
                    reason += f" {exc.code}"
                logger.error("PMS snapshot rejected (%s)", reason,
                             exc_info=(SnapshotError, SnapshotError(reason), exc.__traceback__))
            self.sync_error = "外部房态同步失败，请检查连接与数据一致性"
            raise PmsValidationError("PMS_SYNC_FAILED", self.sync_error, http_status=502) from exc
        with self.db.transaction():
            self._cache = snapshot
            self.synced_at = now_iso()
            self.sync_error = None

    def _snapshot(self) -> tuple[list[dict], list[dict]]:
        if self._cache is None:
            raise PmsValidationError("PMS_NOT_READY", "尚未取得外部房态", http_status=503)
        rooms, bookings = self._cache
        return [r.copy() for r in rooms], [b.copy() for b in bookings]


class PmsManager:
    """Serialize mutations with a switch. Never perform external I/O in a dashboard status read."""

    def __init__(self, embedded: PmsAdapter, cfg: Settings, state: Any, *, mock: bool) -> None:
        self._state = state
        self._lock = RLock()
        self._switch_lock = Lock()
        self._active = embedded
        self._sources = {embedded.mode: embedded}
        self._revision = uuid4().hex
        self._switched = False
        if mock:
            demo = DemoPmsAdapter(cfg.runtime_dir / "pms-demo-225.sqlite3", state)
            self._sources[demo.mode] = demo
        if cfg.pms_snapshot_url:
            external = HttpPmsAdapter(cfg, state)
            self._sources[external.mode] = external

    def _check(self, expected: str | None) -> None:
        # Legacy clients can only write to the initial local source.
        if expected != self._revision and (expected is not None or self._switched):
            raise conflict("PMS_SOURCE_CHANGED", "房态数据源已切换，请刷新并核对后重试")

    @contextmanager
    def write(self, expected: str | None) -> Iterator[PmsAdapter]:
        with self._lock:
            self._check(expected)
            yield self._active

    def switch(self, mode: str, expected: str) -> dict:
        with self._switch_lock:
            with self._lock:
                self._check(expected)
                candidate = self._sources.get(mode)
                if candidate is None:
                    raise PmsValidationError("UNKNOWN_PMS_SOURCE", "数据源尚未配置", http_status=404)
            candidate.refresh()
            with self._lock:
                self._check(expected)
                result = candidate.overview()
                switched = candidate is not self._active
                if switched:
                    self._active = candidate
                    self._revision = uuid4().hex
                    self._switched = True
                self._state.publish_event("pms", "source_changed" if switched else "source_refreshed",
                                          {"source": mode, "label": candidate.label})
                return self._describe(result)

    def _describe(self, data: dict) -> dict:
        data["source_revision"] = self._revision
        data["sources"] = [{"mode": s.mode, "label": s.label, "read_only": s.read_only}
                           for s in self._sources.values()]
        return data

    def overview(self, today: date | None = None) -> dict:
        with self._lock:
            return self._describe(self._active.overview(today))

    def summary(self) -> dict:
        with self._lock:
            return {**self._active.summary(), "source_revision": self._revision}

    def close(self) -> None:
        for adapter in self._sources.values():
            adapter.close()
