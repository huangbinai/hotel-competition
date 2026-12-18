"""Offline tests for M3: C backend auth/dashboard/SSE/WS, Challenge 2/3, and P2 runner."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import httpx
import pytest
import websockets

from hub.config import now_shanghai
from hub.event_bus import make_event
from hub.mutex_lock import TaskPriority
from modules.module_a_nav.mock_robot import MockRobotClient


async def _wait_until(predicate, *, timeout: float = 5.0, interval: float = 0.02) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("Condition timed out")


async def _login_headers(client: httpx.AsyncClient, username: str = "manager", password: str = "test-manager-password") -> dict[str, str]:
    resp = await client.post("/api/auth/login", json={"username": username, "password": password})
    assert resp.status_code == 200
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _sample_program(
    program_id: str = "prog_wedding_01",
    *,
    schedule: dict | None = None,
    with_dance: bool = True,
) -> dict:
    items = [
        {
            "item_id": "it_1",
            "order": 0,
            "offset_sec": 0.0,
            "duration_sec": 0.6,
            "type": "speech",
            "label": "开场主持",
            "params": {"text": "欢迎各位来宾莅临嘉兴南湖雷迪森酒店！", "lang": "zh", "speed": 1.0},
        },
        {
            "item_id": "it_2",
            "order": 1,
            "offset_sec": 0.6,
            "duration_sec": 0.5,
            "type": "expression",
            "label": "开心表情",
            "params": {"expression_id": "happy"},
        },
        {
            "item_id": "it_3",
            "order": 2,
            "offset_sec": 1.1,
            "duration_sec": 0.5,
            "type": "gesture",
            "label": "比心礼仪",
            "params": {"action_id": "hand_heart"},
        },
    ]
    if with_dance:
        items.append(
            {
                "item_id": "it_4",
                "order": 3,
                "offset_sec": 1.6,
                "duration_sec": 1.0,
                "type": "dance",
                "label": "迎宾舞",
                "params": {"dance_id": "wedding_celebration_01", "require_clearance_2m": True},
            }
        )
    items.append(
        {
            "item_id": "it_5",
            "order": 4,
            "offset_sec": 2.6 if with_dance else 1.6,
            "duration_sec": 0.8,
            "type": "countdown_photo",
            "label": "合影倒计时",
            "params": {"countdown_sec": 3, "prompt_text": "3-2-1 看镜头合影！", "pose_action_id": "photo_pose"},
        }
    )
    return {
        "program_id": program_id,
        "name": "婚宴迎宾主持节目",
        "theme": "wedding",
        "description": "大堂婚宴欢迎仪式",
        "mutex_policy": {
            "lock_robot": True,
            "pause_proactive_dialogue": True,
            "pause_pms_claim": True,
        },
        "schedule": schedule or {"mode": "manual", "cron": None, "run_at": None, "enabled": True},
        "items": items,
    }


@pytest.mark.asyncio
async def test_auth_dashboard_aggregation_alerts_ws_and_sse(live_hub_factory, fake_b, fake_d) -> None:
    fake_b_app, _ = fake_b
    fake_d_app, _ = fake_d
    b_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_b_app), base_url="http://fake-b")
    d_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_d_app), base_url="http://fake-d")

    app, http_url, _, _ = await live_hub_factory(
        pms_http_client=b_client,
        dialogue_http_client=d_client,
    )
    try:
        await app.state.pms_bridge.sync_summary_once()

        async with httpx.AsyncClient(base_url=http_url) as client:
            # 1. Auth protects write endpoints
            bad_login = await client.post(
                "/api/auth/login",
                json={"username": "manager", "password": "wrong-password"},
            )
            assert bad_login.status_code == 401

            unauth_write = await client.post("/api/checkin/sessions", json={"lang": "zh"})
            assert unauth_write.status_code == 401

            headers = await _login_headers(client)
            me = await client.get("/api/auth/me", headers=headers)
            assert me.status_code == 200 and me.json()["username"] == "manager"

            # 2. Ingest D metrics & nav event, then verify dashboard aggregation
            for idx, (lang, cat, ms, ota) in enumerate(
                [
                    ("zh", "大堂带路", 320.0, True),
                    ("en", "餐饮时间", 480.0, False),
                    ("ja", "大堂带路", 400.0, True),
                ]
            ):
                r = await client.post(
                    "/api/hub/events/dialogue",
                    json={
                        "event_id": f"evt_dlg_{idx}",
                        "session_id": f"s_{idx}",
                        "lang": lang,
                        "route": "rag_llm",
                        "demand_category": cat,
                        "wakeup_to_first_audio_ms": ms,
                        "total_elapsed_ms": ms + 50,
                        "ota_triggered": ota,
                        "resolved": True,
                    },
                )
                assert r.status_code == 200

            await app.state.event_bus.publish(
                make_event(
                    "nav_task_event",
                    "module_a",
                    {"poi_id": "self_checkin", "poi_name": "自助入住机", "nav_status": "ARRIVED"},
                    task_id="nav_1",
                    status="succeeded",
                )
            )
            await app.state.event_bus.publish(
                make_event(
                    "nav_task_event",
                    "module_a",
                    {"poi_id": "restroom", "poi_name": "洗手间", "nav_status": "FAILED"},
                    task_id="nav_2",
                    status="failed",
                )
            )

            summary_resp = await client.get("/api/dashboard/summary")
            assert summary_resp.status_code == 200
            summary = summary_resp.json()
            assert summary["kpis"]["avg_response_ms"] == 400.0
            assert summary["kpis"]["nav_success_rate"] == 50.0
            assert summary["kpis"]["ota_triggered_count"] == 2
            assert summary["top_demands"][0]["category"] == "大堂带路"
            assert summary["dialogue_stats"]["by_lang"]["en"] == 1
            assert summary["pms_summary"]["occupancy"]["occupied"] == 12
            assert summary["pms_summary"]["replenishment_alerts"][0]["item"] == "water"

            # 3. Alert insert + acknowledgement
            app.state.db.insert_alert(
                {
                    "alert_id": "alt_test_01",
                    "source_module": "hub",
                    "category": "front_desk_assist",
                    "code": "card_empty",
                    "severity": "urgent",
                    "location_poi": "self_checkin",
                    "message": "房卡机缺卡",
                }
            )
            ack_resp = await client.post("/api/alerts/alt_test_01/ack", headers=headers)
            assert ack_resp.status_code == 200 and ack_resp.json()["alert"]["acknowledged"] is True

            # 4. /ws/dashboard receives snapshot + live event
            ws_dash_url = http_url.replace("http://", "ws://") + "/ws/dashboard"
            async with websockets.connect(ws_dash_url) as ws:
                snap = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                assert snap["type"] == "dashboard.snapshot"
                await app.state.event_bus.publish(
                    make_event(
                        "nav_task_event",
                        "module_a",
                        {"poi_id": "front_desk", "poi_name": "前台", "nav_status": "STARTED"},
                    )
                )
                pushed = json.loads(await asyncio.wait_for(ws.recv(), timeout=3.0))
                assert pushed["type"] == "hub.event"
                assert pushed["event"]["payload"]["poi_id"] == "front_desk"

            # 5. /api/screen/stream SSE receives initial state + OTA webhook update
            received_sse: list[dict] = []
            async with client.stream("GET", "/api/screen/stream") as stream:
                lines_iter = stream.aiter_lines()
                # Read initial state
                async for line in lines_iter:
                    if line.startswith("data: "):
                        received_sse.append(json.loads(line[6:]))
                        break
                # Push OTA webhook from D
                ota_resp = await client.post(
                    "/api/hub/events/ota-screen",
                    json={"event": "ui_screen_action", "action": "SHOW_OTA_QR", "lang": "en", "duration_sec": 30},
                )
                assert ota_resp.status_code == 200
                async for line in lines_iter:
                    if line.startswith("data: "):
                        received_sse.append(json.loads(line[6:]))
                        break

            assert len(received_sse) == 2
            assert received_sse[1]["action"] == "SHOW_OTA_QR"
            assert received_sse[1]["lang"] == "en"
    finally:
        await b_client.aclose()
        await d_client.aclose()


@pytest.mark.asyncio
async def test_challenge2_checkin_fsm_escalation_and_done_ota(live_hub_factory, fake_d) -> None:
    fake_d_app, d_state = fake_d
    d_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_d_app), base_url="http://fake-d")
    app, http_url, ws_url, cfg = await live_hub_factory(
        heartbeat_interval_sec=0.1,
        dialogue_http_client=d_client,
    )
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

        async with httpx.AsyncClient(base_url=http_url) as client:
            headers = await _login_headers(client)

            # Case A: 2 consecutive ERR_RETRY auto-escalates to ERR_ESCALATE_HUMAN + front_desk_assist alert
            s1 = await client.post(
                "/api/checkin/sessions",
                headers=headers,
                json={"session_id": "chk_retry_case", "lang": "zh"},
            )
            assert s1.status_code == 200
            await client.post(
                "/api/checkin/sessions/chk_retry_case/transition",
                headers=headers,
                json={"target_state": "WAIT_ID"},
            )
            r1 = await client.post(
                "/api/checkin/sessions/chk_retry_case/transition",
                headers=headers,
                json={"target_state": "ERR_RETRY"},
            )
            assert r1.json()["session"]["current_state"] == "ERR_RETRY"
            assert r1.json()["session"]["retry_count"] == 1

            await client.post(
                "/api/checkin/sessions/chk_retry_case/transition",
                headers=headers,
                json={"target_state": "WAIT_ID"},
            )
            r2 = await client.post(
                "/api/checkin/sessions/chk_retry_case/transition",
                headers=headers,
                json={"target_state": "ERR_RETRY"},
            )
            sess2 = r2.json()["session"]
            assert sess2["current_state"] == "ERR_ESCALATE_HUMAN"
            assert sess2["escalated"] is True
            assert app.state.mutex_lock.is_idle is True

            alerts = (await client.get("/api/alerts?unacknowledged_only=true")).json()["items"]
            assert any(a["code"] == "checkin_retry_exceeded" and a["severity"] == "urgent" for a in alerts)

            # Case B: Happy path -> DONE triggers Fake D checkin_done + /screen SHOW_OTA_QR + gestures
            await client.post(
                "/api/checkin/sessions",
                headers=headers,
                json={"session_id": "chk_happy", "lang": "en"},
            )
            for st in ("WAIT_ID", "WAIT_FACE", "ISSUE_CARD", "DONE"):
                tr = await client.post(
                    "/api/checkin/sessions/chk_happy/transition",
                    headers=headers,
                    json={"target_state": st},
                )
                assert tr.status_code == 200

            happy_sess = tr.json()["session"]
            assert happy_sess["current_state"] == "DONE"
            assert happy_sess["ota_triggered"] is True
            assert app.state.mutex_lock.is_idle is True
            assert any(c["event"] == "checkin_done" and c["lang"] == "en" for c in d_state.service_completed_calls)
            assert app.state.screen_state["action"] == "SHOW_OTA_QR"
            await _wait_until(
                lambda: any(c["type"] == "cmd.checkin_gesture" for c in robot.executed_commands)
            )
    finally:
        await robot.stop()
        await d_client.aclose()


@pytest.mark.asyncio
async def test_challenge3_whitelist_crud_sync_and_robot_blocking(live_hub_factory) -> None:
    app, http_url, ws_url, cfg = await live_hub_factory(heartbeat_interval_sec=0.1)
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

        async with httpx.AsyncClient(base_url=http_url) as client:
            headers = await _login_headers(client)
            resp = await client.put(
                "/api/whitelist/floors",
                headers=headers,
                json={"guest_floors": [1, 2, 12], "staff_floors": [1, 2, 12, 18], "auto_sync": True},
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["synced"] is True
            assert body["whitelist"]["synced_to_robot"] is True
            assert robot.guest_floors == [1, 2, 12]
            assert robot.staff_floors == [1, 2, 12, 18]

            phases = await robot.simulate_elevator_escort(15, role="guest", task_id="elv_block_15")
            assert phases == ["WHITELIST_BLOCKED"]
            await _wait_until(
                lambda: len(app.state.whitelist_sync.list_elevator_events()) >= 1
            )
            wl_get = (await client.get("/api/whitelist/floors")).json()
            assert wl_get["elevator_events"][0]["payload"]["phase"] == "WHITELIST_BLOCKED"
    finally:
        await robot.stop()


@pytest.mark.asyncio
async def test_p2_program_clearance_gate_mutex_estop_and_scheduler(live_hub_factory, fake_b, fake_d) -> None:
    fake_b_app, b_state = fake_b
    fake_d_app, d_state = fake_d

    b_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_b_app), base_url="http://fake-b")
    d_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_d_app), base_url="http://fake-d")

    app, http_url, ws_url, cfg = await live_hub_factory(
        heartbeat_interval_sec=0.1,
        pms_http_client=b_client,
        dialogue_http_client=d_client,
        scheduler_poll_sec=0.1,
    )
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

        async with httpx.AsyncClient(base_url=http_url) as client:
            headers = await _login_headers(client)

            # 1. Invalid schema rejected (422)
            bad_prog = await client.post("/api/programs", headers=headers, json={"program_id": "bad"})
            assert bad_prog.status_code == 422

            # 2. Save valid wedding program
            prog = _sample_program("prog_wedding_01")
            create_resp = await client.post("/api/programs", headers=headers, json=prog)
            assert create_resp.status_code == 200

            # 3. Obstacle < 2.0m blocks dance execution and reports CLEARANCE_BLOCKED
            robot.set_obstacle_distance(1.2)
            start_blocked = await client.post(
                "/api/programs/prog_wedding_01/start",
                headers=headers,
                json={"trigger_source": "manual", "time_scale": 0.1},
            )
            assert start_blocked.status_code == 200
            run_id_1 = start_blocked.json()["run"]["run_id"]
            run1 = await app.state.program_runner.wait_for_run(run_id_1, timeout=5.0)
            assert run1 is not None
            assert run1["status"] == "CLEARANCE_BLOCKED"
            assert run1["clearance_ok"] is False
            assert not any(c["type"] == "cmd.play_dance" for c in robot.executed_commands)
            assert d_state.proactive_muted is False
            assert app.state.mutex_lock.is_idle is True

            # 4. Obstacle >= 2.0m passes clearance, pauses B claim & D proactive greeting, runs countdown
            robot.set_obstacle_distance(2.8)
            start_ok = await client.post(
                "/api/programs/prog_wedding_01/start",
                headers=headers,
                json={"trigger_source": "manual", "time_scale": 0.15},
            )
            assert start_ok.status_code == 200
            run_id_2 = start_ok.json()["run"]["run_id"]

            await _wait_until(lambda: app.state.program_runner.is_running and d_state.proactive_muted is True)
            assert app.state.mutex_lock.can_claim_pms_task() is False
            b_state.add_task(task_id="task_pms_during_show", kind="vip_welcome")
            claims_before = b_state.claim_calls
            # Confirm BPmsBridge skips claim during performance
            assert await app.state.pms_bridge.claim_once() is None
            assert b_state.claim_calls == claims_before

            run2 = await app.state.program_runner.wait_for_run(run_id_2, timeout=6.0)
            assert run2 is not None and run2["status"] == "COMPLETED"
            assert run2["clearance_ok"] is True
            assert d_state.proactive_muted is False
            assert any(c["type"] == "cmd.play_dance" for c in robot.executed_commands)

            screen_events = app.state.db.list_events(event_type="ui_screen_action", limit=30)
            assert any(e["payload"].get("action") == "SHOW_COUNTDOWN" for e in screen_events)

            # 5. Emergency stop interrupts active program and sends cmd.estop to A
            start_stop = await client.post(
                "/api/programs/prog_wedding_01/start",
                headers=headers,
                json={"trigger_source": "manual", "time_scale": 1.0},
            )
            run_id_3 = start_stop.json()["run"]["run_id"]
            await _wait_until(lambda: app.state.program_runner.is_running)

            stop_resp = await client.post("/api/programs/stop", headers=headers, json={"reason": "manager_estop"})
            assert stop_resp.status_code == 200 and stop_resp.json()["stopped"] is True
            run3 = await app.state.program_runner.wait_for_run(run_id_3, timeout=4.0)
            assert run3 is not None and run3["status"] == "STOPPED"
            assert any(c["type"] == "cmd.estop" for c in robot.executed_commands)
            assert d_state.proactive_muted is False

            # Robot entered ESTOP so Hub holds P0 lock until ESTOP is cleared
            await _wait_until(
                lambda: (
                    app.state.mutex_lock.current_lease() is not None
                    and app.state.mutex_lock.current_lease().priority == TaskPriority.ESTOP_FAULT
                )
            )
            await robot.set_estop(False)
            await _wait_until(lambda: app.state.mutex_lock.is_idle)

            # 6. Scheduled program auto-triggers by run_at
            due_iso = (now_shanghai() - timedelta(seconds=2)).isoformat(timespec="seconds")
            sched_prog = _sample_program(
                "prog_sched_01",
                schedule={"mode": "scheduled", "cron": None, "run_at": due_iso, "enabled": True},
                with_dance=False,
            )
            await client.post("/api/programs", headers=headers, json=sched_prog)
            await _wait_until(
                lambda: any(
                    r["program_id"] == "prog_sched_01" and r["trigger_source"] == "scheduled"
                    for r in app.state.program_runner.list_runs()
                ),
                timeout=4.0,
            )
            scheduled, = app.state.program_runner.list_runs(program_id="prog_sched_01")
            finished = await app.state.program_runner.wait_for_run(scheduled["run_id"])
            assert finished["status"] == "COMPLETED"
            assert not d_state.proactive_muted and app.state.mutex_lock.is_idle
    finally:
        await robot.stop()
        await b_client.aclose()
        await d_client.aclose()
