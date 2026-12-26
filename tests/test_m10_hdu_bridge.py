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
from unittest.mock import Mock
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
TTS_RPC = {k: v for k, v in TTS.items() if k not in ("lang", "speed")}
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


@pytest.mark.parametrize("flags", [{"is_sucess": True}, {"is_success": True},
                                   {"is_sucess": True, "is_success": True}])
@pytest.mark.parametrize("suffix", ["", "_A-0_7"])
def test_native_tts_payload_and_receipt_keep_the_callers_trace(flags, suffix):
    bridge = live()
    trace = "item:3.test"
    bridge.rpc.replies["PlayTTS"] = {**flags, "trace_id": trace + suffix, "error_message": "",
                                     "domain": "nanhu", "text": "短句"}
    status, reply = post(bridge, "aimdk/tts", trace_id=trace, text="短句", lang="zh", speed=1.0,
                         ignored="not forwarded")
    assert status == 200 and reply["accepted"] and reply["trace_id"] == trace
    assert bridge.rpc.calls == [("PlayTTS", dict(trace_id=trace, text="短句", domain="nanhu",
                                                priority_level="INTERACTION_L6", is_interrupted=False))]
    bridge.rpc.replies["GetAudioStatus"] = {"trace_id": trace, "tts_status": {
        "tts_status": "TTSStatusType_End", "trace_id": trace + suffix, "error_message": ""}}
    result = get(bridge, "aimdk/tts/status?trace_id=" + trace)[1]
    assert result["tts_status"] == "FINISHED" and result["trace_id"] == trace
    assert bridge.rpc.calls[-1] == ("GetAudioStatus", {"trace_id": trace + suffix})
    assert bridge.health()["active_tts_trace_id"] is None


@pytest.mark.parametrize("bad", [
    {"is_sucess": False}, {"is_success": False}, {"is_success": 1}, {"is_sucess": "true"},
    {"error_message": "private"}, {"error_message": None}, {"domain": "other"}, {"text": "other"},
    {"trace_id": "traceX"}, {"trace_id": "trace_"}, {"trace_id": "trace_/bad"},
    {"trace_id": "trace_" + "x" * 97}, {"trace_id": None}, {"trace_id": "other_trace"},
])
def test_vendor_tts_bad_receipt_stops_only_the_requested_id_without_replay(bad):
    bridge = live()
    bridge.rpc.replies["PlayTTS"] = {"is_sucess": True, "trace_id": "trace", **bad}
    assert post(bridge, "aimdk/tts", **TTS) == error(502, "UPSTREAM_UNCONFIRMED")
    assert bridge.rpc.calls == [("PlayTTS", TTS_RPC), ("StopTTSTraceId", {"trace_id": "trace"})]
    assert bridge.health()["active_tts_trace_id"] is None


@pytest.mark.parametrize("receipt", [
    {"header": {"code": "0"}, "trace_id": "trace", "domain": "hotel", "text": "欢迎"},
    {"is_success": True, "domain": "hotel", "text": "欢迎"},
    {"is_sucess": True, "trace_id": "trace", "ok": False},
])
def test_native_receipt_needs_trace_and_positive_application_ack(receipt):
    bridge = live()
    bridge.rpc.replies["PlayTTS"] = receipt
    _, result = post(bridge, "aimdk/tts", **TTS)
    assert not result["ok"] and bridge.rpc.methods.count("PlayTTS") == 1
    assert bridge.health()["active_tts_trace_id"] is None


def test_non_boolean_interruption_is_not_forwarded_and_media_remains_unchanged():
    bridge = live()
    assert post(bridge, "aimdk/tts", **(TTS | {"is_interrupted": "false"})) == error(400, "INVALID_REQUEST")
    media = {"trace_id": "clip", "file_name": "intro.wav"}
    assert post(bridge, "aimdk/tts", **media)[1]["accepted"]
    assert bridge.rpc.calls == [("PlayMediaFile", media)]


def test_tts_stop_accepts_vendor_flags_and_exact_bound_suffix_only():
    bridge = live()
    bridge.rpc.replies["PlayTTS"] = {"is_sucess": True, "trace_id": "trace_s1"}
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    for bad in ({"trace_id": "trace_s2"}, {"is_success": False}, {"error_message": "private"}):
        bridge.rpc.replies["StopTTSTraceId"] = {"is_sucess": True, "trace_id": "trace_s1", **bad}
        assert not post(bridge, "aimdk/tts/stop", trace_id="trace")[1]["stopped"]
        assert bridge.health()["active_tts_trace_id"] == "trace"
    bridge.rpc.replies["StopTTSTraceId"] = {"is_success": True, "trace_id": "trace_s1", "error_message": ""}
    assert post(bridge, "aimdk/tts/stop", trace_id="trace")[1]["stopped"]
    assert all(payload == {"trace_id": "trace"} for method, payload in bridge.rpc.calls if method == "StopTTSTraceId")
    assert bridge.health()["active_tts_trace_id"] is None


@pytest.mark.parametrize("sequence,expected", [
    (["NOTInQue", "InQue", "Begin", "Playing", "End"], ["STARTED", "QUEUED", "PLAYING", "PLAYING", "FINISHED"]),
    (["NOTInQue", "End"], ["STARTED", "FINISHED"]),
    (["NOTInQue", "Playing", "NOTInQue"], ["STARTED", "PLAYING", "FINISHED"]),
    (["InQue", "NOTInQue", "End"], ["QUEUED", "STARTED", "FINISHED"]),
    (["Begin", "Stop"], ["PLAYING", "ABORTED"]),
    (["Error"], ["FAILED"]),
])
def test_tts_async_enqueue_and_short_phrase_are_polled_without_resending(sequence, expected):
    bridge = live()
    bridge.rpc.replies["PlayTTS"] = {"is_sucess": True, "trace_id": "trace_s1"}
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    for index, (name, state) in enumerate(zip(sequence, expected)):
        assert lease(bridge)[0] == 200
        bridge.rpc.replies["GetAudioStatus"] = {"tts_status": {
            "trace_id": "" if name == "NOTInQue" else "trace_s1", "tts_status": "TTSStatusType_" + name}}
        result = get(bridge, "aimdk/tts/status?trace_id=trace")[1]
        assert result["ok"] and result["tts_status"] == state
        assert result["reply"]["tts_status"]["tts_status"] == "TTSStatusType_" + name
        assert bridge.health()["active_tts_trace_id"] == ("trace" if index + 1 < len(sequence) else None)
        bridge.clock.now += 1100
    assert bridge.rpc.methods == ["PlayTTS"] + ["GetAudioStatus"] * len(sequence)
    subsequent = "trace" if sequence[0] == "NOTInQue" else "trace_s1"
    assert [payload["trace_id"] for _, payload in bridge.rpc.calls[1:]] == (
        ["trace_s1"] + [subsequent] * (len(sequence) - 1))


def test_unobserved_tts_never_claims_playback_and_preserves_stop_target():
    bridge = live()
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    bridge.rpc.replies["GetAudioStatus"] = {"tts_status": {"tts_status": "TTSStatusType_NOTInQue"}}
    for _ in range(7):
        assert lease(bridge)[0] == 200
        assert get(bridge, "aimdk/tts/status?trace_id=trace")[1]["tts_status"] == "STARTED"
        assert post(bridge, "aimdk/tts", **TTS) == error(409, "CHANNEL_BUSY")
        bridge.clock.now += 1100
    assert get(bridge, "aimdk/tts/status?trace_id=trace") == error(502, "TTS_END_UNCONFIRMED")
    assert bridge.health()["active_tts_trace_id"] == "trace"
    assert post(bridge, "aimdk/tts/stop", trace_id="trace")[1]["stopped"]
    assert bridge.rpc.methods == ["PlayTTS"] + ["GetAudioStatus"] * 8 + ["StopTTSTraceId"]


@pytest.mark.parametrize("found", ["trace", "trace_s1"])
def test_tts_lookup_uses_only_bound_ids_and_pins_the_one_with_queue_evidence(found):
    bridge = live()
    bridge.rpc.replies["PlayTTS"] = {"is_sucess": True, "trace_id": "trace_s1"}
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    lookups = ["trace_s1", "trace"]
    if found == "trace_s1":
        lookups.append("trace_s1")
    observations = ["NOTInQue"] * (len(lookups) - 1) + ["InQue", "NOTInQue", "NOTInQue", "Begin", "NOTInQue"]
    for position, name in enumerate(observations):
        assert lease(bridge)[0] == 200
        bridge.rpc.replies["GetAudioStatus"] = {"tts_status": {
            "trace_id": "" if name == "NOTInQue" else found, "tts_status": "TTSStatusType_" + name}}
        result = get(bridge, "aimdk/tts/status?trace_id=trace")[1]
        assert result["ok"] and result["trace_id"] == "trace"
        assert (result["tts_status"] == "FINISHED") == (position == len(observations) - 1)
        bridge.clock.now += 1100
    assert bridge.rpc.methods == ["PlayTTS"] + ["GetAudioStatus"] * len(observations)
    assert [body["trace_id"] for _, body in bridge.rpc.calls[1:]] == lookups + [found] * 4
    assert bridge.health()["active_tts_trace_id"] is None


def test_tts_echo_lookup_does_not_change_the_stop_target_or_accept_a_different_suffix():
    bridge = live()
    bridge.rpc.replies["PlayTTS"] = {"is_success": True, "trace_id": "trace_bound"}
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    bridge.rpc.replies["GetAudioStatus"] = {"tts_status": {"tts_status": "TTSStatusType_NOTInQue"}}
    for _ in range(2):
        assert get(bridge, "aimdk/tts/status?trace_id=trace")[1]["tts_status"] == "STARTED"
        bridge.clock.now += 1100
    bridge.rpc.replies["GetAudioStatus"] = {"tts_status": {
        "trace_id": "trace_other", "tts_status": "TTSStatusType_End"}}
    assert get(bridge, "aimdk/tts/status?trace_id=trace") == error(502, "UPSTREAM_ERROR")
    assert bridge.rpc.calls[-1] == ("GetAudioStatus", {"trace_id": "trace_bound"})
    assert post(bridge, "aimdk/tts/stop", trace_id="trace")[1]["stopped"]
    assert bridge.rpc.calls[-1] == ("StopTTSTraceId", {"trace_id": "trace"})


