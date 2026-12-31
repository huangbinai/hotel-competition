"""Regression tests for voice navigation stop (R2), return redirect (R3),
wake-up TTS overlap, echo guard exemptions, guardrails, and cancel failure recovery.
"""

from __future__ import annotations

import threading
import time
from typing import Any

import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.linksoul_adapter import LinkSoulAdapter
from hotel_bot.dialogue.models import ToolCall
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.robot.backend import MockRobotBackend, RobotBackendError
from hotel_bot.robot.service import RobotService
from conftest import open_fast_memory_db, shared_asr_corrector, shared_pois, shared_settings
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
    final_confirmed = True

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
    settings = shared_settings()
    pois = shared_pois()
    db = open_fast_memory_db()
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
        voice_clock=clock or time.monotonic,
    )
    fast = FastChannel.from_files(settings.fast_intents_path, settings.pois_path)
    slow = SlowChannel.from_settings(settings, llm_caller=llm_caller)
    corrector = shared_asr_corrector()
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


@pytest.fixture
def escort():
    now = [100.0]
    calls = []

    def offline(*args):
        calls.append(args)
        return "收到。", [], 0

    _, engine, robot, backend, state, db, adapter = _build_env(clock=lambda: now[0], llm_caller=offline)
    try:
        yield engine, robot, backend, state, adapter, now, calls
    finally:
        robot.shutdown()
        db.close()


@pytest.mark.parametrize("second_turn", ["带我去云云禾中餐厅。", "是的."])
def test_yunhe_onsite_transcripts_use_one_local_escort(escort, second_turn):
    engine, _, backend, state, adapter, now, calls = escort
    heard = "带我去银河中餐厅。"
    first = _FakeVoiceResponse()
    assert adapter.process_text_event("guest", "ask", heard, first, report_asr=True) == "replied"
    assert first.asr_finals == [heard]  # A different name is not an authoritative alias.
    prompt = "".join(first.deltas)
    assert "云禾中餐厅" in prompt and "十二楼" in prompt and "电梯通道口" in prompt and "？" in prompt
    assert not calls and not state.get_active_task()
    assert not any(c["cmd"] == "navigate" for c in backend.commands)
    now[0] += 10
    second = _FakeVoiceResponse()
    assert adapter.process_text_event("guest", "go", second_turn, second, report_asr=True) == "replied"
    if "云云" in second_turn:
        assert second.asr_finals == ["带我去云禾中餐厅。"]
    assert "云禾中餐厅" in "".join(second.deltas) and not calls
    task = state.get_active_task()
    assert (task["target_poi"], task["dining_id"], task["dining_floor"]) == ("elevator", "yunhe", 12)
    assert engine.fast_channel.pop_pending_guide("guest", now=now[0]) is None
    now[0] += 10
    assert adapter.process_text_event("guest", "again", "是的.", _FakeVoiceResponse()) == "ignored_moving"
    assert [c["poi_id"] for c in backend.commands if c["cmd"] == "navigate"] == ["elevator"]


@pytest.mark.parametrize("heard,poi,stop,name", [
    ("带我去和成会客厅。", "hecheng", "hecheng", "禾城会客厅"),
    ("小森小森，带我去和城会客厅。", "hecheng", "hecheng", "禾城会客厅"),
    ("请带我去一楼的年代听。", "niandai", "restroom", "年代厅"),
    ("帮我导航到1F的年带厅。", "niandai", "restroom", "年代厅"),
])
def test_voice_hall_mishearing_only_dispatches_once_after_a_spoken_confirmation(escort, heard, poi, stop, name):
    engine, _, backend, state, adapter, now, calls = escort
    for event in ("ask", "repeat"):
        output = _FakeVoiceResponse()
        assert adapter.handle_audio_commit("guest", event, heard, 80, output) == "replied"
        assert output.asr_finals == [heard]
        assert name in "".join(output.deltas) and "？" in "".join(output.deltas)
        assert not calls and not state.get_active_task()
        assert not any(c["cmd"] == "navigate" for c in backend.commands)
        now[0] += 10
    confirmed = _FakeVoiceResponse()
    assert adapter.handle_audio_commit("guest", "yes", "是的。", 80, confirmed) == "replied"
    assert name in "".join(confirmed.deltas) and not calls
    assert state.get_active_task()["poi_id"] == poi
    assert state.get_active_task()["target_poi"] == stop
    assert engine.fast_channel.pop_pending_guide("guest", now=now[0]) is None
    now[0] += 10
    adapter.handle_audio_commit("guest", "again", "是的。", 80, _FakeVoiceResponse())
    assert [c["poi_id"] for c in backend.commands if c["cmd"] == "navigate"] == [stop]


