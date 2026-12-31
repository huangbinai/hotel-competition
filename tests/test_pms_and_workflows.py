"""Tests for native embedded PMS (225 rooms, 13 consumables forecast), programs, and check-in companion."""

from __future__ import annotations

import time

from hotel_bot.config import Settings
from hotel_bot.db import Database
from hotel_bot.pms.adapter import EmbeddedPmsAdapter
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState
from hotel_bot.workflows import WorkflowManager


def _env():
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=True)
    backend = MockRobotBackend()
    robot = RobotService(backend, state, db, pois=pois)
    pms = EmbeddedPmsAdapter(db, state=state)
    wf = WorkflowManager(db, robot, state)
    return db, state, backend, robot, pms, wf


def test_pms_rooms_bookings_and_forecast_without_robot_dispatch() -> None:
    db, _, backend, robot, pms, _ = _env()
    try:
        ov = pms.overview()
        assert len(ov["rooms"]) == 225
        assert len(ov["forecast"]) == 13

        bk = pms.create_booking(booking_ref="V100", guest_label="林先生", room_no="2001")
        ci = pms.checkin_booking(bk["id"])
        assert ci["ok"] is True
        assert ci["room"]["status"] == "occupied"
        assert not any(c["cmd"] in {"navigate", "play_tts"} for c in backend.commands)

        forecast_after = {f["item"]: f for f in pms.consumables_forecast()}
        assert forecast_after["water"]["day1_demand"] >= 2

        co = pms.checkout_booking(bk["id"])
        assert co["ok"] is True
        assert co["room"]["status"] == "dirty"
    finally:
        robot.shutdown()
        db.close()


def test_legacy_membership_column_is_ignored_without_losing_orders(tmp_path) -> None:
    db = Database(tmp_path / "legacy.sqlite3")
    db.open()
    try:
        with db.transaction() as conn:
            assert "vip" not in {r["name"] for r in conn.execute("PRAGMA table_info(pms_bookings)")}
            conn.execute("ALTER TABLE pms_bookings ADD COLUMN vip INTEGER NOT NULL DEFAULT 0")
            conn.execute("INSERT INTO pms_bookings(booking_ref,guest_label,room_no,status,vip,created_at) "
                         "VALUES ('OLD','宾客','1501','reserved',1,'2026-01-01')")
        db.close()
        db.open()
        pms = EmbeddedPmsAdapter(db)
        old = db.get_booking_by_ref("OLD")
        assert old and "vip" not in old
        assert db.get_booking(old["id"]) == db.list_bookings()[0] == pms.overview()["bookings"][0] == old
        for transition in (pms.checkin_booking, pms.checkout_booking):
            result = transition(old["id"])
            assert result["ok"] and "vip" not in result["booking"]
        new = pms.create_booking(booking_ref="NEW", guest_label="宾客", room_no="1502")
        assert "vip" not in new and "vip" not in pms.cancel_booking(new["id"])["booking"]
        with db.transaction() as conn:
            assert conn.execute("SELECT vip FROM pms_bookings WHERE booking_ref='OLD'").fetchone()[0] == 1
    finally:
        db.close()


def test_programs_and_checkin_companion_lifecycle() -> None:
    db, state, backend, _, _, wf = _env()
    try:
        progs = wf.list_programs()
        assert len(progs) == 5

        state.set_motion_paused(True, "test")
        denied = wf.start_program("prog_lobby_solo_dance")
        assert denied["ok"] is False and denied["error"] == "MOTION_PAUSED"
        state.set_motion_paused(False, "")

        started = wf.start_program("prog_lobby_solo_dance")
        assert started["ok"] is True
        # Wait briefly for worker thread to start then stop cleanly.
        time.sleep(0.1)
        wf.stop_program()
        time.sleep(0.15)
        assert wf.list_runs(5)

        chk = wf.start_checkin("王女士", "en")
        sid = chk["session"]["session_id"]
        assert chk["session"]["step"] == "welcome_kiosk"
        step2 = wf.advance_checkin(sid)
        assert step2["session"]["step"] == "scan_id"
        handoff = wf.handoff_checkin(sid, "身份证读取重试")
        assert handoff["session"]["status"] == "handoff"
        assert db.list_alerts(only_open=True)
        assert any(c["cmd"] == "play_tts" for c in backend.commands)
    finally:
        db.close()


