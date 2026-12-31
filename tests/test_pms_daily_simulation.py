"""Daily hotel supply simulation must be repeatable, closed-day only and isolated."""

import csv
from datetime import date, datetime, time, timedelta, timezone
import io
import shutil
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient
import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import CN_TZ
from hotel_bot.pms.errors import PmsValidationError
from hotel_bot.pms.simulation import DAY, SupplySimulation
from hotel_bot.pms.sources import FullHotelPms
from hotel_bot.web.app import create_app


TODAY = date(2026, 12, 29)


@pytest.fixture
def simulation(tmp_path):
    ledger = SupplySimulation(tmp_path)
    with patch("hotel_bot.pms.simulation.uuid4", return_value=SimpleNamespace(hex="seed-for-regression")):
        ledger.advance(TODAY)
    try:
        yield ledger
    finally:
        ledger.close()


def test_history_is_consistent_with_the_export_the_forecast_and_daily_issues(simulation):
    data = simulation.overview(TODAY, 7)
    revision = data["source_revision"]
    assert data["simulation"]["start"] == "2026-09-30"
    assert data["simulation"]["end"] == "2026-12-28"
    assert len(data["forecast"]) == 13 and data["stats"]["read_only"]
    assert not data["staff_tasks_supported"] and not data["purchases_supported"]
    exported = list(csv.DictReader(io.StringIO(simulation.export(TODAY, revision))))
    assert len(exported) == 13 * 90
    assert len({r["入住间数"] for r in exported}) > 15
    assert all(0 <= int(r["入住间数"]) <= 225 for r in exported)
    assert len({(r["营业日"], r["耗材编码"]) for r in exported}) == 13 * 90
    for f in data["forecast"]:
        key = f["item"]
        history = simulation.history(TODAY, key, 90, revision)["daily"]
        assert history[-1]["stock"] == f["stock"]
        assert history[-14:] == simulation.history(TODAY, key, 14, revision)["daily"]
        matched = simulation.validation(TODAY, key, 90, revision)
        assert matched["daily"][-7:] == simulation.validation(TODAY, key, 7, revision)["daily"]
        lines = [r for r in exported if r["耗材编码"] == key]
        prior = int(lines[0]["期初库存"])
        for row, day, observed in zip(lines, history, matched["daily"], strict=True):
            assert row["营业日"] == day["day"] == observed["day"]
            assert int(row["入住间数"]) == day["occupied"]
            assert int(row["期初库存"]) == prior
            assert day["stock"] == int(row["期末库存"]) == prior + day["received"] - day["issued"] - day["turnover"]
            assert day["stock"] >= 0 and day["adjustment"] == 0
            assert day["issued"] == (observed["issued"] or 0) == int(row["常规领用"])
            if day["stock"] == 0:
                assert observed["status"] != "ready"
            prior = day["stock"]
        if key == "water":
            assert matched["matched_days"] > 50
            assert any(r["received"] for r in history)
            assert len({r["issued"] for r in history}) > 20
        if key == "dental":
            assert not matched["matched_days"] and not matched["all_baseline"]["days"]
            assert all(r["issued"] == 0 for r in history) and any(r["turnover"] for r in history)
    short = simulation.overview(TODAY, 3)
    times = [m["ts"] for m in short["inventory_moves"]]
    assert times == sorted(times, reverse=True)
    assert short["scenario_plan"] == data["scenario_plan"][:3]
    for f, g in zip(data["forecast"], short["forecast"], strict=True):
        assert f["daily_demand"][:3] == g["daily_demand"]


def test_rollover_is_idempotent_freezes_predictions_and_catches_up_after_restart(simulation):
    before = simulation.overview(TODAY, 3)
    rev = before["source_revision"]
    original = simulation.export(TODAY, rev)
    with simulation.db.transaction() as conn:
        changes = conn.total_changes
    simulation.advance(TODAY)
    assert simulation.export(TODAY, rev) == original
    with simulation.db.transaction() as conn:
        assert changes == conn.total_changes
        frozen = conn.execute("SELECT baseline,calibrated FROM pms_forecast_history WHERE item='water' AND day=?",
                              (TODAY.isoformat(),)).fetchone()
        assert conn.execute("SELECT MAX(day) FROM pms_daily_usage").fetchone()[0] == (TODAY - DAY).isoformat()
    simulation.close()
    simulation.advance(TODAY + DAY * 5)
    new = simulation.overview(TODAY + DAY * 5, 3)
    with pytest.raises(PmsValidationError, match="SIMULATION_CHANGED"):
        simulation.history(TODAY + DAY * 5, "water", 90, rev)
    assert new["source_revision"] != rev
    fresh = simulation.validation(TODAY + DAY * 5, "water", 90, new["source_revision"])
    assert fresh["daily"][-5]["day"] == TODAY.isoformat()
    assert tuple(frozen) == (fresh["daily"][-5]["baseline"], fresh["daily"][-5]["calibrated"])
    with simulation.db.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM simulation_days WHERE day>=?", (TODAY.isoformat(),)).fetchone()[0] == 5
        assert conn.execute("SELECT count(*) FROM pms_purchases WHERE received>quantity").fetchone()[0] == 0
        assert not conn.execute("SELECT item FROM pms_purchases WHERE status='open' GROUP BY item HAVING count(*)>1").fetchall()
        assert not conn.execute("SELECT day FROM pms_daily_usage WHERE sealed=0").fetchall()
        assert not conn.execute("SELECT day FROM pms_daily_usage JOIN pms_forecast_history USING(day,item) "
                                "WHERE planned<>baseline").fetchall()
    with pytest.raises(PmsValidationError, match="SIMULATION_DATE_CHANGED"):
        simulation.advance(TODAY)


