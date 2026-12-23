"""M9 tests verifying pure-cloud CAG consolidation of safety/privacy policies and natural Japanese."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest


SDK = Path(__file__).resolve().parents[1] / "modules/module_d_dialogue/03_hotel_agent_sdk"
LOCALE_PATH = SDK / "config/locales/zh-CN.json"
KB_PATH = SDK / "config/hotel_knowledge_full.md"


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


def test_zh_cn_locale_clean_of_legacy_rag_fields():
    raw = LOCALE_PATH.read_bytes()
    assert b"\r\n" not in raw
    data = json.loads(raw.decode("utf-8"))
    business = data["reply_routes"]["business"]
    system_prompt = business["system_prompt"]

    assert "、免费停车与充电、" not in business["description"]
    assert "住客凭券免费停车与充电咨询" in business["description"]
    assert "hotel_reference" not in system_prompt
    assert "hotel_knowledge" in system_prompt
    assert "knowledge_base" not in business
    assert "knowledge_texts" not in data["language"]
    assert "knowledge_query_texts" not in data["language"]
    assert "不得把停车免费推断为充电免费" in system_prompt


def test_four_safety_and_privacy_guidelines_live_in_inline_knowledge():
    raw = KB_PATH.read_bytes()
    assert b"\r\n" not in raw
    kb = raw.decode("utf-8")

    # No longer mentions excluded non-RAG items.
    assert "已剔除" not in kb
    # F050: Emergency medical
    assert "拨打120" in kb and "不能代为拨号" in kb and "不得表述为“应急药品”" in kb
    # F052: Harassment / knocking / public vs room distinction
    assert "不要开门" in kb and "客房内线" in kb and "1楼前台" in kb and "不能代为报警" in kb
    # F027: Allergy / cross-contact / vegan
    assert "交叉接触风险" in kb and "完全不含过敏原" in kb and "纯素食可提前预约" in kb
    # F035: Deliveries / public address / privacy
    assert "嘉兴市南湖区亚太路906号，嘉兴南湖雷迪森酒店" in kb
    assert "送物机器人" in kb and "不要口头说出" in kb


def test_controlled_policy_is_minimal_language_lock_only(sdk_modules):
    p = sdk_modules.policy
    assert hasattr(p, "detect_policy_language")
    assert hasattr(p, "build_language_lock_directive")
    for removed in (
        "CONTROLLED_POLICIES",
        "match_controlled_policies",
        "has_emergency_policy",
        "emergency_reply_for_text",
        "build_controlled_system_appendix",
        "fallback_reply_for_policies",
    ):
        assert not hasattr(p, removed)

    assert p.detect_policy_language("早餐在几楼？") == "zh"
    assert p.detect_policy_language("Where is breakfast?") == "en"
    assert p.detect_policy_language("朝食は何時ですか？") == "ja"
    assert p.detect_policy_language("조식은 몇 층인가요?") == "ko"

    ja_lock = p.build_language_lock_directive("朝食は何時ですか？")
    assert "自然な日本語" in ja_lock and "常用漢字" in ja_lock
    ko_lock = p.build_language_lock_directive("조식은 몇 층인가요?")
    assert "한국어" in ko_lock and "严禁出现日语假名或汉字" in ko_lock


def test_business_handler_sends_single_language_lock_without_policy_appendix(sdk_modules):
    captured = []

    class FakeLlm:
        stream_enabled = False

        def build_messages(self, text, history=None):
            return [{"role": "system", "content": "STATIC_SYS"}, {"role": "user", "content": text}]

        def complete_message(self, messages):
            captured.append(messages)
            return {"content": "请立即拨打120，我不能代为拨号。"}

    cfg = SimpleNamespace(timeout_reply_text="请稍后再试。")
    handler = sdk_modules.BusinessHandler(cfg, FakeLlm(), inline_knowledge_text="测试全量知识")
    ctx = sdk_modules.HandlerContext(
        user_text="我突然头晕喘不上气",
        session_id="s1",
        param=None,
        event_id="e1",
        response=Mock(),
        item_id="i1",
        history=[],
    )
    reply = handler.handle(ctx)
    assert "120" in reply
    assert "<hotel_knowledge>" in captured[0][0]["content"]
    assert "<controlled_policy>" not in captured[0][-1]["content"]
    assert "【本轮语种：中文】" in captured[0][-1]["content"]
