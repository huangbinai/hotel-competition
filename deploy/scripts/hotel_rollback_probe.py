"""Isolated database rollback rehearsal. No database paths, builds or Git revisions from callers."""

from contextlib import closing
from datetime import datetime
import json
from pathlib import Path
import site
import sqlite3
import sys
import tempfile


def metric(key):
    return {"event_id": key, "timestamp": "2030-01-01T12:00:00+08:00",
            "payload": {"lang": "zh", "total_elapsed_ms": 1789}}


def metrics(db):
    with db.transaction() as conn:
        assert [tuple(row) for row in conn.execute("PRAGMA integrity_check")] == [("ok",)]
        assert not conn.execute("PRAGMA foreign_key_check").fetchall()
        return [tuple(row) for row in conn.execute(
            "SELECT event_id, wakeup_to_first_audio_ms, total_elapsed_ms FROM dialogue_metrics ORDER BY id")]


def copy_database(source, target):
    assert not target.exists()
    with closing(sqlite3.connect(target)) as dest:
        source.backup(dest)
        assert dest.execute("PRAGMA integrity_check").fetchall() == [("ok",)]


def exercise(root, journal):
    from baseline import config as old_clock, db as old
    from candidate import config as current_clock, db as current

    # Both writers see the same instant. Only the old writer drops the fractional seconds.
    instant = datetime.fromisoformat("2030-01-01T12:00:00.654321+08:00")
    old_clock.now_shanghai = current_clock.now_shanghai = lambda: instant
    active, snapshot, restored = (root / name for name in ("working.db", "snapshot.db", "restored.db"))
    with closing(old.HubDatabase(active)) as db:
        db.initialize([1])
        initial = db.get_floor_whitelist()
        assert initial["version"] == 1 and journal.sync(initial) is None
        assert db.insert_dialogue_metric({**metric("prior"), "payload": {
            "lang": "zh", "wakeup_to_first_audio_ms": 725, "total_elapsed_ms": 1789}})

    before = [("prior", 725, 1789), ("candidate", None, 1789)]
    with closing(current.HubDatabase(active)) as db:
        db.initialize()
        assert db.get_floor_whitelist() == initial
        changed = db.update_floor_whitelist([2], [1, 2])
        assert changed["version"] == 2 and journal.sync(changed) is None
        confirmed = db.mark_floor_whitelist_synced("candidate-ack", expected_version=2)
        assert confirmed["synced_to_robot"] and db.insert_dialogue_metric(metric("candidate"))
        assert metrics(db) == before
        with db.transaction() as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            copy_database(conn, snapshot)

    blockers = []
    with closing(old.HubDatabase(active)) as db:
        db.initialize()
        assert db.get_floor_whitelist() == confirmed and metrics(db) == before
        legacy = db.update_floor_whitelist([1], [1, 2])
        assert legacy["version"] == 3 and not legacy["synced_to_robot"]
        if legacy["last_sync_cmd_id"] is not None or legacy["last_synced_at"] is not None:
            blockers.append("previous_ack_retained")
        refusal = journal.sync(legacy)
        if refusal:
            blockers.append("policy_time_regressed")
        assert refusal == "STALE_WHITELIST" and journal.policy()["guest_floors"] == [2]
        late = db.mark_floor_whitelist_synced("candidate-ack")
        if late["synced_to_robot"] and late["guest_floors"] != journal.policy()["guest_floors"]:
            blockers.append("late_ack_confirmed_wrong_policy")
        assert db.insert_dialogue_metric(metric("rollback"))
        if metrics(db)[-1][1] is not None:
            blockers.append("elapsed_substituted_for_first_audio")

    with closing(current.HubDatabase(active)) as db:
        db.initialize()
        after = metrics(db)
        assert db.get_floor_whitelist() == late and after == before + [("rollback", 1789, 1789)]
    # Restore to another fresh database. Keep the post-snapshot writes available for comparison.
    with closing(sqlite3.connect(snapshot)) as source:
        copy_database(source, restored)
    with closing(current.HubDatabase(restored)) as db:
        db.initialize()
        recovered = metrics(db)
        assert recovered == before and db.get_floor_whitelist() == confirmed
        pending = db.prepare_floor_whitelist_sync(expected_version=2)
        assert not pending["synced_to_robot"] and pending["last_sync_cmd_id"] is None
        assert db.mark_floor_whitelist_synced("wrong-version", expected_version=3) == pending
        assert journal.sync(pending) is None
        final = db.mark_floor_whitelist_synced("fresh-ack", expected_version=2)
        assert final["synced_to_robot"] and final["last_sync_cmd_id"] == "fresh-ack"
        assert final["guest_floors"] == journal.policy()["guest_floors"] == [2]
        # Separate counterexample. A has since accepted another, newer policy.
        # Restoring Hub's database cannot rewind A or legitimize the snapshot's old ACK.
        newer = {**final, "updated_at": "2030-01-01T12:00:01+08:00", "guest_floors": [1]}
        assert journal.sync(newer) is None
        retry = db.prepare_floor_whitelist_sync(expected_version=2)
        newer_refusal = journal.sync(retry)
        assert newer_refusal == "STALE_WHITELIST" and not db.get_floor_whitelist()["synced_to_robot"]
        assert journal.policy()["guest_floors"] == [1]
    return {"blockers": blockers, "a_simulated_reply": refusal, "schema_read_write": True,
            "synthetic_snapshot_restored": True, "fresh_ack_after_restore": True,
            "restore_with_newer_a_policy": newer_refusal,
            "post_snapshot_metrics_excluded": len(after) - len(recovered), "production_rollback_verified": False}


def main():
    if not __debug__ or not sys.flags.isolated or sys.argv[1:] not in ([], ["--user-dependencies"]):
        raise SystemExit("Use hotelctl release rollback-check")
    if sys.argv[1:]:
        sys.path.append(site.getusersitepackages())
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from hotel_release import BASE, ROOT, read_file, rollback_sources
    from offline_pms import loopback_only

    sys.addaudithook(loopback_only)
    pinned = rollback_sources()
    sys.path.insert(0, str(ROOT / "modules/module_a_nav/nanhu_nav"))
    from nanhu.navigation.hub.journal import Journal

    with tempfile.TemporaryDirectory(prefix="nanhu-rollback-") as directory:
        root = Path(directory).resolve()
        for label in ("baseline", "candidate"):
            package = root / label
            package.mkdir()
            (package / "__init__.py").touch()
            for name, data in pinned.items():
                (package / Path(name).name).write_bytes(data if label == "baseline" else read_file(ROOT / name))
        sys.path.insert(0, str(root))
        journal = Journal(root / "a-sim.db", "offline", simulation=True)
        with closing(journal.db), journal.db:
            result = exercise(root, journal)
        print(json.dumps({"scope": "synthetic_sqlite", "inferred_baseline": BASE, **result}))


if __name__ == "__main__":
    main()
