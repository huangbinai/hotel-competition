"""Local-only safety regressions. Use events for hand-offs, no robot hardware."""

from __future__ import annotations

import threading
import time

import pytest

from hotel_bot.config import Settings
from hotel_bot.robot.backend import RobotBackendError
from hotel_bot.dialogue.models import ToolCall
from hotel_bot.state import TaskPriority
from test_voice_nav_regressions import _build_env, _FakeVoiceResponse, _wait_until


@pytest.fixture
def route():
    now = [100.0]
    _, engine, service, backend, state, db, adapter = _build_env(
        clock=lambda: now[0], llm_caller=lambda *args: ("收到。", [], 0),
    )
    try:
        yield engine, service, backend, state, adapter, now
    finally:
        service.shutdown()
        db.close()


@pytest.mark.parametrize("phrase", [
    "停止", "停止，小森，小森。", "停止，小新，小新。", "停止，小*，小*。", "小孙小孙，停止！",
    "停止，停止！", "请停止", "别走了", "不要走了", "Stop!", "ストップ", "정지",
])
@pytest.mark.parametrize("poi", ["welcome_origin", "front_desk"])
def test_final_stop_ends_here_instead_of_waiting_or_returning(route, phrase, poi):
    engine, robot, be, state, adapter, _ = route
    nav = robot.goto_poi(poi)
    assert engine.fast_channel.navigation_control(phrase, active=True) == "end_here"
    response = _FakeVoiceResponse()
    assert adapter.process_text_event("guest", "final", phrase, response, captured_during_tts=True) == "replied"
    assert _wait_until(lambda: response.done == 1)
    assert state.get_active_task() is None and robot.navigation_mode() == "idle"
    assert response.deltas and "等您" not in "".join(response.deltas)
    assert not engine.handle_text("guest", "继续带路").tool_results[0]["ok"]
    assert be.nav_states == {nav["task_id"]: "CANCELLED"}
    assert engine.handle_text("guest", "带我去年代厅").tool_results[0]["ok"]
    assert state.get_active_task()["poi_id"] == "niandai" and len(be.nav_states) == 2


@pytest.mark.parametrize("phrase,expected,physical,dining", [
    ("带我去年代厅", "niandai", "restroom", None),
    ("改去年代厅", "niandai", "restroom", None),
    ("换到洗手间", "restroom", "restroom", None),
    ("改到云禾中餐厅", "elevator", "elevator", "yunhe"),
    ("带我去迎宾点", "welcome_origin", "welcome_origin", None),
    ("带我去电梯", "elevator", "elevator", None),
    ("带我去曜大堂吧", "elevator", "elevator", "lobby_bar"),
    ("带我去云禾中餐厅", "elevator", "elevator", "yunhe"),
    ("带我去禾小馆平价海鲜餐厅", "elevator", "elevator", "hexiaoguan"),
    ("带我去嘉咖啡西餐厅", "restaurant", "elevator", None),
    ("Take me to Niandai Hall", "niandai", "restroom", None),
    ("年代ホールに案内してください", "niandai", "restroom", None),
    ("녠다이홀로 안내해 주세요", "niandai", "restroom", None),
])
def test_wait_redirect_requires_named_current_voice_and_preserves_logical_stop(route, phrase, expected, physical, dining):
    engine, robot, be, state, adapter, _ = route
    original = robot.goto_poi("front_desk")
    token = engine.handle_text("guest", "暂停").tool_results[0]["hold_id"]
    old = adapter._route_context()
    assert not engine.handle_text("another", phrase).tool_results
    assert not robot.redirect_nav(expected, lang="zh", dining_id=dining, session_id="another",
                                  hold_id=token, expected_revision=robot.motion_revision)["ok"]
    assert not robot.redirect_nav(expected, lang="zh", dining_id=dining, session_id="guest",
                                  hold_id=token, expected_revision="old")["ok"]
    assert be.nav_states == {original["task_id"]: "CANCELLED"}
    assert adapter.process_text_event("guest", "redirect", phrase, _FakeVoiceResponse()) == "replied"
    task = state.get_active_task()
    assert task["owner_id"] == original["owner_id"] and not task.get("hold_id")
    assert (task["poi_id"], task["target_poi"], task.get("dining_id")) == (expected, physical, dining)
    assert task["phase"] == "NAVIGATING" and not task["paused_returning"]
    assert not robot.resume_nav(token)["ok"]
    assert adapter.process_text_event("guest", "stale", phrase, _FakeVoiceResponse(),
                                      captured_route=old) == "ignored_superseded"
    assert len(be.nav_states) == 2 and list(be.nav_states.values()).count("RUNNING") == 1


def test_redirect_does_not_consume_questions_or_model_plans(route):
    engine, robot, be, state, adapter, _ = route
    original = robot.goto_poi("welcome_origin")
    engine.handle_text("guest", "等等我")
    engine.slow_channel._llm_caller = lambda *_: ("", [ToolCall("guide_to", {"poi_id": "restroom"})], 0)
    for phrase in ("洗手间在哪里", "好的", "返回迎宾点", "去电梯", "我想去卫生间", "带我去会议室",
                   "带我去餐厅", "带我去二楼年代厅", "带我去前台或卫生间", "带我去前台旁边的房间",
                   "如果我说带我去洗手间呢", "先去前台再去洗手间", "带我去洗手间是什么意思", "带我去洗手间吗"):
        engine.handle_text("guest", phrase)
        assert state.get_active_task()["phase"] == "WAITING_GUEST"
        assert state.get_active_task()["poi_id"] == "welcome_origin"
        assert be.nav_states == {original["task_id"]: "CANCELLED"}
    adapter.notify_external_tts("您可以说带我去年代厅。")
    assert adapter.process_text_event("guest", "echo", "带我去年代厅", _FakeVoiceResponse()) == "ignored_echo"
    assert not engine.handle_text("guest", "带我去年代厅", brake_only=True).tool_results
    assert engine.handle_text("guest", "带我去年代厅").tool_results[0]["ok"]
    assert robot.navigation_mode() == "outbound" and not state.get_active_task()["paused_returning"]
    assert len(be.nav_states) == 2


