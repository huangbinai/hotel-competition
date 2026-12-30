"""Black-box acceptance tests for live lobby guiding incident fixes (R1, R2, R3)."""

from __future__ import annotations

from http.server import HTTPServer, ThreadingHTTPServer
from socketserver import TCPServer
import json
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.linksoul_adapter import LinkSoulAdapter
from hotel_bot.dialogue.models import ToolCall
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.robot.backend import HduHttpBackend, MockRobotBackend, RobotBackendError
from hotel_bot.robot.service import (
    ARRIVAL_GESTURE_BY_POI,
    ARRIVAL_PROMPTS,
    STALL_ABORT_PROMPTS,
    STALL_WARN_PROMPTS,
    RobotService,
)
from hotel_bot.state import AppState
from hotel_bot.workflows import WorkflowManager

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hdu_bridge import hdu_bridge


YOUQING_MCAP = "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap"
ZUOQING_MCAP = "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap"
FRONT_MCAP = "/agibot/data/resources/default/motion/guide_towards/wbc.mcap"

VALID_GOAL_FRONT_DESK = {
    "map_id": "1798259668456",
    "floor": "1F",
    "target": {"source": "map", "id": 15, "x": 22.7, "y": 6.25, "yaw": -1.51},
    "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
    "payload": {"map_id": "1798259668456", "target_id": 15, "guide_line_id": 0, "ackerman_mode": False},
}
VALID_GOAL_RESTROOM = {
    "map_id": "1798259668456",
    "floor": "1F",
    "target": {"source": "map", "id": 18, "x": 12.1, "y": 3.4, "yaw": 0.5},
    "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
    "payload": {"map_id": "1798259668456", "target_id": 18, "guide_line_id": 0, "ackerman_mode": False},
}


class _FakeClock:
    def __init__(self, start_ms: int = 10_000) -> None:
        self.now = start_ms

    def __call__(self) -> int:
        return self.now

    def advance(self, delta_ms: int) -> None:
        self.now += delta_ms


def _wait_until(pred, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def _start_real_bridge_http(bridge: hdu_bridge.Bridge, token: str = "tok-incident-test", *, threaded=False):
    class _TestBridgeHTTPServer(ThreadingHTTPServer if threaded else HTTPServer):
        def server_bind(self) -> None:
            TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    server = _TestBridgeHTTPServer(("127.0.0.1", 0), hdu_bridge.Handler)
    server.bridge = bridge
    server.token = token.encode("utf-8")
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return server, thread


class _IncidentHttpRpcStub(hdu_bridge.HttpRpc):
    """Configurable HttpRpc stub enabling real hdu_bridge HTTP-mode throttling & incident simulation."""

    def __init__(self) -> None:
        super().__init__()
        self.routes["Telemetry"] = ("10.42.10.12", 56322, "/telemetry")
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.pnc_state = "PncServiceState_RUNNING"
        self.pnc_get_state_error: Exception | None = None
        self.pnc_cancel_mode: str = "success"  # success | common_unknown | timeout | fail
        self.mcap_reply: dict[str, Any] = {"header": {"code": "0"}, "state": "CommonState_UNKNOWN"}
        self.tts_status_reply: dict[str, Any] = {"header": {"code": 0}, "tts_status": "TTSStatusType_Playing"}
        self.tts_stop_reply: dict[str, Any] = {"header": {"code": 0}, "is_success": True}
        self.tts_returned_trace: str | None = None

    def call(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((method, dict(payload)))
        if method == "Telemetry":
            return {
                "ok": True,
                "timestamp_ms": time.time_ns() // 1_000_000,
                "map_id": "1798259668456",
                "pose": {"x": 5.45, "y": 2.25, "yaw": 1.72, "floor": "1F"},
                "localization_ok": True,
                "stationary": True,
                "motion_free": True,
                "motion_action": "MotionControlAction_MOTION",
                "battery_pct": [91, 89],
                "charging": False,
                "estop": False,
                "alerts": [],
                "blockers": [],
            }
        if method in ("PlanningNaviToGoal", "PlanningNaviToPose2D"):
            return {"header": {"code": 0}, "state": "CommonState_SUCCESS", "task_id": payload["task_id"]}
        if method == "ActionGetState":
            if self.pnc_get_state_error is not None:
                raise self.pnc_get_state_error
            return {"header": {"code": 0}, "task_id": payload["task_id"], "state": self.pnc_state}
        if method == "ActionCancel":
            if self.pnc_cancel_mode == "timeout":
                raise hdu_bridge.BridgeError(502, "UPSTREAM_ERROR")
            if self.pnc_cancel_mode == "fail":
                return {"header": {"code": 500}, "state": "CommonState_FAILED", "task_id": payload["task_id"]}
            if self.pnc_cancel_mode == "common_unknown":
                return {"header": {"code": "0"}, "state": "CommonState_UNKNOWN", "task_id": payload["task_id"]}
            return {"header": {"code": 0}, "state": "CommonState_SUCCESS", "task_id": payload["task_id"]}
        if method == "PlayTTS":
            trace = self.tts_returned_trace or payload["trace_id"]
            return {"header": {"code": 0}, "is_success": True, "trace_id": trace, "text": payload["text"]}
        if method == "GetAudioStatus":
            reply = dict(self.tts_status_reply)
            reply.setdefault("trace_id", payload["trace_id"])
            return reply
        if method == "StopTTSTraceId":
            reply = dict(self.tts_stop_reply)
            reply.setdefault("trace_id", payload["trace_id"])
            return reply
        if method == hdu_bridge.SKILLPILOT_MOTION_METHOD:
            return dict(self.mcap_reply)
        if method in ("PlayMotion", "SelectDanceType"):
            return {"header": {"code": 0}, "state": "CommonState_SUCCESS"}
        if method in ("ActionStatus", "ActionStop"):
            return {"header": {"code": 0}, "ok": True, "cmd_id": payload.get("cmd_id", "c"), "status": "COMPLETED"}
        raise AssertionError(f"Unexpected RPC method: {method}")


class _FakeVoiceResponse:
    def __init__(self) -> None:
        self.interrupted = 0
        self.deltas: list[str] = []
        self.done = 0

    def on_interrupt(self, event_id: str, kind: str, extra: Any) -> None:
        self.interrupted += 1

    def on_llm_item_delta(self, event_id: str, item_id: str, chunk: str) -> None:
        self.deltas.append(chunk)

    def on_llm_item_done(self, event_id: str, item_id: str) -> None:
        pass

    def on_llm_done(self, event_id: str) -> None:
        self.done += 1


def _make_service(
    *,
    backend: MockRobotBackend | HduHttpBackend | None = None,
    mock: bool = True,
    bindings: dict[str, dict[str, Any]] | None = None,
    **svc_kwargs: Any,
) -> tuple[RobotService, Any, AppState, Database]:
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=mock)
    be = backend if backend is not None else MockRobotBackend()
    svc = RobotService(be, state, db, pois=pois, **svc_kwargs)
    if bindings is not None:
        svc._bindings = bindings
    return svc, be, state, db


def _make_dialogue_env(
    *,
    backend: MockRobotBackend | None = None,
    llm_caller=None,
    auto_return_origin: bool = False,
    **svc_kwargs: Any,
):
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=True)
    be = backend if backend is not None else MockRobotBackend()
    svc_kwargs.setdefault("nav_poll_interval_sec", 0.01)
    svc = RobotService(
        be,
        state,
        db,
        pois=pois,
        auto_return_origin=auto_return_origin,
        **svc_kwargs,
    )
    fast = FastChannel.from_files(settings.fast_intents_path, settings.pois_path)
    slow = SlowChannel.from_settings(settings, llm_caller=llm_caller)
    corrector = AsrCorrector.from_file(settings.asr_corrections_path)
    engine = DialogueEngine(
        fast_channel=fast,
        slow_channel=slow,
        asr_corrector=corrector,
        robot_service=svc,
        state=state,
        db=db,
    )
    return settings, engine, svc, be, state, db


# ---------------------------------------------------------------------------
# R1: Arrival Responsiveness & .mcap Clearance
# ---------------------------------------------------------------------------


