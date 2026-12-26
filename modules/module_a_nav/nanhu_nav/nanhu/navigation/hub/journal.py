"""Single-device command receipts, pending events and local floor permissions."""

import json
import sqlite3
from hashlib import sha256

from ..agent import encode
from ..model import require
from .protocol import envelope, timestamp


def digest(kind, payload):
    raw = json.dumps([kind, payload], sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


class Journal:
    def __init__(self, path, device, simulation):
        self.device = device
        self.db = sqlite3.connect(path, timeout=.25)
        try:
            self.db.execute("PRAGMA locking_mode=EXCLUSIVE")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS identity (device TEXT PRIMARY KEY, simulation INTEGER);
                CREATE TABLE IF NOT EXISTS commands (
                    cmd TEXT PRIMARY KEY, digest TEXT, reason TEXT, task TEXT UNIQUE, last TEXT, active INTEGER);
                CREATE TABLE IF NOT EXISTS outbox (id INTEGER PRIMARY KEY, message TEXT UNIQUE);
                CREATE TABLE IF NOT EXISTS policy (id INTEGER PRIMARY KEY, data TEXT);
                CREATE TABLE IF NOT EXISTS stops (id INTEGER PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS escorts (task TEXT PRIMARY KEY, role TEXT, floor INTEGER, active INTEGER);
            """)
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.execute("INSERT OR IGNORE INTO identity VALUES (?,?)", (device, simulation))
                require(self.db.execute("SELECT * FROM identity").fetchall() == [(device, simulation)],
                        "不同设备或模式须使用独立 Hub 存档。")
                self.recover()
        except BaseException:
            self.db.close()
            raise

    def recover(self):
        for task, role, floor in self.db.execute("SELECT task,role,floor FROM escorts WHERE active=1").fetchall():
            self.escort_status(dict(task_id=task, role=role, target_floor=floor,
                                    phase="FAILED", detail="PROCESS_RESTARTED"))
        for cmd, raw in self.db.execute("SELECT cmd,last FROM commands WHERE active=1").fetchall():
            event = json.loads(raw)
            data = event["payload"]
            if event["type"] == "nav.status":
                data.update(status="FAILED", reason="PROCESS_RESTARTED")
            else:
                data.update(status="ABORTED", error="PROCESS_RESTARTED")
            self.emit(event["type"], data, cmd)

    def escort_allowed(self, task, role, floor):
        stored = self.db.execute("SELECT role,floor,active FROM escorts WHERE task=?", (task,)).fetchone()
        return stored is None or stored == (role, floor, 1)

    def escort_status(self, data):
        active = data["phase"] not in ("EXITING_RETURNING", "FAILED", "WHITELIST_BLOCKED")
        self.db.execute("INSERT INTO escorts VALUES (?,?,?,?) ON CONFLICT(task) DO UPDATE SET active=excluded.active",
                        (data["task_id"], data["role"], data["target_floor"], active))
        self.emit("elevator.status", data)

    def stopped(self):
        return self.db.execute("SELECT 1 FROM stops WHERE id=1").fetchone() is not None

    def latch(self):
        self.db.execute("INSERT OR IGNORE INTO stops VALUES (1)")

    def clear_latch(self):
        self.db.execute("DELETE FROM stops WHERE id=1")

    def sync(self, data):
        stored = self.policy()
        if stored:
            incoming, current = timestamp(data["updated_at"]), timestamp(stored["updated_at"])
            if incoming < current:
                return "STALE_WHITELIST"
            if incoming == current:
                # A lost receipt can cause the same policy to arrive with a new cmd_id.
                if all(data[key] == stored[key] for key in ("guest_floors", "staff_floors")):
                    return None
                return "WHITELIST_CONFLICT"
        document = {key: data[key] for key in ("guest_floors", "staff_floors", "updated_at")}
        self.db.execute("INSERT OR REPLACE INTO policy VALUES (1,?)", (encode(document),))
        return None

    def policy(self):
        row = self.db.execute("SELECT data FROM policy WHERE id=1").fetchone()
        return json.loads(row[0]) if row else {}

    def known_task(self, task):
        return self.db.execute("SELECT 1 FROM commands WHERE task=?", (task,)).fetchone() is not None

    def lookup(self, cmd):
        return self.db.execute("SELECT digest,reason,last,active FROM commands WHERE cmd=?", (cmd,)).fetchone()

    def record(self, cmd, signature, reason, task):
        self.db.execute("INSERT INTO commands VALUES (?,?,?,?,NULL,0)", (cmd, signature, reason, task))

    def queue(self, raw):
        self.db.execute("INSERT OR IGNORE INTO outbox (message) VALUES (?)", (raw,))

    def emit(self, kind, data, cmd=None, active=False):
        raw = encode(envelope(self.device, kind, data))
        if cmd:
            self.db.execute("UPDATE commands SET last=?,active=? WHERE cmd=?", (raw, active, cmd))
        self.queue(raw)

    def pending(self):
        entry = self.db.execute("SELECT message FROM outbox ORDER BY id LIMIT 1").fetchone()
        return json.loads(entry[0]) if entry else None

    def sent(self, event):
        with self.db:
            self.db.execute("DELETE FROM outbox WHERE message=?", (encode(event),))