def test_same_stop_preserves_tour_but_new_destination_replaces_it(route):
    engine, robot, be, state, _, _ = route
    assert robot.start_lobby_tour(["front_desk", "restroom"])["ok"]
    engine.handle_text("guest", "停一下")
    assert engine.handle_text("guest", "带我去前台").tool_results[0]["ok"]
    assert state.get_active_task()["tour_stops"] == ["front_desk", "restroom"]
    engine.handle_text("guest", "暂停")
    assert engine.handle_text("guest", "带我去云禾中餐厅").tool_results[0]["ok"]
    task = state.get_active_task()
    assert task["dining_id"] == "yunhe" and task["target_poi"] == "elevator"
    assert not any(task.get(k) for k in ("mode", "tour_stops", "total_stops", "tour_index"))
    engine.handle_text("guest", "等等我")
    assert engine.handle_text("guest", "带我去曜大堂吧").tool_results[0]["ok"]
    assert state.get_active_task()["dining_id"] == "lobby_bar"
    assert robot._nav_leg.dining.key == "lobby_bar" and len(be.nav_states) == 4


@pytest.mark.parametrize("fault", ["charging", "rejected", "unknown"])
def test_redirect_failure_retains_the_correct_route_or_hands_off(route, monkeypatch, fault):
    engine, robot, be, state, _, _ = route
    robot.goto_poi("elevator", dining_id="yunhe")
    token = engine.handle_text("g", "等等我").tool_results[0]["hold_id"]
    calls = []
    navigate = be.navigate

    def blocked(target, goal):
        calls.append(target)
        if fault == "unknown":
            navigate(target, goal)
            raise RobotBackendError("BRIDGE_TIMEOUT", "unknown")
        raise RobotBackendError("UPSTREAM_REJECTED", "refused")

    with monkeypatch.context() as patch:
        patch.setitem(be.mock_telemetry, "charging", fault == "charging")
        patch.setattr(be, "navigate", blocked)
        reply = engine.handle_text("g", "带我去年代厅")
    assert not reply.tool_results[0]["ok"] and "请随我来" not in reply.reply
    assert calls == ([] if fault == "charging" else ["restroom"])
    task = state.get_active_task()
    assert task["phase"] == "WAITING_GUEST" and "RUNNING" not in be.nav_states.values()
    if fault == "unknown":
        assert task["resume_authority"] == "staff_takeover" and task["hold_id"] != token
        assert not task.get("dining_id") and task["poi_id"] == "niandai"
        assert not robot.resume_nav(token)["ok"]
        assert not engine.handle_text("g", "带我去前台").tool_calls
    else:
        assert task["hold_id"] == token and task["dining_id"] == "yunhe"
        assert (task["poi_id"], task["target_poi"]) == ("elevator", "elevator")
        assert robot._nav_leg.dining.key == "yunhe"
        assert engine.handle_text("g", "继续带路").tool_results[0]["dining_id"] == "yunhe"


def test_expiry_fires_without_dashboard_audio_or_status_polling(route, monkeypatch):
    engine, robot, be, state, _, _ = route
    robot._voice_clock = time.monotonic
    robot.voice_resume_ttl_sec = 0.15
    original = robot.goto_poi("front_desk")
    expired = threading.Event()
    publish = state.publish_event

    def observe(category, name, payload=None):
        event = publish(category, name, payload)
        if name == "guest_wait_expired":
            expired.set()
        return event

    monkeypatch.setattr(state, "publish_event", observe)
    wait = engine.handle_text("guest", "暂停").tool_results[0]
    assert wait["paused"] and expired.wait(2)
    assert state.get_active_task() is None and robot.stop_feedback(wait["hold_id"]) is None
    assert not robot.resume_nav(wait["hold_id"])["ok"]
    assert be.nav_states == {original["task_id"]: "CANCELLED"}
    assert not any(c["cmd"] == "play_tts" for c in be.commands)


def test_expiry_cannot_clear_failed_brake_staff_takeover_or_later_wait(route, monkeypatch):
    engine, robot, be, state, _, now = route
    robot.goto_poi("front_desk")
    with monkeypatch.context() as patch:
        patch.setitem(be.mock_telemetry, "stationary", False)
        failed = engine.handle_text("guest", "停一下").tool_results[0]
    old = robot._guest_wait
    now[0] += 200
    robot.refresh_wait_status()
    assert state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
    staff = robot.pause_nav(hold_id=failed["hold_id"], reason="dashboard")
    assert staff["ok"] and staff["resume_authority"] == "staff_takeover"
    now[0] += 200
    robot.refresh_wait_status(expected=old)
    robot.refresh_wait_status()
    assert state.get_active_task()["hold_id"] == staff["hold_id"]
    for phrase in ("停止", "别走了", "继续带路", "带我去年代厅", "取消导航"):
        engine.handle_text("guest", phrase)
        assert state.get_active_task()["hold_id"] == staff["hold_id"] and len(be.nav_states) == 1
    assert robot.resume_nav(staff["hold_id"])["ok"]
    later = engine.handle_text("guest", "暂停").tool_results[0]
    robot.refresh_wait_status(expected=old)
    assert state.get_active_task()["hold_id"] == later["hold_id"]


def test_pause_then_final_stop_merges_one_pending_brake(route, monkeypatch):
    _, robot, be, state, adapter, _ = route
    robot.goto_poi("welcome_origin")
    entered, release = threading.Event(), threading.Event()
    original = be.cancel_nav

    def blocked(tid):
        entered.set()
        assert release.wait(3)
        return original(tid)

    monkeypatch.setattr(be, "cancel_nav", blocked)
    first, second = _FakeVoiceResponse(), _FakeVoiceResponse()
    try:
        assert adapter.process_text_event("g", "wait", "停一下", first) == "replied"
        assert entered.wait(1)
        assert adapter.process_text_event("g", "end", "停止", second) == "replied"
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
        assert state.get_active_task()["ending_route"] is True
    finally:
        release.set()
    assert _wait_until(lambda: first.done + second.done == 1)
    text = "".join(first.deltas + second.deltas)
    assert text.count("停在这里") == 1 and "等您" not in text
    assert state.get_active_task() is None and len(be.nav_states) == 1


def test_global_pause_during_escort_braking_cannot_be_resumed_as_a_guest_wait(route, monkeypatch):
    _, robot, be, state, _, _ = route
    nav = robot.goto_poi("welcome_origin", escort_to_origin=True)
    entered, release = threading.Event(), threading.Event()
    confirm = robot._cancel_and_confirm

    def blocked(task_id):
        entered.set()
        assert release.wait(3)
        return confirm(task_id)

    monkeypatch.setattr(robot, "_cancel_and_confirm", blocked)
    try:
        pending = robot.pause_nav(session_id="g", asynchronous=True)
        assert entered.wait(1) and pending["error"] == "GUEST_STOPPING"
        state.set_motion_paused(True, "现场临时暂停")
        denied = robot.goto_poi("front_desk")
        assert not denied["ok"] and denied["error"] == "MOTION_PAUSED"
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
    finally:
        release.set()
    assert robot.stop_feedback(pending["stop_id"]).result(timeout=2)["phase"] == "ENDED"
    assert not robot.resume_nav(pending["hold_id"], session_id="g")["ok"]
    assert state.motion_paused and be.nav_states == {nav["task_id"]: "CANCELLED"}


