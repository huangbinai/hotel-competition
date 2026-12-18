"""Offline regressions for floor policy ordering, local enforcement and late ACKs."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from fastapi import WebSocketDisconnect

from hub import HubDatabase, RobotOfflineError, RobotWSGateway, WhitelistSyncManager
from hub.event_bus import EventBus
from modules.module_a_nav.nanhu_nav.nanhu.navigation import model
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub import Controller, Simulation
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub.protocol import envelope


NOW = datetime.fromisoformat("2026-12-18T12:00:00+08:00")


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("hub.config.now_shanghai", lambda: NOW)
    database = HubDatabase(tmp_path / "hub.sqlite")
    database.initialize(default_guest_floors=[1])
    try:
        yield database
    finally:
        database.close()


def _controller(tmp_path: Path) -> Controller:
    backend = Simulation(model.example(), clock=lambda: 0)
    ctrl = Controller("a-test", tmp_path / "robot.sqlite", backend, clock=lambda: 0)
    ctrl.connected()
    return ctrl


def _deliver(ctrl: Controller, cmd_id: str, guest: list[int], staff: list[int], updated_at: str):
    payload = dict(cmd_id=cmd_id, guest_floors=guest, staff_floors=staff, updated_at=updated_at)
    return ctrl.receive(envelope(ctrl.device, "cmd.sync_floor_whitelist", payload))["payload"]


@pytest.mark.asyncio
async def test_same_second_revoke_survives_robot_restart(db: HubDatabase, tmp_path: Path) -> None:
    with _controller(tmp_path) as ctrl:
        sent = []

        async def send(guest, staff, *, updated_at, cmd_id, wait_ack):
            assert wait_ack
            sent.append(updated_at)
            return _deliver(ctrl, cmd_id or f"cmd_{len(sent)}", guest, staff, updated_at)

        gateway = Mock(spec=RobotWSGateway, is_online=True, sync_floor_whitelist=send)
        manager = WhitelistSyncManager(db, EventBus(db), gateway)
        grant = await manager.update_and_sync([1, 12], [1, 12, 18])
        assert grant["synced"] is True
        assert ctrl.elevator("before", "guest", 12, "EXITING_RETURNING") is True

        revoke = await manager.update_and_sync([1], [1, 18])
        allowed = ctrl.elevator("after", "guest", 12, "CALLING_ELEVATOR")
        assert (revoke["synced"], allowed) == (True, False), revoke
        assert datetime.fromisoformat(sent[1]) > datetime.fromisoformat(sent[0])

    with _controller(tmp_path) as restarted:
        stale = _deliver(restarted, "replay", [1, 12], [1, 12, 18], sent[0])
        assert stale["reject_reason"] == "STALE_WHITELIST"
        assert restarted.journal.policy()["updated_at"] == sent[1]
        assert restarted.elevator("restart", "guest", 12, "CALLING_ELEVATOR") is False
        assert restarted.elevator("staff", "staff", 12, "CALLING_ELEVATOR") is False
        assert restarted.elevator("ok", "staff", 18, "EXITING_RETURNING") is True


def test_old_seconds_and_clock_rollback_across_hub_restart(db: HubDatabase, monkeypatch) -> None:
    seed = db.get_floor_whitelist()
    assert seed["updated_at"] == NOW.isoformat(timespec="seconds")
    first = db.update_floor_whitelist([1, 12], [1, 18])
    db.close()
    monkeypatch.setattr("hub.config.now_shanghai", lambda: NOW - timedelta(days=1))
    db.initialize()
    second = db.update_floor_whitelist([1], [1, 18])
    assert (first["version"], second["version"]) == (2, 3)
    assert NOW < datetime.fromisoformat(first["updated_at"]) < datetime.fromisoformat(second["updated_at"])
    assert db.get_floor_whitelist() == second


def test_legacy_utc_fraction_rolls_forward_in_shanghai_time(db: HubDatabase) -> None:
    with db.transaction(write=True) as conn:
        conn.execute("UPDATE floor_whitelist SET updated_at='2026-12-18T15:59:59.999999Z' WHERE id=1")
    saved = db.update_floor_whitelist([1], [1, 18])
    assert datetime.fromisoformat(saved["updated_at"]) == NOW + timedelta(hours=12)
    assert saved["updated_at"].endswith("+08:00")


def test_robot_distinguishes_retry_conflict_and_stale_after_restart(tmp_path: Path) -> None:
    with _controller(tmp_path) as ctrl:
        assert _deliver(ctrl, "first", [1], [1, 18], NOW.isoformat())["accepted"] is True
        saved = ctrl.journal.policy()

    with _controller(tmp_path) as ctrl:
        same_time = "2026-12-18T04:00:00Z"
        retry = _deliver(ctrl, "new_cmd", [1], [1, 18], same_time)
        assert retry["accepted"] is True, retry
        for cmd, guest, staff in (("guest", [1, 12], [1, 18]), ("staff", [1], [1, 12, 18])):
            conflict = _deliver(ctrl, cmd, guest, staff, same_time)
            assert conflict["accepted"] is False
            assert conflict["reject_reason"] == "WHITELIST_CONFLICT"
        old = (NOW - timedelta(microseconds=1)).isoformat()
        assert _deliver(ctrl, "older", [1], [1, 18], old)["reject_reason"] == "STALE_WHITELIST"
        assert ctrl.journal.policy() == saved
        assert ctrl.elevator("denied", "guest", 12, "CALLING_ELEVATOR") is False


@pytest.mark.asyncio
@pytest.mark.parametrize("sync_new", [False, True], ids=["v3_pending", "v3_confirmed"])
@pytest.mark.parametrize("timeout", [False, True], ids=["accepted", "timeout"])
async def test_late_v2_ack_cannot_mark_or_overwrite_v3(db: HubDatabase, sync_new: bool, timeout: bool) -> None:
    sent = asyncio.Event()
    release = asyncio.Event()

    async def send(guest, staff, *, updated_at, cmd_id, wait_ack):
        if 12 in guest:
            sent.set()
            await release.wait()
            if timeout:
                raise asyncio.TimeoutError
            return {"cmd_id": cmd_id or "grant", "accepted": True}
        return {"cmd_id": cmd_id or "revoke", "accepted": True}

    gateway = Mock(spec=RobotWSGateway, is_online=True, sync_floor_whitelist=send)
    manager = WhitelistSyncManager(db, EventBus(db), gateway)
    v2 = manager.update_whitelist([1, 12], [1, 18])
    assert v2["version"] == 2
    old_sync = asyncio.create_task(manager.sync_to_robot(cmd_id="grant"))
    try:
        await asyncio.wait_for(sent.wait(), timeout=2)
        newer = await manager.update_and_sync([1], [1, 18], auto_sync=sync_new)
        v3 = newer["whitelist"]
        assert v3["version"] == 3 and v3["synced_to_robot"] is sync_new
    finally:
        release.set()
        result = await old_sync

    assert db.get_floor_whitelist() == v3
    assert result == {"synced": False, "reason": "whitelist_changed", "whitelist": v3}
    if not sync_new:
        retry = await manager.sync_to_robot(cmd_id="retry")
        assert retry["synced"] is True
        assert retry["whitelist"]["last_sync_cmd_id"] == "retry"
        assert retry["whitelist"]["updated_at"] == v3["updated_at"]


@pytest.mark.asyncio
async def test_missing_policy_cannot_be_dispatched_as_version_zero(db: HubDatabase) -> None:
    with db.transaction(write=True) as conn:
        conn.execute("DELETE FROM floor_whitelist WHERE id=1")
    send = AsyncMock(return_value={"cmd_id": "missing", "accepted": True})
    gateway = Mock(spec=RobotWSGateway, is_online=True, sync_floor_whitelist=send)
    manager = WhitelistSyncManager(db, EventBus(db), gateway)
    result = await manager.sync_to_robot(cmd_id="missing")
    assert result["synced"] is False and result["reason"] == "whitelist_missing"
    assert result["whitelist"]["synced_to_robot"] is False
    send.assert_not_awaited()


@pytest.mark.asyncio
async def test_stale_reconnect_job_cannot_invalidate_or_dispatch_newer_policy(db: HubDatabase) -> None:
    send = AsyncMock(return_value={"cmd_id": "confirmed", "accepted": True})
    gateway = Mock(spec=RobotWSGateway, is_online=True, sync_floor_whitelist=send)
    manager = WhitelistSyncManager(db, EventBus(db), gateway)
    old = manager.update_whitelist([1, 12], [1, 18])
    manager.update_whitelist([1], [1, 18])
    confirmed = await manager.sync_to_robot(cmd_id="confirmed")
    assert confirmed["synced"] is True

    result = await manager.sync_to_robot(expected_version=old["version"])
    assert result == {"synced": False, "reason": "whitelist_changed", "whitelist": confirmed["whitelist"]}
    assert db.get_floor_whitelist() == confirmed["whitelist"]
    send.assert_awaited_once()

    pending = manager.update_whitelist([1, 2], [1, 18])
    assert pending["synced_to_robot"] is False
    assert pending["last_sync_cmd_id"] is None and pending["last_synced_at"] is None


@pytest.mark.asyncio
async def test_lost_ack_retry_does_not_mint_a_new_policy(db: HubDatabase, tmp_path: Path) -> None:
    with _controller(tmp_path) as ctrl:
        async def send(guest, staff, *, updated_at, cmd_id, wait_ack):
            ack = _deliver(ctrl, cmd_id, guest, staff, updated_at)
            if cmd_id == "lost":
                assert ack["accepted"] is True
                raise asyncio.TimeoutError
            return ack

        gateway = Mock(spec=RobotWSGateway, is_online=True, sync_floor_whitelist=send)
        manager = WhitelistSyncManager(db, EventBus(db), gateway)
        pending = manager.update_whitelist([1], [1, 18])
        result = await manager.sync_to_robot(cmd_id="lost")
        assert result == {"synced": False, "reason": "ack_timeout", "whitelist": pending}
        retry = await manager.sync_to_robot(cmd_id="fresh")
        assert retry["synced"] is True
        assert retry["whitelist"]["version"] == pending["version"]
        assert ctrl.journal.policy()["updated_at"] == pending["updated_at"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("failure", "reason"),
    [
        (None, "robot_offline"),
        (RobotOfflineError("disconnected"), "robot_offline"),
        (WebSocketDisconnect(), "robot_offline"),
        (asyncio.TimeoutError(), "ack_timeout"),
        ({"cmd_id": "again", "accepted": False, "reject_reason": "STALE_WHITELIST"}, "STALE_WHITELIST"),
        ({"cmd_id": "other", "accepted": True}, "ack_mismatch"),
        ({"cmd_id": "again", "accepted": True, "deduplicated": True}, "ack_mismatch"),
    ],
)
async def test_failed_resync_stays_pending_until_retry(db: HubDatabase, failure, reason: str) -> None:
    send = AsyncMock(return_value={"cmd_id": "first", "accepted": True})
    gateway = Mock(spec=RobotWSGateway, is_online=True, sync_floor_whitelist=send)
    manager = WhitelistSyncManager(db, EventBus(db), gateway)
    first = await manager.sync_to_robot(cmd_id="first")
    assert first["synced"] is True
    gateway.is_online = failure is not None
    if isinstance(failure, Exception):
        send.side_effect = failure
    else:
        send.return_value = failure
    result = await manager.sync_to_robot(cmd_id="again")
    assert result["synced"] is False and result["reason"] == reason
    pending = db.get_floor_whitelist()
    assert result["whitelist"] == pending
    assert pending["synced_to_robot"] is False
    assert pending["version"] == first["whitelist"]["version"]
    assert pending["last_sync_cmd_id"] is None and pending["last_synced_at"] is None

    gateway.is_online = True
    send.side_effect = None
    send.return_value = {"cmd_id": "retry", "accepted": True}
    retry = await manager.sync_to_robot(cmd_id="retry")
    assert retry["synced"] is True and retry["whitelist"]["synced_to_robot"] is True
    assert retry["whitelist"]["updated_at"] == pending["updated_at"]
