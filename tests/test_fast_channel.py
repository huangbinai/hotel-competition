"""Tests for declarative Fast Channel intents, colocated POIs, and strict guardrails."""

from __future__ import annotations

import pytest

from hotel_bot.config import ROOT
from hotel_bot.dialogue.fast_channel import FastChannel


@pytest.fixture()
def fast() -> FastChannel:
    return FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")


def test_noise_filtered(fast: FastChannel) -> None:
    for text in ("...", "嗯", "试试", "¡hola!"):
        res = fast.match(text)
        assert res is not None and res.intent == "noise", f"expected noise for {text!r}"


def test_nav_cancel_and_stop_semantics(fast: FastChannel) -> None:
    assert fast.match("取消带路").intent == "cancel_return"  # type: ignore[union-attr]
    assert fast.match("不用带了").intent == "cancel_return"  # type: ignore[union-attr]
    assert fast.match("停一下").intent == "stop_hold"  # type: ignore[union-attr]
    assert fast.match("hold on").intent == "stop_hold"  # type: ignore[union-attr]
    assert fast.match("闭嘴").intent == "stop_speech"  # type: ignore[union-attr]


def test_explicit_guide_and_colocated_disambiguation(fast: FastChannel) -> None:
    front = fast.match("带我去前台")
    assert front is not None and front.intent == "guide" and front.poi_id == "front_desk"

    rest = fast.match("带我去全日餐厅")
    assert rest is not None and rest.intent == "guide" and rest.poi_id == "restaurant"
    assert "电梯" in rest.reply

    lug = fast.match("带我去行李寄存处")
    assert lug is not None and lug.intent == "guide" and lug.poi_id == "luggage"
    assert "前台" in lug.reply

    en = fast.match("Please guide me to the restroom")
    assert en is not None and en.intent == "guide" and en.poi_id == "restroom" and en.lang == "en"


def test_pending_guide_confirmation_ttl(fast: FastChannel) -> None:
    fast.set_pending_guide("s1", "elevator", now=100.0)
    assert fast.match("好的", session_id="s1", now=115.0).poi_id == "elevator"  # type: ignore[union-attr]
    # Consumed once.
    assert fast.match("好的", session_id="s1", now=116.0) is None

    fast.set_pending_guide("s2", "ballroom", now=100.0)
    assert fast.match("走吧", session_id="s2", now=125.0) is None


def test_compound_confirmation_requires_a_current_offer_in_the_same_session(fast: FastChannel) -> None:
    for reply in ("是的，带我过去。", "好的, 请带我去吧！", "对，麻烦你带路。", "是的带我过去", "好。带我去吧"):
        assert fast.is_guide_confirmation(reply)
        assert not fast.is_explicit_guide_command(reply)
        fast.set_pending_guide("guest", "hecheng", now=0)
        assert fast.match(reply, session_id="other", now=10) is None
        go = fast.match(reply, session_id="guest", now=13)
        assert go and (go.intent, go.poi_id) == ("guide", "hecheng")
        assert fast.match(reply, session_id="guest", now=14) is None
        fast.set_pending_guide("guest", "niandai", now=20)
        assert fast.match(reply, session_id="guest", now=41) is None


def test_extra_clauses_or_questions_do_not_confirm_the_offered_route(fast: FastChannel) -> None:
    for reply in ("是的，不用带我过去。", "是的，带我过去吗？", "好的，带我过去？", "好的，等会儿带我去。",
                  "是的，带我去前台。", "是的，带我过去再去前台。", "“是的，带我过去”怎么说？"):
        assert not fast.is_guide_confirmation(reply)
        fast.set_pending_guide("guest", "hecheng", now=0)
        result = fast.match(reply, session_id="guest", now=13)
        assert not result or result.poi_id != "hecheng"
        assert fast.match("是的，带我过去。", session_id="guest", now=14) is None


def test_gestures_and_faqs(fast: FastChannel) -> None:
    g = fast.match("给我比个心")
    assert g is None  # not exact trigger "比心" -> safely falls through to LLM
    g2 = fast.match("比心")
    assert g2 is not None and g2.intent == "gesture" and g2.gesture_id == "hand_heart"
    w = fast.match("挥挥手")
    assert w is not None and w.intent == "gesture" and w.gesture_id == "wave_hands"

    faq = fast.match("早餐几点开始")
    assert faq is not None and faq.intent == "faq" and faq.faq_id == "breakfast_hours"
    wifi = fast.match("wifi密码是多少")
    assert wifi is not None and wifi.intent == "faq" and wifi.faq_id == "unrecorded_wifi"


@pytest.mark.parametrize(
    "text",
    [
        "不要带我去前台",
        "我不想去洗手间",
        "“带我去前台”是什么意思",
        "带我去南湖厅",
        "带我去云禾中餐厅附近的商店",
        "带我去二楼四季国际宴会厅",
        "带我去户外草坪",
        "带我去曜大堂吧和前台",
        "带我去前台或者洗手间",
    ],
)
def test_guardrails_fall_through_to_slow_channel(fast: FastChannel, text: str) -> None:
    assert fast.match(text) is None, f"guardrail failed for {text!r}"


