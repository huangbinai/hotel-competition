"""Wave 5 tests: Global L/R .mcap swap, HDU lease keepalive, TTS preemption/stale-reap,
fresh telemetry settle, parallel arrival dual-wait, voice yield/return deferral,
HeadScreenCoordinator priority stack, and HfaFaceClient socket close on OSError.
"""

from __future__ import annotations

from http.server import HTTPServer
import json
from socketserver import TCPServer
import sys
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.robot.backend import (
    MCAP_ACTION_META,
    HduHttpBackend,
    MockRobotBackend,
    RobotBackendError,
)
from hotel_bot.robot.head_screen import HeadScreenCoordinator, HeadScreenPriority
from hotel_bot.robot.service import (
    ARRIVAL_GESTURE_ACTION_BY_POI,
    ARRIVAL_GESTURE_BY_POI,
    GESTURE_RESOURCES,
    RobotService,
)
from hotel_bot.state import AppState

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hdu_bridge import hdu_bridge, hfa_face


YOUQING_MCAP = "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap"
ZUOQING_MCAP = "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap"
FRONT_MCAP = "/agibot/data/resources/default/motion/guide_towards/wbc.mcap"


class _FakeClock:
    def __init__(self, start_ms: int = 10_000) -> None:
        self.now = start_ms

    def __call__(self) -> int:
        return self.now

    def advance(self, delta_ms: int) -> None:
        self.now += delta_ms


def _wait_until(pred, timeout: float = 1.5) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return True
        time.sleep(0.01)
    return pred()


def _make_service(
    *,
    backend: MockRobotBackend | None = None,
    mock: bool = True,
    **kwargs: Any,
) -> tuple[RobotService, MockRobotBackend, AppState, Database]:
    settings = Settings.load()
    pois = settings.load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    state = AppState(db, pois=pois, mock=mock)
    be = backend if backend is not None else MockRobotBackend()
    svc = RobotService(be, state, db, pois=pois, **kwargs)
    return svc, be, state, db


def test_global_left_right_mcap_swap_parity_across_all_four_sources() -> None:
    # 1. hdu_bridge/resource_map.json
    rm_json = json.loads((ROOT / "hdu_bridge" / "resource_map.json").read_text(encoding="utf-8"))
    assert rm_json["actions"]["point_left"] == YOUQING_MCAP
    assert rm_json["actions"]["point_right"] == ZUOQING_MCAP
    assert rm_json["actions"]["point_front"] == FRONT_MCAP

    # 2. hdu_bridge/hdu_bridge.py DEFAULT_HOTEL_RESOURCES & load_default_resources()
    assert hdu_bridge.DEFAULT_HOTEL_RESOURCES["action"]["point_left"] == YOUQING_MCAP
    assert hdu_bridge.DEFAULT_HOTEL_RESOURCES["action"]["point_right"] == ZUOQING_MCAP
    assert hdu_bridge.DEFAULT_HOTEL_RESOURCES["action"]["point_front"] == FRONT_MCAP
    assert hdu_bridge.load_default_resources()["action"]["point_left"] == YOUQING_MCAP
    assert hdu_bridge.load_default_resources()["action"]["point_right"] == ZUOQING_MCAP

    # 3. backend.py MCAP_ACTION_META (durations remain bound to physical .mcap files!)
    assert MCAP_ACTION_META[FRONT_MCAP] == ("point_front", 7480)
    assert MCAP_ACTION_META[YOUQING_MCAP] == ("point_left", 6770)
    assert MCAP_ACTION_META[ZUOQING_MCAP] == ("point_right", 7090)

    # 4. service.py GESTURE_RESOURCES & ARRIVAL_GESTURE_BY_POI derived from single source of truth
    assert GESTURE_RESOURCES["point_left"][1] == YOUQING_MCAP
    assert GESTURE_RESOURCES["point_right"][1] == ZUOQING_MCAP
    assert GESTURE_RESOURCES["point_front"][1] == FRONT_MCAP
    assert ARRIVAL_GESTURE_ACTION_BY_POI == {
        "restroom": "point_front",
        "niandai": "point_front",
        "hecheng": "point_left",
        "front_desk": "point_left",
        "luggage": "point_left",
        "self_checkin": "point_left",
        "elevator": "point_front",
        "restaurant": "point_front",
        "ballroom": "point_right",
    }
    for poi_id, action_id in ARRIVAL_GESTURE_ACTION_BY_POI.items():
        assert ARRIVAL_GESTURE_BY_POI[poi_id] == GESTURE_RESOURCES[action_id][1]
    assert ARRIVAL_GESTURE_BY_POI["front_desk"] == YOUQING_MCAP
    assert ARRIVAL_GESTURE_BY_POI["ballroom"] == ZUOQING_MCAP
    assert ARRIVAL_GESTURE_BY_POI["restroom"] == FRONT_MCAP


