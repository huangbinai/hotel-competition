"""PMS contract, inventory ledger and the transactional embedded implementation."""

from __future__ import annotations

from datetime import date, datetime, timedelta
import logging
import re
from typing import Any, Protocol, runtime_checkable

from ..db import CN_TZ, Database, now_iso
from ..dialogue.privacy import private_text
from ..guest_labels import sanitize_guest_label, sanitize_optional_guest_label
from .bom import MAX_GUEST_COUNT, arrival_guests, describe_bom_catalog, valid_guest_count
from .catalog import COLUMNS, ORIGINS, apply_import, describe_items, preview_import, record_move
from .errors import PmsValidationError, conflict
from .forecast import forecast_with_scenarios
from .supply import inventory_for_day, list_purchases, purchase_view, record_usage, seal_usage
from .validation import save_tomorrow
from .tasks import (
    VALID_DEPARTMENTS,
    VALID_PRIORITIES,
    VALID_TASK_TYPES,
    apply_checkout_deduction,  # kept for legacy imports
    enrich_rooms_operational_status,
    normalize_ops_rules,
    reconcile_tasks,
    settle_pending_issues,
    sync_cleaning_cycles,
)

logger = logging.getLogger(__name__)
VALID_ROOM_STATUSES = frozenset({"vacant_clean", "occupied", "dirty", "maintenance"})
VALID_BOOKING_STATUSES = frozenset({"reserved", "checked_in", "checked_out", "cancelled"})
REF_PATTERN = re.compile(r"[a-zA-Z0-9_-]{1,40}")


def hotel_today() -> date:
    return datetime.now(CN_TZ).date()


def validate_eta(eta: str | None, today: date) -> str:
    try:
        parsed = date.fromisoformat(eta or "")
    except (TypeError, ValueError) as exc:
        raise PmsValidationError("INVALID_ETA", "请填写有效的预计到货日") from exc
    if parsed.isoformat() != eta or parsed < today:
        raise PmsValidationError("INVALID_ETA", "预计到货日不能早于当前营业日")
    return eta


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
                       check_in: str | None = None, check_out: str | None = None,
                       guest_count: int | None = None) -> dict: ...
    def checkin_booking(self, booking_id: int) -> dict: ...
    def checkout_booking(self, booking_id: int) -> dict: ...
    def cancel_booking(self, booking_id: int) -> dict: ...
    def consumables_forecast(self, today: date | None = None, *, horizon_days: int | None = None) -> list[dict]: ...
    def change_inventory(self, item: str, *, operation: str, revision: int, quantity: int | None = None,
                         safety: int | None = None, daily_bias: int | None = None,
                         par_level: int | None = None, reorder_point: int | None = None,
                         ewma_enabled: bool | None = None, reset_ewma: bool = False,
                         unlinked_receipt: bool = False) -> dict: ...
    def summary(self) -> dict: ...
    def overview(self, today: date | None = None, *, horizon_days: int | None = None) -> dict: ...
    def close(self) -> None: ...


@runtime_checkable
class CatalogAdapter(Protocol):
    def import_catalog(self, content: str, *, token: str | None = None, create_only: bool = False) -> dict: ...
    def set_item_active(self, item: str, *, active: bool, revision: int) -> dict: ...
    def delete_item(self, item: str, *, revision: int) -> dict: ...


@runtime_checkable
class PurchaseAdapter(Protocol):
    def create_purchase(self, item: str, *, quantity: int, eta: str, revision: int) -> dict: ...
    def update_purchase(self, purchase_id: int, *, operation: str, revision: int,
                        quantity: int | None = None, eta: str | None = None) -> dict: ...


@runtime_checkable
class StaffTaskAdapter(Protocol):
    """Optional capability for plugins that provide employee work orders."""

    def list_tasks(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_type: str | None = None,
        task_type: str | None = None,
        origin: str | None = None,
        q: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict]: ...
    def start_task(self, task_id: int) -> dict: ...
    def complete_task(self, task_id: int, *, complete_cleaning: bool = False) -> dict: ...
    def reconcile_tasks(self, today: date | None = None, *, now: datetime | None = None) -> list[dict]: ...


def publish_pms_event(state: Any, name: str, payload: dict[str, Any]) -> None:
    """A notification failure after commit must not invite a duplicate business operation."""
    if state is not None:
        try:
            state.publish_event("pms", name, payload)
        except Exception:
            logger.exception("Could not publish committed PMS event %s", name)


