"""Voice route decisions through the same final-transcript callback as the robot."""

from dataclasses import replace
import threading

import pytest

from hotel_bot.dialogue.models import ToolCall
from hotel_bot.robot.backend import RobotBackendError
from test_dispatch_routes import OTHER, station  # noqa: F401 - synthetic two-map fixture
from test_voice_nav_regressions import _build_env, _FakeVoiceResponse, _wait_until


@pytest.fixture
def voice():
    now = [100.0]
    calls = []

    def offline(*args):
        calls.append(True)
        return "普通对话", [], 0

    _, engine, robot, backend, state, db, adapter = _build_env(
        clock=lambda: now[0], llm_caller=offline, return_chat_idle_sec=30, return_chat_max_hold_sec=60,
    )
    events = []

    def say(text, *, speaker="g", response=None, final=True, capture=None, wait=True, event=None):
        response = response or _FakeVoiceResponse()
        events.append(response)
        status = adapter.handle_audio_commit(
            speaker, event or str(len(events)), text, 10, response,
            captured_route=capture or adapter._route_context(), final_confirmed=final,
        )
        if wait and status == "replied":
            assert _wait_until(lambda: response.done == 1), (text, response.deltas)
        return "".join(response.deltas)

    try:
        yield say, engine, robot, backend, state, adapter, now, calls
    finally:
        robot.shutdown()
        db.close()


def destinations(backend):
    return [c["poi_id"] for c in backend.commands if c["cmd"] == "navigate"]


@pytest.mark.parametrize("origin", ["front_desk", "welcome_origin"])
@pytest.mark.parametrize("phrase", [
    "停", "停一下", "请停在原地", "你先停一下等我拿个东西", "你先停一下，等我拿个东西",
    "慢一点", "你慢点儿我没跟上", "慢点，我跟不上了", "你先别回去", "你先不要回去",
    "小森小森，先别返航", "诶等我一下", "等一下我去拿东西", "我朋友还没跟上",
    "你先停一下我接个电话", "停一下等我打个电话", "停一下我没听清", "先停一下再说",
])
def test_hold_never_falls_into_timed_chat(voice, origin, phrase):
    say, _, robot, backend, state, _, _, calls = voice
    robot.goto_poi(origin)
    assert "停稳" in say(phrase)
    assert state.get_active_task()["phase"] == "WAITING_GUEST"
    assert destinations(backend) == [origin] and not calls


@pytest.mark.parametrize("phrase", ["停止带路", "取消带路", "取消并返航", "我想取消带路", "取消带路并返航"])
def test_outbound_cancel_returns_once_after_braking(voice, phrase):
    say, _, robot, backend, _, _, _, calls = voice
    old = robot.goto_poi("front_desk")
    assert "迎宾" in say(phrase)
    assert backend.nav_states[old["task_id"]] == "CANCELLED"
    assert destinations(backend) == ["front_desk", "welcome_origin"]
    assert "结束" in say("取消返航")
    assert robot.navigation_mode() == "idle" and len(backend.nav_states) == 2 and not calls


@pytest.mark.parametrize("phrase", ["停止带路", "取消带路"])
def test_explicit_cancel_after_a_confirmed_voice_pause(voice, phrase):
    say, _, robot, backend, _, _, _, _ = voice
    robot.goto_poi("front_desk")
    say("停一下")
    assert "迎宾" in say(phrase)
    assert destinations(backend) == ["front_desk", "welcome_origin"]


@pytest.mark.parametrize("phrase", [
    "原地结束", "原地结束，不返航", "到这就行了", "就到这儿吧", "剩下的我自己走", "我们自己走吧",
    "停止带路，不要回去", "取消带路，不返航", "麻烦你取消带路，不要回去", "请你停止带路后不要返航", "停止",
    "停止带路不用回迎宾点", "取消带路，原地结束", "停止带路，就在这里结束", "取消带路，别动",
])
@pytest.mark.parametrize("origin", ["front_desk", "welcome_origin"])
def test_explicit_end_has_no_follow_on_motion(voice, phrase, origin):
    say, _, robot, backend, state, _, _, calls = voice
    robot.goto_poi(origin)
    assert "结束" in say(phrase)
    assert state.get_active_task() is None and not calls and destinations(backend) == [origin]


