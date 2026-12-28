"""Test shared stops and onward directions without a robot or private hotel bindings."""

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


@pytest.mark.parametrize("query,lang,name,turn", [
    ("带我去年代厅", "zh", "年代厅", "道路尽头右转"),
    ("Take me to Niandai Hall", "en", "Niandai Hall", "turn right at the end"),
    ("年代ホールに案内してください", "ja", "年代ホール", "突き当たりを右"),
    ("녠다이홀로 안내해 주세요", "ko", "녠다이홀", "끝에서 오른쪽"),
])
def test_niandai_guidance_keeps_the_shared_stop_and_directions_after_pause(guide, query, lang, name, turn):
    engine, robot, backend = guide
    goal = {"floor": "1F", "map_id": "test-map", "payload": {"target_id": "test-restroom"}}
    robot._bindings.update(restroom=goal, niandai={"floor": "1F", "payload": {"target_id": "wrong"}})
    start = engine.handle_text("hall", query)
    assert start.channel == "fast" and start.intent == "guide" and start.lang == lang
    assert name in start.reply and turn not in start.reply
    assert start.tool_calls == [{"name": "guide_to", "arguments": {"poi_id": "niandai"}}]
    assert start.tool_results[0]["target_poi"] == "restroom"
    assert engine.handle_text("hall", "停一下").tool_results[0]["paused"]
    assert robot.state.get_active_task()["poi_id"] == "niandai"
    resume = engine.handle_text("hall", "继续带路").tool_results[0]
    assert resume["ok"] and resume["poi_id"] == "niandai" and resume["target_poi"] == "restroom"
    assert [(c["poi_id"], c["goal"]) for c in backend.commands if c["cmd"] == "navigate"] == [("restroom", goal)] * 2
    assert not any(c["cmd"] in ("play_mcap", "play_tts") for c in backend.commands)
    backend.complete_nav(resume["task_id"])
    wait_for(lambda: robot.navigation_mode() == "dwelling")
    spoken, = [c["text"] for c in backend.commands if c["cmd"] == "play_tts"]
    assert turn in spoken and name in spoken
    assert not any(s in (start.reply + spoken).lower() for s in ("卫生间", "洗手间", "restroom", "トイレ", "화장실"))
    if lang == "zh":
        assert spoken == "请向正前方直走，到道路尽头右转即是年代厅。"
    assert [c["action_id"] for c in backend.commands if c["cmd"] == "play_mcap"] == ["point_front"]
    other = engine.handle_text("next", "带我去卫生间")
    assert other.tool_results[0]["already_here"] and "卫生间" in other.reply and "年代厅" not in other.reply
    again = engine.handle_text("again", query)
    assert again.tool_results[0]["already_here"] and again.reply == spoken
    assert sum(c["cmd"] == "navigate" for c in backend.commands) == 2


@pytest.mark.parametrize("pair", [["restroom", "niandai"], ["niandai", "restroom"]])
def test_niandai_colocated_tour_preserves_directions_in_either_order(guide, pair):
    _, robot, backend = guide
    robot._bindings["restroom"] = {"floor": "1F", "payload": {"target_id": "test-restroom"}}
    started = robot.start_lobby_tour([*pair, "front_desk"])
    assert started["ok"] and started["poi_ids"] == ["niandai", "front_desk"]
    assert started["target_poi"] == "restroom"
    assert [c["poi_id"] for c in backend.commands if c["cmd"] == "navigate"] == ["restroom"]


def test_niandai_rejects_a_separate_binding_wrong_floor_and_wrong_stop(guide):
    _, robot, backend = guide
    robot._bindings["niandai"] = {"floor": "1F", "payload": {"target_id": "wrong"}}
    assert robot.goto_poi("niandai")["error"] == "POI_UNBOUND"
    robot._bindings["restroom"] = {"floor": "2F"}
    assert robot.goto_poi("niandai")["error"] == "INVALID_BINDING"
    robot._pois["niandai"]["colocated_with"] = "elevator"
    assert robot.goto_poi("niandai")["error"] == "INVALID_BINDING"
    assert not any(c["cmd"] == "navigate" for c in backend.commands)


HECHENG_ARRIVAL = "您好，请从我左前方进入走廊，右转后一直往前走，走廊尽头左手边就是禾城会客厅啦"


@pytest.fixture
def hecheng_goal():
    # The synthetic map has a native named stop. No pose is supplied or inferred.
    return {
        "floor": "1F",
        "map_id": "123",
        "target": {"source": "map", "id": 21},
        "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
        "payload": {"map_id": "123", "target_id": 21, "guide_line_id": 0, "ackerman_mode": False},
    }


