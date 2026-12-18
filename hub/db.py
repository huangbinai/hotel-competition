"""SQLite persistence layer for Hub + Module C shared runtime database."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from .config import now_iso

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
            if write:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    yield conn
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
                else:
                    if conn.in_transaction:
                        conn.execute("COMMIT")
            else:
                yield conn

    def initialize(self, default_guest_floors: list[int] | None = None) -> None:
        """Create all 7 core tables and seed initial floor_whitelist if absent."""
        guest_floors = sorted({int(f) for f in (default_guest_floors or [1, 2, 12, 13])})
        staff_floors = sorted(set(guest_floors) | {18})
        timestamp = now_iso()

        with self._lock:
            conn = self._ensure_connection()
            conn.executescript(_SCHEMA_SQL)

        with self.transaction(write=True) as conn:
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
            return [self._row_to_event(row) for row in rows]

    @staticmethod
    def _row_to_event(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "event_id": row["event_id"],
            "event_type": row["event_type"],
            "source_module": row["source_module"],
            "timestamp": row["timestamp"],
            "session_id": row["session_id"],
            "task_id": row["task_id"],
            "status": row["status"],
            "elapsed_ms": row["elapsed_ms"],
            "payload": json.loads(row["payload_json"]),
            "created_at": row["created_at"],
        }

    def insert_alert(self, alert: dict[str, Any]) -> bool:
        """Persist an operational or robot health alert."""
        alert_id = str(alert.get("alert_id") or f"alt_{uuid4().hex[:12]}")
        created_at = str(alert.get("created_at") or now_iso())
        with self.transaction(write=True) as conn:
            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO alerts (
                    alert_id, source_module, category, code, severity,
                    location_poi, message, acknowledged, acknowledged_by,
                    acknowledged_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    created_at,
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
            return [
                {
                    "alert_id": row["alert_id"],
                    "source_module": row["source_module"],
                    "category": row["category"],
                    "code": row["code"],
                    "severity": row["severity"],
                    "location_poi": row["location_poi"],
                    "message": row["message"],
                    "acknowledged": bool(row["acknowledged"]),
                    "acknowledged_by": row["acknowledged_by"],
                    "acknowledged_at": row["acknowledged_at"],
                    "created_at": row["created_at"],
                }
                for row in rows
            ]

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
        """Mark an alert as acknowledged and return the updated row."""
        acked_at = now_iso()
        with self.transaction(write=True) as conn:
            cursor = conn.execute(
                """
                UPDATE alerts
                SET acknowledged=1, acknowledged_by=?, acknowledged_at=?
                WHERE alert_id=?
                """,
                (acknowledged_by, acked_at, alert_id),
            )
            if cursor.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM alerts WHERE alert_id=?", (alert_id,)).fetchone()
            if row is None:
                return None
            return {
                "alert_id": row["alert_id"],
                "source_module": row["source_module"],
                "category": row["category"],
                "code": row["code"],
                "severity": row["severity"],
                "location_poi": row["location_poi"],
                "message": row["message"],
                "acknowledged": bool(row["acknowledged"]),
                "acknowledged_by": row["acknowledged_by"],
                "acknowledged_at": row["acknowledged_at"],
                "created_at": row["created_at"],
            }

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

    def upsert_checkin_session(self, session: dict[str, Any]) -> dict[str, Any]:
        """Insert or update a Challenge 2 self-check-in FSM session."""
        ts = now_iso()
        session_id = str(session["session_id"])
        created_at = str(session.get("created_at") or ts)
        updated_at = str(session.get("updated_at") or ts)
        with self.transaction(write=True) as conn:
            conn.execute(
                """
                INSERT INTO checkin_sessions (
                    session_id, task_id, lang, current_state, retry_count,
                    guest_salutation, escalated, ota_triggered, detail,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    task_id=excluded.task_id,
                    lang=excluded.lang,
                    current_state=excluded.current_state,
                    retry_count=excluded.retry_count,
                    guest_salutation=excluded.guest_salutation,
                    escalated=excluded.escalated,
                    ota_triggered=excluded.ota_triggered,
                    detail=excluded.detail,
                    updated_at=excluded.updated_at
                """,
                (
                    session_id,
                    session.get("task_id"),
                    str(session.get("lang") or "zh"),
                    str(session["current_state"]),
                    int(session.get("retry_count") or 0),
                    session.get("guest_salutation"),
                    1 if session.get("escalated") else 0,
                    1 if session.get("ota_triggered") else 0,
                    session.get("detail"),
                    created_at,
                    updated_at,
                ),
            )
        result = self.get_checkin_session(session_id)
        assert result is not None
        return result

    def get_checkin_session(self, session_id: str) -> dict[str, Any] | None:
        with self.transaction(write=False) as conn:
            row = conn.execute(
                "SELECT * FROM checkin_sessions WHERE session_id=?",
                (session_id,),
            ).fetchone()
            return self._row_to_checkin(row) if row is not None else None

    def list_checkin_sessions(self, limit: int = 50) -> list[dict[str, Any]]:
        with self.transaction(write=False) as conn:
            rows = conn.execute(
                "SELECT * FROM checkin_sessions ORDER BY updated_at DESC, rowid DESC LIMIT ?",
                (max(1, int(limit)),),
            ).fetchall()
            return [self._row_to_checkin(row) for row in rows]

    @staticmethod
    def _row_to_checkin(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "session_id": row["session_id"],
            "task_id": row["task_id"],
            "lang": row["lang"],
            "current_state": row["current_state"],
            "retry_count": int(row["retry_count"]),
            "guest_salutation": row["guest_salutation"],
            "escalated": bool(row["escalated"]),
            "ota_triggered": bool(row["ota_triggered"]),
            "detail": row["detail"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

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
