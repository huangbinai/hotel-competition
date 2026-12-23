"""M9.4 offline regression tests for Module D playing guard, timing logs, ASR map, and FAQ recall."""

from __future__ import annotations

import json
import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from deploy.scripts import dialogue_rehearsal as trial


SDK = Path(__file__).resolve().parents[1] / "modules/module_d_dialogue/03_hotel_agent_sdk"


def _make_engine(monkeypatch):
    with trial._engine_module() as entry:
        engine = object.__new__(entry.HotelDialogueEngine)
        engine.tts_state = None
        engine.tts_state_updated_at = None
        engine._last_reply_chars = 0
        engine.asr_corrector = entry.AsrCorrector.from_file()
        engine.control_state = SimpleNamespace(proactive_muted=False, guide_mute_state=None)
        engine.metrics = Mock()
        engine.metrics.begin_guide.return_value = SimpleNamespace(reply="", direct_allowed=False)
        engine.ota_manager = Mock()
        engine.ota_manager.evaluate_and_trigger.return_value = (None, False)
        engine.conversation = Mock()
        engine.conversation.get_history.return_value = []
        engine.scope_router = Mock()
        engine.scope_router.classify.return_value = SimpleNamespace(route="business")
        engine.llm_waiting_replies = {"business": ()}
        engine.llm_timeout_replies = {"business": "timeout"}

        def _dispatch(_route, ctx):
            ctx.response.on_vlm_item_delta(ctx.event_id, ctx.item_id, "您好，由拳包厢在13楼。")
            ctx.response.on_vlm_item_done(ctx.event_id, ctx.item_id)
            ctx.response.on_vlm_done(ctx.event_id)
            return "您好，由拳包厢在13楼。"

        engine.route_dispatcher = Mock(dispatch=_dispatch)
        return entry, engine


def test_stale_tts_playing_state_auto_clears_and_barge_in_flag_works(monkeypatch):
    entry, engine = _make_engine(monkeypatch)
    monkeypatch.setenv("HOTEL_TTS_PLAYING_MAX_SEC", "1.0")
    monkeypatch.delenv("HOTEL_IGNORE_WHILE_SPEAKING", raising=False)

    engine.handle_state("guest", "ev0", "tts_status", json.dumps({"state": "playing"}))
    assert engine.tts_state == "playing"
    assert engine.tts_state_updated_at is not None

    # Within guard window: still blocked.
    assert engine._is_tts_actively_playing() is True

    # Simulate stale playing state beyond guard_sec (default min 2.0 when chars > 0, or 1.0 when chars == 0).
    engine.tts_state_updated_at = time.monotonic() - 2.5
    raw = Mock()
    adapter = entry.UnifiedResponseAdapter(raw, mode="llm")
    engine.handle_text_request(
        agent_id="guest", event_id="ev1", raw_text="由拳包厢在几楼？", param=None, response=adapter,
    )
    assert engine.tts_state == "idle_timeout"
    assert adapter.first_delta_at is not None
    raw.on_llm_done.assert_called_once_with("ev1")

    # With HOTEL_IGNORE_WHILE_SPEAKING=false, barge-in is immediately allowed even right after playing starts.
    monkeypatch.setenv("HOTEL_IGNORE_WHILE_SPEAKING", "false")
    engine.handle_state("guest", "ev2", "tts_status", json.dumps({"state": "playing"}))
    raw2 = Mock()
    adapter2 = entry.UnifiedResponseAdapter(raw2, mode="llm")
    engine.handle_text_request(
        agent_id="guest", event_id="ev3", raw_text="前台在哪里？", param=None, response=adapter2,
    )
    assert engine.tts_state == "interrupted"
    raw2.on_llm_done.assert_called_once_with("ev3")


def test_first_delta_at_and_log_conversation_stage_timings(caplog):
    with trial._engine_module() as entry:
        raw = Mock()
        adapter = entry.UnifiedResponseAdapter(raw, mode="llm")
        assert adapter.first_delta_at is None
        adapter.on_vlm_item_delta("e1", "i1", "您好")
        first = adapter.first_delta_at
        assert first is not None
        adapter.on_vlm_item_delta("e1", "i1", "，欢迎。")
        assert adapter.first_delta_at == first
        adapter.on_vlm_item_done("e1", "i1")
        adapter.begin_reply("e1", "i2")
        assert adapter.first_delta_at is None

        with caplog.at_level(logging.INFO):
            entry.log_conversation(
                agent_id="g",
                event_id="e1",
                user_text="hi",
                intent="business",
                assistant_text="hello",
                elapsed_ms=123.4,
                route_ms=45.6,
                first_delta_ms=89.0,
            )
        assert "route_ms=45.6" in caplog.text
        assert "first_delta_ms=89.0" in caplog.text
        assert "elapsed_ms=123.4" in caplog.text


