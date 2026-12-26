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
