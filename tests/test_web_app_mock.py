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


def test_shortcut_status_is_read_only_scoped_and_does_not_report_interrupt_as_stop(navigation_client, monkeypatch):
    from hotel_bot.robot.backend import RobotBackendError

    client, robot = navigation_client
    url = "/api/robot/action/status"
    assert client.get(url, params={"cmd_id": "../action"}).status_code == 422
    assert client.get(url, params={"cmd_id": "a" * 16}).json()["error"] == "ACTION_NOT_FOUND"
    started = client.post("/api/robot/action", json={"gesture_id": "simple_action_dance"}).json()
    assert started["ok"]
    cmd = started["cmd_id"]
    writes = list(robot.backend.commands)

    def read():
        response = client.get(url, params={"cmd_id": cmd})
        assert response.headers["cache-control"] == "no-store"
        return response.json()

    assert read() == {"ok": True, "cmd_id": cmd, "status": "COMPLETED"}
    monkeypatch.setattr(robot.backend, "action_status", lambda key: dict(
        ok=True, cmd_id="different", status="COMPLETED", reply={"session_id": "private"}))
    assert read() == {"ok": False, "error": "ACTION_STATUS_UNAVAILABLE"}
    for code in ("TASK_PENDING", "POLL_RATE_LIMITED", "INTERRUPTED", "STOP_UNCONFIRMED"):
        def unavailable(key, error=code):
            assert key == cmd
            raise RobotBackendError(error)

        monkeypatch.setattr(robot.backend, "action_status", unavailable)
        if code in ("TASK_PENDING", "POLL_RATE_LIMITED"):
            assert read() == {"ok": True, "cmd_id": cmd, "status": "PENDING"}
        else:
            assert read() == {"ok": False, "cmd_id": cmd, "error": "STOP_UNCONFIRMED"}
    assert robot.backend.commands == writes


@pytest.mark.parametrize("patch, expected", [
    ({"battery_pct": [14, 86]}, "LOW_BATTERY"),
    ({"battery_pct": [15, 86]}, None),
    ({"battery_pct": []}, "TELEMETRY_UNAVAILABLE"),
    ({"battery_pct": 101}, "TELEMETRY_UNAVAILABLE"),
    ({"battery_pct": [85, None]}, "TELEMETRY_UNAVAILABLE"),
    ({"battery_pct": [85, 101]}, "TELEMETRY_UNAVAILABLE"),
    ({"battery_pct": [False, 85]}, "TELEMETRY_UNAVAILABLE"),
    ({"battery_pct": [-1, 85]}, "TELEMETRY_UNAVAILABLE"),
    ({"charging": True}, "ROBOT_CHARGING"),
    ({"estop": True}, "ESTOP_ACTIVE"),
    ({"online": False}, "ROBOT_OFFLINE"),
    ({"online": False, "estop": True}, "ESTOP_ACTIVE"),
    ({"error": "SENSOR_FAULT"}, "TELEMETRY_UNAVAILABLE"),
    ({"ok": None}, "TELEMETRY_UNAVAILABLE"),
    ({"pose": {"floor": "2F"}}, "NON_1F_FLOOR"),
    ({"localization_ok": None}, "LOCALIZATION_UNAVAILABLE"),
])
def test_dispatch_safety_matches_preflight_and_reads_are_side_effect_free(navigation_client, patch, expected):
    client, robot = navigation_client
    robot.backend.mock_telemetry.update(patch)
    before = robot.db.list_alerts()
    state = client.get("/api/state").json()
    safety = state["motion_safety"]
    assert safety["code"] == expected and safety["ok"] is (expected is None)
    assert safety["battery_threshold_pct"] == 15
    if "online" in patch:
        assert state["robot_status"]["online"] is False
    if expected == "TELEMETRY_UNAVAILABLE" and "battery_pct" in patch:
        assert safety["battery_min_pct"] is None
    elif isinstance(patch.get("battery_pct"), list) and patch["battery_pct"]:
        assert safety["battery_min_pct"] == min(patch["battery_pct"])
    assert robot.db.list_alerts() == before
    result = client.post("/api/robot/goto", json={
        "poi_id": "front_desk", "motion_revision": state["motion_revision"],
    }).json()
    assert result.get("error") == expected
    assert bool([c for c in robot.backend.commands if c["cmd"] == "navigate"]) is (expected is None)


