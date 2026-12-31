from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import hdu_bridge.deploy_hdu as deploy_hdu
import hdu_bridge.hdu_bridge as hb
import hdu_bridge.map_manager as mm
import hdu_bridge.ros_rpc as ros_rpc
from hotel_bot.config import Settings, is_secret_key, redact_obj
from hotel_bot.db import CN_TZ, Database
from hotel_bot.dialogue.privacy import private_text
from hotel_bot.logging_setup import SecretMaskingFilter, get_ring_buffer, register_runtime_secret, setup_logging
from hotel_bot.pms.adapter import EmbeddedPmsAdapter
from hotel_bot.pms.tasks import reconcile_tasks
from hotel_bot.programs.manager import GRACE_SEC, ProgramManager
from hotel_bot.robot.backend import HduHttpBackend, MockRobotBackend, RobotBackendError
from hotel_bot.robot.head_screen import HeadScreenCoordinator, HeadScreenPriority
from hotel_bot.robot.map_workspace import MapWorkspaceService
from hotel_bot.robot.nav_exec import _RouteLeg
from hotel_bot.robot.service import RobotService
from hotel_bot.state import AppState
from conftest import open_fast_memory_db, shared_pois


@pytest.fixture
def robot():
    db = open_fast_memory_db()
    state = AppState(db, mock=True)
    service = RobotService(MockRobotBackend(), state, db, pois=shared_pois(), auto_monitor=False)
    try:
        yield service
    finally:
        service.shutdown()
        db.close()


def _make_idle_snapshot() -> dict:
    return {
        "ok": True,
        "estop": False,
        "hardware_estop": False,
        "charging": False,
        "stationary": True,
        "motion_free": True,
        "motion_action": "MotionControlAction_MOTION",
        "blockers": [],
        "alerts": [],
        "is_dancing": False,
        "motion_running": False,
        "motion_paused": False,
    }


def _make_bridge(monkeypatch):
    class FakeSensor:
        def report(self, radius):
            return {"clearance_ok": True, "reason": None, "min_obstacle_m": 3.0}

    class FakeRpc:
        def __init__(self):
            self.routes = {
                "Telemetry": None,
                "ActionStatus": None,
                "GetAudioStatus": None,
                "PlayMotion": None,
                "StopMotion": None,
                "SelectDanceType": None,
                "StopDance": None,
            }

        def call(self, method, payload=None):
            return {"header": {"code": 0}, "state": "CommonState_SUCCESS", "error_message": ""}

    now = [1000]
    b = hb.Bridge(FakeRpc(), allow_motion=True, clock=lambda: now[0], sensor=FakeSensor())
    b.ros.snapshot = lambda: _make_idle_snapshot()
    b.ros.alerts = lambda: {"alerts": [], "blockers": []}
    b.ros.motion = lambda: (now[0], {
        "is_dancing": False, "motion_running": False, "motion_paused": False,
        "dance_name": "", "motion_name": "",
    })
    b.telemetry = lambda _include_soft_estop=False, force_fresh=False: _make_idle_snapshot()
    return b, now


@pytest.mark.unit
def test_privacy_masks_unpunctuated_names_and_spaced_numbers():
    assert "王小明" not in private_text("我叫王小明请问前台在哪")
    assert "张三" not in private_text("入住人张三明天退房")
    assert "138" not in private_text("电话138 12 34 56 78联系我")
    assert "330402" not in private_text("身份证330402 19900101 1234")
    # Ordinary hotel text must remain intact.
    assert private_text("今天是2026-12-31，我要去前台") == "今天是2026-12-31，我要去前台"
    assert private_text("帮我叫救护车") == "帮我叫救护车"


@pytest.mark.unit
def test_config_is_secret_key_excludes_token_counts():
    assert is_secret_key("HOTEL_LLM_MAX_TOKENS") is False
    assert is_secret_key("cached_tokens") is False
    assert is_secret_key("ROBOT_BRIDGE_TOKEN") is True
    assert is_secret_key("HOTEL_LLM_API_KEY") is True
    masked = redact_obj({"max_tokens": 1000, "api_key": "sk-secret-value"})
    assert masked["max_tokens"] == 1000
    assert masked["api_key"] == "***"