def test_asr_corrector_covers_m94_real_device_typos():
    with trial._engine_module() as entry:
        corrector = entry.AsrCorrector.from_file()
        assert corrector.normalize("VIP 12油全包箱在12楼还是三楼") == "VIP 12由拳包厢在12楼还是三楼"
        # Legacy English laundry/long-rain ASR mapping removed per CAG cleanup.
        assert corrector.normalize("Where is the Long rain room?") == "Where is the Long rain room?"


def test_scope_router_fast_route_skips_llm_for_clear_hotel_queries(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    from scope_router import ScopeRoute, ScopeRouter, ScopeRouterConfig

    monkeypatch.delenv("HOTEL_FAST_ROUTE", raising=False)
    config = ScopeRouterConfig.from_file(SDK / "config.json")
    llm = Mock()
    llm.build_messages.return_value = [{"role": "user", "content": "x"}]
    llm.complete_message.return_value = {"tool_calls": [{"function": {"name": "general", "arguments": "{}"}}]}

    # Explicit fast_route=True runs zero-LLM deterministic routing across 4 languages.
    fast_router = ScopeRouter(llm_client=llm, config=config, fast_route=True)
    for query in (
        "VIP 12由拳包厢在12楼还是13楼？",
        "Is there a gym and laundry room?",
        "朝食は何時からですか？",
        "아침 식사는 몇 시까지인가요?",
        "我想先吃个饭再夜游，半天够吗？怎么搭配？",
        "嘉兴天主堂里面能进去拍照吗？",
        "你好，请用普通话跟我打个招呼",
    ):
        assert fast_router.classify(query).route == "business"
    assert fast_router.classify("取消带我去前台").route is ScopeRoute.STOP
    assert fast_router.classify("别讲早餐了，停一下").route is ScopeRoute.STOP
    assert fast_router.classify("挥挥手打个招呼").route is ScopeRoute.SKILL
    assert fast_router.classify("帮我跳支舞").route is ScopeRoute.SKILL
    llm.complete_message.assert_not_called()

    # Default injected llm_client keeps legacy LLM path (compatible with offline rehearsals).
    llm.reset_mock()
    default_router = ScopeRouter(llm_client=llm, config=config)
    assert default_router.classify("前台在哪里？").route == "general"
    llm.complete_message.assert_called_once()

    # Env flag can force fast_route off even when llm_client is passed.
    monkeypatch.setenv("HOTEL_FAST_ROUTE", "false")
    disabled_router = ScopeRouter(llm_client=llm, config=config)
    assert disabled_router._fast_route is False


def test_asr_corrector_contextual_sauc_fixes(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    from scope_router import ScopeRouter, ScopeRouterConfig

    with trial._engine_module() as entry:
        corrector = entry.AsrCorrector.from_file()
        assert corrector.normalize("VIP 12油钱包厢在12楼还是三楼？") == "VIP 12由拳包厢在12楼还是三楼？"
        assert corrector.normalize("VIP 12邮箱包厢在12楼还是三楼？") == "VIP 12由拳包厢在12楼还是三楼？"
        assert corrector.normalize("我的邮箱地址是什么") == "我的邮箱地址是什么"
        assert corrector.normalize("VIP 12全包厢在几楼？") == "VIP 12由拳包厢在几楼？"
        assert corrector.normalize("12楼全包厢在12楼还是10。") == "12楼全包厢在12楼还是10。"
        # Legacy ASR workarounds removed per pure-cloud CAG cleanup.
        assert corrector.normalize("Where is the london room?") == "Where is the london room?"
        assert corrector.normalize("트럼프는 어디에 있나요?") == "트럼프는 어디에 있나요?"

        llm = Mock()
        config = ScopeRouterConfig.from_file(SDK / "config.json")
        fast_router = ScopeRouter(llm_client=llm, config=config, fast_route=True)
        assert fast_router.classify("프런트는 어디에 있나요?").route == "business"
        assert fast_router.classify("프론트는 어디에 있나요?").route == "business"
        llm.complete_message.assert_not_called()


def test_language_lock_injected_in_general_and_business_handlers(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    import controlled_policy
    from base_handler import HandlerContext
    from handlers.general_chat_handler import GeneralChatHandler

    ko_lock = controlled_policy.build_language_lock_directive("안내해 줘서 정말 감사합니다!")
    assert "한국어" in ko_lock and "严禁出现日语假名" in ko_lock
    # Keep language lock free of unrelated business words that caused EVAL-110 drift.
    assert "웨허" not in ko_lock and "프런트" not in ko_lock
    ja_lock = controlled_policy.build_language_lock_directive("ありがとうございました！")
    assert "日本語" in ja_lock and "自然な日本語" in ja_lock
    assert "セルフチェックイン機" not in ja_lock

    captured = []

    class FakeLlm:
        stream_enabled = False

        def build_messages(self, text, history=None):
            return [{"role": "system", "content": "sys"}, {"role": "user", "content": text}]

        def complete_message(self, messages):
            captured.extend(messages)
            return {"content": "감사합니다!"}

    cfg = SimpleNamespace(timeout_reply_text="timeout")
    handler = GeneralChatHandler(cfg, FakeLlm())
    ctx = HandlerContext(
        user_text="안내해 줘서 정말 감사합니다!", session_id="s1", param=None,
        event_id="e1", response=Mock(), item_id="i1", history=[],
    )
    assert handler.handle(ctx) == "감사합니다!"
    assert "【本轮语种：한국어】" in captured[0]["content"]


def test_english_sentence_boundary_ignores_decimals(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    from llm_client import _contains_sentence_boundary

    assert _contains_sentence_boundary("Yes.") is True
    assert _contains_sentence_boundary("Breakfast is on the 13th floor.") is True
    assert _contains_sentence_boundary("It is 7.5 km away") is False
    assert _contains_sentence_boundary("早餐在13楼。") is True


def test_zh_cn_locale_prescan_fact_and_guide_guards():
    raw = (SDK / "config/locales/zh-CN.json").read_bytes()
    assert b"\r\n" not in raw
    data = json.loads(raw.decode("utf-8"))
    biz = data["reply_routes"]["business"]["system_prompt"]
    gen = data["reply_routes"]["general"]["system_prompt"]
    assert len(biz) < 700
    assert len(gen) < 400
    for snippet in (
        "安全与隐私提醒优先于字数精简",
        "室内恒温泳池",
        "绝不断言确定没有",
        "严禁说“请跟我来”",
        "不混淆1楼前台与自助入住机",
        "全域无烟",
    ):
        assert snippet in biz
    assert "严禁无故致歉" in gen


def test_scope_router_fast_routes_thank_you_turns_to_general(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    from scope_router import ScopeRouter, ScopeRouterConfig

    llm = Mock()
    config = ScopeRouterConfig.from_file(SDK / "config.json")
    fast_router = ScopeRouter(llm_client=llm, config=config, fast_route=True)
    for query in (
        "谢谢你带路，服务真好，再见！",
        "ありがとうございました！とても助かりました。",
        "안내해 줘서 정말 감사합니다!",
        "Thank you so much, goodbye!",
        "你好",
    ):
        assert fast_router.classify(query).route == "general"
    # Compound query with thank-you + business intent must still route to business.
    assert fast_router.classify("谢谢，请问早餐几点？").route == "business"
    llm.complete_message.assert_not_called()


def test_fix5_noise_fragments_fast_route_and_asr_corrections(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    from scope_router import ScopeRoute, ScopeRouter, ScopeRouterConfig, is_spurious_asr_fragment

    llm = Mock()
    config = ScopeRouterConfig.from_file(SDK / "config.json")
    fast_router = ScopeRouter(llm_client=llm, config=config, fast_route=True)

    for frag in ("¡Chau!", "!Chao!", "¡Chao!", "试试。", "请问。", "Adiós", "Привет", "สวัสดี", "مرحبا", "Xin chào"):
        assert is_spurious_asr_fragment(frag) is True
        assert fast_router.classify(frag).route is ScopeRoute.NOISE
    llm.complete_message.assert_not_called()

    for valid in ("パスポートで。", "외국인인.", "你好", "停止", "确认去前台", "Where is Jia Café?", "Jia Café在哪？"):
        assert is_spurious_asr_fragment(valid) is False

    for query in (
        "你们酒店具体在什么位置？",
        "房间里有浴缸吗？",
        "房间的窗户能全部打开吗？",
        "贵重物品放哪安全。",
        "외국인인.",
    ):
        assert fast_router.classify(query).route == "business"
    llm.complete_message.assert_not_called()

    with trial._engine_module() as entry:
        corrector = entry.AsrCorrector.from_file()
        assert corrector.normalize("邮箱包厢和禾兴包厢在12楼吗？") == "由拳包厢和禾兴包厢在12楼吗？"
        assert corrector.normalize("油泉包厢在几楼？") == "由拳包厢在几楼？"
        # Removed risky global rewrite.
        assert corrector.normalize("早饭在几号楼？几点结束？") == "早饭在几号楼？几点结束？"


def test_m9_cleanup_brand_lf_and_single_normalize(monkeypatch):
    # Brand consistency: Landison everywhere, no Radisson / 래디슨.
    kb_text = (SDK / "config/hotel_knowledge_full.md").read_text(encoding="utf-8")
    assert "Landison Hotel Jiaxing Nanhu" in kb_text and "Radisson" not in kb_text

    # LF-only check across active SDK files.
    for path in (
        SDK / "controlled_policy.py",
        SDK / "metrics_logger.py",
        SDK / "handlers/business_handler.py",
        SDK / "scope_router.py",
        SDK / "hotel_extensions.py",
        SDK / "main.py",
        SDK / "config/locales/zh-CN.json",
        SDK / "config/asr_confusion_map.json",
        SDK / "config/hotel_knowledge_full.md",
    ):
        assert b"\r" not in path.read_bytes(), f"CRLF found in {path}"

    # Verify HotelDialogueEngine.handle_text_request skips re-normalizing when normalized_text is passed.
    _, engine = _make_engine(monkeypatch)
    engine.asr_corrector = Mock()
    engine.asr_corrector.normalize.side_effect = AssertionError("should not normalize twice")
    raw = Mock()
    with trial._engine_module() as entry:
        adapter = entry.UnifiedResponseAdapter(raw, mode="llm")
        engine.handle_text_request(
            agent_id="g",
            event_id="ev-once",
            raw_text="油泉包厢在几楼？",
            param=None,
            response=adapter,
            trigger_type="audio2llm",
            normalized_text="由拳包厢在几楼？",
        )
    engine.asr_corrector.normalize.assert_not_called()


def test_inline_cag_static_prefix_cache_and_dynamic_user_tail(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    from app_config import LlmModelConfig, load_reply_route_configs
    from base_handler import HandlerContext
    from handlers.business_handler import BusinessHandler

    # Verify Ark thinking disabled mode works in both ark and auto modes.
    monkeypatch.setenv("HOTEL_LLM_THINK_MODE", "ark")
    ark_cfg = LlmModelConfig.from_dict({
        "provider": "openai_compatible",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "api_key_env": "BUSINESS_LLM_API_KEY",
        "model": "deepseek-v4-1-flash-261214",
    })
    assert ark_cfg.extra_body == {"thinking": {"type": "disabled"}}
    monkeypatch.setenv("HOTEL_LLM_THINK_MODE", "auto")
    auto_ark_cfg = LlmModelConfig.from_dict({
        "provider": "openai_compatible",
        "base_url": "https://ark.cn-beijing.volces.com/api/v3",
        "api_key_env": "BUSINESS_LLM_API_KEY",
        "model": "deepseek-v4-1-flash-261214",
    })
    assert auto_ark_cfg.extra_body == {"thinking": {"type": "disabled"}}

    monkeypatch.setenv("AGIBOT_APP_ID", "a")
    monkeypatch.setenv("AGIBOT_APP_KEY", "k")
    monkeypatch.setenv("AGIBOT_APP_SECRET", "s")
    monkeypatch.setenv("AGIBOT_AGENT_CODE", "AI_AGENT_4d183159")
    monkeypatch.setenv("HOTEL_KB_PROVIDER", "inline_context")
    monkeypatch.setenv("HOTEL_KB_INLINE_PATH", "config/hotel_knowledge_full.md")
    biz_cfg, = [r for r in load_reply_route_configs(SDK / "config.json") if r.name == "business"]

    captured: list[list[dict]] = []

    class FakeLlm:
        stream_enabled = False

        def build_messages(self, text, history=None):
            return [{"role": "system", "content": "STATIC_SYS"}, {"role": "user", "content": f"Q:{text}"}]

        def complete_message(self, messages):
            captured.append(messages)
            return {"content": "ok"}

    handler = BusinessHandler(biz_cfg, FakeLlm(), None)
    assert handler._inline_knowledge_text
    for q in (
        "你们酒店具体在什么位置？",
        "What time is breakfast?",
        "ホテル点外卖能直接送到房间门口吗？",
        "对海鲜过敏怎么办？",
    ):
        handler.handle(HandlerContext(q, "s", None, "e", Mock(), "i", []))

    # System prompt MUST be byte-identical across all 4 turns for Prefix Cache hits!
    system_prefixes = {m[0]["content"] for m in captured}
    assert len(system_prefixes) == 1
    sys_text = next(iter(system_prefixes))
    assert "<hotel_knowledge>" in sys_text and "亚太路906号" in sys_text
    assert "Landison Hotel Jiaxing Nanhu" in sys_text
    # Dynamic language lock lives in the final user message; no legacy <controlled_policy> or <hotel_reference>.
    assert "【本轮语种：中文】" in captured[0][-1]["content"]
    assert "Reply strictly in natural English" in captured[1][-1]["content"]
    assert "<controlled_policy>" not in captured[2][-1]["content"]
    assert "<controlled_policy>" not in captured[3][-1]["content"]
    assert "<hotel_reference" not in captured[2][-1]["content"]

    # LF-only check on new full knowledge file and updated templates.
    for rel in ("config/hotel_knowledge_full.md", "config.json", ".env.example", "app_config.py"):
        assert b"\r" not in (SDK / rel).read_bytes(), f"CRLF in {rel}"


def test_iter_smooth_tts_chunks_and_ja_glossary_zero_kanji(monkeypatch):
    import re
    monkeypatch.syspath_prepend(str(SDK))
    from hotel_extensions import iter_smooth_tts_chunks

    # Tiny 1-2 char Chinese deltas merge cleanly into clause chunks with no newlines.
    zh_in = iter(["早", "餐", "在", "13", "楼", "，", "\n", "周", "一", "至", "周", "五", "07:00", "-", "10:00", "。"])
    zh_out = list(iter_smooth_tts_chunks(zh_in))
    assert "".join(zh_out) == "早餐在13楼，周一至周五07:00-10:00。"
    assert all("\n" not in c for c in zh_out)
    assert len(zh_out) <= 3

    # English decimals & newline joining stay intact without breaking words or numbers.
    en_in = iter(["It ", "is ", "7.", "5 ", "km ", "away.\n", "Breakfast ", "is ", "at ", "07:00."])
    en_out = list(iter_smooth_tts_chunks(en_in))
    assert "".join(en_out) == "It is 7.5 km away. Breakfast is at 07:00."
    assert all("\n" not in c for c in en_out)
    assert len(en_out) == 2

    # Japanese column of hotel_knowledge_full.md Section 8 uses natural Japanese with katakana proper nouns.
    kb = (SDK / "config/hotel_knowledge_full.md").read_text(encoding="utf-8")
    sec8 = kb.split("## 八、", 1)[1]
    assert "朝食ビュッフェ" in sec8
    assert "ジア・カフェ（13階）" in sec8
    assert "ユンハー中華レストラン（12階）" in sec8
    for line in sec8.splitlines():
        if line.startswith("- ") and "｜" in line:
            parts = line.split("｜")
            assert len(parts) == 3, line

    from hub_bridge import CHECKIN_COMPLETE_SPEECH, OTA_SPOKEN_SUFFIX
    from ota_manager import SERVICE_COMPLETE_SPEECH

    assert "ご予約" in OTA_SPOKEN_SUFFIX["ja"] and "ご感想" in OTA_SPOKEN_SUFFIX["ja"]
    assert "お受け取りが完了" in CHECKIN_COMPLETE_SPEECH["ja"]
    assert "目的地に到着" in SERVICE_COMPLETE_SPEECH["nav_arrived"]["ja"]
    for ja_text in (
        OTA_SPOKEN_SUFFIX["ja"],
        CHECKIN_COMPLETE_SPEECH["ja"],
        SERVICE_COMPLETE_SPEECH["nav_arrived"]["ja"],
    ):
        for legacy in ("ごよやく", "おうけとり", "もくてきち", "そっちょく"):
            assert legacy not in ja_text

    for rel in (
        "controlled_policy.py",
        "hotel_extensions.py",
        "hub_bridge.py",
        "ota_manager.py",
        "handlers/business_handler.py",
        "handlers/general_chat_handler.py",
        "config/locales/zh-CN.json",
        "config/hotel_knowledge_full.md",
    ):
        assert b"\r" not in (SDK / rel).read_bytes(), f"CRLF in {rel}"