def test_http_tts_poll_cache_never_counts_a_cached_absence_as_an_observation(monkeypatch):
    rpc = hdu.HttpRpc()
    adapter = Rpc()
    adapter.replies["GetAudioStatus"] = {"tts_status": {"tts_status": "TTSStatusType_NOTInQue"}}
    monkeypatch.setattr(rpc, "call", adapter.call)
    bridge = live(rpc=rpc)
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    assert get(bridge, "aimdk/tts/status?trace_id=trace")[1]["tts_status"] == "STARTED"
    bridge.clock.now += 4999
    for _ in range(10):
        assert get(bridge, "aimdk/tts/status?trace_id=trace")[1]["cached"]
    assert lease(bridge)[1]["ok"]
    bridge.clock.now += 1
    adapter.replies["GetAudioStatus"] = {"tts_status": {"tts_status": "TTSStatusType_End", "trace_id": "trace"}}
    assert get(bridge, "aimdk/tts/status?trace_id=trace")[1]["tts_status"] == "FINISHED"
    assert adapter.methods == ["PlayTTS", "GetAudioStatus", "GetAudioStatus"]


def test_http_short_tts_uses_echo_in_first_playback_window_then_confirms_exit(monkeypatch):
    rpc, adapter = hdu.HttpRpc(), Rpc()
    monkeypatch.setattr(rpc, "call", adapter.call)
    bridge = live(rpc=rpc)
    adapter.replies["PlayTTS"] = {"is_sucess": True, "trace_id": "trace_A3"}
    adapter.replies["GetAudioStatus"] = {"tts_status": {
        "tts_status": "TTSStatusType_Playing", "trace_id": "trace_A3"}}
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    path = "aimdk/tts/status?trace_id=trace"
    assert get(bridge, path)[1]["cached"] and adapter.methods == ["PlayTTS"]
    bridge.clock.now += 780
    assert get(bridge, path)[1]["tts_status"] == "PLAYING"
    bridge.clock.now += 3000
    assert lease(bridge)[1]["ok"]
    adapter.replies["GetAudioStatus"] = {"tts_status": {
        "tts_status": "TTSStatusType_NOTInQue", "trace_id": ""}}
    bridge.clock.now += 1999
    assert get(bridge, path)[1]["cached"]
    bridge.clock.now += 1
    result = get(bridge, path)[1]
    assert result["trace_id"] == "trace" and result["tts_status"] == "FINISHED"
    assert bridge.health()["active_tts_trace_id"] is None
    assert adapter.calls == [("PlayTTS", TTS_RPC)] + [("GetAudioStatus", {"trace_id": "trace_A3"})] * 2
    # Starting a subsequent short trace must not reset the 5 s HTTP budget.
    adapter.replies["PlayTTS"] = {"is_sucess": True, "trace_id": "next_A3"}
    assert post(bridge, "aimdk/tts", **(TTS | {"trace_id": "next"}))[1]["accepted"]
    bridge.clock.now += 1000
    assert get(bridge, "aimdk/tts/status?trace_id=next")[1]["cached"]
    assert adapter.methods.count("GetAudioStatus") == 2


@pytest.mark.parametrize("field", ["top", "nested"])
def test_tts_error_message_overrides_end_without_leaking_diagnostics(field):
    bridge = live()
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    data = {"tts_status": {"tts_status": "TTSStatusType_End", "trace_id": "trace"}}
    (data if field == "top" else data["tts_status"])["error_message"] = "private"
    bridge.rpc.replies["GetAudioStatus"] = data
    result = get(bridge, "aimdk/tts/status?trace_id=trace")[1]
    assert result["tts_status"] == "FAILED" and "private" not in json.dumps(result)
    assert bridge.health()["active_tts_trace_id"] is None


