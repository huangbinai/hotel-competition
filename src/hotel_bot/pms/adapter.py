"""PMS contract, inventory ledger and the transactional embedded implementation."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import re
from typing import Any, Protocol, runtime_checkable

from ..db import CN_TZ, Database, now_iso
from ..guest_labels import sanitize_guest_label
from .forecast import forecast

VALID_ROOM_STATUSES = frozenset({"vacant_clean", "occupied", "dirty", "maintenance"})
VALID_BOOKING_STATUSES = frozenset({"reserved", "checked_in", "checked_out", "cancelled"})
REF_PATTERN = re.compile(r"[a-zA-Z0-9_-]{1,40}")


class PmsValidationError(ValueError):
    def __init__(self, code: str, message: str, *, http_status: int = 400) -> None:
        self.code = code
        self.message = message
        self.http_status = http_status
        super().__init__(f"{code}: {message}")


def conflict(code: str, message: str) -> PmsValidationError:
    return PmsValidationError(code, message, http_status=409)


def hotel_today() -> date:
    return datetime.now(CN_TZ).date()


def booking_dates(check_in: str | None, check_out: str | None, today: date) -> tuple[str, str]:
    # Older callers without dates create a one-night stay. Never guess a missing endpoint.
    if check_in is None and check_out is None:
        return today.isoformat(), (today + timedelta(days=1)).isoformat()
    try:
        start = date.fromisoformat(check_in or "")
        end = date.fromisoformat(check_out or "")
    except ValueError as exc:
        raise PmsValidationError("INVALID_STAY_DATES", "请填写有效的入住和离店日期") from exc
    if start.isoformat() != check_in or end.isoformat() != check_out or end <= start:
        raise PmsValidationError("INVALID_STAY_DATES", "日期格式为 YYYY-MM-DD，离店日须晚于入住日")
    return check_in, check_out


@runtime_checkable
class PmsAdapter(Protocol):
    mode: str
    label: str
    read_only: bool

    def refresh(self) -> None: ...
    def list_rooms(self) -> list[dict]: ...
    def update_room_status(self, room_no: str, status: str, guest_label: str = "") -> dict | None: ...
    def list_bookings(self, limit: int = 100) -> list[dict]: ...
    def create_booking(self, *, booking_ref: str, guest_label: str, room_no: str, status: str = "reserved",
                       check_in: str | None = None, check_out: str | None = None) -> dict: ...
    def checkin_booking(self, booking_id: int) -> dict: ...
    def checkout_booking(self, booking_id: int) -> dict: ...
    def cancel_booking(self, booking_id: int) -> dict: ...
    def consumables_forecast(self, today: date | None = None) -> list[dict]: ...
    def change_inventory(self, item: str, *, operation: str, revision: int, quantity: int | None = None,
                         safety: int | None = None, daily_bias: int | None = None) -> dict: ...
    def summary(self) -> dict: ...
    def overview(self, today: date | None = None) -> dict: ...
    def close(self) -> None: ...


class BasePmsAdapter:
    """Common read model. External PMS data is read-only, its inventory is managed locally."""

    read_only = True
    mode: str
    label: str
    synced_at: str | None = None
    sync_error: str | None = None

    def __init__(self, db: Database, *, state: Any = None, owns_db: bool = False) -> None:
        self.db = db
        self.state = state
        self._owns_db = owns_db

    def close(self) -> None:
        if self._owns_db:
            self.db.close()

    def _event(self, name: str, **payload: Any) -> None:
        if self.state is not None:
            self.state.publish_event("pms", name, {"source": self.mode, **payload})

    def refresh(self) -> None:
        self.db.ping()

    def _snapshot(self) -> tuple[list[dict], list[dict]]:
        raise NotImplementedError

    def list_rooms(self) -> list[dict]:
        return self._snapshot()[0]

    def list_bookings(self, limit: int = 100) -> list[dict]:
        return self._snapshot()[1][:max(1, min(limit, 500))]

    def _readonly(self, *_args: Any, **_kwargs: Any) -> Any:
        raise PmsValidationError("PMS_READ_ONLY", "此数据源仅供查看，房态及预订请在酒店系统中操作", http_status=403)

    update_room_status = create_booking = checkin_booking = checkout_booking = _readonly
    cancel_booking = _readonly

    def change_inventory(self, item: str, *, operation: str, revision: int, quantity: int | None = None,
                         safety: int | None = None, daily_bias: int | None = None) -> dict:
        def valid(value: Any, low: int) -> bool:
            return type(value) is int and low <= value <= 1_000_000

        with self.db.transaction(immediate=True) as conn:
            old = conn.execute("SELECT * FROM pms_inventory WHERE item=?", (item,)).fetchone()
            if not old:
                raise PmsValidationError("UNKNOWN_ITEM", "找不到该耗材", http_status=404)
            if type(revision) is not int or old["revision"] != revision:
                raise conflict("STALE_INVENTORY", "库存已变化，请刷新后核对数量")
            stock = old["stock"]
            if operation == "settings":
                if quantity is not None or not valid(safety, 0) or not valid(daily_bias, -1_000_000):
                    raise PmsValidationError("INVALID_SETTINGS", "请填写有效的安全库存和每日修正量")
            elif operation in {"receive", "issue", "count"}:
                if safety is not None or daily_bias is not None or not valid(quantity, 0 if operation == "count" else 1):
                    raise PmsValidationError("INVALID_QUANTITY", "请填写有效的整数数量，入库和领用须大于零")
                assert quantity is not None
                stock = quantity if operation == "count" else stock + (quantity if operation == "receive" else -quantity)
                if stock < 0:
                    raise conflict("INSUFFICIENT_STOCK", "领用数量超过可用库存")
                safety, daily_bias = old["safety"], old["daily_bias"]
            else:
                raise PmsValidationError("INVALID_OPERATION", "无效的库存操作")
            conn.execute("UPDATE pms_inventory SET stock=?, safety=?, daily_bias=?, revision=revision+1 WHERE item=?",
                         (stock, safety, daily_bias, item))
            conn.execute("INSERT INTO pms_inventory_moves (ts,item,operation,stock_before,stock_after,safety_before,"
                         "safety_after,bias_before,bias_after) VALUES (?,?,?,?,?,?,?,?,?)",
                         (now_iso(), item, operation, old["stock"], stock, old["safety"], safety, old["daily_bias"], daily_bias))
            updated = dict(conn.execute("SELECT * FROM pms_inventory WHERE item=?", (item,)).fetchone())
        self._event("inventory_updated", item=item, operation=operation, stock=stock)
        return updated

    def consumables_forecast(self, today: date | None = None) -> list[dict]:
        with self.db.transaction():
            return forecast(*self._snapshot(), self.db.list_inventory(), today or hotel_today())[0]

    def summary(self) -> dict:
        return self.overview()["stats"]

    def overview(self, today: date | None = None) -> dict:
        today = today or hotel_today()
        with self.db.transaction():
            rooms, bookings = self._snapshot()
            rows, plan = forecast(rooms, bookings, self.db.list_inventory(), today)
            moves = self.db.inventory_moves()
            total = len(bookings) if self.read_only else self.db.count_bookings()
        occupied = sum(r["status"] == "occupied" for r in rooms)
        active: dict[str, list[int]] = {}
        for bk in bookings:
            if bk["status"] == "checked_in":
                active.setdefault(bk["room_no"], []).append(bk["id"])
        for r in rooms:
            ids = active.get(r["room_no"], [])
            r["active_booking_ids"] = ids
            r["needs_review"] = len(ids) != int(r["status"] == "occupied")
        return {
            "rooms": rooms, "bookings": bookings, "forecast": rows, "inventory_moves": moves,
            "plan": plan, "business_date": today.isoformat(),
            "stats": {"mode": self.mode, "label": self.label, "read_only": self.read_only,
                      "synced_at": self.synced_at, "sync_error": self.sync_error,
                      "total_rooms": len(rooms), "occupied_rooms": occupied,
                      "occupancy_rate": round(occupied / len(rooms), 3) if rooms else 0.0,
                      "total_bookings": total,
                      "shortage_items": sum(f["replenish_qty"] > 0 for f in rows)},
        }


class EmbeddedPmsAdapter(BasePmsAdapter):
    mode = "embedded_sqlite"
    label = "本地样本"
    read_only = False

    def _snapshot(self) -> tuple[list[dict], list[dict]]:
        return self.db.pms_snapshot()

    def update_room_status(self, room_no: str, status: str, guest_label: str = "") -> dict | None:
        room_no, status = room_no.strip(), status.strip()
        if status not in VALID_ROOM_STATUSES:
            raise PmsValidationError("INVALID_ROOM_STATUS", "未知房态")
        with self.db.transaction(immediate=True) as conn:
            room = self.db.get_room(room_no)
            if not room:
                return None
            if status == "occupied":
                raise conflict("CHECKIN_REQUIRED", "请通过预订办理入住")
            active = conn.execute("SELECT status FROM pms_bookings WHERE room_no=? AND status IN ('checked_in','reserved')",
                                  (room_no,)).fetchall()
            if any(b["status"] == "checked_in" for b in active):
                raise conflict("ROOM_IN_USE", "房间关联在住订单，请先办理退房")
            if active and status == "maintenance":
                raise conflict("ROOM_RESERVED", "房间已有预订，转维修前请先处理预订")
            if room["status"] == "occupied" and status != "dirty":
                raise conflict("ROOM_REVIEW_REQUIRED", "在住房未关联订单，请核对后先转待洁")
            updated = self.db.update_room_status(room_no, status, "")
        self._event("room_updated", room_no=room_no, status=status)
        return updated

    def create_booking(self, *, booking_ref: str, guest_label: str, room_no: str, status: str = "reserved",
                       check_in: str | None = None, check_out: str | None = None) -> dict:
        ref, room_no, status = booking_ref.strip(), room_no.strip(), status.strip() or "reserved"
        if not REF_PATTERN.fullmatch(ref) or re.search(r"\d{11}", ref):
            raise PmsValidationError("INVALID_BOOKING_REF", "单号限字母、数字、短横线或下划线，请勿填写个人信息")
        if not guest_label.strip():
            raise PmsValidationError("INVALID_GUEST_LABEL", "请填写脱敏称呼")
        if status not in {"reserved", "checked_in"}:
            raise PmsValidationError("INVALID_BOOKING_STATUS", "仅可新建预订或直接办理入住")
        today = hotel_today()
        start, end = booking_dates(check_in, check_out, today)
        if start < today.isoformat() or (status == "checked_in" and start != today.isoformat()):
            raise PmsValidationError("INVALID_STAY_DATES", "新预订不得早于今天，直接入住须选今天")
        with self.db.transaction(immediate=True) as conn:
            room = self.db.get_room(room_no)
            if not room:
                raise PmsValidationError("ROOM_NOT_FOUND", "房间号不存在")
            if self.db.get_booking_by_ref(ref):
                raise conflict("DUPLICATE_BOOKING_REF", "该预订号已存在")
            if room["status"] == "maintenance":
                raise conflict("ROOM_MAINTENANCE", "维修房暂不可预订或入住")
            if status == "checked_in" and room["status"] != "vacant_clean":
                raise conflict("ROOM_ALREADY_OCCUPIED" if room["status"] == "occupied" else "ROOM_NOT_READY",
                               "仅空净房可直接入住")
            # Intervals are [arrival, departure). Undated legacy stays block until resolved.
            overlap = conn.execute(
                "SELECT 1 FROM pms_bookings WHERE room_no=? AND status IN ('reserved','checked_in') AND "
                "(check_in IS NULL OR check_out IS NULL OR (check_in < ? AND check_out > ?)) LIMIT 1",
                (room_no, end, start),
            ).fetchone()
            if overlap or (room["status"] == "occupied" and not conn.execute(
                "SELECT 1 FROM pms_bookings WHERE room_no=? AND status='checked_in'", (room_no,),
            ).fetchone()):
                raise conflict("ROOM_DATE_CONFLICT", "该房间在所选日期已有订单或房态待核对，请更换房间或日期")
            created = self.db.create_booking(booking_ref=ref, guest_label=sanitize_guest_label(guest_label),
                                             room_no=room_no, status="reserved", check_in=start, check_out=end)
            if status == "checked_in":
                result = self.db.checkin_booking_atomic(created["id"])
                if not result["ok"]:
                    raise conflict(result["error"], result.get("detail", "入住失败"))
                created = result["booking"]
        self._event("booking_checked_in" if status == "checked_in" else "booking_created",
                    booking_id=created["id"], room_no=room_no)
        return created

    def checkin_booking(self, booking_id: int) -> dict:
        with self.db.transaction(immediate=True):
            b = self.db.get_booking(booking_id)
            today = hotel_today().isoformat()
            if b and b["status"] == "reserved" and not (b["check_in"] or today) <= today < (b["check_out"] or "9999-12-31"):
                return {"ok": False, "error": "OUTSIDE_STAY", "detail": "当前日期不在预订入住期间"}
            result = self.db.checkin_booking_atomic(booking_id)
        if result["ok"]:
            self._event("booking_checked_in", booking_id=booking_id, room_no=result["booking"]["room_no"])
        return result

    def checkout_booking(self, booking_id: int) -> dict:
        with self.db.transaction(immediate=True):
            result = self.db.checkout_booking_atomic(booking_id)
        if result["ok"]:
            self._event("booking_checked_out", booking_id=booking_id, room_no=result["booking"]["room_no"],
                        status=result["room"]["status"])
        return result

    def cancel_booking(self, booking_id: int) -> dict:
        with self.db.transaction(immediate=True):
            b = self.db.get_booking(booking_id)
            if not b:
                return {"ok": False, "error": "BOOKING_NOT_FOUND", "detail": "预订不存在"}
            if b["status"] != "reserved":
                return {"ok": False, "error": "INVALID_BOOKING_STATE", "detail": "仅待入住的预订可取消"}
            updated = self.db.update_booking_status(booking_id, "cancelled")
        self._event("booking_cancelled", booking_id=booking_id, room_no=b["room_no"])
        return {"ok": True, "booking": updated}
