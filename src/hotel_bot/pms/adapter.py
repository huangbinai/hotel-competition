"""Embedded native PMS adapter (30 rooms, bookings CRUD, VIP welcome, 13-item 3-day forecast)."""

from __future__ import annotations

from typing import Any, Protocol

from ..db import Database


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
        updated = self.db.update_room_status(room_no, status, guest_label)
        if updated and self.state is not None:
            self.state.publish_event("pms", "room_updated", {"room_no": room_no, "status": status})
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
        return self.db.create_booking(
            booking_ref=booking_ref,
            guest_label=guest_label,
            room_no=room_no,
            status=status,
            vip=vip,
            check_in=check_in,
            check_out=check_out,
        )

    def checkin_booking(self, booking_id: int) -> dict[str, Any]:
        booking = self.db.get_booking(booking_id)
        if booking is None:
            return {"ok": False, "error": "BOOKING_NOT_FOUND"}
        updated = self.db.update_booking_status(booking_id, "checked_in")
        room = self.db.update_room_status(booking["room_no"], "occupied", booking["guest_label"])
        if self.state is not None:
            self.state.publish_event(
                "pms",
                "booking_checked_in",
                {"booking_id": booking_id, "room_no": booking["room_no"], "vip": booking["vip"]},
            )
        return {"ok": True, "booking": updated, "room": room}

    def checkout_booking(self, booking_id: int) -> dict[str, Any]:
        booking = self.db.get_booking(booking_id)
        if booking is None:
            return {"ok": False, "error": "BOOKING_NOT_FOUND"}
        updated = self.db.update_booking_status(booking_id, "checked_out")
        room = self.db.update_room_status(booking["room_no"], "dirty", "")
        if self.state is not None:
            self.state.publish_event(
                "pms",
                "booking_checked_out",
                {"booking_id": booking_id, "room_no": booking["room_no"]},
            )
        return {"ok": True, "booking": updated, "room": room}

    def dispatch_vip_welcome(self, booking_id: int) -> dict[str, Any]:
        booking = self.db.get_booking(booking_id)
        if booking is None:
            return {"ok": False, "error": "BOOKING_NOT_FOUND"}
        if self.robot_service is None:
            return {"ok": False, "error": "ROBOT_SERVICE_UNAVAILABLE"}
        # Privacy rule: speak generic VIP greeting without exposing full name/room number.
        greeting = "尊贵的贵宾您好，欢迎莅临嘉兴南湖雷迪森酒店，前台已为您准备好办理入住。"
        nav_res = self.robot_service.goto_poi("front_desk", lang="zh")
        tts_res = self.robot_service.play_tts(greeting, lang="zh")
        if self.state is not None:
            self.state.publish_event(
                "pms",
                "vip_welcome_dispatched",
                {"booking_id": booking_id, "nav_ok": bool(nav_res.get("ok")), "tts_ok": bool(tts_res.get("ok"))},
            )
        return {"ok": bool(nav_res.get("ok") or tts_res.get("ok")), "nav": nav_res, "tts": tts_res}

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
