"""End-to-end loopback integration tests: real BridgeServer <-> BridgeClient <-> LiveController."""

from __future__ import annotations

import json
import struct
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from modules.module_a_nav.live import hdu_bridge
from modules.module_a_nav.live.bridge_client import BridgeClient, BridgeError
from modules.module_a_nav.live.controller import LiveController
from modules.module_a_nav.live.nav_executor import POI_IDS
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub import protocol

RESOURCE_MAP_PATH = Path("modules/module_a_nav/live/resource_map.json")
DEVICE_ID = "a3u-nanhu-01"


class _Clock:
    def __init__(self, start: float = 100.0):
        self.now = start

    def seconds(self) -> float:
        return self.now

    def ms(self) -> int:
        return int(self.now * 1000)

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _bindings() -> dict:
    return {
        "map_id": 17,
        "pois": {
            name: {
                "target": {"source": "map", "id": idx, "x": float(idx), "y": 0.0, "yaw": 0.1},
                "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
                "payload": {"map_id": 17, "target_id": idx},
            }
            for idx, name in enumerate(sorted(POI_IDS), 1)
        },
    }


def _bridge_resources() -> dict:
    raw = json.loads(RESOURCE_MAP_PATH.read_text(encoding="utf-8"))
    mapping = {
        "expressions": "expression",
        "actions": "action",
        "dances": "dance",
        "gestures": "checkin_gesture",
    }
    return {
        target: {k: v for k, v in raw[src].items() if v is not None}
        for src, target in mapping.items()
    }


def _cloud(points: list[tuple[float, float, float]]) -> SimpleNamespace:
    fields = [
        SimpleNamespace(name="x", offset=0, datatype=7, count=1),
        SimpleNamespace(name="y", offset=4, datatype=7, count=1),
        SimpleNamespace(name="z", offset=8, datatype=7, count=1),
    ]
    buf = bytearray()
    for x, y, z in points:
        buf.extend(struct.pack("<fff", x, y, z))
    return SimpleNamespace(
        width=len(points),
        height=1,
        point_step=12,
        row_step=len(points) * 12,
        fields=fields,
        is_bigendian=False,
        data=bytes(buf),
    )


class _FakeRobotRpc:
    def __init__(self, *, allow_idle: bool = False):
        self.allow_idle = allow_idle
        self.calls: list[tuple[str, dict]] = []
        self.pnc_state = "PncServiceState_RUNNING"
        self.tts_sequence = ["TTSStatusType_Playing", "TTSStatusType_NOTInQue"]
        self.action_status = "COMPLETED"
        self.telemetry = {
            "map_id": 17,
            "pose": {"x": 1.0, "y": 2.0, "yaw": 0.1, "floor": "1F"},
            "localization_ok": True,
            "stationary": True,
            "motion_free": True,
            "battery_pct": [95, 92],
            "charging": False,
            "estop": False,
            "motion_action": "MotionControlAction_MOTION",
            "alerts": [],
            "blockers": [],
        }

    def call(self, method: str, payload: dict) -> dict:
        self.calls.append((method, dict(payload)))
        if method == "Telemetry":
            return {"ok": True, "data": dict(self.telemetry)}
        if method == "PlanningNaviToGoal":
            return {
                "header": {"code": "0"},
                "state": "CommonState_SUCCESS",
                "task_id": payload["task_id"],
            }
        if method == "ActionGetState":
            return {
                "header": {"code": "0"},
                "state": self.pnc_state,
                "task_id": payload["task_id"],
            }
        if method == "ActionCancel":
            return {
                "header": {"code": "0"},
                "state": "CommonState_SUCCESS",
                "task_id": payload["task_id"],
                "cancelled": True,
            }
        if method in ("ActionPause", "ActionResume"):
            return {
                "header": {"code": "0"},
                "state": "CommonState_SUCCESS",
                "task_id": payload["task_id"],
            }
        if method == "PlayTTS":
            return {"ok": True, "accepted": True, "trace_id": payload["trace_id"]}
        if method == "GetAudioStatus":
            status = self.tts_sequence.pop(0) if self.tts_sequence else "TTSStatusType_NOTInQue"
            return {
                "header": {"code": "0"},
                "trace_id": payload["trace_id"],
                "tts_status": {"trace_id": payload["trace_id"], "tts_status": status},
            }
        if method == "StopTTSTraceId":
            return {"ok": True, "stopped": True, "trace_id": payload["trace_id"]}
        if method in ("Dance", "Action", "Expression", "CheckinGesture"):
            return {"ok": True, "accepted": True, "cmd_id": payload["cmd_id"], "status": "STARTED"}
        if method == "ActionStatus":
            return {"ok": True, "cmd_id": payload["cmd_id"], "status": self.action_status, "error": None}
        if method == "ActionStop":
            return {"ok": True, "stopped": True, "cmd_id": payload["cmd_id"]}
        raise AssertionError(f"Unexpected RPC: {method} {payload}")


