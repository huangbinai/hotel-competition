"""Exercise the candidate with an injected in-process voice host only."""

import asyncio
import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio

from deploy.scripts import bridge_rehearsal as trial
from deploy.scripts.hotel_ai_check import HOOKS


MUTE, CHECKIN, COMPLETED = HOOKS
START = {"program_id": "demo", "reason": "program_performing", "muted": True}
STOP = {"program_id": "demo", "reason": "program_ended", "muted": False}
ARRIVAL = {"session_id": "test-session", "state": "ARRIVED", "lang": "ko", "retry_count": 0}
DONE = {"event": "nav_arrived", "lang": "ja", "session_id": "test-session"}
PRIVATE = "synthetic-private-value"


@pytest.fixture
def host():
    instance = trial.SyntheticHost()
    try:
        yield instance
    finally:
        instance.ota_manager.close()


@pytest_asyncio.fixture
async def http(host):
    async with httpx.AsyncClient(base_url="http://127.0.0.1:8765", trust_env=False,
                                 transport=httpx.ASGITransport(app=host.app)) as client:
        yield client


def test_binding_requires_all_host_capabilities_and_no_legacy_double_delivery(host):
    from hotel_callbacks import create_hotel_callbacks
    from hub_bridge import DialogueControlState

    bindings = {name: getattr(host, name)
                for name in ("control_state", "ota_manager", "accept_checkin", "is_proactive_blocked")}
    for name in bindings:
        with pytest.raises(TypeError):
            create_hotel_callbacks(SimpleNamespace(**{**bindings, name: None}))
    host.accept_checkin = AsyncMock()
    with pytest.raises(TypeError):
        create_hotel_callbacks(host)
    del host.accept_checkin
    host.control_state = DialogueControlState(on_checkin_fsm=lambda _: None)
    with pytest.raises(TypeError):
        create_hotel_callbacks(host)


@pytest.mark.asyncio
@pytest.mark.parametrize("client_ip,base,headers", [
    ("192.0.2.2", "127.0.0.1", {}), ("127.0.0.1", "192.0.2.2", {}),
    ("127.0.0.1", "127.0.0.1", {"X-Forwarded-For": "127.0.0.1"}),
    ("127.0.0.1", "127.0.0.1", {"Forwarded": "by=proxy"}),
    ("127.0.0.1", "127.0.0.1", {"X-Real-IP": "127.0.0.1"}),
    ("127.0.0.1", "127.0.0.1", {"Host": "another.example"}),
    ("127.0.0.1", "127.0.0.1", {"Origin": "https://example.invalid"}),
])
async def test_no_proxy_or_non_loopback_access(host, client_ip, base, headers):
    transport = httpx.ASGITransport(app=host.app, client=(client_ip, 321))
    async with httpx.AsyncClient(transport=transport, base_url=f"http://{base}", headers=headers) as http:
        assert (await http.get(MUTE)).status_code == 403
        for path, body in zip(HOOKS, (START, ARRIVAL, DONE)):
            assert (await http.post(path, json=body)).status_code == 403
    assert not host.is_proactive_blocked() and not host.cues and not host.ota_manager.get_snapshot()["active"]


@pytest.mark.asyncio
@pytest.mark.parametrize("path,body", [
    (MUTE, {**START, "program_id": " "}), (MUTE, {**START, "program_id": 1}),
    (MUTE, {**START, "muted": 1}), (MUTE, {**START, "muted": "false"}),
    (MUTE, {**START, "reason": STOP["reason"]}), (MUTE, {**START, "paused": True}),
    (CHECKIN, {**ARRIVAL, "retry_count": True}), (CHECKIN, {**ARRIVAL, "retry_count": -1}),
    (CHECKIN, {**ARRIVAL, "state": PRIVATE}), (CHECKIN, {**ARRIVAL, "lang": "fr"}),
    (CHECKIN, {**ARRIVAL, "session_id": None}), (CHECKIN, {**ARRIVAL, "detail": []}),
    (COMPLETED, {**DONE, "event": "manual_demo"}), (COMPLETED, {**DONE, "lang": []}),
    (COMPLETED, {**DONE, "duration_sec": 0}), (COMPLETED, {**DONE, "duration_sec": None}),
    (COMPLETED, {**DONE, "duration_sec": True}), (COMPLETED, {**DONE, "duration_sec": "30"}),
    (COMPLETED, {**DONE, "duration_sec": 10**30}), (COMPLETED, {**DONE, "session_id": ""}),
])
async def test_bad_input_cannot_change_state_or_be_reflected(host, http, path, body):
    reply = await http.post(path, json=body)
    assert reply.status_code == 400 and reply.json() == {"ok": False}
    assert host.control_state.guide_mute_state == (False, 0)
    assert not host.cues and not host.ota_manager.get_snapshot()["active"]


