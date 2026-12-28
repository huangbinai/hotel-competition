"""Wave 7 M2 tests: fast/slow routing, wish-verb safety, guide_tour dispatch/coalescing, FAQs, and mixed-tool guards."""

from __future__ import annotations

import time
from typing import Any

import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.models import ToolCall
from hotel_bot.dialogue.slow_channel import SlowChannel, build_tools
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import DEFAULT_LOBBY_TOUR_POIS, RobotService
from hotel_bot.state import AppState


def _build_env(*, llm_caller=None, auto_return_origin: bool = False):
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=True)
    backend = MockRobotBackend()
    robot = RobotService(
        backend,
        state,
        db,
        pois=pois,
        auto_return_origin=auto_return_origin,
        nav_poll_interval_sec=0.01,
        tour_stop_dwell_sec=0.02,
        return_dwell_sec=0.02,
    )
    fast = FastChannel.from_files(settings.fast_intents_path, settings.pois_path)
    slow = SlowChannel.from_settings(settings, llm_caller=llm_caller)
    corrector = AsrCorrector.from_file(settings.asr_corrections_path)
    engine = DialogueEngine(
        fast_channel=fast,
        slow_channel=slow,
        asr_corrector=corrector,
        robot_service=robot,
        state=state,
        db=db,
    )
    return settings, engine, robot, backend, state, db


def test_config_knowledge_prompts_and_slow_tools_include_guide_tour() -> None:
    settings = Settings.load()
    knowledge = settings.load_knowledge_text()
    prompts = settings.load_prompts()
    assert "迎宾原点" not in knowledge and "多点位" not in knowledge
    assert "迎宾原点" in prompts["system_prompt"] and "多点位" in prompts["system_prompt"]
    assert "guide_tour" in str(prompts.get("system_prompt") or "")
    assert "90" in str(prompts.get("system_prompt") or "")

    tools = build_tools(["welcome_origin", "front_desk", "restroom"])
    by_name = {t["function"]["name"]: t["function"] for t in tools}
    assert "guide_tour" in by_name
    poi_prop = by_name["guide_tour"]["parameters"]["properties"]["poi_ids"]
    assert poi_prop["type"] == "array"
    assert poi_prop["minItems"] == 2
    assert poi_prop["maxItems"] == 6


def test_live_refusal_homophone_and_declarative_wish_verbs() -> None:
    llm_hits = 0

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        nonlocal llm_hits
        llm_hits += 1
        return "好的。", [], 64

    _, engine, robot, backend, _, db = _build_env(llm_caller=fake_llm)
    try:
        # 1. Exact post-13:42:30 failure utterance ("要去殷冰点。") now resolves via FastChannel!
        for text, expected_poi in (
            ("要去殷冰点。", "welcome_origin"),
            ("要去迎宾点", "welcome_origin"),
            ("我要去前台", "front_desk"),
            ("我想去自助入住机", "self_checkin"),
            ("去一下洗手间", "restroom"),
            ("带我去大厅", "welcome_origin"),
            ("带我去大厅前台", "front_desk"),
        ):
            backend.commands.clear()
            res = engine.handle_text("s_wish", text)
            assert res.channel == "fast", f"expected fast for {text!r}"
            assert res.intent == "guide"
            assert res.tool_results[0]["ok"] is True
            assert any(c["cmd"] == "navigate" and c["poi_id"] == expected_poi for c in backend.commands), (
                f"expected navigate({expected_poi}) for {text!r}, got {backend.commands}"
            )
            robot.cancel_nav(return_origin=False)
        assert llm_hits == 0

        # 2. Direct FastChannel phonetic fallback works even without AsrCorrector pre-pass
        direct_phonetic = engine.fast_channel.match("要去殷冰点。")
        assert direct_phonetic is not None and direct_phonetic.intent == "guide" and direct_phonetic.poi_id == "welcome_origin"
    finally:
        robot.shutdown()
        db.close()


def test_wish_verb_question_and_info_only_guardrails_prevent_false_walkoff() -> None:
    _, engine, robot, backend, _, db = _build_env(
        llm_caller=lambda m, t: ("请带好身份证件，一楼前台24小时可办理。", [], 64)
    )
    try:
        # Question / multi-clause wish utterances MUST NOT trigger physical walk-off!
        for q_text in (
            "我要去前台开发票需要带什么",
            "退房后我要去餐厅吃早饭，几点开始？",
            "我要去洗手间，顺便问下早餐几点",
            "我要去忠餐厅",
            "带我去忠餐厅",
            "带我去打趟吧",
            "带我去南湖听",
        ):
            assert engine.fast_channel.match(q_text) is None, f"unexpected fast match for {q_text!r}"
            r = engine.handle_text("s_safe", q_text)
            assert r.channel == "slow"
            assert not any(c["cmd"] == "navigate" for c in backend.commands)

        # "我想去洗手间在哪里" hits location_inquiry BEFORE guide_action -> offers guidance without walking off!
        offer_fast = engine.fast_channel.match("我想去洗手间在哪里", session_id="s_loc_preview")
        assert offer_fast is not None and offer_fast.intent == "guide_offer" and offer_fast.poi_id == "restroom"
        offer = engine.handle_text("s_loc", "我想去洗手间在哪里")
        assert offer.channel == "fast" and offer.intent == "guide_offer" and "洗手间" in offer.reply
        assert not any(c["cmd"] == "navigate" for c in backend.commands)

        # Confirming "好的" afterwards departs to restroom
        go = engine.handle_text("s_loc", "好的")
        assert go.channel == "fast" and go.intent == "guide"
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "restroom" for c in backend.commands)
        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


