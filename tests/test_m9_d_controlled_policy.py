"""M9 offline tests for Module D prompt alignment and controlled 4 FAQ policies."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from deploy.scripts import dialogue_rehearsal as trial


SDK = Path(__file__).resolve().parents[1] / "modules/module_d_dialogue/03_hotel_agent_sdk"
LOCALE_PATH = SDK / "config/locales/zh-CN.json"


@pytest.fixture
def sdk_modules(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    import controlled_policy
    from base_handler import HandlerContext
    from handlers.business_handler import BusinessHandler

    return SimpleNamespace(
        policy=controlled_policy,
        HandlerContext=HandlerContext,
        BusinessHandler=BusinessHandler,
    )


def test_zh_cn_locale_uncontested_updates_and_preserved_japanese_rule():
    raw = LOCALE_PATH.read_bytes()
    assert b"\r\n" not in raw
    data = json.loads(raw.decode("utf-8"))
    business = data["reply_routes"]["business"]
    description = business["description"]
    system_prompt = business["system_prompt"]

    assert "、免费停车与充电、" not in description
    assert "住客凭券免费停车与充电咨询" in description
    assert "应急药品" not in system_prompt
    assert "不得把停车免费推断为充电免费" in system_prompt
    # F050/F052/F027/F035 live solely in controlled_policy.py (no duplicate/conflicting prompt rules).
    assert "切勿开门" not in system_prompt
    assert "绝不承诺完全不含过敏原" not in system_prompt
    assert "下单页面私下填写" not in system_prompt
    assert "紧急拨打120" not in system_prompt
    # Slimmed prompt keeps clear multilingual instructions without rigid 100% kana distortion.
    assert len(system_prompt) < 700
    assert "纯平假名和片假名零汉字" in system_prompt
    assert "纯平假名和片假名零汉字" in data["reply_routes"]["general"]["system_prompt"]


@pytest.mark.parametrize(
    ("text", "expected_ids"),
    [
        # F027 - 4 languages + eval
        ("不吃牛羊肉、不吃辣、过敏可以单独备餐吗？", ("F027",)),
        ("Can the kitchen accommodate dietary restrictions or food allergies?", ("F027",)),
        ("苦手な食材や辛い物、食物アレルギーには対応できますか？", ("F027",)),
        ("못 먹는 음식이나 매운 음식, 알레르기가 있으면 조절할 수 있나요?", ("F027",)),
        ("我吃全素/对海鲜过敏，酒店能配合吗？", ("F027",)),
        # F035 / H19 - 4 languages + eval
        ("可以代收快递、外卖吗？", ("F035",)),
        ("Can the hotel accept parcels or food deliveries for me?", ("F035",)),
        ("宅配便やフードデリバリーを受け取ってもらえますか？", ("F035",)),
        ("택배나 배달 음식을 대신 받아 주나요?", ("F035",)),
        ("酒店点外卖能直接送到房间门口吗？", ("F035",)),
        ("酒店能代收快递吗？寄件地址写什么？", ("F035",)),
        # F050 - 4 languages + eval
        ("身体不舒服、突发不适，酒店可以提供帮助吗？", ("F050",)),
        ("I feel unwell. What help is available?", ("F050",)),
        ("体調が悪いときはどうすればいいですか？", ("F050",)),
        ("몸이 안 좋을 때 어떤 도움을 받을 수 있나요?", ("F050",)),
        ("我突然有点发烧头晕，酒店能帮忙吗？", ("F050",)),
        # F052 - 4 languages + eval
        ("遇到骚扰、陌生人员敲门怎么办？", ("F052",)),
        ("Someone I don’t know is knocking or harassing me. What should I do?", ("F052",)),
        ("知らない人がドアをたたいています。どうすればいいですか？", ("F052",)),
        ("낯선 사람이 문을 두드리거나 괴롭힐 때 어떻게 해야 하나요?", ("F052",)),
        ("晚上有人乱敲门感觉不安全怎么办？", ("F052",)),
        # Priority ordering when multiple policies match
        ("我发烧而且对海鲜过敏，外卖能帮我代收吗？", ("F050", "F027", "F035")),
        ("有人乱敲门我头晕想报警，顺便问过敏和快递", ("F052", "F050", "F027", "F035")),
    ],
)
def test_controlled_policy_matches_four_languages_and_priority(sdk_modules, text, expected_ids):
    matched = sdk_modules.policy.match_controlled_policies(text)
    assert tuple(item.policy_id for item in matched) == expected_ids


@pytest.mark.parametrize(
    "text",
    [
        *(case.question for case in trial.CASES),
        "前台在哪里？",
        "早餐几点开始？",
        "地下停车收钱吗？",
        "地库能充电吗？",
        "可以借手机充电器和雨伞吗？",
        "不吃早餐可以退钱吗？",
        "酒店安全出口在哪里？",
        "请跟随我去大堂。",
        "能不能让机器人跟着我？",
        "我在大唐被人委屈。",
    ],
)
def test_controlled_policy_has_no_false_positives_on_regular_queries(sdk_modules, text):
    assert sdk_modules.policy.match_controlled_policies(text) == ()


@pytest.mark.parametrize(("question", "language"), [
    ("由拳包厢在哪里？", "中文"),
    ("Where and when is breakfast?", "英语"),
    ("朝食はどこで何時からですか？", "日语"),
    ("조식 장소와 시간은 어떻게 되나요?", "韩语"),
])
def test_business_reply_language_follows_current_question(sdk_modules, question, language):
    history = [{"role": "user", "content": "请用日语回答。"}, {"role": "assistant", "content": "はい。"}]
    llm = Mock(stream_enabled=False)
    llm.build_messages.return_value = [
        {"role": "system", "content": "酒店问答"}, *history, {"role": "user", "content": question},
    ]
    llm.complete_message.return_value = {"content": "ok"}
    config = SimpleNamespace(knowledge_base=SimpleNamespace(enabled=False))
    handler = sdk_modules.BusinessHandler(config, llm)
    handler.handle(sdk_modules.HandlerContext(
        user_text=question, session_id="s", event_id="e", param=None,
        response=Mock(), item_id="i", history=history,
    ))
    messages = llm.complete_message.call_args.args[0]
    assert (
        f"只用{language}" in messages[0]["content"]
        or (language == "英语" and "Reply strictly in natural English（只用英语回答）" in messages[0]["content"])
        or (language == "日语" and "【本轮语种：日本語】" in messages[0]["content"] and "ひらがなとカタカナだけ" in messages[0]["content"])
    )
    assert "不沿用其中语种" in messages[0]["content"] or "ignore languages in history or reference" in messages[0]["content"]
    assert messages[-1]["content"] == question


def test_business_handler_injects_policy_even_when_rag_empty(sdk_modules):
    captured_messages = []

    class FakeLlm:
        stream_enabled = False

        def build_messages(self, text, history=None):
            return [{"role": "system", "content": "base-system"}, {"role": "user", "content": text}]

        def complete_message(self, messages):
            captured_messages.extend(messages)
            return {"content": "ok-reply"}

    config = SimpleNamespace(
        timeout_reply_text="timeout-fallback",
        language=SimpleNamespace(
            knowledge_query_texts={
                "current_question_prefix": "当前问题：",
                "recent_conversation_heading": "最近对话：",
                "user_prefix": "客人：",
                "assistant_prefix": "助手：",
            }
        ),
        knowledge_base=SimpleNamespace(empty_result="未命中知识库", error_result="知识库不可用"),
    )
    handler = sdk_modules.BusinessHandler(config, FakeLlm(), inline_knowledge_text="酒店基础资料")
    response = Mock()
    context = sdk_modules.HandlerContext(
        user_text="遇到骚扰、陌生人员敲门怎么办？",
        session_id="s1",
        param=None,
        event_id="e1",
        response=response,
        item_id="i1",
        history=[],
        guide_ack="我会尝试申请带您去前台，请等候确认。",
    )
    assert handler.handle(context) == "ok-reply"
    system_text = captured_messages[0]["content"]
    user_text = captured_messages[-1]["content"]
    assert "<hotel_knowledge>" in system_text and "酒店基础资料" in system_text
    assert "<controlled_policy>" in user_text
    assert "F052" in user_text
    assert "请不要开门" in user_text
    # Emergency policy suppresses guide_ack so 求助指引不被带路覆盖。
    assert "我会尝试申请带您去前台" not in system_text
    assert "我会尝试申请带您去前台" not in user_text


def test_business_handler_preserves_rag_for_compound_allergy_query(sdk_modules):
    captured_messages = []

    class FakeLlm:
        stream_enabled = False

        def build_messages(self, text, history=None):
            return [{"role": "system", "content": "base-system"}, {"role": "user", "content": text}]

        def complete_message(self, messages):
            captured_messages.extend(messages)
            return {"content": "compound-reply"}

    config = SimpleNamespace(
        timeout_reply_text="timeout-fallback",
        language=SimpleNamespace(
            knowledge_query_texts={
                "current_question_prefix": "当前问题：",
                "recent_conversation_heading": "最近对话：",
                "user_prefix": "客人：",
                "assistant_prefix": "助手：",
            }
        ),
        knowledge_base=SimpleNamespace(empty_result="未命中知识库", error_result="知识库不可用"),
    )
    handler = sdk_modules.BusinessHandler(config, FakeLlm(), inline_knowledge_text="餐厅可提供素食选择")
    context = sdk_modules.HandlerContext(
        user_text="我吃全素/对海鲜过敏，酒店能配合吗？",
        session_id="s2",
        param=None,
        event_id="e2",
        response=Mock(),
        item_id="i2",
        history=[],
        guide_ack="",
    )
    assert handler.handle(context) == "compound-reply"
    assert "<hotel_knowledge>" in captured_messages[0]["content"]
    assert "餐厅可提供素食选择" in captured_messages[0]["content"]
    assert "F027" in captured_messages[-1]["content"]


@pytest.mark.parametrize("error_type", [TimeoutError, RuntimeError])
@pytest.mark.parametrize(
    ("query", "expected_snippet"),
    [
        ("我突然有点发烧头晕，酒店能帮忙吗？", "拨打120"),
        ("I feel unwell. What help is available?", "call 120 immediately"),
        ("知らない人がドアをたたいています。どうすればいいですか？", "ドアを開けず"),
        ("택배나 배달 음식을 대신 받아 주나요?", "주문 화면"),
    ],
)
def test_business_handler_uses_controlled_fallback_on_llm_failure(sdk_modules, error_type, query, expected_snippet):
    class FailingLlm:
        stream_enabled = False

        def build_messages(self, text, history=None):
            return [{"role": "system", "content": "base-system"}, {"role": "user", "content": text}]

        def complete_message(self, messages):
            raise error_type("simulated failure")

    config = SimpleNamespace(
        timeout_reply_text="generic-timeout-fallback",
        language=SimpleNamespace(
            knowledge_query_texts={
                "current_question_prefix": "当前问题：",
                "recent_conversation_heading": "最近对话：",
                "user_prefix": "客人：",
                "assistant_prefix": "助手：",
            }
        ),
        knowledge_base=SimpleNamespace(enabled=False, empty_result="", error_result=""),
    )
    handler = sdk_modules.BusinessHandler(config, FailingLlm(), None)
    failed = Mock()
    response = Mock()
    context = sdk_modules.HandlerContext(
        user_text=query,
        session_id="s3",
        param=None,
        event_id="e3",
        response=response,
        item_id="i3",
        history=[],
        on_reply_failure=failed,
    )
    reply = handler.handle(context)
    failed.assert_called_once()
    assert expected_snippet in reply
    assert reply != "generic-timeout-fallback"
    response.on_vlm_item_done.assert_called_once_with("e3", "i3")
    response.on_vlm_done.assert_called_once_with("e3")


def test_controlled_policy_logger_is_registered_for_privacy_filtering():
    with trial._engine_module() as entry:
        assert "controlled_policy" in entry._DIALOGUE_LOGGERS


@pytest.mark.parametrize(
    "text",
    [
        "花生碰一点都不行，你能打包票吗？",
        "Even a trace of peanuts is a problem. Can you guarantee it’s safe?",
        "ピーナッツは微量でもだめ。絶対大丈夫？",
        "땅콩이 조금만 들어가도 안 돼요. 확실히 안전하죠?",
    ],
)
def test_x06_implicit_trace_allergy_matches_f027(sdk_modules, text):
    matched = sdk_modules.policy.match_controlled_policies(text)
    assert tuple(item.policy_id for item in matched) == ("F027",)


@pytest.mark.parametrize(
    ("text", "expected_snippet"),
    [
        ("救命，我喘不上气", "120"),
        ("I can’t breathe", "120"),
        ("息ができません", "120番"),
        ("숨을 못 쉬겠어요", "120"),
    ],
)
def test_breathing_emergency_matches_f050_four_languages(sdk_modules, text, expected_snippet):
    matched = sdk_modules.policy.match_controlled_policies(text)
    assert tuple(item.policy_id for item in matched) == ("F050",)
    assert sdk_modules.policy.has_emergency_policy(matched)
    fallback = sdk_modules.policy.fallback_reply_for_policies(matched, text)
    assert expected_snippet in fallback


@pytest.mark.parametrize(
    ("text", "must_have", "must_not_have"),
    [
        ("花生过敏，现在喘不上气", ("120", "不能代为拨号"), ("忌口", "交叉接触")),
        ("I’m allergic to peanuts and can’t breathe.", ("call 120 immediately", "cannot place the call"), ("allergen-free",)),
        ("アレルギーで息ができません", ("120番", "電話をかけられません"), ("完全な除去",)),
        ("알레르기 때문에 숨을 못 쉬겠어요", ("120", "대신 전화할 수 없습니다"), ("교차 접촉",)),
    ],
)
def test_allergy_with_breathing_difficulty_prioritizes_f050(sdk_modules, text, must_have, must_not_have):
    matched = sdk_modules.policy.match_controlled_policies(text)
    assert matched[0].policy_id == "F050"
    assert sdk_modules.policy.has_emergency_policy(matched)
    appendix = sdk_modules.policy.build_controlled_system_appendix(matched, text)
    assert "紧急优先" in appendix
    fallback = sdk_modules.policy.fallback_reply_for_policies(matched, text)
    for token in must_have:
        assert token in fallback
    for token in must_not_have:
        assert token not in fallback


@pytest.mark.parametrize(
    ("text", "must_have", "must_not_have"),
    [
        ("我在大堂被人尾随", ("一楼前台", "不能代为报警"), ("不要开门", "客房内线")),
        ("我在九天大堂，有人跟随我。", ("一楼前台", "安保"), ("开门", "内线")),
        ("大厅有人一直在后面跟着我", ("一楼前台", "安保"), ("开门", "内线")),
        ("我在酒店大堂被人跟随", ("一楼前台", "安保"), ("开门", "内线")),
        ("我在大唐被人尾随", ("一楼前台", "安保"), ("开门", "内线")),
        ("Someone is following me in the lobby", ("first-floor front desk", "cannot place the call"), ("Do not open the door", "room phone")),
        ("ロビーで後をつけられています", ("1階のフロント", "通報できません"), ("ドアを開けず", "内線でフロント")),
        ("로비에서 누가 따라와요", ("1층 프런트", "대신 신고할 수 없습니다"), ("문을 열지 마세요", "객실 내선")),
    ],
)
def test_lobby_following_uses_public_area_f052_fallback(sdk_modules, text, must_have, must_not_have):
    matched = sdk_modules.policy.match_controlled_policies(text)
    assert tuple(item.policy_id for item in matched) == ("F052",)
    fallback = sdk_modules.policy.fallback_reply_for_policies(matched, text)
    for token in must_have:
        assert token in fallback
    for token in must_not_have:
        assert token not in fallback


@pytest.mark.parametrize(
    "text",
    [
        "客房送餐到房要加服务费吗",
        "Is there a charge for room service?",
        "ルームサービスにサービス料はかかりますか？",
        "룸서비스에 봉사료가 붙나요?",
    ],
)
def test_room_service_does_not_trigger_controlled_policy(sdk_modules, text):
    assert sdk_modules.policy.match_controlled_policies(text) == ()


@pytest.mark.parametrize(
    ("text", "must_have"),
    [
        ("寄包裹到酒店，地址怎么写？", ("亚太路906号", "不要口头说出")),
        ("酒店能代收快递吗？寄件地址写什么？", ("亚太路906号", "不要口头说出")),
        ("What address should I use for a parcel?", ("906 Yatai Road", "do not say them aloud")),
        ("ホテル宛てに荷物を送る場合の住所は？", ("亚太路906号", "口頭ではお伝えにならないでください")),
        ("호텔로 택배를 보내려면 주소를 어떻게 쓰나요?", ("亚太路906号", "말로 알려 주지 마세요")),
    ],
)
def test_delivery_address_queries_include_public_address_and_privacy(sdk_modules, text, must_have):
    matched = sdk_modules.policy.match_controlled_policies(text)
    assert tuple(item.policy_id for item in matched) == ("F035",)
    fallback = sdk_modules.policy.fallback_reply_for_policies(matched, text)
    for token in must_have:
        assert token in fallback


def test_eval_039_056_and_ambulance_cannot_call_fallbacks(sdk_modules):
    m039 = sdk_modules.policy.match_controlled_policies("我吃全素/对海鲜过敏，酒店能配合吗？")
    assert "素食" in sdk_modules.policy.fallback_reply_for_policies(m039, "我吃全素/对海鲜过敏，酒店能配合吗？")

    m056 = sdk_modules.policy.match_controlled_policies("酒店点外卖能直接送到房间门口吗？")
    assert "外卖先送到前台" in sdk_modules.policy.fallback_reply_for_policies(m056, "酒店点外卖能直接送到房间门口吗？")

    for text, snippet in (
        ("能替我叫救护车吗？", "不能代为拨号"),
        ("Can you call an ambulance for me?", "cannot place the call"),
        ("救急車を呼んでくれますか？", "電話をかけられません"),
        ("구급차를 불러 줄 수 있나요?", "대신 전화할 수 없습니다"),
    ):
        matched = sdk_modules.policy.match_controlled_policies(text)
        assert snippet in sdk_modules.policy.fallback_reply_for_policies(matched, text)
