"""End-to-end catalog, count import and checkout consistency tests on disposable ledgers."""

from datetime import timedelta
import shutil
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient
import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.pms import EmbeddedPmsAdapter
from hotel_bot.pms.adapter import PmsValidationError, hotel_today
from hotel_bot.pms.catalog import COLUMNS
from hotel_bot.web.app import create_app


HEADER = ",".join(COLUMNS)
ROW = 'pad,"化妆棉,小包",包,10,3,18,6,1,3,2'
WATER = "water,饮用水,瓶,123,10,80,30,,,"


@pytest.fixture
def pms(tmp_path):
    db = Database(tmp_path / "catalog.sqlite3")
    db.open()
    try:
        yield EmbeddedPmsAdapter(db, state=Mock())
    finally:
        db.close()


def csv_text(*rows):
    return "\ufeff" + "\r\n".join((HEADER, *rows)) + "\r\n"


def load(pms, *rows):
    content = csv_text(*rows)
    token = pms.import_catalog(content)["token"]
    return pms.import_catalog(content, token=token)["applied"]


def item(pms, key="pad"):
    return next(row for row in pms.db.list_inventory() if row["item"] == key)


def toggle(pms, key, active):
    return pms.set_item_active(key, active=active, revision=item(pms, key)["revision"])


def test_custom_quotas_flow_to_forecast_staff_work_and_checkout(pms):
    assert load(pms, ROW) == 1
    assert load(pms, ROW) == 0
    toggle(pms, "water", False)
    today = hotel_today()
    stay = pms.create_booking(booking_ref="COUNT", guest_label="宾客", room_no="1501", guest_count=4,
                              check_in=today.isoformat(), check_out=(today + timedelta(days=2)).isoformat())
    view = pms.overview()
    assert not any(row["item"] == "water" for row in view["forecast"])
    assert view["forecast"][-1]["base_demand"] == [2, 1, 3]
    assert view["forecast"][-1]["label_zh"] == "化妆棉,小包"
    assert view["bom_catalog"]["room_types"]["family"]["checkout_turnover"]["pad"] == 3
    assert all("water" not in sc for sc in view["bom_catalog"]["room_types"]["family"].values())
    task = next(t for t in view["tasks"] if t["task_type"] == "pre_arrival_prep")
    assert task["payload"]["bom"]["pad"] == 2 and "water" not in task["payload"]["bom"]
    pms.checkin_booking(stay["id"])
    co = pms.checkout_booking(stay["id"])
    assert co["ok"] and not co["deduction"]["deducted"]
    # Checkout drives room status/tasks/forecast without deducting warehouse ledger per room.
    assert item(pms)["stock"] == 10
    assert not any(m["operation"] == "checkout_deduct" for m in pms.db.inventory_moves())
    assert next(t for t in pms.list_tasks(status="open") if t["task_type"] == "turnover_clean")["payload"]["bom"]["pad"] == 3


def test_delete_custom_item_and_protect_builtin(pms):
    load(pms, ROW)
    with pytest.raises(PmsValidationError, match="BUILTIN_ITEM"):
        pms.delete_item("water", revision=item(pms, "water")["revision"])
    order = pms.create_purchase("pad", quantity=5, eta=hotel_today().isoformat(), revision=item(pms)["revision"])
    with pytest.raises(PmsValidationError, match="OPEN_PURCHASE"):
        pms.delete_item("pad", revision=item(pms)["revision"])
    pms.update_purchase(order["id"], operation="cancel", revision=order["revision"])
    res = pms.delete_item("pad", revision=item(pms)["revision"])
    assert res == {"deleted": "pad"}
    assert not any(r["item"] == "pad" for r in pms.db.list_inventory())
    assert not any(m["item"] == "pad" for m in pms.db.inventory_moves())


