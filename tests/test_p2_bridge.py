"""Actual HTTP transport, bridge limits and handler, with all vendor I/O in memory."""

from types import SimpleNamespace
import time

import pytest

from hotel_bot.config import ROOT
from hotel_bot.db import Database
from hotel_bot.programs.composer import Resources
from hotel_bot.robot.backend import HduHttpBackend, RobotBackendError
from hotel_bot.robot.service import PHOTO_CLIPS, RobotService
from hotel_bot.state import AppState
from hotel_bot.workflows import WorkflowManager
from test_hdu_bridge_and_deploy import _FakeHeadScreen, _FakeRpc, _start_real_bridge_http
from hdu_bridge import hdu_bridge, hfa_face


LOBBY = {"map_id": "1798259668456", "pois": {"welcome_origin": {"floor": "1F", "map_id": 1798259668456}}}


@pytest.mark.parametrize("bindings", [
    {}, None, {"map_id": "11", "pois": {}}, {"map_id": 11, "goals": {"p": {}}},
    {"map_id": 11, "pois": {"p": {"floor": "2F"}}},
    {"map_id": 11, "pois": {"p": {"floor": "1F", "map_id": 22}}},
    {"map_id": 11, "pois": {"p": {"floor": "1F", "payload": {"map_id": 22}}}},
    {"map_id": "0", "pois": {"p": {"floor": "1F"}}},
])
def test_odometry_requires_an_unambiguous_verified_map(bindings):
    assert hdu_bridge.verified_lobby_map(bindings) is None


def test_only_live_working_map_plus_verified_binding_identifies_first_floor(monkeypatch):
    axis = SimpleNamespace(x=0, y=0, z=0, w=1)
    msg = SimpleNamespace(
        header=SimpleNamespace(frame_id="map", stamp=SimpleNamespace(sec=1, nanosec=0)),
        pose=SimpleNamespace(pose=SimpleNamespace(position=axis, orientation=axis)),
        twist=SimpleNamespace(twist=SimpleNamespace(linear=axis, angular=axis)),
    )
    _, fields = hdu_bridge.odometry_fields(msg)
    assert fields["pose"]["floor"] is None
    bridge = hdu_bridge.Bridge(_FakeRpc(), floor_bindings=LOBBY)
    try:
        working = {"map_id": 1798259668456}
        monkeypatch.setattr(bridge, "_telemetry_rpcs", lambda **kw: working)
        monkeypatch.setattr(bridge.ros, "snapshot", lambda: {**fields, "blockers": []})
        assert bridge._live_fields()["pose"]["floor"] == "1F"
        working["map_id"] = 123
        assert bridge._live_fields()["pose"]["floor"] is None
        working.clear()
        assert bridge._live_fields()["pose"]["floor"] is None
        assert fields["pose"]["floor"] is None
    finally:
        bridge.close()


def test_program_media_scanned_in_deployed_directory_layout():
    root = ROOT / "frontend" / "public" / "program-media"
    files = hfa_face.scan_head_screen_assets([str(root)])
    assert set(PHOTO_CLIPS.values()) == set(files)
    assert all((root / asset / "emoticon.mp4").read_bytes()[4:8] == b"ftyp" for asset in files)


class ReceiptRpc(hdu_bridge.HttpRpc):
    """Use the production HTTP-RPC branch and cooldowns, never its outbound socket."""

    def __init__(self):
        self.routes = {name: ("none", 0, f"/{name}") for name in (
            "Telemetry", "PlayTTS", "StopTTSTraceId", "GetAudioStatus", "Dance", "Action",
            "ActionStatus", "ActionStop", "GetAction", hdu_bridge.SKILLPILOT_MOTION_METHOD,
        )}
        self.disabled = set()
        self.vendor = _FakeRpc()
        self.floor = "1F"
        self.spoken_at = []
        self.motion = []
        self.in_progress = False

    def call(self, method, payload):
        result = self.vendor.call(method, payload)
        if method == "Telemetry":
            result["pose"]["floor"] = self.floor
        elif method == "GetAudioStatus":
            result["tts_status"] = "TTSStatusType_Playing" if self.in_progress else "TTSStatusType_End"
        elif method == "PlayTTS":
            self.spoken_at.append((time.monotonic(), payload["text"]))
        elif method == hdu_bridge.SKILLPILOT_MOTION_METHOD:
            self.motion.append(dict(payload))
        return result


