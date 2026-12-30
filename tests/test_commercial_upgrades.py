"""Tests for commercial upgrades: TTS broadcast, reliable schedules, AI composer studio, PMS rules & manual tasks."""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import shutil

from fastapi.testclient import TestClient

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import CN_TZ
from hotel_bot.robot.backend import MockRobotBackend
from hotel_bot.web.app import create_app


def _make_settings(tmp_path: Path) -> Settings:
    (tmp_path / "config").mkdir(exist_ok=True)
    for name in ("pois.json", "fast_intents.yaml", "prompts.yaml", "hotel_knowledge.md", "asr_corrections.json"):
        shutil.copy2(ROOT / "config" / name, tmp_path / "config" / name)
    return Settings(
        root=tmp_path,
        mock=True,
        voice_enabled=False,
        llm_warmup=False,
        llm_api_key="test-key",
        llm_base_url="http://127.0.0.1:9999",
        llm_model="test-model",
    )


def test_manual_tts_broadcast_and_guards(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), mock=True, enable_voice=False)
    with TestClient(app) as client:
        ok = client.post(
            "/api/robot/tts",
            json={"text": "欢迎各位来宾光临南湖雷迪森酒店", "lang": "zh", "asset_id": "hotel_expr_welcome"},
        )
        assert ok.status_code == 200
        data = ok.json()
        assert data["ok"] is True
        assert data["screen_ok"] is True
        assert data["lang"] == "zh"

        stop = client.post("/api/robot/tts/stop")
        assert stop.status_code == 200
        assert stop.json()["ok"] is True

        # Privacy blocked (phone number)
        pii = client.post("/api/robot/tts", json={"text": "请拨打13812345678联系前台", "lang": "zh"})
        assert pii.status_code == 200
        assert pii.json()["ok"] is False
        assert pii.json()["error"] == "PRIVACY_BLOCKED"

        # Invalid language
        bad_lang = client.post("/api/robot/tts", json={"text": "Hello", "lang": "fr"})
        assert bad_lang.json()["error"] == "INVALID_LANG"

        # Busy task guard
        app.state.state.acquire_task({"kind": "nav", "poi_id": "front_desk"}, 20, owner_id="nav:test")
        try:
            busy = client.post("/api/robot/tts", json={"text": "测试播报", "lang": "zh"})
            assert busy.json()["ok"] is False
            assert busy.json()["error"] == "TASK_BUSY"
        finally:
            app.state.state.release_task("nav:test")


def test_schedule_static_fallback_busy_deferral_and_pause(tmp_path: Path, monkeypatch) -> None:
    # Exercise the supervision policy without opening an HDU connection.
    backend = MockRobotBackend()
    monkeypatch.setattr("hotel_bot.web.app.HduHttpBackend", lambda *args, **kwargs: backend)
    app = create_app(_make_settings(tmp_path), mock=False, enable_voice=False)
    with TestClient(app) as client:
        assert app.state.backend is backend and not app.state.mock
        created = client.post(
            "/api/programs",
            json={
                "name": "婚宴手势迎宾",
                "theme": "wedding",
                "description": "含动作节目",
                "items": [
                    {"type": "gesture", "label": "比心礼仪", "gesture_id": "hand_heart"},
                    {"type": "speech", "label": "祝福", "text": "祝福两位新人！", "lang": "zh"},
                ],
            },
        )
        assert created.status_code == 200
        prog = created.json()["program"]
        # PATCH checks the wall clock, so the single occurrence must still be in the future.
        now = datetime.now(CN_TZ).replace(microsecond=0)
        due = now + timedelta(minutes=10)
        res = app.state.workflows.schedule_program(
            program_id=prog["program_id"],
            revision=prog["revision"],
            run_at=due.isoformat(),
            now=now,
            fallback_static=True,
            busy_wait_sec=120,
        )
        assert res["ok"] is True
        sid = res["schedule"]["schedule_id"]

        # Heartbeat returned on GET
        listing = client.get("/api/programs/schedules").json()
        assert "scheduler" in listing
        assert "running" in listing["scheduler"]

        # Pause & resume
        paused = client.patch(f"/api/programs/schedules/{sid}", json={"enabled": False})
        assert paused.status_code == 200
        assert paused.json()["schedule"]["enabled"] is False
        resumed = client.patch(f"/api/programs/schedules/{sid}", json={"enabled": True})
        assert resumed.status_code == 200
        assert resumed.json()["schedule"]["enabled"] is True

        # Busy at due time -> deferred, NOT missed
        app.state.state.acquire_task({"kind": "nav", "poi_id": "front_desk"}, 20, owner_id="nav:busy")
        try:
            fired_busy = app.state.workflows.tick_schedules(now=due + timedelta(seconds=10))
            assert fired_busy == []
            sched_row = next(s for s in app.state.workflows.list_schedules() if s["schedule_id"] == sid)
            assert sched_row["waiting_for_idle"] is True
            assert sched_row["enabled"] is True
        finally:
            app.state.state.release_task("nav:busy")

        # Idle 70s after due (within 120s busy_wait_sec) & unsupervised -> auto static fallback!
        app.state.state.set_motion_paused(False, "")
        fired_idle = app.state.workflows.tick_schedules(now=due + timedelta(seconds=70))
        assert len(fired_idle) == 1
        assert fired_idle[0]["result"]["ok"] is True
        assert fired_idle[0]["result"]["static_mode"] is True
        sched_after = next(s for s in app.state.workflows.list_schedules() if s["schedule_id"] == sid)
        assert sched_after["last_status"] == "started_static"