class BasePmsAdapter:
    """Common read model. External PMS data is read-only, its inventory is managed locally."""

    read_only = True
    mode: str
    label: str
    synced_at: str | None = None
    sync_error: str | None = None

    def __init__(
        self,
        db: Database,
        *,
        state: Any = None,
        owns_db: bool = False,
        checkout_cutoff_hour: int = 14,
        default_horizon_days: int = 3,
    ) -> None:
        self.db = db
        self.state = state
        self._owns_db = owns_db
        self.checkout_cutoff_hour = checkout_cutoff_hour
        self.default_horizon_days = default_horizon_days

    def close(self) -> None:
        if self._owns_db:
            self.db.close()

    def _event(self, name: str, **payload: Any) -> None:
        publish_pms_event(self.state, name, {"source": self.mode, **payload})

    def _validate_horizon(self, horizon_days: int | None) -> int:
        horizon = self.default_horizon_days if horizon_days is None else horizon_days
        if type(horizon) is not int or not (1 <= horizon <= 14):
            raise PmsValidationError("INVALID_HORIZON", "预测天数须为 1 到 14 的整数")
        return horizon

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

    def import_catalog(self, content: str, *, token: str | None = None, create_only: bool = False) -> dict:
        with self.db.transaction(immediate=token is not None) as conn:
            plan = preview_import(content, self.db.list_inventory(), create_only=create_only)
            if token is None:
                return plan
            count = apply_import(conn, plan, token)
            if count:
                self.reconcile_tasks(hotel_today())
        if count:
            self._event("inventory_updated", operation="catalog_import", count=count)
        return {"applied": count}

    def set_item_active(self, item: str, *, active: bool, revision: int) -> dict:
        today = hotel_today()
        with self.db.transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM pms_inventory WHERE item=?", (item,)).fetchone()
            if not row:
                raise PmsValidationError("UNKNOWN_ITEM", "找不到该耗材", http_status=404)
            if type(active) is not bool or type(revision) is not int or row["revision"] != revision:
                raise conflict("STALE_INVENTORY", "耗材已变化，请刷新后核对")
            if bool(row["active"]) == active:
                return {"active": active}
            if not active:
                if conn.execute("SELECT 1 FROM pms_purchases WHERE source_mode=? AND item=? AND status='open'",
                                (self.mode, item)).fetchone():
                    raise conflict("OPEN_PURCHASE", "请先处理该耗材的在途采购")
                if self.db.checkout_allocations(self.mode, today.isoformat())[1].get(item):
                    raise conflict("PENDING_ISSUE", "请先完成该耗材的翻房补发")
            conn.execute("UPDATE pms_inventory SET active=?,revision=revision+1 WHERE item=?", (active, item))
            operation = "catalog_restore" if active else "catalog_disable"
            record_move(conn, operation, dict(row), dict(row))
            self.reconcile_tasks(today)
        self._event("inventory_updated", operation=operation, item=item)
        return {"active": active}

    def delete_item(self, item: str, *, revision: int) -> dict:
        if item in ORIGINS:
            raise conflict("BUILTIN_ITEM", "内置耗材不支持永久删除，请使用停用功能")
        today = hotel_today()
        with self.db.transaction(immediate=True) as conn:
            row = conn.execute("SELECT * FROM pms_inventory WHERE item=?", (item,)).fetchone()
            if not row:
                raise PmsValidationError("UNKNOWN_ITEM", "找不到该耗材", http_status=404)
            if type(revision) is not int or row["revision"] != revision:
                raise conflict("STALE_INVENTORY", "耗材已变化，请刷新后核对")
            if conn.execute(
                "SELECT 1 FROM pms_purchases WHERE item=? AND status='open'",
                (item,),
            ).fetchone():
                raise conflict("OPEN_PURCHASE", "请先处理该耗材的在途采购")
            conn.execute("DELETE FROM pms_daily_usage WHERE item=?", (item,))
            conn.execute("DELETE FROM pms_forecast_history WHERE item=?", (item,))
            conn.execute("DELETE FROM pms_purchases WHERE item=? AND status<>'open'", (item,))
            conn.execute("DELETE FROM pms_inventory_moves WHERE item=?", (item,))
            conn.execute("DELETE FROM pms_inventory WHERE item=?", (item,))
            self.reconcile_tasks(today)
        self._event("inventory_updated", operation="catalog_delete", item=item)
        return {"deleted": item}

    def change_inventory(
        self,
        item: str,
        *,
        operation: str,
        revision: int,
        quantity: int | None = None,
        safety: int | None = None,
        daily_bias: int | None = None,
        par_level: int | None = None,
        reorder_point: int | None = None,
        ewma_enabled: bool | None = None,
        reset_ewma: bool = False,
        unlinked_receipt: bool = False,
    ) -> dict:
        def valid(value: Any, low: int) -> bool:
            return type(value) is int and low <= value <= 1_000_000

        today = hotel_today()
        with self.db.transaction(immediate=True) as conn:
            old = conn.execute("SELECT * FROM pms_inventory WHERE item=? AND active=1", (item,)).fetchone()
            if not old:
                raise PmsValidationError("UNKNOWN_ITEM", "找不到该耗材", http_status=404)
            if type(revision) is not int or old["revision"] != revision:
                raise conflict("STALE_INVENTORY", "库存已变化，请刷新后核对数量")
            stock = old["stock"]
            new_par = old["par_level"]
            new_reorder = old["reorder_point"]
            if ((ewma_enabled is not None and type(ewma_enabled) is not bool) or type(reset_ewma) is not bool
                    or (operation != "settings" and (ewma_enabled is not None or reset_ewma))):
                raise PmsValidationError("INVALID_SETTINGS", "仅可在参数设置中调整自适应校准")
            if type(unlinked_receipt) is not bool or (unlinked_receipt and operation != "receive"):
                raise PmsValidationError("INVALID_OPERATION", "仅入库时可登记采购单以外的到货")

            if operation == "settings":
                if quantity is not None or not valid(safety, 0) or not valid(daily_bias, -1_000_000):
                    raise PmsValidationError("INVALID_SETTINGS", "请填写有效的安全库存和每日修正量")
                if par_level is not None:
                    if not valid(par_level, 0):
                        raise PmsValidationError("INVALID_SETTINGS", "请填写有效的基准库存")
                    new_par = par_level
                if reorder_point is not None:
                    if not valid(reorder_point, 0):
                        raise PmsValidationError("INVALID_SETTINGS", "请填写有效的补货触发点")
                    new_reorder = reorder_point
                if new_par > 0 and new_reorder > new_par:
                    raise PmsValidationError("INVALID_SETTINGS", "补货触发点不得大于基准库存")
                if reset_ewma:
                    conn.execute("UPDATE pms_inventory SET ewma_factor=1, ewma_samples=0, ewma_last_day=NULL "
                                 "WHERE item=?", (item,))
                    # Retain today's fulfillment, but don't train on a partial day after a reset.
                    conn.execute("UPDATE pms_daily_usage SET excluded=1 WHERE source_mode=? AND item=? AND sealed=0",
                                 (self.mode, item))
            elif operation in {"receive", "issue", "count"}:
                if (
                    safety is not None
                    or daily_bias is not None
                    or par_level is not None
                    or reorder_point is not None
                    or not valid(quantity, 0 if operation == "count" else 1)
                ):
                    raise PmsValidationError("INVALID_QUANTITY", "请填写有效的整数数量，入库和领用须大于零")
                assert quantity is not None
                if operation == "receive" and not unlinked_receipt and conn.execute(
                    "SELECT 1 FROM pms_purchases WHERE source_mode=? AND item=? AND status='open'",
                    (self.mode, item),
                ).fetchone():
                    raise conflict("PURCHASE_REQUIRED", "该耗材有在途采购，请按采购单收货或明确登记单外到货")
                stock = quantity if operation == "count" else stock + (quantity if operation == "receive" else -quantity)
                if stock < 0:
                    raise conflict("INSUFFICIENT_STOCK", "领用数量超过可用库存")
                safety, daily_bias = old["safety"], old["daily_bias"]
            else:
                raise PmsValidationError("INVALID_OPERATION", "无效的库存操作")

            conn.execute(
                "UPDATE pms_inventory SET stock=?, safety=?, daily_bias=?, par_level=?, reorder_point=?, "
                "ewma_enabled=coalesce(?, ewma_enabled), revision=revision+1 WHERE item=?",
                (stock, safety, daily_bias, new_par, new_reorder, ewma_enabled, item),
            )
            conn.execute(
                "INSERT INTO pms_inventory_moves (ts,item,operation,stock_before,stock_after,safety_before,"
                "safety_after,bias_before,bias_after) VALUES (?,?,?,?,?,?,?,?,?)",
                (now_iso(), item, operation, old["stock"], stock, old["safety"], safety, old["daily_bias"], daily_bias),
            )
            if operation == "issue" and quantity:
                independent = settle_pending_issues(self.db, self.mode, item, quantity)
                if independent:
                    plan = next(r for r in self.consumables_forecast(today, horizon_days=1) if r["item"] == item)
                    record_usage(conn, self.mode, today.isoformat(), item, plan["manual_base"][0],
                                 independent, stockout=stock == 0)
            self.reconcile_tasks(today)
            updated = dict(conn.execute("SELECT * FROM pms_inventory WHERE item=?", (item,)).fetchone())
        self._event("inventory_updated", item=item, operation=operation, stock=stock)
        return updated

    def create_purchase(self, item: str, *, quantity: int, eta: str, revision: int) -> dict:
        today = hotel_today()
        eta = validate_eta(eta, today)
        if type(quantity) is not int or not 1 <= quantity <= 1_000_000:
            raise PmsValidationError("INVALID_QUANTITY", "采购量须为 1 到 1000000 的整数")
        with self.db.transaction(immediate=True) as conn:
            old = conn.execute("SELECT revision FROM pms_inventory WHERE item=? AND active=1", (item,)).fetchone()
            if old is None:
                raise PmsValidationError("UNKNOWN_ITEM", "找不到该耗材", http_status=404)
            if type(revision) is not int or revision != old["revision"]:
                raise conflict("STALE_INVENTORY", "库存或在途量已变化，请刷新后核对")
            ts = now_iso()
            cur = conn.execute(
                "INSERT INTO pms_purchases(source_mode,item,quantity,eta,status,created_at,updated_at) "
                "VALUES (?,?,?,?,'open',?,?)", (self.mode, item, quantity, eta, ts, ts),
            )
            conn.execute("UPDATE pms_inventory SET revision=revision+1 WHERE item=?", (item,))
            self.reconcile_tasks(today)
            order = purchase_view(conn.execute("SELECT * FROM pms_purchases WHERE id=?", (cur.lastrowid,)).fetchone(),
                                  today.isoformat())
        self._event("purchase_created", item=item, purchase_id=order["id"])
        return order

    def update_purchase(self, purchase_id: int, *, operation: str, revision: int,
                        quantity: int | None = None, eta: str | None = None) -> dict:
        today = hotel_today()
        with self.db.transaction(immediate=True) as conn:
            old = conn.execute("SELECT * FROM pms_purchases WHERE source_mode=? AND id=?",
                               (self.mode, purchase_id)).fetchone()
            if old is None:
                raise PmsValidationError("PURCHASE_NOT_FOUND", "找不到该采购单", http_status=404)
            if old["status"] != "open" or type(revision) is not int or old["revision"] != revision:
                raise conflict("STALE_PURCHASE", "采购单已变更或已结束，请刷新后核对")
            item, received, status, new_eta = old["item"], old["received"], old["status"], old["eta"]
            ts = now_iso()
            delivered = 0
            if operation == "receive" and eta is None:
                if type(quantity) is not int or not 1 <= quantity <= old["quantity"] - received:
                    raise PmsValidationError("INVALID_QUANTITY", "收货量须为正整数且不能超过待收数量")
                received += quantity
                delivered = quantity
                if received == old["quantity"]:
                    status = "received"
                conn.execute(
                    "INSERT INTO pms_inventory_moves(ts,item,operation,stock_before,stock_after,safety_before,"
                    "safety_after,bias_before,bias_after,purchase_id) "
                    "SELECT ?,item,'receive',stock,stock+?,safety,safety,daily_bias,daily_bias,? "
                    "FROM pms_inventory WHERE item=?", (ts, delivered, purchase_id, item),
                )
            elif operation == "reschedule" and quantity is None:
                new_eta = validate_eta(eta, today)
            elif operation == "cancel" and quantity is None and eta is None:
                status = "cancelled"
            else:
                raise PmsValidationError("INVALID_OPERATION", "请分别提交采购改期、收货或取消剩余数量")
            conn.execute("UPDATE pms_purchases SET received=?, status=?, eta=?, revision=revision+1, updated_at=? "
                         "WHERE id=?", (received, status, new_eta, ts, purchase_id))
            conn.execute("UPDATE pms_inventory SET stock=stock+?, revision=revision+1 WHERE item=?", (delivered, item))
            self.reconcile_tasks(today)
            order = purchase_view(conn.execute("SELECT * FROM pms_purchases WHERE id=?", (purchase_id,)).fetchone(),
                                  today.isoformat())
        self._event("purchase_updated", item=item, purchase_id=purchase_id, operation=operation)
        return order

    def _forecast(self, rooms: list[dict], bookings: list[dict], today: date, horizon: int,
                  purchases: list[dict] | None = None) -> tuple[list[dict], list[dict], list[dict]]:
        covered, pending = self.db.checkout_allocations(self.mode, today.isoformat())
        return forecast_with_scenarios(
            rooms, bookings, inventory_for_day(self.db, self.mode, today), today, horizon_days=horizon,
            allocated_kits=covered, pending_issues=pending,
            purchases=list_purchases(self.db, self.mode, today) if purchases is None else purchases,
        )

    def consumables_forecast(self, today: date | None = None, *, horizon_days: int | None = None) -> list[dict]:
        effective_today = today or hotel_today()
        with self.db.transaction():
            return self._forecast(*self._snapshot(), effective_today, self._validate_horizon(horizon_days))[0]

    def get_ops_rules(self) -> dict[str, Any]:
        saved = self.db.get_pms_ops_rules(self.mode)
        return normalize_ops_rules(saved, default_cutoff_hour=self.checkout_cutoff_hour)

    def update_ops_rules(self, raw: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(raw, dict):
            raise PmsValidationError("INVALID_RULES", "规则配置格式无效")
        rules = normalize_ops_rules(raw, default_cutoff_hour=self.checkout_cutoff_hour)
        with self.db.transaction(immediate=True):
            self.db.save_pms_ops_rules(self.mode, rules)
            self.reconcile_tasks()
        self._event("ops_rules_updated", checkout_cutoff_hour=rules["checkout_cutoff_hour"])
        return rules

    def create_manual_task(
        self,
        *,
        title: str,
        detail: str = "",
        room_no: str = "",
        priority: str = "normal",
        assignee_type: str = "housekeeping",
        task_type: str = "custom",
        is_exception: bool = False,
    ) -> dict[str, Any]:
        clean_title = str(title or "").strip()
        if not 1 <= len(clean_title) <= 80:
            raise PmsValidationError("INVALID_TITLE", "任务标题需在 1 到 80 字之间")
        clean_detail = str(detail or "").strip()[:300]
        if private_text(clean_title) != clean_title or private_text(clean_detail) != clean_detail:
            raise PmsValidationError("PRIVACY_BLOCKED", "任务内容疑似包含手机号、证件号或个人隐私信息，请改为通用称谓")
        if priority not in VALID_PRIORITIES:
            raise PmsValidationError("INVALID_PRIORITY", "优先级无效")
        if assignee_type not in VALID_DEPARTMENTS:
            raise PmsValidationError("INVALID_DEPARTMENT", "负责部门无效")
        if task_type not in VALID_TASK_TYPES:
            raise PmsValidationError("INVALID_TASK_TYPE", "任务类型无效")
        clean_room = str(room_no or "").strip()
        if clean_room:
            rooms, _ = self._snapshot()
            if not any(r["room_no"] == clean_room for r in rooms):
                raise PmsValidationError("UNKNOWN_ROOM", f"找不到房号 {clean_room}")
        task = self.db.create_manual_pms_task(
            self.mode,
            title=clean_title,
            detail=clean_detail,
            room_no=clean_room,
            priority=priority,
            assignee_type=assignee_type,
            task_type=task_type,
            is_exception=bool(is_exception),
        )
        self._event("task_created", task_id=task["id"], task_type=task["task_type"], room_no=clean_room, origin="manual")
        return task

    def batch_update_tasks(
        self,
        task_ids: list[int],
        action: str,
        *,
        complete_cleaning: bool = False,
    ) -> dict[str, Any]:
        if action not in ("start", "complete"):
            raise PmsValidationError("INVALID_ACTION", "批量操作仅支持 start 或 complete")
        updated_ids: list[int] = []
        skipped: list[dict[str, Any]] = []
        seen: set[int] = set()
        for raw_id in task_ids[:100]:
            if type(raw_id) is not int or raw_id <= 0 or raw_id in seen:
                continue
            seen.add(raw_id)
            try:
                if action == "start":
                    self.start_task(raw_id)
                else:
                    self.complete_task(raw_id, complete_cleaning=complete_cleaning)
                updated_ids.append(raw_id)
            except PmsValidationError as exc:
                skipped.append({"id": raw_id, "error": exc.code, "detail": str(exc)})
        return {"ok": True, "action": action, "updated_ids": updated_ids, "skipped": skipped}

    def list_tasks(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_type: str | None = None,
        task_type: str | None = None,
        origin: str | None = None,
        q: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        return self.db.list_pms_tasks(
            self.mode,
            status=status,
            priority=priority,
            assignee_type=assignee_type,
            task_type=task_type,
            origin=origin,
            q=q,
            limit=limit,
            offset=offset,
        )

    def count_tasks(
        self,
        *,
        status: str | None = None,
        priority: str | None = None,
        assignee_type: str | None = None,
        task_type: str | None = None,
        origin: str | None = None,
        q: str | None = None,
    ) -> int:
        return self.db.count_pms_tasks(
            self.mode,
            status=status,
            priority=priority,
            assignee_type=assignee_type,
            task_type=task_type,
            origin=origin,
            q=q,
        )

    def start_task(self, task_id: int) -> dict[str, Any]:
        with self.db.transaction(immediate=True) as conn:
            task = self.db.get_pms_task(self.mode, task_id)
            if task is None:
                raise PmsValidationError("TASK_NOT_FOUND", "找不到该员工工单", http_status=404)
            if task["status"] == "in_progress":
                return task
            if task["status"] not in ("pending", "dispatched"):
                raise conflict("TASK_CLOSED", "该工单已结束，请刷新核对")
            conn.execute("UPDATE pms_tasks SET status='in_progress', updated_at=? WHERE id=?", (now_iso(), task_id))
            started = self.db.get_pms_task(self.mode, task_id)
            assert started is not None
        self._event("task_started", task_id=task_id, task_type=started["task_type"], room_no=started["room_no"])
        return started

    def complete_task(self, task_id: int, *, complete_cleaning: bool = False) -> dict[str, Any]:
        if complete_cleaning and self.read_only:
            raise PmsValidationError("PMS_READ_ONLY", "请在酒店系统中置为空净", http_status=403)
        with self.db.transaction(immediate=True) as conn:
            task = self.db.get_pms_task(self.mode, task_id)
            if task is None:
                raise PmsValidationError("TASK_NOT_FOUND", "找不到该运维任务", http_status=404)
            if task["status"] == "completed":
                return task  # A retry, including one from a previous dirty cycle, has no side effects.
            if task["status"] == "cancelled":
                raise conflict("TASK_CANCELLED", "该任务已取消，无法完成")
            if task["task_type"] == "checkin_help" and task["status"] != "in_progress":
                raise conflict("CHECKIN_ACCEPT_REQUIRED", "请先接手入住求助，现场处理后再结单")
            if task["task_type"] == "consumables_replenish" and task.get("origin", "auto") == "auto":
                raise conflict("INVENTORY_REQUIRED", "请先登记到货或盘点，补货需求解除后自动完成工单")
            if complete_cleaning:
                if task["task_type"] not in ("turnover_clean", "rush_turnover"):
                    raise conflict("NOT_CLEANING_TASK", "该工单不能修改房态")
                # Verify the ticket is still part of this stay/cleaning cycle before releasing the room.
                self.reconcile_tasks()
                auto_clause = "AND active_key IS NOT NULL " if task.get("origin", "auto") == "auto" else ""
                if not conn.execute(
                    f"SELECT 1 FROM pms_tasks WHERE id=? AND source_mode=? {auto_clause}"
                    "AND status IN ('pending','dispatched','in_progress')", (task_id, self.mode),
                ).fetchone():
                    raise conflict("STALE_TASK", "当前清洁批次已变更，请刷新并核对工单")
                room = self.db.get_room(task["room_no"])
                if not room or room["status"] != "dirty" or conn.execute(
                    "SELECT 1 FROM pms_bookings WHERE room_no=? AND status='checked_in'", (task["room_no"],)
                ).fetchone():
                    raise conflict("ROOM_NOT_DIRTY", "房态已变化，不能通过此工单置净")
                self.db.update_room_status(task["room_no"], "vacant_clean")
            ts = now_iso()
            conn.execute("UPDATE pms_tasks SET status='completed', updated_at=?, completed_at=? WHERE id=?",
                         (ts, ts, task_id))
            self.reconcile_tasks()
            completed = self.db.get_pms_task(self.mode, task_id)
            assert completed is not None
        self._event("task_completed", task_id=task_id, task_type=completed["task_type"], room_no=completed["room_no"])
        return completed

    def reconcile_tasks(self, today: date | None = None, *, now: datetime | None = None) -> list[dict[str, Any]]:
        effective_today = today or (now.astimezone(CN_TZ).date() if now else hotel_today())
        with self.db.transaction(immediate=True):
            return self._reconcile_snapshot(*self._snapshot(), effective_today, now=now)

    def _reconcile_snapshot(self, rooms: list[dict], bookings: list[dict], today: date,
                            *, now: datetime | None = None) -> list[dict]:
        sync_cleaning_cycles(self.db, self.mode, rooms, today.isoformat())
        seal_usage(self.db, self.mode, today)
        rows, _, _ = self._forecast(rooms, bookings, today, self.default_horizon_days)
        future = rows if self.default_horizon_days >= 2 else self._forecast(rooms, bookings, today, 2)[0]
        with self.db.transaction() as conn:
            save_tomorrow(conn, self.mode, today, future)
        rules = self.get_ops_rules()
        return reconcile_tasks(self.db, self.mode, rooms, bookings, rows, today, now_cn=now,
                               cutoff_hour=self.checkout_cutoff_hour, rules=rules)

    def summary(self) -> dict:
        return self.overview()["stats"]

    def overview(
        self,
        today: date | None = None,
        *,
        horizon_days: int | None = None,
        now: datetime | None = None,
    ) -> dict:
        effective_today = today or hotel_today()
        horizon = self._validate_horizon(horizon_days)
        with self.db.transaction():
            rooms, bookings = self._snapshot()
            purchases = list_purchases(self.db, self.mode, effective_today, history=True)
            rows, plan, scenario_plan = self._forecast(rooms, bookings, effective_today, horizon, purchases)
            moves = self.db.inventory_moves()
            catalog = describe_items(self.db.list_inventory())
            total = len(bookings) if self.read_only else self.db.count_bookings()
            tasks = self.db.list_pms_tasks(self.mode, limit=50)
            task_count, open_tasks_count, open_replenish = self.db.pms_task_summary(self.mode)
            rules = self.get_ops_rules()
            manual_exceptions = [
                t for t in self.db.list_pms_tasks(self.mode, status="open", origin="manual", limit=100)
                if t.get("is_exception")
            ]
            synced_at, sync_error = self.synced_at, self.sync_error
            for row in rows:
                row["replenishment_task_id"] = open_replenish.get(row["item"], {}).get("id")

        occupied = sum(r["status"] == "occupied" for r in rooms)
        active: dict[str, list[int]] = {}
        for bk in bookings:
            if bk["status"] == "checked_in":
                active.setdefault(bk["room_no"], []).append(bk["id"])
        for r in rooms:
            ids = active.get(r["room_no"], [])
            r["active_booking_ids"] = ids
            r["needs_review"] = len(ids) != int(r["status"] == "occupied")

        rooms, exceptions, stats_extra = enrich_rooms_operational_status(
            rooms,
            bookings,
            effective_today,
            now_cn=now,
            cutoff_hour=self.checkout_cutoff_hour,
            rules=rules,
            manual_exceptions=manual_exceptions,
        )

        replenishment_orders = [
            {
                "item": r["item"],
                "label_zh": r["label_zh"],
                "unit": r["unit"],
                "stock": r["stock"],
                "safety": r["safety"],
                "reorder_point": r["reorder_point"],
                "par_level": r["par_level"],
                "demand_horizon": r["demand_horizon"],
                "replenish_qty": r["replenish_qty"],
                "recommended_order_qty": r["recommended_order_qty"],
                "advance_plan": r["advance_plan"],
                "trigger_reason": r["trigger_reason"],
                "shortage_date": r["shortage_date"],
                "incoming_qty": r["incoming_qty"],
                "overdue_qty": r["overdue_qty"],
                "next_eta": r["next_eta"],
                "task_id": open_replenish[r["item"]]["id"] if r["item"] in open_replenish else None,
                "task_status": open_replenish[r["item"]]["status"] if r["item"] in open_replenish else None,
            }
            for r in rows
            if r["reorder_triggered"]
        ]

        return {
            "rooms": rooms,
            "bookings": bookings,
            "forecast": rows,
            "inventory_moves": moves,
            "purchases": purchases,
            "plan": plan,
            "scenario_plan": scenario_plan,
            "horizon_days": horizon,
            "task_horizon_days": self.default_horizon_days,
            "business_date": effective_today.isoformat(),
            "exceptions": exceptions,
            "ops_rules": rules,
            "tasks": tasks,
            "replenishment_orders": replenishment_orders,
            "bom_catalog": describe_bom_catalog(rows),
            "catalog": catalog,
            "catalog_columns": COLUMNS,
            "stats": {
                "mode": self.mode,
                "label": self.label,
                "read_only": self.read_only,
                "synced_at": synced_at,
                "sync_error": sync_error,
                "total_rooms": len(rooms),
                "occupied_rooms": occupied,
                "occupancy_rate": round(occupied / len(rooms), 3) if rooms else 0.0,
                "total_bookings": total,
                "shortage_items": sum(f["reorder_triggered"] for f in rows),
                "overdue_purchases": sum(p["overdue"] for p in purchases),
                "task_count": task_count,
                "open_tasks_count": open_tasks_count,
                **stats_extra,
            },
        }


class EmbeddedPmsAdapter(BasePmsAdapter):
    mode = "embedded_sqlite"
    label = "本地房态"
    read_only = False

    def _snapshot(self) -> tuple[list[dict], list[dict]]:
        return self.db.pms_snapshot()

    def update_room_status(self, room_no: str, status: str, guest_label: str = "") -> dict | None:
        room_no, status = room_no.strip(), status.strip()
        if status not in VALID_ROOM_STATUSES:
            raise PmsValidationError("INVALID_ROOM_STATUS", "未知房态")
        safe_label = sanitize_optional_guest_label(guest_label)
        with self.db.transaction(immediate=True) as conn:
            room = self.db.get_room(room_no)
            if not room:
                return None
            if status == "occupied":
                raise conflict("CHECKIN_REQUIRED", "请通过预订办理入住")
            active = conn.execute(
                "SELECT status FROM pms_bookings WHERE room_no=? AND status IN ('checked_in','reserved')",
                (room_no,),
            ).fetchall()
            if any(b["status"] == "checked_in" for b in active):
                raise conflict("ROOM_IN_USE", "房间关联在住订单，请先办理退房")
            if active and status == "maintenance":
                raise conflict("ROOM_RESERVED", "房间已有预订，转维修前请先处理预订")
            if room["status"] == "occupied" and status != "dirty":
                raise conflict("ROOM_REVIEW_REQUIRED", "在住房未关联订单，请核对后先转待洁")
            updated = self.db.update_room_status(room_no, status, safe_label)
            self.reconcile_tasks()
        self._event("room_updated", room_no=room_no, status=status)
        return updated

    def create_booking(
        self,
        *,
        booking_ref: str,
        guest_label: str,
        room_no: str,
        status: str = "reserved",
        check_in: str | None = None,
        check_out: str | None = None,
        guest_count: int | None = None,
    ) -> dict:
        ref, room_no, status = booking_ref.strip(), room_no.strip(), status.strip() or "reserved"
        if not REF_PATTERN.fullmatch(ref) or re.search(r"\d{11}", ref):
            raise PmsValidationError("INVALID_BOOKING_REF", "单号限字母、数字、短横线或下划线，请勿填写个人信息")
        if not guest_label.strip():
            raise PmsValidationError("INVALID_GUEST_LABEL", "请填写脱敏称呼")
        if not valid_guest_count(guest_count):
            raise PmsValidationError("INVALID_GUEST_COUNT", f"同住人数须为 1 至 {MAX_GUEST_COUNT} 的整数或留空")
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
                raise conflict(
                    "ROOM_ALREADY_OCCUPIED" if room["status"] == "occupied" else "ROOM_NOT_READY",
                    "仅空净房可直接入住",
                )
            # Intervals are [arrival, departure). Undated legacy stays block until resolved.
            overlap = conn.execute(
                "SELECT 1 FROM pms_bookings WHERE room_no=? AND status IN ('reserved','checked_in') AND "
                "(check_in IS NULL OR check_out IS NULL OR (check_in < ? AND check_out > ?)) LIMIT 1",
                (room_no, end, start),
            ).fetchone()
            if overlap or (
                room["status"] == "occupied"
                and not conn.execute(
                    "SELECT 1 FROM pms_bookings WHERE room_no=? AND status='checked_in'",
                    (room_no,),
                ).fetchone()
            ):
                raise conflict("ROOM_DATE_CONFLICT", "该房间在所选日期已有订单或房态待核对，请更换房间或日期")
            created = self.db.create_booking(
                booking_ref=ref,
                guest_label=sanitize_guest_label(guest_label),
                room_no=room_no,
                status="reserved",
                check_in=start,
                check_out=end,
                guest_count=guest_count,
            )
            if status == "checked_in":
                result = self.db.checkin_booking_atomic(created["id"])
                if not result["ok"]:
                    raise conflict(result["error"], result.get("detail", "入住失败"))
                created = result["booking"]

            self.reconcile_tasks(today)
        self._event("booking_checked_in" if status == "checked_in" else "booking_created", booking_id=created["id"], room_no=room_no)
        return created

    def checkin_booking(self, booking_id: int) -> dict:
        with self.db.transaction(immediate=True):
            b = self.db.get_booking(booking_id)
            today = hotel_today().isoformat()
            if b and b["status"] == "reserved" and not (b["check_in"] or today) <= today < (b["check_out"] or "9999-12-31"):
                return {"ok": False, "error": "OUTSIDE_STAY", "detail": "当前日期不在预订入住期间"}
            result = self.db.checkin_booking_atomic(booking_id)
            if result["ok"]:
                self.reconcile_tasks()
        if result["ok"]:
            self._event("booking_checked_in", booking_id=booking_id, room_no=result["booking"]["room_no"])
        return result

    def checkout_booking(self, booking_id: int) -> dict:
        with self.db.transaction(immediate=True):
            result = self.db.checkout_booking_atomic(booking_id)
            if not result["ok"]:
                return result
            bk, room = result["booking"], result["room"]
            if not room:
                raise conflict("ROOM_NOT_FOUND", "退房缺少对应客房，请先核对房态")
            day = date.fromisoformat(bk["departed_on"])
            # Checkout updates room status, turnover cleaning tasks and forecast demand;
            # warehouse ledger moves are recorded only by warehouse operations (receive/issue/count).
            deduction = {"deducted": False, "items": {}, "pending": {}}
            new_tasks = self.reconcile_tasks(day)
            result["deduction"] = deduction
        self._event("booking_checked_out", booking_id=booking_id, room_no=bk["room_no"], status=room["status"])
        self._event("checkout_closure", booking_id=booking_id, room_no=bk["room_no"],
                    deducted=deduction["deducted"], items=deduction["items"], tasks_created=len(new_tasks))
        return result

    def cancel_booking(self, booking_id: int) -> dict:
        with self.db.transaction(immediate=True):
            b = self.db.get_booking(booking_id)
            if not b:
                return {"ok": False, "error": "BOOKING_NOT_FOUND", "detail": "预订不存在"}
            if b["status"] != "reserved":
                return {"ok": False, "error": "INVALID_BOOKING_STATE", "detail": "仅待入住的预订可取消"}
            updated = self.db.update_booking_status(booking_id, "cancelled")
            self.reconcile_tasks()
        self._event("booking_cancelled", booking_id=booking_id, room_no=b["room_no"])
        return {"ok": True, "booking": updated}
