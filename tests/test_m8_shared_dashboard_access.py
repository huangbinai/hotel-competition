"""Check shared-site identity boundaries without production accounts or network services."""

import secrets
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from hub.config import HubConfig
from modules.module_c_dashboard.backend.auth import create_access_token
from modules.module_c_dashboard.backend.main import create_app


ORIGIN = "https://hotel.test.invalid"


@pytest.fixture
def shared(tmp_path):
    cfg = HubConfig(
        hub_db_path=tmp_path / "hub.sqlite3", public_base_url=ORIGIN + "/hotel",
        hotel_content_db_path=tmp_path / "content.sqlite3",
        hub_cors_origins=[ORIGIN], admin_password=secrets.token_urlsafe(), jwt_secret=secrets.token_urlsafe(),
    )
    app = create_app(cfg, start_background_tasks=False, frontend_dist_dir=tmp_path / "empty")
    with TestClient(app, base_url=ORIGIN) as client:
        response = client.post("/api/auth/login", json={"username": cfg.admin_username, "password": cfg.admin_password})
        assert response.status_code == 200
        yield client, cfg, response.json()["access_token"]


def test_lookup_is_manager_only_and_excludes_review_records(shared):
    from modules.module_c_dashboard.backend.hotel_content import Entry, activate, stage

    client, cfg, token = shared
    headers = {"Authorization": "Bearer " + token}
    endpoint = "/api/dashboard/content"
    assert client.get(endpoint).status_code == 401
    assert not client.get(endpoint, headers=headers).json()["items"]
    entry = Entry("a", "酒店设施", "模拟地点", "临时说明", "合成来源")
    version = stage(cfg.hotel_content_db_path, [entry], {"fixture": "demo"})
    activate(cfg.hotel_content_db_path, version, "private-reviewer")
    response = client.get(endpoint, headers=headers)
    assert response.json()["items"][0]["title"] == entry.title
    assert response.json()["version"] == version and "private-reviewer" not in response.text
    assert "no-store" in response.headers["cache-control"]


def test_shared_reads_require_manager_and_public_health_is_minimal(shared):
    client, cfg, token = shared
    headers = {"Authorization": "Bearer " + token}
    for path in ("dashboard/summary", "events", "alerts", "checkin/sessions", "checkin/sessions/none",
                 "whitelist/floors", "programs", "programs/none", "programs/none/runs", "program-runs"):
        assert client.get("/api/" + path).status_code == 401
        assert client.get("/api/" + path, headers=headers).status_code in (200, 404)
    assert client.get("/api/dashboard/summary", headers=headers).status_code == 200
    assert client.get("/api/events", params={"token": token}).status_code == 401
    other, _ = create_access_token("not-current", cfg)
    assert client.get("/api/events", headers={"Authorization": "Bearer " + other}).status_code == 401
    public = client.get("/api/health").json()
    assert "mutex" not in public and public["db_ok"] is True
    assert public["pms"] == public["robot"] == {"online": False}
    assert "mutex" in client.get("/api/health", headers=headers).json()
    assert client.get("/api/screen/state").status_code == 200


def test_shared_dashboard_requires_origin_and_auth_before_subscription(shared):
    client, cfg, token = shared
    valid = {"type": "dashboard.auth", "token": token}
    with patch.object(client.app.state.event_bus, "subscribe", wraps=client.app.state.event_bus.subscribe) as subscribe:
        for origin in ("", "https://other.test.invalid"):
            with pytest.raises(WebSocketDisconnect):
                with client.websocket_connect("/ws/dashboard", headers={"Origin": origin}):
                    pytest.fail("unexpected upgrade")
        for frame in (None, "refresh", {}, {**valid, "token": "invalid"},
                      {**valid, "token": create_access_token("former", cfg)[0]}):
            with client.websocket_connect("/ws/dashboard", headers={"Origin": ORIGIN}) as ws:
                ws.send_json(frame)
                assert ws.receive()["code"] == 1008
        subscribe.assert_not_called()
        with client.websocket_connect("/ws/dashboard", headers={"Origin": ORIGIN}) as ws:
            ws.send_json(valid)
            assert ws.receive_json()["type"] == "dashboard.snapshot"
            ws.send_text("refresh")
            assert ws.receive_json()["type"] == "dashboard.snapshot"
        subscribe.assert_called_once()


@pytest.mark.asyncio
async def test_shared_restart_blocks_polling_until_confirmed_safe_heartbeat(tmp_path):
    cfg = HubConfig(hub_db_path=tmp_path / "offline.sqlite3", public_base_url=ORIGIN + "/hotel")
    app = create_app(cfg, frontend_dist_dir=tmp_path / "empty")

    async def check_poll_start():
        assert not app.state.mutex_lock.can_claim_pms_task()

    with (patch("modules.module_c_dashboard.backend.main.BPmsBridge._read_receptions", return_value={}),
          patch("modules.module_c_dashboard.backend.main.BPmsBridge.start", side_effect=check_poll_start) as start,
          patch("modules.module_c_dashboard.backend.main.ProgramRunner.start_scheduler", new_callable=AsyncMock)):
        async with app.router.lifespan_context(app):
            start.assert_awaited_once()
            gateway = app.state.robot_gateway
            gateway._send_frame = AsyncMock()
            lock = app.state.mutex_lock
            assert lock.current_lease().task_kind == "observe_only" and not gateway.is_online
            assert lock.is_proactive_dialogue_paused() and gateway.wire_commands_sent == 0
            safe = dict(active_mode="IDLE", estop=False, battery_pct=80, charging=False,
                        localization_ok=True, alerts=[], current_task_id=None)
            for change in ({"active_mode": "FAULT", "estop": True}, {"estop": None},
                           {"active_mode": "NAVIGATING"}, {"alerts": [{"code": "OBSERVE_ONLY"}]},
                           {"current_task_id": "pending"}, {"charging": True}, {"localization_ok": False},
                           {"battery_pct": 19}, {"battery_pct": None}, {"battery_pct": 120}):
                await gateway._handle_heartbeat({}, {**safe, **change})
                assert not lock.can_claim_pms_task()
            for missing in safe:
                await gateway._handle_heartbeat({}, {k: v for k, v in safe.items() if k != missing})
                assert not lock.can_claim_pms_task()
            await gateway._handle_heartbeat({}, safe)
            assert lock.can_claim_pms_task() and not lock.is_proactive_dialogue_paused()