@pytest.mark.parametrize("raw,normalized", [
    ("InQue", "QUEUED"), ("Begin", "PLAYING"), ("Playing", "PLAYING"), ("Finished", "FINISHED"),
    ("Stopped", "ABORTED"), ("End", "FINISHED"), ("NOTInQue", "STARTED"), ("Failed", "FAILED"),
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
    expected = "trace" if normalized in ("QUEUED", "PLAYING", "STARTED") else None
    assert bridge.health()["active_tts_trace_id"] == expected


def test_nested_tts_mismatches_and_unknown_states_cannot_end_a_job():
    bridge = live()
    assert post(bridge, "aimdk/tts", **TTS)[1]["accepted"]
    for response in ({"tts_status": {"trace_id": "other", "tts_status": "TTSStatusType_Finished"}},
                     {"trace_id": "other", "tts_status": {"trace_id": "trace", "tts_status": "TTSStatusType_End"}},
                     {"tts_status": {"trace_id": "trace_unbound", "tts_status": "TTSStatusType_End"}},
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


HEART = dict(cmd_id="heart", kind="action", action_id="hand_heart", resource_id="v31_heart_pose")
WAVE_GESTURE = dict(cmd_id="wave-gesture", kind="checkin_gesture", gesture_target="wave_hands",
                    resource_id="v32_danhui_Skeleton0_ta")
SHORT_DANCE = dict(cmd_id="dance", kind="dance", dance_id="short", resource_id="灵创-简单动作")


def wrapper(body):
    # Header.timestamp.seconds = 10. ROS octet arrays can arrive as single-byte strings.
    data = b"\x0a\x04\x12\x02\x08\x0a" + body
    return SimpleNamespace(serialization_type="pb", data=[bytes([b]) for b in data])


def mc_frame(ms, *, running=False, dancing=False, paused=False, dance_name=SHORT_DANCE["resource_id"],
             motion_name=HEART["resource_id"], progress=None, duration=None, raw_dance=None, raw_motion=None):
    def block(tag, value):
        return bytes([tag, len(value)]) + value

    stamp = b"\x18" + hdu.ros_rpc._varint(ms)
    dance = (b"\x08\x01" if dancing else b"") + block(18, dance_name.encode())
    if progress is not None:
        dance += b"\x19" + struct.pack("<d", progress)
    if duration is not None:
        dance += b"\x21" + struct.pack("<d", duration)
    motion = (b"\x08\x01" if running else b"") + (b"\x10\x01" if paused else b"")
    motion += block(26, motion_name.encode())
    data = (block(10, block(18, stamp)) + block(26, dance if raw_dance is None else raw_dance)
            + block(66, motion if raw_motion is None else raw_motion))
    return SimpleNamespace(serialization_type="pb", data=data)


def mc_update(bridge, advance=100, **kwargs):
    bridge.clock.now += advance
    ms = bridge.clock.now
    bridge.ros.receive(hdu.MOTION_TOPIC, mc_frame(ms, **kwargs), ms * 10**6)


def ack_interrupt(bridge, rpc):
    def call(method, payload):
        reply = rpc.call(method, payload)
        if method == "SetMotionInterrupt":
            mc_update(bridge, 10)
        return reply

    return call


def test_mc_info_descriptor_defaults_stamped_doubles_and_idle_resource_names():
    feed = hdu.RosTelemetry(Clock())
    sample = mc_frame(10000, progress=.625, duration=14.6)
    sample.data = [bytes([b]) for b in sample.data]
    feed.receive(hdu.MOTION_TOPIC, sample, 10_000_000_000)
    assert feed.motion() == dict(motion_running=False, motion_paused=False, motion_name=HEART["resource_id"],
                                 is_dancing=False, dance_name=SHORT_DANCE["resource_id"],
                                 dance_progress=.625, dance_duration=14.6)
    feed.clock.now += 501
    assert feed.motion() is None and "MOTION_INFO_STALE" in feed.snapshot()["blockers"]
    feed.receive(hdu.MOTION_TOPIC, mc_frame(10501, raw_dance=b"", raw_motion=b""), 10_501_000_000)
    assert feed.motion()["dance_progress"] is None
    assert feed.motion()["is_dancing"] is feed.motion()["motion_running"] is False


@pytest.mark.parametrize("sample", [
    None, wrapper(b""), wrapper(b"\x1a\x00"), wrapper(b"\x42\x00"), wrapper(b"\x1a\x00\x42\x00\x42\x00"),
    wrapper(b"\x1a\x00\x42\x02\x08"), mc_frame(10000, raw_dance=b"\x08\x02"),
    mc_frame(10000, raw_motion=b"\x08\x01\x08\x00"), mc_frame(10000, raw_motion=b"\x08\x80\x00"),
    mc_frame(10000, raw_dance=b"\x12\x01\xff"), mc_frame(10000, raw_dance=b"\x18\x01"),
    mc_frame(10000, raw_motion=b"\x0a\x00"), mc_frame(10000, raw_motion=b"\x28\x01"),
    mc_frame(10000, dancing=True, dance_name=""), mc_frame(10000, progress=math.nan),
    mc_frame(10000, duration=math.inf), mc_frame(10001), mc_frame(9499),
])
def test_mc_invalid_cannot_become_idle(sample):
    feed = hdu.RosTelemetry(Clock())
    feed.receive(hdu.MOTION_TOPIC, sample, 10_000_000_000)
    assert feed.motion() is None and "MOTION_INFO_INVALID" in feed.snapshot()["blockers"]
    assert "is_dancing" not in feed.snapshot()


def motion_bridge(monkeypatch, routes=None):
    rpc = hdu.HttpRpc({"Telemetry": "http://10.42.10.12:56322/test", **(routes or {})})
    adapter = Rpc()
    success = {"header": {"code": "0", "trace_id": "private"}, "state": "CommonState_SUCCESS"}
    adapter.replies.update(Telemetry=dict(SAFE, motion_action="MotionControlAction_MOTION"),
                           PlayMotion=success, SelectDanceType=success, StopMotion=success, SetMotionInterrupt=success,
                           GetAction={"header": {"code": 0}, "info": {
                               "current_action": "MotionControlAction_MOTION",
                               "status": "MotionControlActionStatus_RUNNING", "ext_action": ""}})
    monkeypatch.setattr(rpc, "call", adapter.call)
    bridge = live(rpc=rpc)
    bridge.resources = {"action": {"hand_heart": "v31_heart_pose", "wave": 10},
                        "checkin_gesture": {"wave_hands": WAVE_GESTURE["resource_id"]},
                        "dance": {"short": "灵创-简单动作"}}
    bridge.sensor.update("scan", SimpleNamespace(ranges=[2.0]))
    mc_update(bridge, 0)
    return bridge, adapter


@pytest.mark.parametrize("case", ["missing", "invalid", "stale", "playing", "paused", "dancing", "route"])
def test_dance_requires_idle_stream_and_interrupt_route_before_write(monkeypatch, case):
    bridge, rpc = motion_bridge(monkeypatch, {"SetMotionInterrupt": None} if case == "route" else None)
    if case == "missing":
        bridge.ros.clear()
    elif case == "invalid":
        bridge.ros.receive(hdu.MOTION_TOPIC, None, 0)
    elif case == "stale":
        bridge.clock.now += 501
        bridge.sensor.update("scan", SimpleNamespace(ranges=[2.1]))
    elif case != "route":
        mc_update(bridge, running=case == "playing", paused=case == "paused", dancing=case == "dancing")
    assert post(bridge, "aimdk/action", **SHORT_DANCE)[0] == 409
    assert set(rpc.methods) <= {"Telemetry"}


@pytest.mark.parametrize("case", ["wrong_name", "reordered", "stale", "invalid", "old_start"])
def test_mc_guard_never_completes_from_unrelated_or_bad_edges(monkeypatch, case):
    bridge, rpc = motion_bridge(monkeypatch)
    assert post(bridge, "aimdk/action", **SHORT_DANCE)[1]["accepted"]
    if case == "old_start":
        bridge.clock.now += 100
        # A queued frame from before submission cannot prove this command ran.
        bridge.ros.receive(hdu.MOTION_TOPIC, mc_frame(9999, dancing=True), 10_100_000_000)
    else:
        mc_update(bridge, dancing=True, dance_name="other" if case == "wrong_name" else SHORT_DANCE["resource_id"])
        if case == "invalid":
            bridge.ros.receive(hdu.MOTION_TOPIC, None, 0)
        if case == "reordered":
            bridge.ros.receive(hdu.MOTION_TOPIC, mc_frame(10050), 10_100_000_000)
        if case == "stale":
            bridge.clock.now += 501
            bridge.sensor.update("scan", SimpleNamespace(ranges=[2.5]))
    mc_update(bridge)
    bridge.expire()
    assert bridge.health()["estop_latched"]
    assert rpc.methods.count("SetMotionInterrupt") == 1
    assert bridge._last_action is None
    bridge.close()
    assert rpc.methods.count("SetMotionInterrupt") == 1


@pytest.mark.parametrize("receipt", [
    {"header": {"code": 0}}, {"ok": True}, {"state": "CommonState_SUCCESS"},
    {"header": {"code": "16711681"}, "state": "CommonState_FAILURE"},
    {"header": {"code": "1"}, "state": "CommonState_SUCCESS"}, TimeoutError(),
    {"header": {"code": "0"}, "state": "CommonState_SUCCESS"},
])
def test_dance_stop_needs_ack_and_new_idle_and_never_replays(monkeypatch, receipt):
    bridge, rpc = motion_bridge(monkeypatch)
    assert post(bridge, "aimdk/action", **SHORT_DANCE)[1]["accepted"]
    mc_update(bridge, dancing=True)
    rpc.replies["SetMotionInterrupt"] = receipt
    result = post(bridge, "aimdk/stop")[1]
    assert not result["ok"] and not result["stopped_action"]
    ack = receipt == {"header": {"code": "0"}, "state": "CommonState_SUCCESS"}
    assert result["error"] == ("STOP_UNCONFIRMED" if ack else "STOP_FAILED")
    assert bridge.health()["estop_latched"] and bridge.health()["active_action_cmd_id"] == "dance"
    assert not post(bridge, "estop")[1]["action_aborted"]
    mc_update(bridge)
    assert get(bridge, "aimdk/action/status?cmd_id=dance")[1]["status"] == "FAILED"
    assert post(bridge, "aimdk/action", **HEART) == error(409, "ESTOP_LATCHED")
    bridge.close()
    assert rpc.methods == ["Telemetry", "SelectDanceType", "SetMotionInterrupt"]


@pytest.mark.parametrize("request_data,method,payload", [
    (HEART, "PlayMotion", {"motion_name": "v31_heart_pose"}),
    (WAVE_GESTURE, "PlayMotion", {"motion_name": "v32_danhui_Skeleton0_ta"}),
    (SHORT_DANCE, "SelectDanceType", {"dance_name": "灵创-简单动作", "disable_walk_after_dance": True}),
])
def test_native_motion_wire_get_action_is_not_completion_and_stop_is_global(monkeypatch, request_data, method, payload):
    bridge, rpc = motion_bridge(monkeypatch)
    result = post(bridge, "aimdk/action", **request_data, require_clearance_2m=False,
                  motion_name="untrusted", disable_walk_after_dance=False)[1]
    assert result["accepted"] and result["status"] == "STARTED" and result["clearance"]["clearance_ok"]
    assert result["reply"] == {"header": {"code": "0"}, "state": "CommonState_SUCCESS"}
    assert rpc.calls == [("Telemetry", {}), (method, payload)]
    assert post(bridge, "pnc/navigate", **GOAL) == error(409, "CHANNEL_BUSY")
    path = "aimdk/action/status?cmd_id=" + request_data["cmd_id"]
    for _ in range(8):
        mc_update(bridge)
        bridge.sensor.update("scan", SimpleNamespace(ranges=[2.2]))
        assert lease(bridge)[1]["ok"]
        result = get(bridge, path)[1]
        assert result["status"] == "STARTED" and not result["reply"]["info"]["resource_matched"]
    assert "GetAction" not in rpc.methods
    stop_method = "SetMotionInterrupt" if method == "SelectDanceType" else "StopMotion"
    if method == "SelectDanceType":
        mc_update(bridge, dancing=True)
        monkeypatch.setattr(bridge.rpc, "call", ack_interrupt(bridge, rpc))
    else:
        mc_update(bridge, running=True, motion_name=payload["motion_name"])
        assert get(bridge, path)[1]["reply"]["info"]["resource_matched"]
    stop = post(bridge, "aimdk/stop", reason="operator")[1]
    assert stop["stopped_action"] and stop["motion_reply"] == {"header": {"code": "0"}, "state": "CommonState_SUCCESS"}
    assert rpc.calls[-1] == (stop_method, {})
    assert get(bridge, path)[1]["status"] == "ABORTED"
    assert bridge.health()["active_action_cmd_id"] is None
    assert not post(bridge, "aimdk/stop")[1]["stopped_action"]
    assert rpc.methods.count(stop_method) == 1


@pytest.mark.parametrize("data", [HEART, WAVE_GESTURE, SHORT_DANCE])
def test_motion_done_requires_fresh_local_running_transition_without_status_poll(monkeypatch, data):
    bridge, rpc = motion_bridge(monkeypatch)
    path = "aimdk/action/status?cmd_id=" + data["cmd_id"]
    dance = data["kind"] == "dance"
    method = "SelectDanceType" if dance else "PlayMotion"
    rpc.replies[method] = {"ok": True, "status": "COMPLETED"}
    assert post(bridge, "aimdk/action", **data)[1]["status"] == "STARTED"
    mc_update(bridge)
    assert get(bridge, path)[1]["status"] == "STARTED"
    mc_update(bridge, running=not dance, dancing=dance, progress=.65,
              motion_name="" if dance else data["resource_id"])
    if not dance:
        mc_update(bridge, paused=True)
        assert get(bridge, path)[1]["status"] == "STARTED"
    mc_update(bridge)
    bridge.expire()
    assert bridge.health()["active_action_cmd_id"] is None
    assert get(bridge, path)[1]["status"] == "COMPLETED"
    assert rpc.methods == ["Telemetry", method]
    assert post(bridge, "aimdk/action", **data)[1]["accepted"]
    mc_update(bridge, 20)
    assert get(bridge, path)[1]["status"] == "STARTED"


@pytest.mark.parametrize("change", [dict(charging=True), dict(estop=True), dict(estop=None), dict(charging=None),
                                    dict(motion_free=False), dict(motion_action="MotionControlAction_PASSIVE"),
                                    dict(alerts=["ALERT"]), dict(alerts=None), dict(stationary=False),
                                    dict(blockers=["ESTOP_STALE"])])
def test_motion_telemetry_gate_fails_closed(monkeypatch, change):
    bridge, rpc = motion_bridge(monkeypatch)
    rpc.replies["Telemetry"].update(change)
    assert post(bridge, "aimdk/action", **HEART) == error(409, "MOTION_UNSAFE")
    assert rpc.methods == ["Telemetry"]


@pytest.mark.parametrize("data", [HEART, WAVE_GESTURE, SHORT_DANCE])
def test_motion_clearance_is_mandatory_and_rechecked_after_telemetry(monkeypatch, data):
    bridge, rpc = motion_bridge(monkeypatch)
    bridge.sensor.update("scan", SimpleNamespace(ranges=[1.99]))
    assert post(bridge, "aimdk/action", **data)[1]["error"] == "CLEARANCE_BLOCKED"
    assert not rpc.calls
    bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]))
    def slow_telemetry():
        bridge.clock.now += 501
        return rpc.replies["Telemetry"]
    monkeypatch.setattr(bridge, "telemetry", slow_telemetry)
    assert post(bridge, "aimdk/action", **data) == error(409, "CLEARANCE_UNAVAILABLE")
    assert not rpc.calls


@pytest.mark.parametrize("target,resource", [
    ("step_back_privacy", "v32_danhui_Skeleton0_ta"), ("step_back_privacy", 114),
    ("wave_hands", "161"), ("wave_hands", "162"),
])
def test_forbidden_gesture_mapping_never_dispatches(monkeypatch, target, resource):
    bridge, rpc = motion_bridge(monkeypatch)
    bridge.resources["checkin_gesture"][target] = resource
    data = dict(WAVE_GESTURE, gesture_target=target, resource_id=resource)
    assert post(bridge, "aimdk/action", **data) == error(409, "RESOURCE_UNMAPPED")
    assert not rpc.calls


@pytest.mark.parametrize("missing", ["PlayMotion", "StopMotion", "GetAction"])
def test_motion_required_routes_checked_before_execution(monkeypatch, missing):
    bridge, rpc = motion_bridge(monkeypatch, {missing: None})
    assert post(bridge, "aimdk/action", **HEART) == error(409, "RESOURCE_UNMAPPED")
    assert not rpc.calls


