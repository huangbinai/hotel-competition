"""Exercise C's authenticated command routes without hardware or a live SDK."""

import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
import websockets

from hub.config import HubConfig, now_iso, now_shanghai
from hub.mutex_lock import TaskPriority
from modules.module_c_dashboard.backend.main import create_app


pytestmark = pytest.mark.asyncio
NAV = "/api/hub/events/nav-request"
ESTOP = "/api/robot/estop"
TOKEN = {"X-Hub-Token": "test-local-dialogue"}


@pytest_asyncio.fixture
async def stage(tmp_path, fake_b, fake_d):
    cfg = HubConfig(hub_db_path=tmp_path / "test.sqlite", hub_ingest_token=TOKEN["X-Hub-Token"],
                    admin_password="test-local-manager", jwt_secret="local-only-test-secret-" * 2)
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_b[0]), base_url="http://fake-b") as b,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_d[0]), base_url="http://fake-d") as d,
    ):
        app = create_app(cfg, start_background_tasks=False, pms_http_client=b, dialogue_http_client=d)
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client,
        ):
            gw = app.state.robot_gateway
            scene = SimpleNamespace(client=client, state=app.state, gw=gw, frames=[], accept=True,
                                    sent=asyncio.Event(), dialogue=fake_d[1])

            async def send_text(raw):
                frame = json.loads(raw)
                if frame["type"] == "hub.pong":
                    return
                scene.frames.append(frame)
                scene.sent.set()
                if scene.accept is not None:
                    gw._handle_cmd_ack({"cmd_id": frame["payload"]["cmd_id"], "accepted": scene.accept})

            gw._websocket = SimpleNamespace(send_text=send_text)
            gw.state.online = True
            gw.state.active_mode = "IDLE"
            login = await client.post("/api/auth/login", json={"username": "manager", "password": cfg.admin_password})
            scene.manager = {"Authorization": f"Bearer {login.json()['access_token']}"}
            yield scene


def guide(event_id="request-1", **payload):
    return {"event_id": event_id, "timestamp": now_iso(), "event_type": "nav_task_event",
            "source_module": "module_d", "payload": {"poi_id": "front_desk", "nav_status": "STARTED",
                                                      "dispatch_requested": True, **payload}}


async def test_dialogue_ingest_filters_raw_envelopes_and_never_substitutes_total(stage):
    data = {"user_text": "不应保存的对话", "assistant_text": "不应保存的回复", "total_elapsed_ms": 4000}
    for event in (data, {"event_type": "dialogue_turn_metrics", "payload": data}):
        r = await stage.client.post("/api/hub/events/dialogue", headers=TOKEN, json=event)
        assert r.status_code == 200
    summary = (await stage.client.get("/api/dashboard/summary")).json()
    assert summary["kpis"]["avg_response_ms"] is None
    assert summary["kpis"]["total_dialogue_turns"] == 2
    assert "不应保存" not in str(stage.state.db.list_events())
    for value in (True, -10, "450"):
        r = await stage.client.post("/api/hub/events/dialogue", headers=TOKEN,
                                    json={"wakeup_to_first_audio_ms": value})
        assert r.status_code == 422


async def test_legacy_ota_cannot_forward_free_text_to_screen(stage):
    data = {"action": "SHOW_OTA_QR", "lang": "ja", "trigger_source": "checkin_done",
            "title": "不应保存的姓名", "spoken_text": "不应保存的播报", "subtitle": "不应保存的原文"}
    for event in (data, {"event_type": "ui_screen_action", "payload": data}):
        r = await stage.client.post("/api/hub/events/ota-screen", json=event, headers=TOKEN)
        assert r.status_code == 200
        assert stage.state.screen_state["lang"] == "ja"
        assert stage.state.screen_state["trigger_source"] == "checkin_done"
        assert "不应保存" not in str([stage.state.screen_state, stage.state.db.list_events()])


