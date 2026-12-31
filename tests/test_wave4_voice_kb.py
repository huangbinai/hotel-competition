"""Wave 4 tests: voice echo/noise/moving guards, 2-turn guide confirmation, KB time awareness, stream timeout, OTA."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import shutil
import threading
import time
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector, is_spurious_asr_fragment
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.linksoul_adapter import LinkSoulAdapter
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState
from hotel_bot.web.app import create_app


class _FakeVoiceResponse:
    def __init__(self) -> None:
        self.asr_finals: list[str] = []
        self.interrupted = 0
        self.deltas: list[str] = []
        self.done = 0

    def on_asr_final(self, event_id: str, text: str) -> bool:
        self.asr_finals.append(text)
        return True

    def on_interrupt(self, event_id: str, kind: str, extra: Any) -> None:
        self.interrupted += 1

    def on_vlm_item_delta(self, event_id: str, item_id: str, chunk: str) -> None:
        self.deltas.append(chunk)

    def on_vlm_item_done(self, event_id: str, item_id: str) -> None:
        pass

    def on_vlm_done(self, event_id: str) -> None:
        self.done += 1


def _build_env(*, llm_caller=None, now_fn=None, clock=None):
    settings = Settings.load()
    pois_data = settings.load_pois()
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois_data["pois"], mock=True)
    backend = MockRobotBackend()
    robot = RobotService(backend, state, db, pois=pois_data["pois"])
    fast = FastChannel.from_files(settings.fast_intents_path, settings.pois_path)
    slow = SlowChannel.from_settings(settings, llm_caller=llm_caller, now_fn=now_fn)
    corrector = AsrCorrector.from_file(settings.asr_corrections_path)
    engine = DialogueEngine(
        fast_channel=fast,
        slow_channel=slow,
        asr_corrector=corrector,
        robot_service=robot,
        state=state,
        db=db,
        clock=clock or time.monotonic,
    )
    return settings, engine, robot, backend, state, db


def test_linksoul_process_text_does_not_double_consume_pending_guide() -> None:
    """Regression test: preview check in LinkSoulAdapter must NEVER consume pending_guide before DialogueEngine."""
    settings, engine, robot, backend, _, db = _build_env()
    try:
        adapter = LinkSoulAdapter(settings, engine)
        resp1 = _FakeVoiceResponse()
        status1 = adapter.process_text_event("sess_p", "e1", "洗手间在哪里", resp1)
        assert status1 == "replied"
        assert "洗手间" in "".join(resp1.deltas)
        # Location inquiry must NOT start navigation prematurely
        assert not any(c["cmd"] == "navigate" for c in backend.commands)

        # Advance clock past echo guard then confirm "好的"
        adapter._tts_echo_guard_until = 0.0
        resp2 = _FakeVoiceResponse()
        status2 = adapter.process_text_event("sess_p", "e2", "好的", resp2)
        assert status2 == "replied"
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "restroom" for c in backend.commands)
    finally:
        robot.shutdown()
        db.close()


def test_non_4lang_noise_rejected_before_on_asr_final() -> None:
    for noisy in ("¡Hola!", "مرحبا", "Привет", "สวัสดี", "नमस्ते", "Gracias", "über alles", "   ", "。。。"):
        assert is_spurious_asr_fragment(noisy) is True, f"expected spurious: {noisy!r}"

    # Valid zh / en / ja / ko + allowlisted café/entrée pass cleanly
    for valid in ("带我去前台", "Where is Jia Café?", "フロントはどこですか", "화장실 어디에 있나요", "entrée menu"):
        assert is_spurious_asr_fragment(valid) is False, f"unexpected rejection: {valid!r}"

    settings, engine, robot, _, _, db = _build_env()
    try:
        adapter = LinkSoulAdapter(settings, engine)
        resp = _FakeVoiceResponse()
        assert adapter.handle_audio_commit("a1", "e_sp", "¡Hola!", 120.0, resp) == "ignored_noise"
        assert adapter.handle_audio_commit("a1", "e_ar", "مرحبا", 120.0, resp) == "ignored_noise"
        assert adapter.handle_audio_commit("a1", "e_ru", "Привет", 120.0, resp) == "ignored_noise"
        assert resp.asr_finals == []
        assert resp.interrupted == 0
        assert resp.done == 0

        assert adapter.handle_audio_commit("a1", "e_ok", "早餐几点", 110.0, resp) == "replied"
        assert resp.asr_finals == ["早餐几点"]
        assert resp.done == 1
    finally:
        robot.shutdown()
        db.close()


def test_moving_guard_ignores_chatter_but_allows_safety_interrupts() -> None:
    now_t = [100.0]
    settings, engine, robot, backend, _, db = _build_env(clock=lambda: now_t[0])
    try:
        moving = [False]
        adapter = LinkSoulAdapter(settings, engine, clock=lambda: now_t[0])
        adapter.set_moving_checker(lambda: moving[0])

        # Start moving -> regular queries ignored with ignored_moving
        nav = robot.goto_poi("front_desk")
        assert nav["ok"] is True
        moving[0] = True
        assert adapter.is_robot_moving() is True

        resp_chatter = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "e_q", "早餐几点", resp_chatter) == "ignored_moving"
        assert resp_chatter.done == 0 and resp_chatter.interrupted == 0

        # Safety interrupt ("停一下" / "取消带路") ALWAYS bypasses moving guard
        resp_stop = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "e_stop", "停一下", resp_stop) == "replied"
        assert resp_stop.done == 1
        assert any(c["cmd"] == "cancel_nav" for c in backend.commands)
    finally:
        robot.shutdown()
        db.close()


def test_external_tts_echo_guard_and_web_app_wiring(tmp_path: Path) -> None:
    now_t = [50.0]
    settings, engine, robot, _, _, db = _build_env(clock=lambda: now_t[0])
    try:
        adapter = LinkSoulAdapter(settings, engine, clock=lambda: now_t[0])
        assert adapter.is_speaking_or_echo_guard() is False

        long_prompt = "已到达一楼电梯口，餐厅在楼上请您自行乘梯前往祝您用餐愉快。"
        adapter.notify_external_tts(long_prompt, "zh")
        assert adapter.is_speaking_or_echo_guard() is True

        resp = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "e_echo", "早餐几点", resp) == "ignored_echo"

        # Dynamic duration > 2.0s for a 30-char prompt (~7.2s)
        now_t[0] += 3.0
        assert adapter.is_speaking_or_echo_guard() is True
        now_t[0] += 6.0
        assert adapter.is_speaking_or_echo_guard() is False
    finally:
        robot.shutdown()
        db.close()

    # Verify create_app wires moving checker & tts observer hooks cleanly
    (tmp_path / "config").mkdir()
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, tmp_path / "config" / name)
    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False)
    with TestClient(app):
        voice = app.state.voice
        robot = app.state.robot
        assert voice._moving_checker is not None
        assert robot._tts_observer is not None
        # Verify real cross-module firing: RobotService.play_tts arms LinkSoulAdapter echo guard!
        assert voice.is_speaking_or_echo_guard() is False
        robot.play_tts("已到达前台，欢迎入住嘉兴南湖雷迪森酒店。", lang="zh")
        assert voice.is_speaking_or_echo_guard() is True


def test_guide_2turn_location_offer_idle_origin_and_idle_cancel() -> None:
    _, engine, robot, backend, _, db = _build_env()
    try:
        # 1. Location inquiry offers guidance (NO premature nav), then "好的" departs
        offer = engine.handle_text("s1", "洗手间在哪里")
        assert offer.channel == "fast" and offer.intent == "guide_offer"
        assert "带您过去" in offer.reply
        assert not any(c["cmd"] == "navigate" for c in backend.commands)

        go = engine.handle_text("s1", "好的")
        assert go.channel == "fast" and go.intent == "guide"
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "restroom" for c in backend.commands)
        robot.cancel_nav(return_origin=False)
        backend.commands.clear()

        # 2. English & Japanese & Korean location offers
        for sid, text in (
            ("s_en", "Where is the front desk?"),
            ("s_ja", "フロントはどこですか"),
            ("s_ko", "프런트 어디에 있나요"),
        ):
            r = engine.handle_text(sid, text)
            assert r.channel == "fast" and r.intent == "guide_offer"
            assert not any(c["cmd"] == "navigate" for c in backend.commands)

        # 3. Idle "回迎宾原点" asks confirmation -> "好的" departs
        origin_offer = engine.handle_text("s2", "回迎宾原点")
        assert origin_offer.channel == "fast" and origin_offer.intent == "guide_offer"
        assert origin_offer.reply == "需要我回迎宾处吗？"
        assert not any(c["cmd"] == "navigate" for c in backend.commands)

        origin_go = engine.handle_text("s2", "好的")
        assert origin_go.channel == "fast" and origin_go.intent == "guide"
        assert origin_go.reply == "好的，我这就回迎宾处。" and robot.navigation_mode() == "returning"
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands)
        robot.cancel_nav(return_origin=False)
        backend.commands.clear()

        # 4. Idle "取消带路" calls real RobotService.cancel_nav() -> was_idle=True, NO move, standby reply
        idle_zh = engine.handle_text("s3", "取消带路")
        assert idle_zh.channel == "fast" and "我就在这里" in idle_zh.reply
        assert idle_zh.tool_results[0]["was_idle"] is True
        assert idle_zh.tool_results[0]["returning_origin"] is False
        assert not any(c["cmd"] == "navigate" for c in backend.commands)

        idle_en = engine.handle_text("s4", "cancel guidance")
        assert idle_en.channel == "fast" and "standing by" in idle_en.reply.lower()
        assert idle_en.tool_results[0]["was_idle"] is True
    finally:
        robot.shutdown()
        db.close()


def test_beijing_time_injected_in_user_turn_preserving_prefix_cache() -> None:
    cn = timezone(timedelta(hours=8))
    times = [
        datetime(2026, 12, 28, 9, 15, 0, tzinfo=cn),  # Monday
        datetime(2026, 12, 29, 21, 45, 0, tzinfo=cn),  # Tuesday
    ]
    idx = [0]
    captured: list[list[dict[str, Any]]] = []

    def fake_now() -> datetime:
        dt = times[idx[0]]
        idx[0] = min(idx[0] + 1, len(times) - 1)
        return dt

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        captured.append(messages)
        return "嘉兴博物馆周一闭馆。", [], 2048

    _, engine, robot, _, _, db = _build_env(llm_caller=fake_llm, now_fn=fake_now)
    try:
        engine.handle_text("t1", "今天去嘉兴博物馆开馆吗？")
        engine.handle_text("t2", "Is the museum open right now?")
        assert len(captured) == 2
        # messages[0] MUST remain 100% byte-identical across different times & languages!
        assert captured[0][0]["content"] == captured[1][0]["content"]
        assert "当前北京时间" not in captured[0][0]["content"]
        assert "当前北京时间：2026-12-28 星期一 09:15" in captured[0][-1]["content"]
        assert "当前北京时间：2026-12-29 星期二 21:45" in captured[1][-1]["content"]
    finally:
        robot.shutdown()
        db.close()


def test_slow_channel_stream_business_timeout_recovers_cleanly() -> None:
    settings = Settings.load()
    settings.llm_api_key = "sk-live-timeout-test"
    settings.llm_base_url = "https://ark.cn-beijing.volces.com/api/v3"
    slow = SlowChannel.from_settings(settings, business_timeout_sec=0.08)

    release = threading.Event()
    closed = threading.Event()

    class _StalledStream:
        def __iter__(self):
            return self

        def __next__(self):
            release.wait(timeout=2.0)
            raise StopIteration

        def close(self):
            closed.set()
            release.set()

    class _FakeCompletions:
        def create(self, **kwargs: Any):
            return _StalledStream()

    slow._client = SimpleNamespace(chat=SimpleNamespace(completions=_FakeCompletions()))

    t0 = time.monotonic()
    deltas: list[str] = []
    reply, calls, cached = slow.respond("请介绍南湖景区", lang="zh", on_delta=deltas.append)
    elapsed = time.monotonic() - t0

    assert elapsed < 0.8
    assert calls == [] and cached is None
    assert reply == slow.timeout_reply("zh")
    assert deltas == [reply]
    assert closed.is_set()


def test_deterministic_post_reply_ota_trigger_with_cooldown() -> None:
    now_t = [1000.0]

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return "不客气，很高兴为您服务。", [], 512

    _, engine, robot, _, state, db = _build_env(llm_caller=fake_llm, clock=lambda: now_t[0])
    try:
        # 1. Guest praise/thanks triggers OTA deterministically even without LLM tool call
        r1 = engine.handle_text("ota_s", "谢谢你，你们酒店服务真好！")
        assert r1.reply
        ota_events = [e for e in db.list_events(limit=20) if e["category"] == "ota"]
        assert len(ota_events) == 1
        assert state.last_ota_event is not None

        # 2. Second thanks within cooldown does NOT spam OTA
        now_t[0] += 10.0
        engine.handle_text("ota_s", "再次感谢，辛苦了！")
        ota_events = [e for e in db.list_events(limit=20) if e["category"] == "ota"]
        assert len(ota_events) == 1

        # 3. After cooldown expires, new thanks triggers again; complaints never trigger OTA
        now_t[0] += 130.0
        engine.handle_text("ota_s", "谢谢，但我对隔音很不满意要投诉")
        ota_events = [e for e in db.list_events(limit=20) if e["category"] == "ota"]
        assert len(ota_events) == 1

        engine.handle_text("ota_s", "Thank you so much!")
        ota_events = [e for e in db.list_events(limit=20) if e["category"] == "ota"]
        assert len(ota_events) == 2
    finally:
        robot.shutdown()
        db.close()