def test_integers_stay_on_legacy_action_routes_and_named_motion_requires_idle_pnc(monkeypatch):
    routes = {k: f"http://10.42.10.12:56322/{k}" for k in ("Action", "ActionStatus", "ActionStop")}
    bridge, rpc = motion_bridge(monkeypatch, routes)
    assert post(bridge, "aimdk/action", **ACTION)[1]["accepted"]
    assert rpc.calls[-1][0] == "Action" and rpc.calls[-1][1]["resource_id"] == 10
    assert post(bridge, "aimdk/stop")[1]["stopped_action"]
    assert rpc.methods[-1] == "ActionStop"
    assert post(bridge, "pnc/navigate", **GOAL)[1]["accepted"]
    assert post(bridge, "aimdk/action", **HEART) == error(409, "CHANNEL_BUSY")
    assert "PlayMotion" not in rpc.methods


@pytest.mark.parametrize("data", [HEART, SHORT_DANCE])
def test_named_status_uses_no_motion_player_rpc_or_upstream_http(monkeypatch, data):
    factory = Mock()
    monkeypatch.setattr(hdu.ros_rpc, "RosRpcClient", factory)
    bridge, adapter = motion_bridge(monkeypatch)
    assert post(bridge, "aimdk/action", **data)[1]["accepted"]
    path = "aimdk/action/status?cmd_id=" + data["cmd_id"]
    with ThreadPoolExecutor(max_workers=10) as pool:
        snapshots = list(pool.map(lambda _: get(bridge, path)[1], range(10)))
    assert all("motion_status_field_4" not in s["reply"] and s["status"] == "STARTED" for s in snapshots)
    assert len(adapter.methods) == 2
    factory.assert_not_called()


def test_shared_get_action_cache_cannot_prove_new_job_progress(monkeypatch):
    bridge, replies = telemetry_rpc(monkeypatch)
    calls = Mock(side_effect=lambda method, payload: replies[method])
    monkeypatch.setattr(bridge.rpc, "call", calls)
    replies.update(PlayMotion={"ok": True}, StopMotion={"header": {"code": 0}, "state": "CommonState_SUCCESS"})
    info = replies["GetAction"]["info"]
    info.update(current_action="MotionControlAction_MOTION", ext_action="")
    bridge = hdu.Bridge(bridge.rpc, clock=Clock(), allow_motion=True, observe_motion_status=False,
                        resources={"action": {"hand_heart": "v31_heart_pose"}})
    for topic, msg in ((hdu.ODOM_TOPIC, odometry()), (hdu.ESTOP_TOPIC, wrapper(b"\x12\x00")),
                       (hdu.BMS_TOPIC, wrapper(pack(90) + pack(91))), (hdu.ALERT_TOPIC, hds(count=0))):
        bridge.ros.receive(topic, msg, 10_000_000_000)
    bridge.sensor.update("scan", SimpleNamespace(ranges=[2.5]))
    mc_update(bridge, 0)
    lease(bridge)
    assert bridge.telemetry()["motion_free"]
    assert post(bridge, "aimdk/action", **HEART)[1]["accepted"]
    info["ext_action"] = HEART["resource_id"]
    for _ in range(10):
        assert not get(bridge, "aimdk/action/status?cmd_id=heart")[1]["reply"]["info"]["resource_matched"]
        assert bridge.telemetry()["motion_free"]
    assert [c.args[0] for c in calls.call_args_list].count("GetAction") == 1
    assert bridge._ros_client is None and not bridge._active["action"].seen_running
    bridge.close()


@pytest.mark.parametrize("endpoint,data,service", [
    ("aimdk/expression", EXPRESSION, hdu.ros_rpc.PLAYER_EMOTICON),
    ("aimdk/action", ACTION, hdu.ros_rpc.PLAYER_MOTION),
])
@pytest.mark.parametrize("unavailable", ["SERVICE_UNAVAILABLE", "ROS_UNAVAILABLE"])
def test_ros_player_unavailable_releases_without_stop_or_retry(monkeypatch, endpoint, data, service, unavailable):
    bridge, http = motion_bridge(monkeypatch)
    bridge.resources = RESOURCES
    client = Mock()
    client.call.return_value = {"ok": False, "error": unavailable}
    monkeypatch.setattr(hdu.ros_rpc, "RosRpcClient", Mock(return_value=client))
    for _ in range(2):
        assert post(bridge, endpoint, **data) == error(503, unavailable)
        assert bridge.health()["active_action_cmd_id"] is None and not bridge.health()["estop_latched"]
        assert get(bridge, "aimdk/action/status?cmd_id=" + data["cmd_id"])[1]["status"] == "FAILED"
    assert client.call.call_count == 2
    assert all(c.args == (service, bytes([16, data["resource_id"]])) for c in client.call.call_args_list)
    assert set(http.methods) <= {"Telemetry"}
    bridge.close()
    client.close.assert_called_once()


def test_injected_ros_client_cannot_bypass_authorization_lease_mapping_or_clearance():
    client = Mock()
    for enabled, expected in ((False, error(403, "MOTION_NOT_AUTHORIZED")), (True, error(409, "LEASE_REQUIRED"))):
        bridge = hdu.Bridge(Rpc(), allow_motion=enabled, resources=RESOURCES, ros_client=client)
        assert post(bridge, "aimdk/expression", **EXPRESSION) == expected
        assert post(bridge, "aimdk/action", **ACTION) == expected
        lease(bridge)
        if enabled:
            assert post(bridge, "aimdk/action", **ACTION)[1]["error"] == "CLEARANCE_UNAVAILABLE"
            assert post(bridge, "aimdk/expression", **dict(EXPRESSION, resource_id=999)) == error(409, "RESOURCE_UNMAPPED")
        else:
            assert post(bridge, "aimdk/expression", **EXPRESSION) == expected
        bridge.close()
    client.call.assert_not_called()


def test_ros_player_success_does_not_imply_completion_or_expose_wire_data(monkeypatch):
    bridge, http = motion_bridge(monkeypatch)
    bridge.resources = RESOURCES
    transport = Mock(return_value=SimpleNamespace(code=0, serialization_type="pb",
                                                  data=b"\x0a\x00\x12\x07private"))
    client = hdu.ros_rpc.RosRpcClient(transport, allow_write=True)
    monkeypatch.setattr(hdu.ros_rpc, "RosRpcClient", Mock(return_value=client))
    for endpoint, data in (("aimdk/expression", EXPRESSION), ("aimdk/action", ACTION)):
        status, result = post(bridge, endpoint, **data)
        assert status == 200 and result["accepted"] and result["status"] == "STARTED"
        assert "private" not in json.dumps(result)
        assert bridge.health()["active_action_cmd_id"] == data["cmd_id"]
        if data == EXPRESSION:
            assert get(bridge, "aimdk/action/status?cmd_id=face") == error(502, "ACTION_STATUS_UNAVAILABLE")
            assert bridge.health()["active_action_cmd_id"] is None
        else:
            assert get(bridge, "aimdk/action/status?cmd_id=cmd")[1]["status"] == "STARTED"
            assert post(bridge, "aimdk/stop")[1]["stopped_action"]
            assert http.methods[-1] == "StopMotion"
    assert [(c.args[0], b"".join(c.args[1].data)) for c in transport.call_args_list] == [
        (hdu.ros_rpc.PLAYER_EMOTICON, b"\x10\x14"), (hdu.ros_rpc.PLAYER_MOTION, b"\x10\x0a")]
    bridge.close()
    assert client.call(hdu.ros_rpc.GET_MOTION_STATUS)["error"] == "CLIENT_CLOSED"


def test_ros_player_uncertain_delivery_stops_but_never_replays(monkeypatch):
    bridge, http = motion_bridge(monkeypatch)
    client = Mock()
    client.call.return_value = {"ok": False, "error": "RPC_TIMEOUT"}
    monkeypatch.setattr(hdu.ros_rpc, "RosRpcClient", Mock(return_value=client))
    assert post(bridge, "aimdk/action", **ACTION) == error(502, "RPC_TIMEOUT")
    assert http.methods == ["Telemetry", "StopMotion"]
    client.call.assert_called_once()
    assert bridge.health()["active_action_cmd_id"] is None


@pytest.mark.parametrize("receipt", [{}, TimeoutError(), {"header": {"code": 0}, "error_message": "err"}])
def test_native_motion_uncertain_write_stops_without_retry(monkeypatch, receipt):
    bridge, rpc = motion_bridge(monkeypatch)
    rpc.replies["PlayMotion"] = receipt
    assert post(bridge, "aimdk/action", **HEART)[0] == 502
    assert rpc.methods == ["Telemetry", "PlayMotion", "StopMotion"]
    assert bridge.health()["active_action_cmd_id"] is None


def test_native_motion_estop_during_inflight_start_repeats_global_stop(monkeypatch):
    bridge, rpc = motion_bridge(monkeypatch)
    entered, release = threading.Event(), threading.Event()

    def delayed(method, payload):
        if method == "PlayMotion":
            entered.set()
            assert release.wait(3)
        return rpc.call(method, payload)

    monkeypatch.setattr(bridge.rpc, "call", delayed)
    with ThreadPoolExecutor() as pool:
        future = pool.submit(post, bridge, "aimdk/action", **HEART)
        assert entered.wait(2)
        try:
            assert post(bridge, "estop")[1]["action_aborted"]
            assert bridge.health()["active_action_cmd_id"] == "heart"
        finally:
            release.set()
        assert future.result() == error(409, "INTERRUPTED")
    assert rpc.methods == ["Telemetry", "StopMotion", "PlayMotion", "StopMotion"]
    assert bridge.health()["active_action_cmd_id"] is None


@pytest.mark.parametrize("unsafe", [161, 162, "161", " 162 "])
def test_conflicting_motion_ids_rejected_at_the_bridge(monkeypatch, unsafe):
    bridge, rpc = motion_bridge(monkeypatch)
    bridge.resources["action"]["wave"] = unsafe
    assert post(bridge, "aimdk/action", **(ACTION | {"resource_id": unsafe})) == error(409, "RESOURCE_UNMAPPED")
    assert not rpc.calls


