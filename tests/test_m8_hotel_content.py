"""Versioned reference data is isolated from PMS, Hub and the two speech knowledge bases."""

from contextlib import closing
from dataclasses import replace
import sqlite3

import pytest

from hub.config import now_shanghai
from modules.module_c_dashboard.backend.hotel_content import Entry, activate, current_content, read_db, stage


DEMO = Entry("room", "酒店设施", "测试厅", "仅限演练", "本机样例", 2)


def test_stage_is_repeatable_and_rollback_restores_reviewed_content(tmp_path):
    path = tmp_path / "content.sqlite3"
    assert current_content(path)["version"] is None and not path.exists()
    first = stage(path, [DEMO], {"fixture": "v1"})
    assert stage(path, [DEMO], {"fixture": "v1"}) == first
    assert not current_content(path)["items"]
    with pytest.raises(ValueError):
        activate(path, first, "test", rollback=True)
    with pytest.raises(ValueError):
        activate(path, first, "  ")
    activate(path, first, "offline")
    next_version = stage(path, [replace(DEMO, body="新版演练")], {"fixture": "v2"})
    assert current_content(path)["version"] == first
    activate(path, next_version, "next")
    assert current_content(path)["items"][0]["body"] == "新版演练"
    activate(path, first, "restored", rollback=True)
    assert current_content(path)["items"][0]["body"] == DEMO.body
    with closing(read_db(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM releases").fetchone()[0] == 2
        assert db.execute("SELECT reviewer FROM releases WHERE version=?", (first,)).fetchone()[0] == "offline"
        assert [r[0] for r in db.execute("SELECT operator FROM activations ORDER BY id")] == ["offline", "next", "restored"]
        with pytest.raises(sqlite3.OperationalError):
            db.execute("UPDATE entries SET floor=7")


def test_access_filters_exclude_expired_entries_and_keep_last_valid_day(tmp_path):
    path = tmp_path / "lookup.sqlite3"
    entries = [
        replace(DEMO, expires=now_shanghai().date().isoformat()),
        replace(DEMO, key="old", title="过期", expires="2001-02-03"),
        replace(DEMO, key="desk", title="前台", audience="desk"),
        replace(DEMO, key="voice", title="语音", audience="voice"),
        replace(DEMO, key="en", title="English", lang="en"),
    ]
    activate(path, stage(path, entries, {"fixture": "example"}), "offline")
    assert [r["title"] for r in current_content(path)["items"]] == ["测试厅", "前台"]
    assert [r["title"] for r in current_content(path, voice=True)["items"]] == ["测试厅", "语音", "English"]


def test_business_tables_and_incomplete_releases_are_never_changed(tmp_path):
    path = tmp_path / "business.sqlite3"
    with closing(sqlite3.connect(path)) as db:
        db.execute("CREATE TABLE business (id INTEGER)")
    with pytest.raises(ValueError, match="业务库"):
        stage(path, [DEMO], {"fixture": "v1"})
    with closing(read_db(path)) as db:
        assert [r[0] for r in db.execute("SELECT name FROM sqlite_master")] == ["business"]
    private = tmp_path / "content.sqlite3"
    with pytest.raises(sqlite3.IntegrityError):
        stage(private, [DEMO, DEMO], {"fixture": "bad"})
    with closing(read_db(private)) as db:
        assert not db.execute("SELECT * FROM releases").fetchall()
    for invalid in (replace(DEMO, source=" "), replace(DEMO, floor=True), replace(DEMO, expires="20260304")):
        with pytest.raises(ValueError):
            stage(private, [invalid], {"fixture": "bad"})