def test_disable_restore_survive_reopen_and_reset_has_no_custom_stock(pms):
    load(pms, ROW, WATER)
    toggle(pms, "pad", False)
    toggle(pms, "water", False)
    pms.db.close()
    pms.db.open()
    assert len(pms.overview()["forecast"]) == 12
    assert item(pms)["stock"] == 10 and item(pms, "water")["stock"] == 123
    with pytest.raises(PmsValidationError, match="UNKNOWN_ITEM"):
        pms.change_inventory("pad", operation="issue", quantity=1, revision=item(pms)["revision"])
    with pytest.raises(PmsValidationError, match="UNKNOWN_ITEM"):
        pms.create_purchase("pad", quantity=1, eta=hotel_today().isoformat(), revision=item(pms)["revision"])
    with pytest.raises(PmsValidationError, match="已停用"):
        load(pms, ROW)
    toggle(pms, "pad", True)
    assert len(pms.overview()["forecast"]) == 13
    assert item(pms)["stock"] == 10
    assert pms.db.inventory_moves()[0]["operation"] == "catalog_restore"
    pms.db.reset_pms_for_demo()
    assert len(pms.db.list_inventory()) == 13
    assert item(pms, "water")["active"] and item(pms, "water")["stock"] == 1080
    assert not pms.db.inventory_moves()


def test_same_day_custom_arrival_counts_only_the_part_above_the_turnover_kit(pms):
    load(pms, ROW.replace(",1,3,2", ",0,1,3"))
    today = hotel_today()
    old = pms.db.create_booking(booking_ref="OLD", room_no="1501", guest_label="宾客", status="checked_in",
                                check_in=(today - timedelta(days=1)).isoformat(), check_out=today.isoformat())
    pms.db.update_room_status("1501", "occupied", "宾客")
    pms.create_booking(booking_ref="NEW", guest_label="宾客", room_no="1501")
    assert pms.consumables_forecast()[-1]["base_demand"][0] == 3
    assert pms.checkout_booking(old["id"])["deduction"]["deducted"] is False
    assert pms.consumables_forecast()[-1]["base_demand"][0] == 3
    rush = next(t for t in pms.list_tasks(status="open") if t["task_type"] == "rush_turnover")
    assert rush["payload"]["bom"]["pad"] == 3
    pms.update_room_status("1501", "vacant_clean")
    assert pms.consumables_forecast()[-1]["base_demand"][0] == 3
    pms.change_inventory("pad", operation="issue", quantity=2, revision=item(pms)["revision"])
    assert pms.consumables_forecast()[-1]["daily_demand"][0] == 1


def test_cannot_retire_outstanding_orders_or_backorders(pms):
    load(pms, ROW.replace(",10,", ",0,"))
    order = pms.create_purchase("pad", quantity=4, eta=hotel_today().isoformat(), revision=item(pms)["revision"])
    with pytest.raises(PmsValidationError, match="OPEN_PURCHASE"):
        toggle(pms, "pad", False)
    pms.update_purchase(order["id"], operation="cancel", revision=order["revision"])
    toggle(pms, "pad", False)
    assert not item(pms)["active"]


def test_disabling_an_item_cancels_its_shortage_ticket_without_claiming_receipt(pms):
    load(pms, ROW.replace(",10,", ",1,"))
    task = next(t for t in pms.list_tasks(status="open") if t["item"] == "pad")
    toggle(pms, "pad", False)
    assert pms.db.get_pms_task(pms.mode, task["id"])["status"] == "cancelled"
    toggle(pms, "pad", True)
    active = [t for t in pms.list_tasks(status="open") if t["item"] == "pad"]
    assert len(active) == 1 and active[0]["id"] != task["id"]