@pytest.mark.parametrize("hazard", ["near", "stale", "timeout", "lease", "estop", "mode_change", "shutdown"])
def test_native_motion_hazards_stop_even_without_a_status_rpc(monkeypatch, hazard):
    bridge, rpc = motion_bridge(monkeypatch)
    assert post(bridge, "aimdk/action", **SHORT_DANCE)[1]["accepted"]
    mc_update(bridge, dancing=True)
    monkeypatch.setattr(bridge.rpc, "call", ack_interrupt(bridge, rpc))
    if hazard == "near":
        bridge.sensor.update("scan", SimpleNamespace(ranges=[1.98]))
    elif hazard == "stale":
        bridge.clock.now += 501
    elif hazard == "timeout":
        for _ in range(hdu.MOTION_TIMEOUT_MS // 250):
            mc_update(bridge, 250, dancing=True)
            bridge.sensor.update("scan", SimpleNamespace(ranges=[2.5]))
            lease(bridge)
    elif hazard == "lease":
        bridge.clock.now += 5000
    elif hazard == "estop":
        assert post(bridge, "estop")[1]["action_aborted"]
    elif hazard == "mode_change":
        bridge._next_normalized_poll = 0
        rpc.replies["Telemetry"]["motion_action"] = "MotionControlAction_PASSIVE"
        bridge.telemetry()
    else:
        bridge.close()
    bridge.expire()
    assert rpc.calls[-1] == ("SetMotionInterrupt", {}) and rpc.methods.count("SetMotionInterrupt") == 1
    assert "StopMotion" not in rpc.methods
    assert bridge.health()["active_action_cmd_id"] is None
    expected = "FAILED" if hazard in ("mode_change", "lease", "stale") else "ABORTED"
    assert get(bridge, "aimdk/action/status?cmd_id=dance")[1]["status"] == expected


@pytest.mark.parametrize("receipt", [{}, {"header": {"code": 3}}, {"stopped": False, "ok": True},
                                     {"state": "CommonState_FAILED"}, {"ok": True, "error_message": "err"},
                                     TimeoutError()])
def test_native_motion_unconfirmed_stop_latches_and_retains_target(monkeypatch, receipt):
    bridge, rpc = motion_bridge(monkeypatch)
    assert post(bridge, "aimdk/action", **HEART)[1]["accepted"]
    rpc.replies["StopMotion"] = receipt
    assert not post(bridge, "aimdk/stop")[1]["ok"]
    assert bridge.health()["active_action_cmd_id"] == "heart" and bridge.health()["estop_latched"]
    assert post(bridge, "aimdk/action", **SHORT_DANCE) == error(409, "ESTOP_LATCHED")
    rpc.replies["StopMotion"] = {"header": {"code": 0}, "state": "CommonState_SUCCESS"}
    assert post(bridge, "estop")[1]["action_aborted"]
    assert rpc.methods.count("PlayMotion") == 1 and rpc.methods.count("StopMotion") == 2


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


def hds(body=None, count=1):
    # AlertChannel.alert (1, LEN) and alert_count (2, VARINT), no Header.
    data = b"" if body is None else b"\x0a" + bytes([len(body)]) + body
    if count is not None:
        data += b"\x10" + bytes([count])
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


def test_http_telemetry_ten_reads_one_batch_and_fresh_ros(monkeypatch):
    bridge, replies = telemetry_rpc(monkeypatch)
    calls = Mock(wraps=bridge.rpc.call)
    monkeypatch.setattr(bridge.rpc, "call", calls)
    bridge.ros.receive(hdu.ALERT_TOPIC, hds(count=0), 10_000_000_000)
    for i in range(10):
        bridge.ros.receive(hdu.ODOM_TOPIC, odometry(linear=i), 10_000_000_000)
        sample = bridge.telemetry()
        assert sample["stationary"] is (i == 0)
        assert sample["map_id"] == "17" and sample["alerts"] == []
        sample["alerts"].append({"code": "LOCAL_MUTATION"})
        sample["blockers"].append("LOCAL_MUTATION")
        replies["GetCurrentWorkingMap"]["data"]["map_id"] = "18"
    assert sorted(c.args[0] for c in calls.call_args_list) == sorted(hdu.TELEMETRY_RPCS)
    bridge.clock.now += 4999
    assert bridge.telemetry()["map_id"] == "17" and calls.call_count == 3
    bridge.clock.now += 1
    with ThreadPoolExecutor(max_workers=10) as pool:
        snapshots = list(pool.map(lambda _: bridge.telemetry(), range(10)))
    assert all(s["map_id"] == "18" for s in snapshots)
    assert sorted(c.args[0] for c in calls.call_args_list) == sorted(list(hdu.TELEMETRY_RPCS) * 2)


def test_http_telemetry_concurrent_failure_is_cached_after_slowest_read(monkeypatch):
    bridge, _ = telemetry_rpc(monkeypatch)
    original = bridge.rpc.call
    calls = []

    def read(method, payload):
        calls.append(method)
        if method == "GetAlertList":
            bridge.clock.now += 200
            raise TimeoutError
        return original(method, payload)

    monkeypatch.setattr(bridge.rpc, "call", read)
    bridge.ros.receive(hdu.ALERT_TOPIC, hds(count=0), 10_000_000_000)
    with ThreadPoolExecutor(max_workers=10) as pool:
        results = list(pool.map(lambda _: get(bridge, "telemetry")[1], range(10)))
    assert all("ALERTS_UNAVAILABLE" in s["blockers"] and s["alerts"] is None for s in results)
    bridge.clock.now += 4999
    assert "ALERTS_UNAVAILABLE" in bridge.telemetry()["blockers"]
    assert sorted(calls) == sorted(hdu.TELEMETRY_RPCS)
    bridge.clock.now += 1
    bridge.telemetry()
    assert calls.count("GetAlertList") == 2


def test_http_normalized_route_limited_while_injected_adapter_remains_live(monkeypatch):
    bridge, rpc = motion_bridge(monkeypatch)
    for _ in range(10):
        assert bridge.telemetry()["ok"]
    assert rpc.methods == ["Telemetry"]
    bridge.clock.now += 5000
    rpc.replies["Telemetry"] = TimeoutError()
    assert not bridge.telemetry()["ok"] and not bridge.telemetry()["ok"]
    assert rpc.methods == ["Telemetry"] * 2
    injected = live()
    for _ in range(10):
        assert injected.telemetry()["ok"]
    assert injected.rpc.methods == ["Telemetry"] * 10


def test_silent_hds_uses_http_baseline_without_blocking_motion(monkeypatch):
    bridge, replies = telemetry_rpc(monkeypatch)
    replies["GetAction"]["info"]["current_action"] = "MotionControlAction_MOTION"
    for topic, msg in ((hdu.ODOM_TOPIC, odometry()), (hdu.ESTOP_TOPIC, wrapper(b"\x12\x00")),
                       (hdu.BMS_TOPIC, wrapper(pack(90) + pack(91)))):
        bridge.ros.receive(topic, msg, 10_000_000_000)
    sample = bridge.telemetry()
    assert sample["alerts"] == sample["blockers"] == []
    assert sample["motion_free"] and sample["stationary"]
    assert sample["charging"] is sample["estop"] is False
    replies["GetAlertList"] = {"data": {}}
    bridge.clock.now += 5000
    sample = bridge.telemetry()
    assert sample["alerts"] is None and "ALERTS_UNAVAILABLE" in sample["blockers"]


def test_hds_event_survives_cache_and_expiry_until_new_clear_rpc(monkeypatch):
    bridge, replies = telemetry_rpc(monkeypatch)
    assert bridge.telemetry()["alerts"] == []
    bridge.clock.now += 1
    bridge.ros.receive(hdu.ALERT_TOPIC, hds(b"\x10\x0a\x28\x01"), 10_000_000_000)
    alarm = [{"code": "HDS_ALERT"}]
    assert bridge.telemetry()["alerts"] == alarm
    bridge.clock.now += 4998
    assert bridge.ros.snapshot()["alerts"] == bridge.telemetry()["alerts"] == alarm
    bridge.clock.now += 1
    replies["GetAlertList"] = {"data": {}}
    failed = bridge.telemetry()
    assert failed["alerts"] == alarm and "ALERTS_UNAVAILABLE" in failed["blockers"]
    bridge.clock.now += 5000
    replies["GetAlertList"] = {"data": {"alerts": []}}
    assert bridge.telemetry()["alerts"] == []
    assert bridge.ros.alerts() == {"blockers": []}


def test_hds_event_during_http_read_cannot_be_cleared_by_that_read(monkeypatch):
    bridge, _ = telemetry_rpc(monkeypatch)
    original = bridge.rpc.call

    def read(method, payload):
        if method == "GetAlertList":
            bridge.clock.now += 1
            bridge.ros.receive(hdu.ALERT_TOPIC, hds(b"\x10\x0a\x28\x01"), 10_000_000_000)
            bridge.clock.now += 1
        return original(method, payload)

    monkeypatch.setattr(bridge.rpc, "call", read)
    assert bridge.telemetry()["alerts"] == [{"code": "HDS_ALERT"}]
    bridge.ros.receive(hdu.ALERT_TOPIC, hds(count=0), 10_000_000_000)
    assert bridge.telemetry()["alerts"] == []


def test_hds_delayed_empty_frame_does_not_cancel_a_newer_alarm(monkeypatch):
    bridge, _ = telemetry_rpc(monkeypatch)
    assert bridge.telemetry()["alerts"] == []
    bridge.ros.receive(hdu.ALERT_TOPIC, hds(b"\x10\x0a\x28\x01"), 10_000_000_000)
    old = hds(b"\x18\x09\x28\x02", count=None)  # disappeared_timestamp 9 precedes appearance 10
    bridge.clock.now += 1000
    bridge.ros.receive(hdu.ALERT_TOPIC, old, 11_000_000_000)
    assert bridge.telemetry()["alerts"] == [{"code": "HDS_ALERT"}]
    bridge.ros.receive(hdu.ALERT_TOPIC, hds(b"\x18\x0b\x28\x02", count=None), 11_000_000_000)
    assert bridge.telemetry()["alerts"] == []


@pytest.mark.parametrize("state", [1, 3, 4])
def test_hds_descriptor_fields_redacted_and_deduplicated_with_http(monkeypatch, state):
    bridge, replies = telemetry_rpc(monkeypatch)
    body = (b"\x0a\x07private\x10\x80\x80\x01\x22\x08A3512108\x28" + bytes([state])
            + b"\x32\x06\x0a\x02\x08\x0a\x10\x01\x32\x02\x18\x01"
              b"\x3a\x07private\x40\x04\x48\x01\x50\x01"
              b"\x5a\x09\x12\x07private\x62\x09\x12\x07private\x6a\x09\x12\x07private")
    alarms = [{"code": code} for code in ("A3512108", "A3514008", "A3515008")]
    replies["GetAlertList"]["data"]["alerts"] = alarms
    bridge.ros.receive(hdu.ALERT_TOPIC, hds(body, count=3), 10_000_000_000)
    assert bridge.ros.alerts() == {"alerts": alarms[:1], "blockers": []}
    sample = bridge.telemetry()
    assert sample["alerts"] == alarms and "ALERTS_UNAVAILABLE" not in sample["blockers"]
    assert "private" not in json.dumps(sample)


@pytest.mark.parametrize("message", [
    hds(count=3), hds(b"\x28\x01", count=None), hds(b"\x28\x01", count=0),
    hds(b"\x22\x07private\x28\x01"), hds(b"\x22\x08A3512108\x28\x02", count=2),
])
def test_hds_nonzero_count_or_live_event_cannot_clear_cached_alarm(monkeypatch, message):
    bridge, _ = telemetry_rpc(monkeypatch)
    assert bridge.telemetry()["alerts"] == []
    bridge.ros.receive(hdu.ALERT_TOPIC, message, 10_000_000_000)
    assert bridge.ros.alerts() == {"alerts": [{"code": "HDS_ALERT"}], "blockers": []}
    assert bridge.telemetry()["alerts"] == [{"code": "HDS_ALERT"}]


def test_http_alerts_and_invalid_ros_block_both_motions_before_dispatch(monkeypatch):
    source, replies = telemetry_rpc(monkeypatch)
    replies["GetAction"]["info"]["current_action"] = "MotionControlAction_MOTION"
    alarms = [{"code": code} for code in ("A3512108", "A3514008", "A3515008")]
    replies["GetAlertList"]["data"]["alerts"] = alarms
    calls = Mock(wraps=source.rpc.call)
    monkeypatch.setattr(source.rpc, "call", calls)
    bridge = hdu.Bridge(source.rpc, clock=Clock(), allow_motion=True,
                        resources={"action": {"hand_heart": "v31_heart_pose"},
                                   "dance": {"short": "灵创-简单动作"}})
    for topic, msg in ((hdu.ODOM_TOPIC, odometry()), (hdu.ESTOP_TOPIC, wrapper(b"\x12\x00")),
                       (hdu.BMS_TOPIC, wrapper(pack(79) + pack(78))), (hdu.ALERT_TOPIC, None)):
        bridge.ros.receive(topic, msg, 10_000_000_000)
    bridge.sensor.update("scan", SimpleNamespace(ranges=[3.05]))
    mc_update(bridge, 0)
    assert lease(bridge)[1]["ok"]
    sample = bridge.telemetry()
    assert sample["alerts"] == alarms and sample["blockers"] == ["ALERTS_UNAVAILABLE"]
    for data in (HEART, SHORT_DANCE):
        assert post(bridge, "aimdk/action", **data) == error(409, "MOTION_UNSAFE")
    assert sorted(c.args[0] for c in calls.call_args_list) == sorted(hdu.TELEMETRY_RPCS)
    assert bridge.health()["active_action_cmd_id"] is None


@pytest.mark.parametrize("offset", [-1, 0, 1])
def test_hds_stamped_clear_must_be_strictly_newer_than_alarm(monkeypatch, offset):
    bridge, replies = telemetry_rpc(monkeypatch)
    bridge.ros.receive(hdu.ALERT_TOPIC, hds(b"\x10\x0a\x28\x01"), 10_000_000_000)
    bridge.clock.now += 1
    monkeypatch.setattr(hdu.time, "time_ns", lambda: 10_100_000_000)
    replies["GetAlertList"]["header"] = {"code": 0, "timestamp": {"ms_since_epoch": 10000 + offset}}
    assert bridge.telemetry()["alerts"] == ([] if offset > 0 else [{"code": "HDS_ALERT"}])


def test_hds_alerts_override_cached_empty_http_and_never_clear_http_alarms(monkeypatch):
    bridge, replies = telemetry_rpc(monkeypatch)
    calls = Mock(wraps=bridge.rpc.call)
    monkeypatch.setattr(bridge.rpc, "call", calls)
    topic = "/aima/hds/alert/pb_3Aaimdk_2Eprotocol_2EAlertChannel"
    assert topic == hdu.ALERT_TOPIC
    assert "ALERTS_UNAVAILABLE" not in bridge.telemetry()["blockers"]
    bridge.ros.receive(topic, hds(count=0), 10_000_000_000)
    assert bridge.telemetry()["alerts"] == []
    for body in (b"\x28\x01", b"\x5a\x09\x12\x07private" * 2, b"\x32\x02\x10\x02"):
        bridge.ros.receive(topic, hds(body), 10_000_000_000)
        snapshot = bridge.telemetry()
        assert snapshot["alerts"] == [{"code": "HDS_ALERT"}]
        assert "private" not in json.dumps(snapshot)
    assert calls.call_count == 3
    bridge.clock.now += 5000
    replies["GetAlertList"]["data"]["alerts"] = [{"code": "LOW"}]
    bridge.ros.receive(topic, hds(count=0), 10_000_000_000)
    assert bridge.telemetry()["alerts"] == [{"code": "LOW"}]
    bridge.ros.receive(topic, hds(b"\x28\x01"), 10_000_000_000)
    assert bridge.telemetry()["alerts"] == [{"code": "LOW"}, {"code": "HDS_ALERT"}]
    bridge.ros.receive(topic, hds(b"\x22\x02a"), 10_000_000_000)
    sample = bridge.telemetry()
    assert sample["alerts"] == [{"code": "LOW"}, {"code": "HDS_ALERT"}]
    assert "ALERTS_UNAVAILABLE" in sample["blockers"]
    assert calls.call_count == 6


@pytest.mark.parametrize("bad", [
    None, wrapper(b""), hds(b"\x22\x03a"), hds(b"\x28\x01\x28\x02"), hds(b"\x28\x05"),
    hds(b"\x22\x01\xff"), hds(b"\x48\x02"), hds(b"\x10\x80"), hds(b"\x22\x00\x22\x00"),
    hds(b"\x32\x03\x0a\x01\x08"), hds(b"\x5a\x02\x12\x03"), hds(b"\x62\x01\x80"),
    hds(b"", count=None), SimpleNamespace(serialization_type="pb", data=[]),
    *(SimpleNamespace(serialization_type="pb", data=raw) for raw in (
        b"\x08\x01", b"\x12\x00", b"\x10\x00\x10\x01", b"\x0a\x00\x0a\x00",
        b"\x0a\x05\x28\x01", b"\x10\x80", b"\x10\x80\x80\x80\x80\x10", b"\x18\x00")),
    SimpleNamespace(serialization_type="json", data=b"{}"),
    SimpleNamespace(serialization_type="pb", data=[b"\x80", 0]),
])
def test_hds_invalid_samples_block_locally_even_with_cached_clear_http(monkeypatch, bad):
    bridge, _ = telemetry_rpc(monkeypatch)
    bridge.ros.receive(hdu.ALERT_TOPIC, hds(count=0), 10_000_000_000)
    assert bridge.telemetry()["alerts"] == []
    bridge.ros.receive(hdu.ALERT_TOPIC, bad, 10_000_000_000)
    sample = bridge.telemetry()
    assert sample["alerts"] is None and sample["blockers"].count("ALERTS_UNAVAILABLE") == 1
    bridge.clock.now += 5000
    assert "ALERTS_UNAVAILABLE" in bridge.telemetry()["blockers"]


@pytest.mark.parametrize("body", [b"\x28\x01", b"\x22\x05"])
def test_hds_watchdog_stops_without_http_poll_or_status_request(monkeypatch, body):
    bridge, rpc = motion_bridge(monkeypatch)
    assert post(bridge, "aimdk/action", **HEART)[1]["accepted"]
    bridge.ros.receive(hdu.ALERT_TOPIC, hds(body), 10_000_000_000)
    bridge.expire()
    assert bridge.health()["estop_latched"] and not bridge.health()["active_action_cmd_id"]
    assert rpc.methods == ["Telemetry", "PlayMotion", "StopMotion"]


def test_hds_subscription_uses_wrapper_and_survives_other_subscription_errors(monkeypatch):
    node, context, executor = Mock(), Mock(), Mock()
    registered = {}
    done = threading.Event()
    msg_type, qos = object(), object()

    def subscribe(cls, topic, callback, profile):
        if topic == hdu.BMS_TOPIC:
            raise RuntimeError()
        registered[topic] = (cls, callback, profile)

    def spin(**kwargs):
        cls, callback, profile = registered[hdu.ALERT_TOPIC]
        assert cls is msg_type and profile is qos
        registered[hdu.MOTION_TOPIC][1](mc_frame(10000))
        assert feed.motion()["motion_running"] is False
        callback(hds(b"\x28\x01"))
        assert feed.snapshot()["alerts"] == [{"code": "HDS_ALERT"}]
        done.set()

    node.create_subscription.side_effect = subscribe
    node.get_clock.return_value.now.return_value.nanoseconds = 10_000_000_000
    executor.spin_once.side_effect = spin
    for name, module in {
        "rclpy": SimpleNamespace(create_node=lambda *a, **kw: node),
        "rclpy.context": SimpleNamespace(Context=lambda: context),
        "rclpy.executors": SimpleNamespace(SingleThreadedExecutor=lambda **kw: executor),
        "rclpy.qos": SimpleNamespace(qos_profile_sensor_data=qos),
        "ros2_plugin_proto.msg": SimpleNamespace(RosMsgWrapper=msg_type),
    }.items():
        monkeypatch.setitem(sys.modules, name, module)
    feed = hdu.RosTelemetry(Clock())
    hdu.run_ros(hdu.ClearanceSensor(), "none", None, None, done, feed)
    assert done.is_set() and feed.snapshot()["alerts"] == [{"code": "HDS_ALERT"}]
    assert "ESTOP_UNAVAILABLE" in feed.snapshot()["blockers"]
    context.shutdown.assert_called_once()


def test_real_telemetry_joins_four_ros_sources_and_three_rpc_projections(monkeypatch):
    bridge, replies = telemetry_rpc(monkeypatch)
    for topic, msg in ((hdu.ODOM_TOPIC, odometry()),
                       (hdu.BMS_TOPIC, wrapper(pack(79.9, b"\x68\x01") + pack(100))),
                       (hdu.ESTOP_TOPIC, wrapper(b"\x12\x00")),
                       (hdu.ALERT_TOPIC, hds(count=0))):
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
    assert stale["motion_free"] is False and stale["map_id"] == "17"
    bridge.clock.now += 4999
    assert bridge.telemetry()["motion_free"] is True
    replies["GetAction"]["info"]["ext_action"] = "v31_heart_pose"
    bridge.clock.now += 5000
    assert bridge.telemetry()["motion_free"] is False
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
    bridge.clock.now += 5000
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
    for name in ("SelectDanceType", "PlayMotion", "PauseMotion", "ResumeMotion", "StopMotion", "SetMotionInterrupt"):
        assert routes[name] == ("10.42.10.12", 56322, "/rpc/aimdk.protocol.MotionControlMotionService/" + name)
    for name in ("PlayerEmoticon", "PlayerMotion", "Expression", "Action", "Dance"):
        assert name not in routes
    bridge = live(rpc=hdu.HttpRpc(connect=lambda *a, **kw: pytest.fail("unexpected upstream write")))
    assert post(bridge, "aimdk/action", **ACTION)[1]["error"] == "CLEARANCE_UNAVAILABLE"
    assert bridge._ros_client is None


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

    rpc = hdu.HttpRpc({"PlanningNaviToGoal": "http://10.42.10.11:53176/confirmed/goal",
                       "Expression": None}, connect=Connection)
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
        assert set(archive.namelist()) == {"__main__.py", "hdu_bridge.py", "ros_rpc.py", "hfa_face.py"}
        assert archive.testzip() is None
        assert all(b"\r" not in archive.read(name) for name in archive.namelist())
    for path in (LIVE / "hdu_bridge.py", LIVE / "ros_rpc.py", LIVE / "package_bridge.py", Path(__file__)):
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
        "import ros_rpc; assert h.ros_rpc is ros_rpc and ros_rpc.__file__.startswith(sys.argv[1]); "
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
                # Windows can time out instead of refusing a loopback connect
                # while the child imports the zipapp. Only retry the connect.
                try:
                    conn.connect()
                except (ConnectionRefusedError, TimeoutError):
                    if time.monotonic() > deadline:
                        raise
                    time.sleep(0.05)
                    continue
                conn.request("GET", BASE + "clearance")
                response = conn.getresponse()
                assert response.status == 200 and json.loads(response.read()) == UNAVAILABLE
                break
            finally:
                conn.close()
        assert process.poll() is None
    finally:
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=5)


