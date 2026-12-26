"""Embedded native PMS adapter (30 rooms, validated bookings CRUD, VIP welcome, 13-item 3-day forecast)."""

from __future__ import annotations

import sqlite3
from typing import Any, Protocol

from ..db import Database
from ..state import TaskPriority
from ..workflows import sanitize_guest_label


ITEMS_ORDER = (
    "water", "dental", "slippers", "shampoo", "wash", "paper",
    "comb", "shower_cap", "shaving_kit", "child_dental", "child_slippers", "coffee", "tea",
)

# Full turnover & daily stayover quotas matching legacy module_b_pms/forecast.py.
QUOTAS: dict[str, tuple[tuple[int, ...], tuple[int, ...]]] = {
    "king":   ((2, 2, 2, 1, 1, 1, 1, 1, 1, 0, 0, 2, 2), (1, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)),
    "twin":   ((2, 2, 2, 1, 1, 1, 1, 1, 1, 0, 0, 2, 2), (1, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)),
    "family": ((3, 3, 3, 2, 2, 2, 1, 1, 1, 1, 1, 2, 2), (2, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)),
    "suite":  ((4, 4, 4, 2, 2, 2, 2, 2, 1, 0, 0, 4, 4), (2, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 2, 2)),
}

VALID_ROOM_STATUSES = frozenset({"vacant_clean", "occupied", "dirty", "maintenance"})
VALID_BOOKING_STATUSES = frozenset({"reserved", "checked_in", "checked_out", "cancelled"})


class PmsValidationError(ValueError):
    """Structured PMS domain validation error."""

    def __init__(self, code: str, message: str, *, http_status: int = 400) -> None:
        self.code = code
        self.message = message
        self.http_status = http_status
        super().__init__(f"{code}: {message}")


class PmsAdapter(Protocol):
    def list_bookings(self, limit: int = 100) -> list[dict[str, Any]]: ...
    def create_booking(
        self,
        *,
        booking_ref: str,
        guest_label: str,
        room_no: str,
        status: str = "reserved",
        vip: bool = False,
        check_in: str | None = None,
        check_out: str | None = None,
    ) -> dict[str, Any]: ...
    def summary(self) -> dict[str, Any]: ...


