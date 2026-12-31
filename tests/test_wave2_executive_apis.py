"""Tests for Wave 2 executive analytics, alert lifecycle, program CRUD, and mock-only showcase seeding."""

from __future__ import annotations

from pathlib import Path
import shutil
import sqlite3
import time

from fastapi.testclient import TestClient
import pytest

from hotel_bot.analytics import DEMAND_CATEGORIES, seed_mock_showcase
from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.state import AppState
from hotel_bot.web.app import create_app


def _copy_config(dst: Path) -> None:
    (dst / "config").mkdir(parents=True, exist_ok=True)
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, dst / "config" / name)


def test_dashboard_summary_mock_auto_seed_and_demo_reset(tmp_path: Path) -> None:
    _copy_config(tmp_path)
    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False)

    with TestClient(app) as client:
        resp = client.get("/api/dashboard/summary")
        assert resp.status_code == 200
        data = resp.json()

        assert data["mock"] is True
        assert data["generated_at"]
        assert data["robot"]["online"] is True
        assert data["robot"]["active_mode"] == "IDLE"
        assert data["robot"]["battery_pct"] == 92
        assert data["robot"]["floor"] == "1F"

        kpis = data["kpis"]
        assert kpis["total_dialogue_turns"] >= 30
        assert kpis["avg_response_ms"] is not None and kpis["avg_response_ms"] < 2000
        assert kpis["ota_triggered_count"] >= 5
        assert kpis["nav_arrived_count"] == 11
        assert kpis["nav_total_terminal"] == 12
        assert 0.8 <= kpis["nav_success_rate"] <= 1.0
        assert 0.8 <= kpis["task_completion_rate"] <= 1.0

        demands = data["top_demands"]
        assert len(demands) >= 6
        assert all(item["category"] in DEMAND_CATEGORIES for item in demands)
        assert [item["count"] for item in demands] == sorted((item["count"] for item in demands), reverse=True)

        dstats = data["dialogue_stats"]
        assert all(dstats["by_lang"][lang] > 0 for lang in ("zh", "en", "ja", "ko"))
        assert len(dstats["hourly_today"]) == 24
        assert sum(dstats["hourly_today"]) == dstats["today_total"]
        fa = dstats["first_audio"]
        assert fa["overall"]["count"] == dstats["total_turns"]
        assert fa["overall"]["p95_ms"] is not None
        assert fa["overall"]["under_2s_rate"] >= 0.9
        for lang in ("zh", "en", "ja", "ko"):
            grp = fa["by_lang"][lang]
            assert grp["count"] > 0 and grp["avg_ms"] is not None and grp["within_2s_pct"] >= 90.0

        occ = data["pms_summary"]["occupancy"]
        assert occ["total"] == 225
        assert 100 <= occ["occupied"] <= 215
        assert occ["dirty"] >= 4
        assert occ["occupancy_rate"] == pytest.approx(occ["occupied"] / 225, abs=0.002)
        assert data["pms_summary"]["shortage_items"] > 0
        assert data["pms_summary"]["replenishment_alerts"]
        first_alert = data["pms_summary"]["replenishment_alerts"][0]
        assert {"item", "label_zh", "stock", "safety", "demand_3d", "suggested", "unit"} <= set(first_alert)

        assert data["unacked_alerts_count"] == 1

        # Mutate state (create booking + ack alert), then verify /api/demo/reset restores clean baseline
        ov = client.get("/api/pms/overview").json()
        booked = {b["room_no"] for b in ov["bookings"] if b["status"] in {"reserved", "checked_in"}}
        free_room = next(r["room_no"] for r in ov["rooms"] if r["status"] == "vacant_clean" and r["room_no"] not in booked)
        extra = client.post(
            "/api/pms/bookings",
            json={"booking_ref": "TMP99", "guest_label": "钱先生", "room_no": free_room},
        )
        assert extra.status_code == 200
        alert_id = client.get("/api/alerts").json()["alerts"][0]["id"]
        assert client.post(f"/api/alerts/{alert_id}/ack").status_code == 200
        assert client.get("/api/alerts?unacknowledged_only=true").json()["unacked_count"] == 0

        reset = client.post("/api/demo/reset")
        assert reset.status_code == 200
        rdata = reset.json()
        assert rdata["ok"] is True and rdata["seeded"] is True
        assert rdata["summary"]["unacked_alerts_count"] == 1
        restored = client.get("/api/pms/bookings?limit=500").json()["bookings"]
        assert len(restored) == len(ov["bookings"]) and not any(b["booking_ref"] == "TMP99" for b in restored)
        assert sum(b["status"] == "checked_in" for b in restored) == occ["occupied"]


