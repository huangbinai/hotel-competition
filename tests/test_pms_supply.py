"""PMS forecasting, checkout kits, daily calibration and scheduled receipts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
import shutil
import sqlite3
from unittest.mock import Mock, patch

import httpx
from fastapi.testclient import TestClient
import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import CN_TZ, Database
from hotel_bot.pms import EmbeddedPmsAdapter, PmsManager, forecast, get_room_bom
from hotel_bot.pms.adapter import PmsValidationError, hotel_today
from hotel_bot.pms.sources import SnapshotError, parse_snapshot
from hotel_bot.web.app import create_app


@pytest.fixture
def pms(tmp_path):
    db = Database(tmp_path / "supply.sqlite3")
    db.open()
    try:
        yield EmbeddedPmsAdapter(db, state=Mock())
    finally:
        db.close()


def day(offset=0):
    return (hotel_today() + timedelta(days=offset)).isoformat()


def water(pms, today=None, horizon=3):
    return next(r for r in pms.consumables_forecast(today, horizon_days=horizon) if r["item"] == "water")


def change(pms, op, quantity=None, **kwargs):
    return pms.change_inventory("water", operation=op, revision=water(pms)["revision"], quantity=quantity, **kwargs)


def booking(pms, count=None, **kwargs):
    return pms.create_booking(booking_ref="NEXT", guest_label="宾客", room_no="1501", guest_count=count, **kwargs)


def tickets(pms, kind="consumables_replenish"):
    return [t for t in pms.list_tasks(status="open", limit=500)
            if t["task_type"] == kind and (t["item"] == "water" or t["room_no"] == "1501")]


def purchase(pms, qty=70, offset=0):
    return pms.create_purchase("water", quantity=qty, eta=day(offset), revision=water(pms)["revision"])


def test_upgrade_preserves_historical_counts_bias_and_inventory_without_fabricating_samples(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    legacy = sqlite3.connect(path)
    try:
        legacy.executescript("""
            CREATE TABLE pms_bookings(id INTEGER PRIMARY KEY, booking_ref TEXT UNIQUE, guest_label TEXT,
                room_no TEXT, status TEXT, check_in TEXT, check_out TEXT, created_at TEXT);
            INSERT INTO pms_bookings VALUES (7,'LEGACY','宾客','1501','reserved',NULL,NULL,'2025-01-01');
            CREATE TABLE pms_inventory(item TEXT PRIMARY KEY, label_zh TEXT, unit TEXT, stock INTEGER,
                safety INTEGER, daily_bias INTEGER, revision INTEGER, par_level INTEGER, reorder_point INTEGER);
            INSERT INTO pms_inventory VALUES ('water','饮用水','瓶',123,40,-1,8,200,50);
            CREATE TABLE pms_inventory_moves(id INTEGER PRIMARY KEY, ts TEXT, item TEXT, operation TEXT,
                stock_before INTEGER,stock_after INTEGER,safety_before INTEGER,safety_after INTEGER,
                bias_before INTEGER,bias_after INTEGER);
            INSERT INTO pms_inventory_moves VALUES (1,'2025-01-01','water','issue',133,123,40,40,-1,-1);
        """)
    finally:
        legacy.close()
    db = Database(path)
    try:
        for _ in range(2):
            db.open()
            adapter = EmbeddedPmsAdapter(db)
            adapter.reconcile_tasks()
            row = water(adapter)
            assert (row["stock"], row["daily_bias"], row["revision"]) == (123, -1, 8)
            assert row["ewma_enabled"] and row["ewma_samples"] == 0
            assert db.get_booking(7)["guest_count"] is None and row["base_demand"][0] == 2
            assert db.inventory_moves()[0]["purchase_id"] is None
            db.close()
    finally:
        db.close()


@pytest.mark.parametrize("invalid", [True, 0, -1, 1.2, "2", 9])
def test_invalid_guest_count_is_rejected_locally_and_in_snapshots(pms, invalid):
    with pytest.raises(PmsValidationError, match="INVALID_GUEST_COUNT"):
        booking(pms, invalid)
    with pytest.raises(SnapshotError, match="guest count"):
        parse_snapshot({"rooms": [pms.db.get_room("1501")], "bookings": [
            {"room_no": "1501", "status": "reserved", "check_in": day(), "check_out": day(1), "guest_count": invalid}
        ]})
    assert not pms.list_bookings()


def test_personal_items_only_and_counts_survive_checkout_and_reload(pms):
    assert get_room_bom("suite", "checkout_turnover")["water"] == 4
    assert get_room_bom("suite", "checkout_turnover", guest_count=1)["water"] == 1
    assert get_room_bom("king", "stayover", guest_count=3)["water"] == 2
    family = get_room_bom("family", "checkout_turnover", guest_count=5)
    assert family["water"] == family["dental"] == family["slippers"] == 5
    assert family["child_dental"] == family["child_slippers"] == 1 and family["paper"] == 2
    stay = booking(pms, 3, check_in=day(), check_out=day(2))
    assert tickets(pms, "pre_arrival_prep")[0]["payload"]["bom"]["water"] == 3
    assert water(pms)["base_demand"] == [3, 2, 3]
    pms.db.close()
    pms.db.open()
    assert pms.checkin_booking(stay["id"])["booking"]["guest_count"] == 3
    assert water(pms)["base_demand"] == [3, 2, 3]
    change(pms, "count", 1)
    deduction = pms.checkout_booking(stay["id"])["deduction"]
    assert deduction == {"deducted": False, "items": {}, "pending": {}}
    assert tickets(pms, "turnover_clean")[0]["payload"]["bom"]["water"] == 2
    assert water(pms)["stock"] == 1


@pytest.mark.parametrize("late", [False, True])
def test_same_day_turn_uses_incoming_count_or_requests_only_the_missing_units(pms, late):
    stay = pms.db.create_booking(booking_ref="OLD", room_no="1501", guest_label="宾客", status="checked_in",
                                 guest_count=1, check_in=day(-1), check_out=day())
    pms.db.update_room_status("1501", "occupied", "宾客")
    if not late:
        booking(pms, 3)
        assert water(pms)["base_demand"][0] == 3
        assert tickets(pms, "rush_turnover")[0]["payload"]["bom"]["dental"] == 3
    assert pms.checkout_booking(stay["id"])["deduction"]["deducted"] is False
    if late:
        booking(pms, 3)
    assert tickets(pms, "rush_turnover")[0]["payload"]["bom"]["water"] == 3
    pms.update_room_status("1501", "vacant_clean")
    assert tickets(pms, "pre_arrival_prep")[0]["payload"]["bom"]["water"] == 3


def test_unknown_incoming_party_defaults_to_room_not_departing_guest_count(pms):
    prev = pms.db.create_booking(booking_ref="OLD", room_no="1501", guest_label="宾客", status="checked_in",
                                 guest_count=1, check_in=day(-1), check_out=day())
    pms.db.update_room_status("1501", "occupied", "宾客")
    booking(pms)
    assert water(pms)["base_demand"][0] == 2
    assert pms.checkout_booking(prev["id"])["deduction"]["deducted"] is False
    assert water(pms)["base_demand"][0] == 2


def test_external_checkout_uses_last_known_count_and_isolates_purchases(pms, tmp_path):
    mgr = PmsManager(pms, Settings(root=tmp_path, mock=True, voice_enabled=False), pms.state)
    snapshot = {"rooms": [{"room_no": "101", "floor": 1, "room_type": "king", "status": "occupied"}],
                "bookings": [{"room_no": "101", "check_in": day(-1), "check_out": day(),
                              "guest_count": 3, "status": "checked_in"}]}

    def configure(host):
        return mgr.configure_external_http(f"https://{host}.invalid/snapshot",
            transport=httpx.MockTransport(lambda _: httpx.Response(200, json=snapshot)))

    try:
        a = configure("a")
        assert a["bookings"][0]["guest_count"] == 3
        with mgr.write(a["source_revision"]) as external:
            change(external, "count", 10)
            purchase(external, 11)
        snapshot["rooms"][0]["status"] = "dirty"
        snapshot["bookings"] = []
        assert configure("b")["purchases"] == []
        restored = configure("a")
        assert restored["forecast"][0]["stock"] == 10 and restored["purchases"][0]["remaining"] == 11
        assert configure("a")["forecast"][0]["stock"] == 10
        assert not pms.overview()["purchases"] and water(pms)["stock"] == 1080
    finally:
        mgr.close()


def test_ewma_seals_once_per_finished_day_without_compounding_or_overwriting_bias(pms):
    start = hotel_today()
    # Two occupied rooms without a booked departure have two comparable water units per day.
    for no in ("1501", "1502"):
        pms.db.update_room_status(no, "occupied", "宾客")
    change(pms, "count", 100)
    change(pms, "settings", safety=0, daily_bias=1)
    for i in range(3):
        current = start + timedelta(days=i)
        with patch("hotel_bot.pms.adapter.hotel_today", return_value=current):
            change(pms, "issue", 1)
            change(pms, "issue", 2)
            pms.reconcile_tasks(current)
            row = water(pms)
            assert row["issued_today"] == 3 and row["ewma_samples"] == i
            assert row["ewma_applied"] == [0, 0, 0] and row["daily_demand"] == [1, 3, 3]
            assert pms.overview(current + timedelta(days=1))["forecast"][0]["ewma_samples"] == i
        pms.reconcile_tasks(current + timedelta(days=1))
    pms.db.close()
    pms.db.open()
    now = start + timedelta(days=3)
    with patch("hotel_bot.pms.adapter.hotel_today", return_value=now):
        pms.reconcile_tasks()
        row = water(pms)
        assert row["ewma_samples"] == 3 and row["ewma_factor"] == 1.5
        assert (row["ewma_last_plan"], row["ewma_last_issued"]) == (2, 3)
        assert row["ewma_last_day"] == (now - timedelta(days=1)).isoformat()
        assert row["daily_bias"] == 1 and row["daily_demand"] == [4, 4, 4]
        change(pms, "settings", safety=0, daily_bias=1, ewma_enabled=False)
        assert water(pms)["daily_demand"] == [3, 3, 3]
        change(pms, "issue", 1)
        future = now + timedelta(days=4)
        pms.reconcile_tasks(future)
        assert water(pms, future)["ewma_factor"] == pytest.approx(1.2)
        assert water(pms, future)["ewma_samples"] == 4
        change(pms, "settings", safety=0, daily_bias=1, ewma_enabled=True, reset_ewma=True)
        assert water(pms)["ewma_samples"] == 0 and water(pms)["ewma_factor"] == 1
        assert water(pms)["issued_today"] == 1


def test_backorders_automated_issues_stockouts_and_non_consumption_do_not_train(pms):
    booking(pms, 2, status="checked_in")
    change(pms, "count", 0)
    pms.checkout_booking(pms.list_bookings()[0]["id"])
    pms.db.update_room_status("1502", "occupied", "宾客")
    change(pms, "receive", 5)
    change(pms, "issue", 2)
    assert water(pms)["issued_today"] == 2 and water(pms)["pending_issue"] == 0
    change(pms, "issue", 3)
    assert water(pms)["issued_today"] == 5
    pms.reconcile_tasks(hotel_today() + timedelta(days=1))
    assert water(pms)["ewma_samples"] == 0


def test_calibration_and_receipt_rollback_with_task_failure(pms):
    pms.db.update_room_status("1502", "occupied", "宾客")
    change(pms, "issue", 2)
    order = purchase(pms)
    before = pms.overview()
    pms.state.reset_mock()
    with patch("hotel_bot.pms.adapter.reconcile_tasks", side_effect=RuntimeError("task write failed")):
        with pytest.raises(RuntimeError):
            pms.update_purchase(order["id"], operation="receive", revision=0, quantity=10)
        with pytest.raises(RuntimeError):
            pms.reconcile_tasks(hotel_today() + timedelta(days=1))
    after = pms.overview()
    for key in ("forecast", "inventory_moves", "purchases", "tasks"):
        assert after[key] == before[key]
    pms.state.publish_event.assert_not_called()
    pms.reconcile_tasks(hotel_today() + timedelta(days=1))
    assert water(pms)["ewma_samples"] == 1


def test_future_orders_cannot_hide_earlier_shortage_or_inflate_physical_stock():
    start = date(2026, 12, 30)
    inventory = [{"item": "water", "stock": 6, "safety": 5, "daily_bias": 4, "par_level": 10, "reorder_point": 7}]
    orders = [
        {"item": "water", "remaining": n, "eta": (start + timedelta(days=i)).isoformat(), "status": "open"}
        for n, i in [(100, -1), (5, 2), (20, 2), (100, 3)]
    ]
    row = forecast([], [], inventory, start, purchases=orders)[0][0]
    assert row["stock"] == 6 and row["incoming_daily"] == [0, 0, 25]
    assert row["overdue_qty"] == 100 and row["in_transit_qty"] == 225
    assert row["next_eta"] == "2027-01-01" and row["shortage_date"] == start.isoformat()
    assert row["projected_end_stock"] == 19 and row["recommended_order_qty"] == 7
    assert forecast([], [], inventory, start, horizon_days=5, purchases=orders)[0][0]["incoming_qty"] == 125


def test_register_reschedule_partial_receipt_and_cancel_keep_one_continuous_ticket(pms):
    change(pms, "count", 20)
    change(pms, "settings", safety=20, daily_bias=4, par_level=90, reorder_point=35)
    pms.reconcile_tasks()
    first = tickets(pms)[0]["id"]
    w_rev = water(pms)["revision"]
    order = purchase(pms, offset=2)
    oid = order["id"]
    assert water(pms)["stock"] == 20
    assert water(pms)["recommended_order_qty"] == 8
    with pytest.raises(PmsValidationError, match="STALE_INVENTORY"):
        pms.create_purchase("water", quantity=70, eta=day(2), revision=0)
    with pytest.raises(PmsValidationError, match="PURCHASE_REQUIRED"):
        change(pms, "receive", 70)
    pms.update_purchase(oid, operation="reschedule", revision=0, eta=day())
    assert water(pms)["recommended_order_qty"] == 0
    assert tickets(pms)[0]["id"] == first and "待收货" in tickets(pms)[0]["title"]
    with pytest.raises(PmsValidationError, match="STALE_PURCHASE"):
        pms.update_purchase(oid, operation="receive", revision=0, quantity=10)
    with pytest.raises(PmsValidationError, match="INVALID_QUANTITY"):
        pms.update_purchase(oid, operation="receive", revision=1, quantity=71)
    partial = pms.update_purchase(oid, operation="receive", revision=1, quantity=10)
    assert partial["remaining"] == 60 and water(pms)["stock"] == 30
    assert water(pms)["incoming_qty"] == 60 and water(pms)["recommended_order_qty"] == 0
    assert pms.db.inventory_moves()[0]["purchase_id"] == oid
    pms.db.close()
    pms.db.open()
    cancelled = pms.update_purchase(oid, operation="cancel", revision=2)
    assert cancelled["remaining"] == 0 and cancelled["received"] == 10
    assert water(pms)["stock"] == 30 and water(pms)["recommended_order_qty"] == 60
    assert [t["id"] for t in tickets(pms)] == [first]
    with pytest.raises(PmsValidationError, match="STALE_PURCHASE"):
        pms.update_purchase(oid, operation="receive", revision=3, quantity=60)
    assert w_rev >= 0


def test_midnight_overdue_and_concurrent_receipt_are_idempotent(pms, tmp_path):
    change(pms, "count", 20)
    change(pms, "settings", safety=20, daily_bias=4, par_level=90, reorder_point=35)
    order = purchase(pms)
    current = hotel_today() + timedelta(days=1)
    mgr = PmsManager(pms, Settings(root=tmp_path, mock=True, voice_enabled=False), pms.state)
    try:
        midnight = datetime.combine(current, datetime.min.time(), tzinfo=CN_TZ)
        assert mgr.reconcile_due(midnight) and not mgr.reconcile_due(midnight)
        assert pms.overview(current)["stats"]["overdue_purchases"] == 1
        assert water(pms, current)["recommended_order_qty"] == 70 and "逾期" in tickets(pms)[0]["title"]

        def receive(_):
            try:
                return pms.update_purchase(order["id"], operation="receive", revision=0, quantity=70)["status"]
            except PmsValidationError as exc:
                return exc.code

        with patch("hotel_bot.pms.adapter.hotel_today", return_value=current), ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(receive, range(2))) == ["STALE_PURCHASE", "received"]
        assert water(pms)["stock"] == 90
        assert not tickets(pms)
    finally:
        mgr.close()


def test_explicit_unlinked_delivery_does_not_close_a_supplier_order(pms):
    purchase(pms, 60)
    change(pms, "receive", 4, unlinked_receipt=True)
    assert water(pms)["stock"] == 1084 and water(pms)["incoming_qty"] == 60
    assert pms.db.inventory_moves()[0]["purchase_id"] is None
    assert tickets(pms)[0]["payload"]["in_transit_qty"] == 60


@pytest.mark.parametrize("eta", ["", "2026-13-40", "2000-01-01", "20270101"])
def test_invalid_or_past_eta_is_rejected(pms, eta):
    with pytest.raises(PmsValidationError, match="INVALID_ETA"):
        pms.create_purchase("water", quantity=4, revision=0, eta=eta)
    assert not pms.overview()["purchases"] and water(pms)["revision"] == 0


def test_pms_supply_api_requires_revisions_and_resets_mock_ledger(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False), mock=True, enable_voice=False)
    with TestClient(app) as client:
        view = client.get("/api/pms/overview").json()
        headers = {"X-Pms-Revision": view["source_revision"]}
        body = {"item": "water", "revision": view["forecast"][0]["revision"], "quantity": 40, "eta": day()}
        url = "/api/pms/purchases"
        assert client.post(url, json=body).status_code == 422
        assert client.post(url, json=body, headers={"X-Pms-Revision": "stale"}).status_code == 409
        result = client.post(url, json=body, headers=headers).json()["purchase"]
        assert client.post(url, json=body, headers=headers).status_code == 409
        path = f"{url}/{result['id']}"
        receipt = {"revision": 0, "operation": "receive", "quantity": 10}
        assert client.post(path, json=receipt, headers=headers).json()["purchase"]["remaining"] == 30
        assert client.post(path, json=receipt, headers=headers).status_code == 409
        booked = {b["room_no"] for b in view["bookings"] if b["status"] in {"reserved", "checked_in"}}
        free_room = next(r["room_no"] for r in view["rooms"] if r["status"] == "vacant_clean" and r["room_no"] not in booked)
        guest = {"room_no": free_room, "booking_ref": "G-01", "guest_label": "宾客", "guest_count": 3}
        assert client.post("/api/pms/bookings", headers=headers, json={**guest, "guest_count": True}).status_code == 422
        assert client.post("/api/pms/bookings", headers=headers, json=guest).json()["booking"]["guest_count"] == 3
        with app.state.pms.write(view["source_revision"]) as local:
            change(local, "issue", 1)
            change(local, "settings", safety=1, daily_bias=0, ewma_enabled=False)
        assert client.post("/api/demo/reset").status_code == 200
        refreshed = client.get("/api/pms/overview").json()
        assert refreshed["source_revision"] != view["source_revision"]
        with app.state.pms.write(refreshed["source_revision"]) as local:
            assert not local.db.inventory_moves()
            assert [p["item"] for p in local.overview()["purchases"]] == ["water"]
            assert water(local)["ewma_enabled"] and not water(local)["issued_today"]
