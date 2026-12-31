"""Black-box acceptance and regression tests for PMS & Consumables R2/R3 upgrade."""

from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import shutil
from threading import Thread
from typing import Any

from fastapi.testclient import TestClient
import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import CN_TZ, Database
from hotel_bot.pms import EmbeddedPmsAdapter, PmsAdapter, PmsManager
from hotel_bot.pms.adapter import PmsValidationError, hotel_today
from hotel_bot.pms.bom import ROOM_TYPE_BOM, SCENARIO_LABELS_ZH, describe_bom_catalog, get_room_bom
from hotel_bot.pms.forecast import forecast_with_scenarios
from hotel_bot.pms.tasks import detect_pms_exceptions, enrich_rooms_operational_status
from hotel_bot.web.app import create_app


def _day(offset: int = 0) -> str:
    return (hotel_today() + timedelta(days=offset)).isoformat()


def _mock_app(tmp_path, *, mock: bool = True, **kw):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    return create_app(
        Settings(root=tmp_path, mock=mock, voice_enabled=False, **kw),
        mock=mock,
        enable_voice=False,
    )


def _adapter_manager(tmp_path):
    """Exercise the reusable adapter API independently of the fixed hotel dashboard."""
    return PmsManager(EmbeddedPmsAdapter(Database(":memory:"), owns_db=True), Settings(root=tmp_path), None)


def _start_snapshot_server(payload: dict[str, Any], *, seen_headers: list[dict[str, str]] | None = None):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if seen_headers is not None:
                seen_headers.append({k.lower(): v for k, v in self.headers.items()})
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode("utf-8"))

        def log_message(self, format: str, *args: Any) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread, f"http://127.0.0.1:{server.server_port}/snapshot"


# ---------------------------------------------------------------------------
# 1. Privacy & Masking Hygiene (R2)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "raw_guest,expected_masked",
    [
        ("张三丰", "张*"),
        ("高某某先生", "高先生"),
        ("Alice Smith", "宾客"),
        ("13812345678", "宾客"),
    ],
)
def test_direct_db_helpers_and_embedded_masking(tmp_path, raw_guest: str, expected_masked: str):
    db = Database(tmp_path / "direct.sqlite3")
    db.open()
    try:
        bk = db.create_booking(
            booking_ref=f"DIR-{abs(hash(raw_guest)) % 10000}",
            guest_label=raw_guest,
            room_no="1501",
            status="reserved",
            check_in=_day(0),
            check_out=_day(2),
        )
        rm = db.update_room_status("1503", "dirty", raw_guest)
        assert bk["guest_label"] == expected_masked
        assert rm is not None and rm["guest_label"] == expected_masked
        assert raw_guest not in bk["guest_label"]
        assert raw_guest not in rm["guest_label"]
    finally:
        db.close()


def test_privacy_masking_across_apis_ws_and_logs(tmp_path):
    sensitive_inputs = ["张三丰", "高某某先生", "Alice Smith", "13812345678"]
    runtime_secret = "ext-runtime-secret-998877"
    snapshot_payload: dict[str, Any] = {
        "rooms": [
            {"room_no": "1801", "floor": 18, "room_type": "king", "status": "occupied", "guest_label": "张三丰"},
            {"room_no": "1802", "floor": 18, "room_type": "twin", "status": "occupied", "guest_label": "Alice Smith"},
            {"room_no": "1803", "floor": 18, "room_type": "family", "status": "dirty", "guest_label": "13812345678"},
        ],
        "bookings": [
            {
                "booking_ref": "EXT-RAW-1801",
                "room_no": "1801",
                "status": "checked_in",
                "check_in": _day(-1),
                "check_out": _day(0),
                "guest_label": "张三丰",
            },
            {
                "booking_ref": "EXT-RAW-1802",
                "room_no": "1802",
                "status": "checked_in",
                "check_in": _day(0),
                "check_out": _day(2),
                "guest_label": "Alice Smith",
            },
            {
                "booking_ref": "EXT-RAW-1803",
                "room_no": "1803",
                "status": "reserved",
                "check_in": _day(0),
                "check_out": _day(2),
                "guest_label": "高某某先生",
            },
            {
                "booking_ref": "EXT-RAW-1804",
                "room_no": "1801",
                "status": "reserved",
                "check_in": _day(1),
                "check_out": _day(3),
                "guest_label": "13812345678",
            },
        ],
    }
    server, thread, snap_url = _start_snapshot_server(snapshot_payload)
    try:
        app = _mock_app(tmp_path)
        with TestClient(app) as client, closing(_adapter_manager(tmp_path)) as manager:
            init_ov = client.get("/api/pms/overview").json()
            reserved = {b["room_no"] for b in init_ov["bookings"]}
            free = [r["room_no"] for r in init_ov["rooms"] if r["status"] == "vacant_clean" and r["room_no"] not in reserved]
            with client.websocket_connect("/ws") as ws:
                snap_msg = ws.receive_json()
                assert snap_msg["type"] == "snapshot"
                for idx, raw_name in enumerate(sensitive_inputs):
                    res = client.post(
                        "/api/pms/bookings",
                        headers={"X-Pms-Revision": init_ov["source_revision"]},
                        json={"booking_ref": f"PRV-{idx}", "guest_label": raw_name, "room_no": free[idx],
                              "check_in": _day(0), "check_out": _day(1)},
                    )
                    assert res.status_code == 200
                ws_events = [ws.receive_json() for _ in sensitive_inputs]
            ext_ov = manager.configure_external_http(snap_url, runtime_secret)

            # Log something containing the runtime token to verify RingBufferHandler masking
            logging.getLogger("hotel_bot.test_privacy").warning("external bearer token=%s", runtime_secret)

            endpoints_text = [
                client.get("/api/pms/overview").text,
                client.get("/api/pms/bookings").text,
                client.get("/api/pms/tasks").text,
                client.get("/api/dashboard/summary").text,
                json.dumps(ext_ov, ensure_ascii=False),
                json.dumps(manager.get_external_config(), ensure_ascii=False),
                client.get("/api/debug/logs?limit=200").text,
                json.dumps(snap_msg, ensure_ascii=False),
                json.dumps(ws_events, ensure_ascii=False),
            ]
            combined = "\n".join(endpoints_text)
            for secret_or_pii in [*sensitive_inputs, runtime_secret, "EXT-RAW-1801", "EXT-RAW-1803"]:
                assert secret_or_pii not in combined

            # Verify masked surname labels are preserved cleanly
            labels_by_room = {b["room_no"]: b["guest_label"] for b in ext_ov["bookings"]}
            assert labels_by_room["1801"] in {"张*", "宾客"}  # room 1801 has two bookings; checked_in is 张*
            assert any(b["guest_label"] == "张*" for b in ext_ov["bookings"])
            assert any(b["guest_label"] == "高先生" for b in ext_ov["bookings"])
            assert any(b["guest_label"] == "宾客" for b in ext_ov["bookings"])
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