def test_real_mode_never_auto_seeds_and_forbids_demo_reset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hotel_bot.robot.backend import HduHttpBackend, RobotBackendError

    def _offline(_self, *_args, **_kwargs):
        raise RobotBackendError("BRIDGE_UNAVAILABLE", "offline_test_stub")

    monkeypatch.setattr(HduHttpBackend, "health", _offline)
    monkeypatch.setattr(HduHttpBackend, "telemetry", _offline)

    _copy_config(tmp_path)
    isolated = Settings(
        root=tmp_path,
        mock=False,
        voice_enabled=False,
        llm_api_key="",
        bridge_url="http://127.0.0.1:18799",
    )
    app = create_app(isolated, mock=False, enable_voice=False)

    with TestClient(app) as client:
        summary = client.get("/api/dashboard/summary").json()
        assert summary["mock"] is False
        assert summary["kpis"]["total_dialogue_turns"] == 0
        assert summary["kpis"]["ota_triggered_count"] == 0
        assert summary["top_demands"] == []
        assert summary["pms_summary"]["source_label"] == "全店演示"
        assert summary["pms_summary"]["occupancy"]["total"] == 225
        # Daily simulated hotel ledger is enabled even without an external PMS feed.
        assert 100 <= summary["pms_summary"]["occupancy"]["occupied"] <= 215
        assert app.state.db.list_rooms() == [] and app.state.db.count_bookings() == 0
        assert summary["unacked_alerts_count"] == 0
        assert client.get("/api/pms/bookings").json()["bookings"] != []

        # POST /api/demo/reset is strictly forbidden in real mode (HTTP 403)
        denied = client.post("/api/demo/reset")
        assert denied.status_code == 403
        assert "DEMO_RESET_FORBIDDEN_IN_REAL_MODE" in denied.text

        # Direct seeder call also refuses when state.mock is False
        with pytest.raises(PermissionError):
            seed_mock_showcase(app.state.db, app.state.state, force_reset=True)


