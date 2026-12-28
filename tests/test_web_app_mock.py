"""End-to-end FastAPI TestClient smoke tests for Hotel Bot V2 (--mock)."""

from __future__ import annotations

from pathlib import Path
import shutil
import threading
import time

from fastapi.testclient import TestClient
import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.web.app import create_app


@pytest.fixture
def navigation_client(tmp_path):
    (tmp_path / "config").mkdir()
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, tmp_path / "config" / name)
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False), mock=True, enable_voice=False)
    with TestClient(app) as client:
        app.state.robot.backend.auto_complete_nav_sec = None
        yield client, app.state.robot


def test_dashboard_view_is_short_lived_single_use_and_invalidated_by_this_tabs_refresh(navigation_client, monkeypatch):
    client, robot = navigation_client
    page = {"X-Dashboard-Page": "staff-a"}
    first = client.get("/api/state", headers=page)
    assert first.headers["cache-control"] == "no-store"
    old = first.json()["motion_revision"]
    current = client.get("/api/state", headers=page).json()["motion_revision"]
    second = client.get("/api/state", headers={"X-Dashboard-Page": "staff-b"}).json()["motion_revision"]
    assert old != current and current != second

    def depart(view):
        return client.post("/api/robot/goto", json={"poi_id": "front_desk", "motion_revision": view}).json()

    assert depart(old)["error"] == "NAV_CHANGED"
    assert depart(robot.state.motion_revision)["error"] == "NAV_CHANGED"
    assert depart(current)["ok"]
    assert depart(second)["error"] == "NAV_CHANGED"
    assert depart(current)["error"] == "NAV_CHANGED"
    snap = client.get("/api/state", headers=page).json()
    assert not snap["dashboard_motion_pending"]
    assert client.post("/api/robot/cancel", json={
        "owner_id": "stale", "return_origin": True, "motion_revision": snap["motion_revision"],
    }).json()["error"] == "NAV_CHANGED"
    owner = snap["active_task"]["owner_id"]
    assert client.post("/api/robot/cancel", json={"owner_id": owner, "return_origin": False}).json()["ok"]
    assert not depart(snap["motion_revision"])["ok"]
    stale = client.get("/api/state").json()["motion_revision"]
    with monkeypatch.context() as m:
        now = time.monotonic()
        m.setattr("hotel_bot.state.time", type("LaterClock", (), {"monotonic": staticmethod(lambda: now + 21)}))
        assert depart(stale)["error"] == "NAV_CHANGED"
    assert len(robot.backend.nav_states) == 1


def test_dashboard_concurrent_resume_cannot_outrun_stop_or_preflight(navigation_client, monkeypatch):
    client, robot = navigation_client
    nav = robot.goto_poi("front_desk")
    old = robot.pause_nav(reason="dashboard")
    before = client.get("/api/state").json()
    payload = {"motion_revision": before["motion_revision"], "hold_id": old["hold_id"]}
    entered, release = threading.Event(), threading.Event()
    fresh = robot.backend.fresh_telemetry

    def blocked():
        if not entered.is_set():
            entered.set()
            assert release.wait(3)
        return fresh()

    monkeypatch.setattr(robot.backend, "fresh_telemetry", blocked)
    results = []
    thread = threading.Thread(target=lambda: results.append(client.post("/api/robot/nav/resume", json=payload).json()))
    thread.start()
    try:
        assert entered.wait(1)
        pending = client.get("/api/state").json()
        assert pending["dashboard_motion_pending"] and pending["active_task"]["phase"] == "GUEST_RESUMING"
        for version in (payload["motion_revision"], pending["motion_revision"]):
            second = client.post("/api/robot/nav/resume", json={**payload, "motion_revision": version}).json()
            assert second["error"] == "NAV_CHANGED"
        stop = client.post("/api/robot/nav/pause", json={"owner_id": nav["owner_id"], "hold_id": old["hold_id"]}).json()
        assert stop["ok"] and stop["hold_id"] != old["hold_id"]
    finally:
        release.set()
        thread.join(3)
    assert results and not results[0]["ok"]
    after = client.get("/api/state").json()
    assert after["active_task"]["phase"] == "WAITING_GUEST" and not after["dashboard_motion_pending"]
    assert len(robot.backend.nav_states) == 1
    assert not client.post("/api/robot/nav/resume", json={
        "motion_revision": after["motion_revision"], "hold_id": old["hold_id"],
    }).json()["ok"]
    assert client.post("/api/robot/nav/resume", json={
        "motion_revision": client.get("/api/state").json()["motion_revision"], "hold_id": stop["hold_id"],
    }).json()["ok"]
    assert len(robot.backend.nav_states) == 2


