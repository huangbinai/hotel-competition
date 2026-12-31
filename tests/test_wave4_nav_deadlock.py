"""Wave 4 tests: navigation deadlock timeout, transient poll tolerance, stall recovery,
arrival TTS wait before dwell, idle cancel_nav guard, is_navigating(), and set_tts_observer().
"""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from hotel_bot.config import Settings
from hotel_bot.db import Database
from hotel_bot.robot import nav_exec
from hotel_bot.robot.backend import MockRobotBackend, RobotBackendError
from hotel_bot.robot.prompts import GUIDE_TIMEOUT_PROMPTS, STOP_FAILED_PROMPTS
from hotel_bot.robot.service import (
    STALL_ABORT_PROMPTS,
    STALL_WARN_PROMPTS,
    RobotService,
)
from hotel_bot.state import AppState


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


def test_outbound_and_return_each_get_five_minutes_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    svc, backend, _, db = _make_env(nav_poll_interval_sec=0.5)
    now = 0.0
    stop = threading.Event()

    def advance(seconds: float) -> bool:
        nonlocal now
        now += seconds
        if now == 299:
            backend.complete_nav(outbound)
        return False

    monkeypatch.setattr(nav_exec, "time", SimpleNamespace(monotonic=lambda: now))
    monkeypatch.setattr(stop, "wait", advance)
    try:
        outbound = backend.navigate("front_desk")["task_id"]
        assert svc._poll_leg_until_terminal(outbound, stop, poi_id="front_desk") == "SUCCEEDED"
        return_start = now
        returning = backend.navigate("welcome_origin")["task_id"]
        assert svc._poll_leg_until_terminal(returning, stop, poi_id="welcome_origin") == "TIMEOUT"
        assert now - return_start == 300
    finally:
        svc.shutdown()
        db.close()


def test_nav_leg_hard_timeout_cancels_runaway_and_releases_lock() -> None:
    svc, backend, state, db = _make_env(
        nav_poll_interval_sec=0.01,
        nav_leg_timeout_sec=0.08,
        auto_return_origin=True,
    )
    try:
        nav = svc.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        task_id = nav["task_id"]
        assert svc.is_navigating() is True

        # Backend never transitions task_id out of RUNNING -> hard timeout must cancel & release.
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.0)
        assert svc.is_navigating() is False

        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == task_id for c in backend.commands)
        alerts = db.list_alerts(only_open=True)
        assert any(a["code"] == "NAV_LEG_TIMEOUT" for a in alerts)
        assert [c["text"] for c in backend.commands if c["cmd"] == "play_tts"] == [GUIDE_TIMEOUT_PROMPTS["zh"]]
        events = db.list_events(limit=20)
        assert any(e["category"] == "nav" and e["name"] == "ended" and e["payload"]["status"] == "TIMEOUT" for e in events)
        assert backend.last_head_screen == "hotel_expr_neutral"

        # Robot is immediately ready for the next task (no deadlock!).
        nav2 = svc.goto_poi("restroom", lang="en")
        assert nav2["ok"] is True
        svc.cancel_nav(return_origin=False)
    finally:
        svc.shutdown()
        db.close()


