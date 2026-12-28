"""Wave 7 tests: M3 multi-point lobby tour, safety gates, preemption, HTTP endpoint, and analytics."""

from __future__ import annotations

from pathlib import Path
import shutil
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from hotel_bot.analytics import classify_demand_category
from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.robot.service import (
    ARRIVAL_GESTURE_BY_POI,
    ARRIVAL_PROMPTS,
    DEFAULT_LOBBY_TOUR_POIS,
    RobotService,
    tour_safety_apology_text,
)
from hotel_bot.state import AppState, TaskPriority
from hotel_bot.web.app import create_app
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


def _wait_until(pred, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def _copy_config(dst: Path) -> None:
    (dst / "config").mkdir(parents=True, exist_ok=True)
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, dst / "config" / name)


def test_lobby_tour_constants_and_validation_and_deduplication() -> None:
    assert DEFAULT_LOBBY_TOUR_POIS == ("front_desk", "self_checkin", "ballroom", "elevator", "restroom")
    assert set(ARRIVAL_PROMPTS["welcome_origin"]) == {"zh", "en", "ja", "ko"}

    svc, be, state, db = _make_env(nav_poll_interval_sec=0.01, auto_return_origin=False)
    try:
        bad_empty = svc.start_lobby_tour([])
        assert bad_empty["ok"] is False and bad_empty["error"] == "INVALID_TOUR"

        bad_unknown = svc.start_lobby_tour(["front_desk", "no_such_poi"])
        assert bad_unknown["ok"] is False and bad_unknown["error"] == "UNKNOWN_POI"

        bad_ops = svc.start_lobby_tour(["front_desk", "charging_station"])
        assert bad_ops["ok"] is False and bad_ops["error"] == "OPS_ONLY_POI"

        # Colocated stops ["front_desk", "luggage"] collapse to single goto_poi("front_desk").
        single_coloc = svc.start_lobby_tour(["front_desk", "luggage"], lang="zh")
        assert single_coloc["ok"] is True
        assert single_coloc.get("mode") is None  # delegated to goto_poi
        assert single_coloc["poi_id"] == "front_desk"
        be.complete_nav(single_coloc["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.0)

        # Consecutive colocated stops in a longer tour collapse cleanly:
        # ["front_desk", "luggage", "restroom"] -> ["front_desk", "restroom"]
        two_stop = svc.start_lobby_tour(["front_desk", "luggage", "restroom"], lang="en")
        assert two_stop["ok"] is True
        assert two_stop["mode"] == "tour"
        assert two_stop["poi_ids"] == ["front_desk", "restroom"]
        svc.cancel_nav(return_origin=False)
    finally:
        svc.shutdown()
        db.close()


def test_lobby_tour_executes_multi_stops_gestures_and_auto_return_with_pause() -> None:
    svc, be, state, db = _make_env(
        nav_poll_interval_sec=0.01,
        tour_stop_dwell_sec=0.02,
        return_dwell_sec=0.02,
        return_chat_idle_sec=0.12,
        return_chat_farewell_sec=0.04,
        auto_return_origin=True,
    )
    try:
        res = svc.start_lobby_tour(["front_desk", "self_checkin", "ballroom"], lang="en")
        assert res["ok"] is True
        assert res["mode"] == "tour"
        assert res["poi_ids"] == ["front_desk", "self_checkin", "ballroom"]
        assert svc.navigation_mode() == "outbound"

        # Leg 0 -> front_desk
        be.complete_nav(res["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: sum(1 for c in be.commands if c["cmd"] == "navigate") == 2,
            timeout=1.5,
        )
        nav2 = [c for c in be.commands if c["cmd"] == "navigate"][1]
        assert nav2["poi_id"] == "self_checkin"

        # Leg 1 -> self_checkin
        be.complete_nav(nav2["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: sum(1 for c in be.commands if c["cmd"] == "navigate") == 3,
            timeout=1.5,
        )
        nav3 = [c for c in be.commands if c["cmd"] == "navigate"][2]
        assert nav3["poi_id"] == "ballroom"

        # Leg 2 -> ballroom -> tour_completed -> auto-return to welcome_origin
        be.complete_nav(nav3["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: sum(1 for c in be.commands if c["cmd"] == "navigate") == 4
            and svc.navigation_mode() == "returning",
            timeout=1.5,
        )
        ret_leg = [c for c in be.commands if c["cmd"] == "navigate"][3]
        assert ret_leg["poi_id"] == "welcome_origin"
        assert svc.navigation_mode() == "returning"

        # Wave 6 pause_return_for_chat works during tour final auto-return!
        paused = svc.pause_return_for_chat("guest_question")
        assert paused["ok"] is True and paused["paused"] is True
        assert svc.navigation_mode() == "return_paused"
        svc.note_chat_activity(is_farewell=True)
        assert _wait_until(lambda: svc.navigation_mode() == "returning", timeout=1.0)
        ret_resumed = [c for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin"][-1]
        be.complete_nav(ret_resumed["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.5)

        # Verify arrival TTS, 0.5m .mcap gestures, and events
        mcap_paths = [c["path"] for c in be.commands if c["cmd"] == "play_mcap"]
        assert mcap_paths == [
            ARRIVAL_GESTURE_BY_POI["front_desk"],
            ARRIVAL_GESTURE_BY_POI["self_checkin"],
            ARRIVAL_GESTURE_BY_POI["ballroom"],
        ]
        tts_texts = [c["text"] for c in be.commands if c["cmd"] == "play_tts"]
        assert ARRIVAL_PROMPTS["front_desk"]["en"] in tts_texts
        assert ARRIVAL_PROMPTS["self_checkin"]["en"] in tts_texts
        assert ARRIVAL_PROMPTS["ballroom"]["en"] in tts_texts

        events = db.list_events(limit=60)
        assert sum(1 for e in events if e["category"] == "nav" and e["name"] == "tour_stop_arrived") == 3
        assert any(
            e["category"] == "nav"
            and e["name"] == "tour_completed"
            and e["payload"]["poi_ids"] == ["front_desk", "self_checkin", "ballroom"]
            for e in events
        )
        assert any(e["category"] == "nav" and e["name"] == "returned_origin" for e in events)
    finally:
        svc.shutdown()
        db.close()


def test_outbound_tour_with_welcome_origin_stop_never_reports_returning() -> None:
    svc, be, state, db = _make_env(
        nav_poll_interval_sec=0.01,
        tour_stop_dwell_sec=0.02,
        return_dwell_sec=0.02,
        auto_return_origin=True,
    )
    try:
        res = svc.start_lobby_tour(["welcome_origin", "front_desk"], lang="zh")
        assert res["ok"] is True
        assert svc.navigation_mode() == "outbound"

        # pause_return_for_chat MUST NOT fire on outbound stop targeting welcome_origin!
        no_pause = svc.pause_return_for_chat("should_not_pause")
        assert no_pause == {"ok": False, "paused": False, "reason": "not_returning"}
        assert svc.navigation_mode() == "outbound"

        be.complete_nav(res["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: sum(1 for c in be.commands if c["cmd"] == "navigate") == 2,
            timeout=1.5,
        )
        leg2 = [c for c in be.commands if c["cmd"] == "navigate"][1]
        assert leg2["poi_id"] == "front_desk"
        assert svc.navigation_mode() == "outbound"

        be.complete_nav(leg2["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: svc.navigation_mode() == "returning", timeout=1.5)
        ret_leg = [c for c in be.commands if c["cmd"] == "navigate"][2]
        assert ret_leg["poi_id"] == "welcome_origin"
        be.complete_nav(ret_leg["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.5)
    finally:
        svc.shutdown()
        db.close()


def test_mid_tour_safety_denied_emits_apology_alert_and_releases() -> None:
    svc, be, state, db = _make_env(
        nav_poll_interval_sec=0.01,
        tour_stop_dwell_sec=0.05,
        auto_return_origin=False,
    )
    try:
        res = svc.start_lobby_tour(["front_desk", "restroom"], lang="zh")
        assert res["ok"] is True

        # Complete leg 0, then flip charging=True before leg 1 starts.
        be.complete_nav(res["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: (state.get_active_task() or {}).get("phase") == "DWELLING",
            timeout=1.0,
        )
        with be._lock:
            be.mock_telemetry["charging"] = True

        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.5)
        # Leg 1 must NOT be dispatched
        assert sum(1 for c in be.commands if c["cmd"] == "navigate") == 1

        alerts = db.list_alerts(only_open=True)
        assert any(a["code"] == "ROBOT_CHARGING" for a in alerts)
        events = db.list_events(limit=30)
        assert any(
            e["category"] == "safety"
            and e["name"] == "goto_denied"
            and e["payload"]["code"] == "ROBOT_CHARGING"
            for e in events
        )
        expected_apology = tour_safety_apology_text("机器人正在充电，禁止运动", "zh")
        assert any(c["cmd"] == "play_tts" and c["text"] == expected_apology for c in be.commands)

        # Foreign-language tour safety apologies must not leak Chinese exc.message text
        import re
        for foreign in ("en", "ja", "ko"):
            txt = tour_safety_apology_text("机器人正在充电，禁止运动", foreign)
            assert not re.search(r"[\u4e00-\u9fff]", txt) or foreign == "ja"
            assert "机器人" not in txt and "禁止运动" not in txt
    finally:
        svc.shutdown()
        db.close()


@pytest.mark.parametrize("during_dwell", [False, True])
def test_pause_mid_tour_continues_unvisited_stops_and_returns_once(during_dwell):
    svc, be, state, db = _make_env(nav_poll_interval_sec=0.005, tour_stop_dwell_sec=0.12 if during_dwell else 0.01,
                                   return_dwell_sec=0.01, auto_return_origin=False)
    stops = ["front_desk", "restroom", "ballroom"]
    try:
        initial = svc.start_lobby_tour(stops, lang="en", auto_return=True)
        be.complete_nav(initial["task_id"])
        if during_dwell:
            assert _wait_until(lambda: svc.navigation_mode() == "dwelling")
        else:
            assert _wait_until(lambda: (state.get_active_task() or {}).get("tour_index") == 1
                               and svc.navigation_mode() == "outbound" and len(be.nav_states) == 2)
        hold = svc.pause_nav()
        assert hold["paused"] and hold["poi_id"] == stops[1]
        assert state.get_active_task()["tour_index"] == 1
        assert state.get_active_task()["tour_stops"] == stops
        assert not svc.goto_poi("elevator")["ok"]
        second = svc.resume_nav(hold["hold_id"])
        assert second["poi_id"] == "restroom" and second["owner_id"] == initial["owner_id"]
        be.complete_nav(second["task_id"])
        assert _wait_until(lambda: (state.get_active_task() or {}).get("tour_index") == 2
                           and (state.get_active_task() or {}).get("task_id") is not None)
        be.complete_nav(state.get_active_task()["task_id"])
        assert _wait_until(lambda: (state.get_active_task() or {}).get("phase") == "RETURNING_ORIGIN")
        ret = svc.pause_nav()
        assert ret["paused"] and ret["poi_id"] == "welcome_origin"
        resumed = svc.resume_nav(ret["hold_id"])
        assert resumed["phase"] == "RETURNING_ORIGIN"
        be.complete_nav(resumed["task_id"])
        assert _wait_until(lambda: state.get_active_task() is None)
        expected = ["front_desk"] + ["restroom"] * (1 if during_dwell else 2) + ["ballroom", "welcome_origin", "welcome_origin"]
        assert [c["poi_id"] for c in be.commands if c["cmd"] == "navigate"] == expected
        events = db.list_events(limit=100)
        assert sorted(e["payload"]["tour_index"] for e in events if e["name"] == "tour_stop_arrived") == [0, 1, 2]
        assert sum(e["name"] == "tour_completed" for e in events) == 1
        assert sum(e["name"] == "returned_origin" for e in events) == 1
    finally:
        svc.shutdown()
        db.close()


def test_tour_stop_during_arrival_waits_for_action_and_resumes_at_next_station(monkeypatch):
    svc, be, state, db = _make_env(nav_poll_interval_sec=0.005, auto_return_origin=False)
    entered, finish = threading.Event(), threading.Event()
    play = be.play_mcap

    def blocked(*args, **kwargs):
        result = play(*args, **kwargs)
        entered.set()
        finish.wait(3)
        return result

    monkeypatch.setattr(be, "play_mcap", blocked)
    try:
        first = svc.start_lobby_tour(["front_desk", "restroom"])
        be.complete_nav(first["task_id"])
        assert entered.wait(1)
        hold = svc.pause_nav(owner_id=first["owner_id"])
        assert hold["error"] == "GUEST_STOPPING"
        assert not svc.resume_nav(hold["hold_id"])["ok"]
        assert len(be.nav_states) == 1
        finish.set()
        assert _wait_until(lambda: (state.get_active_task() or {}).get("phase") == "WAITING_GUEST")
        wait = state.get_active_task()
        assert wait["tour_index"] == 1 and wait["poi_id"] == "restroom"
        second = svc.resume_nav(hold["hold_id"])
        assert second["ok"] and second["poi_id"] == "restroom"
        assert [c["poi_id"] for c in be.commands if c["cmd"] == "navigate"] == ["front_desk", "restroom"]
    finally:
        finish.set()
        svc.shutdown()
        db.close()


@pytest.mark.parametrize("action", ["hold", "cancel", "global", "resume_then_hold"])
def test_stop_before_navigate_receipt_never_resurrects_initial_or_resumed_leg(action):
    entered, finish = threading.Event(), threading.Event()

    class Delayed(MockRobotBackend):
        delay = False

        def navigate(self, poi_id, goal=None):
            res = super().navigate(poi_id, goal)
            if self.delay:
                entered.set()
                finish.wait(2)
            return res

    svc, be, state, db = _make_env(backend=Delayed(), nav_poll_interval_sec=0.005)
    try:
        if action == "resume_then_hold":
            svc.goto_poi("restroom")
            token = svc.pause_nav()["hold_id"]
            command = lambda: svc.resume_nav(token)
        else:
            command = lambda: svc.goto_poi("restroom")
        be.delay = True
        results = []
        t = threading.Thread(target=lambda: results.append(command()), daemon=True)
        t.start()
        assert entered.wait(1)
        if action in ("hold", "resume_then_hold"):
            pending = svc.pause_nav()
            assert pending["error"] == "GUEST_STOPPING"
            assert not svc.resume_nav(pending["hold_id"])["ok"]
        elif action == "cancel":
            assert not svc.cancel_nav(return_origin=True)["returning_origin"]
        else:
            state.set_motion_paused(True)
            state.set_motion_paused(False)
        assert not svc.goto_poi("front_desk")["ok"]
        finish.set()
        t.join(2)
        assert not t.is_alive() and not results[0]["ok"]
        assert all(s == "CANCELLED" for s in be.nav_states.values())
        assert not any(c["cmd"] in ("play_tts", "play_mcap") for c in be.commands)
        if action in ("hold", "resume_then_hold"):
            assert svc.navigation_mode() == "waiting_guest"
            assert svc.resume_nav(pending["hold_id"])["ok"]
        else:
            assert state.get_active_task() is None
    finally:
        finish.set()
        svc.shutdown()
        db.close()


def test_two_resumes_and_a_new_stop_during_safety_check_do_not_start_motion():
    svc, be, state, db = _make_env(nav_poll_interval_sec=0.01)
    entered, finish = threading.Event(), threading.Event()
    try:
        svc.goto_poi("restroom")
        token = svc.pause_nav(reason="dashboard")["hold_id"]
        fresh = be.fresh_telemetry

        def delayed():
            entered.set()
            finish.wait(2)
            return fresh()

        be.fresh_telemetry = delayed
        replies = []
        t = threading.Thread(target=lambda: replies.append(svc.resume_nav(token)), daemon=True)
        t.start()
        assert entered.wait(1)
        assert not svc.resume_nav(token)["ok"]
        be.fresh_telemetry = fresh
        veto = svc.pause_nav(session_id="guest")
        assert veto["paused"]
        finish.set()
        t.join(2)
        assert not replies[0]["ok"] and len(be.nav_states) == 1
        assert state.get_active_task()["phase"] == "WAITING_GUEST"
        assert state.get_active_task()["pause_reason"] == "dashboard"
        assert not svc.resume_nav(veto["hold_id"], session_id="guest")["ok"]
        assert len(be.nav_states) == 1
    finally:
        finish.set()
        svc.shutdown()
        db.close()


def test_mid_transition_preemption_cancels_runaway_and_priority_rules() -> None:
    # 1. Preemption while leg 1 navigate() is in-flight cancels runaway new_tid.
    class _SlowLegTwoBackend(MockRobotBackend):
        def __init__(self) -> None:
            super().__init__()
            self.leg2_entered = threading.Event()
            self.leg2_release = threading.Event()

        def navigate(self, poi_id: str, goal: dict[str, Any] | None = None) -> dict[str, Any]:
            res = super().navigate(poi_id, goal)
            if poi_id == "restroom":
                self.leg2_entered.set()
                self.leg2_release.wait(timeout=1.5)
            return res

    be = _SlowLegTwoBackend()
    svc, _, state, db = _make_env(
        backend=be,
        nav_poll_interval_sec=0.01,
        tour_stop_dwell_sec=0.01,
        auto_return_origin=False,
    )
    try:
        res = svc.start_lobby_tour(["front_desk", "restroom"], lang="zh")
        assert res["ok"] is True
        be.complete_nav(res["task_id"], "SUCCEEDED")
        assert be.leg2_entered.wait(timeout=1.5)

        # Cancel while leg 1 navigate() is mid-flight, then allow navigate() to return
        pending = svc.cancel_nav(return_origin=False)
        assert pending["error"] == "GUEST_STOPPING"
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
        be.leg2_release.set()

        restroom_nav = next(c for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "restroom")
        assert _wait_until(
            lambda: any(c["cmd"] == "cancel_nav" and c["task_id"] == restroom_nav["task_id"] for c in be.commands),
            timeout=1.5,
        )
        assert svc.stop_feedback(pending["stop_id"]).result(timeout=1.5)["ok"]
        assert state.get_active_task() is None and not state.motion_paused
    finally:
        svc.shutdown()
        db.close()

    # 2. Tour yields from DWELLING to new tour/goto, and is blocked by P3 checkin.
    svc2, be2, state2, db2 = _make_env(nav_poll_interval_sec=0.01, return_dwell_sec=5.0, auto_return_origin=True)
    wf = WorkflowManager(db2, svc2, state2, mock_max_step_sec=0.5)
    try:
        g1 = svc2.goto_poi("front_desk", lang="zh")
        be2.complete_nav(g1["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: svc2.navigation_mode() == "dwelling", timeout=1.0)

        # Yield from DWELLING to start_lobby_tour
        t1 = svc2.start_lobby_tour(["self_checkin", "ballroom"], lang="zh")
        assert t1["ok"] is True and t1["mode"] == "tour"
        svc2.cancel_nav(return_origin=False)

        # P3 Checkin blocks P4 start_lobby_tour
        chk = wf.start_checkin("陈先生", "zh")
        assert chk["ok"] is True
        blocked = svc2.start_lobby_tour(["front_desk", "restroom"], priority=TaskPriority.NAV)
        assert blocked["ok"] is False and blocked["error"] == "TASK_BUSY"
    finally:
        wf.shutdown()
        svc2.shutdown()
        db2.close()


def test_tour_http_endpoint_and_analytics_classification(tmp_path: Path) -> None:
    assert classify_demand_category(intent="guide_tour") == "大堂带路"
    assert classify_demand_category(intent="start_lobby_tour") == "大堂带路"
    assert classify_demand_category(tool_calls=[{"name": "guide_tour", "arguments": {}}]) == "大堂带路"
    assert classify_demand_category(tool_calls=[{"name": "start_lobby_tour", "arguments": {}}]) == "大堂带路"

    _copy_config(tmp_path)
    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False, mock_auto_complete_nav_sec=None)

    with TestClient(app) as client:
        assert client.post("/api/robot/tour", json={"poi_ids": []}).status_code == 422
        assert (
            client.post(
                "/api/robot/tour",
                json={"poi_ids": ["front_desk", "self_checkin", "ballroom", "elevator", "restroom", "luggage", "restaurant"]},
            ).status_code
            == 422
        )

        resp = client.post(
            "/api/robot/tour",
            json={"poi_ids": ["front_desk", "self_checkin"], "lang": "zh",
                  "motion_revision": client.get("/api/state").json()["motion_revision"]},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is True
        assert body["mode"] == "tour"
        assert body["poi_ids"] == ["front_desk", "self_checkin"]

        client.post("/api/robot/cancel", json={"return_origin": False})
