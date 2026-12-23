"""Offline P0 fault injection. B is accessed exclusively by the Hub's HTTP bridge."""
from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from deploy.scripts.offline_pms import create_offline_pms
from hub.config import HubConfig, now_iso, now_shanghai
from hub.db import HubDatabase, StaleWrite
from hub.event_bus import make_event
from hub.mutex_lock import TaskPriority
from modules.module_c_dashboard.backend.auth import create_access_token
from modules.module_c_dashboard.backend.main import create_app

pytestmark = pytest.mark.asyncio
ROOT = "/api/checkin/sessions"
START = dict(start_request_id="begin", arrival_source="simulated_arrival", lang="zh")
SAFE = dict(active_mode="IDLE", current_task_id=None, estop=False, charging=False, localization_ok=True,
            battery_pct=86, alerts=[])


class Wire(httpx.AsyncBaseTransport):
    """Drop a response *after* B's HTTP handler has committed its receipt."""
    def __init__(self, app):
        self.inner = httpx.ASGITransport(app=app)
        self.drop = self.acks = 0
        self.unavailable = False
        self.on_ack = None

    async def handle_async_request(self, request):
        path = request.url.path
        if path == "/api/tasks" and self.unavailable:
            raise httpx.ConnectError("mock offline")
        if path.endswith("/ack"):
            self.acks += 1
            if self.on_ack:
                self.on_ack()
        response = await self.inner.handle_async_request(request)
        if path.endswith("/ack") and self.drop:
            self.drop -= 1
            await response.aclose()
            raise httpx.ReadTimeout("mock lost reply")
        return response


class Stage:
    def __init__(self, app, client, d):
        self.state, self.client, self.d = app.state, client, d
        self.gw, self.db = self.state.robot_gateway, self.state.db
        self.bridge, self.mutex = self.state.pms_bridge, self.state.mutex_lock
        self.gw._websocket = self
        self.commands, self.queue = [], asyncio.Queue()
        self.auto, self.success = True, True

    async def close(self, **kwargs):
        pass

    async def send_text(self, raw):
        frame = json.loads(raw)
        kind, payload = frame["type"], frame["payload"]
        if not kind.startswith("cmd."):
            return
        self.commands.append(frame)
        if self.auto and kind == "cmd.checkin_gesture":
            await self.finish(payload, self.success)
        else:
            self.queue.put_nowait(frame)

    async def receive(self, kind, **payload):
        await self.gw._handle_incoming_frame({"type": kind, "payload": payload})

    async def heartbeat(self, **fields):
        await self.receive("robot.heartbeat", **{**SAFE, **fields})

    async def ack(self, cmd):
        await self.receive("cmd.ack", cmd_id=cmd["cmd_id"], accepted=True)

    async def finish(self, cmd, success=True):
        await self.ack(cmd)
        await self.receive("action.progress", cmd_id=cmd["cmd_id"], program_id=cmd.get("session_id", cmd.get("program_id")),
                           item_index=0, status="COMPLETED" if success else "FAILED")

    async def take(self, kind):
        frame = await asyncio.wait_for(self.queue.get(), 2)
        assert frame["type"] == "cmd." + kind
        return frame["payload"]

    async def start(self, **kw):
        result = await self.client.post(ROOT, json={**START, **kw})
        return result.raise_for_status().json()["session"]

    async def op(self, session, target, *, code=200, **kw):
        path = f"{ROOT}/{session['session_id']}/"
        body = dict(request_id=f"step-{session['version']}", expected_version=session["version"])
        if target in ("cancel", "handoff"):
            path += target
            body["reason_code"] = "guest_cancelled" if target == "cancel" else "other_assistance"
        else:
            path += "transition"
            body.update(target_state=target, proof_source="simulated_kiosk")
        result = await self.client.post(path, json={**body, **kw})
        assert result.status_code == code, result.text
        return result.json().get("session")

    async def event(self, kind):
        result = await self.client.post("/pms/api/sandbox/events", json={
            "type": kind, "order_id": "ORD-001", "event_id": str(uuid4())})
        assert result.status_code == 200, result.status_code

    async def summary(self):
        return (await self.client.get("/api/dashboard/summary")).raise_for_status().json()


@asynccontextmanager
async def assemble(tmp_path, fake_d, wire=None, hub_filename="hub.sqlite3", **overrides):
    config = HubConfig(hub_db_path=tmp_path / hub_filename, jwt_secret=secrets.token_urlsafe(),
                       pms_inventory_source="sandbox", pms_reconcile_interval_sec=0.025,
                       reception_cancel_wait_timeout_sec=0.25, **overrides)
    fallback = httpx.MockTransport(lambda r: httpx.Response(200, json=[]))
    async with (httpx.AsyncClient(transport=wire or fallback, base_url=config.pms_base_url) as b,
                httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_d[0]), base_url="http://mock-d") as d):
        app = create_app(config, start_background_tasks=False, pms_http_client=b, dialogue_http_client=d,
                         frontend_dist_dir=tmp_path / "no-static")
        token = create_access_token(config.admin_username, config)[0]
        async with (app.router.lifespan_context(app),
                    httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://hotel.example.com",
                                      headers={"Authorization": "Bearer " + token}) as client):
            stage = Stage(app, client, fake_d[1])
            await stage.heartbeat()
            if wire:
                password = (tmp_path / "frontdesk-password.txt").read_text("utf8").strip()
                assert (await client.post("/pms/api/staff/login", json={"password": password})).status_code == 200
            yield stage


