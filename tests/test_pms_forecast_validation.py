"""Regression coverage for forecasts frozen before issue, and supply alternatives."""

from datetime import date, timedelta
from itertools import product
import shutil
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.pms import EmbeddedPmsAdapter
from hotel_bot.pms.errors import PmsValidationError
from hotel_bot.pms.forecast import _supply_plan
from hotel_bot.pms.supply import inventory_history
from hotel_bot.pms.validation import validation_report
from hotel_bot.web.app import create_app


START = date(2026, 12, 29)


def day(offset):
    return (START + timedelta(days=offset)).isoformat()


@pytest.fixture
def ledger(tmp_path):
    db = Database(tmp_path / "history.sqlite3")
    db.open()
    try:
        yield EmbeddedPmsAdapter(db, default_horizon_days=1)
    finally:
        db.close()


def report(ledger, offset=7, **options):
    params = {"days": 7, "example": False, "allow_example": True, "item": "water", **options}
    with ledger.db.transaction() as conn:
        return validation_report(conn, ledger.mode, today=START + timedelta(days=offset), **params)


def forecasts(ledger):
    with ledger.db.transaction() as conn:
        return [tuple(r) for r in conn.execute(
            "SELECT day,baseline,calibrated,stage FROM pms_forecast_history "
            "WHERE source_mode=? AND item='water' ORDER BY day", (ledger.mode,))]


def change(ledger, op, **fields):
    revision = next(r["revision"] for r in ledger.db.list_inventory() if r["item"] == "water")
    ledger.change_inventory("water", revision=revision, operation=op, **fields)


def test_one_day_task_horizon_still_freezes_the_next_day_without_training_leakage(ledger):
    for room in ("1501", "1502"):
        ledger.db.update_room_status(room, "occupied", "宾客")
    with patch("hotel_bot.pms.adapter.hotel_today", return_value=START):
        change(ledger, "count", quantity=200)
        change(ledger, "settings", safety=0, daily_bias=9)
    for i in range(5):
        current = START + timedelta(days=i)
        with patch("hotel_bot.pms.adapter.hotel_today", return_value=current):
            ledger.reconcile_tasks(current)
            if i == 4:
                # An extra occupied room on day four must not rewrite yesterday's prediction.
                ledger.db.update_room_status("1503", "occupied", "宾客")
            change(ledger, "issue", quantity=1)
            change(ledger, "issue", quantity=2 if i < 4 else 3)
            ledger.reconcile_tasks(current)
    saved = forecasts(ledger)
    assert saved[:3] == [(day(i), 2, None, "warming") for i in range(1, 4)]
    assert saved[3:] == [(day(4), 2, 3, "ready"), (day(5), 4, 6, "ready")]
    # Look-ahead reads of the overview and validation cannot seal or issue forecasts.
    assert ledger.overview(START, horizon_days=7)["task_horizon_days"] == 1
    assert report(ledger, 5)["daily"][-1]["status"] == "unsealed"
    assert report(ledger, 5)["matched_days"] == 0
    assert forecasts(ledger) == saved
    ledger.reconcile_tasks(START + timedelta(days=5))
    ledger.db.close()
    ledger.db.open()
    result = report(ledger, 5)
    assert result["daily"][-1] == {
        "day": day(4), "baseline": 2, "calibrated": 3, "issued": 4, "status": "ready",
    }
    assert result["matched_days"] == 1 and result["all_baseline"]["days"] == 4
    assert result["baseline"] == {"mae": 2, "wape": 50}
    assert result["calibrated"] == {"mae": 1, "wape": 25}


def test_paired_errors_are_weighted_and_only_use_sealed_comparable_days(ledger):
    with ledger.db.transaction() as conn:
        for i, stage, issued, excluded, sealed in [
            (0, "ready", 2, 0, 1), (1, "ready", 18, 0, 1), (2, "warming", 8, 0, 1),
            (3, "disabled", 8, 0, 1), (4, "ready", 9, 1, 1), (5, "ready", 9, 0, 0),
            (6, "ready", None, 0, 0), (7, "ready", 500, 0, 1),
        ]:
            conn.execute("INSERT INTO pms_forecast_history VALUES (?,?,?,?,?,?)",
                         (ledger.mode, day(i), "water", 10, 12 if stage == "ready" else None, stage))
            if issued:
                conn.execute("INSERT INTO pms_daily_usage VALUES (?,?,?,?,?,?,?)",
                             (ledger.mode, day(i), "water", 10, issued, excluded, sealed))
        conn.execute("INSERT INTO pms_daily_usage VALUES ('other',?,'water',100,999,0,1)", (day(6),))
    result = report(ledger)
    assert [r["status"] for r in result["daily"]] == [
        "ready", "ready", "warming", "disabled", "excluded", "unsealed", "unrecorded",
    ]
    assert result["matched_days"] == 2
    assert result["baseline"] == {"wape": 80, "mae": 8}
    assert result["calibrated"] == {"wape": 80, "mae": 8}
    assert result["all_baseline"] == {"days": 4, "wape": 55.5556, "mae": 5}
    assert result["daily"][5]["issued"] is None
    with ledger.db.transaction() as conn:
        conn.execute("DELETE FROM pms_forecast_history WHERE day IN (?,?)", (day(0), day(1)))
    cold = report(ledger)
    assert cold["daily"][0]["status"] == "no_snapshot"
    assert cold["all_baseline"] == {"days": 2, "wape": 25, "mae": 2}
    assert cold["baseline"] == cold["calibrated"] == {"mae": None, "wape": None}