@pytest.mark.parametrize("escort", [False, True])
@pytest.mark.parametrize("outcome", ["STALLED", "TIMEOUT"])
@pytest.mark.parametrize("confirmed", [False, True])
def test_welcome_trip_failure_speaks_only_the_verified_outcome(monkeypatch, escort, outcome, confirmed):
    svc, backend, state, db = _make_env(nav_poll_interval_sec=0.01)
    finish = threading.Event()

    def poll(*args, **kwargs):
        assert finish.wait(2)
        return outcome

    monkeypatch.setattr(svc, "_poll_leg_until_terminal", poll)
    try:
        trip = svc.goto_poi("welcome_origin", escort_to_origin=escort)
        assert trip["ok"]
        backend.mock_telemetry["stationary"] = confirmed
        finish.set()
        if confirmed:
            assert _wait_until(lambda: state.get_active_task() is None)
            expected = STALL_ABORT_PROMPTS if outcome == "STALLED" else GUIDE_TIMEOUT_PROMPTS
            alert = "NAV_STALLED" if outcome == "STALLED" else "NAV_LEG_TIMEOUT"
        else:
            assert _wait_until(lambda: any(c["cmd"] == "play_tts" for c in backend.commands))
            assert state.motion_paused and state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
            expected, alert = STOP_FAILED_PROMPTS, "NAV_CANCEL_FAILED"
        assert any(a["code"] == alert for a in db.list_alerts(only_open=True))
        assert [c["text"] for c in backend.commands if c["cmd"] == "play_tts"] == (
            [expected["zh"]] if escort or not confirmed else []
        )
        assert [c["poi_id"] for c in backend.commands if c["cmd"] == "navigate"] == ["welcome_origin"]
    finally:
        finish.set()
        backend.mock_telemetry["stationary"] = True
        svc.shutdown()
        db.close()


def test_return_after_guest_arrival_never_repeats_a_guest_greeting():
    svc, backend, state, db = _make_env(nav_poll_interval_sec=0.01, return_dwell_sec=0, auto_return_origin=True)
    try:
        trip = svc.goto_poi("front_desk")
        backend.complete_nav(trip["task_id"])
        assert _wait_until(lambda: (state.get_active_task() or {}).get("phase") == "RETURNING_ORIGIN")
        backend.complete_nav(state.get_active_task()["task_id"])
        assert _wait_until(lambda: state.get_active_task() is None)
        assert [c["poi_id"] for c in backend.commands if c["cmd"] == "navigate"] == ["front_desk", "welcome_origin"]
        texts = [c["text"] for c in backend.commands if c["cmd"] == "play_tts"]
        assert len(texts) == 1 and "前台" in texts[0]
    finally:
        svc.shutdown()
        db.close()