def test_hdu_http_backend_lease_keepalive_survives_ttl_and_closes_cleanly() -> None:
    lease_hits: list[dict] = []

    class _CountingRpc:
        def call(self, method: str, payload: dict) -> dict:
            if method == "PlayTTS":
                return {"header": {"code": 0}, "is_success": True, "trace_id": payload["trace_id"], "text": payload["text"]}
            if method == "StopTTSTraceId":
                return {"header": {"code": 0}, "is_success": True, "trace_id": payload["trace_id"]}
            if method == "Telemetry":
                return {
                    "ok": True,
                    "timestamp_ms": time.time_ns() // 1_000_000,
                    "map_id": "1798259668456",
                    "pose": {"x": 0.0, "y": 0.0, "yaw": 0.0, "floor": "1F"},
                    "localization_ok": True,
                    "stationary": True,
                    "motion_free": True,
                    "motion_action": "MotionControlAction_MOTION",
                    "battery_pct": [90, 90],
                    "charging": False,
                    "estop": False,
                    "alerts": [],
                    "blockers": [],
                }
            return {"header": {"code": 0}, "ok": True}

    bridge = hdu_bridge.Bridge(_CountingRpc(), allow_motion=True, resources=hdu_bridge.load_default_resources())
    orig_lease = bridge._lease

    def _spy_lease(data: dict) -> dict:
        lease_hits.append(dict(data))
        return orig_lease(data)

    bridge._lease = _spy_lease  # type: ignore[method-assign]

    class _Srv(HTTPServer):
        def server_bind(self) -> None:
            TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    server = _Srv(("127.0.0.1", 0), hdu_bridge.Handler)
    server.bridge = bridge
    server.token = b"ka-tok"
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    t.start()
    backend = HduHttpBackend(f"http://127.0.0.1:{server.server_address[1]}", token="ka-tok", lease_keepalive_sec=0.05)
    try:
        # Acquiring lease starts daemon keepalive thread.
        backend.ensure_lease(ttl_ms=1000)
        assert _wait_until(lambda: len(lease_hits) >= 4, timeout=1.0)
        # Same session stayed alive without reset_expired!
        assert all(not hit.get("reset_expired") for hit in lease_hits)
        assert len({hit["session_id"] for hit in lease_hits}) == 1
        assert bridge.health()["lease_expired"] is False

        # Estop stops keepalive immediately.
        backend.trigger_estop("test_estop")
        hits_after_estop = len(lease_hits)
        time.sleep(0.14)
        assert len(lease_hits) == hits_after_estop

        # close() cleanly stops and joins keepalive thread.
        backend.close()
        assert backend._keepalive_thread is None
    finally:
        backend.close()
        server.shutdown()
        server.server_close()
        bridge.close()