@pytest.mark.parametrize("phrase", [
    "继续返航", "好，继续返航", "麻烦你继续返航吧", "你继续返航吧", "我准备好了，继续返航",
    "继续回去吧", "你回去吧", "你可以回去了", "接着回去吧", "回迎宾点吧", "继续回迎宾点",
])
def test_return_phrases_never_resume_outbound(voice, phrase):
    say, _, robot, backend, state, _, _, calls = voice
    robot.goto_poi("front_desk")
    say("停")
    assert "原路线" in say(phrase)
    assert state.get_active_task()["phase"] == "WAITING_GUEST" and not calls
    assert destinations(backend) == ["front_desk"]
    say("停止")
    robot.goto_poi("welcome_origin")
    say("暂停返航")
    assert "迎宾" in say(phrase)
    assert robot.navigation_mode() == "returning" and not calls
    assert destinations(backend) == ["front_desk", "welcome_origin", "welcome_origin"]


@pytest.mark.parametrize("phrase", ["你继续返航吧", "麻烦你继续返航吧", "好，继续返航", "你可以回去了"])
def test_return_after_chat_respects_direction(voice, phrase):
    say, _, robot, backend, _, _, _, calls = voice
    robot.goto_poi("welcome_origin")
    assert robot.pause_return_for_chat()["ok"]
    assert "迎宾" in say(phrase)
    assert _wait_until(lambda: robot.navigation_mode() == "returning")
    assert destinations(backend) == ["welcome_origin", "welcome_origin"] and not calls


def test_continue_guiding_does_not_mean_return(voice):
    say, _, robot, backend, _, _, _, calls = voice
    robot.goto_poi("welcome_origin")
    say("停一下")
    assert "返航" in say("继续带路")
    assert robot.navigation_mode() == "waiting_guest" and not calls
    assert destinations(backend) == ["welcome_origin"]


@pytest.mark.parametrize("phrase", [
    "改去洗手间", "小森小森，改去洗手间", "我想改去洗手间", "改成去洗手间",
    "不去前台了，带我去洗手间", "不要去前台了改去洗手间", "停一下带我去洗手间",
    "停一下，带我去洗手间", "换个地方，带我去洗手间", "小森小森，带我去洗手间",
])
def test_spoken_redirect_requires_a_separate_delivered_question(voice, phrase):
    say, _, robot, backend, state, _, now, calls = voice
    original = robot.goto_poi("front_desk")
    reply = say(phrase)
    assert "洗手间" in reply and "？" in reply and "停稳" in reply
    assert backend.nav_states == {original["task_id"]: "CANCELLED"}
    assert state.get_active_task()["phase"] == "WAITING_GUEST"
    now[0] += 5
    assert "洗手间" in say("对")
    assert destinations(backend) == ["front_desk", "restroom"] and not calls
    assert state.get_active_task()["owner_id"] == original["owner_id"]
    say("对")
    assert destinations(backend) == ["front_desk", "restroom"]


@pytest.mark.parametrize("origin", ["front_desk", "welcome_origin"])
def test_dining_redirect_names_guest_destination_and_physical_stop(voice, origin):
    say, _, robot, backend, state, _, now, calls = voice
    robot.goto_poi(origin)
    reply = say("改去云禾中餐厅")
    assert "云禾" in reply and "电梯" in reply and "？" in reply
    now[0] += 6
    say("确认改带")
    assert state.get_active_task()["dining_id"] == "yunhe"
    assert destinations(backend) == [origin, "elevator"] and not calls


@pytest.mark.parametrize("case", [
    "other", "stale", "timeout", "partial", "partial_request", "decline", "new_stop", "talk",
    "takeover", "muted", "output", "early", "charge", "ambiguous", "echo",
])
def test_redirect_never_grants_movement_on_incomplete_or_superseded_turn(voice, case):
    say, _, robot, backend, state, adapter, now, _ = voice
    robot.goto_poi("front_desk")
    if case == "muted":
        state.proactive_muted = True
    response = _FakeVoiceResponse()
    if case == "output":
        response.on_vlm_item_done = lambda *args: False
    if case == "early":
        original = response.on_vlm_done
        def finish(*args):
            now[0] += 1
            original(*args)
        response.on_vlm_done = finish
    say("改去洗手间", response=response, final=case != "partial_request", event="request")
    assert robot.navigation_mode() == "waiting_guest"
    saved = adapter._route_context()
    if case == "early":
        saved = replace(saved, captured_at=saved.captured_at - 0.5)
    now[0] += 21 if case == "timeout" else 5
    if case == "new_stop":
        say("停一下", wait=False)
    if case == "stale":
        state.invalidate_motion_requests()
    if case == "decline":
        assert "原路线" in say("不改了")
    if case == "talk":
        say("早餐几点")
    if case == "takeover":
        robot.pause_nav(reason="dashboard", owner_id=state.get_active_task()["owner_id"])
    if case == "charge":
        backend.mock_telemetry["charging"] = True
    if case == "echo":
        adapter.notify_external_tts("您刚才说的是确认改带。")
    say("走吧" if case == "ambiguous" else "确认改带" if case == "echo" else "对",
        speaker="other" if case == "other" else "g", final=case != "partial",
        capture=saved if case in ("early", "stale") else None)
    assert destinations(backend) == ["front_desk"] and robot.navigation_mode() == "waiting_guest"


