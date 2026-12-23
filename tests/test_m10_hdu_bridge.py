"""HDU bridge contract tests. Only the local listener is real, never the robot RPCs."""

import ast
import hashlib
import importlib.util
import json
import math
import os
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest


LIVE = Path(__file__).resolve().parents[1] / "modules" / "module_a_nav" / "live"


def load(name):
    spec = importlib.util.spec_from_file_location(name, LIVE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


hdu = load("hdu_bridge")
package = load("package_bridge")
BASE = "/api/v1/"
GOAL = dict(task_id=7, map_id=5, target=dict(source="goal", id=9, x=1, y=2, yaw=0),
            path="/rpc/aimdk.protocol.PncService/PlanningNaviToGoal", payload={"task_id": 7, "map_id": 5})
TTS = dict(trace_id="trace", text="欢迎", lang="zh", speed=1, domain="hotel",
           priority_level=2, is_interrupted=True)
ACTION = dict(cmd_id="cmd", program_id="program", item_index=0, kind="action",
              action_id="wave", resource_id=10, require_clearance_2m=False)
EXPRESSION = dict(cmd_id="face", program_id="program", item_index=1,
                  expression_id="smile", resource_id=20, duration_sec=2)
RESOURCES = {"action": {"wave": 10}, "expression": {"smile": 20},
             "dance": {"demo": 30}, "checkin_gesture": {"desk": 40}}
SAFE = dict(ok=True, stationary=True, motion_free=True, estop=False, blockers=[], alerts=[],
            localization_ok=True, map_id=5, pose=dict(x=1, y=2, yaw=0, floor=1),
            battery_pct=[80, None], charging=False, motion_action=None)
UNAVAILABLE = dict(ok=True, clearance_ok=False, min_obstacle_m=None, age_ms=None, source=None,
                   reason="CLEARANCE_UNAVAILABLE", sample_count=0)
STOPS = {"ActionCancel", "StopTTSTraceId", "ActionStop"}


class Clock:
    now = 10000

    def __call__(self):
        return self.now


class Rpc:
    def __init__(self):
        self.calls = []
        self.replies = {
            "Telemetry": SAFE, "ActionGetState": {"state": "RUNNING"},
            "ActionStatus": {"status": "STARTED"}, "GetAudioStatus": {"tts_status": "PLAYING"},
        }
        self.aborted = threading.Event()

    def call(self, method, payload):
        self.calls.append((method, payload))
        if STOPS.issubset(self.methods):
            self.aborted.set()
        reply = self.replies.get(method, {"ok": True})
        if isinstance(reply, Exception):
            raise reply
        return reply

    @property
    def methods(self):
        return [m for m, _ in self.calls]


def post(bridge, endpoint, **data):
    return bridge.dispatch("POST", BASE + endpoint, data)


def get(bridge, path):
    return bridge.dispatch("GET", BASE + path)


def error(status, name):
    return status, {"ok": False, "error": name}


def lease(bridge, session="pc", ttl=5000, reset=False):
    return post(bridge, "lease", session_id=session, ttl_ms=ttl, reset_expired=reset)


def live(clock=None, rpc=None):
    bridge = hdu.Bridge(rpc or Rpc(), allow_motion=True, resources=RESOURCES, clock=clock or Clock())
    assert lease(bridge)[0] == 200
    return bridge


def start_all(bridge):
    for path, data in (("pnc/navigate", GOAL), ("aimdk/tts", TTS), ("aimdk/action", ACTION)):
        status, body = post(bridge, path, **data)
        assert status == 200 and body["accepted"]


def test_http_auth_exact_health_exception_and_invalid_json(monkeypatch):
    monkeypatch.setenv("HOTEL_HDU_BRIDGE_TOKEN", "local-only")
    bridge = hdu.Bridge(Rpc())
    with hdu.BridgeServer(bridge) as server:
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        worker.start()

        def request(method, path, token=None, body=None):
            conn = HTTPConnection(*hdu.ADDRESS, timeout=2)
            headers = {"Content-Type": "application/json"}
            if token is not None:
                headers["X-Bridge-Token"] = token
            try:
                conn.request(method, BASE + path, body, headers)
                reply = conn.getresponse()
                assert reply.getheader("Content-Type").startswith("application/json")
                return reply.status, json.loads(reply.read().decode("utf-8"))
            finally:
                conn.close()

        try:
            status, health = request("GET", "health")
            assert status == 200
            assert health == dict(ok=True, allow_motion=False, version="1.0", lease_expired=False,
                                  estop_latched=False, active_session_id=None, ros_available=False,
                                  sensor_source=None, active_pnc_task_id=None, active_action_cmd_id=None,
                                  active_tts_trace_id=None)
            for method, paths in [
                ("GET", ["telemetry", "clearance", "aimdk/tts/status", "aimdk/action/status"]),
                ("POST", ["health", "lease", "pnc/navigate", "pnc/state", "pnc/control", "aimdk/tts",
                          "aimdk/tts/stop", "aimdk/expression", "aimdk/action", "aimdk/stop", "estop"]),
            ]:
                for path in paths:
                    assert request(method, path) == error(401, "UNAUTHORIZED")
            assert request("POST", "estop", "wrong", b"{") == error(401, "UNAUTHORIZED")
            assert not bridge.health()["estop_latched"]
            assert request("GET", "clearance", "local-only") == (200, UNAVAILABLE)
            for body in (b"[1]", b"{", b'{"a":1,"a":2}', b'{"ttl_ms":NaN}', b'{"n":1e999}', b"\xff"):
                assert request("POST", "lease", "local-only", body) == error(400, "INVALID_REQUEST")
            assert request("POST", "pnc/navigate", "local-only", b"{}") == error(
                403, "MOTION_NOT_AUTHORIZED")
            assert request("POST", "estop", "local-only", b"{}")[1]["estop_latched"]
        finally:
            server.shutdown()
            worker.join()


@pytest.mark.parametrize("address", [("0.0.0.0", 18739), ("127.0.0.2", 18739),
                                     ("::1", 18739), ("127.0.0.1", 0), ("localhost", 18739)])
def test_only_fixed_loopback_bind(address):
    with pytest.raises(ValueError):
        hdu.BridgeServer(hdu.Bridge(Rpc()), address)


@pytest.mark.parametrize("args", [["--bind", "0.0.0.0"], ["--port", "2000"], ["--allow-mot"],
                                  ["--z-min", "nan"], ["--sensor-source", "scan"],
                                  ["--scan-topic", "s", "--pointcloud-topic", "p"]])
def test_bad_cli_options_rejected_before_listening(args):
    with pytest.raises(SystemExit) as caught:
        hdu.main(args)
    assert caught.value.code == 2


@pytest.mark.parametrize("path,data", [
    ("pnc/navigate", GOAL), ("pnc/control", {"action": "pause", "task_id": 7}),
    ("pnc/control", {"action": "resume", "task_id": 7}), ("aimdk/tts", TTS),
    ("aimdk/expression", EXPRESSION), ("aimdk/action", ACTION),
])
def test_observe_only_always_rejects_writes(path, data):
    bridge = hdu.Bridge(Rpc())
    lease(bridge)
    assert post(bridge, path, **data) == error(403, "MOTION_NOT_AUTHORIZED")
    assert not bridge.rpc.calls


def test_observe_only_allows_cancel_stop_estop():
    bridge = hdu.Bridge(Rpc())
    assert post(bridge, "pnc/control", action="cancel", task_id=7)[1]["accepted"]
    assert post(bridge, "aimdk/tts/stop", trace_id="trace")[1]["stopped"]
    assert post(bridge, "aimdk/stop", reason="stop")[1]["ok"]
    assert post(bridge, "estop", cmd_id="e", reason="operator")[1]["estop_latched"]
    assert bridge.rpc.calls == [("ActionCancel", {"task_id": 7}), ("StopTTSTraceId", {"trace_id": "trace"})]


@pytest.mark.parametrize("ttl", [999, 5001, True, 1000.0, "5000", None])
def test_lease_validation(ttl):
    bridge = hdu.Bridge(Rpc())
    assert lease(bridge, ttl=ttl) == error(400, "INVALID_REQUEST")
    assert lease(bridge, session=" ") == error(400, "INVALID_REQUEST")
    assert lease(bridge, reset=1) == error(400, "INVALID_REQUEST")


def test_lease_deadline_renewal_session_and_safe_reset():
    clock = Clock()
    bridge = hdu.Bridge(Rpc(), allow_motion=True, clock=clock)
    assert post(bridge, "aimdk/tts", **TTS) == error(409, "LEASE_REQUIRED")
    assert lease(bridge, ttl=1000)[1]["expires_in_ms"] == 1000
    assert lease(bridge, session="other") == error(409, "LEASE_BUSY")
    clock.now += 999
    assert lease(bridge)[1]["ttl_ms"] == 5000
    clock.now += 4999
    assert not get(bridge, "health")[1]["lease_expired"]
    clock.now += 1
    assert get(bridge, "health")[1]["lease_expired"]
    assert lease(bridge, reset=True) == error(409, "LEASE_EXPIRED")
    assert lease(bridge, "new") == error(409, "LEASE_EXPIRED")
    for bad in ({"stationary": False}, {"motion_free": False}, {"estop": True}, {"blockers": ["ALERT"]}):
        bridge.rpc.replies["Telemetry"] = SAFE | bad
        assert lease(bridge, "new", reset=True) == error(409, "RESET_UNSAFE")
    bridge.rpc.replies["Telemetry"] = TimeoutError()
    assert lease(bridge, "new", reset=True) == error(409, "RESET_UNSAFE")
    bridge.rpc.replies["Telemetry"] = SAFE
    assert lease(bridge, "new", reset=True)[1]["lease_expired"] is False
    assert bridge.health()["active_session_id"] == "new"


def test_watchdog_stops_all_without_a_single_incoming_request():
    bridge = live(hdu.monotonic_ms)
    timer = threading.Thread(target=bridge.watchdog)
    timer.start()
    try:
        start_all(bridge)
        assert lease(bridge, ttl=1000)[0] == 200
        assert bridge.rpc.aborted.wait(3)
        assert bridge.health()["lease_expired"]
        assert post(bridge, "pnc/navigate", **GOAL) == error(409, "LEASE_EXPIRED")
        assert post(bridge, "aimdk/tts", **TTS) == error(409, "LEASE_EXPIRED")
        assert post(bridge, "aimdk/action", **ACTION) == error(409, "LEASE_EXPIRED")
    finally:
        bridge.close()
        timer.join(timeout=2)
    assert not timer.is_alive()
    assert ("ActionCancel", {"task_id": 7}) in bridge.rpc.calls
    assert ("StopTTSTraceId", {"trace_id": "trace"}) in bridge.rpc.calls
    assert ("ActionStop", {"cmd_id": "cmd", "reason": "LEASE_EXPIRED"}) in bridge.rpc.calls


def test_estop_is_permanent_and_cancels_every_channel():
    bridge = live()
    start_all(bridge)
    health = get(bridge, "health")[1]
    assert (health["active_pnc_task_id"], health["active_tts_trace_id"],
            health["active_action_cmd_id"]) == (7, "trace", "cmd")
    assert post(bridge, "estop", cmd_id="e", reason="halt") == (
        200, dict(ok=True, cmd_id="e", estop_latched=True, pnc_cancelled=True,
                  tts_stopped=True, action_aborted=True, error=None))
    assert STOPS.issubset(bridge.rpc.methods)
    assert post(bridge, "estop/reset") == error(404, "NOT_FOUND")
    assert post(bridge, "unlock") == error(404, "NOT_FOUND")
    assert lease(bridge, reset=True)[1]["estop_latched"]
    assert post(bridge, "pnc/navigate", **GOAL) == error(409, "ESTOP_LATCHED")
    assert post(bridge, "pnc/control", action="cancel", task_id=7)[1]["accepted"]
    assert get(bridge, "aimdk/action/status?cmd_id=cmd")[1]["status"] == "ABORTED"
    assert get(bridge, "telemetry")[1]["estop"]


def test_stop_failure_does_not_skip_other_channels_or_allow_reset():
    bridge = live()
    start_all(bridge)
    bridge.rpc.replies["ActionCancel"] = TimeoutError()
    bridge.clock.now += 5001
    health = get(bridge, "health")[1]
    assert health["lease_expired"] and health["active_pnc_task_id"] == 7
    assert not health["active_action_cmd_id"] and not health["active_tts_trace_id"]
    assert lease(bridge, "new", reset=True) == error(409, "RESET_UNSAFE")
    bridge.rpc.replies["ActionCancel"] = {"ok": True}
    assert post(bridge, "pnc/control", task_id=7, action="cancel")[1]["accepted"]
    assert lease(bridge, "new", reset=True)[0] == 200


@pytest.mark.parametrize("reply", [{"ok": True, "cancelled": False}, {"status": "FAILED"},
                                    {"status": "UNKNOWN"}, RuntimeError("adapter failed")])
def test_stop_requires_confirmation_and_preserves_failed_target(reply):
    bridge = live()
    start_all(bridge)
    bridge.rpc.replies["ActionCancel"] = reply
    status, result = post(bridge, "estop")
    assert status == 200 and result["estop_latched"] and not result["ok"]
    assert not result["pnc_cancelled"] and result["action_aborted"] and result["tts_stopped"]
    assert bridge.health()["active_pnc_task_id"] == 7


def test_unconfirmed_write_is_stopped_and_disabled_stop_route_blocks_start():
    bridge = live()
    bridge.rpc.replies["PlayTTS"] = {"unexpected": True}
    assert post(bridge, "aimdk/tts", **TTS) == error(502, "UPSTREAM_UNCONFIRMED")
    assert bridge.rpc.methods == ["PlayTTS", "StopTTSTraceId"]
    bridge = live(rpc=hdu.HttpRpc({"ActionCancel": None}, connect=lambda *a, **kw: pytest.fail()))
    assert post(bridge, "pnc/navigate", **GOAL) == error(409, "RESOURCE_UNMAPPED")


def test_wrong_task_receipts_do_not_mark_start_stop_or_completion_confirmed():
    bridge = live()
    bridge.rpc.replies["PlanningNaviToGoal"] = {"accepted": True, "task_id": 8}
    bridge.rpc.replies["ActionCancel"] = {"ok": True, "task_id": 8}
    assert post(bridge, "pnc/navigate", **GOAL) == error(502, "UPSTREAM_UNCONFIRMED")
    assert bridge.rpc.calls[-1] == ("ActionCancel", {"task_id": 7})
    bridge.rpc.replies["ActionGetState"] = {"state": "COMPLETED", "task_id": 8}
    assert not post(bridge, "pnc/state", task_id=7)[1]["ok"]
    assert bridge.health()["active_pnc_task_id"] == 7


def test_estop_does_not_wait_for_slow_start_and_repeats_stop_after_reply():
    entered, release = threading.Event(), threading.Event()

    class Delayed(Rpc):
        def call(self, method, payload):
            if method == "PlayTTS":
                entered.set()
                assert release.wait(3)
            return super().call(method, payload)

    bridge = live(rpc=Delayed())
    with ThreadPoolExecutor() as pool:
        future = pool.submit(post, bridge, "aimdk/tts", **TTS)
        assert entered.wait(2)
        try:
            assert post(bridge, "estop")[1]["tts_stopped"]
            assert bridge.rpc.methods == ["StopTTSTraceId"]
        finally:
            release.set()
        assert future.result() == error(409, "INTERRUPTED")
    assert bridge.rpc.methods == ["StopTTSTraceId", "PlayTTS", "StopTTSTraceId"]
    assert not bridge.health()["active_tts_trace_id"]


def test_pnc_poll_global_limit_on_threads_tasks_and_errors():
    bridge = live()
    with ThreadPoolExecutor(max_workers=8) as pool:
        replies = list(pool.map(lambda _: post(bridge, "pnc/state", task_id=7)[1], range(20)))
    assert sum(not r["cached"] for r in replies) == 1
    assert all(r["state"] == "RUNNING" and r["next_poll_in_ms"] == 5000 for r in replies)
    bridge.clock.now += 4999
    assert post(bridge, "pnc/state", task_id=7)[1]["next_poll_in_ms"] == 1
    other = post(bridge, "pnc/state", task_id=8)[1]
    assert other["cached"] and other["state"] is None and other["task_id"] == 8
    assert bridge.rpc.methods == ["ActionGetState"]
    bridge.clock.now += 1
    bridge.rpc.replies["ActionGetState"] = TimeoutError()
    assert post(bridge, "pnc/state", task_id=7)[1]["error"] == "UPSTREAM_ERROR"
    assert post(bridge, "pnc/state", task_id=7)[1]["cached"]
    assert bridge.rpc.methods == ["ActionGetState"] * 2


def test_pnc_control_matching_ids_and_terminal_state():
    bridge = live()
    for bad in (dict(payload={"task_id": 1}), dict(payload={"map_id": 2}), dict(task_id=True),
                dict(path="/rpc/unknown/PlayTTS"), dict(path="/other/PlanningNaviToGoal"),
                dict(task_id=0), dict(task_id="7")):
        assert post(bridge, "pnc/navigate", **(GOAL | bad)) == error(400, "INVALID_REQUEST")
    assert not bridge.rpc.calls
    assert post(bridge, "pnc/navigate", **GOAL)[1]["accepted"]
    assert post(bridge, "pnc/control", action="resume", task_id=6) == error(409, "TASK_NOT_ACTIVE")
    for action in ("pause", "resume"):
        assert post(bridge, "pnc/control", action=action, task_id=7)[1]["accepted"]
    bridge.rpc.replies["ActionGetState"] = {"state": "COMPLETED"}
    assert post(bridge, "pnc/state", task_id=7)[1]["state"] == "COMPLETED"
    assert bridge.health()["active_pnc_task_id"] is None
    assert bridge.rpc.methods == ["PlanningNaviToGoal", "ActionPause", "ActionResume", "ActionGetState"]
    assert post(bridge, "pnc/navigate", **GOAL)[1]["accepted"]
    cached = post(bridge, "pnc/state", task_id=7)[1]
    assert cached["cached"] and cached["state"] is None and cached["next_poll_in_ms"] == 5000
    assert bridge.rpc.methods.count("ActionGetState") == 1


@pytest.mark.parametrize("reply", [{"header": {"code": 0}}, {"header": {"code": "0"}},
                                   {"state": "CommonState_SUCCESS"}, {"code": "OK"}, {"accepted": True}])
def test_aimdk_receipts_accept_legacy_and_v33_success(reply):
    assert hdu.upstream_ok(reply)
    assert hdu.acknowledged(reply)
    assert hdu.acknowledged(reply, stop=True)


@pytest.mark.parametrize("reply", [
    {"ok": True, "header": {"code": False}}, {"ok": True, "header": None}, {"success": True, "header": {}},
    {"header": {"code": 1}, "state": "CommonState_SUCCESS"}, {"header": {"code": "0"}, "accepted": False},
    {"header": {"code": 0}, "state": "CommonState_FAILED"}, {"state": "CommonState_UNDEFINED"},
    {"state": "CommonState_SUCCESS", "code": 2}, {"header": {"code": 0}, "status": "REJECTED"},
])
def test_v33_negative_or_contradictory_receipts_never_acknowledge(reply):
    assert not hdu.acknowledged(reply) and not hdu.acknowledged(reply, stop=True)


@pytest.mark.parametrize("raw,normalized,terminal", [
    ("IDLE", "IDLE", False), ("RUNNING", "RUNNING", False), ("PAUSED", "PAUSED", False),
    ("SUCCESS", "SUCCEEDED", True), ("FAILED", "FAILED", True), ("UNDEFINED", "UNDEFINED", False),
])
def test_v33_pnc_enum_and_protobuf_uint64_task_id(raw, normalized, terminal):
    bridge = live()
    bridge.rpc.replies["PlanningNaviToGoal"] = {"state": "CommonState_SUCCESS", "task_id": "7"}
    assert post(bridge, "pnc/navigate", **GOAL)[1]["accepted"]
    bridge.rpc.replies["ActionGetState"] = {"state": "PncServiceState_" + raw, "task_id": "7"}
    state = post(bridge, "pnc/state", task_id=7)[1]
    assert state["ok"] and state["state"] == normalized
    assert state["reply"]["state"] == "PncServiceState_" + raw
    assert bridge.health()["active_pnc_task_id"] == (None if terminal else 7)
    if not terminal:
        bridge.rpc.replies["ActionCancel"] = {"task_id": "7", "state": "CommonState_SUCCESS"}
        assert post(bridge, "pnc/control", task_id=7, action="cancel")[1]["accepted"]
        assert bridge.health()["active_pnc_task_id"] is None


@pytest.mark.parametrize("raw,normalized", [
    ("InQue", "QUEUED"), ("Begin", "PLAYING"), ("Playing", "PLAYING"), ("Finished", "FINISHED"),
    ("Stopped", "ABORTED"), ("End", "FINISHED"), ("NOTInQue", "FAILED"), ("Failed", "FAILED"),
])
def test_nested_tts_status_normalizes_and_releases_only_terminal_traces(raw, normalized):
    bridge = live()
    bridge.rpc.replies["PlayTTS"] = {"header": {"code": "0"}, "trace_id": "trace"}
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    bridge.rpc.replies["GetAudioStatus"] = {
        "tts_status": {"tts_status": "TTSStatusType_" + raw, "trace_id": "trace", "text": "private"}}
    reply = get(bridge, "aimdk/tts/status?trace_id=trace")[1]
    assert reply["ok"] and reply["tts_status"] == normalized
    assert "private" not in json.dumps(reply)
    expected = "trace" if normalized in ("QUEUED", "PLAYING") else None
    assert bridge.health()["active_tts_trace_id"] == expected


def test_nested_tts_mismatches_and_unknown_states_cannot_end_a_job():
    bridge = live()
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    for response in ({"tts_status": {"trace_id": "other", "tts_status": "TTSStatusType_Finished"}},
                     {"header": {"code": 1}, "tts_status": "TTSStatusType_End"},
                     {"tts_status": "TTSStatusType_FutureState"}):
        bridge.rpc.replies["GetAudioStatus"] = response
        assert not get(bridge, "aimdk/tts/status?trace_id=trace")[1]["ok"]
        assert bridge.health()["active_tts_trace_id"] == "trace"
    bridge.rpc.replies["GetAudioStatus"] = {"tts_status": "TTSStatusType_Playing"}
    assert get(bridge, "aimdk/tts/status?trace_id=trace")[1]["tts_status"] == "PLAYING"
    bridge.rpc.replies["GetAudioStatus"] = {"tts_status": {"trace_id": "", "tts_status": "TTSStatusType_NOTInQue"}}
    assert get(bridge, "aimdk/tts/status?trace_id=trace")[1]["tts_status"] == "FINISHED"
    assert bridge.health()["active_tts_trace_id"] is None


def test_tts_media_expression_action_and_aimdk_stop():
    bridge = live()
    start_all(bridge)
    assert get(bridge, "aimdk/tts/status?trace_id=trace")[1]["tts_status"] == "PLAYING"
    assert get(bridge, "aimdk/action/status?cmd_id=cmd")[1]["status"] == "STARTED"
    assert post(bridge, "aimdk/stop", reason="operator")[1] == dict(
        ok=True, stopped_action=True, stopped_tts=True, error=None)
    assert bridge.health()["active_pnc_task_id"] == 7
    assert post(bridge, "aimdk/tts", trace_id="media", file_name="intro.wav")[1]["accepted"]
    assert "PlayMediaFile" in bridge.rpc.methods
    bridge.rpc.replies["GetAudioStatus"] = {"tts_status": "FINISHED"}
    assert get(bridge, "aimdk/tts/status?trace_id=media")[1]["tts_status"] == "FINISHED"
    assert not bridge.health()["active_tts_trace_id"]
    assert post(bridge, "aimdk/expression", **EXPRESSION)[1]["status"] == "STARTED"
    bridge.rpc.replies["ActionStatus"] = {"status": "COMPLETED"}
    assert get(bridge, "aimdk/action/status?cmd_id=face")[1]["status"] == "COMPLETED"
    assert not bridge.health()["active_action_cmd_id"]
    assert post(bridge, "aimdk/action", cmd_id="a", kind="checkin_gesture", gesture_target="desk")[1]["ok"]
    assert bridge.rpc.calls[-1][1]["resource_id"] == 40


def test_unmapped_resources_and_required_clearance_never_forwarded():
    bridge = live()
    for bad in (dict(action_id="unknown"), dict(resource_id=11)):
        assert post(bridge, "aimdk/action", **(ACTION | bad)) == error(409, "RESOURCE_UNMAPPED")
    dance = dict(cmd_id="dance", kind="dance", dance_id="demo", require_clearance_2m=False)
    assert post(bridge, "aimdk/action", **dance)[1]["clearance"] == UNAVAILABLE
    bridge.sensor.update("scan", SimpleNamespace(ranges=[1.999]))
    assert post(bridge, "aimdk/action", **dance)[1]["error"] == "CLEARANCE_BLOCKED"
    checked = ACTION | {"require_clearance_2m": True}
    assert post(bridge, "aimdk/action", **checked)[1]["error"] == "CLEARANCE_BLOCKED"
    assert not bridge.rpc.calls
    bridge.sensor.update("scan", SimpleNamespace(ranges=[2.1]))
    assert post(bridge, "aimdk/action", **dance)[1]["accepted"]
    assert bridge.rpc.methods == ["Dance"]


def test_telemetry_fields_and_missing_data_fail_closed():
    bridge = live()
    telemetry = get(bridge, "telemetry")[1]
    assert abs(telemetry.pop("timestamp_ms") - time.time() * 1000) < 1000
    assert telemetry == SAFE
    bridge.rpc.replies["Telemetry"] = TimeoutError()
    snapshot = get(bridge, "telemetry")[1]
    assert not snapshot["ok"] and not snapshot["stationary"] and not snapshot["motion_free"]
    assert snapshot["blockers"] == ["TELEMETRY_UNAVAILABLE"]


def test_normalized_telemetry_does_not_refresh_a_stale_sample_or_fill_unknowns():
    bridge = live()
    bridge.rpc.replies["Telemetry"] = {"data": SAFE | {"timestamp_ms": 1}}
    sample = bridge.telemetry()
    assert not sample["ok"] and sample["blockers"] == ["TELEMETRY_STALE"]
    assert sample["pose"] is sample["stationary"] is sample["estop"] is None
    bridge.rpc.replies["Telemetry"] = {"data": {"stationary": True, "motion_free": True, "charging": 0}}
    sample = bridge.telemetry()
    assert sample["stationary"] and sample["motion_free"]
    assert sample["charging"] is sample["estop"] is sample["alerts"] is None
    assert {"ALERTS_UNAVAILABLE", "ESTOP_UNAVAILABLE", "CHARGING_UNAVAILABLE"} <= set(sample["blockers"])


def odometry(linear=0., angular=0.):
    header = SimpleNamespace(frame_id="map", stamp=SimpleNamespace(sec=10, nanosec=0))
    q = SimpleNamespace(x=0., y=0., z=math.sqrt(.5), w=math.sqrt(.5))
    pose = SimpleNamespace(position=SimpleNamespace(x=2., y=-1.), orientation=q)
    twist = SimpleNamespace(linear=SimpleNamespace(x=linear, y=0., z=0.),
                            angular=SimpleNamespace(x=0., y=0., z=angular))
    return SimpleNamespace(header=header, pose=SimpleNamespace(pose=pose), twist=SimpleNamespace(twist=twist))


def wrapper(body):
    # Header.timestamp.seconds = 10. ROS octet arrays can arrive as single-byte strings.
    data = b"\x0a\x04\x12\x02\x08\x0a" + body
    return SimpleNamespace(serialization_type="pb", data=[bytes([b]) for b in data])


def pack(value, extra=b""):
    body = b"\x3d" + struct.pack("<f", value) + b"\x70\x01" + extra
    return b"\x1a" + bytes([len(body)]) + body


def telemetry_rpc(monkeypatch):
    replies = {
        "GetCurrentWorkingMap": {"header": {"code": "0"}, "data": {"map_id": "17", "map_uuid": "private"}},
        "GetAction": {"header": {"code": 0}, "info": {"current_action": "MotionControlAction_PASSIVE",
                                                      "status": "MotionControlActionStatus_RUNNING"}},
        "GetAlertList": {"data": {"alerts": []}},
    }
    rpc = hdu.HttpRpc()

    def call(method, payload):
        assert payload == {}
        return replies[method]

    monkeypatch.setattr(rpc, "call", call)
    return hdu.Bridge(rpc, clock=Clock()), replies


def test_real_telemetry_joins_three_ros_sources_and_three_rpc_projections(monkeypatch):
    bridge, replies = telemetry_rpc(monkeypatch)
    for topic, msg in ((hdu.ODOM_TOPIC, odometry()),
                       (hdu.BMS_TOPIC, wrapper(pack(79.9, b"\x68\x01") + pack(100))),
                       (hdu.ESTOP_TOPIC, wrapper(b"\x12\x00"))):
        bridge.ros.receive(topic, msg, 10_100_000_000)
    bridge.clock.now += 400
    snapshot = get(bridge, "telemetry")[1]
    assert snapshot["pose"] == dict(x=2., y=-1., yaw=pytest.approx(math.pi / 2), floor="1F")
    assert snapshot["ok"] and snapshot["stationary"] and snapshot["localization_ok"]
    assert snapshot["battery_pct"] == [79, 100] and snapshot["charging"] is True
    assert snapshot["map_id"] == "17" and snapshot["motion_action"] == "MotionControlAction_PASSIVE"
    assert snapshot["motion_free"] is False and snapshot["estop"] is False
    assert snapshot["alerts"] == snapshot["blockers"] == []
    assert "private" not in json.dumps(snapshot)
    bridge.clock.now += 1
    replies["GetAction"]["info"]["current_action"] = "MotionControlAction_MOTION"
    stale = bridge.telemetry()
    assert stale["motion_free"] is True and stale["map_id"] == "17"
    assert all(stale[k] is None for k in ("pose", "localization_ok", "stationary", "estop", "battery_pct", "charging"))
    assert set(stale["blockers"]) == {"ODOMETRY_STALE", "ESTOP_STALE", "BMS_STALE"}


def test_missing_and_stale_rpc_fields_never_hide_alerts_or_fabricate_safety(monkeypatch):
    bridge, replies = telemetry_rpc(monkeypatch)
    replies["GetCurrentWorkingMap"]["header"]["timestamp"] = {"ms_since_epoch": "42"}
    replies["GetAction"]["header"]["code"] = 1
    replies["GetAlertList"]["data"]["alerts"] = [{"code": "LOW", "message": "private"}, {"msg": "private"}]
    snapshot = bridge.telemetry()
    assert snapshot["alerts"] == [{"code": "LOW"}, {"code": "HDS_ALERT"}]
    assert snapshot["motion_action"] is snapshot["motion_free"] is snapshot["map_id"] is None
    assert set(snapshot["blockers"]) == {"MAP_STALE", "MOTION_UNAVAILABLE", "ODOMETRY_UNAVAILABLE",
                                         "BMS_UNAVAILABLE", "ESTOP_UNAVAILABLE"}
    replies["GetAlertList"] = {"data": {}}
    snapshot = bridge.telemetry()
    assert not snapshot["ok"] and snapshot["alerts"] is snapshot["estop"] is None
    assert "ALERTS_UNAVAILABLE" in snapshot["blockers"]
    assert post(bridge, "estop")[1]["estop_latched"]
    assert bridge.telemetry()["estop"] is True


def test_odom_filters_frame_nonfinite_quaternion_and_missing_velocities():
    feed = hdu.RosTelemetry(Clock())
    for linear, angular, expected in ((.02, -.05, True), (.021, 0., False), (0., -.06, False),
                                      (math.nan, 0., None)):
        feed.receive(hdu.ODOM_TOPIC, odometry(linear, angular), 10_000_000_000)
        assert feed.snapshot()["stationary"] is expected
    assert "VELOCITY_UNAVAILABLE" in feed.snapshot()["blockers"]
    for change in ("frame", "rotation", "future", "position"):
        msg = odometry()
        if change == "frame":
            msg.header.frame_id = "odom"
        elif change == "rotation":
            msg.pose.pose.orientation.w = 0.
        elif change == "position":
            msg.pose.pose.position.y = math.inf
        else:
            msg.header.stamp.nanosec = 1
        feed.receive(hdu.ODOM_TOPIC, msg, 10_000_000_000)
        assert "pose" not in feed.snapshot() and "ODOMETRY_INVALID" in feed.snapshot()["blockers"]


def test_bms_proto3_defaults_unknown_slots_and_corrupt_wrappers():
    feed = hdu.RosTelemetry(Clock())
    feed.receive(hdu.BMS_TOPIC, wrapper(pack(60) + pack(70)), 10_000_000_000)
    assert feed.snapshot()["charging"] is False
    feed.receive(hdu.BMS_TOPIC, wrapper(pack(60, b"\x48\x01") + pack(101)), 10_000_000_000)
    assert feed.snapshot()["charging"] is True and feed.snapshot()["battery_pct"] == [60, None]
    assert "BATTERY_1_UNAVAILABLE" in feed.snapshot()["blockers"]
    feed.receive(hdu.BMS_TOPIC, wrapper(pack(60) + b"\x1a\x00"), 10_000_000_000)
    assert feed.snapshot()["charging"] is None
    for msg in (wrapper(pack(20)), wrapper(b"\x1a\x06"), wrapper(b"\x80" * 12),
                SimpleNamespace(serialization_type="json", data=b"{}")):
        feed.receive(hdu.BMS_TOPIC, msg, 10_000_000_000)
        assert "battery_pct" not in feed.snapshot() and "BMS_INVALID" in feed.snapshot()["blockers"]


@pytest.mark.parametrize("data", [b"\x08\x01", b"\x98\x01\x01", b"\xa0\x01\x01", b"\xa8\x01\x01",
                                  b"\x10\x01", b"\x10\x02", b"\x10\x13"])
def test_estop_includes_all_stop_flags_and_reasons(data):
    feed = hdu.RosTelemetry(Clock())
    feed.receive(hdu.ESTOP_TOPIC, wrapper(b"\x12" + bytes([len(data)]) + data), 10_000_000_000)
    assert feed.snapshot()["estop"] is True
    for malformed in (b"", b"\x12\x02\x08\x02", b"\x12\x04\x08\x01\x08\x00", b"\x12\x01\x08"):
        feed.receive(hdu.ESTOP_TOPIC, wrapper(malformed), 10_000_000_000)
        assert "estop" not in feed.snapshot() and "ESTOP_INVALID" in feed.snapshot()["blockers"]


def test_v33_default_routes_do_not_infer_rc_writes():
    routes = hdu.HttpRpc().routes
    assert routes["GetCurrentWorkingMap"] == (
        "10.42.10.11", 50807, "/rpc/aimdk.protocol.MappingService/GetCurrentWorkingMap")
    for name in ("SelectDanceType", "PlayMotion", "PauseMotion", "ResumeMotion", "StopMotion"):
        assert routes[name] == ("10.42.10.12", 56322, "/rpc/aimdk.protocol.MotionControlMotionService/" + name)
    for name in ("PlayerEmoticon", "PlayerMotion", "Expression", "Action", "Dance"):
        assert name not in routes
    bridge = live(rpc=hdu.HttpRpc(connect=lambda *a, **kw: pytest.fail("unexpected upstream write")))
    assert post(bridge, "aimdk/action", **ACTION) == error(409, "RESOURCE_UNMAPPED")


def test_laserscan_self_range_invalid_empty_and_age_boundary():
    bridge = live()
    assert get(bridge, "clearance") == (200, UNAVAILABLE)
    scan = SimpleNamespace(ranges=[0.35, -4, 0, float("inf"), float("nan"), 0.36, 1.75, 3, 11],
                           range_min=0.4, range_max=10)
    bridge.sensor.update("scan", scan, source="/scan")
    bridge.clock.now += 500
    assert get(bridge, "clearance?radius_m=2.0")[1] == dict(
        ok=True, clearance_ok=False, min_obstacle_m=1.75, age_ms=500, source="/scan",
        reason="CLEARANCE_BLOCKED", sample_count=2)
    assert get(bridge, "clearance?radius_m=1.5")[1]["clearance_ok"]
    bridge.clock.now += 1
    assert get(bridge, "clearance") == (200, UNAVAILABLE)
    for readings in ([0.35, float("-inf"), -1], [], [float("nan")]):
        bridge.sensor.update("scan", SimpleNamespace(ranges=[2.5]))
        bridge.sensor.update("scan", SimpleNamespace(ranges=readings))
        assert get(bridge, "clearance") == (200, UNAVAILABLE)
    for radius in ("0", "-1", "", "NaN", "inf", "1&radius_m=2", "no"):
        assert get(bridge, "clearance?radius_m=" + radius) == error(400, "INVALID_REQUEST")


def test_ros_acquisition_age_wrong_frame_and_future_rejected():
    sensor = hdu.ClearanceSensor(clock=Clock())
    stamp = SimpleNamespace(sec=10, nanosec=0)
    header = SimpleNamespace(frame_id="base_link", stamp=stamp)
    scan = SimpleNamespace(header=header, ranges=[3.0])
    sensor.update_ros("scan", scan, "/scan", "base_link", 10_400_000_000)
    assert sensor.report()["age_ms"] == 400
    sensor.clock.now += 101
    assert sensor.report() == UNAVAILABLE
    for frame, ns in (("map", 10_000_000_000), ("base_link", 10_500_000_001),
                      ("base_link", 9_999_999_999)):
        sensor.update("scan", scan)
        sensor.update_ros("scan", scan, "/scan", frame, ns)
        assert sensor.report() == UNAVAILABLE


def cloud(points, *, big=False):
    # Each row has two padded points with reordered fields, followed by row padding.
    assert len(points) % 2 == 0
    data = bytearray()
    for index, (x, y, z) in enumerate(points):
        data.extend(struct.pack((">" if big else "<") + "ffff", z, y, 99.0, x))
        if index % 2:
            data.extend(b"row!")
    fields = [SimpleNamespace(name=name, offset=offset, datatype=7, count=1)
              for name, offset in zip("xyz", (12, 4, 0))]
    return SimpleNamespace(width=2, height=len(points) // 2, row_step=36, point_step=16,
                           fields=fields, is_bigendian=big, data=data)


@pytest.mark.parametrize("big", [False, True])
def test_cloud_xyz_signed_coordinates_padding_endianness_and_filtering(big):
    sensor = hdu.ClearanceSensor(z_min=0.2, z_max=1.7, clock=Clock())
    message = cloud([(0.1, 0.1, 1), (0.35, 0, 1), (-1.2, -0.9, 0.9), (3, 4, 1),
                     (0.45, 0, 0), (0.4, 0, 2), (float("nan"), 0, 1), (1, float("inf"), 1),
                     (1, 0, float("nan")), (0.8, 0, -2)], big=big)
    sensor.update("pointcloud", message, source="/points")
    result = sensor.report()
    assert result["source"] == "/points" and result["sample_count"] == 2
    assert result["min_obstacle_m"] == pytest.approx(1.5)
    assert not result["clearance_ok"]
    sensor.clock.now += 501
    assert sensor.report() == UNAVAILABLE


def test_corrupt_cloud_discards_previous_good_sample():
    sensor = hdu.ClearanceSensor(clock=Clock())
    valid = cloud([(4, 1, 1), (2, 0, 0.5)])
    for key, value in (("row_step", 31), ("fields", valid.fields[:2]), ("data", valid.data[:-1]),
                       ("width", 0), ("point_step", 8)):
        sensor.update("pointcloud", valid)
        assert sensor.report()["clearance_ok"]
        sensor.update("pointcloud", SimpleNamespace(**(vars(valid) | {key: value})))
        assert sensor.report() == UNAVAILABLE
    valid.fields[0].datatype = 8
    sensor.update("pointcloud", valid)
    assert sensor.report() == UNAVAILABLE
    sensor.update("pointcloud", cloud([]))
    assert sensor.report() == UNAVAILABLE


def test_real_json_adapter_uses_fixed_routes_and_closes_connections():
    calls = []

    class Connection:
        def __init__(self, host, port, timeout):
            calls.append((host, port, timeout))

        def request(self, method, path, body, headers):
            calls.append((method, path, json.loads(body), headers))

        def getresponse(self):
            return SimpleNamespace(status=200, read=lambda size: b'{"accepted":true}')

        def close(self):
            calls.append("closed")

    rpc = hdu.HttpRpc({"PlanningNaviToGoal": "http://10.42.10.11:53176/confirmed/goal"}, connect=Connection)
    bridge = live(rpc=rpc)
    assert post(bridge, "pnc/navigate", **(GOAL | {"path": "/confirmed/goal"}))[1]["accepted"]
    assert calls == [("10.42.10.11", 53176, 0.4),
                     ("POST", "/confirmed/goal", GOAL["payload"], {"Content-Type": "application/json"}),
                     "closed"]
    assert post(bridge, "aimdk/expression", **EXPRESSION) == error(409, "RESOURCE_UNMAPPED")
    for url in ("http://example.org:80/x", "http://127.0.0.1:80/x", "https://10.42.10.11:44/x"):
        with pytest.raises(ValueError):
            hdu.HttpRpc({"ActionCancel": url})


def test_standalone_zipapp_manifest_import_and_cli(tmp_path):
    program = package.build(tmp_path)
    assert program.name == "hdu-live-bridge.pyz"
    digest = hashlib.sha256(program.read_bytes()).hexdigest()
    assert (tmp_path / "SHA256SUMS").read_bytes() == f"{digest}  {program.name}\n".encode()
    with ZipFile(program) as archive:
        assert set(archive.namelist()) == {"__main__.py", "hdu_bridge.py"}
        assert archive.testzip() is None
        assert b"\r" not in archive.read("hdu_bridge.py")
    for path in (LIVE / "hdu_bridge.py", LIVE / "package_bridge.py", Path(__file__)):
        source = path.read_bytes()
        assert b"\r" not in source
        ast.parse(source, feature_version=(3, 11))
    python = [sys.executable, "-I", "-S", "-B"]

    def run(*args):
        return subprocess.run([*python, *args], cwd=tmp_path, check=True, timeout=10,
                              capture_output=True, text=True).stdout

    assert "--allow-motion" in run(str(program), "--help")
    assert "--scan-topic" in run(str(LIVE / "hdu_bridge.py"), "--help")
    assert "CLEARANCE_UNAVAILABLE" in run(
        "-c", "import sys; sys.path.insert(0, sys.argv[1]); import hdu_bridge as h; "
        "assert 'rclpy' not in sys.modules; print(h.Bridge().sensor.report())", str(program))
    run(str(LIVE / "package_bridge.py"), "another")
    assert (tmp_path / "another" / program.name).read_bytes() == program.read_bytes()
    with pytest.raises(FileExistsError):
        package.build(tmp_path)


def test_zipapp_runs_offline_without_ros_or_token(tmp_path):
    program = package.build(tmp_path)
    env = os.environ.copy()
    env.pop("HOTEL_HDU_BRIDGE_TOKEN", None)
    process = subprocess.Popen(
        [sys.executable, "-I", "-S", "-B", str(program), "--scan-topic", "/scan"],
        cwd=tmp_path, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 5
        while True:
            if process.poll() is not None:
                pytest.fail(process.communicate()[1].decode(errors="replace"))
            conn = HTTPConnection(*hdu.ADDRESS, timeout=1)
            try:
                conn.request("GET", BASE + "clearance")
                response = conn.getresponse()
                assert response.status == 200 and json.loads(response.read()) == UNAVAILABLE
                break
            except ConnectionRefusedError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.05)
            finally:
                conn.close()
        assert process.poll() is None
    finally:
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=5)