@pytest.mark.parametrize("heard,reply,stop", [
    ("带我去和成会客厅。", "是的，带我过去。", "hecheng"),
    ("带我去合诚会客厅。", "好的，请带我去吧。", "hecheng"),
    ("带我去年代听。", "对，带我过去。", "restroom"),
])
def test_hall_voice_confirmation_after_silence_dispatches_once(escort, heard, reply, stop):
    engine, _, backend, state, adapter, now, calls = escort
    offer = _FakeVoiceResponse()
    assert adapter.handle_audio_commit("guest", "offer", heard, 80, offer) == "replied"
    assert "需要我带您" in "".join(offer.deltas)
    adapter.handle_state("guest", "start", "tts_status", {"state": "playing"})
    now[0] += 7
    adapter.handle_state("guest", "end", "tts_status", {"state": "finished"})
    now[0] += 2
    assert adapter.handle_audio_commit("guest", "silence", "", 80, _FakeVoiceResponse()) == "ignored_empty"
    assert not state.get_active_task() and not backend.nav_states
    now[0] += 4
    confirmed = _FakeVoiceResponse()
    assert adapter.handle_audio_commit("guest", "yes", reply, 80, confirmed) == "replied"
    assert confirmed.asr_finals == [reply] and "请随我来" in "".join(confirmed.deltas)
    assert state.get_active_task()["target_poi"] == stop
    assert engine.fast_channel.pop_pending_guide("guest", now=now[0]) is None
    assert adapter.handle_audio_commit("guest", "yes", reply, 80, _FakeVoiceResponse()) == "ignored_duplicate"
    assert [c["poi_id"] for c in backend.commands if c["cmd"] == "navigate"] == [stop]
    assert not calls


@pytest.mark.parametrize("heard", ["带我去银河中餐厅。", "带我去和成会客厅。", "带我去年代听。"])
@pytest.mark.parametrize("case", ["partial", "superseded", "interrupted_output", "failed_output"])
def test_unfinished_offer_cannot_authorize_a_later_yes(escort, case, heard):
    engine, _, backend, state, _, now, _ = escort
    valid = [case != "superseded"]

    def output(_text):
        if case == "interrupted_output":
            valid[0] = False
        elif case == "failed_output":
            raise RuntimeError("simulated speech output failure")

    def offer():
        return engine.handle_text("guest", heard, brake_only=case == "partial",
                                  is_current=lambda: valid[0], on_delta=output)

    if case == "failed_output":
        with pytest.raises(RuntimeError, match="simulated speech output failure"):
            offer()
    else:
        assert not offer().tool_calls
    now[0] += 2
    assert not engine.handle_text("guest", "是的.").tool_calls
    assert not state.get_active_task()
    assert not any(c["cmd"] == "navigate" for c in backend.commands)


@pytest.mark.parametrize("heard", ["带我去银河中餐厅。", "带我去和成会客厅。", "带我去年代听。"])
@pytest.mark.parametrize("case", [
    "early_audio", "delta_rejected", "item_rejected", "sdk_rejected", "sdk_error", "intervening_turn",
])
def test_confirmation_must_follow_accepted_voice_output(escort, case, heard):
    engine, _, backend, state, adapter, now, _ = escort
    before_offer = adapter._route_context()
    now[0] += 1

    class Output(_FakeVoiceResponse):
        def on_vlm_item_delta(self, event_id, item_id, chunk):
            super().on_vlm_item_delta(event_id, item_id, chunk)
            if case == "delta_rejected":
                return False

        def on_vlm_item_done(self, event_id, item_id):
            super().on_vlm_item_done(event_id, item_id)
            if case == "item_rejected":
                return False

        def on_vlm_done(self, event_id):
            super().on_vlm_done(event_id)
            if case == "sdk_rejected":
                return False
            if case == "sdk_error":
                raise RuntimeError("simulated SDK failure")
            if case == "intervening_turn":
                # The earlier output must not recreate its offer after the topic changed.
                assert engine.handle_text("guest", "早餐几点").intent == "faq"

    status = adapter.process_text_event("guest", "offer", heard, Output())
    assert status == ("error" if case.endswith("_rejected") or case == "sdk_error" else "replied")
    now[0] += 10
    adapter.handle_audio_commit("guest", "yes", "是的.", 80, _FakeVoiceResponse(),
                                captured_route=before_offer if case == "early_audio" else None)
    assert not state.get_active_task()
    assert not any(c["cmd"] == "navigate" for c in backend.commands)


@pytest.mark.parametrize("heard", ["带我去银河中餐厅。", "带我去和成会客厅。", "带我去年代听。"])
@pytest.mark.parametrize("block", ["charging", "floor", "dashboard", "voice_wait"])
def test_candidate_does_not_override_a_motion_block_or_saved_route(escort, block, heard):
    engine, robot, backend, state, _, now, _ = escort
    if block in ("dashboard", "voice_wait"):
        assert robot.goto_poi("front_desk")["ok"]
        if block == "dashboard":
            assert robot.pause_nav(reason="dashboard")["ok"]
        else:
            assert engine.handle_text("guest", "等等我").tool_results[0]["ok"]
    else:
        backend.mock_telemetry.update({"charging": True} if block == "charging" else {"pose": {"floor": None}})
    before = len(backend.nav_states)
    ask = engine.handle_text("guest", heard)
    assert not ask.tool_calls
    now[0] += 10
    yes = engine.handle_text("guest", "是的，带我过去。")
    if block in ("dashboard", "voice_wait"):
        assert ask.intent == "information_only" and not yes.tool_calls
        assert state.get_active_task()["phase"] == "WAITING_GUEST"
        assert state.get_active_task()["poi_id"] == "front_desk"
    else:
        assert ask.intent == "guide_offer"
        assert yes.tool_results[0]["error"] == ("ROBOT_CHARGING" if block == "charging" else "FLOOR_UNCONFIRMED")
        assert "请随我来" not in yes.reply
    assert len(backend.nav_states) == before