@pytest.mark.parametrize("fails", [False, True])
def test_wait_expiring_during_braking_never_releases_early_or_loses_feedback(route, monkeypatch, fails):
    _, robot, be, state, adapter, now = route
    robot.goto_poi("front_desk")
    robot.nav_stop_timeout_sec = 0.3
    entered, release = threading.Event(), threading.Event()
    original = be.cancel_nav

    def blocked(tid):
        entered.set()
        assert release.wait(3)
        return original(tid)

    monkeypatch.setattr(be, "cancel_nav", blocked)
    monkeypatch.setitem(be.mock_telemetry, "stationary", not fails)
    response = _FakeVoiceResponse()
    try:
        assert adapter.process_text_event("g", "wait", "停一下", response) == "replied"
        assert entered.wait(1)
        now[0] += 181
        robot.refresh_wait_status()
        task = state.get_active_task()
        assert task["phase"] == "GUEST_STOPPING"
        assert not robot.resume_nav(task["hold_id"])["ok"]
        assert not robot.goto_poi("niandai")["ok"]
        assert response.done == 0
    finally:
        release.set()
    assert _wait_until(lambda: response.done == 1)
    text = "".join(response.deltas)
    assert ("硬件急停" if fails else "停在这里") in text and "等您" not in text
    assert len(be.nav_states) == 1
    if fails:
        assert state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
    else:
        assert state.get_active_task() is None


@pytest.mark.parametrize("interrupt", ["none", "stop", "expired"])
def test_redirect_retains_one_owner_and_checks_again_before_dispatch(route, monkeypatch, interrupt):
    engine, robot, be, state, _, now = route
    owner = robot.goto_poi("welcome_origin")["owner_id"]
    token = engine.handle_text("g", "等我一下").tool_results[0]["hold_id"]
    revision = robot.motion_revision
    entered, finish = threading.Event(), threading.Event()
    original = robot._check_restart

    def delay(wait):
        original(wait)
        entered.set()
        assert finish.wait(3)

    def change():
        return robot.redirect_nav("niandai", session_id="g", hold_id=token, expected_revision=revision,
                                  lang="zh", dining_id=None)

    monkeypatch.setattr(robot, "_check_restart", delay)
    results = []
    worker = threading.Thread(target=lambda: results.append(change()))
    worker.start()
    try:
        assert entered.wait(1)
        task = state.get_active_task()
        assert task["owner_id"] == owner and task["phase"] == "GUEST_RESUMING"
        assert not change()["ok"] and not robot.resume_nav(token)["ok"]
        assert not robot.goto_poi("elevator")["ok"]
        if interrupt == "stop":
            assert engine.handle_text("g", "停一下").tool_results[0]["paused"]
        elif interrupt == "expired":
            now[0] += 181
            robot.refresh_wait_status()
            assert state.get_active_task()["phase"] == "GUEST_RESUMING"
    finally:
        finish.set()
        worker.join(2)
    assert not worker.is_alive() and len(results) == 1
    assert results[0]["ok"] is (interrupt == "none")
    assert len(be.nav_states) == (2 if interrupt == "none" else 1)
    if interrupt == "stop":
        assert state.get_active_task()["phase"] == "WAITING_GUEST"
        assert state.get_active_task()["poi_id"] == "welcome_origin"
    elif interrupt == "expired":
        assert state.get_active_task() is None
    else:
        assert state.get_active_task()["poi_id"] == "niandai"
        assert state.get_active_task()["owner_id"] == owner


@pytest.mark.parametrize("phrase", [
    "别继续了", "不要继续了", "不用继续带路了", "不用再走了", "先别走了", "停下来，别继续了",
    "不要继续带路，停一下", "小森小森，先别往前走了", "停！停一下！", "停 下 来", "先停一哈",
    "取消", "cancel", "キャンセル", "취소", "Don't continue", "Please don't keep walking",
    "もう進まないでください", "ちょっと待って", "계속 가지 마세요", "잠깐 멈춰 주세요",
])
def test_brake_never_returns_or_dispatches_another_leg(route, phrase):
    engine, robot, be, state, adapter, _ = route
    nav = robot.goto_poi("front_desk")
    assert engine.fast_channel.navigation_control(phrase, active=True) == "stop_hold"
    assert adapter.process_text_event("g", "brake", phrase, _FakeVoiceResponse()) == "replied"
    assert be.nav_states == {nav["task_id"]: "CANCELLED"}
    assert state.get_active_task()["phase"] == "WAITING_GUEST"
    assert state.get_active_task()["owner_id"] == nav["owner_id"]


@pytest.mark.parametrize("phrase", [
    "别停", "不要停", "不要取消导航", "不用停下来", "不要暂停", "怎么让你停下来",
    "如果我让你停下来会怎么样", "如果我说，停一下，会怎么样？", "请问停车场怎么走",
    "你刚才说，停一下，是什么意思", "别停，继续走", "不要暂停导航，继续走",
    "Don't stop", "What if I say, stop, now?", "止まらないでください", "멈추지 마세요",
])
def test_brake_negations_and_mentions_are_not_commands(route, phrase):
    engine, robot, be, state, adapter, _ = route
    nav = robot.goto_poi("front_desk")
    assert engine.fast_channel.navigation_control(phrase, active=True) is None
    assert adapter.process_text_event("g", "no", phrase, _FakeVoiceResponse()) == "ignored_moving"
    assert be.nav_states == {nav["task_id"]: "RUNNING"}
    assert state.get_active_task()["phase"] == "NAVIGATING"


@pytest.mark.parametrize("phrase", ["继续", "走吧", "取消", "取消导航", "返回迎宾点", "带我去洗手间"])
def test_dashboard_hold_cannot_be_bypassed_by_voice_or_higher_priority(route, phrase):
    engine, robot, be, state, _, _ = route
    nav = robot.goto_poi("front_desk")
    held = robot.pause_nav(reason="dashboard", owner_id=nav["owner_id"])
    engine.handle_text("stranger", phrase)
    assert not robot.goto_poi("restroom", priority=TaskPriority.CHECKIN)["ok"]
    assert not robot.start_lobby_tour(["restroom", "front_desk"])["ok"]
    assert not robot.goto_poi("welcome_origin", owner_id=nav["owner_id"])["ok"]
    assert be.nav_states == {nav["task_id"]: "CANCELLED"}
    assert state.get_active_task()["hold_id"] == held["hold_id"]
    assert state.get_active_task()["phase"] == "WAITING_GUEST"


