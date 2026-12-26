"""Tests for DialogueEngine dual-channel dispatch, Prefix Cache stability, and tool calling."""

from __future__ import annotations

from typing import Any

from hotel_bot.config import Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.models import ToolCall
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState


def _build_engine(llm_caller=None):
    settings = Settings.load()
    pois_data = settings.load_pois()
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois_data["pois"], mock=True)
    backend = MockRobotBackend()
    robot = RobotService(backend, state, db, pois=pois_data["pois"])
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
    return engine, backend, state, db


def test_fast_channel_bypasses_llm_and_dispatches_in_process() -> None:
    llm_hits = 0

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        nonlocal llm_hits
        llm_hits += 1
        return "should not run", [], 0

    engine, backend, _, db = _build_engine(llm_caller=fake_llm)
    try:
        res = engine.handle_text("s1", "带我去前台")
        assert res.channel == "fast"
        assert res.intent == "guide"
        assert llm_hits == 0
        assert res.tool_results[0]["ok"] is True
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "front_desk" for c in backend.commands)
        assert db.list_dialogue_turns(1)[0]["channel"] == "fast"
    finally:
        db.close()


def test_prefix_cache_system_prompt_is_byte_identical_across_languages() -> None:
    seen_systems: list[str] = []

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        seen_systems.append(messages[0]["content"])
        return "好的。", [], 1024

    engine, _, _, db = _build_engine(llm_caller=fake_llm)
    try:
        engine.handle_text("zh", "请问周边有什么适合散步的公园？")
        engine.handle_text("en", "Tell me about nearby parks for a walk.")
        engine.handle_text("ja", "近くの散歩におすすめの公園はありますか？")
        engine.handle_text("ko", "주변에 산책하기 좋은 공원이 있나요?")
        assert len(seen_systems) == 4
        assert len(set(seen_systems)) == 1
    finally:
        db.close()


def test_slow_channel_tool_calls_and_safety_denial_note() -> None:
    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return (
            "好的，很高兴为您服务。",
            [
                ToolCall("perform_gesture", {"gesture_id": "wave_hands"}),
                ToolCall("trigger_ota", {"reason": "guest_praise"}),
            ],
            512,
        )

    engine, backend, state, db = _build_engine(llm_caller=fake_llm)
    try:
        res = engine.handle_text("s2", "你们酒店服务真好，能挥挥手吗")
        assert res.channel == "slow"
        assert len(res.tool_results) == 2
        assert res.tool_results[0]["ok"] is True
        assert res.tool_results[1]["ota_triggered"] is True
        assert state.last_ota_event is not None
        assert any(c["cmd"] == "play_action" for c in backend.commands)

        state.set_motion_paused(True, "测试暂停")
        res2 = engine.handle_text("s2", "再挥挥手吧")
        assert res2.tool_results[0]["ok"] is False
        assert res2.tool_results[0]["error"] == "MOTION_PAUSED"
        assert "测试暂停" in res2.reply
    finally:
        db.close()


def test_asr_correction_runs_before_routing() -> None:
    captured_users: list[str] = []

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        captured_users.append(messages[-1]["content"])
        return "槜李湖中央公园距酒店约1.9公里。", [], 128

    engine, _, _, db = _build_engine(llm_caller=fake_llm)
    try:
        res = engine.handle_text("s3", "醉李湖怎么去")
        assert res.normalized_text == "槜李湖怎么去"
        assert "槜李湖怎么去" in captured_users[0]
    finally:
        db.close()


def test_slow_channel_empty_content_with_tool_calls_always_speaks_4lang() -> None:
    calls_to_return: list[ToolCall] = []

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return "", list(calls_to_return), 512

    engine, _, state, db = _build_engine(llm_caller=fake_llm)
    try:
        # 1. guide_to with empty content across 4 languages
        calls_to_return[:] = [ToolCall("guide_to", {"poi_id": "front_desk"})]
        for sid, utterance in (
            ("zh", "麻烦领我找一下前面那个柜台"),
            ("en", "Could you escort me over to reception please"),
            ("ja", "すみません、レセプションの場所まで一緒に行けますか"),
            ("ko", "저기 안내 데스크 쪽으로 같이 가실 수 있나요"),
        ):
            deltas: list[str] = []
            res = engine.handle_text(sid, utterance, on_delta=deltas.append)
            assert res.channel == "slow"
            assert res.reply.strip() != "", f"empty reply for {sid}"
            assert "".join(deltas).strip() == res.reply
            engine.robot_service.cancel_nav(return_origin=False)

        # 2. perform_gesture with empty content
        calls_to_return[:] = [ToolCall("perform_gesture", {"gesture_id": "hand_heart"})]
        res_g = engine.handle_text("g1", "可以做一个可爱的爱心手势给我看吗")
        assert res_g.reply.strip() != "" and res_g.tool_results[0]["ok"] is True

        # 3. trigger_ota with empty content
        calls_to_return[:] = [ToolCall("trigger_ota", {"reason": "praise"})]
        res_o = engine.handle_text("o1", "You guys have wonderful hospitality here")
        assert "Thank you" in res_o.reply and state.last_ota_event is not None

        # 4. escalate_staff with empty content
        calls_to_return[:] = [ToolCall("escalate_staff", {"reason": "special_request"})]
        res_e = engine.handle_text("e1", "我需要找值班经理沟通一个包场事宜")
        assert "前台" in res_e.reply and db.list_alerts(only_open=True)

        # 5. Empty content AND zero tools -> falls back to timeout reply (never blank!)
        calls_to_return[:] = []
        res_empty = engine.handle_text("x1", "请问周边有什么特色文化体验？")
        assert res_empty.reply.strip() != ""
    finally:
        engine.robot_service.shutdown()
        db.close()