def test_ai_composer_options_resources_and_refine(tmp_path: Path) -> None:
    calls: list[list[dict[str, str]]] = []

    def fake_llm(messages: list[dict[str, str]], tools: list) -> tuple[str, list, None]:
        calls.append(messages)
        if len(calls) == 1:
            return json.dumps({
                "name": "政企贵宾迎宾",
                "theme": "lobby_activity",
                "description": "双语静态迎宾",
                "items": [
                    {"type": "speech", "label": "中文迎宾", "text": "欢迎各位贵宾光临！", "lang": "zh"},
                    {"type": "speech", "label": "英文迎宾", "text": "Welcome to Landison Hotel!", "lang": "en"},
                ],
            }, ensure_ascii=False), [], None
        return json.dumps({
            "name": "政企贵宾迎宾（庄重版）",
            "theme": "lobby_activity",
            "description": "已按指令调整语气",
            "items": [
                {"type": "speech", "label": "中文致辞", "text": "尊敬的各位来宾，诚挚欢迎您莅临指导。", "lang": "zh"},
                {"type": "speech", "label": "英文致辞", "text": "Distinguished guests, welcome to Landison Hotel.", "lang": "en"},
            ],
        }, ensure_ascii=False), [], None

    app = create_app(_make_settings(tmp_path), mock=True, enable_voice=False, llm_caller=fake_llm)
    with TestClient(app) as client:
        inv = client.get("/api/programs/composer/resources")
        assert inv.status_code == 200
        assert inv.json()["ok"] is True
        assert "gestures" in inv.json()["resources"]

        # Privacy blocked
        pii = client.post("/api/programs/generate", json={"brief": "欢迎13900001111的客人"})
        assert pii.status_code == 400

        # Structured generate
        gen = client.post(
            "/api/programs/generate",
            json={
                "brief": "设计政企贵宾大堂迎宾",
                "options": {
                    "scene_preset": "政企贵宾接待",
                    "target_duration_sec": 30,
                    "langs": ["zh", "en"],
                    "tone": "庄重典雅",
                    "motion_mode": "static",
                    "step_count": 2,
                },
            },
        )
        assert gen.status_code == 200
        draft = gen.json()["program"]
        assert draft["review_state"] == "pending"
        assert draft["has_motion"] is False
        assert draft["revision"] == 1

        # Multi-turn refine
        ref = client.post(
            "/api/programs/refine",
            json={
                "program_id": draft["program_id"],
                "revision": draft["revision"],
                "instruction": "语气更庄重典雅一些",
                "motion_mode": "static",
            },
        )
        assert ref.status_code == 200
        refined = ref.json()["program"]
        assert refined["name"] == "政企贵宾迎宾（庄重版）"
        assert refined["revision"] == 2
        assert refined["review_state"] == "pending"

        # Stale revision rejected
        stale = client.post(
            "/api/programs/refine",
            json={
                "program_id": draft["program_id"],
                "revision": 1,
                "instruction": "再调整一次",
            },
        )
        assert stale.status_code == 409