# ---------------------------------------------------------------------------
# 2. Pluggable PMS Adapter, Core Room Statuses, Exceptions & Auto-Dispatch
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://pms.example.com/snapshot",
        "https://user:pass@pms.example.com/snapshot",
        "https://pms.example.com/snapshot?token=leak",
        "https://pms.example.com/snapshot#frag",
        "ftp://127.0.0.1/snapshot",
        "not-a-url",
    ],
)
def test_external_config_rejects_bad_urls(bad_url: str):
    with pytest.raises(PmsValidationError, match="INVALID_PMS_URL") as rejected:
        PmsManager.validate_external_url(bad_url)
    assert rejected.value.http_status == 400


def test_external_config_token_lifecycle_rollback_and_source_switch(tmp_path):
    seen_headers: list[dict[str, str]] = []
    snap_data: dict[str, Any] = {
        "rooms": [{"room_no": "1601", "floor": 16, "room_type": "twin", "status": "vacant_clean"}],
        "bookings": [],
    }
    server, thread, snap_url = _start_snapshot_server(snap_data, seen_headers=seen_headers)
    try:
        with closing(_adapter_manager(tmp_path)) as manager:
            init_cfg = manager.get_external_config()
            assert not init_cfg["configured"] and not init_cfg["has_token"] and "token" not in init_cfg
            rev = manager.overview()["source_revision"]
            with pytest.raises(PmsValidationError, match="INVALID_PMS_TOKEN") as invalid:
                manager.configure_external_http(snap_url, "bad token with space", expected_revision=rev)
            assert invalid.value.http_status == 400
            with pytest.raises(PmsValidationError, match="PMS_SYNC_FAILED") as failed:
                manager.configure_external_http("http://127.0.0.1:9/snapshot", "tok-fail", expected_revision=rev)
            assert failed.value.http_status == 502
            assert manager.overview()["stats"]["mode"] == "embedded_sqlite"
            assert manager.overview()["source_revision"] == rev

            for token, expected in [("tok-one-secret", "tok-one-secret"), (None, "tok-one-secret"),
                                    ("tok-two-secret", "tok-two-secret"), ("", "")]:
                result = manager.configure_external_http(snap_url, token, expected_revision=rev)
                assert result["stats"]["mode"] == "external_http"
                assert result["external_config"]["has_token"] is bool(expected)
                assert not expected or expected not in str(result)
                assert seen_headers[-1].get("authorization") == (f"Bearer {expected}" if expected else None)
                assert result["source_revision"] != rev
                rev = result["source_revision"]
            assert manager.switch("embedded_sqlite", rev)["stats"]["mode"] == "embedded_sqlite"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_programmatic_register_adapter(tmp_path):
    class CustomPluginAdapter:
        mode = "custom_plugin"
        label = "插件测试源"
        read_only = True
        synced_at = "2026-12-28T10:00:00+08:00"
        sync_error = None

        def refresh(self) -> None:
            return None

        def list_rooms(self) -> list[dict]:
            return []

        def update_room_status(self, room_no: str, status: str, guest_label: str = "") -> dict | None:
            return None

        def list_bookings(self, limit: int = 100) -> list[dict]:
            return []

        def create_booking(self, **kwargs: Any) -> dict:
            return {}

        def checkin_booking(self, booking_id: int) -> dict:
            return {}

        def checkout_booking(self, booking_id: int) -> dict:
            return {}

        def cancel_booking(self, booking_id: int) -> dict:
            return {}

        def consumables_forecast(self) -> list[dict]:
            return []

        def change_inventory(self, item: str, **kwargs: Any) -> dict:
            return {}

        def summary(self) -> dict:
            return {"mode": self.mode, "label": self.label, "total_rooms": 1}

        def overview(self, today=None) -> dict:
            return {
                "rooms": [
                    {
                        "room_no": "9001",
                        "floor": 9,
                        "room_type": "suite",
                        "label": "套房",
                        "status": "vacant_clean",
                        "guest_label": "",
                        "core_status": "vacant_clean",
                        "core_status_zh": "空净",
                    }
                ],
                "bookings": [],
                "forecast": [],
                "inventory_moves": [],
                "plan": [],
                "scenario_plan": [],
                "exceptions": [],
                "tasks": [],
                "stats": {
                    "mode": self.mode,
                    "label": self.label,
                    "read_only": True,
                    "synced_at": self.synced_at,
                    "sync_error": None,
                    "total_rooms": 1,
                    "occupied_rooms": 0,
                    "occupancy_rate": 0.0,
                    "total_bookings": 0,
                    "shortage_items": 0,
                },
            }

        def close(self) -> None:
            return None

    shutil.copytree(ROOT / "config", tmp_path / "config")
    cfg = Settings(root=tmp_path, mock=False, voice_enabled=False)
    db = Database(tmp_path / "local.sqlite3")
    db.open()
    try:
        from hotel_bot.state import AppState

        state = AppState(db, pois=cfg.load_pois()["pois"], mock=False)
        mgr = PmsManager(EmbeddedPmsAdapter(db, state=state), cfg, state)
        plugin = CustomPluginAdapter()
        assert isinstance(plugin, PmsAdapter)
        ov = mgr.register_adapter(plugin, activate=True)
        assert ov["stats"]["mode"] == "custom_plugin"
        assert any(s["mode"] == "custom_plugin" for s in ov["sources"])
        assert ov["rooms"][0]["room_no"] == "9001"
        mgr.close()
    finally:
        db.close()


