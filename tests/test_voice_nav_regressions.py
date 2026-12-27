"""Regression tests for voice navigation stop (R2), return redirect (R3),
wake-up TTS overlap, echo guard exemptions, guardrails, and cancel failure recovery.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.linksoul_adapter import LinkSoulAdapter
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.robot.backend import MockRobotBackend, RobotBackendError
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState


class _FakeVoiceResponse:
    def __init__(self) -> None:
        self.asr_finals: list[str] = []
        self.interrupted = 0
        self.deltas: list[str] = []
        self.item_done = 0
        self.done = 0

    def on_asr_final(self, event_id: str, text: str) -> bool:
        self.asr_finals.append(text)
        return True

    def on_interrupt(self, event_id: str, kind: str, extra: Any) -> None:
        self.interrupted += 1

    def on_vlm_item_delta(self, event_id: str, item_id: str, chunk: str) -> None:
        self.deltas.append(chunk)

    def on_vlm_item_done(self, event_id: str, item_id: str) -> None:
        self.item_done += 1

    def on_vlm_done(self, event_id: str) -> None:
        self.done += 1


class _FakeAsrSession:
    def __init__(self, script_text: str) -> None:
        self.script_text = script_text
        self.total_bytes = 0
        self.aborted = False
        self.started = False
        self.chunks: list[bytes] = []

    def start(self) -> None:
        self.started = True

    def append(self, buf: bytes) -> None:
        if buf:
            self.chunks.append(buf)
            self.total_bytes += len(buf)

    def finish(self, final_chunk: bytes | None = None) -> tuple[str, float, int]:
        if final_chunk:
            self.append(final_chunk)
        return self.script_text, 120.0, self.total_bytes

    def abort(self) -> None:
        self.aborted = True


class _FakeAsr:
    def __init__(self, planned_texts: list[str]) -> None:
        self._sessions = [_FakeAsrSession(t) for t in planned_texts]

    def create_session(self, sample_rate: int = 16000) -> _FakeAsrSession:
        assert self._sessions, "no fake ASR session queued"
        return self._sessions.pop(0)


def _wait_until(pred: Any, timeout: float = 1.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return bool(pred())


def _build_env(
    *,
    backend: MockRobotBackend | None = None,
    llm_caller: Any = None,
    clock: Any = None,
    auto_return_origin: bool = True,
    return_dwell_sec: float = 0.5,
    return_chat_idle_sec: float = 0.35,
    return_chat_farewell_sec: float = 0.06,
    return_chat_max_hold_sec: float = 2.0,
):
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=True)
    be = backend if backend is not None else MockRobotBackend()
    robot = RobotService(
        be,
        state,
        db,
        pois=pois,
        auto_return_origin=auto_return_origin,
        nav_poll_interval_sec=0.01,
        return_dwell_sec=return_dwell_sec,
        return_chat_idle_sec=return_chat_idle_sec,
        return_chat_farewell_sec=return_chat_farewell_sec,
        return_chat_max_hold_sec=return_chat_max_hold_sec,
    )
    fast = FastChannel.from_files(settings.fast_intents_path, settings.pois_path)
    slow = SlowChannel.from_settings(settings, llm_caller=llm_caller)
    corrector = AsrCorrector.from_file(settings.asr_corrections_path)
    clk = clock or time.monotonic
    engine = DialogueEngine(
        fast_channel=fast,
        slow_channel=slow,
        asr_corrector=corrector,
        robot_service=robot,
        state=state,
        db=db,
        clock=clk,
    )
    adapter = LinkSoulAdapter(settings, engine, clock=clk)
    robot.set_tts_observer(adapter.notify_external_tts)
    robot.set_tts_done_observer(adapter.notify_external_tts_done)
    robot.set_voice_busy_checker(adapter.is_voice_busy)
    adapter.set_moving_checker(robot.is_navigating)
    adapter.set_nav_mode_checker(robot.navigation_mode)
    adapter.set_return_pause_handler(robot.pause_return_for_chat)
    adapter.set_conversation_activity_observer(lambda is_fw: robot.note_chat_activity(is_farewell=is_fw))
    return settings, engine, robot, be, state, db, adapter


# ---------------------------------------------------------------------------
# R2: Stop navigation during active outbound guiding, RETURN_PAUSED & DWELLING
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "utterance",
    ["让它导航停止", "导航停止", "别导了", "不用导航了", "停止导航"],
)
def test_r2_outbound_cancel_return_variants_via_voice(utterance: str) -> None:
    _, _, robot, backend, state, db, adapter = _build_env()
    try:
        nav = robot.goto_poi("restroom", lang="zh")
        assert nav["ok"] is True
        assert robot.navigation_mode() == "outbound"

        resp = _FakeVoiceResponse()
        status = adapter.process_text_event("g1", "e_cancel", utterance, resp)
        assert status == "replied", f"failed on {utterance!r}"
        assert resp.done == 1

        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == nav["task_id"] for c in backend.commands)
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands)
        assert robot.navigation_mode() == "returning"
        active = state.get_active_task()
        assert active is not None and active["phase"] == "RETURNING_ORIGIN"
        assert active["poi_id"] == "welcome_origin"

        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


@pytest.mark.parametrize(
    "utterance",
    ["让它停下来", "让它停一下", "停止", "暂停", "别，别跳，停止，停止。"],
)
def test_r2_outbound_stop_hold_variants_via_voice(utterance: str) -> None:
    _, _, robot, backend, state, db, adapter = _build_env()
    try:
        nav = robot.goto_poi("restroom", lang="zh")
        assert nav["ok"] is True
        assert robot.navigation_mode() == "outbound"

        resp = _FakeVoiceResponse()
        status = adapter.process_text_event("g1", "e_hold", utterance, resp)
        assert status == "replied", f"failed on {utterance!r}"
        assert resp.done == 1

        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == nav["task_id"] for c in backend.commands)
        assert not any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands)
        assert robot.navigation_mode() == "idle"
        assert state.get_active_task() is None
    finally:
        robot.shutdown()
        db.close()


def test_r2_bare_stop_and_cancel_during_return_paused_and_dwelling() -> None:
    _, _, robot, backend, state, db, adapter = _build_env(return_dwell_sec=5.0)
    try:
        # 1. RETURN_PAUSED: bare "停止" and "取消" both cancel cleanly to idle (never "interrupted")
        for idx, phrase in enumerate(("停止", "取消")):
            ret = robot.goto_poi("welcome_origin", lang="zh")
            assert ret["ok"] is True and robot.navigation_mode() == "returning"
            paused = robot.pause_return_for_chat("test_pause")
            assert paused["paused"] is True and robot.navigation_mode() == "return_paused"

            resp = _FakeVoiceResponse()
            status = adapter.process_text_event("g1", f"rp_{idx}", phrase, resp)
            assert status == "replied", f"{phrase!r} during return_paused returned {status}"
            assert resp.done == 1
            assert robot.navigation_mode() == "idle"
            assert state.get_active_task() is None
            adapter._tts_echo_guard_until = 0.0
            adapter._linksoul_busy_until = 0.0
            adapter._bot_reply_tts_until = 0.0

        # 2. DWELLING: bare "停止" cancels active nav to idle; bare "取消" cancels dwelling cleanly
        nav1 = robot.goto_poi("front_desk", lang="zh")
        backend.complete_nav(nav1["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: robot.navigation_mode() == "dwelling", timeout=1.0)

        resp_stop = _FakeVoiceResponse()
        assert adapter.process_text_event("g1", "dw_stop", "停止", resp_stop) == "replied"
        assert resp_stop.done == 1
        assert robot.navigation_mode() == "idle"
        assert state.get_active_task() is None

        adapter._tts_echo_guard_until = 0.0
        adapter._linksoul_busy_until = 0.0
        adapter._bot_reply_tts_until = 0.0

        nav2 = robot.goto_poi("front_desk", lang="zh")
        backend.complete_nav(nav2["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: robot.navigation_mode() == "dwelling", timeout=1.0)

        resp_cancel = _FakeVoiceResponse()
        assert adapter.process_text_event("g1", "dw_cancel", "取消", resp_cancel) == "replied"
        assert resp_cancel.done == 1
        assert robot.navigation_mode() != "dwelling"
        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


def test_r2_speech_only_stop_and_idle_stop_preserve_interrupted() -> None:
    _, _, robot, backend, state, db, adapter = _build_env()
    try:
        # Speech-only stops during outbound interrupt speech WITHOUT cancelling navigation
        nav = robot.goto_poi("restroom", lang="zh")
        assert nav["ok"] is True and robot.navigation_mode() == "outbound"

        for idx, phrase in enumerate(("别说了", "闭嘴")):
            resp = _FakeVoiceResponse()
            assert adapter.process_text_event("g1", f"sp_{idx}", phrase, resp) == "interrupted"
            assert resp.interrupted == 1
            assert resp.done == 0

        assert robot.navigation_mode() == "outbound"
        assert not any(c["cmd"] == "cancel_nav" for c in backend.commands)
        assert state.get_active_task() is not None

        robot.cancel_nav(return_origin=False)
        assert robot.navigation_mode() == "idle"

        # Backward compatibility: idle "停止" while TTS is playing still returns "interrupted"
        adapter.handle_state("g1", "tts_p", "tts_status", '{"state": "playing"}')
        resp_idle = _FakeVoiceResponse()
        assert adapter.process_text_event("g1", "idle_stop", "停止", resp_idle) == "interrupted"
        assert resp_idle.interrupted == 1
    finally:
        robot.shutdown()
        db.close()


@pytest.mark.parametrize(
    "phrase",
    ["你会导航吗？", "别停下来", "不要停", "不要停止", "什么时候停止营业"],
)
def test_r2_negative_stop_patterns_never_cancel_or_match_stop_hold(phrase: str) -> None:
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")
    assert fast.is_interrupt_command(phrase) is False
    idle_match = fast.match(phrase, is_navigating=False)
    assert idle_match is None or idle_match.intent not in ("cancel_return", "stop_hold")
    nav_match = fast.match(phrase, is_navigating=True, has_active_nav=True)
    assert nav_match is None or nav_match.intent not in ("cancel_return", "stop_hold")

    _, _, robot, backend, _, db, adapter = _build_env()
    try:
        nav = robot.goto_poi("restroom", lang="zh")
        assert nav["ok"] is True and robot.navigation_mode() == "outbound"

        resp = _FakeVoiceResponse()
        assert adapter.process_text_event("g1", "neg_stop", phrase, resp) == "ignored_moving"
        assert resp.done == 0
        assert robot.navigation_mode() == "outbound"
        assert not any(c["cmd"] == "cancel_nav" for c in backend.commands)
        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


# ---------------------------------------------------------------------------
# R3: Redirect to new POI during returning (clean, short, wake-up TTS, clipped)
# ---------------------------------------------------------------------------


def test_r3_returning_redirect_clean_and_short_poi_with_bounds() -> None:
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")
    for non_guide in (
        "去餐厅吃早饭顺便打包",
        "到大堂坐一会儿",
        "去洗手间怎么走？",
        "不去前台",
        "今天去南湖玩之前去前台问一下",
    ):
        res = fast.match(non_guide)
        assert res is None or res.intent != "guide", f"unexpected guide match for {non_guide!r}: {res}"

    _, _, robot, backend, state, db, adapter = _build_env()
    try:
        # Case A (clean): "带我去前台" while returning -> cancels return leg, starts front_desk
        ret1 = robot.goto_poi("welcome_origin", lang="zh")
        assert ret1["ok"] is True and robot.navigation_mode() == "returning"

        resp_a = _FakeVoiceResponse()
        assert adapter.process_text_event("g1", "r3_a", "带我去前台", resp_a) == "replied"
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == ret1["task_id"] for c in backend.commands)
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "front_desk" for c in backend.commands)
        assert robot.navigation_mode() == "outbound"
        assert state.get_active_task()["poi_id"] == "front_desk"

        robot.cancel_nav(return_origin=False)
        backend.commands.clear()
        adapter._tts_echo_guard_until = 0.0
        adapter._linksoul_busy_until = 0.0
        adapter._bot_reply_tts_until = 0.0

        # Case B (short <去|到><POI>): "去洗手间" while returning -> cancels return leg, starts restroom
        ret2 = robot.goto_poi("welcome_origin", lang="zh")
        assert ret2["ok"] is True and robot.navigation_mode() == "returning"

        resp_b = _FakeVoiceResponse()
        assert adapter.process_text_event("g1", "r3_b", "去洗手间", resp_b) == "replied"
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == ret2["task_id"] for c in backend.commands)
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "restroom" for c in backend.commands)
        assert robot.navigation_mode() == "outbound"
        assert state.get_active_task()["poi_id"] == "restroom"

        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


def test_r3_returning_wakeup_tts_overlap_via_audio_callback() -> None:
    now_t = [100.0]

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        user_msg = str(messages[-1]["content"])
        if "前台" in user_msg:
            from hotel_bot.dialogue.models import ToolCall

            return "好的，我带您去前台。", [ToolCall("guide_to", {"poi_id": "front_desk"})], 128
        return "请问您想去前台、洗手间还是电梯口呢？", [], 128

    _, _, robot, backend, state, db, adapter = _build_env(
        llm_caller=fake_llm,
        clock=lambda: now_t[0],
        return_chat_idle_sec=5.0,
        return_chat_max_hold_sec=10.0,
    )
    try:
        fake_asr = _FakeAsr(["带我去前台", "带我去新的导航点"])
        cb = adapter._build_audio_callback(None, fake_asr)

        # Sub-case 1: FastChannel direct POI redirect during unsolicited wake-up TTS overlap
        ret1 = robot.goto_poi("welcome_origin", lang="zh")
        assert ret1["ok"] is True and robot.navigation_mode() == "returning"

        cb.on_request("a1", "ev_r3_1", 0, b"", None, _FakeVoiceResponse())
        adapter.handle_state("a1", "w1", "tts_status", '{"state": "playing"}')
        cb.on_request("a1", "ev_r3_1", 1, b"\x01\x00" * 320, None, _FakeVoiceResponse())
        now_t[0] += 0.8
        resp1 = _FakeVoiceResponse()
        cb.on_request("a1", "ev_r3_1", 2, b"\x01\x00" * 160, None, resp1)

        assert resp1.done == 1
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == ret1["task_id"] for c in backend.commands)
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "front_desk" for c in backend.commands)
        assert robot.navigation_mode() == "outbound"
        assert state.get_active_task()["poi_id"] == "front_desk"

        # Clean up before Sub-case 2
        robot.cancel_nav(return_origin=False)
        backend.commands.clear()
        adapter.handle_state("a1", "w1_end", "tts_status", '{"state": "finished"}')
        now_t[0] += 10.0

        # Sub-case 2: SlowChannel "带我去新的导航点" during unsolicited wake-up TTS overlap -> RETURN_PAUSED -> pivot
        ret2 = robot.goto_poi("welcome_origin", lang="zh")
        assert ret2["ok"] is True and robot.navigation_mode() == "returning"

        cb.on_request("a1", "ev_r3_2", 0, b"", None, _FakeVoiceResponse())
        adapter.handle_state("a1", "w2", "tts_status", '{"state": "playing"}')
        cb.on_request("a1", "ev_r3_2", 1, b"\x01\x00" * 320, None, _FakeVoiceResponse())
        now_t[0] += 0.8
        resp2 = _FakeVoiceResponse()
        cb.on_request("a1", "ev_r3_2", 2, b"\x01\x00" * 160, None, resp2)

        assert resp2.done == 1
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == ret2["task_id"] for c in backend.commands)
        assert robot.navigation_mode() == "return_paused"
        assert "请问您想去" in "".join(resp2.deltas)

        # Follow-up guest clarification pivots cleanly to front_desk
        adapter.handle_state("a1", "w2_end", "tts_status", '{"state": "finished"}')
        now_t[0] += 2.0
        resp_pivot = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "ev_r3_2_pivot", "带我去前台", resp_pivot) == "replied"
        assert robot.navigation_mode() == "outbound"
        assert state.get_active_task()["poi_id"] == "front_desk"

        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


def test_r3_returning_clipped_dai_wo_qu_during_wakeup_tts() -> None:
    now_t = [200.0]

    def fake_llm(messages: list[dict[str, Any]], tools: list[dict[str, Any]]):
        return "请问您想去前台、洗手间还是电梯口呢？", [], 64

    _, engine, robot, backend, _, db, adapter = _build_env(
        llm_caller=fake_llm,
        clock=lambda: now_t[0],
        return_chat_idle_sec=5.0,
        return_chat_max_hold_sec=10.0,
    )
    try:
        fast = engine.fast_channel
        fast.set_pending_guide("keep_pending", "front_desk", now=now_t[0])
        assert fast.is_valid_return_interception("带我去。") is True
        assert fast.is_explicit_guide_command("带我去。") is False
        assert fast.pop_pending_guide("keep_pending", now=now_t[0]) == "front_desk"

        fake_asr = _FakeAsr(["带我去。"])
        cb = adapter._build_audio_callback(None, fake_asr)

        ret = robot.goto_poi("welcome_origin", lang="zh")
        assert ret["ok"] is True and robot.navigation_mode() == "returning"

        cb.on_request("a1", "ev_clip", 0, b"", None, _FakeVoiceResponse())
        adapter.handle_state("a1", "wc", "tts_status", '{"state": "playing"}')
        cb.on_request("a1", "ev_clip", 1, b"\x02\x00" * 320, None, _FakeVoiceResponse())
        now_t[0] += 0.5
        resp = _FakeVoiceResponse()
        cb.on_request("a1", "ev_clip", 2, b"\x02\x00" * 160, None, resp)

        assert resp.done == 1
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == ret["task_id"] for c in backend.commands)
        assert robot.navigation_mode() == "return_paused"
        assert "请问您想去" in "".join(resp.deltas)

        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


# ---------------------------------------------------------------------------
# Echo guard exemptions, guardrails & cancel_nav RobotBackendError recovery
# ---------------------------------------------------------------------------


def test_echo_guard_departure_cue_vs_location_offer_and_aimdk_arrival() -> None:
    now_t = [300.0]
    _, _, robot, backend, state, db, adapter = _build_env(
        clock=lambda: now_t[0],
        auto_return_origin=False,
    )
    try:
        # 1. Active bot departure cue suppresses same-target echo, allows different-target barge-in
        resp_dep = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "dep1", "带我去洗手间", resp_dep) == "replied"
        assert "洗手间" in "".join(resp_dep.deltas)
        adapter.handle_state("a1", "dep_tts", "tts_status", '{"state": "playing"}')

        # Same target during active departure cue -> suppressed as ignored_echo
        resp_same = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "dep_echo", "带我去洗手间", resp_same) == "ignored_echo"
        assert resp_same.done == 0

        # Cancel restroom so robot is idle while the departure-cue TTS window is still active ->
        # same target still suppresses, different target ("带我去前台") barges in cleanly!
        robot.cancel_nav(return_origin=False)
        backend.commands.clear()
        assert adapter.process_text_event("a1", "dep_echo_idle", "带我去洗手间", _FakeVoiceResponse()) == "ignored_echo"

        resp_other = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "dep_barge", "带我去前台", resp_other) == "replied"
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "front_desk" for c in backend.commands)
        assert state.get_active_task()["poi_id"] == "front_desk"

        robot.cancel_nav(return_origin=False)
        backend.commands.clear()
        adapter.handle_state("a1", "dep_end", "tts_status", '{"state": "finished"}')
        now_t[0] += 10.0

        # 2. Active location_offer ("前台就在一楼大堂...") does NOT suppress "带我去前台"
        resp_loc = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "loc1", "前台在哪里", resp_loc) == "replied"
        adapter.handle_state("a1", "loc_tts", "tts_status", '{"state": "playing"}')

        resp_go = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "loc_go", "带我去前台", resp_go) == "replied"
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "front_desk" for c in backend.commands)

        robot.cancel_nav(return_origin=False)
        backend.commands.clear()
        adapter.handle_state("a1", "loc_end", "tts_status", '{"state": "finished"}')
        now_t[0] += 10.0

        # 3. Active AimDK arrival TTS ("已到达前台...") does NOT suppress "带我去前台"
        robot.play_tts("已到达前台，祝您办理顺利。", lang="zh")
        assert adapter.is_speaking_or_echo_guard() is True
        resp_arr = _FakeVoiceResponse()
        assert adapter.process_text_event("a1", "arr_go", "带我去前台", resp_arr) == "replied"
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "front_desk" for c in backend.commands)

        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


def test_echo_guard_preserves_idle_faq_suppression_and_guardrails() -> None:
    _, engine, robot, _, _, db, adapter = _build_env()
    try:
        # Idle FAQ during TTS playing -> still ignored_echo
        adapter.handle_state("a1", "s1", "tts_status", '{"state": "playing"}')
        assert adapter.process_text_event("a1", "e1", "早餐几点", _FakeVoiceResponse()) == "ignored_echo"
        adapter.handle_state("a1", "s2", "tts_status", '{"state": "finished"}')
        adapter._tts_echo_guard_until = 0.0
        adapter._linksoul_busy_until = 0.0
        adapter._bot_reply_tts_until = 0.0

        # Idle FAQ with captured_during_tts=True -> still ignored_echo
        assert (
            adapter.process_text_event("a1", "e2", "早餐几点", _FakeVoiceResponse(), captured_during_tts=True)
            == "ignored_echo"
        )

        # Guardrails preserved
        fast = engine.fast_channel
        assert fast.match("不要导航") is None
        assert fast.match("带我去南湖厅") is None
        offer = fast.match("去洗手间怎么走")
        assert offer is not None and offer.intent == "guide_offer" and offer.poi_id == "restroom"
    finally:
        robot.shutdown()
        db.close()


def test_pause_return_cancel_nav_failure_recovery_and_error_reporting() -> None:
    class _FlakyCancelBackend(MockRobotBackend):
        def __init__(self) -> None:
            super().__init__()
            self.fail_next_cancel = False
            self.fail_all_cancel = False
            self.reject_navigate_when_running = False

        def health(self) -> dict[str, Any]:
            base = super().health()
            with self._lock:
                running = [tid for tid, st in self.nav_states.items() if st == "RUNNING"]
            if running:
                base["active_pnc_task_id"] = running[-1]
            return base

        def navigate(self, poi_id: str, goal: dict[str, Any] | None = None) -> dict[str, Any]:
            if self.reject_navigate_when_running:
                with self._lock:
                    running = [tid for tid, st in self.nav_states.items() if st == "RUNNING"]
                if running:
                    raise RobotBackendError("CHANNEL_BUSY", f"task {running[-1]} still active")
            return super().navigate(poi_id, goal)

        def cancel_nav(self, task_id: Any) -> dict[str, Any]:
            if self.fail_all_cancel:
                raise RobotBackendError("BRIDGE_TIMEOUT", "cancel timed out")
            if self.fail_next_cancel:
                self.fail_next_cancel = False
                raise RobotBackendError("BRIDGE_TIMEOUT", "transient cancel timeout")
            return super().cancel_nav(task_id)

    # Scenario A & B: failed cancel during pause_return_for_chat recovers on goto_poi and cancel_nav
    be_a = _FlakyCancelBackend()
    be_a.reject_navigate_when_running = True
    _, engine_a, robot_a, _, state_a, db_a, _ = _build_env(
        backend=be_a,
        return_chat_idle_sec=5.0,
        return_chat_max_hold_sec=10.0,
    )
    try:
        # Scenario A: pause_return_for_chat cancel fails -> goto_poi("front_desk") cancels & starts front_desk
        ret1 = robot_a.goto_poi("welcome_origin", lang="zh")
        assert ret1["ok"] is True
        be_a.fail_next_cancel = True
        paused1 = robot_a.pause_return_for_chat("guest_voice_intercept")
        assert paused1["paused"] is True
        assert be_a.nav_states[ret1["task_id"]] == "RUNNING"

        nav_fd = robot_a.goto_poi("front_desk", lang="zh")
        assert nav_fd["ok"] is True
        assert be_a.nav_states[ret1["task_id"]] == "CANCELLED"
        assert robot_a.navigation_mode() == "outbound"
        assert state_a.get_active_task()["poi_id"] == "front_desk"

        robot_a.cancel_nav(return_origin=False)

        # Scenario B: pause_return_for_chat cancel fails -> cancel_nav() retries cancelling uncancelled task
        ret2 = robot_a.goto_poi("welcome_origin", lang="zh")
        assert ret2["ok"] is True
        be_a.fail_next_cancel = True
        paused2 = robot_a.pause_return_for_chat("guest_voice_intercept")
        assert paused2["paused"] is True
        assert be_a.nav_states[ret2["task_id"]] == "RUNNING"

        c_res = robot_a.cancel_nav(return_origin=False)
        assert c_res["ok"] is True
        assert be_a.nav_states[ret2["task_id"]] == "CANCELLED"
        assert robot_a.navigation_mode() == "idle"
        assert state_a.get_active_task() is None

        # Persistent cancel failure -> cancel_nav returns ok=False, error=exc.code and DialogueEngine reports error
        nav_out = robot_a.goto_poi("restroom", lang="zh")
        assert nav_out["ok"] is True
        be_a.fail_all_cancel = True
        reply = engine_a.handle_text("s_err", "停止")
        assert reply.tool_results[0]["ok"] is False
        assert reply.tool_results[0]["error"] == "BRIDGE_TIMEOUT"
        assert "超时" in reply.reply
        assert "已停在" not in reply.reply and "停在这里" not in reply.reply
        be_a.fail_all_cancel = False
    finally:
        robot_a.shutdown()
        db_a.close()

    # Scenario C: failed cancel during pause_return_for_chat -> auto-resume reconciles without 409 CHANNEL_BUSY
    be_c = _FlakyCancelBackend()
    be_c.reject_navigate_when_running = True
    _, _, robot_c, _, state_c, db_c, _ = _build_env(
        backend=be_c,
        return_chat_idle_sec=0.06,
        return_chat_farewell_sec=0.03,
        return_chat_max_hold_sec=0.5,
    )
    try:
        ret3 = robot_c.goto_poi("welcome_origin", lang="zh")
        assert ret3["ok"] is True
        be_c.fail_next_cancel = True
        paused3 = robot_c.pause_return_for_chat("guest_voice_intercept")
        assert paused3["paused"] is True
        assert be_c.nav_states[ret3["task_id"]] == "RUNNING"

        assert _wait_until(
            lambda: sum(1 for c in be_c.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin") == 2,
            timeout=1.2,
        )
        assert be_c.nav_states[ret3["task_id"]] == "CANCELLED"
        assert robot_c.navigation_mode() == "returning"
        active = state_c.get_active_task()
        assert active is not None and active["poi_id"] == "welcome_origin"

        robot_c.cancel_nav(return_origin=False)
    finally:
        robot_c.shutdown()
        db_c.close()


# ---------------------------------------------------------------------------
# Gate 2 Challenger Regression Tests (Reproducible Edge-Case Defects)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "phrase",
    [
        "去不了前台",
        "到不了前台",
        "到了前台",
        "去过洗手间",
        "去哪找前台",
    ],
)
def test_short_wish_rejects_negated_past_and_interrogative_prefixes_before_poi(phrase: str) -> None:
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")
    assert fast.is_explicit_guide_command(phrase) is False, f"{phrase!r} must not be treated as explicit guide"
    res = fast.match(phrase, is_navigating=False)
    assert res is None or res.intent != "guide", f"{phrase!r} falsely triggered guide walk-off: {res}"


def test_voice_return_origin_during_returning_does_not_brake_into_confirm_offer() -> None:
    _, _, robot, backend, state, db, adapter = _build_env(return_chat_idle_sec=5.0, return_chat_max_hold_sec=10.0)
    try:
        ret = robot.goto_poi("welcome_origin", lang="zh")
        assert ret["ok"] is True and robot.navigation_mode() == "returning"

        resp = _FakeVoiceResponse()
        status = adapter.process_text_event("g1", "e_ret_origin", "回迎宾原点", resp)
        assert status == "replied"
        # Saying "回迎宾原点" while already returning must not cancel the return leg just to ask confirmation.
        assert robot.navigation_mode() == "returning"
        assert not any(c["cmd"] == "cancel_nav" and c["task_id"] == ret["task_id"] for c in backend.commands)
        assert state.get_active_task()["phase"] == "RETURNING_ORIGIN"

        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


@pytest.mark.parametrize(
    "utterance",
    [
        "把导航停一下",
        "别导啦",
        "别带我了",
        "不用带我去了",
        "停止停止",
        "stop navigating",
    ],
)
def test_r2_colloquial_stop_navigation_variants_not_dropped_during_outbound(utterance: str) -> None:
    _, _, robot, backend, _, db, adapter = _build_env()
    try:
        nav = robot.goto_poi("restroom", lang="zh")
        assert nav["ok"] is True and robot.navigation_mode() == "outbound"

        resp = _FakeVoiceResponse()
        status = adapter.process_text_event("g1", "e_colloq_stop", utterance, resp)
        assert status == "replied", f"{utterance!r} was dropped as {status}"
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == nav["task_id"] for c in backend.commands)
        robot.cancel_nav(return_origin=False)
    finally:
        robot.shutdown()
        db.close()


@pytest.mark.parametrize(
    "phrase",
    [
        "入住不用带身份证吗",
        "去餐厅不用带房卡吧",
        "请问去洗手间不用带门卡吗",
        "不用带行李吗",
        "不用带我去前台",
        "不用导游了",
    ],
)
def test_cancel_return_does_not_falsely_match_unrelated_bu_yong_dai_or_dao(phrase: str) -> None:
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")
    assert fast.is_interrupt_command(phrase) is False, f"{phrase!r} falsely matched nav_cancel interrupt"
    res = fast.match(phrase, is_navigating=True, has_active_nav=True)
    assert res is None or res.intent not in ("cancel_return", "stop_hold"), f"{phrase!r} falsely matched {res}"
