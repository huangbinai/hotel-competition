"""Regression tests exercise real SQLite transactions, loopback HTTP and the public PMS endpoints."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import shutil
import sqlite3
from threading import Thread

from fastapi.testclient import TestClient
import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.guest_labels import sanitize_guest_label
from hotel_bot.pms import EmbeddedPmsAdapter, PmsAdapter, PmsManager
from hotel_bot.pms.adapter import PmsValidationError, hotel_today
from hotel_bot.pms.sources import HttpPmsAdapter, demo_rooms, parse_snapshot
from hotel_bot.web.app import create_app


@pytest.fixture
def pms(tmp_path):
    db = Database(tmp_path / "local.sqlite3")
    db.open()
    try:
        yield EmbeddedPmsAdapter(db)
    finally:
        db.close()


def day(offset=0):
    return (hotel_today() + timedelta(days=offset)).isoformat()


def book(pms, ref, start=0, end=1, room="1501", status="reserved"):
    return pms.create_booking(booking_ref=ref, guest_label="张三丰", room_no=room, status=status,
                              check_in=day(start), check_out=day(end))


def item(pms, key="water"):
    return next(r for r in pms.consumables_forecast() if r["item"] == key)


def test_booking_lifecycle_and_manual_status_guards(pms):
    assert isinstance(pms, PmsAdapter)
    pms.update_room_status("1501", "maintenance")
    with pytest.raises(PmsValidationError, match="ROOM_MAINTENANCE"):
        book(pms, "A")
    pms.update_room_status("1501", "vacant_clean")
    with pytest.raises(PmsValidationError, match="CHECKIN_REQUIRED"):
        pms.update_room_status("1501", "occupied")
    for dates in [(-1, 1), (0, 0), (2, 1)]:
        with pytest.raises(PmsValidationError, match="INVALID_STAY_DATES"):
            book(pms, "A", *dates)
    for malformed in ["2026-02-30", "not-a-date", None]:
        with pytest.raises(PmsValidationError, match="INVALID_STAY_DATES"):
            pms.create_booking(booking_ref="A", room_no="1501", guest_label="宾客", check_in=day(), check_out=malformed)
    a = book(pms, "A", 0, 3)
    b = book(pms, "B", 3, 5)
    for dates in [(1, 2), (0, 3), (2, 6), (0, 6)]:
        with pytest.raises(PmsValidationError, match="ROOM_DATE_CONFLICT"):
            book(pms, "C", *dates)
    assert pms.checkin_booking(b["id"])["error"] == "OUTSIDE_STAY"
    with pytest.raises(PmsValidationError, match="ROOM_RESERVED"):
        pms.update_room_status("1501", "maintenance")
    assert pms.cancel_booking(b["id"])["ok"]
    assert not pms.cancel_booking(b["id"])["ok"]
    assert not pms.checkin_booking(b["id"])["ok"]
    book(pms, "C", 3, 5)
    assert pms.checkin_booking(a["id"])["ok"]
    assert not pms.cancel_booking(a["id"])["ok"]
    for status in ("vacant_clean", "dirty", "maintenance"):
        with pytest.raises(PmsValidationError, match="ROOM_IN_USE"):
            pms.update_room_status("1501", status)
    assert pms.db.get_room("1501")["guest_label"] == "张*"
    assert pms.checkout_booking(a["id"])["room"]["status"] == "dirty"
    pms.update_room_status("1501", "vacant_clean")
    assert book(pms, "D", status="checked_in")["status"] == "checked_in"


def test_concurrent_connections_and_failed_checkin_rollback(pms):
    other = Database(pms.db.path)
    other.open()
    try:
        def reserve(entry):
            db, ref = entry
            try:
                return book(EmbeddedPmsAdapter(db), ref)["status"]
            except PmsValidationError as exc:
                return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(reserve, [(pms.db, "A"), (other, "B")])) == ["ROOM_DATE_CONFLICT", "reserved"]
        with other.transaction() as conn:
            conn.execute("CREATE TRIGGER fail_test BEFORE UPDATE ON pms_rooms BEGIN SELECT RAISE(ABORT, 'room failure'); END")
        with pytest.raises(sqlite3.IntegrityError, match="room failure"):
            book(pms, "FAIL", room="1503", status="checked_in")
        assert other.get_booking_by_ref("FAIL") is None and other.get_room("1503")["status"] == "vacant_clean"
    finally:
        other.close()


def test_old_drift_cannot_evict_remaining_guest(pms):
    for ref in ("A", "B"):
        pms.db.create_booking(booking_ref=ref, guest_label="宾客", room_no="1501", status="checked_in")
    room = next(r for r in pms.overview()["rooms"] if r["room_no"] == "1501")
    assert room["needs_review"]
    assert pms.checkout_booking(room["active_booking_ids"][0])["room"]["status"] == "occupied"
    assert pms.checkout_booking(room["active_booking_ids"][1])["room"]["status"] == "dirty"


@pytest.mark.parametrize("raw,expected", [
    ("张三丰", "张*"), ("王五", "王*"), ("王女士", "王女士"), ("周*", "周*"), ("宾客", "宾客"),
    ("高某某先生", "高先生"), ("Example Guest", "宾客"), ("测试 1 3 8 0 0 0 0 0 0 0 0", "宾客"),
])
def test_labels_are_lossy_and_idempotent(raw, expected):
    assert sanitize_guest_label(raw) == sanitize_guest_label(sanitize_guest_label(raw)) == expected


def test_per_room_per_day_forecast_and_long_history(pms):
    initial = item(pms)
    pms.update_room_status("1501", "dirty")
    dirty = item(pms)
    assert dirty["base_demand"] == [2, 0, 0]
    a = book(pms, "A", 0, 2)
    assert item(pms)["base_demand"] == [2, 1, 2]
    book(pms, "B", 2, 7)
    assert item(pms)["base_demand"] == [2, 1, 2]
    book(pms, "LATE", 60, 61)
    assert item(pms)["base_demand"] == [2, 1, 2]
    assert pms.cancel_booking(a["id"])["ok"]
    assert item(pms)["base_demand"] == [2, 0, 2]
    with pms.db.transaction():
        for i in range(510):
            pms.db.create_booking(booking_ref=f"OLD-{i}", guest_label="宾客", room_no="1503", status="cancelled")
    assert item(pms)["base_demand"] == [2, 0, 2]
    assert pms.summary()["total_bookings"] == 513
    assert len(pms.overview()["forecast"]) == 13 and initial["base_demand"] == [0, 0, 0]
    assert sum(item(pms)["daily_demand"]) == item(pms)["demand_3d"]


def test_first_night_allocation_survives_checkin_and_delayed_arrival(pms):
    booking = book(pms, "FIRST", 0, 2)
    expected = [2, 1, 2]
    assert item(pms)["base_demand"] == expected
    assert pms.checkin_booking(booking["id"])["ok"]
    assert item(pms)["base_demand"] == expected
    assert pms.overview()["plan"][0] == {"date": day(), "turnovers": 1, "stayovers": 0}
    pms.db.create_booking(booking_ref="LATE", room_no="1502", guest_label="宾客", status="reserved",
                          check_in=day(-1), check_out=day(2))
    pms.db.create_booking(booking_ref="EXPIRED", room_no="1504", guest_label="宾客", status="reserved",
                          check_in=day(-1), check_out=day())
    assert item(pms)["base_demand"] == [4, 2, 4]
    assert pms.checkin_booking(pms.db.get_booking_by_ref("LATE")["id"])["ok"]
    assert item(pms)["base_demand"] == [4, 2, 4]


def test_inventory_ledger_revision_and_reload(pms):
    f = item(pms)
    # 225-room baseline starts below water reorder_point (1080 < 1200) -> use issue/receive flow
    pms.change_inventory("water", operation="count", revision=f["revision"], quantity=10)
    f = item(pms)
    qty = f["replenish_qty"]
    assert qty > 0
    pms.change_inventory("water", operation="receive", revision=f["revision"], quantity=qty)
    assert item(pms)["replenish_qty"] == 0
    rev = item(pms)["revision"]
    with pytest.raises(PmsValidationError, match="STALE_INVENTORY"):
        pms.change_inventory("water", operation="receive", revision=f["revision"], quantity=qty)
    with pytest.raises(PmsValidationError, match="INSUFFICIENT_STOCK"):
        pms.change_inventory("water", operation="issue", revision=rev, quantity=5000)
    for invalid in (0, -1, 1.5, True):
        with pytest.raises(PmsValidationError, match="INVALID_QUANTITY"):
            pms.change_inventory("water", operation="receive", revision=rev, quantity=invalid)
    pms.change_inventory("water", operation="issue", revision=rev, quantity=2)
    assert item(pms)["replenish_qty"] == 2
    pms.change_inventory("water", operation="count", revision=rev + 1, quantity=0)
    pms.change_inventory("water", operation="settings", revision=rev + 2, safety=7, daily_bias=-5)
    pms.db.close()
    pms.db.open()
    assert item(pms)["daily_demand"] == [0, 0, 0] and item(pms)["replenish_qty"] == 7
    assert [r["operation"] for r in pms.overview()["inventory_moves"][:4]] == ["settings", "count", "issue", "receive"]


def mock_app(tmp_path, **kw):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    return create_app(Settings(root=tmp_path, mock=True, voice_enabled=False, **kw))


def test_only_full_hotel_is_served_and_restarts_keep_the_ledger(tmp_path):
    assert Counter(r[1] for r in demo_rooms()) == {floor: 25 for floor in range(14, 23)}
    assert len({r[0] for r in demo_rooms()}) == 225
    assert Counter(r[2] for r in demo_rooms()) == {"twin":125, "king":82, "family":8, "suite":9, "accessible":1}
    # Even an old deployment with a configured snapshot must open only the full hotel.
    app = mock_app(tmp_path, pms_snapshot_url="https://unused.invalid/snapshot", pms_token="unused")
    with TestClient(app) as c:
        original = c.get("/api/pms/overview").json()
        initial = original["source_revision"]
        assert original["sources"] == [{"mode": "demo_225", "label": "全店演示", "read_only": False}]
        assert original["stats"]["mode"] == "demo_225" and len(original["rooms"]) == 225
        assert not any(r["needs_review"] for r in original["rooms"])
        assert "manual_welcome" not in original["stats"]
        assert not app.state.db.list_rooms() and not app.state.db.list_inventory()
        assert not list(app.state.settings.runtime_dir.glob("pms-external*.sqlite3"))
        assert c.get("/api/state").json()["pms_summary"]["total_rooms"] == 225
        summary = c.get("/api/dashboard/summary").json()["pms_summary"]
        assert summary["source_revision"] == initial and summary["occupancy"]["total"] == 225
        assert summary["occupancy"]["occupied"] == original["stats"]["occupied_rooms"]
        assert summary["core_status_counts"]["occupied"] == summary["occupancy"]["occupied"]
        assert original["stats"]["core_status_counts"]["occupied"] == original["stats"]["occupied_rooms"]
        for path in ("/api/pms/source", "/api/pms/external-config"):
            assert path not in app.openapi()["paths"]
            assert c.get(path).status_code in (404, 405)
            assert c.post(path, json={"mode": "embedded_sqlite", "source_revision": initial}).status_code in (404, 405)
        assert not hasattr(app.state.pms, "switch") and not hasattr(app.state.pms, "configure_external_http")
        headers = {"X-Pms-Revision": initial}
        booked_rooms = {b["room_no"] for b in original["bookings"] if b["status"] in {"reserved", "checked_in"}}
        free_room = next(r["room_no"] for r in original["rooms"] if r["status"] == "vacant_clean" and r["room_no"] not in booked_rooms)
        body = {"booking_ref": "TEST", "guest_label": "张三丰", "room_no": free_room, "vip": True}
        new = c.post("/api/pms/bookings", json=body, headers=headers).json()["booking"]
        assert "vip" not in new and new["guest_label"] == "张*" and new["check_out"] == day(1)
        assert not any(x["cmd"] == "navigate" for x in app.state.backend.commands)
        path = "/api/pms/inventory/water"
        change = {"revision": 0, "operation": "count", "quantity": 600}
        assert c.post(path, json={**change, "quantity": True}, headers=headers).status_code == 422
        assert c.post(path, json=change, headers=headers).status_code == 200
        assert c.post(path, json=change, headers=headers).status_code == 409
    with TestClient(app) as c:
        current = c.get("/api/pms/overview").json()
        assert current["stats"]["mode"] == "demo_225" and len(current["rooms"]) == 225
        assert new.items() <= current["bookings"][0].items()
        assert len(current["bookings"]) == len(original["bookings"]) + 1
        assert current["forecast"][0]["stock"] == 600 and len(current["inventory_moves"]) == 1
        assert c.post(f"/api/pms/bookings/{new['id']}/cancel", headers=headers).status_code == 409
        assert c.post(f"/api/pms/bookings/{new['id']}/cancel",
                      headers={"X-Pms-Revision": current["source_revision"]}).json()["ok"]
        reset = c.post("/api/demo/reset").json()["summary"]["pms_summary"]
        restored = c.get("/api/pms/overview").json()
        assert reset["source_revision"] == restored["source_revision"] != current["source_revision"]
        assert reset["occupancy"]["total"] == len(restored["rooms"]) == 225
        assert restored["forecast"][0]["stock"] == original["forecast"][0]["stock"]
        assert restored["stats"]["open_tasks_count"] == original["stats"]["open_tasks_count"] > 0
        assert not restored["inventory_moves"] and not any(r["needs_review"] for r in restored["rooms"])
        assert {b["booking_ref"] for b in restored["bookings"]} == {b["booking_ref"] for b in original["bookings"]}
        assert c.post("/api/pms/bookings", json=body, headers={"X-Pms-Revision": current["source_revision"]}).status_code == 409
        assert c.post("/api/pms/bookings", json=body, headers={"X-Pms-Revision": restored["source_revision"]}).status_code == 200


def test_demo_reset_does_not_erase_legacy_local_orders_or_stock(tmp_path):
    app = mock_app(tmp_path)
    legacy = Database(Settings(root=tmp_path).db_path, seed_rooms=[("1501", 15, "king", "大床房", "vacant_clean")])
    try:
        legacy.create_booking(booking_ref="LEGACY", room_no="1501", guest_label="宾客")
        EmbeddedPmsAdapter(legacy).change_inventory("water", operation="count", quantity=777, revision=0)
        legacy.close()
        with TestClient(app) as c:
            assert c.post("/api/demo/reset").status_code == 200
            view = c.get("/api/pms/overview").json()
            assert not any(b["booking_ref"] == "LEGACY" for b in view["bookings"])
            assert view["forecast"][0]["stock"] != 777
            assert app.state.db.get_booking_by_ref("LEGACY") and len(app.state.db.list_rooms()) == 1
            assert app.state.db.list_inventory()[0]["stock"] == 777
    finally:
        legacy.close()


def test_existing_full_hotel_without_bookings_keeps_manual_room_changes(tmp_path):
    app = mock_app(tmp_path)
    ledger = Database(Settings(root=tmp_path).runtime_dir / "pms-demo-225.sqlite3")
    try:
        ledger.update_room_status("1401", "maintenance")
    finally:
        ledger.close()
    with TestClient(app) as c:
        view = c.get("/api/pms/overview").json()
        assert len(view["rooms"]) == 225 and not view["bookings"]
        assert view["rooms"][0]["status"] == "maintenance"
        assert c.post("/api/demo/reset").status_code == 200
        restored = c.get("/api/pms/overview").json()
        assert restored["bookings"] and any(r["status"] == "occupied" for r in restored["rooms"])


def test_daily_simulation_persists_same_day_rolls_over_next_day_and_regenerates(tmp_path):
    from datetime import datetime, timedelta
    from hotel_bot.db import CN_TZ

    shutil.copytree(ROOT / "config", tmp_path / "config")
    app = create_app(Settings(root=tmp_path, mock=False, voice_enabled=False), mock=False, enable_voice=False)
    with TestClient(app) as c:
        ov1 = c.get("/api/pms/overview").json()
        assert ov1["stats"]["total_rooms"] == 225
        assert 100 <= ov1["stats"]["occupied_rooms"] <= 215
        assert all(len(b["guest_label"]) <= 4 for b in ov1["bookings"])
        rev1 = ov1["source_revision"]
        # Pick a free room and persist a manual booking on the same natural day.
        booked = {b["room_no"] for b in ov1["bookings"] if b["status"] in {"reserved", "checked_in"}}
        free = next(r["room_no"] for r in ov1["rooms"] if r["status"] == "vacant_clean" and r["room_no"] not in booked)
        created = c.post(
            "/api/pms/bookings",
            headers={"X-Pms-Revision": rev1},
            json={"booking_ref": "PERSIST-1", "guest_label": "陈先生", "room_no": free},
        )
        assert created.status_code == 200

        # Same-day reconcile must NOT overwrite manual edits.
        now = datetime.now(CN_TZ)
        assert app.state.pms.reconcile_due(now, force=True) is True
        ov_same = c.get("/api/pms/overview").json()
        assert any(b["booking_ref"] == "PERSIST-1" for b in ov_same["bookings"])

        # Manual "regenerate today" rotates revision and generates a fresh batch.
        regen = c.post("/api/pms/simulate-today", headers={"X-Pms-Revision": ov_same["source_revision"]})
        assert regen.status_code == 200 and regen.json()["ok"] is True
        ov_regen = regen.json()["overview"]
        assert ov_regen["source_revision"] != ov_same["source_revision"]
        assert not any(b["booking_ref"] == "PERSIST-1" for b in ov_regen["bookings"])

        # Next natural day triggers continuous night-audit rollover.
        tomorrow = now + timedelta(days=1)
        assert app.state.pms.reconcile_due(tomorrow) is True
        ov_next = c.get("/api/pms/overview").json()
        assert ov_next["source_revision"] != ov_regen["source_revision"]
        assert 100 <= ov_next["stats"]["occupied_rooms"] <= 215


def test_continuous_night_audit_keeps_stays_receives_po_and_deducts_daily(tmp_path):
    app = mock_app(tmp_path)
    with TestClient(app) as c:
        ov0 = c.get("/api/pms/overview").json()
        today = date.fromisoformat(ov0["business_date"])
        multi_night = [
            b for b in ov0["bookings"]
            if b["status"] == "checked_in" and b["check_out"] > (today + timedelta(days=1)).isoformat()
        ]
        due_out = [
            b for b in ov0["bookings"]
            if b["status"] == "checked_in" and b["check_out"] == today.isoformat()
        ]
        assert multi_night and due_out
        kept_ref = multi_night[0]["booking_ref"]
        due_room = due_out[0]["room_no"]
        water_before = next(f["stock"] for f in ov0["forecast"] if f["item"] == "water")
        open_po = next(p for p in ov0["purchases"] if p["item"] == "water" and p["status"] == "open")
        assert open_po["eta"] == (today + timedelta(days=1)).isoformat()

        from hotel_bot.db import CN_TZ
        tomorrow = datetime.combine(today + timedelta(days=1), time(9, 0), tzinfo=CN_TZ)
        assert app.state.pms.reconcile_due(tomorrow) is True
        ov1 = c.get("/api/pms/overview").json()
        assert any(b["booking_ref"] == kept_ref and b["status"] == "checked_in" for b in ov1["bookings"])
        assert any(m["operation"] == "night_audit" and m["item"] == "water" for m in ov1["inventory_moves"])
        assert any(p["id"] == open_po["id"] and p["status"] == "received" for p in ov1["purchases"])
        water_after = next(f["stock"] for f in ov1["forecast"] if f["item"] == "water")
        assert water_after != water_before
        due_room_after = next(r for r in ov1["rooms"] if r["room_no"] == due_room)
        assert due_room_after["status"] in ("dirty", "occupied")


def test_failed_demo_rebuild_keeps_ledger_and_revision(tmp_path, monkeypatch):
    app = mock_app(tmp_path)
    with TestClient(app) as c:
        view = c.get("/api/pms/overview").json()
        with app.state.pms.write(view["source_revision"]) as ledger:
            def fail_rebuild(*args, **kwargs):
                raise RuntimeError("task rebuild interrupted")
            monkeypatch.setattr(ledger, "reconcile_tasks", fail_rebuild)
        with pytest.raises(RuntimeError, match="task rebuild interrupted"):
            app.state.pms.reset_demo()
        assert c.get("/api/pms/overview").json() == view


def test_http_source_validates_before_switch_and_keeps_last_good_snapshot(tmp_path):
    data = {"rooms": [], "bookings": []}
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.command, self.path))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = Thread(target=server.serve_forever, daemon=True)
    t.start()
    cfg = Settings(root=tmp_path, pms_snapshot_url=f"http://127.0.0.1:{server.server_port}/snapshot")
    mgr = PmsManager(EmbeddedPmsAdapter(Database(":memory:"), owns_db=True), cfg, None)
    try:
        rev = mgr.register_adapter(HttpPmsAdapter(cfg, None))["source_revision"]
        with pytest.raises(PmsValidationError, match="PMS_SYNC_FAILED"):
            mgr.switch("external_http", rev)
        assert mgr.overview()["source_revision"] == rev
        data["rooms"].append(dict(room_no="A1", floor=16, room_type="family", status="occupied", guest_label="张三丰"))
        data["bookings"].append(dict(room_no="A1", status="checked_in", check_in=day(), check_out=day(2),
                                     booking_ref="external-private-id", guest_label="张三丰", vip=True))
        result = mgr.switch("external_http", rev)
        assert "张三丰" not in str(result) and "external-private-id" not in str(result)
        assert "vip" not in result["bookings"][0]
        rev = result["source_revision"]
        assert result["stats"]["read_only"] and result["forecast"][0]["stock"] == 0
        with mgr.write(rev) as external:
            for op in (external.checkin_booking, external.checkout_booking, external.cancel_booking):
                with pytest.raises(PmsValidationError, match="PMS_READ_ONLY") as denied:
                    op(1)
                assert denied.value.http_status == 403
            external.change_inventory("water", operation="count", revision=0, quantity=50)
        data["bookings"].append(dict(room_no="A1", status="reserved", check_in=day(), check_out=day(1)))
        with pytest.raises(ValueError, match="overlapping"):
            parse_snapshot(data)
        with pytest.raises(PmsValidationError, match="PMS_SYNC_FAILED"):
            mgr.switch("external_http", rev)
        last = mgr.overview()
        assert last["stats"]["sync_error"] and len(last["bookings"]) == 1
        assert last["forecast"][0]["stock"] == 50
        data["bookings"].clear()
        data["rooms"][0]["status"] = "dirty"
        updated = mgr.switch("external_http", rev)
        assert not updated["stats"]["sync_error"] and updated["stats"]["occupied_rooms"] == 0
        assert seen == [("GET", "/snapshot")] * 4
    finally:
        mgr.close()
        server.shutdown()
        server.server_close()
        t.join()
