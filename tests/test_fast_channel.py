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
        "先去前台再去洗手间",
        "带我去南湖厅",
        "带我去云禾中餐厅",
        "带我去二楼会议室",
        "带我去户外草坪",
        "带我去曜大堂吧",
        "带我去前台或者洗手间",
    ],
)
def test_guardrails_fall_through_to_slow_channel(fast: FastChannel, text: str) -> None:
    assert fast.match(text) is None, f"guardrail failed for {text!r}"