@pytest.mark.integration
def test_logging_redacts_exception_tracebacks_and_ignores_short_secrets(tmp_path: Path):
    settings = Settings.load(
        root=tmp_path,
        env_file=tmp_path / "missing.env",
        environ={
            "HOTEL_MOCK": "true",
            "HOTEL_LLM_API_KEY": "sk-TOPSECRET-98765",
            "HOTEL_LLM_MAX_TOKENS": "1000",
            "ROBOT_BRIDGE_TOKEN": "tok-BRIDGE-54321",
        },
    )
    ring = setup_logging(settings)
    setup_logging(settings)
    secret_filters = [f for f in ring.filters if isinstance(f, SecretMaskingFilter)]
    assert len(secret_filters) == 1

    register_runtime_secret("a")
    log = logging.getLogger("test.audit.redact")
    try:
        raise RuntimeError("boom sk-TOPSECRET-98765 token=raw_tok_12345 count=1000")
    except RuntimeError:
        log.exception("task started cleanly")

    for handler in logging.getLogger().handlers:
        handler.flush()
    content = settings.log_path.read_text(encoding="utf-8")
    assert "sk-TOPSECRET-98765" not in content
    assert "raw_tok_12345" not in content
    assert "1000" in content
    assert "t***sk" not in content


@pytest.mark.unit
def test_bridge_play_motion_stop_failure_recovers_via_clear_estop(monkeypatch):
    b, now = _make_bridge(monkeypatch)
    b._session = "sess1"
    b._deadline = now[0] + 5000
    job = hb.MotionJob("cmd1", pending=False, name="wave_hands", method="PlayMotion",
                       started_ms=now[0], last_frame_ms=now[0], deadline=now[0] + 10000)
    b._active["action"] = job

    def fail_stop(method, payload=None):
        raise hb.BridgeError(502, "RPC_TIMEOUT")

    b.rpc.call = fail_stop
    ok, _, err = b._stop("action", "cmd1", "CANCEL")
    assert not ok and err == "STOP_FAILED"
    assert job.interrupt_ms is not None
    assert b._estop is True

    # Simulate fresh idle ROS frame after interrupt_ms.
    now[0] += 100
    b._motion_frame((now[0], {
        "is_dancing": False, "motion_running": False, "motion_paused": False,
        "dance_name": "", "motion_name": "",
    }))
    assert job.interrupt_idle is True
    cleared = b._clear_estop({"cmd_id": "op1"})
    assert cleared["ok"] is True and not b._active and not b._estop


@pytest.mark.unit
def test_bridge_mc_command_watchdog_polls_and_completes(monkeypatch):
    b, now = _make_bridge(monkeypatch)
    b._session = "sess1"
    b._deadline = now[0] + 10000
    b._ros_client = ros_rpc.RosRpcClient(
        transport=lambda svc, req, t: SimpleNamespace(code=0, serialization_type="pb", data=b"\x0a\x00"),
        allow_write=True,
    )
    job = hb.MotionJob("mc1", pending=False, name=None, method=ros_rpc.SEND_MOTION_COMMAND, motion_cmd_id="greet",
                       started_ms=now[0], last_frame_ms=now[0], deadline=now[0] + 75000,
                       seen_running=True, last_poll_ms=now[0])
    b._active["action"] = job
    now[0] += 300
    b.expire()
    assert "action" not in b._active
    assert b._last_action == ("mc1", "COMPLETED")
    assert not b._estop


@pytest.mark.unit
def test_ros_rpc_call_preserves_result_when_worker_exited_near_deadline():
    def slow_ok(service, request, timeout):
        time.sleep(0.03)
        return SimpleNamespace(code=0, serialization_type="pb", data=b"\x0a\x00")

    client = ros_rpc.RosRpcClient(transport=slow_ok, allow_write=True, timeout_sec=0.04)
    resp = client.call(ros_rpc.GET_MOTION_STATUS, b"", timeout_sec=0.04)
    assert resp["ok"] is True


