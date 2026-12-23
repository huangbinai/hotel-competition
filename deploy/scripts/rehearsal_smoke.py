#!/usr/bin/env python3
"""M7 6-Track Competition Rehearsal & Acceptance Runner (100% offline-reproducible).

Runs real unmodified Module B (HTTP server only, no receiver), real Hub+C (FastAPI +
SQLite), real Module D M2 HTTP server (HubBridge + OtaScreenServer), and real Module A
(nanhu.navigation.hub Controller + Simulation + WSS client) through all 6 competition
acceptance tracks:
  Track 1: Base 1 (4 synthetic dialogue metrics) + P3 (OTA prompt & /screen SHOW_OTA_QR)
  Track 2: Base 2 (11-POI catalog + simulated kiosk round trip) + BMS low-battery gate
  Track 3: Challenge 1 (B -> Hub claim/ack VIP welcome, desensitized) + P1 (replenishment)
  Track 4: Challenge 2 (Self check-in FSM retry escalation + DONE -> OTA)
  Track 5: Challenge 3 (Floor whitelist sync + A local WHITELIST_BLOCKED enforcement)
  Track 6: Challenge 4 (Manager JWT + KPI summary + E-STOP) + P2 (2m clearance + show + /screen)
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import tempfile
import time
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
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

from deploy.scripts.offline_pms import create_offline_pms, loopback_only  # noqa: E402
from hotel_b.tasks import now as b_now  # noqa: E402
from hub.config import CONTRACTS_DIR, HubConfig  # noqa: E402
from hub.mutex_lock import TaskPriority  # noqa: E402
from hub_bridge import HubBridge, opaque_id  # noqa: E402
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


class RehearsalController(Controller):
    """Observe commands and their actual A acknowledgements without changing execution."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.commands = []

    def receive(self, frame):
        ack = super().receive(frame)
        if frame["type"].startswith("cmd."):
            self.commands.append((frame["type"], frame["payload"], ack["payload"] if ack else {}))
        return ack


def _assert_receipts(commands, events, expected, *, aborted=None):
    """Match each required command to a positive ACK and its own persisted terminal."""
    actual = []
    seen = set()
    for kind, payload, ack in commands:
        cid = payload["cmd_id"]
        assert cid not in seen and ack.get("cmd_id") == cid, (kind, cid, "missing or duplicate ACK")
        seen.add(cid)
        assert ack.get("accepted") is True, (kind, cid, ack.get("reject_reason"))
        actual.append((kind, payload.get("state", payload.get("item_index"))))
        reports = [e["payload"] for e in reversed(events) if e["payload"].get("cmd_id") == cid]
        if kind in {"cmd.check_clearance_2m", "cmd.play_dance"}:
            scan, = [p for p in reports if p["phase"] == "CLEARANCE_RESULT"]
            assert scan["program_id"] == payload["program_id"]
            if kind == "cmd.play_dance":
                assert scan["clearance_ok"] is True and scan["min_obstacle_m"] >= 2.0
        if "item_index" not in payload and kind != "cmd.checkin_gesture":
            continue
        progress = [p for p in reports if p["phase"] == "ACTION_PROGRESS"]
        terminal = "ABORTED" if cid == aborted else "COMPLETED"
        assert [p["action_status"] for p in progress] == ["STARTED", terminal], (kind, cid, progress)
        assert all(p["program_id"] == payload.get("program_id", payload.get("session_id"))
                   and p["item_index"] == payload.get("item_index", 0) for p in progress)
        if cid == aborted:
            assert progress[-1]["error"] == "ESTOP"
    assert actual == expected, (actual, expected)