@pytest.fixture
def wire_stage():
    rpc = ReceiptRpc()
    screen = _FakeHeadScreen()
    bridge = hdu_bridge.Bridge(rpc, allow_motion=True, resources=hdu_bridge.load_default_resources(),
                               floor_bindings=LOBBY, head_screen=screen)
    bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")
    server, thread = _start_real_bridge_http(bridge, token="fixture-p2")
    client = HduHttpBackend(f"http://127.0.0.1:{server.server_address[1]}", token="fixture-p2", lease_keepalive_sec=1)
    db = Database(":memory:")
    db.open()
    state = AppState(db, mock=False)
    bot = RobotService(client, state, db, pois=[], auto_monitor=False)
    wf = WorkflowManager(db, bot, state)
    try:
        yield wf, bridge, rpc, screen
    finally:
        wf.shutdown()
        bot.shutdown()
        db.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=1)
        bridge.close()


def wait_for(predicate, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Loopback bridge did not reach expected status")


def test_real_http_bridge_uses_active_trace_budget_and_synchronized_screen(wire_stage):
    wf, bridge, rpc, screen = wire_stage
    inventory = Resources.for_robot(wf.robot)
    assert {"hand_heart", "point_left", "solo_dance_01"}.issubset(inventory.actions)
    assert inventory.screens == {"hotel_expr_welcome", "hotel_expr_neutral"}
    program = wf.create_program(name="合影", items=[
        {"type": "countdown_photo", "prompt_text": "看镜头", "countdown_sec": 3, "gesture_id": ""},
    ])
    assert wf.start_program(program["program_id"])["ok"]
    wait_for(lambda: (wf.program_status() or {}).get("status") == "inventory_failed")
    live = wf.program_status()
    assert live["controls"] == ["retry"] and not screen.played and not rpc.spoken_at
    screen.status = lambda: {"connected": True, "available_assets": [PHOTO_CLIPS[3], "hotel_expr_neutral"]}
    assert wf.control_program(action="retry", owner_id=live["owner_id"], version=live["version"])["ok"]
    wait_for(lambda: wf.program_status() is None, timeout=6)
    history = wf.list_runs()[0]
    assert history["status"] == "completed", history
    assert [text for _, text in rpc.spoken_at] == ["看镜头", "三", "二", "一"]
    for i in (2, 3):
        assert 0.65 < rpc.spoken_at[i][0] - rpc.spoken_at[i - 1][0] < 1.35
    assert [item["asset_id"] for item in screen.played] == ["hotel_p2_countdown_3", "hotel_expr_neutral"]
    assert screen.played[0]["repeat"] == 1 and not rpc.motion
    assert bridge.health()["active_tts_trace_id"] is None


def test_real_http_bridge_scene_completion_and_stop_active_utterance(wire_stage):
    wf, bridge, rpc, screen = wire_stage
    program = wf.create_program(name="致意", items=[
        {"type": "scene", "gesture_id": "hand_heart", "text": "欢迎大家。",
         "asset_id": "hotel_expr_welcome", "duration_sec": 0.2},
    ])
    pid = program["program_id"]
    assert wf.start_program(pid)["error"] == "SUPERVISION_REQUIRED"
    assert wf.start_program(pid, revision=1, supervised=True)["ok"]
    wait_for(lambda: wf.program_status() is None)
    result = wf.list_runs()[0]
    assert result["status"] == "completed", result
    assert result["steps"][0]["channels"] == {"screen": "accepted", "speech": "completed", "motion": "completed"}
    assert [method for method, _ in rpc.vendor.calls].count("ActionStatus") == 1
    assert [item["asset_id"] for item in screen.played] == ["hotel_expr_welcome", "hotel_expr_neutral"]
    rpc.in_progress = True
    speech = wf.create_program(name="开场", items=[{"type": "speech", "text": "请大家就座"}])
    started = wf.start_program(speech["program_id"])
    assert started["ok"]
    wait_for(lambda: bridge.health()["active_tts_trace_id"] is not None and len(rpc.spoken_at) == 2)
    assert wf.stop_program(started["owner_id"])["ok"]
    assert wf.list_runs()[0]["status"] == "stopped"
    assert bridge.health()["active_tts_trace_id"] is None
    assert any(method == "StopTTSTraceId" for method, _ in rpc.vendor.calls)


def test_http_scene_receipts_release_followers_in_order(wire_stage, monkeypatch):
    wf, bridge, rpc, face = wire_stage
    rpc.in_progress = True
    call = rpc.call
    events = []

    def logged(method, payload):
        result = call(method, payload)
        if method in ("GetAudioStatus", "Action", "ActionStatus"):
            events.append((method, time.monotonic(), result.get("tts_status")))
        return result

    monkeypatch.setattr(rpc, "call", logged)
    program = wf.create_program(name="致意", items=[{
        "type": "scene", "text": "欢迎各位", "expression_id": "welcome", "screen_trigger": "speech_start",
        "duration_sec": 0.5, "screen_end": "timed", "motion_trigger": "speech_end", "motion_delay_sec": 0.2,
        "gesture_id": "hand_heart",
    }])
    assert wf.start_program(program["program_id"], revision=1, supervised=True)["ok"]
    wait_for(lambda: len(face.played) >= 2)
    assert [item["asset_id"] for item in face.played] == ["hotel_expr_welcome", "hotel_expr_neutral"]
    assert events[0][2] == "TTSStatusType_Playing" and not any(e[0] == "Action" for e in events)
    bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")
    rpc.in_progress = False
    wait_for(lambda: wf.program_status() is None)
    assert wf.list_runs()[0]["status"] == "completed"
    speech_end = next(e[1] for e in events if e[2] == "TTSStatusType_End")
    action, = [e for e in events if e[0] == "Action"]
    assert action[1] - speech_end >= 0.19


def test_program_mcap_rechecks_floor_and_uses_standard_clearance_on_wire(wire_stage):
    wf, bridge, rpc, _ = wire_stage
    be = wf.robot.backend
    # Cached 1F must not authorize a write after the map source loses its floor.
    assert be.telemetry()["pose"]["floor"] == "1F"
    rpc.floor = None
    with pytest.raises(RobotBackendError, match="FLOOR_UNCONFIRMED"):
        be.play_action("action", "point_left", clearance_m=2.0, clearance_tier="standard", duration_ms=6770)
    assert not rpc.motion
    rpc.floor = "1F"
    bridge.telemetry(force_fresh=True)
    bridge.sensor.update("scan", SimpleNamespace(ranges=[1.1]), source="/scan")
    program = wf.create_program(name="方向指引", items=[{"type": "gesture", "gesture_id": "point_left"}])
    assert wf.start_program(program["program_id"], supervised=True, revision=1)["ok"]
    wait_for(lambda: (wf.program_status() or {}).get("status") == "blocked")
    row = wf.program_status()
    assert row["error"] == "CLEARANCE_BLOCKED" and not rpc.motion
    bridge.sensor.update("scan", SimpleNamespace(ranges=[2.6]), source="/scan")
    assert wf.control_program(owner_id=row["owner_id"], version=row["version"], action="retry")["ok"]
    wait_for(lambda: len(rpc.motion) == 1)
    assert bridge._active["action"].clearance_radius_m == 2.0
    assert not bridge._active["action"].soft_interrupt
    assert rpc.motion[0]["duration_ms"] == 6770
    assert wf.stop_program(row["owner_id"])["ok"]
    assert bridge.health()["active_action_cmd_id"] is None


@pytest.mark.parametrize("field,value", [("charging", True), ("estop", True), ("stationary", False), ("motion_free", False)])
def test_legacy_action_rechecks_telemetry_after_cached_safe_read(wire_stage, field, value):
    wf, bridge, rpc, _ = wire_stage
    assert wf.robot.backend.telemetry()["charging"] is False
    setattr(rpc.vendor, field, value)
    bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")
    with pytest.raises(RobotBackendError, match="MOTION_UNSAFE"):
        wf.robot.backend.play_action("action", "hand_heart", clearance_m=2.0)
    assert not any(name == "Action" for name, _ in rpc.vendor.calls)