def test_r1_bridge_send_motion_command_common_state_unknown_and_rejections() -> None:
    clock = _FakeClock()
    rpc = _IncidentHttpRpcStub()
    bridge = hdu_bridge.Bridge(
        rpc,
        allow_motion=True,
        resources=hdu_bridge.load_default_resources(),
        clock=clock,
    )
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.85]), source="/scan")
    server, _ = _start_real_bridge_http(bridge, token="tok-r1-mcap")
    try:
        backend = HduHttpBackend(f"http://127.0.0.1:{server.server_address[1]}", token="tok-r1-mcap")

        # 1. Live SkillPilot reply {"header": {"code": "0"}, "state": "CommonState_UNKNOWN"} accepted for 0.5m .mcap
        rpc.mcap_reply = {"header": {"code": "0"}, "state": "CommonState_UNKNOWN"}
        res = backend.play_mcap(YOUQING_MCAP, clearance_m=0.5)
        assert res["ok"] is True
        assert res["accepted"] is True
        assert res["status"] == "STARTED"
        assert bridge.health()["active_action_cmd_id"] == res["cmd_id"]

        # Stop also accepts CommonState_UNKNOWN from SendMotionCommand
        stopped = backend.stop_aimdk("done", include_tts=False)
        assert stopped["ok"] is True and stopped["stopped_action"] is True
        assert bridge.health()["active_action_cmd_id"] is None

        # 2. Explicit failure / non-zero header.code / error_message must still be rejected
        for bad_reply in (
            {"header": {"code": "0"}, "state": "CommonState_FAILED"},
            {"header": {"code": "0"}, "state": "CommonState_ABORTED"},
            {"header": {"code": "1"}, "state": "CommonState_UNKNOWN"},
            {"header": {"code": "0"}, "state": "CommonState_UNKNOWN", "error_message": "motion busy"},
        ):
            rpc.mcap_reply = bad_reply
            with pytest.raises(RobotBackendError):
                backend.play_mcap(FRONT_MCAP, clearance_m=0.5)
            assert bridge.health()["active_action_cmd_id"] is None

        # 3. < 0.5m clearance still rejected with CLEARANCE_BLOCKED
        rpc.mcap_reply = {"header": {"code": "0"}, "state": "CommonState_UNKNOWN"}
        bridge.sensor.update("scan", SimpleNamespace(ranges=[0.42]), source="/scan")
        with pytest.raises(RobotBackendError) as clr_err:
            backend.play_mcap(ZUOQING_MCAP, clearance_m=0.5)
        assert clr_err.value.code == "CLEARANCE_BLOCKED"

        # 4. Non-SendMotionCommand methods (e.g. PlanningNaviToGoal) still reject CommonState_UNKNOWN
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": backend._session_id, "ttl_ms": 5000})[0] == 200
        orig_call = rpc.call

        def _unknown_nav(method: str, payload: dict[str, Any]) -> dict[str, Any]:
            if method == "PlanningNaviToGoal":
                return {"header": {"code": "0"}, "state": "CommonState_UNKNOWN", "task_id": payload["task_id"]}
            return orig_call(method, payload)

        rpc.call = _unknown_nav  # type: ignore[method-assign]
        st, body = bridge.dispatch("POST", "/api/v1/pnc/navigate", {"task_id": 9001, **VALID_GOAL_FRONT_DESK})
        assert (st >= 400 or body["ok"] is False) and body["ok"] is False
        assert bridge.health()["active_pnc_task_id"] is None
    finally:
        server.shutdown()
        server.server_close()
        bridge.close()


def test_r1_bridge_fast_tts_polling_and_stop_absence_cleanup() -> None:
    clock = _FakeClock(start_ms=50_000)
    rpc = _IncidentHttpRpcStub()
    bridge = hdu_bridge.Bridge(
        rpc,
        allow_motion=True,
        resources=hdu_bridge.load_default_resources(),
        clock=clock,
    )
    bridge.sensor.update("scan", SimpleNamespace(ranges=[2.5]), source="/scan")
    try:
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s-tts", "ttl_ms": 5000})[0] == 200

        # Trigger a PNC state poll (arms 5000ms _next_poll) to prove TTS poll is NOT throttled by 5s PNC throttle.
        assert bridge.dispatch("POST", "/api/v1/pnc/state", {"task_id": 1001})[0] == 200

        # Case A: GetAudioStatus detects FINISHED within < 1.0s (not blocked by 5s throttle)
        rpc.tts_returned_trace = "trace-r1-a_01"
        st_play, b_play = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/tts",
            {"trace_id": "trace-r1-a", "text": "已到达前台，欢迎光临。"},
        )
        assert st_play == 200 and b_play["accepted"] is True
        assert bridge.health()["active_tts_trace_id"] == "trace-r1-a"

        # Advance 800ms (< 1.0s, past 750ms first-poll delay) and verify GetAudioStatus reports FINISHED & clears active
        clock.advance(800)
        rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_End"}
        st_poll, b_poll = bridge.dispatch("GET", "/api/v1/aimdk/tts/status?trace_id=trace-r1-a")
        assert st_poll == 200 and b_poll["tts_status"] == "FINISHED"
        assert bridge.health()["active_tts_trace_id"] is None

        # Case B: StopTTSTraceId on an already-ended/absent trace clears active_tts_trace_id cleanly
        rpc.tts_returned_trace = None
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s-tts", "ttl_ms": 5000})[0] == 200
        assert bridge.dispatch("POST", "/api/v1/aimdk/tts", {"trace_id": "trace-r1-b", "text": "已到达自助入住机。"})[0] == 200
        clock.advance(3500)  # Past estimated_end_ms
        rpc.tts_stop_reply = {"header": {"code": 0}, "is_success": False}
        rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_NOTInQue"}
        st_stop, _ = bridge.dispatch("POST", "/api/v1/aimdk/tts/stop", {"trace_id": "trace-r1-b"})
        assert st_stop == 200
        assert bridge.health()["active_tts_trace_id"] is None

        # Subsequent tts_status must NOT wedge in 409 INTERRUPTED
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s-tts", "ttl_ms": 5000})[0] == 200
        clock.advance(2500)
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s-tts", "ttl_ms": 5000})[0] == 200
        clock.advance(2600)
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s-tts", "ttl_ms": 5000})[0] == 200
        st_after, b_after = bridge.dispatch("GET", "/api/v1/aimdk/tts/status?trace_id=trace-r1-b")
        assert st_after == 409 and b_after["error"] != "INTERRUPTED"

        # Wait past idle POLL_MS (5000ms) while keeping lease fresh before starting Case C
        clock.advance(2500)
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s-tts", "ttl_ms": 5000})[0] == 200
        clock.advance(2600)
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s-tts", "ttl_ms": 5000})[0] == 200

        # New PlayTTS succeeds immediately even without is_interrupted=True
        st_next, b_next = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/tts",
            {"trace_id": "trace-r1-c", "text": "您好，欢迎来到嘉兴南湖雷迪森酒店大堂。"},
        )
        assert st_next == 200 and b_next["accepted"] is True

        # Case C: TTS_END_UNCONFIRMED does not leave active_tts_trace_id wedged
        rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_NOTInQue"}
        last_st = 200
        last_body: dict[str, Any] = {}
        for _ in range(hdu_bridge.TTS_MISSING_LIMIT + 1):
            clock.advance(250)
            last_st, last_body = bridge.dispatch("GET", "/api/v1/aimdk/tts/status?trace_id=trace-r1-c")
            if last_st != 200:
                break
        assert last_st == 502 and last_body["error"] == "TTS_END_UNCONFIRMED"
        assert bridge.health()["active_tts_trace_id"] is None
    finally:
        bridge.close()