class EmbeddedPmsAdapter:
    """Single-process SQLite PMS backend replacing module_b_pms + iframe."""

    def __init__(self, db: Database, robot_service: Any | None = None, state: Any | None = None) -> None:
        self.db = db
        self.robot_service = robot_service
        self.state = state

    def list_rooms(self) -> list[dict[str, Any]]:
        return self.db.list_rooms()

    def update_room_status(self, room_no: str, status: str, guest_label: str = "") -> dict[str, Any] | None:
        clean_room = room_no.strip()
        clean_status = status.strip()
        if clean_status not in VALID_ROOM_STATUSES:
            raise PmsValidationError(
                "INVALID_ROOM_STATUS",
                f"非法房态 {status!r}，允许值: {', '.join(sorted(VALID_ROOM_STATUSES))}",
            )
        safe_label = sanitize_guest_label(guest_label) if guest_label.strip() else ""
        updated = self.db.update_room_status(clean_room, clean_status, safe_label)
        if updated and self.state is not None:
            self.state.publish_event("pms", "room_updated", {"room_no": clean_room, "status": clean_status})
        return updated

    def list_bookings(self, limit: int = 100) -> list[dict[str, Any]]:
        return self.db.list_bookings(limit=limit)

    def create_booking(
        self,
        *,
        booking_ref: str,
        guest_label: str,
        room_no: str,
        status: str = "reserved",
        vip: bool = False,
        check_in: str | None = None,
        check_out: str | None = None,
    ) -> dict[str, Any]:
        clean_ref = booking_ref.strip()
        clean_room = room_no.strip()
        clean_status = status.strip() or "reserved"
        if not clean_ref:
            raise PmsValidationError("INVALID_BOOKING_REF", "预订号不能为空")
        if not guest_label or not guest_label.strip():
            raise PmsValidationError("INVALID_GUEST_LABEL", "客人称呼不能为空")
        if clean_status not in VALID_BOOKING_STATUSES:
            raise PmsValidationError(
                "INVALID_BOOKING_STATUS",
                f"非法预订状态 {status!r}，允许值: {', '.join(sorted(VALID_BOOKING_STATUSES))}",
            )
        room = self.db.get_room(clean_room)
        if room is None:
            raise PmsValidationError("ROOM_NOT_FOUND", f"房间号不存在: {clean_room}")
        if self.db.get_booking_by_ref(clean_ref) is not None:
            raise PmsValidationError(
                "DUPLICATE_BOOKING_REF",
                f"预订号已存在: {clean_ref}",
                http_status=409,
            )
        if clean_status == "checked_in":
            if room["status"] == "occupied":
                raise PmsValidationError(
                    "ROOM_ALREADY_OCCUPIED",
                    f"房间 {clean_room} 当前已在住",
                    http_status=409,
                )
            if room["status"] != "vacant_clean":
                raise PmsValidationError(
                    "ROOM_NOT_READY",
                    f"房间 {clean_room} 当前状态为 {room['status']}，不可直接入住",
                    http_status=409,
                )

        safe_label = sanitize_guest_label(guest_label)
        try:
            created = self.db.create_booking(
                booking_ref=clean_ref,
                guest_label=safe_label,
                room_no=clean_room,
                status=clean_status,
                vip=vip,
                check_in=check_in,
                check_out=check_out,
            )
        except sqlite3.IntegrityError as exc:
            raise PmsValidationError(
                "DUPLICATE_BOOKING_REF",
                f"预订号已存在: {clean_ref}",
                http_status=409,
            ) from exc

        if clean_status == "checked_in":
            self.db.update_room_status(clean_room, "occupied", safe_label)
        return created

    def checkin_booking(self, booking_id: int) -> dict[str, Any]:
        result = self.db.checkin_booking_atomic(booking_id)
        if result.get("ok") and self.state is not None:
            booking = result["booking"]
            self.state.publish_event(
                "pms",
                "booking_checked_in",
                {"booking_id": booking_id, "room_no": booking["room_no"], "vip": booking["vip"]},
            )
        return result

    def checkout_booking(self, booking_id: int) -> dict[str, Any]:
        result = self.db.checkout_booking_atomic(booking_id)
        if result.get("ok") and self.state is not None:
            booking = result["booking"]
            self.state.publish_event(
                "pms",
                "booking_checked_out",
                {"booking_id": booking_id, "room_no": booking["room_no"]},
            )
        return result

    def dispatch_checkin_welcome(self, booking_id: int) -> dict[str, Any]:
        """Dispatch standard check-in welcome guidance + greeting for any booking (P5 priority)."""
        booking = self.db.get_booking(booking_id)
        if booking is None:
            return {"ok": False, "error": "BOOKING_NOT_FOUND"}
        if self.robot_service is None:
            return {"ok": False, "error": "ROBOT_SERVICE_UNAVAILABLE"}

        # P5 PMS check-in welcome yields politely to any higher-priority task (P0..P4).
        nav_res = self.robot_service.goto_poi("front_desk", lang="zh", priority=TaskPriority.PMS_VIP)
        if not nav_res.get("ok") and nav_res.get("error") == "TASK_BUSY":
            return {
                "ok": False,
                "error": "TASK_BUSY",
                "detail": nav_res.get("detail") or "机器人正在执行更高优先级任务，入住迎宾联动已礼貌推迟",
                "nav": nav_res,
                "tts": {"ok": False, "skipped": True, "reason": "TASK_BUSY"},
            }

        # Privacy rule: speak generic greeting without exposing full name or room number.
        greeting = "您好，欢迎莅临嘉兴南湖雷迪森酒店，前台已为您准备好办理入住。"
        tts_res: dict[str, Any]
        if self.state is not None and getattr(self.state, "proactive_muted", False):
            tts_res = {"ok": False, "skipped": True, "reason": "PROACTIVE_MUTED"}
        else:
            tts_res = self.robot_service.play_tts(greeting, lang="zh")

        if self.state is not None:
            self.state.publish_event(
                "pms",
                "checkin_welcome_dispatched",
                {"booking_id": booking_id, "nav_ok": bool(nav_res.get("ok")), "tts_ok": bool(tts_res.get("ok"))},
            )
        return {"ok": bool(nav_res.get("ok") or tts_res.get("ok")), "nav": nav_res, "tts": tts_res}

    def dispatch_vip_welcome(self, booking_id: int) -> dict[str, Any]:
        """Backward-compatible alias for `dispatch_checkin_welcome`."""
        return self.dispatch_checkin_welcome(booking_id)

    def consumables_forecast(self) -> list[dict[str, Any]]:
        """Project 3-day demand for all 13 consumables from current rooms and bookings."""
        rooms = self.db.list_rooms()
        rooms_by_no = {r["room_no"]: r for r in rooms}
        bookings = self.db.list_bookings(limit=500)
        inventory = self.db.list_inventory()

        occupied_types = [r["room_type"] for r in rooms if r["status"] == "occupied"]
        turnover_types = [r["room_type"] for r in rooms if r["status"] == "dirty"]
        for bk in bookings:
            if bk["status"] == "reserved":
                rm = rooms_by_no.get(bk["room_no"])
                if rm is not None:
                    turnover_types.append(rm["room_type"])

        # Day 1 includes turnovers + occupied stayovers; days 2 & 3 assume stayover replenishment.
        result: list[dict[str, Any]] = []
        for idx, inv in enumerate(inventory):
            item_key = inv["item"]
            if item_key in ITEMS_ORDER:
                q_idx = ITEMS_ORDER.index(item_key)
            else:
                q_idx = idx
            day1 = sum(QUOTAS.get(rt, QUOTAS["king"])[0][q_idx] for rt in turnover_types)
            day1 += sum(QUOTAS.get(rt, QUOTAS["king"])[1][q_idx] for rt in occupied_types)
            day2 = sum(QUOTAS.get(rt, QUOTAS["king"])[1][q_idx] for rt in (occupied_types + turnover_types))
            day3 = day2
            bias = max(0, int(inv.get("daily_bias") or 0))
            demand_3d = day1 + day2 + day3 + bias * 3
            stock = int(inv["stock"])
            safety = int(inv["safety"])
            needed = max(0, demand_3d + safety - stock)
            result.append(
                {
                    "item": item_key,
                    "label_zh": inv["label_zh"],
                    "unit": inv["unit"],
                    "stock": stock,
                    "safety": safety,
                    "day1_demand": day1,
                    "demand_3d": demand_3d,
                    "replenish_qty": needed,
                    "status": "shortage" if needed > 0 else "ok",
                }
            )
        return result

    def summary(self) -> dict[str, Any]:
        rooms = self.db.list_rooms()
        bookings = self.db.list_bookings(limit=500)
        forecast = self.consumables_forecast()
        occupied = sum(1 for r in rooms if r["status"] == "occupied")
        return {
            "mode": "embedded_sqlite",
            "total_rooms": len(rooms),
            "occupied_rooms": occupied,
            "occupancy_rate": round(occupied / len(rooms), 3) if rooms else 0.0,
            "total_bookings": len(bookings),
            "vip_bookings": sum(1 for b in bookings if b.get("vip")),
            "shortage_items": sum(1 for f in forecast if f["status"] == "shortage"),
        }

    def overview(self) -> dict[str, Any]:
        return {
            "rooms": self.list_rooms(),
            "bookings": self.list_bookings(),
            "forecast": self.consumables_forecast(),
            "stats": self.summary(),
        }