@pytest.mark.parametrize("text,resume", [
    ("停", "继续"), ("快停下", "好了，继续走吧"), ("等一下，我还没跟上", "继续带路"),
    ("小森小森，停一下", "小森小森，继续走"), ("小孙，小孙，小孙。", "走吧"),
    ("小森小森", "我跟上了，继续吧"), ("等一等", "可以继续了"), ("等等我", "继续导航"),
    ("先别走", "继续走"), ("我没跟上", "接着走吧"), ("暂停导航", "恢复导航"),
    ("停一停", "继续带路吧"), ("给我停下", "走吧"), ("等一下我还没跟上", "继续走"),
    ("稍等一下", "继续走"), ("停下来等等我", "走吧"), ("先走慢一点", "继续"),
    ("稍等我一下", "我们可以走了"), ("你走得太快了", "咱们走吧"),
    ("小森小森，能不能先停一下？", "走吧"), ("可以等我一下吗", "继续走吧"),
    ("停一下导航", "继续带路"), ("停止一下导航", "继续带路"), ("等我下", "继续走"),
    ("Could you please wait for me?", "Please continue"),
    ("停下来，不要返回", "继续走"), ("不要返回，停一下", "接着走"),
    ("暂停导航，不要返航", "继续带路"), ("别继续走", "继续导航"),
    ("Please stop!", "Resume navigation"), ("Wait for me", "Let's go"),
    ("ちょっと待ってください", "案内を続けてください"), ("ここで止まって", "案内を再開してください"),
    ("잠깐만 기다려 주세요", "계속 안내해 주세요"), ("잠시만요", "계속 가요"),
])
def test_commands_brake_and_resume_during_tts_without_llm(escort, text, resume):
    _, robot, be, state, adapter, _, calls = escort
    start = robot.goto_poi("front_desk")
    adapter.notify_external_tts("前方通道受阻，请您稍微让一下，谢谢。")
    adapter.handle_state("guest", "tts", "tts_status", {"state": "playing"})
    assert adapter.process_text_event("guest", "stop", text, _FakeVoiceResponse(), captured_during_tts=True) == "replied"
    assert be.nav_states[start["task_id"]] == "CANCELLED"
    wait = state.get_active_task()
    assert wait["phase"] == "WAITING_GUEST" and wait["task_id"] is None
    assert wait["poi_id"] == "front_desk" and wait["owner_id"] == start["owner_id"]
    assert not robot.is_navigating() and not state.motion_paused
    assert adapter.process_text_event("guest", "resume", resume, _FakeVoiceResponse()) == "replied"
    assert robot.navigation_mode() == "outbound"
    assert state.get_active_task()["task_id"] != start["task_id"]
    assert [c["poi_id"] for c in be.commands if c["cmd"] == "navigate"] == ["front_desk", "front_desk"]
    assert not calls


@pytest.mark.parametrize("text", [
    "不要停", "别停下来", "不能停一下", "可以不要停吗", "能不能不停下来", "不要取消导航",
    "怎么取消导航", "什么时候停止营业", "停车场在哪里",
    "我没说取消导航", "如果不取消导航", "怎么让你停止带路", "不要停止导航", "我们在讨论取消带路这件事",
    "Can you explain how to cancel navigation", "I didn't say stop navigating", "What if I cancel the navigation?",
    "案内をキャンセルする方法を教えて", "길 안내 취소 방법이 뭐예요?",
    "「暂停导航」怎么说", "等一下要去吃饭吗", "能不能介绍一下餐厅", "小孙今天上班吗",
    "Don't stop", "Do not cancel navigation", "How do you say stop?", "止まらないで", "멈추지 마세요",
])
def test_negative_quotes_and_chatter_do_not_touch_moving_route(escort, text):
    _, robot, be, _, adapter, _, calls = escort
    first = robot.goto_poi("restroom")
    assert adapter.process_text_event("g", "chat", text, _FakeVoiceResponse()) == "ignored_moving"
    assert be.nav_states == {first["task_id"]: "RUNNING"} and not calls