def test_4lang_nav_cancel_and_welcome_origin_return(fast: FastChannel) -> None:
    assert fast.match("cancel the navigation").intent == "cancel_return"  # type: ignore[union-attr]
    assert fast.match("案内をやめて").intent == "cancel_return"  # type: ignore[union-attr]
    assert fast.match("길 안내 취소").intent == "cancel_return"  # type: ignore[union-attr]
    assert fast.match("别带路了").intent == "cancel_return"  # type: ignore[union-attr]

    for phrase, expected_lang in (
        ("回迎宾原点", "zh"),
        ("归位", "zh"),
        ("return to welcome origin", "en"),
        ("ウェルカム原点に戻って", "ja"),
        ("웰컴 원점으로 돌아가", "ko"),
    ):
        # Idle return_origin asks 20s confirmation instead of walking off immediately
        offer = fast.match(phrase, session_id=f"idle_{expected_lang}", is_navigating=False)
        assert offer is not None and offer.intent == "guide_offer" and offer.poi_id == "welcome_origin" and offer.lang == expected_lang
        # Confirming immediately departs to welcome_origin
        go = fast.match("好的" if expected_lang == "zh" else ("ok" if expected_lang == "en" else ("はい" if expected_lang == "ja" else "네")), session_id=f"idle_{expected_lang}", is_navigating=False)
        assert go is not None and go.intent == "guide" and go.poi_id == "welcome_origin" and go.return_origin
        # While actively navigating, return_origin departs directly
        direct = fast.match(phrase, session_id=f"nav_{expected_lang}", is_navigating=True)
        assert direct is not None and direct.intent == "guide" and direct.poi_id == "welcome_origin" and direct.lang == expected_lang
    # Negated return-to-origin still falls through to Slow Channel
    assert fast.match("不要回迎宾原点") is None


@pytest.mark.parametrize("language,escort,solo,yes", [
    ("zh", "带我回迎宾点", "你回去吧", "好的"),
    ("en", "Take me back to the welcome area", "Go back to the welcome area", "Yes"),
    ("ja", "ロビーのお迎えの場所まで連れて戻ってください", "ロビーのお迎えの場所に戻ってください", "はい"),
    ("ko", "로비 안내 공간까지 다시 데려다 주세요", "로비 안내 공간으로 돌아가세요", "네"),
])
def test_same_welcome_point_has_distinct_confirmations_and_departures(fast, language, escort, solo, yes):
    results = []
    for words, returning in ((escort, False), (solo, True)):
        assert fast.is_return_origin_command(words) is returning
        offer = fast.match(words, session_id=language)
        assert offer.intent == "guide_offer" and offer.lang == language and offer.return_origin is returning
        go = fast.match(yes, session_id=language)
        assert go.intent == "guide" and go.lang == language and go.return_origin is returning
        assert go.poi_id == offer.poi_id == "welcome_origin"
        results.append((offer.reply, go.reply))
    assert results[0][0] != results[1][0] and results[0][1] != results[1][1]


def test_colocated_restaurant_luggage_and_localized_ja_ko_replies(fast: FastChannel) -> None:
    for text in ("带我去餐厅", "Please take me to the restaurant", "带我去二楼会议室"):
        result = fast.match(text)
        assert result and result.intent == "clarify" and result.poi_id is None
    assert fast.match("Take me to Jia Cafe").poi_id == "restaurant"  # type: ignore[union-attr]
    assert fast.match("带我去寄放行李").poi_id == "luggage"  # type: ignore[union-attr]
    yunhe = fast.match("带我去中餐厅")
    assert yunhe and yunhe.poi_id == "elevator" and yunhe.dining_id == "yunhe"
    bar = fast.match("带我去曜大堂吧")
    assert bar and bar.intent == "guide" and bar.poi_id == "elevator" and bar.dining_id == "lobby_bar"
    assert bar.reply == "好的，我带您去曜大堂吧，请随我来。"

    ja_m = fast.match("トイレに案内してください")
    assert ja_m is not None and ja_m.poi_id == "restroom" and "洗手间" not in ja_m.reply
    ko_m = fast.match("화장실 안내해 주세요")
    assert ko_m is not None and ko_m.poi_id == "restroom" and "洗手间" not in ko_m.reply


def test_faq_false_positive_guards_and_negation_clears_pending(fast: FastChannel) -> None:
    assert fast.match("明天早餐时间是几点？另外退房后还能免费停车吗？") is None
    packing = fast.match("早餐时间能打包带走吗")
    assert packing and packing.faq_id == "faq_026" and "不支持整体打包" in packing.reply
    assert fast.match("自助洗衣收费吗") is None

    fast.set_pending_guide("s9", "front_desk", now=100.0)
    assert fast.match("我不想去了", session_id="s9", now=105.0) is None
    # Pending guide was cleared by negation, so later "好的" does not trigger old guide
    assert fast.match("好的", session_id="s9", now=108.0) is None
