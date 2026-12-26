"""Offline exercises of the control PC. No robot, tunnel or Hub credentials required."""

import asyncio
import json
import math
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from time import monotonic

import pytest

from modules.module_a_nav.live import __main__ as cli
from modules.module_a_nav.live import bridge_client as http
from modules.module_a_nav.live.aimdk_actions import RESOURCE_MAP, AimdkActionDriver
from modules.module_a_nav.live.controller import LiveController
from modules.module_a_nav.live.interfaces import ActionDriverProtocol, BridgeClientProtocol, ClearanceReport
from modules.module_a_nav.live.nav_executor import CATALOG, POI_IDS, NavExecutor, validate_bindings
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub import client, protocol


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def bindings():
    return {"map_id": 17, "pois": {
        name: {"target": {"source": "map", "id": i, "x": i, "y": 0, "yaw": .1}}
        for i, name in enumerate(sorted(POI_IDS), 1)
    }}


def goto(name="front_desk", auto=True):
    return dict(cmd_id="go", task_id="guide", poi_id=name, auto_return_origin=auto, spoken_intro="")


def item(kind, **changes):
    args = {
        "play_tts": dict(text="欢迎光临", lang="zh", speed=1.0),
        "set_expression": dict(expression_id="smile", duration_sec=2),
        "play_action": dict(action_id="wave_hands"),
        "play_dance": dict(dance_id="welcome_dance_01", require_clearance_2m=True),
    }
    result = dict(cmd_id="item", program_id="program", item_index=3, **args[kind])
    result.update(changes)
    return result


def gesture(state):
    return dict(cmd_id="cue", session_id="checkin", state=state,
                gesture_target=protocol.CHECKIN_GESTURES[state])


class FakeBridge:
    def __init__(self):
        self.calls = []
        self.sample = dict(ok=True, timestamp_ms=1, map_id=17, battery_pct=[75, 70], estop=False,
                           localization_ok=True, stationary=True, motion_free=True, charging=False,
                           pose=dict(x=1, y=2, yaw=.5, floor="1F"), alerts=[], blockers=[])
        self.clear = ClearanceReport(True, 2.5, 5, "scan", None, 30)
        self.status = "ARRIVED"
        self.cached = False
        self.control_ok = True
        self.latched = False
        self.lease_ok = True
        self.allow_motion = True
        self.action_status = "COMPLETED"

    def records(self, name):
        return [data for method, data in self.calls if method == name]

    def health(self):
        return dict(ok=True, allow_motion=self.allow_motion, lease_expired=False, estop_latched=self.latched)

    def renew_lease(self, session_id, ttl_ms=5000):
        self.calls.append(("lease", (session_id, ttl_ms)))
        return dict(ok=self.lease_ok, session_id=session_id, ttl_ms=ttl_ms,
                    estop_latched=self.latched, lease_expired=False)

    def telemetry(self):
        self.sample["timestamp_ms"] += 1
        return deepcopy(self.sample)

    def clearance(self, radius_m=2.0):
        self.calls.append(("scan", radius_m))
        return self.clear

    def pnc_navigate(self, payload):
        self.calls.append(("navigate", payload))
        return dict(ok=True, accepted=True, task_id=payload["task_id"])

    def pnc_state(self, task_id):
        self.calls.append(("state", task_id))
        return dict(ok=True, task_id=task_id, state=self.status, cached=self.cached)

    def pnc_control(self, task_id, action):
        self.calls.append((action, task_id))
        return dict(ok=True, task_id=task_id, action=action, accepted=self.control_ok)

    def aimdk_tts(self, payload):
        self.calls.append(("tts", payload))
        return dict(ok=True, trace_id=payload["trace_id"], accepted=True)

    def aimdk_tts_status(self, trace_id):
        return dict(ok=True, trace_id=trace_id, tts_status=self.action_status)

    def aimdk_tts_stop(self, trace_id):
        self.calls.append(("stop_tts", trace_id))
        return dict(ok=True, stopped=True, trace_id=trace_id)

    def aimdk_expression(self, payload):
        self.calls.append(("expression", payload))
        return dict(ok=True, cmd_id=payload["cmd_id"], accepted=True, status="STARTED")

    def aimdk_action(self, payload):
        self.calls.append(("action", payload))
        return dict(ok=True, cmd_id=payload["cmd_id"], accepted=True, status="STARTED")

    def aimdk_action_status(self, cmd_id):
        return dict(ok=True, cmd_id=cmd_id, status=self.action_status)

    def aimdk_stop(self, reason):
        self.calls.append(("stop", reason))
        return dict(ok=True, stopped_action=True)

    def estop(self, cmd_id, reason):
        self.calls.append(("estop", cmd_id))
        self.latched = True
        return dict(ok=True, cmd_id=cmd_id, estop_latched=True)

    def clear_estop(self, cmd_id, reason="operator_unlock"):
        self.calls.append(("clear_estop", cmd_id))
        if self.sample.get("estop") is True:
            raise http.BridgeError("HARDWARE_ESTOP_ACTIVE", 409)
        self.latched = False
        self.expired = False
        return dict(ok=True, cmd_id=cmd_id, estop_latched=False, lease_expired=False)


@pytest.mark.parametrize("url", [
    "https://127.0.0.1:1", "http://127.0.0.2:80", "http://[::1]:80", "http://localhost.evil:80",
    "http://localhost:80@other:80", "http://localhost:80/api", "http://localhost:80?q",
    "http://127.0.0.1:0", "http://localhost:65536", "http://localhost", "http://10.42.10.11:80",
])
def test_bridge_rejects_nonlocal_or_ambiguous_url(url):
    with pytest.raises(ValueError):
        http.BridgeClient(url)