@pytest.mark.parametrize(
    ("utterance", "expected_lang"),
    [
        ("大堂导览", "zh"),
        ("大堂多点位导览", "zh"),
        ("大堂多点位引导带路", "zh"),
        ("带我参观大堂", "zh"),
        ("带我逛一逛大堂", "zh"),
        ("逛一逛大堂", "zh"),
        ("大堂全点位带路", "zh"),
        ("lobby tour", "en"),
        ("Can you tour the lobby with me?", "en"),
        ("ロビー案内をお願いします", "ja"),
        ("로비 투어 해 주세요", "ko"),
    ],
)
def test_whole_lobby_guide_tour_fast_path_and_interception(utterance: str, expected_lang: str) -> None:
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")
    res = fast.match(utterance)
    assert res is not None
    assert res.intent == "guide_tour"
    assert res.lang == expected_lang
    assert res.poi_id == DEFAULT_LOBBY_TOUR_POIS[0]
    assert res.poi_ids == DEFAULT_LOBBY_TOUR_POIS
    assert fast.is_valid_return_interception(utterance) is True


def test_multi_stop_falls_through_while_fast_guide_tour_executes_and_skips_return_pause() -> None:
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")
    # Preserve tests/test_fast_channel.py:77 + negation guardrail
    assert fast.match("先去前台再去洗手间") is None
    assert fast.match("不要大堂导览") is None

    pause_calls: list[str] = []

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return "", [ToolCall("guide_tour", {"poi_ids": ["front_desk", "restroom"]})], 128

    _, engine, robot, backend, state, db = _build_env(llm_caller=fake_llm, auto_return_origin=True)
    orig_pause = robot.pause_return_for_chat

    def _spy_pause(reason: str = "guest_voice_intercept") -> dict[str, Any]:
        pause_calls.append(reason)
        return orig_pause(reason)

    robot.pause_return_for_chat = _spy_pause  # type: ignore[method-assign]
    try:
        # 1. Start empty return to origin, then trigger fast guide_tour -> must NOT pause_return_for_chat!
        ret = robot.goto_poi("welcome_origin", lang="zh")
        assert ret["ok"] is True and robot.navigation_mode() == "returning"

        tour_fast = engine.handle_text("t_fast", "带我参观大堂")
        assert tour_fast.channel == "fast" and tour_fast.intent == "guide_tour"
        assert tour_fast.tool_results[0]["ok"] is True
        assert tour_fast.tool_results[0]["mode"] == "tour"
        assert tour_fast.tool_results[0]["poi_ids"] == list(DEFAULT_LOBBY_TOUR_POIS)
        assert pause_calls == []
        assert robot.navigation_mode() == "outbound"
        assert robot.last_head_screen == "hotel_expr_guiding"

        robot.cancel_nav(return_origin=False)
        backend.commands.clear()

        # 2. Multi-stop "先去前台再去洗手间" falls through to SlowChannel guide_tour with synthesized reply
        for sid, text in (
            ("ms_zh", "先去前台再去洗手间"),
            ("ms_en", "Please take me to the front desk then to the restroom"),
        ):
            r = engine.handle_text(sid, text)
            assert r.channel == "slow"
            assert r.intent == "guide_tour"
            assert r.reply.strip() != ""
            assert r.tool_results[0]["ok"] is True
            assert r.tool_results[0]["poi_ids"] == ["front_desk", "restroom"]
            robot.cancel_nav(return_origin=False)

        # 3. Safety denial on guide_tour sets hotel_expr_apology and localized note
        state.set_motion_paused(True, "测试暂停")
        denied = engine.handle_text("t_den", "大堂导览")
        assert denied.tool_results[0]["ok"] is False
        assert "测试暂停" in denied.reply
        assert robot.last_head_screen == "hotel_expr_apology"
    finally:
        robot.shutdown()
        db.close()


