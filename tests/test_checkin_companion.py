"""Kiosk assistance uses guest reports, fresh stop evidence and the local staff ledger only."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import shutil
import sqlite3
import threading
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from hotel_bot.checkin import PROMPTS, classify
from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.linksoul_adapter import LinkSoulAdapter
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.robot.backend import MockRobotBackend
from conftest import open_fast_memory_db, shared_asr_corrector, shared_pois
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState, TaskPriority
from hotel_bot.web.app import create_app
from hotel_bot.workflows import WorkflowManager


def no_model(*args, **kwargs):
    pytest.fail("The companion must never send guest reports to a model")


@contextmanager
def companion(path=":memory:", *, checkin_task=None):
    cfg = Settings(mock=True, voice_enabled=False, llm_api_key="")
    pois = shared_pois()
    if str(path) == ":memory:":
        db = open_fast_memory_db()
    else:
        db = Database(path)
        db.open()
    state = AppState(db, pois=pois, mock=True)
    backend = MockRobotBackend(auto_complete_nav_sec=None)
    robot = RobotService(backend, state, db, pois=pois, nav_poll_interval_sec=0.005,
                         nav_stop_timeout_sec=0.12, nav_stop_poll_sec=0.005, return_dwell_sec=0.01)
    now = [100.0]
    clock = lambda: now[0]
    wf = WorkflowManager(db, robot, state, clock=clock, checkin_task=checkin_task)
    engine = DialogueEngine(fast_channel=FastChannel.from_files(cfg.fast_intents_path, cfg.pois_path),
                            slow_channel=SlowChannel.from_settings(cfg, llm_caller=no_model),
                            asr_corrector=shared_asr_corrector(),
                            robot_service=robot, state=state, db=db, clock=clock)
    engine.checkin = wf
    voice = LinkSoulAdapter(cfg, engine, clock=clock)
    robot.set_tts_observer(voice.notify_external_tts)
    robot.set_tts_done_observer(voice.notify_external_tts_done)
    voice.set_nav_mode_checker(robot.navigation_mode)
    try:
        yield SimpleNamespace(db=db, state=state, robot=robot, wf=wf, backend=backend, now=now,
                              engine=engine, voice=voice, say=lambda text: engine.handle_text("guest", text))
    finally:
        wf.shutdown()
        robot.shutdown()
        db.close()


@pytest.fixture
def env():
    with companion() as resources:
        yield resources


def wait_for(test, timeout=3):
    until = time.monotonic() + timeout
    while not test():
        assert time.monotonic() < until, "Worker did not complete the expected transition"
        time.sleep(0.005)


def moves(env):
    return [c for c in env.backend.commands if c["cmd"] in ("play_action", "play_mcap", "navigate")]


def arrive_at_kiosk(env, *, lang="zh", auto_return=True):
    route = env.robot.goto_poi("self_checkin", lang=lang, auto_return=auto_return, voice_session="guest")
    assert route["ok"]
    env.backend.complete_nav(route["task_id"])
    wait_for(lambda: (env.state.get_active_task() or {}).get("kind") == "checkin"
             and env.wf.list_checkin_sessions()[0]["remaining_sec"] is not None)
    return env.wf.list_checkin_sessions()[0]


def assert_kiosk_return(env, sid, status):
    assert env.db.get_checkin_session(sid)["status"] == status
    assert [c["poi_id"] for c in moves(env)] == ["self_checkin", "welcome_origin"]
    task = env.state.get_active_task()
    assert task["phase"] == "RETURNING_ORIGIN" and task["poi_id"] == "welcome_origin"
    assert len([e for e in env.db.list_events() if e["name"] == "return_started"]) == 1
    env.backend.complete_nav(task["task_id"])
    wait_for(lambda: env.state.get_active_task() is None)
    assert any(e["name"] == "returned_origin" for e in env.db.list_events())
    assert not env.wf.is_kiosk_follow_up("guest", "我拿到房卡了", env.state.motion_revision)
    env.now[0] += 180
    assert not env.wf.check_checkin_timeouts() and len(moves(env)) == 2


@pytest.mark.parametrize("words,seconds", [
    (None, 15), ("等我一下", 60), ("好的", 60), ("可以，等我一下", 60), ("这个怎么操作", 60),
    ("我拿到房卡了", 15), ("房卡在哪里取", 60),
])
def test_verified_arrival_timeout_returns_once_and_is_ready_for_next_guest(env, words, seconds):
    s = arrive_at_kiosk(env)
    assert s["return_on_end"] and s["remaining_sec"] == 15
    if words:
        env.now[0] += 12
        assert env.say(words).reply
    assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == seconds
    env.now[0] += seconds - 0.1
    assert not env.wf.check_checkin_timeouts() and len(moves(env)) == 1
    env.now[0] += 0.1
    for _ in range(3):
        assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == 0
        assert len(moves(env)) == 1
    assert env.wf.check_checkin_timeouts() == [s["session_id"]]
    assert_kiosk_return(env, s["session_id"], "timed_out")
    assert len([c for c in env.backend.commands if c["cmd"] == "play_tts"]) == 1
    assert env.robot.goto_poi("front_desk")["ok"]


@pytest.mark.parametrize("lang,decline", [
    ("zh", "不用了，谢谢"), ("zh", "你先去忙吧"), ("zh", "不用等我了"), ("en", "No thanks"),
    ("en", "You can go now"), ("ja", "もう待たなくていいです"), ("ko", "기다리지 마세요"),
])
@pytest.mark.parametrize("after_pickup", [False, True])
def test_decline_returns_to_welcome_without_elevator_consent(env, lang, decline, after_pickup):
    s = arrive_at_kiosk(env, lang=lang)
    if after_pickup:
        assert env.say("我拿到房卡了").intent == "checkin_elevator_offer"
    reply = env.say(decline)
    assert reply.intent == "checkin_returning" and reply.reply == PROMPTS["returning"][lang]
    assert not reply.tool_calls
    assert_kiosk_return(env, s["session_id"], "completed" if after_pickup else "cancelled")


@pytest.mark.parametrize("words", [
    "停", "停止", "取消", "结束陪护", "别动", "不要返航", "Stop", "Cancel", "Don't move",
    "止まってください", "キャンセル", "멈춰 주세요", "취소",
    "请停在原地", "请先停止返航", "请停一下，谢谢你", "取消返航吧，别动", "暂停一下吧", "结束陪护吧",
    "Please do not go back yet", "Please stop and wait here",
])
def test_stop_is_never_a_decline_or_a_delayed_return(env, words):
    s = arrive_at_kiosk(env)
    reply = env.say(words)
    assert reply.intent == "checkin_end_here"
    assert env.db.get_checkin_session(s["session_id"])["status"] == "cancelled"
    env.now[0] += 300
    env.wf.tick_schedules()
    assert not env.state.get_active_task() and len(moves(env)) == 1


@pytest.mark.parametrize("words", ["停止", "Stop", "Cancel", "やめてください", "취소", "不要移动", "请停下来", "结束陪护吧"])
@pytest.mark.parametrize("source", ["sdk", "muted", "partial", "overlap"])
def test_ambiguous_audio_stop_vetoes_return_even_when_no_reply_is_possible(env, source, words):
    arrive_at_kiosk(env)
    sink = VoiceSink()
    env.now[0] += 2
    env.state.proactive_muted = source == "muted"
    result = env.voice.handle_audio_commit("guest", "stop", words, 8, sink,
                                           final_confirmed=source != "partial", captured_during_tts=source == "overlap")
    if source == "sdk":
        assert result == "replied" and not env.state.get_active_task()
        assert sink.transcripts == ["自助入住陪护"]
    else:
        assert not sink.words and env.state.checkin_waiting
        assert env.wf.list_checkin_sessions()[0]["return_on_end"] is False
    env.state.proactive_muted = False
    env.now[0] += 60
    env.wf.check_checkin_timeouts()
    assert not env.state.get_active_task() and len(moves(env)) == 1


@pytest.mark.parametrize("words", [
    "不要走", "你先别走", "请不要离开", "我还没好，请别走", "你先别走，等我一下",
    "Please don't leave yet", "行かないでください", "가지 마세요",
])
def test_guest_asking_not_to_leave_switches_to_assisted_wait(env, words):
    arrive_at_kiosk(env)
    env.now[0] += 14
    assert env.say(words).intent == "checkin_wait"
    assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == 60
    env.now[0] += 15
    assert not env.wf.check_checkin_timeouts() and len(moves(env)) == 1


@pytest.mark.parametrize("words,expected", [
    ("不要返航，等一下", "wait"), ("你先别动，正在刷脸", "face_verify"),
    ("停止返航，请找前台", "handoff"), ("不用等我，麻烦叫前台", "handoff"),
])
@pytest.mark.parametrize("via_audio", [False, True])
def test_stop_combined_with_wait_face_or_staff_preserves_the_safety_request(env, words, expected, via_audio):
    arrive_at_kiosk(env)
    env.now[0] += 2
    if via_audio:
        sink = VoiceSink()
        assert env.voice.handle_audio_commit("guest", "mixed", words, 8, sink) == "replied"
        assert sink.words == [PROMPTS[expected]["zh"]]
    else:
        assert env.say(words).intent == f"checkin_{expected}"
    if expected == "handoff":
        assert len(env.db.checkin_attention()) == 1
    else:
        assert env.wf.list_checkin_sessions()[0]["return_on_end"] is False
        if expected == "face_verify":
            assert env.state.privacy_session_id
            assert env.say("刷脸结束了").intent == "checkin_take_card"
    env.now[0] += 180
    env.wf.check_checkin_timeouts()
    assert not env.state.get_active_task() and len(moves(env)) == 1


@pytest.mark.parametrize("words", ["办理失败了", "Check-in failed", "チェックインに失敗しました", "체크인에 실패했어요"])
def test_generic_checkin_failure_needs_the_desk_and_never_returns(env, words):
    s = arrive_at_kiosk(env)
    assert env.say(words).intent == "checkin_handoff"
    assert env.db.get_checkin_session(s["session_id"])["help_reason"] == "kiosk"
    env.now[0] += 120
    env.wf.tick_schedules()
    assert len(env.db.checkin_attention()) == 1 and len(moves(env)) == 1


@pytest.mark.parametrize("action", [
    "dashboard_cancel", "motion_pause", "stop", "emergency", "privacy", "privacy_cancel", "handoff", "mute",
    "voice_busy", "no_return_route", "no_return_decline", "silent_speaker", "shutdown",
])
def test_arrival_exceptions_do_not_queue_a_return(env, action, monkeypatch):
    if action == "silent_speaker":
        monkeypatch.setattr(env.backend, "play_tts", lambda *a, **kw: {"ok": True, "status": "STARTED"})
    s = arrive_at_kiosk(env, auto_return=not action.startswith("no_return"))
    sid = s["session_id"]
    if action == "dashboard_cancel":
        assert env.wf.cancel_checkin(sid, version=s["version"])["ok"]
    elif action == "motion_pause":
        env.state.set_motion_paused(True)
        env.state.set_motion_paused(False)
    elif action == "stop":
        env.robot.cancel_nav(return_origin=False)
    elif action == "emergency":
        assert env.say("有人晕倒了").intent == "emergency"
    elif action.startswith("privacy"):
        assert env.say("正在刷脸").intent == "checkin_face_verify"
        if action == "privacy_cancel":
            assert env.say("你先去忙吧").intent == "checkin_privacy_closed"
    elif action == "handoff":
        assert env.say("联系前台").intent == "checkin_handoff"
    elif action == "mute":
        env.state.proactive_muted = True
    elif action == "voice_busy":
        env.robot.set_voice_busy_checker(lambda: True)
    elif action == "shutdown":
        env.wf.shutdown()
    elif action == "no_return_decline":
        assert env.say("不用等我了").intent == "checkin_completed"
    else:
        assert not s["return_on_end"]
    env.now[0] += 120
    env.wf.check_checkin_timeouts()
    if action.startswith("privacy"):
        assert env.state.privacy_session_id == sid
        assert env.wf.release_privacy(sid, env.db.get_checkin_session(sid)["version"])["ok"]
    env.state.proactive_muted = False
    env.robot.set_voice_busy_checker(None)
    env.now[0] += 120
    assert not env.wf.check_checkin_timeouts()
    assert not env.state.get_active_task() and len(moves(env)) == 1


@pytest.mark.parametrize("fault", [
    {"charging": True}, {"estop": True}, {"pose": {"floor": "2F"}}, {"localization_ok": False}, {"battery_pct": 10},
    {"stationary": False}, {"motion_free": False}, {"cached": True}, {"velocity_sample_ms": 1},
    {"error": "SENSOR_FAULT"}, {"online": False},
    {"clearance": 1.99}, {"clearance": float("nan")}, {"health": "busy"}, {"health": "error"},
])
@pytest.mark.parametrize("trigger", ["timeout", "decline"])
def test_kiosk_return_fault_is_visible_and_never_retried(env, monkeypatch, fault, trigger):
    s = arrive_at_kiosk(env)
    with monkeypatch.context() as patch:
        if "clearance" in fault:
            patch.setattr(env.backend, "mock_min_obstacle_m", fault["clearance"])
        elif "health" in fault:
            health = env.backend.health

            def failed_health():
                if fault["health"] == "error":
                    raise OSError("simulated health failure")
                return {**health(), "active_action_cmd_id": "pending"}

            patch.setattr(env.backend, "health", failed_health)
        else:
            for k, v in fault.items():
                patch.setitem(env.backend.mock_telemetry, k, v)
        if trigger == "timeout":
            env.now[0] += 15
            assert env.wf.check_checkin_timeouts() == [s["session_id"]]
        else:
            assert env.say("不用了").intent == "checkin_completed"
    assert not env.state.get_active_task() and len(moves(env)) == 1
    assert len([e for e in env.db.list_events() if e["name"] == "return_blocked"]) == 1
    assert any(a["code"] == "NAV_RETURN_DENIED" for a in env.db.list_alerts())
    env.now[0] += 300
    env.wf.tick_schedules()
    assert len(moves(env)) == 1


@pytest.mark.parametrize("action", ["face", "help", "cancel", "stop", "pause", "other_task", "shutdown"])
@pytest.mark.parametrize("trigger", ["timeout", "decline"])
def test_concurrent_safety_turn_during_return_preflight_wins(env, monkeypatch, action, trigger):
    s = arrive_at_kiosk(env)
    entered, finish = threading.Event(), threading.Event()
    original = env.robot.check_kiosk_return

    def delayed(owner):
        original(owner)
        entered.set()
        assert finish.wait(4)

    monkeypatch.setattr(env.robot, "check_kiosk_return", delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        if trigger == "timeout":
            env.now[0] += 15
            reply = pool.submit(env.wf.check_checkin_timeouts)
        else:
            reply = pool.submit(env.say, "你先去忙吧")
        try:
            assert entered.wait(2)
            assert len(moves(env)) == 1 and env.state.checkin_waiting
            if action == "face":
                env.say("我正在刷脸")
                assert env.state.privacy_session_id == s["session_id"]
            elif action == "help":
                assert env.say("请联系前台").intent == "checkin_handoff"
                assert len(env.db.checkin_attention()) == 1
            elif action == "stop":
                env.robot.cancel_nav(return_origin=False)
            elif action == "pause":
                env.state.set_motion_paused(True)
                env.state.set_motion_paused(False)
            elif action == "shutdown":
                env.wf.shutdown()
            else:
                assert env.wf.cancel_checkin(s["session_id"], version=s["version"])["ok"]
                if action == "other_task":
                    assert env.robot.goto_poi("front_desk")["ok"]
        finally:
            finish.set()
        reply.result(timeout=2)
    env.now[0] += 120
    env.wf.check_checkin_timeouts()
    assert [c["poi_id"] for c in moves(env)] == ["self_checkin"] + (["front_desk"] if action == "other_task" else [])


@pytest.mark.parametrize("trigger", ["timeout", "decline"])
def test_concurrent_identical_end_requests_issue_one_return(env, trigger):
    s = arrive_at_kiosk(env)
    task, revision = env.state.get_active_task(), env.state.motion_revision
    gate = threading.Barrier(12, timeout=5)
    if trigger == "timeout":
        env.now[0] += 15

    def attempt(_):
        gate.wait()
        if trigger == "timeout":
            return bool(env.wf.check_checkin_timeouts())
        result = env.wf.checkin_voice(task, "guest", "不用了", "zh", revision=revision)
        return result.get("return_started", False)

    with ThreadPoolExecutor(max_workers=12) as pool:
        assert sum(pool.map(attempt, range(12))) == 1
    assert_kiosk_return(env, s["session_id"], "timed_out" if trigger == "timeout" else "cancelled")


@pytest.mark.parametrize("words,expected", [
    ("等我一下", "wait"), ("正在刷脸", "face_verify"), ("办理失败了", "handoff"),
    ("请讲解一下", "scan_id"), ("好的", "wait"), ("我已经拿到房卡了", "elevator_offer"), ("机器出卡了", "take_card"),
])
def test_speech_captured_before_return_survives_recognition_across_deadline(env, words, expected):
    s = arrive_at_kiosk(env)
    env.robot.set_voice_busy_checker(env.voice.is_voice_busy)
    sink = VoiceSink()
    checks = []

    def finish(final_chunk):
        env.now[0] += 1
        checks.append((env.voice.is_voice_busy(), env.wf.check_checkin_timeouts(), env.state.checkin_waiting))
        return words, 25.0, 640

    speech = SimpleNamespace(final_confirmed=True, total_bytes=640, start=lambda: None,
                             append=lambda buf: None, finish=finish, abort=lambda: None)
    cb = env.voice._build_audio_callback(None, SimpleNamespace(create_session=lambda sample_rate: speech))
    env.backend.mock_min_obstacle_m = 0.4  # The guest is still beside the robot.
    env.now[0] += 14.8
    cb.on_request("guest", "edge", 0, bytes(640), None, sink)
    env.now[0] += 0.3
    assert env.voice.is_voice_busy()
    assert not env.wf.check_checkin_timeouts() and env.state.checkin_waiting
    cb.on_request("guest", "edge", 2, b"", None, sink)
    assert checks == [(True, [], True)]
    assert sink.words == [PROMPTS[expected]["zh"]] and len(moves(env)) == 1
    assert not env.voice._finishing_checkin_audio
    if expected == "handoff":
        assert len(env.db.checkin_attention()) == 1
    else:
        seconds = 15 if expected in ("elevator_offer", "take_card") else 60
        assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == seconds
        assert bool(env.state.privacy_session_id) == (expected == "face_verify")
        assert env.state.get_active_task()["session_id"] == s["session_id"]


def test_stalled_capture_ends_in_place_without_replaying_the_old_command(env):
    sid = arrive_at_kiosk(env)["session_id"]
    env.robot.set_voice_busy_checker(env.voice.is_voice_busy)
    sink = VoiceSink()
    speech = SimpleNamespace(final_confirmed=True, total_bytes=640, start=lambda: None, append=lambda buf: None,
                             finish=lambda final_chunk: ("你先去忙吧", 25.0, 640), abort=lambda: None)
    cb = env.voice._build_audio_callback(None, SimpleNamespace(create_session=lambda sample_rate: speech))
    env.now[0] += 14
    cb.on_request("guest", "slow", 0, bytes(640), None, sink)
    env.now[0] += 5.9
    assert not env.wf.check_checkin_timeouts() and env.state.checkin_waiting
    env.now[0] += 0.1
    assert env.wf.check_checkin_timeouts() == [sid]
    cb.on_request("guest", "slow", 2, b"", None, sink)
    assert not sink.words and not env.state.get_active_task() and len(moves(env)) == 1
    assert not env.voice.is_voice_busy()


@pytest.mark.parametrize("words", ["好", "带我去电梯口", "不用等我了"])
def test_late_final_audio_never_authorizes_motion(env, words):
    arrive_at_kiosk(env)
    env.say("我拿到房卡了")
    env.now[0] += 14.9
    captured = env.now[0]
    env.now[0] += 0.2
    env.engine.handle_text("guest", words, captured_at=captured)
    assert len(moves(env)) == 1
    assert not env.state.get_active_task()


@pytest.mark.parametrize("outcome", [
    "success", "wrong_trace", "refused", "aborted", "failed", "missing", "cached", "conflicting", "missing_ok",
])
def test_return_requires_confirmed_arrival_playback_for_its_own_trace(env, monkeypatch, outcome):
    def start(*args, **kwargs):
        return {**({} if outcome == "missing_ok" else {"ok": True}), "accepted": outcome != "refused", "status": "STARTED",
                "trace_id": "" if outcome == "missing" else "this-greeting"}

    def poll(trace):
        return {"ok": outcome != "failed", "trace_id": "older" if outcome == "wrong_trace" else trace,
                "cached": outcome == "cached", **({"status": "FAILED"} if outcome == "conflicting" else {}),
                "tts_status": "ABORTED" if outcome == "aborted" else "FINISHED"}

    monkeypatch.setattr(env.backend, "play_tts", start)
    monkeypatch.setattr(env.backend, "aimdk_tts_status", poll)
    s = arrive_at_kiosk(env)
    assert s["return_on_end"] == (outcome == "success")
    assert s["prompt_unconfirmed"] == (outcome != "success")
    env.now[0] += 15
    assert env.wf.check_checkin_timeouts() == [s["session_id"]]
    assert len(moves(env)) == (2 if outcome == "success" else 1)


@pytest.mark.parametrize("fault", [
    {"trace_id": ""}, {"accepted": 1}, {"ok": "true"}, {"cached": True}, {"skipped": True},
    {"tts_status": "FAILED"}, {"tts_status": "PLAYING"}, {"error": "AUDIO_FAULT"},
])
def test_inconsistent_synchronous_audio_does_not_grant_automatic_return(env, monkeypatch, fault):
    receipt = {"ok": True, "status": "FINISHED", "trace_id": "greeting", **fault}
    monkeypatch.setattr(env.backend, "play_tts", lambda *a, **k: receipt)
    s = arrive_at_kiosk(env)
    assert s["prompt_unconfirmed"] and not s["return_on_end"]
    assert env.say("好的").intent == "checkin_wait"
    current = env.wf.list_checkin_sessions()[0]
    assert current["prompt_unconfirmed"] and not current["return_on_end"]
    env.now[0] += 60
    assert env.wf.check_checkin_timeouts() == [s["session_id"]] and len(moves(env)) == 1


@pytest.mark.parametrize("late_ok", [True, False])
def test_interrupted_opening_cannot_grant_a_newer_turn_permission_to_return(env, monkeypatch, late_ok):
    entered, release = threading.Event(), threading.Event()

    def delayed(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return {"ok": late_ok, "status": "FINISHED", "trace_id": "superseded"}

    monkeypatch.setattr(env.backend, "play_tts", delayed)
    assert env.robot.goto_poi("self_checkin", auto_return=True, voice_session="guest")["ok"]
    env.backend.complete_nav()
    assert entered.wait(2)
    with ThreadPoolExecutor(max_workers=1) as pool:
        reply = pool.submit(env.say, "等一下")
        try:
            wait_for(lambda: env.state.get_active_task()["checkin_version"] == 2)
        finally:
            release.set()
        assert reply.result(timeout=2).intent == "checkin_wait"
    current = env.wf.list_checkin_sessions()[0]
    assert current["prompt_unconfirmed"] and not current["return_on_end"]
    env.now[0] += 60
    assert env.wf.check_checkin_timeouts() and len(moves(env)) == 1


@pytest.mark.parametrize("change", [
    {"active_pnc_task_id": 802}, {"active_action_cmd_id": "someone-else"}, {"pnc_pending": True},
    {"allow_motion": False}, {"estop_latched": True}, {"error": "SENSOR_FAULT"}, {"cached": True},
])
def test_unexpected_busy_controller_is_never_cancelled_to_make_room_for_a_return(env, monkeypatch, change):
    arrive_at_kiosk(env)
    health = env.backend.health
    reads = []

    def changed():
        reads.append(1)
        return {**health(), **(change if len(reads) >= 3 else {})}

    monkeypatch.setattr(env.backend, "health", changed)
    env.now[0] += 15
    assert env.wf.check_checkin_timeouts() and len(reads) >= 3
    assert not env.state.get_active_task() and len(moves(env)) == 1
    assert not any(c["cmd"] == "cancel_nav" for c in env.backend.commands)
    assert any(e["name"] == "return_blocked" for e in env.db.list_events())


@pytest.mark.parametrize("change", [
    {"min_obstacle_m": 1.999}, {"age_ms": 501}, {"age_ms": -1}, {"sample_count": 0},
    {"cached": True}, {"ok": False}, {"clearance_ok": False}, {"age_ms": None},
])
def test_clearance_lost_just_before_submission_vetoes_an_already_prechecked_return(env, monkeypatch, change):
    arrive_at_kiosk(env)
    calls = []
    original = env.backend.clearance

    def clearance(distance):
        calls.append(distance)
        return {**original(distance), **(change if len(calls) > 1 else {})}

    monkeypatch.setattr(env.backend, "clearance", clearance)
    env.now[0] += 15
    assert env.wf.check_checkin_timeouts()
    assert calls == [2.0, 2.0] and len(moves(env)) == 1
    assert not env.state.get_active_task() and not env.wf.check_checkin_timeouts()
    assert any(e["name"] == "return_blocked" for e in env.db.list_events())


@pytest.mark.parametrize("point", ["scheduler", "preflight", "screen", "navigation", "before_send", "new_speech"])
def test_slow_or_superseded_automatic_return_expires_in_place(env, monkeypatch, point):
    s = arrive_at_kiosk(env)
    original_check, original_clear = env.robot.check_kiosk_return, env.robot.clear_head_screen_source
    health = env.backend.health
    checks, reads = [], []

    def delayed_check(owner, **kwargs):
        original_check(owner, **kwargs)
        checks.append(owner)
        if (point == "preflight" and len(checks) == 1) or (point == "navigation" and len(checks) == 2):
            env.now[0] += 5

    def delayed_clear(source):
        if source == "checkin":
            if point == "screen":
                env.now[0] += 5
            if point == "new_speech":
                env.robot.set_voice_busy_checker(lambda: True)
        return original_clear(source)

    def delayed_health():
        reads.append(1)
        if point == "before_send" and len(reads) == 3:
            env.now[0] += 5
        return health()

    monkeypatch.setattr(env.robot, "check_kiosk_return", delayed_check)
    monkeypatch.setattr(env.robot, "clear_head_screen_source", delayed_clear)
    monkeypatch.setattr(env.backend, "health", delayed_health)
    env.now[0] += 20 if point == "scheduler" else 15
    assert env.wf.check_checkin_timeouts() == [s["session_id"]]
    assert not env.state.get_active_task() and len(moves(env)) == 1
    assert len([e for e in env.db.list_events() if e["name"] == "return_blocked"]) == 1
    env.robot.set_voice_busy_checker(None)
    assert not env.wf.check_checkin_timeouts() and len(moves(env)) == 1


def test_decline_is_not_a_permanent_permission_to_return_after_a_slow_check(env, monkeypatch):
    arrive_at_kiosk(env)
    original = env.robot.check_kiosk_return

    def slow(owner):
        original(owner)
        env.now[0] += 5.1

    monkeypatch.setattr(env.robot, "check_kiosk_return", slow)
    assert env.say("不用等我了").intent == "checkin_completed"
    assert not env.state.get_active_task() and len(moves(env)) == 1
    env.now[0] += 120
    assert not env.wf.check_checkin_timeouts() and len(moves(env)) == 1


@pytest.mark.parametrize("point", ["write", "release", "dispatch", "new_owner", "map"])
def test_return_is_revoked_by_a_brake_or_a_newer_owner_at_commit(env, monkeypatch, point):
    arrive_at_kiosk(env)
    save, publish, goto = env.db.upsert_checkin_session, env.state.publish_event, env.robot.goto_poi
    interrupted = threading.Event()

    def changed_save(**kwargs):
        if point == "write" and kwargs["status"] == "timed_out":
            interrupted.set()
            env.robot.cancel_nav(return_origin=False)
        return save(**kwargs)

    def changed_event(cat, name, payload=None):
        if point == "release" and name == "active_task_changed" and payload.get("active_task") is None:
            interrupted.set()
            env.state.invalidate_motion_requests()
        return publish(cat, name, payload)

    def changed_dispatch(poi, **kwargs):
        if point in ("dispatch", "new_owner", "map"):
            interrupted.set()
            if point == "dispatch":
                env.robot.cancel_nav(return_origin=False)
            elif point == "new_owner":
                assert goto("front_desk")["ok"]
            else:
                return {"ok": False, "error": "MAP_CHANGED"}
        return goto(poi, **kwargs)

    monkeypatch.setattr(env.db, "upsert_checkin_session", changed_save)
    monkeypatch.setattr(env.state, "publish_event", changed_event)
    monkeypatch.setattr(env.robot, "goto_poi", changed_dispatch)
    env.now[0] += 15
    assert env.wf.check_checkin_timeouts() and interrupted.is_set()
    assert [c["poi_id"] for c in moves(env)] == ["self_checkin"] + (["front_desk"] if point == "new_owner" else [])
    assert not env.wf.check_checkin_timeouts()


def test_failure_saving_terminal_visit_cannot_replay_the_departure(env, monkeypatch):
    s = arrive_at_kiosk(env)
    original = env.db.upsert_checkin_session

    def fail(**kwargs):
        if kwargs["status"] == "timed_out":
            raise sqlite3.OperationalError("simulated storage failure")
        return original(**kwargs)

    env.now[0] += 15
    with monkeypatch.context() as patch:
        patch.setattr(env.db, "upsert_checkin_session", fail)
        with pytest.raises(sqlite3.OperationalError):
            env.wf.check_checkin_timeouts()
    assert env.wf.check_checkin_timeouts() == [s["session_id"]]
    assert len(moves(env)) == 1 and not env.state.get_active_task()


@pytest.mark.parametrize("stored,expected", [
    (("quick", 30, 90, 1), ("quick", 15, 60, 2)),
    (("quick", 30, 90, 2), ("quick", 30, 90, 2)),
    (("assisted", 23, 75, 7), ("assisted", 23, 75, 7)),
])
def test_legacy_checkin_settings_upgrade_once_preserves_all_edits(tmp_path, stored, expected):
    path = tmp_path / "previous-version.db"
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("""CREATE TABLE checkin_settings (
            id INTEGER PRIMARY KEY CHECK(id=1), default_mode TEXT NOT NULL,
            quick_sec INTEGER NOT NULL CHECK (quick_sec BETWEEN 20 AND 60),
            assisted_sec INTEGER NOT NULL CHECK (assisted_sec BETWEEN 45 AND 120 AND assisted_sec > quick_sec),
            revision INTEGER NOT NULL)""")
        conn.execute("INSERT INTO checkin_settings VALUES (1,?,?,?,?)", stored)
    conn.close()
    for _ in range(2):
        with companion(path) as e:
            assert tuple(e.db.checkin_settings().values()) == expected
    with companion(path) as e:
        assert e.wf.update_checkin_settings(default_mode="quick", quick_sec=15, assisted_sec=60,
                                            revision=expected[-1])["ok"]
        assert e.wf.start_checkin()["session"]["idle_sec"] == 15


def test_quick_default_is_quiet_and_competing_work_cannot_interrupt_even_before_face_scan(env):
    result = env.wf.start_checkin()
    s = result["session"]
    assert (s["mode"], s["remaining_sec"], s["idle_sec"]) == ("quick", 15, 15)
    assert env.state.checkin_waiting and not env.state.privacy_session_id
    owner = env.state.get_active_task()["owner_id"]
    assert not env.state.acquire_task({"kind": "program"}, TaskPriority.PROGRAM, owner_id=owner)[0]
    assert not env.state.preempt_all(TaskPriority.PROGRAM, "test")
    assert env.wf.start_program("prog_lobby_solo_dance", static_mode=True)["error"] == "TASK_BUSY"
    assert env.robot.goto_poi("welcome_origin", priority=TaskPriority.PROGRAM)["error"] == "TASK_BUSY"
    assert env.robot.goto_pose(0.5, 0.5, label="测试点")["error"] == "TASK_BUSY"
    assert env.robot.perform_gesture("wave_hands", owner_id=owner)["error"] == "TASK_BUSY"
    assert env.robot.play_arrival_mcap("point.mcap")["error"] == "TASK_BUSY"
    env.now[0] += 14.9
    assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == 1
    assert env.state.checkin_waiting
    env.now[0] += 0.1
    assert env.wf.check_checkin_timeouts() == [s["session_id"]]
    assert not env.state.checkin_waiting and not env.state.get_active_task() and not env.state.privacy_session_id
    assert [r["text"] for r in env.backend.commands if r["cmd"] == "play_tts"] == [result["prompt"]]
    assert not moves(env)


def test_slow_arrival_speech_does_not_consume_interaction_window(env, monkeypatch):
    def play(*args, **kwargs):
        env.now[0] += 18
        current = env.wf.list_checkin_sessions()[0]
        assert current["remaining_sec"] is None
        change = env.wf.assist_checkin(current["session_id"], version=1, command="stay", confirmed=False)
        assert change["error"] == "PROMPT_IN_PROGRESS"
        return {"ok": True, "status": "FINISHED"}

    monkeypatch.setattr(env.robot, "play_checkin_prompt", play)
    started = env.wf.start_checkin()
    assert started["spoken"] and started["session"]["remaining_sec"] == 15
    env.now[0] += 14
    assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == 1
    env.say("旁边有点吵")
    assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == 1
    env.now[0] += 1
    assert env.wf.check_checkin_timeouts() and not moves(env)


@pytest.mark.parametrize("mode,delay,remaining", [
    ("quick", 30, 15), ("quick", 31, 14), ("quick", 45, 0), ("assisted", 57, 33), ("assisted", 91, 0),
])
def test_late_audio_receipt_cannot_push_back_the_hard_wait_deadline(env, monkeypatch, mode, delay, remaining):
    def delayed(*args, **kwargs):
        # The scheduler may still be busy when a delayed local RPC returns.
        env.now[0] += delay
        return {"ok": True, "status": "FINISHED"}

    monkeypatch.setattr(env.robot, "play_checkin_prompt", delayed)
    result = env.wf.start_checkin(mode=mode)
    if remaining:
        assert result["ok"] and result["session"]["remaining_sec"] == remaining
        env.now[0] += remaining
        assert env.wf.check_checkin_timeouts() == [result["session"]["session_id"]]
    else:
        assert not result["ok"] and result["error"] == "SESSION_NOT_ACTIVE"
    assert not env.state.get_active_task() and not moves(env)
    assert env.db.list_checkin_sessions()[0]["status"] == "timed_out"


def test_late_audio_after_scheduler_expiry_cannot_report_a_live_session(env, monkeypatch):
    entered, finish = threading.Event(), threading.Event()

    def delayed(*args, **kwargs):
        entered.set()
        assert finish.wait(3)
        return {"ok": True, "status": "FINISHED"}

    monkeypatch.setattr(env.robot, "play_checkin_prompt", delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        opening = pool.submit(env.wf.start_checkin)
        try:
            assert entered.wait(2)
            sid = env.state.get_active_task()["session_id"]
            env.now[0] += 60
            timeout = pool.submit(env.wf.check_checkin_timeouts)
            wait_for(lambda: not env.state.get_active_task())
        finally:
            finish.set()
        assert timeout.result(timeout=2) == [sid]
        result = opening.result(timeout=2)
        assert not result["ok"] and result["error"] == "SESSION_CHANGED"
        assert "session" not in result
    assert env.db.get_checkin_session(sid)["status"] == "timed_out" and not moves(env)


def test_late_audio_at_privacy_deadline_releases_only_the_ordinary_task(env, monkeypatch):
    sid = env.wf.start_checkin()["session"]["session_id"]

    def delayed(*args, **kwargs):
        env.now[0] += 120
        return {"ok": True, "status": "FINISHED"}

    monkeypatch.setattr(env.robot, "play_checkin_prompt", delayed)
    result = env.wf.assist_checkin(sid, version=1, command="face_start", confirmed=False)
    assert result["error"] == "SESSION_NOT_ACTIVE"
    assert env.db.get_checkin_session(sid)["status"] == "timed_out"
    assert not env.state.get_active_task() and env.state.privacy_session_id == sid
    assert not env.robot.goto_poi("elevator")["ok"] and not moves(env)


@pytest.mark.parametrize("lang,reminder", [
    ("zh", "刷脸前"), ("en", "before the face check"), ("ja", "顔認証の前"), ("ko", "얼굴 인증 전에"),
])
def test_manual_greeting_also_asks_for_notice_before_verification(env, lang, reminder):
    result = env.wf.start_checkin(lang=lang)
    assert result["prompt_key"] == "manual_start" and reminder in result["prompt"]
    assert not env.state.privacy_session_id and not moves(env)


@pytest.mark.parametrize("words", [
    "你先去忙吧", "不用等我了", "不用陪我了，谢谢", "不用讲解了", "You can go now",
    "Please don't wait for me", "もう待たなくていいです", "기다리지 마세요",
    "我自己去找前台", "I'll call the front desk myself", "自分でフロントに行きます", "직접 프런트에 갈게요",
])
def test_self_service_ends_immediately_without_waiting_or_returning(env, words):
    s = env.wf.start_checkin()["session"]
    env.now[0] += 1
    assert env.say(words).intent == "checkin_completed"
    assert env.db.get_checkin_session(s["session_id"])["status"] == "cancelled"
    assert not env.state.get_active_task() and not moves(env)
    assert not env.db.checkin_attention()
    assert not env.wf.is_kiosk_follow_up("guest", "拿到房卡了", env.state.motion_revision)


@pytest.mark.parametrize("words", [
    "请不要帮我找前台", "旁边有点吵", "不用找工作人员", "I don’t need the front desk",
    "フロントを呼ばないでください", "직원을 부르지 마세요",
])
def test_background_speech_and_declined_staff_do_not_consume_more_time(env, words):
    s = env.wf.start_checkin()["session"]
    env.now[0] += 13
    assert not env.say(words).reply
    current = env.wf.list_checkin_sessions()[0]
    assert (current["mode"], current["version"], current["remaining_sec"]) == ("quick", s["version"], 2)
    env.now[0] += 2
    assert env.wf.check_checkin_timeouts() == [s["session_id"]]
    assert not env.db.list_alerts() and not moves(env)


def test_quick_id_placement_is_not_a_report_of_a_face_check(env):
    env.wf.start_checkin()
    assert env.say("身份证放好了").reply == PROMPTS["id_placed"]["zh"]
    assert env.say("再说一遍").reply == PROMPTS["id_placed"]["zh"]
    assert not env.state.privacy_session_id and env.state.checkin_waiting
    assert env.wf.list_checkin_sessions()[0]["mode"] == "quick"
    assert env.say("现在要刷脸了").intent == "checkin_face_verify"
    assert env.state.privacy_session_id and not moves(env)
    env.now[0] += 90
    assert env.wf.check_checkin_timeouts() == [env.state.privacy_session_id]
    assert not env.state.get_active_task() and env.state.privacy_session_id


@pytest.mark.parametrize("mode,ask_for_time,expected", [
    ("quick", False, 15), ("quick", True, 60), ("assisted", False, 60),
])
def test_a_face_hold_does_not_permanently_extend_a_quick_visit(env, mode, ask_for_time, expected):
    env.wf.start_checkin(mode=mode)
    assert env.say("准备刷脸了").intent == "checkin_face_verify"
    env.now[0] += 33
    assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == 27
    if ask_for_time:
        env.say("请等一下")
    assert env.say("刷脸结束了").intent == "checkin_take_card"
    assert not env.state.privacy_session_id
    assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == expected
    assert env.say("我拿到房卡了").intent == "checkin_elevator_offer"
    assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == 15
    assert not moves(env)


def test_a_guest_request_to_wait_at_the_elevator_offer_survives_an_unclear_reply(env):
    env.wf.start_checkin()
    env.say("我拿到房卡了")
    env.say("请等一下")
    env.now[0] += 40
    assert env.say("好的").intent == "checkin_offer_again"
    assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == 20
    assert not moves(env)


def test_dashboard_mode_changes_never_imply_a_voice_receipt(env):
    env.state.proactive_muted = True
    s = env.wf.start_checkin()["session"]
    original = env.wf.list_checkin_sessions()[0]
    assert original["prompt_unconfirmed"]
    before = list(env.backend.commands)
    for version, action, seconds in ((1, "stay", 60), (2, "quick", 15)):
        r = env.wf.assist_checkin(s["session_id"], version=version, command=action, confirmed=False)
        assert r["session"]["remaining_sec"] == seconds
        current = env.wf.list_checkin_sessions()[0]
        assert current["prompt"] == original["prompt"] and current["prompt_unconfirmed"]
    assert env.backend.commands == before


@pytest.mark.parametrize("fault", ["moving", "active_action", "cached"])
def test_manual_start_cannot_announce_a_stationary_wait_without_evidence(env, monkeypatch, fault):
    if fault == "moving":
        env.backend.mock_telemetry["stationary"] = False
    else:
        health = env.backend.health
        patch = {"active_action_cmd_id": 7} if fault == "active_action" else {"cached": True}
        monkeypatch.setattr(env.backend, "health", lambda: {**health(), **patch})
    assert env.wf.start_checkin()["error"] == "STOP_UNCONFIRMED"
    assert env.state.motion_paused and not env.state.get_active_task()
    assert any(a["code"] == "CHECKIN_STOP_UNCONFIRMED" for a in env.db.list_alerts())
    assert not env.db.list_checkin_sessions() and not moves(env)
    assert not any(c["cmd"] == "play_tts" for c in env.backend.commands)


@pytest.mark.parametrize("lang,how,placement,card,wait", [
    ("zh", "这个怎么操作？", "身份证放哪儿？", "房卡在哪里取？", "请多等一会儿"),
    ("en", "How do I use this?", "Where should I put my ID?", "Where do I collect my key?", "Please wait here"),
    ("ja", "使い方を教えて", "身分証はどこに置きますか？", "カードキーはどこですか？", "ここで待ってください"),
    ("ko", "어떻게 써요?", "신분증은 어디에 놓아요?", "카드는 어디에 있어요?", "여기서 기다려 주세요"),
])
def test_contextual_help_replaces_mandatory_step_reports(env, lang, how, placement, card, wait):
    env.wf.start_checkin(lang=lang)
    env.now[0] += 12
    assert env.say(wait).reply == PROMPTS["wait"][lang]
    assert env.wf.list_checkin_sessions()[0]["remaining_sec"] == 60
    env.now[0] += 58
    assert env.say(how).reply == PROMPTS["scan_id"][lang]
    assert env.say(placement).reply == PROMPTS["scan_id"][lang]
    assert env.say(card).reply == PROMPTS["take_card"][lang]
    assert env.wf.list_checkin_sessions()[0]["mode"] == "assisted"
    assert not env.state.privacy_session_id and not moves(env)


@pytest.mark.parametrize("phrase", ["支付失败了", "我付不了押金", "My payment failed", "支払いができません", "결제가 안 돼요"])
def test_payment_difficulties_need_staff_and_do_not_claim_a_transaction(env, phrase):
    env.wf.start_checkin()
    assert env.say(phrase).intent == "checkin_handoff"
    assert env.db.list_checkin_sessions()[0]["help_reason"] == "payment"
    assert len(env.db.checkin_attention()) == 1 and not moves(env)


def test_help_status_is_only_spoken_once_if_still_at_original_idle_kiosk(env):
    env.wf.start_checkin()
    env.say("找前台")
    env.now[0] += 59
    env.wf.tick_schedules()
    assert not any(c.get("text") == PROMPTS["unclaimed"]["zh"] for c in env.backend.commands)
    env.now[0] += 1
    env.wf.tick_schedules()
    env.wf.tick_schedules()
    assert sum(c.get("text") == PROMPTS["unclaimed"]["zh"] for c in env.backend.commands) == 1
    assert not moves(env)


@pytest.mark.parametrize("change", ["muted", "different_task", "privacy", "pause", "accepted", "closed",
                                    "voice_busy", "new_question"])
def test_status_speech_cannot_leak_into_the_next_task_or_override_mute(env, change):
    env.wf.start_checkin()
    if change == "privacy":
        env.say("正在刷脸")
    env.say("找前台")
    sid = env.db.list_checkin_sessions()[0]["session_id"]
    if change in ("accepted", "closed"):
        task = env.db.list_pms_tasks("embedded_sqlite", origin="checkin")[0]
        env.db.sync_checkin_task(sid, {**task, "status": "in_progress" if change == "accepted" else "completed"})
    if change == "muted":
        env.state.proactive_muted = True
    if change == "pause":
        env.state.set_motion_paused(True)
    if change == "different_task":
        env.wf.start_checkin()
    if change == "voice_busy":
        env.robot.set_voice_busy_checker(lambda: True)
    if change == "new_question":
        assert env.say("早餐几点开始").reply
    env.now[0] += 60
    env.wf.tick_schedules()
    env.wf.tick_schedules()
    assert not any(c.get("text") == PROMPTS["unclaimed"]["zh"] for c in env.backend.commands)
    assert sum(c.get("text") == PROMPTS["staff_accepted"]["zh"] for c in env.backend.commands) == int(change == "accepted")
    assert not moves(env)


def test_silent_completion_can_request_service_without_holding_a_task_or_reviving_old_consent(env):
    started = env.wf.start_checkin(voice_session="guest")["session"]
    env.now[0] += 15
    assert env.wf.check_checkin_timeouts()
    rev = env.state.motion_revision
    assert not env.wf.is_kiosk_follow_up("guest", "好的", rev)
    assert not env.wf.is_kiosk_follow_up("guest", "带我去电梯口", rev)
    assert not env.wf.is_kiosk_follow_up("stranger", "拿到房卡了", rev)
    assert env.wf.follow_up_task("guest", "拿到房卡了", "zh", rev, env.now[0] - 1, None) is None
    env.now[0] += 150
    assert not env.state.get_active_task()
    sink = VoiceSink()
    assert env.voice.handle_audio_commit("guest", "later", "房卡已经取走了", 10, sink) == "replied"
    assert sink.transcripts == ["自助入住陪护"]
    assert sink.words == [PROMPTS["elevator_offer"]["zh"]]
    assert env.state.get_active_task()["session_id"] != started["session_id"]
    assert env.db.get_checkin_session(started["session_id"])["status"] == "timed_out"
    assert not moves(env)
    assert env.say("请带我去电梯口").intent == "guide" and len(moves(env)) == 1


@pytest.mark.parametrize("tick", [True, False])
@pytest.mark.parametrize("words,intent", [
    ("我拿到房卡了", "checkin_elevator_offer"), ("How do I use this kiosk?", "checkin_scan_id"),
    ("身份证已经放好了", "checkin_id_placed"),
    ("身分証はどこに置きますか？", "checkin_scan_id"), ("객실 키는 어디에 있어요?", "checkin_take_card"),
])
def test_explicit_kiosk_report_at_timeout_opens_a_new_session_regardless_of_scheduler(env, tick, words, intent):
    old = env.wf.start_checkin(voice_session="guest")["session"]
    env.now[0] += 15.2
    if tick:
        assert env.wf.check_checkin_timeouts()
    assert env.engine.handle_text("guest", words, captured_at=env.now[0]).intent == intent
    assert env.db.get_checkin_session(old["session_id"])["status"] == "timed_out"
    latest = env.state.get_active_task()
    assert latest["session_id"] != old["session_id"] and latest["checkin_version"] == 2
    assert env.db.list_dialogue_turns()[0]["session_id"] == latest["session_id"]
    assert len([c for c in env.backend.commands if c["cmd"] == "play_tts"]) == 1
    assert not moves(env)


@pytest.mark.parametrize("words", [
    "怎么用洗衣机", "怎么操作", "我自己去找前台", "请带我去找前台", "他说找前台", "如果拿到房卡怎么办",
    "可以帮我吗", "陪我一会儿", "Wait here", "How do I use the gym?", "Can you help me?",
    "My friend says the kiosk is broken", "使い方を教えて", "ここで待ってください", "어떻게 써요?", "도와 주세요",
    "Where is the camera?", "好", "去电梯", "刷脸结束了", "早餐付款失败", "I can't find my restaurant reservation",
])
def test_idle_context_cannot_hijack_unrelated_turns_or_motion_requests(env, words):
    env.wf.start_checkin()
    env.now[0] += 30
    env.wf.check_checkin_timeouts()
    assert not env.wf.is_kiosk_follow_up("guest", words, env.state.motion_revision)
    assert not env.state.get_active_task() and not moves(env)


@pytest.mark.parametrize("words", ["请帮我找前台", "Please call the front desk", "フロントを呼んでください", "프런트 직원을 불러 주세요"])
def test_fresh_staff_request_after_silent_timeout_is_handled_locally_once(env, words):
    env.wf.start_checkin()
    env.now[0] += 30
    env.wf.check_checkin_timeouts()
    assert env.say(words).intent == "checkin_handoff"
    assert len(env.db.checkin_attention()) == 1
    assert not env.state.get_active_task() and not moves(env)


@pytest.mark.parametrize("words,reason", [
    ("找不到我的预订", "booking"), ("My payment failed", "payment"),
    ("予約が見つかりません", "booking"), ("결제가 안 돼요", "payment"),
    ("我这边支付出错了", "payment"), ("My booking cannot be found", "booking"),
    ("予約が表示されません", "booking"), ("예약이 안 보여요", "booking"),
    ("自助入住机坏了", "kiosk"), ("チェックイン機が動きません", "kiosk"),
    ("本人確認がうまくいきません", "verification"), ("키오스크가 고장 났어요", "kiosk"),
])
def test_new_booking_or_payment_fault_after_quick_timeout_needs_no_second_greeting(env, words, reason):
    env.wf.start_checkin()
    env.now[0] += 31
    env.wf.tick_schedules()
    assert env.say(words).intent == "checkin_handoff"
    assert env.db.checkin_attention()[0]["help_reason"] == reason
    assert len([c for c in env.backend.commands if c["cmd"] == "play_tts"]) == 1
    assert not moves(env)


@pytest.mark.parametrize("lang,words", [
    ("zh", "我的证件号是测试代称"), ("en", "My booking reference is test only"),
    ("ja", "パスポート番号はテストです"), ("ko", "여권 번호는 테스트입니다"),
])
def test_sensitive_details_after_silent_timeout_are_not_transcribed_or_sent_to_the_model(env, lang, words):
    env.wf.start_checkin(voice_session="guest", lang=lang)
    env.now[0] += 35
    env.wf.tick_schedules()
    sink = VoiceSink()
    assert env.voice.handle_audio_commit("guest", "detail", words, 10, sink) == "replied"
    assert sink.transcripts == ["自助入住陪护"]
    assert sink.words == [PROMPTS["protect_details"][lang]]
    assert not env.db.list_dialogue_turns()
    assert not env.state.get_active_task() and len(env.db.list_checkin_sessions()) == 1
    assert words not in str([env.db.list_events(), env.backend.commands])
    assert not env.db.checkin_attention() and not moves(env)


def test_late_scheduler_tick_does_not_extend_idle_context_or_accept_old_audio(env):
    env.wf.start_checkin()
    captured = env.now[0]
    env.now[0] += 15.1
    assert not env.engine.handle_text("guest", "我拿到房卡了", captured_at=captured).reply
    assert not env.state.get_active_task()
    env.wf.start_checkin()
    env.now[0] += 195.1
    env.wf.check_checkin_timeouts()
    assert not env.wf.is_kiosk_follow_up("guest", "我拿到房卡了", env.state.motion_revision)
    assert not moves(env)


@pytest.mark.parametrize("case", ["timeout", "other_motion", "pause", "cancel"])
def test_idle_follow_up_is_bound_to_place_time_and_normal_expiry(env, case):
    s = env.wf.start_checkin()["session"]
    if case == "cancel":
        env.wf.cancel_checkin(s["session_id"])
    else:
        env.now[0] += 30
        env.wf.check_checkin_timeouts()
    if case == "timeout":
        env.now[0] += 180
    if case == "other_motion":
        env.state.invalidate_motion_requests()
    if case == "pause":
        env.state.set_motion_paused(True)
        env.state.set_motion_paused(False)
    assert not env.wf.is_kiosk_follow_up("guest", "我拿到房卡了", env.state.motion_revision)
    assert not env.state.get_active_task() and not moves(env)


def test_simultaneous_follow_ups_only_start_one_new_conversation(env):
    env.wf.start_checkin(voice_session="guest")
    env.now[0] += 30
    env.wf.check_checkin_timeouts()
    revision = env.state.motion_revision
    gate = threading.Barrier(12, timeout=5)

    def submit(_):
        gate.wait()
        return env.wf.follow_up_task("guest", "我拿到房卡了", "zh", revision, env.now[0], None)

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(submit, range(12)))
    assert sum(bool(item) for item in results) == 1
    assert len(env.db.list_checkin_sessions()) == 2 and not moves(env)


def test_shared_settings_are_versioned_persistent_and_do_not_shorten_a_live_session(tmp_path):
    path = tmp_path / "checkin.sqlite3"
    with companion(path) as e:
        s = e.wf.start_checkin(mode="assisted")["session"]
        before = e.db.checkin_settings()
        assert before == {"default_mode": "quick", "quick_sec": 15, "assisted_sec": 60, "revision": 1}
        data = {**before, "quick_sec": 20, "assisted_sec": 45, "default_mode": "assisted"}
        with ThreadPoolExecutor(max_workers=6) as pool:
            replies = list(pool.map(lambda _: e.wf.update_checkin_settings(**data), range(6)))
        assert sum(r["ok"] for r in replies) == 1
        assert all(r["settings"]["revision"] == 2 for r in replies)
        e.now[0] += 55
        assert e.wf.list_checkin_sessions()[0]["remaining_sec"] == 5
        e.wf.cancel_checkin(s["session_id"])
    with companion(path) as e:
        assert e.wf.start_checkin()["session"]["idle_sec"] == 45
        assert e.db.checkin_settings()["revision"] == 2
        assert not moves(e)


def test_dashboard_modes_and_shortcuts_never_bypass_privacy_or_launch_a_route(client):
    base = "/api/checkin/sessions"
    initial = client.get(base).json()["settings"]
    for invalid in ({"quick_sec": True}, {"quick_sec": 14}, {"quick_sec": 61}, {"assisted_sec": 121},
                    {"assisted_sec": 44}, {"default_mode": "auto"}, {"quick_sec": 55, "assisted_sec": 55}):
        assert client.put("/api/checkin/settings", json={**initial, **invalid}).status_code == 422
    change = {**initial, "default_mode": "assisted", "quick_sec": 25, "assisted_sec": 60}
    assert client.put("/api/checkin/settings", json=change).json()["ok"]
    assert client.put("/api/checkin/settings", json=change).json()["error"] == "SETTINGS_CHANGED"
    assert client.post(base, json={"mode": "auto"}).status_code == 422
    s = client.post(base, json={"mode": "quick"}).json()["session"]
    path = f"{base}/{s['session_id']}/assist"

    def act(action, version, confirmed=False):
        return client.post(path, json={"command": action, "version": version, "confirmed": confirmed}).json()

    assert s["idle_sec"] == 25
    assert act("stay", 1)["session"]["idle_sec"] == 60
    assert act("quick", 1)["error"] == "SESSION_CHANGED"
    assert act("quick", 2)["session"]["idle_sec"] == 25
    assert act("face_start", 3)["privacy_hold"]
    for command in ("quick", "stay", "card_taken"):
        assert act(command, 4, True)["error"] == "INVALID_STEP"
    assert client.post(f"{base}/{s['session_id']}/step", json={"version": 4, "confirmed": True}).json()["ok"]
    assert act("card_taken", 5)["error"] == "CONFIRM_REQUIRED"
    assert act("card_taken", 5, True)["session"]["step"] == "elevator_offer"
    assert not moves(client.app.state)


def test_pending_attention_is_independent_of_alert_page_and_removed_only_after_staff_receipt(client):
    app = client.app.state
    start = client.post("/api/checkin/sessions", json={"lang": "ko"}).json()["session"]
    path = f"/api/checkin/sessions/{start['session_id']}/handoff"
    result = client.post(path, json={"version": 1, "reason": "payment"}).json()["session"]
    for _ in range(55):
        app.db.record_alert("WARN", "UNRELATED", "其他服务提示")
    snapshot = client.get("/api/state").json()
    assert len(snapshot["checkin_attention"]) == 1
    request = snapshot["checkin_attention"][0]
    assert request["task_id"] == result["task_id"] and request["lang"] == "ko" and request["requested_at"]
    assert "支付" in request["help_label"] and "guest_label" not in request
    headers = {"X-Pms-Revision": snapshot["pms_summary"]["source_revision"]}
    assert client.post(f"/api/pms/tasks/{request['task_id']}/start", headers=headers).json()["ok"]
    assert client.get("/api/state").json()["checkin_attention"] == []
    assert not moves(app)


LANGUAGE_CASES = [
    ("zh", "我要办理入住", "好的", "再说一遍", "稍等一下", "现在要刷脸了", "刷脸结束了", "我已经拿到房卡了", "好，麻烦你了"),
    ("en", "I'd like to check in", "Yes, please", "Can you repeat that?", "One moment", "It wants a face scan",
     "The face check is done", "I got my room key", "Yes please"),
    ("ja", "チェックインしたいです", "はい、お願いします", "もう一度お願いします", "ちょっと待ってください", "顔認証の画面が出ました",
     "顔認証が終わりました", "カードキーを受け取りました", "はい"),
    ("ko", "체크인하고 싶어요", "네", "다시 말해 주세요", "잠시만요", "얼굴 인증을 하래요",
     "얼굴 인증이 끝났어요", "객실 키를 받았어요", "네 부탁해요"),
]


@pytest.mark.parametrize("step,expected,examples", [
    ("welcome_kiosk", "assist", [
        "需要，请教我一下", "可以，麻烦你教我一下", "麻烦你一步一步教我", "请你指导我一下", "能帮我办理入住吗？",
        "Please help me check in.", "Yes, please help me", "Please stay with me", "I need some guidance",
        "はい、教えてください", "チェックインを手伝ってください", "네 도와주세요", "체크인 도와주세요",
        "需要，请你教我怎么操作", "麻烦你陪我办一下入住", "Yes please, talk me through it", "手順を教えてください", "네, 방법을 알려 주세요",
    ]),
    ("scan_id", "id_done", ["我身份证已经放好了", "证件已经识别了", "我放好了", "I have scanned my ID",
                            "身份证识别好了", "身分証を置きました", "신분증을 올렸어요"]),
    ("scan_id", "next", ["다음 단계로 넘어가 주세요", "次は何ですか？", "What's next?"]),
    ("scan_id", "id_read", ["证件没反应", "身份证放上去没反应", "证件识别失败了"]),
    ("scan_id", "face_start", ["这个要怎么刷脸", "How do I face the camera?", "It wants me to verify my identity",
                               "顔認証はどうすればいい？", "얼굴 인증은 어떻게 해요?"]),
    ("face_verify", "face_done", ["刷完脸了", "脸刷好了", "验证通过", "核验完了", "刷脸过了",
                                  "我已经刷好脸了", "我刷完脸啦", "脸已经刷完了", "人脸比对成功了",
                                  "I finished facial recognition", "My face scan is complete", "The face scan has finished",
                                  "顔認証が終わりましたよ", "얼굴 인증 다 했어요", "얼굴 인증이 다 끝났어요",
                                  "I'm done with the face scan", "顔認証ができました", "얼굴 인식이 끝났어요"]),
    ("take_card", "card_ready", ["机器出卡了", "房卡已经出来了", "提示我取卡了", "My key card is ready",
                                "カードが出てきました", "카드가 나왔어요"]),
    ("take_card", "card_taken", ["已经取卡了", "已取卡", "我已经取房卡", "房卡已取", "我取完卡了", "我取好房卡了", "I've picked up my key card",
                                "カードが取れました", "カードをもらいました", "객실 키를 받았습니다"]),
    ("take_card", "card", ["房卡出不来", "我还没拿到房卡", "I don't have my room key", "カードが出てきません", "카드가 안 나와요"]),
    ("elevator_offer", "end_here", ["结束陪护吧", "不要返航", "Stop", "止まってください", "멈춰 주세요"]),
    ("elevator_offer", "cancel", ["不用了我自己操作", "我自己去电梯", "No, I can manage",
                                 "不用了，我自己去", "不用了，我自己走过去", "No, I’m fine",
                                 "案内は結構です", "안내는 필요 없어요"]),
    ("elevator_offer", "wait", ["等我一下", "One moment", "少し待ってください", "잠시만요",
                               "等我把东西收好", "稍等一下吧", "Give me a second", "ちょっと待ってね", "잠깐 기다려 주세요"]),
    ("elevator_offer", "elevator", ["好了，麻烦带我去电梯口", "能带我到电梯那里吗？", "Please take me to the lift",
                                   "Please take us to the elevator lobby", "엘리베이터까지 안내 부탁해요",
                                   "エレベーターまで案内してください", "엘리베이터까지 안내해 주세요"]),
])
def test_spoken_variants_match_whole_commands(step, expected, examples):
    assert [(text, classify(text, step)) for text in examples if classify(text, step) != expected] == []


@pytest.mark.parametrize("words", [
    "需要，请教我一下", "能帮我办理入住吗", "他说带我去电梯口", "我不是说带我去电梯口", "要是去电梯口要走多远",
    "Please", "Yes, please help me", "Don't take me to the elevators", "What if I say yes?",
    "はい、教えてください", "エレベーターまで案内しないで", "네 도와주세요", "엘리베이터까지 안내하지 마세요",
])
def test_ambiguous_or_negative_requests_never_count_as_elevator_consent(words):
    assert classify(words, "elevator_offer") not in ("yes", "elevator")


@pytest.mark.parametrize("request_words,location,ability,delayed", [
    ("能带我到电梯那里吗？", "电梯口在哪里？", "你会带路吗？", "等我打完电话再带我去电梯口"),
    ("Could you please take me to the elevators?", "Where are the elevators?", "Can you give directions?",
     "Please take me to the lift after I call you"),
    ("エレベーターまで案内してもらえますか？", "エレベーターはどこですか？", "案内はできますか？", "後でエレベーターまで案内してください"),
    ("엘리베이터까지 안내해 주세요?", "엘리베이터가 어디에 있어요?", "안내할 수 있나요?", "지금 말고 나중에 엘리베이터까지 안내해 주세요"),
], ids=["zh", "en", "ja", "ko"])
def test_only_a_direct_polite_request_can_dispatch_after_an_elevator_question(env, request_words, location, ability, delayed):
    env.wf.start_checkin()
    env.say("拿到房卡了")
    for words in (location, ability, delayed):
        env.say(words)
        assert env.state.get_active_task()["step"] == "elevator_offer" and not moves(env)
    assert env.say(request_words).intent == "guide"
    assert [c.get("poi_id") for c in moves(env)] == ["elevator"]


@pytest.mark.parametrize("words", ["房卡取", "房卡拿", "我取卡", "我拿房卡", "卡拿", "提示取卡了", "取卡了吗？",
                                   "已取卡吗？", "屏幕提示已取卡", "我还没取卡", "机器出卡了"])
def test_incomplete_pickup_reports_do_not_create_an_elevator_offer(words):
    assert classify(words, "take_card") != "card_taken"


def test_japanese_kanji_only_turns_stay_in_japanese(env):
    env.wf.start_checkin(lang="ja")
    assert env.say("次").reply == PROMPTS["scan_id"]["ja"]
    assert env.say("次。").reply == PROMPTS["face_verify"]["ja"]
    assert env.say("顔認証完了").reply == PROMPTS["take_card"]["ja"]


@pytest.mark.parametrize("lang,words", [
    ("zh", "您好，我需要办理入住手续。"), ("en", "Hi, we'd like to check in, please."),
    ("ja", "すみません、チェックインをお願いします。"), ("ko", "안녕하세요, 체크인 해 주세요."),
])
def test_greeting_and_checkin_wish_only_offer_a_route(env, lang, words):
    reply = env.say(words)
    assert reply.lang == lang and reply.intent == "guide_offer"
    assert not moves(env) and not env.state.get_active_task() and not env.db.list_checkin_sessions()


@pytest.mark.parametrize("words", [
    "我还没刷好脸呢", "脸已经刷完了吗？", "他说人脸比对成功了", "如果刷脸已经成功了呢",
    "Has the face scan finished?", "My face scan is not complete", "I haven't finished facial recognition",
    "顔認証が終わりましたか？", "本人確認はまだ終わっていません", "얼굴 인증 다 했어요?", "얼굴 인증이 안 끝났어요",
])
def test_uncertain_completion_never_lifts_the_verification_hold(words):
    assert classify(words, "face_verify") != "face_done"


@pytest.mark.parametrize("words", ["如果读不出证件怎么办", "要是刷脸失败了呢", "What if the card is stuck?",
                                   "もしカードが出てこない場合は？", "만약 얼굴 인증이 안 되면 어떻게 해요?"])
def test_hypothetical_faults_do_not_dispatch_staff(env, words):
    env.wf.start_checkin()
    env.say(words)
    assert env.state.get_active_task()["step"] == "welcome_kiosk"
    assert not env.db.list_alerts() and not env.db.list_pms_tasks("embedded_sqlite")


def test_kiosk_reporting_card_dispensed_is_not_pickup_or_a_privacy_release(env):
    env.wf.start_checkin()
    assert env.say("能帮我办理入住吗？").intent == "checkin_scan_id"
    assert env.say("我身份证已经放好了").intent == "checkin_face_verify"
    assert env.say("机器提示我取卡了").intent == "checkin_privacy"
    assert env.state.privacy_session_id
    assert env.say("我刷完脸了").intent == "checkin_take_card"
    assert env.say("机器出卡了").intent == "checkin_take_card"
    assert env.say("好的").intent == "checkin_clarify"
    assert env.say("能带我到电梯那里吗").intent == "checkin_clarify"
    assert not moves(env)
    assert env.say("我取完卡了").intent == "checkin_elevator_offer"
    assert env.say("好了，麻烦带我去电梯口").intent == "guide"
    assert len(moves(env)) == 1


@pytest.mark.parametrize("words,reason", [("证件没反应，请联系前台", "id_read"), ("请叫前台，我的房卡出不来", "card"),
                                          ("刷脸失败了，请帮我找前台", "verification")])
def test_explicit_request_skips_retry_and_keeps_the_fault_category(env, words, reason):
    sid = env.wf.start_checkin()["session"]["session_id"]
    assert env.say(words).intent == "checkin_handoff"
    assert env.db.get_checkin_session(sid)["help_reason"] == reason
    assert bool(env.state.privacy_session_id) == (reason == "verification")


@pytest.mark.parametrize("words", ["我正在刷脸，先别走", "人脸核验还没结束", "The face check isn't finished",
                                   "まだ顔認証中です", "아직 얼굴 인증 중이에요"])
def test_guest_still_verifying_is_a_privacy_request_even_before_the_face_step(env, words):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say(words)
    assert env.state.privacy_session_id == sid
    assert env.state.get_active_task()["step"] == "face_verify"
    assert not moves(env)


@pytest.mark.parametrize("words", ["请不要帮我找前台", "I don't need the front desk", "Do not call staff",
                                   "フロントを呼ばないでください", "직원을 부르지 마세요"])
def test_declining_staff_does_not_open_a_ticket(env, words):
    env.wf.start_checkin()
    env.say(words)
    assert not env.db.list_alerts() and not env.db.list_pms_tasks("embedded_sqlite")


@pytest.mark.parametrize("words", [
    "我正在刷脸，帮我找前台", "正在刷脸，屏幕卡住了", "机器让我刷脸，找前台",
    "The screen is frozen during the face scan", "I'm doing the face check, call the front desk",
    "顔認証中に画面が動かない", "얼굴 인증 중 화면이 멈췄어요",
])
def test_mixed_privacy_and_help_turn_locks_before_handoff(env, words):
    sid = env.wf.start_checkin()["session"]["session_id"]
    assert env.say(words).intent == "checkin_handoff"
    assert env.db.get_checkin_session(sid)["help_reason"] == "verification"
    assert env.state.privacy_session_id == sid and not moves(env)


def test_current_verification_and_hypothetical_failure_only_lock_motion(env):
    sid = env.wf.start_checkin()["session"]["session_id"]
    assert env.say("正在刷脸，如果失败怎么办").intent == "checkin_face_verify"
    assert env.state.privacy_session_id == sid and not env.db.list_alerts() and not moves(env)


@pytest.mark.parametrize("words,reason", [
    ("找前台", "guest_request"), ("Please call the front desk", "guest_request"),
    ("顔認証が失敗しました", "verification"), ("프런트 직원을 불러 주세요", "guest_request"),
])
def test_help_on_the_first_turn_after_idle_deadline_preserves_lock_and_creates_one_ticket(env, words, reason):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("要刷脸了")
    env.now[0] += 121
    # No scheduler tick or dashboard read between the deadline and the first request.
    assert env.say(words).intent == "checkin_handoff"
    assert env.say(words).intent == "checkin_handoff"
    assert env.wf.check_checkin_timeouts() == []
    saved = env.db.get_checkin_session(sid)
    assert saved["status"] == "handoff" and saved["help_reason"] == reason
    assert saved["privacy_hold"] and env.state.privacy_session_id == sid
    assert len(env.db.list_alerts()) == len(env.db.list_pms_tasks("embedded_sqlite")) == 1
    assert not env.state.get_active_task() and not moves(env)


@pytest.mark.parametrize("words,reason", [
    ("请联系前台", "guest_request"), ("The kiosk is frozen", "kiosk"),
    ("顔認証が失敗しました", "verification"), ("얼굴 인증 중 화면이 멈췄어요", "verification"),
])
def test_request_at_idle_deadline_before_any_hold_is_not_lost(env, words, reason):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("好的")
    env.now[0] += 120
    assert env.say(words).intent == "checkin_handoff"
    saved = env.db.get_checkin_session(sid)
    assert saved["status"] == "handoff" and saved["help_reason"] == reason
    assert saved["privacy_hold"] == (reason == "verification") == bool(env.state.privacy_session_id)
    assert len(env.db.list_alerts()) == len(env.db.list_pms_tasks("embedded_sqlite")) == 1
    assert env.wf.check_checkin_timeouts() == [] and not env.state.get_active_task() and not moves(env)


@pytest.mark.parametrize("source", ["voice", "staff", "id_done"])
def test_verification_entry_at_deadline_locks_before_retiring_the_owner(env, source, monkeypatch):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("好的")
    release = env.state.release_task

    def require_gate(owner_id):
        assert env.state.privacy_session_id == sid
        return release(owner_id)

    monkeypatch.setattr(env.state, "release_task", require_gate)
    env.now[0] += 120
    if source == "staff":
        result = env.wf.advance_checkin(sid, version=2)
        assert result["ok"] and result["prompt_key"] == "privacy_closed"
    else:
        assert env.say("我要刷脸了" if source == "voice" else "身份证已经放好了").intent == "checkin_privacy_closed"
    saved = env.db.get_checkin_session(sid)
    assert saved["status"] == "timed_out" and saved["step"] == "face_verify" and saved["privacy_hold"]
    assert env.say("刷脸结束了").intent == "checkin_privacy_closed"
    assert env.state.privacy_session_id == sid and not env.state.get_active_task() and not moves(env)
    assert not env.robot.goto_poi("elevator")["ok"] and not moves(env)


@pytest.mark.parametrize("words", ["好的", "带我去电梯口"])
def test_expired_elevator_offer_rejects_consent_even_before_scheduler_tick(env, words):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("拿到房卡了")
    env.now[0] += 120
    assert env.say(words).channel == "noise"
    assert env.db.get_checkin_session(sid)["status"] == "timed_out"
    assert not env.state.get_active_task() and not env.state.privacy_session_id and not moves(env)


def test_deadline_help_cannot_reuse_a_stale_turn_or_release_the_current_lock(env):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("正在刷脸")
    active = env.state.get_active_task()
    revision = env.state.motion_revision
    env.say("等一下")
    env.now[0] += 120
    assert env.wf.checkin_voice(active, "guest", "找前台", "zh", revision=revision)["error"] == "SESSION_CHANGED"
    assert env.engine.handle_text("someone-else", "找前台").intent == "checkin_busy"
    assert env.say("刷脸结束了").channel == "noise"
    assert env.db.get_checkin_session(sid)["status"] == "timed_out"
    assert not env.db.list_alerts() and not env.db.list_pms_tasks("embedded_sqlite")
    assert not moves(env) and env.state.privacy_session_id == sid


@pytest.mark.parametrize("action", ["cancel", "timeout", "pause"])
def test_residual_hold_allows_only_one_help_request_without_reopening_or_releasing(env, action):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("要刷脸了")
    if action == "cancel":
        env.say("不用了")
    elif action == "timeout":
        env.now[0] += 121
        assert env.wf.check_checkin_timeouts() == [sid]
    else:
        env.state.set_motion_paused(True)
    old = env.db.get_checkin_session(sid)
    assert not env.state.get_active_task()
    assert env.say("请带我去电梯口").intent == "checkin_privacy_closed"
    assert env.say("刷脸结束了").intent == "checkin_privacy_closed"
    assert env.say("请帮我联系前台").intent == "checkin_handoff"
    assert env.say("Please call the front desk").intent == "checkin_handoff"
    current = env.db.get_checkin_session(sid)
    assert current["version"] == old["version"] + 1 and current["privacy_hold"]
    assert not env.wf.release_privacy(sid, old["version"])["ok"]
    assert len(env.db.list_alerts()) == len(env.db.list_pms_tasks("embedded_sqlite")) == 1
    assert not env.state.get_active_task() and not moves(env)
    assert env.state.privacy_session_id == sid


def test_staff_can_request_help_on_a_closed_hold_and_voice_reads_actual_acceptance(client):
    http = client
    app = client.app.state
    sid = http.post("/api/checkin/sessions", json={}).json()["session"]["session_id"]
    base = f"/api/checkin/sessions/{sid}"
    assert app.dialogue.handle_text("guest", "刷脸").intent == "checkin_face_verify"
    cancelled = http.post(f"{base}/cancel", json={"version": 2}).json()["session"]
    body = {"version": cancelled["version"], "reason": "staff_request"}
    res = http.post(f"{base}/handoff", json=body).json()
    assert res["ok"] and res["privacy_hold"]
    assert not http.post(f"{base}/handoff", json=body).json()["ok"]
    task = res["session"]["task_id"]
    headers = {"X-Pms-Revision": http.get("/api/pms/overview").json()["source_revision"]}
    assert http.post(f"/api/pms/tasks/{task}/start", headers=headers).json()["ok"]
    assert app.dialogue.handle_text("guest", "找前台").intent == "checkin_staff_accepted"
    assert http.post(f"/api/pms/tasks/{task}/complete", headers=headers).json()["ok"]
    assert app.dialogue.handle_text("guest", "找前台").intent == "checkin_staff_finished"
    assert app.state.privacy_session_id == sid and not app.state.get_active_task()
    assert http.get("/api/pms/tasks?origin=checkin&status=all").json()["total"] == 1
    assert not moves(app)


@pytest.mark.parametrize("lang,wish,yes,repeat,wait,face,done,key,consent", LANGUAGE_CASES, ids=["zh", "en", "ja", "ko"])
def test_voice_round_trip_after_single_stop(env, lang, wish, yes, repeat, wait, face, done, key, consent):
    assert env.say(wish).intent == "guide_offer"
    assert not moves(env)
    departure = env.say(yes)
    assert departure.intent == "guide" and departure.tool_results[0]["ok"]
    assert env.state.get_active_task()["poi_id"] == "self_checkin"
    env.backend.complete_nav()
    wait_for(lambda: any(c.get("text") == PROMPTS["welcome_kiosk"][lang] for c in env.backend.commands))
    task = env.state.get_active_task()
    assert task["kind"] == "checkin" and task["step"] == "welcome_kiosk"
    assert env.robot.navigation_mode() == "idle"
    # A normal departure timer would have elapsed. The guest still owns the conversation.
    time.sleep(0.04)
    assert env.engine.handle_text("other", yes).intent == "checkin_busy"
    assert env.say(yes).reply == PROMPTS["wait"][lang]
    assert env.wf.list_checkin_sessions()[0]["idle_sec"] == 60
    assert env.say(repeat).reply == PROMPTS["wait"][lang]
    assert env.say(wait).reply == PROMPTS["wait"][lang]
    assert env.say(face).reply == PROMPTS["face_verify"][lang]
    assert env.state.privacy_session_id == task["session_id"]
    assert env.say(done).reply == PROMPTS["take_card"][lang]
    assert not env.state.privacy_session_id
    assert env.say(key).reply == PROMPTS["elevator_offer"][lang]
    assert len(moves(env)) == 1
    assert sum(c["cmd"] == "play_tts" for c in env.backend.commands) == 1
    reply = env.say(consent)
    assert reply.intent == "guide" and reply.reply == PROMPTS["guide"][lang]
    assert env.state.get_active_task()["poi_id"] == "elevator"
    assert len(moves(env)) == 2
    assert env.db.get_checkin_session(task["session_id"])["status"] == "completed"


@pytest.mark.parametrize("command", ["好的", "下一步", "已完成", "还没刷完脸", "我拿到房卡了", "去电梯口",
                                     "已取卡", "刷脸过", "刷脸完", "核验完", "脸刷好", "刷脸结束了吗？",
                                     "Face check is not done", "The scan is done", "提示我取卡了", "まだ顔認証中です", "아직 안 끝났어요"])
def test_unspecific_or_out_of_order_words_do_not_unlock(env, command):
    env.wf.start_checkin()
    env.say("请等一下，我要刷脸了")
    sid = env.state.privacy_session_id
    assert sid
    env.say(command)
    assert env.state.privacy_session_id == sid
    assert env.state.get_active_task()["step"] == "face_verify"
    assert not moves(env)


@pytest.mark.parametrize("reason", ["timeout", "cancel", "handoff", "pause", "estop", "restart"])
def test_independent_privacy_lock_persists_until_explicit_onsite_release(tmp_path, reason):
    path = tmp_path / "checkin.sqlite3"
    with companion(path) as e:
        sid = e.wf.start_checkin()["session"]["session_id"]
        e.say("刷脸")
        assert e.state.privacy_session_id == sid
        if reason == "timeout":
            e.now[0] += 121
            assert e.wf.check_checkin_timeouts() == [sid]
        elif reason == "cancel":
            e.say("不用了")
        elif reason == "handoff":
            e.say("帮我叫前台")
        elif reason == "pause":
            e.state.set_motion_paused(True, "test")
            e.state.set_motion_paused(False)
        elif reason == "estop":
            e.robot.trigger_estop()
            e.robot.clear_estop()
        assert e.state.privacy_session_id == sid
        assert not e.robot.goto_poi("elevator")["ok"]
        assert not e.robot.perform_gesture("wave_hands", priority=TaskPriority.PROGRAM)["ok"]
        assert not e.robot.play_arrival_mcap("point.mcap")["ok"]
        assert not moves(e)
    with companion(path) as e:
        assert not e.state.get_active_task() and e.state.privacy_session_id == sid
        assert not e.wf.start_checkin()["ok"]
        version = e.db.get_checkin_session(sid)["version"]
        assert not e.wf.release_privacy(sid, version - 1)["ok"]
        assert not e.wf.release_privacy("another", version)["ok"]
        assert not e.robot.goto_poi("elevator")["ok"]
        e.state.set_motion_paused(True)
        assert e.wf.release_privacy(sid, version)["ok"]
        assert not e.state.privacy_session_id and e.state.motion_paused
        assert not e.robot.goto_poi("elevator")["ok"]
        assert not moves(e)


@pytest.mark.parametrize("reason,phrases", [
    ("id_read", ["身份证一直读不出来", "还是不行"]),
    ("id_read", ["The kiosk can't read my ID", "It still doesn't work"]),
    ("id_read", ["身分証が読み取れません", "まだだめです"]),
    ("id_read", ["신분증이 안 읽혀요", "그래도 안 돼요"]),
    ("verification", ["人脸核验失败了"]),
    ("card", ["I haven't received my room key"]),
    ("kiosk", ["画面が反応しません"]),
    ("booking", ["예약을 찾을 수 없어요"]),
    ("guest_request", ["请联系前台"]),
    ("guest_request", ["I need help"]),
    ("guest_request", ["フロントを呼んでください"]),
    ("guest_request", ["프런트 직원을 불러 주세요"]),
])
def test_local_handoff_uses_a_category_and_one_ticket(env, reason, phrases):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("好的")
    if len(phrases) == 2:
        assert env.say(phrases[0]).intent == "checkin_retry"
        assert not env.db.list_alerts() and env.db.get_checkin_session(sid)["retries"] == 1
    assert env.say(phrases[-1]).intent == "checkin_handoff"
    env.wf.sync_checkin_tasks()
    saved = env.db.get_checkin_session(sid)
    assert saved["help_reason"] == reason and saved["task_status"] == "dispatched"
    assert len(env.db.list_alerts()) == 1
    assert len(env.db.list_pms_tasks("embedded_sqlite", origin="checkin")) == 1
    assert not moves(env)


@pytest.mark.parametrize("words", ["不用了，谢谢", "No thanks", "結構です", "괜찮아요"])
def test_decline_at_elevator_offer_ends_in_place(env, words):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("拿到房卡了")
    assert env.say(words).intent == "checkin_completed"
    assert env.state.get_active_task() is None
    assert env.db.get_checkin_session(sid)["status"] == "completed"
    assert not moves(env)


@pytest.fixture
def client(tmp_path: Path):
    config = tmp_path / "config"
    config.mkdir()
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, config / name)
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key=""), mock=True,
                     enable_voice=False, llm_caller=no_model, mock_auto_complete_nav_sec=None)
    with TestClient(app) as http:
        yield http


def test_front_desk_api_closed_loop_is_independent_of_privacy_and_bookings(client):
    state = client.app.state
    initial = client.get("/api/pms/overview").json()
    headers = {"X-Pms-Revision": initial["source_revision"]}
    url = "/api/checkin/sessions"
    assert client.get(url).headers["cache-control"] == "no-store"
    assert client.post(url, json={"lang": "xx"}).status_code == 422
    assert client.post(url, json={"step": "completed"}).status_code == 422
    start = client.post(url, json={"lang": "ja", "guest_label": "宾客"}).json()["session"]
    sid = start["session_id"]
    base = f"{url}/{sid}"
    assert client.post("/api/demo/reset").status_code == 409
    assert client.post(f"{base}/step").status_code == 422
    assert client.post(f"{base}/step", json={"version": True}).status_code == 422
    assert client.post(f"{base}/step", json={"version": 1}).json()["ok"]
    assert client.post(f"{base}/step", json={"version": 1}).json()["error"] == "SESSION_CHANGED"
    assert client.post(f"{base}/step", json={"version": 2}).json()["privacy_hold"]
    assert client.post(f"{base}/step", json={"version": 3}).json()["error"] == "CONFIRM_REQUIRED"
    assert client.post(f"{base}/release-privacy", json={"version": 3, "confirmed": True}).json()["ok"] is False
    assert client.post(f"{base}/handoff", json={"version": 3, "reason": "arbitrary text"}).status_code == 422
    assert client.get("/api/state").json()["motion_safety"]["code"] == "CHECKIN_PRIVACY"
    assert client.get("/api/dashboard/summary").json()["robot"]["active_mode"] == "CHECKIN_PRIVACY"
    result = client.post(f"{base}/handoff", json={"version": 3, "reason": "verification"}).json()
    assert result["ok"] and result["session"]["task_status"] == "dispatched"
    assert client.post("/api/demo/reset").status_code == 409
    assert not client.post(f"{base}/handoff", json={"version": 3}).json()["ok"]
    sessions = client.get(url).json()["sessions"]
    assert sessions[0]["session_id"] == sid and sessions[0]["help_label"]
    task_id, alert_id = sessions[0]["task_id"], sessions[0]["alert_id"]
    staff_url = f"/api/pms/tasks/{task_id}"
    alert_url = f"/api/alerts/{alert_id}"
    assert client.post(f"{alert_url}/ack").status_code == 409
    assert client.post(f"{alert_url}/resolve").status_code == 409
    alerts = client.get("/api/alerts").json()["alerts"]
    ticket_alert = next(a for a in alerts if a["id"] == alert_id)
    assert ticket_alert["checkin_linked"] and ticket_alert["checkin_task_id"] == task_id
    assert client.post(f"{staff_url}/complete", headers=headers).status_code == 409
    tasks = client.get("/api/pms/tasks?origin=checkin&status=open").json()["tasks"]
    assert client.get("/api/pms/tasks?status=open&limit=1").json()["tasks"][0]["id"] == task_id
    assert len(tasks) == 1 and tasks[0]["id"] == task_id and tasks[0]["task_type"] == "checkin_help"
    assert tasks[0]["priority"] == "urgent" and tasks[0]["assignee_type"] == "front_desk"
    assert "日语" in tasks[0]["detail"] and "核验" in tasks[0]["detail"]
    assert client.post(f"{staff_url}/start", headers=headers).json()["ok"]
    assert state.db.get_alert(alert_id)["acknowledged"] and not state.db.get_alert(alert_id)["resolved"]
    assert client.get(url).json()["sessions"][0]["task_status"] == "in_progress"
    assert client.post(f"{staff_url}/complete", json={"complete_cleaning": True}, headers=headers).status_code == 409
    assert client.post(f"{staff_url}/complete", headers=headers).json()["ok"]
    assert client.post(f"{staff_url}/complete", headers=headers).json()["ok"]
    assert state.db.get_alert(alert_id)["resolution_code"] == "guest_assisted"
    assert state.db.get_alert(alert_id)["resolved"]
    terminal = client.get(url).json()["sessions"][0]
    assert terminal["task_status"] == "completed" and terminal["privacy_hold"]
    summary = client.get("/api/dashboard/summary").json()["robot"]
    assert not summary["active_task"] and summary["active_mode"] == "CHECKIN_PRIVACY"
    assert client.post(f"{base}/release-privacy", json={"version": 4}).json()["ok"] is False
    assert client.post(f"{base}/release-privacy", json={"version": 4, "confirmed": True}).json()["ok"]
    assert not client.get("/api/state").json()["privacy_session_id"]
    assert client.get("/api/dashboard/summary").json()["robot"]["active_mode"] == "IDLE"
    after = client.get("/api/pms/overview").json()
    assert after["bookings"] == initial["bookings"]
    assert [(r["room_no"], r["status"]) for r in after["rooms"]] == [(r["room_no"], r["status"]) for r in initial["rooms"]]
    assert not moves(state)


def test_dashboard_commands_require_current_session_and_guest_consent(client):
    app = client.app.state
    start = client.post("/api/checkin/sessions", json={}).json()["session"]
    base = f"/api/checkin/sessions/{start['session_id']}"

    def guide(version, confirmed=True, token=None):
        return client.post(base + "/guide", json={
            "version": version, "confirmed": confirmed,
            "motion_revision": token or client.get("/api/state").json()["motion_revision"],
        }).json()

    assert not guide(1)["ok"]
    for v in (1, 2, 3):
        assert client.post(base + "/step", json={"version": v, "confirmed": v == 3}).json()["ok"]
    assert client.post(base + "/step", json={"version": 4}).json()["error"] == "CONFIRM_REQUIRED"
    assert not guide(4)["ok"]
    offer = client.post(base + "/step", json={"version": 4, "confirmed": True}).json()
    assert offer["session"]["step"] == "elevator_offer" and offer["prompt"] == PROMPTS["elevator_offer"]["zh"]
    token = client.get("/api/state").json()["motion_revision"]
    assert client.post(base + "/repeat", json={"version": 5}).json()["ok"]
    assert not guide(6, token=token)["ok"]
    assert not guide(5)["ok"]
    assert not guide(6, confirmed=False)["ok"]
    assert not moves(app)
    assert guide(6)["ok"]
    assert not guide(6)["ok"]
    assert len(moves(app)) == 1 and app.state.get_active_task()["poi_id"] == "elevator"


def test_slow_tab_refresh_cannot_revoke_the_newer_kiosk_dispatch_view(client, monkeypatch):
    app = client.app.state
    arrived, release = threading.Event(), threading.Event()
    issue = app.state.issue_dashboard_view

    def delayed(revision, page, read_id):
        if read_id == 1 and page == "companion":
            arrived.set()
            assert release.wait(5)
        return issue(revision, page, read_id)

    def read(number, page="companion"):
        return client.get("/api/state", headers={
            "X-Dashboard-Page": page, "X-Dashboard-Read": str(number),
        }).json()["motion_revision"]

    monkeypatch.setattr(app.state, "issue_dashboard_view", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        earlier = pool.submit(read, 1)
        assert arrived.wait(3)
        try:
            current = read(2)
            assert current and read(1, "front_desk") and not read(2)
        finally:
            release.set()
        assert not earlier.result(timeout=3)
    body = {"poi_id": "self_checkin", "motion_revision": current}
    assert client.post("/api/robot/goto", json=body).json()["ok"]
    assert client.post("/api/robot/goto", json=body).json()["error"] == "NAV_CHANGED"
    app.backend.complete_nav()
    wait_for(lambda: (app.state.get_active_task() or {}).get("kind") == "checkin")
    assert len(moves(app)) == 1


def test_quiet_front_desk_websocket_disconnect_drops_only_its_own_subscription(client):
    app = client.app.state
    with client.websocket_connect("/ws") as companion:
        assert companion.receive_json()["type"] == "snapshot"
        with client.websocket_connect("/ws") as desk:
            assert desk.receive_json()["type"] == "snapshot"
            assert len(app.state._listeners) == 2
        wait_for(lambda: len(app.state._listeners) == 1)
        assert client.post("/api/checkin/sessions", json={}).json()["ok"]
        assert companion.receive_json()["data"]["name"] == "active_task_changed"
    wait_for(lambda: not app.state._listeners)


@pytest.mark.parametrize("scenario", ["timeout", "decline", "map_edit", "manual_end", "disabled"])
def test_api_kiosk_session_keeps_arrival_map_and_read_only_countdown(client, scenario):
    app = client.app.state
    path = "/api/checkin/sessions"

    def say(text):
        return client.post("/api/dialogue/test", json={"session_id": "guest", "text": text}).json()

    if scenario == "disabled":
        assert app.robot.goto_poi("self_checkin", auto_return=False, voice_session="guest")["ok"]
    else:
        assert say("我要办理入住")["intent"] == "guide_offer"
        assert say("好的")["intent"] == "guide"
    app.backend.complete_nav()
    wait_for(lambda: (app.state.get_active_task() or {}).get("kind") == "checkin"
             and app.workflows.list_checkin_sessions()[0]["remaining_sec"] is not None)
    session = client.get(path).json()["sessions"][0]
    assert session["return_on_end"] == (scenario != "disabled")
    assert session["remaining_sec"] in (14, 15)
    current = app.state.get_active_task()
    workspace = client.get("/api/map/workspace").json()
    assert current["map_id"] == workspace["map_id"] and current["map_revision"] == workspace["map_revision"]
    if scenario == "map_edit":
        saved = client.post("/api/map/waypoints",
                            params={"map_id": current["map_id"], "revision": current["map_revision"]},
                            json={"name": "验收临时位置", "x": 2.0, "y": 2.0}).json()
        assert saved["workspace"]["map_revision"] != current["map_revision"]
    if scenario == "decline":
        assert say("不用等我了")["intent"] == "checkin_returning"
    elif scenario == "manual_end":
        assert client.post(f"{path}/{session['session_id']}/cancel", json={"version": session["version"]}).json()["ok"]
    else:
        for _ in range(3):
            assert client.get(path).headers["cache-control"] == "no-store"
            assert len(moves(app)) == 1
        assert app.workflows.check_checkin_timeouts(now_mono=app.workflows._clock() + 16) == [session["session_id"]]
    if scenario in ("timeout", "decline"):
        assert [command["poi_id"] for command in moves(app)] == ["self_checkin", "welcome_origin"]
        assert client.get("/api/state").json()["active_task"]["phase"] == "RETURNING_ORIGIN"
        app.backend.complete_nav()
        wait_for(lambda: app.state.get_active_task() is None)
    else:
        assert len(moves(app)) == 1 and not app.state.get_active_task()
        if scenario == "map_edit":
            assert any(e["name"] == "return_blocked" and e["payload"]["code"] == "MAP_CHANGED"
                       for e in app.db.list_events())
    assert not app.workflows.check_checkin_timeouts()


def test_api_auto_arrival_to_voice_help_and_batch_staff_workflow(client):
    state = client.app.state
    def say(text):
        return client.post("/api/dialogue/test", json={"session_id": "guest", "text": text}).json()
    assert say("带我去自助入住机")["intent"] == "guide"
    state.backend.complete_nav()
    wait_for(lambda: (state.state.get_active_task() or {}).get("kind") == "checkin")
    assert say("好的")["intent"] == "checkin_wait"
    assert say("找不到预订")["intent"] == "checkin_handoff"
    record = client.get("/api/checkin/sessions").json()["sessions"][0]
    assert record["help_reason"] == "booking" and record["task_id"]
    assert client.post("/api/demo/reset").status_code == 409
    for action, expected in (("complete", "dispatched"), ("start", "in_progress"), ("complete", "completed")):
        r = client.post("/api/pms/tasks/batch", json={"action": action, "task_ids": [record["task_id"]]}).json()
        assert bool(r["skipped"]) == (expected == "dispatched")
        assert state.db.get_checkin_session(record["session_id"])["task_status"] == expected
    assert state.db.get_alert(record["alert_id"])["resolved"]
    assert len(moves(state)) == 1


def test_partial_and_duplicate_handoffs_survive_failed_delivery_and_restart(tmp_path):
    operational = tmp_path / "hotel.sqlite3"
    staff = Database(tmp_path / "staff.sqlite3")
    staff.open()
    attempts = []

    def deliver(sid, detail, task_id):
        task = staff.ensure_checkin_task("test", sid, detail)
        attempts.append(task["id"])
        if len(attempts) == 1:
            raise OSError("simulated lost receipt after commit")
        return task

    try:
        with companion(operational, checkin_task=deliver) as e:
            sid = e.wf.start_checkin()["session"]["session_id"]
            assert e.say("请帮我找前台").reply == PROMPTS["pending"]["zh"]
            assert not e.db.get_checkin_session(sid)["task_id"]
            assert len(e.db.list_alerts(only_open=True)) == 1
            assert e.db.list_alerts(only_open=True)[0]["checkin_task_id"] is None
        with companion(operational, checkin_task=deliver) as e:
            with ThreadPoolExecutor(max_workers=6) as pool:
                list(pool.map(lambda _: e.wf.sync_checkin_tasks(), range(12)))
            assert len(staff.list_pms_tasks("test")) == 1
            assert len(set(attempts)) == 1 and e.db.get_checkin_session(sid)["task_id"] == attempts[0]
            assert not e.db.get_alert(e.db.get_checkin_session(sid)["alert_id"])["acknowledged"]
    finally:
        staff.close()


def test_replacement_ticket_requires_a_new_ack_and_ignores_unrelated_or_late_receipts(env):
    sid = env.wf.start_checkin()["session"]["session_id"]
    handoff = env.wf.handoff_checkin(sid)["session"]
    task = env.db.get_pms_task("embedded_sqlite", handoff["task_id"])
    alert_id = handoff["alert_id"]
    assert env.db.sync_checkin_task(sid, {**task, "status": "in_progress"})
    assert env.db.get_alert(alert_id)["acknowledged"]
    # A delayed copy of the same dispatch cannot undo acceptance.
    assert not env.db.sync_checkin_task(sid, task)
    for bad in ({"idempotency_key": "other"}, {"origin": "manual"}, {"task_type": "custom"},
                {"id": True}, {"status": "unknown"}, {"assignee_type": "housekeeping"}):
        with pytest.raises(ValueError, match="ticket receipt"):
            env.db.sync_checkin_task(sid, {**task, "status": "completed", **bad})
    assert not env.db.get_alert(alert_id)["resolved"]
    replacement = {**task, "id": 50}
    assert env.db.sync_checkin_task(sid, replacement)
    assert not env.db.get_alert(alert_id)["acknowledged"]
    assert env.db.get_checkin_session(sid)["task_id"] == 50
    assert env.db.sync_checkin_task(sid, {**replacement, "id": 51})
    assert env.db.get_checkin_session(sid)["task_id"] == 51
    assert env.db.sync_checkin_task(sid, {**replacement, "id": 51, "status": "completed"})
    assert not env.db.sync_checkin_task(sid, task)
    assert env.db.get_alert(alert_id)["resolved"]


def test_concurrent_front_desk_acceptance_and_completion_close_only_one_ticket(client):
    state = client.app.state
    sid = client.post("/api/checkin/sessions", json={}).json()["session"]["session_id"]
    handoff = client.post(f"/api/checkin/sessions/{sid}/handoff", json={"version": 1, "reason": "verification"}).json()["session"]
    headers = {"X-Pms-Revision": client.get("/api/pms/overview").json()["source_revision"]}
    for action, expected in (("start", "in_progress"), ("complete", "completed")):
        gate = threading.Barrier(8, timeout=5)

        def submit(_):
            gate.wait()
            return client.post(f"/api/pms/tasks/{handoff['task_id']}/{action}", headers=headers)

        with ThreadPoolExecutor(max_workers=8) as pool:
            responses = list(pool.map(submit, range(8)))
        assert all(r.status_code == 200 and r.json()["ok"] for r in responses)
        assert state.db.get_checkin_session(sid)["task_status"] == expected
        assert state.db.get_alert(handoff["alert_id"])["resolved"] == (action == "complete")
        assert state.state.privacy_session_id == sid
    assert client.get("/api/pms/tasks?origin=checkin&status=all").json()["total"] == 1
    assert not moves(state)


@pytest.mark.parametrize("outcome", ["CANCELLED", "FAILED", "ABORTED", "UNDEFINED"])
def test_kiosk_never_prompts_for_an_unsuccessful_route(env, outcome):
    assert env.robot.goto_poi("self_checkin")["ok"]
    env.backend.complete_nav(state=outcome)
    wait_for(lambda: env.state.get_active_task() is None)
    assert not env.db.list_checkin_sessions()
    assert len(moves(env)) == 1
    assert not any(c["cmd"] == "play_tts" for c in env.backend.commands)


@pytest.mark.parametrize("patch", [{"task_id": 42}, {"task_id": True}, {"ok": False}, {"error": "TASK_CHANGED"}])
def test_wrong_arrival_receipt_cannot_start_checkin(env, monkeypatch, patch):
    monkeypatch.setattr(env.backend, "pnc_state", lambda tid: {"ok": True, "task_id": tid, "state": "SUCCEEDED", **patch})
    assert env.robot.goto_poi("self_checkin")["ok"]
    wait_for(lambda: env.state.get_active_task() is None)
    assert not env.db.list_checkin_sessions()
    assert len(moves(env)) == 1


def test_cached_success_is_insufficient_at_the_kiosk(env, monkeypatch):
    polled = threading.Event()
    cached = threading.Event()
    cached.set()

    def poll(tid):
        polled.set()
        return {"ok": True, "task_id": tid, "state": "SUCCEEDED", "cached": cached.is_set()}

    monkeypatch.setattr(env.backend, "pnc_state", poll)
    assert env.robot.goto_poi("self_checkin")["ok"]
    env.backend.complete_nav()
    assert polled.wait(1)
    time.sleep(0.04)
    assert not env.db.list_checkin_sessions()
    assert env.state.get_active_task()["phase"] == "NAVIGATING"
    cached.clear()
    wait_for(lambda: (env.state.get_active_task() or {}).get("kind") == "checkin")
    assert len(moves(env)) == 1


def test_stop_during_arrival_confirmation_neither_returns_nor_starts_an_assistant(env, monkeypatch):
    entered, finish = threading.Event(), threading.Event()
    original = env.robot._cancel_and_confirm

    def slow_receipt(tid):
        entered.set()
        assert finish.wait(3)
        return original(tid)

    monkeypatch.setattr(env.robot, "_cancel_and_confirm", slow_receipt)
    nav = env.robot.goto_poi("self_checkin", voice_session="guest")
    env.backend.complete_nav()
    assert entered.wait(2)
    try:
        stopped = env.robot.cancel_nav(owner_id=nav["owner_id"], return_origin=True)
        assert stopped["phase"] == "GUEST_STOPPING" and not stopped["returning_origin"]
    finally:
        finish.set()
    wait_for(lambda: env.state.get_active_task() is None)
    assert not env.db.list_checkin_sessions() and len(moves(env)) == 1


def test_paused_route_keeps_the_original_guest_after_a_fresh_resume(env):
    nav = env.robot.goto_poi("self_checkin", voice_session="guest")
    wait = env.robot.pause_nav(owner_id=nav["owner_id"])
    assert wait["phase"] == "WAITING_GUEST"
    assert not env.db.list_checkin_sessions()
    resumed = env.robot.resume_nav(wait["hold_id"], expected_revision=env.state.motion_revision)
    assert resumed["ok"] and resumed["task_id"] != nav["task_id"]
    env.backend.complete_nav(resumed["task_id"])
    wait_for(lambda: (env.state.get_active_task() or {}).get("kind") == "checkin")
    assert env.engine.handle_text("other", "好").intent == "checkin_busy"
    assert env.say("好").intent == "checkin_wait"
    assert [c["poi_id"] for c in moves(env)] == ["self_checkin", "self_checkin"]


class VoiceSink:
    def __init__(self, reject=None):
        self.reject = reject
        self.words = []
        self.transcripts = []

    def on_asr_final(self, event_id, text):
        self.transcripts.append(text)
        return self.reject != "asr"

    def on_interrupt(self, *args):
        pass

    def on_llm_item_delta(self, event_id, item_id, text):
        self.words.append(text)
        return self.reject != "delta"

    def on_llm_item_done(self, *args):
        return self.reject != "item"

    def on_llm_done(self, *args):
        return self.reject != "done"


def test_sdk_turns_are_final_same_session_once_and_no_personal_transcripts(env):
    sid = env.wf.start_checkin(voice_session="guest")["session"]["session_id"]
    sink = VoiceSink()
    voice = env.voice
    env.now[0] += 2
    assert voice.handle_audio_commit("guest", "1", "好的", 8, sink) == "replied"
    assert sink.words == [PROMPTS["scan_id"]["zh"]]
    assert voice.handle_audio_commit("guest", "1", "好的", 8, sink) == "ignored_duplicate"
    env.now[0] += 12
    assert voice.handle_audio_commit("guest", "2", "刷脸", 8, sink, final_confirmed=False) == "ignored_partial"
    assert not env.state.privacy_session_id
    stale = voice._route_context()
    assert voice.handle_audio_commit("guest", "2", "刷脸", 8, sink) == "replied"
    assert env.state.privacy_session_id == sid
    env.now[0] += 12
    assert voice.handle_audio_commit("guest", "3", "刷脸结束了", 8, sink, captured_route=stale) == "ignored_superseded"
    assert voice.handle_audio_commit("guest", "4", "刷脸结束了", 8, sink, captured_during_tts=True) == "ignored_echo"
    assert voice.handle_audio_commit("guest", "5", "刷脸结束了", 8, VoiceSink("asr")) == "ignored_asr_final"
    assert voice.handle_audio_commit("guest", "6", "入住人信息为测试代称", 8, sink) == "replied"
    assert env.state.privacy_session_id == sid
    assert set(sink.transcripts) == {"自助入住陪护"}
    assert "测试代称" not in str([env.db.list_dialogue_turns(), env.db.list_events(), env.backend.commands])
    env.now[0] += 12
    assert voice.handle_audio_commit("guest", "7", "刷脸结束了", 8, sink) == "replied"
    env.now[0] += 12
    assert voice.handle_audio_commit("guest", "8", "已取到房卡", 8, sink) == "replied"
    assert sink.words[-1] == PROMPTS["elevator_offer"]["zh"]
    assert voice.handle_audio_commit("guest", "9", "好", 8, sink, final_confirmed=False) == "ignored_partial"
    assert not moves(env)
    env.now[0] += 12
    assert voice.handle_audio_commit("guest", "9", "好", 8, sink) == "replied"
    assert len(moves(env)) == 1 and sink.words[-1] == PROMPTS["guide"]["zh"]
    assert sum(c["cmd"] == "play_tts" for c in env.backend.commands) == 1


@pytest.mark.parametrize("reject", ["delta", "item", "done", "failed", "interrupted"])
def test_sdk_rejected_or_interrupted_offer_does_not_authorize_motion(env, reject):
    env.wf.start_checkin()
    env.now[0] += 3
    result = env.voice.process_text_event("guest", "1", "我拿到房卡了", VoiceSink(reject))
    if reject in ("failed", "interrupted"):
        assert result == "replied"
        env.voice.handle_state("guest", "1", "tts_status", {"state": reject})
    else:
        assert result == "error"
    env.now[0] += 12
    assert env.say("好的").reply == PROMPTS["offer_again"]["zh"]
    assert not moves(env)


@pytest.mark.parametrize("reject", ["delta", "item", "done", "failed", "interrupted"])
@pytest.mark.parametrize("words,seconds", [("等我一下", 60), ("我拿到房卡了", 15)])
def test_failed_announcement_after_arrival_disables_return_for_this_visit(env, reject, words, seconds):
    s = arrive_at_kiosk(env)
    env.now[0] += 3
    result = env.voice.process_text_event("guest", "request", words, VoiceSink(reject))
    if reject in ("failed", "interrupted"):
        assert result == "replied"
        env.voice.handle_state("guest", "request", "tts_status", {"state": reject})
    else:
        assert result == "error"
    visit = env.wf.list_checkin_sessions()[0]
    assert visit["prompt_unconfirmed"] and not visit["return_on_end"]
    env.now[0] += seconds
    assert env.wf.check_checkin_timeouts() == [s["session_id"]]
    assert not env.state.get_active_task() and len(moves(env)) == 1


def test_replayed_prompt_is_not_invalidated_by_an_older_sdk_failure(env):
    s = arrive_at_kiosk(env)
    env.now[0] += 3
    assert env.voice.process_text_event("guest", "old", "我拿到房卡了", VoiceSink()) == "replied"
    env.voice.handle_state("guest", "old", "tts_status", {"state": "failed"})
    row = env.wf.list_checkin_sessions()[0]
    assert row["prompt_unconfirmed"] and not row["return_on_end"]
    assert env.wf.repeat_checkin(s["session_id"], version=row["version"])["spoken"]
    env.voice.handle_state("guest", "old", "tts_status", {"state": "interrupted"})
    row = env.wf.list_checkin_sessions()[0]
    assert not row["prompt_unconfirmed"] and row["return_on_end"]
    assert env.say("好").intent == "guide"
    assert [c["poi_id"] for c in moves(env)] == ["self_checkin", "elevator"]


def test_rejected_voice_receipt_during_preflight_prevents_a_late_return(env, monkeypatch):
    arrive_at_kiosk(env)
    env.now[0] += 3
    assert env.voice.process_text_event("guest", "wait", "请多等一会儿", VoiceSink()) == "replied"
    original = env.robot.check_kiosk_return

    def fail_before_commit(owner):
        original(owner)
        env.voice.handle_state("guest", "wait", "tts_status", {"state": "failed"})

    monkeypatch.setattr(env.robot, "check_kiosk_return", fail_before_commit)
    env.now[0] += 60
    assert env.wf.check_checkin_timeouts()
    assert not env.state.get_active_task() and len(moves(env)) == 1


@pytest.mark.parametrize("interruption", ["expired", "wait", "question", "emergency", "capture", "revoked"])
def test_stale_short_answer_never_departs_but_explicit_named_request_can(env, interruption):
    # Keep the conversation open past the independent 20 s consent window.
    env.wf.update_checkin_settings(default_mode="quick", quick_sec=30, assisted_sec=60, revision=1)
    env.wf.start_checkin()
    env.say("拿到房卡了")
    captured = env.now[0]
    if interruption == "expired":
        env.now[0] += 20
    elif interruption == "wait":
        env.say("先别走")
    elif interruption == "question":
        env.say("电梯在哪里")
    elif interruption == "emergency":
        assert env.say("有人晕倒了").intent == "emergency"
    elif interruption == "capture":
        captured -= 0.1
    else:
        env.state.invalidate_motion_requests()
    env.engine.handle_text("guest", "好的", captured_at=captured)
    assert not moves(env)
    assert env.state.get_active_task()["step"] == "elevator_offer"
    assert env.say("请带我去电梯口").intent == "guide"
    assert len(moves(env)) == 1


def test_dashboard_only_conversation_does_not_entrust_a_bystanders_yes(env):
    sid = env.wf.start_checkin()["session"]["session_id"]
    for _ in range(4):
        env.wf.advance_checkin(sid, confirmed=True)
    assert env.say("好").intent == "checkin_offer_again"
    assert not moves(env)
    assert env.say("再说一遍").intent == "checkin_elevator_offer"
    assert env.say("好").intent == "guide"
    assert len(moves(env)) == 1


@pytest.mark.parametrize("point", ["while_saving", "after_release", "before_dispatch"])
def test_brake_invalidates_departure_even_during_offer_commit(env, monkeypatch, point):
    env.wf.start_checkin()
    env.say("已取到房卡")
    original = env.state.publish_event
    interrupted = threading.Event()

    def publish(category, name, payload=None):
        if point == "after_release" and name == "active_task_changed" and payload.get("active_task") is None:
            interrupted.set()
            env.robot.cancel_nav(return_origin=False)
        elif point == "before_dispatch" and name == "step_changed" and payload.get("status") == "completed":
            interrupted.set()
            env.robot.cancel_nav(return_origin=False)
        return original(category, name, payload)

    upsert = env.db.upsert_checkin_session

    def save(**kwargs):
        if point == "while_saving" and kwargs["status"] == "completed":
            interrupted.set()
            env.robot.cancel_nav(return_origin=False)
        return upsert(**kwargs)

    monkeypatch.setattr(env.state, "publish_event", publish)
    monkeypatch.setattr(env.db, "upsert_checkin_session", save)
    result = env.say("好的")
    assert interrupted.is_set() and result.intent == "checkin_blocked"
    assert not moves(env)


def test_simultaneous_voice_and_staff_commands_have_one_winner(env):
    sid = env.wf.start_checkin()["session"]["session_id"]
    task = env.state.get_active_task()
    rev = env.state.motion_revision
    gate = threading.Barrier(12, timeout=5)

    def advance(i):
        gate.wait()
        if i % 2:
            return env.wf.advance_checkin(sid, version=1)
        return env.wf.checkin_voice(task, "guest", "下一步", "zh", revision=rev)

    with ThreadPoolExecutor(max_workers=12) as pool:
        replies = list(pool.map(advance, range(12)))
    assert sum(r["ok"] for r in replies) == 1
    assert env.db.get_checkin_session(sid)["version"] == 2
    assert env.state.get_active_task()["step"] == "scan_id"
    assert not moves(env)


@pytest.mark.parametrize("action", ["help", "depart"])
def test_mass_duplicate_commands_cannot_duplicate_a_ticket_or_navigation(env, action):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("已取到房卡")
    task, rev = env.state.get_active_task(), env.state.motion_revision
    gate = threading.Barrier(12, timeout=5)

    def request(_):
        gate.wait()
        return env.wf.checkin_voice(task, "guest", "找前台" if action == "help" else "好", "zh", revision=rev)

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(request, range(12)))
    assert sum(r["ok"] for r in results) == 1
    assert len(moves(env)) == int(action == "depart")
    assert len(env.db.list_alerts()) == int(action == "help")
    assert len(env.db.list_pms_tasks("embedded_sqlite", origin="checkin")) == int(action == "help")
    assert env.db.get_checkin_session(sid)["version"] == 3


def test_face_hold_cannot_be_preempted_by_a_manual_program_or_a_stray_legacy_owner(env):
    env.wf.start_checkin()
    env.say("刷脸")
    assert env.wf.start_program("prog_lobby_solo_dance")["error"] == "CHECKIN_PRIVACY"
    assert not env.state.acquire_task({"kind": "program"}, TaskPriority.PROGRAM)[0]
    assert env.robot.perform_gesture("solo_dance_01", priority=TaskPriority.PROGRAM)["error"] == "CHECKIN_PRIVACY"
    assert env.robot.play_arrival_mcap("point.mcap")["error"] == "CHECKIN_PRIVACY"
    assert not env.robot.goto_poi("welcome_origin", priority=TaskPriority.PROGRAM)["ok"]
    assert env.say("不用了").intent == "checkin_privacy_closed"
    assert env.say("刷脸结束了").intent == "checkin_privacy_closed"
    assert env.state.privacy_session_id
    assert not moves(env)


@pytest.mark.parametrize("unsafe", [{"charging": True}, {"estop": True}, {"pose": {"floor": "2F"}},
                                    {"localization_ok": False}, {"battery_pct": 10}])
def test_departure_rechecks_motion_safety_without_background_retry(env, unsafe):
    env.wf.start_checkin()
    env.say("我拿到房卡了")
    before = dict(env.backend.mock_telemetry)
    env.backend.mock_telemetry.update(unsafe)
    assert env.say("好的").intent == "checkin_blocked"
    env.backend.mock_telemetry.update(before)
    env.now[0] += 10
    env.wf.tick_schedules()
    assert not moves(env)


def test_stationary_evidence_is_required_at_arrival_and_privacy_entry(env):
    assert env.robot.goto_poi("self_checkin")["ok"]
    env.backend.mock_telemetry["stationary"] = False
    env.backend.complete_nav()
    wait_for(lambda: (env.state.get_active_task() or {}).get("phase") == "STOP_UNCONFIRMED")
    assert not env.db.list_checkin_sessions()
    assert len(moves(env)) == 1
    assert not any(c.get("text") == PROMPTS["welcome_kiosk"]["zh"] for c in env.backend.commands)


def test_custom_coordinate_named_like_the_kiosk_cannot_claim_a_kiosk_arrival(env):
    assert env.robot.goto_pose(2.0, 2.0, label="临时点位", waypoint_id="self_checkin")["ok"]
    task = env.state.get_active_task()
    assert task["waypoint_id"] == "self_checkin" and task["poi_id"] != "self_checkin"
    env.backend.complete_nav()
    wait_for(lambda: env.state.get_active_task() is None)
    assert not env.db.list_checkin_sessions() and len(moves(env)) == 1
    assert not any(c.get("text") == PROMPTS["welcome_kiosk"]["zh"] for c in env.backend.commands)


def test_coordinate_navigation_is_blocked_during_and_after_verification_cancellation(env):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("正在刷脸")
    for cancelled in (False, True):
        if cancelled:
            env.say("不用了")
        assert env.state.privacy_session_id == sid
        assert env.robot.goto_pose(2.0, 2.0, label="临时点位")["error"] == "CHECKIN_PRIVACY"
        assert not moves(env)


def test_unconfirmed_stationary_at_privacy_entry_guards_motion_and_alerts(env):
    env.wf.start_checkin()
    env.backend.mock_telemetry["stationary"] = False
    for phrase in ("要刷脸", "再说一遍", "等一下", "刷脸结束了"):
        reply = env.say(phrase)
        assert reply.intent == "checkin_blocked" and reply.reply == PROMPTS["stop_unconfirmed"]["zh"]
    assert env.state.motion_paused and env.state.privacy_session_id
    assert any(a["code"] == "CHECKIN_STOP_UNCONFIRMED" for a in env.db.list_alerts())
    session = env.wf.list_checkin_sessions()[0]
    assert session["prompt"] == PROMPTS["stop_unconfirmed"]["zh"]
    assert session["step"] == "face_verify" and session["privacy_hold"]
    env.state.set_motion_paused(False)
    assert env.say("刷脸结束了").intent == "checkin_blocked"
    assert env.state.privacy_session_id
    env.state.set_motion_paused(True)
    stopped = env.db.get_checkin_session(session["session_id"])
    assert env.wf.release_privacy(stopped["session_id"], stopped["version"])["ok"]
    assert env.state.motion_paused and not env.state.privacy_session_id
    assert not moves(env)


def test_unconfirmed_stop_survives_handoff_restart_and_separate_pause_reset(tmp_path):
    path = tmp_path / "stop.sqlite3"
    with companion(path) as e:
        sid = e.wf.start_checkin()["session"]["session_id"]
        e.backend.mock_telemetry["stationary"] = False
        assert e.say("正在刷脸").intent == "checkin_blocked"
        assert e.state.snapshot()["privacy_stop_unconfirmed"]
        assert e.say("请联系前台").intent == "checkin_blocked"
        assert e.db.get_checkin_session(sid)["stop_unconfirmed"] is True
    with companion(path) as e:
        assert e.state.motion_paused and e.state.unconfirmed_privacy_session == sid
        assert e.say("刷脸结束了").reply == PROMPTS["stop_unconfirmed"]["zh"]
        e.state.set_motion_paused(False)
        assert e.state.snapshot()["privacy_stop_unconfirmed"] and not e.robot.goto_poi("elevator")["ok"]
        assert e.say("找前台").reply.startswith(PROMPTS["stop_unconfirmed"]["zh"])
        assert len(e.db.list_pms_tasks("embedded_sqlite")) == 1
        saved = e.db.get_checkin_session(sid)
        assert e.wf.release_privacy(sid, saved["version"])["ok"]
        assert not e.state.snapshot()["privacy_stop_unconfirmed"] and not e.db.get_checkin_session(sid)["stop_unconfirmed"]
        assert not moves(e)
    with companion(path) as e:
        assert not e.state.privacy_session_id and not e.state.unconfirmed_privacy_session
        assert not e.state.motion_paused and not moves(e)


@pytest.mark.parametrize("delivery", ["delivered", "offline"])
def test_stop_warning_precedes_truthful_ticket_receipt_on_verification_fault(env, delivery):
    if delivery == "offline":
        def unavailable(*args):
            raise OSError("simulated staff ledger outage")

        env.wf._ticket = unavailable
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.backend.mock_telemetry["stationary"] = False
    for phrase in ("刷脸失败，请联系前台", "请再联系一下前台"):
        reply = env.say(phrase)
        assert reply.reply.startswith(PROMPTS["stop_unconfirmed"]["zh"])
        assert PROMPTS["pending" if delivery == "offline" else "handoff"]["zh"] in reply.reply
        assert env.state.motion_paused and env.state.privacy_session_id == sid
        assert env.db.get_checkin_session(sid)["status"] == "handoff"
        assert len(env.db.list_pms_tasks("embedded_sqlite")) == int(delivery == "delivered")
    assert not moves(env)


def test_privacy_probe_precedes_event_delivery_and_survives_event_failure(env, monkeypatch):
    sid = env.wf.start_checkin()["session"]["session_id"]
    probe = threading.Event()
    original = env.robot._cancel_and_confirm

    def observe(task_id):
        assert env.state.privacy_session_id == sid
        original(task_id)
        probe.set()

    def fail(*args, **kwargs):
        assert probe.is_set()
        raise OSError("simulated event outage")

    with monkeypatch.context() as patch:
        patch.setattr(env.robot, "_cancel_and_confirm", observe)
        patch.setattr(env.db, "record_event", fail)
        with pytest.raises(OSError, match="event outage"):
            env.say("我要刷脸")
    assert env.state.privacy_session_id == sid
    assert env.wf.list_checkin_sessions()[0]["prompt"] == PROMPTS["face_verify"]["zh"]
    assert env.say("再说一遍").intent == "checkin_face_verify"
    assert not moves(env)


def test_failed_pause_write_is_retried_without_reactivating_a_revoked_owner(env, monkeypatch):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("我要刷脸")

    def fail(**kwargs):
        raise OSError("simulated cancellation outage")

    with monkeypatch.context() as patch:
        patch.setattr(env.db, "upsert_checkin_session", fail)
        env.state.set_motion_paused(True)
    assert not env.state.get_active_task()
    env.wf.tick_schedules()
    saved = env.db.get_checkin_session(sid)
    assert saved["status"] == "cancelled" and saved["privacy_hold"]
    assert env.state.motion_paused and env.state.privacy_session_id == sid
    assert env.say("叫前台").intent == "checkin_handoff"
    assert not moves(env)


@pytest.mark.parametrize("step", ["welcome_kiosk", "scan_id", "face_verify", "take_card", "elevator_offer"])
def test_unclean_restart_cannot_lose_an_uncommitted_hold_or_replay_a_departure(tmp_path, step):
    path = tmp_path / "orphan.sqlite3"
    db = Database(path)
    db.open()
    db.upsert_checkin_session(session_id="orphan", guest_label="宾客", lang="zh",
                              step=step, status="active", privacy_hold=False)
    db.close()
    with companion(path) as e:
        saved = e.db.get_checkin_session("orphan")
        assert saved["status"] == "cancelled" and saved["privacy_hold"]
        assert not e.state.get_active_task() and e.state.privacy_session_id == "orphan"
        assert e.say("好的").intent == "checkin_privacy_closed"
        assert not e.robot.goto_poi("elevator")["ok"]
        assert e.wf.release_privacy("orphan", saved["version"])["ok"]
        assert not e.state.privacy_session_id and not moves(e)


def test_clean_shutdown_outside_verification_does_not_create_a_hold(tmp_path):
    path = tmp_path / "clean.sqlite3"
    with companion(path) as e:
        sid = e.wf.start_checkin()["session"]["session_id"]
        e.say("拿到房卡了")
    with companion(path) as e:
        assert e.db.get_checkin_session(sid)["status"] == "cancelled"
        assert not e.state.privacy_session_id and not e.state.get_active_task() and not moves(e)


@pytest.mark.parametrize("action", ["timeout", "cancel", "help", "progress", "preempt"])
def test_write_failure_entering_privacy_never_makes_a_stale_row_an_unlock(tmp_path, monkeypatch, action):
    path = tmp_path / "privacy.sqlite3"
    with companion(path) as e:
        sid = e.wf.start_checkin()["session"]["session_id"]
        e.say("好的")

        def fail(**kwargs):
            raise OSError("simulated write failure")

        with monkeypatch.context() as patch:
            patch.setattr(e.db, "upsert_checkin_session", fail)
            with pytest.raises(OSError, match="simulated write"):
                e.say("要刷脸")
        assert e.state.motion_paused and e.state.privacy_session_id == sid
        assert e.db.get_checkin_session(sid)["step"] == "scan_id"
        e.state.set_motion_paused(False)
        assert not e.robot.goto_poi("elevator")["ok"]
        if action == "timeout":
            e.now[0] += 121
            assert e.wf.check_checkin_timeouts() == [sid]
        elif action == "cancel":
            e.wf.cancel_checkin(sid)
        elif action == "preempt":
            e.state.set_motion_paused(True)
        elif action == "help":
            assert e.say("叫前台").intent == "checkin_handoff"
        else:
            assert e.say("刷脸结束了").intent == "checkin_face_verify"
        assert e.db.get_checkin_session(sid)["privacy_hold"]
        assert e.state.privacy_session_id == sid and not moves(e)
    with companion(path) as e:
        assert e.state.privacy_session_id == sid
        assert not e.robot.goto_poi("elevator")["ok"]
        v = e.db.get_checkin_session(sid)["version"]
        assert e.wf.release_privacy(sid, v)["ok"]


def test_new_manual_checkin_respects_global_pause(env):
    env.state.set_motion_paused(True)
    assert env.wf.start_checkin()["error"] == "MOTION_PAUSED"
    assert env.state.motion_paused and not env.db.list_checkin_sessions()


@pytest.mark.parametrize("speech", ["muted", "refused", "started", "unavailable"])
def test_silent_arrival_keeps_the_question_visible_to_all_operators_until_replayed(env, monkeypatch, speech):
    def play(*args, **kwargs):
        if speech == "unavailable":
            raise OSError("simulated speaker failure")
        return {"ok": True, "accepted": speech != "refused", "status": "STARTED" if speech == "started" else "FINISHED"}

    with monkeypatch.context() as patch:
        patch.setattr(env.backend, "play_tts", play)
        env.state.proactive_muted = speech == "muted"
        assert env.robot.goto_poi("self_checkin", lang="ja")["ok"]
        env.backend.complete_nav()
        wait_for(lambda: any(event["name"] == "prompt_unconfirmed" for event in env.db.list_events()))
        record = env.wf.list_checkin_sessions()[0]
        assert record["status"] == "active" and record["prompt_unconfirmed"]
        assert record["prompt"] == PROMPTS["welcome_kiosk"]["ja"]
        assert len(moves(env)) == 1
    env.state.proactive_muted = False
    repeated = env.wf.repeat_checkin(record["session_id"], version=record["version"])
    assert repeated["spoken"] and repeated["prompt"] == record["prompt"]
    assert not env.wf.list_checkin_sessions()[0]["prompt_unconfirmed"]
    assert len(moves(env)) == 1


def test_late_audio_failure_does_not_overwrite_a_newer_guest_turn(env, monkeypatch):
    entered, finish = threading.Event(), threading.Event()

    def delayed(*args, **kwargs):
        entered.set()
        assert finish.wait(3)
        return {"ok": False, "accepted": False}

    monkeypatch.setattr(env.backend, "play_tts", delayed)
    with ThreadPoolExecutor(max_workers=2) as pool:
        opening = pool.submit(env.wf.start_checkin)
        try:
            assert entered.wait(2)
            reply = pool.submit(env.say, "好的")
            wait_for(lambda: env.state.get_active_task()["step"] == "scan_id")
        finally:
            finish.set()
        assert opening.result(timeout=2)["spoken"] is False
        assert reply.result(timeout=2).intent == "checkin_scan_id"
    assert not env.wf.list_checkin_sessions()[0]["prompt_unconfirmed"]
    assert not any(event["name"] == "prompt_unconfirmed" for event in env.db.list_events())


def test_dashboard_unfinished_tts_does_not_authorize_short_assent(env, monkeypatch):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("好的")
    env.say("刷脸结束了")
    monkeypatch.setattr(env.backend, "play_tts", lambda *a, **kw: {"ok": True, "accepted": True, "status": "STARTED"})
    result = env.wf.advance_checkin(sid, confirmed=True)
    assert result["ok"] and result["spoken"] is False
    assert env.say("好的").intent == "checkin_offer_again"
    assert not moves(env)


@pytest.mark.parametrize("overlap", ["aimdk", "sdk", "retrigger", "chunk", "final_chunk"])
@pytest.mark.parametrize("guard", [True, False])
def test_delayed_audio_that_overlaps_a_prompt_cannot_lift_privacy(env, overlap, guard):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.say("刷脸")
    env.now[0] += 5
    env.voice.settings.ignore_while_speaking = guard
    sink = VoiceSink()

    def finish(final_chunk):
        env.now[0] += 15
        return "刷脸结束了", 45.0, 640

    session = SimpleNamespace(final_confirmed=True, total_bytes=640, start=lambda: None,
                              append=lambda buf: None, finish=finish, abort=lambda: None)
    cb = env.voice._build_audio_callback(None, SimpleNamespace(create_session=lambda sample_rate: session))

    def audio(flag, buf=bytes(640)):
        cb.on_request("guest", "audio", flag, buf, None, sink)

    if overlap == "aimdk":
        env.voice.notify_external_tts(PROMPTS["face_verify"]["zh"])
    elif overlap in ("sdk", "retrigger"):
        env.voice.handle_state("guest", "tts", "tts_status", {"state": "playing"})
        env.now[0] += 2
    audio(0)
    if overlap in ("sdk", "retrigger"):
        env.voice.handle_state("guest", "tts", "tts_status", {"state": "finished"})
        env.now[0] += 5
    if overlap == "retrigger":
        audio(0, b"")
    if overlap in ("chunk", "final_chunk"):
        env.voice.notify_external_tts(PROMPTS["face_verify"]["zh"])
    if overlap == "chunk":
        audio(1)
    if overlap != "final_chunk":
        env.now[0] += 15
    audio(2)
    assert env.state.privacy_session_id == sid
    assert not sink.words and not moves(env)
    assert env.voice.handle_audio_commit("guest", "next", "刷脸结束了", 5, sink) == "replied"
    assert not env.state.privacy_session_id


def test_previous_navigation_acknowledgment_cannot_answer_the_kiosk_question(env):
    sink = VoiceSink()
    assert env.voice.process_text_event("guest", "wish", "我要办理入住", sink) == "replied"
    env.now[0] += 12
    assert env.voice.process_text_event("guest", "yes", "好的", sink) == "replied"
    env.backend.complete_nav()
    wait_for(lambda: any(c.get("text") == PROMPTS["welcome_kiosk"]["zh"] for c in env.backend.commands))
    env.now[0] += 12
    assert env.voice.process_text_event("guest", "yes", "好的", sink) == "ignored_duplicate"
    assert env.state.get_active_task()["step"] == "welcome_kiosk"


def test_dashboard_cancellation_at_last_voice_boundary_keeps_the_transcript_private(env, monkeypatch):
    sid = env.wf.start_checkin()["session"]["session_id"]
    env.now[0] += 12
    sink = VoiceSink()
    original = env.engine.handle_text

    def end_before_dispatch(*args, **kwargs):
        assert env.wf.cancel_checkin(sid)["ok"]
        return original(*args, **kwargs)

    monkeypatch.setattr(env.engine, "handle_text", end_before_dispatch)
    assert env.voice.handle_audio_commit("guest", "delayed", "测试代称的入住步骤", 10, sink) == "ignored_noise"
    assert sink.transcripts == ["自助入住陪护"] and not sink.words
    assert "测试代称" not in str([env.engine._get_history("guest"), env.db.list_dialogue_turns(), env.db.list_events()])
    assert not moves(env)


def test_emergency_speech_does_not_wait_for_privacy_poll_or_record_a_transcript(env, monkeypatch):
    sid = env.wf.start_checkin()["session"]["session_id"]
    entered, release = threading.Event(), threading.Event()
    original = env.robot._cancel_and_confirm

    def delayed(task_id):
        entered.set()
        assert release.wait(5)
        return original(task_id)

    monkeypatch.setattr(env.robot, "_cancel_and_confirm", delayed)
    sink = VoiceSink()
    with ThreadPoolExecutor(max_workers=2) as pool:
        entering = pool.submit(env.say, "刷脸")
        assert entered.wait(2)
        try:
            rescue = pool.submit(env.voice.handle_audio_commit, "guest", "rescue", "测试代称说有人晕倒了", 9, sink)
            assert rescue.result(timeout=1) == "replied"
            wait_for(lambda: sink.transcripts, timeout=1)
            assert sink.transcripts == ["自助入住陪护"]
            assert "120" in "".join(sink.words)
        finally:
            release.set()
        assert entering.result(timeout=2).intent == "checkin_face_verify"
    wait_for(lambda: any(t["intent"] == "emergency" for t in env.db.list_dialogue_turns()))
    assert "测试代称" not in str([env.engine._get_history("guest"), env.db.list_dialogue_turns(), env.db.list_events()])
    assert env.state.privacy_session_id == sid and not moves(env)