def test_r1_bug1_tts_interrupted_reconciliation_on_status_and_submit() -> None:
    clock = _FakeClock(start_ms=60_000)
    rpc = _IncidentHttpRpcStub()
    bridge = hdu_bridge.Bridge(
        rpc,
        allow_motion=True,
        resources=hdu_bridge.load_default_resources(),
        clock=clock,
    )
    bridge.sensor.update("scan", SimpleNamespace(ranges=[2.5]), source="/scan")
    long_text = "您好，欢迎光临嘉兴南湖雷迪森酒店，请问有什么可以帮您？"
    try:
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s-bug1", "ttl_ms": 5000})[0] == 200

        # Scenario 1a: PlayTTS "tr3" -> StopTTSTraceId fails while Playing -> End -> tts/status clears active_tts_trace_id
        assert bridge.dispatch("POST", "/api/v1/aimdk/tts", {"trace_id": "tr3", "text": long_text})[0] == 200
        rpc.tts_stop_reply = {"header": {"code": 0}, "is_success": False}
        rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_Playing"}
        st_stop, b_stop = bridge.dispatch("POST", "/api/v1/aimdk/tts/stop", {"trace_id": "tr3"})
        assert st_stop == 200 and b_stop["ok"] is False
        assert bridge.health()["active_tts_trace_id"] == "tr3"

        # While still Playing and < estimated_end_ms, non-interrupting PlayTTS still respects 409 CHANNEL_BUSY
        st_busy, b_busy = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/tts",
            {"trace_id": "tr3-blocked", "text": "您好。", "is_interrupted": False},
        )
        assert st_busy == 409 and b_busy["error"] == "CHANNEL_BUSY"

        # Upstream finishes playing -> tts/status returns 409 INTERRUPTED AND clears active_tts_trace_id
        clock.advance(250)
        rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_End"}
        st_poll, b_poll = bridge.dispatch("GET", "/api/v1/aimdk/tts/status?trace_id=tr3")
        assert st_poll == 409 and b_poll["error"] == "INTERRUPTED"
        assert bridge.health()["active_tts_trace_id"] is None

        # Subsequent non-interrupting PlayTTS succeeds cleanly
        st_ok1, b_ok1 = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/tts",
            {"trace_id": "tr3-next", "text": long_text, "is_interrupted": False},
        )
        assert st_ok1 == 200 and b_ok1["accepted"] is True
        assert bridge.health()["active_tts_trace_id"] == "tr3-next"

        # Scenario 1b: Interrupted job ends on upstream without tts/status poll -> next PlayTTS reconciles directly
        rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_Playing"}
        st_stop2, b_stop2 = bridge.dispatch("POST", "/api/v1/aimdk/tts/stop", {"trace_id": "tr3-next"})
        assert st_stop2 == 200 and b_stop2["ok"] is False
        rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_End"}
        st_ok2, b_ok2 = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/tts",
            {"trace_id": "tr4", "text": "下一句问候。", "is_interrupted": False},
        )
        assert st_ok2 == 200 and b_ok2["accepted"] is True
        assert bridge.health()["active_tts_trace_id"] == "tr4"

        # Clean up tr4 before Scenario 2
        rpc.tts_stop_reply = {"header": {"code": 0}, "is_success": True}
        assert bridge.dispatch("POST", "/api/v1/aimdk/tts/stop", {"trace_id": "tr4"})[0] == 200

        # Scenario 2: StopTTSTraceId fails while Playing, then NOTInQue hits TTS_MISSING_LIMIT -> clears cleanly
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s-bug1", "ttl_ms": 5000})[0] == 200
        assert bridge.dispatch("POST", "/api/v1/aimdk/tts", {"trace_id": "tr5", "text": long_text})[0] == 200
        rpc.tts_stop_reply = {"header": {"code": 0}, "is_success": False}
        rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_Playing"}
        assert bridge.dispatch("POST", "/api/v1/aimdk/tts/stop", {"trace_id": "tr5"})[0] == 200
        assert bridge.health()["active_tts_trace_id"] == "tr5"

        rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_NOTInQue"}
        for idx in range(hdu_bridge.TTS_MISSING_LIMIT):
            clock.advance(250)
            st_m, b_m = bridge.dispatch("GET", "/api/v1/aimdk/tts/status?trace_id=tr5")
            assert st_m == 409 and b_m["error"] == "INTERRUPTED"
            if idx < hdu_bridge.TTS_MISSING_LIMIT - 1:
                assert bridge.health()["active_tts_trace_id"] == "tr5"

        assert bridge.health()["active_tts_trace_id"] is None
        st_ok3, b_ok3 = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/tts",
            {"trace_id": "tr6", "text": "恢复正常播报。", "is_interrupted": False},
        )
        assert st_ok3 == 200 and b_ok3["accepted"] is True
        assert bridge.health()["active_tts_trace_id"] == "tr6"
    finally:
        bridge.close()


