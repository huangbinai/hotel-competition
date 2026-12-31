"""Only local HTTP, recorded field shapes and in-memory command adapters."""

from copy import deepcopy
import json
import shutil
import time
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest

from hdu_bridge import hdu_bridge, resource_inventory
from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.programs.composer import Resources, parse_draft
from hotel_bot.programs.plan import compile_plan, compile_record
from hotel_bot.robot.backend import HduHttpBackend, MockRobotBackend, RobotBackendError
from hotel_bot.robot.library import ResourceLibrary
from hotel_bot.robot.service import GESTURE_RESOURCES, RobotService
from hotel_bot.state import AppState, TaskPriority
from hotel_bot.web.app import create_app
from hotel_bot.workflows import WorkflowManager
from test_hdu_bridge_and_deploy import _start_real_bridge_http


class Lists(hdu_bridge.HttpRpc):
    def __init__(self):
        super().__init__()
        self.calls = []
        self.dances = [
            dict(dance_name="放克派对", dance_duration=45.68, dance_data_path="/data/d", dance_model_path="/model/d"),
            dict(dance_name="新舞", dance_duration=20.1, dance_data_path="/data/n", dance_model_path="/model/n"),
        ]
        self.actions = [dict(motion_name="新动作", motion_duration=11, motion_data_path="/data/m")]
        self.resources = {
            1: [dict(resource_type="RESOURCE_TYPE_MOTION", resource_id=160, resource_name="指示-前方",
                     duration=7480, source="default")],
            2: [dict(resource_type="RESOURCE_TYPE_EMOTICON", resource_id=3, style=style,
                     resource_name="已唤醒", source="default", duration=8000)
                for style in ("style_tech", "style_anthropomorphic")],
            3: [dict(resource_type="RESOURCE_TYPE_AUDIO", resource_id=3, resource_name="录音", duration=2000,
                     source="RESOURCE_SOURCE_CUSTOM", resource_path="/not/exported", audio_extra_info={
                         "audio_file_url": "https://do-not-export", "display_name": {"zh_CN": "录音"}})],
            6: [dict(resource_type="RESOURCE_TYPE_SKILL", resource_id=17, resource_name="赛博漫步",
                     source="default", duration=63080, skill_extra_info={"allow_interrupt": False})],
            8: [dict(resource_type="RESOURCE_TYPE_OFFRING_WORK", resource_id=10029,
                     resource_name="opaque", duration=34860, source="RESOURCE_SOURCE_LINKCRAFT",
                     source_type="RESOURCE_SOURCE_UNKNOWN", resource_uuid="private",
                     offring_work_extra_info={"display_name": {"zh_CN": "开场"},
                         "motions": [{"type": "WholeBodyDance", "resources": [{"path": "/not/exported"}]}],
                         "audios": [{"type": "audio"}], "allow_interrupt": False})],
        }

    def call(self, method, payload):
        self.calls.append((method, payload))
        if method == "GetDanceTypeList":
            return dict(header={"code": "0"}, dance_list=self.dances)
        if method == "GetMotionList":
            return dict(header={"code": 0}, motion_list=self.actions)
        assert method == "GetResourceList"
        return dict(header={"code": 0}, resources=self.resources[payload["resource_type"]])


@pytest.fixture
def inventory():
    rpc = Lists()
    bridge = hdu_bridge.Bridge(rpc, resources=hdu_bridge.load_default_resources())
    try:
        yield bridge, rpc
    finally:
        bridge.close()


def test_http_sync_read_only_never_takes_a_lease_or_loses_duplicate_styles(inventory):
    bridge, rpc = inventory
    server, thread = _start_real_bridge_http(bridge, token="catalog-fixture")
    backend = HduHttpBackend(f"http://127.0.0.1:{server.server_address[1]}", token="catalog-fixture")
    try:
        result = backend.resource_inventory()
        assert rpc.calls == [("GetDanceTypeList", {}), ("GetMotionList", {})] + [
            ("GetResourceList", {"resource_type": i}) for i in (6, 8, 1, 2, 3)]
        assert bridge.health()["active_session_id"] is None
        assert result["instance"] == backend.health()["inventory_instance"]
        assert len(set(i["key"] for i in result["items"])) == 9
        by_name = {i["name"]: i for i in result["items"]}
        assert by_name["开场"]["whole_body"] and by_name["开场"]["tracks"] == {"motions": 1, "audios": 1}
        assert by_name["开场"]["source"] == "linkcraft" and not by_name["开场"]["eligible"]
        assert by_name["录音"]["source"] == "custom" and by_name["录音"]["seconds"] == 2
        assert by_name["赛博漫步"]["seconds"] == 63.08
        assert by_name["放克派对"]["aliases"] == ["welcome_dance_01"]
        assert by_name["新舞"]["eligible"] and by_name["新动作"]["eligible"]
        assert not any(v in json.dumps(result) for v in ("/not/exported", "https:", "private", "/data/", "/model/"))
        assert bridge.dispatch("GET", "/api/v1/resources?resource_type=7")[0] == 400
        assert bridge.dispatch("POST", "/api/v1/resources", {})[0] == 404
    finally:
        backend.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


