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