def test_pms_ops_rules_manual_tasks_filters_and_batch(tmp_path: Path) -> None:
    app = create_app(_make_settings(tmp_path), mock=True, enable_voice=False)
    with TestClient(app) as client:
        ov = client.get("/api/pms/overview").json()
        rev = ov["source_revision"]
        rules = ov["ops_rules"]
        assert rules["checkout_cutoff_hour"] == 14

        # Create manual task flagged as high-priority exception
        manual = client.post(
            "/api/pms/tasks",
            headers={"X-Pms-Revision": rev},
            json={
                "title": "大堂茶歇台补水检查",
                "detail": "请工程与礼宾协同核查",
                "room_no": "",
                "priority": "urgent",
                "assignee_type": "engineering",
                "task_type": "custom",
                "is_exception": True,
            },
        )
        assert manual.status_code == 200
        manual_task = manual.json()["task"]
        assert manual_task["origin"] == "manual"
        assert manual_task["is_exception"] is True

        # Second manual task for batch test
        manual2 = client.post(
            "/api/pms/tasks",
            headers={"X-Pms-Revision": rev},
            json={"title": "廊灯灯泡巡检", "priority": "normal", "assignee_type": "engineering", "task_type": "custom"},
        )
        manual2_id = manual2.json()["task"]["id"]

        # Update rules: disable turnover_clean auto-tasks, enable maintenance_room exception, change cutoff to 12
        new_rules = json.loads(json.dumps(rules))
        new_rules["checkout_cutoff_hour"] = 12
        new_rules["auto_tasks"]["turnover_clean"]["enabled"] = False
        new_rules["exceptions"]["maintenance_room"]["enabled"] = True
        saved = client.put("/api/pms/rules", headers={"X-Pms-Revision": rev}, json={"rules": new_rules})
        assert saved.status_code == 200
        assert saved.json()["rules"]["checkout_cutoff_hour"] == 12
        assert saved.json()["rules"]["auto_tasks"]["turnover_clean"]["enabled"] is False

        # Manual task survives reconciliation & appears in overview exceptions
        ov2 = client.get("/api/pms/overview").json()
        assert any(e["type"] == "manual_exception" and e.get("task_id") == manual_task["id"] for e in ov2["exceptions"])
        assert any(e["type"] == "maintenance_room" for e in ov2["exceptions"])

        # Auto turnover_clean tasks should now be cancelled/absent from open tasks
        open_auto_clean = client.get("/api/pms/tasks?status=open&task_type=turnover_clean").json()
        assert open_auto_clean["total"] == 0

        # Filter manual engineering tasks
        filtered = client.get("/api/pms/tasks?status=open&origin=manual&assignee_type=engineering&q=茶歇").json()
        assert filtered["total"] == 1
        assert filtered["tasks"][0]["id"] == manual_task["id"]

        # Batch start & complete (also test skipping replenish if present)
        rep = client.get("/api/pms/tasks?status=open&task_type=consumables_replenish").json()["tasks"]
        batch_ids = [manual_task["id"], manual2_id] + ([rep[0]["id"]] if rep else [])
        started = client.post(
            "/api/pms/tasks/batch",
            headers={"X-Pms-Revision": rev},
            json={"task_ids": batch_ids, "action": "start"},
        ).json()
        assert manual_task["id"] in started["updated_ids"]
        assert manual2_id in started["updated_ids"]

        completed = client.post(
            "/api/pms/tasks/batch",
            headers={"X-Pms-Revision": rev},
            json={"task_ids": batch_ids, "action": "complete"},
        ).json()
        assert manual_task["id"] in completed["updated_ids"]
        assert manual2_id in completed["updated_ids"]
        if rep:
            assert any(s["id"] == rep[0]["id"] and s["error"] == "INVENTORY_REQUIRED" for s in completed["skipped"])