@pytest.mark.parametrize("reason", ["stockout", "reset"])
def test_censored_or_reset_issues_are_not_scored(ledger, reason):
    ledger.db.update_room_status("1501", "occupied", "宾客")
    ledger.reconcile_tasks(START)
    with patch("hotel_bot.pms.adapter.hotel_today", return_value=START + timedelta(days=1)):
        change(ledger, "issue", quantity=1080 if reason == "stockout" else 1)
        if reason == "reset":
            change(ledger, "settings", safety=2, daily_bias=0, reset_ewma=True)
    ledger.reconcile_tasks(START + timedelta(days=2))
    result = report(ledger, 2)
    assert result["daily"][-1]["status"] == "excluded"
    assert result["all_baseline"]["days"] == 0


def test_reconciliation_replaces_tomorrow_only_and_rolls_back_atomically(ledger):
    ledger.reconcile_tasks(START)
    ledger.db.update_room_status("1501", "occupied", "宾客")
    with patch("hotel_bot.pms.adapter.reconcile_tasks", side_effect=RuntimeError("write failed")):
        with pytest.raises(RuntimeError, match="write failed"):
            ledger.reconcile_tasks(START)
    assert forecasts(ledger) == [(day(1), 0, None, "warming")]
    ledger.reconcile_tasks(START)
    assert forecasts(ledger) == [(day(1), 1, None, "warming")]
    with patch("hotel_bot.pms.adapter.hotel_today", return_value=START):
        change(ledger, "settings", safety=0, daily_bias=0, ewma_enabled=False)
        assert forecasts(ledger) == [(day(1), 1, None, "disabled")]
        rev = next(r["revision"] for r in ledger.db.list_inventory() if r["item"] == "water")
        ledger.set_item_active("water", revision=rev, active=False)
    assert not forecasts(ledger)
    with pytest.raises(PmsValidationError, match="UNKNOWN_ITEM"):
        report(ledger)


def test_mock_replay_is_consistent_across_windows_and_does_not_touch_the_ledger(ledger):
    before = ledger.overview(START)
    with ledger.db.transaction() as conn:
        changes = conn.total_changes
        month = report(ledger, days=30, example=True)
        assert month["matched_days"] == 30
        assert month["daily"][-7:] == report(ledger, example=True)["daily"]
        assert month["daily"][-14:] == report(ledger, days=14, example=True)["daily"]
        assert not report(ledger, example=True, item="dental")["daily"]
        assert all(r["day"] < day(7) for r in month["daily"])
        with pytest.raises(PmsValidationError, match="EXAMPLE_DISABLED") as exc:
            report(ledger, example=True, allow_example=False)
        assert exc.value.http_status == 403
        assert changes == conn.total_changes
    assert ledger.overview(START) == before
    assert not forecasts(ledger) and not report(ledger)["matched_days"]


def test_validation_endpoint_revision_window_unknown_item_and_reset(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False), mock=True, enable_voice=False)
    with TestClient(app) as client:
        info = client.get("/api/pms/overview").json()
        assert info["validation_supported"] and info["validation_example"]
        headers = {"X-Pms-Revision": info["source_revision"]}
        url = "/api/pms/forecast/water/validation"
        payload = client.get(url, headers=headers).json()
        assert payload["matched_days"] == 0 and len(payload["daily"]) == 30
        assert payload["source_revision"] == info["source_revision"]
        assert client.get(url + "?days=8", headers=headers).status_code == 400
        assert client.get(url + "?days=14&example=true", headers=headers).json()["matched_days"] == 14
        assert client.get(url.replace("water", "unknown"), headers=headers).status_code == 404
        assert client.get(url, headers={"X-Pms-Revision": "old"}).status_code == 409
        history = "/api/pms/inventory/water/history"
        assert info["inventory_history_supported"]
        assert client.get(history, headers=headers).json()["days"] == 14
        assert client.get(history + "?days=3", headers=headers).status_code == 400
        assert client.get(history.replace("water", "unknown"), headers=headers).status_code == 404
        with app.state.pms.write(info["source_revision"]) as local:
            with local.db.transaction() as conn:
                conn.execute("INSERT INTO pms_forecast_history VALUES (?,'2001-01-01','water',1,1,'ready')",
                             (local.mode,))
        assert client.post("/api/demo/reset").status_code == 200
        assert client.get(url, headers=headers).status_code == 409
        assert client.get(history, headers=headers).status_code == 409
        with app.state.pms.write(client.get("/api/pms/overview").json()["source_revision"]) as local:
            assert all(r[0] != "2001-01-01" for r in forecasts(local))