@pytest.mark.parametrize("bad", [
    {"header": {"code": 9}, "dance_list": []}, {"header": {"code": False}, "dance_list": []},
    {"header": {"code": 0}}, {"dance_list": []}, {"header": {"code": "0"}, "dance_list": [None]},
    {"header": {"code": 0}, "dance_list": [], "has_more": True},
    {"header": {"code": 0}, "dance_list": [{"dance_name": "同名"}] * 2},
])
def test_incomplete_or_ambiguous_read_is_not_an_empty_inventory(bad):
    with pytest.raises(ValueError):
        list(resource_inventory.named(lambda *args: bad, "dance", {}))


@pytest.mark.parametrize("duration", [None, True, -1, 0, float("nan"), float("inf"), 66, "45"])
def test_bad_or_unmonitorable_duration_never_gets_approved(inventory, duration):
    bridge, rpc = inventory
    rpc.dances[1]["dance_duration"] = duration
    assert not bridge._inventory()["items"][1]["eligible"]


def test_malformed_item_multiple_source_encodings_sensitive_titles_and_wrong_types(inventory):
    bridge, rpc = inventory
    rpc.resources[8][0]["offring_work_extra_info"]["display_name"] = {"display_name_zh": "合成作品"}
    rpc.resources[3][0]["audio_extra_info"]["display_name"] = {"zh_CN": "13800000000"}
    assert "合成作品" in str(bridge._inventory()) and "13800000000" not in str(bridge._inventory())
    rpc.resources[6][0]["resource_type"] = "RESOURCE_TYPE_MAP"
    assert bridge.dispatch("GET", "/api/v1/resources")[0] == 502


def test_vendor_response_limit_increased_only_for_inventory():
    class Connection:
        def __init__(self, *a, **kw):
            self.status = 200

        def request(self, *a):
            pass

        def getresponse(self):
            return self

        def read(self, n):
            return json.dumps({"padding": "x" * 90000}).encode()[:n]

        def close(self):
            pass

    client = hdu_bridge.HttpRpc(connect=Connection)
    assert len(client.call("GetResourceList", {"resource_type": 8})["padding"]) == 90000
    with pytest.raises(hdu_bridge.BridgeError):
        client.call("GetAction", {})


@pytest.mark.parametrize("kind,method", [("dance", "SelectDanceType"), ("action", "PlayMotion")])
def test_bridge_rechecks_identity_and_requires_standard_gate(inventory, monkeypatch, kind, method):
    bridge, rpc = inventory
    bridge.allow_motion = True
    bridge._lease({"session_id": "test-inventory", "ttl_ms": 5000})
    item = next(i for i in bridge._inventory()["items"] if i["kind"] == kind and i["eligible"])
    key = item["key"]
    data = dict(cmd_id="fixture", kind=kind, clearance_tier="standard", require_clearance_2m=True,
                resource_id=bridge.inventory_instance + ":" + key, **{kind + "_id": key})
    calls = []
    monkeypatch.setattr(bridge, "_motion_snapshot", lambda: dict(
        motion_action="MotionControlAction_MOTION", stationary=True, motion_free=True))

    def submit(channel, cmd, route, payload, **kw):
        calls.append((route, payload, kw))
        return dict(accepted=True, reply={"header": {"code": 0}})

    monkeypatch.setattr(bridge, "_submit", submit)
    for invalid in [dict(resource_id=item["name"]), dict(clearance_tier="arrival_gesture"),
                    dict(require_clearance_2m=False), dict(resource_id="previous:" + key)]:
        with pytest.raises(hdu_bridge.BridgeError):
            bridge._action({**data, **invalid}, False)
    bridge.sensor.update("scan", SimpleNamespace(ranges=[1.9]), source="/scan")
    assert not bridge._action(data, False)["accepted"] and not calls
    bridge.sensor.update("scan", SimpleNamespace(ranges=[2.6]), source="/scan")
    assert bridge._action(data, False)["accepted"]
    expected = (dict(dance_name="新舞", disable_walk_after_dance=True) if kind == "dance"
                else dict(motion_name="新动作"))
    with bridge._lock:
        permit = bridge._gate("action")
    assert calls == [(method, expected, {"clearance_radius_m": 2.0, "soft_interrupt": False, "permit": permit})]
    rpc.dances[1]["dance_duration"] = 20.2
    rpc.actions.clear()
    with pytest.raises(hdu_bridge.BridgeError, match="RESOURCE_CHANGED"):
        bridge._action(data, False)
    assert len(calls) == 1


