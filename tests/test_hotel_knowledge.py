"""Offline end-to-end regression sets. Never load local credentials, a real bridge or a production DB."""

from __future__ import annotations

from collections import Counter
from shutil import copyfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.linksoul_adapter import LinkSoulAdapter
from hotel_bot.dialogue.models import ToolCall
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.knowledge import HotelKnowledge
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import RobotService, arrival_prompt_text
from hotel_bot.state import AppState
from tools.build_hotel_knowledge import FAQ, OVERVIEW, TRAVEL, build, read_faq, read_paragraphs

REFERENCE = ROOT / "reference"
ORIGINALS = read_faq((REFERENCE / FAQ).read_bytes())

# One distinct spoken query per source row. No answers or alternate hotel facts in this list.
SPOKEN = {
    3: "未成年能自己住酒店吗", 4: "一张身份证能开两间房吗", 5: "入住人名字能改吗",
    6: "网上订房忘了写备注怎么办", 7: "拿护照能办入住吗", 8: "入住要刷脸吗",
    9: "凌晨两点到店算哪天", 10: "退房后能在大堂等人吗", 11: "能无接触退房吗",
    12: "续住一晚怎么算钱", 13: "客房里有牙刷吗", 14: "热水全天都有吗",
    15: "窗户能开吗", 16: "窗帘遮光效果怎么样", 17: "房间里有保险箱吗",
    18: "房间有蚊子怎么办", 19: "高楼层会被电梯吵到吗", 20: "能借充电器吗",
    21: "电视支持手机投屏吗", 22: "可以安排安静的房间吗", 23: "有没有婴儿床",
    24: "小朋友吃早饭怎么收费", 25: "小孩吃自助餐多高免费", 26: "早饭能外带吗",
    27: "我有忌口怎么办", 28: "包厢收开瓶费吗", 29: "早餐时间可以换吗",
    30: "酒店有减脂餐吗", 31: "停车能反复进出吗", 32: "外地车能停车吗",
    33: "酒店门口有公交站吗", 34: "能帮忙复印文件吗", 35: "前台能帮我收一下快递吗",
    36: "外卖能送上楼吗", 37: "洗衣房在几楼", 38: "可以借熨斗吗",
    39: "下雨天能借伞吗", 40: "会议室可以按小时租吗", 41: "开会有茶歇吗",
    42: "婚宴能自己找婚庆公司吗", 43: "公司团建有套餐吗", 44: "每天都打扫房间吗",
    45: "能临时打扫吗", 46: "酒店晚上有保安吗", 47: "客房里能抽烟吗",
    48: "可以开专票吗", 49: "网上订的房到店能开发票吗", 50: "突然不舒服怎么办",
    51: "半夜还能办理入住吗", 52: "陌生人在敲房门怎么办", 53: "有钟点房吗",
    54: "酒店每层楼都有什么", 55: "早饭几点开始", 56: "云禾中餐厅几点关门",
    57: "大堂吧几点开门", 58: "健身房几点开", 59: "前台全天有人吗",
    60: "下午茶要预约吗", 61: "深夜能送餐吗", 62: "自助晚餐几点到几点",
    63: "大堂吧在哪儿", 64: "四季宴会厅怎么走", 65: "年代厅在几层",
    66: "禾城会客厅在哪儿", 67: "菱舟厅在几楼", 68: "中兴厅在哪",
    69: "集贤厅在哪一层", 70: "科创厅在几楼", 71: "科圣厅在哪儿", 72: "智慧厅几楼",
    73: "云禾在哪", 74: "禾小馆在几楼", 75: "烟雨画楼在哪儿", 76: "二号包厢在哪",
    77: "VIP 3 在几楼", 78: "梅湾寻幽在哪", 79: "范蠡湖光在几楼",
    80: "七号包厢在哪儿", 81: "VIP8包厢几楼", 82: "乌镇听橹怎么走",
    83: "十号包厢在几层", 84: "菱洲映月在哪", 85: "云顶包厢在哪",
    86: "由拳包厢几楼", 87: "VIP13在哪儿",
}


@pytest.fixture(scope="module")
def env():
    cfg = Settings(root=ROOT, mock=True, voice_enabled=False, llm_api_key="")
    db = Database(":memory:")
    db.open()
    pois = cfg.load_pois()["pois"]
    state = AppState(db, pois=pois, mock=True)
    backend = MockRobotBackend()
    robot = RobotService(backend, state, db, pois=pois, auto_monitor=False)
    caller = Mock(return_value=("请向前台核实。", [], 0))
    now = [0.0]
    engine = DialogueEngine(
        fast_channel=FastChannel.from_files(cfg.fast_intents_path, cfg.pois_path),
        slow_channel=SlowChannel.from_settings(cfg, llm_caller=caller),
        asr_corrector=AsrCorrector.from_file(cfg.asr_corrections_path),
        robot_service=robot, state=state, db=db, clock=lambda: now[0],
    )
    try:
        yield SimpleNamespace(engine=engine, caller=caller, backend=backend, now=now, cfg=cfg, robot=robot)
    finally:
        robot.shutdown()
        db.close()


def test_generated_files_match_sources_and_shared_system_message(env):
    artifacts = build(REFERENCE)
    for path, contents in artifacts.items():
        assert (ROOT / path).read_bytes() == contents.encode()
    corpus = artifacts["config/hotel_knowledge.md"]
    assert corpus.strip() in env.engine.slow_channel.system_message
    assert len(ORIGINALS) == 85
    for row, (q, a) in ORIGINALS.items():
        assert f"### FAQ {row:03}\n问：{q}\n答：{a}\n" in corpus
    for file, title, count in ((OVERVIEW, "概况", 55), (TRAVEL, "攻略", 65)):
        paragraphs = read_paragraphs((REFERENCE / file).read_bytes())
        assert len(paragraphs) == count
        for n, text in paragraphs.items():
            if file == OVERVIEW and n == 19:
                assert text in artifacts["docs/KNOWLEDGE-CONFLICTS.md"]
                assert "周日至周四" not in corpus and text[text.index("餐品"):] in corpus
            else:
                assert f"【{title} P{n:02}】{text}" in corpus
    assert not any(s in corpus for s in ("唯一宴会厅", "大堂会议室", "迎宾点", "自助入住机", "没有4号包厢"))
    assert all(s in corpus for s in ("面积750平方", "面积180平方", "面积50平方", "南湖厅", "菱舟会客厅"))


