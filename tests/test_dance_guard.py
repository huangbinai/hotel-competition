"""Replay a running dance with an unavailable mode and a late physical idle edge.

The vendor transport, clock, telemetry and point cloud are all in memory.
"""

from types import SimpleNamespace

import pytest

from hdu_bridge import hdu_bridge as hdu
from hotel_bot.robot.service import RobotService, SafetyDenied
from test_hdu_bridge_and_deploy import _FakeClock, _FakeHeadScreen, _FakeRpc
from test_p2_bridge import LOBBY


CMD = "deadbeef01234567"


class DanceRpc(hdu.HttpRpc):
    def __init__(self):
        self.routes = dict.fromkeys(("Telemetry", "GetAction", "SelectDanceType", "SetMotionInterrupt"))
        self.disabled = set()
        self.source = _FakeRpc()
        self.writes = []
        self.mode = "MotionControlAction_MOTION"
        self.stop_ack = True

    def call(self, method, payload):
        if method == "Telemetry":
            return dict(self.source.call(method, payload), motion_action=self.mode)
        assert method in ("SelectDanceType", "SetMotionInterrupt")
        self.writes.append(method)
        if method == "SetMotionInterrupt" and not self.stop_ack:
            raise hdu.BridgeError(502, "UPSTREAM_ERROR")
        return dict(header={"code": 0}, state="CommonState_SUCCESS", error_message="")


@pytest.fixture
def dance():
    rpc, clock = DanceRpc(), _FakeClock()
    bridge = hdu.Bridge(rpc, allow_motion=True, clock=clock, resources=hdu.load_default_resources(),
                        floor_bindings=LOBBY, head_screen=_FakeHeadScreen())

    def frame(dancing=False, *, name="灵创-简单动作", distance=2.50):
        clock.advance(40)
        bridge.sensor.update("scan", SimpleNamespace(ranges=[distance]), source="/scan")
        sample = (clock(), dict(is_dancing=dancing, dance_name=name if dancing else "",
                                motion_running=False, motion_paused=False, dance_progress=None))
        bridge.ros._samples[hdu.MOTION_TOPIC] = sample
        bridge._motion_frame(sample)

    frame()
    bridge._lease(dict(session_id="test", ttl_ms=5000))
    reply = bridge._action(dict(kind="dance", dance_id="simple_action_dance", cmd_id=CMD,
                                require_clearance_2m=True, clearance_tier="standard"), False)
    assert reply["status"] == "STARTED"
    try:
        yield bridge, rpc, frame
    finally:
        bridge.close()


@pytest.mark.parametrize("ack", [True, False])
def test_guard_never_claims_physical_stop_on_interruption_or_late_idle(dance, ack):
    bridge, rpc, frame = dance
    frame(True)
    assert bridge.telemetry()["action_receipt"] == {"cmd_id": CMD, "status": "STARTED"}
    rpc.mode, rpc.stop_ack = None, ack
    sample = bridge.telemetry(force_fresh=True)
    assert sample["is_dancing"] and sample["estop"] and sample["estop_latched"]
    assert sample["hardware_estop"] is False and sample["motion_stop_unconfirmed"]
    assert sample["motion_lock_reason"] == "MOTION_MODE_UNAVAILABLE"
    assert sample["action_receipt"] == {"cmd_id": CMD, "status": "STOP_UNCONFIRMED"}
    with pytest.raises(hdu.BridgeError, match="STOP_UNCONFIRMED"):
        bridge._action_status(CMD)
    with pytest.raises(hdu.BridgeError, match="CHANNEL_BUSY"):
        bridge._clear_estop({"cmd_id": "operator"})
    for _ in range(4):
        frame(True)
        bridge.expire()
        assert bridge.telemetry()["motion_stop_unconfirmed"]
    rpc.mode = "MotionControlAction_MOTION"
    frame()
    bridge.expire()
    final = bridge.telemetry(force_fresh=True)
    assert final["estop"] and final["estop_latched"] and not final["hardware_estop"]
    assert final["motion_lock_reason"] == "MOTION_MODE_UNAVAILABLE"
    assert final["action_receipt"]["status"] == bridge._action_status(CMD)["status"] == "FAILED"
    assert not final["motion_stop_unconfirmed"] and not final["is_dancing"]
    assert rpc.writes == ["SelectDanceType", "SetMotionInterrupt"]
    with pytest.raises(hdu.BridgeError, match="ESTOP_LATCHED"):
        bridge._gate()
    rpc.source.stationary = False
    with pytest.raises(hdu.BridgeError, match="STOP_UNCONFIRMED"):
        bridge._clear_estop({"cmd_id": "operator"})
    rpc.source.stationary = True
    bridge.ros.clear()
    with pytest.raises(hdu.BridgeError, match="STOP_UNCONFIRMED"):
        bridge._clear_estop({"cmd_id": "operator"})
    frame()
    rpc.source.estop = True
    with pytest.raises(hdu.BridgeError, match="HARDWARE_ESTOP_ACTIVE"):
        bridge._clear_estop({"cmd_id": "operator"})
    rpc.source.estop = False
    assert not bridge._clear_estop({"cmd_id": "operator"})["estop_latched"]
    assert bridge.telemetry()["motion_lock_reason"] is None
    assert rpc.writes == ["SelectDanceType", "SetMotionInterrupt"]