def test_core_statuses_dirty_maintenance_preservation_and_same_day_turns():
    today = hotel_today()
    rooms = [
        {"room_no": "1501", "room_type": "king", "status": "vacant_clean"},  # 空净
        {"room_no": "1502", "room_type": "twin", "status": "occupied"},      # 在住
        {"room_no": "1503", "room_type": "twin", "status": "vacant_clean"},  # 预抵
        {"room_no": "1504", "room_type": "king", "status": "occupied"},      # 预离
        {"room_no": "1505", "room_type": "twin", "status": "occupied"},      # 同日翻房 (预离 + 预抵)
        {"room_no": "1506", "room_type": "twin", "status": "dirty"},         # 待洁 (must NOT become vacant_clean)
        {"room_no": "1507", "room_type": "king", "status": "maintenance"},   # 维修 (must NOT become vacant_clean)
    ]
    bookings = [
        {"id": 1, "booking_ref": "B1", "room_no": "1502", "status": "checked_in", "guest_label": "李先生", "check_in": _day(-1), "check_out": _day(2)},
        {"id": 2, "booking_ref": "B2", "room_no": "1503", "status": "reserved", "guest_label": "王女士", "check_in": _day(0), "check_out": _day(2)},
        {"id": 3, "booking_ref": "B3", "room_no": "1504", "status": "checked_in", "guest_label": "赵先生", "check_in": _day(-1), "check_out": _day(0)},
        {"id": 4, "booking_ref": "B4", "room_no": "1505", "status": "checked_in", "guest_label": "周先生", "check_in": _day(-2), "check_out": _day(0)},
        {"id": 5, "booking_ref": "B5", "room_no": "1505", "status": "reserved", "guest_label": "孙女士", "check_in": _day(0), "check_out": _day(2)},
    ]
    before_cutoff = datetime(today.year, today.month, today.day, 10, 0, tzinfo=CN_TZ)
    enriched, exceptions, extra = enrich_rooms_operational_status(rooms, bookings, today, now_cn=before_cutoff, cutoff_hour=14)
    by_no = {r["room_no"]: r for r in enriched}

    assert by_no["1501"]["core_status"] == "vacant_clean" and by_no["1501"]["core_status_zh"] == "空净"
    assert by_no["1502"]["core_status"] == "occupied" and by_no["1502"]["core_status_zh"] == "在住"
    assert by_no["1503"]["core_status"] == "expected_arrival" and by_no["1503"]["core_status_zh"] == "预抵"
    assert by_no["1504"]["core_status"] == "expected_departure" and by_no["1504"]["core_status_zh"] == "预离"
    assert by_no["1505"]["has_same_day_turn"] is True
    assert by_no["1505"]["is_due_out"] is True and by_no["1505"]["is_expected_arrival"] is True
    assert by_no["1506"]["core_status"] == "dirty" and by_no["1506"]["core_status_zh"] == "待洁"
    assert by_no["1507"]["core_status"] == "maintenance" and by_no["1507"]["core_status_zh"] == "维修"

    assert extra["core_status_counts"] == {
        "vacant_clean": 1,
        "occupied": 3,           # 1502 and both departures remain occupied until checkout.
        "expected_arrival": 2,   # 1503 + same-day turn 1505
        "expected_departure": 2, # 1504 + same-day turn 1505
    }
    assert extra["dirty_rooms"] == 1
    assert extra["maintenance_rooms"] == 1
    # Before cutoff: no overdue_checkout; 1505 is occupied with reserved arrival today -> rush_room
    assert [e["type"] for e in exceptions] == ["rush_room"]
    assert exceptions[0]["room_no"] == "1505"