def test_fast_and_slow_read_identical_updates_without_editing_rules(env, tmp_path):
    settings = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    settings.fast_intents_path.parent.mkdir(parents=True, exist_ok=True)
    for path in (env.cfg.fast_intents_path, env.cfg.pois_path, env.cfg.prompts_path):
        copyfile(path, settings.fast_intents_path.parent / path.name)
    revised = env.cfg.load_knowledge_text().replace(ORIGINALS[37][1], "临时样本，用于验证两通道同步。")
    (settings.fast_intents_path.parent / "hotel_knowledge.md").write_bytes(revised.encode())
    fast = FastChannel.from_files(settings.fast_intents_path, settings.pois_path)
    slow = SlowChannel.from_settings(settings, llm_caller=env.caller)
    assert fast.match("洗衣房在几楼").reply == "临时样本，用于验证两通道同步。"
    assert fast.match("洗衣房在几楼").reply in slow.system_message
    assert ORIGINALS[37][1] not in slow.system_message


@pytest.mark.parametrize("cohort", ["original", "spoken"])
def test_every_source_row_hits_the_right_shortcut(env, cohort):
    assert set(SPOKEN) == set(ORIGINALS)
    counts = Counter()
    before = env.caller.call_count
    for row, (question, answer) in ORIGINALS.items():
        text = question if cohort == "original" else f"您好，请问{SPOKEN[row]}呀？"
        turn = env.engine.handle_text(f"{cohort}-{row}", text)
        assert turn.channel == "fast" and not turn.tool_calls, (row, text, turn)
        assert turn.faq_id == ("breakfast_hours" if row == 55 else f"faq_{row:03}"), (row, turn)
        counts[turn.intent] += 1
        if row == 27:
            assert "交叉接触" in turn.reply and "无对应过敏原" not in turn.reply
        elif row in (35, 36):
            assert "私下" in turn.reply and "我不能代送" in turn.reply
        elif row == 50:
            assert "120" in turn.reply and "药品" not in turn.reply
        elif row == 52:
            assert "不要开门" in turn.reply and "不能代" in turn.reply
        elif row == 64:
            assert "四季" in turn.reply and "一楼" in turn.reply and "需要" in turn.reply
        else:
            assert answer in turn.reply
    assert counts == {"faq": 82, "emergency": 2, "guide_offer": 1}
    assert env.caller.call_count == before


CLARIFICATIONS = [
    ("会议室在哪", "厅名"), ("带我去会议厅", "楼层"), ("带我去宴会厅", "楼层"),
    ("大厅会议室怎么走", "楼层"), ("大堂会议室在哪", "厅名"),
    ("我想知道会议室在哪", "厅名"), ("Take me to a meeting room on floor two", "floor 2"),
    ("I want to go to the restaurant", "floor"), ("レストランに行きたい", "階"),
    ("회의실에 가고 싶어요", "층"),
    ("一楼会议室怎么走", "禾城会客厅"), ("带我去二楼会议室", "菱舟会客厅"),
    ("带我去会客厅", "厅名"), ("带我去一楼会客厅", "禾城会客厅"),
    ("二楼的会议室在哪里", "智慧厅"), ("13楼会议室在哪里", "南湖厅"),
    ("带我去十三楼会议厅", "南湖厅"), ("带我去餐厅", "哪家"), ("12楼餐厅怎么走", "禾小馆"),
    ("Where is the meeting room?", "floor"), ("Take me to the conference hall on the second floor", "floor 2"),
    ("Take me to the reception room", "floor"),
    ("Take me to the ballroom", "floor"), ("Please take me to the restaurant", "floor"),
    ("Where is the 12F restaurant?", "floor 12"),
    ("会議室はどこですか", "階"), ("2階の会議室に案内してください", "2階"),
    ("宴会場はどこですか", "階"), ("レストランはどこですか", "階"),
    ("회의실은 어디에 있나요", "층"), ("13층 회의장으로 안내해 주세요", "13층"),
    ("연회장으로 안내해 주세요", "층"), ("레스토랑은 어디에 있나요", "층"),
    ("십삼층 회의실은 어디에 있나요", "13층"),
]


@pytest.mark.parametrize("text,expected", CLARIFICATIONS)
def test_generic_places_never_create_a_pending_route(env, text, expected):
    result = env.engine.handle_text("ambiguous", text)
    assert result.intent == "clarify" and expected in result.reply and not result.tool_calls
    assert env.engine.fast_channel.pop_pending_guide("ambiguous", now=env.now[0]) is None
    if "一楼" not in text:
        assert "四季" not in result.reply
    if "12楼" in text:
        assert "云禾" in result.reply and "嘉咖啡" not in result.reply


@pytest.mark.parametrize("text,poi", [
    ("请带我去四季国际宴会厅", "ballroom"), ("带我去四级国际艳会厅", "ballroom"),
    ("Take me to the Four Seasons International Ballroom", "ballroom"),
    ("フォーシーズンズ宴会場に案内してください", "ballroom"),
    ("포시즌스 연회장으로 안내해 주세요", "ballroom"),
    ("请带我去一楼的年代厅", "niandai"), ("帮我导航到年代厅", "niandai"),
    ("Take me to Nian Dai Hall", "niandai"), ("ニエンダイホールに案内してください", "niandai"),
    ("녠다이 홀로 안내해 주세요", "niandai"),
    ("带我去禾城会客厅", "hecheng"), ("带我去一楼禾城会客厅", "hecheng"),
    ("帮我导航到禾城会客厅", "hecheng"), ("Take me to Hecheng Hall", "hecheng"),
    ("Guide me to the Hecheng Lounge", "hecheng"), ("Take me to reception", "front_desk"),
    ("ホーチョン応接室に案内してください", "hecheng"), ("허청홀로 안내해 주세요", "hecheng"),
    ("带我去13楼嘉咖啡西餐厅", "restaurant"), ("Guide me to Jia Café", "restaurant"),
    ("ジア・カフェに案内してください", "restaurant"), ("자 카페로 안내해 주세요", "restaurant"),
])
def test_named_routes_are_still_available(env, text, poi):
    result = env.engine.fast_channel.match(env.engine.asr_corrector.normalize(text))
    assert result and result.intent == "guide" and result.poi_id == poi


