"""Use separate SQLite connections to check the actual transaction boundaries."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
import threading

import pytest

from conftest import shared_pois
from hotel_bot.config import Settings
from hotel_bot.db import CN_TZ, Database
from hotel_bot.pms import sources
from hotel_bot.pms.adapter import EmbeddedPmsAdapter
from hotel_bot.pms.sources import HttpPmsAdapter, PmsManager, parse_snapshot
from hotel_bot.programs.manager import ProgramManager
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState
from hotel_bot.workflows import WorkflowManager


@pytest.fixture
def ledgers(tmp_path):
    pair = [Database(tmp_path / "test.sqlite3") for _ in range(2)]
    try:
        for db in pair:
            db.open()
        yield pair
    finally:
        for db in pair:
            db.close()


def test_late_writer_cannot_implicitly_reopen_closed_ledger(ledgers):
    db, reader = ledgers
    entered, release = threading.Event(), threading.Event()

    def late():
        entered.set()
        assert release.wait(3)
        db.record_event("test", "obsolete", {})

    with ThreadPoolExecutor() as pool:
        writer = pool.submit(late)
        try:
            assert entered.wait(1)
            db.close()
        finally:
            release.set()
        with pytest.raises(RuntimeError, match="closed"):
            writer.result(timeout=2)
    assert db._conn is None
    assert not reader.list_events()
    db.open()
    assert db.ping()


def test_pms_overview_never_combines_room_before_checkin_with_new_booking(ledgers, monkeypatch):
    reader, writer = ledgers
    read_rooms = reader.list_rooms

    def checkin_after_read():
        rooms = read_rooms()
        EmbeddedPmsAdapter(writer).create_booking(
            booking_ref="CHECKIN", guest_label="宾客", room_no="1501", status="checked_in",
        )
        return rooms

    with monkeypatch.context() as patch:
        patch.setattr(reader, "list_rooms", checkin_after_read)
        view = EmbeddedPmsAdapter(reader).overview()
    room = next(r for r in view["rooms"] if r["room_no"] == "1501")
    assert room["status"] == "vacant_clean" and not room["needs_review"]
    assert view["stats"]["total_bookings"] == 0 and not view["bookings"]
    assert reader.get_room("1501")["status"] == "occupied"


def test_nested_failure_does_not_commit_partial_work_after_outer_recovery(ledgers):
    db, other = ledgers
    with db.transaction():
        db.update_room_status("1501", "dirty")
        with pytest.raises(ValueError, match="reject"):
            with db.transaction():
                db.update_room_status("1502", "dirty")
                raise ValueError("reject this change")
        db.update_room_status("1503", "dirty")
    assert [other.get_room(str(n))["status"] for n in range(1501, 1504)] == ["dirty", "vacant_clean", "dirty"]


def test_interrupted_transaction_does_not_leak_into_next_request(ledgers):
    db, other = ledgers
    with pytest.raises(KeyboardInterrupt):
        with db.transaction(immediate=True):
            db.update_room_status("1501", "dirty")
            raise KeyboardInterrupt
    db.record_event("test", "next_request")
    assert other.get_room("1501")["status"] == "vacant_clean"
    assert other.list_events()[0]["name"] == "next_request"


def test_one_occurrence_has_one_claim_even_with_two_scheduler_snapshots(ledgers, monkeypatch):
    due = datetime(2026, 12, 30, 12, tzinfo=CN_TZ)
    ledgers[0].upsert_program_schedule(
        schedule_id="same-time", program_id="prog_lobby_solo_dance", schedule_type="once",
        run_at=due.isoformat(), next_run_at=due.isoformat(),
    )
    barrier = threading.Barrier(2)
    managers, starts = [], []

    def arm(db):
        read = db.list_program_schedules

        def together():
            rows = read()
            barrier.wait(timeout=3)
            return rows

        monkeypatch.setattr(db, "list_program_schedules", together)
        state = AppState(db, mock=True)
        robot = RobotService(MockRobotBackend(), state, db, pois=shared_pois(), auto_monitor=False)
        manager = ProgramManager(db, robot, state, mock_max_step_sec=0.1)

        def start(pid, **kwargs):
            starts.append(pid)
            return {"ok": True}

        monkeypatch.setattr(manager, "start_program", start)
        return manager

    try:
        managers = [arm(db) for db in ledgers]
        with ThreadPoolExecutor(max_workers=2) as pool:
            fired = list(pool.map(lambda manager: manager.tick_schedules(due), managers))
        assert starts == ["prog_lobby_solo_dance"]
        assert sum(map(len, fired)) == 1
    finally:
        for manager in managers:
            manager.robot.shutdown()


def test_late_notification_failure_preserves_started_show_and_operator_edit(ledgers, monkeypatch, caplog):
    db, operator = ledgers
    due = datetime(2026, 12, 30, 12, tzinfo=CN_TZ)
    replacement = (due + timedelta(days=2)).isoformat()
    db.upsert_program_schedule(
        schedule_id="recurring", program_id="prog_lobby_solo_dance", schedule_type="cron",
        cron_expr="0 12 * * *", next_run_at=due.isoformat(),
    )
    state = AppState(db, mock=True)
    robot = RobotService(MockRobotBackend(), state, db, pois=shared_pois(), auto_monitor=False)
    manager = ProgramManager(db, robot, state, mock_max_step_sec=0.1)

    def start(*args, **kwargs):
        operator.update_program_schedule_settings("recurring", enabled=False, next_run_at=replacement, update_next_run=True)
        return {"ok": True}

    def notify(*args, **kwargs):
        raise OSError("event unavailable")

    monkeypatch.setattr(manager, "start_program", start)
    monkeypatch.setattr(state, "publish_event", notify)
    try:
        fired = manager.tick_schedules(due)
        row, = db.list_program_schedules()
        assert row["last_status"] == "started" and not row["enabled"]
        assert row["next_run_at"] == replacement
        assert fired[0]["result"]["ok"] and "event unavailable" in caplog.text
    finally:
        robot.shutdown()


def test_external_room_reader_never_sees_provisional_view_on_rollback(tmp_path, monkeypatch):
    adapter = HttpPmsAdapter(Settings(root=tmp_path, mock=True), None, url="https://pms.example.test/snapshot")

    def rooms(number):
        return parse_snapshot({"rooms": [{"room_no": number, "floor": 15, "room_type": "twin",
                                         "status": "vacant_clean"}], "bookings": []})

    installing, release, reading = threading.Event(), threading.Event(), threading.Event()

    def fail_validation(_adapter):
        installing.set()
        assert release.wait(3)
        raise ValueError("invalid view")

    def read():
        reading.set()
        return adapter.list_rooms()[0]["room_no"]

    try:
        adapter.install_snapshot(rooms("1501"))
        monkeypatch.setattr(sources, "_validated_overview", fail_validation)
        with ThreadPoolExecutor() as pool:
            writing = pool.submit(adapter.install_snapshot, rooms("1502"))
            try:
                assert installing.wait(1)
                reader = pool.submit(read)
                assert reading.wait(1)
                if reader.done():
                    assert reader.result() == "1501"
            finally:
                release.set()
            with pytest.raises(sources.PmsValidationError):
                writing.result(timeout=2)
            assert reader.result(timeout=2) == "1501"
    finally:
        adapter.close()


def test_pms_scheduler_start_failure_can_retry_and_close_is_final(ledgers, tmp_path, monkeypatch):
    db, _ = ledgers
    manager = PmsManager(EmbeddedPmsAdapter(db), Settings(root=tmp_path, mock=True), None)

    def fail(_thread):
        raise RuntimeError("cannot start")

    with monkeypatch.context() as patch:
        patch.setattr(sources.Thread, "start", fail)
        with pytest.raises(RuntimeError, match="cannot start"):
            manager.start_scheduler()
    manager.start_scheduler()
    worker = manager._worker
    assert worker and worker.is_alive()
    manager.close()
    manager.start_scheduler()
    assert not worker.is_alive() and manager._worker is worker


def test_closing_workflows_vetoes_a_late_scheduler_start(ledgers):
    db, _ = ledgers
    state = AppState(db, mock=True)
    robot = RobotService(MockRobotBackend(), state, db, pois=shared_pois(), auto_monitor=False)
    manager = WorkflowManager(db, robot, state)
    try:
        manager.shutdown()
        manager.start_scheduler()
        assert not manager.scheduler_status()["running"]
    finally:
        manager.shutdown()
        robot.shutdown()
