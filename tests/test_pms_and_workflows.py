"""Tests for native embedded PMS (30 rooms, 13 consumables forecast), programs, and check-in companion."""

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
    pms = EmbeddedPmsAdapter(db, robot_service=robot, state=state)
    wf = WorkflowManager(db, robot, state)
    return db, state, backend, robot, pms, wf


def test_pms_rooms_bookings_vip_and_forecast() -> None:
    db, _, backend, _, pms, _ = _env()
    try:
        ov = pms.overview()
        assert len(ov["rooms"]) == 30
        assert len(ov["forecast"]) == 13

        bk = pms.create_booking(booking_ref="V100", guest_label="林先生", room_no="2001", vip=True)
        ci = pms.checkin_booking(bk["id"])
        assert ci["ok"] is True
        assert ci["room"]["status"] == "occupied"

        welcome = pms.dispatch_vip_welcome(bk["id"])
        assert welcome["ok"] is True
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "front_desk" for c in backend.commands)
        assert any(c["cmd"] == "play_tts" for c in backend.commands)

        forecast_after = {f["item"]: f for f in pms.consumables_forecast()}
        assert forecast_after["water"]["day1_demand"] >= 2

        co = pms.checkout_booking(bk["id"])
        assert co["ok"] is True
        assert co["room"]["status"] == "dirty"
    finally:
        db.close()


def test_programs_and_checkin_companion_lifecycle() -> None:
    db, state, backend, _, _, wf = _env()
    try:
        progs = wf.list_programs()
        assert len(progs) == 4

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
