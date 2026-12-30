"""Live guidance receipts belong only to the accepted, single-stop 1F route."""

from __future__ import annotations

import threading
import time

import pytest

from hotel_bot.config import Settings
from hotel_bot.db import Database
from hotel_bot.knowledge import HotelKnowledge
from hotel_bot.robot.backend import MockRobotBackend, RobotBackendError
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState


@pytest.fixture
def robot():
    from conftest import open_fast_memory_db, shared_hotel_knowledge, shared_pois
    pois = shared_pois()
    db = open_fast_memory_db()
    service = RobotService(
        MockRobotBackend(), AppState(db, pois=pois, mock=True), db, pois=pois,
        knowledge=shared_hotel_knowledge(),
        nav_poll_interval_sec=0.01, arrival_tts_poll_interval_sec=0.01, return_dwell_sec=10,
    )
    try:
        yield service
    finally:
        service.shutdown()
        db.close()


def _wait_for(robot, phase):
    deadline = time.monotonic() + 3
    while True:
        task = robot.state.get_active_task() or {}
        if task.get("phase") == phase:
            return task
        assert time.monotonic() < deadline, (phase, task)
        time.sleep(0.005)


def test_live_details_follow_the_route_through_return_only(robot):
    robot.return_dwell_sec = 0
    sent = robot.goto_poi("elevator", lang="en", dining_id="yunhe")
    assert sent["ok"]
    guide = _wait_for(robot, "NAVIGATING")["lift_guidance"]
    assert guide == {"destination": "yunhe", "lang": "en", "auto_return": True,
                     "arrived": False, "speech": "pending", "gesture": "pending"}
    robot.backend.complete_nav(sent["task_id"])
    returning = _wait_for(robot, "RETURNING_ORIGIN")
    assert returning["target_poi"] == "welcome_origin"
    assert returning["lift_guidance"] == {**guide, "arrived": True, "speech": "completed", "gesture": "completed"}
    assert [c["poi_id"] for c in robot.backend.commands if c["cmd"] == "navigate"] == ["elevator", "welcome_origin"]
    robot.backend.complete_nav(returning["task_id"])
    assert _wait_for(robot, None) == {}
    assert robot.goto_poi("front_desk")["ok"]
    assert not _wait_for(robot, "NAVIGATING").get("lift_guidance")


def test_cancel_before_arrival_does_not_claim_guidance(robot):
    sent = robot.goto_poi("restaurant")
    cancelled = robot.cancel_nav(owner_id=sent["owner_id"], return_origin=True)
    assert cancelled["returning_origin"]
    assert not _wait_for(robot, "RETURNING_ORIGIN").get("lift_guidance")
    assert all(c["cmd"] not in ("play_tts", "play_mcap") for c in robot.backend.commands)


@pytest.mark.parametrize("patch", [{"task_id": -1}, {"task_id": None}, {"ok": False}, {"error": "REJECTED"}])
def test_bad_arrival_receipt_does_not_start_either_arrival_channel(robot, patch):
    original = robot.backend.pnc_state
    received = threading.Event()

    def invalid_once(task_id):
        if received.is_set():
            return original(task_id)
        received.set()
        return {"ok": True, "task_id": task_id, "state": "SUCCEEDED", **patch}

    robot.backend.pnc_state = invalid_once
    assert robot.goto_poi("restaurant")["ok"]
    assert received.wait(2)
    assert _wait_for(robot, None) == {}
    assert not any(c["cmd"] in ("play_tts", "play_mcap") for c in robot.backend.commands)
    assert [c["poi_id"] for c in robot.backend.commands if c["cmd"] == "navigate"] == ["elevator"]


def test_cached_arrival_waits_for_fresh_corridor_confirmation(robot):
    original = robot.backend.pnc_state
    second_poll = threading.Event()
    calls = 0

    def cached_once(task_id):
        nonlocal calls
        calls += 1
        if calls == 1:
            return {"ok": True, "task_id": task_id, "state": "SUCCEEDED", "cached": True}
        second_poll.set()
        return original(task_id)

    robot.backend.pnc_state = cached_once
    sent = robot.goto_poi("elevator")
    assert second_poll.wait(2)
    assert not robot.state.get_active_task()["lift_guidance"]["arrived"]
    assert not any(c["cmd"] in ("play_tts", "play_mcap") for c in robot.backend.commands)
    robot.backend.complete_nav(sent["task_id"])
    assert _wait_for(robot, "DWELLING")["lift_guidance"]["arrived"]


def test_changing_to_the_colocated_bar_drops_lift_details(robot):
    sent = robot.goto_poi("elevator", dining_id="yunhe")
    held = robot.pause_nav(owner_id=sent["owner_id"], session_id="test")
    assert held["ok"]
    redirected = robot.redirect_nav("elevator", dining_id="lobby_bar", session_id="test", lang="zh",
                                   hold_id=held["hold_id"], expected_revision=robot.motion_revision)
    assert redirected["ok"]
    task = _wait_for(robot, "NAVIGATING")
    assert task["dining_floor"] == 1 and not task.get("lift_guidance")