def test_program_progress_clean_abort_and_manual_mute_preserved() -> None:
    db, state, backend, _, _, wf = _env()
    try:
        state.proactive_muted = True  # Operator manually muted voice
        started = wf.start_program("prog_lobby_solo_dance")
        assert started["ok"] is True and started["total_steps"] == 3
        time.sleep(0.08)

        stopped = wf.stop_program()
        assert stopped["ok"] is True and stopped["stopped"] is True
        # Stop cleanly aborts in-flight motion/TTS on robot backend
        assert any(c["cmd"] == "stop_aimdk" and c["include_tts"] is True for c in backend.commands)
        # Operator's manual mute was NOT clobbered when program stopped!
        assert state.proactive_muted is True
        assert state.get_active_task() is None
        events = db.list_events(limit=30)
        assert any(ev["category"] == "program" and ev["name"] == "step_started" for ev in events)
    finally:
        wf.shutdown()
        db.close()


def test_program_schedules_oneshot_and_cron() -> None:
    from datetime import datetime, timedelta, timezone

    db, _, _, _, _, wf = _env()
    try:
        cn = timezone(timedelta(hours=8))
        bad = wf.schedule_program(program_id="prog_lobby_solo_dance", cron_expr="bad cron")
        assert bad["ok"] is False and bad["error"] == "INVALID_CRON"

        run_dt = datetime(2026, 12, 26, 14, 0, 0, tzinfo=cn)
        once = wf.schedule_program(program_id="prog_lobby_solo_dance", run_at=run_dt.isoformat())
        assert once["ok"] is True

        # Before due time -> nothing fires
        assert wf.tick_schedules(datetime(2026, 12, 26, 13, 59, 0, tzinfo=cn)) == []
        # At due time -> fires once
        fired1 = wf.tick_schedules(run_dt)
        assert len(fired1) == 1 and fired1[0]["result"]["ok"] is True
        wf.stop_program()
        # Second tick -> one-shot already disabled, never double-fires
        assert wf.tick_schedules(run_dt + timedelta(seconds=10)) == []

        # Cron schedule: daily 10:30
        # Create and tick the recurring schedule on the same simulated clock.
        cron = wf.schedule_program(program_id="prog_annual_gala_open", cron_expr="30 10 * * *", now=run_dt)
        assert cron["ok"] is True
        assert wf.tick_schedules(datetime(2026, 12, 27, 10, 29, 0, tzinfo=cn)) == []
        fired_c1 = wf.tick_schedules(datetime(2026, 12, 27, 10, 30, 5, tzinfo=cn))
        assert len(fired_c1) == 1
        wf.stop_program()
        # Same minute -> no duplicate trigger
        assert wf.tick_schedules(datetime(2026, 12, 27, 10, 30, 45, tzinfo=cn)) == []
        # Next day same minute -> fires again
        fired_c2 = wf.tick_schedules(datetime(2026, 12, 28, 10, 30, 0, tzinfo=cn))
        assert len(fired_c2) == 1
        wf.stop_program()
    finally:
        wf.shutdown()
        db.close()