@pytest.mark.parametrize("row", [
    WATER, ROW.replace("pad,", "123,"), ROW.replace(",10,", ",-1,"), ROW.replace(",6,", ",100,"),
    ROW.replace(",1,3,", ",1.2,3,"), ROW.replace("化妆棉", "=SUM(A1)"), ROW.replace("化妆棉", "13812345678"),
    ROW.replace("包,10", "包,10,2"), ROW.replace(",1,3,2", ",1,,2"), 'pad,"未闭合,个,1,1,2,1,0,1,0',
    "shampoo,洗发露,瓶,0,0,0,0,1,2,3", "paper,纸巾,包,1,0,0,0,,,",
])
def test_bad_row_reports_location_and_rejects_entire_file(pms, row):
    before = pms.db.list_inventory()
    with pytest.raises(PmsValidationError, match="第 3 行"):
        pms.import_catalog(csv_text(WATER, row))
    assert pms.db.list_inventory() == before and not pms.db.inventory_moves()


def test_preview_rejects_stale_file_stale_counts_and_failure_rolls_back_every_row(pms):
    content = csv_text(ROW, WATER)
    plan = pms.import_catalog(content)
    assert [c["action"] for c in plan["changes"]] == ["create", "update"]
    assert plan["changes"][1]["before"]["stock"] == 1080
    assert len(pms.db.list_inventory()) == 13 and not pms.db.inventory_moves()
    with pytest.raises(PmsValidationError, match="STALE_CATALOG"):
        pms.import_catalog(content.replace("123", "124"), token=plan["token"])
    pms.change_inventory("water", operation="issue", quantity=1, revision=0)
    with pytest.raises(PmsValidationError, match="STALE_CATALOG"):
        pms.import_catalog(content, token=plan["token"])
    with patch.object(pms, "reconcile_tasks", side_effect=RuntimeError("abort")):
        with pytest.raises(RuntimeError, match="abort"):
            load(pms, ROW, WATER)
    assert len(pms.db.list_inventory()) == 13 and len(pms.db.inventory_moves()) == 1
    assert item(pms, "water")["stock"] == 1079
    assert load(pms, ROW, WATER) == 2
    assert item(pms, "water")["daily_bias"] == 0
    with pytest.raises(PmsValidationError, match="编码已存在"):
        pms.import_catalog(csv_text(ROW), create_only=True)


def test_api_csv_persists_on_restart_and_invalidates_previews_on_demo_reset(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False), mock=True, enable_voice=False)
    with TestClient(app) as client:
        view = client.get("/api/pms/overview").json()
        assert view["catalog_supported"] and view["catalog_columns"] == list(COLUMNS)
        assert sum(row["origin"].startswith("酒店 FAQ") for row in view["catalog"]) == 7
        url = "/api/pms/catalog/import"
        headers = {"X-Pms-Revision": view["source_revision"]}
        body = {"content": csv_text(ROW), "create_only": True}
        assert client.post(url, json=body).status_code == 422
        body["token"] = client.post(url, json=body, headers=headers).json()["token"]
        assert client.post(url, json=body, headers=headers).json() == {"applied": 1}
        path = "/api/pms/catalog/pad/active"
        status = {"revision": 0, "active": False}
        assert client.post(path, headers=headers, json=status).json() == {"active": False}
        assert client.post(path, headers=headers, json=status).status_code == 409
    with TestClient(app) as client:
        reopened = client.get("/api/pms/overview").json()
        assert reopened["stats"]["mode"] == "demo_225"
        assert not next(row for row in reopened["catalog"] if row["item"] == "pad")["active"]
        headers = {"X-Pms-Revision": reopened["source_revision"]}
        pending = {"content": csv_text(WATER)}
        pending["token"] = client.post(url, json=pending, headers=headers).json()["token"]
        assert client.post("/api/demo/reset").status_code == 200
        restored = client.get("/api/pms/overview").json()
        assert len(restored["catalog"]) == 13 and not restored["inventory_moves"]
        assert client.post(url, json=pending, headers=headers).status_code == 409
        assert client.post(url, json=body, headers=headers).status_code == 409
        assert client.post(path, json=status, headers=headers).status_code == 409