@pytest.fixture
def stage():
    db = Database(":memory:")
    db.open()
    backend = MockRobotBackend()
    robot = RobotService(backend, AppState(db, mock=True), db, pois=[], auto_monitor=False)
    try:
        yield robot, robot.library
    finally:
        robot.shutdown()
        db.close()


def approve(library):
    snap = library.sync()
    key = next(r["key"] for r in snap["items"] if r["status"] == "pending")
    library.review(key, snap["revision"], approve=True, compatible=True, supervised_test=True)
    return key


def test_sync_repeat_revoke_persist_only_read_only_snapshot(stage, monkeypatch):
    robot, library = stage
    key = approve(library)
    assert not robot.backend.commands
    repeat = library.sync()
    assert repeat["added"] == repeat["removed"] == repeat["changed"] == 0
    assert key in library.available()
    restored = ResourceLibrary(robot.backend, robot.db, True, GESTURE_RESOURCES)
    assert restored.view()["synced_at"] and not restored.view()["current"] and not restored.available()
    assert not ResourceLibrary(robot.backend, robot.db, False, GESTURE_RESOURCES).view()["items"]
    original = robot.backend.resource_inventory()
    changed = deepcopy(original)
    changed["items"] = [r for r in changed["items"] if r["key"] != key]
    monkeypatch.setattr(robot.backend, "resource_inventory", lambda: changed)
    assert library.sync()["removed"] == 1 and not library.resolve(key)
    monkeypatch.setattr(robot.backend, "resource_inventory", lambda: original)
    assert library.sync()["added"] == 1 and not library.resolve(key)


@pytest.mark.parametrize("bad", ["timeout", "legacy", "duplicate", "malformed", "invalid_instance"])
def test_failed_sync_keeps_snapshot_and_revokes_dynamic_motion(stage, monkeypatch, bad):
    robot, library = stage
    key = approve(library)
    previous = library.view()
    raw = robot.backend.resource_inventory()

    def failed():
        if bad in ("timeout", "legacy"):
            raise RobotBackendError("error", status=404 if bad == "legacy" else 504)
        if bad == "duplicate":
            raw["items"].append(raw["items"][0])
        if bad == "malformed":
            raw["items"][0]["seconds"] = True
        if bad == "invalid_instance":
            raw["instance"] = ""
        return raw

    monkeypatch.setattr(robot.backend, "resource_inventory", failed)
    snapshot = library.sync()
    assert snapshot["error"] and not snapshot["current"] and not library.resolve(key)
    assert snapshot["synced_at"] == previous["synced_at"] and len(snapshot["items"]) == len(previous["items"])
    if bad == "legacy":
        assert "桥接版本" in snapshot["error"]
    with pytest.raises(ValueError):
        library.review(key, previous["revision"], approve=True, compatible=True, supervised_test=True)


def test_catalog_does_not_approve_unseen_data_or_cross_robot_generation(stage):
    robot, library = stage
    key = approve(library)
    active = Resources.for_robot(robot)
    assert key in active.prompt_catalog()["dances"] and key not in active.gestures_only().actions
    payload = {"name": "舞蹈", "items": [{"type": "dance", "gesture_id": key}]}
    assert parse_draft(json.dumps(payload), active)["duration_sec"] == 18.5
    assert not library.available("b" * 24) and not library.resolve(key)
    with pytest.raises(ValueError):
        parse_draft(json.dumps(payload), Resources.for_robot(robot))


def test_new_motion_runs_through_existing_program_only_channel_in_simulation(stage):
    robot, library = stage
    key = approve(library)
    wf = WorkflowManager(robot.db, robot, robot.state, mock_max_step_sec=0.08)
    try:
        saved = wf.create_program(name="模拟舞蹈节目", items=[dict(type="dance", gesture_id=key)])
        assert wf.start_program(saved["program_id"], revision=saved["revision"])["ok"]
        end = time.monotonic() + 3
        while wf.program_status() and time.monotonic() < end:
            time.sleep(0.01)
        assert wf.list_runs()[0]["status"] == "completed"
        move, = [cmd for cmd in robot.backend.commands if cmd["cmd"] == "play_action"]
        assert move["clearance_m"] == 2 and move["clearance_tier"] == "standard"
        assert move["action_id"] == key and move["resource_id"] == robot.backend.inventory_instance + ":" + key
    finally:
        wf.shutdown()