def test_r1_arrival_prompt_without_nav_cue_stall_while_preserving_non_nav_yield_and_clearance() -> None:
    settings, engine, svc, be, state, db = _make_dialogue_env(
        llm_caller=lambda m, t: ("您好，很高兴为您服务！", [], 32),
        nav_poll_interval_sec=0.01,
        arrival_tts_poll_interval_sec=0.01,
        arrival_mcap_settle_max_sec=0.2,
        return_dwell_sec=0.02,
    )
    # Verify updated production defaults prevent premature 10s TTS timeouts & 3s stalls
    default_svc = RobotService(MockRobotBackend(), state, db, pois=settings.load_pois()["pois"])
    assert default_svc.aimdk_voice_yield_max_sec <= 1.5
    assert default_svc.arrival_tts_wait_max_sec >= 15.0
    default_svc.shutdown()

    now_t = [100.0]
    adapter = LinkSoulAdapter(settings, engine, clock=lambda: now_t[0])
    svc.set_voice_busy_checker(adapter.is_voice_busy)
    if hasattr(svc, "set_nav_cue_checker") and hasattr(adapter, "is_nav_departure_cue_only"):
        svc.set_nav_cue_checker(adapter.is_nav_departure_cue_only)

    try:
        # 1. LinkSoul just spoke a nav departure cue ("带我去洗手间") and is still playing it.
        resp = _FakeVoiceResponse()
        out = adapter.process_text_event("a1", "ev-nav", "带我去洗手间", resp)
        assert out == "replied"
        adapter.handle_state("a1", "ev-nav", "tts_status", '{"state": "playing"}')
        assert adapter.is_voice_busy() is True

        nav_cmds = [c for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "restroom"]
        assert len(nav_cmds) == 1
        tid = nav_cmds[0]["task_id"]

        # Arrive immediately while LinkSoul departure cue is still playing -> NO 1.5s/3.0s stall!
        t0 = time.monotonic()
        be.complete_nav(tid, "SUCCEEDED")
        assert _wait_until(
            lambda: any(c["cmd"] == "play_tts" and c["text"] == ARRIVAL_PROMPTS["restroom"]["zh"] for c in be.commands)
            and any(c["cmd"] == "play_mcap" and c["path"] == FRONT_MCAP for c in be.commands),
            timeout=0.6,
        )
        assert (time.monotonic() - t0) < 0.6
        assert any(
            c["cmd"] == "play_tts" and c["text"] == ARRIVAL_PROMPTS["restroom"]["zh"] and c["is_interrupted"] is True
            for c in be.commands
        )
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.0)

        # Finish prior TTS and clear echo guard before next utterance
        adapter.handle_state("a1", "ev-nav", "tts_status", '{"state": "finished"}')
        now_t[0] += 10.0

        # 2. Non-nav LinkSoul utterance STILL triggers voice yield (not interrupted prematurely)
        be.commands.clear()
        non_nav_out = adapter.process_text_event("a1", "ev-chat", "你好，谢谢", resp)
        assert non_nav_out == "replied"
        adapter.handle_state("a1", "ev-chat", "tts_status", '{"state": "playing"}')

        svc.aimdk_voice_yield_max_sec = 0.35
        nav2 = svc.goto_poi("front_desk", lang="zh", auto_return=False)
        assert nav2["ok"] is True
        be.complete_nav(nav2["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: be.last_head_screen == "hotel_expr_welcome", timeout=0.6)
        time.sleep(0.12)
        assert not any(c["cmd"] == "play_tts" for c in be.commands)
        assert _wait_until(
            lambda: any(c["cmd"] == "play_tts" and c["text"] == ARRIVAL_PROMPTS["front_desk"]["zh"] for c in be.commands),
            timeout=0.8,
        )
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.0)

        # 3. >= 0.5m arrival .mcap clearance check remains strictly enforced
        be.commands.clear()
        be.mock_min_obstacle_m = 0.3
        nav3 = svc.goto_poi("front_desk", lang="zh", auto_return=False)
        be.complete_nav(nav3["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.0)
        assert any(c["cmd"] == "play_tts" and c["text"] == ARRIVAL_PROMPTS["front_desk"]["zh"] for c in be.commands)
        assert not any(c["cmd"] == "play_mcap" for c in be.commands)
    finally:
        svc.shutdown()
        db.close()


# ---------------------------------------------------------------------------
# R2: Mid-Path Freeze & Post-Freeze Recovery
# ---------------------------------------------------------------------------


def test_r2_unknown_pause_warns_and_aborts_plus_idle_and_subthreshold_jitter() -> None:
    # A pause of unknown origin is never cleared by the stall monitor.
    class _PausedBackend(MockRobotBackend):
        def __init__(self) -> None:
            super().__init__()
            self.resume_calls = 0

        def pnc_state(self, task_id: int) -> dict[str, Any]:
            return {"ok": True, "task_id": task_id, "state": "PAUSED", "cached": False}

        def pnc_control(self, task_id: int, action: str) -> dict[str, Any]:
            if action == "resume":
                self.resume_calls += 1
                raise RobotBackendError("BRIDGE_TIMEOUT", "resume timed out")
            return super().pnc_control(task_id, action)

    be_paused = _PausedBackend()
    svc_a, _, state_a, db_a = _make_service(
        backend=be_paused,
        nav_poll_interval_sec=0.01,
        nav_leg_timeout_sec=5.0,
        nav_stall_enabled=False,
        nav_stall_warn_sec=0.04,
        nav_stall_abort_sec=0.14,
        auto_return_origin=False,
    )
    try:
        nav = svc_a.goto_poi("elevator", lang="zh")
        assert nav["ok"] is True
        assert _wait_until(lambda: state_a.get_active_task() is None, timeout=1.5)
        assert be_paused.resume_calls == 0
        assert any(c["cmd"] == "cancel_nav" and c["task_id"] == nav["task_id"] for c in be_paused.commands)
        assert any(a["code"] == "NAV_STALLED" for a in db_a.list_alerts(only_open=True))
        assert any(c["cmd"] == "play_tts" and c["text"] == STALL_WARN_PROMPTS["zh"] for c in be_paused.commands)
        assert any(c["cmd"] == "play_tts" and c["text"] == STALL_ABORT_PROMPTS["zh"] for c in be_paused.commands)
    finally:
        svc_a.shutdown()
        db_a.close()

    # Case B: Cached startup IDLE does NOT falsely abort; persistent non-cached IDLE aborts cleanly before timeout
    class _IdleBackend(MockRobotBackend):
        def __init__(self) -> None:
            super().__init__()
            self.seq: list[dict[str, Any]] = [
                {"state": "IDLE", "cached": True},
                {"state": "IDLE", "cached": True},
                {"state": "IDLE", "cached": True},
                {"state": "IDLE", "cached": False},
                {"state": "IDLE", "cached": False},
                {"state": "IDLE", "cached": False},
            ]

        def pnc_state(self, task_id: int) -> dict[str, Any]:
            if self.seq:
                item = self.seq.pop(0)
                return {"ok": True, "task_id": task_id, **item}
            return {"ok": True, "task_id": task_id, "state": "IDLE", "cached": False}

    be_idle = _IdleBackend()
    svc_b, _, state_b, db_b = _make_service(
        backend=be_idle,
        nav_poll_interval_sec=0.01,
        nav_leg_timeout_sec=10.0,
        auto_return_origin=False,
    )
    try:
        t0 = time.monotonic()
        nav = svc_b.goto_poi("elevator", lang="en")
        assert nav["ok"] is True
        assert _wait_until(lambda: state_b.get_active_task() is None, timeout=1.0)
        assert (time.monotonic() - t0) < 1.0
        assert any(
            e["category"] == "nav" and e["name"] == "ended" and e["payload"]["status"] == "FAILED"
            for e in db_b.list_events(limit=20)
        )
    finally:
        svc_b.shutdown()
        db_b.close()

    # Case C: Sub-threshold (< 0.15m) pose jitter does NOT defeat stall abort
    class _JitterBackend(MockRobotBackend):
        def __init__(self) -> None:
            super().__init__()
            self.step = 0

        def telemetry(self) -> dict[str, Any]:
            with self._lock:
                self.step += 1
                dx = 0.09 if (self.step % 2 == 1) else 0.0
                self.mock_telemetry["pose"] = {"x": 2.0 + dx, "y": 3.0, "yaw": 0.0, "floor": "1F"}
            return super().telemetry()

    be_jit = _JitterBackend()
    svc_c, _, state_c, db_c = _make_service(
        backend=be_jit,
        nav_poll_interval_sec=0.01,
        nav_leg_timeout_sec=5.0,
        nav_stall_enabled=True,
        nav_stall_warn_sec=0.04,
        nav_stall_abort_sec=0.14,
        nav_stall_move_eps_m=0.15,
        auto_return_origin=False,
    )
    try:
        nav = svc_c.goto_poi("elevator", lang="zh")
        assert nav["ok"] is True
        assert _wait_until(lambda: state_c.get_active_task() is None, timeout=1.5)
        assert any(a["code"] == "NAV_STALLED" for a in db_c.list_alerts(only_open=True))
    finally:
        svc_c.shutdown()
        db_c.close()


def test_guest_stop_interrupts_inflight_http_and_rechecks_fresh_telemetry() -> None:
    """Run the actual HTTP client/handler on loopback with a blocked simulated PNC response."""
    entered, finish = threading.Event(), threading.Event()

    class DelayedRPC(_IncidentHttpRpcStub):
        floor = "1F"

        def call(self, method, payload):
            res = super().call(method, payload)
            if method == "Telemetry":
                res["pose"]["floor"] = self.floor
            if method == "PlanningNaviToGoal":
                entered.set()
                finish.wait(3)
            return res

    rpc = DelayedRPC()
    bridge = hdu_bridge.Bridge(rpc, allow_motion=True, resources=hdu_bridge.load_default_resources(), clock=_FakeClock())
    bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")
    server, _ = _start_real_bridge_http(bridge, threaded=True)
    backend = HduHttpBackend(f"http://127.0.0.1:{server.server_address[1]}", token="tok-incident-test")
    svc, _, state, db = _make_service(backend=backend, mock=False, bindings={"front_desk": VALID_GOAL_FRONT_DESK},
                                      auto_monitor=False)
    results = []
    thread = threading.Thread(target=lambda: results.append(svc.goto_poi("front_desk")), daemon=True)
    try:
        thread.start()
        assert entered.wait(1.5)
        pending = svc.pause_nav()
        assert pending["error"] == "GUEST_STOPPING"
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
        first_id = next(body["task_id"] for op, body in rpc.calls if op == "PlanningNaviToGoal")
        assert any(op == "ActionCancel" and body["task_id"] == first_id for op, body in rpc.calls)
        finish.set()
        thread.join(2)
        assert results and not results[0]["ok"]
        assert bridge.health()["active_pnc_task_id"] is None
        assert svc.navigation_mode() == "waiting_guest"
        assert backend.telemetry()["pose"]["floor"] == "1F"
        # The clock is frozen. A normal cached telemetry request would still see 1F.
        rpc.floor = "2F"
        assert svc.resume_nav(pending["hold_id"])["error"] == "NON_1F_FLOOR"
        assert sum(op == "PlanningNaviToGoal" for op, _ in rpc.calls) == 1
        rpc.floor = "1F"
        new = svc.resume_nav(pending["hold_id"])
        assert new["ok"] and new["task_id"] != first_id
        assert svc.pause_nav()["ok"]
        assert bridge.health()["active_pnc_task_id"] is None
    finally:
        finish.set()
        thread.join(2)
        svc.shutdown()
        db.close()
        server.shutdown()
        server.server_close()
        bridge.close()


@pytest.fixture
def braking_loopback():
    """Actual HTTP client, handler, reservations and controller with no hardware transport."""
    rpc = _IncidentHttpRpcStub()
    bridge = hdu_bridge.Bridge(rpc, allow_motion=True, resources=hdu_bridge.load_default_resources(), clock=_FakeClock())
    bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")
    server, thread = _start_real_bridge_http(bridge, threaded=True)
    backend = HduHttpBackend(f"http://127.0.0.1:{server.server_address[1]}", token="tok-incident-test")
    svc, _, state, db = _make_service(backend=backend, mock=False, bindings={"front_desk": VALID_GOAL_FRONT_DESK},
                                     auto_monitor=False, nav_stop_timeout_sec=0.6, nav_stop_poll_sec=0.01)
    try:
        yield rpc, bridge, backend, svc, state, db
    finally:
        svc.shutdown()
        db.close()
        server.shutdown()
        server.server_close()
        thread.join(1)
        bridge.close()


@pytest.mark.parametrize("fresh_stop", [True, False])
def test_http_kiosk_handoff_and_privacy_require_fresh_wheel_feedback(braking_loopback, monkeypatch, fresh_stop):
    """Exercise the application and bridge wire format using only synthetic loopback RPCs."""
    rpc, _, backend, svc, state, db = braking_loopback
    svc._bindings["self_checkin"] = {
        **VALID_GOAL_FRONT_DESK,
        "target": {**VALID_GOAL_FRONT_DESK["target"], "id": 901},
        "payload": {**VALID_GOAL_FRONT_DESK["payload"], "target_id": 901},
    }
    svc._bindings["elevator"] = {
        "map_id": VALID_GOAL_FRONT_DESK["map_id"], "floor": "1F",
        "target": {"source": "elevator_entrance", "x": 1.2, "y": -0.8, "yaw": 0.15},
        "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D",
        "payload": {"map_id": VALID_GOAL_FRONT_DESK["map_id"],
                    "pose": {"position": {"x": 1.2, "y": -0.8}, "angle": 0.15}, "ackerman_mode": False},
    }
    svc.auto_monitor = True
    svc.nav_poll_interval_sec = 0.01
    svc.return_dwell_sec = 0.01
    rpc.pnc_state = "PncServiceState_SUCCESS"
    wf = WorkflowManager(db, svc, state)

    def turn(words):
        return wf.checkin_voice(state.get_active_task(), "guest", words, "zh", revision=state.motion_revision)

    def navigation_calls():
        return [method for method, _ in rpc.calls if method in hdu_bridge.PNC_GOALS]

    try:
        arrival = svc.goto_poi("self_checkin", auto_return=True, voice_session="guest")
        assert arrival["ok"]
        assert _wait_until(lambda: any(method == "PlayTTS" for method, _ in rpc.calls))
        assert state.get_active_task()["step"] == "welcome_kiosk"
        assert backend.health()["active_pnc_task_id"] is None
        assert navigation_calls() == ["PlanningNaviToGoal"]
        assert not any(method == hdu_bridge.SKILLPILOT_MOTION_METHOD for method, _ in rpc.calls)
        assert turn("请分步讲解")["session"]["step"] == "scan_id"
        if not fresh_stop:
            call = rpc.call

            def cached(method, payload):
                result = call(method, payload)
                if method == "Telemetry":
                    result["cached"] = True
                return result

            monkeypatch.setattr(rpc, "call", cached)
        face = turn("准备刷脸")
        assert face["privacy_hold"] and state.privacy_session_id
        assert not svc.goto_poi("elevator")["ok"]
        if not fresh_stop:
            assert face["error"] == "STOP_UNCONFIRMED" and state.motion_paused
            assert turn("刷脸结束了")["privacy_hold"]
            assert navigation_calls() == ["PlanningNaviToGoal"]
            return
        assert face["ok"] and not turn("刷脸结束了")["privacy_hold"]
        assert turn("房卡拿到了")["session"]["step"] == "elevator_offer"
        assert navigation_calls() == ["PlanningNaviToGoal"]
        svc.auto_monitor = False
        rpc.pnc_state = "PncServiceState_RUNNING"
        assert turn("请带我去电梯口")["navigation"]["ok"]
        assert navigation_calls() == ["PlanningNaviToGoal", "PlanningNaviToPose2D"]
        assert svc.cancel_nav(return_origin=False)["ok"]
    finally:
        wf.shutdown()


@pytest.mark.parametrize("scenario", ["timeout", "decline", "stale_scan", "blocked_scan", "map_changed", "estop"])
def test_http_kiosk_return_requires_verified_playback_and_fresh_clearance(braking_loopback, scenario, monkeypatch):
    """Check the exact wire goals without a physical controller, kiosk or external speech service."""
    rpc, bridge, _, svc, state, db = braking_loopback
    for point, native_id in (("self_checkin", 901), ("welcome_origin", 902)):
        svc._bindings[point] = {
            **VALID_GOAL_FRONT_DESK,
            "target": {**VALID_GOAL_FRONT_DESK["target"], "id": native_id},
            "payload": {**VALID_GOAL_FRONT_DESK["payload"], "target_id": native_id},
        }
    now = [100.0]
    svc.auto_monitor = True
    svc.nav_poll_interval_sec = 0.01
    svc.arrival_tts_poll_interval_sec = 0.02
    rpc.pnc_state = "PncServiceState_SUCCESS"
    rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_End"}
    wf = WorkflowManager(db, svc, state, clock=lambda: now[0])

    def goals():
        return [body["target_id"] for name, body in rpc.calls if name in hdu_bridge.PNC_GOALS]

    try:
        assert svc.goto_poi("self_checkin", auto_return=True, voice_session="guest")["ok"]
        assert _wait_until(lambda: any(name == "PlayTTS" for name, _ in rpc.calls))
        bridge.clock.advance(800)
        assert _wait_until(lambda: wf.list_checkin_sessions()[0]["remaining_sec"] == 15)
        session = wf.list_checkin_sessions()[0]
        assert session["return_on_end"] and not session["prompt_unconfirmed"] and goals() == [901]
        # Advance the bridge's independent controller polling window as well as the workflow clock.
        bridge.clock.advance(hdu_bridge.POLL_MS)
        if scenario in ("map_changed", "estop"):
            call = rpc.call

            def changed(method, payload):
                reply = call(method, payload)
                if method == "Telemetry":
                    reply.update({"map_id": "changed"} if scenario == "map_changed" else {"estop": True})
                return reply

            monkeypatch.setattr(rpc, "call", changed)
        if scenario != "stale_scan":
            distance = 1.95 if scenario == "blocked_scan" else 3.0
            bridge.sensor.update("scan", SimpleNamespace(ranges=[distance]), source="/scan")
        if scenario == "decline":
            result = wf.checkin_voice(state.get_active_task(), "guest", "你先去忙吧", "zh",
                                      revision=state.motion_revision)
            assert result["return_started"]
        else:
            now[0] += 15
            assert wf.list_checkin_sessions()[0]["remaining_sec"] == 0 and goals() == [901]
            assert wf.check_checkin_timeouts() == [session["session_id"]]
        assert _wait_until(lambda: state.get_active_task() is None)
        if scenario in ("timeout", "decline"):
            assert goals() == [901, 902]
            assert any(e["name"] == "returned_origin" for e in db.list_events())
        else:
            assert goals() == [901]
            assert any(e["name"] == "return_blocked" for e in db.list_events())
        assert not any(name in (hdu_bridge.SKILLPILOT_MOTION_METHOD, "PlayMotion", "ActionCancel")
                       for name, _ in rpc.calls)
        assert sum(name == "PlayTTS" for name, _ in rpc.calls) == 1
        assert not wf.check_checkin_timeouts()
    finally:
        wf.shutdown()


@pytest.mark.parametrize("same_map", [True, False])
def test_http_hecheng_dispatches_only_the_saved_native_point_on_the_bound_map(braking_loopback, tmp_path, same_map):
    rpc, _, backend, svc, state, _ = braking_loopback
    map_id = VALID_GOAL_FRONT_DESK["map_id"] if same_map else "123"
    path = tmp_path / "test-bindings.json"
    goal = {
        "floor": "1F",
        "target": {"source": "map", "id": 21},
        "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
        "payload": {"map_id": map_id, "target_id": 21, "guide_line_id": 0, "ackerman_mode": False},
    }
    path.write_text(json.dumps({"map_id": map_id, "pois": {"hecheng": goal}}), encoding="utf-8")
    svc._bindings = svc._load_bindings(str(path))
    result = svc.goto_poi("hecheng", auto_return=False)
    issued = [(method, payload) for method, payload in rpc.calls if method in hdu_bridge.PNC_GOALS]
    if not same_map:
        assert not result["ok"] and not issued
        assert backend.health()["active_pnc_task_id"] is None and state.get_active_task() is None
        return
    assert result["ok"] and result["target_poi"] == "hecheng"
    assert issued == [("PlanningNaviToGoal", dict(goal["payload"], task_id=result["task_id"]))]
    assert state.get_active_task()["poi_id"] == "hecheng"
    assert svc.cancel_nav(return_origin=False)["ok"]
    assert backend.health()["active_pnc_task_id"] is None and state.get_active_task() is None


@pytest.mark.parametrize("stage", ["validating", "pending_success", "pending_failure"])
@pytest.mark.parametrize("action", ["pause", "cancel"])
def test_http_stop_before_navigation_receipt(braking_loopback, monkeypatch, action, stage):
    rpc, bridge, backend, svc, state, db = braking_loopback
    entered, finish = threading.Event(), threading.Event()
    call = rpc.call
    motion_snapshot = bridge._motion_snapshot

    def blocked_snapshot():
        entered.set()
        assert finish.wait(3)
        return motion_snapshot()

    def blocked_call(method, payload):
        response = call(method, payload)
        if method == "PlanningNaviToGoal":
            entered.set()
            assert finish.wait(3)
            if stage == "pending_failure":
                raise hdu_bridge.BridgeError(502, "UPSTREAM_ERROR")
        return response

    if stage == "validating":
        monkeypatch.setattr(bridge, "_motion_snapshot", blocked_snapshot)
    else:
        monkeypatch.setattr(rpc, "call", blocked_call)
    results = []
    sender = threading.Thread(target=lambda: results.append(svc.goto_poi("front_desk")))
    sender.start()
    try:
        assert entered.wait(1.5)
        owner = state.get_active_task()["owner_id"]
        pending = svc.pause_nav() if action == "pause" else svc.cancel_nav(return_origin=True)
        assert pending["error"] == "GUEST_STOPPING" and not pending["returning_origin"]
        assert backend.health()["pnc_pending"] is True
        assert any(method == "ActionCancel" for method, _ in rpc.calls)
        assert state.get_active_task()["owner_id"] == owner
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
        assert not svc.resume_nav(pending["hold_id"])["ok"]
        assert not svc.goto_poi("front_desk")["ok"]
        assert not state.motion_paused and not db.list_alerts()
        assert svc.pause_nav()["duplicate"]
    finally:
        finish.set()
        sender.join(3)
    assert results and not results[0]["ok"]
    assert svc.stop_feedback(pending["stop_id"]).result(timeout=1)["ok"]
    assert not state.motion_paused and not db.list_alerts()
    assert backend.health()["active_pnc_task_id"] is None and not backend.health()["pnc_pending"]
    if action == "pause":
        assert state.get_active_task()["phase"] == "WAITING_GUEST"
    else:
        assert state.get_active_task() is None
    issued = [body for method, body in rpc.calls if method == "PlanningNaviToGoal"]
    assert len(issued) == int(stage != "validating")
    if issued:
        assert sum(method == "ActionCancel" and body["task_id"] == issued[0]["task_id"]
                   for method, body in rpc.calls) >= 2


@pytest.mark.parametrize("terminal", ["SUCCEEDED", "IDLE", "other_id", "cached", "UNDEFINED", "RUNNING", "missing_id"])
def test_http_cancel_at_natural_arrival_requires_new_matching_terminal(braking_loopback, monkeypatch, terminal):
    rpc, bridge, backend, svc, state, db = braking_loopback
    tid = svc.goto_poi("front_desk")["task_id"]
    assert backend.pnc_state(tid)["state"] == "RUNNING"  # force a contradictory poll cache
    rpc.pnc_cancel_mode = "fail"
    rpc.pnc_state = "PncServiceState_SUCCESS" if terminal not in ("IDLE", "UNDEFINED", "RUNNING") else terminal
    call = rpc.call

    def reply(method, payload):
        res = call(method, payload)
        if method == "ActionGetState":
            if terminal == "other_id":
                res["task_id"] = tid + 1
            elif terminal == "cached":
                res["cached"] = True
            elif terminal == "missing_id":
                del res["task_id"]
        return res

    monkeypatch.setattr(rpc, "call", reply)
    result = svc.cancel_nav(return_origin=False)
    assert sum(method == "ActionGetState" for method, _ in rpc.calls) >= 2
    assert result["ok"] is (terminal in ("SUCCEEDED", "IDLE"))
    assert not result["returning_origin"]
    if result["ok"]:
        assert backend.health()["active_pnc_task_id"] is None and not state.motion_paused
        assert state.get_active_task() is None
    else:
        assert state.motion_paused and result["stop_unconfirmed"]
        assert state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
        assert backend.health()["active_pnc_task_id"] == tid
        assert db.list_alerts()[0]["code"] == "NAV_CANCEL_FAILED"


@pytest.mark.parametrize("fault", ["pre_cancel", "stale", "no_timestamp", "moving", "slowing", "cached", "nested_cached"])
def test_http_cancel_needs_post_command_wheel_sample(braking_loopback, monkeypatch, fault):
    rpc, _, backend, svc, state, _ = braking_loopback
    svc.goto_poi("front_desk")
    svc.nav_stop_timeout_sec = 0.28
    old = time.time_ns() // 1_000_000 - 10
    call = rpc.call
    readings = []

    def read(method, payload):
        result = call(method, payload)
        if method == "Telemetry":
            readings.append(True)
            if fault == "pre_cancel":
                result["timestamp_ms"] = old
            elif fault == "stale":
                result["timestamp_ms"] -= 1000
            elif fault == "no_timestamp":
                del result["timestamp_ms"]
            elif fault == "cached":
                result["cached"] = True
            elif fault == "nested_cached":
                return {"ok": True, "data": {**result, "cached": True}}
            else:
                result["stationary"] = fault == "slowing" and len(readings) >= 6
        return result

    monkeypatch.setattr(rpc, "call", read)
    result = svc.pause_nav()
    assert backend.health()["active_pnc_task_id"] is None
    if fault == "slowing":
        assert result["ok"] and len(readings) == 6
        assert svc.navigation_mode() == "waiting_guest"
    else:
        assert not result["ok"] and result["stop_unconfirmed"]
        assert state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
        assert not svc.resume_nav(result["hold_id"])["ok"]


def test_http_stop_deadline_survives_blocked_telemetry_and_late_result(braking_loopback, monkeypatch):
    rpc, _, _, svc, state, db = braking_loopback
    tid = svc.goto_poi("front_desk")["task_id"]
    started, release, sent = threading.Event(), threading.Event(), threading.Event()
    call = rpc.call
    svc.nav_stop_timeout_sec = 0.25

    def blocked(method, payload):
        if method == "Telemetry":
            started.set()
            assert release.wait(3)
            sent.set()
        return call(method, payload)

    monkeypatch.setattr(rpc, "call", blocked)
    before = time.monotonic()
    try:
        result = svc.pause_nav()
        assert started.is_set() and not release.is_set()
        assert 0.20 <= time.monotonic() - before < 1.0
        assert any(method == "ActionCancel" and body["task_id"] == tid for method, body in rpc.calls)
        assert result["stop_unconfirmed"]
        assert db.list_alerts()[0]["code"] == "NAV_STOP_UNCONFIRMED"
    finally:
        release.set()
    assert sent.wait(1)
    assert state.get_active_task()["phase"] == "STOP_UNCONFIRMED"
    assert not svc.resume_nav(result["hold_id"])["ok"]


@pytest.mark.parametrize(("linear", "angular", "stationary"), [
    (0.02, 0.05, True), (0.02001, 0, False), (0, 0.05001, False), (float("nan"), 0, None),
])
def test_ros_wheel_evidence_uses_acquisition_time_and_original_limits(linear, angular, stationary):
    clock = _FakeClock()
    ros = hdu_bridge.RosTelemetry(clock=clock)
    axis = SimpleNamespace(x=0, y=0, z=0, w=1)
    msg = SimpleNamespace(
        header=SimpleNamespace(frame_id="map", stamp=SimpleNamespace(sec=1, nanosec=0)),
        pose=SimpleNamespace(pose=SimpleNamespace(position=axis, orientation=axis)),
        twist=SimpleNamespace(twist=SimpleNamespace(linear=SimpleNamespace(x=linear, y=0, z=0),
                                                   angular=SimpleNamespace(x=0, y=0, z=angular))),
    )
    ros.receive(hdu_bridge.ODOM_TOPIC, msg, 1_003_000_001)
    snapshot = ros.snapshot()
    assert snapshot["velocity_sample_ms"] == clock() - 4
    assert snapshot["stationary"] is stationary
    clock.advance(496)
    assert ros.snapshot()["velocity_sample_ms"] == clock() - 500
    clock.advance(1)
    assert "velocity_sample_ms" not in ros.snapshot()
    ros.receive(hdu_bridge.ODOM_TOPIC, msg, 999_999_999)
    assert "velocity_sample_ms" not in ros.snapshot()
    ros.receive(hdu_bridge.ODOM_TOPIC, None, 1_050_000_000)
    assert "stationary" not in ros.snapshot()


@pytest.mark.parametrize("late_sample", [True, False])
@pytest.mark.parametrize("redirect", [False, True])
def test_http_lost_resume_receipt_waits_for_post_pending_velocity(braking_loopback, monkeypatch, late_sample, redirect):
    rpc, bridge, backend, svc, state, db = braking_loopback
    svc._bindings["restroom"] = VALID_GOAL_RESTROOM
    assert svc.goto_poi("front_desk")["ok"]
    old = svc.pause_nav(session_id="g")["hold_id"]
    started, cancelled, release, sampling = (threading.Event() for _ in range(4))
    call, request = rpc.call, backend._request
    stamp, markers = [0], []

    def local_http(endpoint, payload=None, **kwargs):
        if endpoint == "pnc/navigate":
            kwargs["timeout"] = 0.12
        answer = request(endpoint, payload, **kwargs)
        if endpoint == "pnc/control":
            markers.append(answer["velocity_clock_ms"])
            cancelled.set()
        return answer

    def blocked(method, payload):
        reply = call(method, payload)
        if method == "PlanningNaviToGoal":
            started.set()
            assert release.wait(3)
        if sampling.is_set() and method == "Telemetry" and not late_sample:
            reply["timestamp_ms"] = stamp[0]
        return reply

    monkeypatch.setattr(backend, "_request", local_http)
    monkeypatch.setattr(rpc, "call", blocked)
    result = []
    revision = svc.motion_revision

    def submit():
        if redirect:
            return svc.redirect_nav("niandai", lang="zh", dining_id=None, session_id="g", hold_id=old,
                                    expected_revision=revision)
        return svc.resume_nav(old, session_id="g")

    worker = threading.Thread(target=lambda: result.append(submit()))
    worker.start()
    try:
        assert started.wait(1) and cancelled.wait(1)
        assert backend.health()["pnc_pending"]
        assert state.get_active_task()["phase"] == "GUEST_STOPPING"
        assert state.get_active_task()["poi_id"] == ("niandai" if redirect else "front_desk")
        assert not submit()["ok"]
        assert not svc.resume_nav(old)["ok"] and not svc.goto_poi("front_desk")["ok"]
        # Only allow a sample newer than the cancellation, but taken while the
        # original RPC is still pending. It must not be used after the late job exits.
        assert _wait_until(lambda: bridge._velocity_clock_ms() > markers[0])
        stamp[0] = bridge._velocity_clock_ms()
        sampling.set()
    finally:
        release.set()
        worker.join(3)
    assert not worker.is_alive() and result and not result[0]["ok"]
    assert sum(method == "PlanningNaviToGoal" for method, _ in rpc.calls) == 2
    assert [p["target_id"] for method, p in rpc.calls if method == "PlanningNaviToGoal"] == [
        VALID_GOAL_FRONT_DESK["payload"]["target_id"],
        (VALID_GOAL_RESTROOM if redirect else VALID_GOAL_FRONT_DESK)["payload"]["target_id"],
    ]
    assert not backend.health()["pnc_pending"] and backend.health()["active_pnc_task_id"] is None
    assert not svc.resume_nav(old)["ok"]
    if late_sample:
        assert result[0]["resume_stage"] == "taken_over"
        assert state.get_active_task()["resume_authority"] == "staff_takeover"
        assert state.get_active_task()["phase"] == "WAITING_GUEST" and not db.list_alerts()
    else:
        assert result[0]["resume_stage"] == "unconfirmed" and db.list_alerts()
        assert state.get_active_task()["phase"] == "STOP_UNCONFIRMED"


def test_http_cancel_bypasses_blocked_state_poll(braking_loopback, monkeypatch):
    rpc, bridge, backend, svc, state, _ = braking_loopback
    tid = svc.goto_poi("front_desk")["task_id"]
    entered, finish = threading.Event(), threading.Event()
    call = rpc.call
    observed = []

    def blocked(method, payload):
        if method == "ActionGetState":
            entered.set()
            assert finish.wait(3)
        return call(method, payload)

    def poll():
        try:
            backend.pnc_state(tid)
        except RobotBackendError as exc:
            observed.append(exc.code)

    monkeypatch.setattr(rpc, "call", blocked)
    worker = threading.Thread(target=poll)
    worker.start()
    try:
        assert entered.wait(1)
        assert svc.pause_nav()["ok"]
        assert state.get_active_task()["phase"] == "WAITING_GUEST"
        assert bridge.health()["active_pnc_task_id"] is None
    finally:
        finish.set()
        worker.join(2)
    assert observed == ["TASK_CHANGED"]


def test_r2_bridge_cancel_reconciliation_and_post_freeze_recovery_e2e() -> None:
    clock = _FakeClock(start_ms=80_000)
    rpc = _IncidentHttpRpcStub()
    bridge = hdu_bridge.Bridge(
        rpc,
        allow_motion=True,
        resources=hdu_bridge.load_default_resources(),
        clock=clock,
    )
    bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")
    server, _ = _start_real_bridge_http(bridge, token="tok-r2-e2e")
    bindings = {
        "front_desk": VALID_GOAL_FRONT_DESK,
        "restroom": VALID_GOAL_RESTROOM,
        "elevator": {
            "map_id": VALID_GOAL_FRONT_DESK["map_id"],
            "floor": "1F",
            "target": {"source": "elevator_entrance", "x": 1.2, "y": -0.8, "yaw": 0.15},
            "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D",
            "payload": {
                "map_id": VALID_GOAL_FRONT_DESK["map_id"],
                "pose": {"position": {"x": 1.2, "y": -0.8}, "angle": 0.15},
                "ackerman_mode": False,
            },
        },
    }
    backend = HduHttpBackend(f"http://127.0.0.1:{server.server_address[1]}", token="tok-r2-e2e", timeout=1.0)
    svc, _, state, db = _make_service(
        backend=backend,
        mock=False,
        bindings=bindings,
        nav_poll_interval_sec=0.02,
        nav_leg_timeout_sec=0.12,
        nav_stall_enabled=False,
        auto_return_origin=False,
        arrival_tts_wait_max_sec=0.2,
        arrival_gesture_wait_max_sec=0.2,
        tour_stop_dwell_sec=0.02,
    )
    try:
        # 1. Simulate a freeze. A failed cleanup must keep the original owner visible.
        rpc.pnc_cancel_mode = "timeout"
        rpc.pnc_state = "PncServiceState_RUNNING"
        rpc.pnc_get_state_error = hdu_bridge.BridgeError(502, "UPSTREAM_ERROR")

        nav1 = svc.goto_poi("elevator", lang="zh")
        assert nav1["ok"] is True
        sent = next(data for method, data in rpc.calls if method == "PlanningNaviToPose2D")
        assert sent["pose"] == bindings["elevator"]["payload"]["pose"] and "target_id" not in sent
        stuck_tid = nav1["task_id"]
        assert _wait_until(lambda: (state.get_active_task() or {}).get("phase") == "STOP_UNCONFIRMED", timeout=2.0)
        assert state.motion_paused and state.get_active_task()["task_id"] == stuck_tid
        assert not svc.goto_poi("restroom")["ok"]
        assert backend.health()["active_pnc_task_id"] == stuck_tid
        rpc.pnc_get_state_error = None
        rpc.pnc_state = "PncServiceState_IDLE"
        assert svc.pause_nav(owner_id=nav1["owner_id"], reason="dashboard")["ok"]
        assert state.motion_paused and state.get_active_task() is None
        state.set_motion_paused(False)

        # A bridge may still have a job that predates this application process.
        # Seed one independently of the service to keep the orphan recovery check.
        stuck_tid = backend.navigate("elevator", bindings["elevator"])["task_id"]
        rpc.pnc_get_state_error = hdu_bridge.BridgeError(502, "UPSTREAM_ERROR")
        with pytest.raises(RobotBackendError):
            backend.cancel_nav(stuck_tid)
        assert _wait_until(lambda: state.get_active_task() is None, timeout=2.0)
        assert backend.health()["active_pnc_task_id"] == stuck_tid

        # 2. PNC actually ended the task (PncServiceState_IDLE, like live a3u-hotel incident).
        #    Idle cancel_nav() reconciles the orphaned active_pnc_task_id via ActionGetState!
        rpc.pnc_get_state_error = None
        rpc.pnc_state = "PncServiceState_IDLE"
        idle_cancel = svc.cancel_nav(return_origin=False)
        assert idle_cancel["ok"] is True
        assert idle_cancel["was_idle"] is True
        assert backend.health()["active_pnc_task_id"] is None

        # 3. Repeat freeze where user does NOT call cancel_nav first: goto_poi() & start_lobby_tour() reconcile directly!
        rpc.pnc_cancel_mode = "timeout"
        rpc.pnc_state = "PncServiceState_RUNNING"
        rpc.pnc_get_state_error = hdu_bridge.BridgeError(502, "UPSTREAM_ERROR")
        nav2 = svc.goto_poi("elevator", lang="zh")
        assert nav2["ok"] is True
        stuck_tid2 = nav2["task_id"]
        assert _wait_until(lambda: (state.get_active_task() or {}).get("phase") == "STOP_UNCONFIRMED", timeout=2.0)
        assert state.motion_paused and state.get_active_task()["task_id"] == stuck_tid2
        rpc.pnc_get_state_error = None
        rpc.pnc_state = "PncServiceState_IDLE"
        assert svc.pause_nav(owner_id=nav2["owner_id"], reason="dashboard")["ok"]
        assert state.motion_paused and state.get_active_task() is None
        state.set_motion_paused(False)
        stuck_tid2 = backend.navigate("elevator", bindings["elevator"])["task_id"]
        rpc.pnc_get_state_error = hdu_bridge.BridgeError(502, "UPSTREAM_ERROR")
        with pytest.raises(RobotBackendError):
            backend.cancel_nav(stuck_tid2)
        assert _wait_until(lambda: state.get_active_task() is None, timeout=2.0)
        assert backend.health()["active_pnc_task_id"] == stuck_tid2

        # Upstream cancel now returns CommonState_UNKNOWN (proto3 default enum) and ActionGetState is IDLE
        rpc.pnc_get_state_error = None
        rpc.pnc_state = "PncServiceState_IDLE"
        rpc.pnc_cancel_mode = "common_unknown"

        # If upstream ActionGetState is STILL RUNNING and ActionCancel fails, bridge MUST still protect with 409 CHANNEL_BUSY
        rpc.pnc_state = "PncServiceState_RUNNING"
        rpc.pnc_cancel_mode = "fail"
        with pytest.raises(RobotBackendError) as busy_err:
            backend.navigate("restroom", VALID_GOAL_RESTROOM)
        assert busy_err.value.code == "CHANNEL_BUSY"
        assert backend.health()["active_pnc_task_id"] == stuck_tid2

        # Once PNC actually ended (IDLE), goto_poi() reconciles orphaned active_pnc_task_id and succeeds!
        rpc.pnc_state = "PncServiceState_IDLE"
        rpc.pnc_cancel_mode = "common_unknown"
        nav3 = svc.goto_poi("restroom", lang="zh")
        assert nav3["ok"] is True and nav3["task_id"] != stuck_tid2
        clock.advance(5500)
        rpc.pnc_state = "PncServiceState_SUCCESS"
        rpc.tts_status_reply = {"header": {"code": 0}, "tts_status": "TTSStatusType_End"}
        assert _wait_until(lambda: state.get_active_task() is None, timeout=2.0)
        assert backend.health()["active_pnc_task_id"] is None

        # Subsequent multi-point tour also starts and completes cleanly without service restart!
        clock.advance(5500)
        rpc.pnc_state = "PncServiceState_RUNNING"
        tour = svc.start_lobby_tour(["front_desk", "restroom"], lang="zh", auto_return=False)
        assert tour["ok"] is True and tour["mode"] == "tour"
        nav_count_before = sum(1 for m, _ in rpc.calls if m == "PlanningNaviToGoal")
        clock.advance(5500)
        rpc.pnc_state = "PncServiceState_SUCCESS"
        assert _wait_until(
            lambda: sum(1 for m, _ in rpc.calls if m == "PlanningNaviToGoal") > nav_count_before,
            timeout=2.0,
        )
        clock.advance(5500)
        assert _wait_until(lambda: state.get_active_task() is None, timeout=2.5)
        assert backend.health()["active_pnc_task_id"] is None

        # Verify HttpRpc gives ActionCancel >= 1.2s timeout (not 0.4s)
        timeouts_seen: list[float] = []

        class _ConnSpy:
            def __init__(self, host: str, port: int, timeout: float = 0.0) -> None:
                timeouts_seen.append(timeout)

            def request(self, *args, **kwargs) -> None:
                pass

            def getresponse(self):
                return SimpleNamespace(
                    status=200,
                    read=lambda _n: b'{"header":{"code":0},"state":"CommonState_SUCCESS","task_id":1}',
                )

            def close(self) -> None:
                pass

        spy_rpc = hdu_bridge.HttpRpc(connect=_ConnSpy)
        spy_rpc.call("ActionCancel", {"task_id": 1})
        assert timeouts_seen and timeouts_seen[0] >= 1.2
    finally:
        svc.shutdown()
        db.close()
        server.shutdown()
        server.server_close()
        bridge.close()


@pytest.mark.parametrize(
    ("err_code", "err_detail"),
    [
        ("CHANNEL_BUSY", "pnc/navigate status=409"),
        ("BRIDGE_TIMEOUT", "pnc/navigate timed out after 5.0s"),
        ("BRIDGE_UNAVAILABLE", "pnc/navigate: ConnectionRefusedError"),
        ("STOP_FAILED", "pnc/control status=200"),
    ],
)
def test_r2_dialogue_never_leaks_raw_bridge_errors_and_never_triggers_ota_on_polite_or_failed_guide(
    err_code: str,
    err_detail: str,
) -> None:
    _, engine, svc, _, state, db = _make_dialogue_env(
        llm_caller=lambda m, t: ("", [ToolCall("guide_to", {"poi_id": "restroom"})], 64)
    )
    ota_calls: list[tuple[str, str]] = []
    state.set_ota_observer(lambda reason, lang, sid: ota_calls.append((reason, lang)))

    try:
        # 1. Failed polite guide turn ("麻烦你带我去趟卫生间呗，谢谢。") must NOT leak raw error or trigger OTA
        svc.goto_poi = lambda *args, **kwargs: {"ok": False, "error": err_code, "detail": err_detail}  # type: ignore[method-assign]
        res = engine.handle_text("s_polite_fail", "麻烦你带我去趟卫生间呗，谢谢。")
        assert res.tool_results[0]["ok"] is False
        assert "status=409" not in res.reply
        assert "pnc/navigate" not in res.reply
        assert "timed out" not in res.reply
        assert "ConnectionRefused" not in res.reply
        assert ota_calls == []

        # English non-leakage check
        res_en = engine.handle_text("s_en_fail", "Please take me to the restroom, thank you.")
        assert "409" not in res_en.reply and "pnc/" not in res_en.reply
        assert ota_calls == []

        # 2. Successful polite guide turn ("麻烦你带我去趟卫生间呗，谢谢。") must ALSO NOT trigger OTA!
        svc.goto_poi = lambda poi_id, **kwargs: {  # type: ignore[method-assign]
            "ok": True,
            "poi_id": poi_id,
            "target_poi": poi_id,
            "task_id": 777,
        }
        res_ok = engine.handle_text("s_polite_ok", "麻烦你带我去趟卫生间呗，谢谢。")
        assert res_ok.tool_results[0]["ok"] is True
        assert ota_calls == []
    finally:
        svc.shutdown()
        db.close()


# ---------------------------------------------------------------------------
# R3: Multi-Point Lobby Tour Smoothness & Hard Safety Interlocks
# ---------------------------------------------------------------------------


def test_r3_multi_stop_tour_transition_cues_arrival_gestures_and_auto_return_pause() -> None:
    svc, be, state, db = _make_service(
        nav_poll_interval_sec=0.01,
        tour_stop_dwell_sec=0.02,
        return_dwell_sec=0.02,
        return_chat_idle_sec=0.12,
        return_chat_farewell_sec=0.04,
        auto_return_origin=True,
    )
    try:
        res = svc.start_lobby_tour(["front_desk", "self_checkin", "ballroom"], lang="zh")
        assert res["ok"] is True
        assert res["poi_ids"] == ["front_desk", "self_checkin", "ballroom"]

        # Stop 0 -> front_desk
        be.complete_nav(res["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: sum(1 for c in be.commands if c["cmd"] == "navigate") == 2, timeout=1.5)
        leg1 = [c for c in be.commands if c["cmd"] == "navigate"][1]
        assert leg1["poi_id"] == "self_checkin"

        # Stop 1 -> self_checkin (transition cue spoken on departure)
        be.complete_nav(leg1["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: sum(1 for c in be.commands if c["cmd"] == "navigate") == 3, timeout=1.5)
        leg2 = [c for c in be.commands if c["cmd"] == "navigate"][2]
        assert leg2["poi_id"] == "ballroom"

        # Stop 2 -> ballroom -> tour_completed -> auto_return to welcome_origin
        be.complete_nav(leg2["task_id"], "SUCCEEDED")
        assert _wait_until(
            lambda: sum(1 for c in be.commands if c["cmd"] == "navigate") == 4
            and svc.navigation_mode() == "returning",
            timeout=1.5,
        )

        # pause_return_for_chat works during tour final auto-return
        paused = svc.pause_return_for_chat("guest_question")
        assert paused["ok"] is True and paused["paused"] is True
        assert svc.navigation_mode() == "return_paused"
        svc.note_chat_activity(is_farewell=True)
        assert _wait_until(lambda: svc.navigation_mode() == "returning", timeout=1.0)
        ret_nav = [c for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin"][-1]
        be.complete_nav(ret_nav["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.5)

        tts_cmds = [c for c in be.commands if c["cmd"] == "play_tts"]
        tts_texts = [c["text"] for c in tts_cmds]
        # Arrival prompts for all 3 stops
        assert ARRIVAL_PROMPTS["front_desk"]["zh"] in tts_texts
        assert ARRIVAL_PROMPTS["self_checkin"]["zh"] in tts_texts
        assert ARRIVAL_PROMPTS["ballroom"]["zh"] in tts_texts
        # Transition cues emitted between stops (non-arrival TTS mentioning next stop)
        assert any("自助入住机" in t and t != ARRIVAL_PROMPTS["self_checkin"]["zh"] for t in tts_texts)
        assert any("宴会厅" in t and t != ARRIVAL_PROMPTS["ballroom"]["zh"] for t in tts_texts)

        # 0.5m .mcap gestures for all 3 stops
        mcap_paths = [c["path"] for c in be.commands if c["cmd"] == "play_mcap"]
        assert mcap_paths == [
            ARRIVAL_GESTURE_BY_POI["front_desk"],
            ARRIVAL_GESTURE_BY_POI["self_checkin"],
            ARRIVAL_GESTURE_BY_POI["ballroom"],
        ]

        events = db.list_events(limit=60)
        assert sum(1 for e in events if e["category"] == "nav" and e["name"] == "tour_stop_arrived") == 3
        assert any(e["category"] == "nav" and e["name"] == "tour_completed" for e in events)
        assert any(e["category"] == "nav" and e["name"] == "returned_origin" for e in events)
    finally:
        svc.shutdown()
        db.close()


def test_r3_safety_interlocks_remain_strictly_enforced() -> None:
    svc, be, state, db = _make_service(nav_poll_interval_sec=0.01, auto_return_origin=False)
    try:
        # 1. >= 2.0m dance/action clearance vs >= 0.5m arrival .mcap clearance
        be.mock_min_obstacle_m = 1.2
        assert svc.perform_gesture("welcome_dance_01")["error"] == "CLEARANCE_BLOCKED"
        assert svc.play_arrival_mcap(FRONT_MCAP)["ok"] is True

        be.mock_min_obstacle_m = 0.35
        mcap_blocked = svc.play_arrival_mcap(FRONT_MCAP)
        assert mcap_blocked["ok"] is False and mcap_blocked["error"] == "CLEARANCE_BLOCKED"
        be.mock_min_obstacle_m = 3.0

        # 2. motion_paused lock
        state.set_motion_paused(True, "安全测试暂停")
        assert svc.start_lobby_tour(["front_desk", "restroom"])["error"] == "MOTION_PAUSED"
        assert svc.goto_poi("front_desk")["error"] == "MOTION_PAUSED"
        state.set_motion_paused(False, "")

        # 3. Hardware estop lock
        be.mock_telemetry["estop"] = True
        assert svc.start_lobby_tour(["front_desk", "restroom"])["error"] == "ESTOP_ACTIVE"
        be.mock_telemetry["estop"] = False

        # 4. Charging lock
        be.mock_telemetry["charging"] = True
        assert svc.start_lobby_tour(["front_desk", "restroom"])["error"] == "ROBOT_CHARGING"
        be.mock_telemetry["charging"] = False

        # 5. 1F floor lock
        be.mock_telemetry["pose"]["floor"] = "2F"
        assert svc.start_lobby_tour(["front_desk", "restroom"])["error"] == "NON_1F_FLOOR"
        be.mock_telemetry["pose"]["floor"] = "1F"
    finally:
        svc.shutdown()
        db.close()