def test_http_token_timeout_errors_and_no_redirect(monkeypatch):
    requests = []

    class Connection:
        status = 200
        raw = b'{"ok":true}'

        def __init__(self, host, port, timeout):
            assert (host, port, timeout) == ("127.0.0.1", 18739, .3)

        def request(self, method, path, body, headers):
            requests.append((method, path, body, headers))

        def getresponse(self):
            if not self.status:
                raise TimeoutError
            return self

        def read(self, limit):
            return self.raw

        def close(self):
            pass

    monkeypatch.setattr(http.http.client, "HTTPConnection", Connection)
    bridge = http.BridgeClient("http://localhost:18739/", "secret", timeout=.3)
    assert isinstance(bridge, BridgeClientProtocol) and isinstance(FakeBridge(), BridgeClientProtocol)
    bridge.renew_lease("abc")
    method, path, body, headers = requests.pop()
    assert (method, path, json.loads(body)) == ("POST", "/api/v1/lease", {"session_id": "abc", "ttl_ms": 5000})
    assert headers["X-Bridge-Token"] == "secret"
    bridge.aimdk_tts_status("x&y")
    assert requests.pop()[1] == "/api/v1/aimdk/tts/status?trace_id=x%26y"
    for status, raw, code in [(401, b'{"ok":false,"error":"UNAUTHORIZED"}', "UNAUTHORIZED"),
                              (302, b'{}', "BRIDGE_REQUEST_FAILED"),
                              (200, b'[]', "BRIDGE_INVALID_RESPONSE"), (0, b'', "BRIDGE_TIMEOUT")]:
        Connection.status, Connection.raw = status, raw
        with pytest.raises(http.BridgeError) as error:
            bridge.health()
        assert error.value.code == code and error.value.endpoint == "health"
        assert "secret" not in str(error.value)
    assert len(requests) == 4


