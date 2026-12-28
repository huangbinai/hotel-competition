"""Gate 2 adversarial regression tests for Wave 7 boundary and concurrency bugs."""

from __future__ import annotations

import threading
import time
from typing import Any

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector, resolve_phonetic_poi_alias
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.linksoul_adapter import LinkSoulAdapter
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState


def _wait_until(pred, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def test_phonetic_info_only_alias_with_digit_must_not_bypass_to_1f_ballroom() -> None:
    """Reproduces info_only bypass on '带我去2楼会义室': '2楼会议室' has leading '2' so
    resolve_phonetic_poi_alias skipped it and matched 1F ballroom ('会议室').
    """
    fast = FastChannel.from_files(ROOT / "config" / "fast_intents.yaml", ROOT / "config" / "pois.json")

    assert (
        resolve_phonetic_poi_alias(
            "带我去2楼会义室",
            fast._guide_aliases,
            info_only_aliases=fast._info_only_aliases,
        )
        == set()
    )
    assert fast.match("带我去2楼会义室") is None


def test_platform_greeting_does_not_interrupt_front_desk_dwell() -> None:
    now_t = [100.0]
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=True)
    backend = MockRobotBackend()
    robot = RobotService(
        backend,
        state,
        db,
        pois=pois,
        auto_return_origin=True,
        nav_poll_interval_sec=0.01,
        return_dwell_sec=5.0,
    )
    fast = FastChannel.from_files(settings.fast_intents_path, settings.pois_path)
    slow = SlowChannel.from_settings(settings)
    corrector = AsrCorrector.from_file(settings.asr_corrections_path)
    engine = DialogueEngine(
        fast_channel=fast,
        slow_channel=slow,
        asr_corrector=corrector,
        robot_service=robot,
        state=state,
        db=db,
        clock=lambda: now_t[0],
    )
    adapter = LinkSoulAdapter(settings, engine, clock=lambda: now_t[0])
    try:
        nav = robot.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        backend.complete_nav(nav["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: robot.navigation_mode() == "dwelling", timeout=1.0)

        before = list(backend.commands)
        adapter._build_asr_callback(None).on_greet_signal("a1", "g1", None, None)
        assert backend.commands == before and robot.navigation_mode() == "dwelling"
        assert state.get_active_task()["owner_id"] == nav["owner_id"]
    finally:
        robot.cancel_nav(return_origin=False)
        robot.shutdown()
        db.close()


def test_pause_return_for_chat_during_return_startup_not_clobbered() -> None:
    """Reproduces race in _run_return_to_origin_loop where pause_return_for_chat() runs
    after _nav_in_motion=True is exposed and sets phase='RETURN_PAUSED', only for the
    worker thread's subsequent update_active_task(..., phase='RETURNING_ORIGIN') to
    overwrite phase back to 'RETURNING_ORIGIN'.
    """
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=True)

    return_nav_started = threading.Event()
    entered_window = threading.Event()
    release_window = threading.Event()

    class _RaceBackend(MockRobotBackend):
        def navigate(self, poi_id: str, goal: dict[str, Any] | None = None) -> dict[str, Any]:
            res = super().navigate(poi_id, goal)
            if poi_id == "welcome_origin":
                return_nav_started.set()
            return res

        def play_head_screen(self, asset_id: str, *, repeat: int = -1, priority: int = 100) -> dict[str, Any]:
            res = super().play_head_screen(asset_id, repeat=repeat, priority=priority)
            if asset_id == "hotel_expr_guiding" and return_nav_started.is_set() and not entered_window.is_set():
                entered_window.set()
                release_window.wait(timeout=2.0)
            return res

    be = _RaceBackend()
    svc = RobotService(
        be,
        state,
        db,
        pois=pois,
        auto_return_origin=True,
        nav_poll_interval_sec=0.01,
        tour_stop_dwell_sec=0.01,
        return_dwell_sec=0.01,
        return_chat_idle_sec=2.0,
    )
    try:
        r = svc.start_lobby_tour(["front_desk", "restroom"], lang="zh")
        assert r["ok"] is True
        be.complete_nav(r["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: sum(1 for c in be.commands if c["cmd"] == "navigate") == 2, timeout=1.5)
        leg2_tid = [c for c in be.commands if c["cmd"] == "navigate"][1]["task_id"]
        be.complete_nav(leg2_tid, "SUCCEEDED")

        assert entered_window.wait(timeout=1.5)
        assert svc.navigation_mode() == "returning"
        paused = svc.pause_return_for_chat("race_window")
        assert paused["ok"] is True and paused["paused"] is True
        release_window.set()

        # Give worker a moment to pass update_active_task and enter _wait_return_paused_chat
        time.sleep(0.05)
        assert svc.navigation_mode() == "return_paused"
        assert (state.get_active_task() or {}).get("phase") == "RETURN_PAUSED"
    finally:
        release_window.set()
        svc.cancel_nav(return_origin=False)
        svc.shutdown()
        db.close()
