"""Focused regression tests for all High and Medium code-review findings."""

from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from unittest.mock import Mock

from fastapi.testclient import TestClient
import pytest

from conftest import PYRAMID_LAYERS, open_fast_memory_db, shared_asr_corrector, shared_pois, shared_settings
from hdu_bridge import hdu_bridge, linkcraft
from hotel_bot.config import ROOT, Settings
from hotel_bot.dialogue.engine import DialogueEngine
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.dialogue.models import ToolCall
from hotel_bot.dialogue.slow_channel import SlowChannel
from hotel_bot.programs.composer import ProgramComposer, Resources
from hotel_bot.programs.plan import compile_plan
from hotel_bot.programs.preflight import inspect_program
from hotel_bot.programs.runner import ProgramRun
from hotel_bot.robot.backend import HduHttpBackend, MockRobotBackend
from hotel_bot.robot.library import _normalize
from hotel_bot.robot.map_workspace import MapWorkspaceService
from hotel_bot.robot.service import RobotService, SafetyDenied
from hotel_bot.state import AppState
from hotel_bot.web.app import create_app
from hotel_bot.workflows import WorkflowManager
from test_hdu_bridge_and_deploy import _FakeClock, _FakeHeadScreen, _FakeRpc
from test_linkcraft_packages import PackageRpc, SID
from test_p2_bridge import LOBBY


def _make_robot(backend: MockRobotBackend | None = None):
    pois = shared_pois()
    db = open_fast_memory_db()
    state = AppState(db, pois=pois, mock=True)
    be = backend or MockRobotBackend()
    robot = RobotService(be, state, db, pois=pois, auto_monitor=False)
    return robot, be, state, db


# --- HDU Bridge High #1 & #2 ---

def test_linkcraft_delayed_stop_retires_after_late_idle_and_allows_clear_estop(tmp_path, monkeypatch):
    monkeypatch.setattr(linkcraft, "ROOT", tmp_path.resolve())
    rpc = PackageRpc(tmp_path.resolve() / "package")
    bridge = hdu_bridge.Bridge(
        rpc, allow_motion=True, resources=hdu_bridge.load_default_resources(),
        clock=rpc.now, floor_bindings=LOBBY, head_screen=_FakeHeadScreen(),
    )
    rpc.bridge = bridge
    bridge.ros.skill_publishers(1)
    rpc.frame()
    try:
        rpc.on_stop = lambda: None  # Delay idle/Stopped confirmation past 0.6s
        started = rpc.start()
        assert started["ok"] is True
        rpc.frame(dancing=True)
        ok, _, err = bridge._stop("action", "work1", "test")
        assert ok is False and err == "STOP_UNCONFIRMED"
        assert bridge._estop is True
        # Late Stopped + idle frame arrives after timeout
        rpc.status(6)
        rpc.frame(dancing=False)
        bridge.expire()
        assert "action" not in bridge._active
        rpc.vendor.telemetry_ok = True
        cleared = bridge._clear_estop(dict(cmd_id="clr1", reason="ok"))
        assert cleared["ok"] is True
    finally:
        bridge.close()


def test_dance_stop_after_lease_expiry_retires_when_idle_frame_arrives():
    rpc = _FakeRpc()
    now = _FakeClock()
    bridge = hdu_bridge.Bridge(
        rpc, allow_motion=True, resources=hdu_bridge.load_default_resources(),
        clock=now, floor_bindings=LOBBY, head_screen=_FakeHeadScreen(),
    )
    try:
        bridge._lease(dict(session_id="s1", ttl_ms=5000))
        job = hdu_bridge.MotionJob(
            identifier="dance_1", name="demo_dance", method="SelectDanceType",
            started_ms=now(), last_frame_ms=now() - 10, deadline=now() + 5000,
        )
        job.pending = False
        job.interrupted = True
        job.interrupt_ms = now()
        job.stops_pending = 0
        bridge._active["action"] = job
        bridge._estop = True
        bridge._deadline = None  # Lease expired / invalidated during stop
        now.advance(20)
        bridge._motion_frame((now(), dict(
            motion_running=False, motion_paused=False, is_dancing=False,
            dance_name="", dance_progress=0, motion_name="",
        )))
        bridge.expire()
        assert "action" not in bridge._active
        cleared = bridge._clear_estop(dict(cmd_id="clr2", reason="ok"))
        assert cleared["ok"] is True
    finally:
        bridge.close()


