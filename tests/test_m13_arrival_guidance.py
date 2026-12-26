"""Unit tests for M13.5 natural 4-language arrival speech & safe Plan-A arrival gestures."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

import pytest

from modules.module_a_nav.live.__main__ import parse_args
from modules.module_a_nav.live.bridge_client import BridgeError
from modules.module_a_nav.live.controller import (
    ARRIVAL_GESTURE_BY_POI,
    LiveController,
    _arrival_prompt_text,
)
from modules.module_a_nav.live.nav_executor import POI_IDS


FORBIDDEN_PHRASES = ("返回迎宾位", "welcome origin", "迎賓位置", "환영 위치")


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
    def __init__(self, *, action_reply=None, action_exc=None):
        self.nav_calls: list[dict] = []
        self.tts_calls: list[dict] = []
        self.action_calls: list[dict] = []
        self.stop_calls: list[str] = []
        self.state = "ARRIVED"
        self.tts_state = "PLAYING"
        self.sample = _sample(1000)
        self.action_reply = action_reply
        self.action_exc = action_exc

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
        return {"ok": True, "task_id": task_id, "action": action, "accepted": True}

    def aimdk_tts(self, payload: dict):
        self.tts_calls.append(deepcopy(payload))
        return {"ok": True, "trace_id": payload["trace_id"], "accepted": True, "tts_status": self.tts_state}

    def aimdk_tts_status(self, trace_id: str):
        return {"ok": True, "trace_id": trace_id, "tts_status": self.tts_state}

    def aimdk_tts_stop(self, trace_id: str):
        return {"ok": True, "trace_id": trace_id, "stopped": True}

    def aimdk_expression(self, payload: dict):
        raise AssertionError("unexpected expression call")

    def aimdk_action(self, payload: dict):
        self.action_calls.append(deepcopy(payload))
        if self.action_exc is not None:
            raise self.action_exc
        if self.action_reply is not None:
            return deepcopy(self.action_reply)
        return {"ok": True, "cmd_id": payload["cmd_id"], "accepted": True, "status": "STARTED"}

    def aimdk_action_status(self, cmd_id: str):
        return {"ok": True, "cmd_id": cmd_id, "status": "STARTED"}

    def aimdk_stop(self, reason: str):
        self.stop_calls.append(reason)
        return {"ok": True, "stopped_tts": False, "stopped_action": True}

    def estop(self, cmd_id: str, reason: str):
        return {"ok": True, "cmd_id": cmd_id, "estop_latched": True}


def test_arrival_gesture_mapping_matches_plan_a():
    assert ARRIVAL_GESTURE_BY_POI == {
        "restroom": "/agibot/data/resources/default/motion/guide_towards/wbc.mcap",
        "front_desk": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
        "luggage": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
        "self_checkin": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
        "elevator": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
        "restaurant": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
        "ballroom": "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap",
    }


@pytest.mark.parametrize("poi_id,zh_kw,en_kw", [
    ("restroom", "直接往里走", "restroom"),
    ("front_desk", "前台", "Front Desk"),
    ("luggage", "行李寄存", "luggage"),
    ("self_checkin", "有预订入住", "Self Check-in Kiosk"),
    ("elevator", "电梯口", "elevator lobby"),
    ("restaurant", "楼上", "upstairs"),
    ("ballroom", "四季国际宴会厅", "Four Seasons Ballroom"),
])
def test_arrival_prompts_are_natural_and_never_mention_returning_origin(poi_id, zh_kw, en_kw):
    zh = _arrival_prompt_text(poi_id, "zh")
    en = _arrival_prompt_text(poi_id, "en")
    ja = _arrival_prompt_text(poi_id, "ja")
    ko = _arrival_prompt_text(poi_id, "ko")
    assert zh_kw in zh and en_kw in en
    assert all(text.strip() for text in (zh, en, ja, ko))
    for text in (zh, en, ja, ko):
        lower = text.lower()
        for bad in FORBIDDEN_PHRASES:
            assert bad.lower() not in lower, f"{poi_id} contains awkward phrase {bad!r}: {text!r}"


def _drive_to_arrival_and_return(tmp_path: Path, poi_id: str, bridge: _Bridge):
    clock = _Clock(0.0)
    with LiveController(
        "a3u-nanhu-01",
        tmp_path / f"{poi_id}.sqlite3",
        bridge,
        mode="live",
        bindings=_bindings(),
        clock=clock,
        return_dwell_sec=3.0,
        arrival_gesture_enabled=True,
    ) as ctrl:
        ctrl.connected()

        def pong(sec: int, t: float):
            clock.now = t
            ctrl.receive({
                "msg_id": f"p{sec}", "type": "hub.pong", "device_id": "a3u-nanhu-01",
                "timestamp": f"2026-12-26T08:00:{sec:02d}+00:00",
                "payload": {"server_time": f"2026-12-26T08:00:{sec:02d}.000+00:00"},
            })
            if ctrl.lease:
                ctrl.lease.renew()

        pong(1, 0.0)
        ack = ctrl.receive({
            "msg_id": "g1", "type": "cmd.goto_poi", "device_id": "a3u-nanhu-01",
            "timestamp": "2026-12-26T08:00:01+00:00",
            "payload": {
                "cmd_id": "c1", "task_id": "t1", "poi_id": poi_id,
                "auto_return_origin": True, "spoken_intro": "", "lang": "zh",
            },
        })
        assert ack["payload"]["accepted"] is True
        pong(2, 2.5)
        for seq, (ts, t) in enumerate(((1100, 5.1), (1200, 5.3), (1300, 5.5)), 3):
            bridge.sample = _sample(ts)
            pong(seq, t)
            ctrl.tick()
        # Complete TTS and wait past dwell to trigger auto-return
        bridge.tts_state = "COMPLETED"
        for seq, (ts, t) in enumerate(((1400, 6.0), (1500, 9.2)), 6):
            bridge.sample = _sample(ts)
            pong(seq, t)
            ctrl.tick()


@pytest.mark.parametrize("poi_id,expected_action,expected_resource,expected_ms", [
    ("restroom", "point_front", "/agibot/data/resources/default/motion/guide_towards/wbc.mcap", 7480),
    ("ballroom", "point_right", "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap", 6770),
    ("front_desk", "point_left", "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap", 7090),
])
def test_arrival_gesture_triggers_skillpilot_mcap_with_tiered_guard_and_stops_on_return(
    tmp_path: Path, poi_id: str, expected_action: str, expected_resource: str, expected_ms: int
):
    bridge = _Bridge()
    _drive_to_arrival_and_return(tmp_path, poi_id, bridge)
    assert len(bridge.action_calls) == 1
    call = bridge.action_calls[0]
    assert call["action_id"] == expected_action
    assert call["resource_id"] == expected_resource
    assert call["duration_ms"] == expected_ms
    assert call["clearance_tier"] == "arrival_gesture"
    assert call["require_clearance_2m"] is False
    assert call["cmd_id"] == "c1:arrived_gesture"
    assert len(bridge.tts_calls) == 1
    assert len(bridge.nav_calls) == 2
    assert "nav_returning_origin" in bridge.stop_calls


def test_arrival_gesture_clearance_blocked_or_error_silently_skips(tmp_path: Path):
    b_blocked = _Bridge(action_reply={"ok": False, "accepted": False, "error": "CLEARANCE_BLOCKED"})
    _drive_to_arrival_and_return(tmp_path, "self_checkin", b_blocked)
    assert len(b_blocked.action_calls) == 1
    assert len(b_blocked.tts_calls) == 1
    assert len(b_blocked.nav_calls) == 2
    assert not b_blocked.stop_calls

    b_err = _Bridge(action_exc=BridgeError(409, "MOTION_UNSAFE"))
    _drive_to_arrival_and_return(tmp_path, "front_desk", b_err)
    assert len(b_err.action_calls) == 1
    assert len(b_err.tts_calls) == 1
    assert len(b_err.nav_calls) == 2
    assert not b_err.stop_calls


def test_cli_enables_arrival_gesture_by_default():
    args = parse_args(["--mode", "live", "--allow-live-motion"])
    assert args.no_arrival_gesture is False
    args_off = parse_args(["--mode", "live", "--allow-live-motion", "--no-arrival-gesture"])
    assert args_off.no_arrival_gesture is True


def test_transient_pnc_state_timeout_retries_then_aborts_on_persistent_failure():
    from modules.module_a_nav.live.nav_executor import NavExecutor

    clock = _Clock(0.0)
    bridge = _Bridge()
    nav = NavExecutor(bridge, _bindings(), clock=clock)
    nav.start({"cmd_id": "c1", "task_id": "t1", "poi_id": "front_desk", "auto_return_origin": False}, _sample(1000))

    # First two transient timeouts retry without aborting.
    calls = {"n": 0}

    def flaky_state(ticket):
        calls["n"] += 1
        if calls["n"] <= 2:
            raise BridgeError("BRIDGE_TIMEOUT", "pnc/state")
        return {"ok": True, "task_id": ticket, "state": "RUNNING", "cached": False, "next_poll_in_ms": 5000}

    def moving(ts: int, x: float):
        s = _sample(ts)
        s["pose"]["x"] = x
        return s

    bridge.pnc_state = flaky_state
    clock.now = 5.1
    assert nav.tick(moving(1100, 1.5)) == []
    assert nav.active is not None
    clock.now = 6.2
    assert nav.tick(moving(1200, 2.0)) == []
    assert nav.active is not None
    clock.now = 7.3
    assert nav.tick(moving(1300, 2.5)) == []
    assert nav.active is not None and nav.active.poll_failures == 0

    # Three consecutive transient timeouts abort safely.
    bridge.pnc_state = lambda ticket: (_ for _ in ()).throw(BridgeError("BRIDGE_TIMEOUT", "pnc/state"))
    clock.now = 12.4
    assert nav.tick(moving(1400, 3.0)) == []
    clock.now = 13.5
    assert nav.tick(moving(1500, 3.5)) == []
    clock.now = 14.6
    ev, = nav.tick(moving(1600, 4.0))
    assert ev.terminal and ev.payload["status"] == "FAILED" and ev.payload["reason"] == "BRIDGE_TIMEOUT"


def test_lease_tolerates_transient_timeout_below_3_5s_and_fails_at_threshold():
    from modules.module_a_nav.live.controller import LEASE_FAIL_SEC, _Lease

    clock = _Clock(0.0)
    bridge = _Bridge()
    lease = _Lease(bridge, clock, "sess-1")
    lease.deadline = 5.0
    lease.renew()
    assert lease.failure() is None

    bridge.renew_lease = lambda sid, ttl: (_ for _ in ()).throw(BridgeError("BRIDGE_TIMEOUT", "lease"))
    clock.now = 2.0
    lease.renew()
    assert lease.error is None
    assert lease.failure() is None
    clock.now = LEASE_FAIL_SEC + 0.1
    assert lease.failure() == "BRIDGE_TIMEOUT"


def test_pre_return_stops_arrival_gesture_before_launching_return_nav(tmp_path: Path):
    order: list[str] = []

    class _OrderedBridge(_Bridge):
        def aimdk_stop(self, reason: str):
            order.append(f"stop:{reason}")
            return super().aimdk_stop(reason)

        def pnc_navigate(self, payload: dict):
            order.append(f"nav:{payload['target']['id']}")
            return super().pnc_navigate(payload)

    bridge = _OrderedBridge()
    _drive_to_arrival_and_return(tmp_path, "front_desk", bridge)
    assert len(bridge.nav_calls) == 2
    assert order.index("stop:nav_returning_origin") < order.index(order[-1])
    assert order[-1].startswith("nav:")


def test_passersby_stall_guard_and_paused_deadlock_recovery(tmp_path: Path):
    from modules.module_a_nav.live.nav_executor import NavExecutor

    clock = _Clock(0.0)
    bridge = _Bridge()
    bridge.state = "RUNNING"
    nav = NavExecutor(bridge, _bindings(), clock=clock)
    s = _sample(1000)
    nav.start({"cmd_id": "c1", "task_id": "t1", "poi_id": "elevator", "auto_return_origin": False}, s)

    # Brief 8s stop (passerby crossing) does NOT warn or abort.
    clock.now = 8.0
    assert nav.tick(_sample(1100)) == []

    # Stationary >=12s emits AVOIDING_OBSTACLE(STALL_PROMPT) once.
    clock.now = 12.5
    evs = nav.tick(_sample(1200))
    assert [(e.payload["status"], e.payload["reason"]) for e in evs] == [("AVOIDING_OBSTACLE", "STALL_PROMPT")]
    clock.now = 15.0
    assert nav.tick(_sample(1300)) == []

    # Moving >=0.2m clears stall timer.
    moved = _sample(1400)
    moved["pose"]["x"] = 1.5
    clock.now = 16.0
    assert nav.tick(moved) == []
    assert nav.active.stall_warned is False

    # Continuous stall >=30s aborts with NAV_STALL_TIMEOUT.
    clock.now = 46.5
    evs = nav.tick(moved)
    assert len(evs) == 1 and evs[0].terminal and evs[0].payload["reason"] == "NAV_STALL_TIMEOUT"

    # Native PNC PAUSED >=12s attempts one gentle resume; >=30s aborts with PNC_PAUSED_TIMEOUT.
    resumes: list[int] = []
    bridge.pnc_control = lambda tid, act: (
        resumes.append(tid) if act == "resume" else None,
        {"ok": True, "task_id": tid, "action": act, "accepted": True},
    )[1]
    bridge.state = "PAUSED"
    nav2 = NavExecutor(bridge, _bindings(), clock=clock)
    s2 = _sample(2000)
    nav2.start({"cmd_id": "c2", "task_id": "t2", "poi_id": "elevator", "auto_return_origin": False}, s2)
    clock.now += 5.1
    assert nav2.tick(dict(s2, timestamp_ms=2100, stationary=False)) == []
    assert resumes == []  # Short 5s pause keeps native PNC ownership.
    clock.now += 12.5
    evs = nav2.tick(dict(s2, timestamp_ms=2200, stationary=False))
    assert len(resumes) == 1
    assert [(e.payload["status"], e.payload["reason"]) for e in evs] == [("AVOIDING_OBSTACLE", "PNC_PAUSED_STALL")]
    clock.now += 18.0
    evs = nav2.tick(dict(s2, timestamp_ms=2300, stationary=False))
    assert len(evs) == 1 and evs[0].terminal and evs[0].payload["reason"] == "PNC_PAUSED_TIMEOUT"


def test_module_d_sync_dispatch_rejections_and_empty_asr_preserves_pending(tmp_path: Path):
    import importlib.util
    import sys
    from types import ModuleType, SimpleNamespace
    from unittest.mock import Mock

    sdk = Path(__file__).resolve().parents[1] / "modules/module_d_dialogue/03_hotel_agent_sdk"
    if str(sdk) not in sys.path:
        sys.path.insert(0, str(sdk))
    from hub_bridge import DialogueControlState, HubBridge
    from metrics_logger import MetricsLogger

    for mod, names in {
        "linksoul_agentsdk": "AgentAuthCallback AgentParam AgentSdk",
        "linksoul_agentsdk.passive": "Asr2LlmCallback Asr2LlmResponse AsrVideo2VlmCallback AsrVideo2VlmResponse Audio2LlmCallback Audio2LlmResponse",
    }.items():
        stub = ModuleType(mod)
        for nm in names.split():
            setattr(stub, nm, object)
        sys.modules.setdefault(mod, stub)
    sys.modules["linksoul_agentsdk"].IdGenerator = SimpleNamespace(generate_item_id=lambda: "stub")

    spec = importlib.util.spec_from_file_location("d_m135_sync", sdk / "main.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)

    hub = Mock(spec=HubBridge)
    eng = entry.HotelDialogueEngine.__new__(entry.HotelDialogueEngine)
    eng.scope_router = Mock()
    eng.scope_router.classify.return_value = SimpleNamespace(route="business")
    eng.control_state = DialogueControlState()
    eng.metrics = MetricsLogger(tmp_path / "m135.jsonl", hub_bridge=hub)
    eng.tts_state = None
    eng.asr_corrector = entry.AsrCorrector.from_file()
    eng.conversation = Mock()
    eng.ota_manager = Mock()
    eng.ota_manager.evaluate_and_trigger.return_value = ("", None)
    eng.llm_waiting_replies = {}
    eng.route_dispatcher = Mock()
    eng.route_dispatcher.dispatch.side_effect = AssertionError("direct guide must bypass LLM")

    def say(eid, text):
        raw = Mock()
        eng.handle_text_request(agent_id="guest", event_id=eid, raw_text=text, param=None,
                                response=entry.UnifiedResponseAdapter(raw, "llm"))
        return "".join(c.args[-1] for c in raw.on_llm_item_delta.call_args_list)

    # Sync dispatch rejection speaks truthful message, never "请随我前往".
    hub.dispatch_nav_request_sync.return_value = {"ok": False, "dispatched": False, "reason": "robot_busy", "task_id": None}
    reply_busy = say("e1", "能带我去一下电梯口吗？")
    assert "请随我前往" not in reply_busy and "其他任务" in reply_busy

    hub.dispatch_nav_request_sync.return_value = {"ok": False, "dispatched": False, "reason": "hub_timeout", "task_id": None}
    reply_timeout = say("e2", "麻烦带我去宴会厅")
    assert "请随我前往" not in reply_timeout and "暂时未响应" in reply_timeout

    # Empty ASR between 2-turn origin offer and "好的" preserves _pending.
    hub.dispatch_nav_request_sync.reset_mock()
    hub.dispatch_nav_request_sync.return_value = {"ok": True, "dispatched": True, "reason": None, "task_id": "nav_ok"}
    assert "迎宾原点" in say("e3", "请返回迎宾原点")
    eng.handle_text_request(agent_id="guest", event_id="empty", raw_text="", param=None,
                            response=entry.UnifiedResponseAdapter(Mock(), "llm"))
    reply_confirm = say("e4", "好的")
    assert "返回迎宾原点" in reply_confirm
    assert hub.dispatch_nav_request_sync.call_count == 1
    assert hub.dispatch_nav_request_sync.call_args.args[0]["payload"]["poi_id"] == "welcome_origin"


def test_stop_arrival_gesture_preserves_tts_and_cancel_stops_both(tmp_path: Path):
    stop_calls: list[tuple[str, bool]] = []

    class _SafeStopBridge(_Bridge):
        def aimdk_stop(self, reason: str, *, include_tts: bool = True):
            stop_calls.append((reason, include_tts))
            return {"ok": True, "stopped_tts": include_tts, "stopped_action": True}

    bridge = _SafeStopBridge()
    clock = _Clock(0.0)
    with LiveController(
        "a3u-nanhu-01", tmp_path / "cancel.sqlite3", bridge,
        mode="live", bindings=_bindings(), clock=clock,
        return_dwell_sec=3.0, arrival_gesture_enabled=True,
    ) as ctrl:
        ctrl.connected()

        def pong(sec: int, t: float):
            clock.now = t
            ctrl.receive({
                "msg_id": f"p{sec}", "type": "hub.pong", "device_id": "a3u-nanhu-01",
                "timestamp": f"2026-12-26T08:10:{sec:02d}+00:00",
                "payload": {"server_time": f"2026-12-26T08:10:{sec:02d}.000+00:00"},
            })
            if ctrl.lease:
                ctrl.lease.renew()

        pong(1, 0.0)
        ctrl.receive({
            "msg_id": "g1", "type": "cmd.goto_poi", "device_id": "a3u-nanhu-01",
            "timestamp": "2026-12-26T08:10:01+00:00",
            "payload": {"cmd_id": "c1", "task_id": "t1", "poi_id": "front_desk",
                        "auto_return_origin": True, "spoken_intro": "", "lang": "zh"},
        })
        pong(2, 2.5)
        for seq, (ts, t) in enumerate(((1100, 5.1), (1200, 5.3), (1300, 5.5)), 3):
            bridge.sample = _sample(ts)
            pong(seq, t)
            ctrl.tick()
        assert ctrl._arrival_gesture_active is True
        assert ctrl.driver.is_busy() is True
        # Cancel with return_origin=True while gesture+TTS active must stop gesture with include_tts=False
        # and cleanly abort prior TTS so cancel-return TTS can play without STOP_UNCONFIRMED.
        ack = ctrl.receive({
            "msg_id": "k1", "type": "cmd.cancel_task", "device_id": "a3u-nanhu-01",
            "timestamp": "2026-12-26T08:10:06+00:00",
            "payload": {"cmd_id": "ck1", "task_id": "t1", "reason": "guest", "return_origin": True, "lang": "zh"},
        })
        assert ack["payload"]["accepted"] is True
        assert ("nav_returning_origin", False) in stop_calls
        assert ctrl.driver.stop_unconfirmed is False
        assert len(bridge.tts_calls) == 2

    # Also verify internal nav TTS bypasses NOT_STATIONARY check.
    clock2 = _Clock(0.0)
    b2 = _SafeStopBridge()
    b2.sample = dict(_sample(1000), stationary=False, motion_free=False)
    with LiveController(
        "a3u-nanhu-01", tmp_path / "moving_tts.sqlite3", b2,
        mode="live", bindings=_bindings(), clock=clock2,
        return_dwell_sec=3.0, arrival_gesture_enabled=False,
    ) as ctrl2:
        ctrl2.connected()
        ctrl2.receive({
            "msg_id": "p1", "type": "hub.pong", "device_id": "a3u-nanhu-01",
            "timestamp": "2026-12-26T08:20:01+00:00",
            "payload": {"server_time": "2026-12-26T08:20:01.000+00:00"},
        })
        ctrl2.lease.renew()
        assert ctrl2._before_action_send("play_tts") is None
        assert ctrl2._before_action_send("play_action") == "NOT_STATIONARY"


def test_pnc_poll_rate_limited_waits_5s_and_action_driver_tolerates_transient_timeout():
    from modules.module_a_nav.live.aimdk_actions import AimdkActionDriver
    from modules.module_a_nav.live.interfaces import ClearanceReport
    from modules.module_a_nav.live.nav_executor import NavExecutor

    clock = _Clock(0.0)
    bridge = _Bridge()
    nav = NavExecutor(bridge, _bindings(), clock=clock)
    nav.start({"cmd_id": "c1", "task_id": "t1", "poi_id": "elevator", "auto_return_origin": False}, _sample(1000))
    calls = {"n": 0}

    def rate_limited(ticket):
        calls["n"] += 1
        if calls["n"] == 1:
            raise BridgeError("POLL_RATE_LIMITED", "pnc/state")
        return {"ok": True, "task_id": ticket, "state": "RUNNING", "cached": False, "next_poll_in_ms": 5000}

    bridge.pnc_state = rate_limited
    clock.now = 5.1
    assert nav.tick(_sample(1100)) == [] and nav.active is not None
    assert nav.next_poll == pytest.approx(10.1)
    clock.now = 10.2
    assert nav.tick(_sample(1200)) == [] and nav.active is not None and nav.active.poll_failures == 0

    # AimdkActionDriver.poll() tolerates transient BRIDGE_TIMEOUT on clearance(),
    # while immediately aborting on genuine <2.0m CLEARANCE_BLOCKED.
    drv = AimdkActionDriver(
        bridge, {"actions": {"wave": "v32"}, "dances": {"welcome_dance_01": "dance"}, "expressions": {}, "gestures": {}},
        clock=clock,
    )
    bridge.clearance = lambda r=2.0: ClearanceReport(True, 3.0, 50, "/pcl", None, 10)
    started = drv.start("play_dance", {"cmd_id": "da1", "program_id": "p", "item_index": 0, "dance_id": "welcome_dance_01", "require_clearance_2m": True})
    assert started.status == "STARTED"
    bridge.clearance = lambda r=2.0: (_ for _ in ()).throw(BridgeError("BRIDGE_TIMEOUT", "clearance"))
    clock.now += 0.1
    assert drv.poll() is None and drv.is_busy()
    bridge.clearance = lambda r=2.0: ClearanceReport(False, 1.2, 50, "/pcl", "CLEARANCE_BLOCKED", 10)
    clock.now += 1.1
    aborted = drv.poll()
    assert aborted is not None and aborted.status == "ABORTED" and aborted.error == "CLEARANCE_BLOCKED"


def test_module_d_sync_nav_cancel_idle_vs_active_and_turn_lock(tmp_path: Path):
    import importlib.util
    import sys
    import threading
    import time
    from types import ModuleType, SimpleNamespace
    from unittest.mock import Mock

    sdk = Path(__file__).resolve().parents[1] / "modules/module_d_dialogue/03_hotel_agent_sdk"
    if str(sdk) not in sys.path:
        sys.path.insert(0, str(sdk))
    from hub_bridge import DialogueControlState, HubBridge
    from metrics_logger import MetricsLogger

    for mod, names in {
        "linksoul_agentsdk": "AgentAuthCallback AgentParam AgentSdk",
        "linksoul_agentsdk.passive": "Asr2LlmCallback Asr2LlmResponse AsrVideo2VlmCallback AsrVideo2VlmResponse Audio2LlmCallback Audio2LlmResponse",
    }.items():
        stub = ModuleType(mod)
        for nm in names.split():
            setattr(stub, nm, object)
        sys.modules.setdefault(mod, stub)
    sys.modules["linksoul_agentsdk"].IdGenerator = SimpleNamespace(generate_item_id=lambda: "stub")

    spec = importlib.util.spec_from_file_location("d_m135_cancel", sdk / "main.py")
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)

    hub = Mock(spec=HubBridge)
    eng = entry.HotelDialogueEngine.__new__(entry.HotelDialogueEngine)
    eng.scope_router = Mock()
    eng.scope_router.classify.return_value = SimpleNamespace(route="business")
    eng.control_state = DialogueControlState()
    eng.metrics = MetricsLogger(tmp_path / "cancel_m.jsonl", hub_bridge=hub)
    eng.tts_state = None
    eng.asr_corrector = entry.AsrCorrector.from_file()
    eng.conversation = Mock()
    eng.ota_manager = Mock()
    eng.ota_manager.evaluate_and_trigger.return_value = ("", None)
    eng.llm_waiting_replies = {}
    eng.route_dispatcher = Mock()
    eng._turn_lock = threading.Lock()

    def say(eid, text):
        raw = Mock()
        eng.handle_text_request(agent_id="guest", event_id=eid, raw_text=text, param=None,
                                response=entry.UnifiedResponseAdapter(raw, "llm"))
        return "".join(c.args[-1] for c in raw.on_llm_item_delta.call_args_list)

    # Idle host: must NOT falsely say "已为您取消带路".
    hub.dispatch_nav_cancel_sync.return_value = {"ok": True, "cancelled": False, "return_origin": False, "reason": "no_active_nav"}
    idle_reply = say("c1", "不用带了")
    assert "取消带路" not in idle_reply and "原地待命" in idle_reply
    hub.push_nav_cancel.assert_not_called()

    # Active nav: speaks confirmed cancel reply without duplicating async push.
    hub.dispatch_nav_cancel_sync.return_value = {"ok": True, "cancelled": True, "return_origin": True, "reason": "cancel_and_return"}
    active_reply = say("c2", "取消带路")
    assert "取消带路" in active_reply
    hub.push_nav_cancel.assert_not_called()

    # Concurrent calls are serialized by _turn_lock.
    in_flight = 0
    max_in_flight = 0
    guard = threading.Lock()

    def slow_dispatch(ev, *, timeout_sec=None):
        nonlocal in_flight, max_in_flight
        with guard:
            in_flight += 1
            max_in_flight = max(max_in_flight, in_flight)
        time.sleep(0.05)
        with guard:
            in_flight -= 1
        return {"ok": True, "dispatched": True, "reason": None, "task_id": "nav_t"}

    hub.dispatch_nav_request_sync.side_effect = slow_dispatch
    threads = [threading.Thread(target=say, args=(f"p{i}", "带我去前台")) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert max_in_flight == 1


@pytest.mark.asyncio
async def test_hub_dance_timeout_checkin_degrade_tts_and_head_screen_serial(tmp_path: Path):
    import asyncio
    from unittest.mock import AsyncMock, Mock

    from hub.checkin_fsm import CheckinFsmManager
    from hub.config import HubConfig
    from hub.db import HubDatabase
    from hub.event_bus import EventBus
    from hub.head_screen_mapper import HeadScreenCoordinator
    from hub.mutex_lock import RobotMutexLock
    from hub.program_runner import ProgramRunner

    # 1. ProgramRunner passes >=75s result_timeout_sec for short-duration dance items.
    cfg = HubConfig(hub_db_path=tmp_path / "prog.sqlite3", mock_robot_enabled=False, pms_inventory_source="sandbox")
    db = HubDatabase(cfg.hub_db_path)
    db.initialize()
    bus = EventBus(db=db)
    mutex = RobotMutexLock()
    gw = Mock()
    gw.is_online = True
    gw.business_ready.return_value = True
    gw.check_clearance_2m = AsyncMock(return_value={"clearance_ok": True, "min_obstacle_m": 2.8})
    gw.play_dance = AsyncMock(return_value={"accepted": True, "status": "COMPLETED"})
    runner = ProgramRunner(cfg, db, bus, mutex, gw, dialogue_client=None)
    runner.save_program({
        "program_id": "p_dance75", "name": "长舞", "theme": "custom", "description": "",
        "mutex_policy": {"lock_robot": True, "pause_proactive_dialogue": False, "pause_pms_claim": True},
        "schedule": {"mode": "manual", "enabled": True},
        "items": [{"item_id": "d1", "order": 0, "offset_sec": 0, "duration_sec": 15,
                   "type": "dance", "label": "迎宾舞", "params": {"dance_id": "welcome_dance_01"}}],
    })
    run = await runner.start_program("p_dance75", time_scale=0.05)
    done = await runner.wait_for_run(run["run_id"], timeout=3.0)
    assert done["status"] == "COMPLETED"
    assert gw.play_dance.call_args.kwargs["result_timeout_sec"] >= 75.0

    # 2. CheckinFsmManager degrades CLEARANCE_BLOCKED cleanly and triggers best-effort play_tts.
    gw2 = Mock()
    gw2.is_online = True
    gw2.business_ready.return_value = True
    gw2.abandon_checkin = Mock()
    gw2.send_checkin_gesture = AsyncMock(return_value={"accepted": False, "status": "FAILED", "reject_reason": "CLEARANCE_BLOCKED"})
    gw2.play_tts = AsyncMock(return_value={"accepted": True})
    dlg = Mock()
    dlg.trigger_checkin_fsm = AsyncMock(return_value={"ok": True, "speech_text": "请把身份证放在蓝色读卡区。"})
    fsm = CheckinFsmManager(cfg, db, bus, RobotMutexLock(), gw2, dialogue_client=dlg)
    session = await fsm.start_session(start_request_id="chk-deg-1", lang="zh", arrival_source="simulated_arrival")
    assert session["lifecycle"] == "active"
    assert session["gesture_status"] == "skipped_protected"
    assert session["prompt_status"] == "confirmed"
    gw2.play_tts.assert_awaited_once()
    assert gw2.play_tts.call_args.kwargs["wait_ack"] is True
    assert gw2.play_tts.call_args.kwargs["result_timeout_sec"] is None
    assert gw2.play_tts.call_args.kwargs["program_id"].startswith("checkin_tts:")

    # 3. HeadScreenCoordinator serializes rapid updates with latest-wins (stale slow call skipped).
    sent: list[str] = []
    first_started = asyncio.Event()
    release_first = asyncio.Event()

    async def slow_display(asset_id, **kw):
        sent.append(asset_id)
        if asset_id == "hotel_expr_happy":
            first_started.set()
            await release_first.wait()
        return {"accepted": True}

    gw3 = Mock()
    gw3.is_online = True
    gw3.display_head_screen = AsyncMock(side_effect=slow_display)
    coord = HeadScreenCoordinator(gw3, enabled=True)
    coord.handle_screen_action({"action": "SHOW_EVENT_BANNER", "expression_id": "happy", "duration_sec": 10})
    await asyncio.wait_for(first_started.wait(), 1.0)
    coord.handle_screen_action({"action": "SHOW_EVENT_BANNER", "expression_id": "smile", "duration_sec": 10})
    coord.handle_screen_action({"action": "IDLE", "duration_sec": 0})
    release_first.set()
    await asyncio.gather(*list(coord._tasks), return_exceptions=True)
    assert sent == ["hotel_expr_happy", "hotel_expr_neutral"]
    await coord.close()


@pytest.mark.asyncio
async def test_robot_unlock_gateway_and_route(tmp_path: Path):
    from unittest.mock import AsyncMock, Mock

    from hub.a_ws_gateway import RobotWSGateway
    from hub.config import HubConfig
    from hub.event_bus import EventBus
    from hub.mutex_lock import RobotMutexLock, TaskPriority

    cfg = HubConfig(hub_db_path=tmp_path / "unlock.sqlite3", mock_robot_enabled=False, pms_inventory_source="sandbox")
    mutex = RobotMutexLock()
    gw = RobotWSGateway(cfg, EventBus(), mutex_lock=mutex)
    gw.state.online = True
    gw._websocket = Mock()
    gw._estop_active = True
    gw._business_hold = True
    gw.state.estop = True
    gw.state.active_mode = "ESTOP"
    await mutex.acquire("estop_1", TaskPriority.ESTOP_FAULT, "module_a", "estop_fault", atomic=True, force=True)

    # Hardware estop rejected keeps lock intact.
    gw.send_command = AsyncMock(return_value={"accepted": False, "reject_reason": "HARDWARE_ESTOP_ACTIVE"})
    res_fail = await gw.clear_safety_lock(manager="manager", reason="manager_unlock")
    assert res_fail["ok"] is False and res_fail["unlocked"] is False
    assert res_fail["reason"] == "HARDWARE_ESTOP_ACTIVE"
    assert mutex.current_lease() is not None

    # Confirmed unlock releases lock and resets state to IDLE.
    gw.send_command = AsyncMock(return_value={"accepted": True, "reject_reason": None})
    res_ok = await gw.clear_safety_lock(manager="manager", reason="manager_unlock")
    assert res_ok == {"ok": True, "unlocked": True, "robot_notified": True, "reason": None}
    assert mutex.is_idle is True
    assert gw.state.estop is False and gw.state.active_mode == "IDLE"


def test_module_d_echo_and_moving_guards_keep_stop_and_cancel_alive(monkeypatch):
    import json
    from unittest.mock import MagicMock

    from deploy.scripts import dialogue_rehearsal as trial

    monkeypatch.setenv("HOTEL_IGNORE_WHILE_SPEAKING", "true")
    monkeypatch.setenv("HOTEL_IGNORE_WHILE_MOVING", "true")

    with trial._engine_module() as d_main:
        from scope_router import ScopeRoute, ScopeRouteResult, is_spurious_asr_fragment

        assert is_spurious_asr_fragment("...") is True
        assert is_spurious_asr_fragment("えええ") is True
        assert is_spurious_asr_fragment("带我去洗手间") is False

        eng = object.__new__(d_main.HotelDialogueEngine)
        eng.tts_state = "idle"
        eng.tts_state_updated_at = None
        eng._last_reply_chars = 0
        eng._tts_echo_guard_until = 0.0
        eng._last_pose = None
        eng._moving_until = 0.0
        eng._turn_lock = __import__("threading").Lock()
        eng.control_state = MagicMock(proactive_muted=False, guide_mute_state=None)
        eng.asr_corrector = MagicMock(normalize=lambda s: s)
        eng.ota_manager = MagicMock()
        eng.conversation = MagicMock(get_history=lambda _id: [])
        eng.scope_router = MagicMock()
        eng.route_dispatcher = MagicMock()
        eng.metrics = MagicMock()
        eng.metrics.begin_guide.return_value = MagicMock(nav_control=None, dispatch_ready=False, reply=None)
        eng.scope_router.classify.return_value = ScopeRouteResult(route="business")

        resp = MagicMock()
        # Captured during TTS -> ignored cleanly without invoking LLM dispatcher.
        eng.handle_text_request(
            agent_id="s1", event_id="e1", raw_text="洗手间在哪",
            param=None, response=resp, captured_during_tts=True,
        )
        eng.route_dispatcher.dispatch.assert_not_called()

        # Pose moves >= 0.12m -> moving guard suppresses stray hallway chatter.
        eng.handle_state("s1", "p1", "robot_pose", json.dumps({"x": 0.0, "y": 0.0, "yaw": 0.0}))
        eng.handle_state("s1", "p2", "robot_pose", json.dumps({"x": 0.5, "y": 0.0, "yaw": 0.0}))
        assert eng._is_robot_moving() is True
        eng.handle_text_request(
            agent_id="s1", event_id="e2", raw_text="你们早餐几点",
            param=None, response=resp, captured_during_tts=False,
        )
        eng.route_dispatcher.dispatch.assert_not_called()

        # Even while moving & speaking, explicit nav_control ("不用带了") still runs!
        eng.metrics.begin_guide.return_value = MagicMock(nav_control="cancel_and_return", dispatch_ready=False, reply=None)
        eng.metrics.dispatch_nav_cancel_sync.return_value = (True, None, "好的，已取消带路。")
        resp.completed_body.return_value = "好的，已取消带路。"
        eng.handle_text_request(
            agent_id="s1", event_id="e3", raw_text="不用带了",
            param=None, response=resp, captured_during_tts=True,
        )
        eng.metrics.dispatch_nav_cancel_sync.assert_called_once()
        resp.on_vlm_done.assert_called_once_with("e3")

        # Even while moving & speaking, STOP still interrupts!
        eng.metrics.begin_guide.return_value = MagicMock(nav_control=None, dispatch_ready=False, reply=None)
        eng.scope_router.classify.return_value = ScopeRouteResult(route=ScopeRoute.STOP)
        eng.handle_text_request(
            agent_id="s1", event_id="e4", raw_text="停一下",
            param=None, response=resp, captured_during_tts=True,
        )
        resp.on_interrupt.assert_called()