def test_normal_dance_needs_running_then_idle_even_when_progress_is_absent(dance):
    bridge, rpc, frame = dance
    frame()
    bridge.expire()
    assert bridge.telemetry()["action_receipt"]["status"] == "STARTED"
    frame(True)
    assert bridge.telemetry()["is_dancing"] and not bridge.telemetry()["estop"]
    frame()
    bridge.expire()
    assert bridge.telemetry()["action_receipt"] == dict(cmd_id=CMD, status="COMPLETED")
    assert not bridge.health()["estop_latched"]
    assert rpc.writes == ["SelectDanceType"]


def test_negative_stop_result_is_not_overruled_by_a_coincident_idle_frame(dance, monkeypatch):
    bridge, rpc, frame = dance
    frame(True)
    original = rpc.call

    def refuse(method, payload):
        reply = original(method, payload)
        if method == "SetMotionInterrupt":
            frame()
            reply["is_success"] = False
        return reply

    monkeypatch.setattr(rpc, "call", refuse)
    result = bridge._abort("dashboard_stop")
    assert not result["action"] and result["error"] == "STOP_FAILED"
    bridge.expire()
    assert bridge.health()["estop_latched"]
    assert bridge._action_status(CMD)["status"] == "FAILED"
    assert rpc.writes == ["SelectDanceType", "SetMotionInterrupt"]


@pytest.mark.parametrize("event,cause", [
    ("clearance", "CLEARANCE_BLOCKED"), ("frame", "MOTION_FRAME_INVALID"),
    ("mismatch", "MOTION_RESOURCE_CONFLICT"), ("mode", "MOTION_MODE_CHANGED"),
])
def test_first_cause_survives_secondary_faults(dance, event, cause):
    bridge, rpc, frame = dance
    frame(True)
    if event == "clearance":
        frame(True, distance=1.9)
    elif event == "frame":
        bridge._motion_frame(None)
    elif event == "mismatch":
        frame(True, name="other")
    else:
        rpc.mode = "MotionControlAction_UNKNOWN"
        bridge.telemetry(force_fresh=True)
    bridge.expire()
    bridge._motion_frame(None)
    assert bridge.telemetry()["motion_lock_reason"] == cause
    assert rpc.writes == ["SelectDanceType", "SetMotionInterrupt"]


@pytest.mark.parametrize("fields,code", [
    ({"hardware_estop": True, "estop_latched": True}, "ESTOP_ACTIVE"),
    ({"estop_latched": True, "hardware_estop": False}, "ESTOP_LATCHED"),
    ({"estop_latched": True, "is_dancing": True}, "STOP_UNCONFIRMED"),
    ({"motion_stop_unconfirmed": True, "estop": False}, "STOP_UNCONFIRMED"),
    ({"estop": True}, "ESTOP_ACTIVE"),
])
def test_hardware_and_bridge_locks_are_not_conflated(fields, code):
    with pytest.raises(SafetyDenied) as err:
        RobotService._check_telemetry(fields)
    assert err.value.code == code
    assert ("硬件急停已触发" in err.value.message) == (fields.get("hardware_estop") is True)