def test_hdu_bridge_tts_preemption_stale_reap_and_concurrent_channel_busy() -> None:
    clock = _FakeClock(start_ms=10_000)
    calls: list[tuple[str, dict]] = []

    class _TtsRpc:
        def call(self, method: str, payload: dict) -> dict:
            calls.append((method, dict(payload)))
            if method == "PlayTTS":
                return {"header": {"code": 0}, "is_success": True, "trace_id": payload["trace_id"], "text": payload["text"]}
            if method == "StopTTSTraceId":
                return {"header": {"code": 0}, "is_success": True, "trace_id": payload["trace_id"]}
            raise AssertionError(f"unexpected {method}")

    bridge = hdu_bridge.Bridge(_TtsRpc(), allow_motion=True, clock=clock)
    try:
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s1", "ttl_ms": 5000})[0] == 200

        # 1. Start TTS #1 (short phrase -> estimated_end_ms = 10_000 + max(3000, 4*220+2500) = 13_380)
        st1, b1 = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/tts",
            {"trace_id": "t1", "text": "欢迎光临", "is_interrupted": False},
        )
        assert st1 == 200 and b1["accepted"] is True

        # 2. Immediate concurrent non-interrupting TTS MUST still return 409 CHANNEL_BUSY!
        st2, b2 = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/tts",
            {"trace_id": "t2", "text": "另一句话", "is_interrupted": False},
        )
        assert st2 == 409 and b2["error"] == "CHANNEL_BUSY"

        # 3. Interrupting TTS (is_interrupted=True) cleanly stops t1 and succeeds immediately!
        st3, b3 = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/tts",
            {"trace_id": "t3", "text": "紧急播报", "is_interrupted": True},
        )
        assert st3 == 200 and b3["accepted"] is True
        assert any(m == "StopTTSTraceId" and p["trace_id"] == "t1" for m, p in calls)

        # 4. Advance clock past estimated_end_ms (while keeping lease fresh) -> stale t3 is reaped even with is_interrupted=False!
        clock.advance(4000)
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s1", "ttl_ms": 5000})[0] == 200
        st4, b4 = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/tts",
            {"trace_id": "t4", "text": "后续问候", "is_interrupted": False},
        )
        assert st4 == 200 and b4["accepted"] is True
        assert any(m == "StopTTSTraceId" and p["trace_id"] == "t3" for m, p in calls)
    finally:
        bridge.close()


def test_hdu_bridge_action_force_fresh_telemetry_bypasses_stale_cache_and_mcap_settle_retry() -> None:
    clock = _FakeClock(start_ms=20_000)
    action_reads = 0

    class _HttpRpcStub(hdu_bridge.HttpRpc):
        def __init__(self) -> None:
            super().__init__()
            self.routes["Telemetry"] = ("10.42.10.12", 56322, "/telemetry")

        def call(self, method: str, payload: dict) -> dict:
            nonlocal action_reads
            if method == "Telemetry":
                action_reads += 1
                # First poll (cached for 5s) shows robot still settling (motion_free=False);
                # second forced-fresh read shows motion_free=True!
                free = action_reads >= 2
                return {
                    "ok": True,
                    "timestamp_ms": time.time_ns() // 1_000_000,
                    "map_id": "1798259668456",
                    "pose": {"x": 1.0, "y": 2.0, "yaw": 0.0, "floor": "1F"},
                    "localization_ok": True,
                    "stationary": True,
                    "motion_free": free,
                    "motion_action": "MotionControlAction_MOTION",
                    "battery_pct": [90, 90],
                    "charging": False,
                    "estop": False,
                    "alerts": [],
                    "blockers": [],
                }
            if method == hdu_bridge.SKILLPILOT_MOTION_METHOD:
                return {"header": {"code": 0}, "state": "CommonState_SUCCESS", "error_message": ""}
            raise AssertionError(f"unexpected {method}")

    rpc = _HttpRpcStub()
    bridge = hdu_bridge.Bridge(
        rpc,
        allow_motion=True,
        resources=hdu_bridge.load_default_resources(),
        clock=clock,
    )
    bridge.sensor.update("scan", SimpleNamespace(ranges=[0.8]), source="/scan")
    try:
        assert bridge.dispatch("POST", "/api/v1/lease", {"session_id": "s1", "ttl_ms": 5000})[0] == 200
        # Populate 5s telemetry cache with motion_free=False
        tel1 = bridge.telemetry()
        assert tel1["motion_free"] is False
        assert action_reads == 1
        # Regular telemetry() still hits cache
        assert bridge.telemetry()["motion_free"] is False
        assert action_reads == 1

        # Now _action() runs -> detects motion_free=False on cached sample -> re-reads with force_fresh=True -> succeeds!
        st, body = bridge.dispatch(
            "POST",
            "/api/v1/aimdk/action",
            {
                "cmd_id": "mcap-fresh-1",
                "kind": "action",
                "action_id": "point_left",
                "resource_id": YOUQING_MCAP,
                "clearance_tier": "arrival_gesture",
                "duration_ms": 6770,
            },
        )
        assert st == 200 and body["accepted"] is True
        assert action_reads == 2
    finally:
        bridge.close()

    # RobotService.play_arrival_mcap retries on MOTION_UNSAFE / CHANNEL_BUSY within arrival_mcap_settle_max_sec.
    class _SettlingMcapBackend(MockRobotBackend):
        def __init__(self) -> None:
            super().__init__()
            self.attempts = 0

        def play_mcap(self, path: str, clearance_m: float = 0.5, *, action_id: str | None = None, duration_ms: int | None = None) -> dict[str, Any]:
            self.attempts += 1
            if self.attempts == 1:
                raise RobotBackendError("MOTION_UNSAFE", "settling after nav stop")
            if self.attempts == 2:
                raise RobotBackendError("CHANNEL_BUSY", "previous action releasing")
            return super().play_mcap(path, clearance_m=clearance_m, action_id=action_id, duration_ms=duration_ms)

    be = _SettlingMcapBackend()
    svc, _, _, db = _make_service(backend=be, arrival_mcap_settle_max_sec=1.0)
    try:
        res = svc.play_arrival_mcap(YOUQING_MCAP)
        assert res["ok"] is True
        assert res["action_id"] == "point_left"
        assert res["duration_ms"] == 6770
        assert be.attempts == 3
    finally:
        svc.shutdown()
        db.close()