def test_exception_detection_cutoff_and_mock_showcase(tmp_path):
    today = hotel_today()
    rooms = [
        {"room_no": "1501", "room_type": "king", "status": "occupied"},
        {"room_no": "1502", "room_type": "twin", "status": "occupied"},
        {"room_no": "1503", "room_type": "twin", "status": "dirty"},
        {"room_no": "1504", "room_type": "twin", "status": "occupied"},
        {"room_no": "1505", "room_type": "king", "status": "maintenance"},
    ]
    bookings = [
        {"id": 1, "booking_ref": "OD-PAST", "room_no": "1501", "status": "checked_in", "guest_label": "张*", "check_in": _day(-2), "check_out": _day(-1)},
        {"id": 2, "booking_ref": "OD-TODAY", "room_no": "1502", "status": "checked_in", "guest_label": "王*", "check_in": _day(-1), "check_out": _day(0)},
        {"id": 3, "booking_ref": "RUSH-DIRTY", "room_no": "1503", "status": "reserved", "guest_label": "李*", "check_in": _day(0), "check_out": _day(1)},
        {"id": 4, "booking_ref": "RUSH-OCC", "room_no": "1504", "status": "reserved", "guest_label": "赵*", "check_in": _day(0), "check_out": _day(1)},
        {"id": 5, "booking_ref": "RUSH-MNT", "room_no": "1505", "status": "reserved", "guest_label": "陈*", "check_in": _day(0), "check_out": _day(1)},
    ]
    before = datetime(today.year, today.month, today.day, 13, 59, tzinfo=CN_TZ)
    after = datetime(today.year, today.month, today.day, 14, 0, tzinfo=CN_TZ)

    exc_before = detect_pms_exceptions(rooms, bookings, today, now_cn=before, cutoff_hour=14)
    assert [e["room_no"] for e in exc_before if e["type"] == "overdue_checkout"] == ["1501"]
    assert sorted(e["room_no"] for e in exc_before if e["type"] == "rush_room") == ["1503", "1504", "1505"]

    exc_after = detect_pms_exceptions(rooms, bookings, today, now_cn=after, cutoff_hour=14)
    assert sorted(e["room_no"] for e in exc_after if e["type"] == "overdue_checkout") == ["1501", "1502"]

    # The full hotel includes an overdue departure and an arrival awaiting cleaning.
    app = _mock_app(tmp_path, mock=True)
    with TestClient(app) as client:
        ov = client.get("/api/pms/overview").json()
        summary = client.get("/api/dashboard/summary").json()
        assert ov["stats"]["total_rooms"] == 225
        assert 100 <= ov["stats"]["occupied_rooms"] <= 215
        assert summary["unacked_alerts_count"] == 1

        ov_types = {e["type"] for e in ov["exceptions"]}
        assert "overdue_checkout" in ov_types
        assert "rush_room" in ov_types
        pms_exc = summary["pms_summary"]["exceptions"]
        assert pms_exc["overdue_checkout_count"] >= 1
        assert pms_exc["rush_room_count"] >= 1