def test_privacy_stop_fault_remains_visible_independently_of_the_global_lock(navigation_client):
    client, robot = navigation_client
    robot.state.set_privacy_session("checkin-test", stop_unconfirmed=True)
    for paused in (True, False):
        if not paused:
            robot.state.set_motion_paused(False)
        state = client.get("/api/state").json()
        assert state["motion_paused"] is paused
        assert state["privacy_stop_unconfirmed"] and not state["motion_safety"]["ok"]
        assert state["motion_safety"]["code"] == "CHECKIN_STOP_UNCONFIRMED"
        result = client.post("/api/robot/goto", json={
            "poi_id": "front_desk", "motion_revision": state["motion_revision"],
        }).json()
        assert not result["ok"]
    assert not any(c["cmd"] == "navigate" for c in robot.backend.commands)


def test_checkin_preemption_requires_current_explicit_confirmation(navigation_client):
    client, robot = navigation_client
    nav = robot.goto_poi("front_desk")
    endpoint = "/api/checkin/sessions"
    previous = {s["session_id"] for s in client.get(endpoint).json()["sessions"]}
    assert client.post(endpoint, json={}).json()["error"] == "CONFIRM_REQUIRED"
    assert client.post(endpoint, json={"confirm_preempt": "true"}).status_code == 422

    def confirmation():
        return {"confirm_preempt": True, "owner_id": nav["owner_id"],
                "motion_revision": client.get("/api/state").json()["motion_revision"]}

    stale = confirmation()
    bad = {**confirmation(), "owner_id": "old-route"}
    assert client.post(endpoint, json=bad).json()["error"] == "NAV_CHANGED"
    assert client.post(endpoint, json=stale).json()["error"] == "NAV_CHANGED"
    assert robot.state.get_active_task()["owner_id"] == nav["owner_id"]
    valid = confirmation()
    assert client.post(endpoint, json=valid).json()["ok"]
    assert robot.state.get_active_task()["kind"] == "checkin"
    assert not client.post(endpoint, json=valid).json()["ok"]
    added = [s for s in client.get(endpoint).json()["sessions"] if s["session_id"] not in previous]
    assert [s["session_id"] for s in added] == [robot.state.get_active_task()["session_id"]]


def test_failed_stop_never_transfers_ownership_to_checkin(navigation_client):
    client, robot = navigation_client
    nav = robot.goto_poi("front_desk")
    robot.backend.mock_telemetry["stationary"] = False
    robot.nav_stop_timeout_sec = 0.12
    result = client.post("/api/checkin/sessions", json={
        "confirm_preempt": True, "owner_id": nav["owner_id"],
        "motion_revision": client.get("/api/state").json()["motion_revision"],
    }).json()
    assert not result["ok"]
    state = client.get("/api/state").json()
    assert state["active_task"]["owner_id"] == nav["owner_id"]
    assert state["motion_safety"]["code"] == "STOP_UNCONFIRMED"
    robot.backend.mock_telemetry["stationary"] = True


def test_checkin_confirmation_cannot_replace_retained_route(navigation_client):
    client, robot = navigation_client
    nav = robot.goto_poi("front_desk")
    stale = client.get("/api/state").json()["motion_revision"]
    assert client.post("/api/robot/nav/pause", json={"owner_id": nav["owner_id"]}).json()["ok"]
    for rev in (stale, client.get("/api/state").json()["motion_revision"]):
        assert not client.post("/api/checkin/sessions", json={
            "confirm_preempt": True, "owner_id": nav["owner_id"], "motion_revision": rev,
        }).json()["ok"]
    assert robot.state.get_active_task()["phase"] == "WAITING_GUEST"