async def test_dialogue_dispatch_requires_explicit_fresh_authorized_request(stage):
    assert (await stage.client.post(NAV, json=guide())).status_code == 401
    for body in (guide(poi_id="unknown"), guide(nav_status="ARRIVED"),
                 {**guide(), "source_module": "module_a"}, {**guide(), "event_id": ""}):
        assert (await stage.client.post(NAV, headers=TOKEN, json=body)).status_code == 422
    for event, reason in [
        (guide("question", dispatch_requested=False), "intent_only"),
        (guide("wrong-type", dispatch_requested="yes"), "intent_only"),
        (guide("ops", poi_id="charging_station"), "operator_only"),
        ({**guide("bad-clock"), "timestamp": "2026-01-01"}, "invalid_timestamp"),
        ({**guide("old"), "timestamp": (now_shanghai() - timedelta(minutes=2)).isoformat()}, "stale_request"),
    ]:
        response = (await stage.client.post(NAV, headers=TOKEN, json=event)).json()
        assert not response["dispatched"] and response["reason"] == reason
    stage.state.config.hub_ingest_token = ""
    response = (await stage.client.post(NAV, json=guide("disabled"))).json()
    assert not response["dispatched"] and response["reason"] == "dispatch_disabled"
    assert not stage.frames and stage.state.mutex_lock.is_idle


@pytest.mark.parametrize("poi_id,expected_intro", [
    ("restaurant", "餐厅在楼上，机器人无法乘梯，我先带您到一楼电梯口，请随我来。"),
    ("luggage", "行李寄存可在前台办理，请随我前往前台。"),
    ("ballroom", "请随我前往四季国际宴会厅"),
])
async def test_guide_describes_the_actual_lobby_endpoint_and_counts_confirmed_ack(stage, poi_id, expected_intro):
    response = await stage.client.post(NAV, headers=TOKEN, json=guide(poi_id=poi_id))
    assert response.json()["dispatched"]
    command, = stage.frames
    assert command["payload"]["spoken_intro"] == expected_intro
    summary = (await stage.client.get("/api/dashboard/summary")).json()
    assert summary["guide_stats"] == dict(requested=1, accepted=1, arrived=0, failed=0)


async def test_dedup_before_ack_and_cancel_waits_for_real_terminal(stage):
    stage.accept = None
    request = guide(spoken_intro="未审核播报")
    first = asyncio.create_task(stage.client.post(NAV, headers=TOKEN, json=request))
    await asyncio.wait_for(stage.sent.wait(), 2)
    duplicate = (await stage.client.post(NAV, headers=TOKEN, json=request)).json()
    assert duplicate["deduplicated"] and not duplicate["dispatched"]
    command, = stage.frames
    task_id = command["payload"]["task_id"]
    assert duplicate["task_id"] == task_id and "未审核" not in str(command)
    stage.gw._handle_cmd_ack({"cmd_id": command["payload"]["cmd_id"], "accepted": True})
    assert (await first).json()["dispatched"]
    mutex = stage.state.mutex_lock
    assert mutex.current_lease().priority == TaskPriority.NAV_GOTO
    stage.accept = False
    cancel = "/api/robot/cancel-nav"
    assert (await stage.client.post(cancel, headers=stage.manager)).status_code == 409
    stage.accept = True
    receipt = (await stage.client.post(cancel, headers=stage.manager)).json()
    assert not receipt["lock_released"] and not mutex.is_idle
    assert not any(e["payload"].get("nav_status") == "CANCELLED" for e in stage.state.db.list_events())
    await stage.gw._handle_nav_status({"status": "CANCELLED", "task_id": task_id, "poi_id": "front_desk"})
    assert mutex.is_idle


async def test_rejection_and_busy_do_not_steal_or_leak_a_lease(stage):
    mutex = stage.state.mutex_lock
    stage.accept = False
    result = (await stage.client.post(NAV, json=guide(), headers=TOKEN)).json()
    assert not result["dispatched"] and mutex.is_idle
    assert stage.state.db.list_events(event_type="nav_task_event")[0]["payload"]["nav_status"] == "FAILED"
    await mutex.acquire("reception", TaskPriority.PMS_RECEPTION, "module_b", "vip_welcome")
    busy = (await stage.client.post(NAV, json=guide("busy"), headers=TOKEN)).json()
    assert busy["reason"] == "robot_busy"
    assert (await stage.client.post("/api/robot/cancel-nav", headers=stage.manager)).status_code == 409
    assert mutex.current_lease().task_id == "reception" and len(stage.frames) == 1