@pytest.mark.parametrize("distance,expected", [(0.49, "clearance_blocked"), (0.5, "completed"), (None, "clearance_unknown")])
def test_arrival_clearance_and_speech_are_independent(robot, distance, expected):
    sent = robot.goto_poi("restaurant")
    if distance is None:
        robot.backend.clearance = lambda radius_m: {"ok": False}
    else:
        robot.backend.mock_min_obstacle_m = distance
    robot.backend.complete_nav(sent["task_id"])
    guide = _wait_for(robot, "DWELLING")["lift_guidance"]
    assert guide["speech"] == "completed" and guide["gesture"] == expected
    assert any(c["cmd"] == "play_mcap" for c in robot.backend.commands) == (expected == "completed")


def test_concurrent_receipts_do_not_promote_an_unfinished_channel(robot):
    finish_speech = threading.Event()
    robot.backend.play_tts = lambda *args, **kwargs: {"ok": True, "trace_id": "voice", "status": "STARTED"}
    robot.backend.aimdk_tts_status = lambda trace: {
        "ok": True, "trace_id": trace, "tts_status": "FINISHED" if finish_speech.is_set() else "PLAYING",
    }
    sent = robot.goto_poi("elevator")
    robot.backend.complete_nav(sent["task_id"])
    deadline = time.monotonic() + 3
    while True:
        guide = _wait_for(robot, "SPEAKING_ARRIVAL")["lift_guidance"]
        if guide["gesture"] == "completed":
            break
        assert time.monotonic() < deadline
        time.sleep(0.005)
    assert guide["speech"] == "running" and guide["arrived"]
    finish_speech.set()
    completed = _wait_for(robot, "DWELLING")["lift_guidance"]
    assert completed["speech"] == completed["gesture"] == "completed"


@pytest.mark.parametrize("case,speech,gesture", [
    ("no_id", "unconfirmed", "unconfirmed"),
    ("terminal_without_id", "unconfirmed", "unconfirmed"),
    ("cached_terminal", "unconfirmed", "unconfirmed"),
    ("wrong_id", "unconfirmed", "unconfirmed"),
    ("poll_without_id", "unconfirmed", "unconfirmed"),
    ("missing", "unconfirmed", "unconfirmed"),
    ("timeout", "timeout", "timeout"),
    ("negative", "interrupted", "failed"),
    ("rejected", "failed", "failed"),
    ("disabled", "completed", "disabled"),
])
def test_missing_or_negative_device_receipts_never_become_success(robot, case, speech, gesture):
    def missing(*args):
        raise RobotBackendError("TASK_NOT_ACTIVE", "not active")

    if case == "disabled":
        robot.arrival_gesture_enabled = False
    else:
        robot.backend.play_tts = lambda *args, **kwargs: {"ok": True, "trace_id": "voice", "status": "STARTED"}
        if case == "no_id":
            robot.backend.play_tts = robot.backend.play_mcap = lambda *args, **kwargs: {"ok": True, "status": "STARTED"}
        elif case == "terminal_without_id":
            robot.backend.play_tts = robot.backend.play_mcap = lambda *args, **kwargs: {"ok": True, "status": "COMPLETED"}
        elif case == "cached_terminal":
            robot.backend.aimdk_tts_status = lambda trace: {
                "ok": True, "trace_id": trace, "tts_status": "FINISHED", "cached": True,
            }
            robot.backend.action_status = lambda cmd: {
                "ok": True, "cmd_id": cmd, "status": "COMPLETED", "cached": True,
            }
        elif case == "wrong_id":
            robot.backend.aimdk_tts_status = lambda trace: {"ok": True, "trace_id": "other", "status": "FINISHED"}
            robot.backend.action_status = lambda cmd: {"ok": True, "cmd_id": "other", "status": "COMPLETED"}
        elif case == "poll_without_id":
            robot.backend.aimdk_tts_status = robot.backend.action_status = lambda cmd: {"ok": True, "status": "COMPLETED"}
        elif case == "missing":
            robot.backend.aimdk_tts_status = robot.backend.action_status = missing
        elif case == "timeout":
            robot.arrival_tts_wait_max_sec = robot.arrival_gesture_wait_max_sec = 0.06
            robot.backend.aimdk_tts_status = robot.backend.action_status = lambda cmd: {"ok": True, "status": "STARTED"}
        elif case == "negative":
            robot.backend.aimdk_tts_status = lambda trace: {"ok": True, "trace_id": trace, "status": "STOPPED"}
            robot.backend.action_status = lambda cmd: {"ok": True, "cmd_id": cmd, "status": "FAILED"}
        elif case == "rejected":
            robot.backend.play_tts = robot.backend.play_mcap = lambda *args, **kwargs: {
                "ok": True, "accepted": False, "trace_id": "voice", "cmd_id": "motion", "status": "STARTED",
            }
    sent = robot.goto_poi("restaurant")
    robot.backend.complete_nav(sent["task_id"])
    guide = _wait_for(robot, "DWELLING")["lift_guidance"]
    assert (guide["speech"], guide["gesture"]) == (speech, gesture)