def test_wake_followup_is_heard_and_wait_never_auto_resumes(escort):
    engine, robot, be, state, adapter, now, _ = escort
    robot.nav_leg_timeout_sec = 0.06
    robot.nav_stall_enabled = True
    robot.nav_stall_warn_sec = 0.02
    robot.nav_stall_abort_sec = 0.04
    robot.return_chat_idle_sec = robot.return_chat_max_hold_sec = 0.03
    robot.goto_poi("welcome_origin")
    assert adapter.process_text_event("g", "wake", "小孙，小孙。", _FakeVoiceResponse()) == "replied"
    resp = _FakeVoiceResponse()
    assert adapter.process_text_event("g", "q", "早餐几点", resp, captured_during_tts=True) == "replied"
    assert "10:30" in "".join(resp.deltas)
    token = state.get_active_task()["hold_id"]
    time.sleep(0.13)
    assert robot.navigation_mode() == "waiting_guest"
    for msg in ("谢谢你", "好的", "不要继续", "继续带路是什么意思", "继续带路？", "先别走"):
        engine.handle_text("g", msg)
    assert not engine.handle_text("another", "继续带路").tool_results[0]["ok"]
    now[0] += 91
    expired = engine.handle_text("g", "继续带路")
    assert expired.tool_results[0]["error"] == "VOICE_EXPIRED" and "原路线已结束" in expired.reply
    assert robot.navigation_mode() == "idle" and state.get_active_task() is None
    assert not any(c["cmd"] in ("pnc_resume", "play_tts") for c in be.commands)
    assert len(be.nav_states) == 1
    assert not robot.resume_nav(token)["ok"]
    assert len(be.nav_states) == 1 and robot.navigation_mode() == "idle"


def test_only_current_wait_can_resume_and_never_via_model_or_echo(escort):
    engine, robot, be, state, adapter, _, _ = escort
    robot.goto_poi("front_desk")
    engine.handle_text("g", "停下")
    token = state.get_active_task()["hold_id"]
    engine.slow_channel._llm_caller = lambda *_: ("", [ToolCall("resume_guide", {})], 0)
    assert not engine.handle_text("g", "请推荐一个旅游景点").tool_calls
    adapter.notify_external_tts("准备好后，您可以说继续带路。")
    assert adapter.process_text_event("g", "echo", "继续带路", _FakeVoiceResponse()) == "ignored_echo"
    assert len(be.nav_states) == 1
    assert adapter.process_text_event("g", "event", "好了，走吧", _FakeVoiceResponse()) == "replied"
    engine.handle_text("g", "等等我")
    assert not robot.resume_nav(token)["ok"]
    assert adapter.process_text_event("g", "event", "好了，走吧", _FakeVoiceResponse()) == "ignored_duplicate"
    assert robot.navigation_mode() == "waiting_guest"
    assert len(be.nav_states) == 2


def test_reused_sdk_event_id_cannot_suppress_braking_or_rescue(escort):
    _, robot, be, state, adapter, _, _ = escort
    robot.goto_poi("front_desk")
    for msg, mode in (("停", "waiting_guest"), ("继续走", "outbound"), ("停", "waiting_guest"),
                      ("有人晕倒了", "idle")):
        assert adapter.process_text_event("g", "reused", msg, _FakeVoiceResponse()) == "replied"
        assert robot.navigation_mode() == mode
    assert state.get_active_task() is None
    assert list(be.nav_states.values()) == ["CANCELLED", "CANCELLED"]


def test_return_keeps_moving_on_continue_and_explicit_wait_allows_immediate_faq(escort):
    _, robot, be, _, adapter, _, _ = escort
    robot.goto_poi("welcome_origin")
    assert adapter.process_text_event("g", "already", "继续走", _FakeVoiceResponse()) == "ignored_moving"
    assert robot.navigation_mode() == "returning"
    assert adapter.process_text_event("g", "stop", "等一下", _FakeVoiceResponse()) == "replied"
    voice = _FakeVoiceResponse()
    assert adapter.process_text_event("g", "ask", "早餐几点", voice, captured_during_tts=True) == "replied"
    assert "10:30" in "".join(voice.deltas) and len(be.nav_states) == 1
    assert robot.navigation_mode() == "waiting_guest"


def test_slow_channel_cannot_convert_negated_origin_question_into_return(escort):
    engine, robot, be, _, _, _, _ = escort
    robot.goto_poi("front_desk")
    engine.handle_text("g", "等等我")
    engine.slow_channel._llm_caller = lambda *_: ("", [ToolCall("cancel_guide", {"mode": "return_origin"})], 0)
    reply = engine.handle_text("g", "我没说要返回迎宾点，怎么确认你在等我？")
    assert not reply.tool_calls and len(be.nav_states) == 1
    assert robot.navigation_mode() == "waiting_guest"