@pytest.mark.parametrize("text,key", [
    ("我要去中餐厅", "yunhe"), ("麻烦你带我去云禾中餐厅吃饭", "yunhe"),
    ("我要去云禾，带我到电梯口", "yunhe"), ("带我去云河中餐厅", "yunhe"),
    ("你能带我去禾小馆吗", "hexiaoguan"), ("你能帮我带路去云禾中餐厅吗", "yunhe"),
    ("我要去中餐厅，麻烦把我带到电梯口", "yunhe"), ("带我去云禾的包厢", "chinese_private"),
    ("请带我去十二楼的禾小馆平价海鲜餐厅", "hexiaoguan"), ("能带我去和小馆吗", "hexiaoguan"),
    ("帮我导航到海鲜餐厅", "hexiaoguan"), ("去中餐包间", "chinese_private"),
    ("去云禾中餐厅的包厢", "chinese_private"), ("送我到云顶包厢", "yunding"),
    ("Take me to the Chinese restaurant", "yunhe"), ("Please take me to He Xiaoguan", "hexiaoguan"),
    ("Guide me to the Yunding private dining room", "yunding"), ("Take me to private dining room 12", "vip_12"),
    ("中華レストランの個室に案内してください", "chinese_private"),
    ("12층 중식 레스토랑으로 안내해 주세요", "yunhe"), ("해산물 식당으로 안내해 주세요", "hexiaoguan"),
    ("带我去曜大堂吧", "lobby_bar"), ("带我去1楼大堂吧", "lobby_bar"),
    ("帮我导航到耀大堂吧", "lobby_bar"), ("能带我去一楼的曜大堂吧吗", "lobby_bar"),
    ("Take me to Yao Lobby Bar", "lobby_bar"), ("ロビーバーに案内してください", "lobby_bar"),
    ("로비 바로 안내해 주세요", "lobby_bar"),
])
def test_dining_routes_are_local_and_never_substitute_jia(env, text, key):
    fast = env.engine.fast_channel
    normalized = env.engine.asr_corrector.normalize(text)
    result = fast.match(normalized, session_id=text)
    assert result and result.intent == "guide" and result.poi_id == "elevator" and result.dining_id == key
    for wrong in ("restaurant", "elevator", "front_desk"):
        assert not fast.allows_navigation(normalized, ToolCall("guide_to", {"poi_id": wrong}))


def test_yunhe_stutter_keeps_full_name_and_uses_the_named_route(env):
    corrector = env.engine.asr_corrector
    fast = env.engine.fast_channel
    for raw in ("带我去云云禾中餐厅。", "带我去云云河中餐厅。", "带我去云云云禾中餐厅。"):
        normalized = corrector.normalize(raw)
        assert normalized == "带我去云禾中餐厅。"
        assert corrector.normalize(normalized) == normalized
        route = fast.match(normalized, session_id=raw)
        assert (route.intent, route.poi_id, route.dining_id) == ("guide", "elevator", "yunhe")
    for untouched in ("带我去银河中餐厅", "银河餐厅在哪里", "云云", "云云禾", "银河中餐厅的包厢"):
        assert corrector.normalize(untouched) == untouched


@pytest.mark.parametrize("text,poi,dining", [
    ("请带我去十二楼的银河中餐厅。", "elevator", "yunhe"),
    ("带我去和成会客厅。", "hecheng", None),
    ("请带我去一楼的年代听。", "niandai", None),
])
@pytest.mark.parametrize("reason", ["过期", "换话题", "拒绝", "停车", "版本变化"])
def test_suspected_mishearing_requires_a_fresh_local_confirmation(env, reason, text, poi, dining):
    fast = env.engine.fast_channel
    sid = poi + reason
    match = fast.match(text, session_id=sid, revision="a", now=10)
    assert (match.intent, match.poi_id, match.dining_id) == ("guide_offer", poi, dining)
    assert not fast.is_explicit_guide_command(text) and not fast.is_named_redirect(text, match)
    assert not fast.allows_navigation(text, ToolCall("guide_to", {"poi_id": poi}))
    assert not fast.match("是的", session_id="unrelated", revision="a", now=11)
    if reason in ("换话题", "拒绝", "停车"):
        reply = {"换话题": "早餐几点", "拒绝": "不用了", "停车": "停一下"}[reason]
        fast.match(reply, session_id=sid, revision="a", now=12)
    result = fast.match("是的", session_id=sid, revision="b" if reason == "版本变化" else "a",
                        now=30.01 if reason == "过期" else 13)
    assert not result or result.intent != "guide"
    assert fast.pop_pending_guide(sid, now=14) is None


@pytest.mark.parametrize("text", [
    "银河中餐厅在哪里", "带我去十三楼的银河中餐厅", "带我去银河中餐厅旁边的电梯", "银河中餐厅",
    "别带我去银河中餐厅", "“带我去银河中餐厅”怎么说", "带我去银河中餐厅还是禾小馆",
    "带我去银河中餐厅的包厢", "带我去银河餐厅", "带我去星河中餐厅", "带我去银河中餐厅，然后去前台",
    "云云禾中餐厅在哪儿", "不要带我去云云禾中餐厅", "带我去十三楼的云云禾中餐厅",
    "带我去云云禾中餐厅，晚餐几点开始", "带我去云云禾中餐厅对面的店",
])
def test_yunhe_corrections_never_arm_unrelated_or_qualified_requests(env, text):
    fast = env.engine.fast_channel
    normalized = env.engine.asr_corrector.normalize(text)
    match = fast.match(normalized, session_id=text)
    assert not match or match.intent not in ("guide", "guide_offer", "guide_tour")
    assert fast.pop_pending_guide(text) is None
    for pid in ("restaurant", "elevator", "front_desk"):
        assert not fast.allows_navigation(normalized, ToolCall("guide_to", {"poi_id": pid}))


def test_each_official_private_room_uses_its_own_faq_floor(env):
    fast = env.engine.fast_channel
    for row in (*range(75, 85), 86, 87):
        question, answer = ORIGINALS[row]
        name = question.split("在哪里")[0]
        number = name.split("号")[0]
        title = name.split("号")[1].removeprefix("包厢")
        for alias in (name, f"VIP {number}", f"{number}号包间", title):
            result = fast.match("带我去" + alias, session_id=f"room-{row}")
            assert result and result.intent == "guide" and result.dining_id == f"vip_{number}", alias
            venue = fast.knowledge.dining[result.dining_id]
            assert name in result.reply and f"{venue.floor}楼" in answer
    assert "vip_4" not in fast.knowledge.dining


def test_a_faq_change_updates_departure_and_arrival_without_editing_the_poi_table(env):
    question, answer = ORIGINALS[74]
    original = f"问：{question}\n答：{answer}"
    corpus = env.cfg.load_knowledge_text().replace(original, f"问：{question}\n答：酒店15楼")
    knowledge = HotelKnowledge(corpus, {})
    fast = FastChannel(env.cfg.load_fast_intents(), env.cfg.load_pois(), knowledge)
    result = fast.match("带我去禾小馆")
    assert result.poi_id == "elevator" and "十五楼" in result.reply
    arrival = arrival_prompt_text("elevator", "zh", dining=knowledge.dining[result.dining_id])
    assert "十五楼" in arrival and "禾小馆" in arrival
    assert fast.match("带我去十二楼的禾小馆").intent == "clarify"


def test_bar_walk_requires_the_source_floor_to_match_the_entrance(env, monkeypatch):
    question, answer = ORIGINALS[63]
    corpus = env.cfg.load_knowledge_text().replace(f"问：{question}\n答：{answer}", f"问：{question}\n答：酒店2楼")
    knowledge = HotelKnowledge(corpus, {})
    fast = FastChannel(env.cfg.load_fast_intents(), env.cfg.load_pois(), knowledge)
    result = fast.match("带我去曜大堂吧")
    assert result.intent == "information_only" and not result.poi_id and "二楼" in result.reply
    with pytest.raises(ValueError):
        fast.set_pending_guide("bar", "elevator", dining_id="lobby_bar")
    monkeypatch.setattr(env.robot, "_knowledge", knowledge)
    assert env.robot.goto_poi("elevator", dining_id="lobby_bar")["error"] == "INVALID_DINING_ROUTE"


