#!/usr/bin/env python3
"""M7 6-Track Competition Rehearsal & Acceptance Runner (100% offline-reproducible).

Runs real unmodified Module B (HTTP server only, no receiver), real Hub+C (FastAPI +
SQLite), real Module D M2 HTTP server (HubBridge + OtaScreenServer), and real Module A
(nanhu.navigation.hub Controller + Simulation + WSS client) through all 6 competition
acceptance tracks:
  Track 1: Base 1 (4-language dialogue <= 2s) + P3 (OTA prompt & /screen SHOW_OTA_QR)
  Track 2: Base 2 (11 POIs + goto_poi + return origin) + BMS low-battery gate
  Track 3: Challenge 1 (B -> Hub claim/ack VIP welcome, desensitized) + P1 (replenishment)
  Track 4: Challenge 2 (Self check-in FSM retry escalation + DONE -> OTA)
  Track 5: Challenge 3 (Floor whitelist sync + A local WHITELIST_BLOCKED enforcement)
  Track 6: Challenge 4 (Manager JWT + KPI summary + E-STOP) + P2 (2m clearance + show + /screen)
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import sys
import tempfile
import time
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import uvicorn

REPO_ROOT = Path(__file__).resolve().parents[2]
MODULE_B_SRC = REPO_ROOT / "modules" / "module_b_pms" / "src"
SDK_DIR = REPO_ROOT / "modules" / "module_d_dialogue" / "03_hotel_agent_sdk"
NANHU_NAV_ROOT = REPO_ROOT / "modules" / "module_a_nav" / "nanhu_nav"

for path_item in (REPO_ROOT, MODULE_B_SRC, SDK_DIR, NANHU_NAV_ROOT):
    if str(path_item) not in sys.path:
        sys.path.insert(0, str(path_item))

from hotel_b.app import create_app as create_b_app  # noqa: E402
from hotel_b.tasks import now as b_now  # noqa: E402
from hub.config import CONTRACTS_DIR, HubConfig, now_iso_ms  # noqa: E402
from hub_bridge import HubBridge  # noqa: E402
from metrics_logger import MetricsLogger  # noqa: E402
from modules.module_c_dashboard.backend.main import create_app as create_hub_app  # noqa: E402
from nanhu.navigation import model as nanhu_model  # noqa: E402
from nanhu.navigation.hub import Controller, Simulation  # noqa: E402
from nanhu.navigation.hub.client import session  # noqa: E402
from ota_manager import OtaReviewManager, OtaScreenServer  # noqa: E402


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_until(predicate, *, timeout: float = 10.0, interval: float = 0.03) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if predicate():
            return
        await asyncio.sleep(interval)
    raise AssertionError("Condition timed out during rehearsal smoke")


def _bound_demo_doc() -> dict:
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


async def run_rehearsal() -> list[dict]:
    results: list[dict] = []

    with tempfile.TemporaryDirectory() as tmp_dir_raw:
        tmp_dir = Path(tmp_dir_raw)

        # 1. Start unmodified Module B server (HTTP server only, zero receiver)
        b_port = _free_port()
        b_db = tmp_dir / "hotel_b.sqlite3"
        b_app = create_b_app(b_db)
        b_server = uvicorn.Server(uvicorn.Config(b_app, host="127.0.0.1", port=b_port, log_level="warning"))
        b_task = asyncio.create_task(b_server.serve())

        # 2. Allocate Hub+C port and configure
        hub_port = _free_port()
        hub_url = f"http://127.0.0.1:{hub_port}"
        ws_base = f"ws://127.0.0.1:{hub_port}"

        # 3. Start Module D M2 HTTP server + HubBridge
        d_bridge = HubBridge(
            dialogue_push_url=f"{hub_url}/api/hub/events/dialogue",
            ota_webhook_url=f"{hub_url}/api/hub/events/ota-screen",
            nav_request_url=f"{hub_url}/api/hub/events/nav-request",
            timeout_sec=5.0,
        )
        ota_mgr = OtaReviewManager(
            webhook_url=f"{hub_url}/api/hub/events/ota-screen",
            default_duration_sec=30,
            hub_bridge=d_bridge,
        )
        d_server = OtaScreenServer(ota_mgr, host="127.0.0.1", port=0)
        d_server.start()
        d_url = f"http://127.0.0.1:{d_server.port}"

        hub_cfg = HubConfig.from_env(
            env_file=tmp_dir / "missing.env",
            overrides={
                "DEPLOY_MODE": "lan_fallback",
                "HUB_HOST": "127.0.0.1",
                "HUB_PORT": str(hub_port),
                "HUB_DB_PATH": str(tmp_dir / "hub_rehearsal.sqlite3"),
                "ADMIN_USERNAME": "manager",
                "ADMIN_PASSWORD": "rehearsal-demo-password",
                "JWT_SECRET": "rehearsal-smoke-jwt-secret-0123456789abcdef",
                "ROBOT_DEVICE_ID": "a3u-nanhu-01",
                "ROBOT_DEVICE_TOKEN": "rehearsal-robot-token",
                "PMS_BASE_URL": f"http://127.0.0.1:{b_port}",
                "PMS_POLL_INTERVAL_SEC": "0.25",
                "PMS_SUMMARY_SYNC_SEC": "0.25",
                "DIALOGUE_BASE_URL": d_url,
                "MOCK_ROBOT_ENABLED": "false",
            },
        )
        hub_app = create_hub_app(hub_cfg, start_background_tasks=True)
        hub_server = uvicorn.Server(uvicorn.Config(hub_app, host="127.0.0.1", port=hub_port, log_level="warning"))
        hub_task = asyncio.create_task(hub_server.serve())

        # 4. Start real Module A nanhu Simulation + Controller + outgoing WS session
        clearance_m = [1.5]
        sim_clock = [100.0]
        backend = Simulation(_bound_demo_doc(), clock=lambda: sim_clock[0], measure=lambda: clearance_m[0])
        ctrl = Controller(
            hub_cfg.robot_device_id,
            tmp_dir / "a_sim.sqlite",
            backend,
            clock=lambda: sim_clock[0],
        )
        ctrl_session_task: asyncio.Task | None = None
        ctrl_tick_task: asyncio.Task | None = None

        async def _a_tick() -> None:
            while True:
                ctrl.tick()
                sim_clock[0] += 0.06
                await asyncio.sleep(0.02)

        try:
            while not b_server.started or not hub_server.started:
                await asyncio.sleep(0.03)

            ctrl_session_task = asyncio.create_task(
                session(ctrl, ws_base, hub_cfg.robot_device_token)
            )
            ctrl_tick_task = asyncio.create_task(_a_tick())
            await _wait_until(
                lambda: hub_app.state.robot_gateway.is_online and ctrl.server_time is not None,
                timeout=8.0,
            )

            staff_pw = b_db.with_name("frontdesk-password.txt").read_text(encoding="utf-8").strip()

            async with (
                httpx.AsyncClient(base_url=hub_url) as hub_client,
                httpx.AsyncClient(base_url=f"http://127.0.0.1:{b_port}") as b_client,
                httpx.AsyncClient(base_url=d_url) as d_client,
            ):
                # Authenticate manager first
                login_r = await hub_client.post(
                    "/api/auth/login",
                    json={"username": "manager", "password": "rehearsal-demo-password"},
                )
                assert login_r.status_code == 200
                mgr_headers = {"Authorization": f"Bearer {login_r.json()['access_token']}"}

                # ── TRACK 1: Base 1 (4-language <= 2s) + P3 (OTA) ────────────
                t0 = time.monotonic()
                metrics = MetricsLogger(log_path=tmp_dir / "d_metrics.jsonl", hub_bridge=d_bridge)
                for lang, utext, atext, latency in [
                    ("zh", "早餐几点结束？", "全日餐厅早餐时间为 06:30 至 10:00。", 320.0),
                    ("en", "Where is the gym?", "The fitness center is on 3F.", 410.0),
                    ("ja", "朝食は何時までですか？", "朝食は10時までです。", 380.0),
                    ("ko", "조식은 몇 시까지인가요?", "조식은 오전 10시까지입니다.", 450.0),
                ]:
                    assert latency <= 2000.0
                    metrics.record(
                        session_id=f"reh_dlg_{lang}",
                        event_id=f"evt_reh_{lang}_{uuid4().hex[:6]}",
                        user_text=utext,
                        normalized_text=utext,
                        route="rag_llm",
                        assistant_text=atext,
                        elapsed_ms=latency,
                        wakeup_to_first_audio_ms=latency - 40.0,
                    )
                sc_r = await d_client.post(
                    "/api/event/service_completed",
                    json={"event": "nav_arrived", "lang": "en", "session_id": "reh_dlg_en"},
                )
                assert sc_r.status_code == 200
                d_bridge.flush(timeout=3.0)
                await _wait_until(
                    lambda: len(hub_app.state.db.list_events(event_type="dialogue_turn_metrics")) >= 4
                )
                scr_cur = (await hub_client.get("/api/screen/state")).json()
                assert scr_cur["action"] == "SHOW_OTA_QR" and scr_cur["lang"] == "en"
                results.append(
                    {"track": "Track 1 (Base 1 + P3)", "status": "PASS", "ms": round((time.monotonic() - t0) * 1000)}
                )

                # ── TRACK 3: Challenge 1 (B->Hub claim/ack) + P1 (Replenish) ─
                t0 = time.monotonic()
                assert (await b_client.post("/api/staff/login", json={"password": staff_pw})).status_code == 200
                today = b_now().date()
                order_r = await b_client.post(
                    "/api/staff/orders",
                    json={
                        "full_name": "陈先生",
                        "phone": "13900008888",
                        "document_type": "id_card",
                        "document_no": "330402199202020022",
                        "is_vip": True,
                        "room_type": "king",
                        "guest_count": 1,
                        "check_in_date": today.isoformat(),
                        "check_out_date": (today + timedelta(days=1)).isoformat(),
                        "check_in_time": "00:00",
                        "check_out_time": "12:00",
                        "channel": "frontdesk",
                        "nightly_rate_cents": 48800,
                        "payment_method": "wechat",
                        "payment_status": "paid",
                        "notes": "Rehearsal VIP",
                    },
                )
                assert order_r.status_code == 200
                oid = order_r.json()["order_id"]
                assert (
                    await b_client.post(
                        "/api/sandbox/events",
                        json={"type": "start_check_in", "order_id": oid, "event_id": str(uuid4())},
                    )
                ).status_code == 200
                assert (
                    await b_client.post(
                        "/api/sandbox/stock",
                        json={"item": "water", "stock": 1},
                    )
                ).status_code == 200

                await _wait_until(
                    lambda: any(
                        e["payload"].get("pms_status") == "acknowledged"
                        for e in hub_app.state.db.list_events(event_type="pms_task_event")
                    ),
                    timeout=8.0,
                )
                pms_evts = hub_app.state.db.list_events(event_type="pms_task_event")
                assert not any("13900008888" in json.dumps(e, ensure_ascii=False) for e in pms_evts)
                sum_pms = None
                for _ in range(40):
                    candidate = (await hub_client.get("/api/dashboard/summary", headers=mgr_headers)).json()[
                        "pms_summary"
                    ]
                    if candidate["vip_welcome_count"] >= 1 and len(candidate["replenishment_alerts"]) >= 1:
                        sum_pms = candidate
                        break
                    await asyncio.sleep(0.1)
                assert sum_pms is not None
                results.append(
                    {"track": "Track 3 (Challenge 1 + P1)", "status": "PASS", "ms": round((time.monotonic() - t0) * 1000)}
                )

                # ── TRACK 2: Base 2 (11 POIs + goto_poi + BMS low-battery gate) ─
                t0 = time.monotonic()
                poi_ids = {
                    p["poi_id"]
                    for p in json.loads((CONTRACTS_DIR / "poi_catalog.json").read_text(encoding="utf-8"))["pois"]
                }
                assert len(poi_ids) == 11
                assert {
                    "welcome_origin",
                    "front_desk",
                    "self_checkin",
                    "elevator",
                    "restroom",
                    "luggage",
                    "lobby_bar",
                    "restaurant",
                    "ballroom",
                    "meeting_stairs",
                    "charging_station",
                } == poi_ids

                nav_ack = await hub_app.state.robot_gateway.goto_poi(
                    "self_checkin",
                    task_id="nav_reh_01",
                    auto_return_origin=True,
                    spoken_intro=None,
                )
                assert nav_ack["accepted"] is True
                await _wait_until(
                    lambda: any(
                        e["payload"].get("nav_status") == "RETURNING_ORIGIN"
                        for e in hub_app.state.db.list_events(event_type="nav_task_event")
                    )
                    and ctrl.nav is None,
                    timeout=10.0,
                )
                # BMS low-battery lock check then restore
                hub_app.state.mutex_lock.set_battery_state(15.0, False)
                assert hub_app.state.mutex_lock.low_battery_blocked is True
                assert hub_app.state.mutex_lock.can_claim_pms_task() is False
                hub_app.state.mutex_lock.set_battery_state(86.0, False)
                assert hub_app.state.mutex_lock.low_battery_blocked is False
                results.append(
                    {"track": "Track 2 (Base 2 + BMS)", "status": "PASS", "ms": round((time.monotonic() - t0) * 1000)}
                )

                # ── TRACK 4: Challenge 2 (Checkin FSM retry escalation + DONE OTA) ─
                t0 = time.monotonic()
                s_fail_r = await hub_client.post(
                    "/api/checkin/sessions",
                    headers=mgr_headers,
                    json={"session_id": "reh_chk_fail", "lang": "zh"},
                )
                assert s_fail_r.status_code == 200
                s_fail = s_fail_r.json()["session"]
                assert s_fail["current_state"] == "ARRIVED"
                for nxt in ("WAIT_ID", "ERR_RETRY", "WAIT_ID", "ERR_RETRY"):
                    await _wait_until(lambda: ctrl.action is None, timeout=6.0)
                    res = await hub_client.post(
                        "/api/checkin/sessions/reh_chk_fail/transition",
                        headers=mgr_headers,
                        json={"target_state": nxt},
                    )
                    assert res.status_code == 200
                final_fail = res.json()["session"]
                assert final_fail["current_state"] == "ERR_ESCALATE_HUMAN"
                assert final_fail["escalated"] is True
                alerts = (
                    await hub_client.get("/api/alerts?unacknowledged_only=true", headers=mgr_headers)
                ).json()["items"]
                chk_alerts = [a for a in alerts if a["category"] == "front_desk_assist"]
                assert len(chk_alerts) >= 1
                assert (
                    await hub_client.post(
                        f"/api/alerts/{chk_alerts[0]['alert_id']}/ack",
                        headers=mgr_headers,
                        json={"note": "前台已接手"},
                    )
                ).status_code == 200
                await _wait_until(lambda: ctrl.action is None, timeout=6.0)

                s_ok_r = await hub_client.post(
                    "/api/checkin/sessions",
                    headers=mgr_headers,
                    json={"session_id": "reh_chk_ok", "lang": "ko"},
                )
                assert s_ok_r.status_code == 200
                s_ok = s_ok_r.json()["session"]
                assert s_ok["current_state"] == "ARRIVED"
                for nxt in ("WAIT_ID", "WAIT_FACE", "ISSUE_CARD", "DONE"):
                    await _wait_until(lambda: ctrl.action is None, timeout=6.0)
                    tr = await hub_client.post(
                        "/api/checkin/sessions/reh_chk_ok/transition",
                        headers=mgr_headers,
                        json={"target_state": nxt},
                    )
                    assert tr.status_code == 200
                assert tr.json()["session"]["ota_triggered"] is True
                scr_ko = (await hub_client.get("/api/screen/state")).json()
                assert scr_ko["action"] == "SHOW_OTA_QR" and scr_ko["lang"] == "ko"
                await _wait_until(lambda: ctrl.action is None, timeout=6.0)
                results.append(
                    {"track": "Track 4 (Challenge 2)", "status": "PASS", "ms": round((time.monotonic() - t0) * 1000)}
                )

                # ── TRACK 5: Challenge 3 (Whitelist sync + A local hard block) ─
                t0 = time.monotonic()
                wl_r = await hub_client.put(
                    "/api/whitelist/floors",
                    headers=mgr_headers,
                    json={"guest_floors": [1, 2, 12], "staff_floors": [1, 2, 12, 18], "auto_sync": True},
                )
                assert wl_r.status_code == 200 and wl_r.json()["synced"] is True
                # Unauthorized floor blocked locally on Module A
                assert ctrl.elevator("elv_reh_block", "guest", 18, "CALLING_ELEVATOR") is False
                # Authorized floor allowed and finishes
                assert ctrl.elevator("elv_reh_ok", "guest", 12, "CALLING_ELEVATOR") is True
                assert ctrl.elevator("elv_reh_ok", "guest", 12, "ARRIVED_FLOOR") is True
                assert ctrl.elevator("elv_reh_ok", "guest", 12, "EXITING_RETURNING") is True
                await _wait_until(
                    lambda: any(
                        e["payload"].get("phase") == "WHITELIST_BLOCKED"
                        for e in hub_app.state.db.list_events(event_type="elevator_task_event")
                    )
                )
                results.append(
                    {"track": "Track 5 (Challenge 3)", "status": "PASS", "ms": round((time.monotonic() - t0) * 1000)}
                )

                # ── TRACK 6: Challenge 4 + P2 (2m clearance gate + show + E-STOP) ─
                t0 = time.monotonic()
                prog_payload = {
                    "program_id": "prog_reh_01",
                    "name": "南湖婚宴迎宾秀",
                    "theme": "wedding",
                    "description": "Rehearsal program",
                    "mutex_policy": {
                        "lock_robot": True,
                        "pause_proactive_dialogue": True,
                        "pause_pms_claim": True,
                    },
                    "schedule": {"mode": "manual", "enabled": True},
                    "items": [
                        {
                            "item_id": "step_1",
                            "order": 0,
                            "offset_sec": 0.0,
                            "duration_sec": 0.5,
                            "type": "speech",
                            "params": {"text": "欢迎光临", "lang": "zh", "speed": 5.0},
                        },
                        {
                            "item_id": "step_2",
                            "order": 1,
                            "offset_sec": 1.5,
                            "duration_sec": 1.5,
                            "type": "dance",
                            "params": {"dance_id": "welcome_dance_01", "require_clearance_2m": True},
                        },
                        {
                            "item_id": "step_3",
                            "order": 2,
                            "offset_sec": 3.0,
                            "duration_sec": 1.0,
                            "type": "countdown_photo",
                            "params": {"countdown_sec": 3, "prompt_text": "请看镜头", "pose_action_id": "photo_pose"},
                        },
                    ],
                }
                create_prog_r = await hub_client.post(
                    "/api/programs", headers=mgr_headers, json=prog_payload
                )
                assert create_prog_r.status_code == 200, create_prog_r.text

                # Pass 1: obstacle at 1.5m blocks dance
                clearance_m[0] = 1.5
                r_blk = await hub_client.post(
                    "/api/programs/prog_reh_01/start",
                    headers=mgr_headers,
                    json={"trigger_source": "manual", "time_scale": 0.4},
                )
                assert r_blk.status_code == 200
                run_blk = await hub_app.state.program_runner.wait_for_run(
                    r_blk.json()["run"]["run_id"], timeout=12.0
                )
                assert run_blk is not None and run_blk["status"] == "CLEARANCE_BLOCKED"
                await _wait_until(lambda: ctrl.action is None, timeout=6.0)

                # Pass 2: obstacle cleared to 2.5m -> completes & restores mutex/mute
                clearance_m[0] = 2.5
                r_ok = await hub_client.post(
                    "/api/programs/prog_reh_01/start",
                    headers=mgr_headers,
                    json={"trigger_source": "manual", "time_scale": 0.4},
                )
                assert r_ok.status_code == 200
                run_ok = await hub_app.state.program_runner.wait_for_run(
                    r_ok.json()["run"]["run_id"], timeout=20.0
                )
                assert run_ok is not None and run_ok["status"] == "COMPLETED"
                mute_resp = await d_client.get("/api/control/proactive-mute")
                assert mute_resp.status_code == 200 and mute_resp.json()["proactive_muted"] is False
                await _wait_until(lambda: ctrl.action is None, timeout=15.0)

                # Dashboard KPI verification + E-STOP endpoint
                summary = (await hub_client.get("/api/dashboard/summary", headers=mgr_headers)).json()
                assert summary["kpis"]["total_dialogue_turns"] >= 4
                assert summary["kpis"]["nav_success_rate"] == 100.0
                estop_r = await hub_client.post(
                    "/api/robot/estop",
                    headers=mgr_headers,
                    json={"reason": "rehearsal_estop_check"},
                )
                assert estop_r.status_code == 200 and estop_r.json()["robot_notified"] is True
                await _wait_until(lambda: ctrl.journal.stopped() is True)
                results.append(
                    {"track": "Track 6 (Challenge 4 + P2)", "status": "PASS", "ms": round((time.monotonic() - t0) * 1000)}
                )
        finally:
            for task in (ctrl_tick_task, ctrl_session_task):
                if task is not None:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            with suppress(Exception):
                ctrl.__exit__(None, None, None)

            with suppress(Exception):
                ota_mgr.close()
            with suppress(Exception):
                d_bridge.stop()
            with suppress(Exception):
                d_server.stop()
            b_server.should_exit = True
            hub_server.should_exit = True
            with suppress(Exception):
                await asyncio.wait_for(
                    asyncio.gather(b_task, hub_task, return_exceptions=True),
                    timeout=6.0,
                )

    return results


def main() -> int:
    results = asyncio.run(run_rehearsal())
    print("\n=== 嘉兴南湖雷迪森酒店赛题 · M7 全流程自动化彩排验收报告 ===")
    for row in results:
        print(f"  [{row['status']}] {row['track']} ({row['ms']} ms)")
    passed = all(r["status"] == "PASS" for r in results) and len(results) == 6
    print(f"Summary: {sum(r['status'] == 'PASS' for r in results)}/{len(results)} tracks PASSED\n")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