def _cmd(msg_id: str, kind: str, payload: dict) -> dict:
    return {
        "msg_id": msg_id,
        "type": f"cmd.{kind}",
        "device_id": DEVICE_ID,
        "timestamp": "2026-12-23T12:00:00+08:00",
        "payload": payload,
    }


def _pong(seq: int) -> dict:
    ts = (datetime(2026, 12, 23, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
          + timedelta(milliseconds=seq * 500))
    return {
        "msg_id": f"pong_{seq}",
        "type": "hub.pong",
        "device_id": DEVICE_ID,
        "timestamp": ts.isoformat(),
        "payload": {"server_time": ts.isoformat()},
    }


def _drain(ctrl: LiveController) -> list[dict]:
    frames = []
    while True:
        event = ctrl.journal.pending()
        if not event:
            return frames
        ctrl.journal.sent(event)
        frames.append(event)


def _handshake(ctrl: LiveController, clock: _Clock, seq: int = 1) -> None:
    ctrl.connected()
    ctrl.receive(_pong(seq))
    clock.advance(0.25)
    ctrl.tick()


def _step(ctrl: LiveController, clock: _Clock, seconds: float, *, sensor=None, cloud=None, pong_seq=None) -> None:
    remaining = seconds
    while remaining > 1e-9:
        dt = min(0.25, remaining)
        clock.advance(dt)
        remaining -= dt
        if ctrl.lease is not None:
            ctrl.lease.renew()
        if sensor is not None and cloud is not None:
            sensor.update("pointcloud", cloud, source="/perception/pcl_filtered_body")
        if pong_seq is not None and remaining <= 1e-9:
            ctrl.receive(_pong(pong_seq))
        ctrl.tick()


def _make_server(rpc: _FakeRobotRpc, clock: _Clock, *, allow_motion: bool):
    sensor = hdu_bridge.ClearanceSensor(z_min=0.1, z_max=2.0, clock=clock.ms)
    bridge = hdu_bridge.Bridge(
        rpc,
        allow_motion=allow_motion,
        sensor=sensor,
        resources=_bridge_resources(),
        clock=clock.ms,
    )
    server = hdu_bridge.BridgeServer(bridge)
    thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()

    def stop():
        server.shutdown()
        thread.join(timeout=2)
        server.server_close()

    return server, sensor, bridge, stop


def test_e2e_observe_only_gate_and_clearance(tmp_path):
    clock = _Clock()
    rpc = _FakeRobotRpc()
    server, sensor, _, stop = _make_server(rpc, clock, allow_motion=False)
    try:
        client = BridgeClient("http://127.0.0.1:18739", timeout=1.0)
        with LiveController(DEVICE_ID, tmp_path / "obs.sqlite", client, mode="observe", clock=clock.seconds) as ctrl:
            _handshake(ctrl, clock)
            hb = ctrl.heartbeat()
            assert hb["payload"]["pose"] == {"x": 1.0, "y": 2.0, "yaw": 0.1, "floor": "1F"}
            assert any(a["code"] == "OBSERVE_ONLY" for a in hb["payload"]["alerts"])

            # No sensor data -> CLEARANCE_UNAVAILABLE
            ack = ctrl.receive(_cmd("c1", "check_clearance_2m", {"cmd_id": "clr_0", "program_id": "p1", "radius_m": 2.0}))
            assert ack["payload"]["reject_reason"] == "CLEARANCE_UNAVAILABLE"

            # PointCloud2 obstacle at 1.4m -> CLEARANCE_BLOCKED
            sensor.update("pointcloud", _cloud([(1.4, 0.0, 0.8)]), source="/perception/pcl_filtered_body")
            ack = ctrl.receive(_cmd("c2", "check_clearance_2m", {"cmd_id": "clr_1", "program_id": "p1", "radius_m": 2.0}))
            assert ack["payload"]["accepted"] is True
            events = _drain(ctrl)
            assert events[-1]["type"] == "safety.clearance_2m_result"
            assert events[-1]["payload"]["clearance_ok"] is False
            assert events[-1]["payload"]["min_obstacle_m"] == pytest.approx(1.4)

            # Direct write to observe_only bridge is rejected with 403
            with pytest.raises(BridgeError) as exc:
                client.aimdk_tts({"trace_id": "t1", "text": "hello", "lang": "en", "speed": 1.0})
            assert exc.value.code == "MOTION_NOT_AUTHORIZED"
            assert exc.value.status == 403
    finally:
        stop()


def test_e2e_telemetry_one_http_batch_live_hds_and_observe_only(monkeypatch):
    clock = _Clock()
    http = hdu_bridge.HttpRpc()
    upstream = []
    replies = {
        "GetCurrentWorkingMap": {"data": {"map_id": "17"}},
        "GetAction": {"info": {"current_action": "MotionControlAction_PASSIVE",
                               "status": "MotionControlActionStatus_RUNNING"}},
        "GetAlertList": {"data": {"alerts": []}},
    }

    def read(method, payload):
        upstream.append(method)
        assert payload == {}
        return replies[method]

    def alert(body):
        msg = SimpleNamespace(serialization_type="pb", data=body)
        bridge.ros.receive(hdu_bridge.ALERT_TOPIC, msg, 10_000_000_000)

    monkeypatch.setattr(http, "call", read)
    _, _, bridge, stop = _make_server(http, clock, allow_motion=False)
    try:
        client = BridgeClient(timeout=1)
        assert client.health()["allow_motion"] is False
        for idx in range(10):
            if idx == 4:
                # Alert.alert_code = A3512108, state = ACTIVE, alert_count = 1.
                alert(b"\x0a\x0c\x22\x08A3512108\x28\x01\x10\x01")
            sample = client.telemetry()
            assert sample["alerts"] == ([{"code": "A3512108"}] if idx >= 4 else [])
            assert "ALERTS_UNAVAILABLE" not in sample["blockers"]
            clock.advance(.25)
        assert sorted(upstream) == sorted(hdu_bridge.TELEMETRY_RPCS)
        assert bridge._ros_client is None
        clock.advance(2.5)
        sample = client.telemetry()
        assert sample["alerts"] == [] and "ALERTS_UNAVAILABLE" not in sample["blockers"]
        alert(b"\x0a\x0c\x22\x08A3512108\x28\x01\x10")
        sample = client.telemetry()
        assert sample["alerts"] is None and "ALERTS_UNAVAILABLE" in sample["blockers"]
        alert(b"\x10\x00")
        sample = client.telemetry()
        assert sample["alerts"] == [] and "ALERTS_UNAVAILABLE" not in sample["blockers"]
        assert sorted(upstream) == sorted(list(hdu_bridge.TELEMETRY_RPCS) * 2)
    finally:
        stop()


def test_e2e_missing_ros_player_returns_503_and_releases_channel(monkeypatch):
    clock = _Clock()
    rpc = hdu_bridge.HttpRpc()
    calls = []

    def absent(*args):
        calls.append(args[0])
        raise hdu_bridge.ros_rpc._NotReady

    client = hdu_bridge.ros_rpc.RosRpcClient(transport=absent, allow_write=True)
    monkeypatch.setattr(hdu_bridge.ros_rpc, "RosRpcClient", lambda **kw: client)
    monkeypatch.setattr(rpc, "call", lambda *args: pytest.fail("unexpected HTTP fallback"))
    _, _, bridge, stop = _make_server(rpc, clock, allow_motion=True)
    try:
        api = BridgeClient(timeout=1)
        api.renew_lease("pc", 5000)
        for cmd in ("face1", "face2"):
            with pytest.raises(BridgeError) as exc:
                api.aimdk_expression({"cmd_id": cmd, "expression_id": "smile"})
            assert (exc.value.status, exc.value.code) == (503, "SERVICE_UNAVAILABLE")
            assert api.health()["active_action_cmd_id"] is None
        assert calls == [hdu_bridge.ros_rpc.PLAYER_EMOTICON] * 2
    finally:
        stop()
    assert client.call(hdu_bridge.ros_rpc.GET_MOTION_STATUS)["error"] == "CLIENT_CLOSED"


def test_e2e_live_navigation_round_trip_with_double_stationary_check(tmp_path):
    clock = _Clock()
    rpc = _FakeRobotRpc()
    server, _, _, stop = _make_server(rpc, clock, allow_motion=True)
    try:
        client = BridgeClient("http://127.0.0.1:18739", timeout=1.0)
        with LiveController(
            DEVICE_ID,
            tmp_path / "live_nav.sqlite",
            client,
            mode="live",
            bindings=_bindings(),
            clock=clock.seconds,
        ) as ctrl:
            _handshake(ctrl, clock, seq=1)
            ack = ctrl.receive(_cmd("m1", "goto_poi", {
                "cmd_id": "go_1",
                "task_id": "nav_1",
                "poi_id": "front_desk",
                "auto_return_origin": True,
                "spoken_intro": "",
            }))
            assert ack["payload"]["accepted"] is True
            assert [e["payload"]["status"] for e in _drain(ctrl)] == ["STARTED"]

            # Poll before 5s -> no duplicate upstream call
            _step(ctrl, clock, 2.0, pong_seq=2)
            assert len([m for m, _ in rpc.calls if m == "ActionGetState"]) == 0

            # Outbound reaches PncServiceState_SUCCESS on the 5s poll; two fresh
            # stationary telemetry frames confirm ARRIVED and trigger return leg.
            rpc.pnc_state = "PncServiceState_SUCCESS"
            _step(ctrl, clock, 3.0, pong_seq=3)  # t=5.0: poll returns SUCCESS
            assert _drain(ctrl) == []
            _step(ctrl, clock, 0.25)  # t=5.25: 1st stationary frame
            assert _drain(ctrl) == []
            _step(ctrl, clock, 0.25)  # t=5.50: 2nd stationary frame -> ARRIVED + RETURNING_ORIGIN
            statuses = [e["payload"]["status"] for e in _drain(ctrl)]
            assert statuses == ["ARRIVED", "RETURNING_ORIGIN"]

            # Return leg reaches origin and completes (keep Hub pong alive <5s)
            rpc.pnc_state = "PncServiceState_SUCCESS"
            _step(ctrl, clock, 3.0, pong_seq=4)
            _step(ctrl, clock, 2.5, pong_seq=5)
            statuses = [e["payload"]["status"] for e in _drain(ctrl)]
            assert statuses == ["ARRIVED"]
            assert ctrl.nav.active is None
    finally:
        stop()


@pytest.mark.parametrize("sequence,terminal,echo_polls", [
    (["NOTInQue", "InQue", "Begin", "Playing", "End"], "COMPLETED", (1,)),
    (["NOTInQue", "End"], "COMPLETED", (1,)),
    (["NOTInQue", "NOTInQue", "Playing", "End"], "COMPLETED", (1, 3, 4)),
    (["Playing", "NOTInQue"], "COMPLETED", (1, 2)),
    (["InQue", "Stop"], "ABORTED", (1, 2)),
    (["Playing", "Error"], "FAILED", (1, 2)),
    (["NOTInQue"] * 8, "FAILED", (1, 3, 5, 7)),
])
def test_e2e_native_tts_one_submit_and_terminal_cleanup(tmp_path, sequence, terminal, echo_polls):
    class NativeTts(_FakeRobotRpc):
        def call(self, method, payload):
            if method not in ("PlayTTS", "GetAudioStatus", "StopTTSTraceId"):
                return super().call(method, payload)
            self.calls.append((method, dict(payload)))
            if method != "GetAudioStatus":
                assert payload["trace_id"] == "once"
            if method == "PlayTTS":
                return {"is_sucess": True, "trace_id": "once_A3", "error_message": "",
                        "domain": payload["domain"], "text": payload["text"]}
            if method == "StopTTSTraceId":
                return {"is_success": True, "trace_id": "once_A3"}
            name = self.tts_sequence.pop(0)
            return {"tts_status": {"trace_id": "" if name == "NOTInQue" else "once_A3",
                                   "tts_status": "TTSStatusType_" + name, "error_message": ""}}

    clock = _Clock()
    rpc = NativeTts()
    rpc.tts_sequence = list(sequence)
    _, _, bridge, stop = _make_server(rpc, clock, allow_motion=True)
    try:
        client = BridgeClient(timeout=1.0)
        with LiveController(DEVICE_ID, tmp_path / "tts.sqlite", client, mode="live",
                            bindings=_bindings(), clock=clock.seconds) as ctrl:
            _handshake(ctrl, clock)
            ack = ctrl.receive(_cmd("once", "play_tts", {
                "cmd_id": "once", "program_id": "prog", "item_index": 0,
                "text": "欢迎光临", "lang": "zh", "speed": 1.0,
            }))
            assert ack["payload"]["accepted"] is True
            assert [frame["payload"]["status"] for frame in _drain(ctrl)] == ["STARTED"]
            for index in range(len(sequence)):
                clock.advance(1.11)
                ctrl.receive(_pong(index + 2))
                ctrl.lease.renew()
                ctrl.tick()
                assert [frame["payload"]["status"] for frame in _drain(ctrl)] == (
                    [terminal] if index + 1 == len(sequence) else [])
            assert bridge.health()["active_tts_trace_id"] is None
            submitted, = [body for method, body in rpc.calls if method == "PlayTTS"]
            assert submitted["domain"] == "nanhu" and submitted["priority_level"] == "INTERACTION_L6"
            assert submitted["is_interrupted"] is False
            assert [body for method, body in rpc.calls if method == "GetAudioStatus"] == [
                {"trace_id": "once_A3" if n in echo_polls else "once"} for n in range(1, len(sequence) + 1)]
            assert sum(method == "StopTTSTraceId" for method, _ in rpc.calls) == (len(sequence) == 8)
    finally:
        stop()


def _mc_sample(bridge, clock, *, running=False, dancing=False, motion_name=""):
    clock.advance(.05)
    stamp = b"\x18" + hdu_bridge.ros_rpc._varint(clock.ms())
    header = b"\x12" + bytes([len(stamp)]) + stamp
    dance = (b"\x08\x01" if dancing else b"") + b"\x12\x13babyshark6_finetune"
    motion = b"\x08\x01" if running else b""
    if motion_name:
        name = motion_name.encode()
        motion += b"\x1a" + bytes([len(name)]) + name
    data = (b"\x0a" + bytes([len(header)]) + header + b"\x1a" + bytes([len(dance)]) + dance
            + b"\x42" + bytes([len(motion)]) + motion)
    bridge.ros.receive(hdu_bridge.MOTION_TOPIC, SimpleNamespace(serialization_type="pb", data=data),
                       clock.ms() * 10**6)


@pytest.mark.parametrize("target,name", [
    ("wave_hands", "v32_danhui_Skeleton0_ta"),
    ("apology", "v31_jugongzhixie2_Skeleton1"),
])
def test_e2e_checkin_named_gesture_uses_native_motion_and_stop(monkeypatch, tmp_path, target, name):
    clock = _Clock()
    adapter = _FakeRobotRpc()
    rpc = hdu_bridge.HttpRpc({"Telemetry": "http://10.42.10.12:56322/test"})

    def call(method, payload):
        if method == "Telemetry":
            return adapter.call(method, payload)
        adapter.calls.append((method, payload))
        assert method in ("PlayMotion", "StopMotion")
        return {"header": {"code": "0"}, "state": "CommonState_SUCCESS"}

    monkeypatch.setattr(rpc, "call", call)
    _, sensor, bridge, stop = _make_server(rpc, clock, allow_motion=True)
    try:
        client = BridgeClient(timeout=1.0)
        with LiveController(DEVICE_ID, tmp_path / "checkin.sqlite", client, mode="live",
                            bindings=_bindings(), clock=clock.seconds) as ctrl:
            _handshake(ctrl, clock)
            sensor.update("pointcloud", _cloud([(2.5, 0., .5)]))
            _mc_sample(bridge, clock)
            state = next(k for k, v in protocol.CHECKIN_GESTURES.items() if v == target)
            ack = ctrl.receive(_cmd("gesture", "checkin_gesture", {
                "cmd_id": "cue", "session_id": "checkin", "state": state, "gesture_target": target}))
            assert ack["payload"]["accepted"] is True
            assert _drain(ctrl)[0]["payload"]["status"] == "STARTED"
            _mc_sample(bridge, clock, running=True, motion_name=name)
            assert client.aimdk_action_status("cue")["reply"]["info"]["resource_matched"]
            expected = [("PlayMotion", {"motion_name": name})]
            if target == "wave_hands":
                assert client.aimdk_stop("operator")["stopped_action"] is True
                expected.append(("StopMotion", {}))
            _mc_sample(bridge, clock)
            assert client.aimdk_action_status("cue")["status"] == (
                "ABORTED" if target == "wave_hands" else "COMPLETED")
            ctrl.tick()
            assert client.health()["active_action_cmd_id"] is None
            assert [(m, p) for m, p in adapter.calls if m != "Telemetry"] == expected
    finally:
        stop()


def test_e2e_native_motion_and_dance_guard_through_http_and_lease(monkeypatch, tmp_path):
    clock = _Clock()
    adapter = _FakeRobotRpc()
    rpc = hdu_bridge.HttpRpc({"Telemetry": "http://10.42.10.12:56322/test"})

    def call(method, payload):
        if method == "Telemetry":
            return adapter.call(method, payload)
        adapter.calls.append((method, payload))
        if method == "GetAction":
            return {"header": {"code": "0"}, "info": {"current_action": "MotionControlAction_MOTION",
                                                       "status": "MotionControlActionStatus_RUNNING"}}
        assert method in ("PlayMotion", "SelectDanceType", "StopMotion", "SetMotionInterrupt")
        if method == "SetMotionInterrupt":
            _mc_sample(bridge, clock)
        return {"header": {"code": "0", "trace_id": "private"}, "state": "CommonState_SUCCESS"}

    monkeypatch.setattr(rpc, "call", call)
    _, sensor, bridge, stop = _make_server(rpc, clock, allow_motion=True)
    try:
        client = BridgeClient(timeout=1.0)
        with LiveController(DEVICE_ID, tmp_path / "motion.sqlite", client, mode="live",
                            bindings=_bindings(), clock=clock.seconds) as ctrl:
            _handshake(ctrl, clock)
            sensor.update("pointcloud", _cloud([(2.4, 0., .5)]))
            _mc_sample(bridge, clock)
            ack = ctrl.receive(_cmd("heart", "play_action", {
                "cmd_id": "heart", "program_id": "prog", "item_index": 0, "action_id": "hand_heart"}))
            assert ack["payload"]["accepted"] is True
            assert ("PlayMotion", {"motion_name": "v31_heart_pose"}) in adapter.calls
            assert client.aimdk_action_status("heart")["status"] == "STARTED"
            _mc_sample(bridge, clock, running=True)
            _mc_sample(bridge, clock)
            assert client.aimdk_action_status("heart")["status"] == "COMPLETED"
            ctrl.tick()
            assert bridge.health()["active_action_cmd_id"] is None
        client.renew_lease(client.health()["active_session_id"], 5000)
        dance = {"cmd_id": "dance", "kind": "dance", "dance_id": "wedding_celebration_01"}
        sensor.update("pointcloud", _cloud([(1.55, 0., .5)]))
        with pytest.raises(BridgeError, match="CLEARANCE_BLOCKED"):
            client.aimdk_action(dance)
        assert not any(m == "SelectDanceType" for m, _ in adapter.calls)
        sensor.update("pointcloud", _cloud([(2.01, 0., .5)]))
        _mc_sample(bridge, clock)
        assert client.aimdk_action(dict(dance, cmd_id="natural"))["accepted"]
        _mc_sample(bridge, clock, dancing=True)
        _mc_sample(bridge, clock)
        assert client.aimdk_action_status("natural")["status"] == "COMPLETED"
        assert client.health()["active_action_cmd_id"] is None
        assert client.aimdk_action(dance)["accepted"]
        _mc_sample(bridge, clock, dancing=True)
        sensor.invalidate()
        assert client.health()["estop_latched"]
        assert client.aimdk_action_status("dance")["status"] == "ABORTED"
        starts = [("SelectDanceType", {"dance_name": "babyshark6_finetune", "disable_walk_after_dance": True})]
        assert [(m, p) for m, p in adapter.calls if m in ("SelectDanceType", "StopMotion", "SetMotionInterrupt")] == (
            starts * 2 + [("SetMotionInterrupt", {})])
    finally:
        stop()


def test_e2e_live_tts_and_dance_clearance_and_resource_rules(tmp_path):
    clock = _Clock()
    rpc = _FakeRobotRpc()
    server, sensor, _, stop = _make_server(rpc, clock, allow_motion=True)
    try:
        client = BridgeClient("http://127.0.0.1:18739", timeout=1.0)
        with LiveController(
            DEVICE_ID,
            tmp_path / "live_act.sqlite",
            client,
            mode="live",
            bindings=_bindings(),
            clock=clock.seconds,
        ) as ctrl:
            _handshake(ctrl, clock, seq=1)

            # 1) TTS: PlayTTS -> Playing -> NOTInQue -> COMPLETED
            ack = ctrl.receive(_cmd("t1", "play_tts", {
                "cmd_id": "tts_1",
                "program_id": "prog_1",
                "item_index": 0,
                "text": "欢迎光临",
                "lang": "zh",
                "speed": 1.0,
            }))
            assert ack["payload"]["accepted"] is True
            assert _drain(ctrl)[0]["payload"]["status"] == "STARTED"
            clock.advance(0.25)
            ctrl.tick()
            assert _drain(ctrl) == []  # Playing
            clock.advance(0.25)
            ctrl.tick()
            assert _drain(ctrl)[0]["payload"]["status"] == "COMPLETED"

            # 2) Dance blocked when obstacle < 2m
            sensor.update("pointcloud", _cloud([(1.46, 0.0, 0.8)]), source="/perception/pcl_filtered_body")
            ack = ctrl.receive(_cmd("d1", "play_dance", {
                "cmd_id": "dance_blk",
                "program_id": "prog_1",
                "item_index": 1,
                "dance_id": "welcome_dance_01",
                "require_clearance_2m": True,
            }))
            assert ack["payload"]["accepted"] is False
            assert ack["payload"]["reject_reason"] == "CLEARANCE_BLOCKED"
            assert not any(m == "Dance" for m, _ in rpc.calls)

            # 3) Dance allowed when obstacle >= 2m
            safe_cloud = _cloud([(2.6, 0.0, 0.8)])
            sensor.update("pointcloud", safe_cloud, source="/perception/pcl_filtered_body")
            ack = ctrl.receive(_cmd("d2", "play_dance", {
                "cmd_id": "dance_ok",
                "program_id": "prog_1",
                "item_index": 2,
                "dance_id": "welcome_dance_01",
                "require_clearance_2m": True,
            }))
            assert ack["payload"]["accepted"] is True
            dance_calls = [p for m, p in rpc.calls if m == "Dance"]
            assert dance_calls and dance_calls[-1]["resource_id"] == "放克派对"
            events = _drain(ctrl)
            assert any(e["type"] == "safety.clearance_2m_result" and e["payload"]["clearance_ok"] is True for e in events)
            assert any(e["type"] == "action.progress" and e["payload"]["status"] == "STARTED" for e in events)
            _step(ctrl, clock, 0.25, sensor=sensor, cloud=safe_cloud)
            assert _drain(ctrl)[0]["payload"]["status"] == "COMPLETED"

            # 4) step_back_privacy stays strictly stationary without calling RPC
            before = len(rpc.calls)
            ack = ctrl.receive(_cmd("g1", "checkin_gesture", {
                "cmd_id": "gst_priv",
                "session_id": "chk_1",
                "state": "PAY_NOTICE",
                "gesture_target": "step_back_privacy",
            }))
            assert ack["payload"]["accepted"] is True
            assert _drain(ctrl)[0]["payload"]["status"] == "COMPLETED"
            assert not any(m in ("CheckinGesture", "Action", "Dance", "PlanningNaviToGoal")
                           for m, _ in rpc.calls[before:])

            # 5) unmapped expression apology -> RESOURCE_UNMAPPED
            ack = ctrl.receive(_cmd("e1", "set_expression", {
                "cmd_id": "expr_apology",
                "program_id": "prog_1",
                "item_index": 3,
                "expression_id": "apology",
                "duration_sec": 2,
            }))
            assert ack["payload"]["accepted"] is False
            assert ack["payload"]["reject_reason"] == "RESOURCE_UNMAPPED"
    finally:
        stop()


def test_e2e_estop_latches_and_blocks_subsequent_writes(tmp_path):
    clock = _Clock()
    rpc = _FakeRobotRpc()
    server, _, bridge, stop = _make_server(rpc, clock, allow_motion=True)
    try:
        client = BridgeClient("http://127.0.0.1:18739", timeout=1.0)
        with LiveController(
            DEVICE_ID,
            tmp_path / "live_estop.sqlite",
            client,
            mode="live",
            bindings=_bindings(),
            clock=clock.seconds,
        ) as ctrl:
            _handshake(ctrl, clock, seq=1)
            ctrl.receive(_cmd("m1", "goto_poi", {
                "cmd_id": "go_1",
                "task_id": "nav_1",
                "poi_id": "front_desk",
                "auto_return_origin": False,
                "spoken_intro": "",
            }))
            ack = ctrl.receive(_cmd("s1", "estop", {"cmd_id": "estop_1", "reason": "operator_stop"}))
            assert ack["payload"]["accepted"] is True
            assert bridge.health()["estop_latched"] is True
            assert any(m == "ActionCancel" for m, _ in rpc.calls)

            # Subsequent write rejected both at controller and bridge level
            ack2 = ctrl.receive(_cmd("t2", "play_tts", {
                "cmd_id": "tts_after",
                "program_id": "prog_1",
                "item_index": 0,
                "text": "test",
                "lang": "zh",
                "speed": 1.0,
            }))
            assert ack2["payload"]["accepted"] is False
            with pytest.raises(BridgeError) as exc:
                client.aimdk_tts({"trace_id": "t2", "text": "test", "lang": "zh", "speed": 1.0})
            assert exc.value.code == "ESTOP_LATCHED"
            assert exc.value.status == 409
    finally:
        stop()