@pytest.mark.parametrize("query,lang,name,left,right", [
    ("请带我去一楼的禾城会客厅", "zh", "禾城会客厅", "左前方", "右转"),
    ("Take me to Hecheng Reception Room", "en", "Hecheng", "left", "right"),
    ("禾城応接室に案内してください", "ja", "応接室", "左", "右"),
    ("허청 응접실로 안내해 주세요", "ko", "허청", "왼쪽", "오른쪽"),
])
def test_hecheng_only_points_left_at_its_own_corridor_stop_after_resume(guide, hecheng_goal, query, lang, name, left, right):
    engine, robot, backend = guide
    robot._bindings["hecheng"] = hecheng_goal
    start = engine.handle_text("hall", query)
    assert start.channel == "fast" and start.intent == "guide" and start.lang == lang
    assert start.tool_calls == [{"name": "guide_to", "arguments": {"poi_id": "hecheng"}}]
    assert name in start.reply and left not in start.reply and right not in start.reply
    assert start.tool_results[0]["target_poi"] == "hecheng"
    assert engine.handle_text("hall", "停一下").tool_results[0]["paused"]
    resumed = engine.handle_text("hall", "继续带路").tool_results[0]
    assert resumed["ok"] and resumed["poi_id"] == resumed["target_poi"] == "hecheng"
    assert [(c["poi_id"], c["goal"]) for c in backend.commands if c["cmd"] == "navigate"] == [("hecheng", hecheng_goal)] * 2
    assert not any(c["cmd"] in ("play_tts", "play_mcap") for c in backend.commands)
    backend.complete_nav(resumed["task_id"])
    wait_for(lambda: robot.navigation_mode() == "dwelling")
    gesture, = [c for c in backend.commands if c["cmd"] == "play_mcap"]
    assert (gesture["action_id"], gesture["duration_ms"]) == ("point_left", 6770)
    spoken, = [c["text"] for c in backend.commands if c["cmd"] == "play_tts"]
    assert name in spoken and left in spoken and right in spoken
    if lang == "zh":
        assert spoken.rstrip("。") == HECHENG_ARRIVAL
    repeated = engine.handle_text("another", query)
    assert repeated.tool_results[0]["already_here"] and repeated.reply == spoken
    assert sum(c["cmd"] == "navigate" for c in backend.commands) == 2


def test_hecheng_retains_directions_but_suppresses_left_gesture_below_clearance(guide, hecheng_goal):
    engine, robot, backend = guide
    robot._bindings["hecheng"] = hecheng_goal
    start = engine.handle_text("hall", "带我去禾城会客厅")
    backend.mock_min_obstacle_m = 0.49
    backend.complete_nav(start.tool_results[0]["task_id"])
    wait_for(lambda: robot.navigation_mode() == "dwelling")
    assert not any(c["cmd"] == "play_mcap" for c in backend.commands)
    spoken, = [c["text"] for c in backend.commands if c["cmd"] == "play_tts"]
    assert spoken.rstrip("。") == HECHENG_ARRIVAL


@pytest.mark.parametrize("invalid", [
    "unbound", "wrong_floor", "wrong_target", "wrong_payload", "wrong_map", "wrong_top_map", "pose", "shared",
])
def test_hecheng_must_be_bound_to_the_registered_native_stop_before_dispatch(guide, hecheng_goal, invalid):
    _, robot, backend = guide
    if invalid != "unbound":
        robot._bindings["hecheng"] = hecheng_goal
    if invalid == "wrong_floor":
        hecheng_goal["floor"] = "2F"
    elif invalid == "wrong_target":
        hecheng_goal["target"]["id"] = 18
    elif invalid == "wrong_payload":
        hecheng_goal["payload"]["target_id"] = 18
    elif invalid == "wrong_map":
        hecheng_goal["payload"]["map_id"] = "456"
    elif invalid == "wrong_top_map":
        hecheng_goal["map_id"] = hecheng_goal["payload"]["map_id"] = "456"
    elif invalid == "pose":
        robot._bindings["hecheng"] = robot._bindings["elevator"]
    elif invalid == "shared":
        robot._pois["hecheng"]["colocated_with"] = "elevator"
    expected = "POI_UNBOUND" if invalid == "unbound" else "INVALID_BINDING"
    assert robot.goto_poi("hecheng")["error"] == expected
    assert robot.start_lobby_tour(["hecheng", "front_desk"])["error"] == expected
    assert robot.state.get_active_task() is None
    assert not any(c["cmd"] == "navigate" for c in backend.commands)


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


