"""Regression tests exercise real SQLite transactions, loopback HTTP and the public PMS endpoints."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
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
from hotel_bot.pms import EmbeddedPmsAdapter, PmsAdapter
from hotel_bot.pms.adapter import PmsValidationError, hotel_today
from hotel_bot.pms.sources import demo_rooms, parse_snapshot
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
    pms.db.create_booking(booking_ref="LATE", room_no="1503", guest_label="宾客", status="reserved",
                          check_in=day(-1), check_out=day(2))
    pms.db.create_booking(booking_ref="EXPIRED", room_no="1504", guest_label="宾客", status="reserved",
                          check_in=day(-1), check_out=day())
    assert item(pms)["base_demand"] == [4, 2, 4]
    assert pms.checkin_booking(pms.db.get_booking_by_ref("LATE")["id"])["ok"]
    assert item(pms)["base_demand"] == [4, 2, 4]


def test_inventory_ledger_revision_and_reload(pms):
    f = item(pms)
    qty = f["replenish_qty"]
    assert qty > 0
    pms.change_inventory("water", operation="receive", revision=f["revision"], quantity=qty)
    assert item(pms)["replenish_qty"] == 0
    with pytest.raises(PmsValidationError, match="STALE_INVENTORY"):
        pms.change_inventory("water", operation="receive", revision=f["revision"], quantity=qty)
    with pytest.raises(PmsValidationError, match="INSUFFICIENT_STOCK"):
        pms.change_inventory("water", operation="issue", revision=1, quantity=1000)
    for invalid in (0, -1, 1.5, True):
        with pytest.raises(PmsValidationError, match="INVALID_QUANTITY"):
            pms.change_inventory("water", operation="receive", revision=1, quantity=invalid)
    pms.change_inventory("water", operation="issue", revision=1, quantity=2)
    assert item(pms)["replenish_qty"] == 2
    pms.change_inventory("water", operation="count", revision=2, quantity=0)
    pms.change_inventory("water", operation="settings", revision=3, safety=7, daily_bias=-5)
    pms.db.close()
    pms.db.open()
    assert item(pms)["daily_demand"] == [0, 0, 0] and item(pms)["replenish_qty"] == 7
    assert [r["operation"] for r in pms.overview()["inventory_moves"]] == ["settings", "count", "issue", "receive"]


def mock_app(tmp_path, **kw):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    return create_app(Settings(root=tmp_path, mock=True, voice_enabled=False, **kw))


def test_switch_sources_and_inventory_isolation(tmp_path):
    assert Counter(r[1] for r in demo_rooms()) == {floor: 25 for floor in range(14, 23)}
    assert len({r[0] for r in demo_rooms()}) == 225
    assert Counter(r[2] for r in demo_rooms()) == {"twin":125, "king":82, "family":8, "suite":9, "accessible":1}
    app = mock_app(tmp_path)
    with TestClient(app) as c:
        original = c.get("/api/pms/overview").json()
        initial = original["source_revision"]
        body = {"booking_ref": "TEST", "guest_label": "张三丰", "room_no": "1501", "vip": True}
        new = c.post("/api/pms/bookings", json=body).json()["booking"]
        assert "vip" not in new and new["guest_label"] == "张*" and new["check_out"] == day(1)
        assert c.post(f"/api/pms/bookings/{new['id']}/cancel").json()["ok"]
        assert not any(x["cmd"] == "navigate" for x in app.state.backend.commands)
        assert c.post("/api/pms/source", json={"mode": "external_http", "source_revision": initial}).status_code == 404
        switched = c.post("/api/pms/source", json={"mode": "demo_225", "source_revision": initial}).json()
        assert len(switched["rooms"]) == 225 and "manual_welcome" not in switched["stats"]
        assert not any(r["needs_review"] for r in switched["rooms"])
        assert c.get("/api/state").json()["pms_summary"]["total_rooms"] == 225
        assert c.get("/api/dashboard/summary").json()["pms_summary"]["occupancy"]["total"] == 225
        revision = switched["source_revision"]
        path = "/api/pms/inventory/water"
        change = {"revision": 0, "operation": "count", "quantity": 600}
        for headers in ({}, {"X-Pms-Revision": initial}):
            assert c.post(path, json=change, headers=headers).status_code == 409
        headers = {"X-Pms-Revision": revision}
        assert c.post(path, json={**change, "quantity": True}, headers=headers).status_code == 422
        assert c.post(path, json=change, headers=headers).status_code == 200
        assert c.post(path, json=change, headers=headers).status_code == 409
        restored = c.post("/api/pms/source", json={"mode": "embedded_sqlite", "source_revision": revision}).json()
        assert restored["forecast"][0]["stock"] == original["forecast"][0]["stock"]
        assert restored["bookings"][0]["status"] == "cancelled" and not restored["inventory_moves"]
        assert c.post("/api/pms/bookings", json=body, headers={"X-Pms-Revision": initial}).status_code == 409
    with TestClient(app) as c:
        current = c.get("/api/pms/overview").json()
        assert current["stats"]["mode"] == "embedded_sqlite"
        demo = c.post("/api/pms/source", json={"mode":"demo_225", "source_revision":current["source_revision"]}).json()
        assert demo["forecast"][0]["stock"] == 600 and len(demo["inventory_moves"]) == 1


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
    try:
        app = mock_app(tmp_path, pms_snapshot_url=f"http://127.0.0.1:{server.server_port}/snapshot")
        with TestClient(app) as c:
            def switch():
                return c.post("/api/pms/source", json={"mode":"external_http", "source_revision":rev})
            rev = c.get("/api/pms/overview").json()["source_revision"]
            assert switch().status_code == 502
            assert c.get("/api/pms/overview").json()["source_revision"] == rev
            data["rooms"].append(dict(room_no="A1", floor=16, room_type="family", status="occupied", guest_label="张三丰"))
            data["bookings"].append(dict(room_no="A1", status="checked_in", check_in=day(), check_out=day(2),
                                         booking_ref="external-private-id", guest_label="张三丰", vip=True))
            res = switch()
            assert res.status_code == 200 and "张三丰" not in res.text and "external-private-id" not in res.text
            assert "vip" not in res.json()["bookings"][0]
            rev = res.json()["source_revision"]
            headers = {"X-Pms-Revision":rev}
            assert res.json()["stats"]["read_only"] and res.json()["forecast"][0]["stock"] == 0
            for op in ("checkin", "checkout", "cancel"):
                assert c.post(f"/api/pms/bookings/1/{op}", headers=headers).status_code == 403
            assert c.post("/api/pms/inventory/water", headers=headers,
                          json={"operation":"count", "revision":0, "quantity":50}).status_code == 200
            data["bookings"].append(dict(room_no="A1", status="reserved", check_in=day(), check_out=day(1)))
            with pytest.raises(ValueError, match="overlapping"):
                parse_snapshot(data)
            assert switch().status_code == 502
            last = c.get("/api/pms/overview").json()
            assert last["stats"]["sync_error"] and len(last["bookings"]) == 1
            assert last["forecast"][0]["stock"] == 50
            data["bookings"].clear()
            data["rooms"][0]["status"] = "dirty"
            updated = switch().json()
            assert not updated["stats"]["sync_error"] and updated["stats"]["occupied_rooms"] == 0
            assert seen == [("GET", "/snapshot")] * 4
    finally:
        server.shutdown()
        server.server_close()
        t.join()