@pytest_asyncio.fixture
async def stage(tmp_path, fake_d):
    async with assemble(tmp_path, fake_d) as scene:
        yield scene


@pytest_asyncio.fixture
async def real_b(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "modules/module_b_pms/src"))
    app = create_offline_pms(tmp_path / "isolated.sqlite3")
    async with app.router.lifespan_context(app):
        yield Wire(app)


@pytest.mark.parametrize("interrupt", ["estop", "battery", "manual", "disconnect", "fault"])
async def test_p0_1_late_receipts_cannot_prompt_or_resume(stage, interrupt):
    s = await stage.start()
    stage.auto = False
    running = asyncio.create_task(stage.op(s, "WAIT_ID", code=409))
    gesture = await stage.take("checkin_gesture")
    old = stage.mutex.current_lease()
    if interrupt == "manual":
        await stage.mutex.acquire("manual", TaskPriority.MANUAL_OVERRIDE, "module_c", "stop",
                                  metadata={"explicit_estop": True})
    elif interrupt == "disconnect":
        stage.gw._mark_disconnected("test")
        stage.gw._websocket = stage
    elif interrupt == "estop":
        await stage.heartbeat(estop=True, active_mode="ESTOP")
    elif interrupt == "fault":
        await stage.heartbeat(localization_ok=False)
    else:
        await stage.heartbeat(battery_pct=10, charging=True)
    assert not stage.mutex.owns_lease(old.task_id, old.generation)
    await asyncio.sleep(0)
    assert stage.db.get_checkin_session(s["session_id"])["lifecycle"] == "suspended"
    await stage.finish(gesture)
    await stage.heartbeat()
    await stage.op(s, "WAIT_ID", request_id="after", code=409)
    assert len(stage.commands) == 2 and len(stage.d.checkin_calls) == 1
    assert len([a for a in stage.db.list_alerts() if a["session_id"]]) == 1
    assert (await asyncio.wait_for(running, 1))["lifecycle"] == "suspended"


async def test_p0_1_queued_send_invalidated_before_wire_and_protection_requires_full_frame(stage):
    s = await stage.start()
    async with stage.gw._send_lock:
        request = asyncio.create_task(stage.op(s, "WAIT_ID", code=409))
        await asyncio.sleep(0)
        await stage.mutex.acquire("priority", TaskPriority.ESTOP_FAULT, "module_a", "estop_fault")
        assert not stage.mutex.owns_lease(s["task_id"], s["lease_generation"])
    await request
    assert len(stage.commands) == len(stage.d.checkin_calls) == 1
    await stage.mutex.release("priority")
    await stage.heartbeat(estop=True, active_mode="ESTOP")
    await stage.receive("robot.heartbeat", active_mode="IDLE", estop=False)
    assert stage.mutex.current_lease().priority == TaskPriority.ESTOP_FAULT
    assert (await stage.client.post(ROOT, json={**START, "start_request_id": "stop"})).status_code == 409
    await stage.heartbeat()
    assert stage.mutex.is_idle
    await stage.heartbeat(battery_pct=12)
    assert (await stage.client.post(ROOT, json={**START, "start_request_id": "low"})).status_code == 409
    assert len(stage.commands) == 1


async def test_p0_2_real_b_cancel_after_greeting_no_navigation(real_b, tmp_path, fake_d):
    async with assemble(tmp_path, fake_d, real_b) as a:
        await a.event("start_check_in")
        work = asyncio.create_task(a.bridge.claim_once())
        tts = await a.take("play_tts")
        await a.event("cancel")
        await a.finish(tts)
        await asyncio.wait_for(work, 2)
        run, = a.db.list_reception_runs()
        assert run["phase"] == "cancelled" and run["tts_status"] == "confirmed"
        assert [c["type"] for c in a.commands] == ["cmd.play_tts"]
        assert a.db.list_alerts()[0]["code"] == "task_cancelled"
        assert set((await a.bridge.inspect_reception_task(run["pms_task_id"]))) == {"task_id", "created_at", "kind", "status"}


@pytest.mark.parametrize("mode,terminal", [("b", "CANCELLED"), ("staff", "FAILED"), ("staff", None)])
async def test_p0_2_single_stop_waits_for_matching_terminal(real_b, tmp_path, fake_d, mode, terminal):
    async with assemble(tmp_path, fake_d, real_b) as a:
        await a.event("start_check_in")
        work = asyncio.create_task(a.bridge.claim_once())
        await a.finish(await a.take("play_tts"))
        nav = await a.take("goto_poi")
        await a.ack(nav)
        tid = nav["task_id"]
        path = f"/api/reception/runs/{tid[4:]}/cancel"
        if mode == "b":
            await a.event("cancel")
        else:
            assert (await a.client.post("/api/robot/cancel-nav")).status_code == 200
        cancel = await a.take("cancel_task")
        assert cancel["task_id"] == tid
        await a.ack(cancel)
        for _ in range(2):
            assert (await a.client.post(path)).json()["run"]["phase"] == "cancel_requested"
        await a.receive("nav.status", task_id="wrong", poi_id="front_desk", status="CANCELLED")
        await a.receive("nav.status", task_id=tid, poi_id="welcome_origin", status="ARRIVED")
        assert not work.done() and not a.mutex.is_idle
        if terminal:
            await a.receive("nav.status", task_id=tid, poi_id="front_desk", status=terminal)
        await asyncio.wait_for(work, 2)
        expected = terminal.lower() if terminal else "needs_review"
        assert a.db.get_reception_run(tid[4:])["phase"] == expected
        await a.receive("nav.status", task_id=tid, poi_id="welcome_origin", status="ARRIVED")
        assert a.db.get_reception_run(tid[4:])["phase"] == expected
        assert len([c for c in a.commands if c["type"] == "cmd.cancel_task"]) == 1
        assert (await a.summary())["reception_breakdown"]["numerator"] == 0
        if not terminal:
            assert a.db.list_alerts()[0]["code"] == "cancel_unconfirmed"