@pytest.mark.parametrize("late_error", [False, True])
def test_reserved_cancel_keeps_owner_and_finishes_after_submission(route, monkeypatch, late_error):
    _, robot, be, state, _, _ = route
    submitting, finish, early_cancel = threading.Event(), threading.Event(), threading.Event()
    original_cancel = be.cancel_nav

    def submit(poi, goal, *, stop, reserved):
        nav = be.navigate(poi, goal)
        reserved(nav["task_id"])
        submitting.set()
        assert finish.wait(3)
        if late_error:
            raise RobotBackendError("BRIDGE_TIMEOUT", "late receipt")
        return nav

    def cancel(tid):
        early_cancel.set()
        return original_cancel(tid)

    monkeypatch.setattr(be, "navigate_interruptible", submit, raising=False)
    monkeypatch.setattr(be, "cancel_nav", cancel)
    results = []
    worker = threading.Thread(target=lambda: results.append(robot.goto_poi("restroom")))
    worker.start()
    try:
        assert submitting.wait(1)
        owner = state.get_active_task()["owner_id"]
        pending = robot.cancel_nav(return_origin=True)
        assert pending["error"] == "GUEST_STOPPING" and early_cancel.wait(1)
        assert not state.motion_paused
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
        assert state.get_active_task()["owner_id"] == owner
        assert robot.cancel_nav(return_origin=True)["error"] == "GUEST_STOPPING"
        assert not robot.goto_poi("front_desk")["ok"]
    finally:
        finish.set()
        worker.join(3)
    assert not worker.is_alive() and not results[0]["ok"]
    assert state.get_active_task() is None and not state.motion_paused
    assert list(be.nav_states.values()) == ["CANCELLED"]


@pytest.mark.parametrize("phrase", [
    "不要返回，停止导航", "取消导航不要返航", "结束本次带路，不返回迎宾点", "结束带路不返航",
    "End the tour here", "Cancel navigation, don't return", "ここで案内を終了してください", "여기서 안내를 종료해 주세요",
])
def test_explicit_end_without_return_during_speech_cannot_resume(route, phrase):
    engine, robot, be, state, adapter, _ = route
    nav = robot.goto_poi("restroom")
    adapter.notify_external_tts("前方通道受阻，请您稍微让一下，谢谢。")
    assert adapter.process_text_event("g", "end", phrase, _FakeVoiceResponse(), captured_during_tts=True) == "replied"
    assert _wait_until(lambda: state.get_active_task() is None)
    assert not engine.handle_text("g", "继续带路").tool_results[0]["ok"]
    assert be.nav_states == {nav["task_id"]: "CANCELLED"}


@pytest.mark.parametrize("fails", [False, True])
@pytest.mark.parametrize("stage", ["outbound", "return", "tour", "submitting", "arriving", "final_arrival"])
def test_repeated_brakes_have_a_single_final_safety_message(route, monkeypatch, stage, fails):
    _, robot, be, state, adapter, _ = route
    blocked, release = threading.Event(), threading.Event()
    robot.nav_stop_timeout_sec = 0.4
    arrival = stage in ("arriving", "final_arrival")
    method = "play_mcap" if arrival else "navigate" if stage == "submitting" else "cancel_nav"
    original = getattr(be, method)

    def held(*args, **kwargs):
        response = original(*args, **kwargs)
        blocked.set()
        assert release.wait(3)
        return response

    monkeypatch.setattr(be, method, held)
    worker = None
    if stage == "submitting":
        worker = threading.Thread(target=lambda: robot.goto_poi("front_desk"))
        worker.start()
        assert blocked.wait(1)
    elif stage in ("tour", "arriving"):
        nav = robot.start_lobby_tour(["front_desk", "restroom"])
    else:
        nav = robot.goto_poi("welcome_origin" if stage == "return" else "front_desk")
    if arrival:
        be.complete_nav(nav["task_id"])
        assert blocked.wait(1)
    if fails:
        monkeypatch.setitem(be.mock_telemetry, "stationary", False)
    responses = [_FakeVoiceResponse(), _FakeVoiceResponse()]
    try:
        assert adapter.process_text_event("g", "first", "停", responses[0]) == "replied"
        assert blocked.wait(1)
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
        token = state.get_active_task()["hold_id"]
        assert adapter.process_text_event("other", "second", "停一下！", responses[1]) == "replied"
        assert state.get_active_task()["hold_id"] == token
        assert not robot.resume_nav(token)["ok"]
        assert not robot.goto_poi("elevator")["ok"]
        assert not any(r.done for r in responses)
    finally:
        release.set()
        if worker:
            worker.join(2)
    final = robot.stop_feedback(token).result(timeout=2)
    assert final["ok"] is not fails
    assert _wait_until(lambda: sum(r.done for r in responses) == 1)
    text = "".join(chunk for r in responses for chunk in r.deltas)
    assert text.count("正在确认停车") == 1
    assert text.count("尚未确认停稳") == int(fails)
    assert text.count("已停稳") + text.count("停在这里") == int(not fails)
    assert len(be.nav_states) == 1
    if fails:
        assert state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
        assert "硬件急停" in text
    elif stage == "final_arrival":
        assert state.get_active_task() is None
    else:
        assert state.get_active_task()["phase"] == "WAITING_GUEST"
        if stage == "arriving":
            assert state.get_active_task()["poi_id"] == "restroom"


def test_stale_success_does_not_interrupt_a_new_round(route, monkeypatch):
    _, robot, be, state, adapter, _ = route
    blocked, release = threading.Event(), threading.Event()
    old, new = _FakeVoiceResponse(), _FakeVoiceResponse()
    nav = robot.goto_poi("front_desk")
    original = be.cancel_nav

    def delayed(tid):
        res = original(tid)
        if tid == nav["task_id"]:
            blocked.set()
            assert release.wait(3)
        return res

    monkeypatch.setattr(be, "cancel_nav", delayed)
    robot.nav_stop_timeout_sec = 1
    try:
        adapter.process_text_event("g", "old", "停", old)
        assert blocked.wait(1)
        with adapter._output_lock:
            token = state.get_active_task()["hold_id"]
            release.set()
            assert robot.stop_feedback(token).result(timeout=1)["ok"]
            assert robot.resume_nav(token)["ok"]
            assert adapter.process_text_event("g", "new", "停一下", new) == "replied"
    finally:
        release.set()
    assert _wait_until(lambda: new.done == 1)
    assert "已停稳" in "".join(new.deltas)
    assert "已停稳" not in "".join(old.deltas)
    assert len(be.nav_states) == 2


