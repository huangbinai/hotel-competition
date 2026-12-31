"""Reproduce out-of-order robot requests with explicit I/O barriers, without hardware."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime
import threading
from types import SimpleNamespace

import pytest

from conftest import open_fast_memory_db, shared_pois
from hdu_bridge import hdu_bridge
from hotel_bot.db import CN_TZ
from hotel_bot.programs.manager import ProgramManager
from hotel_bot.programs.playback import Interrupted, Playback
from hotel_bot.robot.backend import HduHttpBackend, MockRobotBackend, RobotBackendError
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState
from test_hdu_bridge_and_deploy import _FakeClock, _FakeRpc


@contextmanager
def blocked_call(monkeypatch, obj, name, *, when=lambda *a, **kw: True):
    """Block one call after its read, leaving subsequent calls free to overtake it."""
    original = getattr(obj, name)
    entered, release = threading.Event(), threading.Event()

    def blocked(*args, **kwargs):
        answer = original(*args, **kwargs)
        if not entered.is_set() and when(*args, **kwargs):
            entered.set()
            assert release.wait(5), f"{name} did not resume"
        return answer

    monkeypatch.setattr(obj, name, blocked)
    try:
        yield entered
    finally:
        release.set()


@pytest.fixture
def bridge():
    device = hdu_bridge.Bridge(
        _FakeRpc(), allow_motion=True, clock=_FakeClock(), resources=hdu_bridge.load_default_resources(),
    )
    device.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")
    device._lease({"session_id": "initial", "ttl_ms": 5000})
    try:
        yield device
    finally:
        device.close()


@pytest.fixture
def robot():
    db = open_fast_memory_db()
    state = AppState(db, mock=True)
    service = RobotService(MockRobotBackend(), state, db, pois=shared_pois(), auto_monitor=False)
    try:
        yield service
    finally:
        service.shutdown()
        db.close()


def test_shutdown_brakes_own_navigation_and_vetoes_restarts(robot):
    tid = robot.goto_poi("front_desk")["task_id"]
    robot.shutdown()
    assert robot.backend.nav_states[tid] == "CANCELLED"
    assert robot.state.get_active_task() is None
    assert not robot.goto_poi("front_desk")["ok"]
    assert not robot.perform_gesture("wave_hands")["ok"]
    robot.shutdown()
    assert [c["task_id"] for c in robot.backend.commands if c["cmd"] == "cancel_nav"] == [tid]


def test_shutdown_rejects_new_speech_and_screen_without_mutating_slots(robot):
    robot.shutdown()
    assert robot.play_tts("欢迎光临").get("error") == "SERVICE_CLOSED"
    assert robot.play_head_screen("hotel_expr_smile").get("error") == "SERVICE_CLOSED"
    assert not robot._head_screen.current_state()["active_sources"]
    assert not robot.backend.commands


def test_shutdown_during_echo_guard_does_not_submit_late_speech(robot, monkeypatch):
    robot.set_tts_observer(lambda text, lang: None)
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot, "_tts_observer") as entered:
            sending = pool.submit(robot.play_tts, "欢迎光临")
            assert entered.wait(2)
            robot.shutdown()
        assert sending.result(timeout=2).get("error") == "SERVICE_CLOSED"
    assert not robot.backend.commands


def test_screen_receipt_after_shutdown_cannot_publish_into_closed_services(robot, monkeypatch):
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot.backend, "play_head_screen") as entered:
            sending = pool.submit(robot.play_head_screen, "hotel_expr_smile")
            assert entered.wait(2)
            robot.shutdown()
        assert sending.result(timeout=2).get("error") == "SERVICE_CLOSED"
    assert not robot.db.list_events()


@pytest.mark.parametrize("resume", [False, True])
def test_program_queued_before_pause_cannot_acquire_a_new_owner_afterwards(robot, monkeypatch, resume):
    manager = ProgramManager(robot.db, robot, robot.state, mock_max_step_sec=0.1)
    entered, release = threading.Event(), threading.Event()
    acquire = robot.state.acquire_task

    def delayed_acquisition(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        return acquire(*args, **kwargs)

    monkeypatch.setattr(robot.state, "acquire_task", delayed_acquisition)
    try:
        with ThreadPoolExecutor() as pool:
            request = pool.submit(manager.start_program, "prog_lobby_solo_dance")
            try:
                assert entered.wait(1)
                robot.state.set_motion_paused(True)
                if resume:
                    robot.state.set_motion_paused(False)
            finally:
                release.set()
            assert not request.result(timeout=2)["ok"]
        assert not manager.list_runs() and not robot.backend.commands
        assert robot.state.get_active_task() is None
    finally:
        manager.shutdown_programs()


@pytest.mark.parametrize("stage", ["task_event", "run_record"])
def test_program_preempted_during_startup_never_reports_started(robot, monkeypatch, stage):
    manager = ProgramManager(robot.db, robot, robot.state, mock_max_step_sec=0.1)
    obj, method = ((robot.state, "publish_event") if stage == "task_event"
                   else (robot.db, "record_program_run"))
    try:
        with ThreadPoolExecutor() as pool:
            with blocked_call(monkeypatch, obj, method) as entered:
                request = pool.submit(manager.start_program, "prog_lobby_solo_dance")
                assert entered.wait(2)
                assert robot.state.get_active_task()["kind"] == "program"
                robot.state.set_motion_paused(True)
                robot.state.set_motion_paused(False)
            result = request.result(timeout=2)
        assert result.get("error") == "SAFETY_CHANGED" and not result["ok"]
        assert robot.state.get_active_task() is None and not robot.state.proactive_muted
        assert not robot.backend.commands
        runs = manager.list_runs()
        if stage == "task_event":
            assert not runs
        else:
            run, = runs
            assert run["status"] == "stopped" and run["ended_at"] and not run["steps"]
    finally:
        manager.shutdown_programs()


@pytest.mark.parametrize("stage", ["claim_schedule", "record_program_run"])
def test_preempted_schedule_is_missed_once_without_replaying(robot, monkeypatch, stage):
    manager = ProgramManager(robot.db, robot, robot.state, mock_max_step_sec=0.1)
    due = datetime(2026, 12, 30, 12, tzinfo=CN_TZ)
    schedule = manager.schedule_program(program_id="prog_lobby_solo_dance", delay_sec=0, now=due)
    assert schedule["ok"]
    try:
        with ThreadPoolExecutor() as pool:
            with blocked_call(monkeypatch, robot.db, stage) as entered:
                request = pool.submit(manager.tick_schedules, due)
                assert entered.wait(2)
                robot.state.set_motion_paused(True)
                robot.state.set_motion_paused(False)
            fired, = request.result(timeout=2)
        assert fired["result"].get("error") == "SAFETY_CHANGED"
        assert manager.tick_schedules(due) == []
        run, = manager.list_runs()
        assert run["schedule_id"] == schedule["schedule"]["schedule_id"]
        assert run["status"] == "missed" and not run["steps"]
        assert manager.list_schedules()[0]["last_status"] == "missed"
        assert not robot.backend.commands and not robot.state.proactive_muted
    finally:
        manager.shutdown_programs()


@pytest.mark.parametrize("replacement", ["", "a" * 24])
@pytest.mark.parametrize("reconnected", [False, True])
def test_old_inventory_read_cannot_restore_a_disconnected_or_replaced_bridge(
    robot, monkeypatch, replacement, reconnected,
):
    library = robot.library
    assert library.sync()["current"]
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot.backend, "resource_inventory") as entered:
            syncing = pool.submit(library.sync)
            assert entered.wait(1)
            library.observe_connection(replacement)
            if reconnected:
                library.observe_connection(robot.backend.inventory_instance)
            assert not library.view()["current"]
        assert not syncing.result(timeout=2)["current"]
    assert not library.view()["current"]
    assert library.sync()["current"]


@pytest.mark.parametrize("newer", ["status", "sync"])
def test_delayed_offline_status_cannot_revoke_a_fresher_inventory(robot, monkeypatch, newer):
    assert robot.library.sync()["current"]
    entered, release = threading.Event(), threading.Event()
    health = robot.backend.health

    def delayed_failure():
        if not entered.is_set():
            entered.set()
            assert release.wait(3)
            raise RobotBackendError("BRIDGE_TIMEOUT", "loopback")
        return health()

    monkeypatch.setattr(robot.backend, "health", delayed_failure)
    with ThreadPoolExecutor() as pool:
        old = pool.submit(robot.get_status)
        try:
            assert entered.wait(1)
            if newer == "status":
                assert robot.get_status()["online"]
            else:
                assert robot.library.sync()["current"]
        finally:
            release.set()
        assert not old.result(timeout=2)["online"]
    assert robot.library.view()["current"]
    robot.backend.mock_telemetry["online"] = False
    assert not robot.get_status()["online"] and not robot.library.view()["current"]


def test_old_status_response_cannot_overwrite_newer_stop_telemetry(robot, monkeypatch):
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot.backend, "telemetry") as entered:
            old = pool.submit(robot.get_status)
            assert entered.wait(1)
            robot.backend.mock_telemetry["estop"] = True
            assert robot.get_status()["telemetry"]["estop"] is True
        old.result(timeout=2)
    assert robot.state.snapshot()["robot_telemetry"]["estop"] is True


def test_shutdown_reconciles_delayed_navigation_receipt(robot, monkeypatch):
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot.backend, "navigate") as entered:
            result = pool.submit(robot.goto_poi, "front_desk")
            assert entered.wait(1)
            robot.shutdown()
        assert not result.result(timeout=2)["ok"]
    assert list(robot.backend.nav_states.values()) == ["CANCELLED"]
    assert robot.state.get_active_task() is None


def test_sync_cancel_joins_monitor_braking_for_the_same_global_pause(robot, monkeypatch):
    robot.nav_stop_timeout_sec = 0.5
    nav = robot.goto_poi("front_desk")
    robot.state.latch_emergency_pause("global pause")
    entered, release = threading.Event(), threading.Event()
    confirm = robot._cancel_and_confirm

    def delayed_confirm(tid):
        entered.set()
        assert release.wait(2)
        return confirm(tid)

    monkeypatch.setattr(robot, "_cancel_and_confirm", delayed_confirm)
    with ThreadPoolExecutor() as pool:
        monitor = pool.submit(robot._handle_abnormal_leg_exit, nav["owner_id"], nav["task_id"],
                              "front_desk", "zh", "PAUSED", robot._nav_stop_event)
        try:
            assert entered.wait(1)
            robot.state.set_motion_paused(True, "global pause")
            assert robot.goto_poi("elevator")["error"] == "MOTION_PAUSED"
            pending = robot.cancel_nav(asynchronous=True)
            assert pending["error"] == "GUEST_STOPPING"
            completion = robot.stop_feedback(pending["stop_id"])
            result = completion.result

            def release_and_wait(timeout=None):
                release.set()
                return result(timeout=timeout)

            monkeypatch.setattr(completion, "result", release_and_wait)
            cancelled = robot.cancel_nav()
            assert cancelled["ok"] and not cancelled["returning_origin"]
            assert cancelled["stop_id"] == pending["stop_id"]
        finally:
            release.set()
        monitor.result(timeout=2)
    assert robot.state.get_active_task() is None
    assert [c["task_id"] for c in robot.backend.commands if c["cmd"] == "cancel_nav"] == [nav["task_id"]]


def test_failed_monitor_start_cannot_leave_a_moving_robot(robot, monkeypatch):
    robot.auto_monitor = True
    start = threading.Thread.start

    def fail_monitor(thread):
        if thread.name.startswith("hotel-nav-"):
            raise RuntimeError("monitor unavailable")
        start(thread)

    monkeypatch.setattr(threading.Thread, "start", fail_monitor)
    result = robot.goto_poi("front_desk")
    assert not result["ok"]
    assert list(robot.backend.nav_states.values()) == ["CANCELLED"]
    assert robot.state.get_active_task() is None


def test_failed_acquisition_event_cannot_leave_unstarted_owner(robot, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("ledger full")

    with monkeypatch.context() as patch:
        patch.setattr(robot.db, "record_event", fail)
        with pytest.raises(OSError, match="ledger full"):
            robot.goto_poi("front_desk")
    assert robot.state.get_active_task() is None
    assert not robot.backend.nav_states
    assert robot.goto_poi("front_desk")["ok"]


def test_task_event_version_follows_transition_not_delayed_database_write(robot, monkeypatch):
    state = robot.state
    entered, release = threading.Event(), threading.Event()
    record = robot.db.record_event

    def delayed_write(category, name, payload):
        if (payload.get("active_task") or {}).get("owner_id") == "first":
            entered.set()
            assert release.wait(3)
        return record(category, name, payload)

    monkeypatch.setattr(robot.db, "record_event", delayed_write)
    with ThreadPoolExecutor() as pool:
        installing = pool.submit(state.set_active_task, {"kind": "nav", "owner_id": "first"})
        try:
            assert entered.wait(1)
            before = state.snapshot()
            state.set_active_task({"kind": "nav", "owner_id": "next"})
            latest = state.snapshot()
        finally:
            release.set()
        installing.result(timeout=2)
    assert latest["task_version"] > before["task_version"]
    events = [item["payload"] for item in robot.db.list_events() if item["name"] == "active_task_changed"]
    # The first transition reached the ledger last (list_events is newest-first).
    assert [e["active_task"]["owner_id"] for e in events] == ["first", "next"]
    assert {e["active_task"]["owner_id"]: e["task_version"] for e in events} == {
        "first": before["task_version"], "next": latest["task_version"],
    }


def test_action_receipt_survives_task_release_event_failure(robot, monkeypatch, caplog):
    record = robot.db.record_event

    def fail_release(category, name, body):
        if name == "active_task_changed" and body["active_task"] is None:
            raise OSError("release event unavailable")
        return record(category, name, body)

    monkeypatch.setattr(robot.db, "record_event", fail_release)
    result = robot.perform_gesture("wave_hands")
    assert result["ok"] and result["cmd_id"]
    assert robot.state.get_active_task() is None
    assert "release event unavailable" in caplog.text


def test_navigation_stays_monitored_when_accepted_event_fails(robot, monkeypatch, caplog):
    robot.auto_monitor = True
    record = robot.db.record_event

    def fail_accepted(category, name, body):
        if (body.get("active_task") or {}).get("phase") == "NAVIGATING":
            raise OSError("ledger full")
        return record(category, name, body)

    monkeypatch.setattr(robot.db, "record_event", fail_accepted)
    assert robot.goto_poi("front_desk")["ok"]
    assert robot._nav_monitor_thread.is_alive()
    assert "ledger full" in caplog.text


def test_resume_preflight_exception_restores_wait(robot, monkeypatch):
    robot.goto_poi("front_desk")
    hold = robot.pause_nav()["hold_id"]

    def fail(*args):
        raise RuntimeError("sensor unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(robot, "_check_restart", fail)
        assert not robot.resume_nav(hold)["ok"]
    assert robot.state.get_active_task()["phase"] == "WAITING_GUEST"
    assert robot.resume_nav(hold)["ok"]


def test_return_denial_alert_failure_does_not_strand_stop(robot, monkeypatch):
    robot.goto_poi("front_desk")

    def fail(*args):
        raise OSError("ledger full")

    robot.backend.mock_telemetry["charging"] = True
    monkeypatch.setattr(robot.db, "record_alert", fail)
    result = robot.cancel_nav(return_origin=True)
    assert result["stopped"] and not result["returning_origin"]
    assert robot.stop_feedback(result["stop_id"]).result(timeout=1) == result
    assert robot.state.get_active_task() is None


def test_manual_stop_without_trace_never_aborts_unrelated_actions(robot):
    result = robot.stop_manual_tts()
    assert result["ok"] and not result["stopped"]
    assert not robot.backend.commands


def test_manual_stop_overtakes_tts_and_targets_only_delayed_trace(robot, monkeypatch):
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot.backend, "play_tts") as entered:
            first = pool.submit(robot.broadcast_tts, "欢迎光临")
            assert entered.wait(1)
            assert not robot.broadcast_tts("第二条播报")["ok"]
            stop = robot.stop_manual_tts()
            assert stop["ok"] and not stop["stopped"]
        assert first.result(timeout=2)["error"] == "CANCELLED"
    assert [c["cmd"] for c in robot.backend.commands] == ["play_tts", "stop_tts"]
    assert robot.backend.commands[0]["trace_id"] == robot.backend.commands[1]["trace_id"]
    assert not robot.stop_manual_tts()["stopped"]


@pytest.mark.parametrize("interruption", ["privacy", "stop"])
def test_manual_tts_rechecks_after_blocking_head_screen(robot, monkeypatch, interruption):
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot, "play_head_screen") as entered:
            sending = pool.submit(robot.broadcast_tts, "欢迎光临", asset_id="hotel_expr_welcome")
            assert entered.wait(1)
            if interruption == "privacy":
                robot.state.set_privacy_session("visitor")
            else:
                robot.stop_manual_tts()
        assert not sending.result(timeout=2)["ok"]
    assert not [c for c in robot.backend.commands if c["cmd"] in ("play_tts", "stop_aimdk")]


def test_failed_manual_stop_keeps_trace_for_retry(robot, monkeypatch):
    trace = robot.broadcast_tts("欢迎光临")["trace_id"]
    with monkeypatch.context() as patch:
        patch.setattr(robot.backend, "stop_tts", lambda ident: {"ok": True, "trace_id": ident, "stopped": False})
        assert not robot.stop_manual_tts()["ok"]
    assert robot.stop_manual_tts()["trace_id"] == trace
    assert not robot.stop_manual_tts()["stopped"]


@pytest.mark.parametrize("fail_first_stop", [False, True])
def test_second_broadcast_timeout_does_not_forget_the_playing_trace(robot, monkeypatch, fail_first_stop):
    playing = robot.broadcast_tts("欢迎光临")["trace_id"]
    stopped = []

    def timeout(*args, **kwargs):
        raise RobotBackendError("BRIDGE_TIMEOUT", "loopback", attempted_id="lost")

    def stop(trace):
        stopped.append(trace)
        return {"ok": True, "trace_id": trace, "stopped": not fail_first_stop or len(stopped) > 1}

    monkeypatch.setattr(robot.backend, "play_tts", timeout)
    monkeypatch.setattr(robot.backend, "stop_tts", stop)
    assert not robot.broadcast_tts("第二条播报")["ok"]
    assert stopped == ["lost"]
    if fail_first_stop:
        assert robot.broadcast_tts("第三条播报")["error"] == "STOP_UNCONFIRMED"
    assert robot.stop_manual_tts()["ok"]
    assert stopped.count(playing) == 1 and stopped.count("lost") == 1 + int(fail_first_stop)
    assert not robot.stop_manual_tts()["stopped"]


def test_two_manual_stops_share_the_trace_receipt(robot, monkeypatch):
    playing = robot.broadcast_tts("欢迎光临")["trace_id"]
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot.backend, "stop_tts") as entered:
            first = pool.submit(robot.stop_manual_tts)
            assert entered.wait(1)
            second = pool.submit(robot.stop_manual_tts)
        assert first.result(timeout=2)["ok"] and second.result(timeout=2)["ok"]
    assert [c["trace_id"] for c in robot.backend.commands if c["cmd"] == "stop_tts"] == [playing]


def test_second_shortcut_timeout_brakes_existing_motion_and_keeps_both_failed_ids(robot, monkeypatch):
    monkeypatch.setattr(robot.backend, "play_action", lambda *a, **kw: {
        "ok": True, "accepted": True, "status": "STARTED", "cmd_id": "playing",
    })
    assert robot.perform_gesture("wave_hands")["ok"]
    stopped = []

    def timeout(*args, **kwargs):
        raise RobotBackendError("BRIDGE_TIMEOUT", "loopback", attempted_id="lost")

    def stop(cmd):
        stopped.append(cmd)
        return {"ok": True, "cmd_id": cmd, "stopped": len(stopped) > 2}

    monkeypatch.setattr(robot.backend, "play_action", timeout)
    monkeypatch.setattr(robot.backend, "stop_action", stop)
    assert robot.perform_gesture("wave_hands")["error"] == "STOP_UNCONFIRMED"
    assert robot.state.motion_paused and stopped == ["lost", "playing"]
    assert robot.state.set_motion_paused(False)
    assert sorted(stopped[2:]) == ["lost", "playing"]
    assert not robot.state.motion_paused


def test_gesture_cannot_borrow_parked_owner_after_return_has_started(robot, monkeypatch):
    robot.state.set_active_task({"kind": "nav", "phase": "DWELLING", "owner_id": "guide"})
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot, "note_chat_activity") as entered:
            waving = pool.submit(robot.perform_gesture, "wave_hands")
            assert entered.wait(1)
            robot.state.update_active_task("guide", {"phase": "RETURNING_ORIGIN"})
        assert not waving.result(timeout=2)["ok"]
    assert not [c for c in robot.backend.commands if c["cmd"] == "play_action"]
    assert robot.state.can_run_under_owner("guide")


@pytest.mark.parametrize("arrival", [False, True])
def test_action_cancelled_during_lease_renewal_never_sent(robot, monkeypatch, arrival):
    from hotel_bot.robot.prompts import ARRIVAL_GESTURE_BY_POI

    mock = robot.backend
    client = HduHttpBackend("http://127.0.0.1")
    monkeypatch.setattr(robot, "backend", client)
    cancel = threading.Event()
    writes = []

    def request(endpoint, payload=None, **kwargs):
        if endpoint == "telemetry":
            return mock.telemetry()
        if endpoint == "clearance":
            return mock.clearance(kwargs["radius_m"])
        if endpoint == "aimdk/action":
            writes.append(payload)
        return {"ok": True, "accepted": True, **payload}

    monkeypatch.setattr(client, "_request", request)
    try:
        with ThreadPoolExecutor() as pool:
            with blocked_call(monkeypatch, client, "_request", when=lambda url, *a, **kw: url == "lease") as entered:
                if arrival:
                    sending = pool.submit(robot.play_arrival_mcap, ARRIVAL_GESTURE_BY_POI["front_desk"], stop_event=cancel)
                else:
                    sending = pool.submit(robot.perform_gesture, "wave_hands", cancel_event=cancel)
                assert entered.wait(1)
                cancel.set()
            assert sending.result(timeout=2)["error"] == "CANCELLED"
        assert not writes
    finally:
        client.close()


@pytest.mark.parametrize("source", ["arrival", "program", "checkin"])
def test_cancelled_speech_never_dispatches_after_renewal(robot, monkeypatch, source):
    client = HduHttpBackend("http://127.0.0.1")
    monkeypatch.setattr(robot, "backend", client)
    robot.arrival_gesture_enabled = False
    monkeypatch.setattr(robot, "_confirm_arrival_stop", lambda *args: True)
    robot.state.set_active_task({"kind": "program" if source == "program" else "nav", "owner_id": "owner"})
    cancel = threading.Event()
    writes = []

    def request(endpoint, payload=None, **kwargs):
        if endpoint == "aimdk/tts":
            writes.append(payload)
        return {"ok": True, "accepted": True, "status": "COMPLETED", **(payload or {})}

    monkeypatch.setattr(client, "_request", request)
    try:
        with ThreadPoolExecutor() as pool:
            with blocked_call(monkeypatch, client, "_request", when=lambda url, *a, **kw: url == "lease") as entered:
                if source == "arrival":
                    sending = pool.submit(robot._perform_stop_arrival, "owner", 7, "front_desk", "zh", cancel)
                elif source == "program":
                    cue = Playback(robot, "owner", cancel, lambda patch: None, mock_limit=0.1)
                    sending = pool.submit(cue._speak, "欢迎光临", "zh")
                else:
                    sending = pool.submit(robot.play_checkin_prompt, "欢迎光临", "zh", stop=cancel)
                assert entered.wait(1)
                cancel.set()
            if source == "program":
                with pytest.raises(Interrupted):
                    sending.result(timeout=2)
            elif source == "arrival":
                assert not sending.result(timeout=2)
            else:
                assert sending.result(timeout=2)["error"] == "CANCELLED"
        assert not writes
    finally:
        robot.state.set_active_task(None)
        client.close()


@pytest.mark.parametrize("event", ["pause", "shutdown"])
def test_accepted_shortcut_is_still_stoppable_after_task_slot_released(robot, monkeypatch, event):
    stops = []

    def play(*args, **kwargs):
        return {"ok": True, "accepted": True, "cmd_id": "running", "status": "STARTED"}

    def stop(cmd_id):
        stops.append(cmd_id)
        return {"ok": True, "cmd_id": cmd_id, "stopped": True}

    monkeypatch.setattr(robot.backend, "play_action", play)
    monkeypatch.setattr(robot.backend, "stop_action", stop, raising=False)
    assert robot.perform_gesture("welcome_dance_01")["ok"]
    assert robot.state.get_active_task() is None
    if event == "pause":
        robot.state.set_motion_paused(True)
    robot.shutdown()
    assert stops == ["running"]


def test_targeted_action_stop_cannot_interrupt_a_later_dance(bridge):
    command = {"cmd_id": "old", "kind": "dance", "dance_id": "welcome_dance_01"}
    assert bridge.dispatch("POST", "/api/v1/aimdk/action", command)[1]["accepted"]
    assert bridge.dispatch("POST", "/api/v1/aimdk/action/stop", {"cmd_id": "old"})[1]["stopped"]
    assert bridge.dispatch("POST", "/api/v1/aimdk/action", {**command, "cmd_id": "new"})[1]["accepted"]
    reply = bridge.dispatch("POST", "/api/v1/aimdk/action/stop", {"cmd_id": "old"})[1]
    assert reply["ok"] and not reply["stopped"]
    assert bridge.health()["active_action_cmd_id"] == "new"
    assert [payload["cmd_id"] for name, payload in bridge.rpc.calls if name == "ActionStop"] == ["old"]


def test_failed_manual_stop_must_be_reconciled_before_global_unlock(robot, monkeypatch):
    monkeypatch.setattr(robot.backend, "play_action", lambda *a, **kw: {
        "ok": True, "accepted": True, "cmd_id": "running", "status": "STARTED",
    })
    assert robot.perform_gesture("welcome_dance_01")["ok"]
    with monkeypatch.context() as patch:
        patch.setattr(robot.backend, "stop_action", lambda cmd: {"ok": False, "cmd_id": cmd})
        robot.state.set_motion_paused(True)
        assert robot.state.motion_paused and robot._manual_motion_id == "running"
        assert robot.state.set_motion_paused(False) is None
        assert robot.state.motion_paused
        assert not robot.goto_poi("elevator")["ok"]
    assert robot.state.set_motion_paused(False)
    assert not robot.state.motion_paused and robot._manual_motion_id is None


@pytest.mark.parametrize("channel", ["action", "tts"])
@pytest.mark.parametrize("timeout", ["after_accept", "before_delivery", "wrong_echo"])
def test_manual_lost_receipt_cancels_only_the_original_wire_id(robot, bridge, monkeypatch, channel, timeout):
    client = HduHttpBackend("http://127.0.0.1")
    client._session_id = "initial"
    monkeypatch.setattr(robot, "backend", client)
    sent, stopped = [], []
    endpoint = "aimdk/" + channel
    field = "cmd_id" if channel == "action" else "trace_id"

    def request(path, payload=None, **kwargs):
        if path == "telemetry":
            return bridge.telemetry()
        if path == "clearance":
            return bridge.sensor.report(kwargs["radius_m"])
        if path == endpoint:
            sent.append(payload.copy())
            if timeout == "before_delivery":
                raise RobotBackendError("BRIDGE_TIMEOUT", "loopback")
        if path == endpoint + "/stop":
            stopped.append(payload[field])
        status, reply = bridge.dispatch("POST", "/api/v1/" + path, payload)
        if status != 200 or not reply["ok"]:
            raise RobotBackendError(reply["error"], "loopback", status)
        if path == endpoint:
            if timeout == "wrong_echo":
                return {**reply, field: "not-the-sent-id"}
            raise RobotBackendError("BRIDGE_TIMEOUT", "loopback")
        return reply

    monkeypatch.setattr(client, "_request", request)
    try:
        result = robot.perform_gesture("wave_hands") if channel == "action" else robot.broadcast_tts("欢迎光临")
        assert not result["ok"] and len(sent) == 1
        assert stopped == [sent[0][field]]
        if timeout == "before_delivery":
            status, reply = bridge.dispatch("POST", "/api/v1/" + endpoint, sent[0])
            assert status == 409 and reply["error"] == "INTERRUPTED"
            assert not [m for m, _ in bridge.rpc.calls if m in ("Action", "PlayTTS")]
        assert not bridge._active
    finally:
        client.close()


def test_expiring_lease_cannot_abort_the_next_session(bridge, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    abort = bridge._abort

    def delayed_abort(reason, **kwargs):
        if reason == "LEASE_EXPIRED":
            entered.set()
            assert release.wait(3)
        return abort(reason, **kwargs)

    monkeypatch.setattr(bridge, "_abort", delayed_abort)
    reset = {"session_id": "next", "ttl_ms": 5000, "reset_expired": True}
    bridge.clock.advance(5001)
    with ThreadPoolExecutor() as pool:
        old = pool.submit(bridge.expire)
        try:
            assert entered.wait(1)
            status, result = bridge.dispatch("POST", "/api/v1/lease", reset)
            assert status == 409 and not result["ok"]
        finally:
            release.set()
        old.result(timeout=2)
    assert bridge._lease(reset)["ok"]


@pytest.mark.parametrize("fault", ["missing", "partial", "other_session", "other_instance", "wrong_epoch"])
def test_negotiated_dispatch_permits_cannot_silently_disappear(bridge, monkeypatch, fault):
    client = HduHttpBackend("http://127.0.0.1")
    client._session_id = "initial"
    first = True

    def request(endpoint, payload, **kwargs):
        nonlocal first
        assert endpoint == "lease", "invalid renewal must not dispatch a command"
        receipt = bridge._lease(payload)
        if first:
            first = False
            return receipt
        grants = receipt["dispatch_permits"]
        if fault == "missing":
            del receipt["dispatch_permits"]
        elif fault == "partial":
            del grants["action"]
        elif fault == "other_session":
            grants["action"][1] = "different"
        elif fault == "other_instance":
            grants["action"][0] = "different"
        else:
            grants["action"][2] = False
        return receipt

    monkeypatch.setattr(client, "_request", request)
    try:
        client.ensure_lease()
        with pytest.raises(RobotBackendError, match="BRIDGE_INVALID_BODY"):
            client.ensure_lease(force=True)
        with pytest.raises(RobotBackendError, match="BRIDGE_INVALID_BODY"):
            client.play_action("action", "wave_hands")
        assert not client._lease_active
    finally:
        client.close()


@pytest.mark.parametrize("intervening_stop", [False, True])
def test_idle_lease_retry_is_vetoed_by_a_newer_wire_stop(bridge, monkeypatch, intervening_stop):
    client = HduHttpBackend("http://127.0.0.1")
    client._session_id = "initial"
    writes = []

    def request(endpoint, payload, **kwargs):
        if endpoint == "aimdk/action":
            writes.append(payload)
            if len(writes) == 1:
                bridge.clock.advance(5001)
                bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")
        status, reply = bridge.dispatch("POST", "/api/v1/" + endpoint, payload)
        if status != 200 or not reply["ok"]:
            if endpoint == "aimdk/action" and intervening_stop:
                assert bridge.dispatch("POST", "/api/v1/aimdk/stop")[1]["ok"]
            raise RobotBackendError(reply["error"], "loopback", status)
        return reply

    monkeypatch.setattr(client, "_request", request)
    try:
        if intervening_stop:
            with pytest.raises(RobotBackendError, match="INTERRUPTED"):
                client.play_action("action", "wave_hands")
            assert len(writes) == 1 and not bridge._active
        else:
            assert client.play_action("action", "wave_hands")["accepted"]
            assert len(writes) == 2 and writes[0]["cmd_id"] == writes[1]["cmd_id"]
        assert sum(m == "Action" for m, _ in bridge.rpc.calls) == int(not intervening_stop)
    finally:
        client.close()


def test_shutdown_sends_native_stop_before_closing_ros_even_if_screen_cleanup_fails(bridge):
    events = []
    ros = hdu_bridge.ros_rpc

    def call(service, payload, *, timeout_sec):
        assert service == ros.SEND_MOTION_COMMAND
        assert ros.decode_wire_fields(payload)[4] == [ros.MC_STATUS_STOP]
        events.append("stop")
        return {"ok": True, "header_code": 0, "wrapper_code": 0}

    def close_screen():
        events.append("screen")
        raise OSError("screen teardown")

    bridge._head_screen = SimpleNamespace(close=close_screen)
    bridge._ros_client = SimpleNamespace(call=call, close=lambda: events.append("ros"))
    with bridge._lock:
        bridge._active["action"] = hdu_bridge.MotionJob(
            "running", pending=False, method=ros.SEND_MOTION_COMMAND, motion_cmd_id="test",
        )
    with pytest.raises(OSError, match="screen teardown"):
        bridge.close()
    assert events == ["stop", "screen", "ros"]
    assert not bridge._active
    with pytest.raises(hdu_bridge.BridgeError, match="CLIENT_CLOSED"):
        bridge._play_ros(ros.SEND_MOTION_COMMAND, "test")
    assert events == ["stop", "screen", "ros"]


def test_native_motion_poll_does_not_block_emergency_rpc_or_reinstate_old_job(bridge, monkeypatch):
    ros = hdu_bridge.ros_rpc
    reading, release, stopped = threading.Event(), threading.Event(), threading.Event()
    transports = []

    class Transport:
        def __init__(self, write_guard=None):
            self.closing = threading.Event()
            self.closed = False
            transports.append(self)

        def __call__(self, service, request, timeout):
            if service == ros.GET_MOTION_STATUS:
                reading.set()
                assert release.wait(3)
            else:
                assert service == ros.SEND_MOTION_COMMAND
                assert ros.decode_wire_fields(ros.wrapper_octets(request.data))[4] == [ros.MC_STATUS_STOP]
                stopped.set()
            return SimpleNamespace(code=0, serialization_type="pb", data=b"\x0a\x00")

        def close(self):
            self.closed = True

    monkeypatch.setattr(ros, "_RosTransport", Transport)
    bridge._ros_client = ros.RosRpcClient(allow_write=True)
    with bridge._lock:
        bridge._active["action"] = hdu_bridge.MotionJob(
            "running", pending=False, method=ros.SEND_MOTION_COMMAND, motion_cmd_id="test",
            deadline=bridge.clock() + 10000,
        )
    with ThreadPoolExecutor() as pool:
        poll = pool.submit(bridge.dispatch, "GET", "/api/v1/aimdk/action/status?cmd_id=running")
        try:
            assert reading.wait(1)
            emergency = pool.submit(bridge.dispatch, "POST", "/api/v1/estop")
            assert stopped.wait(1) and not poll.done()
            assert emergency.result(timeout=1)[1]["action_aborted"]
        finally:
            release.set()
        assert poll.result(timeout=1)[1]["error"] == "INTERRUPTED"
    assert not bridge._active and bridge.health()["estop_latched"]
    bridge.close()
    assert len(transports) == 2 and all(t.closed for t in transports)


def test_legacy_stop_still_in_transit_keeps_later_motion_blocked(bridge, monkeypatch):
    body = {"cmd_id": "old", "kind": "dance", "dance_id": "welcome_dance_01"}
    assert bridge.dispatch("POST", "/api/v1/aimdk/action", body)[1]["accepted"]
    stop = ("POST", "/api/v1/aimdk/action/stop", {"cmd_id": "old"})
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, bridge.rpc, "call", when=lambda method, payload: method == "ActionStop") as entered:
            first = pool.submit(bridge.dispatch, *stop)
            assert entered.wait(1)
            assert bridge.dispatch(*stop)[1]["ok"]
            next_motion = ("POST", "/api/v1/aimdk/action", {**body, "cmd_id": "new"})
            status, reply = bridge.dispatch(*next_motion)
            assert status == 409 and reply["error"] == "CHANNEL_BUSY"
        assert first.result(timeout=2)[1]["ok"]
    assert bridge.dispatch(*next_motion)[1]["accepted"]


@pytest.mark.parametrize("failure", ["watchdog", "cleanup"])
def test_server_always_releases_the_bound_socket(bridge, monkeypatch, failure):
    events = []

    def fail(*args):
        raise RuntimeError(failure)

    server = hdu_bridge.ThreadingHTTPServer
    monkeypatch.setattr(server, "__init__", lambda *args: events.append("bound"))
    monkeypatch.setattr(server, "server_close", lambda *args: events.append("released"))
    with pytest.raises(RuntimeError, match=failure):
        if failure == "watchdog":
            monkeypatch.setattr(threading.Thread, "start", fail)
            hdu_bridge.BridgeServer(bridge)
        else:
            monkeypatch.setattr(threading.Thread, "start", lambda thread: None)
            instance = hdu_bridge.BridgeServer(bridge)
            with monkeypatch.context() as patch:
                patch.setattr(bridge, "close", fail)
                instance.server_close()
    assert events == ["bound", "released"]


def test_old_packet_after_estop_clear_cannot_recover_as_an_idle_lease(bridge, monkeypatch):
    client = HduHttpBackend("http://127.0.0.1")
    client._session_id = "initial"
    writes = []

    def request(endpoint, payload, **kwargs):
        if endpoint == "aimdk/action":
            writes.append(payload)
            if len(writes) == 1:
                assert bridge.dispatch("POST", "/api/v1/estop")[1]["ok"]
                assert bridge.dispatch("POST", "/api/v1/estop/clear", {"cmd_id": "newer"})[1]["ok"]
        status, reply = bridge.dispatch("POST", "/api/v1/" + endpoint, payload)
        if status != 200 or not reply["ok"]:
            raise RobotBackendError(reply["error"], "loopback", status)
        return reply

    monkeypatch.setattr(client, "_request", request)
    try:
        with pytest.raises(RobotBackendError, match="INTERRUPTED"):
            client.play_action("action", "wave_hands")
        assert len(writes) == 1
        assert not [m for m, _ in bridge.rpc.calls if m == "Action"]
        assert client.play_action("action", "wave_hands")["accepted"]
    finally:
        client.close()


def test_emergency_brakes_every_channel_even_when_threads_are_exhausted(bridge, monkeypatch):
    assert bridge.dispatch("POST", "/api/v1/aimdk/action", {
        "cmd_id": "dance", "kind": "dance", "dance_id": "welcome_dance_01",
    })[1]["ok"]
    assert bridge.dispatch("POST", "/api/v1/aimdk/tts", {"trace_id": "speech", "text": "欢迎光临"})[1]["ok"]

    def fail_start(thread):
        raise RuntimeError("no threads")

    monkeypatch.setattr(threading.Thread, "start", fail_start)
    _, result = bridge.dispatch("POST", "/api/v1/estop")
    assert result["estop_latched"] and result["action_aborted"] and result["tts_stopped"]
    assert not bridge._active


def test_clear_during_emergency_call_cannot_unlock_or_hide_warning(robot, monkeypatch):
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot.backend, "trigger_estop") as entered:
            stopping = pool.submit(robot.trigger_estop)
            assert entered.wait(1)
            assert not robot.clear_estop()["ok"]
        assert stopping.result(timeout=2)["ok"]
    assert robot.backend.health()["estop_latched"] and robot.state.motion_paused
    assert robot._head_screen.current_state()["source"] == "safety_estop"
    assert robot.clear_estop()["ok"]


def test_old_unlock_notification_cannot_remove_new_warning(robot, monkeypatch):
    assert robot.trigger_estop()["ok"]
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, robot.state, "set_motion_paused", when=lambda paused, *a, **kw: not paused) as entered:
            clearing = pool.submit(robot.clear_estop)
            assert entered.wait(1)
            assert robot.trigger_estop()["ok"]
        assert not clearing.result(timeout=2)["ok"]
    assert robot._head_screen.current_state()["source"] == "safety_estop"
    assert robot.backend.health()["estop_latched"] and robot.state.motion_paused


def test_slow_estop_clear_cannot_erase_a_newer_estop(bridge, monkeypatch):
    assert bridge.dispatch("POST", "/api/v1/estop")[1]["estop_latched"]
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, bridge, "telemetry") as entered:
            clearing = pool.submit(bridge.dispatch, "POST", "/api/v1/estop/clear", {"cmd_id": "old"})
            assert entered.wait(1)
            assert bridge.dispatch("POST", "/api/v1/estop")[1]["estop_latched"]
        status, reply = clearing.result(timeout=2)
    assert status == 409 and not reply["ok"]
    assert bridge.health()["estop_latched"]
    assert bridge.dispatch("POST", "/api/v1/estop/clear", {"cmd_id": "fresh"})[1]["ok"]


@pytest.mark.parametrize("kind,logical", [("dance", "welcome_dance_01"), ("action", "point_left")])
def test_aimdk_stop_overtakes_motion_preflight(bridge, monkeypatch, kind, logical):
    body = {"cmd_id": "old", "kind": kind, f"{kind}_id": logical}
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, bridge, "_motion_snapshot") as entered:
            sending = pool.submit(bridge.dispatch, "POST", "/api/v1/aimdk/action", body)
            assert entered.wait(1)
            assert bridge.dispatch("POST", "/api/v1/aimdk/stop", {"include_tts": False})[1]["ok"]
        status, reply = sending.result(timeout=2)
    assert status == 409 and reply["error"] == "INTERRUPTED"
    assert not [m for m, _ in bridge.rpc.calls if m in ("Dance", hdu_bridge.SKILLPILOT_MOTION_METHOD)]
    assert bridge.health()["active_action_cmd_id"] is None
    assert bridge.dispatch("POST", "/api/v1/aimdk/action", {**body, "cmd_id": "fresh"})[1]["accepted"]


def test_expired_navigation_preflight_cannot_borrow_replacement_lease(bridge, monkeypatch):
    body = {
        "task_id": 45, "map_id": "1798259668456", "target": {"id": 15},
        "path": "PlanningNaviToGoal", "payload": {"target_id": 15},
    }
    with ThreadPoolExecutor() as pool:
        with blocked_call(monkeypatch, bridge, "_motion_snapshot") as entered:
            sending = pool.submit(bridge.dispatch, "POST", "/api/v1/pnc/navigate", body)
            assert entered.wait(1)
            bridge.clock.advance(5001)
            bridge.expire()
            bridge._lease({"session_id": "other", "ttl_ms": 5000, "reset_expired": True})
        status, reply = sending.result(timeout=2)
    assert status == 409 and reply["error"] == "INTERRUPTED"
    assert not [m for m, _ in bridge.rpc.calls if m in hdu_bridge.PNC_GOALS]
    assert not bridge.health()["pnc_pending"]


@pytest.mark.parametrize("kind", ["action", "tts"])
def test_stop_overtakes_write_in_transit_to_bridge(bridge, monkeypatch, kind):
    client = HduHttpBackend("http://127.0.0.1")
    client._session_id = "initial"
    sent, deliver = threading.Event(), threading.Event()

    def request(endpoint, payload, **kwargs):
        if endpoint == f"aimdk/{kind}" and not sent.is_set():
            sent.set()
            assert deliver.wait(3)
        status, reply = bridge.dispatch("POST", "/api/v1/" + endpoint, payload)
        if status != 200 or not reply["ok"]:
            raise RobotBackendError(reply["error"], "loopback", status)
        return reply

    monkeypatch.setattr(client, "_request", request)

    def issue():
        return client.play_tts("欢迎光临") if kind == "tts" else client.play_action("action", "wave_hands")

    try:
        with ThreadPoolExecutor() as pool:
            old = pool.submit(issue)
            try:
                assert sent.wait(1)
                assert client.stop_aimdk()["ok"]
            finally:
                deliver.set()
            with pytest.raises(RobotBackendError, match="INTERRUPTED"):
                old.result(timeout=2)
        assert not [name for name, _ in bridge.rpc.calls if name in ("Action", "PlayTTS")]
        assert issue()["accepted"]
        assert all("_dispatch_permit" not in payload for _, payload in bridge.rpc.calls)
    finally:
        client.close()


@pytest.mark.parametrize("nav_first", [True, False])
def test_legacy_motion_and_pnc_cannot_run_together(bridge, nav_first):
    nav = ("POST", "/api/v1/pnc/navigate", {
        "task_id": 80, "map_id": "1798259668456", "target": {"id": 15},
        "path": "PlanningNaviToGoal", "payload": {"target_id": 15},
    })
    dance = ("POST", "/api/v1/aimdk/action", {
        "cmd_id": "dance", "kind": "dance", "dance_id": "welcome_dance_01",
    })
    first, second = (nav, dance) if nav_first else (dance, nav)
    assert bridge.dispatch(*first)[1]["accepted"]
    status, reply = bridge.dispatch(*second)
    assert status == 409 and reply["error"] == "CHANNEL_BUSY"
    assert len([name for name, _ in bridge.rpc.calls if name in ("Dance", "PlanningNaviToGoal")]) == 1


def test_checkin_wave_cannot_use_reduced_arrival_clearance(bridge):
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.8]), source="/scan")
    _, reply = bridge.dispatch("POST", "/api/v1/aimdk/action", {
        "cmd_id": "kiosk", "kind": "checkin_gesture", "gesture_target": "wave_hands",
        "clearance_tier": "arrival_gesture",
    })
    assert not reply["ok"]
    assert not [name for name, _ in bridge.rpc.calls if name == "CheckinGesture"]


def test_estop_does_not_queue_behind_renewal_or_revive_its_sender(monkeypatch):
    client = HduHttpBackend("http://127.0.0.1")
    stopped = threading.Event()
    writes = []

    def request(endpoint, payload, **kwargs):
        if endpoint == "estop":
            stopped.set()
        if endpoint == "aimdk/action":
            writes.append(payload)
        return {"ok": True, **payload}

    monkeypatch.setattr(client, "_request", request)
    try:
        with ThreadPoolExecutor() as pool:
            with blocked_call(monkeypatch, client, "_request", when=lambda url, *a, **kw: url == "lease") as entered:
                action = pool.submit(client.play_action, "action", "wave_hands")
                assert entered.wait(1)
                stop = pool.submit(client.trigger_estop)
                assert stopped.wait(1), "the emergency POST was blocked on a lease response"
            assert stop.result(timeout=2)["ok"]
            with pytest.raises(RobotBackendError, match="INTERRUPTED"):
                action.result(timeout=2)
        assert not writes and not client._lease_active
    finally:
        client.close()
