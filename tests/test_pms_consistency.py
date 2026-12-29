"""Regression tests for employee-only PMS operations, including retries and business-day boundaries."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from unittest.mock import Mock, patch

import httpx
import pytest

from hotel_bot.config import Settings
from hotel_bot.db import CN_TZ, Database
from hotel_bot.pms import EmbeddedPmsAdapter, PmsManager
from hotel_bot.pms.adapter import PmsValidationError, hotel_today


@pytest.fixture
def pms():
    db = Database(":memory:")
    db.open()
    try:
        yield EmbeddedPmsAdapter(db, state=Mock())
    finally:
        db.close()


def day(n=0):
    return (hotel_today() + timedelta(days=n)).isoformat()


def book(pms, ref="A", room="1501", **kwargs):
    return pms.create_booking(booking_ref=ref, guest_label="宾客", room_no=room, **kwargs)


def water(pms, today=None):
    return next(row for row in pms.consumables_forecast(today) if row["item"] == "water")


def stock(pms, quantity, operation="count"):
    return pms.change_inventory("water", operation=operation, revision=water(pms)["revision"], quantity=quantity)


def active(pms, kind):
    return [t for t in pms.list_tasks(status="open", limit=500) if t["task_type"] == kind
            and (t["item"] == "water" or t["room_no"] == "1501")]


@pytest.mark.parametrize("mark_clean", [True, False])
def test_replayed_completion_never_cleans_the_next_cycle(pms, mark_clean):
    pms.update_room_status("1501", "dirty")
    old = active(pms, "turnover_clean")[0]["id"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: pms.complete_task(old, complete_cleaning=mark_clean), range(2)))
    assert results[0] == results[1]
    assert sum(c.args[1] == "task_completed" for c in pms.state.publish_event.call_args_list) == 1
    if not mark_clean:
        pms.complete_task(old, complete_cleaning=True)
        assert pms.db.get_room("1501")["status"] == "dirty"
        pms.update_room_status("1501", "vacant_clean")
    pms.update_room_status("1501", "dirty")
    new = active(pms, "turnover_clean")[0]
    pms.state.reset_mock()
    pms.complete_task(old, complete_cleaning=True)
    assert pms.db.get_room("1501")["status"] == "dirty"
    assert active(pms, "turnover_clean") == [new] and new["id"] != old
    pms.state.publish_event.assert_not_called()


@pytest.mark.parametrize("failure", ["apply_checkout_deduction", "reconcile_tasks"])
def test_checkout_rolls_back_and_retry_deducts_once(pms, failure):
    reservation = book(pms, status="checked_in")
    pms.state.reset_mock()
    with patch("hotel_bot.pms.adapter." + failure, side_effect=RuntimeError("simulated write failure")):
        with pytest.raises(RuntimeError, match="simulated"):
            pms.checkout_booking(reservation["id"])
    assert pms.db.get_room("1501")["status"] == "occupied"
    assert pms.db.get_booking(reservation["id"])["status"] == "checked_in"
    assert water(pms)["stock"] == 20 and not pms.db.inventory_moves()
    assert not active(pms, "turnover_clean")
    pms.state.publish_event.assert_not_called()
    assert pms.checkout_booking(reservation["id"])["ok"]
    assert not pms.checkout_booking(reservation["id"])["ok"]
    assert water(pms)["stock"] == 18 and len(active(pms, "turnover_clean")) == 1


def test_mutations_and_task_updates_share_a_transaction(pms):
    with patch("hotel_bot.pms.adapter.reconcile_tasks", side_effect=RuntimeError("fail")):
        for action in (lambda: book(pms), lambda: pms.update_room_status("1501", "dirty"), lambda: stock(pms, 100)):
            with pytest.raises(RuntimeError, match="fail"):
                action()
    assert pms.db.get_room("1501")["status"] == "vacant_clean" and not pms.list_bookings()
    assert water(pms)["stock"] == 20 and not pms.db.inventory_moves()
    pms.state.publish_event.assert_not_called()


def test_same_day_turn_and_a_second_real_checkout(pms):
    stay = pms.db.create_booking(booking_ref="A", room_no="1501", guest_label="宾客", status="checked_in",
                                check_in=day(-1), check_out=day())
    pms.db.update_room_status("1501", "occupied", "宾客")
    arriving = book(pms, "B")
    assert water(pms)["base_demand"][0] == 2
    pms.checkout_booking(stay["id"])
    assert water(pms)["stock"] == 18 and water(pms)["base_demand"][0] == 0
    pms.complete_task(active(pms, "turnover_clean")[0]["id"], complete_cleaning=True)
    assert water(pms)["base_demand"][0] == 0
    assert pms.checkin_booking(arriving["id"])["ok"] and water(pms)["base_demand"][0] == 0
    pms.checkout_booking(arriving["id"])
    assert water(pms)["stock"] == 16 and water(pms)["base_demand"][0] == 0
    assert water(pms, hotel_today() + timedelta(days=1))["base_demand"][0] == 0
    pms.update_room_status("1501", "vacant_clean")
    pms.update_room_status("1501", "dirty")
    assert water(pms)["base_demand"][0] == 2


@pytest.mark.parametrize("initial", [0, 1])
def test_unissued_items_survive_cleaning_and_are_settled_by_actual_issue(pms, initial):
    stock(pms, initial)
    stay = book(pms, status="checked_in")
    deduction = pms.checkout_booking(stay["id"])["deduction"]
    assert deduction["items"]["water"] == initial and deduction["pending"]["water"] == 2 - initial
    pms.update_room_status("1501", "vacant_clean")
    assert water(pms)["base_demand"][0] == 2 - initial
    assert water(pms, hotel_today() + timedelta(days=1))["pending_issue"] == 2 - initial
    stock(pms, 10, "receive")
    assert water(pms)["pending_issue"] == 2 - initial
    stock(pms, 2 - initial, "issue")
    assert water(pms)["pending_issue"] == 0 and water(pms)["stock"] == 8 + initial


def test_multiple_reorder_cycles_and_no_duplicate_overnight(pms):
    pms.reconcile_tasks()
    first = active(pms, "consumables_replenish")[0]
    with pytest.raises(PmsValidationError, match="INVENTORY_REQUIRED"):
        pms.complete_task(first["id"])
    pms.reconcile_tasks(hotel_today() + timedelta(days=1))
    assert [t["id"] for t in active(pms, "consumables_replenish")] == [first["id"]]
    stock(pms, 100)
    assert not active(pms, "consumables_replenish")
    stock(pms, 95, "issue")
    reopened = active(pms, "consumables_replenish")[0]
    assert reopened["id"] != first["id"]
    assert next(o for o in pms.overview()["replenishment_orders"] if o["item"] == "water")["task_id"] == reopened["id"]


def test_active_arrivals_outlive_history_window_and_reopen_after_cleaning(pms):
    reservation = book(pms)
    initial = active(pms, "pre_arrival_prep")[0]
    with pms.db.transaction():
        for i in range(501):
            pms.db.create_booking(booking_ref=f"OLD{i}", guest_label="宾客", status="cancelled", room_no="1502")
    pms.update_room_status("1501", "dirty")
    assert len(active(pms, "rush_turnover")) == 1 and not active(pms, "pre_arrival_prep")
    pms.update_room_status("1501", "vacant_clean")
    assert active(pms, "pre_arrival_prep")[0]["id"] != initial["id"]
    pms.checkin_booking(reservation["id"])
    assert not active(pms, "pre_arrival_prep")


def test_queue_counts_all_pages_including_hidden_replenishment_tasks():
    db = Database(":memory:", seed_rooms=[(str(1500+i), 15, "twin", "标准间", "dirty") for i in range(1, 70)])
    db.open()
    try:
        pms = EmbeddedPmsAdapter(db)
        pms.reconcile_tasks()
        overview = pms.overview()
        page1 = pms.list_tasks(status="open", limit=50)
        page2 = pms.list_tasks(status="open", limit=50, offset=50)
        assert overview["stats"]["open_tasks_count"] == len({t["id"] for t in page1 + page2}) > 69
        assert all(order["task_id"] for order in overview["replenishment_orders"])
        assert not pms.list_tasks(status="done")
    finally:
        db.close()


def manager(pms, tmp_path):
    return PmsManager(pms, Settings(root=tmp_path, mock=True, voice_enabled=False), pms.state)


def test_scheduler_midnight_cutoff_restart_and_retry(pms, tmp_path):
    mgr = manager(pms, tmp_path)
    tomorrow = hotel_today() + timedelta(days=1)
    midnight = datetime.combine(tomorrow, datetime.min.time(), tzinfo=CN_TZ)
    book(pms, check_in=day(1), check_out=day(3))
    book(pms, "B", "1502", status="checked_in")
    assert not active(pms, "pre_arrival_prep")
    try:
        assert mgr.reconcile_due(midnight)
        assert len(active(pms, "pre_arrival_prep")) == 1
        assert not mgr.reconcile_due(midnight.replace(hour=13, minute=59))
        cutoff = midnight.replace(hour=14)
        with patch.object(pms, "reconcile_tasks", side_effect=RuntimeError("fail")):
            with pytest.raises(RuntimeError, match="fail"):
                mgr.reconcile_due(cutoff)
        assert mgr.reconcile_due(cutoff)
        assert not mgr.reconcile_due(cutoff)
        mgr.reconcile_due(cutoff, force=True)
        assert len([t for t in mgr.list_tasks(status="open") if t["task_type"] == "overdue_followup"]) == 1
    finally:
        mgr.close()


def snapshot():
    return {"rooms": [{"room_no": "1501", "floor": 15, "room_type": "twin", "status": "occupied"}],
            "bookings": [{"room_no": "1501", "status": "checked_in", "booking_ref": "A",
                         "check_in": day(), "check_out": day(1)}]}


def configure(mgr, data, name="a", activate=True):
    return mgr.configure_external_http(f"https://{name}.invalid/snapshot", activate=activate,
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=data)))


@pytest.mark.parametrize("fail_at", ["deduction", "overview"])
def test_external_retry_reconfiguration_and_restart_preserve_last_success(pms, tmp_path, fail_at):
    mgr = manager(pms, tmp_path)
    data = snapshot()
    first = configure(mgr, data)
    rev = first["source_revision"]
    with mgr.write(rev) as ext:
        stock(ext, 20)
    data["rooms"][0]["status"] = "dirty"
    data["bookings"][0]["status"] = "checked_out"
    target = "hotel_bot.pms.sources.apply_checkout_deduction" if fail_at == "deduction" else "hotel_bot.pms.sources.HttpPmsAdapter.overview"
    try:
        with patch(target, side_effect=RuntimeError("simulated")), pytest.raises(PmsValidationError, match="PMS_SYNC_FAILED"):
            mgr.switch("external_http", rev)
        old = mgr.overview()
        assert old["source_revision"] == rev and old["bookings"][0]["status"] == "checked_in"
        assert old["forecast"][0]["stock"] == 20 and not active(ext, "turnover_clean")
        mgr.close()
        mgr = manager(pms, tmp_path)
        for _ in range(2):
            result = configure(mgr, data)
            assert result["forecast"][0]["stock"] == 18
            assert len([m for m in result["inventory_moves"] if m["operation"] == "checkout_deduct" and m["item"] == "water"]) == 1
    finally:
        mgr.close()


def test_draft_source_does_not_replace_active_and_stocks_are_isolated(pms, tmp_path):
    mgr = manager(pms, tmp_path)
    data = snapshot()
    try:
        rev = configure(mgr, data)["source_revision"]
        with mgr.write(rev) as ext:
            stock(ext, 70)
        draft = configure(mgr, {}, "b", activate=False)
        assert draft["source_revision"] == rev and not draft["external_config"]["active"]
        with pytest.raises(PmsValidationError, match="PMS_SYNC_FAILED"):
            mgr.switch("external_http", rev)
        assert mgr.overview()["forecast"][0]["stock"] == 70
        assert configure(mgr, data, "b")["forecast"][0]["stock"] == 0
        assert configure(mgr, data)["forecast"][0]["stock"] == 70
    finally:
        mgr.close()


@pytest.mark.parametrize("new_state", ["cancelled", "checked_in", "removed"])
def test_external_arrival_order_expires_on_snapshot_change(pms, tmp_path, new_state):
    mgr = manager(pms, tmp_path)
    data = snapshot()
    data["rooms"][0]["status"] = "vacant_clean"
    data["bookings"][0]["status"] = "reserved"
    try:
        rev = configure(mgr, data)["source_revision"]
        assert len([t for t in mgr.list_tasks(status="open") if t["task_type"] == "pre_arrival_prep"]) == 1
        if new_state == "removed":
            data["bookings"].clear()
        else:
            data["bookings"][0]["status"] = new_state
        if new_state == "checked_in":
            data["rooms"][0]["status"] = "occupied"
        mgr.switch("external_http", rev)
        assert not [t for t in mgr.list_tasks(status="open") if t["task_type"] == "pre_arrival_prep"]
    finally:
        mgr.close()


def test_failed_plugin_validation_leaves_registration_and_revision_untouched(pms, tmp_path):
    mgr = manager(pms, tmp_path)
    before = mgr.overview()
    failed = EmbeddedPmsAdapter(Database(":memory:"), owns_db=True)
    try:
        with patch.object(failed, "overview", side_effect=RuntimeError("bad plugin")):
            with pytest.raises(RuntimeError, match="bad plugin"):
                mgr.register_adapter(failed, activate=True)
        assert mgr.overview()["source_revision"] == before["source_revision"]
        with mgr.write(before["source_revision"]) as current:
            assert current is pms
        mgr.switch(pms.mode, before["source_revision"])
    finally:
        mgr.close()


def test_custom_reorder_point_without_par_always_gives_actionable_quantity(pms):
    pms.change_inventory("water", operation="settings", revision=0, safety=0, daily_bias=0,
                         reorder_point=20, par_level=0)
    assert water(pms)["recommended_order_qty"] == 1
    stock(pms, 1, "receive")
    assert not active(pms, "consumables_replenish")


def test_committed_switch_and_stock_change_survive_notification_failure(pms, tmp_path, caplog):
    mgr = manager(pms, tmp_path)
    try:
        pms.state.publish_event.side_effect = RuntimeError("simulated event outage")
        view = configure(mgr, snapshot())
        with mgr.write(view["source_revision"]) as ext:
            stock(ext, 55)
        assert mgr.overview()["forecast"][0]["stock"] == 55
        assert "Could not publish committed PMS event" in caplog.text
    finally:
        mgr.close()


def test_snapshot_refresh_and_source_replacement_use_the_same_durable_baseline(pms, tmp_path):
    mgr = manager(pms, tmp_path)
    try:
        data = snapshot()
        view = configure(mgr, data)
        with mgr.write(view["source_revision"]) as ext:
            stock(ext, 20)
        data["rooms"][0]["status"] = "dirty"
        data["bookings"].clear()
        assert configure(mgr, data)["forecast"][0]["stock"] == 18
        assert configure(mgr, data)["forecast"][0]["stock"] == 18
    finally:
        mgr.close()