@pytest.mark.parametrize("query", [
    "曜大堂吧在哪里", "大堂吧怎么走", "大堂吧几点开门", "Where is the lobby bar?",
    "ロビーバーはどこですか", "로비 바는 어디에 있나요",
])
def test_bar_information_does_not_arm_a_walk(env, query):
    result = env.engine.handle_text(query, query)
    assert result.intent == "faq" and not result.tool_calls and result.reply
    assert env.engine.fast_channel.pop_pending_guide(query, now=env.now[0]) is None


@pytest.mark.parametrize("turns,key", [
    (("带我去餐厅", "十二楼", "禾小馆"), "hexiaoguan"),
    (("带我去吃饭", "云禾中餐厅"), "yunhe"),
    (("带我去吃饭", "去十二楼的", "禾小馆"), "hexiaoguan"),
    (("带我去十二楼的餐厅", "云禾"), "yunhe"),
    (("带我去餐厅", "嘉咖啡"), "restaurant"),
    (("带我去包厢", "12号"), "vip_12"),
    (("云顶包厢在哪里", "带我去吧"), "yunding"),
    (("带我去餐厅", "一楼", "大堂吧"), "lobby_bar"),
    (("曜大堂吧在哪里", "带我去吧"), "lobby_bar"),
    (("带我去吃早饭",), "restaurant"),
])
def test_resolve_a_dining_selection_then_confirm_once(env, turns, key):
    engine = env.engine
    sid = "/".join(turns)
    before = env.caller.call_count
    for text in turns:
        response = engine.handle_text(sid, text)
        assert response.channel == "fast" and not response.tool_calls
    assert response.intent == "guide_offer" and "通道口" in response.reply
    if key == "lobby_bar":
        assert "曜大堂吧" in response.reply and "电梯" not in response.reply
    else:
        assert "电梯通道口" in response.reply
    env.now[0] += 20
    go = engine.handle_text(sid, "好的")
    assert go.intent == "guide" and go.tool_results[0]["target_poi"] == "elevator"
    assert go.tool_results[0].get("dining_id", go.tool_results[0]["poi_id"]) == key
    if key == "lobby_bar":
        assert "曜大堂吧" in go.reply and "电梯" not in go.reply
    assert env.caller.call_count == before
    assert engine.fast_channel.pop_pending_guide(sid, now=env.now[0]) is None
    env.robot.cancel_nav(return_origin=False)


@pytest.mark.parametrize("turns,confirmation,key", [
    (("带我去一家餐厅", "十二楼", "中餐厅"), "带路吧", "yunhe"),
    (("Take me to a restaurant", "floor 12", "Yunhe"), "yes", "yunhe"),
    (("レストランに行きたい", "12階", "海鮮レストラン"), "はい", "hexiaoguan"),
    (("식당에 가고 싶어요", "12층", "중식당"), "네", "yunhe"),
    (("Take me to a restaurant", "first floor", "Yao Lobby Bar"), "yes", "lobby_bar"),
    (("ロビーバーに行きたいです",), "はい", "lobby_bar"),
    (("로비 바에 가고 싶어요",), "네", "lobby_bar"),
])
def test_four_language_dining_selections_are_preserved(env, turns, confirmation, key):
    sid = f"selection-{confirmation}"
    for text in turns:
        result = env.engine.handle_text(sid, text)
        assert result.channel == "fast" and not result.tool_calls
    assert result.intent == "guide_offer"
    result = env.engine.handle_text(sid, confirmation)
    assert result.tool_results[0]["dining_id"] == key
    assert result.tool_results[0]["target_poi"] == "elevator"
    env.robot.cancel_nav(return_origin=False)


@pytest.mark.parametrize("venue", ["云禾", "曜大堂吧"])
def test_dining_pending_guide_expires_isolated_and_clears_on_voice_decline(env, venue):
    engine = env.engine
    adapter = LinkSoulAdapter(env.cfg, engine, clock=lambda: env.now[0])
    for case in ("过期", "换话题", "拒绝", "求救"):
        sid = venue + "-" + case
        engine.handle_text(sid, "带我去餐厅")
        assert engine.handle_text(sid, venue).intent == "guide_offer"
        assert not engine.handle_text("another-guest", "好的").tool_calls
        if case == "过期":
            env.now[0] += 20.01
        elif case == "换话题":
            engine.handle_text(sid, "早餐几点")
        elif case == "拒绝":
            assert adapter.process_text_event(sid, "stop", "不用了", Mock()) == "interrupted"
        else:
            assert engine.handle_text(sid, "有人晕倒了").intent == "emergency"
        assert not engine.handle_text(sid, "好").tool_calls
    engine.handle_text("expired-selection", "带我去餐厅")
    env.now[0] += 90.01
    assert engine.handle_text("expired-selection", "禾小馆").intent != "guide_offer"


@pytest.mark.parametrize("turns", [
    ("带我去餐厅", "十三楼", "云禾中餐厅"),
    ("带我去12楼的包厢", "十二号"),
    ("带我去十二楼餐厅", "带我去云顶包厢"),
    ("带我去十二楼餐厅", "曜大堂吧"),
])
def test_conflicting_dining_selection_cannot_create_a_pending_guide(env, turns):
    sid = "conflict-" + turns[-1]
    for text in turns:
        response = env.engine.handle_text(sid, text)
        assert response.intent == "clarify" and not response.tool_calls
    assert not env.engine.handle_text(sid, "好的").tool_calls


@pytest.mark.parametrize("text", [
    "带我去12楼嘉咖啡", "带我去13楼云禾中餐厅", "带我去L12的嘉咖啡", "带我去12楼的12号包厢",
    "带我去L2的四季国际宴会厅", "带我去F2的前台", "带我去二F四季国际宴会厅",
    "别送我去嘉咖啡", "我没说要去西餐厅", "别领我去四季国际宴会厅", "别送我去云禾",
    "带我去附近的西餐厅", "带我去嘉咖啡旁边的商店", "带我去其他西餐厅", "带我去前台旁边的沙发",
    "带我去别家西餐厅", "带我去星光西餐厅", "带我去西餐厅旁的电梯",
    "带我去云禾旁边的酒店", "带我去4号包厢", "带我去VIP99", "带我去包厢",
    "带我去云禾还是禾小馆", "云禾中餐厅几点开门", "如果我要去中餐厅应该怎么走",
    "去二楼的曜大堂吧", "不要带我去大堂吧", "带我去曜大堂吧旁边的电梯", "带我去曜大堂吧和前台",
    "带我去大堂吧还是云禾", "带我去曜大堂吧，下午茶几点开始", "Take me to the lobby bar on the 12th floor",
    "Take me to the shop next to Jia Cafe", "ジア・カフェの隣の売店に案内してください", "자 카페 옆 가게로 안내해 주세요",
])
def test_dining_and_landmark_guardrails_cover_both_channels(env, text):
    fast = env.engine.fast_channel
    normalized = env.engine.asr_corrector.normalize(text)
    result = fast.match(normalized, session_id=text)
    assert not result or result.intent not in ("guide", "guide_offer", "guide_tour")
    assert fast.pop_pending_guide(text) is None
    for pid in ("restaurant", "elevator", "ballroom", "front_desk"):
        assert not fast.allows_navigation(normalized, ToolCall("guide_to", {"poi_id": pid})), text