def test_floor_rules_validate_both_roles_before_writing(navigation_client):
    client, _ = navigation_client
    url = "/api/whitelist/floors"
    original = client.get(url).json()
    for invalid in ([], ["0F"], ["2F,3F"], ["*"]):
        assert client.put(url, json={"guest_floors": ["7F"], "staff_floors": invalid}).status_code == 422
        assert client.get(url).json() == original
    updated = client.put(url, json={"guest_floors": ["2f", "2F"], "staff_floors": ["13F"]}).json()
    assert updated["guest_floors"] == ["1F", "2F"] and updated["staff_floors"] == ["1F", "13F"]
    assert client.post("/api/robot/floor-check", json={"role": "guest", "floor": "13F"}).json()["ok"] is False
    assert client.get("/api/state").json()["motion_safety"]["ok"]


def test_floor_scenarios_are_offline_and_leave_live_navigation_and_whitelists_alone(navigation_client):
    client, robot = navigation_client
    url = "/api/floor-access/simulate"
    saved = client.get("/api/whitelist/floors").json()
    assert [(z["floors"], z["policy"]) for z in saved["zones"]] == [
        ("1F", "allow"), ("2F", "guide"), ("12–13F", "guide"), ("14–22F", "no_stop"), ("待配置", "authorized"),
    ]
    assert client.get("/api/floor-access/records").json() == {"records": []}
    assert robot.goto_poi("front_desk")["ok"]
    active = robot.state.get_active_task()
    before = list(robot.backend.commands)
    records = []
    for scenario, auth, decision, policy in (
        ("guest_floor", True, "blocked", "no_stop"),
        ("staff_authorized", True, "allowed", "authorized"),
        ("unauthorized", False, "blocked", "authorized"),
        ("lift_timeout", True, "handoff", "authorized"),
        ("guest_stop", True, "blocked", "authorized"),
        ("unknown_stop", True, "blocked", "authorized"),
        ("door_denied", True, "blocked", "authorized"),
        ("door_timeout", True, "handoff", "authorized"),
    ):
        response = client.post(url, json={"scenario": scenario})
        assert response.status_code == 200
        record = response.json()
        assert record["scenario"] == scenario and record["authorized"] is auth
        assert record["decision"] == decision and record["policy"] == policy and record["reason"]
        assert record["floor"] == ("18F" if scenario == "guest_floor" else None)
        assert record["hardware_commands"] == 0 and record["simulated"] is True
        steps = record["steps"]
        assert steps[0]["stage"] == "policy" and all(step["detail"] for step in steps)
        outcomes = {step["stage"]: step["status"] for step in steps}
        if scenario == "guest_floor":
            assert outcomes == {"policy": "blocked", "lift": "skipped", "door": "skipped"}
        elif scenario == "unauthorized":
            assert outcomes == {"policy": "passed", "access": "blocked", "lift": "skipped", "door": "skipped"}
        elif scenario == "lift_timeout":
            assert outcomes == {"policy": "passed", "access": "passed", "lift": "timeout", "door": "skipped"}
        else:
            assert list(outcomes) == ["policy", "access", "lift", "board", "arrival", "door"]
            assert all(outcomes[key] == "passed" for key in ("policy", "access", "lift", "board"))
            if scenario in ("guest_stop", "unknown_stop"):
                assert outcomes["arrival"] == "blocked" and outcomes["door"] == "skipped"
                assert "出梯" in record["reason"]
            else:
                assert outcomes["arrival"] == "passed"
                assert outcomes["door"] == {
                    "staff_authorized": "passed", "door_denied": "blocked", "door_timeout": "timeout",
                }[scenario]
        records.append(record)
    for body in ({"scenario": "unknown"}, {"scenario": "staff_authorized", "floor": "18F"},
                 {"scenario": "manual"}, {"scenario": "lift_timeout", "execute": True}):
        assert client.post(url, json=body).status_code == 422
    assert client.get("/api/whitelist/floors").json() == saved
    assert client.get("/api/floor-access/records").json()["records"] == records[::-1]
    assert client.get("/api/floor-access/records?limit=2").json()["records"] == records[::-1][:2]
    assert client.get("/api/floor-access/records?limit=101").status_code == 422
    assert robot.backend.commands == before and robot.state.get_active_task() == active