def test_confirmation_and_request_events_cannot_be_replayed(voice):
    say, _, robot, backend, _, _, now, _ = voice
    robot.goto_poi("front_desk")
    say("改去洗手间", event="first-proposal")
    now[0] += 6
    say("改去洗手间", event="first-proposal")
    assert destinations(backend) == ["front_desk"]
    say("对", event="accepted")
    assert destinations(backend) == ["front_desk", "restroom"]
    # A redelivery may arrive with a fresh capture after the new leg started.
    now[0] += 6
    say("改去洗手间", event="first-proposal")
    assert robot.navigation_mode() == "outbound"
    assert destinations(backend) == ["front_desk", "restroom"]
    now[0] += 10
    say("改去前台")
    now[0] += 6
    say("对", event="accepted")
    assert robot.navigation_mode() == "waiting_guest"
    assert destinations(backend) == ["front_desk", "restroom"]


def test_reused_event_with_an_explicit_brake_still_stops_without_a_new_offer(voice):
    say, _, robot, backend, _, _, now, _ = voice
    robot.goto_poi("front_desk")
    say("改去洗手间", event="reused")
    now[0] += 6
    say("对")
    now[0] += 6
    reply = say("停一下带我去电梯", event="reused")
    assert "停稳" in reply and "电梯" not in reply
    now[0] += 6
    say("对")
    assert robot.navigation_mode() == "waiting_guest"
    assert destinations(backend) == ["front_desk", "restroom"]


@pytest.mark.parametrize("phase", ["idle", "held", "stale"])
def test_combined_pause_and_destination_never_skips_braking(voice, phase):
    say, _, robot, backend, _, adapter, _, _ = voice
    old = adapter._route_context()
    if phase != "idle":
        robot.goto_poi("front_desk")
    if phase == "held":
        say("停")
    say("停一下带我去洗手间", capture=old if phase == "stale" else None, wait=False)
    assert destinations(backend) == ([] if phase == "idle" else ["front_desk"])
    assert robot.navigation_mode() == ("idle" if phase == "idle" else "waiting_guest")


def test_idle_return_request_still_needs_confirmation(voice):
    say, _, robot, backend, _, _, now, _ = voice
    assert "确认" in say("回迎宾点吧")
    assert not destinations(backend)
    now[0] += 8
    say("好的")
    assert robot.navigation_mode() == "returning"
    assert destinations(backend) == ["welcome_origin"]


def test_late_brake_only_asks_after_verification(voice, monkeypatch):
    say, _, robot, backend, state, _, now, _ = voice
    robot.goto_poi("front_desk")
    entered, release = threading.Event(), threading.Event()
    cancel = backend.cancel_nav
    robot.nav_stop_timeout_sec = 1.5
    def slow(task_id):
        entered.set()
        assert release.wait(2)
        return cancel(task_id)
    monkeypatch.setattr(backend, "cancel_nav", slow)
    reply = _FakeVoiceResponse()
    try:
        say("改去洗手间", response=reply, wait=False)
        assert entered.wait(1)
        assert "洗手间" not in "".join(reply.deltas)
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
    finally:
        release.set()
    assert _wait_until(lambda: reply.done == 1)
    assert "洗手间" in "".join(reply.deltas)
    now[0] += 7
    say("是的")
    assert destinations(backend) == ["front_desk", "restroom"]


@pytest.mark.parametrize("phrase", [
    "不要停，继续走", "我没说停止", "不要取消带路", "如果我说改去洗手间会怎么样", "你们吃饭了吗",
])
def test_chatter_does_not_brake_empty_return(voice, phrase):
    say, _, robot, backend, _, _, _, calls = voice
    robot.goto_poi("welcome_origin")
    assert not say(phrase)
    assert robot.navigation_mode() == "returning" and not calls
    assert not any(c["cmd"] == "cancel_nav" for c in backend.commands)


