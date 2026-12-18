"""End-to-end offline tests for Hub RobotWSGateway and MockRobotClient."""

from __future__ import annotations

import asyncio

import httpx
import pytest
import websockets

from modules.module_a_nav.mock_robot import MockRobotClient


async def _wait_until(predicate, *, timeout: float = 4.0, interval: float = 0.02) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("Condition was not met before timeout")


@pytest.mark.asyncio
async def test_ws_auth_heartbeat_and_cmd_id_idempotency(live_hub_factory) -> None:
    app, http_url, ws_url, cfg = await live_hub_factory(heartbeat_interval_sec=0.1, heartbeat_timeout_sec=3.0)

    # 1. Unauthorized token must be rejected before handshake completes
    with pytest.raises(Exception):
        async with websockets.connect(
            f"{ws_url}?device_id={cfg.robot_device_id}",
            additional_headers={"Authorization": "Bearer wrong-token"},
        ):
            pass

    # 2. Query token fallback succeeds
    query_robot = MockRobotClient(
        ws_url=ws_url,
        device_id=cfg.robot_device_id,
        token=cfg.robot_device_token,
        auth_mode="query",
        heartbeat_interval_sec=0.1,
        auto_reconnect=False,
    )
    await query_robot.start()
    await query_robot.wait_until_connected(timeout=3.0)
    await _wait_until(lambda: query_robot.pongs_received >= 1)
    await query_robot.stop()

    # 3. Bearer Header auth + /api/health + cmd_id idempotency
    robot = MockRobotClient(
        ws_url=ws_url,
        device_id=cfg.robot_device_id,
        token=cfg.robot_device_token,
        auth_mode="header",
        heartbeat_interval_sec=0.1,
        step_delay_sec=0.02,
        auto_reconnect=False,
    )
    await robot.start()
    try:
        await robot.wait_until_connected(timeout=3.0)
        await _wait_until(lambda: robot.pongs_received >= 1 and app.state.robot_gateway.is_online)

        async with httpx.AsyncClient(base_url=http_url) as client:
            resp = await client.get("/api/health")
            assert resp.status_code == 200
            body = resp.json()
            assert body["status"] == "ok"
            assert body["db_ok"] is True
            assert body["robot"]["online"] is True

        gw = app.state.robot_gateway
        await _wait_until(lambda: app.state.whitelist_sync.get_whitelist()["synced_to_robot"])
        before_tts = gw.wire_commands_sent
        ack1 = await gw.play_tts("欢迎光临南湖雷迪森酒店", cmd_id="cmd_tts_dedup_1")
        ack2 = await gw.play_tts("欢迎光临南湖雷迪森酒店", cmd_id="cmd_tts_dedup_1")
        assert ack1["accepted"] is True and ack1["deduplicated"] is False
        assert ack2["accepted"] is True and ack2["deduplicated"] is True
        assert gw.wire_commands_sent == before_tts + 1
        assert len([c for c in robot.executed_commands if c["type"] == "cmd.play_tts"]) == 1
    finally:
        await robot.stop()


@pytest.mark.asyncio
async def test_nav_11_pois_clearance_2m_and_whitelist_enforcement(live_hub_factory) -> None:
    app, _, ws_url, cfg = await live_hub_factory(heartbeat_interval_sec=0.1, heartbeat_timeout_sec=3.0)
    robot = MockRobotClient(
        ws_url=ws_url,
        device_id=cfg.robot_device_id,
        token=cfg.robot_device_token,
        heartbeat_interval_sec=0.1,
        step_delay_sec=0.02,
        auto_reconnect=False,
    )
    await robot.start()
    try:
        await robot.wait_until_connected(timeout=3.0)
        await _wait_until(lambda: app.state.robot_gateway.is_online)
        gw = app.state.robot_gateway

        # Unknown POI rejected by gateway
        with pytest.raises(ValueError):
            await gw.goto_poi("nonexistent_poi")

        # Valid 11-POI navigation + return to origin
        nav_ack = await gw.goto_poi("self_checkin", task_id="nav_kiosk_01", auto_return_origin=True)
        assert nav_ack["accepted"] is True
        await _wait_until(
            lambda: any(
                e["payload"].get("nav_status") == "RETURNING_ORIGIN"
                for e in app.state.db.list_events(event_type="nav_task_event")
            )
        )

        # 2m clearance pass then block dance when obstacle < 2.0m
        robot.set_obstacle_distance(2.6)
        clr_ok = await gw.check_clearance_2m("prog_wedding_01")
        assert clr_ok["clearance_ok"] is True

        robot.set_obstacle_distance(1.4)
        clr_bad = await gw.check_clearance_2m("prog_wedding_01")
        assert clr_bad["clearance_ok"] is False
        assert clr_bad["reason"] == "CLEARANCE_BLOCKED"

        dance_blocked = await gw.play_dance("wedding_celebration_01", program_id="prog_wedding_01")
        assert dance_blocked["accepted"] is False
        assert dance_blocked["reject_reason"] == "CLEARANCE_BLOCKED"

        # Floor whitelist sync + local hard block
        wl_ack = await gw.sync_floor_whitelist([1, 2, 12], [1, 2, 12, 18])
        assert wl_ack["accepted"] is True
        blocked_phases = await robot.simulate_elevator_escort(15, role="guest", task_id="elv_15")
        assert blocked_phases == ["WHITELIST_BLOCKED"]
        ok_phases = await robot.simulate_elevator_escort(18, role="staff", task_id="elv_18")
        assert "ARRIVED_FLOOR" in ok_phases

        await _wait_until(
            lambda: len(app.state.db.list_events(event_type="elevator_task_event")) >= 2
        )
    finally:
        await robot.stop()