@pytest.mark.parametrize("text,expected", [
    ("What are the breakfast hours?", "10:30"), ("朝食は何時からですか", "10:30"),
    ("조식 몇 시예요", "10:30"), ("Where is the Chinese restaurant?", "12"),
    ("中華レストランはどこですか", "12階"), ("중식 레스토랑은 어디에 있나요", "12층"),
])
def test_translated_lookups(env, text, expected):
    turn = env.engine.handle_text("translated", text)
    assert turn.channel == "fast" and expected in turn.reply and not turn.tool_calls


@pytest.mark.parametrize("text,expected", [
    ("有人晕倒了，前台在哪里？", "120"), ("帮我叫救护车，前台在哪里", "120"),
    ("帮我叫一二零，前台在哪里", "120"), ("帮我叫一一零，前台在哪", "报警"),
    ("有人摔倒了前台在哪里", "120"), ("前台在哪有人晕了", "120"), ("我朋友不舒服，能带我去前台吗", "120"),
    ("有个客人倒地不起，前台在哪", "120"), ("着火了，前台在哪", "消防"),
    ("有陌生人敲门，前台在哪", "不要开门"), ("我在大堂被骚扰了，带我去前台", "报警"),
    ("Call an ambulance, where is the front desk?", "120"), ("救急車を呼んで、フロントはどこ", "120"),
    ("구급차 불러 주세요. 프런트는 어디에 있나요?", "120"),
])
def test_urgent_help_wins_even_with_pending_offer(env, text, expected):
    env.engine.handle_text("urgent", "前台在哪里")
    r = env.engine.handle_text("urgent", text)
    assert r.intent == "emergency" and expected in r.reply and not r.tool_calls
    assert env.engine.fast_channel.pop_pending_guide("urgent", now=env.now[0]) is None
    if "大堂" in text:
        assert "开门" not in r.reply and "内线" not in r.reply


def test_urgent_voice_request_during_escort_and_echo(env):
    adapter = LinkSoulAdapter(env.cfg, env.engine, clock=lambda: env.now[0])
    adapter._get_nav_mode = lambda: "outbound"
    response = Mock()
    assert adapter.process_text_event("v", "voice", "帮我叫救护车，前台在哪里", response) == "replied"
    reply = response.on_llm_item_delta.call_args.args[-1]
    assert "120" in reply
    assert adapter.process_text_event("v", "echo", reply, response, captured_during_tts=True) == "ignored_echo"


SLOW_CASES = [
    "明天早餐几点，能带走吗？", "前台在哪里，早餐怎么收费？", "1.2米的小孩早餐要多少钱？",
    "早餐时间可以换到十一点吗", "12楼餐厅和13楼餐厅有什么区别", "餐厅有适合过敏小孩的菜吗",
    "室内恒温泳池收费吗", "4号包厢在哪", "充电车位充电免费吗", "自助入住机能刷护照吗",
    "我住三晚，几点退房？", "今晚有几间套房，多少钱一晚？", "这周五早上十点十五还可以吃早餐吗",
    "带孩子游嘉兴只有半天，帮我推荐路线", "南湖厅面积多大", "一楼有哪些会议室，分别多大",
    "会议室和餐厅在哪", "带我去餐厅吃素食", "带我去四季国际宴会厅和年代厅",
    "前台在哪早餐能打包吗", "能带我去前台办理入住需要带什么证件", "带我去四季A厅",
    "How many meeting rooms are on the second floor?", "朝食後に子供と観光したいです", "오늘 두 명이 먹을 식당을 추천해 주세요",
]


@pytest.mark.parametrize("text", SLOW_CASES)
def test_modifiers_unknowns_and_composites_reach_model_intact(env, text):
    before = env.caller.call_count
    r = env.engine.handle_text("qualified", text)
    assert r.channel == "slow" and env.caller.call_count == before + 1
    messages = env.caller.call_args.args[0]
    assert messages[-1]["content"].endswith(text)
    assert "FAQ 009 仅限" in messages[0]["content"] and "未收录" in messages[0]["content"]


def test_known_unknowns_checkout_and_official_scope(env):
    for text in ("几点退房", "Wi-Fi密码是多少", "今天房价", "What time is checkout?"):
        r = env.engine.handle_text("unknown", text)
        assert r.channel == "fast" and "12" not in r.reply and not r.tool_calls
    midnight = env.engine.handle_text("late", "凌晨三点入住算哪天")
    assert midnight.faq_id == "faq_009" and "00:00-06:00" in midnight.reply and "次日" in midnight.reply
    pois = env.cfg.load_pois()["pois"]
    assert len(pois) == 11 and len({p.get("colocated_with") or p["poi_id"] for p in pois}) == 8
    hall = next(p for p in pois if p["poi_id"] == "hecheng")
    assert hall["name_zh"] == "禾城会客厅" and hall["floor"] == "1F" and not hall.get("colocated_with")
    assert hall["required_map_point_id"] == 21
    tools = env.engine.slow_channel.tools
    enum = tools[0]["function"]["parameters"]["properties"]["poi_id"]["enum"]
    assert len(enum) == 10 and {"niandai", "hecheng"} <= set(enum) and "charging_station" not in enum


def test_niandai_does_not_override_a_previous_floor_or_authorize_a_substitute(env):
    fast = env.engine.fast_channel
    assert env.engine.handle_text("hall-floor", "带我去二楼会议室").intent == "clarify"
    response = env.engine.handle_text("hall-floor", "带我去年代厅")
    assert response.intent == "clarify" and "2楼" in response.reply and not response.tool_calls
    for wrong in ("restroom", "ballroom", "elevator"):
        assert not fast.allows_navigation("带我去年代厅", ToolCall("guide_to", {"poi_id": wrong}))
    assert fast.match("年代厅在哪里").faq_id == "faq_065"
    assert fast.pop_pending_guide("hall-floor") is None