def test_old_review_revision_and_sync_in_progress_never_override_a_newer_decision(stage):
    robot, library = stage
    key = approve(library)
    revision = library.view()["revision"]
    with library._sync:
        with pytest.raises(ValueError, match="正在同步"):
            library.sync()
        with pytest.raises(ValueError, match="变化"):
            library.review(key, revision, approve=False, compatible=False, supervised_test=False)
    library.sync()
    with pytest.raises(ValueError, match="变化"):
        library.review(key, revision, approve=False, compatible=False, supervised_test=False)
    assert key in library.available()
    library.observe_connection("")
    assert not library.resolve(key)


def test_unavailable_stop_route_is_not_eligible_and_declared_file_maps_only_by_exact_path(inventory, monkeypatch):
    bridge, rpc = inventory
    rpc.routes.pop("SetMotionInterrupt")
    rpc.resources[1][0]["resource_path"] = GESTURE_RESOURCES["point_front"][1]
    monkeypatch.setattr(resource_inventory.Path, "is_file", lambda path: path.name == "wbc.mcap")
    result = bridge._inventory()
    assert not any(i["eligible"] for i in result["items"] if i["kind"] == "dance")
    assert next(i for i in result["items"] if i["kind"] == "motion")["aliases"] == ["point_front"]
    assert "point_left" in result["missing"] and "point_front" not in result["missing"]


@pytest.mark.parametrize("denial", ["paused", "estop", "charging", "floor", "clearance"])
def test_extra_motion_cannot_use_quick_control_or_skip_interlocks(stage, denial):
    robot, library = stage
    key = approve(library)
    assert robot.perform_gesture(key)["error"] == "UNKNOWN_GESTURE"
    if denial == "paused":
        robot.state.motion_paused = True
    elif denial == "floor":
        robot.backend.mock_telemetry["pose"]["floor"] = "2F"
    elif denial == "clearance":
        robot.backend.mock_min_obstacle_m = 1.99
    else:
        robot.backend.mock_telemetry[denial] = True
    response = robot.perform_gesture(key, priority=TaskPriority.PROGRAM, owner_id="fixture")
    assert not response["ok"] and response["error"] not in ("OWNER_LOST", "UNKNOWN_GESTURE")
    assert not robot.backend.commands


def test_dashboard_review_dynamic_timing_static_fallback_and_withdrawal(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False, llm_warmup=False), enable_voice=False)
    url = "/api/programs/resources"
    with TestClient(app) as client:
        assert not client.get(url).json()["items"]
        snapshot = client.post(url + "/sync").json()
        key = next(i["key"] for i in snapshot["items"] if i["status"] == "pending")
        review = dict(key=key, revision=snapshot["revision"], approve=True)
        step = dict(type="dance", gesture_id=key, motion_sec=0.01, motion_label="假的", resource_id="/not/accepted")
        draft = dict(name="模拟同步舞蹈", items=[dict(type="parallel", layers=[step, dict(type="speech", text="欢迎")])])
        assert client.post("/api/programs/preview", json=draft).status_code == 400
        assert client.post(url + "/review", json=review).status_code == 409
        assert client.post(url + "/review", json={**review, "compatible": "true"}).status_code == 422
        review.update(compatible=True, supervised_test=True)
        approved = client.post(url + "/review", json=review).json()
        assert client.post(url + "/review", json=review).status_code == 409
        assert not app.state.backend.commands
        cat = client.get("/api/catalog").json()
        assert cat["program_only"][0]["id"] == key and key not in {d["id"] for d in cat["dances"]}
        response = client.post("/api/programs", json=draft)
        assert response.status_code == 200, response.text
        saved = response.json()["program"]
        stored = saved["items"][0]["layers"][0]
        assert saved["duration_sec"] == 18.5 and stored["motion_label"] == "模拟舞蹈"
        assert "resource_id" not in stored and "gesture_id" not in str(saved["static_items"])
        assert compile_record(saved) == saved
        for kind in ("gesture", "countdown_photo"):
            with pytest.raises(ValueError):
                compile_plan("不兼容", [dict(step, type=kind)], native=app.state.robot.library.available())
        review.update(revision=approved["revision"], approve=False)
        assert client.post(url + "/review", json=review).status_code == 200
        assert client.post("/api/programs/preview", json=draft).status_code == 400
        assert not client.get("/api/catalog").json()["program_only"]
        assert any(p["program_id"] == saved["program_id"] and p["items"]
                   for p in client.get("/api/programs").json()["programs"])
        assert not client.get(f"/api/programs/{saved['program_id']}/preflight?revision=1").json()["ready"]
        assert client.get(f"/api/programs/{saved['program_id']}/preflight?revision=1&static_mode=true").json()["ready"]