def test_linkcraft_start_rejection_without_session_id_does_not_latch_or_brick(tmp_path, monkeypatch):
    monkeypatch.setattr(linkcraft, "ROOT", tmp_path.resolve())
    rpc = PackageRpc(tmp_path.resolve() / "package")
    rpc.start_reply = dict(header={"code": 500}, is_success=False, error_message="busy", session_id="")
    bridge = hdu_bridge.Bridge(
        rpc, allow_motion=True, resources=hdu_bridge.load_default_resources(),
        clock=rpc.now, floor_bindings=LOBBY, head_screen=_FakeHeadScreen(),
    )
    rpc.bridge = bridge
    bridge.ros.skill_publishers(1)
    rpc.frame()
    try:
        with pytest.raises(hdu_bridge.BridgeError) as exc:
            rpc.start()
        assert exc.value.status == 502 and exc.value.error == "UPSTREAM_REJECTED"
        assert "action" not in bridge._active
        assert bridge._estop is False
    finally:
        bridge.close()


# --- Programs & Safety High #3, Medium #15, #16, #17, #18 ---

def test_stop_unconfirmed_in_program_locks_motion_and_aborts_without_skip():
    robot, be, state, db = _make_robot()
    try:
        plan = compile_plan("测试演出", [
            {"type": "gesture", "label": "招手", "gesture_id": "wave_hands"},
            {"type": "speech", "label": "致谢", "text": "感谢光临"},
        ], "custom", "")
        run = ProgramRun(robot, {**plan, "program_id": "r1", "revision": 1}, mock_limit=1.0, schedule_id=None)
        robot.perform_gesture = Mock(side_effect=SafetyDenied("STOP_UNCONFIRMED", "停止未确认"))  # type: ignore[method-assign]
        run.start()
        deadline = time.monotonic() + 2.0
        while run.thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert not run.thread.is_alive()
        assert state.motion_paused is True
        alerts = db.list_alerts()
        assert any(a["level"] == "CRITICAL" and a["code"] == "PROGRAM_STOP_UNCONFIRMED" for a in alerts)
        # check_program_output must also deny motion_stop_unconfirmed / estop_latched
        state.set_motion_paused(False, "test_reset")
        be.mock_telemetry["motion_stop_unconfirmed"] = True
        with pytest.raises(SafetyDenied) as exc:
            robot.check_program_output()
        assert exc.value.code == "STOP_UNCONFIRMED"
        be.mock_telemetry["motion_stop_unconfirmed"] = False
        be.mock_telemetry["estop_latched"] = True
        with pytest.raises(SafetyDenied) as exc2:
            robot.check_program_output()
        assert exc2.value.code == "ESTOP_ACTIVE"
    finally:
        robot.shutdown()
        db.close()


def test_preflight_static_checks_stop_unconfirmed_and_skips_inventory_when_offline():
    robot, be, state, db = _make_robot()
    try:
        plan = {**compile_plan("静态测试", [{"type": "speech", "label": "播报", "text": "欢迎光临"}], "custom", ""), "revision": 1}
        be.mock_telemetry["motion_stop_unconfirmed"] = True
        report = inspect_program(robot, plan, static_mode=True)
        checks = {c["key"]: c for c in report["checks"]}
        assert checks["output"]["ok"] is False and report["ready"] is False

        be.mock_telemetry["motion_stop_unconfirmed"] = False
        state.mock = False
        robot.get_status = Mock(return_value={  # type: ignore[method-assign]
            "online": False, "health": {"ok": False}, "telemetry": {"ok": False, "estop": None},
        })
        spy = Mock(side_effect=AssertionError("Resources.for_robot must not be called while offline"))
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("hotel_bot.programs.preflight.Resources.for_robot", spy)
            offline_report = inspect_program(robot, plan, static_mode=True)
        offline_checks = {c["key"]: c for c in offline_report["checks"]}
        assert offline_checks["inventory"]["ok"] is False
        assert spy.call_count == 0
    finally:
        robot.shutdown()
        db.close()


def test_resource_names_with_extra_spaces_normalize_and_pass_check():
    inst = "0" * 24
    key = "sync_action_" + ("a" * 24)
    raw = {
        "ok": True,
        "instance": inst,
        "missing": [],
        "items": [{
            "key": key,
            "kind": "action",
            "name": "  Wedding   Wave  ",
            "seconds": 4.0,
            "source": "native",
            "eligible": True,
            "aliases": [],
        }],
    }
    items, _ = _normalize(raw, {})
    assert items[0]["name"] == "Wedding Wave"
    native = {key: {"kind": "action", "name": "Wedding   Wave", "seconds": 4.0}}
    plan = compile_plan("空格测试", [{"type": "gesture", "label": "礼仪", "gesture_id": key}], "custom", "", native=native)
    Resources(frozenset({key}), frozenset({"hotel_expr_smile"}), native).check(plan)