@pytest.mark.parametrize("unreachable", [False, True])
async def test_p0_3_real_b_lost_ack_restart_exactly_one_review(tmp_path, fake_d, real_b, unreachable):
    async with assemble(tmp_path, fake_d, real_b) as a:
        def before_ack():
            run, = a.db.list_reception_runs()
            assert (run["phase"], run["ack_state"]) == ("ack_pending", "pending")
            assert not a.db._ensure_connection().in_transaction
        real_b.on_ack = before_ack
        await a.event("start_check_in")
        real_b.drop, real_b.unavailable = 2, unreachable
        receipt = await a.bridge.claim_once()
        assert receipt["status"] == "needs_review" and real_b.acks == 2
        assert not a.commands
        assert a.db.list_reception_runs()[0]["ack_state"] == ("unknown" if unreachable else "confirmed")
    real_b.unavailable = False
    for _ in range(2):
        async with assemble(tmp_path, fake_d, real_b) as a:
            run, = (await a.client.get("/api/reception/runs")).json()["items"]
            alert, = a.db.list_alerts()
            assert alert["dedupe_key"] == f"pms_{run['pms_task_id']}:assist"
            assert run["phase"] == "needs_review" and len(a.db.list_events(event_type="front_desk_assist")) == 1
            assert (await a.bridge.inspect_reception_task(run["pms_task_id"]))["status"] == "acknowledged"
            assert await a.bridge.claim_once() is None and not a.commands


async def test_p0_3_real_b_acknowledged_without_local_record(tmp_path, fake_d, real_b):
    async with assemble(tmp_path, fake_d, real_b) as a:
        await a.event("start_check_in")
        # Simulate a second Hub with a fresh, independent local database below.
        a.gw._mark_disconnected("offline")
        result = await a.bridge.claim_once()
        assert result["status"] == "acknowledged"
    async with assemble(tmp_path, fake_d, real_b, hub_filename="fresh.sqlite3") as a:
        assert a.db.list_reception_runs()[0]["phase"] == "needs_review"
        assert len(a.db.list_alerts()) == 1 and not a.commands


@pytest.mark.parametrize("failure", ["insert_event", "insert_alert"])
async def test_p0_3_atomic_failure_no_partial_commit_or_fanout(stage, monkeypatch, failure):
    s = await stage.start()
    queue = stage.state.event_bus.subscribe()
    def fail(*args):
        raise sqlite3.OperationalError("simulated write failure")
    with monkeypatch.context() as mp:
        mp.setattr(stage.db, failure, fail)
        with pytest.raises(sqlite3.OperationalError):
            await stage.state.checkin_fsm.handoff_session(s["session_id"], request_id="take", expected_version=1,
                                                         reason_code="foreign_passport_assist")
        with pytest.raises(sqlite3.OperationalError):
            await stage.bridge.record("recovery", "guide_check_in", "needs_review", "ack_unknown")
    assert stage.db.get_checkin_session(s["session_id"]) == s and stage.db.get_reception_run("recovery") is None
    assert queue.empty() and not stage.db.list_alerts()
    with stage.db.transaction() as conn:
        assert conn.execute("SELECT count(*) FROM checkin_operations").fetchone()[0] == 1
    assert (await stage.op(s, "handoff"))["lifecycle"] == "handed_over"


async def test_p0_3_legacy_migration_and_restart(tmp_path, fake_d):
    db = HubDatabase(tmp_path / "hub.sqlite3")
    with db.transaction(write=True) as conn:
        conn.execute("""CREATE TABLE checkin_sessions(session_id TEXT PRIMARY KEY,task_id TEXT,lang TEXT,
            current_state TEXT,retry_count INTEGER,guest_salutation TEXT,escalated INTEGER,ota_triggered INTEGER,
            detail TEXT,created_at TEXT,updated_at TEXT)""")
        for state in ("WAIT_ID", "DONE"):
            conn.execute("INSERT INTO checkin_sessions VALUES(?,?,?,?,0,NULL,0,0,NULL,?,?)",
                         (state, "task_"+state, "zh", state, now_iso(), now_iso()))
    db.initialize()
    db.initialize()
    db.write_reception_run("interrupted", "vip_welcome", "running", tts_status="sent")
    db.insert_event(make_event("pms_task_event", "module_b", {"pms_task_id": "old", "kind": "guide_check_in",
                    "pms_status": "acknowledged"}, task_id="pms_old"))
    db.upsert_checkin_session(dict(session_id="current", current_state="WAIT_FACE", task_id="current_task", lang="zh",
                                      retry_count=0, escalated=0, ota_triggered=0))
    db.close()
    for _ in range(2):
        async with assemble(tmp_path, fake_d) as a:
            assert a.db.get_checkin_session("DONE")["lifecycle"] == "completed"
            assert a.db.get_checkin_session("current")["lifecycle"] == "suspended"
            assert a.db.get_reception_run("interrupted")["tts_status"] == "unknown"
            assert len(a.db.list_alerts()) == 4 and not a.commands
            counts = (await a.summary())["checkin_breakdown"]
            assert counts["legacy_count"] == 1 and counts["numerator"] == 0 and counts["denominator"] == 3