@pytest.fixture
def loopback_bridge():
    """Use actual sockets and the v1 wire format, independent of the HDU implementation."""
    health = ("GET", "/api/v1/health")
    routes = {health: (200, dict(ok=True, allow_motion=False, estop_latched=False))}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def respond(self):
            route = self.command, self.path
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length)) if length else None
            requests.append((*route, body))
            if route != health and self.headers.get("X-Bridge-Token") != "test-token":
                status, reply = 401, dict(ok=False, error="UNAUTHORIZED")
            else:
                status, reply = routes.get(route, (404, dict(ok=False, error="NOT_FOUND")))
                if callable(reply):
                    reply = reply(body)
            raw = json.dumps(reply, ensure_ascii=False, allow_nan=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        do_GET = do_POST = respond

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", routes, requests
        finally:
            server.shutdown()
            thread.join()


def test_loopback_token_and_http_rejection_codes(loopback_bridge):
    url, routes, requests = loopback_bridge
    assert http.BridgeClient(url).health()["allow_motion"] is False
    for token in (None, "wrong"):
        with pytest.raises(http.BridgeError) as exc:
            http.BridgeClient(url, token).telemetry()
        assert (exc.value.status, exc.value.code, exc.value.endpoint) == (401, "UNAUTHORIZED", "telemetry")

    bridge = http.BridgeClient(url, "test-token")
    routes["POST", "/api/v1/pnc/navigate"] = 403, dict(ok=False, error="MOTION_NOT_AUTHORIZED")
    routes["POST", "/api/v1/lease"] = 409, dict(ok=False, error="LEASE_EXPIRED")
    goal = dict(task_id=37, map_id=17, target=bindings()["pois"]["front_desk"]["target"],
                path="PlanningNaviToGoal", payload={"task_id": 37})
    with pytest.raises(http.BridgeError) as exc:
        bridge.pnc_navigate(goal)
    assert (exc.value.status, exc.value.code, exc.value.endpoint) == (
        403, "MOTION_NOT_AUTHORIZED", "pnc/navigate")
    with pytest.raises(http.BridgeError) as exc:
        bridge.renew_lease("session", 3000)
    assert (exc.value.status, exc.value.code, exc.value.endpoint) == (409, "LEASE_EXPIRED", "lease")
    assert requests[-2:] == [
        ("POST", "/api/v1/pnc/navigate", goal),
        ("POST", "/api/v1/lease", {"session_id": "session", "ttl_ms": 3000}),
    ]


@pytest.mark.parametrize("change,expected", [
    ({}, ClearanceReport(True, 2.25, 500, "激光雷达", None, 32)),
    ({"min_obstacle_m": 2.1}, ClearanceReport(False, 2.1, 500, "激光雷达", "CLEARANCE_BLOCKED", 32)),
    ({"age_ms": 501}, http.unavailable()),
    ({"reason": False}, http.unavailable()),
    ({"clearance_ok": 1}, http.unavailable()),
    (dict(clearance_ok=False, min_obstacle_m=None, age_ms=None, source=None,
          reason="CLEARANCE_UNAVAILABLE", sample_count=0), http.unavailable()),
])
def test_loopback_clearance_report(loopback_bridge, change, expected):
    url, routes, requests = loopback_bridge
    report = dict(ok=True, clearance_ok=True, min_obstacle_m=2.25, age_ms=500,
                  source="激光雷达", reason=None, sample_count=32)
    routes["GET", "/api/v1/clearance?radius_m=2.25"] = 200, {**report, **change}
    assert http.BridgeClient(url, "test-token").clearance(2.25) == expected
    assert requests == [("GET", "/api/v1/clearance?radius_m=2.25", None)]


def test_loopback_tts_started_playing_then_not_in_queue(loopback_bridge):
    url, routes, requests = loopback_bridge
    driver = AimdkActionDriver(http.BridgeClient(url, "test-token"))
    routes["POST", "/api/v1/aimdk/tts"] = 200, dict(
        ok=True, accepted=True, trace_id="item:3", tts_status="STARTED")
    query = "GET", "/api/v1/aimdk/tts/status?trace_id=item%3A3"
    state = driver.start("play_tts", item("play_tts", cmd_id="item:3"))
    assert state.status == "STARTED" and driver.is_busy()
    routes[query] = 200, dict(ok=True, trace_id="item:3", tts_status="TTSStatusType_Playing")
    assert driver.poll() == state and driver.is_busy()
    routes[query] = 200, dict(ok=True, trace_id="item:3", tts_status="TTSStatusType_NOTInQue")
    result = driver.poll()
    assert result.status == "COMPLETED" and result.error is None and not driver.is_busy()
    assert requests == [
        ("POST", "/api/v1/aimdk/tts", dict(trace_id="item:3", text="欢迎光临", lang="zh", speed=1.0)),
        (*query, None), (*query, None),
    ]


@pytest.mark.parametrize("next_state,reason", [
    ("SUCCEEDED", None), ("IDLE", "PNC_IDLE_TIMEOUT"), ("UNDEFINED", "PNC_UNDEFINED"),
])
def test_loopback_pnc_bridge_short_states_after_idle(loopback_bridge, next_state, reason):
    url, routes, requests = loopback_bridge
    clock = Clock()
    sample = FakeBridge().telemetry
    goals = bindings()
    goals["pois"]["front_desk"].update(path="PlanningNaviToGoal", payload={"map_id": 17})
    nav = NavExecutor(http.BridgeClient(url, "test-token"), goals, clock=clock)
    routes["POST", "/api/v1/pnc/navigate"] = 200, lambda body: dict(
        ok=True, accepted=True, task_id=body["task_id"])
    assert nav.start(goto(auto=False), sample()).payload["status"] == "STARTED"
    ticket = nav.active.ticket
    routes["POST", "/api/v1/pnc/control"] = 200, dict(ok=True, accepted=True, task_id=ticket, action="cancel")
    for now, state in [(5, "IDLE"), (10, next_state)]:
        routes["POST", "/api/v1/pnc/state"] = 200, dict(ok=True, task_id=ticket, state=state, cached=False)
        clock.now = now
        events = nav.tick(sample())
        if now == 5:
            assert not events and nav.active and not nav.active.arrived
    poll = ("POST", "/api/v1/pnc/state", {"task_id": ticket})
    assert requests[1:3] == [poll, poll]
    if reason:
        end, = events
        assert end.terminal and end.payload["status"] == "FAILED" and end.payload["reason"] == reason
        assert requests[3:] == [("POST", "/api/v1/pnc/control", {"task_id": ticket, "action": "cancel"})]
    else:
        assert not events and not nav.tick(sample())
        end, = nav.tick(sample())
        assert end.terminal and end.payload["status"] == "ARRIVED" and len(requests) == 3


def test_all_11_pois_and_local_map_required():
    names = {p["poi_id"] for p in json.loads(CATALOG.read_text(encoding="utf-8"))["pois"]}
    assert len(names) == 9 and names == POI_IDS
    assert set(validate_bindings(bindings())[1]) == names
    for name in names:
        bad = bindings()
        del bad["pois"][name]
        with pytest.raises(ValueError, match="POI_UNBOUND"):
            validate_bindings(bad)
    for change in ({"map_id": 10}, {"floor": "2F"}, {"target": {}}, {"path": "/other", "payload": {}}):
        bad = bindings()
        bad["pois"]["front_desk"].update(change)
        with pytest.raises(ValueError):
            validate_bindings(bad)
    bad = bindings()
    bad["pois"]["luggage"]["target"]["x"] = math.inf
    with pytest.raises(ValueError):
        validate_bindings(bad)


@pytest.mark.parametrize("arrival", ["ARRIVED", "SUCCEEDED", "PncServiceState_SUCCESS"])
def test_navigation_two_new_still_frames_per_leg_and_no_cached_arrival(arrival):
    b, clock = FakeBridge(), Clock()
    b.status = arrival
    nav = NavExecutor(b, bindings(), clock=clock)
    assert nav.start(goto(), b.telemetry()).payload["status"] == "STARTED"
    clock.now = 4.999
    assert not nav.tick(b.telemetry()) and not b.records("state")
    b.cached, clock.now = True, 5
    assert not nav.tick(b.telemetry())
    b.cached, clock.now = False, 9.999
    assert not nav.tick(b.telemetry()) and len(b.records("state")) == 1
    clock.now = 10
    assert not nav.tick(b.telemetry())
    same = b.telemetry()
    assert not nav.tick(same) and not nav.tick(same)
    assert not nav.tick(dict(b.telemetry(), stationary=False))
    assert not nav.tick(b.telemetry())
    arrived, returning = nav.tick(b.telemetry())
    assert arrived.payload["status"] == "ARRIVED" and not arrived.terminal
    assert returning.payload["status"] == "RETURNING_ORIGIN" and returning.payload["poi_id"] == "welcome_origin"
    outbound, inbound = b.records("navigate")
    assert outbound["task_id"] != inbound["task_id"]
    assert inbound["target"] == bindings()["pois"]["welcome_origin"]["target"]
    clock.now = 15
    assert not nav.tick(b.telemetry()) and not nav.tick(b.telemetry())
    end, = nav.tick(b.telemetry())
    assert end.terminal and end.payload == dict(task_id="guide", poi_id="welcome_origin",
                                                elapsed_ms=15000, status="ARRIVED", reason=None)
    assert not nav.active and len(b.records("navigate")) == 2


@pytest.mark.parametrize("progress", [
    ["PncServiceState_RUNNING"],
    ["PncServiceState_IDLE", "PncServiceState_PAUSED", "PncServiceState_RUNNING"],
])
def test_pnc_progress_then_success_needs_two_fresh_still_frames(progress):
    b, clock = FakeBridge(), Clock()
    nav = NavExecutor(b, bindings(), clock=clock)
    nav.start(goto(auto=False), b.telemetry())
    ticket = nav.active.ticket
    for idx, status in enumerate([*progress, "PncServiceState_SUCCESS"], 1):
        b.status = status
        b.sample["pose"]["x"] = float(idx)
        clock.now += 5
        assert not nav.tick(b.telemetry())
        assert nav.active.arrived is (status == "PncServiceState_SUCCESS")
    assert b.records("state") == [ticket] * (len(progress) + 1)
    assert not b.records("resume")  # Never resume a pause owned by native PNC.
    frame = b.telemetry()
    assert not nav.tick(frame) and not nav.tick(frame)
    assert not nav.tick(dict(b.telemetry(), motion_free=False))
    assert not nav.tick(b.telemetry())
    arrived, = nav.tick(b.telemetry())
    assert arrived.terminal and arrived.payload["status"] == "ARRIVED"
    assert nav.active is None and not b.records("cancel")


@pytest.mark.parametrize("status,reason", [
    ("PncServiceState_FAILED", "PNC_FAILED"),
    ("PncServiceState_UNDEFINED", "PNC_UNDEFINED"),
])
def test_pnc_first_failed_or_undefined_cancels_immediately(status, reason):
    b, clock = FakeBridge(), Clock()
    nav = NavExecutor(b, bindings(), clock=clock)
    nav.start(goto(), b.telemetry())
    ticket = nav.active.ticket
    b.status, clock.now = status, 5
    end, = nav.tick(b.telemetry())
    assert end.terminal and end.payload["status"] == "FAILED" and end.payload["reason"] == reason
    assert b.records("state") == b.records("cancel") == [ticket]
    assert nav.active is None and len(b.records("navigate")) == 1


@pytest.mark.parametrize("cached", [False, True])
def test_pnc_idle_allows_one_more_poll_only(cached):
    b, clock = FakeBridge(), Clock()
    nav = NavExecutor(b, bindings(), clock=clock)
    nav.start(goto(), b.telemetry())
    ticket = nav.active.ticket
    b.status, clock.now = "PncServiceState_IDLE", 5
    assert not nav.tick(b.telemetry()) and not nav.active.arrived
    clock.now = 9.999
    assert not nav.tick(b.telemetry()) and b.records("state") == [ticket]
    if cached:
        b.cached, b.status = True, "PncServiceState_SUCCESS"
    clock.now = 10
    end, = nav.tick(b.telemetry())
    assert end.terminal and end.payload["status"] == "FAILED"
    assert end.payload["reason"] == ("PNC_STATE_UNCONFIRMED" if cached else "PNC_IDLE_TIMEOUT")
    assert b.records("cancel") == [ticket] and nav.active is None


def test_origin_never_returns_again_and_obstacle_pause_resume():
    b, clock = FakeBridge(), Clock()
    nav = NavExecutor(b, bindings(), clock=clock)
    nav.start(goto("welcome_origin"), b.telemetry())
    assert nav.tick(dict(b.telemetry(), blockers=["OBSTACLE"]))[0].payload["status"] == "AVOIDING_OBSTACLE"
    nav.tick(b.telemetry())
    assert b.records("pause") == b.records("resume") == [nav.active.ticket]
    clock.now = 5
    nav.tick(b.telemetry())
    nav.tick(b.telemetry())
    assert nav.tick(b.telemetry())[0].terminal
    assert len(b.records("navigate")) == 1


@pytest.mark.parametrize("change,reason", [
    ({"battery_pct": [90, 19]}, "LOW_BATTERY"), ({"battery_pct": [None, None]}, "BATTERY_UNKNOWN"),
    ({"map_id": 13}, "MAP_MISMATCH"), ({"estop": True}, "ESTOP"),
    ({"localization_ok": False}, "LOCALIZATION_UNAVAILABLE"), ({"charging": True}, "RECHARGE_PROTECTED"),
    ({"charging": None}, "RECHARGE_PROTECTED"),
])
def test_navigation_protection_before_and_during(change, reason):
    b = FakeBridge()
    nav = NavExecutor(b, bindings())
    assert nav.validate_command(goto(), dict(b.telemetry(), **change)) == reason
    nav.start(goto(), b.telemetry())
    end, = nav.tick(dict(b.telemetry(), **change))
    assert end.payload["reason"] == reason and end.terminal and b.records("cancel")


@pytest.mark.parametrize("kind,method", [("play_tts", "tts"), ("play_action", "action"),
                                         ("set_expression", "expression"), ("play_dance", "action")])
def test_driver_start_busy_and_complete(kind, method):
    b = FakeBridge()
    driver = AimdkActionDriver(b)
    assert isinstance(driver, ActionDriverProtocol)
    state = driver.start(kind, item(kind, resource_id="untrusted", path="ignored"))
    assert state.status == "STARTED" and driver.is_busy() and driver.active_action() == state
    assert driver.validate_command(kind, item(kind)) == "BUSY"
    request, = b.records(method)
    assert "path" not in request and request.get("resource_id") != "untrusted"
    assert request.get("resource_id") == {
        "play_action": "v32_danhui_Skeleton0_ta", "set_expression": 3, "play_dance": "放克派对", "play_tts": None,
    }[kind]
    if kind in ("play_action", "play_dance"):
        assert b.calls[0] == ("scan", 2.0) and request["require_clearance_2m"] is True
    assert driver.poll().status == "COMPLETED" and not driver.is_busy()


@pytest.mark.parametrize("status,expected", [
    ("TTSStatusType_InQue", "STARTED"), ("ttsstatustype_pLaYiNg", "STARTED"),
    ("STARTED", "STARTED"), ("PLAYING", "STARTED"), ("QUEUED", "STARTED"),
    ("TTSStatusType_Finished", "COMPLETED"), ("TTSStatusType_Completed", "COMPLETED"),
    ("TTSStatusType_Begin", "STARTED"), ("TTSStatusType_End", "COMPLETED"),
    ("TTSStatusType_Stop", "ABORTED"), ("notinque", "STARTED"), ("FINISHED", "COMPLETED"),
    ("TTSStatusType_Stopped", "ABORTED"), ("TTSStatusType_Aborted", "ABORTED"),
    ("TTSStatusType_Failed", "FAILED"), ("TTSStatusType_Error", "FAILED"),
])
def test_tts_status_normalization(status, expected):
    b = FakeBridge()
    driver = AimdkActionDriver(b)
    driver.start("play_tts", item("play_tts"))
    b.action_status = status
    result = driver.poll()
    assert result.status == expected and driver.is_busy() is (expected == "STARTED")
    assert result.error == ("ACTION_" + expected if expected in ("FAILED", "ABORTED") else None)
    assert not b.records("stop_tts")


def test_driver_handles_first_absence_and_resets_playback_evidence_per_trace():
    b = FakeBridge()
    driver = AimdkActionDriver(b)
    for cmd, sequence in (("first", ["NOTInQue", "Begin", "NOTInQue"]), ("second", ["NOTInQue", "End"])):
        assert driver.start("play_tts", item("play_tts", cmd_id=cmd)).status == "STARTED"
        for index, state in enumerate(sequence):
            b.action_status = "TTSStatusType_" + state
            assert driver.poll().status == ("COMPLETED" if index == len(sequence) - 1 else "STARTED")
    assert [p["trace_id"] for p in b.records("tts")] == ["first", "second"]
    assert not b.records("stop_tts")


def test_driver_repeated_absence_stops_without_replaying_or_claiming_completion():
    b = FakeBridge()
    driver = AimdkActionDriver(b)
    driver.start("play_tts", item("play_tts"))
    b.action_status = "TTSStatusType_NOTInQue"
    for _ in range(7):
        assert driver.poll().status == "STARTED"
    result = driver.poll()
    assert result.status == "FAILED" and result.error == "TTS_END_UNCONFIRMED"
    assert len(b.records("tts")) == 1 and b.records("stop_tts") == ["item"]
    assert not driver.is_busy()


@pytest.mark.parametrize("status", [None, 1, "unrelated_Finished", "TTSStatusType_Unknown"])
def test_unknown_tts_status_fails_and_stops_trace(status):
    b = FakeBridge()
    driver = AimdkActionDriver(b)
    driver.start("play_tts", item("play_tts"))
    b.action_status = status
    result = driver.poll()
    assert result.status == "FAILED" and result.error == "ACTION_STATUS_UNKNOWN"
    assert b.records("stop_tts") == ["item"] and not driver.is_busy()


@pytest.mark.parametrize("distance,age,count,reason", [
    (1.99, 0, 12, "CLEARANCE_BLOCKED"), (None, None, 0, "CLEARANCE_UNAVAILABLE"),
    (math.nan, 0, 1, "CLEARANCE_UNAVAILABLE"), (math.inf, 0, 1, "CLEARANCE_UNAVAILABLE"),
    (-1, 0, 1, "CLEARANCE_UNAVAILABLE"), (3, 501, 2, "CLEARANCE_UNAVAILABLE"),
    (3, 5, 0, "CLEARANCE_UNAVAILABLE"),
])
@pytest.mark.parametrize("kind", ["play_action", "play_dance"])
def test_motion_blocked_even_when_bridge_claims_clear(distance, age, count, reason, kind):
    b = FakeBridge()
    b.clear = ClearanceReport(True, distance, age, "scan", None, count)
    driver = AimdkActionDriver(b)
    state = driver.start(kind, item(kind))
    assert state.status == "FAILED" and state.error == reason and b.calls == [("scan", 2.0)]


@pytest.mark.parametrize("kind", ["play_action", "play_dance"])
def test_motion_ongoing_scan_and_status_correlation(kind):
    b = FakeBridge()
    driver = AimdkActionDriver(b)
    driver.start(kind, item(kind))
    b.clear = http.unavailable()
    assert driver.poll().error == "CLEARANCE_UNAVAILABLE" and b.records("stop")
    driver.start("play_tts", item("play_tts"))
    b.aimdk_tts_status = lambda trace_id: dict(ok=True, trace_id="different", tts_status="COMPLETED")
    assert driver.poll().error == "ACTION_RECEIPT_MISMATCH" and b.records("stop_tts") == ["item"]


@pytest.mark.parametrize("state", list(protocol.CHECKIN_GESTURES))
def test_all_checkin_states_and_static_privacy(state):
    b = FakeBridge()
    driver = AimdkActionDriver(b)
    cue = gesture(state)
    assert driver.validate_command("checkin_gesture", cue) is None
    result = driver.start("checkin_gesture", cue)
    assert result.item_index == 0 and result.program_id == "checkin"
    if cue["gesture_target"] == "step_back_privacy":
        assert result.status == "COMPLETED" and not b.calls
        b.sample["stationary"] = False
        assert driver.start("checkin_gesture", cue).error == "NOT_STATIONARY" and not b.calls
    else:
        request, = b.records("action")
        assert request["gesture_target"] == cue["gesture_target"]
        assert request["resource_id"] == driver.resources["gestures"][cue["gesture_target"]]
        assert driver.poll().status == "COMPLETED"
    assert not b.records("navigate")


@pytest.mark.parametrize("mapping", [{}, {"gestures": {"step_back_privacy": 114}},
                                     {"gestures": {"step_back_privacy": "v32_danhui_Skeleton0_ta"}}])
def test_privacy_always_reads_telemetry_and_never_dispatches(mapping):
    b = FakeBridge()
    driver = AimdkActionDriver(b, mapping)
    cue = gesture("PAY_NOTICE")
    assert driver.validate_command("checkin_gesture", cue) is None
    assert driver.start("checkin_gesture", cue).status == "COMPLETED"
    assert b.sample["timestamp_ms"] == 2  # Exactly one telemetry read.
    for change in (dict(ok=False), dict(stationary=False), dict(motion_free=False),
                   dict(estop=True), dict(estop=None), dict(stationary=1), dict(motion_free=None)):
        b.sample = dict(FakeBridge().sample, **change)
        result = driver.start("checkin_gesture", cue)
        assert result.status == "FAILED" and result.error == "NOT_STATIONARY"
    assert not driver.is_busy() and not b.calls


def test_probe_resource_map_and_unmapped_apology_expression():
    b = FakeBridge()
    driver = AimdkActionDriver(b)
    raw = json.loads(RESOURCE_MAP.read_text(encoding="utf-8"))
    assert driver.resources == raw == {
        "actions": dict(bow_welcome="v31_jugongzhixie2_Skeleton1", wave_hands="v32_danhui_Skeleton0_ta",
                        photo_pose="v31_heart_pose", hand_heart="v31_heart_pose",
                        point_front="/agibot/data/resources/default/motion/guide_towards/wbc.mcap",
                        point_left="/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
                        point_right="/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap",
                        greet_wave="mc:见面招手.db", taiji_pose="mc:打太极拳.db",
                        shrug_apology="mc:摊手.db", look_around="mc:观望.db"),
        "dances": dict(simple_action_dance="灵创-简单动作", solo_dance_01="灵创-duwu",
                       welcome_dance_01="放克派对", wedding_celebration_01="babyshark6_finetune",
                       festival_dance_01="灵创-太极"),
        "expressions": dict(neutral=3, smile=3, welcome=11, happy=12, apology=None),
        "gestures": dict(kiosk_screen="v32_danhui_Skeleton0_ta", id_reader="v32_danhui_Skeleton0_ta",
                         camera="v32_danhui_Skeleton0_ta", card_slot="v32_danhui_Skeleton0_ta",
                         step_back_privacy=None, wave_hands="v32_danhui_Skeleton0_ta",
                         apology="v31_jugongzhixie2_Skeleton1", point_front_desk="v32_danhui_Skeleton0_ta"),
    }
    for key, expected in (("actions", protocol.ACTIONS),
                          ("dances", protocol.DANCES), ("gestures", protocol.TARGETS)):
        assert set(raw[key]) == set(expected)
        assert {161, 162}.isdisjoint(raw[key].values())
    assert set(raw["expressions"]).issubset(set(protocol.EXPRESSIONS))
    assert {161, 162}.isdisjoint(raw["expressions"].values())
    result = driver.start("set_expression", item("set_expression", expression_id="apology"))
    assert result.status == "FAILED" and result.error == "RESOURCE_UNMAPPED" and not b.calls


@pytest.mark.parametrize("resource", [None, 161, 162, "161", "162"])
def test_unsafe_motion_mapping_never_reaches_bridge(resource):
    b = FakeBridge()
    cue = gesture("WAIT_ID")
    driver = AimdkActionDriver(b, {"actions": {"wave_hands": resource}, "gestures": {"id_reader": resource}})
    assert driver.start("play_action", item("play_action")).error == "RESOURCE_UNMAPPED"
    assert driver.start("checkin_gesture", cue).error == "RESOURCE_UNMAPPED"
    assert not b.calls


def test_missing_resource_groups_fail_closed_except_privacy():
    b = FakeBridge()
    driver = AimdkActionDriver(b, {})
    for kind in ("set_expression", "play_action", "play_dance"):
        assert driver.start(kind, item(kind)).error == "RESOURCE_UNMAPPED"
    for state, target in protocol.CHECKIN_GESTURES.items():
        if target != "step_back_privacy":
            assert driver.start("checkin_gesture", gesture(state)).error == "RESOURCE_UNMAPPED"
    assert not b.calls


def hub(b, clock, path=":memory:"):
    return LiveController("robot", path, b, mode="live", bindings=bindings(), clock=clock)


def pong(controller, second=0):
    frame = protocol.envelope("robot", "hub.pong", dict(server_time=f"2026-12-20T01:00:{second:02d}Z"))
    controller.receive(frame)
    return frame


def command(controller, kind, data):
    return controller.receive(protocol.envelope("robot", "cmd." + kind, data))["payload"]


def drain(controller):
    events = []
    while (event := controller.pending()) is not None:
        events.append(event)
        controller.sent(event)
    return events


@pytest.mark.parametrize("kind,stop,status", [
    ("goto_poi", "cancel", "CANCELLED"), ("play_tts", "stop_tts", "ABORTED"),
    ("play_action", "stop", "ABORTED"), ("play_dance", "stop", "ABORTED"),
])
def test_watchdog_replay_on_reconnect_no_resumption(kind, stop, status):
    b, clock = FakeBridge(), Clock()
    with hub(b, clock) as c:
        c.connected()
        first = pong(c, 2)
        data = goto() if kind == "goto_poi" else item(kind)
        assert command(c, kind, data)["accepted"]
        drain(c)
        clock.now = 4.999
        pong(c, 1)
        pong(c, 2)
        first["payload"]["server_time"] = "2026-12-20T01:00:04Z"
        c.receive(first)
        assert c.watchdog() and not b.records(stop)
        clock.now = 5
        assert not c.watchdog() and len(b.records(stop)) == 1
        pending = c.pending()
        assert pending["payload"]["status"] == status
        assert pending["payload"].get("reason", pending["payload"].get("error")) == "HUB_DISCONNECTED"
        c.connected()
        pong(c, 6)
        assert drain(c) == [pending]
        assert command(c, kind, data)["accepted"] and drain(c) == [pending]
        assert not c.nav.active and not c.driver.is_busy()


def test_cancel_idempotence_conflict_and_task_id():
    b, clock = FakeBridge(), Clock()
    with hub(b, clock) as c:
        c.connected()
        pong(c)
        assert command(c, "goto_poi", goto())["accepted"]
        assert command(c, "goto_poi", goto())["accepted"] and len(b.records("navigate")) == 1
        assert command(c, "goto_poi", goto("luggage"))["reject_reason"] == "CMD_ID_CONFLICT"
        assert command(c, "cancel_task", dict(cmd_id="cancel", task_id="guide", reason="stop"))["accepted"]
        assert drain(c)[-1]["payload"]["status"] == "CANCELLED"
        assert len(b.records("cancel")) == 1
        assert command(c, "goto_poi", dict(goto(), cmd_id="again"))["reject_reason"] == "TASK_ID_CONFLICT"


def test_whitelist_versioning_persistence_and_local_prompt(tmp_path):
    b, clock = FakeBridge(), Clock()
    path = tmp_path / "journal.sqlite"
    data = dict(cmd_id="sync", guest_floors=[1, 2], staff_floors=[1, 2, 3], updated_at="2026-12-20T01:00:00Z")
    with hub(b, clock, path) as c:
        c.connected()
        pong(c)
        assert command(c, "sync_floor_whitelist", data)["accepted"]
        assert command(c, "sync_floor_whitelist", dict(data, cmd_id="same"))["accepted"]
        for key, change, reason in [("guest_floors", [3], "WHITELIST_CONFLICT"),
                                    ("staff_floors", [True], "INVALID_PAYLOAD"),
                                    ("updated_at", "2026-12-19T01:00:00Z", "STALE_WHITELIST")]:
            ack = command(c, "sync_floor_whitelist", {**data, "cmd_id": key, key: change})
            assert ack["reject_reason"] == reason
    with hub(b, clock, path) as c:
        c.connected()
        pong(c, 1)
        assert c.floor_allowed("staff", 3) and not c.floor_allowed("guest", 3)
        assert not c.floor_allowed("staff", True) and not c.floor_allowed("admin", 1)
        assert not c.elevator("trip", "guest", 3, "CALLING_ELEVATOR")
        assert drain(c)[0]["payload"]["phase"] == "WHITELIST_BLOCKED" and b.records("tts")


def test_estop_latched_after_reconnect_and_process_restart(tmp_path):
    b, clock = FakeBridge(), Clock()
    path = tmp_path / "journal.sqlite"
    with hub(b, clock, path) as c:
        c.connected()
        pong(c)
        command(c, "goto_poi", goto())
        assert command(c, "estop", dict(cmd_id="stop", reason="operator"))["accepted"]
        assert b.records("estop") and drain(c)[-1]["payload"]["reason"] == "ESTOP"
        assert c.heartbeat()["payload"]["active_mode"] == "ESTOP"
    with hub(FakeBridge(), clock, path) as c:
        c.connected()
        pong(c, 1)
        assert command(c, "play_tts", item("play_tts"))["reject_reason"] == "ESTOP"


def test_clearance_result_then_negative_dance_ack():
    b, clock = FakeBridge(), Clock()
    b.clear = ClearanceReport(False, 1.4, 20, "scan", "CLEARANCE_BLOCKED", 10)
    with hub(b, clock) as c:
        c.connected()
        pong(c)
        command(c, "check_clearance_2m", dict(cmd_id="scan", program_id="program", radius_m=2.0))
        assert command(c, "play_dance", item("play_dance"))["reject_reason"] == "CLEARANCE_BLOCKED"
        scan, dance, failed = drain(c)
        assert scan["payload"]["min_obstacle_m"] == dance["payload"]["min_obstacle_m"] == 1.4
        assert failed["payload"]["error"] == "CLEARANCE_BLOCKED" and not b.records("action")


def test_observe_null_heartbeat_and_no_actuation():
    b = FakeBridge()
    b.sample.update(battery_pct=None, pose=None, charging=None, estop=None, localization_ok=False)
    with LiveController("robot", ":memory:", b) as c:
        c.connected()
        pong(c)
        heartbeat = c.heartbeat()["payload"]
        assert all(heartbeat[k] is None for k in ("battery_pct", "charging", "pose", "estop"))
        assert heartbeat["alerts"][0]["code"] == "OBSERVE_ONLY"
        for kind, data in (("goto_poi", goto()), ("play_tts", item("play_tts")),
                           ("estop", dict(cmd_id="stop", reason="test"))):
            assert command(c, kind, data)["reject_reason"] == "OBSERVE_ONLY"
        assert not b.calls


@pytest.mark.parametrize("pose,expected_pose", [
    (None, None),
    (dict(x=1.24, y=-.35, yaw=.12, floor="1F", frame_id="map"),
     dict(x=1.24, y=-.35, yaw=.12, floor="1F")),
    (dict(x=1, y=2, yaw=None, floor="1F"), None),
    (dict(x=1, y=2, yaw=.12, floor=" "), None),
])
def test_loopback_observe_dual_battery_and_unknown_charging(loopback_bridge, pose, expected_pose):
    url, routes, requests = loopback_bridge
    routes["GET", "/api/v1/telemetry"] = 200, dict(
        ok=True, timestamp_ms=1234, battery_pct=[100, 100], charging=None, estop=False,
        pose=pose, localization_ok=True, stationary=None, motion_free=None, map_id=17,
        alerts=[], blockers=[])
    with LiveController("robot", ":memory:", http.BridgeClient(url, "test-token")) as c:
        c.connected()
        pong(c)
        frame = c.heartbeat()
        assert protocol.valid_frame("robot", frame) and frame["type"] == "robot.heartbeat"
        assert frame["payload"] == dict(
            battery_pct=100, charging=None, estop=False, localization_ok=expected_pose is not None,
            pose=expected_pose, active_mode="IDLE", current_task_id=None,
            alerts=[dict(code="OBSERVE_ONLY", severity="warn", message="OBSERVE_ONLY")])
        assert command(c, "checkin_gesture", gesture("PAY_NOTICE"))["reject_reason"] == "OBSERVE_ONLY"
    assert requests == [("GET", "/api/v1/health", None), ("GET", "/api/v1/telemetry", None)]


def test_cli_requires_both_explicit_flags():
    assert cli.parse_args([]).mode == "observe"
    assert cli.parse_args(["--allow-live-motion"]).mode == "observe"
    with pytest.raises(SystemExit):
        cli.parse_args(["--mode", "live"])
    with pytest.raises(SystemExit):
        cli.parse_args(["--mode", "live", "--allow-live"])
    assert cli.parse_args(["--mode", "live", "--allow-live-motion"]).mode == "live"


def test_wss_session_sends_immediate_then_one_second_heartbeat_and_renews(monkeypatch):
    """Exercise the frozen session loop with an in-memory WebSocket transport."""
    b, sent, leases = FakeBridge(), [], []
    renew = b.renew_lease

    def timed_renew(session_id, ttl_ms):
        leases.append(monotonic())
        return renew(session_id, ttl_ms)

    b.renew_lease = timed_renew

    class Socket:
        def __init__(self, uri, **kwargs):
            assert uri == "wss://example.test/ws/robot?device_id=robot"
            assert kwargs["additional_headers"] == {"Authorization": "Bearer test"}
            assert kwargs["proxy"] is None
            self.replies = asyncio.Queue()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            pass

        async def send(self, message):
            assert json.loads(message)["type"] == "robot.heartbeat"
            sent.append(monotonic())
            self.replies.put_nowait(json.dumps(protocol.envelope(
                "robot", "hub.pong", dict(server_time=f"2026-12-20T00:00:0{len(sent)}Z"))))

        async def recv(self):
            if len(sent) >= 2:
                c.disconnected()
                return ""
            return await self.replies.get()

    async def exercise():
        async def ticks():
            while True:
                c.tick()
                await asyncio.sleep(.05)

        task = asyncio.create_task(ticks())
        try:
            await asyncio.wait_for(client.session(c, "wss://example.test", "test"), 3)
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    monkeypatch.setattr(client, "DirectConnection", Socket)
    with hub(b, monotonic) as c:
        asyncio.run(exercise())
        assert len(sent) == 2 and .9 <= sent[1] - sent[0] < 1.4
        assert len(leases) >= 2 and all(0 < y - x <= 1 for x, y in zip(leases, leases[1:]))
        assert len({session for session, _ in b.records("lease")}) == 1
        assert all(1000 <= ttl <= 5000 for _, ttl in b.records("lease"))
        assert c.lease is None


def test_disconnect_during_return_cancels_new_ticket_and_replays(tmp_path):
    b, clock = FakeBridge(), Clock()
    path = tmp_path / "return.sqlite"
    with hub(b, clock, path) as c:
        c.connected()
        pong(c)
        assert command(c, "goto_poi", goto())["accepted"]
        for i in range(1, 23):
            clock.now = i / 4
            if i % 4 == 0:
                pong(c, i // 4)
            c.lease.renew()
            c.tick()
        assert [event["payload"]["status"] for event in drain(c)] == [
            "STARTED", "ARRIVED", "RETURNING_ORIGIN"]
        ticket = c.nav.active.ticket
        c.disconnected()
        assert b.records("cancel") == [ticket]
    with hub(b, clock, path) as c:
        c.connected()
        pong(c, 7)
        event, = drain(c)
        assert event["payload"]["poi_id"] == "welcome_origin"
        assert event["payload"]["reason"] == "HUB_DISCONNECTED"
        assert not c.nav.active and len(b.records("navigate")) == 2


def test_cancel_not_confirmed_stops_lease_and_blocks_motion():
    b, clock = FakeBridge(), Clock()
    b.control_ok = False
    with hub(b, clock) as c:
        c.connected()
        pong(c)
        command(c, "goto_poi", goto())
        command(c, "cancel_task", dict(cmd_id="cancel", task_id="guide", reason="stop"))
        event = drain(c)[-1]["payload"]
        assert event["status"] == "FAILED" and event["reason"] == "CANCEL_UNCONFIRMED"
        assert c.lease.done.is_set()
        assert command(c, "play_tts", item("play_tts"))["reject_reason"] == "STOP_UNCONFIRMED"


def test_unconfirmed_estop_still_latches_and_aborts():
    b, clock = FakeBridge(), Clock()
    b.estop = lambda cmd_id, reason: {"ok": True, "cmd_id": cmd_id, "estop_latched": False}
    with hub(b, clock) as c:
        c.connected()
        pong(c)
        command(c, "play_tts", item("play_tts"))
        ack = command(c, "estop", dict(cmd_id="stop", reason="operator"))
        assert ack["reject_reason"] == "ESTOP_UNCONFIRMED"
        assert c.latched and c.lease.done.is_set() and b.records("stop_tts")
        assert drain(c)[-1]["payload"]["status"] == "ABORTED"


@pytest.mark.parametrize("failure", ["lease", "estop", "low", "stale"])
def test_ongoing_action_local_protection(failure):
    b, clock = FakeBridge(), Clock()
    with hub(b, clock) as c:
        c.connected()
        pong(c)
        command(c, "play_action", item("play_action"))
        clock.now = .25
        if failure == "lease":
            b.lease_ok = False
        elif failure == "estop":
            b.sample["estop"] = True
        elif failure == "low":
            b.sample["battery_pct"] = [18, 95]
        else:
            clock.now = 1.2
            b.telemetry = lambda: deepcopy(b.sample)
        c.lease.renew()
        c.tick()
        expected = {"lease": "LEASE_UNCONFIRMED", "estop": "ESTOP",
                    "low": "LOW_BATTERY", "stale": "TELEMETRY_UNAVAILABLE"}
        assert b.records("stop") == [expected[failure]]
        assert drain(c)[-1]["payload"]["status"] == "ABORTED"


def test_transient_telemetry_timeout_keeps_fresh_sample_until_3s_expiry():
    b, clock = FakeBridge(), Clock()
    with hub(b, clock) as c:
        c.connected()
        pong(c)
        assert command(c, "goto_poi", {"cmd_id": "g1", "task_id": "t1", "poi_id": "front_desk",
                                       "auto_return_origin": False, "spoken_intro": ""})["accepted"]
        original = b.telemetry
        b.telemetry = lambda: (_ for _ in ()).throw(http.BridgeError("BRIDGE_TIMEOUT", "telemetry"))
        clock.now = 1.5
        c.lease.renew()
        c.tick()
        assert c.nav.active is not None and not b.records("cancel")
        clock.now = 3.05
        c.lease.renew()
        c.tick()
        assert c.nav.active is None and b.records("cancel")
        assert drain(c)[-1]["payload"]["reason"] == "TELEMETRY_UNAVAILABLE"
        b.telemetry = original


def test_invalid_or_missing_pong_does_not_authorize_motion():
    b, clock = FakeBridge(), Clock()
    with hub(b, clock) as c:
        c.connected()
        c.receive(protocol.envelope("robot", "hub.pong", {"server_time": "not-a-time"}))
        assert command(c, "goto_poi", goto())["reject_reason"] == "HUB_DISCONNECTED"
        assert not b.calls
        pong(c, 1)
        b.sample["map_id"] = 18
        clock.now = .2
        c.tick()
        assert command(c, "goto_poi", dict(goto(), cmd_id="new"))["reject_reason"] == "MAP_MISMATCH"
        assert not b.records("navigate")


def test_last_clearance_read_crossing_pong_deadline_never_starts_dance():
    b, clock = FakeBridge(), Clock()
    scan = b.clearance

    def slow_scan(radius):
        if b.records("scan"):
            clock.now = 5.01
        return scan(radius)

    b.clearance = slow_scan
    with hub(b, clock) as c:
        c.connected()
        pong(c)
        clock.now = 4.8
        c.lease.renew()
        c.tick()
        command(c, "play_dance", item("play_dance"))
        assert not c.watchdog() and not b.records("action")
        assert drain(c)[-1]["payload"]["error"] == "HUB_DISCONNECTED"


def test_missing_bridge_acceptance_cannot_become_success():
    b = FakeBridge()
    b.pnc_navigate = lambda payload: dict(ok=True, task_id=payload["task_id"])
    nav = NavExecutor(b, bindings())
    result = nav.start(goto(), b.telemetry())
    assert result.payload["reason"] == "PNC_UNCONFIRMED" and b.records("cancel")
    b.aimdk_tts = lambda payload: dict(ok=True, trace_id=payload["trace_id"])
    state = AimdkActionDriver(b).start("play_tts", item("play_tts"))
    assert state.status == "FAILED" and state.error == "ACTION_UNCONFIRMED" and b.records("stop_tts")


def test_live_requires_bridge_authorization_even_with_safe_telemetry():
    b = FakeBridge()
    b.allow_motion = False
    with hub(b, Clock()) as c:
        c.connected()
        pong(c)
        assert command(c, "goto_poi", goto())["reject_reason"] == "MOTION_NOT_AUTHORIZED"
        assert not b.records("lease") and not b.records("navigate")


def test_checkin_gesture_preempts_active_checkin_tts():
    b, clock = FakeBridge(), Clock()
    with hub(b, clock) as c:
        c.connected()
        pong(c)
        tts_ack = command(c, "play_tts", dict(
            item("play_tts"), cmd_id="tts_1", program_id="checkin_tts:chk_1",
        ))
        assert tts_ack["accepted"] is True
        assert c.heartbeat()["payload"]["active_mode"] == "CHECKIN_GUIDE"
        gesture_ack = command(c, "checkin_gesture", dict(
            gesture("ARRIVED"), cmd_id="ges_2", session_id="chk_1",
        ))
        assert gesture_ack["accepted"] is True
        assert b.records("stop_tts") == ["tts_1"]
        assert b.records("action") and b.records("action")[-1]["cmd_id"] == "ges_2"
        events = [e["payload"] for e in drain(c) if e["type"] == "action.progress"]
        assert any(p["cmd_id"] == "tts_1" and p["status"] == "ABORTED" and p["error"] == "CHECKIN_NEXT_STEP"
                   for p in events)
        assert any(p["cmd_id"] == "ges_2" and p["status"] == "STARTED" for p in events)


def test_clear_estop_unlocks_and_rejects_hardware_estop(tmp_path):
    b, clock = FakeBridge(), Clock()
    path = tmp_path / "unlock.sqlite"
    with hub(b, clock, path) as c:
        c.connected()
        pong(c)
        assert command(c, "estop", dict(cmd_id="stop1", reason="manager_estop"))["accepted"] is True
        assert c.latched is True and c.journal.stopped() is True
        assert c.heartbeat()["payload"]["active_mode"] == "ESTOP"

        # Hardware estop still active -> reject clear_estop and keep latch.
        b.sample["estop"] = True
        rejected = command(c, "clear_estop", dict(cmd_id="clr1", reason="manager_unlock"))
        assert rejected["accepted"] is False and rejected["reject_reason"] == "HARDWARE_ESTOP_ACTIVE"
        assert c.latched is True and c.journal.stopped() is True

        # Hardware estop released -> clear latch, recreate lease, return IDLE.
        b.sample["estop"] = False
        accepted = command(c, "clear_estop", dict(cmd_id="clr2", reason="manager_unlock"))
        assert accepted["accepted"] is True
        assert c.latched is False and c.journal.stopped() is False
        assert c.heartbeat()["payload"]["active_mode"] == "IDLE"
