"""Versioned hotel reference material. The web application only opens read-only connections."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import closing
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path

from hub.config import now_iso, now_shanghai


@dataclass(frozen=True)
class Entry:
    key: str
    kind: str
    title: str
    body: str
    source: str
    floor: int | None = None
    conditions: str = ""
    lang: str = "zh"
    audience: str = "both"
    expires: str | None = None


_SCHEMA = """
CREATE TABLE IF NOT EXISTS releases (
    version TEXT PRIMARY KEY, created_at TEXT NOT NULL, sources TEXT NOT NULL,
    reviewer TEXT, reviewed_at TEXT
);
CREATE TABLE IF NOT EXISTS entries (
    version TEXT NOT NULL REFERENCES releases(version),
    key TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL,
    source TEXT NOT NULL, floor INTEGER, conditions TEXT NOT NULL, lang TEXT NOT NULL,
    audience TEXT NOT NULL CHECK(audience IN ('desk', 'voice', 'both')), expires TEXT,
    PRIMARY KEY(version, key)
);
CREATE TABLE IF NOT EXISTS activations (
    id INTEGER PRIMARY KEY, version TEXT NOT NULL REFERENCES releases(version),
    activated_at TEXT NOT NULL, operator TEXT NOT NULL
);
"""


def stage(path: Path, entries: list[Entry], sources: dict[str, str]) -> str:
    if not entries or not sources:
        raise ValueError("资料或来源为空")
    for item in entries:
        if not all(isinstance(s, str) and s.strip() for s in (item.key, item.kind, item.title, item.body, item.source)):
            raise ValueError(f"资料字段缺失 {item.key}")
        if (item.floor is not None and type(item.floor) is not int) or not isinstance(item.conditions, str):
            raise ValueError(f"楼层或适用条件格式错误 {item.key}")
        if item.expires is not None and (not isinstance(item.expires, str)
                                        or date.fromisoformat(item.expires).isoformat() != item.expires):
            raise ValueError(f"有效期需使用 YYYY-MM-DD 格式 {item.key}")
    rows = [asdict(item) for item in entries]
    payload = json.dumps([sources, rows], sort_keys=True, ensure_ascii=False)
    version = hashlib.sha256(payload.encode()).hexdigest()[:16]
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as db, db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if tables - {"releases", "entries", "activations"}:
            raise ValueError("拒绝将资料导入其他业务库")
        db.executescript(_SCHEMA)
        created = db.execute("INSERT OR IGNORE INTO releases VALUES(?,?,?,NULL,NULL)",
                             (version, now_iso(), json.dumps(sources, ensure_ascii=False)))
        if created.rowcount:
            db.executemany(
                """INSERT INTO entries VALUES(:version,:key,:kind,:title,:body,:source,
                   :floor,:conditions,:lang,:audience,:expires)""",
                (dict(row, version=version) for row in rows),
            )
    return version


def activate(path: Path, version: str, operator: str, *, rollback: bool = False) -> None:
    if not operator.strip():
        raise ValueError("请注明审核或回退记录")
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=rw", uri=True)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        release = db.execute("SELECT reviewed_at FROM releases WHERE version=?", (version,)).fetchone()
        if not release or (rollback and not release[0]):
            raise ValueError("版本不存在或尚未审核，不能回退")
        timestamp = now_iso()
        if not release[0]:
            db.execute("UPDATE releases SET reviewer=?, reviewed_at=? WHERE version=?",
                       (operator, timestamp, version))
        db.execute("INSERT INTO activations(version, activated_at, operator) VALUES(?,?,?)",
                   (version, timestamp, operator))


def read_db(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def current_content(path: Path, *, voice: bool = False) -> dict:
    empty = {"version": None, "published_at": None, "items": []}
    if not path.is_file():
        return empty
    with closing(read_db(path)) as db:
        db.execute("BEGIN")
        active = db.execute(
            """SELECT version, activated_at FROM activations JOIN releases USING(version)
               WHERE reviewed_at IS NOT NULL ORDER BY id DESC LIMIT 1"""
        ).fetchone()
        if not active:
            return empty
        rows = db.execute(
            """SELECT kind, title, body, floor, source, conditions, lang FROM entries
               WHERE version=? AND audience IN (?, 'both') AND (expires IS NULL OR expires>=?)
               ORDER BY rowid""",
            (active["version"], "voice" if voice else "desk", now_shanghai().date().isoformat()),
        )
        return {"version": active["version"], "published_at": active["activated_at"],
                "items": [dict(row) for row in rows if voice or row["lang"] == "zh"]}