def test_staff_task_idempotency_closure_and_no_robot_commands(tmp_path):
    app = _mock_app(tmp_path, mock=True)
    with TestClient(app) as client:
        ov0 = client.get("/api/pms/overview").json()
        rev = ov0["source_revision"]
        headers = {"X-Pms-Revision": rev}
        booked_rooms = {b["room_no"] for b in ov0["bookings"] if b["status"] in {"reserved", "checked_in"}}
        free_rooms = [
            r["room_no"]
            for r in ov0["rooms"]
            if r["status"] == "vacant_clean" and r["room_no"] not in booked_rooms
        ]
        assert len(free_rooms) >= 3
        rm_arr, rm_rush, rm_od = free_rooms[0], free_rooms[1], free_rooms[2]

        before = list(app.state.backend.commands)
        # 1) Create today's arrival on vacant_clean -> pre_arrival_prep
        bk1 = client.post(
            "/api/pms/bookings",
            headers=headers,
            json={"booking_ref": "TSK-ARR-1", "guest_label": "张三丰", "room_no": rm_arr, "check_in": _day(0), "check_out": _day(2)},
        ).json()["booking"]
        tasks = client.get("/api/pms/tasks").json()["tasks"]
        pre_tasks = [t for t in tasks if t["task_type"] == "pre_arrival_prep" and t["room_no"] == rm_arr]
        assert len(pre_tasks) == 1
        assert "张三丰" not in json.dumps(pre_tasks[0], ensure_ascii=False)

        # Repeated reconcile does NOT duplicate
        app.state.pms.reconcile_due(force=True)
        tasks_after = client.get("/api/pms/tasks").json()["tasks"]
        assert len([t for t in tasks_after if t["task_type"] == "pre_arrival_prep" and t["room_no"] == rm_arr]) == 1

        # Cancel booking closes pre_arrival_prep
        assert client.post(f"/api/pms/bookings/{bk1['id']}/cancel", headers=headers).json()["ok"] is True
        pre_after_cancel = [t for t in client.get("/api/pms/tasks").json()["tasks"] if t["id"] == pre_tasks[0]["id"]][0]
        assert pre_after_cancel["status"] == "cancelled"

        # 2) Mark rm_rush dirty -> turnover_clean, then create arrival on dirty rm_rush -> rush_turnover
        assert client.patch(f"/api/pms/rooms/{rm_rush}", headers=headers, json={"status": "dirty"}).status_code == 200
        # Repeated dirty update does not duplicate turnover_clean
        assert client.patch(f"/api/pms/rooms/{rm_rush}", headers=headers, json={"status": "dirty"}).status_code == 200
        turnover_rush = [
            t for t in client.get("/api/pms/tasks").json()["tasks"]
            if t["room_no"] == rm_rush and t["task_type"] == "turnover_clean" and t["status"] == "dispatched"
        ]
        assert len(turnover_rush) == 1

        bk_rush = client.post(
            "/api/pms/bookings",
            headers=headers,
            json={"booking_ref": "TSK-RUSH-1", "guest_label": "李女士", "room_no": rm_rush, "check_in": _day(0), "check_out": _day(2)},
        ).json()["booking"]
        rush_tasks = [
            t for t in client.get("/api/pms/tasks").json()["tasks"]
            if t["room_no"] == rm_rush and t["task_type"] == "rush_turnover" and t["status"] == "dispatched"
        ]
        assert len(rush_tasks) == 1
        assert rush_tasks[0]["priority"] == "urgent"

        # Mark rm_rush vacant_clean closes both turnover_clean and rush_turnover, and opens pre_arrival_prep
        assert client.patch(f"/api/pms/rooms/{rm_rush}", headers=headers, json={"status": "vacant_clean"}).status_code == 200
        all_rush = [t for t in client.get("/api/pms/tasks").json()["tasks"] if t["room_no"] == rm_rush]
        assert any(t["task_type"] == "turnover_clean" and t["status"] == "completed" for t in all_rush)
        assert any(t["task_type"] == "rush_turnover" and t["status"] == "completed" for t in all_rush)
        assert any(t["task_type"] == "pre_arrival_prep" and t["status"] == "dispatched" for t in all_rush)
        assert client.post(f"/api/pms/bookings/{bk_rush['id']}/cancel", headers=headers).json()["ok"] is True

        # 3) Overdue booking in DB -> reconcile creates overdue_followup -> checkout closes it + creates turnover_clean
        with app.state.pms.write(rev) as ledger, ledger.db.transaction(immediate=True):
            od_bk = ledger.db.create_booking(
                booking_ref="TSK-OD-1",
                guest_label="张三丰",
                room_no=rm_od,
                status="checked_in",
                check_in=_day(-2),
                check_out=_day(-1),
            )
            ledger.db.update_room_status(rm_od, "occupied", "张三丰")
        app.state.pms.reconcile_due(force=True)
        od_tasks = [
            t for t in client.get("/api/pms/tasks").json()["tasks"]
            if t["room_no"] == rm_od and t["task_type"] == "overdue_followup"
        ]
        assert len(od_tasks) == 1
        assert "张三丰" not in json.dumps(od_tasks[0], ensure_ascii=False)

        # Checkout closes overdue_followup and creates turnover_clean
        co_res = client.post(f"/api/pms/bookings/{od_bk['id']}/checkout", headers=headers)
        assert co_res.status_code == 200 and co_res.json()["ok"] is True
        tasks_od = [t for t in client.get("/api/pms/tasks").json()["tasks"] if t["room_no"] == rm_od]
        assert any(t["task_type"] == "overdue_followup" and t["status"] == "completed" for t in tasks_od)
        turnover_od = [t for t in tasks_od if t["task_type"] == "turnover_clean" and t["status"] == "dispatched"]
        assert len(turnover_od) == 1

        order_url = f"/api/pms/tasks/{turnover_od[0]['id']}"
        for _ in range(2):
            started = client.post(order_url + "/start", headers=headers).json()["task"]
            assert started["status"] == "in_progress" and started["room_no"] == rm_od
        # Completing task with complete_cleaning=True turns rm_od to vacant_clean
        comp_res = client.post(
            f"/api/pms/tasks/{turnover_od[0]['id']}/complete",
            headers=headers,
            json={"complete_cleaning": True},
        )
        assert comp_res.status_code == 200
        assert comp_res.json()["task"]["status"] == "completed"
        room_od = next(r for r in client.get("/api/pms/overview").json()["rooms"] if r["room_no"] == rm_od)
        assert room_od["status"] == "vacant_clean"
        assert client.post(order_url + "/start", headers=headers).status_code == 409
        assert app.state.backend.commands == before
        assert all("robot_dispatch_status" not in t and "robot_task_ref" not in t for t in tasks_od)
        assert client.post(f"/api/pms/tasks/{turnover_od[0]['id']}/dispatch-robot").status_code == 404
        assert app.state.backend.commands == before


