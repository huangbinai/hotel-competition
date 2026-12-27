"""Test the shared elevator approach without a robot or private hotel bindings."""

import json
import time

import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.models import ToolCall
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import RobotService, arrival_prompt_text, tour_transition_prompt_text
from hotel_bot.state import AppState


@pytest.fixture
def guide(tmp_path):
    cfg = Settings(root=ROOT, mock=True, voice_enabled=False, llm_api_key="")
    pois = cfg.load_pois()["pois"]
    # Synthetic pose. The real map and the private bindings stay out of Git.
    goal = {
        "floor": "1F",
        "target": {"source": "elevator_entrance", "x": 1.2, "y": -0.8, "yaw": 0.15},
        "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D",
        "payload": {
            "map_id": "123",
            "pose": {"position": {"x": 1.2, "y": -0.8}, "angle": 0.15},
            "ackerman_mode": False,
        },
    }
    path = tmp_path / "bindings.json"
    path.write_text(json.dumps({"map_id": "123", "pois": {"elevator": goal}}), encoding="utf-8")
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=True)
    backend = MockRobotBackend()
    robot = RobotService(
        backend, state, db, pois=pois, bindings_path=str(path),
        nav_poll_interval_sec=0.01, tour_stop_dwell_sec=0.01, return_dwell_sec=5,
    )
    engine = DialogueEngine(
        fast_channel=FastChannel.from_files(cfg.fast_intents_path, cfg.pois_path),
        slow_channel=SlowChannel.from_settings(
            cfg, llm_caller=lambda *_: ("", [ToolCall("guide_tour", {"poi_ids": ["elevator", "restaurant"]})], 0),
        ),
        asr_corrector=AsrCorrector.from_file(cfg.asr_corrections_path),
        robot_service=robot, state=state, db=db,
    )
    try:
        yield engine, robot, backend
    finally:
        robot.shutdown()
        db.close()


def wait_for(predicate):
    deadline = time.monotonic() + 2
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(0.01)


@pytest.mark.parametrize("language,landmark,turn,floor", [
    ("zh", "告示牌", "右转", "十三楼"),
    ("en", "notice board", "right", "thirteenth"),
    ("ja", "掲示板", "右", "13階"),
    ("ko", "안내판", "오른쪽", "13층"),
])
def test_directions_are_only_spoken_at_the_entrance(guide, language, landmark, turn, floor):
    engine, robot, _ = guide
    fast = engine.fast_channel
    for pid in ("elevator", "restaurant"):
        arrival = arrival_prompt_text(pid, language)
        assert landmark in arrival and turn in arrival
        assert (floor in arrival) == (pid == "restaurant")
        assert fast.already_here_reply(pid, language) == arrival
        for line in (
            fast.guide_reply(pid, language),
            fast.location_offer_reply(pid, language),
            fast.guide_tour_reply(["front_desk", pid], language),
            tour_transition_prompt_text(pid, language, robot._pois),
        ):
            assert landmark not in line
            assert "电梯口" not in line and "elevator lobby" not in line.lower()


def test_arrival_and_followup_use_same_entrance_without_another_move(guide):
    engine, robot, backend = guide
    assert "通道口" in engine.handle_text("guest", "电梯怎么走").reply
    assert not any(c["cmd"] == "navigate" for c in backend.commands)
    start = engine.handle_text("guest", "好的")
    assert "电梯通道口" in start.reply
    nav = next(c for c in backend.commands if c["cmd"] == "navigate")
    assert nav["poi_id"] == "elevator" and "target_id" not in nav["goal"]["payload"]
    assert nav["goal"]["payload"]["pose"] == {"position": {"x": 1.2, "y": -0.8}, "angle": 0.15}
    assert not any(c["cmd"] == "play_tts" for c in backend.commands)
    backend.complete_nav(nav["task_id"])
    wait_for(lambda: robot.navigation_mode() == "dwelling")
    assert any(c["cmd"] == "play_mcap" and c["action_id"] == "point_front" for c in backend.commands)
    assert any(c["cmd"] == "play_tts" and "告示牌" in c["text"] for c in backend.commands)
    repeat = engine.handle_text("guest", "电梯在哪里")
    assert "告示牌" in repeat.reply and not repeat.tool_calls
    assert engine.fast_channel.pop_pending_guide("guest") is None
    dining = engine.handle_text("guest", "带我去早餐厅")
    assert dining.tool_results[0]["already_here"] and "十三楼" in dining.reply
    assert sum(c["cmd"] == "navigate" for c in backend.commands) == 1


def test_tour_uses_one_stop_and_keeps_dining_directions(guide):
    engine, robot, backend = guide
    res = engine.handle_text("guest", "先去电梯再去嘉咖啡")
    assert res.tool_results[0]["poi_id"] == "restaurant"
    assert res.reply == engine.fast_channel.guide_reply("restaurant", "zh")
    assert res.reply.count("通道口") == 1
    robot.cancel_nav(return_origin=False)
    backend.commands.clear()
    tour = robot.start_lobby_tour(["front_desk", "restaurant", "elevator"], auto_return=False)
    assert tour["poi_ids"] == ["front_desk", "restaurant"]
    backend.complete_nav(tour["task_id"])
    wait_for(lambda: sum(c["cmd"] == "navigate" for c in backend.commands) == 2)
    leg = [c for c in backend.commands if c["cmd"] == "navigate"][-1]
    assert leg["poi_id"] == "elevator" and "pose" in leg["goal"]["payload"]
    backend.complete_nav(leg["task_id"])
    wait_for(lambda: robot.state.get_active_task() is None)
    assert any(c["cmd"] == "play_tts" and "十三楼" in c["text"] for c in backend.commands)


@pytest.mark.parametrize("invalid", ["old_id", "stale_pose", "wrong_source"])
def test_invalid_entrance_binding_never_dispatches(guide, invalid):
    _, robot, backend = guide
    goal = robot._bindings["elevator"]
    if invalid == "old_id":
        goal["path"] = "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal"
        goal["payload"] = {"map_id": "123", "target_id": 14}
    elif invalid == "stale_pose":
        goal["payload"]["pose"]["angle"] = 1.5
    else:
        goal["target"]["source"] = "uncalibrated_template"
    assert robot.goto_poi("restaurant")["error"] == "INVALID_BINDING"
    assert robot.start_lobby_tour(["elevator", "front_desk"])["error"] == "INVALID_BINDING"
    assert robot.state.get_active_task() is None
    assert not any(c["cmd"] == "navigate" for c in backend.commands)