def test_slow_channel_coalesces_multiple_guide_to_and_guards_mixed_gesture() -> None:
    planned_calls: list[ToolCall] = []

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return "", list(planned_calls), 256

    _, engine, robot, backend, _, db = _build_env(llm_caller=fake_llm)
    try:
        # 1. Multiple guide_to calls in one turn coalesce into single start_lobby_tour!
        planned_calls[:] = [
            ToolCall("guide_to", {"poi_id": "front_desk"}),
            ToolCall("guide_to", {"poi_id": "self_checkin"}),
            ToolCall("guide_to", {"poi_id": "restroom"}),
        ]
        res = engine.handle_text("coal_1", "麻烦先带我去前台再去自助入住机最后去洗手间")
        assert res.channel == "slow"
        assert res.intent == "guide_tour"
        assert len(res.tool_calls) == 1 and res.tool_calls[0]["name"] == "guide_tour"
        assert res.tool_results[0]["ok"] is True
        assert res.tool_results[0]["mode"] == "tour"
        assert res.tool_results[0]["poi_ids"] == ["front_desk", "self_checkin", "restroom"]
        assert "前台" in res.reply and "洗手间" in res.reply
        robot.cancel_nav(return_origin=False)
        backend.commands.clear()

        # 2. Mixed guide_to + perform_gesture (both orders): skips gesture while moving, no TASK_BUSY!
        for order in (
            [ToolCall("guide_to", {"poi_id": "front_desk"}), ToolCall("perform_gesture", {"gesture_id": "wave_hands"})],
            [ToolCall("perform_gesture", {"gesture_id": "wave_hands"}), ToolCall("guide_to", {"poi_id": "front_desk"})],
        ):
            backend.commands.clear()
            planned_calls[:] = order
            mixed = engine.handle_text("mix_1", "麻烦领我找一下前面那个柜台并挥挥手")
            assert mixed.channel == "slow"
            assert mixed.tool_results[0]["ok"] is True
            assert len(mixed.tool_results) == 1
            assert not any(c["cmd"] == "play_action" for c in backend.commands)
            assert "暂时" not in mixed.reply and "稍后再试" not in mixed.reply
            robot.cancel_nav(return_origin=False)

        # 3. When guide_to returns already_here=True during DWELLING, perform_gesture still executes cleanly!
        robot.auto_return_origin = True
        robot.return_dwell_sec = 5.0
        g = robot.goto_poi("front_desk", lang="zh")
        backend.complete_nav(g["task_id"], "SUCCEEDED")
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and robot.navigation_mode() != "dwelling":
            time.sleep(0.01)
        assert robot.navigation_mode() == "dwelling"

        backend.commands.clear()
        planned_calls[:] = [
            ToolCall("guide_to", {"poi_id": "front_desk"}),
            ToolCall("perform_gesture", {"gesture_id": "hand_heart"}),
        ]
        dwell_mix = engine.handle_text("mix_dwell", "麻烦领我找一下前面那个柜台并比个心")
        assert dwell_mix.channel == "slow"
        assert len(dwell_mix.tool_results) == 2
        assert dwell_mix.tool_results[0]["already_here"] is True
        assert dwell_mix.tool_results[1]["ok"] is True
        assert any(c["cmd"] == "play_action" and c["action_id"] == "hand_heart" for c in backend.commands)
    finally:
        robot.shutdown()
        db.close()


def test_deterministic_faqs_and_constrained_recommendation_fallthrough() -> None:
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")

    for text, expected_faq, expected_lang in (
        ("你能做什么", "robot_capabilities", "zh"),
        ("你会做什么", "robot_capabilities", "zh"),
        ("what can you do", "robot_capabilities", "en"),
        ("酒店在哪里", "hotel_address", "zh"),
        ("酒店地址是多少", "hotel_address", "zh"),
        ("推荐几个附近的旅游景点。", "nearby_attractions", "zh"),
        ("推荐附近的旅游景点", "nearby_attractions", "zh"),
        ("附近有什么景点", "nearby_attractions", "zh"),
        ("附近有什么好玩的", "nearby_attractions", "zh"),
        ("周边景点推荐", "nearby_attractions", "zh"),
        ("nearby attractions", "nearby_attractions", "en"),
        ("附近有什么好吃的", "local_food", "zh"),
        ("嘉兴特产有哪些", "local_food", "zh"),
    ):
        m = fast.match(text)
        assert m is not None, f"expected FAQ match for {text!r}"
        assert m.intent == "faq" and m.faq_id == expected_faq and m.lang == expected_lang
        if expected_lang == "zh" and expected_faq in ("nearby_attractions", "local_food"):
            assert len(m.reply) <= 90, f"zh spoken reply too long ({len(m.reply)}): {m.reply}"

    # Constrained surrounding queries MUST fall through to SlowChannel for tailored answers!
    for constrained in (
        "带孩子去附近有什么景点",
        "推荐几个附近的旅游景点，带娃适合去哪里？",
        "推荐几个附近的旅游景点，小朋友适合去哪里？",
        "亲子游周边有什么好玩的",
        "带老人去附近有什么景点",
        "晚上附近有什么夜游景点",
        "半天附近有什么好玩的",
        "一天时间周边景点推荐",
        "赶高铁来得及去附近什么景点",
        "附近有什么免费景点",
        "下雨天附近有什么室内景点",
        "附近有什么历史文化景点",
        "附近有什么古镇好玩",
        "南湖景区怎么去",
        "打车去月河历史街区多少钱",
        "附近有什么地铁直达的景点",
    ):
        assert fast.match(constrained) is None, f"constrained query should hit SlowChannel: {constrained!r}"
