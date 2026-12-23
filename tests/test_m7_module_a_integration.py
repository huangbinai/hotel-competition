"""M7 offline integration tests for merged Module A (nanhu_nav) vs Hub & contracts."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from contextlib import suppress
from pathlib import Path

import httpx
import pytest

from hub.a_ws_gateway import RobotOfflineError
from hub.config import CONTRACTS_DIR, HubConfig, now_iso_ms
from modules.module_c_dashboard.backend.auth import create_access_token

NANHU_NAV_ROOT = Path(__file__).resolve().parent.parent / "modules" / "module_a_nav" / "nanhu_nav"
if str(NANHU_NAV_ROOT) not in sys.path:
    sys.path.insert(0, str(NANHU_NAV_ROOT))

from nanhu.navigation import model as nanhu_model  # noqa: E402
from nanhu.navigation.hub import Controller, Observer, Simulation  # noqa: E402
from nanhu.navigation.hub.client import backoff, endpoint, session  # noqa: E402
from nanhu.navigation.hub.protocol import TARGETS as NANHU_TARGETS, envelope  # noqa: E402


async def _wait_until(predicate, *, timeout: float = 5.0, interval: float = 0.02) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("Condition was not met before timeout")


def _build_bound_demo_doc() -> dict:
    """Create a validated demo map document with POI bindings for Simulation."""
    doc = nanhu_model.example()
    doc["poi"] = {
        "map_key": nanhu_model.fingerprint(doc),
        "bindings": {
            "welcome_origin": "r:1",
            "front_desk": "r:2",
            "self_checkin": "r:3",
            "elevator": "r:4",
            "luggage": "r:5",
            "restaurant": "r:6",
            "meeting_stairs": "r:7",
            "restroom": "r:8",
            "charging_station": "r:9",
        },
    }
    return nanhu_model.validate(doc)


def _auth_header(cfg: HubConfig) -> dict[str, str]:
    token, _ = create_access_token(cfg.admin_username, cfg)
    return {"Authorization": f"Bearer {token}"}


def test_poi_catalog_and_hdu_sha256_integrity() -> None:
    contract_pois = json.loads((CONTRACTS_DIR / "poi_catalog.json").read_text(encoding="utf-8"))
    module_a_pois = json.loads(
        (NANHU_NAV_ROOT / "nanhu" / "navigation" / "poi_catalog.json").read_text(encoding="utf-8")
    )
    assert module_a_pois == contract_pois
    assert len(module_a_pois["pois"]) == 11

    checkin_spec = json.loads((CONTRACTS_DIR / "checkin_fsm.schema.json").read_text(encoding="utf-8"))
    expected_targets = {state["a_gesture"] for state in checkin_spec["states"].values()}
    assert expected_targets <= set(NANHU_TARGETS)

    for sums_file in (NANHU_NAV_ROOT / "hdu").glob("*/SHA256SUMS"):
        base = sums_file.parent
        for line in sums_file.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            expected_hash, rel_name = line.split("  ", 1)
            actual_hash = hashlib.sha256((base / rel_name).read_bytes()).hexdigest()
            assert actual_hash == expected_hash, f"Hash mismatch for {base.name}/{rel_name}"


def test_client_endpoint_validation_and_backoff() -> None:
    assert (
        endpoint("ws://127.0.0.1:8080", "a3u-nanhu-01", simulation=True)
        == "ws://127.0.0.1:8080/ws/robot?device_id=a3u-nanhu-01"
    )
    assert (
        endpoint("wss://hotel.example.com", "a3u-nanhu-01", simulation=False)
        == "wss://hotel.example.com/ws/robot?device_id=a3u-nanhu-01"
    )
    with pytest.raises(ValueError):
        endpoint("ws://192.168.1.50:8080", "a3u-nanhu-01", simulation=False)
    assert [backoff(i) for i in range(6)] == [1, 2, 4, 8, 10, 10]


@pytest.mark.asyncio
async def test_real_nanhu_simulation_interoperates_with_live_hub(
    live_hub_factory,
    tmp_path: Path,
) -> None:
    app, http_url, ws_url, cfg = await live_hub_factory(
        heartbeat_interval_sec=0.2,
        heartbeat_timeout_sec=5.0,
    )
    base_url = http_url.replace("http://", "ws://", 1)

    clearance_reading = [1.5]
    sim_clock = [100.0]
    doc = _build_bound_demo_doc()
    backend = Simulation(doc, clock=lambda: sim_clock[0], measure=lambda: clearance_reading[0])
    ctrl = Controller(cfg.robot_device_id, tmp_path / "sim_hub.sqlite", backend, clock=lambda: sim_clock[0])

    async def _tick_loop() -> None:
        while True:
            ctrl.tick()
            sim_clock[0] += 0.06
            await asyncio.sleep(0.02)

    session_task = asyncio.create_task(session(ctrl, base_url, cfg.robot_device_token))
    tick_task = asyncio.create_task(_tick_loop())
    try:
        await _wait_until(lambda: app.state.robot_gateway.is_online and ctrl.server_time is not None)

        async with httpx.AsyncClient(base_url=http_url) as client:
            summary_resp = await client.get("/api/dashboard/summary", headers=_auth_header(cfg))
            assert summary_resp.status_code == 200
            robot_state = summary_resp.json()["robot"]
            assert robot_state["online"] is True
            assert robot_state["battery_pct"] == 86.0
            assert robot_state["pose"]["floor"] == "1F"

        gw = app.state.robot_gateway

        # 1. cmd.goto_poi with spoken_intro=None -> ACCEPTED + ARRIVED + RETURNING_ORIGIN
        nav_ack = await gw.goto_poi(
            "self_checkin",
            task_id="nav_m7_01",
            auto_return_origin=True,
            spoken_intro=None,
        )
        assert nav_ack["accepted"] is True
        await _wait_until(
            lambda: any(
                e["payload"].get("nav_status") == "RETURNING_ORIGIN"
                for e in app.state.db.list_events(event_type="nav_task_event")
            )
            and ctrl.nav is None
        )

        # 2. 2m clearance block then allow
        clr_bad = await gw.check_clearance_2m("prog_m7_01")
        assert clr_bad["clearance_ok"] is False
        assert clr_bad["min_obstacle_m"] == 1.5
        assert clr_bad["reason"] == "CLEARANCE_BLOCKED"

        clearance_reading[0] = 2.4
        clr_ok = await gw.check_clearance_2m("prog_m7_01")
        assert clr_ok["clearance_ok"] is True
        assert clr_ok["min_obstacle_m"] == 2.4

        dance_ack = await gw.play_dance("welcome_dance_01", program_id="prog_m7_01", item_index=0)
        assert dance_ack["accepted"] is True
        await _wait_until(lambda: ctrl.action is None, timeout=12.0)

        # 3. Challenge 2 checkin_gesture across all 8 schema states
        for state_name, target_name in [
            ("ARRIVED", "kiosk_screen"),
            ("WAIT_ID", "id_reader"),
            ("WAIT_FACE", "camera"),
            ("PAY_NOTICE", "step_back_privacy"),
            ("ISSUE_CARD", "card_slot"),
            ("DONE", "wave_hands"),
            ("ERR_RETRY", "apology"),
            ("ERR_POLICY_BLOCK", "point_front_desk"),
        ]:
            ack = await gw.send_checkin_gesture("sess_m7_chk", state_name, target_name)
            assert ack["accepted"] is True, f"Rejected gesture target {target_name}"
            await _wait_until(lambda: ctrl.action is None)

        # 4. Challenge 3 floor whitelist sync + local WHITELIST_BLOCKED enforcement
        wl_ack = await gw.sync_floor_whitelist([1, 2, 12], [1, 2, 12, 18], updated_at=now_iso_ms())
        assert wl_ack["accepted"] is True
        assert ctrl.elevator("elv_m7_bad", "guest", 18, "CALLING_ELEVATOR") is False
        assert ctrl.elevator("elv_m7_ok", "guest", 12, "CALLING_ELEVATOR") is True
        await _wait_until(
            lambda: any(
                e["payload"].get("phase") == "WHITELIST_BLOCKED"
                for e in app.state.db.list_events(event_type="elevator_task_event")
            )
        )

        # 5. msg_id deduplication for replayed outbox frames
        before_count = len(app.state.db.list_events(event_type="elevator_task_event", limit=100))
        dup_frame = envelope(
            cfg.robot_device_id,
            "elevator.status",
            {
                "task_id": "elv_dup_test",
                "target_floor": 12,
                "role": "guest",
                "phase": "ARRIVED_FLOOR",
                "detail": "ok",
            },
        )
        await gw._handle_incoming_frame(dup_frame)
        await gw._handle_incoming_frame(dup_frame)
        after_count = len(app.state.db.list_events(event_type="elevator_task_event", limit=100))
        assert after_count == before_count + 1

        # 6. cmd.estop triggers latched estop & P0 lock
        estop_ack = await gw.send_estop(reason="m7_test_estop")
        assert estop_ack["accepted"] is True
        assert ctrl.journal.stopped() is True
        await _wait_until(lambda: app.state.robot_gateway.state.estop is True)
    finally:
        for task in (tick_task, session_task):
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
        ctrl.__exit__(None, None, None)


@pytest.mark.asyncio
async def test_real_nanhu_observer_nullable_telemetry_with_live_hub(
    live_hub_factory,
    tmp_path: Path,
) -> None:
    app, http_url, _, cfg = await live_hub_factory(
        heartbeat_interval_sec=0.2,
        heartbeat_timeout_sec=5.0,
    )
    doc = _build_bound_demo_doc()
    live_map_key = nanhu_model.fingerprint(doc)

    # Emulate exact live V3.3.23 --map-tf payload structure observed on HDU
    def _mock_field_report() -> dict:
        return {
            "version": 2,
            "scope": "map-tf",
            "demo": False,
            "motion_authorized": False,
            "map_id": doc["map"]["id"],
            "map_key": live_map_key,
            "generation": 1,
            "position": {"x": -4.13, "y": -0.35, "yaw": -70.98},
            "can_record": False,
            "action": None,
            "batteries": [None, None],
            "estop": None,
            "ages": {"bms": None, "emergency": None, "action": None, "map": 120, "position": 18},
            "missing": [],
            "blockers": ["scope.map_edit"],
        }

    observer = Observer(doc, _mock_field_report)
    ctrl = Controller(cfg.robot_device_id, tmp_path / "observe_hub.sqlite", observer)
    base_url = http_url.replace("http://", "ws://", 1)
    session_task = asyncio.create_task(session(ctrl, base_url, cfg.robot_device_token))
    try:
        await _wait_until(
            lambda: app.state.robot_gateway.is_online
            and ctrl.server_time is not None
            and app.state.robot_gateway.state.last_heartbeat_at is not None
        )

        async with httpx.AsyncClient(base_url=http_url) as client:
            resp = await client.get("/api/dashboard/summary", headers=_auth_header(cfg))
            assert resp.status_code == 200
            data = resp.json()
            assert data["robot"]["online"] is True
            assert data["robot"]["battery_pct"] is None
            assert data["robot"]["estop"] is None
            assert data["robot"]["pose"]["x"] == pytest.approx(-4.13, abs=1e-3)
            assert any(a["code"] == "ROBOT_OBSERVE_ONLY" and a["severity"] == "warn" for a in data["recent_alerts"])

        gw = app.state.robot_gateway
        wl_ack = await gw.sync_floor_whitelist([1, 2], [1, 2, 18], updated_at=now_iso_ms())
        assert wl_ack["accepted"] is True

        sent = gw.wire_commands_sent
        with pytest.raises(RobotOfflineError, match="robot_protected"):
            await gw.goto_poi("front_desk", task_id="obs_reject_01")
        assert gw.wire_commands_sent == sent
        # Check the independent local guard with the same synthetic frame, without sending on WS.
        nav_ack = ctrl.receive(envelope(cfg.robot_device_id, "cmd.goto_poi", {
            "cmd_id": "observer_guard", "task_id": "obs_reject_01", "poi_id": "front_desk",
            "auto_return_origin": True, "spoken_intro": "",
        }))["payload"]
        assert nav_ack["accepted"] is False
        assert nav_ack["reject_reason"] == "OBSERVE_ONLY"
    finally:
        session_task.cancel()
        with suppress(asyncio.CancelledError):
            await session_task
        ctrl.__exit__(None, None, None)


def test_nanhu_controller_5s_watchdog_aborts_remote_dance(tmp_path: Path) -> None:
    sim_clock = [50.0]
    doc = _build_bound_demo_doc()
    backend = Simulation(doc, clock=lambda: sim_clock[0], measure=lambda: 3.0)
    ctrl = Controller("a3u-nanhu-01", tmp_path / "watchdog.sqlite", backend, clock=lambda: sim_clock[0])
    try:
        ctrl.connected()
        ack = ctrl.receive(
            {
                "msg_id": "cmd_dance_wd_01",
                "type": "cmd.play_dance",
                "device_id": "a3u-nanhu-01",
                "timestamp": "2026-12-16T12:00:00+08:00",
                "payload": {
                    "cmd_id": "cmd_dance_wd_01",
                    "program_id": "prog_wd_01",
                    "item_index": 0,
                    "dance_id": "welcome_dance_01",
                    "require_clearance_2m": True,
                },
            }
        )
        assert ack is not None and ack["payload"]["accepted"] is True
        assert ctrl.action is not None
        assert backend.safe_pose is False

        sim_clock[0] += 5.1
        assert ctrl.watchdog() is False
        assert ctrl.action is None
        assert backend.safe_pose is True

        queued = []
        while (evt := ctrl.pending()) is not None:
            queued.append(evt)
            ctrl.sent(evt)
        assert any(
            e["type"] == "action.progress"
            and e["payload"]["status"] == "ABORTED"
            and e["payload"]["error"] == "HUB_DISCONNECTED"
            for e in queued
        )
    finally:
        ctrl.__exit__(None, None, None)
