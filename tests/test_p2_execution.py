"""P2 program acceptance tests. No services, voice login, network or robot required."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
import sqlite3
import threading
import time

import pytest

from hotel_bot.db import CN_TZ, Database
from hotel_bot.programs.composer import Resources
from hotel_bot.programs.plan import DANCES, GESTURES, SCREENS, compile_plan, compile_record, static_step
from hotel_bot.programs.templates import builtins
from p2_handoff_fixture import handoff_plan
from hotel_bot.robot.backend import MockRobotBackend, RobotBackendError
from hotel_bot.robot.head_screen import HeadScreenCoordinator, HeadScreenPriority
from hotel_bot.robot.service import PHOTO_CLIPS, RobotService
from hotel_bot.state import AppState
from hotel_bot.workflows import WorkflowManager


@pytest.fixture
def stage():
    db = Database(":memory:")
    db.open()
    be = MockRobotBackend()
    state = AppState(db, mock=True)
    bot = RobotService(be, state, db, pois=[], auto_monitor=False)
    wf = WorkflowManager(db, bot, state, mock_max_step_sec=0.08)
    try:
        yield wf, be
    finally:
        wf.shutdown()
        bot.shutdown()
        db.close()


@pytest.fixture
def clock_stage(stage, monkeypatch):
    """Uncompressed execution tests need the same advertised inventory as the HTTP bridge."""
    wf, be = stage
    health = be.health
    monkeypatch.setattr(be, "health", lambda: {**health(), "program_resources": {
        "action": sorted(GESTURES), "dance": sorted(DANCES)}})
    monkeypatch.setattr(be, "head_screen_status", lambda: {
        "connected": True, "available_assets": sorted(SCREENS | set(PHOTO_CLIPS.values()))})
    wf.state.mock = False
    return stage


def until(fn, timeout=2):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        result = fn()
        if result:
            return result
        time.sleep(0.005)
    raise AssertionError("program did not reach the expected state")


def at(wf, status, step=None):
    def check():
        row = wf.program_status()
        return row if (row and row["status"] == status and not row.get("transitioning")
                       and (not step or row["step_number"] == step)) else None
    return until(check)


def finished(wf):
    until(lambda: wf.list_runs() and wf.list_runs()[0]["status"] != "running")
    return wf.list_runs()[0]


def press(wf, row, action):
    return wf.control_program(action=action, owner_id=row["owner_id"], version=row["version"])


@pytest.mark.parametrize("static", [False, True])
def test_competition_show_keeps_both_required_handoffs_and_does_not_leak_control(stage, static):
    wf, be = stage
    preset = next(p for p in builtins() if p["program_id"] == "preset_nanhu_wedding")
    assert (preset["duration_sec"], preset["static_duration_sec"]) == (59.6, 39.6)
    assert not preset["diagnostics"]
    show = wf.create_program(name=preset["name"], items=preset["items"])
    pid = show["program_id"]
    check = wf.preflight_program(pid, revision=1, static_mode=static)
    assert check["ready"] and check["mock"] and not be.commands
    assert wf.start_program(pid, revision=1, static_mode=static)["ok"]
    for step, role in [(2, "safety"), (6, "photo")]:
        wait = at(wf, "waiting", step)
        assert wait["controls"] == ["confirm"] and wait["wait_role"] == role
        assert wait["wait_mode"] == "required" and wait["wait_elapsed_sec"] >= 0
        cues = wf.program_cues()
        assert not ({"controls", "owner_id", "run_id", "version", "last_result", "detail"} & set(cues))
        assert cues["photo_next"] == (step == 6)
        if step == 2:
            assert ("掌声在哪里" if static else "我来比心") in cues["next_line"]
            assert not any(c["cmd"] == "play_action" for c in be.commands)
            assert cues["handoff"]["step_number"] == 6
        assert press(wf, wait, "skip")["error"] == "INVALID_CONTROL"
        assert wf.program_status()["step_number"] == step
        assert press(wf, wait, "confirm")["ok"]
    result = finished(wf)
    assert result["status"] == ("degraded" if static else "completed")
    assert len(result["steps"]) == 9
    assert all(s["mock"] and s["delta_sec"] is None and s["revision"] == 1 for s in result["steps"])
    assert [s["step_number"] for s in result["steps"] if s["wait_mode"]] == [2, 6]
    assert [s["step_number"] for s in result["steps"] if s["channels"].get("motion") == "omitted"] == (
        [3, 4] if static else [])
    assert sum(c["cmd"] == "play_action" for c in be.commands) == (0 if static else 2)
    assert result["steps"][-1]["run_elapsed_sec"] >= result["steps"][-1]["elapsed_sec"]
    until(lambda: wf.program_cues() is None)


def test_old_wait_is_required_and_only_explicit_optional_hold_can_be_skipped(stage):
    wf, be = stage
    start(wf, [{"type": "wait"}, {"type": "wait", "wait_mode": "optional"}, {"type": "wait"}])
    first = at(wf, "waiting", 1)
    assert not press(wf, first, "skip")["ok"] and not be.commands
    assert press(wf, first, "confirm")["ok"]
    second = at(wf, "waiting", 2)
    assert "skip" in second["controls"] and press(wf, second, "skip")["ok"]
    last = at(wf, "waiting", 3)
    assert not press(wf, second, "confirm")["ok"] and last["controls"] == ["confirm"]
    assert press(wf, last, "confirm")["ok"]
    assert finished(wf)["status"] == "partial"


@pytest.mark.parametrize("invalid", [{"wait_mode": False}, {"wait_mode": "invalid"}, {"wait_role": "admin"},
                                     {"wait_role": "safety", "wait_mode": "optional"}])
def test_invalid_waits_are_rejected(invalid):
    with pytest.raises(ValueError):
        compile_plan("示例", [{"type": "wait", **invalid}])


@pytest.mark.parametrize("distance", [1.99, -1, float("nan"), float("inf"), True])
def test_preflight_never_turns_unknown_or_short_clearance_into_a_permit(stage, monkeypatch, distance):
    wf, be = stage
    pid = wf.create_program(name="净空测试", items=[{"type": "gesture", "gesture_id": "hand_heart"}])["program_id"]
    monkeypatch.setattr(be, "clearance", lambda radius: {"ok": True, "clearance_ok": True, "min_obstacle_m": distance})
    assert wf.preflight_program(pid, revision=2)["error"] == "STALE_PROGRAM"
    assert not wf.preflight_program(pid, revision=1)["ready"]
    assert wf.preflight_program(pid, revision=1, static_mode=True)["ready"]
    be.mock_telemetry["estop"] = True
    assert not wf.preflight_program(pid, revision=1, static_mode=True)["ready"]
    assert not be.commands and not wf.state.get_active_task() and not wf.list_runs()


def test_readiness_changes_and_motion_is_rechecked_after_inspection(stage):
    wf, be = stage
    pid = wf.create_program(name="复核", items=[{"type": "gesture", "gesture_id": "wave_hands"}])["program_id"]
    be.mock_min_obstacle_m = 2.0
    assert wf.preflight_program(pid, revision=1)["ready"]
    be.mock_telemetry["charging"] = True
    assert not wf.preflight_program(pid, revision=1)["ready"]
    be.mock_telemetry["charging"] = False
    be.mock_telemetry["pose"]["floor"] = "2F"
    assert not wf.preflight_program(pid, revision=1)["ready"]
    be.mock_telemetry["pose"]["floor"] = "1F"
    assert wf.preflight_program(pid, revision=1)["ready"]
    be.mock_min_obstacle_m = 0.8
    assert wf.start_program(pid, revision=1)["ok"]
    assert at(wf, "blocked")["error"] == "CLEARANCE_BLOCKED"
    assert not any(c["cmd"] == "play_action" for c in be.commands)


def test_program_edits_during_inventory_read_do_not_lock_or_certify_new_version(stage, monkeypatch):
    wf, be = stage
    pid = wf.create_program(name="预检", items=[{"type": "wait"}])["program_id"]
    entered, release = threading.Event(), threading.Event()
    real = Resources.for_robot

    def read(robot):
        entered.set()
        assert release.wait(2)
        return real(robot)

    monkeypatch.setattr(Resources, "for_robot", read)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending = pool.submit(wf.preflight_program, pid, revision=1)
        assert entered.wait(1)
        try:
            assert wf.update_program(pid, revision=1, name="新版", items=[{"type": "wait"}])
        finally:
            release.set()
        assert pending.result()["error"] == "STALE_PROGRAM"
    assert not be.commands


def test_compiler_flags_wrong_static_lines_missing_photographer_and_dead_air():
    plan = compile_plan("晚宴", [{"type": "scene", "gesture_id": "hand_heart", "text": "我来比心"},
                                {"type": "expression", "expression_id": "smile", "duration_sec": 9},
                                {"type": "countdown_photo", "gesture_id": ""}])
    assert {r["code"] for r in plan["diagnostics"]} == {"STAGE_READY", "STATIC_LINE", "LONG_HOLD", "PHOTO_READY"}


def test_different_roles_are_not_mistaken_for_photography_or_motion_clearance():
    plan = compile_plan("现场交接", [
        {"type": "wait", "wait_role": "host"}, {"type": "gesture", "gesture_id": "hand_heart"},
        {"type": "wait", "wait_role": "safety"}, {"type": "countdown_photo", "gesture_id": ""},
    ])
    assert {"STAGE_READY", "PHOTO_READY"} <= {r["code"] for r in plan["diagnostics"]}
    assert all(not show["diagnostics"] for show in builtins())


@pytest.mark.parametrize("static,remaining", [(False, 21.0), (True, 3.8)])
def test_gala_handoff_is_the_host_entrance_not_the_start_of_the_dance(stage, static, remaining):
    wf, _ = stage
    gala = next(p for p in builtins() if p["program_id"] == "preset_annual_gala")
    plan = wf.create_program(name=gala["name"], items=gala["items"])
    assert wf.start_program(plan["program_id"], static_mode=static)["ok"]
    hold = at(wf, "waiting", 3)
    assert hold["handoff"] == {"step_number": 5, "label": "请主持人登场", "in_sec": remaining}
    assert not press(wf, hold, "skip")["ok"]


@pytest.mark.parametrize("scheduled", [False, True])
def test_manual_dashboard_and_schedule_recheck_inventory_after_preflight(stage, monkeypatch, scheduled):
    wf, be = stage
    program = wf.create_program(name="手编节目", items=[{"type": "expression", "expression_id": "smile"}])
    pid = program["program_id"]
    wf.state.mock = False  # Keep the in-memory backend. Only exercise the real inventory path.
    assets = ["hotel_expr_smile"]
    monkeypatch.setattr(be, "head_screen_status", lambda: {"connected": True, "available_assets": list(assets)})
    assert wf.preflight_program(pid, revision=1)["ready"]
    assets.clear()
    if scheduled:
        now = datetime(2026, 12, 15, 12, tzinfo=CN_TZ)
        assert wf.schedule_program(program_id=pid, delay_sec=1, now=now)["ok"]
        assert wf.tick_schedules(now + timedelta(seconds=1))[0]["result"]["ok"]
    else:
        assert wf.start_program(pid, revision=1, only_if_idle=True)["ok"]
    failed = at(wf, "inventory_failed")
    assert failed["controls"] == ["retry"] and not be.commands
    assert not press(wf, failed, "skip")["ok"]
    assert wf.stop_program()["ok"] and not be.commands


def test_auto_static_receipt_tracks_original_attempt_then_substitution(stage):
    wf, be = stage
    be.mock_min_obstacle_m = 1.5
    plan = wf.create_program(name="动态转静态", items=[
        {"type": "dance", "gesture_id": "solo_dance_01", "static_text": "请大家一起鼓掌！"},
    ])
    assert wf.start_program(plan["program_id"], auto_static_on_clearance=True)["ok"]
    first, second = finished(wf)["steps"]
    assert (first["status"], first["static_mode"], first["planned_sec"]) == ("degraded", False, plan["duration_sec"])
    assert (second["status"], second["static_mode"], second["planned_sec"]) == (
        "static", True, plan["static_duration_sec"])
    assert not any(c["cmd"] == "play_action" for c in be.commands)


def test_replay_from_pause_has_its_own_receipt_instead_of_reusing_previous_attempt(stage):
    wf, _ = stage
    wf._mock_max_step_sec = 1
    start(wf, [{"type": "expression", "expression_id": "smile", "duration_sec": 5}])
    assert press(wf, at(wf, "running"), "pause")["ok"]
    assert press(wf, at(wf, "paused"), "replay")["ok"]
    assert press(wf, at(wf, "running"), "skip")["ok"]
    paused, replayed, skipped = finished(wf)["steps"]
    assert [paused["status"], replayed["status"], skipped["status"]] == ["paused", "replayed", "skipped"]
    assert not replayed["channels"] and replayed["elapsed_sec"] <= replayed["run_elapsed_sec"]


def test_shutter_clears_before_a_long_pose_finishes_and_stop_includes_pause_time(stage):
    wf, _ = stage
    wf._mock_max_step_sec = 1.0
    start(wf, [{"type": "countdown_photo", "countdown_sec": 1, "prompt_text": "", "gesture_id": "photo_pose"}])
    until(lambda: (wf.program_cues() or {}).get("countdown_left") == 1)
    until(lambda: (wf.program_cues() or {}).get("countdown_left") == 0)
    assert press(wf, at(wf, "running"), "pause")["ok"]
    at(wf, "paused")
    time.sleep(0.06)
    assert wf.stop_program()["ok"]
    last = finished(wf)["steps"][-1]
    assert last["status"] == "paused" and last["run_total_sec"] >= last["run_elapsed_sec"] + 0.04


@pytest.mark.parametrize("pattern,conflict", [
    ("0,30,31 9 * * *", True), ("0,59 0,23 * * *", True),
    ("0,59 0,23 * * 1", False), ("0,30,32 9 * * *", False),
])
def test_uneven_recurrence_checks_later_gaps_and_midnight(stage, pattern, conflict):
    wf, _ = stage
    now = datetime(2026, 12, 15, 8, tzinfo=CN_TZ)
    result = wf.schedule_program(program_id="prog_lobby_solo_dance", now=now, cron_expr=pattern, buffer_sec=60)
    assert result["ok"] is not conflict
    if conflict:
        assert result["error"] == "SCHEDULE_CONFLICT"


def test_schedule_preserves_optional_buffer_and_longer_fallback_on_resume(stage):
    wf, be = stage
    now = datetime(2026, 12, 20, 12, tzinfo=CN_TZ)
    due = now + timedelta(minutes=5)
    pid = wf.create_program(name="跨场", items=[
        {"type": "wait", "label": "调灯光"}, {"type": "gesture", "gesture_id": "hand_heart", "static_text": "喜" * 50}
    ])["program_id"]
    assert wf.schedule_program(program_id=pid, delay_sec=50, buffer_sec=-1)["error"] == "INVALID_BUFFER"
    result = wf.schedule_program(program_id=pid, now=now, run_at=due.isoformat(), buffer_sec=50, fallback_static=True)
    sid = result["schedule"]["schedule_id"]
    row = wf.list_schedules()[0]
    assert row["duration_sec"] == 5 and row["reserved_sec"] == 61.7 and row["buffer_sec"] == 50
    other = dict(program_id="prog_lobby_solo_dance", now=now, run_at=(due + timedelta(seconds=60)).isoformat())
    assert wf.schedule_program(**other)["error"] == "SCHEDULE_CONFLICT"
    assert wf.update_schedule(sid, enabled=False, now=now)["ok"]
    assert wf.schedule_program(**other)["ok"]
    assert wf.update_schedule(sid, enabled=True, now=now)["error"] == "SCHEDULE_CONFLICT"
    assert not be.commands


def test_midshow_degradation_can_run_longer_than_either_complete_version(stage):
    wf, _ = stage
    show = wf.create_program(name="混合", items=[
        {"type": "dance", "gesture_id": "solo_dance_01"},
        {"type": "gesture", "gesture_id": "hand_heart", "static_text": "喜" * 50},
    ])
    assert show["fallback_duration_sec"] == 32.7 > max(show["duration_sec"], show["static_duration_sec"])
    args = dict(program_id=show["program_id"], cron_expr="* * * * *", buffer_sec=30)
    assert wf.schedule_program(**args, fallback_static=True)["error"] == "SCHEDULE_CONFLICT"
    sid = wf.schedule_program(**args, fallback_static=False)["schedule"]["schedule_id"]
    assert wf.update_schedule(sid, fallback_static=True)["error"] == "SCHEDULE_CONFLICT"


def test_prompter_uses_playback_order_and_never_publishes_script_in_task_events(stage):
    wf, be = stage
    wf._mock_max_step_sec = 1.2
    start(wf, [
        parallel({"type": "speech", "text": "第二句话。", "speech_delay_sec": 2},
                 {"type": "speech", "text": "第一句话。"},
                 {"type": "expression", "expression_id": "smile", "duration_sec": 4}),
        {"type": "speech", "text": "交给司仪。"},
    ])
    first = at(wf, "running", 1)
    assert (first["current_line"], first["next_line"]) == ("第一句话。", "第二句话。")
    until(lambda: any(c.get("text") == "第二句话。" for c in be.commands))
    until(lambda: (wf.program_cues() or {}).get("current_line") == "第二句话。")
    assert wf.program_cues()["next_line"] == "交给司仪。"
    task = wf.state.get_active_task()
    assert task["speech_index"] == 1
    assert "current_line" not in task and "next_line" not in task and "第二句话" not in str(task)


def test_legacy_pending_wait_cannot_be_copied_to_manual_after_wait_migration(stage):
    wf, _ = stage
    items = compile_plan("原稿", [{"type": "wait"}, {"type": "speech", "text": "各位好。"}])["items"]
    items[0].pop("wait_mode")
    items[0].pop("wait_role")
    wf.db.upsert_program(program_id="draft_legacy", name="旧版待确认", theme="custom", description="",
                         items=items, review_state="pending")
    assert wf.create_program(name="副本", items=items)["review_state"] == "pending"


def start(wf, items):
    prog = wf.create_program(name="迎宾示范", items=items)
    result = wf.start_program(prog["program_id"])
    assert result["ok"], result
    return prog


def parallel(*parts):
    return {"type": "parallel", "label": "舞台并行", "layers": list(parts)}


def test_parallel_round_trip_repeated_channels_wait_for_group_not_sum(stage):
    wf, be = stage
    cue = parallel(
        {"type": "dance", "gesture_id": "welcome_dance_01", "motion_sec": 1},
        {"type": "speech", "text": "稍后见", "speech_delay_sec": 20},
        {"type": "expression", "expression_id": "happy", "screen_delay_sec": 12},
        {"type": "speech", "text": "欢迎"},
        {"type": "expression", "expression_id": "smile"},
    )
    saved = start(wf, [cue, {"type": "wait"}, {"type": "speech", "text": "交接"}])
    assert saved["has_motion"] and saved["has_wait"] and saved["duration_sec"] == 47
    assert saved["items"][0]["estimated_sec"] == 46
    assert compile_record(wf.db.get_program(saved["program_id"])) == saved
    hold = at(wf, "waiting", 2)
    assert [c["text"] for c in be.commands if c["cmd"] == "play_tts"] == ["欢迎", "稍后见"]
    assert [c["asset_id"] for c in be.commands if c["cmd"] == "play_head_screen"] == [
        "hotel_expr_smile", "hotel_expr_happy",
    ]
    assert [c["action_id"] for c in be.commands if c["cmd"] == "play_action"] == ["welcome_dance_01"]
    assert press(wf, hold, "confirm")["ok"]
    assert finished(wf)["status"] == "completed"
    assert [c["text"] for c in be.commands if c["cmd"] == "play_tts"][-1] == "交接"


@pytest.mark.parametrize("parts,reason", [
    ([{"type": "wait"}, {"type": "speech", "text": "欢迎"}], "人工确认"),
    ([{"type": "countdown_photo"}, {"type": "gesture", "gesture_id": "hand_heart"}], "合影"),
    ([{"type": "parallel", "layers": []}, {"type": "speech", "text": "欢迎"}], "嵌入"),
    ([{"type": "gesture", "gesture_id": "hand_heart"}], "2 至 60"),
    ([{"type": "speech", "text": "欢迎"}, {"type": "speech", "text": "请坐", "speech_delay_sec": .9}], "TTS轨"),
    ([{"type": "scene", "gesture_id": "bow_welcome"},
      {"type": "gesture", "gesture_id": "hand_heart", "motion_delay_sec": 11.57}], "动作轨"),
    ([{"type": "expression", "expression_id": "happy"},
      {"type": "head_screen", "asset_id": "hotel_banner_gala", "screen_delay_sec": 1}], "表情轨"),
    ([{"type": "gesture", "gesture_id": "hand_heart"},
      {"type": "speech", "text": "请联系 138 1234 5678"}], "个人信息"),
    ([{"type": "speech", "text": "欢迎", "static_text": "静态演出要说更长的一句话"},
      {"type": "speech", "text": "请坐", "speech_delay_sec": 1}], "静态替代"),
    ([{"type": "gesture", "gesture_id": "hand_heart", "static_text": "欢迎"},
      {"type": "speech", "text": "请坐"}], "静态替代"),
])
def test_parallel_rejects_conflicts_and_invalid_layers(parts, reason):
    with pytest.raises(ValueError, match=reason):
        compile_plan("校验", [parallel(*parts)])


def test_parallel_count_and_motion_resource_checks_include_children(stage):
    wf, be = stage
    layers = [{"type": "speech", "text": "你好", "speech_delay_sec": n} for n in range(60)]
    assert compile_plan("边界", [parallel(*layers)])["duration_sec"] == 60
    with pytest.raises(ValueError, match="最多 60"):
        compile_plan("超量", [parallel(*layers), {"type": "wait"}])
    step = parallel({"type": "gesture", "gesture_id": "bow_welcome"},
                    {"type": "expression", "expression_id": "happy"})
    saved = wf.create_program(name="资源核对", items=[step])
    assert saved["duration_sec"] == 11.58
    with pytest.raises(ValueError, match="动作"):
        Resources(frozenset(), frozenset({"hotel_expr_happy"})).check(saved)
    with pytest.raises(ValueError, match="头屏"):
        Resources(frozenset({"bow_welcome"}), frozenset()).check(saved)
    wf.state.mock = False
    assert wf.start_program(saved["program_id"], revision=1)["error"] == "SUPERVISION_REQUIRED"
    assert not be.commands


def test_parallel_static_does_not_override_another_layers_screen(stage):
    wf, be = stage
    saved = wf.create_program(name="静态", items=[parallel(
        {"type": "dance", "gesture_id": "welcome_dance_01"},
        {"type": "expression", "expression_id": "happy"},
        {"type": "speech", "text": "欢迎"},
    )])
    assert wf.start_program(saved["program_id"], static_mode=True)["ok"]
    result = finished(wf)
    assert result["status"] == "degraded" and result["steps"][0]["channels"]["motion"] == "omitted"
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    assert [c["asset_id"] for c in be.commands if c["cmd"] == "play_head_screen"] == [
        "hotel_expr_happy", "hotel_expr_neutral",
    ]


@pytest.mark.parametrize("cancel", [True, False])
def test_parallel_late_speech_does_not_interrupt_or_release_another_layers_follower(stage, monkeypatch, cancel):
    wf, be = stage
    spoken, polls = [], []
    release = threading.Event()

    def say(text, **_):
        spoken.append(text)
        return {"ok": True, "trace_id": str(len(spoken)), "status": "PLAYING"}

    def poll(trace):
        polls.append(trace)
        return {"ok": True, "trace_id": trace, "tts_status": "FINISHED" if release.is_set() else "PLAYING"}

    monkeypatch.setattr(be, "play_tts", say)
    monkeypatch.setattr(be, "tts_status", poll)
    start(wf, [parallel(
        {"type": "scene", "text": "第二句", "speech_delay_sec": 1, "gesture_id": "hand_heart",
         "motion_trigger": "speech_start"},
        {"type": "speech", "text": "第一句"},
        {"type": "expression", "expression_id": "smile", "screen_delay_sec": 2},
    )])
    until(lambda: len(polls) >= 12)
    assert spoken == ["第一句"] and set(polls) == {"1"}
    assert be.last_head_screen == "hotel_expr_smile"
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    if cancel:
        assert wf.stop_program()["ok"]
    release.set()
    assert finished(wf)["status"] == ("stopped" if cancel else "completed")
    assert spoken == (["第一句"] if cancel else ["第一句", "第二句"])
    assert sum(c["cmd"] == "play_action" for c in be.commands) == int(not cancel)


def test_parallel_rechecks_clearance_before_second_motion(stage, monkeypatch):
    wf, be = stage
    say = be.play_tts

    def crowd(*args, **kwargs):
        be.mock_min_obstacle_m = 1.8
        return say(*args, **kwargs)

    monkeypatch.setattr(be, "play_tts", crowd)
    start(wf, [parallel(
        {"type": "gesture", "gesture_id": "wave_hands"},
        {"type": "speech", "text": "谢谢", "speech_delay_sec": 5},
        {"type": "gesture", "gesture_id": "hand_heart", "motion_delay_sec": 8},
    )])
    assert at(wf, "blocked")["error"] == "CLEARANCE_BLOCKED"
    assert wf.stop_program()["ok"]
    assert [c["action_id"] for c in be.commands if c["cmd"] == "play_action"] == ["wave_hands"]


@pytest.mark.parametrize("gesture_id", ["point_left", "point_right", "point_front"])
def test_manual_shortcuts_are_not_arrival_gestures(stage, gesture_id):
    wf, be = stage
    be.mock_min_obstacle_m = 1.99
    assert wf.robot.perform_gesture(gesture_id)["error"] == "CLEARANCE_BLOCKED"
    assert not any(cmd["cmd"] == "play_action" for cmd in be.commands)
    be.mock_min_obstacle_m = 2
    assert wf.robot.perform_gesture(gesture_id)["ok"]
    cmd = next(c for c in be.commands if c["cmd"] == "play_action")
    assert (cmd["clearance_tier"], cmd["clearance_m"]) == ("standard", 2)


@pytest.mark.parametrize("kind,gid", [("scene", "hand_heart"), ("gesture", "hand_heart"), ("dance", "solo_dance_01")])
def test_static_backup_keeps_its_language_and_uses_no_motion(stage, kind, gid):
    wf, be = stage
    prog = wf.create_program(name="英文迎宾", items=[
        {"type": kind, "gesture_id": gid, "static_text": "Welcome, dear friends.", "lang": "en"},
    ])
    assert static_step(compile_record(prog)["items"][0])["lang"] == "en"
    assert wf.start_program(prog["program_id"], static_mode=True)["ok"]
    assert finished(wf)["status"] == "degraded"
    assert [(c["text"], c["lang"]) for c in be.commands if c["cmd"] == "play_tts"] == [
        ("Welcome, dear friends.", "en"),
    ]
    assert not any(c["cmd"] == "play_action" for c in be.commands)


def test_preflight_retries_inventory_without_sending_or_aborting_commands(stage, monkeypatch):
    wf, be = stage
    draft = wf.store_generated(compile_plan("开场核对", [{"type": "wait"}, {"type": "expression", "expression_id": "smile"}]))
    pid = draft["program_id"]
    token = wf.preview_review(pid, 1)["preview_id"]
    assert wf.confirm_review(pid, preview_id=token, revision=1, confirmed=True)["ok"]
    wf.state.mock = False  # Keep the isolated recording backend, enforce hardware gates.
    assets = []
    monkeypatch.setattr(be, "head_screen_status", lambda: {"connected": True, "available_assets": assets})
    assert wf.start_program(pid, revision=2)["ok"]
    rejected = at(wf, "inventory_failed")
    assert "第 2 步" in rejected["detail"]
    assert rejected["controls"] == ["retry"] and not press(wf, rejected, "skip")["ok"]
    assert wf.list_runs()[0]["steps"][0]["channels"] == {"inventory": "failed"}
    assert not be.commands
    assets.append("hotel_expr_smile")
    assert press(wf, rejected, "retry")["ok"]
    at(wf, "waiting")
    assert wf.stop_program()["ok"]
    assert not be.commands


def test_delayed_first_number_aborts_before_pose_instead_of_catching_up(clock_stage, monkeypatch):
    wf, be = clock_stage
    heard = []

    def start_speaking(text, **_):
        heard.append(text)
        return {"ok": True, "trace_id": "stuck"}

    monkeypatch.setattr(be, "play_tts", start_speaking)
    monkeypatch.setattr(be, "tts_status", lambda trace: {"ok": True, "trace_id": trace, "tts_status": "PLAYING"})
    prog = wf.create_program(name="合影", items=[
        {"type": "countdown_photo", "countdown_sec": 10, "prompt_text": "", "gesture_id": "photo_pose"},
    ])
    assert wf.start_program(prog["program_id"], revision=1, supervised=True)["ok"]
    until(lambda: (wf.program_status() or {}).get("status") == "failed", timeout=4)
    assert at(wf, "failed")["error"] == "COUNTDOWN_LATE"
    assert heard == ["十"] and not any(c["cmd"] == "play_action" for c in be.commands)
    assert any(c["cmd"] == "stop_aimdk" for c in be.commands)
    assert be.last_head_screen == "hotel_expr_neutral"


def test_stale_schedule_and_deletion_cannot_target_changed_content(stage):
    wf, _ = stage
    plan = wf.create_program(name="接待", items=[{"type": "speech", "text": "欢迎您"}])
    pid = plan["program_id"]
    wf.update_program(pid, name="新节目", items=[{"type": "gesture", "gesture_id": "hand_heart"}], revision=1)
    assert wf.schedule_program(program_id=pid, revision=1, delay_sec=300)["error"] == "STALE_PROGRAM"
    assert wf.delete_program(pid, revision=1)["error"] == "STALE_PROGRAM"
    assert not wf.list_schedules() and wf.db.get_program(pid)["revision"] == 2
    assert wf.delete_program(pid, revision=2)["ok"]


@pytest.mark.parametrize("raw", [
    [], [{"type": "dance", "gesture_id": "wave_hands"}], [{"type": "gesture", "gesture_id": "not_found"}],
    [{"type": "speech", "text": " "}], [{"type": "head_screen", "asset_id": "no_such_file"}],
    [{"type": "expression", "expression_id": "incorrect"}], [{"type": "countdown_photo", "countdown_sec": 2.5}],
    [{"type": "countdown_photo", "countdown_sec": 11}], [{"type": "countdown_photo", "countdown_sec": True}],
    [{"type": "speech", "text": "请联系 138 1234 5678"}], [{"type": "speech", "text": "test", "lang": "xx"}],
    [{"type": "gesture", "gesture_id": "wave_hands", "duration_sec": float("nan")}],
    [{"type": "scene", "duration_sec": 1}], [{"type": "wait"}] * 61,
])
def test_reject_incomplete_invalid_or_private_steps(raw):
    with pytest.raises(ValueError):
        compile_plan("测试", raw)


def test_legacy_props_and_catalog_are_idempotent(stage):
    wf, _ = stage
    prog = wf.create_program(name="旧节目", items=[
        {"type": "dance", "params": {"dance_id": "wedding_celebration_01"}, "duration_sec": 3},
        {"type": "gesture", "params": {"action_id": "point_left"}},
        {"type": "expression", "params": {"expression_id": "hotel_expr_love"}},
        {"type": "speech", "params": {"text": "请各位来宾共同举杯。"}},
    ])
    assert prog["items"][0]["estimated_sec"] == 28
    assert prog["items"][1]["estimated_sec"] == 6.77
    assert prog["items"][2]["asset_id"] == "hotel_expr_love"
    assert compile_record(prog) == prog
    assert prog["duration_sec"] > 35


def test_track_offsets_round_trip_and_keep_the_longest_channel(stage):
    wf, _ = stage
    scene = {
        "type": "scene", "text": "欢迎", "speech_delay_sec": 0.5, "speech_sec": 100,
        "asset_id": "hotel_banner_wedding", "expression_id": "love",
        "screen_delay_sec": 1, "expression_delay_sec": 2, "duration_sec": 3,
        "gesture_id": "hand_heart", "motion_delay_sec": 2.5, "motion_sec": 0.1,
    }
    prog = wf.create_program(name="三轨节目", items=[scene, {"type": "wait"}])
    item = prog["items"][0]
    assert (item["speech_sec"], item["motion_sec"], prog["duration_sec"]) == (1, 5, 7.5)
    assert compile_record(wf.db.get_program(prog["program_id"])) == prog
    static = static_step(item)
    assert static["estimated_sec"] == 4
    assert static["speech_delay_sec"] == 0.5 and "motion_delay_sec" not in static
    photo = compile_plan("合影", [dict(scene, type="countdown_photo", countdown_sec=3, prompt_text="")])["items"][0]
    assert photo["motion_delay_sec"] == 0 and "screen_delay_sec" not in photo and "speech_delay_sec" not in photo


@pytest.mark.parametrize("key", ["speech_delay_sec", "screen_delay_sec", "motion_delay_sec"])
@pytest.mark.parametrize("value", [-0.1, 601, True, "1", float("nan")])
def test_invalid_track_offsets_are_rejected(key, value):
    with pytest.raises(ValueError, match="第 1 步"):
        compile_plan("三轨节目", [{"type": "scene", "text": "欢迎", "gesture_id": "wave_hands",
                                  "expression_id": "welcome", key: value}])


def test_trigger_chain_round_trip_recalculates_estimates_and_static_fallback(stage):
    wf, _ = stage
    item = {
        "type": "scene", "text": "欢迎", "speech_delay_sec": 0.5, "gesture_id": "wave_hands",
        "motion_trigger": "speech_end", "motion_delay_sec": 0.3, "expression_id": "smile",
        "screen_trigger": "motion_end", "screen_delay_sec": 0.2, "duration_sec": 1, "screen_end": "timed",
    }
    program = wf.create_program(name="错时迎宾", items=[item])
    assert program["duration_sec"] == 7
    assert compile_record(wf.db.get_program(program["program_id"])) == program
    edited = dict(program["items"][0], text="欢迎各位来宾来到南湖")
    assert compile_plan("更长的台词", [edited])["duration_sec"] == 8.4
    static = static_step(program["items"][0])
    assert static["estimated_sec"] == 1.5 and static["screen_delay_sec"] == 0.2
    assert not any(key in static for key in ("gesture_id", "motion_trigger", "screen_trigger"))
    reverse = dict(item, motion_trigger="time", speech_trigger="motion_end", screen_trigger="speech_start")
    step = compile_plan("动作后播报", [reverse])["items"][0]
    assert step["estimated_sec"] == 6
    assert static_step(step)["screen_trigger"] == "speech_start"
    assert static_step(step)["estimated_sec"] == 1.7


@pytest.mark.parametrize("patch", [
    {"motion_trigger": "speech_end", "speech_trigger": "motion_end"},
    {"motion_trigger": "speech_start", "speech_trigger": "motion_end"},
    {"motion_trigger": "motion_end"}, {"speech_trigger": "speech_start"}, {"screen_trigger": "screen_end"},
    {"motion_trigger": "speech_end", "text": ""}, {"screen_trigger": "motion_end", "gesture_id": ""},
    {"motion_trigger": "speech_start", "gesture_id": ""}, {"motion_trigger": ["speech_end"]},
    {"screen_end": "timed", "duration_sec": 0.4}, {"screen_end": "forever"},
    {"screen_end": "timed", "duration_sec": 1.5, "asset_id": "hotel_banner_wedding", "expression_delay_sec": 1},
    {"type": "countdown_photo", "screen_trigger": "speech_end"}, {"type": "wait", "motion_trigger": "speech_end"},
])
def test_invalid_links_and_screen_trims_are_rejected_before_saving(patch):
    with pytest.raises(ValueError, match="第 1 步"):
        compile_plan("触发校验", [{"type": "scene", "gesture_id": "hand_heart", "text": "欢迎光临",
                              "expression_id": "welcome", **patch}])


def test_starts_on_playing_only_and_ends_on_matching_terminal_receipt(stage, monkeypatch):
    wf, be = stage
    statuses = []
    current = ["QUEUED"]
    monkeypatch.setattr(be, "play_tts", lambda *a, **kw: {"ok": True, "trace_id": "voice", "status": "ACCEPTED"})

    def poll(trace):
        statuses.append(current[0])
        return {"ok": True, "trace_id": trace, "tts_status": current[0]}

    monkeypatch.setattr(be, "tts_status", poll)
    start(wf, [{"type": "scene", "gesture_id": "wave_hands", "text": "欢迎",
                "motion_trigger": "speech_start", "expression_id": "smile", "screen_trigger": "speech_end"}])
    until(lambda: len(statuses) > 9)  # Longer than the entire compressed cue.
    assert not any(c["cmd"] in ("play_action", "play_head_screen") for c in be.commands)
    current[0] = "PLAYING"
    until(lambda: any(c["cmd"] == "play_action" for c in be.commands))
    until(lambda: statuses.count("PLAYING") > 3)
    assert not any(c["cmd"] == "play_head_screen" for c in be.commands)
    current[0] = "FINISHED"
    assert finished(wf)["status"] == "completed"
    assert [c.get("asset_id") or c["cmd"] for c in be.commands if c["cmd"].startswith("play_")] == [
        "play_action", "hotel_expr_smile", "hotel_expr_neutral",
    ]


@pytest.mark.parametrize("outcome", ["finish", "fail", "cancel", "blocked", "mismatch"])
def test_speech_end_followers_cannot_escape_stop_failure_or_safety(stage, monkeypatch, outcome):
    wf, be = stage
    release = threading.Event()
    polls = []
    monkeypatch.setattr(be, "play_tts", lambda *a, **kw: {"ok": True, "trace_id": "voice"})

    def poll(trace):
        polls.append(trace)
        result = {"ok": True, "trace_id": trace, "tts_status": "PLAYING"}
        if release.is_set():
            result.update(tts_status="FAILED" if outcome == "fail" else "FINISHED",
                          trace_id="stale" if outcome == "mismatch" else trace)
        return result

    monkeypatch.setattr(be, "tts_status", poll)
    start(wf, [{"type": "scene", "gesture_id": "bow_welcome", "motion_trigger": "speech_end", "text": "欢迎"}])
    until(lambda: len(polls) > 10)
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    if outcome == "cancel":
        assert wf.stop_program()["ok"]
    if outcome == "blocked":
        be.mock_min_obstacle_m = 1.8
    release.set()
    if outcome in ("fail", "mismatch", "blocked"):
        status = at(wf, "blocked" if outcome == "blocked" else "failed")
        assert status["error"] == {"blocked": "CLEARANCE_BLOCKED", "fail": "SPEECH_FAILED",
                                   "mismatch": "RECEIPT_MISMATCH"}[outcome]
        assert wf.stop_program()["ok"]
    finished(wf)
    assert sum(c["cmd"] == "play_action" for c in be.commands) == (1 if outcome == "finish" else 0)


def test_motion_end_gates_speech_even_after_estimated_completion(stage, monkeypatch):
    wf, be = stage
    release = threading.Event()
    polls = []
    submit = be.play_action
    monkeypatch.setattr(be, "play_action", lambda *a, **kw: {**submit(*a, **kw), "status": "STARTED"})

    def poll(cmd):
        polls.append(cmd)
        return {"ok": True, "cmd_id": cmd, "status": "COMPLETED" if release.is_set() else "STARTED"}

    monkeypatch.setattr(be, "action_status", poll)
    start(wf, [{"type": "scene", "gesture_id": "bow_welcome", "speech_trigger": "motion_end",
                "text": "请入座", "expression_id": "smile", "screen_trigger": "speech_start"}])
    until(lambda: len(polls) > 10)
    assert not any(c["cmd"] in ("play_tts", "play_head_screen") for c in be.commands)
    release.set()
    assert finished(wf)["status"] == "completed"
    assert [c.get("asset_id") or c["cmd"] for c in be.commands if c["cmd"].startswith("play_")] == [
        "play_action", "play_tts", "hotel_expr_smile", "hotel_expr_neutral",
    ]


def test_timed_screen_releases_only_program_layer_while_speech_is_playing(stage, monkeypatch):
    wf, be = stage
    release = threading.Event()
    wf.robot.play_head_screen("hotel_expr_smile", source="dialogue", layer=HeadScreenPriority.DIALOGUE)
    monkeypatch.setattr(be, "play_tts", lambda *a, **kw: {"ok": True, "trace_id": "voice", "status": "PLAYING"})
    monkeypatch.setattr(be, "tts_status", lambda key: {
        "ok": True, "trace_id": key, "tts_status": "FINISHED" if release.is_set() else "PLAYING",
    })
    start(wf, [{"type": "scene", "screen_trigger": "speech_start", "screen_end": "timed", "duration_sec": 2,
                "asset_id": "hotel_banner_wedding", "expression_id": "love", "expression_delay_sec": 1, "text": "欢迎"}])
    until(lambda: sum(c["cmd"] == "play_head_screen" for c in be.commands) >= 4)
    assert [c["asset_id"] for c in be.commands if c["cmd"] == "play_head_screen"] == [
        "hotel_expr_smile", "hotel_banner_wedding", "hotel_expr_love", "hotel_expr_smile",
    ]
    assert at(wf, "running")
    release.set()
    assert finished(wf)["status"] == "completed"


def test_pause_clears_timed_screen_and_discards_pending_linked_motion(clock_stage, monkeypatch):
    wf, be = clock_stage
    monkeypatch.setattr(be, "play_tts", lambda *a, **kw: {"ok": True, "trace_id": "voice", "status": "PLAYING"})
    monkeypatch.setattr(be, "tts_status", lambda key: {"ok": True, "trace_id": key, "tts_status": "PLAYING"})
    program = wf.create_program(name="动作前暂停", items=[
        {"type": "scene", "text": "欢迎", "gesture_id": "wave_hands", "motion_trigger": "speech_end",
         "screen_end": "timed", "duration_sec": 10, "expression_id": "smile"}, {"type": "wait"},
    ])
    assert wf.start_program(program["program_id"], revision=1, supervised=True)["ok"]
    until(lambda: be.last_head_screen == "hotel_expr_smile")
    assert press(wf, at(wf, "running"), "pause")["ok"]
    paused = at(wf, "paused")
    assert be.last_head_screen == "hotel_expr_neutral"
    assert press(wf, paused, "skip")["ok"]
    at(wf, "waiting", 2)
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    assert wf.stop_program()["ok"]


def test_immediate_mock_receipts_still_space_end_followers_on_the_compressed_clock(stage):
    wf, be = stage
    start(wf, [{"type": "scene", "text": "欢迎各位光临南湖酒店", "gesture_id": "bow_welcome",
                "motion_trigger": "speech_end", "screen_delay_sec": 0.5, "expression_id": "smile"}])
    assert finished(wf)["status"] == "completed"
    assert [c.get("asset_id") or c["cmd"] for c in be.commands if c["cmd"].startswith("play_")] == [
        "play_tts", "hotel_expr_smile", "play_action", "hotel_expr_neutral",
    ]


def test_staggered_tracks_dispatch_once_in_order(stage):
    wf, be = stage
    start(wf, [{"type": "scene", "asset_id": "hotel_banner_wedding", "expression_id": "love",
                "screen_delay_sec": 1, "expression_delay_sec": 1, "text": "欢迎", "speech_delay_sec": 3,
                "gesture_id": "wave_hands", "motion_delay_sec": 5}])
    assert finished(wf)["status"] == "completed"
    assert [c.get("asset_id") or c["cmd"] for c in be.commands if c["cmd"].startswith("play_")] == [
        "hotel_banner_wedding", "hotel_expr_love", "play_tts", "play_action", "hotel_expr_neutral",
    ]


def test_delayed_motion_rechecks_clearance_and_can_be_cancelled(stage, monkeypatch):
    wf, be = stage
    say = be.play_tts

    def change_clearance(*args, **kwargs):
        be.mock_min_obstacle_m = 1.5
        return say(*args, **kwargs)

    monkeypatch.setattr(be, "play_tts", change_clearance)
    start(wf, [{"type": "scene", "text": "欢迎", "gesture_id": "wave_hands", "motion_delay_sec": 5}])
    assert at(wf, "blocked")["error"] == "CLEARANCE_BLOCKED"
    assert wf.stop_program()["ok"]
    finished(wf)
    assert not any(c["cmd"] == "play_action" for c in be.commands)


def test_stop_during_empty_lead_in_cancels_pending_outputs(clock_stage):
    wf, be = clock_stage
    prog = wf.create_program(name="错峰", items=[{"type": "scene", "text": "欢迎", "speech_delay_sec": 5,
                                                   "gesture_id": "wave_hands", "motion_delay_sec": 10}])
    assert wf.start_program(prog["program_id"], revision=1, supervised=True)["ok"]
    at(wf, "running")
    assert wf.stop_program()["ok"]
    assert finished(wf)["status"] == "stopped"
    assert not any(c["cmd"] in ("play_action", "play_tts") for c in be.commands)


def test_countdown_customizes_screen_speech_pose_and_outcome(stage):
    wf, be = stage
    start(wf, [{"type": "countdown_photo", "prompt_text": "请看这里。", "countdown_sec": 5, "gesture_id": "hand_heart"}])
    result = finished(wf)
    assert result["status"] == "completed"
    assert [c["text"] for c in be.commands if c["cmd"] == "play_tts"] == ["请看这里。", "五", "四", "三", "二", "一"]
    assert [c["action_id"] for c in be.commands if c["cmd"] == "play_action"] == ["hand_heart"]
    assert [c["asset_id"] for c in be.commands if c["cmd"] == "play_head_screen"] == [
        "hotel_p2_countdown_5", "hotel_expr_neutral",
    ]
    assert result["steps"][0]["channels"] == {"screen": "accepted", "speech": "completed", "motion": "completed"}
    assert wf.state.get_active_task() is None


@pytest.mark.parametrize("floor", [None, "", "2F", "  ", False])
def test_floor_never_assumed(stage, floor):
    wf, be = stage
    be.mock_telemetry["pose"]["floor"] = floor
    assert wf.robot.perform_gesture("point_left")["error"] in {"FLOOR_UNCONFIRMED", "NON_1F_FLOOR"}
    assert not any(c["cmd"] == "play_action" for c in be.commands)


def test_retry_obeys_program_tier_and_stale_commands_are_rejected(stage):
    wf, be = stage
    be.mock_min_obstacle_m = 0.8
    start(wf, [{"type": "gesture", "gesture_id": "point_left"}])
    blocked = at(wf, "blocked")
    assert blocked["min_obstacle_m"] == 0.8
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    assert press(wf, blocked, "resume")["error"] == "INVALID_CONTROL"
    be.mock_min_obstacle_m = 2.0
    assert press(wf, blocked, "retry")["ok"]
    assert not press(wf, blocked, "retry")["ok"]
    result = finished(wf)
    assert [s["status"] for s in result["steps"]] == ["blocked", "completed"]
    action, = [c for c in be.commands if c["cmd"] == "play_action"]
    assert action["clearance_tier"] == "standard" and action["clearance_m"] == 2.0
    assert action["duration_ms"] == 6770


def test_mid_action_obstacle_stops_before_later_steps(stage, monkeypatch):
    wf, be = stage
    original = be.play_action
    monkeypatch.setattr(be, "play_action", lambda *a, **kw: {**original(*a, **kw), "status": "STARTED"})
    monkeypatch.setattr(be, "action_status", lambda key: {"ok": True, "cmd_id": key, "status": "STARTED"})
    start(wf, [{"type": "dance", "gesture_id": "welcome_dance_01"}, {"type": "speech", "text": "演出结束"}])
    until(lambda: any(c["cmd"] == "play_action" for c in be.commands))
    be.mock_min_obstacle_m = 1.9
    assert at(wf, "blocked")["error"] == "CLEARANCE_BLOCKED"
    assert any(c["cmd"] == "stop_aimdk" for c in be.commands)
    assert not any(c["cmd"] == "play_tts" for c in be.commands)
    assert wf.stop_program()["ok"]


def test_real_completion_ack_dominates_timer_and_transient_poll(stage, monkeypatch):
    wf, be = stage
    release = threading.Event()
    calls = []
    monkeypatch.setattr(be, "play_tts", lambda *a, **kw: {"ok": True, "trace_id": "speech"})

    def poll(trace_id):
        calls.append(trace_id)
        if len(calls) == 1:
            raise RobotBackendError("TASK_PENDING")
        return {"ok": True, "trace_id": trace_id, "tts_status": "FINISHED" if release.is_set() else "PLAYING"}
    monkeypatch.setattr(be, "tts_status", poll)
    start(wf, [{"type": "speech", "text": "欢迎大家", "duration_sec": 0.01}, {"type": "gesture", "gesture_id": "wave_hands"}])
    until(lambda: len(calls) > 10)
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    release.set()
    assert finished(wf)["status"] == "completed"
    assert any(c["cmd"] == "play_action" for c in be.commands)


@pytest.mark.parametrize("failure", ["speech", "screen", "receipt", "status"])
def test_failed_receipts_never_complete_silently(stage, monkeypatch, failure):
    wf, be = stage
    item = {"type": "speech", "text": "欢迎光临"}
    if failure == "speech":
        monkeypatch.setattr(be, "play_tts", lambda *a, **kw: {"ok": False, "error": "AUDIO_OFFLINE"})
    elif failure == "screen":
        item = {"type": "head_screen", "asset_id": "hotel_expr_smile"}
        monkeypatch.setattr(be, "play_head_screen", lambda *a, **kw: {"ok": False, "error": "ASSET_NOT_FOUND"})
    else:
        monkeypatch.setattr(be, "play_tts", lambda *a, **kw: {"ok": True, "trace_id": "m"})
        monkeypatch.setattr(be, "tts_status", lambda key: {
            "ok": True, "trace_id": "other" if failure == "receipt" else key,
            "tts_status": "FINISHED" if failure == "receipt" else "FAILED",
        })
    start(wf, [item])
    row = at(wf, "failed")
    assert wf.list_runs()[0]["steps"][0]["status"] == "failed"
    assert "retry" in row["controls"] and "static" not in row["controls"]
    assert press(wf, row, "skip")["ok"]
    assert finished(wf)["status"] != "completed"


def test_one_shot_and_weekly_overlap_missed_busy_and_cancellation(stage):
    wf, be = stage
    now = datetime(2026, 12, 20, 12, tzinfo=CN_TZ)
    pid = "prog_annual_gala_open"
    weekly = wf.schedule_program(program_id=pid, cron_expr="59 23 * * 5", now=now)
    assert weekly["ok"]
    due = datetime(2027, 1, 1, 23, 59, 15, tzinfo=CN_TZ)
    assert wf.schedule_program(program_id=pid, run_at=due.isoformat(), now=now)["error"] == "SCHEDULE_CONFLICT"
    assert wf.schedule_program(program_id=pid, cron_expr="59 23 * * *", now=now)["error"] == "SCHEDULE_CONFLICT"
    assert wf.delete_program(pid)["error"] == "PROGRAM_SCHEDULED"
    assert wf.delete_schedule(weekly["schedule"]["schedule_id"])["ok"]
    assert wf.schedule_program(program_id=pid, run_at=due.isoformat(), now=now)["ok"]
    assert wf.tick_schedules(due + timedelta(minutes=2))[0]["result"]["error"] == "SCHEDULE_EXPIRED"
    assert wf.list_runs()[0]["status"] == "missed"
    assert wf.db.list_alerts()[0]["code"] == "SCHEDULE_MISSED"
    assert not wf.list_schedules()[0]["enabled"] and not be.commands
    assert wf.tick_schedules(due + timedelta(minutes=3)) == []


def test_multiple_ticks_and_simultaneous_starts_are_single_owner(stage):
    wf, _ = stage
    due = datetime(2027, 1, 5, 6, 10, tzinfo=CN_TZ)
    pid = "prog_lobby_solo_dance"
    wf.schedule_program(program_id=pid, run_at=due.isoformat())
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: wf.tick_schedules(due), range(12)))
    assert sum(len(r) for r in results) == 1
    assert wf.start_program(pid)["error"] == "PROGRAM_ALREADY_RUNNING"
    wf.stop_program()
    assert len(wf.list_runs()) == 1


def test_migration_preserves_user_program_and_history(tmp_path: Path):
    path = tmp_path / "existing.sqlite3"
    with sqlite3.connect(path) as conn:
        conn.executescript("""
            CREATE TABLE programs(program_id TEXT PRIMARY KEY, name TEXT, theme TEXT, description TEXT,
                items_json TEXT, updated_at TEXT);
            INSERT INTO programs VALUES('prog_annual_gala_open','编辑过的致辞','custom','',
                '[{"type":"speech","params":{"text":"欢迎光临"}}]','2026-01-01');
            CREATE TABLE program_runs(id INTEGER PRIMARY KEY, ts TEXT, program_id TEXT, name TEXT, status TEXT, detail TEXT);
            INSERT INTO program_runs VALUES(1,'2026-01-01','legacy','节目','completed','');
        """)
    db = Database(path)
    for _ in range(2):
        db.open()
        assert db.get_program("prog_annual_gala_open")["name"] == "编辑过的致辞"
        assert db.list_program_runs()[0]["steps"] == []
        assert len(db.list_programs()) == 4
        db.close()


def test_director_pause_resume_replay_skip_wait_confirm_and_history(stage):
    wf, be = stage
    wf._mock_max_step_sec = 0.35
    start(wf, [
        {"type": "speech", "text": "欢迎大家"},
        {"type": "wait", "label": "司仪确认"},
        {"type": "gesture", "gesture_id": "bow_welcome"},
    ])
    live = at(wf, "running")
    until(lambda: any(c["cmd"] == "play_tts" for c in be.commands))
    assert live["next_label"] == "司仪确认" and live["remaining_sec"] > 4
    assert press(wf, live, "pause")["ok"]
    paused = at(wf, "paused")
    assert press(wf, live, "skip")["error"] == "STALE_CONTROL"
    assert press(wf, paused, "resume")["ok"]
    assert press(wf, at(wf, "running"), "replay")["ok"]
    assert press(wf, at(wf, "running"), "skip")["ok"]
    wait = at(wf, "waiting", 2)
    assert "confirm" in wait["controls"] and not any(c["cmd"] == "play_action" for c in be.commands)
    assert press(wf, wait, "confirm")["ok"]
    assert at(wf, "running", 3)["next_label"] == ""
    result = finished(wf)
    assert result["status"] == "partial"
    assert [s["status"] for s in result["steps"]] == ["paused", "replayed", "skipped", "completed", "completed"]
    assert wf.state.get_active_task() is None and not wf.state.proactive_muted


def test_stale_stop_and_double_confirmation_cannot_control_next_scene(stage):
    wf, _ = stage
    start(wf, [{"type": "wait"}, {"type": "wait"}])
    first = at(wf, "waiting")
    with ThreadPoolExecutor(max_workers=6) as pool:
        responses = list(pool.map(lambda _: press(wf, first, "confirm"), range(12)))
    assert sum(r["ok"] for r in responses) == 1
    assert at(wf, "waiting", 2)["version"] != first["version"]
    assert wf.stop_program("stale")["error"] == "STALE_CONTROL"
    assert wf.stop_program(first["owner_id"])["ok"]
    assert finished(wf)["status"] == "stopped"
    start(wf, [{"type": "wait"}])
    assert not wf.stop_program(first["owner_id"])["ok"]
    assert at(wf, "waiting")["owner_id"] != first["owner_id"]


def test_pause_aborts_active_countdown_and_restores_lower_priority_screen(stage):
    wf, be = stage
    wf._mock_max_step_sec = 1
    wf.robot.play_head_screen("hotel_banner_wedding")
    start(wf, [{"type": "countdown_photo", "countdown_sec": 10, "prompt_text": ""}])
    until(lambda: be.last_head_screen == "hotel_p2_countdown_10")
    assert press(wf, at(wf, "running"), "pause")["ok"]
    at(wf, "paused")
    assert be.last_head_screen == "hotel_banner_wedding"
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    assert wf.stop_program()["ok"]


def test_safety_screen_ttl_counts_from_receipt_without_extending_a_deferred_slot():
    now, played = [0.0], []

    def slow_play(asset, repeat, priority):
        played.append(asset)
        if asset == "warning":
            now[0] += 4  # Longer than both the display TTL and the queued QR TTL.
        return {"ok": True}

    coord = HeadScreenCoordinator(slow_play, clock=lambda: now[0])
    try:
        coord.set_slot("program", "opening", layer=HeadScreenPriority.PROGRAM)
        coord.set_slot("ota", "qr", layer=HeadScreenPriority.OTA, ttl_sec=2)
        result = coord.set_slot("safety", "warning", layer=HeadScreenPriority.SAFETY, ttl_sec=3)
        assert result["ok"] and not result.get("deferred")
        now[0] += 2.9
        assert coord.current_state()["asset_id"] == "warning"
        assert "ota" not in coord.current_state()["active_sources"]
        now[0] += 0.2
        coord.clear_source("ota")
        assert played == ["opening", "warning", "opening"]
    finally:
        coord.shutdown()


def test_old_ttl_receipt_cannot_expire_a_new_latched_warning_from_the_same_source():
    now = [0.0]

    def superseded_play(asset, repeat, priority):
        if asset == "temporary":
            coord.set_slot("safety", "latched", layer=HeadScreenPriority.SAFETY)
        return {"ok": True}

    coord = HeadScreenCoordinator(superseded_play, clock=lambda: now[0])
    try:
        coord.set_slot("safety", "temporary", layer=HeadScreenPriority.SAFETY, ttl_sec=1)
        now[0] += 30
        state = coord.current_state()
        assert state["asset_id"] == state["applied_asset_id"] == "latched"
    finally:
        coord.shutdown()


def test_failed_screen_does_not_poison_a_retry(stage, monkeypatch):
    wf, be = stage
    original = be.play_head_screen
    attempts = []

    def fail_once(*args, **kwargs):
        attempts.append(args[0])
        if len(attempts) == 1:
            return {"ok": False, "error": "HEAD_SCREEN_UNAVAILABLE"}
        return original(*args, **kwargs)
    monkeypatch.setattr(be, "play_head_screen", fail_once)
    start(wf, [{"type": "expression", "expression_id": "smile"}])
    assert press(wf, at(wf, "failed"), "retry")["ok"]
    assert finished(wf)["status"] == "completed"
    assert attempts.count("hotel_expr_smile") == 2
    assert be.last_head_screen == "hotel_expr_neutral"


def test_persistence_failure_while_acquiring_does_not_leave_a_phantom_show(stage, monkeypatch):
    wf, be = stage
    plan = wf.create_program(name="到场", items=[{"type": "wait"}])
    wf.state.proactive_muted = True

    def full_disk(*args, **kwargs):
        raise sqlite3.OperationalError("database or disk is full")

    with monkeypatch.context() as patch:
        patch.setattr(wf.db, "record_event", full_disk)
        with pytest.raises(sqlite3.OperationalError, match="disk is full"):
            wf.start_program(plan["program_id"])
        assert wf.state.get_active_task() is None and wf.program_status() is None
        assert wf.state.proactive_muted and not wf.list_runs() and not be.commands
    assert wf.start_program(plan["program_id"])["ok"]
    assert at(wf, "waiting") and wf.stop_program()["ok"]
    assert wf.state.proactive_muted


@pytest.mark.parametrize("reply", [
    {"ok": False, "error": "STOP_FAILED"}, {}, {"ok": True, "accepted": False},
])
def test_stop_rejection_locks_motion_and_never_resumes(stage, monkeypatch, reply):
    wf, be = stage
    monkeypatch.setattr(be, "stop_aimdk", lambda *a, **kw: reply)
    start(wf, [{"type": "speech", "text": "开场"}, {"type": "gesture", "gesture_id": "bow_welcome"}])
    assert press(wf, at(wf, "running"), "pause")["ok"]
    assert finished(wf)["status"] == "failed"
    assert wf.list_runs()[0]["steps"][0]["error"] == "STOP_UNCONFIRMED"
    assert wf.state.motion_paused
    assert not any(c["cmd"] == "play_action" for c in be.commands)


def test_estop_preempts_director_and_remains_above_program_screen(stage):
    wf, be = stage
    start(wf, [{"type": "wait"}, {"type": "gesture", "gesture_id": "wave_hands"}])
    waiting = at(wf, "waiting")
    assert wf.robot.trigger_estop()["ok"]
    assert finished(wf)["status"] == "stopped"
    assert not press(wf, waiting, "confirm")["ok"]
    assert be.last_head_screen == "hotel_banner_clearance_warn"
    assert wf.state.motion_paused and not any(c["cmd"] == "play_action" for c in be.commands)
    commands = [c["cmd"] for c in be.commands]
    assert commands.index("estop") < commands.index("play_head_screen")


def test_estop_reaches_bridge_before_failing_event_and_alert_writes(stage, monkeypatch, caplog):
    wf, be = stage
    start(wf, [{"type": "wait"}, {"type": "gesture", "gesture_id": "hand_heart"}])
    at(wf, "waiting")
    history = []
    command = be.trigger_estop

    def estop(reason):
        assert wf.state.motion_paused
        history.append("estop")
        return command(reason)

    def broken(*args, **kwargs):
        history.append("storage")
        raise sqlite3.OperationalError("database or disk is full")

    monkeypatch.setattr(be, "trigger_estop", estop)
    monkeypatch.setattr(wf.db, "record_event", broken)
    monkeypatch.setattr(wf.db, "record_alert", broken)
    assert wf.robot.trigger_estop()["ok"]
    wf._run.thread.join(timeout=2)
    assert not wf._run.thread.is_alive()
    assert history[0] == "estop" and "storage" in history
    assert "estop_alert_persist_failed" in caplog.text
    assert wf.state.motion_paused and wf.state.get_active_task() is None
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    assert be.last_head_screen == "hotel_banner_clearance_warn"


def test_estop_and_unlock_both_require_explicit_bridge_confirmation(stage, monkeypatch):
    wf, be = stage
    monkeypatch.setattr(be, "trigger_estop", lambda *a: {"ok": True})
    monkeypatch.setattr(be, "clear_estop", lambda *a: {"ok": True})
    assert wf.robot.trigger_estop()["error"] == "ESTOP_UNCONFIRMED"
    assert not wf.robot.clear_estop()["ok"]
    assert wf.state.motion_paused
    assert wf.start_program("prog_lobby_solo_dance")["error"] == "MOTION_PAUSED"
    assert be.last_head_screen == "hotel_banner_clearance_warn"


def test_waiting_for_director_can_be_preempted_by_motion_pause(stage):
    wf, be = stage
    start(wf, [{"type": "wait"}, {"type": "gesture", "gesture_id": "wave_hands"}])
    at(wf, "waiting")
    wf.state.set_motion_paused(True, "现场暂停")
    assert finished(wf)["status"] == "stopped"
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    assert wf.state.motion_paused


def test_template_is_not_a_playable_show_and_cannot_overwrite_another_revision(stage):
    wf, be = stage
    item = {"type": "gesture", "gesture_id": "wave_hands"}
    template = wf.create_program(name="复用模板", items=[item], is_template=True)
    pid = template["program_id"]
    assert wf.start_program(pid)["error"] == "TEMPLATE_ONLY"
    assert wf.schedule_program(program_id=pid, delay_sec=120)["error"] == "TEMPLATE_ONLY"
    wf.update_program(pid, name="修订模板", items=[item], revision=1, is_template=True)
    with pytest.raises(ValueError, match="其他操作员"):
        wf.update_program(pid, name="旧标签页", items=[item], revision=1)
    assert wf.db.get_program(pid)["name"] == "修订模板" and not be.commands


def test_schedule_does_not_preempt_lower_priority_navigation_even_if_started_during_acquisition(stage, monkeypatch):
    wf, be = stage
    original = wf.state.acquire_task

    def race(*a, **kw):
        wf.state.set_active_task({"kind": "nav", "owner_id": "in-service"})
        return original(*a, **kw)
    monkeypatch.setattr(wf.state, "acquire_task", race)
    assert wf.start_program("prog_lobby_solo_dance", schedule_id="once")["error"] == "TASK_BUSY"
    assert wf.state.get_active_task()["owner_id"] == "in-service" and not be.commands


def test_complete_romantic_wedding_follows_both_handoffs_and_hardware_channels(stage):
    wf, be = stage
    wedding = handoff_plan()
    prog = wf.create_program(**{key: wedding[key] for key in ("name", "theme", "items", "description")})
    assert wf.start_program(prog["program_id"])["ok"]
    one = at(wf, "waiting", 4)
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    assert press(wf, one, "confirm")["ok"]
    two = at(wf, "waiting", 8)
    assert two["remaining_sec"] < one["remaining_sec"]
    assert not press(wf, one, "confirm")["ok"]
    assert press(wf, two, "confirm")["ok"]
    result = finished(wf)
    assert result["status"] == "completed"
    assert [step["status"] for step in result["steps"]] == ["completed"] * 10
    assert result["steps"][5]["channels"] == {"speech": "completed", "screen": "accepted", "motion": "completed"}
    assert [c["action_id"] for c in be.commands if c["cmd"] == "play_action"] == [
        "hand_heart", "wedding_celebration_01", "photo_pose",
    ]
    assert all(c["clearance_m"] == 2 for c in be.commands if c["cmd"] == "play_action")
    assert [c["text"] for c in be.commands if c["cmd"] == "play_tts"][-6:-1] == ["五", "四", "三", "二", "一"]
    assert be.last_head_screen == "hotel_expr_neutral"


def test_insufficient_clearance_converts_every_remaining_step_and_recomputes_time(stage):
    wf, be = stage
    be.mock_min_obstacle_m = 1.2
    original = start(wf, [
        {"type": "scene", "gesture_id": "welcome_dance_01", "text": "邀请大家欣赏这支舞。",
         "static_text": "谢谢大家的掌声！", "expression_id": "love"},
        {"type": "wait"},
        {"type": "gesture", "gesture_id": "point_front"},
        {"type": "dance", "gesture_id": "solo_dance_01"},
        {"type": "countdown_photo", "prompt_text": "", "countdown_sec": 3, "gesture_id": "photo_pose"},
    ])
    blocked = at(wf, "blocked")
    assert blocked["min_obstacle_m"] == 1.2 and "static" in blocked["controls"]
    assert press(wf, blocked, "static")["ok"]
    wait = at(wf, "waiting", 2)
    assert wait["static_mode"] and wait["duration_sec"] < original["duration_sec"] / 2
    be.mock_min_obstacle_m = 3.0
    assert press(wf, wait, "confirm")["ok"]
    result = finished(wf)
    assert result["status"] == "degraded"
    assert [s["status"] for s in result["steps"]] == ["blocked", "static", "completed", "static", "static", "static"]
    assert not any(c["cmd"] == "play_action" for c in be.commands)
    assert [c["text"] for c in be.commands if c["cmd"] == "play_tts"] == ["谢谢大家的掌声！", "三", "二", "一"]
    assert wf.db.get_program(original["program_id"])["items"][0]["gesture_id"] == "welcome_dance_01"


def test_static_mode_does_not_override_estop_or_change_saved_plan(stage):
    wf, be = stage
    be.mock_telemetry["estop"] = True
    prog = wf.create_program(name="致谢", items=[{"type": "gesture", "gesture_id": "hand_heart"}])
    assert wf.start_program(prog["program_id"], static_mode=True)["ok"]
    current = at(wf, "blocked")
    assert current["error"] == "ESTOP_ACTIVE" and "static" not in current["controls"]
    assert not any(c["cmd"] in ("play_action", "play_tts") for c in be.commands)
    assert wf.stop_program()["ok"]


def test_synchronous_channel_failures_prioritize_safety_and_record_both(stage, monkeypatch):
    wf, be = stage
    barrier = threading.Barrier(3)

    def fail(code):
        def call(*a, **kw):
            barrier.wait(timeout=1)
            return {"ok": False, "error": code, "detail": "此次操作被拦截"}
        return call
    monkeypatch.setattr(wf.robot, "perform_gesture", fail("CLEARANCE_BLOCKED"))
    monkeypatch.setattr(wf.robot, "play_tts", fail("AUDIO_OFFLINE"))
    normal = wf.robot.play_head_screen

    def screen(asset_id, **kw):
        if asset_id == "hotel_expr_smile":
            barrier.wait(timeout=1)
        return normal(asset_id, **kw)
    monkeypatch.setattr(wf.robot, "play_head_screen", screen)
    start(wf, [{"type": "scene", "gesture_id": "hand_heart", "text": "大家好", "expression_id": "smile"}])
    assert at(wf, "blocked")["error"] == "CLEARANCE_BLOCKED"
    assert wf.list_runs()[0]["steps"][0]["channels"] == {
        "motion": "blocked", "speech": "failed", "screen": "accepted",
    }
    assert wf.stop_program()["ok"]


def test_exception_while_stopping_latches_pause_and_keeps_a_history_entry(stage, monkeypatch):
    wf, be = stage

    def broken_abort(*args, **kwargs):
        raise RuntimeError("link lost")
    monkeypatch.setattr(wf.robot, "abort_actions", broken_abort)
    start(wf, [{"type": "speech", "text": "开场"}, {"type": "gesture", "gesture_id": "hand_heart"}])
    assert press(wf, at(wf, "running"), "skip")["ok"]
    result = finished(wf)
    assert result["status"] == "failed" and result["steps"][0]["error"] == "STOP_UNCONFIRMED"
    assert wf.state.motion_paused and wf.db.list_alerts()[0]["code"] == "PROGRAM_STOP_UNCONFIRMED"
    assert not any(c["cmd"] == "play_action" for c in be.commands)


def test_simulated_real_mode_requires_exact_revision_and_single_occurrence_supervision(clock_stage):
    wf, be = clock_stage
    pid = "prog_lobby_solo_dance"
    assert wf.start_program(pid, supervised=True)["error"] == "SUPERVISION_REQUIRED"
    assert wf.start_program(pid, revision=1)["error"] == "SUPERVISION_REQUIRED"
    assert wf.start_program(pid, supervised=True, revision=2)["error"] == "STALE_PROGRAM"
    now = datetime.now(CN_TZ)
    due = (now + timedelta(minutes=3)).replace(second=0, microsecond=0)
    row = wf.schedule_program(program_id=pid, cron_expr=f"{due.minute} {due.hour} * * *", now=now)["schedule"]
    sid = row["schedule_id"]
    assert not wf.supervise_schedule(sid, next_run_at=row["next_run_at"], revision=2)["ok"]
    assert not wf.supervise_schedule(sid, next_run_at=now.isoformat(), revision=1)["ok"]
    assert wf.supervise_schedule(sid, next_run_at=row["next_run_at"], revision=1)["ok"]
    assert wf.list_schedules()[0]["supervised"]
    assert wf.tick_schedules(due)[0]["result"]["ok"]
    assert wf.stop_program()["ok"]
    assert not wf.list_schedules()[0]["supervised"]
    assert wf.tick_schedules(due + timedelta(days=1))[0]["result"]["error"] == "SUPERVISION_REQUIRED"
    assert not any(c["cmd"] == "play_action" for c in be.commands)


def test_recurring_created_during_matching_minute_waits_for_its_actual_due_time(stage):
    wf, be = stage
    now = datetime(2027, 1, 2, 14, 30, 5, tzinfo=CN_TZ)
    row = wf.schedule_program(program_id="prog_lobby_solo_dance", cron_expr="30 14 * * *", now=now)["schedule"]
    assert row["next_run_at"] == "2027-01-03T14:30:00+08:00"
    assert wf.tick_schedules(now + timedelta(seconds=3)) == [] and not be.commands
    due = now.replace(day=3, second=0)
    res = wf.tick_schedules(due + timedelta(seconds=60))
    assert res[0]["result"]["error"] == "SCHEDULE_EXPIRED"
    assert wf.list_runs()[0]["ts"] == due.isoformat()
    assert wf.list_schedules()[0]["next_run_at"] == "2027-01-04T14:30:00+08:00"


def test_overnight_conflict_and_back_to_back_boundaries(stage):
    wf, _ = stage
    now = datetime(2027, 1, 1, 20, 30, tzinfo=CN_TZ)
    show = wf.create_program(name="倒数跨年", items=[
        {"type": "head_screen", "asset_id": "hotel_banner_gala", "duration_sec": 120},
    ])
    pid = show["program_id"]
    assert wf.schedule_program(program_id=pid, cron_expr="59 23 * * 6", now=now)["ok"]
    assert wf.schedule_program(program_id=pid, cron_expr="0 0 * * 0", now=now)["error"] == "SCHEDULE_CONFLICT"
    assert wf.schedule_program(program_id=pid, cron_expr="1 0 * * 0", now=now)["ok"]


def test_corrupt_old_rows_are_isolated_and_user_deletions_survive_reopen(tmp_path):
    db = Database(tmp_path / "recovery.sqlite3")
    db.open()
    db.delete_program("prog_lobby_solo_dance")
    db.record_program_run("legacy", "恢复记录", "running")
    db.upsert_program_schedule(schedule_id="claimed", program_id="legacy", schedule_type="once", enabled=False)
    db.mark_schedule_fired("claimed", "2026-12-26T12:00:00+08:00", disable=True, status="claimed")
    with db.transaction() as conn:
        conn.execute("UPDATE programs SET items_json='{broken' WHERE program_id='prog_annual_gala_open'")
        conn.execute("UPDATE programs SET items_json='[false]' WHERE program_id='prog_festival_taiji'")
        conn.execute("UPDATE program_runs SET steps_json='wrong'")
    db.close()
    db.open()
    state = AppState(db, mock=True)
    robot = RobotService(MockRobotBackend(), state, db, pois=[], auto_monitor=False)
    wf = WorkflowManager(db, robot, state)
    try:
        assert db.get_program("prog_lobby_solo_dance") is None
        library = wf.list_programs()
        assert len(library) == 3 and sum("invalid" in row for row in library) == 2
        assert wf.start_program("prog_annual_gala_open")["error"] == "INVALID_PROGRAM"
        assert wf.list_runs()[0]["status"] == "interrupted" and not wf.list_runs()[0]["steps"]
        assert wf.list_schedules()[0]["last_status"] == "missed"
        assert {a["code"] for a in db.list_alerts()} == {"PROGRAM_INTERRUPTED", "SCHEDULE_MISSED"}
    finally:
        wf.shutdown()
        robot.shutdown()
        db.close()
