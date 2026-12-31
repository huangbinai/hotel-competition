"""WAL-mode SQLite storage for the robot runtime and the independent PMS demo ledger."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import sqlite3
import threading
from typing import Any, Iterator
from uuid import uuid4

from .guest_labels import sanitize_guest_label, sanitize_optional_guest_label


CN_TZ = timezone(timedelta(hours=8))
# Old databases can retain retired columns. Only expose fields in the active PMS contract.
BOOKING_COLUMNS = ("id, booking_ref, guest_label, room_no, status, check_in, check_out, created_at, "
                   "arrived_on, departed_on, guest_count")
logger = logging.getLogger(__name__)


def now_iso() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


ROOM_LABELS = {"twin": "标准间", "king": "大床房", "family": "亲子房", "suite": "套房", "accessible": "无障碍房"}


def demo_rooms() -> list[tuple[str, int, str, str, str]]:
    """Only the totals and floor range come from the hotel. All room assignments are synthetic."""
    kinds = ["twin"] * 125 + ["king"] * 82 + ["family"] * 8 + ["suite"] * 9 + ["accessible"]
    rooms = []
    for i in range(len(kinds)):
        floor = 14 + i // 25
        kind = kinds[(i * 83) % len(kinds)]
        rooms.append((f"{floor}{1 + i % 25:02d}", floor, kind, ROOM_LABELS[kind], "vacant_clean"))
    return rooms


SEED_ROOMS = demo_rooms()

# 225-room hotel baseline inventory: (item, label_zh, unit, stock, safety, daily_bias, par_level, reorder_point).
SEED_INVENTORY: list[tuple[str, str, str, int, int, int, int, int]] = [
    ("water", "饮用水", "瓶", 1080, 750, 0, 2500, 1200),
    ("dental", "牙具套装", "套", 920, 350, 0, 1200, 550),
    ("slippers", "一次性拖鞋", "双", 1060, 420, 0, 1400, 650),
    ("shampoo", "洗发露", "瓶", 1180, 480, 0, 1600, 750),
    ("wash", "沐浴露", "瓶", 1240, 480, 0, 1600, 750),
    ("paper", "纸巾", "盒", 1120, 480, 0, 1600, 750),
    ("comb", "梳子", "把", 460, 180, 0, 600, 280),
    ("shower_cap", "浴帽", "个", 430, 180, 0, 600, 280),
    ("shaving_kit", "剃须套装", "套", 410, 180, 0, 600, 280),
    ("child_dental", "儿童牙具", "套", 120, 45, 0, 160, 70),
    ("child_slippers", "儿童拖鞋", "双", 130, 45, 0, 160, 70),
    ("coffee", "咖啡包", "包", 880, 650, 0, 2200, 1000),
    ("tea", "茶包", "包", 1680, 650, 0, 2200, 1000),
]

SEED_PROGRAMS: list[dict[str, Any]] = [
    {
        "program_id": "prog_nanhu_wedding_welcome",
        "name": "南湖婚宴迎宾主持",
        "theme": "wedding",
        "description": "四季国际宴会厅婚宴迎宾开场：主持欢迎 + 礼仪比心 + 2m 净空迎宾舞 + 合影留念",
        "items": [
            {"type": "head_screen", "label": "婚宴喜庆主题屏", "asset_id": "hotel_banner_wedding", "duration_sec": 0.5},
            {"type": "speech", "label": "婚宴开场主持词", "text": "尊敬的各位来宾，欢迎莅临嘉兴南湖雷迪森酒店四季国际宴会厅，共同见证今日的幸福盛典！", "duration_sec": 1.0},
            {"type": "gesture", "label": "比心祝福礼仪", "gesture_id": "hand_heart", "duration_sec": 0.8},
            {"type": "dance", "label": "婚宴庆典迎宾舞", "gesture_id": "wedding_celebration_01", "duration_sec": 1.2},
            {"type": "countdown_photo", "label": "合影留念", "countdown_sec": 3,
             "prompt_text": "请大家保持两米距离，看向摄影师，一起微笑！", "gesture_id": "photo_pose"},
        ],
    },
    {
        "program_id": "prog_annual_gala_open",
        "name": "盛典年会迎宾开场",
        "theme": "banquet",
        "description": "企业年会与盛典开场：主题屏 + 欢迎辞 + 鞠躬礼 + 放克派对迎宾舞",
        "items": [
            {"type": "head_screen", "label": "盛典年会主题屏", "asset_id": "hotel_banner_gala", "duration_sec": 0.5},
            {"type": "speech", "label": "年会开场致辞", "text": "欢迎各位嘉宾莅临嘉兴南湖雷迪森酒店，祝本次盛典圆满成功！", "duration_sec": 1.0},
            {"type": "gesture", "label": "轻躬身礼", "gesture_id": "bow_welcome", "duration_sec": 0.8},
            {"type": "dance", "label": "放克派对迎宾舞", "gesture_id": "welcome_dance_01", "duration_sec": 1.2},
        ],
    },
    {
        "program_id": "prog_festival_taiji",
        "name": "佳节太极韵律互动",
        "theme": "lobby_activity",
        "description": "大堂节庆活动：佳节横幅 + 见面招手 + 太极韵律主题舞",
        "items": [
            {"type": "head_screen", "label": "佳节庆典主题屏", "asset_id": "hotel_banner_festival", "duration_sec": 0.5},
            {"type": "speech", "label": "节庆问候", "text": "祝各位嘉宾佳节安康，接下来为您献上一段太极韵律主题舞！",
             "static_text": "祝各位嘉宾佳节安康，愿您在南湖畔度过愉快时光！", "duration_sec": 1.0},
            {"type": "gesture", "label": "见面招手", "gesture_id": "greet_wave", "duration_sec": 0.8},
            {"type": "dance", "label": "太极韵律主题舞", "gesture_id": "festival_dance_01", "duration_sec": 1.2},
        ],
    },
    {
        "program_id": "prog_lobby_solo_dance",
        "name": "大堂活力迎宾快闪",
        "theme": "lobby_activity",
        "description": "大堂快闪迎宾：热情迎宾屏 + 挥手致意 + 活力独舞",
        "items": [
            {"type": "head_screen", "label": "热情迎宾表情", "asset_id": "hotel_expr_welcome", "duration_sec": 0.5},
            {"type": "gesture", "label": "挥手致意", "gesture_id": "wave_hands", "duration_sec": 0.8,
             "static_text": "欢迎光临嘉兴南湖雷迪森酒店！"},
            {"type": "dance", "label": "活力独舞", "gesture_id": "solo_dance_01", "duration_sec": 1.2,
             "static_text": "愿您在南湖畔度过一段轻松愉快的时光！"},
        ],
    },
    {
        "program_id": "prog_lobby_bilingual_welcome",
        "name": "初见南湖 · 中英双语大堂迎宾",
        "theme": "lobby_activity",
        "description": "无肢体动作的中英双语短场，适合到店高峰：双语问候、入住指引与温馨收尾",
        "items": [
            {"type": "head_screen", "label": "欢迎横幅主题屏", "asset_id": "hotel_banner_welcome", "duration_sec": 0.5},
            {"type": "speech", "label": "中文迎宾问候", "text": "欢迎光临嘉兴南湖雷迪森酒店，一路辛苦了！", "duration_sec": 1.0},
            {"type": "speech", "label": "英文欢迎辞", "text": "Welcome to Radisson Nanhu. Our front desk team is here to help you check in.", "lang": "en", "duration_sec": 1.0},
            {"type": "speech", "label": "入住与寄存指引", "text": "办理入住或寄存行李，请前往一楼前台，也可以在自助入住机快速办理。", "duration_sec": 1.0},
            {"type": "expression", "label": "微笑送别", "expression_id": "smile", "duration_sec": 1.0},
        ],
    },
]


class Database:
    """Thread-safe SQLite store shared by every V2 subsystem."""

    def __init__(self, path: Path | str, *, seed_rooms: list[tuple[str, int, str, str, str]] | None = None,
                 seed_pms: bool = True) -> None:
        self.path = Path(path)
        self._seed_rooms = (SEED_ROOMS if seed_rooms is None else seed_rooms) if seed_pms else []
        self._seed_inventory = SEED_INVENTORY if seed_pms else []
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._closed = False
        self._tx_depth = 0

    def open(self) -> None:
        with self._lock:
            if self._conn is not None:
                return
            if str(self.path) != ":memory:":
                self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), check_same_thread=False)
            try:
                conn.row_factory = sqlite3.Row
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA foreign_keys=ON")
                conn.execute("PRAGMA busy_timeout=5000")
                self._conn = conn
                self._init_schema()
                self._closed = False
            except BaseException:
                self._conn = None
                conn.close()
                raise

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def _require(self) -> sqlite3.Connection:
        if self._conn is None:
            if self._closed:
                raise RuntimeError("Database is closed; call open() explicitly to reopen it")
            self.open()
        assert self._conn is not None
        return self._conn

    @contextmanager
    def synchronized(self) -> Iterator[None]:
        """Keep a companion in-memory view protected through commit and rollback."""
        with self._lock:
            yield

    @contextmanager
    def transaction(self, *, immediate: bool = False) -> Iterator[sqlite3.Connection]:
        """One snapshot from the first SELECT, with independent rollback for nested operations."""
        with self._lock:
            conn = self._require()
            # sqlite3's implicit transaction starts on the first write. A mutex
            # alone cannot keep two SELECTs consistent across WAL connections.
            savepoint = f"nested_{self._tx_depth}" if self._tx_depth else None
            if savepoint:
                conn.execute(f"SAVEPOINT {savepoint}")
            else:
                conn.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
            self._tx_depth += 1
            try:
                yield conn
                if savepoint:
                    conn.execute(f"RELEASE {savepoint}")
                else:
                    conn.commit()
            except BaseException:
                if savepoint and conn.in_transaction:
                    conn.execute(f"ROLLBACK TO {savepoint}")
                    conn.execute(f"RELEASE {savepoint}")
                else:
                    conn.rollback()
                raise
            finally:
                self._tx_depth -= 1

    def _init_schema(self) -> None:
        conn = self._require()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS robot_catalog_snapshot (
                mode TEXT PRIMARY KEY,
                snapshot TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                category TEXT NOT NULL,
                name TEXT NOT NULL,
                payload_json TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS dialogue_turns (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                session_id TEXT NOT NULL,
                lang TEXT NOT NULL,
                channel TEXT NOT NULL,
                user_text TEXT NOT NULL,
                normalized_text TEXT NOT NULL,
                intent TEXT NOT NULL,
                tool_calls_json TEXT NOT NULL,
                reply_text TEXT NOT NULL,
                elapsed_ms REAL NOT NULL,
                cached_tokens INTEGER
            );

            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                level TEXT NOT NULL,
                code TEXT NOT NULL,
                message TEXT NOT NULL,
                acknowledged INTEGER NOT NULL DEFAULT 0,
                acknowledged_at TEXT,
                resolved INTEGER NOT NULL DEFAULT 0,
                resolution_code TEXT,
                resolved_at TEXT
            );

            CREATE TABLE IF NOT EXISTS floor_whitelist (
                role TEXT PRIMARY KEY,
                floors_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS map_waypoints (
                map_id TEXT NOT NULL,
                id TEXT NOT NULL,
                source TEXT NOT NULL,
                poi_id TEXT NOT NULL DEFAULT '',
                name TEXT NOT NULL,
                x REAL NOT NULL,
                y REAL NOT NULL,
                yaw REAL NOT NULL DEFAULT 0.0,
                category TEXT NOT NULL DEFAULT 'custom',
                note TEXT NOT NULL DEFAULT '',
                arrival_json TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                deleted INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (map_id, id)
            );

            CREATE TABLE IF NOT EXISTS map_zones (
                map_id TEXT NOT NULL,
                id TEXT NOT NULL,
                source TEXT NOT NULL,
                name TEXT NOT NULL,
                zone_type TEXT NOT NULL,
                points_json TEXT NOT NULL,
                enabled INTEGER NOT NULL DEFAULT 1,
                deleted INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (map_id, id)
            );

            CREATE TABLE IF NOT EXISTS pms_bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                booking_ref TEXT UNIQUE NOT NULL,
                guest_label TEXT NOT NULL,
                room_no TEXT NOT NULL,
                status TEXT NOT NULL,
                check_in TEXT,
                check_out TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pms_rooms (
                room_no TEXT PRIMARY KEY,
                floor INTEGER NOT NULL,
                room_type TEXT NOT NULL,
                label TEXT NOT NULL,
                status TEXT NOT NULL,
                guest_label TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pms_inventory (
                item TEXT PRIMARY KEY,
                label_zh TEXT NOT NULL,
                unit TEXT NOT NULL,
                stock INTEGER NOT NULL,
                safety INTEGER NOT NULL,
                daily_bias INTEGER NOT NULL DEFAULT 0,
                par_level INTEGER NOT NULL DEFAULT 0,
                reorder_point INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS pms_room_bookings ON pms_bookings (room_no, status);
            CREATE TABLE IF NOT EXISTS pms_daily_usage (
                source_mode TEXT NOT NULL,
                day TEXT NOT NULL,
                item TEXT NOT NULL,
                planned INTEGER NOT NULL,
                issued INTEGER NOT NULL,
                excluded INTEGER NOT NULL DEFAULT 0,
                sealed INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (source_mode, day, item)
            );
            CREATE INDEX IF NOT EXISTS pms_unsealed_usage ON pms_daily_usage(source_mode, day) WHERE sealed=0;
            CREATE TABLE IF NOT EXISTS pms_forecast_history (
                source_mode TEXT NOT NULL,
                day TEXT NOT NULL,
                item TEXT NOT NULL REFERENCES pms_inventory(item),
                baseline INTEGER NOT NULL,
                calibrated INTEGER,
                stage TEXT NOT NULL CHECK (stage IN ('ready','warming','disabled')),
                PRIMARY KEY (source_mode, day, item)
            );
            CREATE TABLE IF NOT EXISTS pms_purchases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_mode TEXT NOT NULL,
                item TEXT NOT NULL REFERENCES pms_inventory(item),
                quantity INTEGER NOT NULL CHECK (quantity > 0),
                received INTEGER NOT NULL DEFAULT 0 CHECK (received BETWEEN 0 AND quantity),
                eta TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('open','received','cancelled')),
                revision INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS pms_purchase_status ON pms_purchases(source_mode, status, item, eta);
            CREATE TABLE IF NOT EXISTS pms_inventory_moves (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                item TEXT NOT NULL,
                operation TEXT NOT NULL,
                stock_before INTEGER NOT NULL,
                stock_after INTEGER NOT NULL,
                safety_before INTEGER NOT NULL,
                safety_after INTEGER NOT NULL,
                bias_before INTEGER NOT NULL,
                bias_after INTEGER NOT NULL
            );
            CREATE INDEX IF NOT EXISTS pms_item_moves ON pms_inventory_moves(item, ts, id);
            CREATE TABLE IF NOT EXISTS pms_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_mode TEXT NOT NULL,
                idempotency_key TEXT UNIQUE NOT NULL,
                task_type TEXT NOT NULL,
                room_no TEXT NOT NULL DEFAULT '',
                booking_id INTEGER,
                item TEXT NOT NULL DEFAULT '',
                priority TEXT NOT NULL DEFAULT 'normal',
                status TEXT NOT NULL DEFAULT 'pending',
                assignee_type TEXT NOT NULL DEFAULT 'housekeeping',
                active_key TEXT,
                title TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '',
                payload_json TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                completed_at TEXT
            );
            CREATE INDEX IF NOT EXISTS pms_tasks_status_idx ON pms_tasks (source_mode, status, task_type);
            CREATE TABLE IF NOT EXISTS pms_checkout_deductions (
                deduction_key TEXT PRIMARY KEY,
                source_mode TEXT NOT NULL,
                booking_id INTEGER,
                room_no TEXT NOT NULL,
                room_type TEXT NOT NULL,
                ts TEXT NOT NULL,
                items_json TEXT NOT NULL,
                pending_json TEXT NOT NULL DEFAULT '{}',
                cleared_on TEXT
            );
            CREATE TABLE IF NOT EXISTS pms_sync_state (
                source_mode TEXT PRIMARY KEY,
                snapshot_json TEXT NOT NULL,
                synced_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS programs (
                program_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                theme TEXT NOT NULL,
                description TEXT NOT NULL,
                items_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS program_migrations (
                name TEXT PRIMARY KEY, applied_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS program_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT NOT NULL,
                program_id TEXT NOT NULL,
                name TEXT NOT NULL,
                status TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT ''
            );

            CREATE TABLE IF NOT EXISTS checkin_sessions (
                session_id TEXT PRIMARY KEY,
                guest_label TEXT NOT NULL,
                lang TEXT NOT NULL,
                step TEXT NOT NULL,
                status TEXT NOT NULL,
                retries INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS program_schedules (
                schedule_id TEXT PRIMARY KEY,
                program_id TEXT NOT NULL,
                schedule_type TEXT NOT NULL,
                run_at TEXT,
                cron_expr TEXT,
                enabled INTEGER NOT NULL DEFAULT 1,
                last_fired_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pms_ops_rules (
                source_mode TEXT PRIMARY KEY,
                config_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );
            """
        )
        self._init_checkin_settings()
        ts = now_iso()
        legacy_deductions = "cleared_on" not in {r["name"] for r in conn.execute("PRAGMA table_info(pms_checkout_deductions)")}
        pre_inventory_cols = {row["name"] for row in conn.execute("PRAGMA table_info(pms_inventory)")}
        # Existing V2 installations keep all edited timelines and historical runs.
        for table, additions in {
            "pms_inventory": {
                "revision": "INTEGER NOT NULL DEFAULT 0",
                "active": "INTEGER NOT NULL DEFAULT 1",
                "stayover": "INTEGER",
                "checkout_turnover": "INTEGER",
                "pre_arrival": "INTEGER",
                "par_level": "INTEGER NOT NULL DEFAULT 0",
                "reorder_point": "INTEGER NOT NULL DEFAULT 0",
                "ewma_enabled": "INTEGER NOT NULL DEFAULT 1",
                "ewma_factor": "REAL NOT NULL DEFAULT 1",
                "ewma_samples": "INTEGER NOT NULL DEFAULT 0",
                "ewma_last_day": "TEXT",
            },
            "pms_inventory_moves": {"purchase_id": "INTEGER"},
            "map_waypoints": {"arrival_json": "TEXT"},
            "checkin_sessions": {
                "version": "INTEGER NOT NULL DEFAULT 1",
                "privacy_hold": "INTEGER NOT NULL DEFAULT 0",
                "stop_unconfirmed": "INTEGER NOT NULL DEFAULT 0",
                "help_reason": "TEXT",
                "alert_id": "INTEGER",
                "task_id": "INTEGER",
                "task_status": "TEXT",
            },
            "pms_tasks": {
                "active_key": "TEXT",
                "origin": "TEXT NOT NULL DEFAULT 'auto'",
                "is_exception": "INTEGER NOT NULL DEFAULT 0",
            },
            "pms_checkout_deductions": {"pending_json": "TEXT NOT NULL DEFAULT '{}'", "cleared_on": "TEXT"},
            "pms_bookings": {"arrived_on": "TEXT", "departed_on": "TEXT", "guest_count": "INTEGER"},
            "programs": {
                "revision": "INTEGER NOT NULL DEFAULT 1",
                "is_template": "INTEGER NOT NULL DEFAULT 0",
                "review_state": "TEXT NOT NULL DEFAULT 'manual'",
                "archived": "INTEGER NOT NULL DEFAULT 0",
            },
            "program_runs": {
                "steps_json": "TEXT NOT NULL DEFAULT '[]'",
                "ended_at": "TEXT",
                "schedule_id": "TEXT",
            },
            "program_schedules": {
                "next_run_at": "TEXT",
                "last_status": "TEXT",
                "last_detail": "TEXT",
                "fallback_static": "INTEGER NOT NULL DEFAULT 0",
                "busy_wait_sec": "INTEGER NOT NULL DEFAULT 120",
                "buffer_sec": "INTEGER NOT NULL DEFAULT 0",
            },
        }.items():
            columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
            for column, ddl in additions.items():
                if column not in columns:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS pms_active_task ON pms_tasks(source_mode, active_key) "
                     "WHERE active_key IS NOT NULL")
        conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS checkin_alert ON checkin_sessions(alert_id) "
                     "WHERE alert_id IS NOT NULL")
        conn.execute("CREATE INDEX IF NOT EXISTS pms_deduction_cycle ON pms_checkout_deductions(source_mode, cleared_on)")
        if legacy_deductions:
            # Earlier ledgers only recorded the requested BOM. Do not replay historical issues.
            conn.execute("UPDATE pms_checkout_deductions SET cleared_on=substr(ts,1,10) "
                         "WHERE room_no NOT IN (SELECT room_no FROM pms_rooms WHERE status='dirty') "
                         "OR rowid NOT IN (SELECT max(rowid) FROM pms_checkout_deductions GROUP BY source_mode, room_no)")
        interrupted = conn.execute(
            "UPDATE program_runs SET status='interrupted', ended_at=?, detail='服务重启，未自动恢复演出' "
            "WHERE status='running'", (ts,),
        ).rowcount
        claimed = conn.execute(
            "UPDATE program_schedules SET last_status='missed', last_detail='开场时服务重启，未自动补播' "
            "WHERE last_status='claimed'",
        ).rowcount
        # Idempotent schema migration for pre-Wave-2 SQLite files.
        alert_cols = {row["name"] for row in conn.execute("PRAGMA table_info(alerts)").fetchall()}
        for col_name, col_ddl in (
            ("acknowledged", "INTEGER NOT NULL DEFAULT 0"),
            ("acknowledged_at", "TEXT"),
            ("resolution_code", "TEXT"),
            ("resolved_at", "TEXT"),
        ):
            if col_name not in alert_cols:
                conn.execute(f"ALTER TABLE alerts ADD COLUMN {col_name} {col_ddl}")
        for count, code, message in (
            (interrupted, "PROGRAM_INTERRUPTED", "场演出因重启中断，请现场确认机器人状态"),
            (claimed, "SCHEDULE_MISSED", "场排期在启动时中断，未自动补播，请核对演出记录"),
        ):
            if count:
                conn.execute("INSERT INTO alerts (ts, level, code, message) VALUES (?, 'WARN', ?, ?)",
                             (ts, code, f"{count} {message}"))

        conn.execute(
            "INSERT OR IGNORE INTO floor_whitelist (role, floors_json, updated_at) VALUES (?, ?, ?)",
            ("guest", json.dumps(["1F"]), ts),
        )
        conn.execute(
            "INSERT OR IGNORE INTO floor_whitelist (role, floors_json, updated_at) VALUES (?, ?, ?)",
            ("staff", json.dumps(["1F", "2F", "12F", "13F", "14F", "18F"]), ts),
        )
        for room_no, floor, room_type, label, status in self._seed_rooms:
            conn.execute(
                "INSERT OR IGNORE INTO pms_rooms (room_no, floor, room_type, label, status, guest_label, updated_at) "
                "VALUES (?, ?, ?, ?, ?, '', ?)",
                (room_no, floor, room_type, label, status, ts),
            )
        for item, label_zh, unit, stock, safety, daily_bias, par_level, reorder_point in self._seed_inventory:
            if not self._seed_rooms:  # External room data uses a separate, uninitialised local stock ledger.
                stock = safety = daily_bias = par_level = reorder_point = 0
            conn.execute(
                "INSERT OR IGNORE INTO pms_inventory (item, label_zh, unit, stock, safety, daily_bias, par_level, reorder_point) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (item, label_zh, unit, stock, safety, daily_bias, par_level, reorder_point),
            )
            if "par_level" not in pre_inventory_cols and self._seed_rooms:
                conn.execute(
                    "UPDATE pms_inventory SET par_level=?, reorder_point=? WHERE item=?",
                    (par_level, reorder_point, item),
                )
        # Older installations accepted free text. Do not expose old labels on the public dashboard.
        for table in ("pms_bookings", "pms_rooms", "checkin_sessions"):
            for row in conn.execute(f"SELECT rowid AS rid, guest_label FROM {table} WHERE guest_label <> ''"):
                safe = sanitize_guest_label(row["guest_label"])
                if safe != row["guest_label"]:
                    conn.execute(f"UPDATE {table} SET guest_label=? WHERE rowid=?", (safe, row["rid"]))
        # Preserve explicit deletions as well as edits across application restarts.
        first_install = conn.execute(
            "INSERT OR IGNORE INTO program_migrations (name, applied_at) VALUES ('baseline-library', ?)", (ts,),
        ).rowcount
        for prog in SEED_PROGRAMS if first_install else ():
            conn.execute(
                "INSERT OR IGNORE INTO programs (program_id, name, theme, description, items_json, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    prog["program_id"],
                    prog["name"],
                    prog["theme"],
                    prog["description"],
                    json.dumps(prog["items"], ensure_ascii=False),
                    ts,
                ),
            )
        conn.execute(
            "UPDATE programs SET theme = 'lobby_activity' WHERE program_id = 'prog_lobby_solo_dance' AND theme = 'vip_ceremony'"
        )
        add_bilingual = conn.execute(
            "INSERT OR IGNORE INTO program_migrations (name, applied_at) VALUES ('seed-bilingual-welcome', ?)", (ts,),
        ).rowcount
        if add_bilingual:
            bilingual = next((p for p in SEED_PROGRAMS if p["program_id"] == "prog_lobby_bilingual_welcome"), None)
            if bilingual:
                conn.execute(
                    "INSERT OR IGNORE INTO programs (program_id, name, theme, description, items_json, updated_at, archived) "
                    "VALUES (?, ?, ?, ?, ?, ?, 0)",
                    (
                        bilingual["program_id"],
                        bilingual["name"],
                        bilingual["theme"],
                        bilingual["description"],
                        json.dumps(bilingual["items"], ensure_ascii=False),
                        ts,
                    ),
                )
        conn.commit()

    def ping(self) -> bool:
        with self._lock:
            row = self._require().execute("SELECT 1").fetchone()
            return bool(row and row[0] == 1)

    def record_event(
        self,
        category: str,
        name: str,
        payload: dict[str, Any] | None = None,
        *,
        ts: str | None = None,
    ) -> int:
        stamp = ts or now_iso()
        data = json.dumps(payload or {}, ensure_ascii=False)
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO events (ts, category, name, payload_json) VALUES (?, ?, ?, ?)",
                (stamp, category, name, data),
            )
            return int(cur.lastrowid)

    def list_events(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute(
                "SELECT id, ts, category, name, payload_json FROM events ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "ts": row["ts"],
                "category": row["category"],
                "name": row["name"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    def list_events_by_categories(self, categories: tuple[str, ...], limit: int = 2000) -> list[dict[str, Any]]:
        if not categories:
            return []
        placeholders = ",".join("?" for _ in categories)
        with self._lock:
            rows = self._require().execute(
                f"SELECT id, ts, category, name, payload_json FROM events "
                f"WHERE category IN ({placeholders}) ORDER BY id DESC LIMIT ?",
                (*categories, max(1, min(limit, 5000))),
            ).fetchall()
        return [
            {
                "id": row["id"],
                "ts": row["ts"],
                "category": row["category"],
                "name": row["name"],
                "payload": json.loads(row["payload_json"]),
            }
            for row in rows
        ]

    def record_dialogue_turn(
        self,
        *,
        session_id: str,
        lang: str,
        channel: str,
        user_text: str,
        normalized_text: str,
        intent: str,
        tool_calls: list[dict[str, Any]],
        reply_text: str,
        elapsed_ms: float,
        cached_tokens: int | None = None,
        ts: str | None = None,
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO dialogue_turns (
                    ts, session_id, lang, channel, user_text, normalized_text,
                    intent, tool_calls_json, reply_text, elapsed_ms, cached_tokens
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts or now_iso(),
                    session_id,
                    lang,
                    channel,
                    user_text,
                    normalized_text,
                    intent,
                    json.dumps(tool_calls, ensure_ascii=False),
                    reply_text,
                    round(float(elapsed_ms), 2),
                    cached_tokens,
                ),
            )
            return int(cur.lastrowid)

    def count_dialogue_turns(self) -> int:
        with self._lock:
            row = self._require().execute("SELECT COUNT(*) FROM dialogue_turns").fetchone()
        return int(row[0]) if row else 0

    def list_dialogue_turns(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute(
                "SELECT * FROM dialogue_turns ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 2000)),),
            ).fetchall()
        return [{**dict(row), "tool_calls": json.loads(row["tool_calls_json"])} for row in rows]

    @staticmethod
    def _alert_row(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["acknowledged"] = bool(d.get("acknowledged"))
        d["resolved"] = bool(d.get("resolved"))
        if "checkin_linked" in d:
            d["checkin_linked"] = bool(d["checkin_linked"])
        return d

    def record_alert(self, level: str, code: str, message: str, *, ts: str | None = None) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO alerts (ts, level, code, message, acknowledged, resolved) VALUES (?, ?, ?, ?, 0, 0)",
                (ts or now_iso(), level.upper(), code, message),
            )
            return int(cur.lastrowid)

    def get_alert(self, alert_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._require().execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        return self._alert_row(row) if row else None

    def ack_alert(self, alert_id: int) -> dict[str, Any] | None:
        ts = now_iso()
        with self.transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
            if row is None:
                return None
            if not row["acknowledged"]:
                conn.execute(
                    "UPDATE alerts SET acknowledged = 1, acknowledged_at = ? WHERE id = ?",
                    (ts, alert_id),
                )
            updated = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        return self._alert_row(updated) if updated else None

    def resolve_alert(self, alert_id: int, resolution_code: str = "handled_onsite") -> dict[str, Any] | None:
        ts = now_iso()
        with self.transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
            if row is None:
                return None
            ack_at = row["acknowledged_at"] or ts
            conn.execute(
                """
                UPDATE alerts
                SET acknowledged = 1,
                    acknowledged_at = ?,
                    resolved = 1,
                    resolution_code = ?,
                    resolved_at = ?
                WHERE id = ?
                """,
                (ack_at, resolution_code, ts, alert_id),
            )
            updated = conn.execute("SELECT * FROM alerts WHERE id = ?", (alert_id,)).fetchone()
        return self._alert_row(updated) if updated else None

    def count_unacked_alerts(self) -> int:
        with self._lock:
            row = self._require().execute(
                "SELECT COUNT(*) FROM alerts WHERE acknowledged = 0 AND resolved = 0"
            ).fetchone()
        return int(row[0]) if row else 0

    def list_alerts(
        self,
        *,
        only_open: bool = False,
        unacknowledged_only: bool = False,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if only_open:
            clauses.append("resolved = 0")
        if unacknowledged_only:
            clauses.append("acknowledged = 0 AND resolved = 0")
        sql = (
            "SELECT alerts.*, c.alert_id IS NOT NULL AS checkin_linked, c.task_id AS checkin_task_id "
            "FROM alerts LEFT JOIN checkin_sessions c ON c.alert_id=alerts.id AND c.status='handoff'"
        )
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY resolved ASC, acknowledged ASC, id DESC LIMIT ?"
        params.append(max(1, min(limit, 200)))
        with self._lock:
            rows = self._require().execute(sql, params).fetchall()
        return [self._alert_row(row) for row in rows]

    def get_floor_whitelist(self, role: str) -> list[str]:
        with self._lock:
            row = self._require().execute(
                "SELECT floors_json FROM floor_whitelist WHERE role = ?",
                (role,),
            ).fetchone()
        if not row:
            return ["1F"]
        floors = json.loads(row["floors_json"])
        return [str(f).upper() for f in floors] if isinstance(floors, list) else ["1F"]

    def set_floor_whitelist(self, role: str, floors: list[str]) -> list[str]:
        normalized = sorted({str(f).strip().upper() for f in floors if str(f).strip()})
        if "1F" not in normalized:
            normalized.insert(0, "1F")
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO floor_whitelist (role, floors_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(role) DO UPDATE SET floors_json=excluded.floors_json, updated_at=excluded.updated_at
                """,
                (role, json.dumps(normalized), now_iso()),
            )
        return normalized

    # --- PMS rooms / bookings / inventory ---

    def list_rooms(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute("SELECT * FROM pms_rooms ORDER BY floor, room_no").fetchall()
        return [dict(row) for row in rows]

    def get_room(self, room_no: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._require().execute("SELECT * FROM pms_rooms WHERE room_no = ?", (room_no,)).fetchone()
        return dict(row) if row else None

    def update_room_status(self, room_no: str, status: str, guest_label: str = "") -> dict[str, Any] | None:
        ts = now_iso()
        safe_label = sanitize_optional_guest_label(guest_label)
        with self.transaction() as conn:
            cur = conn.execute(
                "UPDATE pms_rooms SET status = ?, guest_label = ?, updated_at = ? WHERE room_no = ?",
                (status, safe_label, ts, room_no),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM pms_rooms WHERE room_no = ?", (room_no,)).fetchone()
        return dict(row) if row else None

    def list_inventory(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute("SELECT * FROM pms_inventory ORDER BY rowid").fetchall()
        return [dict(row) for row in rows]

    def inventory_moves(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute(
                "SELECT * FROM pms_inventory_moves ORDER BY id DESC LIMIT ?", (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def pms_snapshot(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Keep all active stays, even when newer closed records exceed the history window."""
        with self.transaction() as conn:
            rooms = self.list_rooms()
            rows = conn.execute(
                f"SELECT {BOOKING_COLUMNS} FROM pms_bookings WHERE status IN ('reserved','checked_in') OR id IN "
                "(SELECT id FROM pms_bookings ORDER BY id DESC LIMIT 500) ORDER BY id DESC"
            ).fetchall()
        return rooms, [dict(row) for row in rows]

    def create_booking(
        self,
        *,
        booking_ref: str,
        guest_label: str,
        room_no: str,
        status: str = "reserved",
        check_in: str | None = None,
        check_out: str | None = None,
        guest_count: int | None = None,
    ) -> dict[str, Any]:
        ts = now_iso()
        safe_label = sanitize_guest_label(guest_label)
        with self.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO pms_bookings (
                    booking_ref, guest_label, room_no, status, check_in, check_out, created_at, guest_count
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (booking_ref, safe_label, room_no, status, check_in, check_out, ts, guest_count),
            )
            booking_id = int(cur.lastrowid)
        return {
            "id": booking_id,
            "booking_ref": booking_ref,
            "guest_label": safe_label,
            "room_no": room_no,
            "status": status,
            "check_in": check_in,
            "check_out": check_out,
            "guest_count": guest_count,
            "created_at": ts,
        }

    def get_booking(self, booking_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._require().execute(f"SELECT {BOOKING_COLUMNS} FROM pms_bookings WHERE id = ?", (booking_id,)).fetchone()
        return dict(row) if row else None

    def get_booking_by_ref(self, booking_ref: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._require().execute(
                f"SELECT {BOOKING_COLUMNS} FROM pms_bookings WHERE booking_ref = ?",
                (booking_ref,),
            ).fetchone()
        return dict(row) if row else None

    def update_booking_status(self, booking_id: int, status: str) -> dict[str, Any] | None:
        with self.transaction() as conn:
            cur = conn.execute("UPDATE pms_bookings SET status = ? WHERE id = ?", (status, booking_id))
            if cur.rowcount == 0:
                return None
            row = conn.execute(f"SELECT {BOOKING_COLUMNS} FROM pms_bookings WHERE id = ?", (booking_id,)).fetchone()
        return dict(row) if row else None

    def checkin_booking_atomic(self, booking_id: int) -> dict[str, Any]:
        """Atomically validate booking + room state and perform check-in."""
        ts = now_iso()
        with self.transaction(immediate=True) as conn:
            bk_row = conn.execute(f"SELECT {BOOKING_COLUMNS} FROM pms_bookings WHERE id = ?", (booking_id,)).fetchone()
            if bk_row is None:
                return {"ok": False, "error": "BOOKING_NOT_FOUND"}
            bk = dict(bk_row)
            if bk["status"] != "reserved":
                return {
                    "ok": False,
                    "error": "INVALID_BOOKING_STATE",
                    "detail": f"当前预订状态为 {bk['status']}，仅 reserved 状态可办理入住",
                }
            rm_row = conn.execute("SELECT * FROM pms_rooms WHERE room_no = ?", (bk["room_no"],)).fetchone()
            if rm_row is None:
                return {"ok": False, "error": "ROOM_NOT_FOUND", "detail": f"房间号不存在: {bk['room_no']}"}
            if rm_row["status"] == "occupied":
                return {
                    "ok": False,
                    "error": "ROOM_ALREADY_OCCUPIED",
                    "detail": f"房间 {bk['room_no']} 当前已在住，无法重复办理入住",
                }
            if rm_row["status"] != "vacant_clean":
                return {
                    "ok": False,
                    "error": "ROOM_NOT_READY",
                    "detail": f"房间 {bk['room_no']} 当前状态为 {rm_row['status']}，暂不可入住",
                }
            if conn.execute(
                "SELECT 1 FROM pms_bookings WHERE room_no=? AND status='checked_in'", (bk["room_no"],),
            ).fetchone():
                return {"ok": False, "error": "ROOM_ALREADY_OCCUPIED", "detail": "已有在住订单，请先核对房态"}
            conn.execute("UPDATE pms_bookings SET status = 'checked_in', arrived_on=? WHERE id = ?", (ts[:10], booking_id))
            conn.execute(
                "UPDATE pms_rooms SET status = 'occupied', guest_label = ?, updated_at = ? WHERE room_no = ?",
                (bk["guest_label"], ts, bk["room_no"]),
            )
            updated_bk = conn.execute(f"SELECT {BOOKING_COLUMNS} FROM pms_bookings WHERE id = ?", (booking_id,)).fetchone()
            updated_rm = conn.execute("SELECT * FROM pms_rooms WHERE room_no = ?", (bk["room_no"],)).fetchone()
        return {
            "ok": True,
            "booking": dict(updated_bk),
            "room": dict(updated_rm),
        }

    def checkout_booking_atomic(self, booking_id: int) -> dict[str, Any]:
        """Atomically validate booking state and perform check-out."""
        ts = now_iso()
        with self.transaction(immediate=True) as conn:
            bk_row = conn.execute(f"SELECT {BOOKING_COLUMNS} FROM pms_bookings WHERE id = ?", (booking_id,)).fetchone()
            if bk_row is None:
                return {"ok": False, "error": "BOOKING_NOT_FOUND"}
            bk = dict(bk_row)
            if bk["status"] != "checked_in":
                return {
                    "ok": False,
                    "error": "INVALID_BOOKING_STATE",
                    "detail": f"当前预订状态为 {bk['status']}，仅 checked_in 状态可办理退房",
                }
            conn.execute("UPDATE pms_bookings SET status = 'checked_out', departed_on=? WHERE id = ?", (ts[:10], booking_id))
            # A legacy duplicate must never evict the other guest when one stay ends.
            remaining = conn.execute(
                "SELECT guest_label FROM pms_bookings WHERE room_no=? AND status='checked_in' ORDER BY id DESC LIMIT 1",
                (bk["room_no"],),
            ).fetchone()
            conn.execute(
                "UPDATE pms_rooms SET status = ?, guest_label = ?, updated_at = ? WHERE room_no = ?",
                ("occupied" if remaining else "dirty", remaining["guest_label"] if remaining else "", ts, bk["room_no"]),
            )
            updated_bk = conn.execute(f"SELECT {BOOKING_COLUMNS} FROM pms_bookings WHERE id = ?", (booking_id,)).fetchone()
            updated_rm = conn.execute("SELECT * FROM pms_rooms WHERE room_no = ?", (bk["room_no"],)).fetchone()
        return {
            "ok": True,
            "booking": dict(updated_bk),
            "room": dict(updated_rm) if updated_rm else None,
        }

    def list_bookings(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute(
                f"SELECT {BOOKING_COLUMNS} FROM pms_bookings ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [dict(row) for row in rows]

    def count_bookings(self) -> int:
        with self._lock:
            row = self._require().execute("SELECT COUNT(*) FROM pms_bookings").fetchone()
        return int(row[0]) if row else 0

    @staticmethod
    def _pms_task_row(row: sqlite3.Row) -> dict[str, Any]:
        raw = dict(row)
        # Whitelist public fields, including on databases from earlier deployments.
        data = {k: raw[k] for k in ("id", "source_mode", "idempotency_key", "task_type", "room_no", "booking_id",
                                   "item", "priority", "status", "assignee_type", "title", "detail", "created_at",
                                   "updated_at", "completed_at")}
        data["origin"] = str(raw.get("origin") or "auto")
        data["is_exception"] = bool(raw.get("is_exception") or 0)
        raw_payload = row["payload_json"]
        try:
            payload = json.loads(raw_payload)
        except (ValueError, TypeError):
            payload = {}
        data["payload"] = payload if isinstance(payload, dict) else {}
        return data

    def get_pms_ops_rules(self, source_mode: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._require().execute(
                "SELECT config_json FROM pms_ops_rules WHERE source_mode = ?",
                (source_mode,),
            ).fetchone()
        if row is None:
            return None
        try:
            parsed = json.loads(row["config_json"])
        except (ValueError, TypeError):
            return None
        return parsed if isinstance(parsed, dict) else None

    def save_pms_ops_rules(self, source_mode: str, config: dict[str, Any]) -> dict[str, Any]:
        ts = now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO pms_ops_rules (source_mode, config_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(source_mode) DO UPDATE SET
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                (source_mode, json.dumps(config, ensure_ascii=False), ts),
            )
        return config

    @staticmethod
    def _pms_task_filter_sql(
        source_mode: str,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_type: str | None = None,
        task_type: str | None = None,
        origin: str | None = None,
        q: str | None = None,
    ) -> tuple[str, list[Any]]:
        clauses = ["source_mode = ?"]
        params: list[Any] = [source_mode]
        if status == "open":
            clauses.append("status IN ('pending','dispatched','in_progress')")
        elif status == "done":
            clauses.append("status IN ('completed','cancelled')")
        elif status and status != "all":
            clauses.append("status = ?")
            params.append(status)
        if priority and priority != "all":
            clauses.append("priority = ?")
            params.append(priority)
        if assignee_type and assignee_type != "all":
            clauses.append("assignee_type = ?")
            params.append(assignee_type)
        if task_type and task_type != "all":
            clauses.append("task_type = ?")
            params.append(task_type)
        if origin and origin != "all":
            clauses.append("COALESCE(origin, 'auto') = ?")
            params.append(origin)
        clean_q = (q or "").strip()
        if clean_q:
            like = f"%{clean_q}%"
            clauses.append("(room_no LIKE ? OR title LIKE ? OR detail LIKE ? OR item LIKE ?)")
            params.extend((like, like, like, like))
        return " AND ".join(clauses), params

    def list_pms_tasks(
        self,
        source_mode: str,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_type: str | None = None,
        task_type: str | None = None,
        origin: str | None = None,
        q: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        where, params = self._pms_task_filter_sql(
            source_mode,
            status=status,
            priority=priority,
            assignee_type=assignee_type,
            task_type=task_type,
            origin=origin,
            q=q,
        )
        params.extend((max(1, min(limit, 500)), max(0, offset)))
        sql = (
            f"SELECT * FROM pms_tasks WHERE {where} "
            "ORDER BY CASE WHEN origin='checkin' AND status IN ('dispatched','in_progress') THEN 0 ELSE 1 END, "
            "CASE status WHEN 'pending' THEN 0 WHEN 'dispatched' THEN 1 WHEN 'in_progress' THEN 2 "
            "WHEN 'completed' THEN 3 ELSE 4 END, "
            "CASE priority WHEN 'urgent' THEN 0 WHEN 'high' THEN 1 WHEN 'normal' THEN 2 ELSE 3 END, "
            "id DESC LIMIT ? OFFSET ?"
        )
        with self._lock:
            rows = self._require().execute(sql, params).fetchall()
        return [self._pms_task_row(r) for r in rows]

    def count_pms_tasks(
        self,
        source_mode: str,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_type: str | None = None,
        task_type: str | None = None,
        origin: str | None = None,
        q: str | None = None,
    ) -> int:
        where, params = self._pms_task_filter_sql(
            source_mode,
            status=status,
            priority=priority,
            assignee_type=assignee_type,
            task_type=task_type,
            origin=origin,
            q=q,
        )
        with self._lock:
            row = self._require().execute(f"SELECT count(*) FROM pms_tasks WHERE {where}", params).fetchone()
        return int(row[0]) if row else 0

    def create_manual_pms_task(
        self,
        source_mode: str,
        *,
        title: str,
        detail: str = "",
        room_no: str = "",
        priority: str = "normal",
        assignee_type: str = "housekeeping",
        task_type: str = "custom",
        is_exception: bool = False,
    ) -> dict[str, Any]:
        ts = now_iso()
        uid = f"manual:{source_mode}:{uuid4().hex}"
        with self.transaction(immediate=True) as conn:
            cur = conn.execute(
                "INSERT INTO pms_tasks (source_mode, idempotency_key, active_key, task_type, room_no, booking_id, "
                "item, priority, status, assignee_type, title, detail, payload_json, origin, is_exception, "
                "created_at, updated_at) VALUES (?, ?, NULL, ?, ?, NULL, '', ?, 'dispatched', ?, ?, ?, '{}', 'manual', ?, ?, ?)",
                (
                    source_mode, uid, task_type, room_no, priority, assignee_type,
                    title, detail, int(bool(is_exception)), ts, ts,
                ),
            )
            row = conn.execute("SELECT * FROM pms_tasks WHERE id = ?", (cur.lastrowid,)).fetchone()
        assert row is not None
        return self._pms_task_row(row)

    def get_pms_task(self, source_mode: str, task_id: int) -> dict[str, Any] | None:
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM pms_tasks WHERE source_mode = ? AND id = ?",
                (source_mode, task_id),
            ).fetchone()
        return self._pms_task_row(row) if row else None

    def ensure_checkin_task(self, source_mode: str, session_id: str, detail: str) -> dict[str, Any]:
        """The same assistance request can be replayed across two ledger commits or a restart."""
        key = f"checkin:{session_id}"
        ts = now_iso()
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "INSERT INTO pms_tasks (source_mode,idempotency_key,task_type,priority,status,assignee_type,"
                "title,detail,payload_json,origin,is_exception,created_at,updated_at) "
                "VALUES (?,?,'checkin_help','urgent','dispatched','front_desk',?,?,?,'checkin',1,?,?) "
                "ON CONFLICT(idempotency_key) DO NOTHING",
                (source_mode, key, "一楼自助入住机 · 现场协助", detail,
                 json.dumps({"checkin_session": session_id}), ts, ts),
            )
            row = conn.execute("SELECT * FROM pms_tasks WHERE source_mode=? AND idempotency_key=?",
                               (source_mode, key)).fetchone()
            if row is None:
                row = conn.execute("SELECT * FROM pms_tasks WHERE idempotency_key=?", (key,)).fetchone()
        return self._pms_task_row(row)

    def pms_task_summary(self, source_mode: str) -> tuple[int, int, dict[str, dict[str, Any]]]:
        with self._lock:
            conn = self._require()
            totals = conn.execute(
                "SELECT count(*), count(CASE WHEN status IN ('pending','dispatched','in_progress') THEN 1 END) "
                "FROM pms_tasks WHERE source_mode=?", (source_mode,),
            ).fetchone()
            orders = conn.execute(
                "SELECT id, item, status FROM pms_tasks WHERE source_mode=? AND task_type='consumables_replenish' "
                "AND status IN ('pending','dispatched','in_progress')", (source_mode,),
            ).fetchall()
        return totals[0], totals[1], {r["item"]: dict(r) for r in orders}

    def checkout_allocations(self, source_mode: str, day: str) -> tuple[dict[str, dict[str, int]], dict[str, int]]:
        """A dirty cycle survives midnight. Its issue also covers arrival on the day it is cleaned."""
        with self._lock:
            rows = self._require().execute(
                "SELECT room_no, cleared_on, items_json, pending_json FROM pms_checkout_deductions WHERE source_mode=? "
                "AND (cleared_on IS NULL OR cleared_on=? OR pending_json <> '{}') ORDER BY rowid", (source_mode, day),
            ).fetchall()
        covered: dict[str, dict[str, int]] = {}
        pending: dict[str, int] = {}
        for row in rows:
            outstanding = json.loads(row["pending_json"])
            if row["cleared_on"] in (None, day):
                covered[row["room_no"]] = {k: v + outstanding.get(k, 0)
                                           for k, v in json.loads(row["items_json"]).items()}
            for item, quantity in outstanding.items():
                pending[item] = pending.get(item, 0) + quantity
        return covered, pending

    # --- Programs ---

    @staticmethod
    def _program_items(raw: str, *, context: str) -> list[dict[str, Any]]:
        try:
            items = json.loads(raw)
            if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
                raise ValueError("invalid stored program step array")
            return items
        except (ValueError, TypeError, RecursionError):
            # Keep the original bytes intact for repair and isolate the malformed row.
            logger.exception("program_json_invalid context=%s", context)
            return []

    def list_programs(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute("SELECT * FROM programs ORDER BY updated_at, program_id").fetchall()
        return [{**dict(row), "items": self._program_items(row["items_json"], context="library")} for row in rows]

    def get_program(self, program_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._require().execute("SELECT * FROM programs WHERE program_id = ?", (program_id,)).fetchone()
        return {**dict(row), "items": self._program_items(row["items_json"], context="program")} if row else None

    def upsert_program(
        self,
        *,
        program_id: str,
        name: str,
        theme: str,
        description: str,
        items: list[dict[str, Any]],
        is_template: bool = False,
        review_state: str = "manual",
    ) -> dict[str, Any]:
        ts = now_iso()
        items_json = json.dumps(items, ensure_ascii=False)
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO programs (program_id, name, theme, description, items_json, updated_at, is_template, review_state)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(program_id) DO UPDATE SET
                    name=excluded.name, theme=excluded.theme, description=excluded.description,
                    items_json=excluded.items_json, updated_at=excluded.updated_at,
                    is_template=excluded.is_template, review_state=excluded.review_state,
                    revision=programs.revision + 1
                """,
                (program_id, name, theme, description, items_json, ts, int(is_template), review_state),
            )
            record = self.get_program(program_id)
            assert record is not None
            return record

    def delete_program(self, program_id: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM programs WHERE program_id = ?", (program_id,))
        return cur.rowcount > 0

    def set_program_archived(self, program_id: str, archived: bool) -> dict[str, Any] | None:
        ts = now_iso()
        with self.transaction() as conn:
            cur = conn.execute(
                "UPDATE programs SET archived = ?, revision = revision + 1, updated_at = ? WHERE program_id = ?",
                (int(archived), ts, program_id),
            )
            if cur.rowcount == 0:
                return None
            return self.get_program(program_id)

    def restore_seed_programs(self) -> int:
        """Restore missing or archived curated demo programs without touching active ones."""
        ts = now_iso()
        restored = 0
        with self.transaction(immediate=True) as conn:
            for prog in SEED_PROGRAMS:
                row = conn.execute(
                    "SELECT archived FROM programs WHERE program_id = ?", (prog["program_id"],),
                ).fetchone()
                if row is None:
                    conn.execute(
                        "INSERT INTO programs (program_id, name, theme, description, items_json, updated_at, is_template, review_state, archived) "
                        "VALUES (?, ?, ?, ?, ?, ?, 0, 'manual', 0)",
                        (
                            prog["program_id"],
                            prog["name"],
                            prog["theme"],
                            prog["description"],
                            json.dumps(prog["items"], ensure_ascii=False),
                            ts,
                        ),
                    )
                    restored += 1
                elif int(row["archived"] or 0):
                    conn.execute(
                        "UPDATE programs SET archived = 0, revision = revision + 1, updated_at = ? WHERE program_id = ?",
                        (ts, prog["program_id"]),
                    )
                    restored += 1
        return restored

    def record_program_run(
        self,
        program_id: str,
        name: str,
        status: str,
        detail: str = "",
        *,
        ts: str | None = None,
        schedule_id: str | None = None,
    ) -> int:
        with self.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO program_runs (ts, program_id, name, status, detail, schedule_id) VALUES (?, ?, ?, ?, ?, ?)",
                (ts or now_iso(), program_id, name, status, detail, schedule_id),
            )
            return int(cur.lastrowid)

    def update_program_run(
        self, run_id: int, steps: list[dict[str, Any]], status: str = "running", detail: str = "",
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE program_runs SET steps_json=?, status=?, detail=?, ended_at=? WHERE id=?",
                (json.dumps(steps, ensure_ascii=False), status, detail, None if status == "running" else now_iso(), run_id),
            )

    def list_program_runs(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute(
                "SELECT * FROM program_runs ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
        result = [dict(row) for row in rows]
        for run in result:
            run["steps"] = self._program_items(run.pop("steps_json"), context="history")
        return result

    # --- Check-in companion sessions ---

    def _init_checkin_settings(self) -> None:
        """SQLite needs a table rebuild to lower the old 20-second CHECK constraint."""
        with self.transaction(immediate=True) as conn:
            old = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='checkin_settings'").fetchone()
            migrate = old and "quick_sec between 20 and 60" in " ".join(old["sql"].lower().split())
            if migrate:
                conn.execute("ALTER TABLE checkin_settings RENAME TO checkin_settings_legacy")
            conn.execute("""
                CREATE TABLE IF NOT EXISTS checkin_settings (
                    id INTEGER PRIMARY KEY CHECK (id=1),
                    default_mode TEXT NOT NULL CHECK (default_mode IN ('quick', 'assisted')),
                    quick_sec INTEGER NOT NULL CHECK (quick_sec BETWEEN 15 AND 60),
                    assisted_sec INTEGER NOT NULL CHECK (assisted_sec BETWEEN 45 AND 120 AND assisted_sec > quick_sec),
                    revision INTEGER NOT NULL
                )
            """)
            if migrate:
                conn.execute("INSERT INTO checkin_settings SELECT id,default_mode,quick_sec,assisted_sec,revision "
                             "FROM checkin_settings_legacy")
                # Even a deliberate save of the former defaults has a newer revision.
                conn.execute("UPDATE checkin_settings SET quick_sec=15,assisted_sec=60,revision=revision+1 "
                             "WHERE revision=1 AND default_mode='quick' AND quick_sec=30 AND assisted_sec=90")
                conn.execute("DROP TABLE checkin_settings_legacy")
            conn.execute("INSERT OR IGNORE INTO checkin_settings VALUES (1,'quick',15,60,1)")

    def checkin_settings(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._require().execute(
                "SELECT default_mode,quick_sec,assisted_sec,revision FROM checkin_settings WHERE id=1"
            ).fetchone())

    def update_checkin_settings(
        self, *, default_mode: str, quick_sec: int, assisted_sec: int, revision: int,
    ) -> dict[str, Any] | None:
        with self.transaction(immediate=True) as conn:
            changed = conn.execute(
                "UPDATE checkin_settings SET default_mode=?,quick_sec=?,assisted_sec=?,revision=revision+1 "
                "WHERE id=1 AND revision=?", (default_mode, quick_sec, assisted_sec, revision),
            ).rowcount
            return self.checkin_settings() if changed else None

    def checkin_attention(self) -> list[dict[str, Any]]:
        """Unclaimed requests, including delivery failures, independent of the alert history limit."""
        with self._lock:
            rows = self._require().execute(
                "SELECT c.alert_id,c.lang,c.help_reason,c.task_id,a.ts AS requested_at "
                "FROM checkin_sessions c JOIN alerts a ON a.id=c.alert_id "
                "WHERE c.status='handoff' AND (c.task_status IS NULL OR c.task_status='dispatched') "
                "ORDER BY c.alert_id"
            ).fetchall()
        return [dict(row) for row in rows]

    def upsert_checkin_session(
        self,
        *,
        session_id: str,
        guest_label: str,
        lang: str,
        step: str,
        status: str,
        retries: int = 0,
        privacy_hold: bool = False,
        stop_unconfirmed: bool = False,
        help_reason: str | None = None,
        alert_id: int | None = None,
    ) -> dict[str, Any]:
        ts = now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO checkin_sessions
                    (session_id,guest_label,lang,step,status,retries,updated_at,privacy_hold,stop_unconfirmed,help_reason,alert_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id) DO UPDATE SET
                    step=excluded.step, lang=excluded.lang, status=excluded.status, retries=excluded.retries,
                    updated_at=excluded.updated_at, privacy_hold=excluded.privacy_hold, version=version+1,
                    stop_unconfirmed=excluded.stop_unconfirmed, help_reason=excluded.help_reason, alert_id=excluded.alert_id
                """,
                (session_id, sanitize_guest_label(guest_label), lang, step, status, retries, ts,
                 int(privacy_hold), int(privacy_hold and stop_unconfirmed), help_reason, alert_id),
            )
            return self.get_checkin_session(session_id)

    def recover_checkins(self) -> str | None:
        """Clean shutdown cancels sessions. An orphan may have lost its last privacy write."""
        with self.transaction(immediate=True) as conn:
            conn.execute(
                "UPDATE checkin_sessions SET status='cancelled', version=version+1, updated_at=?, "
                "privacy_hold=1 WHERE status='active'",
                (now_iso(),),
            )
            return self.pending_privacy_session()

    def pending_privacy_session(self) -> str | None:
        with self._lock:
            row = self._require().execute(
                "SELECT session_id FROM checkin_sessions WHERE privacy_hold=1 ORDER BY rowid DESC LIMIT 1"
            ).fetchone()
        return row[0] if row else None

    def release_checkin_privacy(self, session_id: str, version: int) -> bool:
        with self.transaction(immediate=True) as conn:
            return conn.execute(
                "UPDATE checkin_sessions SET privacy_hold=0, stop_unconfirmed=0, version=version+1, updated_at=? "
                "WHERE session_id=? AND version=? AND status!='active' AND privacy_hold=1",
                (now_iso(), session_id, version),
            ).rowcount == 1

    def checkin_alert_pending(self, alert_id: int) -> bool:
        with self._lock:
            return self._require().execute(
                "SELECT 1 FROM checkin_sessions WHERE alert_id=? AND status='handoff' "
                "AND (task_status IS NULL OR task_status NOT IN ('completed','cancelled'))",
                (alert_id,),
            ).fetchone() is not None

    def pending_checkin_requests(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute(
                "SELECT * FROM checkin_sessions WHERE status='handoff' AND help_reason IS NOT NULL "
                "AND (task_status IS NULL OR task_status NOT IN ('completed','cancelled'))"
            ).fetchall()
        return [dict(row) for row in rows]

    def sync_checkin_task(self, session_id: str, task: dict[str, Any]) -> bool:
        """Only an actual staff action can acknowledge or resolve the corresponding alert."""
        if (task.get("idempotency_key") != f"checkin:{session_id}" or task.get("origin") != "checkin"
                or task.get("task_type") != "checkin_help" or task.get("assignee_type") != "front_desk"
                or type(task.get("id")) is not int or task["id"] < 1
                or task.get("status") not in ("dispatched", "in_progress", "completed")):
            raise ValueError("Unexpected front desk ticket receipt")
        with self.transaction(immediate=True) as conn:
            sess = self.get_checkin_session(session_id)
            if not sess or sess["status"] != "handoff" or sess["task_status"] in ("completed", "cancelled"):
                return False
            same_ticket = sess["task_id"] == task["id"]
            if same_ticket and (sess["task_status"] == task["status"]
                                or sess["task_status"] == "in_progress" and task["status"] == "dispatched"):
                return False
            conn.execute("UPDATE checkin_sessions SET task_id=?,task_status=?,updated_at=? WHERE session_id=?",
                         (task["id"], task["status"], now_iso(), session_id))
            if not same_ticket and task["status"] == "dispatched" and sess["task_status"] == "in_progress":
                # A rebuilt ledger has no staff acceptance for its replacement ticket.
                conn.execute("UPDATE alerts SET acknowledged=0, acknowledged_at=NULL WHERE id=? AND resolved=0",
                             (sess["alert_id"],))
            elif task["status"] == "in_progress":
                self.ack_alert(sess["alert_id"])
            elif task["status"] == "completed":
                self.resolve_alert(sess["alert_id"], "guest_assisted")
            return True

    def get_checkin_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._require().execute(
                "SELECT * FROM checkin_sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return self._checkin_row(row) if row else None

    @staticmethod
    def _checkin_row(row: sqlite3.Row) -> dict[str, Any]:
        return {**dict(row), "privacy_hold": bool(row["privacy_hold"]), "stop_unconfirmed": bool(row["stop_unconfirmed"])}

    def list_checkin_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute(
                "SELECT * FROM checkin_sessions ORDER BY privacy_hold DESC, status='active' DESC, "
                "(status='handoff' AND help_reason IS NOT NULL AND COALESCE(task_status,'') NOT IN ('completed','cancelled')) DESC, "
                "updated_at DESC, rowid DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
        return [self._checkin_row(row) for row in rows]

    # --- Program schedules (one-shot & cron) ---

    def upsert_program_schedule(
        self,
        *,
        schedule_id: str,
        program_id: str,
        schedule_type: str,
        run_at: str | None = None,
        cron_expr: str | None = None,
        enabled: bool = True,
        last_fired_at: str | None = None,
        next_run_at: str | None = None,
        fallback_static: bool = False,
        busy_wait_sec: int = 120,
        buffer_sec: int = 0,
    ) -> dict[str, Any]:
        ts = now_iso()
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO program_schedules (
                    schedule_id, program_id, schedule_type, run_at, cron_expr, enabled, last_fired_at,
                    created_at, next_run_at, fallback_static, busy_wait_sec, buffer_sec
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(schedule_id) DO UPDATE SET
                    program_id=excluded.program_id,
                    schedule_type=excluded.schedule_type,
                    run_at=excluded.run_at,
                    cron_expr=excluded.cron_expr,
                    enabled=excluded.enabled,
                    last_fired_at=excluded.last_fired_at,
                    next_run_at=excluded.next_run_at,
                    fallback_static=excluded.fallback_static,
                    busy_wait_sec=excluded.busy_wait_sec,
                    buffer_sec=excluded.buffer_sec
                """,
                (
                    schedule_id, program_id, schedule_type, run_at, cron_expr,
                    int(bool(enabled)), last_fired_at, ts, next_run_at,
                    int(bool(fallback_static)), max(0, min(300, int(busy_wait_sec))),
                    max(0, min(1800, int(buffer_sec))),
                ),
            )
            row = conn.execute(
                "SELECT * FROM program_schedules WHERE schedule_id = ?",
                (schedule_id,),
            ).fetchone()
        return {
            **dict(row),
            "enabled": bool(row["enabled"]),
            "fallback_static": bool(row["fallback_static"]),
            "busy_wait_sec": int(row["busy_wait_sec"] or 0),
        }

    def update_program_schedule_settings(
        self,
        schedule_id: str,
        *,
        enabled: bool | None = None,
        next_run_at: str | None = None,
        update_next_run: bool = False,
        fallback_static: bool | None = None,
        busy_wait_sec: int | None = None,
    ) -> dict[str, Any] | None:
        sets: list[str] = []
        params: list[Any] = []
        if enabled is not None:
            sets.append("enabled=?")
            params.append(int(bool(enabled)))
        if update_next_run:
            sets.append("next_run_at=?")
            params.append(next_run_at)
        if fallback_static is not None:
            sets.append("fallback_static=?")
            params.append(int(bool(fallback_static)))
        if busy_wait_sec is not None:
            sets.append("busy_wait_sec=?")
            params.append(max(0, min(300, int(busy_wait_sec))))
        with self.transaction() as conn:
            if sets:
                params.append(schedule_id)
                cur = conn.execute(
                    f"UPDATE program_schedules SET {', '.join(sets)} WHERE schedule_id=?",
                    params,
                )
                if cur.rowcount == 0:
                    return None
            row = conn.execute(
                "SELECT * FROM program_schedules WHERE schedule_id = ?",
                (schedule_id,),
            ).fetchone()
        if row is None:
            return None
        return {
            **dict(row),
            "enabled": bool(row["enabled"]),
            "fallback_static": bool(row["fallback_static"]),
            "busy_wait_sec": int(row["busy_wait_sec"] or 0),
        }

    def list_program_schedules(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._require().execute(
                "SELECT * FROM program_schedules ORDER BY created_at DESC, schedule_id"
            ).fetchall()
        return [
            {
                **dict(row),
                "enabled": bool(row["enabled"]),
                "fallback_static": bool(row["fallback_static"]),
                "busy_wait_sec": int(row["busy_wait_sec"] or 0),
            }
            for row in rows
        ]

    def delete_program_schedule(self, schedule_id: str) -> bool:
        with self.transaction() as conn:
            cur = conn.execute("DELETE FROM program_schedules WHERE schedule_id = ?", (schedule_id,))
        return cur.rowcount > 0

    def initialize_program_due(self, schedule_id: str, due: str) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE program_schedules SET next_run_at=? WHERE schedule_id=? AND enabled=1 AND next_run_at IS NULL",
                (due, schedule_id),
            )

    def claim_schedule(self, row: dict[str, Any], fired_at: str, next_run_at: str | None) -> bool:
        """Atomically consume only the occurrence and settings inspected by this scheduler."""
        with self.transaction(immediate=True) as conn:
            return conn.execute(
                "UPDATE program_schedules SET last_fired_at=?, enabled=?, next_run_at=?, "
                "last_status='claimed', last_detail='' WHERE schedule_id=? AND enabled=1 "
                "AND program_id=? AND next_run_at IS ? AND last_fired_at IS ? AND schedule_type=? "
                "AND cron_expr IS ? AND run_at IS ? AND fallback_static=? AND busy_wait_sec=? AND buffer_sec=?",
                (fired_at, int(next_run_at is not None), next_run_at, row["schedule_id"], row["program_id"],
                 row["next_run_at"], row["last_fired_at"], row["schedule_type"], row["cron_expr"], row["run_at"],
                 int(row["fallback_static"]), row["busy_wait_sec"], row["buffer_sec"]),
            ).rowcount == 1

    def finish_schedule(self, schedule_id: str, fired_at: str, status: str, detail: str) -> None:
        """A late receipt cannot overwrite a newer occurrence or undo an operator's pause."""
        with self.transaction() as conn:
            conn.execute(
                "UPDATE program_schedules SET last_status=?, last_detail=? "
                "WHERE schedule_id=? AND last_fired_at=? AND last_status='claimed'",
                (status, detail, schedule_id, fired_at),
            )

    def mark_schedule_fired(
        self, schedule_id: str, fired_at: str, *, disable: bool = False, next_run_at: str | None = None,
        status: str = "started", detail: str = "",
    ) -> None:
        with self.transaction() as conn:
            conn.execute(
                "UPDATE program_schedules SET last_fired_at=?, enabled=?, next_run_at=?, last_status=?, "
                "last_detail=? WHERE schedule_id=?",
                (fired_at, int(not disable), next_run_at, status, detail, schedule_id),
            )

    def reset_pms_for_demo(self) -> None:
        """Clear the demo ledger before rebuilding stays and their work orders."""
        ts = now_iso()
        with self.transaction() as conn:
            for tbl in (
                "pms_bookings",
                "pms_inventory_moves",
                "pms_daily_usage",
                "pms_forecast_history",
                "pms_purchases",
                "pms_tasks",
                "pms_checkout_deductions",
                "pms_sync_state",
            ):
                conn.execute(f"DELETE FROM {tbl}")
            conn.execute("DELETE FROM pms_inventory WHERE stayover IS NOT NULL")
            conn.executemany(
                "UPDATE pms_inventory SET active=1, stock=?, safety=?, daily_bias=?, par_level=?, reorder_point=?, "
                "ewma_enabled=1, ewma_factor=1, ewma_samples=0, ewma_last_day=NULL, revision=revision+1 WHERE item=?",
                [(stock, safety, bias, par_level, reorder_point, item) for item, _, _, stock, safety, bias, par_level, reorder_point in SEED_INVENTORY],
            )
            conn.execute("UPDATE pms_rooms SET status = 'vacant_clean', guest_label = '', updated_at = ?", (ts,))

    def reset_showcase(self) -> None:
        """Restore mock robot activity without touching any legacy PMS tables."""
        ts = now_iso()
        with self.transaction() as conn:
            for tbl in ("events", "dialogue_turns", "alerts", "program_runs", "checkin_sessions"):
                conn.execute(f"DELETE FROM {tbl}")
            for prog in SEED_PROGRAMS:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO programs (program_id, name, theme, description, items_json, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        prog["program_id"],
                        prog["name"],
                        prog["theme"],
                        prog["description"],
                        json.dumps(prog["items"], ensure_ascii=False),
                        ts,
                    ),
                )

    # --- Map workspace overrides (isolated per map_id, never mutating robot map files) ---

    def list_map_waypoints(self, map_id: str) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._require()
            rows = conn.execute(
                "SELECT map_id, id, source, poi_id, name, x, y, yaw, category, note, arrival_json, enabled, deleted, updated_at "
                "FROM map_waypoints WHERE map_id = ? ORDER BY source ASC, id ASC",
                (str(map_id),),
            ).fetchall()
        return [
            {
                "map_id": r["map_id"],
                "id": r["id"],
                "source": r["source"],
                "poi_id": r["poi_id"],
                "name": r["name"],
                "x": float(r["x"]),
                "y": float(r["y"]),
                "yaw": float(r["yaw"]),
                "category": r["category"],
                "note": r["note"],
                "arrival": json.loads(r["arrival_json"]) if r["arrival_json"] else None,
                "enabled": bool(r["enabled"]),
                "deleted": bool(r["deleted"]),
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def get_map_waypoint(self, map_id: str, waypoint_id: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._require()
            r = conn.execute(
                "SELECT map_id, id, source, poi_id, name, x, y, yaw, category, note, arrival_json, enabled, deleted, updated_at "
                "FROM map_waypoints WHERE map_id = ? AND id = ?",
                (str(map_id), str(waypoint_id)),
            ).fetchone()
        if r is None:
            return None
        return {
            "map_id": r["map_id"],
            "id": r["id"],
            "source": r["source"],
            "poi_id": r["poi_id"],
            "name": r["name"],
            "x": float(r["x"]),
            "y": float(r["y"]),
            "yaw": float(r["yaw"]),
            "category": r["category"],
            "note": r["note"],
            "arrival": json.loads(r["arrival_json"]) if r["arrival_json"] else None,
            "enabled": bool(r["enabled"]),
            "deleted": bool(r["deleted"]),
            "updated_at": r["updated_at"],
        }

    def upsert_map_waypoint(self, map_id: str, data: dict[str, Any]) -> dict[str, Any]:
        ts = now_iso()
        record = {
            "map_id": str(map_id),
            "id": str(data["id"]),
            "source": str(data.get("source") or "custom"),
            "poi_id": str(data.get("poi_id") or ""),
            "name": str(data["name"]),
            "x": float(data["x"]),
            "y": float(data["y"]),
            "yaw": float(data.get("yaw", 0.0)),
            "category": str(data.get("category") or "custom"),
            "note": str(data.get("note") or ""),
            "arrival": data.get("arrival"),
            "enabled": bool(data.get("enabled", True)),
            "deleted": bool(data.get("deleted", False)),
            "updated_at": ts,
        }
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO map_waypoints (
                    map_id, id, source, poi_id, name, x, y, yaw, category, note, arrival_json, enabled, deleted, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(map_id, id) DO UPDATE SET
                    source=excluded.source,
                    poi_id=excluded.poi_id,
                    name=excluded.name,
                    x=excluded.x,
                    y=excluded.y,
                    yaw=excluded.yaw,
                    category=excluded.category,
                    note=excluded.note,
                    arrival_json=excluded.arrival_json,
                    enabled=excluded.enabled,
                    deleted=excluded.deleted,
                    updated_at=excluded.updated_at
                """,
                (
                    record["map_id"],
                    record["id"],
                    record["source"],
                    record["poi_id"],
                    record["name"],
                    record["x"],
                    record["y"],
                    record["yaw"],
                    record["category"],
                    record["note"],
                    json.dumps(record["arrival"], ensure_ascii=False) if record["arrival"] is not None else None,
                    int(record["enabled"]),
                    int(record["deleted"]),
                    record["updated_at"],
                ),
            )
        return record

    def list_map_zones(self, map_id: str) -> list[dict[str, Any]]:
        with self._lock:
            conn = self._require()
            rows = conn.execute(
                "SELECT map_id, id, source, name, zone_type, points_json, enabled, deleted, updated_at "
                "FROM map_zones WHERE map_id = ? ORDER BY source ASC, id ASC",
                (str(map_id),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                pts = json.loads(r["points_json"])
            except ValueError:
                pts = []
            out.append({
                "map_id": r["map_id"],
                "id": r["id"],
                "source": r["source"],
                "name": r["name"],
                "zone_type": r["zone_type"],
                "points": pts if isinstance(pts, list) else [],
                "enabled": bool(r["enabled"]),
                "deleted": bool(r["deleted"]),
                "updated_at": r["updated_at"],
            })
        return out

    def get_map_zone(self, map_id: str, zone_id: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._require()
            r = conn.execute(
                "SELECT map_id, id, source, name, zone_type, points_json, enabled, deleted, updated_at "
                "FROM map_zones WHERE map_id = ? AND id = ?",
                (str(map_id), str(zone_id)),
            ).fetchone()
        if r is None:
            return None
        try:
            pts = json.loads(r["points_json"])
        except ValueError:
            pts = []
        return {
            "map_id": r["map_id"],
            "id": r["id"],
            "source": r["source"],
            "name": r["name"],
            "zone_type": r["zone_type"],
            "points": pts if isinstance(pts, list) else [],
            "enabled": bool(r["enabled"]),
            "deleted": bool(r["deleted"]),
            "updated_at": r["updated_at"],
        }

    def upsert_map_zone(self, map_id: str, data: dict[str, Any]) -> dict[str, Any]:
        ts = now_iso()
        points = [{"x": float(p["x"]), "y": float(p["y"])} for p in (data.get("points") or [])]
        record = {
            "map_id": str(map_id),
            "id": str(data["id"]),
            "source": str(data.get("source") or "custom"),
            "name": str(data["name"]),
            "zone_type": str(data.get("zone_type") or "wall"),
            "points": points,
            "enabled": bool(data.get("enabled", True)),
            "deleted": bool(data.get("deleted", False)),
            "updated_at": ts,
        }
        with self.transaction() as conn:
            conn.execute(
                """
                INSERT INTO map_zones (
                    map_id, id, source, name, zone_type, points_json, enabled, deleted, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(map_id, id) DO UPDATE SET
                    source=excluded.source,
                    name=excluded.name,
                    zone_type=excluded.zone_type,
                    points_json=excluded.points_json,
                    enabled=excluded.enabled,
                    deleted=excluded.deleted,
                    updated_at=excluded.updated_at
                """,
                (
                    record["map_id"],
                    record["id"],
                    record["source"],
                    record["name"],
                    record["zone_type"],
                    json.dumps(record["points"], ensure_ascii=False),
                    int(record["enabled"]),
                    int(record["deleted"]),
                    record["updated_at"],
                ),
            )
        return record

    def reset_map_overrides(self, map_id: str) -> None:
        with self.transaction() as conn:
            conn.execute("DELETE FROM map_waypoints WHERE map_id = ?", (str(map_id),))
            conn.execute("DELETE FROM map_zones WHERE map_id = ?", (str(map_id),))