def test_parallel_arrival_tts_and_mcap_dual_wait_voice_yield_and_return_deferral() -> None:
    class _DualAsyncArrivalBackend(MockRobotBackend):
        def __init__(self) -> None:
            super().__init__()
            self.tts_started_at: float | None = None
            self.mcap_started_at: float | None = None
            self.tts_polls = 0
            self.mcap_polls = 0
            self.mcap_done_at: float | None = None
            self.tts_done_at: float | None = None

        def play_tts(self, text: str, lang: str = "zh", *, is_interrupted: bool = False) -> dict[str, Any]:
            self.tts_started_at = time.monotonic()
            res = super().play_tts(text, lang=lang, is_interrupted=is_interrupted)
            res["status"] = "STARTED"
            return res

        def aimdk_tts_status(self, trace_id: str) -> dict[str, Any]:
            self.tts_polls += 1
            if self.tts_polls >= 2:
                if self.tts_done_at is None:
                    self.tts_done_at = time.monotonic()
                return {"ok": True, "trace_id": trace_id, "tts_status": "FINISHED", "status": "FINISHED"}
            return {"ok": True, "trace_id": trace_id, "tts_status": "PLAYING", "status": "PLAYING"}

        def play_mcap(self, path: str, clearance_m: float = 0.5, *, action_id: str | None = None, duration_ms: int | None = None) -> dict[str, Any]:
            self.mcap_started_at = time.monotonic()
            return super().play_mcap(path, clearance_m=clearance_m, action_id=action_id, duration_ms=duration_ms)

        def action_status(self, cmd_id: str) -> dict[str, Any]:
            self.mcap_polls += 1
            if self.mcap_polls >= 3:
                if self.mcap_done_at is None:
                    self.mcap_done_at = time.monotonic()
                return {"ok": True, "cmd_id": cmd_id, "status": "COMPLETED", "error": None}
            return {"ok": True, "cmd_id": cmd_id, "status": "STARTED", "error": None}

    be = _DualAsyncArrivalBackend()
    voice_busy = {"flag": True}
    tts_done_calls = {"count": 0}
    svc, _, state, db = _make_service(
        backend=be,
        nav_poll_interval_sec=0.01,
        arrival_tts_poll_interval_sec=0.02,
        arrival_tts_wait_max_sec=2.0,
        arrival_gesture_wait_max_sec=2.0,
        aimdk_voice_yield_max_sec=0.5,
        return_voice_defer_max_sec=1.0,
        return_dwell_sec=0.03,
        auto_return_origin=True,
    )
    svc.set_voice_busy_checker(lambda: voice_busy["flag"])
    svc.set_tts_done_observer(lambda: tts_done_calls.__setitem__("count", tts_done_calls["count"] + 1))

    try:
        nav = svc.goto_poi("front_desk", lang="zh")
        assert nav["ok"] is True
        assert be.last_head_screen == "hotel_expr_guiding"

        # Arrive while LinkSoul voice is busy -> arrival TTS yields until voice becomes idle.
        be.complete_nav(nav["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: be.last_head_screen == "hotel_expr_welcome", timeout=0.8)
        time.sleep(0.06)
        assert be.tts_started_at is None  # Yielded to LinkSoul!

        # Release LinkSoul -> parallel TTS + .mcap launch together and dual-wait for BOTH!
        voice_busy["flag"] = False
        assert _wait_until(lambda: (state.get_active_task() or {}).get("phase") == "DWELLING", timeout=1.5)
        assert be.tts_started_at is not None and be.mcap_started_at is not None
        assert abs(be.tts_started_at - be.mcap_started_at) < 0.2
        assert be.tts_done_at is not None and be.mcap_done_at is not None
        assert tts_done_calls["count"] == 1
        assert any(c["cmd"] == "play_tts" and c["is_interrupted"] is True for c in be.commands)
        assert any(c["cmd"] == "play_mcap" and c["path"] == YOUQING_MCAP for c in be.commands)

        # Guest starts talking during dwell -> return-to-origin defers into WAITING_CONVERSATION!
        voice_busy["flag"] = True
        assert _wait_until(
            lambda: (state.get_active_task() or {}).get("phase") == "WAITING_CONVERSATION",
            timeout=1.0,
        )
        assert not any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in be.commands)

        # Conversation ends -> robot returns to welcome_origin with guiding head-screen.
        voice_busy["flag"] = False
        assert _wait_until(
            lambda: any(c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin" for c in be.commands),
            timeout=1.0,
        )
        assert be.last_head_screen == "hotel_expr_guiding"
        ret = next(c for c in be.commands if c["cmd"] == "navigate" and c["poi_id"] == "welcome_origin")
        be.complete_nav(ret["task_id"], "SUCCEEDED")
        assert _wait_until(lambda: state.get_active_task() is None, timeout=1.0)
        assert be.last_head_screen == "hotel_expr_neutral"
    finally:
        svc.shutdown()
        db.close()


def test_head_screen_coordinator_priority_dedup_repeat1_ttl_and_estop_latch() -> None:
    played: list[tuple[str, int, int]] = []

    def _play(asset_id: str, repeat: int, prio: int) -> dict[str, Any]:
        played.append((asset_id, repeat, prio))
        return {"ok": True, "asset_id": asset_id, "repeat": repeat, "priority": prio}

    coord = HeadScreenCoordinator(_play)
    try:
        # 1. DIALOGUE plays smile; identical loop (-1) is deduplicated (no flicker).
        r1 = coord.set_slot("dialogue", "hotel_expr_smile", repeat=-1, layer=HeadScreenPriority.DIALOGUE)
        assert r1["ok"] is True and not r1.get("deduped")
        r2 = coord.set_slot("dialogue", "hotel_expr_smile", repeat=-1, layer=HeadScreenPriority.DIALOGUE)
        assert r2["ok"] is True and r2.get("deduped") is True
        assert len(played) == 1

        # 2. PROGRAM preempts DIALOGUE; lower-priority OTA is deferred without touching hardware.
        r3 = coord.set_slot("program", "hotel_banner_gala", repeat=-1, layer=HeadScreenPriority.PROGRAM)
        assert r3["ok"] is True and played[-1][0] == "hotel_banner_gala"
        r4 = coord.set_slot("ota", "hotel_ota_qr_zh", repeat=-1, layer=HeadScreenPriority.OTA, ttl_sec=0.5)
        assert r4["ok"] is True and r4.get("deferred") is True
        assert r4["active_asset_id"] == "hotel_banner_gala"
        assert r4["active_source"] == "program"
        assert len(played) == 2

        # 3. repeat=1 ALWAYS plays even when identical asset was just played.
        r5 = coord.set_slot("program", "hotel_photo_countdown_321", repeat=1, layer=HeadScreenPriority.PROGRAM)
        r6 = coord.set_slot("program", "hotel_photo_countdown_321", repeat=1, layer=HeadScreenPriority.PROGRAM)
        assert r5["ok"] is True and r6["ok"] is True
        assert played[-2:] == [
            ("hotel_photo_countdown_321", 1, 100),
            ("hotel_photo_countdown_321", 1, 100),
        ]

        # 4. Clearing PROGRAM reveals waiting OTA slot; TTL expiry auto-reverts to DIALOGUE -> neutral.
        coord.clear_source("program")
        assert played[-1][0] == "hotel_ota_qr_zh"

        # 5. Short-TTL SAFETY overrides everything and auto-reverts when expired.
        coord.set_slot("safety_clearance", "hotel_banner_clearance_warn", repeat=-1, layer=HeadScreenPriority.SAFETY, ttl_sec=0.06)
        assert played[-1][0] == "hotel_banner_clearance_warn"
        assert _wait_until(lambda: coord.current_state()["asset_id"] != "hotel_banner_clearance_warn", timeout=0.6)
        assert coord.current_state()["asset_id"] in ("hotel_ota_qr_zh", "hotel_expr_smile")

        # Clearing remaining slots reverts cleanly to hotel_expr_neutral.
        coord.clear_sources(["ota", "dialogue"])
        assert coord.current_state()["asset_id"] == "hotel_expr_neutral"
        assert played[-1][0] == "hotel_expr_neutral"
    finally:
        coord.shutdown()

    # Verify RobotService wiring: E-stop SAFETY latch, manual neutral reset preserving SAFETY, show_ota_qr, clearance warn.
    svc, be, _, db = _make_service()
    try:
        assert svc.show_ota_qr("en", ttl_sec=5.0)["ok"] is True
        assert be.last_head_screen == "hotel_ota_qr_en"
        assert svc.show_ota_qr("invalid_lang", ttl_sec=5.0)["asset_id"] == "hotel_ota_qr_zh"

        # E-stop latches SAFETY banner; manual neutral reset must NOT wipe SAFETY!
        svc.trigger_estop("test")
        assert be.last_head_screen == "hotel_banner_clearance_warn"
        svc.play_head_screen("hotel_expr_neutral", source="manual")
        assert be.last_head_screen == "hotel_banner_clearance_warn"

        # clear_estop releases SAFETY and returns to neutral (since manual reset cleared ota/dialogue).
        svc.clear_estop("unlock")
        assert be.last_head_screen == "hotel_expr_neutral"

        # CLEARANCE_BLOCKED on gesture displays 6s SAFETY banner.
        be.mock_min_obstacle_m = 0.8
        denied = svc.perform_gesture("welcome_dance_01")
        assert denied["ok"] is False and denied["error"] == "CLEARANCE_BLOCKED"
        assert be.last_head_screen == "hotel_banner_clearance_warn"
    finally:
        svc.shutdown()
        db.close()


def test_hfa_face_client_closes_broken_socket_immediately_on_oserror(tmp_path) -> None:
    asset_dir = tmp_path / "assets"
    (asset_dir / "hotel_expr_welcome").mkdir(parents=True)
    (asset_dir / "hotel_expr_welcome" / "emoticon.mp4").write_bytes(b"mp4")

    class _BrokenSock:
        def __init__(self) -> None:
            self.shutdown_called = False
            self.closed = False

        def sendall(self, data: bytes) -> None:
            raise OSError("broken pipe")

        def shutdown(self, how: int) -> None:
            self.shutdown_called = True

        def close(self) -> None:
            self.closed = True

    client = hfa_face.HfaFaceClient(asset_dirs=[str(asset_dir)])
    sock = _BrokenSock()
    client._sock = sock  # type: ignore[assignment]
    client._connected = True

    with pytest.raises(hfa_face.HeadScreenUnavailableError, match="HEAD_SCREEN_UNAVAILABLE"):
        client.play("hotel_expr_welcome", repeat=-1, priority=100)

    assert client._connected is False
    assert client._sock is None
    assert sock.shutdown_called is True
    assert sock.closed is True
