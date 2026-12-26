"""Tests for always-on safety interlocks in RobotService."""

from __future__ import annotations

import pytest

from hotel_bot.config import Settings
from hotel_bot.db import Database
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState


@pytest.fixture()
def robot_env():
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=True)
    backend = MockRobotBackend()
    svc = RobotService(backend, state, db, pois=pois)
    yield svc, backend, state, db
    db.close()


def test_motion_paused_blocks_motion_but_allows_cancel_and_tts(robot_env) -> None:
    svc, backend, state, _ = robot_env
    nav = svc.goto_poi("front_desk")
    assert nav["ok"] is True

    state.set_motion_paused(True, "现场临时暂停")
    denied_nav = svc.goto_poi("elevator")
    assert denied_nav["ok"] is False and denied_nav["error"] == "MOTION_PAUSED"

    denied_act = svc.perform_gesture("wave_hands")
    assert denied_act["ok"] is False and denied_act["error"] == "MOTION_PAUSED"

    tts = svc.play_tts("您好，欢迎光临")
    assert tts["ok"] is True

    cancelled = svc.cancel_nav(return_origin=True)
    assert cancelled["ok"] is True
    assert cancelled["returning_origin"] is False  # paused blocks return nav
    assert any(c["cmd"] == "cancel_nav" for c in backend.commands)


def test_estop_charging_and_non_1f_block_motion(robot_env) -> None:
    svc, backend, _, db = robot_env

    backend.mock_telemetry["estop"] = True
    r = svc.goto_poi("front_desk")
    assert r["ok"] is False and r["error"] == "ESTOP_ACTIVE"
    assert db.list_alerts(only_open=True)
    backend.mock_telemetry["estop"] = False

    backend.mock_telemetry["charging"] = True
    r = svc.perform_gesture("hand_heart")
    assert r["ok"] is False and r["error"] == "ROBOT_CHARGING"
    backend.mock_telemetry["charging"] = False

    backend.mock_telemetry["pose"]["floor"] = "13F"
    r = svc.goto_poi("front_desk")
    assert r["ok"] is False and r["error"] == "NON_1F_FLOOR"


def test_tiered_clearance_2m_vs_05m(robot_env) -> None:
    svc, backend, _, _ = robot_env

    backend.mock_min_obstacle_m = 1.2
    denied_dance = svc.perform_gesture("welcome_dance_01")
    assert denied_dance["ok"] is False and denied_dance["error"] == "CLEARANCE_BLOCKED"

    ok_arrival = svc.play_arrival_mcap("/agibot/data/resources/default/motion/guide_towards/wbc.mcap")
    assert ok_arrival["ok"] is True and ok_arrival["skipped"] is False

    backend.mock_min_obstacle_m = 0.3
    skipped = svc.play_arrival_mcap("/agibot/data/resources/default/motion/guide_towards/wbc.mcap")
    assert skipped["ok"] is False and skipped["skipped"] is True and skipped["error"] == "CLEARANCE_BLOCKED"
