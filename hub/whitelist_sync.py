"""Challenge 3: Floor whitelist persistence and synchronization to Module A."""

from __future__ import annotations

import asyncio
from typing import Any, Callable
from uuid import uuid4

from fastapi import WebSocketDisconnect

from .a_ws_gateway import RobotOfflineError, RobotWSGateway
from .db import HubDatabase
from .event_bus import EventBus


class WhitelistSyncManager:
    """Manage guest/staff elevator floor allowlists and sync them to Module A."""

    def __init__(
        self,
        db: HubDatabase,
        event_bus: EventBus,
        robot_gateway: RobotWSGateway,
    ) -> None:
        self.db = db
        self.event_bus = event_bus
        self.robot_gateway = robot_gateway
        robot_gateway.on_first_heartbeat = self._sync_pending

    async def _sync_pending(self, still_connected: Callable[[], bool]) -> None:
        """Retry only the current pending version, never an old connection's snapshot."""
        while still_connected():
            wl = self.get_whitelist()
            if not wl["version"] or wl["synced_to_robot"]:
                return
            result = await self.sync_to_robot(expected_version=wl["version"])
            if result.get("reason") != "whitelist_changed":
                return

    def get_whitelist(self) -> dict[str, Any]:
        return self.db.get_floor_whitelist()

    def update_whitelist(
        self,
        guest_floors: list[int],
        staff_floors: list[int],
    ) -> dict[str, Any]:
        if not guest_floors:
            raise ValueError("guest_floors must not be empty")
        if not staff_floors:
            raise ValueError("staff_floors must not be empty")
        norm_guest = sorted({int(f) for f in guest_floors})
        norm_staff = sorted({int(f) for f in staff_floors} | set(norm_guest))
        for fl in (*norm_guest, *norm_staff):
            if fl < -5 or fl > 100:
                raise ValueError(f"Floor out of valid range: {fl}")
        return self.db.update_floor_whitelist(norm_guest, norm_staff)

    async def sync_to_robot(
        self, *, cmd_id: str | None = None, expected_version: int | None = None
    ) -> dict[str, Any]:
        """Retry the stored policy with a fresh command, without advancing updated_at."""
        wl = self.db.prepare_floor_whitelist_sync(expected_version=expected_version)
        version = wl["version"]
        if expected_version is not None and expected_version != version:
            return {"synced": False, "reason": "whitelist_changed", "whitelist": wl}
        if not version or not wl["updated_at"]:
            return {"synced": False, "reason": "whitelist_missing", "whitelist": wl}

        def failed(reason: str) -> dict[str, Any]:
            # Never write on failure: a newer save or another ACK may have won.
            current = self.get_whitelist()
            if current["version"] != version:
                reason = "whitelist_changed"
            return {"synced": False, "reason": reason, "whitelist": current}

        if not self.robot_gateway.is_online:
            return failed("robot_offline")

        cmd_id = cmd_id or f"cmd_{uuid4().hex[:12]}"
        try:
            ack = await self.robot_gateway.sync_floor_whitelist(
                wl["guest_floors"],
                wl["staff_floors"],
                updated_at=wl["updated_at"],
                cmd_id=cmd_id,
                wait_ack=True,
            )
        except asyncio.TimeoutError:
            return failed("ack_timeout")
        except (RobotOfflineError, WebSocketDisconnect, OSError):
            return failed("robot_offline")

        if ack.get("accepted") is not True:
            return failed(ack.get("reject_reason") or "command_rejected")
        # Gateway cache hits are keyed only by cmd_id, not by the policy sent.
        if ack.get("cmd_id") != cmd_id or ack.get("deduplicated"):
            return failed("ack_mismatch")
        current = self.db.mark_floor_whitelist_synced(cmd_id, expected_version=version)
        if current["version"] != version:
            return {"synced": False, "reason": "whitelist_changed", "whitelist": current}
        return {"synced": True, "cmd_id": cmd_id, "whitelist": current}

    async def update_and_sync(
        self,
        guest_floors: list[int],
        staff_floors: list[int],
        *,
        auto_sync: bool = True,
    ) -> dict[str, Any]:
        wl = self.update_whitelist(guest_floors, staff_floors)
        if not auto_sync:
            return {"synced": False, "reason": "sync_skipped", "whitelist": wl}
        return await self.sync_to_robot(expected_version=wl["version"])

    def list_elevator_events(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.list_events(event_type="elevator_task_event", limit=limit)

    async def check_floor_access(self, role: str, target_floor: int) -> dict[str, Any]:
        """Ask Module A to run a read-only local floor allowlist check."""
        if role not in ("guest", "staff"):
            raise ValueError("role must be 'guest' or 'staff'")
        if type(target_floor) is not int or not (-5 <= target_floor <= 100):
            raise ValueError(f"Floor out of valid range: {target_floor}")
        wl = self.get_whitelist()
        if not self.robot_gateway.is_online:
            return {
                "ok": False,
                "reason": "robot_offline",
                "role": role,
                "target_floor": target_floor,
                "whitelist": wl,
            }
        result = await self.robot_gateway.check_floor_access(role, target_floor)
        return {**result, "whitelist": wl}