def test_slow_sdk_output_does_not_delay_braking_or_overlap_callbacks(route, monkeypatch):
    _, robot, be, state, adapter, _ = route
    entered, release, brake = threading.Event(), threading.Event(), threading.Event()
    original = be.cancel_nav
    overlapping = []

    def cancel(tid):
        brake.set()
        return original(tid)

    class SlowOutput(_FakeVoiceResponse):
        def on_vlm_item_delta(self, *args):
            entered.set()
            assert release.wait(3)
            super().on_vlm_item_delta(*args)

    class Observer(_FakeVoiceResponse):
        def on_interrupt(self, *args):
            if not release.is_set():
                overlapping.append("interrupt")
            super().on_interrupt(*args)

    monkeypatch.setattr(be, "cancel_nav", cancel)
    slow, urgent = SlowOutput(), Observer()
    worker = threading.Thread(target=adapter.process_text_event, args=("g", "chat", "早餐几点", slow))
    worker.start()
    try:
        assert entered.wait(1)
        robot.goto_poi("restroom")
        assert adapter.process_text_event("g", "stop", "停", urgent) == "replied"
        assert brake.wait(1)
        assert state.get_active_task()["phase"] == "WAITING_GUEST"
    finally:
        release.set()
        worker.join(2)
    assert not overlapping and not slow.done
    assert _wait_until(lambda: urgent.done == 1)
    assert "已停稳" in "".join(urgent.deltas)


@pytest.mark.parametrize("idle", [True, False])
def test_grant_expires_irreversibly_and_never_authorizes_cancel_or_redirect(route, idle):
    engine, robot, be, state, adapter, now = route
    original = robot.goto_poi("front_desk")
    assert engine.handle_text("device", "等等我").tool_results[0]["ok"]
    token = state.get_active_task()["hold_id"]
    revision = robot.motion_revision
    if idle:
        now[0] += 91
    else:
        for elapsed in (60, 120, 170):
            now[0] = 100 + elapsed
            assert "10:30" in engine.handle_text("device", "早餐几点").reply
            assert engine.handle_text("device", "别继续了").tool_results[0]["hold_id"] == token
            assert state.get_active_task()["voice_remaining_sec"] == min(90, 180 - elapsed)
        now[0] = 280
    captured = adapter._route_context()
    robot.refresh_wait_status()
    assert state.get_active_task() is None and robot.navigation_mode() == "idle"
    assert robot.motion_revision != revision
    assert not robot.redirect_nav("elevator", session_id="device", hold_id=token, expected_revision=revision,
                                  lang="zh", dining_id=None)["ok"]
    assert adapter.process_text_event("device", "old", "带我去电梯", _FakeVoiceResponse(),
                                      captured_route=captured) == "ignored_superseded"
    for phrase in ("走吧", "取消", "取消带路", "结束本次带路", "返回迎宾点", "早餐几点", "停一下", "继续返航"):
        engine.handle_text("device", phrase)
        assert state.get_active_task() is None
        assert not robot.resume_nav(token, session_id="device")["ok"]
    reply = engine.handle_text("device", "继续带路")
    assert "原路线已结束" in reply.reply and "重新告诉我目的地" in reply.reply
    assert be.nav_states == {original["task_id"]: "CANCELLED"}
    assert not robot.resume_nav(token)["ok"]
    assert engine.handle_text("device", "带我去电梯").tool_results[0]["ok"]
    assert state.get_active_task()["poi_id"] == "elevator"
    assert len(be.nav_states) == 2


def test_expiry_during_slow_preflight_prevents_dispatch(route, monkeypatch):
    engine, robot, be, state, _, now = route
    robot.voice_resume_ttl_sec = 8
    robot.goto_poi("front_desk")
    token = engine.handle_text("device", "稍等一下").tool_results[0]["hold_id"]
    original = be.fresh_telemetry

    def delayed():
        assert state.get_active_task()["phase"] == "GUEST_RESUMING"
        now[0] += 9
        return original()

    monkeypatch.setattr(be, "fresh_telemetry", delayed)
    assert robot.resume_nav(token, session_id="device")["error"] == "VOICE_EXPIRED"
    assert state.get_active_task() is None and robot.navigation_mode() == "idle"
    assert not robot.resume_nav(token)["ok"]
    assert len(be.nav_states) == 1


def test_dashboard_retry_takes_over_and_rotates_voice_hold(route, monkeypatch):
    engine, robot, be, state, _, _ = route
    nav = robot.goto_poi("front_desk")
    with monkeypatch.context() as m:
        m.setitem(be.mock_telemetry, "stationary", False)
        failed = engine.handle_text("device", "等一下").tool_results[0]
        assert failed["stop_unconfirmed"]
    old = failed["hold_id"]
    hold = robot.pause_nav(owner_id=nav["owner_id"], hold_id=old, reason="dashboard")
    assert hold["ok"] and hold["hold_id"] != old
    assert state.get_active_task()["resume_authority"] == "staff_takeover"
    assert not robot.resume_nav(old)["ok"]
    for phrase in ("取消带路", "返回迎宾点", "走吧", "等等我", "继续带路"):
        reply = engine.handle_text("device", phrase)
        assert "工作人员" in reply.reply
        assert len(be.nav_states) == 1
    assert robot.resume_nav(hold["hold_id"])["ok"] and len(be.nav_states) == 2


@pytest.mark.parametrize("command", ["继续返航", "Resume the return trip", "帰還を再開してください", "복귀를 재개해 주세요"])
def test_only_explicit_return_shortens_conversation_wait(route, command):
    _, robot, be, state, adapter, _ = route
    robot.return_chat_idle_sec = robot.return_chat_max_hold_sec = 30
    robot.goto_poi("welcome_origin")
    assert robot.pause_return_for_chat()["ok"]
    assert adapter.process_text_event("g", "short", "走吧", _FakeVoiceResponse()) == "ignored_moving"
    assert len(be.nav_states) == 1
    assert adapter.process_text_event("g", "explicit", command, _FakeVoiceResponse()) == "replied"
    assert _wait_until(lambda: state.get_active_task()["phase"] == "RETURNING_ORIGIN")
    assert len(be.nav_states) == 2
    assert adapter.process_text_event("g", "hold", "等等我", _FakeVoiceResponse()) == "replied"
    assert state.get_active_task()["phase"] == "WAITING_GUEST"
    assert not robot.continue_return()["ok"]
    assert len(be.nav_states) == 2


