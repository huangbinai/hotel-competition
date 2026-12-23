"""Offline tests for hub/b_pms_bridge.py against in-memory Fake Module B."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from hub.b_pms_bridge import BPmsBridge, sanitize_guest_salutation
from hub.config import HubConfig, now_iso
from hub.db import HubDatabase
from hub.event_bus import EventBus
from hub.mutex_lock import RobotMutexLock, TaskPriority


@pytest.mark.asyncio
async def test_b_pms_bridge_sync_and_claim_ack_with_masking(fake_b, tmp_path: Path) -> None:
    fake_b_app, b_state = fake_b

    @fake_b_app.get("/api/tasks")
    def tasks():
        return [{**row, "created_at": now_iso()} for row in b_state.tasks]

    b_state.add_task(
        task_id="task_vip_01",
        kind="vip_welcome",
        order_id="ORD-001",
        guest_name="陈**",
        is_vip=True,
    )

    cfg = HubConfig.from_env(env_file=tmp_path / "missing.env")
    db = HubDatabase(tmp_path / "b_test.sqlite3")
    db.initialize()
    bus = EventBus(db=db)
    lock = RobotMutexLock()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_b_app), base_url="http://fake-b")

    claimed_callbacks: list[tuple[str, str | None]] = []

    async def _on_claimed(task: dict, salutation: str | None) -> None:
        claimed_callbacks.append((task["task_id"], salutation))

    bridge = BPmsBridge(cfg, bus, lock, http_client=client, on_task_claimed=_on_claimed)
    try:
        summary = await bridge.sync_summary_once()
        assert summary["online"] is True
        assert summary["occupancy"]["occupied"] == 12
        assert summary["replenishment"]["items"][0]["item"] == "water"

        ack = await bridge.claim_once()
        assert ack is not None
        assert ack["task_id"] == "task_vip_01"
        assert ack["status"] == "acknowledged"
        assert bridge.claimed_count == 1
        assert lock.is_idle is True
        assert claimed_callbacks == [("task_vip_01", "陈贵宾")]

        events = db.list_events(event_type="pms_task_event")
        assert len(events) == 1
        assert events[0]["payload"]["pms_status"] == "acknowledged"
        assert events[0]["payload"]["guest_salutation"] == "陈贵宾"
    finally:
        await bridge.stop()
        await client.aclose()
        db.close()


@pytest.mark.asyncio
async def test_b_pms_bridge_skips_when_busy_and_handles_409(fake_b, tmp_path: Path) -> None:
    fake_b_app, b_state = fake_b

    @fake_b_app.get("/api/tasks")
    def tasks():
        return [{**row, "created_at": now_iso()} for row in b_state.tasks]

    b_state.lease_seconds = 0.01  # Immediate expiry to trigger 409 invalid_claim on ack
    b_state.add_task(task_id="task_expire_01", kind="guide_check_in")

    cfg = HubConfig.from_env(env_file=tmp_path / "missing.env")
    db = HubDatabase(tmp_path / "b_busy.sqlite3")
    db.initialize()
    bus = EventBus(db=db)
    lock = RobotMutexLock()
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=fake_b_app), base_url="http://fake-b")
    bridge = BPmsBridge(cfg, bus, lock, http_client=client)

    try:
        # While P2 program is performing, bridge must not even call /api/tasks/claim
        await lock.acquire("prog_wedding", TaskPriority.PROGRAM_PERFORMING, "module_c", "dance")
        res = await bridge.claim_once()
        assert res is None
        assert b_state.claim_calls == 0

        await lock.release("prog_wedding")

        # Now idle: claim succeeds, lease expires in 0.01s -> fake B returns 409 on ack
        import asyncio

        orig_post = client.post

        async def _delayed_ack_post(url: str, *args, **kwargs):
            if url.endswith("/ack"):
                await asyncio.sleep(0.03)
            return await orig_post(url, *args, **kwargs)

        client.post = _delayed_ack_post  # type: ignore[method-assign]
        res_expired = await bridge.claim_once()
        assert res_expired["status"] == "needs_review"
        assert lock.is_idle is True
        events = db.list_events(event_type="pms_task_event")
        assert events[0]["payload"]["pms_status"] == "needs_review"
    finally:
        await bridge.stop()
        await client.aclose()
        db.close()


@pytest.mark.asyncio
async def test_b_pms_bridge_offline_degradation_and_salutation_guard(tmp_path: Path) -> None:
    assert sanitize_guest_salutation("张三丰", is_vip=False) == "张**"
    assert sanitize_guest_salutation("李**", is_vip=True) == "李贵宾"
    assert sanitize_guest_salutation("***", is_vip=False) == "客人"

    def _fail_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    cfg = HubConfig.from_env(env_file=tmp_path / "missing.env")
    bus = EventBus()
    lock = RobotMutexLock()
    client = httpx.AsyncClient(transport=httpx.MockTransport(_fail_handler), base_url="http://offline-b")
    bridge = BPmsBridge(cfg, bus, lock, http_client=client)
    try:
        summary = await bridge.sync_summary_once()
        assert summary["online"] is False
        assert bridge.b_online is False
        assert await bridge.claim_once() is None
    finally:
        await bridge.stop()
        await client.aclose()