@pytest.mark.unit
def test_head_screen_rolls_back_failed_winning_slot():
    played = []

    def play_fn(asset, repeat, prio):
        played.append(asset)
        if asset == "bad":
            return {"ok": False, "error": "BROKER_DOWN"}
        return {"ok": True, "accepted": True}

    screen = HeadScreenCoordinator(play_fn)
    assert screen.set_slot("nav", "hotel_expr_welcome", layer=HeadScreenPriority.WORKFLOW)["ok"] is True
    res = screen.set_slot("safety", "bad", layer=HeadScreenPriority.SAFETY, ttl_sec=None)
    assert res["ok"] is False
    # Failed safety slot must not linger and defer lower-priority updates.
    after = screen.set_slot("nav", "hotel_expr_guiding", layer=HeadScreenPriority.WORKFLOW)
    assert after["ok"] is True and not after.get("deferred")


@pytest.mark.unit
def test_backend_keepalive_does_not_reset_expired_lease(monkeypatch):
    be = HduHttpBackend("http://127.0.0.1:18739", lease_keepalive_sec=0.05)
    calls = []

    def fake_request(endpoint, payload=None, **kwargs):
        calls.append(payload)
        raise RobotBackendError("LEASE_EXPIRED", "expired")

    monkeypatch.setattr(be, "_request", fake_request)
    try:
        with pytest.raises(RobotBackendError, match="LEASE_EXPIRED"):
            be._renew_lease(be._lease_generation, ttl_ms=5000, force=True, allow_reset_expired=False)
        assert len(calls) == 1
        assert "reset_expired" not in calls[0]
    finally:
        be.close()


@pytest.mark.unit
def test_nav_resume_race_cancels_live_tid_when_paused(robot, monkeypatch):
    cancelled = []
    robot.backend.cancel_nav = lambda tid: (cancelled.append(tid) or {"ok": True, "cancelled": True})
    owner = "nav-owner"
    acquired, _ = robot.state.acquire_task(
        {"kind": "nav", "phase": "WAITING_GUEST", "poi_id": "front_desk"},
        5,
        owner_id=owner,
    )
    assert acquired
    leg = _RouteLeg("front_desk", "zh", False)
    stop = threading.Event()
    from hotel_bot.robot.nav_state import _GuestWait
    wait = _GuestWait(owner, leg, None, "guest_request")
    wait.settling = True
    wait.phase = "GUEST_RESUMING"
    robot._guest_wait = robot._latest_stop = wait
    robot._nav_owner_id = owner
    robot._nav_stop_event = stop
    robot._nav_leg = leg
    robot._nav_submitting = stop
    robot._submission_tid = 99
    robot.state.set_motion_paused(True, "test pause")

    robot._retire_submission(owner, stop, 99, resume=wait)
    assert 99 in cancelled


@pytest.mark.unit
def test_deploy_env_clears_legacy_keys_and_map_manager_checks_manifest(tmp_path: Path):
    rendered = deploy_hdu.build_remote_env_text(
        "HOTEL_MOCK=true\nHOTEL_HDU_SSH_HOST=a3u-hotel\nHOTEL_A_BINDINGS_PATH=D:\\win\\b.json\n"
    )
    assert "HOTEL_HDU_SSH_HOST=\n" in rendered
    assert "HOTEL_A_BINDINGS_PATH=\n" in rendered
    assert "a3u-hotel" not in rendered

    bad_manifest = tmp_path / "baseline_manifest.json"
    bad_manifest.write_text("{bad json", encoding="utf-8")
    with pytest.raises(mm.MapManagerError):
        mm.load_protected_baseline(bad_manifest)


@pytest.mark.integration
def test_manual_pms_replenish_and_cleaning_tasks_can_complete(tmp_path: Path):
    db = Database(tmp_path / "hotel.db")
    db.open()
    try:
        adapter = EmbeddedPmsAdapter(db)
        rep = adapter.create_manual_task(title="手动补货", task_type="consumables_replenish", assignee_type="purchasing")
        done = adapter.complete_task(rep["id"])
        assert done["status"] == "completed"

        room = next(r for r in db.list_rooms() if r["status"] != "maintenance")
        db.update_room_status(room["room_no"], "dirty")
        clean = adapter.create_manual_task(
            title="手动清洁", task_type="turnover_clean", room_no=room["room_no"], assignee_type="housekeeping",
        )
        done_clean = adapter.complete_task(clean["id"], complete_cleaning=True)
        assert done_clean["status"] == "completed"
        assert db.get_room(room["room_no"])["status"] == "vacant_clean"
    finally:
        db.close()