@pytest.mark.parametrize("phrase", ["导航到前台", "带我们去前台", "麻烦你，带我去前台吧"])
def test_literal_escort_request_pivots_on_empty_return(voice, phrase):
    say, _, robot, backend, _, _, _, calls = voice
    ret = robot.goto_poi("welcome_origin")
    assert "前台" in say(phrase)
    assert backend.nav_states[ret["task_id"]] == "CANCELLED"
    assert destinations(backend) == ["welcome_origin", "front_desk"] and not calls


@pytest.mark.parametrize("phrase", [
    "改去电梯", "改去洗手间", "导航到电梯", "小森小森，带我去电梯",
])
def test_correcting_or_repeating_the_question_is_not_consent(voice, phrase):
    say, _, robot, backend, _, _, now, calls = voice
    robot.goto_poi("front_desk")
    say("改去洗手间")
    now[0] += 10
    assert "？" in say(phrase)
    assert destinations(backend) == ["front_desk"]
    now[0] += 3
    say("是的，带我去")
    assert destinations(backend) == ["front_desk", "restroom" if "洗手间" in phrase else "elevator"]
    assert not calls


@pytest.mark.parametrize("words", [
    "改去会议室", "改去和成会客厅", "改去银河中餐厅", "改去前台还是卫生间", "改去洗手间吗",
    "改去二楼年代厅", "改去前台旁边的房间", "改去充电桩", "改去云禾中餐厅吗", "改去洗手间，再去前台",
])
def test_ambiguous_requests_can_brake_but_not_authorize_a_change(voice, words):
    say, _, robot, backend, _, _, now, _ = voice
    robot.goto_poi("front_desk")
    assert "具体地点" in say(words)
    assert robot.navigation_mode() == "waiting_guest"
    now[0] += 8
    say("确认改带")
    assert destinations(backend) == ["front_desk"] and robot.navigation_mode() == "waiting_guest"


@pytest.mark.parametrize("chat", [False, True])
@pytest.mark.parametrize("words", [
    "我在跟朋友说带我去前台", "带我去洗手间的意思是什么", "如果我说带我去前台呢",
    "你不要带我去前台", "我们在讨论带我去前台这句话", "带我去洗手间吗", "带我去前台旁边的房间",
])
def test_return_never_pivots_for_reported_speech_or_unclear_goal(voice, words, chat):
    say, engine, robot, backend, _, _, _, _ = voice
    engine.slow_channel._llm_caller = lambda *_: ("", [ToolCall("guide_to", {"poi_id": "front_desk"})], 0)
    robot.goto_poi("welcome_origin")
    if chat:
        assert robot.pause_return_for_chat()["ok"]
    say(words)
    assert destinations(backend) == ["welcome_origin"]


@pytest.mark.parametrize("change", [False, True])
@pytest.mark.parametrize("fault", ["charging", "floor", "localization", "estop", "global_pause", "stale", "busy"])
def test_cancel_and_confirmed_change_recheck_the_robot_before_movement(voice, monkeypatch, change, fault):
    say, _, robot, backend, state, _, now, _ = voice
    robot.goto_poi("front_desk")
    say("改去洗手间" if change else "停一下")
    now[0] += 8
    if fault == "global_pause":
        state.set_motion_paused(True)
    elif fault == "stale":
        monkeypatch.setitem(backend.mock_telemetry, "cached", True)
    elif fault == "busy":
        monkeypatch.setitem(backend.mock_telemetry, "motion_free", False)
    elif fault == "localization":
        monkeypatch.setitem(backend.mock_telemetry, "localization_ok", False)
    elif fault == "floor":
        monkeypatch.setitem(backend.mock_telemetry["pose"], "floor", "2F")
    else:
        monkeypatch.setitem(backend.mock_telemetry, fault, True)
    robot.nav_stop_timeout_sec = 0.15
    say("对" if change else "取消带路")
    assert destinations(backend) == ["front_desk"]


@pytest.mark.parametrize("case", ["other", "staff", "old", "muted", "partial", "echo"])
def test_held_cancellation_cannot_borrow_the_original_voice_grant(voice, case):
    say, _, robot, backend, state, adapter, now, _ = voice
    robot.goto_poi("front_desk")
    prior = adapter._route_context()
    say("停一下")
    now[0] += 10
    if case == "staff":
        robot.pause_nav(reason="dashboard", owner_id=state.get_active_task()["owner_id"])
    if case == "muted":
        state.proactive_muted = True
    if case == "echo":
        adapter.notify_external_tts("您可以说取消带路。")
    say("取消带路", speaker="other" if case == "other" else "g", capture=prior if case == "old" else None,
        final=case != "partial", wait=False)
    assert robot.navigation_mode() == "waiting_guest"
    assert destinations(backend) == ["front_desk"]