def test_return_shortcut_honors_new_floor_and_charging_lock(route):
    engine, robot, be, state, _, _ = route
    robot.return_chat_idle_sec = robot.return_chat_max_hold_sec = 30
    robot.goto_poi("welcome_origin")
    robot.pause_return_for_chat()
    be.mock_telemetry["charging"] = True
    assert engine.handle_text("g", "继续返航").tool_results[0]["checking_return"]
    assert _wait_until(lambda: state.get_active_task() is None)
    assert len(be.nav_states) == 1


def test_short_continuation_during_dwell_neither_talks_nor_starts(route):
    engine, robot, be, state, adapter, _ = route
    robot.return_dwell_sec = 30
    nav = robot.goto_poi("front_desk")
    be.complete_nav(nav["task_id"])
    assert _wait_until(lambda: robot.navigation_mode() == "dwelling")
    response = _FakeVoiceResponse()
    for phrase in ("走吧", "继续", "Let's go", "行きましょう", "계속 가요"):
        assert adapter.process_text_event("g", phrase, phrase, response) == "ignored_moving"
        assert not engine.handle_text("g", phrase).reply
    assert state.get_active_task()["phase"] == "DWELLING"
    assert len(be.nav_states) == 1 and not response.deltas


@pytest.mark.parametrize("prompt,echo,repeat", [
    ("准备好以后您可以说继续带路", "继续带路", "结束本次带路"),
    ("When ready say resume navigation", "Resume navigation", "Cancel navigation"),
    ("準備ができたら案内を再開してくださいと言ってください", "案内を再開してください", "案内をやめて"),
    ("준비되면 계속 안내해 주세요 라고 말씀하세요", "계속 안내해 주세요", "길 안내 취소"),
])
def test_echo_cannot_restart_but_real_follow_up_can_end_in_place(route, prompt, echo, repeat):
    engine, robot, be, state, adapter, _ = route
    robot.goto_poi("restroom")
    engine.handle_text("g", "停")
    adapter.notify_external_tts(prompt)
    assert adapter.process_text_event("g", "echo", echo, _FakeVoiceResponse()) == "ignored_echo"
    assert state.get_active_task()["phase"] == "WAITING_GUEST"
    response = _FakeVoiceResponse()
    adapter.notify_external_tts("如需换目的地，请先结束本次带路。")
    assert adapter.process_text_event("g", "follow", repeat, response) == "replied"
    assert _wait_until(lambda: state.get_active_task() is None)
    assert len(be.nav_states) == 1


@pytest.mark.parametrize("fault", ["UPSTREAM_REJECTED", "CHANNEL_BUSY", "BRIDGE_TIMEOUT", "invalid_receipt"])
def test_resume_never_retries_automatically_and_reconciles_ambiguous_motion(route, monkeypatch, fault):
    engine, robot, be, state, _, _ = route
    robot.goto_poi("restroom")
    token = engine.handle_text("g", "停").tool_results[0]["hold_id"]
    original = be.navigate
    calls = []

    def failing(poi, goal):
        calls.append(poi)
        if fault == "invalid_receipt":
            original(poi, goal)
            return {"ok": True}
        if fault == "BRIDGE_TIMEOUT":
            original(poi, goal)
        raise RobotBackendError(fault, "simulated")

    with monkeypatch.context() as m:
        m.setattr(be, "navigate", failing)
        reply = engine.handle_text("g", "继续")
        assert calls == ["restroom"] and not reply.tool_results[0]["ok"]
        assert "跟我来" not in reply.reply and "请稍后再试" not in reply.reply
        assert "RUNNING" not in be.nav_states.values()
        active = state.get_active_task()
        assert active["phase"] == "WAITING_GUEST"
        if fault in ("BRIDGE_TIMEOUT", "invalid_receipt"):
            assert active["hold_id"] != token and active["resume_authority"] == "staff_takeover"
            assert not robot.resume_nav(token)["ok"]
            assert not engine.handle_text("g", "继续带路").tool_results[0]["ok"]
            assert calls == ["restroom"]
        else:
            assert active["hold_id"] == token and active["resume_authority"] == "voice"
    assert robot.resume_nav(active["hold_id"])["ok"]


def test_interrupted_llm_and_old_audio_cannot_start_after_staff_ended_route(route):
    engine, robot, be, state, adapter, _ = route
    robot.goto_poi("front_desk")
    robot.pause_nav(reason="dashboard")
    old = adapter._route_context()
    entered, finish = threading.Event(), threading.Event()

    def delayed(*args):
        entered.set()
        assert finish.wait(3)
        return "", [ToolCall("guide_to", {"poi_id": "restroom"})], 0

    engine.slow_channel._llm_caller = delayed
    worker = threading.Thread(target=lambda: engine.handle_text("g", "帮忙介绍下大堂有什么服务"))
    worker.start()
    try:
        assert entered.wait(1)
        assert robot.cancel_nav(return_origin=False)["ok"]
        assert state.get_active_task() is None
    finally:
        finish.set()
        worker.join(2)
    assert adapter.process_text_event("g", "old", "带我去前台", _FakeVoiceResponse(),
                                      captured_route=old) == "ignored_superseded"
    assert state.get_active_task() is None and len(be.nav_states) == 1


@pytest.mark.parametrize("name", ["HOTEL_NAV_STOP_TIMEOUT_SEC", "HOTEL_NAV_STOP_POLL_SEC", "HOTEL_VOICE_RESUME_TTL_SEC"])
def test_navigation_configuration_is_finite_positive_and_independent(tmp_path, name):
    default = Settings.load(root=tmp_path, environ={})
    assert (default.nav_stop_timeout_sec, default.nav_stop_poll_sec, default.voice_resume_ttl_sec) == (3.0, 0.2, 180)
    values = {"HOTEL_NAV_STOP_TIMEOUT_SEC": "4", "HOTEL_NAV_STOP_POLL_SEC": "0.1", "HOTEL_VOICE_RESUME_TTL_SEC": "150"}
    custom = Settings.load(root=tmp_path, environ=values)
    assert (custom.nav_stop_timeout_sec, custom.nav_stop_poll_sec, custom.voice_resume_ttl_sec) == (4.0, 0.1, 150)
    for invalid in ("nan", "inf", "-1", "0", "no"):
        with pytest.raises(ValueError):
            Settings.load(root=tmp_path, environ={name: invalid})