@pytest.mark.asyncio
async def test_required_fields_and_json_are_strict(host, http):
    for path, body in zip(HOOKS, (START, ARRIVAL, DONE)):
        for key in body:
            bad = {k: v for k, v in body.items() if k != key}
            assert (await http.post(path, json=bad)).status_code == 400
    assert (await http.post(MUTE, content="{}")).status_code == 415
    for data, status in ((b"[1]", 400), (b"!", 400), (b" " * 16385, 413),
                         (b'{"muted":true,"muted":false}', 400), (b'{"x":"\\ud800"}', 400)):
        reply = await http.post(MUTE, headers={"content-type": "application/json"}, content=data)
        assert reply.status_code == status
    assert not host.cues and not host.is_proactive_blocked()


@pytest.mark.asyncio
async def test_overlapping_programs_cannot_steal_or_release_one_another(host, http):
    assert (await http.post(MUTE, json=STOP)).status_code == 409
    ids = [f"show-{i}" for i in range(12)]
    results = await asyncio.gather(*(http.post(MUTE, json={**START, "program_id": pid}) for pid in ids))
    assert sorted(r.status_code for r in results) == [200] + [409] * (len(ids) - 1)
    owner = ids[next(i for i, r in enumerate(results) if r.status_code == 200)]
    other = next(pid for pid in ids if pid != owner)
    assert (await http.post(MUTE, json={**STOP, "program_id": other})).status_code == 409
    assert (await http.get(MUTE)).json() == {"ok": True, "proactive_muted": True, "program_id": owner}
    assert host.control_state.guide_mute_state == (True, 1)
    for _ in range(2):
        assert (await http.post(MUTE, json={**STOP, "program_id": owner})).status_code == 200
    assert host.control_state.guide_mute_state == (False, 2)
    assert (await http.post(MUTE, json={**START, "program_id": other})).status_code == 200
    assert (await http.post(MUTE, json={**STOP, "program_id": owner})).status_code == 409


@pytest.mark.asyncio
async def test_failed_actual_restore_blocks_new_owner_until_runtime_recovers(host, http, monkeypatch):
    assert (await http.post(MUTE, json=START)).status_code == 200
    with monkeypatch.context() as patch:
        patch.setattr(host, "is_proactive_blocked", lambda: True)
        assert (await http.post(MUTE, json=STOP)).status_code == 503
        assert (await http.get(MUTE)).status_code == 503
        assert (await http.post(MUTE, json={**START, "program_id": "another"})).status_code == 503
        state = host.control_state.get_proactive_mute()
        assert state["program_id"] == "demo" and state["proactive_muted"] is False
    assert (await http.post(MUTE, json=STOP)).status_code == 200
    assert (await http.post(MUTE, json={**START, "program_id": "another"})).status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("fault", ["none", "mute", "restore"])
async def test_program_runner_waits_for_real_gate_and_reports_restore_fault(host, http, monkeypatch, tmp_path, fault):
    from hub.config import HubConfig
    from modules.module_c_dashboard.backend.main import create_app

    if fault == "mute":
        monkeypatch.setattr(host, "is_proactive_blocked", lambda: False)
    elif fault == "restore":
        monkeypatch.setattr(host, "is_proactive_blocked", lambda: host.control_state.guide_mute_state[1] > 0)
    cfg = HubConfig(hub_db_path=tmp_path / "hub.sqlite3", dialogue_base_url=str(http.base_url),
                    pms_base_url="http://127.0.0.1:1")
    app = create_app(cfg, start_background_tasks=False, dialogue_http_client=http, frontend_dist_dir=tmp_path)
    async with app.router.lifespan_context(app), asyncio.timeout(5):
        runner = app.state.program_runner
        play = AsyncMock(return_value={"accepted": True, "status": "COMPLETED"})
        monkeypatch.setattr(app.state.robot_gateway, "play_tts", play)
        runner.save_program({"program_id": "demo", "name": "demo", "theme": "custom", "schedule": {"mode": "manual"},
                             "items": [{"item_id": "1", "type": "speech", "duration_sec": 1, "order": 0,
                                        "offset_sec": 0, "params": {"text": "欢迎光临"}}]})
        started = await runner.start_program("demo")
        row = await runner.wait_for_run(started["run_id"])
        assert row["status"] == ("COMPLETED" if fault == "none" else "FAILED")
        assert play.await_count == int(fault != "mute") and runner.mutex_lock.is_idle
        assert ("dialogue_mute_failed" in (row["error"] or "")) is (fault == "mute")
        assert ("dialogue_restore_unconfirmed" in (row["error"] or "")) is (fault == "restore")
        alerts = [a for a in runner.db.list_alerts() if a["code"] == "D_RESTORE_UNCONFIRMED"]
        assert len(alerts) == int(fault == "restore")