async def test_p0_3_corrupt_rows_isolated(stage):
    with stage.db.transaction(write=True) as conn:
        for typ, data in (("nav_task_event", "{"), ("pms_task_event", "[]"), ("nav_task_event", '{"nav_status":{}}'),
                          ("checkin_fsm_event", "null")):
            conn.execute("INSERT INTO events(event_id,event_type,source_module,timestamp,payload_json,created_at) "
                         "VALUES(?,?,?,?,?,?)", (uuid4().hex, typ, "hub", now_iso(), data, now_iso()))
    summary = await stage.summary()
    assert summary["data_integrity"] == {"complete": False, "corrupt_event_rows": 4}
    assert summary["kpis"]["nav_total_terminal"] == 0


async def test_p0_4_privacy_rejection_and_projection(stage, caplog):
    markers = ["SECRET_ID_330402199001018888", "13800138000", "测试姓名甲"]
    queue = stage.state.event_bus.subscribe()
    responses = []
    for key in ("detail", "session_id", "task_id", "pms_task_id"):
        result = await stage.client.post(ROOT, json={**START, key: markers[0]})
        assert result.status_code == 422
        responses.append(result.text)
    s = await stage.start(start_request_id=markers[0], guest_salutation="/".join(markers))
    responses.append(s)
    path = f"{ROOT}/{s['session_id']}/transition"
    for key in ("reason_code", "detail", "proof_source", "lang"):
        result = await stage.client.post(path, json={"request_id": "invalid", "expected_version": 1,
            "target_state": "WAIT_ID", "proof_source": "simulated_kiosk", key: markers[1]})
        assert result.status_code == 422
        responses.append(result.text)
    s = await stage.op(s, "WAIT_ID", request_id=markers[1])
    responses.append(await stage.op(s, "handoff", reason_code="foreign_passport_assist"))
    with stage.db.transaction() as conn:
        for table in ("checkin_sessions", "checkin_operations", "events", "alerts"):
            responses.extend(dict(row) for row in conn.execute(f"SELECT * FROM {table}"))
    while not queue.empty():
        responses.append(queue.get_nowait())
    raw = json.dumps([responses, stage.commands, stage.d.checkin_calls, caplog.text], ensure_ascii=False)
    assert all(secret not in raw for secret in markers)
    with pytest.raises(ValueError):
        await stage.state.event_bus.publish(make_event("checkin_fsm_event", "hub", {
            "state": "WAIT_ID", "retry_count": 0, "lang": "zh", "detail": markers[0]}))


async def test_p0_4_roles_real_b_staff_does_not_grant_management(tmp_path, fake_d, real_b):
    async with assemble(tmp_path, fake_d, real_b) as a:
        a.state.config.pms_inventory_source = "connected"
        manager = a.client.headers.pop("Authorization")
        assert (await a.client.get("/pms/api/rooms")).status_code == 200
        assert (await a.client.get("/api/reception/runs")).status_code == 401
        assert (await a.client.post(ROOT, json=START)).status_code == 401
        a.client.cookies.clear()
        a.client.headers["Authorization"] = manager
        for path in ("tasks", "orders/ORD-001", "rooms/calendar"):
            assert (await a.client.get("/pms/api/" + path)).status_code == 401
        assert (await a.client.get("/api/reception/runs")).status_code == 200


async def test_p0_5_retry_binding_proof_verified_ota_and_degraded_denominator(stage):
    s = await stage.start()
    retry = await stage.op(await stage.op(s, "WAIT_ID"), "ERR_RETRY")
    assert retry["retry_from"] == "WAIT_ID"
    assert await stage.op(retry, "WAIT_FACE", code=409) == retry
    face = await stage.op(await stage.op(retry, "WAIT_ID"), "WAIT_FACE")
    retry = await stage.op(face, "ERR_RETRY")
    assert retry["step_retry_count"] == 1 and retry["retry_count"] == 2
    pay = await stage.op(await stage.op(retry, "WAIT_FACE"), "PAY_NOTICE")
    count = len(stage.commands)
    current = pay
    for target in ("ISSUE_CARD", "DONE"):
        path = f"{ROOT}/{current['session_id']}/transition"
        body = dict(request_id="absent", expected_version=current["version"], target_state=target)
        assert (await stage.client.post(path, json=body)).status_code == 422
        await stage.op(current, target, proof_source="unknown", code=422)
        await stage.op(current, target, reason_code="payment_incomplete", code=409)
        assert len(stage.commands) == count
        current = await stage.op(current, target)
        count += 1
    assert current["guidance_outcome"] == "completed_verified" and current["ota_triggered"]
    ota, = stage.db.list_events(event_type="ui_screen_action")
    assert not any(word in str(ota) for word in ("五星", "礼遇", "礼品"))
    stage.success = False
    bad = await stage.start(start_request_id="failure")
    assert bad["gesture_status"] == "failed" and bad["lifecycle"] == "suspended"
    assert not bad["ota_triggered"] and len(stage.db.list_events(event_type="ui_screen_action")) == 1
    stage.gw._mark_disconnected("offline")
    assert (await stage.client.post(ROOT, json={**START, "start_request_id": "offline"})).status_code == 409
    summary = await stage.summary()
    assert summary["checkin_breakdown"]["numerator"] == 1 and summary["checkin_breakdown"]["denominator"] == 2
    assert summary["kpis"]["task_completion_rate"] == 50.0