@pytest.mark.parametrize("phrase", ["好的", "走吧", "辛苦了", "麻烦你了", "嗯", "yes"])
def test_old_offer_cannot_survive_noise_and_global_lock_cycle(route, phrase):
    engine, _, be, state, _, _ = route
    assert engine.handle_text("g", "电梯在哪里").intent == "guide_offer"
    assert engine.handle_text("g", "...").channel == "noise"
    state.set_motion_paused(True)
    state.set_motion_paused(False)
    engine.handle_text("g", phrase)
    assert not be.nav_states


@pytest.mark.parametrize("stage", ["stale_capture", "callback", "preflight"])
def test_navigation_consent_is_rechecked_across_callback_and_preflight(route, monkeypatch, stage):
    _, robot, be, state, adapter, now = route
    captured = adapter._route_context()
    if stage == "stale_capture":
        now[0] += 61

    def cycle():
        state.set_motion_paused(True)
        state.set_motion_paused(False)

    class Callback(_FakeVoiceResponse):
        def on_interrupt(self, *args):
            if stage == "callback":
                cycle()
            super().on_interrupt(*args)

    read = be.telemetry

    def safety():
        if stage == "preflight":
            cycle()
        return read()

    monkeypatch.setattr(be, "telemetry", safety)
    status = adapter.process_text_event("g", "old", "带我去前台", Callback(), captured_route=captured)
    if stage != "preflight":
        assert status == "ignored_superseded"
    assert not be.nav_states and not robot.is_navigating() and state.get_active_task() is None


def test_other_voice_retry_cannot_steal_or_reset_the_original_grant(route, monkeypatch):
    engine, robot, be, state, _, now = route
    robot.goto_poi("elevator")
    with monkeypatch.context() as m:
        m.setitem(be.mock_telemetry, "stationary", False)
        failed = engine.handle_text("first", "等等我").tool_results[0]
    now[0] += 70
    retry = engine.handle_text("other", "停一下").tool_results[0]
    assert retry["ok"] and retry["hold_id"] != failed["hold_id"]
    assert state.get_active_task()["voice_remaining_sec"] == 20
    assert not engine.handle_text("other", "走吧").tool_results[0]["ok"]
    assert not robot.resume_nav(failed["hold_id"], session_id="first")["ok"]
    assert engine.handle_text("first", "继续带路").tool_results[0]["ok"]
    assert len(be.nav_states) == 2


@pytest.mark.parametrize("sample_fault", ["stale", "missing", "future", "cached", "alerts", "blockers"])
def test_preflight_failures_retain_wait_and_do_not_claim_movement(route, monkeypatch, sample_fault):
    engine, robot, be, state, _, _ = route
    robot.goto_poi("front_desk")
    token = engine.handle_text("g", "停").tool_results[0]["hold_id"]
    fresh = be.fresh_telemetry
    now_ms = be.health()["velocity_clock_ms"]
    invalid = {
        "stale": {"velocity_sample_ms": now_ms - 501},
        "missing": {"velocity_sample_ms": None},
        "future": {"velocity_sample_ms": now_ms + 30000},
        "cached": {"cached": True}, "alerts": {"alerts": ["fault"]}, "blockers": {"blockers": ["no wheels"]},
    }[sample_fault]
    with monkeypatch.context() as m:
        m.setattr(be, "fresh_telemetry", lambda: {**fresh(), **invalid})
        reply = engine.handle_text("g", "走吧")
        assert reply.tool_results[0]["resume_stage"] == "preflight"
        assert "没有出发" in reply.reply and "已保留" in reply.reply and "已停稳" not in reply.reply
        assert state.get_active_task()["phase"] == "WAITING_GUEST" and len(be.nav_states) == 1
    assert robot.resume_nav(token)["ok"]


def test_cancellation_return_preflight_keeps_the_original_owner_and_can_be_vetoed(route, monkeypatch):
    _, robot, be, state, adapter, _ = route
    nav = robot.goto_poi("front_desk")
    blocked, release = threading.Event(), threading.Event()
    check = robot._check_restart

    def held(wait=None):
        blocked.set()
        assert release.wait(3)
        return check(wait)

    monkeypatch.setattr(robot, "_check_restart", held)
    reply = _FakeVoiceResponse()
    try:
        adapter.process_text_event("g", "cancel", "取消导航", reply)
        assert blocked.wait(1)
        active = state.get_active_task()
        assert active["owner_id"] == nav["owner_id"] and active["phase"] == "GUEST_STOPPING"
        assert not robot.goto_poi("restroom")["ok"]
        adapter.process_text_event("another", "veto", "别继续了", _FakeVoiceResponse())
    finally:
        release.set()
    assert _wait_until(lambda: reply.done == 1)
    assert "返回" not in "".join(reply.deltas)
    assert state.get_active_task() is None and len(be.nav_states) == 1


@pytest.mark.parametrize("fails", [True, False])
def test_priority_preemption_keeps_ownership_until_verified_stop(route, monkeypatch, fails):
    _, robot, be, state, _, _ = route
    nav = robot.goto_poi("front_desk")
    called, release = threading.Event(), threading.Event()
    cancel = be.cancel_nav
    robot.nav_stop_timeout_sec = 0.5

    def brake(tid):
        called.set()
        assert release.wait(3)
        if fails:
            raise RobotBackendError("BRIDGE_TIMEOUT", "test")
        return cancel(tid)

    monkeypatch.setattr(be, "cancel_nav", brake)
    result = []
    worker = threading.Thread(target=lambda: result.append(robot.goto_poi("restroom", priority=TaskPriority.CHECKIN)))
    worker.start()
    try:
        assert called.wait(1)
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
        assert state.get_active_task()["owner_id"] == nav["owner_id"]
        assert len(be.nav_states) == 1
    finally:
        release.set()
        worker.join(2)
    assert result and result[0]["ok"] is not fails
    if fails:
        assert state.motion_paused and len(be.nav_states) == 1
        assert state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
    else:
        assert be.nav_states[nav["task_id"]] == "CANCELLED"
        assert state.get_active_task()["poi_id"] == "restroom"


@pytest.mark.parametrize("fail", [True, False])
def test_sdk_rejection_uses_local_final_feedback_after_physical_check(route, monkeypatch, fail):
    _, robot, be, _, adapter, _ = route
    robot.goto_poi("front_desk")
    if fail:
        monkeypatch.setitem(be.mock_telemetry, "stationary", False)
    played = []
    monkeypatch.setattr(robot, "play_tts", lambda text, **kw: played.append((text, kw)) or {"ok": True})

    class Reject(_FakeVoiceResponse):
        def on_asr_final(self, *args):
            return False

    assert adapter.handle_audio_commit("g", "rejected", "停一下", 100, Reject()) == "replied"
    assert _wait_until(lambda: len(played) == 1)
    text, options = played[0]
    assert ("硬件急停" if fail else "已停稳") in text and options["is_interrupted"]
    assert "正在确认" not in text