def test_directions_while_waiting_only_change_target_on_an_explicit_authorized_request(escort):
    engine, robot, be, state, _, _, _ = escort
    robot.goto_poi("front_desk")
    engine.handle_text("g", "等等我")
    for msg in ("洗手间在哪里", "我想去电梯", "去电梯", "继续返航"):
        reply = engine.handle_text("g", msg)
        assert not reply.tool_calls and "原路线" in reply.reply and "需要我带" not in reply.reply
        if msg == "洗手间在哪里":
            assert "一楼" in reply.reply
        assert engine.fast_channel.pop_pending_guide("g") is None
    assert not engine.handle_text("another", "带我去电梯").tool_calls
    assert state.get_active_task()["poi_id"] == "front_desk" and len(be.nav_states) == 1
    assert engine.handle_text("g", "带我去电梯").tool_results[0]["poi_id"] == "elevator"
    assert state.get_active_task()["phase"] == "NAVIGATING" and len(be.nav_states) == 2


@pytest.mark.parametrize("old_command", ["继续走", "取消导航", "带我去年代厅", "停止"])
def test_audio_recorded_before_another_brake_cannot_release_the_same_wait(escort, old_command):
    _, robot, be, state, adapter, _, _ = escort
    robot.goto_poi("restroom")
    resp = _FakeVoiceResponse()
    assert adapter.process_text_event("g", "stop1", "等一下", resp) == "replied"
    token = state.get_active_task()["hold_id"]
    cb = adapter._build_audio_callback(None, _FakeAsr([old_command]))
    cb.on_request("g", "old", 0, bytes(640), None, resp)
    assert adapter.process_text_event("g", "stop2", "先别走", resp) == "replied"
    cb.on_request("g", "old", 2, bytes(640), None, resp)
    assert state.get_active_task()["hold_id"] == token
    assert robot.navigation_mode() == "waiting_guest" and len(be.nav_states) == 1


def test_dashboard_stop_retry_does_not_authorize_guest_voice(escort, monkeypatch):
    engine, robot, be, state, _, _, _ = escort
    route = robot.goto_poi("restroom")
    with monkeypatch.context() as m:
        m.setitem(be.mock_telemetry, "stationary", False)
        assert robot.pause_nav(owner_id=route["owner_id"], reason="dashboard")["stop_unconfirmed"]
    assert engine.handle_text("g", "等一下").tool_results[0]["ok"]
    assert state.get_active_task()["pause_reason"] == "dashboard"
    assert not engine.handle_text("g", "继续").tool_results[0]["ok"]
    assert robot.navigation_mode() == "waiting_guest" and len(be.nav_states) == 1


@pytest.mark.parametrize("stage", ["first", "cancelling", "return"])
def test_spoken_stop_during_start_or_cancel_vetoes_pending_departure(escort, monkeypatch, stage):
    _, robot, be, state, adapter, _, _ = escort
    entered, finish = threading.Event(), threading.Event()
    if stage != "first":
        robot.goto_poi("front_desk")
    method = {"first": "telemetry", "cancelling": "cancel_nav", "return": "fresh_telemetry"}[stage]
    original = getattr(be, method)
    seen = []

    def blocked(*args):
        seen.append(True)
        if stage != "return" or len(seen) == 2:
            entered.set()
            finish.wait(3)
        return original(*args)

    monkeypatch.setattr(be, method, blocked)
    run = (lambda: robot.goto_poi("restroom")) if stage == "first" else (lambda: robot.cancel_nav(return_origin=True))
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        assert entered.wait(1)
        assert adapter.process_text_event("g", "stop", "停止", _FakeVoiceResponse()) == "replied"
    finally:
        finish.set()
        thread.join(2)
    assert not thread.is_alive() and state.get_active_task() is None
    assert len(be.nav_states) == (0 if stage == "first" else 1)
    assert "RUNNING" not in be.nav_states.values()


def test_priority_brake_survives_asr_rejection_mute_and_busy_turn(escort):
    _, robot, be, _, adapter, _, _ = escort
    nav = robot.goto_poi("restroom")
    adapter.engine.state.proactive_muted = True
    stopped = threading.Event()

    class RejectSpeech(_FakeVoiceResponse):
        def on_asr_final(self, event_id, text):
            assert be.nav_states[nav["task_id"]] == "CANCELLED"
            stopped.set()
            return False

    with adapter._turn_lock:
        thread = threading.Thread(target=adapter.handle_audio_commit,
                                  args=("g", "audio", "快停下", 100, RejectSpeech()), daemon=True)
        thread.start()
        assert stopped.wait(1)
    thread.join(1)
    assert robot.navigation_mode() == "waiting_guest"
    assert adapter.process_text_event("g", "resume", "继续走", _FakeVoiceResponse()) == "ignored_muted"
    assert len(be.nav_states) == 1