def test_nav_transient_poll_errors_survive_two_and_fail_with_cancel_on_third() -> None:
    class _FlakyPollBackend(MockRobotBackend):
        def __init__(self, fail_plan: list[str | None]) -> None:
            super().__init__()
            self._plan = list(fail_plan)
            self.poll_calls = 0

        def pnc_state(self, task_id: int) -> dict[str, Any]:
            self.poll_calls += 1
            if self._plan:
                err_code = self._plan.pop(0)
                if err_code is not None:
                    raise RobotBackendError(err_code, f"injected {err_code}")
            return super().pnc_state(task_id)

    # Case A: 2 consecutive BRIDGE_TIMEOUT errors + POLL_RATE_LIMITED recover cleanly and succeed.
    flaky_ok = _FlakyPollBackend(["BRIDGE_TIMEOUT", "BRIDGE_UNAVAILABLE", "POLL_RATE_LIMITED", None])
    svc_a, _, state_a, db_a = _make_env(
        backend=flaky_ok,
        nav_poll_interval_sec=0.01,
        nav_poll_max_consecutive_errors=3,
        auto_return_origin=False,
    )
    try:
        nav = svc_a.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        flaky_ok.complete_nav(nav["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state_a.get_active_task() is None, timeout=1.0)
        assert not any(c["cmd"] == "cancel_nav" for c in flaky_ok.commands)
        assert any(e["name"] == "arrived" for e in db_a.list_events(limit=20))
    finally:
        svc_a.shutdown()
        db_a.close()

    # Case B: 3 consecutive BRIDGE_TIMEOUT errors trigger POLL_FAILED + mandatory runaway cancel_nav.
    flaky_fail = _FlakyPollBackend(["BRIDGE_TIMEOUT", "BRIDGE_TIMEOUT", "BRIDGE_TIMEOUT"])
    svc_b, _, state_b, db_b = _make_env(
        backend=flaky_fail,
        nav_poll_interval_sec=0.01,
        nav_poll_max_consecutive_errors=3,
        auto_return_origin=False,
    )
    try:
        nav = svc_b.goto_poi("elevator", lang="en")
        assert nav["ok"] is True
        task_id = nav["task_id"]
        assert _wait_until(lambda: state_b.get_active_task() is None, timeout=1.0)
        assert flaky_fail.poll_calls == 3
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == task_id for c in flaky_fail.commands)
        events = db_b.list_events(limit=20)
        assert any(e["category"] == "nav" and e["name"] == "ended" and e["payload"]["status"] == "POLL_FAILED" for e in events)
    finally:
        svc_b.shutdown()
        db_b.close()


def test_nav_stall_warn_with_cooldown_then_abort_alert_and_cancel() -> None:
    svc, backend, state, db = _make_env(
        nav_poll_interval_sec=0.015,
        nav_leg_timeout_sec=5.0,
        nav_stall_enabled=True,
        nav_stall_warn_sec=0.05,
        nav_stall_warn_cooldown_sec=0.08,
        nav_stall_abort_sec=0.18,
        nav_stall_move_eps_m=0.10,
        auto_return_origin=False,
    )
    try:
        # Robot stays frozen at (1.0, 2.0) -> should warn politely, repeat after cooldown, then abort.
        backend.mock_telemetry["pose"] = {"x": 1.0, "y": 2.0, "yaw": 0.0, "floor": "1F"}
        nav = svc.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        task_id = nav["task_id"]

        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.5)
        assert svc.is_navigating() is False

        tts_texts = [c["text"] for c in backend.commands if c["cmd"] == "play_tts"]
        warn_hits = [t for t in tts_texts if t == STALL_WARN_PROMPTS["zh"]]
        abort_hits = [t for t in tts_texts if t == STALL_ABORT_PROMPTS["zh"]]
        assert len(warn_hits) >= 1
        assert len(abort_hits) == 1

        # Mandatory cancel_nav, WARN alert NAV_STALLED, and nav/stalled event
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == task_id for c in backend.commands)
        alerts = db.list_alerts(only_open=True)
        assert any(a["level"] == "WARN" and a["code"] == "NAV_STALLED" for a in alerts)
        events = db.list_events(limit=30)
        assert any(e["category"] == "nav" and e["name"] == "stall_warn" for e in events)
        assert any(e["category"] == "nav" and e["name"] == "stalled" for e in events)
    finally:
        svc.shutdown()
        db.close()


def test_nav_stall_timer_resets_when_robot_makes_progress() -> None:
    class _MovingPoseBackend(MockRobotBackend):
        def telemetry(self) -> dict[str, Any]:
            with self._lock:
                self.mock_telemetry["pose"]["x"] += 0.25
            return super().telemetry()

    backend = _MovingPoseBackend(auto_complete_nav_sec=0.12)
    svc, _, state, db = _make_env(
        backend=backend,
        nav_poll_interval_sec=0.015,
        nav_stall_enabled=True,
        nav_stall_warn_sec=0.05,
        nav_stall_abort_sec=0.10,
        nav_stall_move_eps_m=0.10,
        auto_return_origin=False,
    )
    try:
        nav = svc.goto_poi("restroom", lang="en")
        assert nav["ok"] is True
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.5)
        assert not any(c["cmd"] == "cancel_nav" for c in backend.commands)
        assert not any(a["code"] == "NAV_STALLED" for a in db.list_alerts(only_open=True))
        assert any(e["name"] == "arrived" for e in db.list_events(limit=20))
    finally:
        svc.shutdown()
        db.close()