def test_checkin_privacy_hold_terminal_guard_and_idle_timeout() -> None:
    db, state, backend, robot, _, _ = _env()
    from hotel_bot.workflows import WorkflowManager

    wf = WorkflowManager(db, robot, state, checkin_idle_timeout_sec=0.05)
    try:
        chk = wf.start_checkin("张先生 13812345678", "zh")
        assert chk["ok"] is True
        assert "13812345678" not in chk["session"]["guest_label"]
        assert "13812345678" not in chk["prompt"]

        sid = chk["session"]["session_id"]
        s2 = wf.advance_checkin(sid)
        assert s2["ok"] is True and s2["session"]["step"] == "scan_id"

        # face_verify step enforces strict privacy hold (zero motion, listening head screen)
        before_actions = len([c for c in backend.commands if c["cmd"] in ("play_action", "play_mcap", "navigate")])
        s3 = wf.advance_checkin(sid)
        after_actions = len([c for c in backend.commands if c["cmd"] in ("play_action", "play_mcap", "navigate")])
        assert s3["ok"] is True and s3["session"]["step"] == "face_verify" and s3["privacy_hold"] is True
        assert before_actions == after_actions
        assert backend.last_head_screen == "hotel_expr_listening"

        # Cancelling prevents subsequent advance from resurrecting the session
        cancelled = wf.cancel_checkin(sid)
        assert cancelled["ok"] is True and state.get_active_task() is None
        resurrect = wf.advance_checkin(sid)
        assert resurrect["ok"] is False and resurrect["error"] == "SESSION_NOT_ACTIVE"
        assert state.privacy_session_id == sid
        assert not wf.start_checkin()["ok"]
        assert wf.release_privacy(sid, cancelled["session"]["version"])["ok"]

        # Idle timeout closes active check-in session and releases P3 lock
        chk2 = wf.start_checkin("陈女士", "en")
        sid2 = chk2["session"]["session_id"]
        assert state.get_active_task()["kind"] == "checkin"
        time.sleep(0.07)
        expired = wf.check_checkin_timeouts()
        assert sid2 in expired
        assert db.get_checkin_session(sid2)["status"] == "timed_out"
        assert state.get_active_task() is None
    finally:
        wf.shutdown()
        db.close()


def test_pms_validation_atomicity_and_navigation_independence() -> None:
    import pytest
    from hotel_bot.pms.adapter import PmsValidationError

    db, state, _, robot, pms, _ = _env()
    try:
        with pytest.raises(PmsValidationError) as e_room:
            pms.create_booking(booking_ref="ERR1", guest_label="王先生", room_no="9999")
        assert e_room.value.code == "ROOM_NOT_FOUND"

        with pytest.raises(PmsValidationError) as e_status:
            pms.update_room_status("1501", "banana")
        assert e_status.value.code == "INVALID_ROOM_STATUS"

        bk1 = pms.create_booking(booking_ref="BK100", guest_label="陈先生", room_no="1501")
        with pytest.raises(PmsValidationError) as e_dup:
            pms.create_booking(booking_ref="BK100", guest_label="李先生", room_no="1502")
        assert e_dup.value.code == "DUPLICATE_BOOKING_REF" and e_dup.value.http_status == 409

        # Cannot checkout a booking that is still reserved
        assert pms.checkout_booking(bk1["id"])["error"] == "INVALID_BOOKING_STATE"

        # Check-in bk1 -> room 1501 becomes occupied
        assert pms.checkin_booking(bk1["id"])["ok"] is True
        # Double check-in rejected
        assert pms.checkin_booking(bk1["id"])["error"] == "INVALID_BOOKING_STATE"

        # Reject the overlap at reservation time, before any check-in is possible.
        with pytest.raises(PmsValidationError, match="ROOM_DATE_CONFLICT"):
            pms.create_booking(booking_ref="BK101", guest_label="周女士", room_no="1501")

        # After checkout, room is dirty -> cannot check in bk2 until room is vacant_clean
        assert pms.checkout_booking(bk1["id"])["ok"] is True
        bk2 = pms.create_booking(booking_ref="BK101", guest_label="周女士", room_no="1501")
        ci2_dirty = pms.checkin_booking(bk2["id"])
        assert ci2_dirty["ok"] is False and ci2_dirty["error"] == "ROOM_NOT_READY"

        # A booking change must not interfere with the active route.
        nav = robot.goto_poi("restroom")
        assert nav["ok"] is True
        assert pms.update_room_status("1501", "vacant_clean")
        assert pms.checkin_booking(bk2["id"])["ok"]
        assert state.get_active_task()["owner_id"] == nav["owner_id"]
        assert state.get_active_task()["poi_id"] == "restroom"
        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()
