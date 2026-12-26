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


def test_fail_closed_telemetry_interlocks_and_dual_battery(robot_env) -> None:
    svc, backend, _, _ = robot_env

    backend.mock_telemetry["ok"] = False
    assert svc.goto_poi("front_desk")["error"] == "TELEMETRY_UNAVAILABLE"
    backend.mock_telemetry["ok"] = True

    backend.mock_telemetry["estop"] = None
    assert svc.goto_poi("front_desk")["error"] == "ESTOP_UNCONFIRMED"
    backend.mock_telemetry["estop"] = False

    backend.mock_telemetry["charging"] = None
    assert svc.goto_poi("front_desk")["error"] == "CHARGING_UNCONFIRMED"
    backend.mock_telemetry["charging"] = False

    backend.mock_telemetry["battery_pct"] = [88, 10]
    assert svc.goto_poi("front_desk")["error"] == "LOW_BATTERY"
    backend.mock_telemetry["battery_pct"] = [88, 86]

    backend.mock_telemetry["localization_ok"] = False
    assert svc.goto_poi("front_desk")["error"] == "LOCALIZATION_UNAVAILABLE"
    backend.mock_telemetry["localization_ok"] = True

    ok = svc.goto_poi("front_desk")
    assert ok["ok"] is True
    svc.cancel_nav(return_origin=False)


def test_priority_mutex_preemption_and_polite_rejection(robot_env) -> None:
    from hotel_bot.state import TaskPriority
    from hotel_bot.workflows import WorkflowManager

    svc, backend, state, db = robot_env
    wf = WorkflowManager(db, svc, state, mock_max_step_sec=0.3)

    # P5 VIP welcome starts cleanly
    vip = svc.goto_poi("front_desk", priority=TaskPriority.PMS_VIP)
    assert vip["ok"] is True and state.get_active_task()["priority"] == int(TaskPriority.PMS_VIP)

    # P4 Nav preempts P5 VIP welcome
    nav = svc.goto_poi("elevator", priority=TaskPriority.NAV)
    assert nav["ok"] is True and state.get_active_task()["poi_id"] == "elevator"
    assert any(c["cmd"] == "cancel_nav" and c["task_id"] == vip["task_id"] for c in backend.commands)

    # Lower-priority P5 VIP and equal-priority P4 Nav / gesture are politely rejected without clobbering active_task
    vip_blocked = svc.goto_poi("front_desk", priority=TaskPriority.PMS_VIP)
    assert vip_blocked["ok"] is False and vip_blocked["error"] == "TASK_BUSY"
    nav_blocked = svc.goto_poi("restroom", priority=TaskPriority.NAV)
    assert nav_blocked["ok"] is False and nav_blocked["error"] == "TASK_BUSY"
    gest_blocked = svc.perform_gesture("wave_hands")
    assert gest_blocked["ok"] is False and gest_blocked["error"] == "TASK_BUSY"
    assert state.get_active_task()["poi_id"] == "elevator"

    # P3 Check-in preempts P4 Nav
    chk = wf.start_checkin("林先生", "zh")
    assert chk["ok"] is True and state.get_active_task()["kind"] == "checkin"
    assert svc.goto_poi("front_desk")["error"] == "TASK_BUSY"

    # P2 Program preempts P3 Check-in and blocks lower priorities
    prog = wf.start_program("prog_lobby_solo_dance")
    assert prog["ok"] is True and state.get_active_task()["kind"] == "program"
    assert wf.start_checkin("李女士", "zh")["error"] == "TASK_BUSY"
    assert svc.goto_poi("front_desk")["error"] == "TASK_BUSY"

    # P1 Motion Pause preempts P2 Program cleanly
    state.set_motion_paused(True, "安全暂停")
    assert state.get_active_task() is None
    wf.shutdown()


