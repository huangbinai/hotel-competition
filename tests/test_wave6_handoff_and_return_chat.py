"""Wave 6 tests: seamless arrival handoff, same/colocated already_here short-circuit,
empty-return pause-for-chat -> idle/farewell/max-hold auto-resume, and priority preservation.
"""

from __future__ import annotations

import time
from typing import Any

from hotel_bot.config import Settings
from hotel_bot.db import Database
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import ARRIVAL_GESTURE_BY_POI, RobotService
from hotel_bot.state import AppState, TaskPriority
from hotel_bot.workflows import WorkflowManager


def _make_env(
    *,
    backend: MockRobotBackend | None = None,
    mock: bool = True,
    **svc_kwargs: Any,
) -> tuple[RobotService, MockRobotBackend, AppState, Database]:
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=mock)
    be = backend if backend is not None else MockRobotBackend()
    svc = RobotService(be, state, db, pois=pois, **svc_kwargs)
    return svc, be, state, db


def _wait_until(pred, timeout: float = 1.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def test_outbound_navigating_and_speaking_arrival_reject_new_goto_with_task_busy() -> None:
    class _SlowTtsBackend(MockRobotBackend):
        def play_tts(self, text: str, lang: str = "zh", *, is_interrupted: bool = False) -> dict[str, Any]:
            res = super().play_tts(text, lang=lang, is_interrupted=is_interrupted)
            res["status"] = "STARTED"
            return res

        def aimdk_tts_status(self, trace_id: str) -> dict[str, Any]:
            return {"ok": True, "trace_id": trace_id, "tts_status": "PLAYING", "status": "PLAYING"}

    be = _SlowTtsBackend()
    svc, _, state, db = _make_env(
        backend=be,
        nav_poll_interval_sec=0.01,
        arrival_tts_poll_interval_sec=0.02,
        arrival_tts_wait_max_sec=5.0,
        return_dwell_sec=1.0,
    )
    try:
        # 1. Outbound NAVIGATING blocks new goto_poi and gestures with TASK_BUSY.
        nav = svc.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        assert svc.navigation_mode() == "outbound"
        assert svc.is_navigating() is True

        blocked_nav = svc.goto_poi("restroom", lang="zh")
        assert blocked_nav["ok"] is False and blocked_nav["error"] == "TASK_BUSY"
        blocked_gest = svc.perform_gesture("hand_heart")
        assert blocked_gest["ok"] is False and blocked_gest["error"] == "TASK_BUSY"

        # 2. Arrive -> SPEAKING_ARRIVAL also blocks new goto_poi and gestures with TASK_BUSY.
        be.complete_nav(nav["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: (state.get_active_task() or {}).get("phase") == "SPEAKING_ARRIVAL",
            timeout=1.0,
        )
        assert svc.navigation_mode() == "arrival"
        assert state.get_active_task()["phase"] == "SPEAKING_ARRIVAL"
        assert svc.is_navigating() is False

        blocked_during_tts = svc.goto_poi("restroom", lang="zh")
        assert blocked_during_tts["ok"] is False and blocked_during_tts["error"] == "TASK_BUSY"
        blocked_gest_tts = svc.perform_gesture("hand_heart")
        assert blocked_gest_tts["ok"] is False and blocked_gest_tts["error"] == "TASK_BUSY"

        svc.cancel_nav(return_origin=False)
    finally:
        svc.shutdown()
        db.close()


def test_dwelling_and_waiting_conversation_seamlessly_handoff_to_different_poi() -> None:
    voice_busy = {"flag": False}
    svc, be, state, db = _make_env(
        nav_poll_interval_sec=0.01,
        return_dwell_sec=5.0,
        return_voice_defer_max_sec=5.0,
        auto_return_origin=True,
    )
    svc.set_voice_busy_checker(lambda: voice_busy["flag"])
    try:
        # 1. Arrive at front_desk -> DWELLING -> seamlessly pivot straight to restroom (never visits welcome_origin).
        nav1 = svc.goto_poi("front_desk", lang="zh")
        be.complete_nav(nav1["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: svc.navigation_mode() == "dwelling", timeout=1.0)

        nav2 = svc.goto_poi("restroom", lang="zh")
        assert nav2["ok"] is True
        assert nav2["poi_id"] == "restroom"
        assert nav2["phase"] == "NAVIGATING"
        assert svc.navigation_mode() == "outbound"
        assert not any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in be.commands)

        # 2. Arrive at restroom with short dwell -> enter WAITING_CONVERSATION -> seamlessly pivot to ballroom.
        svc.return_dwell_sec = 0.02
        be.complete_nav(nav2["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: (state.get_active_task() or {}).get("phase") == "DWELLING",
            timeout=1.0,
        )
        voice_busy["flag"] = True
        assert _wait_until(
            lambda: (state.get_active_task() or {}).get("phase") == "WAITING_CONVERSATION",
            timeout=1.0,
        )
        assert svc.navigation_mode() == "dwelling"

        nav3 = svc.goto_poi("ballroom", lang="en")
        assert nav3["ok"] is True
        assert nav3["poi_id"] == "ballroom"
        assert svc.navigation_mode() == "outbound"
        assert not any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in be.commands)

        svc.cancel_nav(return_origin=False)
    finally:
        svc.shutdown()
        db.close()


def test_same_poi_and_colocated_poi_return_already_here_without_navigate_and_trigger_mcap() -> None:
    svc, be, state, db = _make_env(
        nav_poll_interval_sec=0.01,
        return_dwell_sec=5.0,
        auto_return_origin=True,
    )
    try:
        nav = svc.goto_poi("front_desk", lang="zh")
        be.complete_nav(nav["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: svc.navigation_mode() == "dwelling", timeout=1.0)

        nav_count_before = sum(1 for c in be.commands if c["cmd"] == "navigate")
        mcap_count_before = sum(1 for c in be.commands if c["cmd"] == "play_mcap")

        # Same POI: front_desk -> front_desk
        same = svc.goto_poi("front_desk", lang="zh")
        assert same["ok"] is True
        assert same["already_here"] is True
        assert same["poi_id"] == "front_desk"
        assert same["target_poi"] == "front_desk"
        assert sum(1 for c in be.commands if c["cmd"] == "navigate") == nav_count_before
        assert _wait_until(
            lambda: sum(1 for c in be.commands if c["cmd"] == "play_mcap") > mcap_count_before,
            timeout=0.8,
        )

        # Reset gesture active flag and test colocated POI: front_desk -> luggage (colocated_with: front_desk)
        with svc._nav_lock:
            svc._arrival_gesture_active = False
        mcap_count_mid = sum(1 for c in be.commands if c["cmd"] == "play_mcap")
        coloc = svc.goto_poi("luggage", lang="en")
        assert coloc["ok"] is True
        assert coloc["already_here"] is True
        assert coloc["poi_id"] == "luggage"
        assert coloc["target_poi"] == "front_desk"
        assert sum(1 for c in be.commands if c["cmd"] == "navigate") == nav_count_before
        assert _wait_until(
            lambda: sum(1 for c in be.commands if c["cmd"] == "play_mcap") > mcap_count_mid,
            timeout=0.8,
        )
        assert be.commands[-1]["path"] == ARRIVAL_GESTURE_BY_POI["luggage"]

        svc.cancel_nav(return_origin=False)
    finally:
        svc.shutdown()
        db.close()


def test_higher_priority_program_and_checkin_still_block_p4_goto_poi() -> None:
    svc, _, state, db = _make_env(nav_poll_interval_sec=0.01)
    wf = WorkflowManager(db, svc, state, mock_max_step_sec=0.5)
    try:
        # P3 Checkin blocks P4 goto_poi
        chk = wf.start_checkin("林先生", "zh")
        assert chk["ok"] is True
        denied_chk = svc.goto_poi("front_desk", priority=TaskPriority.NAV)
        assert denied_chk["ok"] is False and denied_chk["error"] == "TASK_BUSY"
        wf.cancel_checkin(chk["session"]["session_id"])

        # P2 Program blocks P4 goto_poi
        prog = wf.start_program("prog_lobby_solo_dance")
        assert prog["ok"] is True
        denied_prog = svc.goto_poi("elevator", priority=TaskPriority.NAV)
        assert denied_prog["ok"] is False and denied_prog["error"] == "TASK_BUSY"
    finally:
        wf.shutdown()
        svc.shutdown()
        db.close()


def test_auto_return_pause_chat_refresh_farewell_shorten_and_auto_resume() -> None:
    svc, be, state, db = _make_env(
        nav_poll_interval_sec=0.01,
        return_dwell_sec=0.02,
        return_chat_idle_sec=0.22,
        return_chat_farewell_sec=0.06,
        return_chat_max_hold_sec=2.0,
        auto_return_origin=True,
    )
    try:
        # 1. Navigate to front_desk -> auto-return leg starts (RETURNING_ORIGIN).
        nav = svc.goto_poi("front_desk", lang="zh")
        be.complete_nav(nav["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: (state.get_active_task() or {}).get("phase") == "RETURNING_ORIGIN"
            and svc.navigation_mode() == "returning",
            timeout=1.0,
        )
        ret_leg_1 = next(c for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin")

        # Duplicate goto_poi("welcome_origin") while already returning returns already_returning=True.
        dup_ret = svc.goto_poi("welcome_origin", lang="zh")
        assert dup_ret["ok"] is True and dup_ret["already_returning"] is True
        assert sum(1 for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin") == 1

        # 2. pause_return_for_chat() synchronously cancels PNC, enters RETURN_PAUSED, clears "nav" screen.
        paused = svc.pause_return_for_chat("guest_voice_intercept")
        assert paused == {"ok": True, "paused": True, "task_id": ret_leg_1["task_id"]}
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == ret_leg_1["task_id"] for c in be.commands)
        assert svc.navigation_mode() == "return_paused"
        assert svc.is_navigating() is False
        assert be.last_head_screen == "hotel_expr_neutral"
        assert any(e["category"] == "nav" and e["name"] == "return_paused" for e in db.list_events(limit=20))

        # Second pause while already paused cleanly returns paused=False.
        assert svc.pause_return_for_chat("dup")["paused"] is False

        # 3. Follow-up note_chat_activity(is_farewell=False) refreshes the idle countdown so robot stays paused.
        time.sleep(0.12)
        svc.note_chat_activity(is_farewell=False)
        time.sleep(0.12)
        assert svc.navigation_mode() == "return_paused"  # Refreshed! Did not resume yet.

        # 4. Farewell shortens countdown to return_chat_farewell_sec (0.06s) -> auto-resumes RETURNING_ORIGIN.
        t_farewell = time.monotonic()
        svc.note_chat_activity(is_farewell=True)
        assert _wait_until(lambda: svc.navigation_mode() == "returning", timeout=0.6)
        assert (time.monotonic() - t_farewell) < 0.25
        assert _wait_until(lambda: be.last_head_screen == "hotel_expr_guiding", timeout=0.25)

        ret_legs = [c for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin"]
        assert len(ret_legs) == 2
        be.complete_nav(ret_legs[-1]["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.0)
        assert svc.navigation_mode() == "idle"
        assert be.last_head_screen == "hotel_expr_neutral"
    finally:
        svc.shutdown()
        db.close()


def test_manual_goto_welcome_origin_supports_pause_for_chat_and_max_hold_cap() -> None:
    voice_busy = {"flag": True}
    svc, be, state, db = _make_env(
        nav_poll_interval_sec=0.01,
        return_chat_idle_sec=2.0,
        return_chat_farewell_sec=0.5,
        return_chat_max_hold_sec=0.14,
        auto_return_origin=False,
    )
    svc.set_voice_busy_checker(lambda: voice_busy["flag"])
    try:
        # Manual goto_poi("welcome_origin") enters RETURNING_ORIGIN directly.
        ret = svc.goto_poi("welcome_origin", lang="zh")
        assert ret["ok"] is True
        assert ret["phase"] == "RETURNING_ORIGIN"
        assert svc.navigation_mode() == "returning"

        paused = svc.pause_return_for_chat("manual_return_intercept")
        assert paused["ok"] is True and paused["paused"] is True
        assert svc.navigation_mode() == "return_paused"

        # Even if voice_busy stays True, return_chat_max_hold_sec (0.14s) caps hold and resumes return!
        assert _wait_until(lambda: svc.navigation_mode() == "returning", timeout=0.8)
        ret_legs = [c for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin"]
        assert len(ret_legs) == 2

        be.complete_nav(ret_legs[-1]["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.0)
        assert svc.navigation_mode() == "idle"
    finally:
        svc.shutdown()
        db.close()


def test_return_paused_supports_gesture_pivot_to_new_poi_and_cancel_stay_idle() -> None:
    svc, be, state, db = _make_env(
        nav_poll_interval_sec=0.01,
        return_chat_idle_sec=0.15,
        return_chat_farewell_sec=0.05,
        return_chat_max_hold_sec=2.0,
    )
    try:
        # Part A: Gesture during RETURN_PAUSED succeeds without breaking auto-return.
        ret1 = svc.goto_poi("welcome_origin", lang="zh")
        assert ret1["ok"] is True
        assert svc.pause_return_for_chat("chat")["paused"] is True
        assert svc.navigation_mode() == "return_paused"

        gest = svc.perform_gesture("hand_heart", lang="zh")
        assert gest["ok"] is True
        assert svc.navigation_mode() == "return_paused"

        # Auto-resumes after idle window even after gesture ran!
        assert _wait_until(lambda: svc.navigation_mode() == "returning", timeout=0.8)

        # Part B: Pivot straight from RETURN_PAUSED to restroom!
        assert svc.pause_return_for_chat("chat2")["paused"] is True
        assert svc.navigation_mode() == "return_paused"
        nav_restroom = svc.goto_poi("restroom", lang="zh")
        assert nav_restroom["ok"] is True
        assert nav_restroom["poi_id"] == "restroom"
        assert svc.navigation_mode() == "outbound"

        # Part C: Pause again, then cancel_nav(return_origin=False) -> stays permanently idle.
        svc.cancel_nav(return_origin=False)
        ret2 = svc.goto_poi("welcome_origin", lang="zh")
        assert ret2["ok"] is True
        assert svc.pause_return_for_chat("chat3")["paused"] is True
        origin_navs_before = sum(1 for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin")

        c_res = svc.cancel_nav(return_origin=False)
        assert c_res["ok"] is True and c_res["was_idle"] is False and c_res["returning_origin"] is False
        assert state.get_active_task() is None
        time.sleep(0.22)
        assert state.get_active_task() is None
        assert sum(1 for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin") == origin_navs_before
    finally:
        svc.shutdown()
        db.close()