@pytest.mark.parametrize("query,key,level,name,spoken_level,landmark", [
    ("带我去云禾中餐厅", "yunhe", 12, "云禾中餐厅", "十二楼", "告示牌"),
    ("带我去禾小馆", "hexiaoguan", 12, "禾小馆平价海鲜餐厅", "十二楼", "告示牌"),
    ("带我去中餐包厢", "chinese_private", 12, "中餐包厢", "十二楼", "告示牌"),
    ("带我去云顶包厢", "yunding", 13, "云顶包厢", "十三楼", "告示牌"),
    ("请带我去十二号包间", "vip_12", 13, "由拳", "十三楼", "告示牌"),
    ("Take me to the Chinese restaurant", "yunhe", 12, "Yunhe", "twelfth", "notice board"),
    ("海鮮レストランに案内してください", "hexiaoguan", 12, "海鮮レストラン", "12階", "掲示板"),
    ("윈딩 별실로 안내해 주세요", "yunding", 13, "윈딩", "13층", "안내판"),
])
def test_dining_destination_survives_the_trip(guide, query, key, level, name, spoken_level, landmark):
    engine, robot, backend = guide
    result = engine.handle_text("guest", query)
    assert result.intent == "guide" and result.channel == "fast"
    assert name in result.reply and spoken_level in result.reply and landmark not in result.reply
    assert result.tool_calls == [{"name": "guide_to", "arguments": {"poi_id": "elevator", "dining_id": key}}]
    task = robot.state.get_active_task()
    assert task["target_poi"] == "elevator" and task["dining_id"] == key and task["dining_floor"] == level
    nav, = [c for c in backend.commands if c["cmd"] == "navigate"]
    assert nav["poi_id"] == "elevator" and nav["goal"] == robot._bindings["elevator"]
    assert not any(c["cmd"] == "play_tts" for c in backend.commands)
    backend.complete_nav(nav["task_id"])
    wait_for(lambda: robot.navigation_mode() == "dwelling")
    spoken, = [c["text"] for c in backend.commands if c["cmd"] == "play_tts"]
    assert name in spoken and spoken_level in spoken and landmark in spoken
    assert "嘉咖啡" not in spoken and "Jia Café" not in spoken
    assert any(c["cmd"] == "play_mcap" and c["action_id"] == "point_front" for c in backend.commands)
    # The next party can ask for different directions at the very same entrance.
    repeat = engine.handle_text("another", "带我去嘉咖啡")
    assert repeat.tool_results[0]["already_here"] and "十三楼" in repeat.reply and "嘉咖啡" in repeat.reply
    changed = engine.handle_text("other", "带我去禾小馆")
    assert changed.tool_results[0]["already_here"] and "十二楼" in changed.reply and "禾小馆" in changed.reply
    assert sum(c["cmd"] == "navigate" for c in backend.commands) == 1


@pytest.mark.parametrize("query,lang,name,left,forbidden", [
    ("请带我去曜大堂吧", "zh", "曜大堂吧", "左手边", ("电梯", "右转", "告示牌", "乘梯", "上楼")),
    ("Take me to the lobby bar", "en", "Yao Lobby Bar", "on your left", ("elevator", "right", "notice board")),
    ("ロビーバーに案内してください", "ja", "ヤオ・ロビーバー", "左手", ("エレベーター", "右", "掲示板")),
    ("로비 바로 안내해 주세요", "ko", "야오 로비 바", "왼쪽", ("엘리베이터", "오른쪽", "안내판")),
])
def test_lobby_bar_points_forward_and_gives_walking_directions_only_on_arrival(guide, query, lang, name, left, forbidden):
    engine, robot, backend = guide
    result = engine.handle_text("bar", query)
    assert result.channel == "fast" and result.intent == "guide" and result.lang == lang
    assert name in result.reply and left not in result.reply
    assert result.tool_calls == [{"name": "guide_to", "arguments": {"poi_id": "elevator", "dining_id": "lobby_bar"}}]
    task = robot.state.get_active_task()
    assert task["dining_id"] == "lobby_bar" and task["dining_floor"] == 1 and task["target_poi"] == "elevator"
    nav, = [c for c in backend.commands if c["cmd"] == "navigate"]
    assert nav["poi_id"] == "elevator" and nav["goal"] == robot._bindings["elevator"]
    assert not any(c["cmd"] in ("play_tts", "play_mcap") for c in backend.commands)
    backend.complete_nav(nav["task_id"])
    wait_for(lambda: robot.navigation_mode() == "dwelling")
    gesture, = [c for c in backend.commands if c["cmd"] == "play_mcap"]
    assert (gesture["action_id"], gesture["duration_ms"]) == ("point_front", 7480)
    spoken, = [c["text"] for c in backend.commands if c["cmd"] == "play_tts"]
    assert name in spoken and left in spoken
    assert all(word not in (result.reply + spoken).lower() for word in forbidden)
    if lang == "zh":
        assert spoken == "您好，请沿着我正前方的通道往前走，左手边就是曜大堂吧啦。祝您度过愉快的时光！"
    assert engine.fast_channel.already_here_reply("elevator", lang, "lobby_bar") == spoken