def test_hecheng_respects_the_previous_floor_and_never_uses_another_hall_or_the_front_desk(env):
    fast = env.engine.fast_channel
    before = len(env.backend.commands)
    assert env.engine.handle_text("hall-floor", "带我去二楼会议室").intent == "clarify"
    response = env.engine.handle_text("hall-floor", "带我去禾城会客厅")
    assert response.intent == "clarify" and "2楼" in response.reply and not response.tool_calls
    assert fast.pop_pending_guide("hall-floor") is None
    location = env.engine.handle_text("location", "禾城会客厅在哪里")
    assert location.faq_id == "faq_066" and not location.tool_calls
    assert not any(c["cmd"] == "navigate" for c in env.backend.commands[before:])
    for text in ("带我去禾城会客厅", "Take me to Hecheng Reception Room"):
        assert fast.allows_navigation(text, ToolCall("guide_to", {"poi_id": "hecheng"}))
        for wrong in ("front_desk", "niandai", "restroom", "ballroom", "elevator"):
            assert not fast.allows_navigation(text, ToolCall("guide_to", {"poi_id": wrong}))
        assert not fast.allows_navigation(text, ToolCall("guide_tour", {"poi_ids": ["hecheng", "front_desk"]}))
    for pid in ("front_desk", "hecheng"):
        assert not fast.allows_navigation("Take me to the reception room", ToolCall("guide_to", {"poi_id": pid}))


@pytest.mark.parametrize("text,stops", [
    ("Take me to Hecheng Reception Room then to reception", ["hecheng", "front_desk"]),
    ("Take me to reception then to Hecheng Reception Room", ["front_desk", "hecheng"]),
])
def test_hecheng_and_a_separately_requested_reception_stop_require_clarification(env, text, stops):
    fast = env.engine.fast_channel
    assert not fast.allows_navigation(text, ToolCall("guide_tour", {"poi_ids": stops}))
    assert not fast.allows_navigation(text, ToolCall("guide_tour", {"poi_ids": stops[::-1]}))
    for pid in stops:
        assert not fast.allows_navigation(text, ToolCall("guide_to", {"poi_id": pid}))


def test_all_hall_candidates_require_confirmation_and_keep_named_directions(env):
    fast = env.engine.fast_channel
    candidates = env.cfg.load_fast_intents()["guide"]["meeting_name_candidates"]
    assert {"和成会客厅", "和城会客厅", "合成会客厅", "合诚会客厅"} <= set(candidates["hecheng"])
    assert {"年代听", "年带厅"} <= set(candidates["niandai"])
    for pid, (name, stop, faq) in {
        "hecheng": ("禾城会客厅", "走廊入口", "faq_066"),
        "niandai": ("年代厅", "走一段", "faq_065"),
    }.items():
        for variant in candidates[pid]:
            text = f"带我去{variant}。"
            assert env.engine.asr_corrector.normalize(text) == text
            offer = fast.match(text, session_id=variant, now=0)
            assert (offer.intent, offer.poi_id) == ("guide_offer", pid)
            assert name in offer.reply and "一楼" in offer.reply and stop in offer.reply and "？" in offer.reply
            assert not fast.is_explicit_guide_command(text)
            assert not fast.allows_navigation(text, ToolCall("guide_to", {"poi_id": pid}))
            confirmed = fast.match("是的。", session_id=variant, now=10)
            assert (confirmed.intent, confirmed.poi_id) == ("guide", pid)
            assert name in confirmed.reply and stop in confirmed.reply
            assert fast.pop_pending_guide(variant, now=11) is None
            lookup = fast.match(f"请问{variant}在哪儿？", session_id=variant, now=12)
            assert lookup.faq_id == faq and name in lookup.reply and "一楼" in lookup.reply
            assert fast.pop_pending_guide(variant, now=13) is None
            bare = fast.match(f"{variant}。", session_id=variant, now=14)
            assert bare.faq_id == faq and name in bare.reply and "带您" not in bare.reply
            assert fast.pop_pending_guide(variant, now=15) is None


@pytest.mark.parametrize("text", [
    "和成会客厅", "年代听", "带我去和省会城市，带我去和。", "带我去和成会客厅A厅",
    "和成会客厅面积多少", "不要带我去年代听", "明天带我去和成会客厅", "“带我去和成会客厅”怎么说",
    "带我去二楼的和成会客厅", "带我去12楼年代听", "带我去楼上的年带厅", "带我去和成会客厅旁边的前台",
    "带我去和成会客听和电梯", "带我去前台和年代听", "带我去年代听还是禾城会客厅",
    "先去和成会客厅再去前台", "带我去和成会客厅，然后去年代听", "带我去和成会客厅的包厢",
])
def test_hall_candidates_never_authorize_other_targets_or_qualified_requests(env, text):
    fast = env.engine.fast_channel
    normalized = env.engine.asr_corrector.normalize(text)
    result = fast.match(normalized, session_id=text)
    assert not result or result.intent not in ("guide", "guide_offer", "guide_tour")
    assert fast.pop_pending_guide(text) is None
    for pid in ("hecheng", "niandai", "front_desk", "restroom", "elevator"):
        assert not fast.allows_navigation(normalized, ToolCall("guide_to", {"poi_id": pid}))


@pytest.mark.parametrize("text", ["带我去和成会客厅。", "帮我导航到年代听。"])
def test_hall_candidate_respects_the_previous_floor(env, text):
    sid = "conflict-" + text
    assert env.engine.handle_text(sid, "带我去二楼会议室").intent == "clarify"
    result = env.engine.handle_text(sid, text)
    assert result.intent == "clarify" and "2楼" in result.reply and not result.tool_calls
    assert env.engine.fast_channel.pop_pending_guide(sid, now=env.now[0]) is None


@pytest.mark.parametrize("text", [
    "带我去禾城会餐厅", "带我去禾城", "Take me to Hecheng",
    "ホーチョンに案内してください", "허청으로 안내해 주세요",
])
def test_hecheng_is_not_authorized_by_a_partial_or_similar_name(env, text):
    fast = env.engine.fast_channel
    normalized = env.engine.asr_corrector.normalize(text)
    result = fast.match(normalized)
    assert not result or result.intent not in ("guide", "guide_offer", "guide_tour")
    assert not fast.allows_navigation(normalized, ToolCall("guide_to", {"poi_id": "hecheng"}))


