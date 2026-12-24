"""Tests for arrival TTS/dwell before auto-return and Hub ARRIVED -> OTA trigger."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from pathlib import Path

import pytest

from hub.a_ws_gateway import RobotWSGateway
from hub.config import HubConfig
from hub.event_bus import EventBus
from hub.mutex_lock import RobotMutexLock
from modules.module_a_nav.live.controller import LiveController
from modules.module_a_nav.live.nav_executor import NavExecutor, POI_IDS


class _Clock:
    def __init__(self, start: float = 0.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


def _bindings() -> dict:
    return {
        "map_id": 17,
        "pois": {
            name: {
                "target": {"source": "map", "id": idx, "x": float(idx), "y": 0.0, "yaw": 0.0},
                "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
                "payload": {"map_id": 17, "target_id": idx},
            }
            for idx, name in enumerate(sorted(POI_IDS), 1)
        },
    }


def _sample(ts_ms: int) -> dict:
    return {
        "ok": True,
        "timestamp_ms": ts_ms,
        "map_id": 17,
        "pose": {"x": 1.0, "y": 0.0, "yaw": 0.0, "floor": "1F"},
        "localization_ok": True,
        "stationary": True,
        "motion_free": True,
        "battery_pct": [80, 80],
        "charging": False,
        "estop": False,
        "alerts": [],
        "blockers": [],
    }


class _Bridge:
    def __init__(self):
        self.nav_calls: list[dict] = []
        self.cancel_calls: list[int] = []
        self.tts_calls: list[dict] = []
        self.state = "ARRIVED"
        self.sample = _sample(1000)

    def health(self):
        return {"ok": True, "allow_motion": True, "estop_latched": False, "lease_expired": False}

    def renew_lease(self, session_id: str, ttl_ms: int = 5000):
        return {"ok": True, "session_id": session_id, "ttl_ms": ttl_ms,
                "expires_in_ms": ttl_ms, "lease_expired": False, "estop_latched": False}

    def telemetry(self):
        return deepcopy(self.sample)

    def clearance(self, radius_m: float = 2.0):
        raise AssertionError("unexpected clearance call")

    def pnc_navigate(self, payload: dict):
        self.nav_calls.append(deepcopy(payload))
        return {"ok": True, "task_id": payload["task_id"], "accepted": True}

    def pnc_state(self, task_id: int):
        return {"ok": True, "task_id": task_id, "state": self.state, "cached": False, "next_poll_in_ms": 5000}

    def pnc_control(self, task_id: int, action: str):
        if action == "cancel":
            self.cancel_calls.append(task_id)
        return {"ok": True, "task_id": task_id, "action": action, "accepted": True}

    def aimdk_tts(self, payload: dict):
        self.tts_calls.append(deepcopy(payload))
        return {"ok": True, "trace_id": payload["trace_id"], "accepted": True, "tts_status": "PLAYING"}

    def aimdk_tts_status(self, trace_id: str):
        return {"ok": True, "trace_id": trace_id, "tts_status": "PLAYING"}

    def aimdk_tts_stop(self, trace_id: str):
        return {"ok": True, "trace_id": trace_id, "stopped": True}

    def aimdk_expression(self, payload: dict):
        raise AssertionError("unexpected expression call")

    def aimdk_action(self, payload: dict):
        raise AssertionError("unexpected action call")

    def aimdk_action_status(self, cmd_id: str):
        raise AssertionError("unexpected action status call")

    def aimdk_stop(self, reason: str):
        return {"ok": True, "stopped_tts": False, "stopped_action": False}

    def estop(self, cmd_id: str, reason: str):
        return {"ok": True, "cmd_id": cmd_id, "estop_latched": True}


def test_nav_executor_waits_for_return_dwell_before_launching_origin():
    clock, bridge = _Clock(0.0), _Bridge()
    nav = NavExecutor(bridge, _bindings(), clock=clock, return_dwell_sec=4.0)
    started = nav.start({"cmd_id": "c1", "task_id": "t1", "poi_id": "front_desk", "auto_return_origin": True}, _sample(1000))
    assert started.payload["status"] == "STARTED"

    clock.now = 5.1
    assert nav.tick(_sample(1100)) == []  # arrived detected
    assert nav.tick(_sample(1200)) == []  # stationary frame 1
    events = nav.tick(_sample(1300))      # stationary frame 2
    assert [e.payload["status"] for e in events] == ["ARRIVED"]
    assert not events[0].terminal
    assert len(bridge.nav_calls) == 1

    clock.now = 8.9
    assert nav.tick(_sample(1400)) == []
    assert len(bridge.nav_calls) == 1

    clock.now = 9.1
    returned = nav.tick(_sample(1500))
    assert [e.payload["status"] for e in returned] == ["RETURNING_ORIGIN"]
    assert returned[0].payload["poi_id"] == "welcome_origin"
    assert len(bridge.nav_calls) == 2


def test_nav_executor_can_cancel_during_arrival_dwell():
    clock, bridge = _Clock(0.0), _Bridge()
    nav = NavExecutor(bridge, _bindings(), clock=clock, return_dwell_sec=4.0)
    nav.start({"cmd_id": "c1", "task_id": "t1", "poi_id": "front_desk", "auto_return_origin": True}, _sample(1000))
    clock.now = 5.1
    nav.tick(_sample(1100))
    nav.tick(_sample(1200))
    assert [e.payload["status"] for e in nav.tick(_sample(1300))] == ["ARRIVED"]
    clock.now = 6.5
    cancelled = nav.cancel_task("t1")
    assert cancelled.terminal and cancelled.payload["status"] == "CANCELLED"
    assert len(bridge.nav_calls) == 1


def test_live_controller_plays_arrival_tts_prompt_without_emitting_action_progress(tmp_path: Path):
    clock, bridge = _Clock(0.0), _Bridge()
    journal = tmp_path / "live.sqlite3"
    with LiveController("a3u-nanhu-01", journal, bridge, mode="live",
                        bindings=_bindings(), clock=clock, return_dwell_sec=4.0) as ctrl:
        ctrl.connected()
        ctrl.receive({
            "msg_id": "p1",
            "type": "hub.pong",
            "device_id": "a3u-nanhu-01",
            "timestamp": "2026-12-24T08:00:01+00:00",
            "payload": {"server_time": "2026-12-24T08:00:01.000+00:00"},
        })
        ack = ctrl.receive({
            "msg_id": "m1",
            "type": "cmd.goto_poi",
            "device_id": "a3u-nanhu-01",
            "timestamp": "2026-12-24T08:00:01+00:00",
            "payload": {
                "cmd_id": "c1",
                "task_id": "t1",
                "poi_id": "front_desk",
                "auto_return_origin": True,
                "spoken_intro": "",
            },
        })
        assert ack["payload"]["accepted"] is True
        clock.now = 2.5
        ctrl.receive({
            "msg_id": "p_keep",
            "type": "hub.pong",
            "device_id": "a3u-nanhu-01",
            "timestamp": "2026-12-24T08:00:02+00:00",
            "payload": {"server_time": "2026-12-24T08:00:02.000+00:00"},
        })
        for seq, (ts, t_now) in enumerate(((1100, 5.1), (1200, 5.35), (1300, 5.6)), 2):
            clock.now = t_now
            bridge.sample = _sample(ts)
            ctrl.receive({
                "msg_id": f"p{seq}",
                "type": "hub.pong",
                "device_id": "a3u-nanhu-01",
                "timestamp": f"2026-12-24T08:00:0{seq}+00:00",
                "payload": {"server_time": f"2026-12-24T08:00:0{seq}.000+00:00"},
            })
            if ctrl.lease:
                ctrl.lease.renew()
            ctrl.tick()
        assert len(bridge.tts_calls) == 1
        assert "前台" in bridge.tts_calls[0]["text"]
        assert ctrl._prompt_id == "c1:arrived"
        # Wait for TTS timeout fallback (>10s) + dwell (4s) while keeping hub.pong fresh (<5s).
        for seq, (ts, t_now) in enumerate(((1400, 8.0), (1500, 10.5), (1600, 13.0), (1700, 16.0)), 6):
            clock.now = t_now
            bridge.sample = _sample(ts)
            ctrl.receive({
                "msg_id": f"p{seq}",
                "type": "hub.pong",
                "device_id": "a3u-nanhu-01",
                "timestamp": f"2026-12-24T08:00:{seq:02d}+00:00",
                "payload": {"server_time": f"2026-12-24T08:00:{seq:02d}.000+00:00"},
            })
            if ctrl.lease:
                ctrl.lease.renew()
            ctrl.tick()
        assert len(bridge.nav_calls) == 1
        clock.now = 20.1
        bridge.sample = _sample(1800)
        ctrl.receive({
            "msg_id": "p10",
            "type": "hub.pong",
            "device_id": "a3u-nanhu-01",
            "timestamp": "2026-12-24T08:00:10+00:00",
            "payload": {"server_time": "2026-12-24T08:00:10.000+00:00"},
        })
        if ctrl.lease:
            ctrl.lease.renew()
        ctrl.tick()
        assert len(bridge.nav_calls) == 2


@pytest.mark.asyncio
async def test_gateway_triggers_on_nav_arrived_only_for_non_origin_arrival(tmp_path: Path):
    cfg = HubConfig(hub_db_path=tmp_path / "hub.sqlite3", mock_robot_enabled=False)
    gw = RobotWSGateway(cfg, EventBus(), RobotMutexLock())
    calls: list[dict] = []

    async def on_arrived(info: dict) -> None:
        calls.append(info)

    gw.on_nav_arrived = on_arrived
    await gw._handle_nav_status({"task_id": "t1", "poi_id": "front_desk", "status": "STARTED"})
    await gw._handle_nav_status({"task_id": "t1", "poi_id": "front_desk", "status": "ARRIVED"})
    await gw._handle_nav_status({"task_id": "t1", "poi_id": "welcome_origin", "status": "ARRIVED"})
    await gw._handle_nav_status({"task_id": "t2", "poi_id": "front_desk", "status": "FAILED"})
    await gw._handle_nav_status({"task_id": "t3", "poi_id": "front_desk", "status": "CANCELLED"})
    await asyncio.sleep(0.05)

    assert len(calls) == 1
    assert calls[0]["task_id"] == "t1"
    assert calls[0]["poi_id"] == "front_desk"
    assert calls[0]["lang"] == "zh"