async def test_p0_6_idempotence_finality_cas_timeout_and_resolution(stage):
    s = await stage.start()
    assert await stage.start() == s and len(stage.commands) == 1
    assert (await stage.client.post(ROOT, json={**START, "lang": "ja"})).status_code == 409
    assert (await stage.client.post(ROOT, json={**START, "start_request_id": "second"})).status_code == 409
    new = await stage.op(s, "WAIT_ID")
    assert await stage.op(s, "WAIT_ID") == new and await stage.start() == s and len(stage.commands) == 2
    assert await stage.op(s, "ERR_POLICY_BLOCK", code=409) == new
    assert await stage.op(s, "WAIT_ID", request_id="stale", code=409) == new
    stop = await stage.op(new, "cancel")
    assert stop["lifecycle"] == "cancelled" and stage.mutex.is_idle and not stage.db.list_alerts()
    assert await stage.op(new, "cancel") == stop
    assert await stage.op(stop, "WAIT_FACE", code=409) == stop
    with pytest.raises(StaleWrite):
        stage.db.upsert_checkin_session(s, expected_version=stop["version"])
    s2 = await stage.start(start_request_id="next")
    assert s2["session_id"] != s["session_id"] and s2["lease_generation"] > s["lease_generation"]
    assert (await stage.op(s2, "handoff", reason_code="no_booking"))["lifecycle"] == "handed_over"
    assert stage.mutex.is_idle
    alert, = stage.db.list_alerts()
    path = f"/api/alerts/{alert['alert_id']}"
    assert (await stage.client.post(path+"/resolve", json={"resolution_code": "resolved"})).status_code == 409
    initial = (await stage.client.post(path+"/ack")).json()["alert"]
    second = stage.db.acknowledge_alert(alert["alert_id"], "other")
    assert second["already_acknowledged"] and second["acknowledged_by"] == initial["acknowledged_by"]
    assert second["acknowledged_at"] == initial["acknowledged_at"]
    for duplicate in (False, True):
        body = (await stage.client.post(path+"/resolve", json={"resolution_code": "handled_by_staff"})).json()
        assert body["already_resolved"] is duplicate
    assert len(stage.db.list_events(event_type="front_desk_assist")) == 3
    for key in ("wall", "mono"):
        active = await stage.start(start_request_id=key)
        sid = active["session_id"]
        if key == "wall":
            with stage.db.transaction(write=True) as conn:
                conn.execute("UPDATE checkin_sessions SET deadline_at=? WHERE session_id=?",
                             ((now_shanghai()-timedelta(seconds=1)).isoformat(), sid))
        else:
            stage.state.checkin_fsm._clocks[sid] = (0, 0)
        assert await stage.state.checkin_fsm.expire_stale_sessions() == 1
        assert await stage.state.checkin_fsm.expire_stale_sessions() == 0
        assert stage.db.get_checkin_session(sid)["lifecycle"] == "expired" and stage.mutex.is_idle
    assert len(stage.db.list_alerts()) == 3


async def test_p0_1_manual_handoff_interrupts_pending_gesture_without_waiting(stage):
    s = await stage.start()
    stage.auto = False
    old = asyncio.create_task(stage.op(s, "WAIT_ID", request_id="pending", code=409))
    gesture = await stage.take("checkin_gesture")
    transferred = await asyncio.wait_for(stage.op(s, "handoff", request_id="manual", reason_code="guest_left"), 1)
    assert transferred["lifecycle"] == "handed_over" and stage.mutex.is_idle
    assert await asyncio.wait_for(old, 1) == transferred
    await stage.finish(gesture)
    assert len(stage.d.checkin_calls) == 1 and not stage.gw._action_futures
    assert stage.db.list_events(event_type="checkin_fsm_event")[0]["payload"]["lifecycle"] == "handed_over"


async def test_p0_6_concurrent_same_request_joins_first_and_different_request_conflicts(stage):
    stage.auto = False
    first = asyncio.create_task(stage.start())
    arrival = await stage.take("checkin_gesture")
    same = asyncio.create_task(stage.start())
    await asyncio.sleep(0)
    await stage.finish(arrival)
    s = await first
    assert await same == s
    first = asyncio.create_task(stage.op(s, "WAIT_ID"))
    gesture = await stage.take("checkin_gesture")
    same = asyncio.create_task(stage.op(s, "WAIT_ID"))
    assert await stage.op(s, "WAIT_ID", request_id="second", code=409) == s
    await stage.finish(gesture)
    assert await first == await same
    assert len(stage.commands) == 2 and len(stage.d.checkin_calls) == 2


async def test_p0_6_reception_reference_is_single_use_and_versions_refresh_time(stage, monkeypatch):
    stage.db.write_reception_run("proof", "guide_check_in", "completed", destination="self_checkin",
                                 ack_state="confirmed", tts_status="confirmed", nav_status="confirmed")
    s = await stage.start(arrival_source="reception_arrived", pms_task_id="proof")
    shifted = (now_shanghai() + timedelta(seconds=5)).isoformat()
    monkeypatch.setattr("hub.db.now_iso", lambda: shifted)
    updated = await stage.op(s, "WAIT_ID", proof_source="manual_staff_confirmed")
    assert updated["updated_at"] == shifted != s["updated_at"]
    await stage.op(updated, "cancel")
    result = await stage.client.post(ROOT, json={**START, "start_request_id": "again",
        "arrival_source": "reception_arrived", "pms_task_id": "proof"})
    assert result.status_code == 409 and len(stage.commands) == 2


