"""Hotel callback compatibility checks. No agent, live AI, dataset or device is used."""

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from hub.config import HubConfig
from hub.d_dialogue_client import DDialogueClient
from modules.module_c_dashboard.backend.main import create_app


pytestmark = pytest.mark.asyncio
SDK = Path(__file__).resolve().parents[1] / "modules/module_d_dialogue/03_hotel_agent_sdk"
MUTE = "/api/control/proactive-mute"
LOCAL = "http://127.0.0.1:1"


async def test_hub_uses_existing_d_hooks_and_repeated_mute_does_not_toggle(monkeypatch):
    monkeypatch.syspath_prepend(str(SDK))
    from hub_bridge import DialogueControlState
    from ota_manager import OtaReviewManager, OtaScreenServer

    control = DialogueControlState()
    manager = OtaReviewManager(webhook_url="")
    server = OtaScreenServer(manager, host="127.0.0.1", port=0, control_state=control)
    server.start()
    try:
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{server.port}", trust_env=False) as http:
            client = DDialogueClient(HubConfig(), http_client=http)
            for value, generation in ((True, 1), (True, 1), (False, 2), (False, 2)):
                answer = await client.set_proactive_mute(value, reason="test", program_id="demo")
                assert answer["ok"] is True and answer["proactive_muted"] is value and answer["program_id"] == "demo"
                state = (await http.get(MUTE)).raise_for_status().json()
                assert state["proactive_muted"] is value and state["program_id"] == "demo"
                assert control.guide_mute_state == (value, generation)
            arrived = await client.trigger_checkin_fsm("demo", "ARRIVED", lang="ja")
            assert arrived["ok"] is True and arrived["speech_text"].strip()
            refused = await client.trigger_checkin_fsm("demo", "INVALID")
            assert refused["ok"] is False and refused["status_code"] == 400
            notice = await client.notify_service_completed("nav_arrived", session_id="demo", lang="en")
            assert notice["ok"] is True and notice["state"]["action"] == "SHOW_OTA_QR"
            assert notice["state"]["lang"] == "en"
    finally:
        server.stop()
        manager.close()


async def test_chat_only_route_model_cannot_stand_in_for_hotel_callbacks():
    calls = []

    def bridge(request):
        calls.append(request.url.path)
        return httpx.Response(200 if request.url.path in {"/chat", "/chat/stream"} else 404, json={})

    async with httpx.AsyncClient(base_url=LOCAL, transport=httpx.MockTransport(bridge)) as http:
        d = DDialogueClient(HubConfig(), http_client=http)
        for result in (await d.set_proactive_mute(True), await d.trigger_checkin_fsm("demo", "ARRIVED"),
                       await d.notify_service_completed("nav_arrived")):
            assert result["ok"] is False and result["error"] == "http_404"
        assert calls == [MUTE, "/api/event/checkin_fsm", "/api/event/service_completed"]


@pytest.mark.parametrize("failure", [
    "missing_route", "offline", "timeout", "wrong_state", "restore_timeout",
    "only_ok", "missing_restore", "wrong_program", "wrong_restore_program", "missing_program",
    "missing_restore_program", "numeric_mute", "numeric_restore", "string_mute", "string_restore",
    "non_boolean_ok", "null_program", "null_restore", "array", "invalid_json",
    "missing_state", "missing_restore_state", "numeric_program", "numeric_restore_program",
])
async def test_unavailable_hotel_control_cannot_publish_a_success(failure, tmp_path, monkeypatch):
    calls = []

    def reply(request):
        assert request.url.path == MUTE and request.method == "POST"
        body = json.loads(request.content)
        muted = body["muted"]
        assert body["program_id"] == "demo"
        assert body["reason"] == ("program_performing" if muted else "program_ended")
        calls.append(muted)
        if failure == "missing_route":
            return httpx.Response(404)
        if failure == "offline":
            raise httpx.ConnectError("offline")
        if (failure == "timeout" and muted) or (failure == "restore_timeout" and not muted):
            raise httpx.ReadTimeout("timeout")
        good = {"ok": True, "proactive_muted": muted, "program_id": "demo"}
        if failure == "invalid_json" and muted:
            return httpx.Response(200, content=b"{")
        malformed = {
            "only_ok": {"ok": True},
            "wrong_program": {**good, "program_id": "another"},
        }
        if muted:
            malformed.update({
                "wrong_state": {**good, "proactive_muted": False},
                "missing_program": {"ok": True, "proactive_muted": True},
                "missing_state": {"ok": True, "program_id": "demo"},
                "numeric_program": {**good, "program_id": 1},
                "numeric_mute": {**good, "proactive_muted": 1},
                "string_mute": {**good, "proactive_muted": "true"},
                "non_boolean_ok": {**good, "ok": 1},
                "null_program": {**good, "program_id": None},
                "array": [good],
            })
        else:
            malformed.update({
                "missing_restore": {"ok": True},
                "wrong_restore_program": {**good, "program_id": "demo "},
                "missing_restore_program": {"ok": True, "proactive_muted": False},
                "missing_restore_state": {"ok": True, "program_id": "demo"},
                "numeric_restore_program": {**good, "program_id": 1},
                "numeric_restore": {**good, "proactive_muted": 0},
                "string_restore": {**good, "proactive_muted": "false"},
                "null_restore": {**good, "proactive_muted": None},
            })
        return httpx.Response(200, json=malformed.get(failure, good))

    cfg = HubConfig(hub_db_path=tmp_path / "hub.sqlite3", dialogue_base_url=LOCAL, pms_base_url=LOCAL)
    async with httpx.AsyncClient(base_url=LOCAL, transport=httpx.MockTransport(reply)) as http:
        app = create_app(cfg, start_background_tasks=False, dialogue_http_client=http, frontend_dist_dir=tmp_path)
        async with app.router.lifespan_context(app), asyncio.timeout(4):
            runner = app.state.program_runner
            play = AsyncMock(return_value={"accepted": True, "status": "COMPLETED"})
            monkeypatch.setattr(app.state.robot_gateway, "play_tts", play)
            runner.save_program({"program_id": "demo", "name": "demo", "theme": "custom",
                                 "schedule": {"mode": "manual"},
                                 "items": [{"item_id": "1", "type": "speech", "duration_sec": 1,
                                            "offset_sec": 0, "order": 0, "params": {"text": "欢迎光临"}}]})
            result = await runner.start_program("demo")
            row = await runner.wait_for_run(result["run_id"])
            assert calls == [True, False]
            assert row["status"] == "FAILED" and not runner.is_running and runner.mutex_lock.is_idle
            phases = [e["payload"]["phase"] for e in runner.db.list_events(event_type="program_execution_event")]
            assert phases[0] == "FAILED" and "COMPLETED" not in phases
            if "restore" in failure:
                play.assert_awaited_once()
                assert "STARTED" in phases and "dialogue_mute_failed" not in row["error"]
            else:
                play.assert_not_awaited()
                assert result["status"] == "FAILED"
                assert "dialogue_mute_failed" in row["error"] and "STARTED" not in phases
            unconfirmed = "restore" in failure or failure in ("missing_route", "offline", "only_ok", "wrong_program")
            assert ("dialogue_restore_unconfirmed" in row["error"]) is unconfirmed
            alerts = [r for r in runner.db.list_alerts() if r["code"] == "D_RESTORE_UNCONFIRMED"]
            assert len(alerts) == int(unconfirmed)