def test_interrupted_catchup_rolls_back_and_retries_as_one_unit(simulation):
    old = simulation.overview(TODAY, 3)
    rev = old["source_revision"]
    snapshot = simulation.export(TODAY, rev)
    with patch("hotel_bot.pms.simulation.seal_usage", side_effect=RuntimeError("interrupted")):
        with pytest.raises(RuntimeError, match="interrupted"):
            simulation.advance(TODAY + DAY)
    assert simulation.overview(TODAY, 3) == old
    assert simulation.export(TODAY, rev) == snapshot
    simulation.advance(TODAY + DAY)
    assert simulation.overview(TODAY + DAY, 3)["simulation"]["end"] == TODAY.isoformat()


def test_scheduler_rolls_only_at_beijing_midnight_and_operational_ledger_is_unchanged(tmp_path):
    state = SimpleNamespace(mock=True, publish_event=lambda *args: None)
    cfg = Settings(root=tmp_path, mock=True)
    mgr = FullHotelPms(cfg, state)
    try:
        before = mgr.overview(TODAY)
        with patch("hotel_bot.pms.sources.hotel_today", return_value=TODAY), mgr.daily_simulation() as (sim, day):
            original = sim.overview(day, 3)
        assert before == mgr.overview(TODAY)
        assert not before["inventory_moves"] and before["forecast"][0]["stock"] == 1080
        with pytest.raises(PmsValidationError, match="PMS_SOURCE_CHANGED"):
            with mgr.write(original["source_revision"]):
                pytest.fail("Simulation revision opened the operating ledger")
        midnight = datetime.combine(TODAY + DAY, time(), tzinfo=CN_TZ).astimezone(timezone.utc)
        mgr.reconcile_due(midnight - timedelta(seconds=1))
        assert sim.overview(TODAY, 3) == original
        mgr.reconcile_due(midnight)
        next_day = sim.overview(TODAY + DAY, 3)
        assert next_day["simulation"]["end"] == TODAY.isoformat()
        mgr.reconcile_due(midnight + timedelta(hours=15))
        assert sim.overview(TODAY + DAY, 3) == next_day
        assert not mgr.overview(TODAY + DAY)["inventory_moves"]
    finally:
        mgr.close()


def test_real_mode_does_not_open_or_advance_the_simulation(tmp_path):
    state = SimpleNamespace(mock=False, publish_event=lambda *args: None)
    cfg = Settings(root=tmp_path, mock=False)
    mgr = FullHotelPms(cfg, state)
    try:
        assert not mgr.overview()["simulation_supported"]
        with pytest.raises(PmsValidationError, match="SIMULATION_DISABLED") as err:
            with mgr.daily_simulation():
                pytest.fail("Simulation must be mock only")
        assert err.value.http_status == 403
        mgr.reconcile_due(force=True)
        assert not (cfg.runtime_dir / "pms-supply-simulation.sqlite3").exists()
    finally:
        mgr.close()


def test_simulation_routes_require_the_independent_revision_and_reject_invalid_inputs(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False), mock=True, enable_voice=False)
    with TestClient(app) as client:
        base = "/api/pms/simulation"
        live = client.get("/api/pms/overview").json()
        assert live["simulation_supported"]
        overview = client.get(base).json()
        headers = {"X-Pms-Revision": overview["source_revision"]}
        for path in ("/water/history", "/water/validation", "/export.csv"):
            assert client.get(base + path).status_code == 422
            assert client.get(base + path, headers={"X-Pms-Revision": live["source_revision"]}).status_code == 409
        for path in ("/water/history", "/water/validation"):
            report = client.get(base + path + "?days=90", headers=headers).json()
            assert report["simulation"] and len(report["daily"]) == 90
            assert client.get(base + path + "?days=91", headers=headers).status_code == 400
            assert client.get(base + path.replace("water", "unknown"), headers=headers).status_code == 404
        download = client.get(base + "/export.csv", headers=headers)
        assert download.content.startswith(b"\xef\xbb\xbf") and len(download.text.splitlines()) == 1171
        assert client.get(base + "?horizon_days=2").status_code == 400
        assert client.get("/api/pms/overview").json() == live
        assert client.get("/api/pms/inventory/water/history?days=90").status_code == 400
        assert client.get("/api/pms/forecast/water/validation?days=90").status_code == 400
