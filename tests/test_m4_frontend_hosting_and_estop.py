"""Offline tests for M4: soft E-STOP endpoint, PMS URL summary, and SPA dist hosting."""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from hub.config import HubConfig
from hub.event_bus import make_event
from modules.module_a_nav.mock_robot import MockRobotClient
from modules.module_c_dashboard.backend.main import create_app


async def _wait_until(predicate, *, timeout: float = 4.0, interval: float = 0.02) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("Condition timed out")


@pytest.mark.asyncio
async def test_robot_estop_endpoint_and_pms_public_view_url(live_hub_factory, fake_b) -> None:
    fake_b_app, _ = fake_b
    b_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_b_app), base_url="http://fake-b")

    app, http_url, ws_url, cfg = await live_hub_factory(
        heartbeat_interval_sec=0.1,
        pms_http_client=b_client,
        extra_overrides={"PMS_PUBLIC_VIEW_URL": "https://hotel.example.com/pms/"},
    )
    robot = MockRobotClient(
        ws_url=ws_url,
        device_id=cfg.robot_device_id,
        token=cfg.robot_device_token,
        heartbeat_interval_sec=0.1,
        auto_reconnect=False,
    )
    await robot.start()
    try:
        await robot.wait_until_connected(timeout=3.0)
        await _wait_until(lambda: app.state.robot_gateway.is_online)

        await app.state.event_bus.publish(
            make_event(
                "pms_task_event",
                "module_b",
                {
                    "pms_task_id": "t_vip_1",
                    "kind": "vip_welcome",
                    "guest_salutation": "陈贵宾",
                    "pms_status": "acknowledged",
                },
            )
        )

        async with httpx.AsyncClient(base_url=http_url) as client:
            summary = (await client.get("/api/dashboard/summary")).json()
            assert summary["pms_summary"]["public_view_url"] == "https://hotel.example.com/pms/"
            assert summary["pms_summary"]["vip_welcome_count"] == 1

            # Unauthenticated E-STOP rejected
            unauth = await client.post("/api/robot/estop", json={"reason": "test"})
            assert unauth.status_code == 401

            login = await client.post(
                "/api/auth/login",
                json={"username": "manager", "password": "test-manager-password"},
            )
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            estop_res = await client.post(
                "/api/robot/estop",
                headers=headers,
                json={"reason": "crowd_safety"},
            )
            assert estop_res.status_code == 200
            body = estop_res.json()
            assert body["ok"] is True
            assert body["robot_notified"] is True

            await _wait_until(lambda: robot.estop is True and robot.active_mode == "ESTOP")
            alerts = (await client.get("/api/alerts")).json()["items"]
            assert any(a["code"] == "MANAGER_ESTOP" for a in alerts)
    finally:
        await robot.stop()
        await b_client.aclose()


@pytest.mark.asyncio
async def test_spa_dist_hosting_and_subroute_refresh(tmp_path: Path) -> None:
    dist_dir = tmp_path / "dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    (dist_dir / "index.html").write_text("<html><body>Hotel SPA</body></html>", encoding="utf-8")
    (assets_dir / "app.js").write_text("console.log('ok');", encoding="utf-8")

    cfg = HubConfig.from_env(
        env_file=tmp_path / "missing.env",
        overrides={"HUB_DB_PATH": str(tmp_path / "spa.sqlite3")},
    )
    app = create_app(cfg, start_background_tasks=False, frontend_dist_dir=dist_dir)

    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test-spa",
        ) as client:
            for route_path in ("/", "/login", "/programs", "/screen"):
                resp = await client.get(route_path)
                assert resp.status_code == 200
                assert "Hotel SPA" in resp.text

            asset_resp = await client.get("/assets/app.js")
            assert asset_resp.status_code == 200
            assert "console.log('ok')" in asset_resp.text

            api_miss = await client.get("/api/nonexistent")
            assert api_miss.status_code == 404
