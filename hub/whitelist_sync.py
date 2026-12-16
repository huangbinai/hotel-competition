"""Challenge 3: Floor whitelist persistence and synchronization to Module A."""

from __future__ import annotations

from typing import Any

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

    async def sync_to_robot(self, *, cmd_id: str | None = None) -> dict[str, Any]:
        wl = self.db.get_floor_whitelist()
        if not self.robot_gateway.is_online:
            return {
                "synced": False,
                "reason": "robot_offline",
                "whitelist": wl,
            }
        try:
            ack = await self.robot_gateway.sync_floor_whitelist(
                wl["guest_floors"],
                wl["staff_floors"],
                updated_at=wl.get("updated_at"),
                cmd_id=cmd_id,
                wait_ack=True,
            )
        except RobotOfflineError:
            return {
                "synced": False,
                "reason": "robot_offline",
                "whitelist": wl,
            }

        if ack.get("accepted"):
            updated_wl = self.db.mark_floor_whitelist_synced(str(ack["cmd_id"]))
            return {
                "synced": True,
                "cmd_id": ack["cmd_id"],
                "whitelist": updated_wl,
            }
        return {
            "synced": False,
            "reason": ack.get("reject_reason") or "command_rejected",
            "whitelist": wl,
        }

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
        return await self.sync_to_robot()

    def list_elevator_events(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.db.list_events(event_type="elevator_task_event", limit=limit)