@pytest.mark.parametrize("stage", ["on_asr_final", "on_vlm_item_delta", "on_vlm_item_done", "on_vlm_done"])
def test_rejected_safety_output_cannot_authorize_a_later_yes(voice, monkeypatch, stage):
    say, _, robot, backend, _, _, now, _ = voice
    robot.goto_poi("front_desk")
    response = _FakeVoiceResponse()
    fallback = threading.Event()
    monkeypatch.setattr(response, stage, lambda *_: False)
    monkeypatch.setattr(robot, "play_tts", lambda *args, **kwargs: fallback.set() or {"ok": True})
    say("改去洗手间", response=response, wait=False)
    assert fallback.wait(1)
    now[0] += 5
    say("对")
    assert robot.navigation_mode() == "waiting_guest"
    assert destinations(backend) == ["front_desk"]


@pytest.mark.parametrize("late", ["原地结束", "停一下", "有人摔倒了"])
def test_another_brake_revokes_a_delayed_proposal(voice, monkeypatch, late):
    say, _, robot, backend, state, _, now, _ = voice
    robot.goto_poi("front_desk")
    entered, release = threading.Event(), threading.Event()
    cancel = backend.cancel_nav
    robot.nav_stop_timeout_sec = 1.5

    def slow(task_id):
        entered.set()
        assert release.wait(2)
        return cancel(task_id)

    monkeypatch.setattr(backend, "cancel_nav", slow)
    response = _FakeVoiceResponse()
    try:
        say("改去洗手间", response=response, wait=False)
        assert entered.wait(1)
        completion = robot.stop_feedback(state.get_active_task()["hold_id"])
        say(late, wait=False)
    finally:
        release.set()
    assert completion.result(timeout=2)["ok"]
    assert _wait_until(lambda: response.done == 1)
    assert "洗手间" not in "".join(response.deltas)
    now[0] += 10
    say("对")
    assert destinations(backend) == ["front_desk"]


def test_text_entrypoint_has_the_same_one_shot_confirmation_and_failed_submission_rollback(voice, monkeypatch):
    _, engine, robot, backend, state, _, _, _ = voice
    robot.goto_poi("front_desk")
    assert "洗手间" in engine.handle_text("g", "改去洗手间").reply
    hold = state.get_active_task()["hold_id"]

    def reject(*_):
        raise RobotBackendError("UPSTREAM_REJECTED", "refused")

    with monkeypatch.context() as m:
        m.setattr(backend, "navigate", reject)
        result = engine.handle_text("g", "对").tool_results[0]
        assert result["route_retained"] and not result["ok"]
    assert state.get_active_task()["hold_id"] == hold
    assert state.get_active_task()["poi_id"] == "front_desk"
    engine.handle_text("g", "对")
    assert destinations(backend) == ["front_desk"]
    assert engine.handle_text("g", "继续走").tool_results[0]["ok"]
    assert destinations(backend) == ["front_desk", "front_desk"]


@pytest.mark.parametrize("case", ["moved", "switched", "clear"])
def test_return_from_realistic_mock_arrival_rechecks_map_before_confirmed_redirect(station, case):
    def speak(text):
        result = station.client.post("/api/dialogue/test", json={"session_id": "guest", "text": text})
        result.raise_for_status()
        return result.json()

    station.robot.return_dwell_sec = 0
    station.robot.auto_return_origin = True
    started = station.command(poi_id="front_desk", **station.selection())
    station.backend.complete_nav(started["task_id"])
    returning = station.wait("RETURNING_ORIGIN")
    question = speak("改去四季国际宴会厅")
    assert "四季国际宴会厅" in question["reply"] and "？" in question["reply"]
    wait = station.wait("WAITING_GUEST")
    assert wait["paused_returning"] and len(station.sent()) == 2
    if case == "moved":
        station.ws.update_waypoint("builtin:ballroom", {"x": 11.5})
    if case == "switched":
        station.backend.mock_telemetry["map_id"] = OTHER
    answer = speak("确认改带")["tool_results"][0]
    if case == "clear":
        assert answer["ok"] and station.wait("NAVIGATING")["poi_id"] == "ballroom"
        assert station.sent()[-1]["poi_id"] == "ballroom" and len(station.sent()) == 3
    else:
        assert not answer["ok"] and answer["route_retained"] and len(station.sent()) == 2
        assert answer["error"] == ("MAP_CHANGED" if case == "moved" else "MAP_MISMATCH")
        assert station.wait("WAITING_GUEST")["hold_id"] == wait["hold_id"]
    assert station.backend.nav_states[returning["task_id"]] == "CANCELLED"