async def run_rehearsal() -> list[dict]:
    results: list[dict] = []

    with tempfile.TemporaryDirectory() as tmp_dir_raw:
        tmp_dir = Path(tmp_dir_raw)

        # 1. Start unmodified Module B server (HTTP server only, zero receiver)
        b_port = _free_port()
        b_db = tmp_dir / "hotel_b.sqlite3"
        b_app = create_offline_pms(b_db)
        b_server = uvicorn.Server(uvicorn.Config(b_app, host="127.0.0.1", port=b_port, log_level="warning"))
        b_task = asyncio.create_task(b_server.serve())

        # 2. Allocate Hub+C port and configure
        hub_port = _free_port()
        hub_url = f"http://127.0.0.1:{hub_port}"
        ws_base = f"ws://127.0.0.1:{hub_port}"

        # 3. Start Module D M2 HTTP server + HubBridge
        ingest_token = uuid4().hex
        d_bridge = HubBridge(
            dialogue_push_url=f"{hub_url}/api/hub/events/dialogue",
            ota_webhook_url=f"{hub_url}/api/hub/events/ota-screen",
            nav_request_url=f"{hub_url}/api/hub/events/nav-request",
            ingest_token=ingest_token,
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
                "PMS_INVENTORY_SOURCE": "sandbox",
                "PMS_BASE_URL": f"http://127.0.0.1:{b_port}",
                "PMS_POLL_INTERVAL_SEC": "0.25",
                "PMS_SUMMARY_SYNC_SEC": "0.25",
                "DIALOGUE_BASE_URL": d_url,
                "HUB_INGEST_TOKEN": ingest_token,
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
        ctrl = RehearsalController(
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
            await _wait_until(lambda: b_server.started and hub_server.started)
            state = hub_app.state

            def receipts():
                return state.db.list_events(event_type="program_execution_event", source_module="module_a")

            ctrl_session_task = asyncio.create_task(
                session(ctrl, ws_base, hub_cfg.robot_device_token)
            )
            ctrl_tick_task = asyncio.create_task(_a_tick())
            await _wait_until(
                lambda: state.robot_gateway.is_online and ctrl.server_time is not None
                and state.whitelist_sync.get_whitelist()["synced_to_robot"],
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
                assert await asyncio.to_thread(d_bridge.flush, timeout=3.0)
                await _wait_until(
                    lambda: len(state.db.list_events(event_type="dialogue_turn_metrics")) >= 4
                    and state.screen_state["action"] == "SHOW_OTA_QR" and state.screen_state["lang"] == "en"
                )
                scr_cur = (await hub_client.get("/api/screen/state")).json()
                assert scr_cur["action"] == "SHOW_OTA_QR" and scr_cur["lang"] == "en"
                assert not any(kind == "cmd.goto_poi" for kind, _, _ in ctrl.commands)
                assert d_bridge.failed_count == 0
                results.append(
                    {"track": "Track 1 (Base 1 + P3)", "status": "PASS", "ms": round((time.monotonic() - t0) * 1000)}
                )

                # ── TRACK 3: Challenge 1 (B->Hub claim/ack) + P1 (Replenish) ─
                t0 = time.monotonic()
                mark = len(ctrl.commands)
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
                        e["payload"].get("pms_status") in {"completed", "failed", "cancelled", "needs_review"}
                        for e in hub_app.state.db.list_events(event_type="pms_task_event")
                    ),
                    timeout=25.0,
                )
                pms_evts = hub_app.state.db.list_events(event_type="pms_task_event")
                assert [e["payload"]["pms_status"] for e in reversed(pms_evts)] == ["acknowledged", "completed"], pms_evts
                pms_task = pms_evts[0]["task_id"]
                assert pms_task and all(e["task_id"] == pms_task for e in pms_evts)
                reception = ctrl.commands[mark:]
                _assert_receipts(reception, receipts(), [("cmd.play_tts", 0), ("cmd.goto_poi", None)])
                assert reception[0][1]["program_id"] == pms_task and "贵宾" in reception[0][1]["text"]
                assert reception[1][1]["task_id"] == pms_task and reception[1][1]["poi_id"] == "front_desk"
                exposed = json.dumps([pms_evts, reception], ensure_ascii=False)
                assert all(secret not in exposed for secret in ("13900008888", "330402199202020022", "陈先生"))
                def navigation(task_id):
                    return [(e["payload"]["nav_status"], e["payload"]["poi_id"])
                            for e in reversed(state.db.list_events(event_type="nav_task_event", source_module="module_a"))
                            if e["task_id"] == task_id]

                def round_trip(poi_id):
                    return [("STARTED", poi_id), ("ARRIVED", poi_id),
                            ("RETURNING_ORIGIN", "welcome_origin"), ("ARRIVED", "welcome_origin")]

                assert navigation(pms_task) == round_trip("front_desk")
                assert state.mutex_lock.is_idle
                print("PMS: ACK, masked greeting COMPLETED, front desk and origin ARRIVED, one completed reception")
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

                await _wait_until(lambda: state.robot_gateway.state.active_mode == "IDLE"
                                  and ctrl.nav is None and backend.ready() is None)
                mark = len(ctrl.commands)
                kiosk_ack = "我会尝试申请带您去自助入住机，请等候确认。"
                denied = [("", True), ("好的", True), ("抱歉，我无法带路。", True),
                          ("我会尝试申请带您去前台，请等候确认。", True),
                          (kiosk_ack + "但暂时无法带路。", True), (kiosk_ack, False)]
                kiosk = dict(user_text="请带我去自助入住机", normalized_text="请带我去自助入住机")
                for i, (body, completed) in enumerate(denied):
                    args = dict(**kiosk, session_id="reh_not_dispatched", event_id=f"denied_{i}")
                    metrics.record(**args, guide_turn=metrics.begin_guide(**args), route="business",
                                   assistant_text=body, elapsed_ms=300, reply_succeeded=completed)
                assert await asyncio.to_thread(d_bridge.flush, timeout=6.0)
                assert d_bridge.failed_count == d_bridge.dropped_count == 0
                hints = [e for e in state.db.list_events(event_type="nav_task_event", source_module="module_d")
                         if e["session_id"] == opaque_id("d_session", "reh_not_dispatched")]
                assert {e["event_id"] for e in hints} == {
                    opaque_id("navreq", "reh_not_dispatched", f"denied_{i}") for i in range(len(denied))}
                assert all(e["task_id"] is None and e["payload"]["reason"] == "intent_only"
                           and e["payload"]["dispatch_requested"] is False for e in hints)
                assert not ctrl.commands[mark:] and state.mutex_lock.is_idle
                print("Guidance: 6/6 invalid replies remained hints, no navigation command")
                args = dict(**kiosk, session_id="reh_guide", event_id="reh_guide_turn")
                # Replay the very same authorized envelope over HTTP to test Hub idempotence.
                with patch.object(d_bridge, "push_nav_request", wraps=d_bridge.push_nav_request) as sent:
                    metrics.record(**args, guide_turn=metrics.begin_guide(**args), route="rag_llm",
                                   assistant_text=kiosk_ack, elapsed_ms=2400.0)
                    sent.assert_called_once()
                    request = sent.call_args.args[0]
                assert request["payload"]["dispatch_requested"] is True
                assert d_bridge.push_nav_request(request)
                assert await asyncio.to_thread(d_bridge.flush, timeout=6.0)
                assert d_bridge.failed_count == 0 and d_bridge.dropped_count == 0
                _assert_receipts(ctrl.commands[mark:], receipts(), [("cmd.goto_poi", None)])
                guide = ctrl.commands[mark][1]
                assert guide["poi_id"] == "self_checkin" and guide["auto_return_origin"] is True
                await _wait_until(lambda: state.mutex_lock.is_idle and ctrl.nav is None and backend.ready() is None
                                  and ("ARRIVED", "welcome_origin") in navigation(guide["task_id"]), timeout=20.0)
                assert navigation(guide["task_id"]) == round_trip("self_checkin")
                print("Dialogue: authenticated duplicate requests, one kiosk round trip, missing first audio excluded")
                await _wait_until(lambda: state.robot_gateway.state.active_mode == "IDLE"
                                  and state.mutex_lock.is_idle and backend.ready() is None)
                mark = len(ctrl.commands)

                async def say(number, text):
                    turn_args = dict(session_id="reh_confirm", event_id=f"reh_confirm_{number}",
                                     user_text=text, normalized_text=text)
                    turn = metrics.begin_guide(**turn_args)
                    metrics.record(**turn_args, route="business", guide_turn=turn,
                                   assistant_text=turn.reply or "请重新说明。", elapsed_ms=100)
                    assert await asyncio.to_thread(d_bridge.flush, timeout=6.0)
                    assert d_bridge.failed_count == d_bridge.dropped_count == 0
                    return turn.reply

                assert "确认去前台" in await say(1, "带我去前台办入住吧。")
                await say(2, "好的")
                await say(3, "确认去前台")
                assert "确认去前台" in await say(4, "带我去前台办入住吧。")
                await say(5, "确认去洗手间")
                assert "确认去前台" in await say(6, "带我去前台办入住吧。")
                assert not ctrl.commands[mark:] and state.mutex_lock.is_idle
                await say(7, "确认去前台")
                await say(7, "确认去前台")
                _assert_receipts(ctrl.commands[mark:], receipts(), [("cmd.goto_poi", None)])
                confirmed = ctrl.commands[mark][1]
                assert confirmed["poi_id"] == "front_desk" and confirmed["auto_return_origin"] is True
                await _wait_until(lambda: state.mutex_lock.is_idle and ctrl.nav is None and backend.ready() is None
                                  and ("ARRIVED", "welcome_origin") in navigation(confirmed["task_id"]), timeout=20.0)
                assert navigation(confirmed["task_id"]) == round_trip("front_desk")
                assert len(ctrl.commands) == mark + 1
                confirm_events = [e for e in state.db.list_events(event_type="nav_task_event", source_module="module_d")
                                  if e["session_id"] == opaque_id("d_session", "reh_confirm")]
                assert len(confirm_events) == 4
                assert {e["event_id"] for e in confirm_events if e["task_id"] is None
                        and e["payload"]["reason"] == "intent_only" and not e["payload"]["dispatch_requested"]} == {
                            opaque_id("navreq", "reh_confirm", f"reh_confirm_{n}") for n in (1, 4, 6)}
                assert [e["event_id"] for e in confirm_events if e["task_id"] == confirmed["task_id"]
                        and e["payload"]["dispatch_requested"]] == [opaque_id("navreq", "reh_confirm", "reh_confirm_7")]
                print("Confirmation: generic, stale and wrong target blocked; once confirmed, one accepted front desk round trip")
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
                mark = len(ctrl.commands)
                await _wait_until(state.robot_gateway.business_ready)
                s_fail_r = await hub_client.post(
                    "/api/checkin/sessions",
                    headers=mgr_headers,
                    json={"start_request_id": "reh_chk_fail", "arrival_source": "simulated_arrival", "lang": "zh"},
                )
                assert s_fail_r.status_code == 200
                s_fail = s_fail_r.json()["session"]
                assert s_fail["current_state"] == "ARRIVED"
                for nxt in ("WAIT_ID", "ERR_RETRY", "WAIT_ID", "ERR_RETRY"):
                    res = await hub_client.post(
                        f"/api/checkin/sessions/{s_fail['session_id']}/transition",
                        headers=mgr_headers,
                        json={"target_state": nxt, "request_id": f"step-{s_fail['version']}",
                              "expected_version": s_fail["version"], "proof_source": "simulated_kiosk"},
                    )
                    assert res.status_code == 200
                    s_fail = res.json()["session"]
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
                        json={},
                    )
                ).status_code == 200
                _assert_receipts(ctrl.commands[mark:], receipts(), [
                    ("cmd.checkin_gesture", step) for step in
                    ("ARRIVED", "WAIT_ID", "ERR_RETRY", "WAIT_ID", "ERR_ESCALATE_HUMAN")
                ])

                mark = len(ctrl.commands)
                await _wait_until(state.robot_gateway.business_ready)
                s_ok_r = await hub_client.post(
                    "/api/checkin/sessions",
                    headers=mgr_headers,
                    json={"start_request_id": "reh_chk_ok", "arrival_source": "simulated_arrival", "lang": "ko"},
                )
                assert s_ok_r.status_code == 200
                s_ok = s_ok_r.json()["session"]
                assert s_ok["current_state"] == "ARRIVED"
                for nxt in ("WAIT_ID", "WAIT_FACE", "ISSUE_CARD", "DONE"):
                    tr = await hub_client.post(
                        f"/api/checkin/sessions/{s_ok['session_id']}/transition",
                        headers=mgr_headers,
                        json={"target_state": nxt, "request_id": f"step-{s_ok['version']}",
                              "expected_version": s_ok["version"], "proof_source": "simulated_kiosk"},
                    )
                    assert tr.status_code == 200
                    s_ok = tr.json()["session"]
                assert s_ok["ota_triggered"] is True and s_ok["guidance_outcome"] == "completed_verified"
                scr_ko = (await hub_client.get("/api/screen/state")).json()
                assert scr_ko["action"] == "SHOW_OTA_QR" and scr_ko["lang"] == "ko"
                _assert_receipts(ctrl.commands[mark:], receipts(), [
                    ("cmd.checkin_gesture", step) for step in ("ARRIVED", "WAIT_ID", "WAIT_FACE", "ISSUE_CARD", "DONE")
                ])
                assert state.mutex_lock.is_idle and backend.ready() is None
                print("Check-in: 10/10 gestures accepted and completed, escalation and OTA confirmed")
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
                policy = wl_r.json()["whitelist"]
                assert policy["last_sync_cmd_id"] == wl_r.json()["cmd_id"]
                assert ctrl.journal.policy() == {key: policy[key] for key in ("guest_floors", "staff_floors", "updated_at")}
                # Unauthorized floor blocked locally on Module A
                assert ctrl.elevator("elv_reh_block", "guest", 18, "CALLING_ELEVATOR") is False
                # Authorized floor allowed and finishes
                assert ctrl.elevator("elv_reh_ok", "guest", 12, "CALLING_ELEVATOR") is True
                assert ctrl.elevator("elv_reh_ok", "guest", 12, "ARRIVED_FLOOR") is True
                assert ctrl.elevator("elv_reh_ok", "guest", 12, "EXITING_RETURNING") is True
                await _wait_until(
                    lambda: {("elv_reh_block", "WHITELIST_BLOCKED"), ("elv_reh_ok", "EXITING_RETURNING")}
                    <= {(e["task_id"], e["payload"]["phase"]) for e in state.db.list_events(event_type="elevator_task_event")}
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

                async def check_dialogue(muted):
                    response = await d_client.get("/api/control/proactive-mute")
                    assert response.status_code == 200
                    control = response.json()
                    assert control["program_id"] == prog_payload["program_id"]
                    assert control["proactive_muted"] is muted
                    assert control["reason"] == ("program_performing" if muted else "program_ended")

                # Pass 1: obstacle at 1.5m blocks dance
                mark = len(ctrl.commands)
                intro = [("cmd.play_tts", 0), ("cmd.check_clearance_2m", None)]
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
                assert run_blk["min_obstacle_m"] == 1.5 and run_blk["clearance_ok"] is False
                _assert_receipts(ctrl.commands[mark:], receipts(), intro)
                assert state.mutex_lock.is_idle and not d_server.control_state.proactive_muted
                assert "dialogue_restore_unconfirmed" not in (run_blk["error"] or "")
                await check_dialogue(False)

                # Pass 2: obstacle cleared to 2.5m -> completes & restores mutex/mute
                mark = len(ctrl.commands)
                clearance_m[0] = 2.5
                r_ok = await hub_client.post(
                    "/api/programs/prog_reh_01/start",
                    headers=mgr_headers,
                    json={"trigger_source": "manual", "time_scale": 0.4},
                )
                assert r_ok.status_code == 200
                assert d_server.control_state.proactive_muted and not state.mutex_lock.can_claim_pms_task()
                await check_dialogue(True)
                run_ok = await hub_app.state.program_runner.wait_for_run(
                    r_ok.json()["run"]["run_id"], timeout=20.0
                )
                assert run_ok is not None and run_ok["status"] == "COMPLETED", run_ok
                assert run_ok["clearance_ok"] is True and run_ok["min_obstacle_m"] == 2.5
                _assert_receipts(ctrl.commands[mark:], receipts(), intro + [
                    ("cmd.play_dance", 1), ("cmd.play_tts", 2), ("cmd.play_action", 2),
                ])
                assert ctrl.commands[-1][1]["action_id"] == "photo_pose"
                countdown = [e["payload"]["countdown_sec"] for e in reversed(state.db.list_events(event_type="ui_screen_action"))
                             if e["payload"]["action"] == "SHOW_COUNTDOWN"]
                assert countdown == [3, 2, 1] and state.screen_state["action"] == "IDLE"
                await check_dialogue(False)
                assert state.mutex_lock.is_idle and backend.ready() is None
                print("Program: 1.5m blocked before dance, 2.5m passed, 4/4 actions completed, countdown 3-2-1")

                # Dashboard KPI verification + E-STOP endpoint
                summary = (await hub_client.get("/api/dashboard/summary", headers=mgr_headers)).json()
                # Invalid replies count as turns, never as extra trips or first-audio samples.
                assert len(denied) == 6
                assert summary["kpis"]["total_dialogue_turns"] == 4 + len(denied) + 1 + 7
                assert summary["dialogue_stats"]["by_lang"] == {"zh": 9 + len(denied), "en": 1, "ja": 1, "ko": 1}
                assert summary["kpis"]["avg_response_ms"] == 350.0
                wake = summary["dialogue_stats"]["first_audio"]
                assert set(wake["by_lang"]) == {"zh", "en", "ja", "ko"}
                for group in [wake["overall"], *wake["by_lang"].values()]:
                    assert group["turns"] == group["samples"] == group["within_2s"] == 0
                    assert group["mean_ms"] is group["p95_ms"] is group["within_2s_pct"] is None
                assert summary["kpis"]["nav_total_terminal"] == summary["kpis"]["nav_arrived_count"] == 3
                assert summary["pms_summary"]["vip_welcome_count"] == 1
                assert summary["kpis"]["nav_success_rate"] == 100.0
                mark = len(ctrl.commands)
                start_stop = await hub_client.post(
                    "/api/programs/prog_reh_01/start", headers=mgr_headers,
                    json={"trigger_source": "manual", "time_scale": 0.4},
                )
                assert start_stop.status_code == 200
                await _wait_until(lambda: ctrl.action is not None and ctrl.action["item_index"] == 1)
                interrupted = ctrl.action["cmd_id"]
                estop_r = await hub_client.post(
                    "/api/robot/estop",
                    headers=mgr_headers,
                    json={"reason": "rehearsal_estop_check"},
                )
                assert estop_r.status_code == 200 and estop_r.json()["robot_notified"] is True
                assert estop_r.json()["program_stopped"] is True
                stopped = await state.program_runner.wait_for_run(start_stop.json()["run"]["run_id"])
                assert stopped["status"] == "STOPPED" and "estop_unconfirmed" not in (stopped["error"] or "")
                await _wait_until(lambda: ctrl.journal.stopped() and state.robot_gateway.state.estop is True
                                  and state.mutex_lock.current_lease() is not None
                                  and state.mutex_lock.current_lease().priority == TaskPriority.ESTOP_FAULT
                                  and any(e["payload"].get("cmd_id") == interrupted
                                          and e["payload"].get("action_status") == "ABORTED" for e in receipts()))
                commands = ctrl.commands[mark:]
                stop_count = sum(kind == "cmd.estop" for kind, _, _ in commands)
                assert stop_count == 1
                await _wait_until(lambda: all(
                    state.robot_gateway._cmd_records[payload["cmd_id"]].ack == ack
                    for kind, payload, ack in commands if kind == "cmd.estop"
                ))
                _assert_receipts(commands, receipts(), intro + [
                    ("cmd.play_dance", 1), ("cmd.estop", None),
                ], aborted=interrupted)
                assert backend.safe_pose and ctrl.action is None and not d_server.control_state.proactive_muted
                assert "dialogue_restore_unconfirmed" not in (stopped["error"] or "")
                await check_dialogue(False)
                assert not any(alert["code"] == "D_RESTORE_UNCONFIRMED" for alert in state.db.list_alerts())
                print("D callbacks: matched program ID and mute state, restored after clearance block, completion and E-STOP")
                print(f"E-STOP: {stop_count} accepted, dance ABORTED, P0 latched, D unmuted")
                results.append(
                    {"track": "Track 6 (Challenge 4 + P2)", "status": "PASS", "ms": round((time.monotonic() - t0) * 1000)}
                )
        finally:
            for task in (ctrl_tick_task, ctrl_session_task):
                if task is not None:
                    task.cancel()
                    with suppress(asyncio.CancelledError):
                        await task
            ctrl.__exit__(None, None, None)
            # Keep B and the D hooks available until Hub's pollers and runner have joined.
            hub_server.should_exit = True
            try:
                await asyncio.wait_for(hub_task, timeout=10.0)
            finally:
                b_server.should_exit = True
                await asyncio.to_thread(ota_mgr.close)
                await asyncio.to_thread(d_bridge.stop)
                await asyncio.to_thread(d_server.stop)
                await asyncio.wait_for(b_task, timeout=6.0)

    return results


def main() -> int:
    results = asyncio.run(run_rehearsal())
    print("\n=== 嘉兴南湖雷迪森酒店赛题 · M7 离线仿真彩排（四语时延为样例数据） ===")
    for row in results:
        print(f"  [{row['status']}] {row['track']} ({row['ms']} ms)")
    passed = all(r["status"] == "PASS" for r in results) and len(results) == 6
    print(f"Summary: {sum(r['status'] == 'PASS' for r in results)}/{len(results)} tracks PASSED\n")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.addaudithook(loopback_only)
    raise SystemExit(main())