@pytest.mark.parametrize("case", ["past_day", "stale", "missing", "partial_telemetry"])
async def test_p0_2_stale_or_unverified_assignment_never_greets(real_b, tmp_path, fake_d, monkeypatch, case):
    async with assemble(tmp_path, fake_d, real_b) as a:
        await a.event("start_check_in")
        if case == "partial_telemetry":
            await a.heartbeat(charging=True, battery_pct=None, localization_ok=False)
            assert await a.bridge.claim_once() is None and real_b.acks == 0
        else:
            inspect = a.bridge.inspect_reception_task
            async def change_time(tid, **kwargs):
                row = await inspect(tid, **kwargs)
                if case == "missing":
                    return None
                delta = timedelta(days=1) if case == "past_day" else timedelta(seconds=901)
                return {**row, "created_at": (now_shanghai() - delta).isoformat()}
            monkeypatch.setattr(a.bridge, "inspect_reception_task", change_time)
            await a.bridge.claim_once()
            assert a.db.list_reception_runs()[0]["phase"] == "needs_review" and len(a.db.list_alerts()) == 1
        assert not a.commands


async def test_p0_5_final_gesture_refused_and_d_timeout_not_verified(stage, monkeypatch):
    s = await stage.start()
    for step in ("WAIT_ID", "WAIT_FACE", "ISSUE_CARD"):
        s = await stage.op(s, step)
    stage.success = False
    end = await stage.op(s, "DONE")
    assert end["gesture_status"] == "failed" and end["lifecycle"] == "suspended"
    assert not any(r["state"] == "DONE" for r in stage.d.checkin_calls)
    stage.success = True
    async def timeout(*args, **kwargs):
        raise TimeoutError
    monkeypatch.setattr(stage.state.dialogue_client, "trigger_checkin_fsm", timeout)
    bad = await stage.start(start_request_id="lost-d")
    assert bad["prompt_status"] == "unknown" and bad["gesture_status"] == "completed"
    assert len(stage.db.list_alerts()) == 2 and not stage.db.list_events(event_type="ui_screen_action")
    assert (await stage.summary())["checkin_breakdown"]["numerator"] == 0


async def test_p0_5_conflicting_occupancy_not_current(tmp_path, fake_d):
    def mock(request):
        path = request.url.path
        if path == "/api/occupancy":
            return httpx.Response(200, json={"total": 2, "occupied": 2, "date": now_shanghai().date().isoformat()})
        if path == "/api/rooms":
            return httpx.Response(200, json=[{"room_no": "x", "state": "occupied"}, {"room_no": "y", "state": "available"}])
        return httpx.Response(200, json=[] if path == "/api/tasks" else {})
    async with assemble(tmp_path, fake_d) as a:
        async with httpx.AsyncClient(transport=httpx.MockTransport(mock), base_url="http://mock-b") as client:
            a.bridge._client = client
            await a.bridge.sync_summary_once()
            pms = (await a.summary())["pms_summary"]
            assert pms["occupancy_state"] != "current" and not pms["occupancy"]
            assert not pms["bridge"]["occupancy_consistent"]


async def test_p0_2_slow_reconciliation_cannot_delay_local_stop(real_b, tmp_path, fake_d, monkeypatch):
    async with assemble(tmp_path, fake_d, real_b) as a:
        await a.event("start_check_in")
        work = asyncio.create_task(a.bridge.claim_once())
        await a.finish(await a.take("play_tts"))
        nav = await a.take("goto_poi")
        await a.ack(nav)
        pending = asyncio.Event()

        async def delayed(*args, **kwargs):
            pending.set()
            await asyncio.Event().wait()

        monkeypatch.setattr(a.bridge, "check_reception", delayed)
        await asyncio.wait_for(pending.wait(), 1)
        result = await a.client.post("/api/robot/cancel-nav")
        assert result.json()["run"]["phase"] == "cancel_requested"
        cancel = await a.take("cancel_task")
        assert cancel["task_id"] == nav["task_id"]
        await a.receive("nav.status", task_id=nav["task_id"], poi_id="front_desk", status="CANCELLED")
        await asyncio.wait_for(work, 1)
        assert a.db.list_reception_runs()[0]["phase"] == "cancelled"


@pytest.mark.parametrize("reason", ["room_not_ready", "payment_incomplete", "card_issue_failed", "foreign_passport_assist"])
async def test_p0_5_business_failure_reason_is_preserved_without_ota(stage, reason):
    s = await stage.start()
    if reason != "foreign_passport_assist":
        for target in ("WAIT_ID", "WAIT_FACE", "PAY_NOTICE"):
            s = await stage.op(s, target)
    if reason == "card_issue_failed":
        s = await stage.op(s, "ISSUE_CARD")
    end = await stage.op(s, "ERR_ESCALATE_HUMAN", reason_code=reason)
    assert end["close_reason"] == reason == stage.db.list_alerts()[0]["code"]
    assert stage.mutex.is_idle and not stage.db.list_events(event_type="ui_screen_action")