def test_manual_floor_history_separates_personal_access_from_robot_policy(navigation_client):
    client, robot = navigation_client
    rules = "/api/whitelist/floors"
    levels = {"1F": "allowed", "2F": "guide", "12F": "guide", "13F": "guide",
              "14F": "blocked", "18F": "blocked", "22F": "blocked", "23F": "blocked", "B1": "blocked"}
    assert client.put(rules, json={"guest_floors": ["1F"], "staff_floors": list(levels)}).json()["ok"]
    before = list(robot.backend.commands)
    for floor, expected in levels.items():
        body = {"role": "staff", "floor": floor.lower()}
        check = client.post("/api/robot/floor-check", json=body).json()
        row = check["record"]
        assert check["ok"] and row["authorized"] and row["decision"] == expected
        assert row["role"] == "staff" and row["floor"] == floor and row["scenario"] == "manual"
        if floor in ("B1", "23F"):
            assert row["policy"] == "deny" and row["zone"] == "未配置区域"
    denied = client.post("/api/robot/floor-check", json={"role": "guest", "floor": "13F"}).json()
    assert not denied["ok"] and not denied["record"]["authorized"]
    assert denied["record"]["decision"] == "blocked" and denied["error"] == "WHITELIST_BLOCKED"
    assert denied["record"]["steps"][0]["status"] == "info" and "1F" in denied["record"]["reason"]
    assert client.put(rules, json={"guest_floors": ["13F"], "staff_floors": ["1F"]}).json()["ok"]
    assert client.post("/api/robot/floor-check", json={"role": "guest", "floor": "13F"}).json()["record"]["decision"] == "guide"
    history = client.get("/api/floor-access/records").json()["records"]
    assert len(history) == len(levels) + 2 and history[1] == denied["record"]
    assert robot.backend.commands == before and robot.state.get_active_task() is None
    robot.backend.mock_telemetry["pose"]["floor"] = "18F"
    assert robot.goto_poi("elevator")["error"] == "NON_1F_FLOOR"
    assert robot.backend.commands == before


def test_recent_dispatches_use_accepted_logical_destinations_only(navigation_client):
    client, robot = navigation_client

    def read():
        return client.get("/api/state").json()

    assert read()["recent_dispatches"] == []
    assert robot.goto_poi("charging_station")["error"] == "OPS_ONLY_POI"
    robot.backend.mock_telemetry["battery_pct"] = [13, 85]
    assert robot.goto_poi("front_desk")["error"] == "LOW_BATTERY"
    assert read()["recent_dispatches"] == []
    robot.backend.mock_telemetry["battery_pct"] = 80
    first = robot.goto_poi("front_desk", voice_session="test-voice")
    assert first["ok"]
    one = read()
    assert one["observed_at"] >= one["active_task"]["started_at"]
    assert [row["destination_id"] for row in one["recent_dispatches"]] == ["front_desk"]
    hold = robot.pause_nav(owner_id=first["owner_id"], reason="dashboard")
    assert robot.resume_nav(hold["hold_id"])["ok"]
    assert read()["recent_dispatches"] == one["recent_dispatches"]
    assert robot.cancel_nav(return_origin=False, owner_id=first["owner_id"])["ok"]
    for point in ["yunhe", "vip_12", "yunhe"]:
        result = client.post("/api/robot/goto-dining", json={
            "dining_id": point, "motion_revision": read()["motion_revision"],
        }).json()
        assert result["ok"]
        assert robot.cancel_nav(return_origin=False, owner_id=result["owner_id"])["ok"]
    recent = read()["recent_dispatches"]
    assert [row["destination_id"] for row in recent] == ["yunhe", "vip_12", "front_desk"]
    assert all(set(row) == {"destination_id", "dispatched_at"} for row in recent)
    recent[0]["destination_id"] = "changed"
    assert read()["recent_dispatches"][0]["destination_id"] == "yunhe"
    assert client.post("/api/demo/reset").json()["ok"]
    assert read()["recent_dispatches"] == []