@pytest.mark.parametrize("query,key,expected", [
    ("带我去云禾中餐厅", "yunhe", ("云禾中餐厅", "十二楼")),
    ("带我去曜大堂吧", "lobby_bar", ("左手边", "曜大堂吧")),
    ("Take me to the Chinese restaurant", "yunhe", ("Yunhe", "twelfth")),
])
def test_guest_wait_preserves_entrance_binding_arrival_language_and_pointing(guide, query, key, expected):
    engine, robot, backend = guide
    result = engine.handle_text("guest", query)
    original = result.tool_results[0]
    assert engine.handle_text("guest", "先停一下").tool_results[0]["paused"]
    assert robot.state.get_active_task()["dining_id"] == key
    assert robot.state.get_active_task()["lang"] == result.lang
    assert not any(c["cmd"] in ("play_tts", "play_mcap") for c in backend.commands)
    new = engine.handle_text("guest", "继续带路").tool_results[0]
    assert new["ok"] and original["owner_id"] == new["owner_id"] and new["dining_id"] == key
    assert original["task_id"] != new["task_id"]
    assert [c["goal"] for c in backend.commands if c["cmd"] == "navigate"] == [robot._bindings["elevator"]] * 2
    backend.complete_nav(new["task_id"])
    wait_for(lambda: robot.navigation_mode() == "dwelling")
    spoken, = [c["text"] for c in backend.commands if c["cmd"] == "play_tts"]
    assert all(part in spoken for part in expected)
    assert [c["action_id"] for c in backend.commands if c["cmd"] == "play_mcap"] == ["point_front"]


def test_shared_entrance_switches_between_walking_and_elevator_without_moving_again(guide):
    engine, robot, backend = guide
    start = engine.handle_text("guest", "带我去云禾中餐厅")
    backend.complete_nav(start.tool_results[0]["task_id"])
    wait_for(lambda: robot.navigation_mode() == "dwelling")
    bar = engine.handle_text("guest", "带我去大堂吧")
    assert bar.tool_results[0]["already_here"] and "左手边" in bar.reply and "电梯" not in bar.reply
    elevator = engine.handle_text("guest", "带我去电梯")
    assert "右转" in elevator.reply and "左手边" not in elevator.reply and "大堂吧" not in elevator.reply
    cafe = engine.handle_text("guest", "带我去嘉咖啡")
    assert "十三楼" in cafe.reply and "右转" in cafe.reply and "大堂吧" not in cafe.reply
    assert sum(c["cmd"] == "navigate" for c in backend.commands) == 1


def test_lobby_bar_keeps_speech_but_blocks_pointing_below_arrival_clearance(guide):
    engine, robot, backend = guide
    start = engine.handle_text("guest", "带我去曜大堂吧")
    backend.mock_min_obstacle_m = 0.49
    backend.complete_nav(start.tool_results[0]["task_id"])
    wait_for(lambda: robot.navigation_mode() == "dwelling")
    assert not any(c["cmd"] == "play_mcap" for c in backend.commands)
    assert any(c["cmd"] == "play_tts" and "左手边" in c["text"] for c in backend.commands)


@pytest.mark.parametrize("query", ["请带我去云禾中餐厅", "带我去曜大堂吧"])
def test_transfer_uses_only_the_registered_entrance_and_its_interlocks(guide, query):
    engine, robot, backend = guide
    assert robot.goto_poi("lobby_bar")["error"] == "UNKNOWN_POI"
    for poi, key in (("front_desk", "yunhe"), ("front_desk", "lobby_bar"), ("restaurant", "lobby_bar"),
                     ("elevator", "restaurant"), ("elevator", "vip_4"), ("elevator", "unknown"), ("restaurant", "yunhe")):
        assert robot.goto_poi(poi, dining_id=key)["error"] == "INVALID_DINING_ROUTE"
    robot.state.set_motion_paused(True, "本地测试")
    assert engine.handle_text("guest", query).tool_results[0]["error"] == "MOTION_PAUSED"
    robot.state.set_motion_paused(False)
    for status, expected in (({"pose": {"floor": "2F"}}, "NON_1F_FLOOR"),
                             ({"pose": {"floor": None}}, "FLOOR_UNCONFIRMED"),
                             ({"estop": True}, "ESTOP_ACTIVE"), ({"charging": True}, "ROBOT_CHARGING")):
        saved = backend.mock_telemetry.copy()
        backend.mock_telemetry.update(status)
        result = engine.handle_text("guest", query)
        assert result.tool_results[0]["error"] == expected and "请随我来" not in result.reply
        backend.mock_telemetry = saved
    robot._bindings["elevator"]["target"]["source"] = "unconfirmed"
    assert engine.handle_text("guest", query).tool_results[0]["error"] == "INVALID_BINDING"
    assert not any(c["cmd"] == "navigate" for c in backend.commands)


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