def test_composer_refine_allows_withdrawn_native_action():
    robot, _, state, db = _make_robot()
    saved_key = "sync_action_" + ("b" * 24)
    try:
        saved_native = {saved_key: {"kind": "action", "name": "旧动作", "seconds": 3.0}}
        draft = compile_plan("待微调", [{
            "type": "gesture", "label": "开场", "gesture_id": saved_key, "static_text": "大家好",
        }], "custom", "", native=saved_native)
        # Current library has no sync_action_old (withdrawn / post-restart)
        def fake_llm(*_args, **_kwargs):
            return json.dumps({
                "name": "纯语音版",
                "theme": "custom",
                "description": "已移除旧动作",
                "items": [{"type": "speech", "label": "开场", "lang": "zh", "text": "大家好"}],
            }), [], 0

        cfg = shared_settings()
        slow = SlowChannel.from_settings(cfg, llm_caller=fake_llm)
        composer = ProgramComposer(slow, robot)
        refined = composer.refine(draft, "去掉所有肢体动作改成纯语音", motion_mode="static")
        assert refined["has_motion"] is False
        assert refined["name"] == "纯语音版"
    finally:
        robot.shutdown()
        db.close()


def test_program_runner_verifies_inventory_in_mock_mode():
    robot, _, state, db = _make_robot()
    try:
        plan = compile_plan("模拟资源检查", [{"type": "gesture", "label": "招手", "gesture_id": "wave_hands"}], "custom", "")
        run = ProgramRun(robot, {**plan, "program_id": "rm1", "revision": 1}, mock_limit=1.0, schedule_id=None)
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr("hotel_bot.programs.runner.Resources.for_robot", Mock(side_effect=ValueError("素材已撤销")))
            run.start()
            deadline = time.monotonic() + 1.5
            while run._phase != "inventory_failed" and time.monotonic() < deadline:
                time.sleep(0.01)
            assert run._phase == "inventory_failed"
            run.request_stop("test_done")
            run.thread.join(timeout=2.0)
    finally:
        robot.shutdown()
        db.close()


# --- MapWorkspace & Backend Medium #7, #8, #9, #10 ---

def test_map_workspace_recovers_after_transient_bridge_failure_and_rejects_oversized(tmp_path):
    db = open_fast_memory_db()
    calls = {"n": 0}

    def reader(map_id: str):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("bridge warming up")
        if map_id == "":
            return {"ok": True, "maps": [{
                "map_id": "123", "map_name": "1F", "available": True, "source_revision": "r1",
            }]}
        raise RuntimeError("not needed for discovery assertion")

    ws = MapWorkspaceService(
        db=db, root_dir=tmp_path, backup_root=tmp_path / "backups",
        live_root=tmp_path / "no_live", bridge_reader=reader, simulation=False,
    )
    try:
        first = ws._ensure_map("mock-hotel-1f")
        assert first.source == "fallback"
        assert ws._discovered is False
        ws._discovery_failed_at = -float("inf")  # Bypass cooldown
        res = ws.list_maps()
        assert ws._discovered is True
        assert any(m["map_id"] == "123" for m in res["maps"])

        with pytest.raises(ValueError, match="上限|比例|无效"):
            ws._build_loaded_map(
                map_id="m1", map_name="big", source="fallback",
                png_bytes=b"\x00", yaml_text="resolution: 0.05\norigin: [0,0,0]\n" + ("a" * (65 * 1024)),
                topology_info="",
            )
    finally:
        db.close()


def test_hdu_http_backend_allows_resource_inventory_above_1mb():
    payload = json.dumps({"ok": True, "items": ["x" * 1000] * 1200, "missing": [], "instance": "0" * 24}).encode()
    assert 1024 * 1024 < len(payload) < 4 * 1024 * 1024

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        be = HduHttpBackend(f"http://127.0.0.1:{server.server_port}", token="t")
        data = be.resource_inventory()
        assert data["ok"] is True
        assert len(data["items"]) == 1200
    finally:
        server.shutdown()
        server.server_close()


def test_broadcast_tts_blocks_obfuscated_pii_control_chars_and_privacy_lock():
    robot, _, state, db = _make_robot()
    try:
        for text in ("请联系１３８１２３４５６７８", "电话 138.1234.5678", "您好\x07宾客"):
            res = robot.broadcast_tts(text)
            assert res["ok"] is False
            assert res["error"] in ("PRIVACY_BLOCKED", "INVALID_TEXT")
        state.set_privacy_session("chk_locked")
        res = robot.broadcast_tts("欢迎光临嘉兴南湖雷迪森酒店")
        assert res["ok"] is False and res["error"] == "TASK_BUSY"
    finally:
        robot.shutdown()
        db.close()