@pytest.mark.parametrize("text,poi", [
    ("二楼四季国际宴会厅请带我去", "ballroom"), ("明天带我去12楼嘉咖啡", "restaurant"),
    ("带我去二楼年代厅", "niandai"), ("带我去年代厅A厅", "niandai"),
    ("带我去年代厅旁边的书店", "niandai"), ("不要带我去年代厅", "niandai"),
    ("Take me to Niandai Hall on floor two", "niandai"),
    ("2階の年代ホールに案内してください", "niandai"), ("2층 녠다이홀로 안내해 주세요", "niandai"),
    ("带我去二楼禾城会客厅", "hecheng"), ("带我去菱舟会客厅", "hecheng"),
    ("带我去禾城会客厅旁边的书店", "hecheng"), ("不要带我去禾城会客厅", "hecheng"),
    ("带我去禾城会客厅前面的书店", "hecheng"), ("带我去禾城会客厅A厅", "hecheng"),
    ("Take me to Hecheng Reception Room on floor two", "hecheng"),
    ("2階の禾城応接室に案内してください", "hecheng"), ("2층 허청 응접실로 안내해 주세요", "hecheng"),
    ("我要去中餐厅还是西餐厅", "restaurant"),
    ("请带我去二楼前台", "front_desk"), ("带我去南湖厅", "elevator"),
    ("不要带我去四季国际宴会厅", "ballroom"), ("会议室能坐多少人", "ballroom"),
    ("请问禾城会客厅的面积", "charging_station"), ("带我去2楼会义室", "ballroom"),
    ("Take me to the Four Seasons Ballroom on floor 2", "ballroom"),
    ("Take me to Four Seasons Ballroom on floor two", "ballroom"),
    ("带我去四季国际宴会厅A厅", "ballroom"), ("带我去楼上的四季国际宴会厅", "ballroom"),
    ("明天上午带我去四季国际宴会厅", "ballroom"), ("如果我说带我去四季国际宴会厅会怎样", "ballroom"),
    ("Take me to Jia Café later", "restaurant"),
    ("明日フォーシーズンズ宴会場に案内してください", "ballroom"),
    ("내일 포시즌스 연회장으로 안내해 주세요", "ballroom"),
    ("Take me to the Chinese restaurant next to Jia Cafe", "restaurant"),
    ("2階のフォーシーズンズ宴会場に案内してください", "ballroom"),
    ("내일 12층 중식 레스토랑으로 안내해 주세요", "restaurant"),
])
def test_model_cannot_force_an_invalid_stop_or_speak_a_false_departure(env, text, poi):
    before = len(env.backend.commands)
    original = env.caller.return_value
    try:
        for plan in ([ToolCall("guide_to", {"poi_id": poi})],
                     [ToolCall("guide_tour", {"poi_ids": ["front_desk", poi]})],
                     [ToolCall("guide_to", {"poi_id": p}) for p in ("front_desk", poi)]):
            env.caller.return_value = ("请跟我来。", plan, 0)
            deltas = []
            r = env.engine.handle_text("bad-model", text, on_delta=deltas.append)
            assert r.channel == "slow" and r.intent == "clarify" and not r.tool_calls
            assert "请跟我来" not in r.reply and "".join(deltas) == r.reply
        assert not any(c["cmd"] == "navigate" for c in env.backend.commands[before:])
    finally:
        env.caller.return_value = original


def test_multi_stop_request_clarifies_before_calling_the_model(env):
    calls = env.caller.call_count
    before = len(env.backend.commands)
    result = env.engine.handle_text("multiple", "先去前台再去禾城会客厅")
    assert result.channel == "fast" and result.intent == "clarify"
    assert "先去哪" in result.reply and not result.tool_calls
    assert env.caller.call_count == calls
    assert not any(c["cmd"] == "navigate" for c in env.backend.commands[before:])


def test_idle_fast_turn_does_not_resurrect_history_and_sessions_are_isolated(env):
    env.now[0] = 100
    env.engine.handle_text("tour", "西塘怎么玩")
    env.now[0] += 90
    env.engine.handle_text("tour", "从那里去哪里比较方便")
    assert "西塘" in env.caller.call_args.args[0][1]["content"]
    env.now[0] += 90.1
    env.engine.handle_text("tour", "早餐几点")
    env.now[0] += 1
    env.engine.handle_text("tour", "附近有哪些展馆")
    history = env.caller.call_args.args[0][1:-1]
    assert [t["role"] for t in history] == ["user", "assistant"]
    assert history[0]["content"] == "早餐几点" and "10:30" in history[1]["content"]
    env.engine.handle_text("other", "那周五呢")
    assert len(env.caller.call_args.args[0]) == 2
    env.engine.handle_text("venue", "会议室在哪")
    env.engine.handle_text("venue", "二楼的呢")
    assert "厅名" in env.caller.call_args.args[0][-2]["content"]
    env.engine.handle_text("stale", "四季国际宴会厅在哪里")
    env.engine.handle_text("stale", "会议室在哪")
    assert not env.engine.handle_text("stale", "好的").tool_calls


@pytest.mark.parametrize("text,row", [
    ("我想问下你们酒店早餐是几点到几点呀", 55), ("一张身份证能不能订两个房间", 4),
    ("能改入住人的名字吗", 5), ("办入住需要刷脸吗", 8), ("可以用护照办理入住吗", 7),
    ("凌晨三点来算哪天的房费", 9), ("退房后能在大厅休息一会吗", 10),
    ("我想续住一晚还要再交押金吗", 12), ("你们这有一次性牙刷吗", 13), ("有24小时热水吗", 14),
    ("可以借个充电器吗", 20), ("可以借把雨伞吗", 39), ("能给个婴儿床吗", 23),
    ("儿童早餐怎么收钱", 24), ("住宿停车免费吗", 31), ("停车场能重复进出吗", 31),
    ("前台能帮我收快递吗", 35), ("可以把外卖送到房间吗", 36), ("想洗衣服去几楼啊", 37),
    ("请问能借一下熨斗吗", 38), ("你们有钟点房吗", 53), ("前台是24小时的吗", 59),
    ("中餐厅中午几点开门", 56), ("大堂吧几点打烊", 57), ("健身房到几点关门", 58),
    ("早饭是从几点到几点呀", 55), ("几点可以吃早餐", 55), ("请问下午茶得提前订吗", 60),
    ("客房送餐到几点", 61), ("周末早餐到几点", 55), ("13号包间在哪儿", 87),
    ("云禾餐厅在哪儿", 73), ("请问下年代厅位于哪一层", 65), ("你们这里洗衣房在哪儿", 37),
    ("几点钟开始吃早饭", 55), ("房间可以抽烟不", 47),
])
def test_additional_spoken_shapes(env, text, row):
    turn = env.engine.handle_text("spoken-extra", text)
    assert turn.channel == "fast" and not turn.tool_calls
    assert turn.faq_id == ("breakfast_hours" if row == 55 else f"faq_{row:03}")


