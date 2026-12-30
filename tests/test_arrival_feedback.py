"""A wheel sample may accelerate a read, never authorize an arrival."""

import sys

import pytest

from hotel_bot.config import ROOT

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hdu_bridge import hdu_bridge as hb


class StatusOnly:
    def __init__(self):
        self.calls = []
        self.state = "PncServiceState_RUNNING"

    def call(self, method, payload):
        assert method == "ActionGetState"
        self.calls.append(payload["task_id"])
        if self.state == "ERROR":
            raise hb.BridgeError(502, "UPSTREAM_ERROR")
        return {"header": {"code": 0}, "task_id": payload["task_id"], "state": self.state}


@pytest.fixture
def feedback(monkeypatch):
    clock = [10_000]
    rpc = StatusOnly()
    bridge = hb.Bridge(rpc=rpc, allow_motion=False, clock=lambda: clock[0])
    frame = {"stationary": True, "velocity_sample_ms": clock[0]}
    monkeypatch.setattr(bridge.ros, "snapshot", lambda: frame.copy())
    bridge._active["pnc"] = hb.Job(42, pending=False)
    try:
        yield bridge, rpc, clock, frame
    finally:
        bridge._active.clear()
        bridge.close()


def test_current_job_can_query_early_but_still_needs_controller_success(feedback):
    bridge, rpc, clock, frame = feedback
    assert bridge._pnc_state(42)["next_check_in_ms"] == hb.PNC_SETTLE_POLL_MS
    clock[0] += hb.PNC_SETTLE_POLL_MS - 1
    frame["velocity_sample_ms"] = clock[0]
    assert bridge._pnc_state(42)["cached"]
    clock[0] += 1
    assert bridge._pnc_state(42)["state"] == "RUNNING"
    assert rpc.calls == [42, 42] and "pnc" in bridge._active
    rpc.state = "PncServiceState_SUCCESS"
    clock[0] += hb.PNC_SETTLE_POLL_MS
    frame["velocity_sample_ms"] = clock[0]
    reply = bridge._pnc_state(42)
    assert reply["state"] == "SUCCEEDED" and not reply["cached"] and "pnc" not in bridge._active
    assert bridge._pnc_state(42)["cached"]
    assert bridge._pnc_state(43)["error"] == "POLL_RATE_LIMITED"
    assert len(rpc.calls) == 3


def test_stationary_stall_does_not_trigger_unbounded_rapid_reads(feedback):
    bridge, rpc, clock, frame = feedback
    bridge._pnc_state(42)
    for _ in range(hb.PNC_SETTLE_MAX_READS + 3):
        clock[0] += hb.PNC_SETTLE_POLL_MS
        frame["velocity_sample_ms"] = clock[0]
        assert bridge._pnc_state(42)["state"] == "RUNNING"
    assert len(rpc.calls) == hb.PNC_SETTLE_MAX_READS + 1
    clock[0] += hb.PNC_SETTLE_POLL_MS
    frame.update(stationary=False, velocity_sample_ms=clock[0])
    assert bridge._pnc_state(42)["cached"]
    clock[0] += hb.PNC_SETTLE_POLL_MS
    frame.update(stationary=True, velocity_sample_ms=clock[0])
    rpc.state = "PncServiceState_SUCCESS"
    assert bridge._pnc_state(42)["state"] == "SUCCEEDED"
    assert len(rpc.calls) == hb.PNC_SETTLE_MAX_READS + 2


@pytest.mark.parametrize("reason", ["moving", "stale", "inactive", "generation", "different", "failure", "paused"])
def test_diagnostics_unknown_state_and_failures_keep_full_backoff(feedback, reason):
    bridge, rpc, clock, frame = feedback
    if reason == "failure":
        rpc.state = "ERROR"
    elif reason == "paused":
        rpc.state = "PncServiceState_PAUSED"
    bridge._pnc_state(42)
    clock[0] += hb.POLL_MS - 1
    if reason != "stale":
        frame["velocity_sample_ms"] = clock[0]
    if reason == "moving":
        frame["stationary"] = False
    elif reason == "inactive":
        bridge._active.clear()
    elif reason == "generation":
        bridge._pnc_generation += 1
    assert bridge._pnc_state(41 if reason == "different" else 42)["cached"]
    assert rpc.calls == [42]
    clock[0] += 1
    assert not bridge._pnc_state(42)["cached"]
    assert rpc.calls == [42, 42]