@pytest.mark.asyncio
async def test_5s_heartbeat_timeout_watchdogs_on_hub_and_mock_a(live_hub_factory) -> None:
    # Part A: Hub watchdog triggers critical alert and closes stale robot connection
    app, _, ws_url, cfg = await live_hub_factory(heartbeat_interval_sec=0.05, heartbeat_timeout_sec=0.35)
    robot = MockRobotClient(
        ws_url=ws_url,
        device_id=cfg.robot_device_id,
        token=cfg.robot_device_token,
        heartbeat_interval_sec=0.05,
        heartbeat_timeout_sec=0.35,
        step_delay_sec=0.02,
        auto_reconnect=False,
    )
    await robot.start()
    try:
        await robot.wait_until_connected(timeout=3.0)
        await _wait_until(lambda: app.state.robot_gateway.is_online)

        robot.send_heartbeats = False
        await _wait_until(
            lambda: (not app.state.robot_gateway.is_online)
            and any(a["code"] == "HEARTBEAT_TIMEOUT" for a in app.state.db.list_alerts())
        )
    finally:
        await robot.stop()

    # Part B: Mock A local watchdog aborts dance when hub.pong stops, but never aborts RECHARGING
    app2, _, ws_url2, cfg2 = await live_hub_factory(heartbeat_interval_sec=0.05, heartbeat_timeout_sec=5.0)
    robot2 = MockRobotClient(
        ws_url=ws_url2,
        device_id=cfg2.robot_device_id,
        token=cfg2.robot_device_token,
        heartbeat_interval_sec=0.05,
        heartbeat_timeout_sec=0.30,
        step_delay_sec=0.02,
        auto_reconnect=False,
    )
    await robot2.start()
    try:
        await robot2.wait_until_connected(timeout=3.0)
        await _wait_until(lambda: app2.state.robot_gateway.is_online)
        gw2 = app2.state.robot_gateway

        robot2.set_obstacle_distance(3.0)
        dance_ack = await gw2.send_command(
            "cmd.play_dance",
            {
                "program_id": "prog_wd_01",
                "item_index": 0,
                "dance_id": "welcome_dance_01",
                "require_clearance_2m": True,
                "duration_sec": 3.0,
            },
        )
        assert dance_ack["accepted"] is True
        await _wait_until(lambda: robot2.active_mode == "PROGRAM_PERFORMING")

        # Simulate Hub pong loss while socket remains open -> Mock A must abort dance locally
        robot2.accept_pongs = False
        await _wait_until(lambda: robot2.watchdog_aborts >= 1 and robot2.active_mode == "IDLE")
        await _wait_until(lambda: any(
            e["payload"].get("action_status") == "ABORTED"
            and e["payload"]["cmd_id"] == dance_ack["cmd_id"]
            and e["payload"]["error"] == "HUB_DISCONNECTED"
            for e in app2.state.db.list_events(event_type="program_execution_event")
        ))

        # Verify local RECHARGING is preserved across disconnect/timeout
        robot2.accept_pongs = True
        await robot2.set_battery(12.0)
        assert robot2.active_mode == "RECHARGING"
        await robot2.stop()
        assert robot2.active_mode == "RECHARGING"
    finally:
        await robot2.stop()