def test_dashboard_delayed_unlock_never_clears_a_newer_global_lock(navigation_client, monkeypatch):
    client, robot = navigation_client
    assert robot.trigger_estop()["ok"]
    version = client.get("/api/state").json()["motion_revision"]
    clear = robot.backend.clear_estop

    def late(reason):
        answer = clear(reason)
        robot.state.set_motion_paused(True, "新的安全锁")
        return answer

    monkeypatch.setattr(robot.backend, "clear_estop", late)
    assert not client.post("/api/robot/unlock", json={"motion_revision": version}).json()["ok"]
    assert robot.state.motion_paused and robot.state.motion_pause_reason == "新的安全锁"
    assert not client.post("/api/robot/motion-pause", json={"paused": False, "motion_revision": version}).json()["ok"]
    assert client.post("/api/robot/motion-pause", json={
        "paused": False, "motion_revision": client.get("/api/state").json()["motion_revision"],
    }).json()["ok"]
    assert not robot.state.motion_paused and not robot.backend.nav_states


def test_web_app_mock_end_to_end(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, tmp_path / "config" / name)

    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False)

    with TestClient(app) as client:
        h = client.get("/api/health")
        assert h.status_code == 200
        hdata = h.json()
        assert hdata["status"] == "ok" and hdata["mock"] is True and hdata["robot_online"] is True

        d = client.post("/api/dialogue/test", json={"text": "带我去前台", "session_id": "t1"})
        assert d.status_code == 200
        assert d.json()["channel"] == "fast" and d.json()["intent"] == "guide"

        owner = client.get("/api/state").json()["active_task"]["owner_id"]
        assert not client.post("/api/robot/nav/pause", json={"owner_id": "stale"}).json()["ok"]
        pause = client.post("/api/robot/nav/pause", json={"owner_id": owner}).json()
        assert pause["ok"] and pause["phase"] == "WAITING_GUEST"
        assert client.get("/api/dashboard/summary").json()["robot"]["active_mode"] == "WAITING_GUEST"
        assert not client.post("/api/robot/nav/resume", json={
            "hold_id": "stale", "motion_revision": client.get("/api/state").json()["motion_revision"],
        }).json()["ok"]
        denied = client.post("/api/dialogue/test", json={"text": "继续走", "session_id": "t1"}).json()
        assert denied["tool_results"][0]["error"] == "WAIT_RESTRICTED" and "工作人员" in denied["reply"]
        body = {"hold_id": pause["hold_id"], "motion_revision": client.get("/api/state").json()["motion_revision"]}
        assert client.post("/api/robot/nav/resume", json=body).json()["poi_id"] == "front_desk"
        assert not client.post("/api/robot/nav/resume", json=body).json()["ok"]
        assert client.post("/api/robot/nav/pause", json={"owner_id": owner}).json()["ok"]
        assert client.post("/api/robot/motion-pause", json={"paused": True, "reason": "pytest pause"}).json()["motion_paused"] is True
        assert client.post("/api/robot/goto", json={"poi_id": "elevator"}).json()["error"] == "MOTION_PAUSED"
        assert not client.post("/api/robot/motion-pause", json={"paused": False}).json()["ok"]
        assert client.post("/api/robot/motion-pause", json={
            "paused": False, "motion_revision": client.get("/api/state").json()["motion_revision"],
        }).json()["motion_paused"] is False

        assert client.post("/api/voice/mute", json={"muted": True}).json()["proactive_muted"] is True
        assert client.post("/api/voice/mute", json={"muted": False}).json()["proactive_muted"] is False

        hs = client.get("/api/head-screen/assets").json()
        assert len(hs["assets"]) == 21
        assert client.post("/api/head-screen/play", json={"asset_id": "hotel_expr_happy"}).json()["ok"] is True

        ov = client.get("/api/pms/overview").json()
        assert len(ov["rooms"]) == 30 and len(ov["forecast"]) == 13
        bad_b = client.post("/api/pms/bookings", json={"booking_ref": "B_BAD", "guest_label": "陈先生", "room_no": "1808", "vip": True})
        assert bad_b.status_code == 400 and "ROOM_NOT_FOUND" in bad_b.text

        b = client.post("/api/pms/bookings", json={"booking_ref": "B001", "guest_label": "陈先生", "room_no": "1501", "vip": True})
        assert b.status_code == 200 and b.json()["ok"] is True

        dup_b = client.post("/api/pms/bookings", json={"booking_ref": "B001", "guest_label": "陈先生", "room_no": "1502", "vip": False})
        assert dup_b.status_code == 409 and "DUPLICATE_BOOKING_REF" in dup_b.text

        bad_rm = client.patch("/api/pms/rooms/1501", json={"status": "invalid_state"})
        assert bad_rm.status_code == 400 and "INVALID_ROOM_STATUS" in bad_rm.text

        progs = client.get("/api/programs").json()
        assert len(progs["programs"]) == 4

        chk = client.post("/api/checkin/sessions", json={"guest_label": "李女士", "lang": "zh"}).json()
        assert chk["ok"] is True and chk["session"]["step"] == "welcome_kiosk"

        assert client.post("/api/robot/estop", json={"reason": "test"}).json()["ok"] is True
        assert client.post("/api/robot/goto", json={"poi_id": "front_desk"}).json()["error"] == "MOTION_PAUSED"
        assert not client.post("/api/robot/unlock", json={"reason": "clear"}).json()["ok"]
        assert client.post("/api/robot/unlock", json={
            "reason": "clear", "motion_revision": client.get("/api/state").json()["motion_revision"],
        }).json()["ok"] is True

        fc = client.post("/api/robot/floor-check", json={"role": "guest", "floor": "13F"}).json()
        assert fc["ok"] is False and fc["error"] == "WHITELIST_BLOCKED"

        assert client.get("/api/debug/logs?limit=20").json()["count"] >= 1
        st = client.get("/api/state").json()
        assert len(st["pois"]) == 11
        assert next(p for p in st["pois"] if p["poi_id"] == "niandai")["colocated_with"] == "restroom"
        hall = next(p for p in st["pois"] if p["poi_id"] == "hecheng")
        assert hall["name_zh"] == "禾城会客厅" and hall["floor"] == "1F" and not hall.get("colocated_with")

        # Program schedules API
        sched = client.post(
            "/api/programs/schedules",
            json={"program_id": "prog_lobby_solo_dance", "cron_expr": "0 10 * * *"},
        )
        assert sched.status_code == 200 and sched.json()["ok"] is True
        sid = sched.json()["schedule"]["schedule_id"]
        assert any(s["schedule_id"] == sid for s in client.get("/api/programs/schedules").json()["schedules"])
        assert client.delete(f"/api/programs/schedules/{sid}").status_code == 200

        # WebSocket snapshot & live event delivery
        with client.websocket_connect("/ws") as ws:
            snap_msg = ws.receive_json()
            assert snap_msg["type"] == "snapshot" and len(snap_msg["data"]["pois"]) == 11
            assert hall in snap_msg["data"]["pois"]
            client.post("/api/voice/mute", json={"muted": True})
            ev_msg = ws.receive_json()
            assert ev_msg["type"] == "event" and ev_msg["data"]["name"] == "mute_changed"
            client.post("/api/voice/mute", json={"muted": False})