# --- Web API, Workflows, Dialogue, DB High #4, Medium #11, #12, #13, #14 ---

def test_dashboard_motion_releases_lock_before_checkin_tts(tmp_path, monkeypatch):
    monkeypatch.setattr(Settings, "db_path", property(lambda _s: tmp_path / "test.sqlite3"))
    cfg = Settings(root=ROOT, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(cfg)
    with TestClient(app) as client:
        seen: dict[str, object] = {}
        orig_play = app.state.robot.play_tts

        def spy_tts(text, *args, **kwargs):
            seen["pending_during_tts"] = app.state.state.snapshot()["dashboard_motion_pending"]
            seen["rev_during_tts"] = app.state.state.motion_revision
            return orig_play(text, *args, **kwargs)

        app.state.robot.play_tts = spy_tts  # type: ignore[method-assign]
        app.state.robot.backend.auto_complete_nav_sec = None
        map_info = client.get("/api/map/workspace").json()
        app.state.robot.backend.mock_telemetry["map_id"] = map_info["map_id"]
        started_nav = app.state.robot.goto_poi(
            "front_desk", map_id=map_info["map_id"], map_revision=map_info["map_revision"],
        )
        assert started_nav["ok"] is True, started_nav
        st = client.get("/api/state", headers={"X-Dashboard-Page": "dispatch", "X-Dashboard-Read": "1"}).json()
        res = client.post("/api/checkin/sessions", json={
            "guest_label": "宾客", "lang": "zh", "mode": "quick",
            "confirm_preempt": True, "owner_id": st["active_task"]["owner_id"],
            "motion_revision": st["motion_revision"],
        }).json()
        assert res["ok"] is True
        assert seen.get("pending_during_tts") is False
        assert seen.get("rev_during_tts") == app.state.state.motion_revision
        # Also verify /ws receives initial snapshot cleanly
        with client.websocket_connect("/ws") as ws:
            msg = ws.receive_json()
            assert msg["type"] == "snapshot"


def test_fast_channel_idle_resume_return_and_clone_isolation(fast_channel: FastChannel):
    for phrase in ("回去吧", "你回去吧", "好了，回去吧", "你可以回去了"):
        res = fast_channel.match(phrase, is_navigating=False, has_active_nav=False)
        assert res is None or res.intent != "resume_return", f"{phrase!r} falsely hit resume_return"
    # Active return-paused still matches
    assert fast_channel.navigation_control("继续返航", active=True) == "resume_return"

    other = fast_channel.clone()
    fast_channel.set_pending_guide("s1", "front_desk", now=10.0)
    assert other.match("好的", session_id="s1", now=11.0) is None or other.match("好的", session_id="s1", now=11.0).intent != "guide"


def test_engine_route_change_handles_missing_owner_id_without_keyerror():
    cfg = shared_settings()
    robot, be, state, db = _make_robot(MockRobotBackend(auto_complete_nav_sec=None))
    try:
        engine = DialogueEngine(
            fast_channel=FastChannel.from_files(cfg.fast_intents_path, cfg.pois_path),
            slow_channel=SlowChannel.from_settings(cfg, llm_caller=lambda *_: ("收到。", [], 0)),
            asr_corrector=shared_asr_corrector(),
            robot_service=robot, state=state, db=db,
        )
        robot.goto_poi("front_desk")
        orig = engine._execute_tool

        def racing_exec(call, **kwargs):
            res = orig(call, **kwargs)
            return {**res, "owner_id": None}

        engine._execute_tool = racing_exec  # type: ignore[method-assign]
        reply = engine.handle_text("g1", "改去洗手间")
        assert reply is not None
    finally:
        robot.shutdown()
        db.close()


def test_db_ensure_checkin_task_handles_cross_source_mode_collision():
    db = open_fast_memory_db()
    try:
        first = db.ensure_checkin_task("embedded_sqlite", "chk_dup", "前台协助")
        second = db.ensure_checkin_task("external_api", "chk_dup", "前台协助")
        assert first["id"] == second["id"]
        assert second["idempotency_key"] == "checkin:chk_dup"
    finally:
        db.close()


def test_every_test_file_is_assigned_to_a_pyramid_layer():
    tests_dir = Path(ROOT) / "tests"
    test_files = sorted(p.name for p in tests_dir.glob("test_*.py"))
    missing = [name for name in test_files if name not in PYRAMID_LAYERS]
    assert not missing, f"Unclassified test files missing from PYRAMID_LAYERS: {missing}"
    assert set(PYRAMID_LAYERS.values()) <= {"unit", "integration", "e2e"}