def test_history_preserves_unknown_days_and_distinguishes_movements_and_counts(ledger):
    with ledger.db.transaction() as conn:
        before = inventory_history(conn, "water", START, 7)
        assert [r["stock"] for r in before["daily"]] == [None] * 6 + [1080]
        for i, operation, old, new, safety in (
            (-4, "count", 20, 18, 20), (-4, "receive", 18, 30, 20),
            (-3, "issue", 30, 25, 20), (-3, "checkout_deduct", 25, 23, 20),
            (-2, "settings", 23, 23, 21), (0, "catalog_update", 23, 20, 20),
        ):
            conn.execute(
                "INSERT INTO pms_inventory_moves(ts,item,operation,stock_before,stock_after,"
                "safety_before,safety_after,bias_before,bias_after) VALUES (?,'water',?,?,?,20,?,0,0)",
                (day(i) + "T18:00:00+08:00", operation, old, new, safety),
            )
        changes = conn.total_changes
        rows = inventory_history(conn, "water", START, 7)["daily"]
        assert [r["stock"] for r in rows] == [None, None, 30, 23, 23, 23, 1080]
        assert rows[2]["adjustment"] == -2 and rows[2]["received"] == 12
        assert rows[3]["issued"] == 5 and rows[3]["turnover"] == 2
        assert rows[5]["safety"] == 21 and rows[5]["moves"] == 0
        assert rows[-1]["adjustment"] == -3 and conn.total_changes == changes


def test_history_uses_prior_balance_and_all_moves_even_when_recent_list_is_truncated(ledger):
    with ledger.db.transaction() as conn:
        conn.executemany(
            "INSERT INTO pms_inventory_moves(ts,item,operation,stock_before,stock_after,"
            "safety_before,safety_after,bias_before,bias_after) VALUES (?,'water',?,?,?,20,20,0,0)",
            [(day(-9), "count", 20, 60)] + [(day(-1), "issue", n, n - 1) for n in range(60, 20, -1)],
        )
        rows = inventory_history(conn, "water", START, 7)["daily"]
        assert rows[0]["stock"] == 60 and rows[0]["moves"] == 0
        assert rows[-2]["issued"] == rows[-2]["moves"] == 40
        assert rows[-1]["stock"] == 1080


def supply(daily, arrivals, stock=20, safety=20, par=0, reorder=0):
    return _supply_plan([day(i) for i in range(len(daily))], daily,
                        [{"eta": day(i), "remaining": n} for i, n in arrivals],
                        stock=stock, safety=safety, par_level=par, reorder_point=reorder)


def test_advance_late_receipts_instead_of_ordering_the_same_water_twice():
    row = supply([216, 217, 187], [(-1, 50), (2, 420), (2, 200), (3, 100)], par=90, reorder=35)
    assert row["projected_daily_stock"] == [-196, -413, 20]
    assert row["minimum_stock"] == -413 and row["stockout_date"] == day(0)
    assert row["overdue_qty"] == 50 and row["incoming_qty"] == 620
    assert row["recommended_order_qty"] == 433
    plan = row["advance_plan"]
    assert (plan["advance_qty"], plan["order_qty"]) == (433, 0)
    assert plan["projected_daily_stock"] == [20, 20, 20]
    assert plan["incoming_daily"] == [216, 217, 187]
    assert plan["moves"] == [
        {"from_date": day(2), "to_date": day(0), "quantity": 216},
        {"from_date": day(2), "to_date": day(1), "quantity": 217},
    ]


def test_advance_and_extra_purchase_or_only_reorder_trigger():
    result = supply([5, 4, 4], [(2, 10)])
    assert result["advance_plan"]["order_qty"] == 3
    assert result["advance_plan"]["advance_qty"] == 6
    assert result["advance_plan"]["projected_daily_stock"] == [20, 20, 20]
    assert result["stockout_date"] is None and result["shortage_date"] == day(0)
    reorder = supply([0, 0], [], safety=0, par=40, reorder=20)
    assert reorder["recommended_order_qty"] == 20 and reorder["advance_plan"] is None
    assert supply([20, 0], [], safety=0)["stockout_date"] is None
    assert supply([4, 5], [(-1, 100), (2, 100)])["advance_plan"] is None


def test_split_delivery_conserves_stock_and_covers_every_day_across_order_combinations():
    for needs in product((0, 2, 6), repeat=3):
        for arrivals in product((0, 3, 8), repeat=3):
            row = supply(list(needs), list(enumerate(arrivals)), stock=2, safety=3)
            plan = row["advance_plan"]
            if not plan:
                assert row["recommended_order_qty"] == max(0, 3 - row["projected_end_stock"])
                continue
            assert sum(plan["incoming_daily"]) == sum(arrivals)
            assert min(plan["incoming_daily"]) >= 0
            assert min(plan["projected_daily_stock"]) >= 3
            assert plan["projected_daily_stock"][-1] == row["projected_end_stock"] + plan["order_qty"]
            assert plan["order_qty"] == max(0, 3 - row["projected_end_stock"])
            assert all(m["from_date"] > m["to_date"] for m in plan["moves"])
            assert plan["advance_qty"] + plan["order_qty"] == row["recommended_order_qty"]