async def test_p0_5_card_empty_escalates_and_late_managed_ota_is_deduplicated(stage):
    s = await stage.start()
    for target in ("WAIT_ID", "WAIT_FACE", "ISSUE_CARD", "ERR_CARD_EMPTY"):
        s = await stage.op(s, target)
    assert s["lifecycle"] == "handed_over" and s["close_reason"] == "card_empty"
    assert s["current_state"] == "ERR_ESCALATE_HUMAN"
    assert [c["payload"]["state"] for c in stage.commands if c["payload"]["gesture_target"] == "apology"] == [
        "ERR_ESCALATE_HUMAN"]
    assert [r["state"] for r in stage.d.checkin_calls if r["state"].startswith("ERR_")] == ["ERR_ESCALATE_HUMAN"]
    assert not stage.db.list_events(event_type="ui_screen_action")
    s = await stage.start(start_request_id="next")
    for target in ("WAIT_ID", "WAIT_FACE", "ISSUE_CARD", "DONE"):
        s = await stage.op(s, target)
    with stage.db.transaction() as conn:
        ref, = conn.execute("SELECT ota_ref FROM checkin_operations WHERE ota_status='confirmed'").fetchone()
    duplicate = await stage.client.post("/api/hub/events/ota-screen", json={
        "session_id": ref, "payload": {"action": "SHOW_OTA_QR", "trigger_source": "checkin_done", "lang": "zh"}})
    assert duplicate.json()["deduplicated"] is True
    assert len(stage.db.list_events(event_type="ui_screen_action")) == 1


@pytest.mark.parametrize("lifecycle", ["suspended", "expired"])
@pytest.mark.parametrize("background_first", [True, False])
async def test_p0_6_same_version_guard_and_background_close_once(stage, monkeypatch, lifecycle, background_first):
    s = await stage.start()
    sid, version = s["session_id"], s["version"]
    fsm = stage.state.checkin_fsm
    close = fsm._close
    both_ready, committed = asyncio.Barrier(2), asyncio.Event()
    attempts = []

    async def race(session, target, reason, **kwargs):
        is_background = asyncio.current_task() is background
        attempts.append((is_background, session["version"], target))
        await both_ready.wait()  # Both paths have already read the same active snapshot.
        if is_background != background_first:
            await committed.wait()
        result = await close(session, target, reason, **kwargs)
        committed.set()
        return result

    monkeypatch.setattr(fsm, "_close", race)
    stage.auto = False
    http = asyncio.create_task(stage.op(s, "WAIT_ID", code=409))
    gesture = await stage.take("checkin_gesture")
    if lifecycle == "suspended":
        stage.gw._invalidate_checkin(stage.mutex.current_lease())
        background, = stage.gw._interrupts
    else:
        fsm._clocks[sid] = (0, 0)
        background = asyncio.create_task(fsm.expire_stale_sessions())
        await stage.finish(gesture)
    snapshot, scanned = await asyncio.wait_for(asyncio.gather(http, background), 2)
    assert sorted(attempts) == [(False, version, lifecycle), (True, version, lifecycle)]
    if lifecycle == "expired":
        assert scanned == int(background_first)
    assert snapshot == stage.db.get_checkin_session(sid)
    assert (snapshot["lifecycle"], snapshot["version"]) == (lifecycle, version + 1)
    alert, = stage.db.list_alerts()
    assert alert["session_id"] == sid and alert["severity"] == "urgent"
    assert len(stage.db.list_events(event_type="front_desk_assist")) == 1
    assert len(stage.d.checkin_calls) == 1 and stage.mutex.is_idle
    with stage.db.transaction() as conn:
        rows = conn.execute("SELECT request_id, result_version FROM checkin_operations WHERE session_id=?", (sid,)).fetchall()
    assert [r[0] for r in rows if r[0].startswith("internal:")] == [f"internal:{lifecycle}:{version}"]
    assert all(r[1] is not None for r in rows)


@pytest.mark.parametrize("cancel_current", [False, True])
async def test_p0_2_cancel_during_tts_only_interrupts_its_own_worker(real_b, tmp_path, fake_d, cancel_current):
    async with assemble(tmp_path, fake_d, real_b) as a:
        await a.event("start_check_in")
        work = asyncio.create_task(a.bridge.claim_once())
        tts = await a.take("play_tts")
        tid = tts["program_id"][4:]
        assert a.db.get_reception_run(tid)["tts_status"] == "sent"
        if not cancel_current:
            a.db.write_reception_run("other", "guide_check_in", "acknowledged",
                                     ack_state="confirmed", tts_status="pending")
        target = tid if cancel_current else "other"
        response = await a.client.post(f"/api/reception/runs/{target}/cancel")
        run = response.raise_for_status().json()["run"]
        assert (run["pms_task_id"], run["phase"]) == (target, "cancelled")
        if cancel_current:
            await asyncio.wait_for(work, 2)
            assert run["tts_status"] == "unknown" and a.mutex.is_idle
            assert not a.gw.business_ready()
            await a.finish(tts)
            assert not a.state.reception.can_receive()
            await a.receive("robot.heartbeat", active_mode="IDLE", estop=False)
            assert not a.gw.business_ready()
            await a.heartbeat()
            assert a.gw.business_ready() and a.db.get_reception_run(tid) == run
            assert [c["type"] for c in a.commands] == ["cmd.play_tts"]
        else:
            assert not work.done() and a.gw.business_ready(tts["program_id"])
            await a.finish(tts)
            nav = await a.take("goto_poi")
            assert nav["task_id"] == tts["program_id"]
            await a.ack(nav)
            for poi in (nav["poi_id"], "welcome_origin"):
                await a.receive("nav.status", task_id=nav["task_id"], poi_id=poi, status="ARRIVED")
            await asyncio.wait_for(work, 2)
            assert a.db.get_reception_run(tid)["phase"] == "completed"
            assert a.db.get_reception_run("other") == run
        assert a.state.reception._worker_task_id is None