def test_alert_ack_resolve_and_legacy_sqlite_migration(tmp_path: Path) -> None:
    # 1. Verify idempotent ALTER TABLE migration on a pre-Wave-2 SQLite database
    legacy_db_path = tmp_path / "legacy.sqlite3"
    conn = sqlite3.connect(str(legacy_db_path))
    conn.execute(
        """
        CREATE TABLE alerts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts TEXT NOT NULL,
            level TEXT NOT NULL,
            code TEXT NOT NULL,
            message TEXT NOT NULL,
            resolved INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    conn.execute(
        "INSERT INTO alerts (ts, level, code, message, resolved) VALUES (?, ?, ?, ?, 0)",
        ("2026-12-26T10:00:00+08:00", "WARN", "STAFF_ESCALATION", "旧库遗留告警"),
    )
    conn.commit()
    conn.close()

    migrated = Database(legacy_db_path)
    migrated.open()
    try:
        rows = migrated.list_alerts()
        assert len(rows) == 1
        assert rows[0]["message"] == "旧库遗留告警"
        assert rows[0]["acknowledged"] is False and rows[0]["resolved"] is False
        assert migrated.count_unacked_alerts() == 1
    finally:
        migrated.close()

    # 2. Verify HTTP alert lifecycle endpoints
    _copy_config(tmp_path)
    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False)

    with TestClient(app) as client:
        listed = client.get("/api/alerts").json()
        assert listed["count"] >= 1 and listed["unacked_count"] == 1
        aid = listed["alerts"][0]["id"]

        acked = client.post(f"/api/alerts/{aid}/ack")
        assert acked.status_code == 200
        assert acked.json()["alert"]["acknowledged"] is True
        assert acked.json()["alert"]["acknowledged_at"] is not None
        assert client.get("/api/alerts?unacknowledged_only=true").json()["count"] == 0

        bad_res = client.post(f"/api/alerts/{aid}/resolve", json={"resolution_code": "invalid_code"})
        assert bad_res.status_code == 400

        resolved = client.post(f"/api/alerts/{aid}/resolve", json={"resolution_code": "guest_assisted"})
        assert resolved.status_code == 200
        rdata = resolved.json()["alert"]
        assert rdata["resolved"] is True
        assert rdata["resolution_code"] == "guest_assisted"
        assert rdata["resolved_at"] is not None

        assert client.post("/api/alerts/999999/ack").status_code == 404
        assert client.post("/api/alerts/999999/resolve", json={"resolution_code": "other"}).status_code == 404


def test_program_timeline_put_delete_and_countdown_photo_step(tmp_path: Path) -> None:
    _copy_config(tmp_path)
    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False)

    with TestClient(app) as client:
        created = client.post(
            "/api/programs",
            json={
                "name": "评委迎宾定制节目",
                "theme": "lobby_activity",
                "description": "测试时间轴编排",
                "items": [
                    {"type": "expression", "label": "欢迎表情", "duration_sec": 0.05, "params": {"asset_id": "hotel_expr_welcome"}},
                    {"type": "speech", "label": "欢迎词", "duration_sec": 0.05, "params": {"text": "欢迎各位评委莅临！"}},
                    {"type": "countdown_photo", "label": "合影倒计时", "duration_sec": 0.05},
                ],
            },
        )
        assert created.status_code == 200
        pid = created.json()["program"]["program_id"]

        # PUT updates existing program cleanly
        updated = client.put(
            f"/api/programs/{pid}",
            json={
                "name": "评委迎宾定制节目（已修订）",
                "theme": "wedding",
                "description": "新增比心步骤",
                "items": [
                    {"type": "head_screen", "label": "婚宴屏", "asset_id": "hotel_banner_wedding", "duration_sec": 0.2},
                    {"type": "gesture", "label": "比心", "gesture_id": "hand_heart", "duration_sec": 0.2},
                    {"type": "countdown_photo", "label": "合影留念", "duration_sec": 0.2},
                ],
            },
        )
        assert updated.status_code == 200
        assert updated.json()["program"]["name"] == "评委迎宾定制节目（已修订）"
        assert len(updated.json()["program"]["items"]) == 3

        assert client.put("/api/programs/prog_missing", json={"name": "x", "items": []}).status_code == 404

        # Cannot DELETE a currently running program (HTTP 409)
        started = client.post(f"/api/programs/{pid}/start")
        assert started.status_code == 200 and started.json()["ok"] is True
        time.sleep(0.05)
        del_busy = client.delete(f"/api/programs/{pid}")
        assert del_busy.status_code == 409

        # Stop then DELETE succeeds
        assert client.post("/api/programs/stop").status_code == 200
        deleted = client.delete(f"/api/programs/{pid}")
        assert deleted.status_code == 200 and deleted.json()["ok"] is True
        assert client.delete(f"/api/programs/{pid}").status_code == 404


@pytest.mark.parametrize("hour,minute", [(0, 30), (15, 0)])
def test_mock_seed_timestamps_never_exceed_now(hour: int, minute: int) -> None:
    from datetime import datetime, timedelta, timezone
    from hotel_bot.analytics import build_dashboard_summary
    from hotel_bot.pms.adapter import EmbeddedPmsAdapter
    from hotel_bot.robot.backend import MockRobotBackend
    from hotel_bot.robot.service import RobotService

    cn = timezone(timedelta(hours=8))
    fixed_now = datetime(2026, 12, 27, hour, minute, 0, tzinfo=cn)
    pois = Settings.load().load_pois()["pois"]
    db = Database(":memory:")
    db.open()
    try:
        state = AppState(db, pois=pois, mock=True)
        robot = RobotService(MockRobotBackend(), state, db, pois=pois)
        pms = EmbeddedPmsAdapter(db, state=state)

        assert seed_mock_showcase(db, state, force_reset=True, now=fixed_now) is True

        for turn in db.list_dialogue_turns(limit=500):
            assert datetime.fromisoformat(turn["ts"]) <= fixed_now
        events = db.list_events(limit=500)
        for ev in events:
            assert datetime.fromisoformat(ev["ts"]) <= fixed_now
        # Events are stored newest-first (monotonic non-increasing timestamps)
        ev_times = [datetime.fromisoformat(ev["ts"]) for ev in events]
        assert ev_times == sorted(ev_times, reverse=True)

        for alert in db.list_alerts(limit=50):
            assert datetime.fromisoformat(alert["ts"]) <= fixed_now
        for run in db.list_program_runs(limit=50):
            assert datetime.fromisoformat(run["ts"]) <= fixed_now

        summary = build_dashboard_summary(db, robot, state, pms, now=fixed_now)
        hourly = summary["dialogue_stats"]["hourly_today"]
        assert all(hourly[h] == 0 for h in range(hour + 1, 24)), f"future hourly bars at {hour:02d}:{minute:02d}: {hourly}"
        assert summary["dialogue_stats"]["today_total"] > 0
        if hour == 0:
            assert summary["dialogue_stats"]["yesterday_total"] > 0
        robot.shutdown()
    finally:
        db.close()


def test_bookings_have_no_membership_or_welcome_dispatch(tmp_path: Path) -> None:
    _copy_config(tmp_path)
    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False)

    with TestClient(app) as client:
        # 1. Confirm zero VIP / 贵宾 clutter in seeded mock bookings, programs, and events
        ov = client.get("/api/pms/overview").json()
        assert ov["bookings"]
        assert all("vip" not in b for b in ov["bookings"])
        assert {"vip_bookings", "manual_welcome"}.isdisjoint(ov["stats"])
        assert all("vip" not in b["guest_label"].lower() and "贵宾" not in b["guest_label"] for b in ov["bookings"])

        progs = client.get("/api/programs").json()["programs"]
        assert all(p["theme"] != "vip_ceremony" for p in progs)
        assert all("vip" not in p["name"].lower() and "vip" not in p["description"].lower() for p in progs)

        summary = client.get("/api/dashboard/summary").json()
        for ev in summary["recent_events"]:
            assert "vip" not in ev["name"].lower()
            assert "vip" not in str(ev.get("payload", {})).lower()

        # Older clients may still send a retired flag or try either old dispatch route.
        ov = client.get("/api/pms/overview").json()
        booked = {b["room_no"] for b in ov["bookings"] if b["status"] in {"reserved", "checked_in"}}
        free_room = next(r["room_no"] for r in ov["rooms"] if r["status"] == "vacant_clean" and r["room_no"] not in booked)
        created = client.post("/api/pms/bookings", json={
            "booking_ref": "STD001", "guest_label": "孙先生", "room_no": free_room, "vip": True,
        })
        assert created.status_code == 200 and "vip" not in created.json()["booking"]
        bid = created.json()["booking"]["id"]
        schema = app.openapi()
        assert "vip" not in schema["components"]["schemas"]["BookingCreateBody"]["properties"]
        for path in ("welcome", "vip-welcome"):
            assert f"/api/pms/bookings/{{booking_id}}/{path}" not in schema["paths"]
            assert client.post(f"/api/pms/bookings/{bid}/{path}").status_code in (404, 405)
        assert client.post(f"/api/pms/bookings/{bid}/checkin").json()["ok"]
        assert client.post(f"/api/pms/bookings/{bid}/checkout").json()["ok"]
        assert app.state.state.get_active_task() is None
        assert not any(c["cmd"] in {"navigate", "play_tts", "play_action", "play_mcap"} for c in app.state.backend.commands)
        assert all("welcome" not in ev["name"] for ev in app.state.db.list_events(limit=10) if ev["category"] == "pms")

        # Default check-in session guest label is 宾客 (not 贵宾)
        chk = client.post("/api/checkin/sessions", json={})
        assert chk.status_code == 200 and chk.json()["session"]["guest_label"] == "宾客"