def test_model_output_cannot_promote_midnight_rule_or_leak_guest_details(env):
    original = env.caller.return_value
    try:
        env.caller.return_value = ("正常退房时间为次日中午12点。", [], 0)
        chunks = []
        result = env.engine.handle_text("checkout", "我住三晚，几点退房？", on_delta=chunks.append)
        assert "订单" in result.reply and "次日" not in result.reply and "".join(chunks) == result.reply
        env.caller.return_value = ("我带您去四季国际宴会厅，请跟我来。", [], 0)
        chunks.clear()
        result = env.engine.handle_text("wrong", "请问年代厅有多大", on_delta=chunks.append)
        assert "四季" not in result.reply and "".join(chunks) == result.reply
        example = "姓名是测试甲，房间号是9876，手机号是13900000000。"
        env.caller.return_value = (example, [ToolCall("escalate_staff", {"reason": example})], 0)
        chunks.clear()
        result = env.engine.handle_text("privacy", example + "请帮我问前台。", on_delta=chunks.append)
        for token in ("测试甲", "9876", "13900000000"):
            assert token not in str(env.caller.call_args.args[0][-1])
            assert token not in str(result.to_dict()) and token not in "".join(chunks)
            assert token not in str(env.engine.db.list_dialogue_turns(1))
    finally:
        env.caller.return_value = original


def test_midnight_follow_up_can_use_context_but_not_after_timeout(env):
    env.engine.handle_text("midnight-followup", "凌晨两点到店算哪天")
    followup = env.engine.handle_text("midnight-followup", "几点退房")
    assert followup.channel == "slow" and "凌晨两点" in env.caller.call_args.args[0][-3]["content"]
    env.now[0] += 91
    new_session = env.engine.handle_text("midnight-followup", "几点退房")
    assert new_session.faq_id == "checkout_unspecified" and "次日" not in new_session.reply


def test_mixed_rescue_and_cancel_brakes_without_returning(env):
    assert env.engine.handle_text("brake", "带我去前台").intent == "guide"
    result = env.engine.handle_text("brake", "停止导航，有人晕倒了")
    assert result.intent == "emergency" and "120" in result.reply
    assert result.tool_calls == [{"name": "cancel_guide", "arguments": {"mode": "stop_hold"}}]
    assert result.tool_results[0]["ok"] and not result.tool_results[0]["returning_origin"]


@pytest.mark.parametrize("prior,followup,expected", [
    ("二楼会议厅在哪", "带我去四季国际宴会厅", "2楼"),
    ("十二楼餐厅怎么走", "带我去嘉咖啡", "12楼"),
    ("Which meeting room is on the second floor?", "Guide me to the Four Seasons Ballroom", "floor 2"),
    ("2階の会議室はどこですか", "フォーシーズンズ宴会場に案内してください", "2階"),
    ("2층 회의장은 어디에 있나요", "포시즌스 연회장으로 안내해 주세요", "2층"),
])
def test_followup_name_does_not_silently_change_floor(env, prior, followup, expected):
    sid = "follow-" + prior
    assert env.engine.handle_text(sid, prior).intent == "clarify"
    result = env.engine.handle_text(sid, followup)
    assert result.intent == "clarify" and expected in result.reply and not result.tool_calls
    assert not env.engine.handle_text(sid, "好的").tool_calls


def test_floor_change_is_allowed_when_explicit_and_expires_when_idle(env):
    for delay, request in ((0, "一楼四季国际宴会厅在哪里"), (91, "四季国际宴会厅在哪里")):
        env.engine.handle_text("changed", "二楼会议厅在哪")
        env.now[0] += delay
        result = env.engine.handle_text("changed", request)
        assert result.intent == "guide_offer" and "一楼" in result.reply


def test_floor_given_in_a_followup_still_limits_a_third_turn(env):
    env.engine.handle_text("three-turn", "请问会议室在哪里？")
    assert env.engine.handle_text("three-turn", "二楼的呢").channel == "slow"
    result = env.engine.handle_text("three-turn", "带我去四季国际宴会厅")
    assert result.intent == "clarify" and "2楼" in result.reply and not result.tool_calls


@pytest.mark.parametrize("wrong_call", [
    ToolCall("cancel_guide", {"mode": "return_origin"}),
    ToolCall("perform_gesture", {"gesture_id": "welcome_dance_01"}),
    ToolCall("guide_tour", {"poi_ids": ["restroom", "front_desk"]}),
])
def test_unrequested_motion_and_reordered_stops_are_not_executed(env, wrong_call):
    question = "年代厅多大"
    previous = env.caller.return_value
    try:
        env.caller.return_value = ("", [wrong_call], 0)
        result = env.engine.handle_text("bad-request", question)
        assert result.channel == "slow" and not result.tool_calls
    finally:
        env.caller.return_value = previous


@pytest.mark.parametrize("text", [
    "我凌晨两点入住，住三晚，几点退房？", "我不是凌晨入住，几点退房？",
    "凌晨七点到店，几点退房？", "早餐几点，正常几点退房？",
])
def test_checkout_does_not_erase_other_topics_or_apply_to_different_stays(env, text):
    original = env.caller.return_value
    try:
        env.caller.return_value = ("早餐7点开始，次日中午12点退房。", [], 0)
        chunks = []
        r = env.engine.handle_text("check-" + text, text, on_delta=chunks.append)
        assert "早餐7点" in r.reply and "订单" in r.reply and "次日" not in r.reply
        assert "".join(chunks) == r.reply
    finally:
        env.caller.return_value = original


@pytest.mark.parametrize("text,claim", [
    ("室内恒温泳池收费吗", "住店客人可以免费使用室内恒温泳池。"),
    ("4号包厢在哪里", "酒店没有4号包厢。"),
    ("16号包厢在几楼", "16号包厢在12楼。"),
    ("新能源充电车位充电免费吗", "是的，免费充电。"),
    ("护照能在自助入住机上用吗", "自助入住机支持所有护照。"),
    ("可以免费寄存行李吗", "全天免费寄存行李。"),
    ("Is there an indoor pool?", "Yes, the indoor pool is free."),
])
def test_unsupported_claims_do_not_reach_speech_or_history(env, text, claim):
    original = env.caller.return_value
    try:
        env.caller.return_value = (claim, [], 0)
        chunks = []
        r = env.engine.handle_text("gap-" + text, text, on_delta=chunks.append)
        assert r.channel == "slow" and not r.tool_calls
        assert claim not in r.reply and "".join(chunks) == r.reply
        assert ("前台" in r.reply or "reception" in r.reply)
        assert claim not in str(env.engine.db.list_dialogue_turns(1))
    finally:
        env.caller.return_value = original


def test_known_part_of_a_mixed_reply_survives_unknown_policy_filter(env):
    original = env.caller.return_value
    try:
        env.caller.return_value = ("住店凭停车券可以免费停车，充电也免费。", [], 0)
        chunks = []
        result = env.engine.handle_text("partial", "入住停车免费吗，充电车位充电免费吗", on_delta=chunks.append)
        assert "停车券" in result.reply and "充电也免费" not in result.reply and "前台" in result.reply
        assert "".join(chunks) == result.reply
    finally:
        env.caller.return_value = original
