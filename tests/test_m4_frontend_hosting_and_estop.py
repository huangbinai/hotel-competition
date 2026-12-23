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
from modules.module_c_dashboard.backend.routes import _rewrite_pms_html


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
async def test_goto_poi_dispatch_cancel_and_replenishment_items(live_hub_factory, fake_b) -> None:
    fake_b_app, _ = fake_b
    b_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_b_app), base_url="http://fake-b")

    app, http_url, ws_url, cfg = await live_hub_factory(
        heartbeat_interval_sec=0.1,
        pms_http_client=b_client,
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

        app.state.pms_bridge.replenishment_cache = {
            "date": "2026-12-18",
            "items": [
                {
                    "item": "water",
                    "item_label": "瓶装矿泉水",
                    "unit": "瓶",
                    "stock": 20,
                    "safety": 20,
                    "needed": 40,
                    "suggested": 40,
                    "level": "urgent",
                    "level_label": "紧急",
                    "shortage_date": "2026-12-18",
                },
                {
                    "item": "shampoo",
                    "item_label": "洗发露",
                    "unit": "瓶",
                    "stock": 15,
                    "safety": 5,
                    "needed": 12,
                    "suggested": 2,
                    "level": "watch",
                    "level_label": "关注",
                    "shortage_date": "2026-12-19",
                },
                {
                    "item": "slippers",
                    "item_label": "一次性拖鞋",
                    "unit": "双",
                    "stock": 120,
                    "safety": 10,
                    "needed": 20,
                    "suggested": 0,
                    "level": "normal",
                    "level_label": "充足",
                    "shortage_date": None,
                },
            ],
        }

        async with httpx.AsyncClient(base_url=http_url) as client:
            summary = (await client.get("/api/dashboard/summary")).json()
            pms_sum = summary["pms_summary"]
            assert len(pms_sum["replenishment_items"]) == 3
            assert [a["item"] for a in pms_sum["replenishment_alerts"]] == ["water", "shampoo"]

            login = await client.post(
                "/api/auth/login",
                json={"username": "manager", "password": "test-manager-password"},
            )
            headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

            bad_poi = await client.post(
                "/api/robot/goto-poi",
                headers=headers,
                json={"poi_id": "invalid_poi_999"},
            )
            assert bad_poi.status_code == 422

            ok_goto = await client.post(
                "/api/robot/goto-poi",
                headers=headers,
                json={"poi_id": "ballroom", "auto_return_origin": True},
            )
            assert ok_goto.status_code == 200
            goto_body = ok_goto.json()
            assert goto_body["ok"] is True
            assert goto_body["poi_id"] == "ballroom"

            cancel_res = await client.post(
                "/api/robot/cancel-nav",
                headers=headers,
                json={"reason": "test_cancel"},
            )
            assert cancel_res.status_code == 200
            assert cancel_res.json()["ok"] is True

            # Verify /pms/ reverse proxy serves Module B health & HTML without breaking SPA
            pms_health = await client.get("/pms/health")
            assert pms_health.status_code == 200
            assert pms_health.json()["status"] == "ok"

            pms_occ = await client.get("/pms/api/occupancy")
            assert pms_occ.status_code == 200
            assert "occupancy_rate" in pms_occ.json()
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
            for route_path in ("/", "/index.html", "/login?redirect=/", "/lobby", "/dispatch", "/programs", "/screen"):
                resp = await client.get(route_path)
                assert resp.status_code == 200
                assert "Hotel SPA" in resp.text
                assert resp.headers["cache-control"] == "no-store"

            asset_resp = await client.get("/assets/app.js")
            assert asset_resp.status_code == 200
            assert "console.log('ok')" in asset_resp.text
            assert "no-store" not in asset_resp.headers.get("cache-control", "")

            api_miss = await client.get("/api/nonexistent")
            assert api_miss.status_code == 404


def test_rewrite_pms_html_injects_4tab_embed_bridge() -> None:
    raw = (
        '<!doctype html><html><head>'
        '<link rel="stylesheet" href="/static/css/style.css">'
        '<script src="/static/js/app.js"></script>'
        '</head><body><main class="wrap"></main></body></html>'
    )
    rewritten = _rewrite_pms_html(raw)
    assert 'href="/pms/static/css/style.css"' in rewritten
    assert 'src="/pms/static/js/app.js"' in rewritten
    assert "data-embed-tab" in rewritten
    assert "max-width: 1320px" in rewritten
    assert "#rooms > .heading" in rewritten
    assert "#guide" in rewritten
    assert 'html[data-embed-tab="lobby"] #tasks' in rewritten