@pytest.mark.parametrize("ack", [True, False, None])
async def test_single_estop_while_running_does_not_forge_telemetry(stage, ack):
    stage.state.head_screen.enabled = False
    runner = stage.state.program_runner
    runner.save_program({
        "program_id": "show", "name": "迎宾", "theme": "wedding", "schedule": {"mode": "manual"},
        "items": [{"item_id": "one", "order": 0, "offset_sec": 0, "duration_sec": 1,
                   "type": "gesture", "params": {"action_id": "wave_hands"}}],
    })
    run = await runner.start_program("show")
    await asyncio.wait_for(stage.sent.wait(), 2)
    assert stage.dialogue.proactive_muted
    stage.accept = ack
    response = await stage.client.post(ESTOP, json={"reason": "不外发的备注"}, headers=stage.manager)
    assert response.json()["program_stopped"] is True
    assert response.json()["robot_notified"] is (ack is True)
    assert [f["type"] for f in stage.frames] == ["cmd.play_action", "cmd.estop"]
    assert [v["muted"] for v in stage.dialogue.mute_history] == [True, False]
    assert stage.state.mutex_lock.current_lease().priority == TaskPriority.MANUAL_OVERRIDE
    result = await runner.wait_for_run(run["run_id"])
    assert result["status"] == "STOPPED"
    assert ("estop_unconfirmed" in result["error"]) is (ack is not True)
    event, = stage.state.db.list_events(event_type="robot_health_alert")
    assert event["payload"]["estop"] is False and event["payload"]["active_mode"] == "IDLE"
    assert "不外发" not in str([stage.frames, event, stage.state.db.list_alerts()])
    assert all(rec.future is None for rec in stage.gw._cmd_records.values())


async def test_offline_estop_can_retry_and_only_local_reset_clears_lock(stage):
    stage.gw.state.online = False
    first = await stage.client.post(ESTOP, headers=stage.manager)
    assert not first.json()["robot_notified"] and not stage.frames
    stage.gw.state.online = True
    stage.accept = None
    retry = asyncio.create_task(stage.client.post(ESTOP, headers=stage.manager))
    await asyncio.wait_for(stage.sent.wait(), 2)
    cmd, = stage.frames
    stage.gw._handle_cmd_ack({"cmd_id": cmd["payload"]["cmd_id"], "accepted": True})
    assert (await retry).json()["robot_notified"]
    mutex = stage.state.mutex_lock
    assert mutex.current_lease().priority == TaskPriority.MANUAL_OVERRIDE
    await stage.gw._handle_heartbeat({}, {"active_mode": "ESTOP", "estop": True})
    assert mutex.current_lease().priority == TaskPriority.ESTOP_FAULT
    for unknown in (None, 0, "false"):
        await stage.gw._handle_heartbeat({}, {"active_mode": "IDLE", "estop": unknown})
        assert mutex.current_lease().priority == TaskPriority.ESTOP_FAULT
    await stage.gw._handle_heartbeat({}, {"active_mode": "IDLE", "estop": False})
    assert mutex.current_lease().priority == TaskPriority.ESTOP_FAULT
    await stage.gw._handle_heartbeat({}, {"active_mode": "IDLE", "estop": False, "battery_pct": 90,
        "charging": False, "localization_ok": True, "alerts": [], "current_task_id": None})
    assert mutex.is_idle


async def test_two_manager_calls_share_one_inflight_estop(stage):
    stage.accept = None
    runner = stage.state.program_runner
    first = asyncio.create_task(runner.manager_estop(manager="manager"))
    await asyncio.wait_for(stage.sent.wait(), 2)
    cmd, = stage.frames
    # Schedule ACK only after this coroutine has entered the second stop request.
    asyncio.get_running_loop().call_soon(
        stage.gw._handle_cmd_ack, {"cmd_id": cmd["payload"]["cmd_id"], "accepted": True},
    )
    second = await runner.manager_estop(manager="manager")
    assert second == await first == (False, True)
    assert len(stage.frames) == 1


async def test_automatic_guidance_waits_for_heartbeat_on_each_connection(live_hub_factory):
    app, url, ws_url, cfg = await live_hub_factory(extra_overrides={"HUB_INGEST_TOKEN": TOKEN["X-Hub-Token"]})
    async with (
        httpx.AsyncClient(base_url=url) as http,
        websockets.connect(f"{ws_url}?device_id={cfg.robot_device_id}", proxy=None,
                           additional_headers={"Authorization": f"Bearer {cfg.robot_device_token}"}) as socket,
    ):
        gw = app.state.robot_gateway
        assert gw.state.last_heartbeat_at is None
        result = await http.post(NAV, headers=TOKEN, json=guide())
        assert result.json()["dispatched"] is False and gw.wire_commands_sent == 0
        await socket.send(json.dumps({"device_id": cfg.robot_device_id, "type": "robot.heartbeat",
                                      "msg_id": "heartbeat", "payload": {"active_mode": "IDLE", "estop": False}}))
        pong = json.loads(await asyncio.wait_for(socket.recv(), 2))
        assert pong["type"] == "hub.pong" and gw.state.last_heartbeat_at is not None