def test_old_audio_cannot_resume_a_later_wait_and_both_callback_modes_can_stop(escort):
    _, robot, be, state, adapter, _, _ = escort
    robot.goto_poi("restroom")
    asr = _FakeAsr(["继续走", "小森小森，停一下", "继续带路"])
    cb = adapter._build_audio_callback(None, asr)
    direct = adapter._build_asr_callback(None)
    resp = _FakeVoiceResponse()
    cb.on_request("g", "stale", 0, bytes(640), None, resp)
    direct.on_request("g", "brake", "快停下", None, resp)
    first_hold = state.get_active_task()["hold_id"]
    cb.on_request("g", "stale", 2, bytes(640), None, resp)
    assert state.get_active_task()["hold_id"] == first_hold
    assert len(be.nav_states) == 1
    direct.on_request("g", "fresh", "继续走", None, resp)
    assert robot.navigation_mode() == "outbound"
    for event in ("hold", "go"):
        cb.on_request("g", event, 0, bytes(640), None, resp)
        cb.on_request("g", event, 1, b"\x01\x00" * 320, None, resp)
        cb.on_request("g", event, 2, bytes(640), None, resp)
        assert robot.navigation_mode() == ("waiting_guest" if event == "hold" else "outbound")
    assert len(be.nav_states) == 3


@pytest.mark.parametrize("phrase", ["停", "小森小森", "取消导航", "停止带路", "停止", "别走了"])
def test_incomplete_audio_can_only_brake_and_never_depart(escort, phrase):
    _, robot, be, state, adapter, _, calls = escort
    nav = robot.goto_poi("front_desk")
    asr = _FakeAsr([phrase, "继续", "带我去电梯", "有人摔倒了", "带我去电梯"])
    for session in asr._sessions:
        session.final_confirmed = False
    cb = adapter._build_audio_callback(None, asr)
    response = _FakeVoiceResponse()
    for event in ("brake", "resume", "redirect"):
        cb.on_request("g", event, 2, bytes(640), None, response)
        assert robot.navigation_mode() == "waiting_guest"
        assert state.get_active_task()["poi_id"] == "front_desk"
        assert be.nav_states == {nav["task_id"]: "CANCELLED"}
    assert "已停稳" in "".join(response.deltas)
    cb.on_request("g", "rescue", 2, bytes(640), None, response)
    assert "120" in "".join(response.deltas)
    cb.on_request("g", "depart", 2, bytes(640), None, response)
    assert state.get_active_task() is None and len(be.nav_states) == 1
    assert not calls and not response.asr_finals


def test_stationary_audio_probe_records_signal_only_while_motion_locked(escort, caplog):
    _, _, be, state, adapter, _, _ = escort
    state.set_motion_paused(True)
    asr = _FakeAsr([""])
    asr._sessions[0].final_confirmed = False
    asr._sessions[0].signal_stats = lambda: {"duration_ms": 200, "rms": 0, "peak": 0, "zero_fraction": 1}
    cb = adapter._build_audio_callback(None, asr)
    with caplog.at_level("INFO", logger="hotel_bot.dialogue.linksoul_adapter"):
        cb.on_request("g", "probe", 2, bytes(6400), None, _FakeVoiceResponse())
    probe = next(r.getMessage() for r in caplog.records if "voice_nav_audio" in r.getMessage())
    assert "mode=idle" in probe and "has_text=False" in probe and "final=False" in probe
    assert "'zero_fraction': 1" in probe and "'duration_ms': 200" in probe
    assert "bytes=6400" in probe and "\\x00" not in probe and not be.nav_states


def test_interrupted_model_cannot_emit_a_late_reply_or_dispatch_motion(escort):
    engine, robot, be, _, adapter, _, _ = escort
    entered, finish = threading.Event(), threading.Event()

    def delayed(*_):
        entered.set()
        finish.wait(2)
        return "请跟我来。", [ToolCall("guide_to", {"poi_id": "front_desk"})], 0

    engine.slow_channel._llm_caller = delayed
    response = _FakeVoiceResponse()
    thread = threading.Thread(target=adapter.process_text_event,
                              args=("g", "slow", "请帮忙规划一下旅游路线", response), daemon=True)
    thread.start()
    try:
        assert entered.wait(1)
        robot.goto_poi("restroom")
        assert adapter.process_text_event("g", "stop", "快停下", _FakeVoiceResponse()) == "replied"
        assert robot.navigation_mode() == "waiting_guest"
    finally:
        finish.set()
        thread.join(2)
    assert not response.deltas and not thread.is_alive()
    assert len(be.nav_states) == 1


@pytest.mark.parametrize("phrase", ["快停下，有人摔倒了", "有人晕倒了", "停止导航，帮我叫救护车"])
def test_rescue_cancels_before_voice_output_without_return_or_resume(escort, phrase):
    engine, robot, be, state, adapter, _, calls = escort
    nav = robot.goto_poi("front_desk")

    class Observer(_FakeVoiceResponse):
        def on_interrupt(self, *args):
            assert be.nav_states[nav["task_id"]] == "CANCELLED"
            super().on_interrupt(*args)

    resp = Observer()
    assert adapter.process_text_event("g", "help", phrase, resp, captured_during_tts=True) == "replied"
    assert "120" in "".join(resp.deltas) and state.get_active_task() is None
    assert not engine.handle_text("g", "继续带路").tool_results[0]["ok"]
    assert len(be.nav_states) == 1 and not calls