@pytest.mark.parametrize("reason", ["GUEST_STOPPING", "STOP_UNCONFIRMED", "new_owner", "STOP_PENDING"])
def test_demo_reset_waits_for_confirmed_stop_and_an_idle_task_slot(navigation_client, monkeypatch, reason):
    client, robot = navigation_client
    app = client.app
    reset_calls = []
    monkeypatch.setattr(app.state.pms, "reset_demo", lambda: reset_calls.append("reset"))
    if reason == "STOP_PENDING":
        robot.state.set_active_task({"kind": "program", "owner_id": "show"})

        def stop_program(owner):
            assert owner == "show"
            robot.state.set_active_task(None)
            return {"ok": False, "error": reason}

        monkeypatch.setattr(app.state.workflows, "stop_program", stop_program)
    else:
        def cancel(**kwargs):
            if reason == "new_owner":
                robot.state.set_active_task({"kind": "action", "owner_id": "late"})
                return {"ok": True}
            return {"ok": False, "error": reason}

        monkeypatch.setattr(robot, "cancel_nav", cancel)
    app.state.db.record_alert("WARN", "KEEP", "重置前的告警")
    try:
        assert client.post("/api/demo/reset").status_code == 409
        assert not reset_calls
        assert any(row["code"] == "KEEP" for row in app.state.db.list_alerts())
    finally:
        robot.state.set_active_task(None)


def test_unconfirmed_idle_checkin_cannot_race_new_navigation(navigation_client, monkeypatch):
    client, robot = navigation_client
    manager = client.app.state.workflows
    original = manager.start_checkin

    def delayed(*args, **kwargs):
        assert robot.goto_poi("front_desk")["ok"]
        return original(*args, **kwargs)

    monkeypatch.setattr(manager, "start_checkin", delayed)
    result = client.post("/api/checkin/sessions", json={}).json()
    assert result["error"] == "TASK_BUSY"
    assert robot.state.get_active_task()["phase"] == "NAVIGATING"
    assert all(item["cmd"] != "cancel_nav" for item in robot.backend.commands)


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
        guide = task.get("lift_guidance")
        if v["key"] == "lobby_bar":
            assert guide is None
        else:
            assert guide["destination"] == v["key"]
            assert (guide["name"], guide["floor"]) == (v["name"], v["floor"])
            assert guide["speech"] == guide["gesture"] == "pending" and not guide["arrived"]
            assert "乘电梯" in guide["prompt"] and "prompt" not in robot.state.get_active_task()["lift_guidance"]
        if v["key"] == "restaurant":
            assert task["poi_id"] == "restaurant" and not task.get("dining_id")
            assert (task["dining_name"], task["dining_floor"]) == (v["name"], v["floor"])
        else:
            assert task["poi_id"] == "elevator"
            assert (task["dining_id"], task["dining_name"], task["dining_floor"]) == (v["key"], v["name"], v["floor"])
        assert client.post("/api/robot/cancel", json={"owner_id": task["owner_id"], "return_origin": False}).json()["ok"]
    assert [c["poi_id"] for c in robot.backend.commands if c["cmd"] == "navigate"] == ["elevator"] * len(venues)