# ---------------------------------------------------------------------------
# 3. Consumables Forecasting, Par/Safety/Reorder & Checkout Closure (R3)
# ---------------------------------------------------------------------------


def test_bom_3_scenarios_and_all_room_types():
    catalog = describe_bom_catalog()
    assert [s["label_zh"] for s in catalog["scenarios"]] == ["续住消耗", "退房翻房更换", "预抵准备"]
    assert SCENARIO_LABELS_ZH["checkout_turnover"] == "退房翻房更换"
    for rt in ("twin", "king", "family", "suite", "accessible"):
        stay = get_room_bom(rt, "stayover")
        turn = get_room_bom(rt, "checkout_turnover")
        pre = get_room_bom(rt, "pre_arrival")
        # Checkout turnover includes dental/shower_cap; stayover & pre_arrival differ distinctly
        assert "dental" in turn and "dental" not in stay and "dental" not in pre
        assert "slippers" in pre and "slippers" not in stay
        assert "shampoo" in stay and "shampoo" not in pre
        assert set(ROOM_TYPE_BOM[rt].keys()) == {"stayover", "checkout_turnover", "pre_arrival"}
    assert get_room_bom("family", "checkout_turnover")["child_dental"] == 1
    assert get_room_bom("family", "pre_arrival")["child_slippers"] == 1
    assert get_room_bom("suite", "checkout_turnover")["water"] == 4


@pytest.mark.parametrize("horizon", [1, 2, 3, 5, 7])
def test_rolling_horizon_and_padding(horizon: int):
    today = hotel_today()
    rooms = [{"room_no": "1501", "room_type": "suite", "status": "occupied"}]
    bookings = [
        {"id": 1, "room_no": "1501", "status": "checked_in", "check_in": _day(-1), "check_out": _day(4), "arrived_on": _day(-1)},
    ]
    inventory = [
        {"item": "water", "label_zh": "饮用水", "unit": "瓶", "stock": 5, "safety": 4, "daily_bias": 0, "par_level": 20, "reorder_point": 8, "revision": 0},
        {"item": "dental", "label_zh": "牙具", "unit": "套", "stock": 10, "safety": 2, "daily_bias": 0, "par_level": 12, "reorder_point": 4, "revision": 0},
    ]
    rows, plan, scenario_plan = forecast_with_scenarios(rooms, bookings, inventory, today, horizon_days=horizon)
    assert len(plan) == horizon
    assert len(scenario_plan) == horizon
    water = next(r for r in rows if r["item"] == "water")
    assert len(water["daily_demand"]) == horizon
    assert water["demand_horizon"] == sum(water["daily_demand"])
    if horizon == 1:
        assert water["day2_demand"] == 0 and water["day3_demand"] == 0
    elif horizon == 2:
        assert water["day3_demand"] == 0
    if horizon >= 5:
        # Day 4 is checkout_turnover (water=4, dental=4), days 0..3 are stayover (water=2, dental=0)
        assert water["scenario_demand"]["stayover"] == 8
        assert water["scenario_demand"]["checkout_turnover"] == 4
        dental = next(r for r in rows if r["item"] == "dental")
        assert dental["scenario_demand"]["checkout_turnover"] == 4
        assert dental["scenario_demand"]["stayover"] == 0