def test_sentence_smoother_streaming_and_warmup() -> None:
    from types import SimpleNamespace
    from hotel_bot.dialogue.slow_channel import SentenceSmoother

    chunks: list[str] = []
    smoother = SentenceSmoother(chunks.append)
    for tok in ("**嘉兴南站**", "距酒店约7.", "5公里。", "车程约", "20分钟！"):
        smoother.feed(tok)
    final = smoother.flush()
    assert chunks == ["嘉兴南站距酒店约7.5公里。", "车程约20分钟！"]
    assert final == "嘉兴南站距酒店约7.5公里。 车程约20分钟！"

    # Test _call_openai_stream + warmup with a fake OpenAI client
    settings = Settings.load()
    settings.llm_api_key = "sk-live-test-key-1234"
    settings.llm_base_url = "https://ark.cn-beijing.volces.com/api/v3"
    slow = SlowChannel.from_settings(settings)

    captured_reqs: list[dict[str, Any]] = []

    class _FakeCompletions:
        def create(self, **kwargs: Any):
            captured_reqs.append(kwargs)
            if kwargs.get("stream"):
                return iter(
                    [
                        SimpleNamespace(
                            choices=[SimpleNamespace(delta=SimpleNamespace(content="好的，", tool_calls=None))],
                            usage=None,
                        ),
                        SimpleNamespace(
                            choices=[
                                SimpleNamespace(
                                    delta=SimpleNamespace(
                                        content="马上为您挥手。",
                                        tool_calls=[
                                            SimpleNamespace(
                                                index=0,
                                                function=SimpleNamespace(name="perform_gesture", arguments='{"gesture_id":'),
                                            )
                                        ],
                                    )
                                )
                            ],
                            usage=None,
                        ),
                        SimpleNamespace(
                            choices=[
                                SimpleNamespace(
                                    delta=SimpleNamespace(
                                        content=None,
                                        tool_calls=[
                                            SimpleNamespace(
                                                index=0,
                                                function=SimpleNamespace(name=None, arguments='"wave_hands"}'),
                                            )
                                        ],
                                    )
                                )
                            ],
                            usage=SimpleNamespace(prompt_tokens_details=SimpleNamespace(cached_tokens=2048)),
                        ),
                    ]
                )
            return SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content="ok", tool_calls=None))],
                usage=SimpleNamespace(prompt_tokens_details=SimpleNamespace(cached_tokens=1024)),
            )

    slow._client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))

    warm = slow.warmup()
    assert warm["ok"] is True and warm["cached_tokens"] == 1024
    assert captured_reqs[0]["messages"][0]["content"] == slow.system_message
    assert captured_reqs[0]["max_tokens"] == 1

    streamed: list[str] = []
    text, calls, cached = slow.respond("请挥手", lang="zh", on_delta=streamed.append)
    assert text == "好的，马上为您挥手。"
    assert streamed == ["好的，马上为您挥手。"]
    assert len(calls) == 1 and calls[0].name == "perform_gesture" and calls[0].arguments == {"gesture_id": "wave_hands"}
    assert cached == 2048