@pytest.mark.parametrize("lang", ["zh", "en", "ja", "ko"])
@pytest.mark.parametrize("direct", [True, False], ids=["corridor", "upstairs"])
def test_lift_template_matches_spoken_directions_without_private_context(navigation_client, lang, direct):
    client, robot = navigation_client
    endpoint, target = ("goto", {"poi_id": "elevator"}) if direct else ("goto-dining", {"dining_id": "yunhe"})
    sent = client.post("/api/robot/" + endpoint, json={
        **target, "lang": lang, "motion_revision": client.get("/api/state").json()["motion_revision"],
    }).json()
    assert sent["ok"]
    response = client.get("/api/state")
    assert response.headers["cache-control"] == "no-store"
    guide = response.json()["active_task"]["lift_guidance"]
    assert guide["lang"] == lang and guide["destination"] == ("elevator" if direct else "yunhe")
    keys = {"destination", "lang", "auto_return", "arrived", "speech", "gesture", "prompt"}
    assert set(guide) == (keys if direct else keys | {"name", "floor"})
    if not direct:
        assert guide["floor"] == 12
    robot.backend.complete_nav(sent["task_id"])
    deadline = time.monotonic() + 3
    while robot.navigation_mode() != "dwelling":
        assert time.monotonic() < deadline
        time.sleep(0.01)
    spoken, = [c for c in robot.backend.commands if c["cmd"] == "play_tts"]
    assert (spoken["text"], spoken["lang"]) == (guide["prompt"], lang)
    assert "prompt" not in robot.state.get_active_task()["lift_guidance"]
    assert [c["poi_id"] for c in robot.backend.commands if c["cmd"] == "navigate"] == ["elevator"]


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
    guide = client.get("/api/state").json()["active_task"].get("lift_guidance")
    if key == "lobby_bar":
        assert "乘梯" not in spoken and "右转" not in spoken
        assert guide is None
    else:
        assert guide["arrived"] and guide["speech"] == guide["gesture"] == "completed"
        assert guide["prompt"] == spoken and guide["destination"] == key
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
        booked = {b["room_no"] for b in ov["bookings"] if b["status"] in {"reserved", "checked_in"}}
        free_room = next(r["room_no"] for r in ov["rooms"] if r["status"] == "vacant_clean" and r["room_no"] not in booked)
        bad_b = client.post("/api/pms/bookings", json={"booking_ref": "B_BAD", "guest_label": "陈先生", "room_no": "2301"})
        assert bad_b.status_code == 400 and "ROOM_NOT_FOUND" in bad_b.text

        b = client.post("/api/pms/bookings", json={"booking_ref": "B001", "guest_label": "陈先生", "room_no": free_room})
        assert b.status_code == 200 and b.json()["ok"] is True

        dup_b = client.post("/api/pms/bookings", json={"booking_ref": "B001", "guest_label": "陈先生", "room_no": "1502"})
        assert dup_b.status_code == 409 and "DUPLICATE_BOOKING_REF" in dup_b.text

        bad_rm = client.patch("/api/pms/rooms/1501", json={"status": "invalid_state"})
        assert bad_rm.status_code == 400 and "INVALID_ROOM_STATUS" in bad_rm.text

        progs = client.get("/api/programs").json()
        assert len(progs["programs"]) == 5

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


def test_program_archive_and_restore_defaults(navigation_client):
    client, _ = navigation_client
    progs = client.get("/api/programs").json()["programs"]
    ids = {p["program_id"] for p in progs}
    assert len(progs) == 5
    assert "prog_lobby_bilingual_welcome" in ids
    assert all(p.get("archived") is False for p in progs)

    target = next(p for p in progs if p["program_id"] == "prog_lobby_bilingual_welcome")
    # Archive blocks playback until restored
    arch = client.post(
        f"/api/programs/{target['program_id']}/archive",
        json={"archived": True, "revision": target["revision"]},
    )
    assert arch.status_code == 200 and arch.json()["program"]["archived"] is True
    blocked = client.post(f"/api/programs/{target['program_id']}/start", json={"supervised": True})
    assert blocked.status_code == 200 and blocked.json()["error"] == "PROGRAM_ARCHIVED"

    # Restore defaults unarchives without overwriting other programs
    restored = client.post("/api/programs/restore-defaults")
    assert restored.status_code == 200 and restored.json()["restored"] == 1
    after = next(p for p in client.get("/api/programs").json()["programs"] if p["program_id"] == target["program_id"])
    assert after["archived"] is False

    # Delete then restore brings it back
    assert client.delete(f"/api/programs/{target['program_id']}").status_code == 200
    assert all(p["program_id"] != target["program_id"] for p in client.get("/api/programs").json()["programs"])
    restored2 = client.post("/api/programs/restore-defaults")
    assert restored2.status_code == 200 and restored2.json()["restored"] == 1
    assert any(p["program_id"] == target["program_id"] for p in client.get("/api/programs").json()["programs"])
