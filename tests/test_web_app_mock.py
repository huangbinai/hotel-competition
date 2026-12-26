"""End-to-end FastAPI TestClient smoke tests for Hotel Bot V2 (--mock)."""

from __future__ import annotations

from pathlib import Path
import shutil

from fastapi.testclient import TestClient

from hotel_bot.config import ROOT, Settings
from hotel_bot.web.app import create_app


def test_web_app_mock_end_to_end(tmp_path: Path) -> None:
    (tmp_path / "config").mkdir()
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, tmp_path / "config" / name)

    isolated = Settings(root=tmp_path, mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(isolated, mock=True, enable_voice=False)

    with TestClient(app) as client:
        h = client.get("/api/health")
        assert h.status_code == 200
        hdata = h.json()
        assert hdata["status"] == "ok" and hdata["mock"] is True and hdata["robot_online"] is True

        d = client.post("/api/dialogue/test", json={"text": "带我去前台", "session_id": "t1"})
        assert d.status_code == 200
        assert d.json()["channel"] == "fast" and d.json()["intent"] == "guide"

        assert client.post("/api/robot/motion-pause", json={"paused": True, "reason": "pytest pause"}).json()["motion_paused"] is True
        assert client.post("/api/robot/goto", json={"poi_id": "elevator"}).json()["error"] == "MOTION_PAUSED"
        assert client.post("/api/robot/motion-pause", json={"paused": False}).json()["motion_paused"] is False

        assert client.post("/api/voice/mute", json={"muted": True}).json()["proactive_muted"] is True
        assert client.post("/api/voice/mute", json={"muted": False}).json()["proactive_muted"] is False

        hs = client.get("/api/head-screen/assets").json()
        assert len(hs["assets"]) == 21
        assert client.post("/api/head-screen/play", json={"asset_id": "hotel_expr_happy"}).json()["ok"] is True

        ov = client.get("/api/pms/overview").json()
        assert len(ov["rooms"]) == 30 and len(ov["forecast"]) == 13
        bad_b = client.post("/api/pms/bookings", json={"booking_ref": "B_BAD", "guest_label": "陈先生", "room_no": "1808", "vip": True})
        assert bad_b.status_code == 400 and "ROOM_NOT_FOUND" in bad_b.text

        b = client.post("/api/pms/bookings", json={"booking_ref": "B001", "guest_label": "陈先生", "room_no": "1501", "vip": True})
        assert b.status_code == 200 and b.json()["ok"] is True

        dup_b = client.post("/api/pms/bookings", json={"booking_ref": "B001", "guest_label": "陈先生", "room_no": "1502", "vip": False})
        assert dup_b.status_code == 409 and "DUPLICATE_BOOKING_REF" in dup_b.text

        bad_rm = client.patch("/api/pms/rooms/1501", json={"status": "invalid_state"})
        assert bad_rm.status_code == 400 and "INVALID_ROOM_STATUS" in bad_rm.text

        progs = client.get("/api/programs").json()
        assert len(progs["programs"]) == 4

        chk = client.post("/api/checkin/sessions", json={"guest_label": "李女士", "lang": "zh"}).json()
        assert chk["ok"] is True and chk["session"]["step"] == "welcome_kiosk"

        assert client.post("/api/robot/estop", json={"reason": "test"}).json()["ok"] is True
        assert client.post("/api/robot/goto", json={"poi_id": "front_desk"}).json()["error"] == "MOTION_PAUSED"
        assert client.post("/api/robot/unlock", json={"reason": "clear"}).json()["ok"] is True

        fc = client.post("/api/robot/floor-check", json={"role": "guest", "floor": "13F"}).json()
        assert fc["ok"] is False and fc["error"] == "WHITELIST_BLOCKED"

        assert client.get("/api/debug/logs?limit=20").json()["count"] >= 1
        st = client.get("/api/state").json()
        assert len(st["pois"]) == 9

        # Program schedules API
        sched = client.post(
            "/api/programs/schedules",
            json={"program_id": "prog_lobby_solo_dance", "cron_expr": "0 10 * * *"},
        )
        assert sched.status_code == 200 and sched.json()["ok"] is True
        sid = sched.json()["schedule"]["schedule_id"]
        assert any(s["schedule_id"] == sid for s in client.get("/api/programs/schedules").json()["schedules"])
        assert client.delete(f"/api/programs/schedules/{sid}").status_code == 200

        # WebSocket snapshot & live event delivery
        with client.websocket_connect("/ws") as ws:
            snap_msg = ws.receive_json()
            assert snap_msg["type"] == "snapshot" and len(snap_msg["data"]["pois"]) == 9
            client.post("/api/voice/mute", json={"muted": True})
            ev_msg = ws.receive_json()
            assert ev_msg["type"] == "event" and ev_msg["data"]["name"] == "mute_changed"
            client.post("/api/voice/mute", json={"muted": False})