@pytest.mark.parametrize("skew_ms,ok", [(-17, True), (-200, True), (-250, True), (-251, False), (500, True), (501, False)])
def test_rpc_telemetry_clock_skew_window(monkeypatch, skew_ms, ok):
    base_ns = 10_000_000_000
    monkeypatch.setattr(hdu.time, "time_ns", lambda: base_ns)
    reply = {
        "header": {"code": 0, "timestamp": {"ms_since_epoch": (base_ns // 10**6) - skew_ms}},
        "info": {"current_action": "MotionControlAction_MOTION", "status": "MotionControlActionStatus_RUNNING"},
    }
    if ok:
        assert hdu.rpc_telemetry("GetAction", reply)["motion_free"] is True
    else:
        with pytest.raises(TimeoutError):
            hdu.rpc_telemetry("GetAction", reply)


def test_motion_command_mc_prefix_start_poll_stop_and_fail_closed():
    calls = []
    status_seq = [
        b"\x0a\x00\x10\xe8\x07\x18\x02\x20\x01" + hdu.ros_rpc.encode_string(5, "见面招手.db"),
        b"\x0a\x00\x10\x00\x18\x00\x20\x00" + hdu.ros_rpc.encode_string(5, "见面招手.db"),
    ]

    class FakeRos:
        def call(self, service, payload=b"", timeout_sec=None):
            calls.append((service, payload))
            if service == hdu.ros_rpc.GET_MOTION_STATUS:
                raw = status_seq.pop(0)
                return {"ok": True, "error": None, "wrapper_code": 0, "header_code": 0,
                        "serialization_type": "pb", "data": raw}
            return {"ok": True, "error": None, "wrapper_code": 0, "header_code": 0,
                    "serialization_type": "pb", "data": b"\x0a\x00"}

        def close(self):
            pass

    resources = {"action": {"greet_wave": "mc:见面招手.db"}, "expression": {}, "dance": {}, "checkin_gesture": {}}
    # Offline (non-HttpRpc) without ros_client must fail closed.
    no_ros = hdu.Bridge(Rpc(), allow_motion=True, resources=resources, clock=Clock())
    lease(no_ros)
    assert post(no_ros, "aimdk/action", cmd_id="gw0", kind="action", action_id="greet_wave",
                program_id="p", item_index=0) == error(409, "RESOURCE_UNMAPPED")

    rpc = Rpc()
    rpc.replies["Telemetry"] = {"data": SAFE | {"motion_action": "MotionControlAction_MOTION"}}
    bridge = hdu.Bridge(rpc, allow_motion=True, resources=resources, clock=Clock(), ros_client=FakeRos())
    lease(bridge)
    bridge.sensor.update("scan", SimpleNamespace(ranges=[2.8]))
    code, started = post(bridge, "aimdk/action", cmd_id="gw1", kind="action", action_id="greet_wave",
                         program_id="p", item_index=0)
    assert code == 200 and started["accepted"] is True and started["status"] == "STARTED"
    assert calls[0] == (hdu.ros_rpc.SEND_MOTION_COMMAND,
                        hdu.ros_rpc.encode_motion_command_request("见面招手.db", hdu.ros_rpc.MC_STATUS_START))

    # First status poll sees OPERATING -> stays STARTED; second sees IDLE -> COMPLETED.
    assert get(bridge, "aimdk/action/status?cmd_id=gw1")[1]["status"] == "STARTED"
    assert get(bridge, "aimdk/action/status?cmd_id=gw1")[1]["status"] == "COMPLETED"
    assert bridge.health()["active_action_cmd_id"] is None

    # Starting another mc motion and stopping sends MC_STATUS_STOP.
    calls.clear()
    status_seq.append(b"\x0a\x00\x10\xe8\x07\x18\x02\x20\x01" + hdu.ros_rpc.encode_string(5, "见面招手.db"))
    code, started2 = post(bridge, "aimdk/action", cmd_id="gw2", kind="action", action_id="greet_wave",
                          program_id="p", item_index=1)
    assert code == 200 and started2["accepted"] is True
    assert post(bridge, "aimdk/stop", reason="TEST")[1]["stopped_action"] is True
    assert calls[-1] == (hdu.ros_rpc.SEND_MOTION_COMMAND,
                         hdu.ros_rpc.encode_motion_command_request("见面招手.db", hdu.ros_rpc.MC_STATUS_STOP))


def _skillpilot_bridge(monkeypatch):
    rpc = hdu.HttpRpc({"Telemetry": "http://10.42.10.12:56322/test"})
    adapter = Rpc()
    adapter.replies.update(
        Telemetry=dict(SAFE, motion_action="MotionControlAction_MOTION"),
        SendMotionCommand={"header": {"code": "0", "msg": " transition succeed"}},
        SelectDanceType={"header": {"code": "0"}, "state": "CommonState_SUCCESS"},
        SetMotionInterrupt={"header": {"code": "0"}, "state": "CommonState_SUCCESS"},
        PlayMotion={"header": {"code": "0"}, "state": "CommonState_SUCCESS"},
        StopMotion={"header": {"code": "0"}, "state": "CommonState_SUCCESS"},
        PlanningNaviToGoal={"header": {"code": "0"}, "state": "CommonState_SUCCESS"},
        ActionCancel={"header": {"code": "0"}, "state": "CommonState_SUCCESS"},
    )
    monkeypatch.setattr(rpc, "call", adapter.call)
    resources = {
        "action": {
            "point_left": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
            "wave_hands": "v32_danhui_Skeleton0_ta",
            "bad_traversal": "/agibot/data/resources/custom/motion/../secret.mcap",
            "bad_root": "/tmp/evil.mcap",
            "bad_ext": "/agibot/data/resources/default/motion/a.npy",
        },
        "dance": {"short": "灵创-简单动作"},
        "expression": {},
        "checkin_gesture": {},
    }
    clock = Clock()
    bridge = hdu.Bridge(rpc, allow_motion=True, resources=resources, clock=clock)
    lease(bridge)
    mc_update(bridge, 0)
    return bridge, adapter, clock


def test_skillpilot_mcap_start_complete_cancel_and_whitelist(monkeypatch):
    bridge, rpc, clock = _skillpilot_bridge(monkeypatch)
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.9]))
    mcap_path = "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap"

    # Reject disallowed paths before any RPC call.
    for bad_id in ("bad_traversal", "bad_root", "bad_ext"):
        assert post(bridge, "aimdk/action", cmd_id=bad_id, kind="action", action_id=bad_id,
                    program_id="p", item_index=0) == error(409, "RESOURCE_UNMAPPED")
    assert "SendMotionCommand" not in rpc.methods

    # Start valid .mcap with arrival_gesture tier at 0.9m.
    code, started = post(
        bridge, "aimdk/action", cmd_id="mcap1", kind="action", action_id="point_left",
        resource_id=mcap_path, duration_ms=7090, clearance_tier="arrival_gesture",
        require_clearance_2m=False, program_id="nav_arrived", item_index=0,
    )
    assert code == 200 and started["accepted"] is True and started["status"] == "STARTED"
    assert started["clearance"]["clearance_ok"] is True
    assert rpc.calls[-1] == ("SendMotionCommand", {
        "motion_id": mcap_path,
        "duration_ms": 7090,
        "cmd_end": True,
        "cmd_pause": False,
        "cmd_reset": False,
        "cmd_repeat": False,
    })

    # Still running before duration_ms + 500ms; channel busy blocks PNC.
    assert get(bridge, "aimdk/action/status?cmd_id=mcap1")[1]["status"] == "STARTED"
    assert post(bridge, "pnc/navigate", **GOAL) == error(409, "CHANNEL_BUSY")

    # Auto-completes after duration_ms + 500ms (with lease kept alive) and frees channel.
    for _ in range(3):
        clock.now += 2600
        bridge.sensor.update("scan", SimpleNamespace(ranges=[0.9]))
        assert lease(bridge)[1]["ok"]
    assert get(bridge, "aimdk/action/status?cmd_id=mcap1")[1]["status"] == "COMPLETED"
    assert bridge.health()["active_action_cmd_id"] is None

    # Mid-playback cancel sends cmd_pause=True, cmd_reset=True and accepts no-'state' SkillPilot receipt.
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.9]))
    assert lease(bridge)[1]["ok"]
    code, s2 = post(
        bridge, "aimdk/action", cmd_id="mcap2", kind="action", action_id="point_left",
        resource_id=mcap_path, duration_ms=7090, clearance_tier="arrival_gesture",
        require_clearance_2m=False, program_id="nav_arrived", item_index=0,
    )
    assert code == 200 and s2["accepted"] is True
    stop = post(bridge, "aimdk/stop", reason="nav_returning_origin")[1]
    assert stop["stopped_action"] is True and stop["error"] is None
    assert bridge.health()["estop_latched"] is False
    assert bridge.health()["active_action_cmd_id"] is None
    assert get(bridge, "aimdk/action/status?cmd_id=mcap2")[1]["status"] == "ABORTED"
    assert rpc.calls[-1] == ("SendMotionCommand", {
        "motion_id": mcap_path,
        "duration_ms": 0,
        "cmd_end": True,
        "cmd_pause": True,
        "cmd_reset": True,
        "cmd_repeat": False,
    })


