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


def test_dashboard_dining_uses_the_voice_catalog_and_only_the_corridor_stop(navigation_client):
    client, robot = navigation_client
    catalog = client.get("/api/catalog").json()
    assert len(catalog["pois"]) == 11
    venues = catalog["dining"]
    assert len(venues) == 18
    assert {v["key"]: v["floor"] for v in venues if v["number"] is None} == {
        "restaurant": 13, "yunhe": 12, "hexiaoguan": 12, "lobby_bar": 1, "yunding": 13, "chinese_private": 12,
    }
    assert {v["number"]: v["floor"] for v in venues if v["number"]} == {
        **dict.fromkeys([1, 2, 3, 5, 6, 7, 8, 9, 10, 11], 12), 12: 13, 13: 13,
    }
    for v in venues:
        assert set(v) == {"key", "name", "floor", "number"}
        body = {"dining_id": v["key"], "motion_revision": client.get("/api/state").json()["motion_revision"]}
        result = client.post("/api/robot/goto-dining", json=body).json()
        assert result["ok"] and result["target_poi"] == "elevator"
        assert client.post("/api/robot/goto-dining", json=body).json()["error"] == "NAV_CHANGED"
        task = client.get("/api/state").json()["active_task"]
        assert task["target_poi"] == "elevator"
        if v["key"] == "restaurant":
            assert task["poi_id"] == "restaurant" and not task.get("dining_id")
        else:
            assert task["poi_id"] == "elevator"
            assert (task["dining_id"], task["dining_name"], task["dining_floor"]) == (v["key"], v["name"], v["floor"])
        assert client.post("/api/robot/cancel", json={"owner_id": task["owner_id"], "return_origin": False}).json()["ok"]
    assert [c["poi_id"] for c in robot.backend.commands if c["cmd"] == "navigate"] == ["elevator"] * len(venues)


def test_dashboard_dining_rejects_unknown_unavailable_and_unsafe_routes(navigation_client):
    client, robot = navigation_client

    def send(key, **extra):
        return client.post("/api/robot/goto-dining", json={
            "dining_id": key, "motion_revision": client.get("/api/state").json()["motion_revision"], **extra,
        })

    for key in ("vip_4", "elevator", "front_desk", "包厢"):
        assert send(key).json()["error"] == "INVALID_DINING_ROUTE"
    for key in ("", None, 12):
        assert send(key).status_code == 422
    assert send("yunhe", poi_id="front_desk").status_code == 422
    assert send("vip_12", floor=12).status_code == 422
    assert client.post("/api/robot/goto-dining", json={"dining_id": "yunhe"}).json()["error"] == "NAV_CHANGED"
    telemetry = robot.backend.mock_telemetry
    for patch, error in [({"charging": True}, "ROBOT_CHARGING"), ({"estop": True}, "ESTOP_ACTIVE"),
                         ({"pose": {"floor": "2F"}}, "NON_1F_FLOOR")]:
        original = telemetry.copy()
        telemetry.update(patch)
        assert send("lobby_bar").json()["error"] == error
        telemetry.update(original)
    entrance = next(p for p in robot.state.pois if p["poi_id"] == "elevator")
    entrance["floor"] = "2F"
    assert not client.get("/api/catalog").json()["dining"]
    assert send("restaurant").json()["error"] == "INVALID_DINING_ROUTE"
    robot.state.set_motion_paused(True, "暂停移动")
    assert send("yunhe").json()["error"] == "MOTION_PAUSED"
    assert not robot.backend.nav_states and not robot.state.get_active_task()


@pytest.mark.parametrize("key,expected", [
    ("vip_12", ("由拳包厢", "十三楼")), ("lobby_bar", ("曜大堂吧", "左手边")), ("restaurant", ("嘉咖啡", "十三楼")),
])
def test_dashboard_dining_keeps_the_arrival_prompt_after_pause(navigation_client, key, expected):
    client, robot = navigation_client

    def command(endpoint, **fields):
        return client.post("/api/robot/" + endpoint, json={
            **fields, "motion_revision": client.get("/api/state").json()["motion_revision"],
        }).json()

    nav = command("goto-dining", dining_id=key)
    assert nav["ok"]
    held = client.post("/api/robot/nav/pause", json={"owner_id": nav["owner_id"]}).json()
    assert held["ok"] and command("goto-dining", dining_id="yunhe")["error"] == "TASK_BUSY"
    resume = command("nav/resume", hold_id=held["hold_id"])
    assert resume["ok"] and resume["target_poi"] == "elevator"
    robot.backend.complete_nav(resume["task_id"])
    deadline = time.monotonic() + 3
    while robot.navigation_mode() != "dwelling":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    spoken, = [c["text"] for c in robot.backend.commands if c["cmd"] == "play_tts"]
    assert all(word in spoken for word in expected)
    if key == "lobby_bar":
        assert "乘梯" not in spoken and "右转" not in spoken
    assert [c["action_id"] for c in robot.backend.commands if c["cmd"] == "play_mcap"] == ["point_front"]
    assert command("goto-dining", dining_id="yunhe")["error"] == "TASK_BUSY"
    assert len(robot.backend.nav_states) == 2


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
        assert len(ov["rooms"]) == 225 and len(ov["forecast"]) == 13
        bad_b = client.post("/api/pms/bookings", json={"booking_ref": "B_BAD", "guest_label": "陈先生", "room_no": "2301"})
        assert bad_b.status_code == 400 and "ROOM_NOT_FOUND" in bad_b.text

        b = client.post("/api/pms/bookings", json={"booking_ref": "B001", "guest_label": "陈先生", "room_no": "1410"})
        assert b.status_code == 200 and b.json()["ok"] is True

        dup_b = client.post("/api/pms/bookings", json={"booking_ref": "B001", "guest_label": "陈先生", "room_no": "1502"})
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