@pytest.mark.parametrize("change,error", [
    ({"charging": True}, "ROBOT_CHARGING"), ({"estop": True}, "ESTOP_ACTIVE"),
    ({"battery_pct": [90, 8]}, "LOW_BATTERY"), ({"pose": {"floor": "2F"}}, "NON_1F_FLOOR"),
    ({"localization_ok": False}, "LOCALIZATION_UNAVAILABLE"), ({"stationary": None}, "STOP_UNCONFIRMED"),
    ({"motion_free": False}, "CHANNEL_BUSY"), ({"motion_free": None}, "CHANNEL_BUSY"),
    ({"ok": False}, "TELEMETRY_UNAVAILABLE"), ({"battery_pct": None}, "TELEMETRY_UNAVAILABLE"),
])
def test_resume_rechecks_live_interlocks(escort, change, error):
    engine, robot, be, state, _, _, _ = escort
    robot.goto_poi("elevator")
    engine.handle_text("g", "等等我")
    be.mock_telemetry.update(change)
    result = engine.handle_text("g", "继续带路")
    assert result.tool_results[0]["error"] == error and "跟我来" not in result.reply
    assert len(be.nav_states) == 1
    if error == "ESTOP_ACTIVE":
        assert state.motion_paused and state.get_active_task() is None


@pytest.mark.parametrize("action", ["cancel", "global", "estop", "emergency"])
def test_cancel_global_pause_and_estop_invalidate_old_wait(escort, action):
    engine, robot, be, state, _, _, _ = escort
    robot.goto_poi("front_desk")
    engine.handle_text("guest", "等等我")
    token = state.get_active_task()["hold_id"]
    if action == "cancel":
        robot.cancel_nav(return_origin=False)
    elif action == "global":
        state.set_motion_paused(True)
        state.set_motion_paused(False)
    elif action == "estop":
        robot.trigger_estop()
        robot.clear_estop()
    else:
        engine.handle_text("guest", "有人晕倒了")
    assert not robot.resume_nav(token)["ok"]
    assert not engine.handle_text("guest", "继续导航").tool_results[0]["ok"]
    assert state.get_active_task() is None and len(be.nav_states) == 1


@pytest.mark.parametrize("fault", ["receipt", "velocity", "active", "timeout"])
def test_unconfirmed_stop_blocks_restart_and_never_claims_stopped(escort, monkeypatch, fault):
    engine, robot, be, state, _, _, _ = escort
    nav = robot.goto_poi("restroom")
    with monkeypatch.context() as m:
        if fault == "receipt":
            m.setattr(be, "cancel_nav", lambda tid: {"ok": True, "accepted": True, "task_id": tid + 1})
        elif fault == "velocity":
            m.setitem(be.mock_telemetry, "stationary", False)
        elif fault == "active":
            m.setattr(be, "health", lambda: {"ok": True, "active_pnc_task_id": nav["task_id"]})
        else:
            def failing(tid):
                raise RobotBackendError("BRIDGE_TIMEOUT", "no receipt")
            m.setattr(be, "cancel_nav", failing)
        result = engine.handle_text("g", "快停下")
        assert not result.tool_results[0]["ok"] and "已停稳" not in result.reply
        assert state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
        assert not robot.goto_poi("front_desk")["ok"]
        assert not robot.resume_nav(state.get_active_task()["hold_id"])["ok"]
        assert not engine.handle_text("g", "继续带路").tool_results[0]["ok"]
        assert len(be.nav_states) == 1
    assert engine.handle_text("g", "停一下").tool_results[0]["ok"]
    assert engine.handle_text("g", "继续带路").tool_results[0]["ok"]


def test_failed_return_chat_stop_never_starts_idle_timer(escort, monkeypatch):
    _, robot, be, state, _, _, _ = escort
    robot.return_chat_idle_sec = robot.return_chat_max_hold_sec = 0.02
    robot.goto_poi("welcome_origin")
    monkeypatch.setattr(be, "cancel_nav", lambda tid: {"ok": False})
    result = robot.pause_return_for_chat()
    assert not result["paused"] and not result["ok"]
    time.sleep(0.08)
    assert len(be.nav_states) == 1 and state.get_active_task()["phase"] == "STOP_UNCONFIRMED"


@pytest.mark.parametrize("fault", ["velocity", "active"])
def test_cancel_from_wait_rechecks_stop_even_without_a_task_number(escort, monkeypatch, fault):
    engine, robot, be, state, _, _, _ = escort
    robot.goto_poi("front_desk")
    assert engine.handle_text("g", "等一下").tool_results[0]["ok"]
    assert state.get_active_task()["task_id"] is None
    if fault == "velocity":
        monkeypatch.setitem(be.mock_telemetry, "stationary", False)
    else:
        monkeypatch.setattr(be, "health", lambda: {"ok": True, "active_pnc_task_id": 123})
    reply = engine.handle_text("g", "取消导航")
    result = reply.tool_results[0]
    assert result["stop_unconfirmed"] and not result["returning_origin"]
    assert len(be.nav_states) == 1 and state.motion_paused
    assert "未确认停稳" in reply.reply