@pytest.mark.asyncio
@pytest.mark.parametrize("corrupt", [{"program_id": "other"}, {"proactive_muted": 1}, {"proactive_muted": False}])
async def test_no_success_from_inconsistent_state_after_write(host, http, monkeypatch, corrupt):
    read = host.control_state.get_proactive_mute

    def inconsistent():
        state = read()
        return {**state, **corrupt} if state["proactive_muted"] else state

    monkeypatch.setattr(host.control_state, "get_proactive_mute", inconsistent)
    response = await http.post(MUTE, json=START)
    assert response.status_code == 503 and response.json() == {"ok": False}


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [None, False, 1, "ok", {"ok": True}, RuntimeError(PRIVATE)])
async def test_without_strict_queue_acceptance_done_cannot_trigger_ota(host, http, monkeypatch, result, caplog):
    def reject(cue):
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(host, "accept_checkin", reject)
    reply = await http.post(CHECKIN, json={**ARRIVAL, "state": "DONE", "detail": PRIVATE})
    assert reply.status_code == 503 and reply.json() == {"ok": False} and PRIVATE not in caplog.text
    assert host.ota_manager.get_snapshot()["total_triggers"] == 0


@pytest.mark.asyncio
async def test_approved_speech_only_and_manager_min_duration(host, http):
    response = (await http.post(CHECKIN, json={**ARRIVAL, "detail": PRIVATE})).raise_for_status()
    assert response.json()["state"] == "ARRIVED" and response.json()["speech_text"]
    for supplied, expected in ((1, 5), (5, 5), (38, 38)):
        result = await http.post(COMPLETED, json={**DONE, "duration_sec": supplied, "spoken_text": PRIVATE})
        assert result.raise_for_status().json()["state"]["duration_sec"] == expected
        assert DONE["session_id"] not in result.text and PRIVATE not in result.text
    assert PRIVATE not in str([host.cues, response.text, host.control_state.get_last_checkin_event(),
                               host.ota_manager.get_snapshot()])


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [{"duration_sec": 4}, {"duration_sec": "5"}, {"lang": "zh"},
                                  {"active": 1}, {"total_triggers": 0}, {"session_id": "wrong"},
                                  {"trigger_source": "manual_demo"}, {"action": "IDLE"}])
async def test_mismatched_ota_readback_is_unconfirmed(host, http, monkeypatch, bad):
    read = host.ota_manager.get_snapshot

    def wrong():
        state = read()
        return {**state, **bad} if state["active"] else state

    monkeypatch.setattr(host.ota_manager, "get_snapshot", wrong)
    response = await http.post(COMPLETED, json={**DONE, "duration_sec": 1})
    assert response.status_code == 503 and response.json() == {"ok": False}


@pytest.mark.asyncio
async def test_malformed_ota_receipt_cannot_be_repaired_with_correct_snapshot(host, http, monkeypatch):
    trigger = host.ota_manager.trigger_screen
    monkeypatch.setattr(host.ota_manager, "trigger_screen", lambda **kw: {**trigger(**kw), "duration_sec": 1})
    response = await http.post(COMPLETED, json={**DONE, "duration_sec": 1})
    assert response.status_code == 503 and response.json() == {"ok": False}
    assert host.ota_manager.get_snapshot()["duration_sec"] == 5


def test_offline_rehearsal_cli_and_redacted_failures(tmp_path, capsys, monkeypatch):
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", trial.__file__, "--json"], cwd=tmp_path,
                          capture_output=True, encoding="utf8", timeout=30)
    assert proc.returncode == 0 and not proc.stderr and not list(tmp_path.iterdir())
    data = json.loads(proc.stdout)
    assert data["hooks"] == {"languages": 4, "checkin": 40, "service_completed": 8,
                             "mute_roundtrips": 4, "ota_triggers": 12}
    assert data["accepted_cues"] == 40 and data["rejections_checked"] == 5
    assert all(data[key] is False for key in ("field_accepted", "production_ready", "remote_callbacks_verified",
                                              "screen_verified", "playback_verified"))
    with pytest.raises(SystemExit) as error:
        trial.main(["--url", PRIVATE])
    assert error.value.code == 2
    monkeypatch.setattr(trial, "rehearse", AsyncMock(side_effect=RuntimeError(PRIVATE)))
    assert trial.main(["--json"]) == 1
    captured = capsys.readouterr()
    assert not captured.out and PRIVATE not in captured.err