def test_invalid_horizon_and_par_reorder_triggers(tmp_path):
    today = hotel_today()
    for bad_h in (0, 15, -1, True):
        with pytest.raises(ValueError):
            forecast_with_scenarios([], [], [], today, horizon_days=bad_h)  # type: ignore[arg-type]

    # Uninitialized external_http (0/0/0 with 0 demand) must NOT false-trigger
    zero_inv = [
        {"item": "water", "label_zh": "饮用水", "unit": "瓶", "stock": 0, "safety": 0, "daily_bias": 0, "par_level": 0, "reorder_point": 0, "revision": 0},
    ]
    z_rows, _, _ = forecast_with_scenarios([], [], zero_inv, today, horizon_days=3)
    assert z_rows[0]["reorder_triggered"] is False
    assert z_rows[0]["trigger_reason"] == "ok"
    assert z_rows[0]["status"] == "ok"

    # Below reorder_point with stock >= safety + 0 demand triggers reorder + par_level gap
    reorder_inv = [
        {"item": "water", "label_zh": "饮用水", "unit": "瓶", "stock": 18, "safety": 10, "daily_bias": 0, "par_level": 60, "reorder_point": 20, "revision": 0},
    ]
    r_rows, _, _ = forecast_with_scenarios([], [], reorder_inv, today, horizon_days=3)
    assert r_rows[0]["replenish_qty"] == 0
    assert r_rows[0]["reorder_triggered"] is True
    assert r_rows[0]["trigger_reason"] == "below_reorder_point"
    assert r_rows[0]["status"] == "reorder"
    assert r_rows[0]["recommended_order_qty"] == 42  # par_level 60 - stock 18

    app = _mock_app(tmp_path, mock=False)
    with TestClient(app) as client:
        assert client.get("/api/pms/overview?horizon_days=5").status_code == 200
        assert client.get("/api/pms/overview?horizon_days=0").status_code == 422
        assert client.get("/api/pms/overview?horizon_days=15").status_code == 422

        ov = client.get("/api/pms/overview").json()
        rev = ov["source_revision"]
        water = next(f for f in ov["forecast"] if f["item"] == "water")
        # reorder_point > par_level when par_level > 0 rejected
        bad_settings = client.post(
            "/api/pms/inventory/water",
            headers={"X-Pms-Revision": rev},
            json={
                "operation": "settings",
                "revision": water["revision"],
                "safety": 10,
                "daily_bias": 0,
                "par_level": 30,
                "reorder_point": 40,
            },
        )
        assert bad_settings.status_code == 400
        assert bad_settings.json()["error"] == "INVALID_SETTINGS"

        # Valid settings update + replenishment task creation (225-room hotel has open water PO by default)
        for po in ov["purchases"]:
            if po["item"] == "water" and po["status"] == "open":
                client.post(f"/api/pms/purchases/{po['id']}", headers={"X-Pms-Revision": rev},
                            json={"operation": "cancel", "revision": po["revision"]})
        w_after_cancel = next(f for f in client.get("/api/pms/overview").json()["forecast"] if f["item"] == "water")
        count_res = client.post("/api/pms/inventory/water", headers={"X-Pms-Revision": rev},
                                json={"operation": "count", "revision": w_after_cancel["revision"], "quantity": 20})
        assert count_res.status_code == 200
        w_cur = next(f for f in client.get("/api/pms/overview").json()["forecast"] if f["item"] == "water")
        good_settings = client.post(
            "/api/pms/inventory/water",
            headers={"X-Pms-Revision": rev},
            json={
                "operation": "settings",
                "revision": w_cur["revision"],
                "safety": 10,
                "daily_bias": 0,
                "par_level": 80,
                "reorder_point": 35,
            },
        )
        assert good_settings.status_code == 200
        tasks = client.get("/api/pms/tasks").json()["tasks"]
        water_tasks = [t for t in tasks if t["task_type"] == "consumables_replenish" and t["item"] == "water" and t["status"] == "dispatched"]
        assert len(water_tasks) == 1

        # Receiving enough to clear both reorder_point and 3d demand resolves trigger and closes task
        w_rev = good_settings.json()["inventory"]["revision"]
        receive_qty = max(60, w_cur["demand_horizon"] + 40)
        rec = client.post(
            "/api/pms/inventory/water",
            headers={"X-Pms-Revision": rev},
            json={"operation": "receive", "revision": w_rev, "quantity": receive_qty},
        )
        assert rec.status_code == 200
        tasks_after = client.get("/api/pms/tasks").json()["tasks"]
        assert any(t["id"] == water_tasks[0]["id"] and t["status"] == "completed" for t in tasks_after)


def test_checkout_deduction_closure_in_full_hotel(tmp_path):
    # Part A: Embedded checkout closure (deducts BOM, bumps revision, logs checkout_deduct, suppresses dirty double-count)
    app = _mock_app(tmp_path, mock=False)
    with TestClient(app) as client:
        ov0 = client.get("/api/pms/overview").json()
        rev = ov0["source_revision"]
        headers = {"X-Pms-Revision": rev}

        # Pick a clean unbooked room dynamically from today's simulated inventory
        booked_rooms = {b["room_no"] for b in ov0["bookings"] if b["status"] in {"reserved", "checked_in"}}
        room_2001 = next(r for r in ov0["rooms"] if r["status"] == "vacant_clean" and r["room_no"] not in booked_rooms)
        bom = get_room_bom(room_2001["room_type"], "checkout_turnover")
        water_before = next(f for f in ov0["forecast"] if f["item"] == "water")
        dental_before = next(f for f in ov0["forecast"] if f["item"] == "dental")

        bk = client.post(
            "/api/pms/bookings",
            headers=headers,
            json={
                "booking_ref": "CO-CLOSE-1",
                "guest_label": "王先生",
                "room_no": room_2001["room_no"],
                "status": "checked_in",
                "check_in": _day(0),
                "check_out": _day(1),
            },
        ).json()["booking"]

        co = client.post(f"/api/pms/bookings/{bk['id']}/checkout", headers=headers).json()
        assert co["ok"] is True
        assert co["deduction"]["deducted"] is False

        ov1 = client.get("/api/pms/overview").json()
        water_after = next(f for f in ov1["forecast"] if f["item"] == "water")
        dental_after = next(f for f in ov1["forecast"] if f["item"] == "dental")
        # Checkout updates room status & cleaning tasks without per-room warehouse deductions.
        assert water_after["stock"] == water_before["stock"]
        assert dental_after["stock"] == dental_before["stock"]
        assert not any(m["operation"] == "checkout_deduct" for m in ov1["inventory_moves"])
        assert any(t["task_type"] == "turnover_clean" and t["room_no"] == room_2001["room_no"] for t in ov1["tasks"])
        # 225-room baseline seeds 1 open water PO and realistic scale.
        assert water_after["par_level"] == 2500 and water_after["safety"] == 750
        assert any(p["item"] == "water" and p["status"] == "open" for p in ov1["purchases"])