def test_cancel_while_stop_unconfirmed_cannot_start_return(escort, monkeypatch):
    engine, robot, be, state, _, _, _ = escort
    robot.goto_poi("front_desk")
    with monkeypatch.context() as m:
        m.setitem(be.mock_telemetry, "stationary", False)
        assert robot.pause_nav()["stop_unconfirmed"]
    result = engine.handle_text("g", "取消导航").tool_results[0]
    assert result["ok"] and not result["returning_origin"] and result["paused"]
    assert state.get_active_task()["resume_authority"] == "dashboard"
    assert not engine.handle_text("g", "继续").tool_results[0]["ok"]
    assert robot.cancel_nav(return_origin=False)["ok"]
    assert state.get_active_task() is None and len(be.nav_states) == 1


def test_cancellation_reports_actual_return_outcome(escort):
    engine, robot, be, _, _, _, _ = escort
    robot.goto_poi("front_desk")
    be.mock_telemetry["estop"] = True
    result = engine.handle_text("g", "停止导航")
    assert result.tool_results[0]["returning_origin"] is False
    assert "返回" not in result.reply and len(be.nav_states) == 1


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
        assert _wait_until(lambda: resp.done == 1)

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
    ["让它停下来", "让它停一下", "停止", "暂停", "别，别跳，停止，停止。", "停一下", "先别走了"],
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
        assert _wait_until(lambda: resp.done == 1)

        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == nav["task_id"] for c in backend.commands)
        assert not any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands)
        if utterance == "停止":
            assert robot.navigation_mode() == "idle" and state.get_active_task() is None
            assert "停在这里" in "".join(resp.deltas) and "等您" not in "".join(resp.deltas)
            assert adapter.process_text_event("g1", "e_resume", "继续带路", _FakeVoiceResponse()) == "replied"
            assert robot.navigation_mode() == "idle" and len(backend.nav_states) == 1
            return
        assert robot.navigation_mode() == "waiting_guest"
        assert state.get_active_task()["owner_id"] == nav["owner_id"]
        assert adapter.process_text_event("g1", "e_resume", "继续带路", _FakeVoiceResponse()) == "replied"
        assert robot.navigation_mode() == "outbound"
        assert state.get_active_task()["poi_id"] == "restroom"
    finally:
        robot.shutdown()
        db.close()


def test_r2_bare_stop_and_cancel_during_return_paused_and_dwelling() -> None:
    _, _, robot, backend, state, db, adapter = _build_env(return_dwell_sec=5.0)
    try:
        # 1. A final stop ends a timed consultation. Bare cancellation keeps a formal wait.
        for idx, phrase in enumerate(("停止", "取消")):
            ret = robot.goto_poi("welcome_origin", lang="zh")
            assert ret["ok"] is True and robot.navigation_mode() == "returning"
            paused = robot.pause_return_for_chat("test_pause")
            assert paused["paused"] is True and robot.navigation_mode() == "return_paused"

            resp = _FakeVoiceResponse()
            status = adapter.process_text_event("g1", f"rp_{idx}", phrase, resp)
            assert status == "replied", f"{phrase!r} during return_paused returned {status}"
            assert resp.done == 1
            assert not any(st == "RUNNING" for st in backend.nav_states.values())
            if phrase == "取消":
                assert robot.navigation_mode() == "waiting_guest"
                assert state.get_active_task()["paused_returning"] is True
                assert robot.cancel_nav(return_origin=False)["ok"]
            else:
                assert "停在这里" in "".join(resp.deltas)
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
        # A transient failure must be retried before acknowledging a pause or starting a new leg.
        ret1 = robot_a.goto_poi("welcome_origin", lang="zh")
        assert ret1["ok"] is True
        be_a.fail_next_cancel = True
        paused1 = robot_a.pause_return_for_chat("guest_voice_intercept")
        assert paused1["paused"] is True
        assert be_a.nav_states[ret1["task_id"]] == "CANCELLED"

        nav_fd = robot_a.goto_poi("front_desk", lang="zh")
        assert nav_fd["ok"] is True
        assert be_a.nav_states[ret1["task_id"]] == "CANCELLED"
        assert robot_a.navigation_mode() == "outbound"
        assert state_a.get_active_task()["poi_id"] == "front_desk"

        robot_a.cancel_nav(return_origin=False)

        # Scenario B: an explicit cancellation after the retry stays idle.
        ret2 = robot_a.goto_poi("welcome_origin", lang="zh")
        assert ret2["ok"] is True
        be_a.fail_next_cancel = True
        paused2 = robot_a.pause_return_for_chat("guest_voice_intercept")
        assert paused2["paused"] is True
        assert be_a.nav_states[ret2["task_id"]] == "CANCELLED"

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
        assert be_c.nav_states[ret3["task_id"]] == "CANCELLED"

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
