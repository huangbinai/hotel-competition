"""SQLite persistence layer for Hub + Module C shared runtime database."""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from .config import checkin_contract, now_iso

_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS events (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    source_module TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    session_id TEXT,
    task_id TEXT,
    status TEXT,
    elapsed_ms REAL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_events_type_ts ON events(event_type, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_events_module_ts ON events(source_module, timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id);

CREATE TABLE IF NOT EXISTS dialogue_metrics (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE NOT NULL,
    session_id TEXT,
    trigger_type TEXT,
    lang TEXT NOT NULL,
    wakeup_to_first_audio_ms REAL,
    total_elapsed_ms REAL,
    route TEXT NOT NULL,
    demand_category TEXT NOT NULL,
    nav_poi_hint TEXT,
    ota_triggered INTEGER NOT NULL DEFAULT 0,
    resolved INTEGER NOT NULL DEFAULT 0,
    escalated_to_human INTEGER NOT NULL DEFAULT 0,
    timestamp TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_dialogue_metrics_ts ON dialogue_metrics(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_dialogue_metrics_lang ON dialogue_metrics(lang);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id TEXT PRIMARY KEY,
    source_module TEXT NOT NULL,
    category TEXT NOT NULL,
    code TEXT NOT NULL,
    severity TEXT NOT NULL,
    location_poi TEXT,
    message TEXT NOT NULL,
    acknowledged INTEGER NOT NULL DEFAULT 0,
    acknowledged_by TEXT,
    acknowledged_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_alerts_ack_created ON alerts(acknowledged, created_at DESC);

CREATE TABLE IF NOT EXISTS floor_whitelist (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    version INTEGER NOT NULL DEFAULT 1,
    guest_floors_json TEXT NOT NULL,
    staff_floors_json TEXT NOT NULL,
    synced_to_robot INTEGER NOT NULL DEFAULT 0,
    last_sync_cmd_id TEXT,
    last_synced_at TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS programs (
    program_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    theme TEXT NOT NULL,
    description TEXT,
    mutex_policy_json TEXT NOT NULL,
    schedule_json TEXT NOT NULL,
    items_json TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS program_runs (
    run_id TEXT PRIMARY KEY,
    program_id TEXT NOT NULL,
    trigger_source TEXT NOT NULL,
    status TEXT NOT NULL,
    clearance_ok INTEGER,
    min_obstacle_m REAL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    duration_ms REAL,
    error TEXT
);

CREATE INDEX IF NOT EXISTS idx_program_runs_program ON program_runs(program_id, started_at DESC);

CREATE TABLE IF NOT EXISTS checkin_sessions (
    session_id TEXT PRIMARY KEY,
    task_id TEXT,
    lang TEXT NOT NULL DEFAULT 'zh',
    current_state TEXT NOT NULL,
    retry_count INTEGER NOT NULL DEFAULT 0,
    guest_salutation TEXT,
    escalated INTEGER NOT NULL DEFAULT 0,
    ota_triggered INTEGER NOT NULL DEFAULT 0,
    detail TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

# Keep the release probe's original schema literal stable. Apply extensions atomically.
_P0_DDL = (
    """CREATE TABLE IF NOT EXISTS checkin_operations (
    session_id TEXT NOT NULL REFERENCES checkin_sessions(session_id),
    request_id TEXT NOT NULL, op_kind TEXT NOT NULL, from_version INTEGER NOT NULL,
    target_state TEXT NOT NULL, reason_code TEXT, proof_source TEXT, request_lang TEXT,
    result_version INTEGER, outcome TEXT, gesture_status TEXT, prompt_status TEXT,
    send_state TEXT NOT NULL DEFAULT 'pending', ota_status TEXT, result_json TEXT,
    created_at TEXT NOT NULL, ota_ref TEXT, PRIMARY KEY(session_id, request_id)
    )""",
    """CREATE TABLE IF NOT EXISTS reception_runs (
    pms_task_id TEXT PRIMARY KEY, kind TEXT NOT NULL,
    phase TEXT NOT NULL CHECK(phase IN ('claimed','ack_pending','acknowledged','running',
        'cancel_requested','completed','failed','cancelled','needs_review')),
    ack_state TEXT NOT NULL CHECK(ack_state IN ('pending','confirmed','rejected','unknown')),
    destination TEXT, action_ref TEXT, cancel_requested_at TEXT, terminal_at TEXT, reason_code TEXT,
    claimed_at TEXT NOT NULL, updated_at TEXT NOT NULL, tts_status TEXT, nav_status TEXT, cancel_status TEXT
    )""",
    "CREATE INDEX IF NOT EXISTS idx_reception_phase ON reception_runs(phase,updated_at)",
)

_SESSION_COLUMNS = {
    "lifecycle": "TEXT NOT NULL DEFAULT 'active'", "version": "INTEGER NOT NULL DEFAULT 1",
    "step_retry_count": "INTEGER NOT NULL DEFAULT 0", "retry_from": "TEXT", "last_activity_at": "TEXT",
    "deadline_at": "TEXT", "ended_at": "TEXT", "close_reason": "TEXT", "proof_source": "TEXT",
    "lease_generation": "INTEGER NOT NULL DEFAULT 0", "gesture_status": "TEXT", "prompt_status": "TEXT",
    "guidance_outcome": "TEXT", "start_request_id": "TEXT", "pms_task_id": "TEXT", "arrival_source": "TEXT",
    "degraded": "INTEGER NOT NULL DEFAULT 0",
}
_ALERT_COLUMNS = ("task_id", "session_id", "dedupe_key", "resolved_at", "resolved_by", "resolution_code")
RUN_TERMINALS = frozenset({"completed", "failed", "cancelled", "needs_review"})


class StaleWrite(RuntimeError):
    """A conditional state update did not own the expected version."""


def _migrate(conn: sqlite3.Connection) -> None:
    for statement in _P0_DDL:
        conn.execute(statement)
    legacy = not any(r[1] == "lifecycle" for r in conn.execute("PRAGMA table_info(checkin_sessions)"))
    for table, columns in (("alerts", dict.fromkeys(_ALERT_COLUMNS, "TEXT")),
                           ("checkin_sessions", _SESSION_COLUMNS)):
        existing = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        for name, declaration in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_ota_ref ON checkin_operations(ota_ref)")
    # A legacy DONE remains historical evidence, not a verified device receipt.
    if legacy:
        conn.execute("""UPDATE checkin_sessions SET last_activity_at=updated_at,
            lifecycle=CASE WHEN current_state='DONE' THEN 'completed'
                WHEN escalated=1 OR current_state='ERR_ESCALATE_HUMAN' THEN 'handed_over' ELSE 'suspended' END,
            ended_at=CASE WHEN current_state IN ('DONE','ERR_ESCALATE_HUMAN') OR escalated=1 THEN updated_at END,
            close_reason=CASE WHEN current_state NOT IN ('DONE','ERR_ESCALATE_HUMAN') AND escalated=0
                THEN 'restart_review' END""")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_checkin_active ON checkin_sessions(1) WHERE lifecycle='active'")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_checkin_start ON checkin_sessions(start_request_id)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_checkin_arrival ON checkin_sessions(pms_task_id)")
    conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_assist_once ON alerts(dedupe_key) WHERE dedupe_key IS NOT NULL")
    conn.execute("DROP TRIGGER IF EXISTS checkin_immutable")
    conn.execute("""CREATE TRIGGER checkin_immutable BEFORE UPDATE ON checkin_sessions
        WHEN OLD.lifecycle IN ('suspended','completed','handed_over','cancelled','expired')
        BEGIN SELECT RAISE(ABORT, 'terminal check-in'); END""")



class HubDatabase:
    """Thread-safe SQLite database wrapper for Hub core tables."""

    def __init__(self, db_path: Path | str) -> None:
        self.raw_path = str(db_path)
        self.is_memory = self.raw_path == ":memory:"
        self.db_path = Path(self.raw_path) if not self.is_memory else Path(":memory:")
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None

    def _ensure_connection(self) -> sqlite3.Connection:
        if self._conn is None:
            if not self.is_memory:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                self.raw_path,
                check_same_thread=False,
                isolation_level=None,
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            if not self.is_memory:
                conn.execute("PRAGMA journal_mode=WAL")
            self._conn = conn
        return self._conn

    @contextmanager
    def transaction(self, *, write: bool = False) -> Iterator[sqlite3.Connection]:
        """Acquire connection lock and run an explicit SQLite transaction when writing."""
        with self._lock:
            conn = self._ensure_connection()
            # Nested synchronous helpers join the outer short unit of work.
            # No network, await or callback runs while the writer is open.
            if write and not conn.in_transaction:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                    conn.execute("COMMIT")
                except BaseException:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
            else:
                yield conn

    def initialize(self, default_guest_floors: list[int] | None = None) -> None:
        """Create/migrate the core tables and seed initial floor_whitelist if absent."""
        guest_floors = sorted({int(f) for f in (default_guest_floors or [1, 2, 12, 13])})
        staff_floors = sorted(set(guest_floors) | {18})
        timestamp = now_iso()

        with self._lock:
            conn = self._ensure_connection()
            conn.executescript(_SCHEMA_SQL)

        with self.transaction(write=True) as conn:
            _migrate(conn)
            existing = conn.execute("SELECT id FROM floor_whitelist WHERE id=1").fetchone()
            if existing is None:
                conn.execute(
                    """
                    INSERT INTO floor_whitelist (
                        id, version, guest_floors_json, staff_floors_json,
                        synced_to_robot, last_sync_cmd_id, last_synced_at, updated_at
                    ) VALUES (1, 1, ?, ?, 0, NULL, NULL, ?)
                    """,
                    (json.dumps(guest_floors), json.dumps(staff_floors), timestamp),
                )

    def close(self) -> None:
        """Close the underlying SQLite connection safely."""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def check_health(self) -> bool:
        """Run a lightweight query to verify database availability."""
        try:
            with self.transaction(write=False) as conn:
                row = conn.execute("SELECT 1 AS ok").fetchone()
                return bool(row and row["ok"] == 1)
        except sqlite3.Error:
            return False

    def insert_event(self, event: dict[str, Any]) -> bool:
        """Persist a contract-compliant event idempotently by event_id.

        Returns True if inserted, False if duplicate event_id already existed.
        """
        created_at = now_iso()
        payload_json = json.dumps(event.get("payload") or {}, ensure_ascii=False)
        with self.transaction(write=True) as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO events (
                    event_id, event_type, source_module, timestamp,
                    session_id, task_id, status, elapsed_ms, payload_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["event_id"],
                    event["event_type"],
                    event["source_module"],
                    event["timestamp"],
                    event.get("session_id"),
                    event.get("task_id"),
                    event.get("status"),
                    event.get("elapsed_ms"),
                    payload_json,
                    created_at,
                ),
            )
            return cursor.rowcount > 0

    def get_event(self, event_id: str) -> dict[str, Any] | None:
        """Fetch a single persisted event by event_id."""
        with self.transaction(write=False) as conn:
            row = conn.execute("SELECT * FROM events WHERE event_id=?", (event_id,)).fetchone()
            return self._row_to_event(row) if row is not None else None

    def list_events(
        self,
        *,
        event_type: str | None = None,
        source_module: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List recent persisted events with optional type/module filters."""
        clauses: list[str] = []
        params: list[Any] = []
        if event_type:
            clauses.append("event_type=?")
            params.append(event_type)
        if source_module:
            clauses.append("source_module=?")
            params.append(source_module)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM events {where} ORDER BY timestamp DESC, rowid DESC LIMIT ?"
        params.append(max(1, int(limit)))
        with self.transaction(write=False) as conn:
            rows = conn.execute(sql, params).fetchall()
            result = []
            for row in rows:
                try:
                    result.append(self._row_to_event(row))
                except (ValueError, TypeError, RecursionError):
                    continue
            return result

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
        payload = json.loads(row["payload_json"])
        if not isinstance(payload, dict):
            raise ValueError("invalid event payload")
        if row["event_type"] in ("checkin_fsm_event", "front_desk_assist", "pms_task_event"):
            # Do not surface legacy copies of unrestricted notes.
            payload.pop("detail", None)
            payload.pop("message", None)
            salutation = payload.get("guest_salutation")
            if salutation is not None and (not isinstance(salutation, str) or not re.fullmatch(
                    r"贵宾|客人|[一-龥](?:先生|女士|贵宾|[*][*])", salutation)):
                payload.pop("guest_salutation", None)
        return {
            "event_id": row["event_id"],
            "event_type": row["event_type"],
            "source_module": row["source_module"],
            "timestamp": row["timestamp"],
            "session_id": row["session_id"],
            "task_id": row["task_id"],
            "status": row["status"],
            "elapsed_ms": row["elapsed_ms"],
            "payload": payload,
            "created_at": row["created_at"],
        }

    def insert_alert(self, alert: dict[str, Any]) -> bool:
        """Persist an operational or robot health alert."""
        alert_id = str(alert.get("alert_id") or f"alt_{uuid4().hex[:12]}")
        created_at = str(alert.get("created_at") or now_iso())
        with self.transaction(write=True) as conn:
            cursor = conn.execute(
                """
                INSERT INTO alerts (
                    alert_id, source_module, category, code, severity,
                    location_poi, message, acknowledged, acknowledged_by,
                    acknowledged_at, created_at, task_id, session_id, dedupe_key
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT DO NOTHING
                """,
                (
                    alert_id,
                    alert["source_module"],
                    alert["category"],
                    alert["code"],
                    alert["severity"],
                    alert.get("location_poi"),
                    alert["message"],
                    1 if alert.get("acknowledged") else 0,
                    alert.get("acknowledged_by"),
                    alert.get("acknowledged_at"),
                    created_at, alert.get("task_id"), alert.get("session_id"), alert.get("dedupe_key"),
                ),
            )
            return cursor.rowcount > 0

    def list_alerts(
        self,
        *,
        unacknowledged_only: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List stored alerts ordered newest-first."""
        where = "WHERE acknowledged=0" if unacknowledged_only else ""
        sql = f"SELECT * FROM alerts {where} ORDER BY created_at DESC, rowid DESC LIMIT ?"
        with self.transaction(write=False) as conn:
            rows = conn.execute(sql, (max(1, int(limit)),)).fetchall()
            return [self._alert(row) for row in rows]

    @staticmethod
    def _alert(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        if result["category"] == "front_desk_assist" and not result["dedupe_key"]:
            result["message"] = "历史人工协助记录，请前台核对。"
        result["acknowledged"] = bool(row["acknowledged"])
        return result

    def get_floor_whitelist(self) -> dict[str, Any]:
        """Return the singleton floor whitelist configuration."""
        with self.transaction(write=False) as conn:
            row = conn.execute("SELECT * FROM floor_whitelist WHERE id=1").fetchone()
            if row is None:
                return {
                    "version": 0,
                    "guest_floors": [],
                    "staff_floors": [],
                    "synced_to_robot": False,
                    "last_sync_cmd_id": None,
                    "last_synced_at": None,
                    "updated_at": None,
                }
            return {
                "version": int(row["version"]),
                "guest_floors": json.loads(row["guest_floors_json"]),
                "staff_floors": json.loads(row["staff_floors_json"]),
                "synced_to_robot": bool(row["synced_to_robot"]),
                "last_sync_cmd_id": row["last_sync_cmd_id"],
                "last_synced_at": row["last_synced_at"],
                "updated_at": row["updated_at"],
            }

    def update_floor_whitelist(
        self,
        guest_floors: list[int],
        staff_floors: list[int],
    ) -> dict[str, Any]:
        """Persist updated guest/staff floor whitelist and bump version."""
        from datetime import datetime, timedelta

        from .config import now_shanghai

        norm_guest = sorted({int(f) for f in guest_floors})
        norm_staff = sorted({int(f) for f in staff_floors} | set(norm_guest))
        with self.transaction(write=True) as conn:
            row = conn.execute("SELECT version, updated_at FROM floor_whitelist WHERE id=1").fetchone()
            next_version = (int(row["version"]) + 1) if row is not None else 1
            # A orders policies by updated_at alone. Advance from the persisted
            # instant even across restarts, legacy second precision or clock rollback.
            current = now_shanghai()
            if row is not None:
                previous = datetime.fromisoformat(row["updated_at"].replace("Z", "+00:00"))
                if previous.tzinfo is None:
                    previous = previous.replace(tzinfo=current.tzinfo)
                if current <= previous:
                    current = previous.astimezone(current.tzinfo) + timedelta(microseconds=1)
            updated_at = current.isoformat(timespec="microseconds")
            conn.execute(
                """
                INSERT INTO floor_whitelist (
                    id, version, guest_floors_json, staff_floors_json,
                    synced_to_robot, last_sync_cmd_id, last_synced_at, updated_at
                ) VALUES (1, ?, ?, ?, 0, NULL, NULL, ?)
                ON CONFLICT(id) DO UPDATE SET
                    version=excluded.version,
                    guest_floors_json=excluded.guest_floors_json,
                    staff_floors_json=excluded.staff_floors_json,
                    synced_to_robot=0,
                    last_sync_cmd_id=NULL,
                    last_synced_at=NULL,
                    updated_at=excluded.updated_at
                """,
                (next_version, json.dumps(norm_guest), json.dumps(norm_staff), updated_at),
            )
            return self.get_floor_whitelist()

    def prepare_floor_whitelist_sync(self, *, expected_version: int | None = None) -> dict[str, Any]:
        """Take a pending snapshot without invalidating a newer version's receipt."""
        with self.transaction(write=True) as conn:
            conn.execute(
                """
                UPDATE floor_whitelist
                SET synced_to_robot=0, last_sync_cmd_id=NULL, last_synced_at=NULL
                WHERE id=1 AND version=COALESCE(?, version)
                """,
                (expected_version,),
            )
            return self.get_floor_whitelist()

    def mark_floor_whitelist_synced(self, cmd_id: str, *, expected_version: int) -> dict[str, Any]:
        """Confirm only the dispatched version and return the row in the same transaction."""
        with self.transaction(write=True) as conn:
            conn.execute(
                """
                UPDATE floor_whitelist
                SET synced_to_robot=1, last_sync_cmd_id=?, last_synced_at=?
                WHERE id=1 AND version=? AND synced_to_robot=0
                """,
                (cmd_id, now_iso(), expected_version),
            )
            return self.get_floor_whitelist()

    def acknowledge_alert(self, alert_id: str, acknowledged_by: str) -> dict[str, Any] | None:
        return self._record_disposition(alert_id, acknowledged_by, None)

    def resolve_alert(self, alert_id: str, resolved_by: str, resolution_code: str) -> dict[str, Any] | None:
        if resolution_code not in checkin_contract()["resolution_codes"]:
            raise ValueError("invalid_resolution_code")
        return self._record_disposition(alert_id, resolved_by, resolution_code)

    def _record_disposition(self, alert_id: str, actor: str, resolution: str | None) -> dict[str, Any] | None:
        from .event_bus import make_event

        with self.transaction(write=True) as conn:
            if resolution:
                cursor = conn.execute("""UPDATE alerts SET resolved_at=?, resolved_by=?, resolution_code=?
                    WHERE alert_id=? AND acknowledged=1 AND resolved_at IS NULL""", (now_iso(), actor, resolution, alert_id))
            else:
                cursor = conn.execute("""UPDATE alerts SET acknowledged=1, acknowledged_by=?, acknowledged_at=?
                    WHERE alert_id=? AND acknowledged=0""", (actor, now_iso(), alert_id))
            row = conn.execute("SELECT * FROM alerts WHERE alert_id=?", (alert_id,)).fetchone()
            if not row:
                return None
            if resolution and not row["acknowledged"]:
                raise StaleWrite("acknowledge_first")
            if resolution and row["resolution_code"] != resolution:
                raise StaleWrite("already_resolved")
            result = self._alert(row)
            operation = "resolve" if resolution else "ack"
            result["already_resolved" if resolution else "already_acknowledged"] = not cursor.rowcount
            if cursor.rowcount:
                reason = row["code"] if row["code"] in checkin_contract()["reason_codes"] else "robot_fault"
                payload = {"alert_id": alert_id, "reason": reason, "acknowledged": True,
                           "severity": "urgent" if row["severity"] in ("urgent", "critical") else "warn"}
                if resolution:
                    payload["resolution_code"] = resolution
                event = make_event("front_desk_assist", "module_c", payload, status="succeeded",
                                   task_id=row["task_id"], session_id=row["session_id"],
                                   event_id=f"alert:{alert_id}:{operation}")
                if not self.insert_event(event):
                    raise StaleWrite("disposition_event_conflict")
            return result

    def insert_dialogue_metric(self, event: dict[str, Any]) -> bool:
        """Idempotently store a dialogue_turn_metrics event into dialogue_metrics."""
        payload = event.get("payload") or {}
        total_ms = payload.get("total_elapsed_ms", event.get("elapsed_ms"))
        first_audio_ms = payload.get("wakeup_to_first_audio_ms")
        created_at = now_iso()
        with self.transaction(write=True) as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO dialogue_metrics (
                    event_id, session_id, trigger_type, lang,
                    wakeup_to_first_audio_ms, total_elapsed_ms, route,
                    demand_category, nav_poi_hint, ota_triggered,
                    resolved, escalated_to_human, timestamp, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event["event_id"],
                    event.get("session_id"),
                    payload.get("trigger_type"),
                    str(payload.get("lang") or "zh"),
                    first_audio_ms,
                    total_ms,
                    str(payload.get("route") or "unknown"),
                    str(payload.get("demand_category") or "其他"),
                    payload.get("nav_poi_hint"),
                    1 if payload.get("ota_triggered") else 0,
                    1 if payload.get("resolved") else 0,
                    1 if payload.get("escalated_to_human") else 0,
                    event["timestamp"],
                    created_at,
                ),
            )
            return cursor.rowcount > 0

    def upsert_checkin_session(self, session: dict[str, Any], *, expected_version: int | None = None) -> dict[str, Any]:
        """Insert once or perform a versioned active-only update. No replace on collision."""
        sid, ts = session["session_id"], now_iso()
        values = {k: session[k] for k in (*_SESSION_COLUMNS, "task_id", "lang", "current_state", "retry_count",
                  "escalated", "ota_triggered", "guest_salutation") if k in session}
        if values.get("guest_salutation") not in ("贵宾", "客人"):
            values["guest_salutation"] = None
        contract = checkin_contract()
        for col, group in (("current_state", "states"), ("lifecycle", "lifecycle"), ("arrival_source", "arrival_sources"),
                           ("proof_source", "proof_sources"), ("gesture_status", "gesture_statuses"),
                           ("prompt_status", "send_states"), ("guidance_outcome", "guidance_outcomes"),
                           ("close_reason", "reason_codes")):
            if values.get(col) is not None and values[col] not in contract[group]:
                raise ValueError("invalid_checkin_field")
        if (values.get("lang", "zh") not in ("zh", "en", "ja", "ko") or
                values.get("retry_from") not in (None, "WAIT_ID", "WAIT_FACE")):
            raise ValueError("invalid_checkin_field")
        values.update(updated_at=ts, last_activity_at=ts, detail=None)
        with self.transaction(write=True) as conn:
            if expected_version is None:
                values.update(session_id=sid, created_at=ts, version=1)
                conn.execute(f"INSERT INTO checkin_sessions ({','.join(values)}) VALUES ({','.join('?' for _ in values)})",
                             tuple(values.values()))
            else:
                for key in ("start_request_id", "task_id", "lease_generation", "arrival_source", "pms_task_id"):
                    values.pop(key, None)
                values["version"] = expected_version + 1
                assignments = ','.join(f"{k}=?" for k in values)
                changed = conn.execute(f"UPDATE checkin_sessions SET {assignments} "
                    "WHERE session_id=? AND version=? AND lifecycle='active'",
                    (*values.values(), sid, expected_version))
                if not changed.rowcount:
                    raise StaleWrite("stale_session")
            return self.get_checkin_session(sid)

    def get_checkin_session(self, session_id: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM checkin_sessions WHERE session_id=?", (session_id,)).fetchone()
            return self._row_to_checkin(row) if row else None

    def list_checkin_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            rows = conn.execute("SELECT * FROM checkin_sessions ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                                (max(1, int(limit)),)).fetchall()
            return [self._row_to_checkin(row) for row in rows]

    @staticmethod
    def _row_to_checkin(row: sqlite3.Row) -> dict[str, Any]:
        result = dict(row)
        result.pop("detail", None)
        result.pop("start_request_id", None)
        if result["guest_salutation"] not in ("贵宾", "客人"):
            result["guest_salutation"] = None
        for key in ("escalated", "ota_triggered", "degraded"):
            result[key] = bool(row[key])
        return result

    def get_reception_run(self, task_id: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM reception_runs WHERE pms_task_id=?", (task_id,)).fetchone()
            return dict(row) if row else None

    def list_reception_runs(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.transaction() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT * FROM reception_runs ORDER BY updated_at DESC, rowid DESC LIMIT ?", (limit,))]

    def write_reception_run(self, task_id: str, kind: str, phase: str, **fields: Any) -> bool:
        allowed = {"ack_state", "destination", "action_ref", "cancel_requested_at", "reason_code",
                   "tts_status", "nav_status", "cancel_status"}
        spec = checkin_contract()
        if (fields.keys() - allowed or kind not in ("guide_check_in", "vip_welcome")
                or fields.get("destination") not in (None, "front_desk", "self_checkin")
                or fields.get("action_ref") not in (None, f"pms_{task_id}")
                or fields.get("reason_code") is not None and fields["reason_code"] not in spec["reason_codes"]
                or any(k in fields and fields[k] not in spec["send_states"] for k in
                       ("tts_status", "nav_status", "cancel_status"))):
            raise ValueError("unsupported reception field")
        with self.transaction(write=True) as conn:
            old = self.get_reception_run(task_id)
            if old and (old["phase"] in RUN_TERMINALS or old["kind"] != kind):
                return False
            if old and old["phase"] == "cancel_requested" and phase not in (
                    "cancel_requested", "cancelled", "failed", "needs_review"):
                return False
            ts = now_iso()
            fields.update(phase=phase, updated_at=ts)
            if phase in RUN_TERMINALS:
                fields["terminal_at"] = ts
            if old:
                assignments = ','.join(f"{k}=?" for k in fields)
                conn.execute(f"UPDATE reception_runs SET {assignments} WHERE pms_task_id=?", (*fields.values(), task_id))
            else:
                fields.update(pms_task_id=task_id, kind=kind, claimed_at=ts)
                fields.setdefault("ack_state", "pending")
                conn.execute(f"INSERT INTO reception_runs ({','.join(fields)}) VALUES ({','.join('?' for _ in fields)})",
                             tuple(fields.values()))
            return True

    def upsert_program(self, program: dict[str, Any]) -> dict[str, Any]:
        """Insert or update a P2 program timeline definition."""
        ts = now_iso()
        program_id = str(program["program_id"])
        schedule = program.get("schedule") or {}
        enabled = 1 if schedule.get("enabled", True) else 0
        mutex_policy = program.get("mutex_policy") or {
            "lock_robot": True,
            "pause_proactive_dialogue": True,
            "pause_pms_claim": True,
        }
        existing = self.get_program(program_id)
        created_at = existing["created_at"] if existing is not None else ts
        with self.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO programs (
                    program_id, name, theme, description, mutex_policy_json,
                    schedule_json, items_json, enabled, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(program_id) DO UPDATE SET
                    name=excluded.name,
                    theme=excluded.theme,
                    description=excluded.description,
                    mutex_policy_json=excluded.mutex_policy_json,
                    schedule_json=excluded.schedule_json,
                    items_json=excluded.items_json,
                    enabled=excluded.enabled,
                    updated_at=excluded.updated_at
                """,
                (
                    program_id,
                    program["name"],
                    program["theme"],
                    program.get("description"),
                    json.dumps(mutex_policy, ensure_ascii=False),
                    json.dumps(schedule, ensure_ascii=False),
                    json.dumps(program["items"], ensure_ascii=False),
                    enabled,
                    created_at,
                    ts,
                ),
            )
        saved = self.get_program(program_id)
        assert saved is not None
        return saved

    def get_program(self, program_id: str) -> dict[str, Any] | None:
        with self.transaction(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM programs WHERE program_id=?",
                (program_id,),
            ).fetchone()
            return self._row_to_program(row) if row is not None else None

    def list_programs(self) -> list[dict[str, Any]]:
        with self.transaction(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM programs ORDER BY updated_at DESC, rowid DESC"
            ).fetchall()
            return [self._row_to_program(row) for row in rows]

    def delete_program(self, program_id: str) -> bool:
        with self.transaction(write=True) as conn:
            cursor = conn.execute("DELETE FROM programs WHERE program_id=?", (program_id,))
            return cursor.rowcount > 0

    @staticmethod
    def _row_to_program(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "program_id": row["program_id"],
            "name": row["name"],
            "theme": row["theme"],
            "description": row["description"],
            "mutex_policy": json.loads(row["mutex_policy_json"]),
            "schedule": json.loads(row["schedule_json"]),
            "items": json.loads(row["items_json"]),
            "enabled": bool(row["enabled"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def insert_program_run(self, run: dict[str, Any]) -> dict[str, Any]:
        run_id = str(run.get("run_id") or f"run_{uuid4().hex[:12]}")
        started_at = str(run.get("started_at") or now_iso())
        with self.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO program_runs (
                    run_id, program_id, trigger_source, status, clearance_ok,
                    min_obstacle_m, started_at, finished_at, duration_ms, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    run["program_id"],
                    run["trigger_source"],
                    run["status"],
                    None if run.get("clearance_ok") is None else (1 if run["clearance_ok"] else 0),
                    run.get("min_obstacle_m"),
                    started_at,
                    run.get("finished_at"),
                    run.get("duration_ms"),
                    run.get("error"),
                ),
            )
            row = conn.execute("SELECT * FROM program_runs WHERE run_id=?", (run_id,)).fetchone()
            assert row is not None
            return self._row_to_program_run(row)

    def update_program_run(self, run_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {"status", "clearance_ok", "min_obstacle_m", "finished_at", "duration_ms", "error"}
        updates: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            if key == "clearance_ok" and value is not None:
                value = 1 if value else 0
            updates.append(f"{key}=?")
            params.append(value)
        if not updates:
            return None
        params.append(run_id)
        with self.transaction(write=True) as conn:
            conn.execute(f"UPDATE program_runs SET {', '.join(updates)} WHERE run_id=?", params)
            row = conn.execute("SELECT * FROM program_runs WHERE run_id=?", (run_id,)).fetchone()
            return self._row_to_program_run(row) if row is not None else None

    def list_program_runs(
        self,
        *,
        program_id: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        where = "WHERE program_id=?" if program_id else ""
        params: list[Any] = [program_id] if program_id else []
        params.append(max(1, int(limit)))
        with self.transaction(write=False) as conn:
            rows = conn.execute(
                f"SELECT * FROM program_runs {where} ORDER BY started_at DESC, rowid DESC LIMIT ?",
                params,
            ).fetchall()
            return [self._row_to_program_run(row) for row in rows]

    @staticmethod
    def _row_to_program_run(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "run_id": row["run_id"],
            "program_id": row["program_id"],
            "trigger_source": row["trigger_source"],
            "status": row["status"],
            "clearance_ok": None if row["clearance_ok"] is None else bool(row["clearance_ok"]),
            "min_obstacle_m": row["min_obstacle_m"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "duration_ms": row["duration_ms"],
            "error": row["error"],
        }