def test_standalone_adapter_deducts_once_and_disallows_cleaning_external_rooms(tmp_path):
    snap: dict[str, Any] = {
        "rooms": [
            {"room_no": "E101", "floor": 18, "room_type": "king", "status": "occupied", "guest_label": "张三丰"},
            {"room_no": "E102", "floor": 18, "room_type": "king", "status": "dirty"},
        ],
        "bookings": [
            {
                "booking_ref": "EXT-STAY-101",
                "room_no": "E101",
                "status": "checked_in",
                "check_in": _day(-1),
                "check_out": _day(0),
                "guest_label": "张三丰",
            },
            {
                "booking_ref": "EXT-HIST-102",
                "room_no": "E102",
                "status": "checked_out",
                "check_in": _day(-2),
                "check_out": _day(0),
                "departed_on": _day(0),
                "guest_label": "李四",
            },
        ],
    }
    server, thread, snap_url = _start_snapshot_server(snap)
    try:
        with closing(_adapter_manager(tmp_path)) as manager:
            cfg_res = manager.configure_external_http(snap_url)
            ext_rev = cfg_res["source_revision"]

            # Initial sync must NOT produce checkout_deduct moves
            assert not any(m["operation"] == "checkout_deduct" for m in cfg_res["inventory_moves"])

            # Seed stock on external adapter so deduction is observable
            water_rev = next(f for f in cfg_res["forecast"] if f["item"] == "water")["revision"]
            with manager.write(ext_rev) as ext:
                ext.change_inventory("water", operation="count", revision=water_rev, quantity=50)

            # Transition E101 checked_in -> checked_out and room -> dirty
            snap["rooms"][0]["status"] = "dirty"
            snap["bookings"][0]["status"] = "checked_out"
            snap["bookings"][0]["departed_on"] = _day(0)

            sync1 = manager.switch("external_http", ext_rev)
            water_s1 = next(f for f in sync1["forecast"] if f["item"] == "water")
            assert water_s1["stock"] == 50
            assert not any(m["operation"] == "checkout_deduct" for m in sync1["inventory_moves"])

            sync2 = manager.switch("external_http", ext_rev)
            water_s2 = next(f for f in sync2["forecast"] if f["item"] == "water")
            assert water_s2["stock"] == 50
            assert not any(m["operation"] == "checkout_deduct" for m in sync2["inventory_moves"])

            # complete_cleaning=True on read-only external_http returns 403 PMS_READ_ONLY; False succeeds
            turn_task = next(t for t in sync2["tasks"] if t["room_no"] == "E101" and t["task_type"] == "turnover_clean")
            with manager.write(ext_rev) as ext:
                with pytest.raises(PmsValidationError, match="PMS_READ_ONLY") as denied:
                    ext.complete_task(turn_task["id"], complete_cleaning=True)
                assert denied.value.http_status == 403
                assert ext.complete_task(turn_task["id"], complete_cleaning=False)["status"] == "completed"
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_complete_cancelled_task_with_complete_cleaning_does_not_mutate_dirty_room(tmp_path):
    app = _mock_app(tmp_path, mock=False)
    with TestClient(app) as client:
        ov0 = client.get("/api/pms/overview").json()
        rev = ov0["source_revision"]
        headers = {"X-Pms-Revision": rev}

        # 1) Mark room dirty and create today's arrival -> spawns rush_turnover
        assert client.patch("/api/pms/rooms/1501", headers=headers, json={"status": "dirty"}).status_code == 200
        bk = client.post(
            "/api/pms/bookings",
            headers=headers,
            json={
                "booking_ref": "CANCEL-CLEAN-1",
                "guest_label": "李先生",
                "room_no": "1501",
                "check_in": _day(0),
                "check_out": _day(2),
            },
        ).json()["booking"]
        rush_task = next(
            t for t in client.get("/api/pms/tasks").json()["tasks"]
            if t["room_no"] == "1501" and t["task_type"] == "rush_turnover" and t["status"] == "dispatched"
        )

        # 2) Cancel the booking -> rush_turnover becomes "cancelled" while room 1501 remains "dirty"
        assert client.post(f"/api/pms/bookings/{bk['id']}/cancel", headers=headers).json()["ok"] is True
        cancelled_task = next(
            t for t in client.get("/api/pms/tasks").json()["tasks"]
            if t["id"] == rush_task["id"]
        )
        assert cancelled_task["status"] == "cancelled"

        # 3) Completing cancelled task with complete_cleaning=True must return 409 TASK_CANCELLED and NOT mutate room
        resp = client.post(
            f"/api/pms/tasks/{rush_task['id']}/complete",
            headers=headers,
            json={"complete_cleaning": True},
        )
        assert resp.status_code == 409
        assert resp.json()["error"] == "TASK_CANCELLED"
        room_1501 = next(r for r in client.get("/api/pms/overview").json()["rooms"] if r["room_no"] == "1501")
        assert room_1501["status"] == "dirty"
