"""Offline PMS reception over the actual app wiring and gateway frame handlers."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import pytest_asyncio

from hub.config import HubConfig, now_iso
from hub.mutex_lock import TaskPriority
from modules.module_c_dashboard.backend.main import create_app

pytestmark = pytest.mark.asyncio


class ReceptionStage:
    def __init__(self, app, pms):
        self.pms = pms
        self.bridge = app.state.pms_bridge
        self.mutex = app.state.mutex_lock
        self.db = app.state.db
        self.gateway = app.state.robot_gateway
        self.gateway._websocket = self
        self.gateway.state.online = True
        self.gateway.state.active_mode = "IDLE"
        self.frames = asyncio.Queue()
        self.claim = None

    async def send_text(self, text):
        if json.loads(text)["type"] != "hub.pong":
            self.frames.put_nowait(json.loads(text))

    async def next_command(self, kind):
        frame = await asyncio.wait_for(self.frames.get(), 2)
        assert frame["type"] == kind
        return frame["payload"]

    async def start(self, kind="vip_welcome", **kwargs):
        self.pms.add_task(task_id="ticket", kind=kind, **kwargs)
        self.claim = asyncio.create_task(self.bridge.claim_once())
        return await self.next_command("cmd.play_tts")

    async def receive(self, kind, **payload):
        await self.gateway._handle_incoming_frame({"type": kind, "payload": payload})

    async def ack(self, cmd, accepted=True):
        await self.receive("cmd.ack", cmd_id=cmd["cmd_id"], accepted=accepted)

    async def greet(self, tts, status="COMPLETED"):
        await self.receive("action.progress", cmd_id=tts["cmd_id"], status=status,
                           program_id=tts["program_id"], item_index=tts["item_index"])
        await self.ack(tts)

    async def nav(self, poi_id, status="ARRIVED", task_id="pms_ticket", **kwargs):
        await self.receive("nav.status", task_id=task_id, poi_id=poi_id, status=status, **kwargs)

    def statuses(self):
        events = self.db.list_events(event_type="pms_task_event")
        assert all(event["task_id"] == "pms_ticket" for event in events)
        return [event["payload"]["pms_status"] for event in reversed(events)]

    async def check_result(self, expected, *, idle=True):
        receipt = await asyncio.wait_for(self.claim, 2)
        assert receipt["status"] == "acknowledged"
        assert self.statuses() == ["acknowledged", expected]
        assert self.mutex.is_idle is idle
        assert self.frames.empty()
        alerts = self.db.list_alerts(unacknowledged_only=True)
        assists = self.db.list_events(event_type="front_desk_assist")
        assert len(alerts) == len(assists) == int(expected in ("failed", "needs_review"))
        if alerts:
            assert alerts[0]["alert_id"] == assists[0]["payload"]["alert_id"]
            assert assists[0]["task_id"] == "pms_ticket"


@pytest_asyncio.fixture
async def stage(tmp_path, fake_b, fake_d):
    @fake_b[0].get("/api/tasks")
    def tasks():
        return [{**row, "created_at": now_iso()} for row in fake_b[1].tasks]

    cfg = HubConfig.from_env(env_file=tmp_path / "unused.env", overrides={
        "HUB_DB_PATH": str(tmp_path / "reception.sqlite3"), "RECEPTION_CANCEL_WAIT_TIMEOUT_SEC": "0.15",
    })
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_b[0]), base_url="http://fake-b") as b,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_d[0]), base_url="http://fake-d") as d,
    ):
        app = create_app(cfg, start_background_tasks=False, pms_http_client=b, dialogue_http_client=d)
        async with app.router.lifespan_context(app):
            scene = ReceptionStage(app, fake_b[1])
            await scene.receive("robot.heartbeat", active_mode="IDLE", estop=False, battery_pct=90, charging=False,
                                localization_ok=True, alerts=[], current_task_id=None)
            try:
                yield scene
            finally:
                if scene.claim is not None:
                    scene.claim.cancel()
                    await asyncio.gather(scene.claim, return_exceptions=True)


@pytest.mark.parametrize("kind,destination", [
    ("vip_welcome", "front_desk"), ("guide_check_in", "self_checkin"),
])
async def test_pms_waits_for_greeting_destination_return_and_ack(stage, kind, destination):
    tts = await stage.start(kind)
    assert tts["program_id"] == "pms_ticket" and tts["item_index"] == 0
    assert ("贵宾" in tts["text"]) == (kind == "vip_welcome")
    assert stage.mutex.current_lease().priority == TaskPriority.PMS_RECEPTION
    assert stage.statuses() == ["acknowledged"]
    assert await stage.bridge.claim_once() is None and stage.pms.claim_calls == 1
    await stage.greet(tts)
    nav = await stage.next_command("cmd.goto_poi")
    assert (nav["task_id"], nav["poi_id"], nav["auto_return_origin"]) == ("pms_ticket", destination, True)
    await stage.nav(destination)
    await stage.nav("welcome_origin", task_id="other")
    assert stage.statuses() == ["acknowledged"]
    assert stage.mutex.current_lease().task_id == "pms_ticket"
    await stage.nav("welcome_origin")
    assert stage.mutex.current_lease().task_id == "pms_ticket"
    await stage.ack(nav)
    await stage.check_result("completed")
    await stage.nav(destination, "FAILED")
    assert stage.statuses() == ["acknowledged", "completed"]


@pytest.mark.parametrize("failure", ["tts_rejected", "tts_failed", "goto_rejected", "no_destination",
                                      "return_failed", "watchdog", "cancel"])
async def test_missing_or_rejected_required_step_cannot_complete(stage, failure):
    tts = await stage.start()
    if failure == "tts_rejected":
        await stage.ack(tts, False)
    elif failure == "tts_failed":
        await stage.greet(tts, "FAILED")
    else:
        await stage.greet(tts)
        nav = await stage.next_command("cmd.goto_poi")
        if failure != "no_destination":
            await stage.nav("front_desk")
        if failure in ("watchdog", "cancel"):
            reason = "HUB_DISCONNECTED" if failure == "watchdog" else "operator_cancelled"
            await stage.nav("welcome_origin", "CANCELLED", reason=reason)
        else:
            await stage.nav("welcome_origin", "FAILED" if failure == "return_failed" else "ARRIVED")
        await stage.ack(nav, failure != "goto_rejected")
    await stage.check_result("cancelled" if failure == "cancel" else "failed")


@pytest.mark.parametrize("phase", ["offline", "tts", "nav"])
async def test_offline_or_disconnect_never_restarts(stage, phase):
    if phase == "offline":
        stage.gateway._mark_disconnected("offline")
        stage.pms.add_task(task_id="ticket")
        stage.claim = asyncio.create_task(stage.bridge.claim_once())
    else:
        tts = await stage.start()
        if phase == "nav":
            await stage.greet(tts)
            await stage.ack(await stage.next_command("cmd.goto_poi"))
        stage.gateway._mark_disconnected("ws_closed")
    expected = "failed" if phase == "offline" else "needs_review"
    await stage.check_result(expected)
    stage.gateway._websocket = stage
    stage.gateway.state.online = True
    await stage.receive("robot.heartbeat", active_mode="IDLE", estop=False, battery_pct=90, charging=False,
                        localization_ok=True, alerts=[], current_task_id=None)
    stage.pms.tasks[0]["status"] = "pending"
    assert (await asyncio.wait_for(stage.bridge.claim_once(), 2))["status"] == expected
    assert stage.frames.empty() and stage.mutex.is_idle and stage.bridge.claimed_count == 1
    assert stage.statuses() == ["acknowledged", expected]


@pytest.mark.parametrize("during_nav", [False, True])
async def test_preemption_preserves_replacement_lease(stage, during_nav):
    tts = await stage.start()
    if during_nav:
        await stage.greet(tts)
        await stage.ack(await stage.next_command("cmd.goto_poi"))
    replacement = await stage.mutex.acquire("priority", TaskPriority.NAV_GOTO, "module_c", "nav")
    if during_nav:
        cancel = await stage.next_command("cmd.cancel_task")
        assert cancel["task_id"] == "pms_ticket"
        await stage.ack(cancel)
        assert stage.db.get_reception_run("ticket")["phase"] == "cancel_requested"
        await stage.nav("front_desk", "CANCELLED")
    await stage.check_result("cancelled" if during_nav else "needs_review", idle=False)
    assert stage.mutex.current_lease() is replacement.lease


async def test_shutdown_records_cancellation_and_releases_lock(stage):
    await stage.start()
    stage.claim.cancel()
    with pytest.raises(asyncio.CancelledError):
        await stage.claim
    assert stage.statuses() == ["acknowledged", "needs_review"]
    assert stage.mutex.is_idle and not stage.gateway._action_futures


async def test_pms_leaves_jobs_pending_until_idle_heartbeat(stage):
    stage.pms.add_task(task_id="ticket")
    stage.gateway.state.active_mode = "NAVIGATING"
    assert await stage.bridge.claim_once() is None
    assert not stage.pms.claim_calls and not stage.statuses() and stage.mutex.is_idle
    stage.gateway.state.active_mode = "IDLE"
    stage.claim = asyncio.create_task(stage.bridge.claim_once())
    await stage.ack(await stage.next_command("cmd.play_tts"), False)
    await stage.check_result("failed")


async def test_nav_timeout_requests_cancellation(stage, monkeypatch):
    async def timeout(*args, **kwargs):
        raise TimeoutError

    monkeypatch.setattr(stage.gateway, "goto_poi", timeout)
    await stage.greet(await stage.start())
    cancel = await stage.next_command("cmd.cancel_task")
    assert cancel["task_id"] == "pms_ticket"
    await stage.ack(cancel)
    await stage.check_result("needs_review")


@pytest.mark.parametrize("code,body", [(503, {}), (200, {"status": "failed", "task_id": "ticket"}),
                                        (200, {"status": "acknowledged", "task_id": "other"})])
async def test_invalid_b_ack_never_starts_or_strands_a_lease(stage, monkeypatch, code, body):
    async def invalid_ack(*args):
        return httpx.Response(code, json=body, request=httpx.Request("POST", "http://fake-b/ack"))

    monkeypatch.setattr(stage.bridge, "_post_ack_with_retry", invalid_ack)
    stage.pms.add_task(task_id="ticket")
    assert (await stage.bridge.claim_once())["status"] == "needs_review"
    assert stage.frames.empty() and stage.mutex.is_idle and stage.statuses() == ["needs_review"]
    assert len(stage.db.list_alerts()) == 1


@pytest.mark.parametrize("raw,masked", [
    ("Alice Smith", "贵宾"), ("Alice**", "贵宾"), ("13900000000", "贵宾"), ("王小明**", "王贵宾"),
])
async def test_salutation_and_event_fields_are_minimal(stage, raw, masked):
    tts = await stage.start(order_id="sensitive-order", guest_name=raw, is_vip=True)
    await stage.ack(tts, False)
    await stage.check_result("failed")
    assert masked in tts["text"]
    serialized = json.dumps([tts, stage.db.list_events(), stage.db.list_alerts()], ensure_ascii=False)
    assert all(secret not in serialized for secret in (raw, "sensitive-order", stage.pms.tasks[0]["claim_token"]))