@pytest.mark.parametrize("target,steps,reason", [
    ("ERR_CARD_EMPTY", ("WAIT_ID", "WAIT_FACE", "ISSUE_CARD"), "card_empty"),
    ("ERR_RETRY", ("WAIT_ID", "ERR_RETRY", "WAIT_ID"), "checkin_retry_exceeded"),
    ("ERR_ESCALATE_HUMAN", ("ERR_POLICY_BLOCK",), "policy_block"),
])
@pytest.mark.parametrize("fault", ["gesture_rejected", "prompt_timeout"])
async def test_p0_5_escalation_failure_preserves_urgent_reason(stage, monkeypatch, target, steps, reason, fault):
    s = await stage.start()
    for step in steps:
        s = await stage.op(s, step)
    before, prompts = len(stage.commands), len(stage.d.checkin_calls)
    if fault == "gesture_rejected":
        stage.auto = False
        request = asyncio.create_task(stage.op(s, target))
        cmd = await stage.take("checkin_gesture")
        await stage.receive("cmd.ack", cmd_id=cmd["cmd_id"], accepted=False)
        end = await asyncio.wait_for(request, 2)
        assert (end["gesture_status"], end["prompt_status"]) == ("failed", None)
        assert len(stage.d.checkin_calls) == prompts
    else:
        trigger = stage.state.dialogue_client.trigger_checkin_fsm

        async def lose_reply(*args, **kwargs):
            await trigger(*args, **kwargs)
            raise TimeoutError

        monkeypatch.setattr(stage.state.dialogue_client, "trigger_checkin_fsm", lose_reply)
        end = await stage.op(s, target)
        assert (end["gesture_status"], end["prompt_status"]) == ("completed", "unknown")
        assert [r["state"] for r in stage.d.checkin_calls[prompts:]] == ["ERR_ESCALATE_HUMAN"]
    assert end["close_reason"] == reason and end["degraded"] is True and end["lifecycle"] == "suspended"
    assert end["escalated"] and not end["ota_triggered"] and not stage.db.list_events(event_type="ui_screen_action")
    alert, = stage.db.list_alerts()
    assert (alert["code"], alert["severity"], alert["session_id"]) == (reason, "urgent", s["session_id"])
    assist, = stage.db.list_events(event_type="front_desk_assist")
    assert assist["payload"]["reason_code"] == reason
    assert await stage.op(s, target) == end
    command, = stage.commands[before:]
    assert (command["payload"]["state"], command["payload"]["gesture_target"]) == ("ERR_ESCALATE_HUMAN", "apology")


@pytest.mark.parametrize("during", ["gesture", "prompt"])
@pytest.mark.parametrize("cause", ["disconnect", "deadline"])
async def test_p0_5_interrupted_handoff_keeps_card_empty(stage, monkeypatch, during, cause):
    s = await stage.start()
    for step in ("WAIT_ID", "WAIT_FACE", "ISSUE_CARD"):
        s = await stage.op(s, step)
    sent, release = asyncio.Event(), asyncio.Event()

    async def delayed_prompt(*args, **kwargs):
        sent.set()
        await release.wait()
        return {"ok": True}

    stage.auto = during == "prompt"
    monkeypatch.setattr(stage.state.dialogue_client, "trigger_checkin_fsm", delayed_prompt)
    request = asyncio.create_task(stage.op(s, "ERR_CARD_EMPTY", code=409))
    if during == "gesture":
        await stage.take("checkin_gesture")
    else:
        await asyncio.wait_for(sent.wait(), 2)
    try:
        if cause == "disconnect":
            stage.gw._mark_disconnected("offline")
            await asyncio.wait_for(asyncio.gather(*stage.gw._interrupts), 2)
        else:
            fsm = stage.state.checkin_fsm
            fsm._clocks[s["session_id"]] = (0, 0)
            assert await fsm.expire_stale_sessions() == 1
    finally:
        release.set()
    end = await asyncio.wait_for(request, 2)
    assert end["lifecycle"] == ("suspended" if cause == "disconnect" else "expired") and end["degraded"]
    alert, = stage.db.list_alerts()
    assert end["close_reason"] == alert["code"] == "card_empty" and alert["severity"] == "urgent"
    interrupted = "degraded_offline" if cause == "disconnect" else "skipped_protected"
    expected = ("completed", "unknown") if during == "prompt" else (interrupted, None)
    assert (end["gesture_status"], end["prompt_status"]) == expected
    assert end == stage.db.get_checkin_session(s["session_id"])


async def test_p0_3_reinitialize_upgrades_legacy_immutable_trigger(stage):
    db = stage.db
    s = await stage.start()
    await stage.state.checkin_fsm.interrupt(stage.mutex.current_lease())
    suspended = db.get_checkin_session(s["session_id"])
    assert suspended["lifecycle"] == "suspended"
    with db.transaction(write=True) as conn:
        conn.execute("DROP TRIGGER checkin_immutable")
        conn.execute("""CREATE TRIGGER checkin_immutable BEFORE UPDATE ON checkin_sessions
            WHEN OLD.lifecycle IN ('completed','handed_over','cancelled','expired')
            BEGIN SELECT RAISE(ABORT, 'terminal check-in'); END""")
    db.initialize()
    with pytest.raises(sqlite3.IntegrityError, match="terminal check-in"):
        with db.transaction(write=True) as conn:
            conn.execute("UPDATE checkin_sessions SET lifecycle='active' WHERE session_id=?", (s["session_id"],))
    await stage.state.checkin_fsm.recover()
    assert db.get_checkin_session(s["session_id"]) == suspended and len(db.list_alerts()) == 1