def test_emergency_during_brake_upgrades_the_open_item_and_never_returns(route, monkeypatch):
    _, robot, be, state, adapter, _ = route
    robot.goto_poi("front_desk")
    original = be.cancel_nav
    entered, release = threading.Event(), threading.Event()
    robot.nav_stop_timeout_sec = 1

    def blocked(tid):
        entered.set()
        assert release.wait(3)
        return original(tid)

    monkeypatch.setattr(be, "cancel_nav", blocked)
    first, help_request = _FakeVoiceResponse(), _FakeVoiceResponse()
    try:
        adapter.process_text_event("guest", "a", "停止导航", first)
        assert entered.wait(1)
        adapter.process_text_event("other", "b", "快停下，有人摔倒了", help_request)
        assert "120" in "".join(first.deltas + help_request.deltas)
        assert state.get_active_task()["ending_route"] is True
    finally:
        release.set()
    assert _wait_until(lambda: first.done + help_request.done == 1)
    assert first.item_done + help_request.item_done == 1
    assert state.get_active_task() is None and len(be.nav_states) == 1
    assert "停在这里" in "".join(first.deltas + help_request.deltas)


@pytest.mark.parametrize("fails", [True, False])
def test_guest_brake_takes_over_return_consultation_without_second_cancel(route, monkeypatch, fails):
    _, robot, be, state, adapter, _ = route
    robot.goto_poi("welcome_origin")
    entered, finish = threading.Event(), threading.Event()
    original = be.cancel_nav
    robot.nav_stop_timeout_sec = 0.4

    def blocked(tid):
        receipt = original(tid)
        entered.set()
        assert finish.wait(3)
        return receipt

    monkeypatch.setattr(be, "cancel_nav", blocked)
    if fails:
        monkeypatch.setitem(be.mock_telemetry, "stationary", False)
    qa, stop = _FakeVoiceResponse(), _FakeVoiceResponse()
    worker = threading.Thread(target=lambda: adapter.process_text_event("g", "faq", "早餐几点", qa))
    worker.start()
    try:
        assert entered.wait(1)
        assert robot.navigation_mode() == "guest_stopping"
        assert adapter.process_text_event("other", "wait", "等等我", stop) == "replied"
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
    finally:
        finish.set()
        worker.join(2)
    assert not worker.is_alive()
    assert _wait_until(lambda: stop.done == 1)
    assert ("硬件急停" if fails else "已停稳") in "".join(stop.deltas)
    assert not qa.deltas
    assert len([c for c in be.commands if c["cmd"] == "cancel_nav"]) == 1
    assert state.get_active_task()["phase"] == ("STOP_UNCONFIRMED" if fails else "WAITING_GUEST")
    assert not robot.continue_return()["ok"] and len(be.nav_states) == 1


def test_return_consultation_failed_brake_warns_instead_of_answering(route, monkeypatch):
    _, robot, be, state, adapter, _ = route
    robot.goto_poi("welcome_origin")
    monkeypatch.setitem(be.mock_telemetry, "stationary", False)
    reply = _FakeVoiceResponse()
    assert adapter.process_text_event("g", "faq", "早餐几点", reply) == "replied"
    assert _wait_until(lambda: reply.done == 1)
    assert "硬件急停" in "".join(reply.deltas) and "早餐" not in "".join(reply.deltas)
    assert state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
    assert adapter.process_text_event("g", "quiet", "别说了", _FakeVoiceResponse()) == "ignored_moving"


def test_staff_pause_racing_a_completed_voice_pause_owns_the_new_hold(route):
    engine, robot, be, state, _, _ = route
    owner = robot.goto_poi("front_desk")["owner_id"]
    first = engine.handle_text("g", "停").tool_results[0]
    taken = robot.pause_nav(reason="dashboard", owner_id=owner)
    assert taken["ok"] and first["hold_id"] != taken["hold_id"]
    assert state.get_active_task()["resume_authority"] == "staff_takeover"
    assert not robot.resume_nav(first["hold_id"])["ok"]
    assert "工作人员" in engine.handle_text("g", "继续带路").reply
    assert len(be.nav_states) == 1


def test_slow_dialogue_storage_and_broken_sdk_done_cannot_hide_stop(route, monkeypatch):
    engine, robot, _, state, adapter, _ = route
    robot.goto_poi("front_desk")
    entered, release = threading.Event(), threading.Event()
    spoken = []

    def slow_write(**_):
        entered.set()
        assert release.wait(3)
        raise OSError("test storage unavailable")

    class BrokenDone(_FakeVoiceResponse):
        def on_vlm_item_done(self, *args):
            raise RuntimeError("test SDK close failed")

    monkeypatch.setattr(engine.db, "record_dialogue_turn", slow_write)
    monkeypatch.setattr(robot, "play_tts", lambda text, **kw: spoken.append(text) or {"ok": True})
    try:
        assert adapter.process_text_event("g", "stop", "停", BrokenDone()) == "replied"
        assert entered.wait(1)
        assert _wait_until(lambda: len(spoken) == 1)
        assert "已停稳" in spoken[0] and state.get_active_task()["phase"] == "WAITING_GUEST"
    finally:
        release.set()
    assert _wait_until(lambda: not robot._stop_workers)


def test_cancel_retries_same_id_after_pending_clears_and_never_reissues_goal(route, monkeypatch):
    _, robot, be, _, _, _ = route
    tid = robot.goto_poi("front_desk")["task_id"]
    cancel, health = be.cancel_nav, be.health
    attempts, reads = [], []

    def delayed(number):
        attempts.append(number)
        if not reads:
            raise RobotBackendError("TASK_PENDING", "pending test")
        assert len(reads) >= 3
        return cancel(number)

    def probed():
        reads.append(True)
        return {**health(), "pnc_pending": len(reads) < 3}

    monkeypatch.setattr(be, "cancel_nav", delayed)
    monkeypatch.setattr(be, "health", probed)
    assert robot.pause_nav()["ok"]
    assert attempts == [tid, tid] and len(be.nav_states) == 1


def test_departure_busy_does_not_repeat_navigation(route, monkeypatch):
    _, robot, be, state, _, _ = route
    attempts = []

    def busy(*args):
        attempts.append(args)
        raise RobotBackendError("CHANNEL_BUSY", "test busy")

    monkeypatch.setattr(be, "navigate", busy)
    assert robot.goto_poi("front_desk")["error"] == "CHANNEL_BUSY"
    assert len(attempts) == 1 and state.get_active_task() is None