def test_bindings_loader_supports_v1_pois_and_v2_goals(tmp_path) -> None:
    import json

    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    try:
        v1_file = tmp_path / "bindings-v1.json"
        v1_file.write_text(
            json.dumps(
                {
                    "map_id": "1793365835773",
                    "pois": {
                        "front_desk": {
                            "target": {"source": "map", "id": 15, "x": 1.0, "y": 2.0, "yaw": 0.0},
                            "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
                            "payload": {"map_id": "1793365835773", "target_id": 15},
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        state = AppState(db, pois=pois, mock=True)
        svc = RobotService(MockRobotBackend(), state, db, pois=pois, bindings_path=str(v1_file))
        assert svc._bindings["front_desk"]["map_id"] == "1793365835773"
        assert svc._bindings["front_desk"]["target"]["id"] == 15
    finally:
        db.close()


def test_arrival_lifecycle_4lang_tts_mcap_dwell_and_auto_return() -> None:
    import time

    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    try:
        state = AppState(db, pois=pois, mock=True)
        backend = MockRobotBackend()
        svc = RobotService(
            backend,
            state,
            db,
            pois=pois,
            auto_return_origin=True,
            return_dwell_sec=0.05,
            nav_poll_interval_sec=0.01,
        )
        nav = svc.goto_poi("restroom", lang="en")
        assert nav["ok"] is True
        assert backend.last_head_screen == "hotel_expr_guiding"

        # Simulate arriving at restroom -> arrival TTS + 0.5m point_front .mcap + dwell + return_origin
        backend.complete_nav(nav["task_id"], "SUCCEEDED")
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline:
            if any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands):
                break
            time.sleep(0.01)

        tts_cmds = [c for c in backend.commands if c["cmd"] == "play_tts"]
        assert any("restroom" in c["text"].lower() and c["lang"] == "en" for c in tts_cmds)
        assert any(
            c["cmd"] == "play_mcap"
            and c["action_id"] == "point_front"
            and c["path"] == "/agibot/data/resources/default/motion/guide_towards/wbc.mcap"
            for c in backend.commands
        )
        ret_nav = next(c for c in backend.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin")

        # Complete return leg -> head screen back to neutral and active_task released
        backend.complete_nav(ret_nav["task_id"], "SUCCEEDED")
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and state.get_active_task() is not None:
            time.sleep(0.01)
        assert state.get_active_task() is None
        assert backend.last_head_screen == "hotel_expr_neutral"
        svc.shutdown()
    finally:
        db.close()


def test_arrival_dwell_cancellable_and_05m_clearance_skip() -> None:
    import time

    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    try:
        state = AppState(db, pois=pois, mock=True)
        backend = MockRobotBackend()
        backend.mock_min_obstacle_m = 0.3  # Below 0.5m -> arrival mcap silently skipped
        svc = RobotService(
            backend,
            state,
            db,
            pois=pois,
            auto_return_origin=True,
            return_dwell_sec=5.0,
            nav_poll_interval_sec=0.01,
        )
        nav = svc.goto_poi("front_desk", lang="ja")
        backend.complete_nav(nav["task_id"], "SUCCEEDED")

        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            cur = state.get_active_task()
            if cur and cur.get("phase") == "DWELLING":
                break
            time.sleep(0.01)
        assert state.get_active_task()["phase"] == "DWELLING"
        # Arrival TTS played in Japanese, but .mcap skipped due to 0.3m < 0.5m clearance
        assert any(c["cmd"] == "play_tts" and c["lang"] == "ja" for c in backend.commands)
        assert not any(c["cmd"] == "play_mcap" for c in backend.commands)

        # Cancel during dwell without returning to origin -> immediate release
        t0 = time.monotonic()
        res = svc.cancel_nav(return_origin=False)
        assert res["ok"] is True and res["returning_origin"] is False
        assert (time.monotonic() - t0) < 0.5
        assert state.get_active_task() is None
        assert not any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands)
        svc.shutdown()
    finally:
        db.close()


def test_mock_auto_complete_nav_completes_full_lifecycle_without_wedging() -> None:
    import time

    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    try:
        state = AppState(db, pois=pois, mock=True)
        backend = MockRobotBackend(auto_complete_nav_sec=0.04)
        svc = RobotService(
            backend,
            state,
            db,
            pois=pois,
            auto_return_origin=True,
            return_dwell_sec=0.04,
            nav_poll_interval_sec=0.01,
        )
        nav1 = svc.goto_poi("front_desk", lang="zh")
        assert nav1["ok"] is True

        # Wait for auto-arrival -> TTS -> point_left (youqing .mcap) -> dwell -> auto-return -> idle
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and state.get_active_task() is not None:
            time.sleep(0.01)
        assert state.get_active_task() is None
        assert any(c["cmd"] == "play_tts" for c in backend.commands)
        assert any(
            c["cmd"] == "play_mcap"
            and c["action_id"] == "point_left"
            and c["path"] == "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap"
            for c in backend.commands
        )
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands)
        assert backend.last_head_screen == "hotel_expr_neutral"

        # Second navigation immediately succeeds without being wedged in TASK_BUSY
        nav2 = svc.goto_poi("restroom", lang="en")
        assert nav2["ok"] is True
        svc.cancel_nav(return_origin=False)
        svc.shutdown()
    finally:
        db.close()