def test_two_tier_clearance_arrival_gesture_vs_dance_and_safety_gates(monkeypatch):
    bridge, rpc, _ = _skillpilot_bridge(monkeypatch)
    mcap_path = "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap"

    # At 0.55m: dance blocked (2.0m), arrival_gesture tier rejected for dance & non-.mcap actions.
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.55]))
    assert post(bridge, "aimdk/action", cmd_id="d1", kind="dance", dance_id="short",
                program_id="p", item_index=0)[1]["error"] == "CLEARANCE_BLOCKED"
    assert post(bridge, "aimdk/action", cmd_id="d2", kind="dance", dance_id="short",
                clearance_tier="arrival_gesture", program_id="p", item_index=0) == error(400, "INVALID_REQUEST")
    assert post(bridge, "aimdk/action", cmd_id="w1", kind="action", action_id="wave_hands",
                clearance_tier="arrival_gesture", program_id="p", item_index=0) == error(400, "INVALID_REQUEST")

    # At 0.45m: arrival_gesture .mcap is also blocked (< 0.5m).
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.45]))
    blocked = post(bridge, "aimdk/action", cmd_id="mcap_near", kind="action", action_id="point_left",
                   resource_id=mcap_path, duration_ms=7090, clearance_tier="arrival_gesture",
                   require_clearance_2m=False, program_id="nav_arrived", item_index=0)[1]
    assert blocked["accepted"] is False and blocked["error"] == "CLEARANCE_BLOCKED"

    # At 0.55m: unsafe telemetry gates still block arrival_gesture with 409 MOTION_UNSAFE.
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.55]))
    for bad in (
        {"charging": True},
        {"estop": True},
        {"motion_action": "MotionControlAction_PASSIVE"},
        {"alerts": [{"code": "TEST_ALERT"}]},
    ):
        rpc.replies["Telemetry"] = {**SAFE, "motion_action": "MotionControlAction_MOTION", **bad}
        bridge._normalized_cache = None
        assert post(bridge, "aimdk/action", cmd_id="mcap_unsafe", kind="action", action_id="point_left",
                    resource_id=mcap_path, duration_ms=7090, clearance_tier="arrival_gesture",
                    require_clearance_2m=False, program_id="nav_arrived", item_index=0) == error(409, "MOTION_UNSAFE")

    # Restoring safe telemetry allows 1.00m arrival_gesture.
    rpc.replies["Telemetry"] = dict(SAFE, motion_action="MotionControlAction_MOTION")
    bridge._normalized_cache = None
    assert post(bridge, "aimdk/action", cmd_id="mcap_ok", kind="action", action_id="point_left",
                resource_id=mcap_path, duration_ms=7090, clearance_tier="arrival_gesture",
                require_clearance_2m=False, program_id="nav_arrived", item_index=0)[1]["accepted"] is True


