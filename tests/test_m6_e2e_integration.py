"""M6 end-to-end integration tests across real B server, Hub+C, D M2 server, Mock A, and deploy templates."""

from __future__ import annotations

import asyncio
import json
import socket
import sys
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import uvicorn

REPO_ROOT = Path(__file__).resolve().parent.parent
MODULE_B_SRC = REPO_ROOT / "modules" / "module_b_pms" / "src"
SDK_DIR = REPO_ROOT / "modules" / "module_d_dialogue" / "03_hotel_agent_sdk"
for p in (REPO_ROOT, MODULE_B_SRC, SDK_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from deploy.scripts.offline_pms import create_offline_pms
from hotel_b.tasks import now as b_now
from hub.config import HubConfig
from hub_bridge import HubBridge
from metrics_logger import MetricsLogger
from modules.module_a_nav.mock_robot import MockRobotClient
from modules.module_c_dashboard.backend.main import create_app as create_hub_app
from ota_manager import OtaReviewManager, OtaScreenServer


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_until(predicate, *, timeout: float = 6.0, interval: float = 0.05) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("Condition timed out")


@pytest.mark.asyncio
async def test_real_b_server_hub_claim_ack_and_dashboard_sync(tmp_path: Path) -> None:
    # 1. Start unmodified Module B HTTP Server ONLY (no receiver)
    b_port = _get_free_port()
    b_db = tmp_path / "hotel_b.sqlite3"
    b_app = create_offline_pms(b_db)
    b_server = uvicorn.Server(uvicorn.Config(b_app, host="127.0.0.1", port=b_port, log_level="warning"))
    b_task = asyncio.create_task(b_server.serve())

    hub_port = _get_free_port()
    hub_cfg = HubConfig.from_env(
        env_file=tmp_path / "missing.env",
        overrides={
            "HUB_HOST": "127.0.0.1",
            "HUB_PORT": str(hub_port),
            "HUB_DB_PATH": str(tmp_path / "hub_m6_b.sqlite3"),
            "PMS_BASE_URL": f"http://127.0.0.1:{b_port}",
            "PMS_POLL_INTERVAL_SEC": "0.25",
            "PMS_SUMMARY_SYNC_SEC": "0.25",
            "MOCK_ROBOT_ENABLED": "false",
        },
    )
    hub_app = create_hub_app(hub_cfg, start_background_tasks=True)
    hub_server = uvicorn.Server(uvicorn.Config(hub_app, host="127.0.0.1", port=hub_port, log_level="warning"))
    hub_task = None

    try:
        while not b_server.started:
            await asyncio.sleep(0.02)

        hub_task = asyncio.create_task(hub_server.serve())
        while not hub_server.started:
            await asyncio.sleep(0.02)

        b_url = f"http://127.0.0.1:{b_port}"
        hub_url = f"http://127.0.0.1:{hub_port}"
        staff_pw = b_db.with_name("frontdesk-password.txt").read_text(encoding="utf-8").strip()

        async with httpx.AsyncClient(base_url=b_url) as b_client, httpx.AsyncClient(base_url=hub_url) as hub_client:
            login_resp = await b_client.post("/api/staff/login", json={"password": staff_pw})
            assert login_resp.status_code == 200

            today = b_now().date()
            tomorrow = (today + timedelta(days=1)).isoformat()
            order_resp = await b_client.post(
                "/api/staff/orders",
                json={
                    "full_name": "陈先生",
                    "phone": "13800000001",
                    "document_type": "id_card",
                    "document_no": "330402199001010011",
                    "is_vip": True,
                    "room_type": "king",
                    "guest_count": 1,
                    "check_in_date": today.isoformat(),
                    "check_out_date": tomorrow,
                    "check_in_time": "00:00",
                    "check_out_time": "12:00",
                    "channel": "frontdesk",
                    "nightly_rate_cents": 39800,
                    "payment_method": "wechat",
                    "payment_status": "paid",
                    "notes": "M6 E2E VIP",
                },
            )
            assert order_resp.status_code == 200
            order_id = order_resp.json()["order_id"]

            # Trigger start_check_in (dispatches vip_welcome reception task) & low water stock
            evt_resp = await b_client.post(
                "/api/sandbox/events",
                json={"type": "start_check_in", "order_id": order_id, "event_id": str(uuid4())},
            )
            assert evt_resp.status_code == 200

            stock_resp = await b_client.post("/api/sandbox/stock", json={"item": "water", "stock": 1})
            assert stock_resp.status_code == 200

            # Wait for Hub+C to claim & ack within 2s and sync summary
            acked_task = None
            for _ in range(40):
                tasks_list = (await b_client.get("/api/tasks")).json()
                match = [t for t in tasks_list if t["kind"] == "vip_welcome" and t["status"] == "acknowledged"]
                if match:
                    acked_task = match[0]
                    break
                await asyncio.sleep(0.1)
            assert acked_task is not None

            summary = None
            for _ in range(30):
                s = (await hub_client.get("/api/dashboard/summary")).json()
                if s["pms_summary"]["bridge"]["online"] and any(
                    item["item"] == "water" for item in s["pms_summary"]["replenishment_alerts"]
                ):
                    summary = s
                    break
                await asyncio.sleep(0.1)
            assert summary is not None
            assert summary["pms_summary"]["occupancy"]["total"] > 0
            assert summary["pms_summary"]["bridge"]["claimed_count"] >= 1
    finally:
        hub_server.should_exit = True
        b_server.should_exit = True
        if hub_task is not None:
            with suppress(asyncio.CancelledError):
                await asyncio.wait_for(hub_task, timeout=5.0)
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(b_task, timeout=5.0)


@pytest.mark.asyncio
async def test_module_d_sse_ota_and_mock_a_watchdog_reconnect(tmp_path: Path) -> None:
    hub_port = _get_free_port()
    hub_cfg = HubConfig.from_env(
        env_file=tmp_path / "missing.env",
        overrides={
            "HUB_HOST": "127.0.0.1",
            "HUB_PORT": str(hub_port),
            "HUB_DB_PATH": str(tmp_path / "hub_m6_da.sqlite3"),
            "ROBOT_DEVICE_ID": "a3u-nanhu-01",
            "ROBOT_DEVICE_TOKEN": "m6-robot-token",
            "ROBOT_HEARTBEAT_INTERVAL_SEC": "0.08",
            "ROBOT_HEARTBEAT_TIMEOUT_SEC": "0.40",
            "PMS_POLL_INTERVAL_SEC": "60.0",
            "PMS_SUMMARY_SYNC_SEC": "60.0",
            "MOCK_ROBOT_ENABLED": "false",
        },
    )
    hub_app = create_hub_app(hub_cfg, start_background_tasks=True)
    hub_server = uvicorn.Server(uvicorn.Config(hub_app, host="127.0.0.1", port=hub_port, log_level="warning"))
    hub_task = asyncio.create_task(hub_server.serve())

    hub_url = f"http://127.0.0.1:{hub_port}"
    ws_url = f"ws://127.0.0.1:{hub_port}/ws/robot"

    d_bridge = HubBridge(
        dialogue_push_url=f"{hub_url}/api/hub/events/dialogue",
        ota_webhook_url=f"{hub_url}/api/hub/events/ota-screen",
        nav_request_url=f"{hub_url}/api/hub/events/nav-request",
        timeout_sec=2.0,
    )
    ota_mgr = OtaReviewManager(
        webhook_url=f"{hub_url}/api/hub/events/ota-screen",
        default_duration_sec=30,
        hub_bridge=d_bridge,
    )
    d_server = OtaScreenServer(ota_mgr, host="127.0.0.1", port=0)
    d_server.start()
    d_url = f"http://127.0.0.1:{d_server.port}"

    robot = MockRobotClient(
        ws_url=ws_url,
        device_id=hub_cfg.robot_device_id,
        token=hub_cfg.robot_device_token,
        heartbeat_interval_sec=0.08,
        heartbeat_timeout_sec=0.40,
        reconnect_base_sec=0.1,
        reconnect_max_sec=0.3,
        auto_reconnect=True,
    )

    try:
        while not hub_server.started:
            await asyncio.sleep(0.02)

        # 1. D metrics + OTA webhook -> Hub /api/screen/stream SSE (Japanese)
        metrics = MetricsLogger(log_path=tmp_path / "m6_d.jsonl", hub_bridge=d_bridge)
        metrics.record(
            session_id="m6_sess_ja",
            event_id="evt_m6_ja_1",
            user_text="チェックインは完了しました",
            normalized_text="チェックインは完了しました",
            route="rag_llm",
            assistant_text="ありがとうございました！",
            elapsed_ms=260.0,
            wakeup_to_first_audio_ms=190.0,
        )

        async with httpx.AsyncClient(base_url=hub_url) as hub_client, httpx.AsyncClient(base_url=d_url) as d_client:
            received_sse: list[dict] = []
            async with hub_client.stream("GET", "/api/screen/stream") as stream:
                lines_iter = stream.aiter_lines()
                async for line in lines_iter:
                    if line.startswith("data: "):
                        received_sse.append(json.loads(line[6:]))
                        break

                sc_resp = await d_client.post(
                    "/api/event/service_completed",
                    json={"event": "checkin_done", "lang": "ja", "session_id": "m6_sess_ja"},
                )
                assert sc_resp.status_code == 200

                async for line in lines_iter:
                    if line.startswith("data: "):
                        received_sse.append(json.loads(line[6:]))
                        break

            assert received_sse[-1]["action"] == "SHOW_OTA_QR"
            assert received_sse[-1]["lang"] == "ja"

            d_bridge.flush(timeout=3.0)
            summary = (await hub_client.get("/api/dashboard/summary")).json()
            assert summary["dialogue_stats"]["by_lang"]["ja"] >= 1

        # 2. Mock A heartbeat timeout protection + automatic exponential reconnect recovery
        await robot.start()
        await robot.wait_until_connected(timeout=4.0)
        await _wait_until(lambda: hub_app.state.robot_gateway.is_online)
        initial_connects = robot.connect_count

        # Pause heartbeats -> Hub watchdog must mark offline and record HEARTBEAT_TIMEOUT
        robot.send_heartbeats = False
        await _wait_until(
            lambda: (not hub_app.state.robot_gateway.is_online)
            and any(a["code"] == "HEARTBEAT_TIMEOUT" for a in hub_app.state.db.list_alerts()),
            timeout=4.0,
        )

        # Resume heartbeats -> Mock A reconnects automatically and restores online status
        robot.send_heartbeats = True
        await _wait_until(
            lambda: hub_app.state.robot_gateway.is_online and robot.connect_count > initial_connects,
            timeout=5.0,
        )
    finally:
        await robot.stop()
        d_server.stop()
        ota_mgr.close()
        d_bridge.stop()
        hub_server.should_exit = True
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(hub_task, timeout=5.0)


def test_deploy_templates_and_mode_switch_configs(tmp_path: Path) -> None:
    nginx_conf = (REPO_ROOT / "deploy" / "nginx" / "hotel-competition.conf.example").read_text(encoding="utf-8")
    for required in (
        "location /ws/robot",
        "location /ws/dashboard",
        "proxy_read_timeout 3600s;",
        "location /api/screen/stream",
        "proxy_buffering off;",
        "location /pms/",
        "location ^~ /api/hub/events/",
        "location /assets/",
    ):
        assert required in nginx_conf, f"Missing Nginx directive: {required}"
    # Preserve the /pms/ prefix for C's HTML, Origin, and cookie adapter.
    pms_location = nginx_conf.split("location /pms/ {", 1)[1].split("}", 1)[0]
    assert "proxy_pass http://127.0.0.1:8080;" in pms_location and "rewrite " not in pms_location
    assert "deny all;" in pms_location and "deny all;" in nginx_conf.split("location /ws/robot")[0]

    pms_svc = (REPO_ROOT / "deploy" / "systemd" / "hotel-pms-server.service.example").read_text(encoding="utf-8")
    assert "hotel_b" in pms_svc and "receiver" not in pms_svc.split("ExecStart=")[1]
    hub_svc = (REPO_ROOT / "deploy" / "systemd" / "hotel-hub-c.service.example").read_text(encoding="utf-8")
    assert "hotel-pms-server.service" in hub_svc and "uvicorn modules.module_c_dashboard.backend.main:app" in hub_svc
    d_svc = (REPO_ROOT / "deploy" / "systemd" / "hotel-dialogue-d.service.example").read_text(encoding="utf-8")
    d_home = "/opt/hotel-competition/modules/module_d_dialogue/03_hotel_agent_sdk"
    assert all(unit not in d_svc for unit in ("hotel-hub-c.service", "a3u-linksoul", "a3u-rag"))
    assert f"WorkingDirectory={d_home}\n" in d_svc and f"EnvironmentFile={d_home}/.env\n" in d_svc
    assert f"ExecStart={d_home}/.venv/bin/python -u main.py\n" in d_svc
    assert "User=hotel-dialogue\n" in d_svc and "UMask=0077\n" in d_svc

    # Verify cloud_nginx and lan_fallback configs both parse cleanly
    cloud_env = tmp_path / ".env.cloud"
    cloud_env.write_text(
        "DEPLOY_MODE=cloud_nginx\nPUBLIC_BASE_URL=https://hotel.example.com\nPUBLIC_WS_URL=wss://hotel.example.com\nHUB_HOST=127.0.0.1\nHUB_PORT=8080\n",
        encoding="utf-8",
    )
    cfg_cloud = HubConfig.from_env(env_file=cloud_env)
    assert cfg_cloud.deploy_mode == "cloud_nginx" and cfg_cloud.hub_host == "127.0.0.1"

    lan_env = tmp_path / ".env.lan"
    lan_env.write_text(
        "DEPLOY_MODE=lan_fallback\nPUBLIC_BASE_URL=http://192.168.10.25:8080\nPUBLIC_WS_URL=ws://192.168.10.25:8080\nHUB_HOST=0.0.0.0\nHUB_PORT=8080\n",
        encoding="utf-8",
    )
    cfg_lan = HubConfig.from_env(env_file=lan_env)
    assert cfg_lan.deploy_mode == "lan_fallback" and cfg_lan.hub_host == "0.0.0.0"