def test_arrival_waits_for_tts_completion_before_dwell_and_is_cancellable() -> None:
    class _AsyncTtsBackend(MockRobotBackend):
        def __init__(self) -> None:
            super().__init__()
            self.tts_state = "PLAYING"
            self.tts_polls = 0
            self.tts_finished_at: float | None = None

        def play_tts(self, text: str, lang: str = "zh", *, is_interrupted: bool = False) -> dict[str, Any]:
            res = super().play_tts(text, lang=lang, is_interrupted=is_interrupted)
            res["status"] = "STARTED"  # Mimic real HDU bridge async TTS playback
            return res

        def aimdk_tts_status(self, trace_id: str) -> dict[str, Any]:
            self.tts_polls += 1
            if self.tts_polls >= 3 and self.tts_state == "PLAYING":
                self.tts_state = "FINISHED"
                self.tts_finished_at = time.monotonic()
            return {"ok": True, "trace_id": trace_id, "tts_status": self.tts_state, "status": self.tts_state}

    # Case A: Arrival waits for TTS to finish BEFORE entering DWELLING and returning to origin.
    be_a = _AsyncTtsBackend()
    svc_a, _, state_a, db_a = _make_env(
        backend=be_a,
        nav_poll_interval_sec=0.01,
        arrival_tts_poll_interval_sec=0.02,
        arrival_tts_wait_max_sec=2.0,
        return_dwell_sec=0.04,
        auto_return_origin=True,
    )
    try:
        dwell_seen_at: float | None = None
        nav = svc_a.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        be_a.complete_nav(nav["task_id"], "SUCCEEDED")

        def _watch_dwell() -> bool:
            nonlocal dwell_seen_at
            cur = state_a.get_active_task()
            if cur and cur.get("phase") == "DWELLING" and dwell_seen_at is None:
                dwell_seen_at = time.monotonic()
            return any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in be_a.commands)

        assert _wait_until(_watch_dwell, timeout=2.0)
        assert be_a.tts_polls >= 3
        assert be_a.tts_finished_at is not None
        if dwell_seen_at is not None:
            assert dwell_seen_at >= be_a.tts_finished_at - 0.01

        ret = next(c for c in be_a.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin")
        be_a.complete_nav(ret["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state_a.get_active_task() is None, timeout=1.0)
    finally:
        svc_a.shutdown()
        db_a.close()

    # Case B: Cancelling during long arrival TTS wait exits immediately (no blocking until timeout).
    class _StuckTtsBackend(MockRobotBackend):
        def play_tts(self, text: str, lang: str = "zh", *, is_interrupted: bool = False) -> dict[str, Any]:
            res = super().play_tts(text, lang=lang, is_interrupted=is_interrupted)
            res["status"] = "STARTED"
            return res

        def aimdk_tts_status(self, trace_id: str) -> dict[str, Any]:
            return {"ok": True, "trace_id": trace_id, "tts_status": "PLAYING", "status": "PLAYING"}

    be_b = _StuckTtsBackend()
    svc_b, _, state_b, db_b = _make_env(
        backend=be_b,
        nav_poll_interval_sec=0.01,
        arrival_tts_poll_interval_sec=0.02,
        arrival_tts_wait_max_sec=10.0,
        return_dwell_sec=3.0,
        auto_return_origin=True,
    )
    try:
        nav = svc_b.goto_poi("restroom", lang="ja")
        be_b.complete_nav(nav["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: (state_b.get_active_task() or {}).get("phase") == "SPEAKING_ARRIVAL",
            timeout=1.0,
        )
        t0 = time.monotonic()
        res = svc_b.cancel_nav(return_origin=False)
        if res.get("error") == "GUEST_STOPPING":
            res = svc_b.stop_feedback(res["stop_id"]).result(timeout=0.5)
        elapsed = time.monotonic() - t0
        assert res["ok"] is True and res["was_idle"] is False and res["returning_origin"] is False
        assert elapsed < 0.5
        assert state_b.get_active_task() is None
        assert not any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in be_b.commands)
    finally:
        svc_b.shutdown()
        db_b.close()


def test_idle_cancel_nav_does_not_move_to_origin_and_marks_was_idle() -> None:
    svc, backend, state, db = _make_env(nav_poll_interval_sec=0.01)
    try:
        # Robot is completely idle -> cancel_nav must NOT navigate to welcome_origin!
        res = svc.cancel_nav(return_origin=True, lang="zh")
        assert res == {
            "ok": True,
            "was_idle": True,
            "cancelled_task_id": None,
            "returning_origin": False,
            "detail": "",
        }
        assert not any(c["cmd"] == "navigate" for c in backend.commands)
        assert state.get_active_task() is None

        # Active nav -> cancel_nav returns was_idle=False and honors return_origin=True.
        nav = svc.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        res2 = svc.cancel_nav(return_origin=True, lang="zh")
        assert res2["ok"] is True
        assert res2["was_idle"] is False
        assert res2["cancelled_task_id"] == nav["task_id"]
        assert res2["returning_origin"] is True
        assert any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in backend.commands)

        # Clean up return leg
        res3 = svc.cancel_nav(return_origin=False)
        assert res3["ok"] is True and res3["was_idle"] is False
    finally:
        svc.shutdown()
        db.close()


def test_cancel_nav_backend_failure_records_alert_and_returns_ok_false() -> None:
    class _FailCancelBackend(MockRobotBackend):
        def cancel_nav(self, task_id: Any) -> dict[str, Any]:
            raise RobotBackendError("BRIDGE_TIMEOUT", "cancel timed out")

    be = _FailCancelBackend()
    svc, _, state, db = _make_env(backend=be, nav_poll_interval_sec=0.02)
    try:
        nav = svc.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        res = svc.cancel_nav(return_origin=True)
        assert res["ok"] is False
        assert res["was_idle"] is False
        assert res["returning_origin"] is False
        assert "cancel timed out" in res["detail"]
        assert state.motion_paused and state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
        assert state.get_active_task()["ending_route"] is True
        assert not svc.goto_poi("front_desk")["ok"]
        assert any(a["code"] == "NAV_CANCEL_FAILED" for a in db.list_alerts(only_open=True))
    finally:
        svc.shutdown()
        db.close()


def test_cross_module_hooks_is_navigating_and_set_tts_observer() -> None:
    svc, backend, state, db = _make_env(
        nav_poll_interval_sec=0.01,
        return_dwell_sec=0.08,
        auto_return_origin=True,
    )
    try:
        # Verify MockRobotBackend.aimdk_tts_status contract
        st = backend.aimdk_tts_status("trace-abc")
        assert st["ok"] is True and st["trace_id"] == "trace-abc" and st["status"] == "FINISHED"

        # 1. set_tts_observer fires right before AimDK TTS (and survives observer exceptions safely)
        observed: list[tuple[str, str]] = []
        svc.set_tts_observer(lambda text, lang: observed.append((text, lang)))
        tts_res = svc.play_tts("您好，欢迎光临", lang="zh")
        assert tts_res["ok"] is True
        assert observed == [("您好，欢迎光临", "zh")]

        svc.set_tts_observer(lambda _t, _l: (_ for _ in ()).throw(RuntimeError("observer boom")))
        assert svc.play_tts("安全降级测试", lang="en")["ok"] is True

        svc.set_tts_observer(None)

        # 2. is_navigating() tracks NAVIGATING -> False during DWELLING -> True on RETURNING_ORIGIN -> False on IDLE
        assert svc.is_navigating() is False
        nav = svc.goto_poi("elevator", lang="en")
        assert nav["ok"] is True
        assert svc.is_navigating() is True

        backend.complete_nav(nav["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: (state.get_active_task() or {}).get("phase") == "DWELLING",
            timeout=1.0,
        )
        assert svc.is_navigating() is False

        assert _wait_until(
            lambda: (state.get_active_task() or {}).get("phase") == "RETURNING_ORIGIN",
            timeout=1.5,
        )
        assert svc.is_navigating() is True

        ret = next(c for c in backend.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin")
        backend.complete_nav(ret["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.0)
        assert svc.is_navigating() is False
    finally:
        svc.shutdown()
        db.close()
