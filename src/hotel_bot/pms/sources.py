"""Full-hotel demo runtime and standalone adapter integration utilities."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import hashlib
from inspect import signature
import json
import logging
from pathlib import Path
import re
from threading import Event, Lock, RLock, Thread
from typing import Any, Iterator, Protocol
from urllib.parse import urlsplit
from uuid import uuid4

import httpx

from ..config import Settings
from ..db import CN_TZ, ROOM_LABELS, Database, demo_rooms, now_iso
from ..guest_labels import sanitize_guest_label, sanitize_optional_guest_label
from ..logging_setup import register_runtime_secret
from .adapter import (
    BasePmsAdapter,
    EmbeddedPmsAdapter,
    PmsAdapter,
    PmsValidationError,
    CatalogAdapter,
    PurchaseAdapter,
    StaffTaskAdapter,
    VALID_BOOKING_STATUSES,
    VALID_ROOM_STATUSES,
    booking_dates,
    conflict,
    hotel_today,
    publish_pms_event,
)
from .bom import arrival_guests, valid_guest_count
from .tasks import apply_checkout_deduction
from .validation import validation_report
from .supply import inventory_history
from .simulation import SupplySimulation

logger = logging.getLogger(__name__)
_TOKEN_ASCII_RE = re.compile(r"^[!-~]{1,2048}$")


class SnapshotError(ValueError):
    """Static validation messages suitable for logs, without provider data."""


class PmsReader(Protocol):
    def overview(self, today: date | None = None) -> dict: ...


class DemoPmsAdapter(EmbeddedPmsAdapter):
    mode = "demo_225"
    label = "全店演示"

    def __init__(
        self,
        path: Path,
        state: Any,
        *,
        checkout_cutoff_hour: int = 14,
        default_horizon_days: int = 3,
    ) -> None:
        db = Database(path, seed_rooms=demo_rooms())
        db.open()
        super().__init__(
            db,
            state=state,
            owns_db=True,
            checkout_cutoff_hour=checkout_cutoff_hour,
            default_horizon_days=default_horizon_days,
        )
        # The physical robot never auto-generates guest activity. The dashboard always
        # reads this same 225-room ledger, including any previously saved work.
        if state is not None and state.mock:
            try:
                with db.transaction(immediate=True) as conn:
                    # An empty booking list alone does not mean a ledger is unused.
                    # A desk may already have blocked a room or started a purchase.
                    used = conn.execute(
                        "SELECT EXISTS(SELECT 1 FROM pms_bookings) "
                        "OR EXISTS(SELECT 1 FROM pms_rooms WHERE status <> 'vacant_clean') "
                        "OR EXISTS(SELECT 1 FROM pms_inventory_moves) OR EXISTS(SELECT 1 FROM pms_purchases)"
                    ).fetchone()[0]
                    if not used:
                        self.seed_stays(hotel_today())
            except Exception:
                db.close()
                raise

    def seed_stays(self, today: date) -> None:
        """Called inside a transaction only on first use or explicit mock reset."""
        for i, room in enumerate(self.db.list_rooms()):
            no = room["room_no"]
            if i % 10 < 6:
                self.db.update_room_status(no, "occupied", "宾客")
                status = "checked_in"
                start = today - timedelta(days=1)
                end = today + timedelta(days=1 + i % 3)
                if i == 0:  # Overdue checkout
                    start, end = today - timedelta(days=2), today - timedelta(days=1)
                elif i == 1:
                    end = today
            elif i % 10 == 6:
                status, start = "reserved", today + timedelta(days=i % 3)
                end = start + timedelta(days=2 + i % 3)
                if i == 6:  # Today's first arrival still needs housekeeping.
                    self.db.update_room_status(no, "dirty")
            else:
                if i % 10 == 7:
                    self.db.update_room_status(no, "dirty")
                elif i == 8:
                    self.db.update_room_status(no, "maintenance")
                continue
            self.db.create_booking(
                booking_ref=f"DEMO-{no}", room_no=no, guest_label="宾客", status=status,
                check_in=start.isoformat(), check_out=end.isoformat(),
            )


def _optional_iso_date(raw: Any) -> str | None:
    if raw is None or raw == "":
        return None
    if not isinstance(raw, str):
        raise SnapshotError("invalid optional stay date")
    try:
        parsed = date.fromisoformat(raw)
    except ValueError as exc:
        raise SnapshotError("invalid optional stay date") from exc
    if parsed.isoformat() != raw:
        raise SnapshotError("invalid optional stay date")
    return raw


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
        raw_room_guest = r.get("guest_label") if status == "occupied" else ""
        safe_room_guest = sanitize_optional_guest_label(str(raw_room_guest or "")) if status == "occupied" else ""
        rooms[no] = dict(
            room_no=no,
            room_type=kind,
            floor=floor,
            label=ROOM_LABELS[kind],
            status=status,
            guest_label=safe_room_guest,
        )

    bookings: list[dict] = []
    intervals: dict[str, list[tuple[str, str]]] = {}
    occupied: Counter[str] = Counter()
    active_guest_by_room: dict[str, str] = {}

    for i, b in enumerate(data["bookings"], 1):
        if not isinstance(b, dict):
            raise SnapshotError("invalid booking")
        no, status = b.get("room_no"), b.get("status")
        if (no not in rooms or status not in VALID_BOOKING_STATUSES
                or not isinstance(b.get("check_in"), str) or not isinstance(b.get("check_out"), str)):
            raise SnapshotError("invalid booking or missing dates")
        start, end = booking_dates(b["check_in"], b["check_out"], hotel_today())
        if not valid_guest_count(b.get("guest_count")):
            raise SnapshotError("invalid guest count")
        arrived_on = _optional_iso_date(b.get("arrived_on"))
        departed_on = _optional_iso_date(b.get("departed_on"))
        if status in {"reserved", "checked_in"}:
            if rooms[no]["status"] == "maintenance":
                raise SnapshotError("maintenance room has active bookings")
            intervals.setdefault(no, []).append((start, end))

        raw_ref = b.get("booking_ref") if b.get("booking_ref") is not None else b.get("id")
        if raw_ref is not None and str(raw_ref).strip():
            ext_key = hashlib.sha256(f"{no}:{str(raw_ref).strip()}".encode("utf-8")).hexdigest()[:16]
        else:
            ext_key = hashlib.sha256(f"{no}:{start}:{end}".encode("utf-8")).hexdigest()[:16]

        safe_guest = sanitize_guest_label(str(b.get("guest_label") or ""))
        if status == "checked_in":
            occupied[no] += 1
            active_guest_by_room[no] = safe_guest

        # No external full names, membership, raw IDs or notes enter the public console.
        bookings.append(
            dict(
                id=i,
                booking_ref=f"EXT-{i:04d}",
                external_key=ext_key,
                guest_label=safe_guest,
                room_no=no,
                check_in=start,
                check_out=end,
                guest_count=b.get("guest_count"),
                arrived_on=arrived_on,
                departed_on=departed_on,
                status=status,
                created_at="",
            )
        )

    for no, room in rooms.items():
        periods = sorted(intervals.get(no, []))
        if occupied[no] != int(room["status"] == "occupied") or any(
            a[1] > b[0] for a, b in zip(periods, periods[1:])
        ):
            raise SnapshotError("inconsistent occupancy or overlapping stays")
        if room["status"] == "occupied" and no in active_guest_by_room:
            room["guest_label"] = active_guest_by_room[no]
        elif room["status"] != "occupied":
            room["guest_label"] = ""

    return list(rooms.values()), bookings


def _validate_snapshot_url(raw_url: str) -> str:
    clean = (raw_url or "").strip()
    url = urlsplit(clean)
    if (
        not url.hostname
        or url.username
        or url.password
        or url.query
        or url.fragment
        or not (
            url.scheme == "https"
            or (url.scheme == "http" and url.hostname in {"127.0.0.1", "::1", "localhost"})
        )
    ):
        raise SnapshotError("expected HTTPS snapshot URL without credentials or query")
    return clean


class HttpPmsAdapter(BasePmsAdapter):
    mode = "external_http"
    label = "外部房态 · 只读"

    def __init__(
        self,
        cfg: Settings,
        state: Any,
        *,
        url: str | None = None,
        token: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._url = (cfg.pms_snapshot_url if url is None else url).strip()
        self._source_id = hashlib.sha256(self._url.encode("utf-8")).hexdigest()
        ledger = cfg.runtime_dir / f"pms-external-{self._source_id[:24]}.sqlite3"
        legacy = cfg.runtime_dir / "pms-external-stock.sqlite3"
        # Only the explicitly configured startup connection may adopt an older singleton ledger.
        if legacy.exists() and not ledger.exists() and self._url == cfg.pms_snapshot_url.strip():
            previous = Database(legacy, seed_rooms=[])
            previous.open()
            try:
                with previous.transaction() as conn:
                    binding = conn.execute("SELECT source_mode FROM pms_sync_state LIMIT 1").fetchone()
                    if binding is None or binding[0] == self._source_id:
                        ledger = legacy
            finally:
                previous.close()
        db = Database(ledger, seed_rooms=[])
        db.open()
        super().__init__(
            db,
            state=state,
            owns_db=True,
            checkout_cutoff_hour=cfg.pms_checkout_cutoff_hour,
            default_horizon_days=cfg.pms_forecast_horizon_days,
        )
        self._token = (cfg.pms_token if token is None and self._url == cfg.pms_snapshot_url.strip() else token or "").strip()
        self._transport = transport
        self._cache: tuple[list[dict], list[dict]] | None = None

    def _apply_snapshot_diff(
        self,
        prev_cache: tuple[list[dict], list[dict]],
        new_cache: tuple[list[dict], list[dict]],
    ) -> None:
        prev_rooms, prev_bookings = prev_cache
        new_rooms, new_bookings = new_cache
        prev_room_map = {r["room_no"]: r for r in prev_rooms}
        new_room_map = {r["room_no"]: r for r in new_rooms}

        by_ext_key = {b["external_key"]: b for b in new_bookings if b.get("external_key")}
        by_span = {(b["room_no"], b["check_in"], b["check_out"]): b for b in new_bookings}
        today_str = hotel_today().isoformat()

        for prev_bk in prev_bookings:
            if prev_bk.get("status") != "checked_in":
                continue
            room_no = prev_bk["room_no"]
            ext_key = prev_bk.get("external_key") or ""
            matched = by_ext_key.get(ext_key) or by_span.get((room_no, prev_bk["check_in"], prev_bk["check_out"]))
            went_checked_out = matched is not None and matched.get("status") == "checked_out"
            vanished_to_dirty = (
                matched is None
                and prev_room_map.get(room_no, {}).get("status") == "occupied"
                and new_room_map.get(room_no, {}).get("status") == "dirty"
            )
            if went_checked_out or vanished_to_dirty:
                departed_on = (matched.get("departed_on") if matched else None) or today_str
                room_type = (
                    new_room_map.get(room_no, prev_room_map.get(room_no, {})).get("room_type")
                    or "twin"
                )
                apply_checkout_deduction(
                    self.db,
                    self.mode,
                    booking_id=None,
                    external_key=ext_key or f"{room_no}:{prev_bk['check_in']}",
                    room_no=room_no,
                    room_type=room_type,
                    departed_on=departed_on,
                    guest_count=arrival_guests(new_bookings, room_no, departed_on,
                                               fallback=(matched or {}).get("guest_count") or prev_bk.get("guest_count")),
                )

    def fetch_snapshot(self) -> tuple[list[dict], list[dict]]:
        try:
            target_url = _validate_snapshot_url(self._url)
            headers = {"Authorization": f"Bearer {self._token}"} if self._token else {}
            with httpx.Client(timeout=3, trust_env=False, transport=self._transport) as client:
                with client.stream("GET", target_url, headers=headers) as res:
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
                logger.error(
                    "PMS snapshot rejected (%s)",
                    reason,
                    exc_info=(SnapshotError, SnapshotError(reason), exc.__traceback__),
                )
            self.sync_error = "外部房态同步失败，请检查连接与数据一致性"
            raise PmsValidationError("PMS_SYNC_FAILED", self.sync_error, http_status=502) from exc

        return snapshot

    def refresh(self) -> None:
        self.install_snapshot(self.fetch_snapshot())

    def install_snapshot(self, snapshot: tuple[list[dict], list[dict]]) -> dict:
        """Commit the last-good baseline, issues, task transitions and validated view together."""
        old_cache, old_sync = self._cache, self.synced_at
        try:
            with self.db.transaction(immediate=True) as conn:
                record = conn.execute("SELECT snapshot_json FROM pms_sync_state WHERE source_mode=?",
                                      (self._source_id,)).fetchone()
                if record:
                    previous_rooms, previous_bookings = json.loads(record[0])
                    self._apply_snapshot_diff((previous_rooms, previous_bookings), snapshot)
                self._reconcile_snapshot(*snapshot, hotel_today())
                stamp = now_iso()
                conn.execute("INSERT OR REPLACE INTO pms_sync_state(source_mode,snapshot_json,synced_at) VALUES (?,?,?)",
                             (self._source_id, json.dumps(snapshot, ensure_ascii=False), stamp))
                # The database lock protects readers until commit. Roll back the provisional view on failure.
                self._cache, self.synced_at, self.sync_error = snapshot, stamp, None
                result = _validated_overview(self)
        except Exception as exc:
            self._cache, self.synced_at = old_cache, old_sync
            self.sync_error = "同步未完成，已保留上次有效房态，请重试"
            logger.exception("PMS snapshot transaction rolled back")
            raise PmsValidationError("PMS_SYNC_FAILED", self.sync_error, http_status=502) from exc
        return result

    def _snapshot(self) -> tuple[list[dict], list[dict]]:
        if self._cache is None:
            raise PmsValidationError("PMS_NOT_READY", "尚未取得外部房态", http_status=503)
        rooms, bookings = self._cache
        return [r.copy() for r in rooms], [b.copy() for b in bookings]


def _validated_overview(adapter: PmsAdapter) -> dict:
    result = adapter.overview()
    if (not isinstance(result, dict) or not isinstance(result.get("stats"), dict)
            or result["stats"].get("mode") != adapter.mode
            or not all(isinstance(result.get(k), list) for k in ("rooms", "bookings", "forecast"))):
        raise PmsValidationError("INVALID_PMS_VIEW", "数据源返回的房态概览不完整", http_status=502)
    return result


class _PmsSession:
    """Serialize ledger access, revision checks and scheduled reconciliation."""

    def __init__(self, initial: PmsAdapter, cfg: Settings, state: Any) -> None:
        self._cfg = cfg
        self._state = state
        self._lock = RLock()
        self._switch_lock = Lock()
        self._active = initial
        self._sources: dict[str, PmsAdapter] = {initial.mode: initial}
        self._revision = uuid4().hex
        self._require_revision = False
        self._last_period: tuple[str, date, bool] | None = None
        self._stop = Event()
        self._worker: Thread | None = None
        self._configure_adapter(initial)

    def _configure_adapter(self, adapter: PmsAdapter) -> None:
        if isinstance(adapter, BasePmsAdapter):
            adapter.checkout_cutoff_hour = self._cfg.pms_checkout_cutoff_hour
            adapter.default_horizon_days = self._cfg.pms_forecast_horizon_days

    def reconcile_due(self, now: datetime | None = None, *, force: bool = False) -> bool:
        """Catch up after midnight, the daily checkout cutoff, restart or a missed timer."""
        current = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
        with self._lock:
            cutoff = self._cfg.pms_checkout_cutoff_hour
            if isinstance(self._active, BasePmsAdapter):
                cutoff = int(self._active.get_ops_rules().get("checkout_cutoff_hour", cutoff))
            period = (self._revision, current.date(), cutoff, current.hour >= cutoff)
            if not force and period == self._last_period:
                return False
            if isinstance(self._active, StaffTaskAdapter):
                self._active.reconcile_tasks(current.date(), now=current)
            self._last_period = period
            publish_pms_event(self._state, "tasks_reconciled", {"source": self._active.mode})
            return True

    def start_scheduler(self) -> None:
        if self._worker is not None:
            return
        self.reconcile_due()

        def run() -> None:
            while not self._stop.wait(15):
                try:
                    self.reconcile_due()
                except Exception:
                    logger.exception("PMS task reconciliation failed, will retry")

        self._worker = Thread(target=run, name="pms-reconciliation", daemon=True)
        self._worker.start()

    @staticmethod
    def _close_unused(adapter: PmsAdapter) -> None:
        try:
            adapter.close()
        except Exception:
            logger.exception("Could not close retired PMS adapter")

    def _check(self, expected: str | None) -> None:
        # Older clients can write only until the first reset or adapter change.
        if expected != self._revision and (expected is not None or self._require_revision):
            raise conflict("PMS_SOURCE_CHANGED", "房态数据已更新，请刷新并核对后重试")

    @contextmanager
    def write(self, expected: str | None) -> Iterator[PmsAdapter]:
        with self._lock:
            self._check(expected)
            yield self._active

    def _describe(self, data: dict) -> dict:
        data = dict(data)
        data["source_revision"] = self._revision
        data["staff_tasks_supported"] = isinstance(self._active, StaffTaskAdapter)
        data["purchases_supported"] = isinstance(self._active, PurchaseAdapter)
        data["catalog_supported"] = isinstance(self._active, CatalogAdapter)
        data["sources"] = [
            {"mode": s.mode, "label": s.label, "read_only": s.read_only}
            for s in self._sources.values()
        ]
        return data

    def overview(self, today: date | None = None, *, horizon_days: int | None = None) -> dict:
        with self._lock:
            if horizon_days is not None:
                if not isinstance(self._active, BasePmsAdapter):
                    try:
                        signature(self._active.overview).bind(today, horizon_days=horizon_days)
                    except TypeError as exc:
                        raise PmsValidationError("HORIZON_UNSUPPORTED", "当前数据源仅提供默认预测周期", http_status=409) from exc
                raw = self._active.overview(today, horizon_days=horizon_days)
            else:
                raw = self._active.overview(today)
            return self._describe(raw)

    def task_page(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_type: str | None = None,
        task_type: str | None = None,
        origin: str | None = None,
        q: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> dict:
        with self._lock:
            if not isinstance(self._active, StaffTaskAdapter):
                raise PmsValidationError("TASKS_UNSUPPORTED", "当前数据源不支持员工工单", http_status=409)
            if isinstance(self._active, BasePmsAdapter):
                tasks = self._active.list_tasks(
                    status=status,
                    priority=priority,
                    assignee_type=assignee_type,
                    task_type=task_type,
                    origin=origin,
                    q=q,
                    limit=limit,
                    offset=offset,
                )
                total = self._active.count_tasks(
                    status=status,
                    priority=priority,
                    assignee_type=assignee_type,
                    task_type=task_type,
                    origin=origin,
                    q=q,
                )
            else:
                tasks = self._active.list_tasks(status=status, limit=limit, offset=offset)
                total = len(tasks)
            return {"source_revision": self._revision, "count": len(tasks), "total": total, "tasks": tasks}

    def get_ops_rules(self) -> dict:
        with self._lock:
            if not isinstance(self._active, BasePmsAdapter):
                raise PmsValidationError("RULES_UNSUPPORTED", "当前数据源不支持规则设置", http_status=409)
            return {"source_revision": self._revision, "rules": self._active.get_ops_rules()}

    def list_tasks(self, *, status: str | None = None, limit: int = 100, offset: int = 0) -> list[dict]:
        return self.task_page(status=status, limit=limit, offset=offset)["tasks"]

    def summary(self) -> dict:
        with self._lock:
            return {**self._active.summary(), "source_revision": self._revision}

    def close(self) -> None:
        self._stop.set()
        if self._worker is not None:
            self._worker.join()
        with self._switch_lock, self._lock:
            if self._sources.get(self._active.mode) is not self._active:
                self._close_unused(self._active)
            for adapter in self._sources.values():
                self._close_unused(adapter)


class FullHotelPms(_PmsSession):
    """The operational dashboard always uses the full-hotel ledger. Simulations have separate storage."""

    def __init__(self, cfg: Settings, state: Any) -> None:
        self._demo = DemoPmsAdapter(
            cfg.runtime_dir / "pms-demo-225.sqlite3", state,
            checkout_cutoff_hour=cfg.pms_checkout_cutoff_hour,
            default_horizon_days=cfg.pms_forecast_horizon_days,
        )
        super().__init__(self._demo, cfg, state)
        self._simulation = SupplySimulation(cfg.runtime_dir) if state.mock else None
        self._simulation_date: date | None = None

    def close(self) -> None:
        super().close()
        if self._simulation:
            self._simulation.close()

    def _simulation_for(self, today: date) -> SupplySimulation:
        if not self._state.mock or not self._simulation:
            raise PmsValidationError("SIMULATION_DISABLED", "仅模拟模式可查看每日模拟", http_status=403)
        if self._simulation_date != today:
            self._simulation.advance(today)
            self._simulation_date = today
        return self._simulation

    @contextmanager
    def daily_simulation(self) -> Iterator[tuple[SupplySimulation, date]]:
        with self._lock:
            today = hotel_today()
            yield self._simulation_for(today), today

    def reconcile_due(self, now: datetime | None = None, *, force: bool = False) -> bool:
        current = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
        changed = super().reconcile_due(current, force=force)
        # After the first visit, continue even with all browsers closed. A failed catch-up
        # can retry at the next tick independently of the operational reconciliation.
        with self._lock:
            if (self._simulation and self._state.mock and self._simulation_date != current.date()
                    and self._simulation.path.exists()):
                try:
                    self._simulation_for(current.date())
                except Exception:
                    logger.exception("Daily supply simulation failed, will retry")
        return changed

    def checkin_task(self, session_id: str, detail: str, task_id: int | None) -> dict:
        """Use the same local staff ledger and reset lock as the front desk dashboard."""
        with self._lock:
            db, mode = self._demo.db, self._demo.mode
            if task_id is not None:
                existing = db.get_pms_task(mode, task_id)
                if existing and existing["idempotency_key"] == f"checkin:{session_id}":
                    return existing
            return db.ensure_checkin_task(mode, session_id, detail)

    def _describe(self, data: dict) -> dict:
        return {**super()._describe(data), "validation_supported": True, "validation_example": bool(self._state.mock),
                "inventory_history_supported": True, "simulation_supported": bool(self._state.mock)}

    def stock_history(self, item: str, *, days: int, expected: str | None = None) -> dict:
        with self._lock, self._demo.db.transaction() as conn:
            self._check(expected)
            data = inventory_history(conn, item, hotel_today(), days)
            return {**data, "source_revision": self._revision}

    def validate_forecast(self, item: str, *, days: int, example: bool, expected: str | None = None) -> dict:
        with self._lock, self._demo.db.transaction() as conn:
            self._check(expected)
            report = validation_report(conn, self._demo.mode, item, hotel_today(), days=days, example=example,
                                       allow_example=bool(self._state.mock))
            return {**report, "source_revision": self._revision}

    def reset_demo(self) -> None:
        if not self._state.mock:
            raise PermissionError("Cannot reset the full-hotel demo in real robot mode")
        with self._lock:
            now = datetime.now(CN_TZ)
            with self._demo.db.transaction(immediate=True):
                self._demo.db.reset_pms_for_demo()
                self._demo.seed_stays(now.date())
                self._demo.reconcile_tasks(now.date(), now=now)
            # Invalidate outstanding stock, purchase and catalog edits only after commit.
            self._revision = uuid4().hex
            self._require_revision = True
            self._last_period = (self._revision, now.date(), now.hour >= self._cfg.pms_checkout_cutoff_hour)


class PmsManager(_PmsSession):
    """Standalone integration API for explicitly registered adapters, outside the dashboard."""

    def _install(self, adapter: PmsAdapter, activate: bool, view: dict) -> dict:
        # All fallible reads/validation are complete. Keep the current source live until this point.
        old = self._sources.get(adapter.mode)
        previous = self._active
        self._sources[adapter.mode] = adapter
        if activate and adapter is not previous:
            self._active = adapter
            self._revision = uuid4().hex
            self._require_revision = True
        for retired in (old, previous if previous is not old else None):
            if retired is not None and retired is not self._active and self._sources.get(retired.mode) is not retired:
                self._close_unused(retired)
        if activate:
            publish_pms_event(self._state, "source_changed" if previous is not adapter else "source_refreshed",
                                      {"source": adapter.mode, "label": adapter.label})
        return self._describe(view)

    def _prepare(self, candidate: PmsAdapter, *, activate: bool) -> dict:
        # Fetch HTTP outside the manager lock. A slow hotel server cannot stall local status reads.
        snapshot = candidate.fetch_snapshot() if activate and isinstance(candidate, HttpPmsAdapter) else None
        with self._lock:
            if not activate:
                view = _validated_overview(self._active)
            elif isinstance(candidate, HttpPmsAdapter):
                assert snapshot is not None
                view = candidate.install_snapshot(snapshot)
            elif isinstance(candidate, BasePmsAdapter):
                with candidate.db.transaction(immediate=True):
                    candidate.refresh()
                    candidate.reconcile_tasks()
                    view = _validated_overview(candidate)
            else:
                candidate.refresh()
                view = _validated_overview(candidate)
            return self._install(candidate, activate, view)

    def register_adapter(self, adapter: PmsAdapter, *, activate: bool = False) -> dict[str, Any]:
        with self._switch_lock:
            if not isinstance(adapter, PmsAdapter):
                raise PmsValidationError("INVALID_ADAPTER", "数据源未实现 PMS 基本接口")
            self._configure_adapter(adapter)
            try:
                return self._prepare(adapter, activate=activate)
            except Exception:
                if adapter is not self._active and self._sources.get(adapter.mode) is not adapter:
                    self._close_unused(adapter)
                raise

    @staticmethod
    def validate_external_url(url: str) -> str:
        try:
            return _validate_snapshot_url(url)
        except SnapshotError as exc:
            raise PmsValidationError(
                "INVALID_PMS_URL",
                "外部 PMS 地址须为受信任的 HTTPS 地址（或本机回环 HTTP）且不可包含凭据或查询参数",
                http_status=400,
            ) from exc

    def configure_external_http(
        self,
        url: str,
        token: str | None = None,
        *,
        activate: bool = True,
        expected_revision: str | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> dict[str, Any]:
        safe_url = self.validate_external_url(url)
        with self._switch_lock:
            with self._lock:
                existing = self._sources.get("external_http")
                if expected_revision is not None:
                    self._check(expected_revision)

                if token is None:
                    resolved_token = ""
                    if isinstance(existing, HttpPmsAdapter) and existing._url == safe_url:
                        resolved_token = existing._token
                    elif existing is None and safe_url == self._cfg.pms_snapshot_url.strip():
                        resolved_token = self._cfg.pms_token
                else:
                    clean_token = token.strip()
                    if clean_token != "" and not _TOKEN_ASCII_RE.fullmatch(clean_token):
                        raise PmsValidationError(
                            "INVALID_PMS_TOKEN",
                            "外部 PMS Token 须为不含空白的可打印 ASCII 字符（1–2048 位）",
                            http_status=400,
                        )
                    resolved_token = clean_token
                    if resolved_token:
                        register_runtime_secret(resolved_token)
                        if resolved_token not in self._cfg.extra_secrets:
                            self._cfg.extra_secrets = (*self._cfg.extra_secrets, resolved_token)

            candidate = HttpPmsAdapter(
                self._cfg,
                self._state,
                url=safe_url,
                token=resolved_token,
                transport=transport,
            )
            try:
                result = self._prepare(candidate, activate=activate)
            except Exception:
                if candidate is not self._active and self._sources.get(candidate.mode) is not candidate:
                    self._close_unused(candidate)
                raise
            publish_pms_event(self._state, "external_configured", {
                "activated": bool(activate), "has_token": bool(resolved_token),
            })
            return {"ok": True, "external_config": self.get_external_config(), **result}

    def get_external_config(self) -> dict[str, Any]:
        with self._lock:
            ext = self._sources.get("external_http")
            if isinstance(ext, HttpPmsAdapter):
                return {
                    "configured": bool(ext._url),
                    "url": ext._url,
                    "has_token": bool(ext._token),
                    "mode": "external_http",
                    "active": self._active is ext,
                    "synced_at": ext.synced_at,
                    "sync_error": ext.sync_error,
                }
            return {
                "configured": False,
                "url": self._cfg.pms_snapshot_url,
                "has_token": bool(self._cfg.pms_token),
                "mode": "external_http",
                "active": False,
                "synced_at": None,
                "sync_error": None,
            }

    def switch(self, mode: str, expected: str) -> dict:
        with self._switch_lock:
            with self._lock:
                self._check(expected)
                candidate = self._sources.get(mode)
                if candidate is None:
                    raise PmsValidationError("UNKNOWN_PMS_SOURCE", "数据源尚未配置", http_status=404)
            return self._prepare(candidate, activate=True)