def test_arrival_gesture_soft_interrupt_never_latches_estop_while_dance_still_latches(monkeypatch):
    bridge, rpc, clock = _skillpilot_bridge(monkeypatch)
    mcap_path = "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap"

    # Start arrival gesture at 0.9m.
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.9]))
    assert lease(bridge)[1]["ok"]
    code, started = post(
        bridge, "aimdk/action", cmd_id="mcap_soft", kind="action", action_id="point_left",
        resource_id=mcap_path, duration_ms=7090, clearance_tier="arrival_gesture",
        require_clearance_2m=False, program_id="nav_arrived", item_index=0,
    )
    assert code == 200 and started["accepted"] is True

    # Passerby steps inside 0.5m during gesture -> soft-interrupts & frees channel WITHOUT estop latch.
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.4]))
    bridge.expire()
    assert bridge.health()["estop_latched"] is False
    assert bridge.health()["active_action_cmd_id"] is None
    assert rpc.calls[-1] == ("SendMotionCommand", {
        "motion_id": mcap_path,
        "duration_ms": 0,
        "cmd_end": True,
        "cmd_pause": True,
        "cmd_reset": True,
        "cmd_repeat": False,
    })
    # Subsequent PNC navigate (auto-return) is NOT blocked by estop or CHANNEL_BUSY.
    assert post(bridge, "pnc/navigate", **GOAL)[1]["accepted"] is True
    post(bridge, "pnc/control", task_id=GOAL["task_id"], action="cancel")

    # Sensor goes stale during another arrival gesture -> still soft-interrupts without estop latch.
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.9]))
    assert lease(bridge)[1]["ok"]
    assert post(
        bridge, "aimdk/action", cmd_id="mcap_stale", kind="action", action_id="point_left",
        resource_id=mcap_path, duration_ms=7090, clearance_tier="arrival_gesture",
        require_clearance_2m=False, program_id="nav_arrived", item_index=0,
    )[1]["accepted"] is True
    clock.now += 600
    bridge.expire()
    assert bridge.health()["estop_latched"] is False
    assert bridge.health()["active_action_cmd_id"] is None

    # Standard 2.0m dance STILL latches estop_latched=True on clearance violation.
    bridge.sensor.update("scan", SimpleNamespace(ranges=[2.5]))
    mc_update(bridge, 100)
    assert lease(bridge)[1]["ok"]
    assert post(
        bridge, "aimdk/action", cmd_id="dance_hard", kind="dance", dance_id="short",
        program_id="p", item_index=0,
    )[1]["accepted"] is True
    bridge.sensor.update("scan", SimpleNamespace(ranges=[1.2]))
    bridge.expire()
    assert bridge.health()["estop_latched"] is True


def test_aimdk_stop_include_tts_false_keeps_tts_alive(monkeypatch):
    bridge, rpc, _ = _skillpilot_bridge(monkeypatch)
    mcap_path = "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap"
    rpc.replies["PlayTTS"] = {"header": {"code": "0"}, "is_success": True, "trace_id": "t1"}
    rpc.replies["GetAudioStatus"] = {"header": {"code": "0"}, "tts_status": {"tts_status": "TTSStatusType_Playing"}}
    rpc.replies["StopTTSTraceId"] = {"header": {"code": "0"}, "is_success": True, "trace_id": "t1"}
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.9]))
    assert lease(bridge)[1]["ok"]
    assert post(bridge, "aimdk/tts", trace_id="t1", text="您好", domain="nanhu")[1]["accepted"] is True
    assert post(
        bridge, "aimdk/action", cmd_id="mcap_tts_safe", kind="action", action_id="point_left",
        resource_id=mcap_path, duration_ms=7090, clearance_tier="arrival_gesture",
        require_clearance_2m=False, program_id="nav_arrived", item_index=0,
    )[1]["accepted"] is True

    code, stopped = post(bridge, "aimdk/stop", reason="nav_returning_origin", include_tts=False)
    assert code == 200 and stopped["stopped_action"] is True and stopped["stopped_tts"] is False
    assert bridge.health()["active_action_cmd_id"] is None
    assert bridge.health()["active_tts_trace_id"] == "t1"
    assert "StopTTSTraceId" not in rpc.methods


def test_checkin_gesture_arrival_tier_soft_interrupt_vs_default_2m(monkeypatch):
    bridge, rpc = motion_bridge(monkeypatch)
    # Default checkin_gesture (no clearance_tier) still requires 2.0m.
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.8]))
    assert post(bridge, "aimdk/action", **WAVE_GESTURE)[1]["error"] == "CLEARANCE_BLOCKED"

    # With clearance_tier="arrival_gesture", 0.8m succeeds and <0.5m soft-interrupts without estop latch.
    assert lease(bridge)[1]["ok"]
    code, started = post(bridge, "aimdk/action", **WAVE_GESTURE, clearance_tier="arrival_gesture")
    assert code == 200 and started["accepted"] is True
    mc_update(bridge, running=True, motion_name=WAVE_GESTURE["resource_id"])
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.4]))
    bridge.expire()
    assert bridge.health()["estop_latched"] is False
    assert rpc.methods[-1] == "StopMotion"


def test_estop_clear_unlocks_soft_estop_and_rejects_hardware_estop():
    bridge = live()
    assert post(bridge, "estop", cmd_id="e1", reason="manager_estop")[1]["estop_latched"] is True
    assert bridge.health()["estop_latched"] is True

    # Hardware estop pressed -> strictly rejected.
    bridge.rpc.replies["Telemetry"] = {"data": SAFE | {"estop": True}}
    bridge._next_normalized_poll = 0
    assert post(bridge, "estop/clear", cmd_id="u1", reason="manager_unlock") == error(409, "HARDWARE_ESTOP_ACTIVE")
    assert bridge.health()["estop_latched"] is True

    # Hardware estop released -> soft latch & expired lease cleared cleanly.
    bridge.rpc.replies["Telemetry"] = {"data": SAFE | {"estop": False}}
    bridge._next_normalized_poll = 0
    bridge._expired_session = "stale_session"
    code, cleared = post(bridge, "estop/clear", cmd_id="u2", reason="manager_unlock")
    assert code == 200 and cleared["ok"] is True
    assert cleared["estop_latched"] is False and cleared["lease_expired"] is False
    assert bridge.health()["estop_latched"] is False and bridge.health()["lease_expired"] is False