@pytest.mark.integration
def test_pms_disabled_rule_cancels_instead_of_completing(tmp_path: Path):
    db = Database(tmp_path / "hotel.db")
    db.open()
    try:
        adapter = EmbeddedPmsAdapter(db)
        ov = adapter.overview()
        rules = ov["ops_rules"]
        forecast = ov["forecast"]
        short_item = next(row for row in forecast if row["reorder_triggered"] or row["in_transit_qty"])
        reconcile_tasks(db, adapter.mode, db.list_rooms(), db.list_bookings(), forecast, datetime.now(CN_TZ).date(), rules=rules)
        open_rep = [t for t in db.list_pms_tasks(adapter.mode) if t["task_type"] == "consumables_replenish" and t["item"] == short_item["item"] and t["status"] == "dispatched"]
        assert open_rep
        rules["auto_tasks"]["consumables_replenish"]["enabled"] = False
        reconcile_tasks(db, adapter.mode, db.list_rooms(), db.list_bookings(), forecast, datetime.now(CN_TZ).date(), rules=rules)
        updated = db.get_pms_task(adapter.mode, open_rep[0]["id"])
        assert updated["status"] == "cancelled"
    finally:
        db.close()


@pytest.mark.unit
def test_program_manager_busy_wait_and_grace_window(tmp_path: Path, robot):
    db = Database(tmp_path / "prog.db")
    db.open()
    try:
        state = robot.state
        mgr = ProgramManager(db, robot, state, mock_max_step_sec=0.01)
        pid = mgr.list_programs()[0]["program_id"]
        assert mgr.schedule_program(program_id=pid, delay_sec=10, busy_wait_sec=True)["error"] == "INVALID_BUSY_WAIT"
        res = mgr.schedule_program(program_id=pid, delay_sec=60, busy_wait_sec=30)
        assert res["ok"] is True
        sched = res["schedule"]
        due = datetime.fromisoformat(sched["next_run_at"]).astimezone(CN_TZ)
        # During privacy hold, schedule must defer rather than miss.
        state._privacy_session_id = "chk-hold"
        try:
            mgr._fire(sched, due + timedelta(seconds=5), state.safety_epoch)
        finally:
            state._privacy_session_id = None
        stored = next(s for s in db.list_program_schedules() if s["schedule_id"] == sched["schedule_id"])
        assert stored["last_status"] is None
        assert GRACE_SEC >= 60
    finally:
        db.close()


@pytest.mark.unit
def test_map_workspace_upgrades_degraded_live_cache(tmp_path: Path):
    db = Database(tmp_path / "map.db")
    db.open()
    try:
        live = tmp_path / "live"
        mdir = live / "101"
        mdir.mkdir(parents=True)
        from PIL import Image
        img = Image.new("RGB", (40, 40), (224, 229, 241))
        img.save(mdir / "occupancy_map.png")
        (mdir / "occupancy_map.yaml").write_text(
            "resolution: 0.05\norigin: [-1.0, 1.0, 0.0]\nfree_space: [241, 229, 224]\nobstacle: [189, 166, 157]\n",
            encoding="utf-8",
        )
        ws = MapWorkspaceService(db=db, simulation=False, live_root=live, backup_root=tmp_path / "bak")
        calls = [0]

        def fake_meta(mid):
            calls[0] += 1
            if calls[0] == 1:
                return "", ""
            return "Lobby", '[{"topo_msg":{"navi_points":[],"regions":[]}}]'

        ws._fetch_live_map_metadata = fake_meta
        first = ws._ensure_map("101")
        assert not first.raw_topo_meta.get("topology")
        second = ws._ensure_map("101")
        assert second.raw_topo_meta.get("topology")
    finally:
        db.close()