def test_linksoul_adapter_echo_guard_interrupt_bypass_and_modes() -> None:
    from hotel_bot.dialogue.linksoul_adapter import LinkSoulAdapter

    engine, _, state, db = _build_engine()
    try:
        now_t = [100.0]

        def fake_clock() -> float:
            return now_t[0]

        class _FakeResponse:
            def __init__(self) -> None:
                self.interrupted = 0
                self.deltas: list[str] = []
                self.done = 0

            def on_interrupt(self, event_id: str, kind: str, extra: Any) -> None:
                self.interrupted += 1

            def on_vlm_item_delta(self, event_id: str, item_id: str, chunk: str) -> None:
                self.deltas.append(chunk)

            def on_vlm_item_done(self, event_id: str, item_id: str) -> None:
                pass

            def on_vlm_done(self, event_id: str) -> None:
                self.done += 1

        cfg_asr = Settings(
            voice_enabled=True,
            input_mode="asr2llm",
            ignore_while_speaking=True,
            tts_playing_max_sec=4.0,
            agibot_app_id="app",
            agibot_app_key="key",
            agibot_app_secret="sec",
            volc_asr_api_key="",  # Not required in asr2llm mode!
        )
        adapter = LinkSoulAdapter(cfg_asr, engine, clock=fake_clock)
        assert adapter.mode == "asr2llm"
        assert all(name != "VOLC_ASR_API_KEY" for name, _ in adapter._required_credentials())

        # Noise does NOT interrupt speech
        resp = _FakeResponse()
        assert adapter.process_text_event("a1", "e1", "...", resp) == "ignored_noise"
        assert resp.interrupted == 0

        # Playing TTS activates echo guard -> normal speech ignored
        adapter.handle_state("a1", "e2", "tts_status", '{"state": "playing"}')
        assert adapter.is_speaking_or_echo_guard() is True
        assert adapter.process_text_event("a1", "e3", "早餐几点", resp) == "ignored_echo"
        assert resp.done == 0

        # Safety rule: stop/cancel ALWAYS bypasses echo guard!
        assert adapter.process_text_event("a1", "e4", "停止", resp) == "interrupted"
        assert resp.interrupted == 1

        # Stale playing state auto-clears after tts_playing_max_sec
        adapter.handle_state("a1", "e5", "tts_status", '{"state": "playing"}')
        now_t[0] += 5.0
        assert adapter.is_speaking_or_echo_guard() is False
        assert adapter.process_text_event("a1", "e6", "早餐几点", resp) == "replied"
        assert resp.done == 1 and "".join(resp.deltas)
    finally:
        engine.robot_service.shutdown()
        db.close()


def test_busy_and_safety_replies_localized_4lang_without_chinese_leak_or_stutter() -> None:
    import re

    engine, backend, state, db = _build_engine()
    try:
        # Hold P4 nav active so subsequent guide requests hit TASK_BUSY
        first = engine.handle_text("s_busy", "带我去前台")
        assert first.tool_results[0]["ok"] is True

        zh_busy = engine.handle_text("b_zh", "带我去洗手间")
        assert zh_busy.tool_results[0]["error"] == "TASK_BUSY"
        assert zh_busy.reply.count("请稍后再试") == 1
        assert "P4" not in zh_busy.reply and "nav" not in zh_busy.reply
        assert zh_busy.tool_results[0]["detail"]  # technical detail still preserved

        en_busy = engine.handle_text("b_en", "Please guide me to the restroom")
        assert en_busy.tool_results[0]["error"] == "TASK_BUSY"
        assert not re.search(r"[\u4e00-\u9fff]", en_busy.reply)

        ko_busy = engine.handle_text("b_ko", "화장실 안내해 주세요")
        assert ko_busy.tool_results[0]["error"] == "TASK_BUSY"
        assert not re.search(r"[\u4e00-\u9fff]", ko_busy.reply)

        ja_busy = engine.handle_text("b_ja", "トイレに案内してください")
        assert ja_busy.tool_results[0]["error"] == "TASK_BUSY"
        assert "当前" not in ja_busy.reply and "P4" not in ja_busy.reply

        engine.robot_service.cancel_nav(return_origin=False)

        # Safety interlocks (MOTION_PAUSED / CLEARANCE_BLOCKED) never leak Chinese into EN/JA/KO
        state.set_motion_paused(True, "看板临时维护")
        en_paused = engine.handle_text("p_en", "Please guide me to the elevator")
        assert en_paused.tool_results[0]["error"] == "MOTION_PAUSED"
        assert not re.search(r"[\u4e00-\u9fff]", en_paused.reply)
        assert "看板临时维护" in en_paused.tool_results[0]["detail"]

        ko_paused = engine.handle_text("p_ko", "엘리베이터 안내해 주세요")
        assert ko_paused.tool_results[0]["error"] == "MOTION_PAUSED"
        assert not re.search(r"[\u4e00-\u9fff]", ko_paused.reply)

        state.set_motion_paused(False, "")
        backend.mock_min_obstacle_m = 0.8
        en_clr = engine.handle_text("c_en", "dance")
        assert en_clr.tool_results[0]["error"] == "CLEARANCE_BLOCKED"
        assert not re.search(r"[\u4e00-\u9fff]", en_clr.reply)
    finally:
        engine.robot_service.shutdown()
        db.close()
