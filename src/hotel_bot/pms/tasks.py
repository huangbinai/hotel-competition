"""Operational PMS room-status enrichment, exception detection, task queue, and checkout closure."""

from __future__ import annotations

from datetime import date, datetime
import json
from typing import Any
from uuid import uuid4

from ..db import CN_TZ, Database, now_iso
from ..guest_labels import sanitize_guest_label
from .bom import arrival_guests, arrival_supplement, catalog_bom


CORE_STATUS_LABELS_ZH: dict[str, str] = {
    "vacant_clean": "空净",
    "occupied": "在住",
    "expected_arrival": "预抵",
    "expected_departure": "预离",
    "dirty": "待洁",
    "maintenance": "维修",
}

OPEN_TASK_STATUSES: tuple[str, ...] = ("pending", "dispatched", "in_progress")
VALID_PRIORITIES: tuple[str, ...] = ("urgent", "high", "normal")
VALID_SEVERITIES: tuple[str, ...] = ("critical", "high")
VALID_DEPARTMENTS: tuple[str, ...] = ("housekeeping", "front_desk", "purchasing", "engineering", "concierge")
VALID_TASK_TYPES: tuple[str, ...] = (
    "turnover_clean",
    "pre_arrival_prep",
    "rush_turnover",
    "overdue_followup",
    "consumables_replenish",
    "maintenance_check",
    "custom",
)


def default_ops_rules(cutoff_hour: int = 14) -> dict[str, Any]:
    hour = max(0, min(23, int(cutoff_hour)))
    return {
        "checkout_cutoff_hour": hour,
        "exceptions": {
            "overdue_checkout": {"enabled": True, "severity": "critical", "banner": True},
            "rush_room": {"enabled": True, "severity": "high", "banner": True},
            "maintenance_room": {"enabled": False, "severity": "high", "banner": True},
        },
        "auto_tasks": {
            "turnover_clean": {"enabled": True, "priority": "high", "assignee_type": "housekeeping"},
            "pre_arrival_prep": {"enabled": True, "priority": "normal", "assignee_type": "housekeeping"},
            "rush_turnover": {"enabled": True, "priority": "urgent", "assignee_type": "housekeeping"},
            "overdue_followup": {"enabled": True, "priority": "urgent", "assignee_type": "front_desk"},
            "consumables_replenish": {"enabled": True, "priority": "urgent", "assignee_type": "purchasing"},
            "maintenance_check": {"enabled": False, "priority": "high", "assignee_type": "engineering"},
        },
    }


def normalize_ops_rules(
    raw: dict[str, Any] | None,
    *,
    default_cutoff_hour: int = 14,
) -> dict[str, Any]:
    base = default_ops_rules(default_cutoff_hour)
    if not raw or not isinstance(raw, dict):
        return base
    raw_hour = raw.get("checkout_cutoff_hour")
    if isinstance(raw_hour, int) and not isinstance(raw_hour, bool) and 0 <= raw_hour <= 23:
        base["checkout_cutoff_hour"] = raw_hour
    raw_exc = raw.get("exceptions")
    if isinstance(raw_exc, dict):
        for key, defaults in base["exceptions"].items():
            entry = raw_exc.get(key)
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("enabled"), bool):
                defaults["enabled"] = entry["enabled"]
            if entry.get("severity") in VALID_SEVERITIES:
                defaults["severity"] = entry["severity"]
            if isinstance(entry.get("banner"), bool):
                defaults["banner"] = entry["banner"]
    raw_tasks = raw.get("auto_tasks")
    if isinstance(raw_tasks, dict):
        for key, defaults in base["auto_tasks"].items():
            entry = raw_tasks.get(key)
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("enabled"), bool):
                defaults["enabled"] = entry["enabled"]
            if entry.get("priority") in VALID_PRIORITIES:
                defaults["priority"] = entry["priority"]
            if entry.get("assignee_type") in VALID_DEPARTMENTS:
                defaults["assignee_type"] = entry["assignee_type"]
    return base


def _booking_ident(booking: dict[str, Any]) -> str:
    ext = booking.get("external_key")
    if ext:
        return f"ext:{ext}"
    return f"bk:{booking['id']}"


def detect_pms_exceptions(
    rooms: list[dict[str, Any]],
    bookings: list[dict[str, Any]],
    today: date,
    *,
    now_cn: datetime | None = None,
    cutoff_hour: int = 14,
    rules: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Detect operational PMS exceptions according to hotel-owned rule settings."""
    cfg = normalize_ops_rules(rules, default_cutoff_hour=cutoff_hour)
    eff_cutoff = int(cfg["checkout_cutoff_hour"])
    exc_rules = cfg["exceptions"]
    overdue_rule = exc_rules["overdue_checkout"]
    rush_rule = exc_rules["rush_room"]
    maint_rule = exc_rules["maintenance_room"]

    current_cn = (now_cn or datetime.now(CN_TZ)).astimezone(CN_TZ)
    today_str = today.isoformat()
    room_map = {r["room_no"]: r for r in rooms}
    exceptions: list[dict[str, Any]] = []

    for bk in bookings:
        status = bk.get("status")
        room_no = str(bk.get("room_no") or "")
        room = room_map.get(room_no)
        guest_label = sanitize_guest_label(str(bk.get("guest_label") or ""))
        start = bk.get("check_in")
        end = bk.get("check_out")

        if overdue_rule["enabled"] and status == "checked_in" and end:
            is_past_date = end < today_str
            is_past_cutoff = end == today_str and current_cn.hour >= eff_cutoff
            if is_past_date or is_past_cutoff:
                msg = (
                    f"{room_no} 室住客已超离店日（应退 {end}）仍未退房"
                    if is_past_date
                    else f"{room_no} 室今日 {eff_cutoff:02d}:00 退房时限已过仍未办理退房"
                )
                exceptions.append({
                    "id": f"overdue:{room_no}:{bk['id']}",
                    "type": "overdue_checkout",
                    "label_zh": "超时未退",
                    "severity": overdue_rule["severity"],
                    "show_in_banner": bool(overdue_rule["banner"]),
                    "room_no": room_no,
                    "booking_id": bk["id"],
                    "booking_ref": bk["booking_ref"],
                    "external_key": bk.get("external_key"),
                    "guest_label": guest_label,
                    "check_in": start,
                    "check_out": end,
                    "room_status": room["status"] if room else "unknown",
                    "message": msg,
                    "suggested_action": "联系宾客确认续住或办理退房手续",
                })

        if rush_rule["enabled"] and status == "reserved":
            arrives_today = (start is None or start <= today_str) and (end is None or end > today_str)
            if arrives_today and room is not None and room["status"] != "vacant_clean":
                reason_map = {
                    "dirty": "今日预抵已排房，客房仍待洁",
                    "occupied": "今日预抵已排房，前序住客尚未退房",
                    "maintenance": "今日预抵已排房，客房处于维修状态",
                }
                action_map = {
                    "dirty": "立即加急安排客房翻房清洁",
                    "occupied": "优先跟进前序住客退房并衔接保洁",
                    "maintenance": "联系工程维修或为宾客协调调房",
                }
                exceptions.append({
                    "id": f"rush:{room_no}:{bk['id']}",
                    "type": "rush_room",
                    "label_zh": "抢房风险",
                    "severity": rush_rule["severity"],
                    "show_in_banner": bool(rush_rule["banner"]),
                    "room_no": room_no,
                    "booking_id": bk["id"],
                    "booking_ref": bk["booking_ref"],
                    "external_key": bk.get("external_key"),
                    "guest_label": guest_label,
                    "check_in": start,
                    "check_out": end,
                    "room_status": room["status"],
                    "message": f"{room_no} 室：{reason_map.get(room['status'], '今日预抵已排房，房间尚未就绪')}",
                    "suggested_action": action_map.get(room["status"], "立即核查房间状态并协调排房"),
                })

    if maint_rule["enabled"]:
        for room in rooms:
            if room.get("status") == "maintenance":
                no = str(room["room_no"])
                exceptions.append({
                    "id": f"maintenance:{no}",
                    "type": "maintenance_room",
                    "label_zh": "维修房告警",
                    "severity": maint_rule["severity"],
                    "show_in_banner": bool(maint_rule["banner"]),
                    "room_no": no,
                    "booking_id": None,
                    "booking_ref": "",
                    "external_key": None,
                    "guest_label": "",
                    "check_in": None,
                    "check_out": None,
                    "room_status": "maintenance",
                    "message": f"{no} 室处于维修状态，请工程部确认预计恢复时间",
                    "suggested_action": "跟进工程维修进度，完成后转为待洁",
                })

    severity_rank = {"critical": 0, "high": 1}
    exceptions.sort(key=lambda item: (severity_rank.get(item["severity"], 9), item["room_no"], item["id"]))
    return exceptions


def enrich_rooms_operational_status(
    rooms: list[dict[str, Any]],
    bookings: list[dict[str, Any]],
    today: date,
    *,
    now_cn: datetime | None = None,
    cutoff_hour: int = 14,
    rules: dict[str, Any] | None = None,
    manual_exceptions: list[dict[str, Any]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Annotate rooms with 4 core operational statuses (空净/在住/预抵/预离) and exceptions."""
    today_str = today.isoformat()
    all_detected = detect_pms_exceptions(rooms, bookings, today, now_cn=now_cn, cutoff_hour=cutoff_hour, rules=rules)
    overdue_rooms = {e["room_no"] for e in all_detected if e["type"] == "overdue_checkout"}
    rush_rooms = {e["room_no"] for e in all_detected if e["type"] == "rush_room"}

    banner_exceptions = [e for e in all_detected if e.get("show_in_banner", True)]
    for t in (manual_exceptions or []):
        if t.get("status") not in OPEN_TASK_STATUSES:
            continue
        banner_exceptions.append({
            "id": f"manual:{t['id']}",
            "type": "manual_exception",
            "label_zh": "人工异常",
            "severity": "critical" if t.get("priority") == "urgent" else "high",
            "show_in_banner": True,
            "room_no": str(t.get("room_no") or ""),
            "booking_id": None,
            "booking_ref": "",
            "external_key": None,
            "guest_label": "",
            "check_in": None,
            "check_out": None,
            "room_status": "",
            "task_id": t["id"],
            "title": t.get("title", ""),
            "assignee_type": t.get("assignee_type", "housekeeping"),
            "message": t.get("detail") or t.get("title") or "人工标记的高优先级异常",
            "suggested_action": "处理完成后在工单或告警条中标记完成",
        })
    severity_rank = {"critical": 0, "high": 1}
    banner_exceptions.sort(key=lambda item: (severity_rank.get(item["severity"], 9), item.get("room_no", ""), item["id"]))
    exceptions = banner_exceptions

    due_out_rooms: set[str] = set()
    expected_arrival_rooms: set[str] = set()
    for bk in bookings:
        room_no = str(bk.get("room_no") or "")
        start, end = bk.get("check_in"), bk.get("check_out")
        if bk.get("status") == "checked_in" and end is not None and end <= today_str:
            due_out_rooms.add(room_no)
        elif bk.get("status") == "reserved" and (start is None or start <= today_str) and (end is None or end > today_str):
            expected_arrival_rooms.add(room_no)

    for room in rooms:
        no = room["room_no"]
        is_due_out = no in due_out_rooms
        is_expected_arrival = no in expected_arrival_rooms
        room["is_due_out"] = is_due_out
        room["is_expected_arrival"] = is_expected_arrival
        room["has_same_day_turn"] = is_due_out and is_expected_arrival
        room["overdue_checkout"] = no in overdue_rooms
        room["rush_room"] = no in rush_rooms

        if is_due_out:
            core_status = "expected_departure"
        elif room["status"] == "occupied":
            core_status = "occupied"
        elif is_expected_arrival:
            core_status = "expected_arrival"
        elif room["status"] == "vacant_clean":
            core_status = "vacant_clean"
        else:
            core_status = room["status"]

        room["core_status"] = core_status
        room["core_status_zh"] = CORE_STATUS_LABELS_ZH.get(core_status, core_status)

    core_counts = {
        "vacant_clean": sum(1 for r in rooms if r["core_status"] == "vacant_clean"),
        # Departing guests occupy their rooms until checkout, even when the tile shows 预离.
        "occupied": sum(1 for r in rooms if r["status"] == "occupied"),
        "expected_arrival": sum(1 for r in rooms if r["is_expected_arrival"]),
        "expected_departure": sum(1 for r in rooms if r["is_due_out"]),
    }
    stats_extra = {
        "core_status_counts": core_counts,
        "dirty_rooms": sum(1 for r in rooms if r["status"] == "dirty"),
        "maintenance_rooms": sum(1 for r in rooms if r["status"] == "maintenance"),
        "expected_arrivals_today": core_counts["expected_arrival"],
        "expected_departures_today": core_counts["expected_departure"],
        "overdue_checkout_count": sum(1 for e in exceptions if e["type"] == "overdue_checkout"),
        "rush_room_count": sum(1 for e in exceptions if e["type"] == "rush_room"),
        "exception_count": len(exceptions),
    }
    return rooms, exceptions, stats_extra


def apply_checkout_deduction(
    db: Database,
    source_mode: str,
    *,
    booking_id: int | None,
    external_key: str | None,
    room_no: str,
    room_type: str,
    departed_on: str,
    guest_count: int | None = None,
) -> dict[str, Any]:
    """Record actual issues and outstanding quantities once per checkout, even on retry."""
    ident = external_key or booking_id
    key = f"checkout:{source_mode}:{ident}:{departed_on}"
    ts = now_iso()
    with db.transaction(immediate=True) as conn:
        cur = conn.execute(
            "INSERT OR IGNORE INTO pms_checkout_deductions "
            "(deduction_key,source_mode,booking_id,room_no,room_type,ts,items_json) VALUES (?,?,?,?,?,?,'{}')",
            (key, source_mode, booking_id, room_no, room_type, ts),
        )
        if not cur.rowcount:
            return {"deducted": False, "deduction_key": key, "items": {}, "pending": {}}
        issued: dict[str, int] = {}
        pending: dict[str, int] = {}
        inventory = [dict(r) for r in conn.execute("SELECT * FROM pms_inventory WHERE active=1")]
        for item, required in catalog_bom(inventory, room_type, "checkout_turnover", guest_count=guest_count).items():
            row = conn.execute("SELECT * FROM pms_inventory WHERE item=?", (item,)).fetchone()
            if row is None:
                raise RuntimeError(f"Missing inventory row for {item}")
            before = row["stock"]
            issued[item] = min(before, required)
            if issued[item] < required:
                pending[item] = required - issued[item]
            after = before - issued[item]
            conn.execute("UPDATE pms_inventory SET stock=?, revision=revision+1 WHERE item=?", (after, item))
            conn.execute(
                "INSERT INTO pms_inventory_moves "
                "(ts,item,operation,stock_before,stock_after,safety_before,safety_after,bias_before,bias_after) "
                "VALUES (?,?,'checkout_deduct',?,?,?,?,?,?)",
                (ts, item, before, after, row["safety"], row["safety"], row["daily_bias"], row["daily_bias"]),
            )
        conn.execute("UPDATE pms_checkout_deductions SET items_json=?,pending_json=? WHERE deduction_key=?",
                     (json.dumps(issued), json.dumps(pending), key))
    return {"deducted": True, "deduction_key": key, "items": issued, "pending": pending}


def settle_pending_issues(db: Database, source_mode: str, item: str, quantity: int) -> int:
    """Return only the part of an issue that did not fulfill a prior checkout."""
    with db.transaction(immediate=True) as conn:
        rows = conn.execute("SELECT deduction_key,items_json,pending_json FROM pms_checkout_deductions "
                            "WHERE source_mode=? AND pending_json <> '{}' ORDER BY rowid", (source_mode,)).fetchall()
        for row in rows:
            pending = json.loads(row["pending_json"])
            if item not in pending:
                continue
            issued = json.loads(row["items_json"])
            amount = min(quantity, pending[item])
            issued[item] = issued.get(item, 0) + amount
            pending[item] -= amount
            if not pending[item]:
                del pending[item]
            conn.execute("UPDATE pms_checkout_deductions SET items_json=?, pending_json=? WHERE deduction_key=?",
                         (json.dumps(issued), json.dumps(pending), row["deduction_key"]))
            quantity -= amount
            if not quantity:
                break
    return quantity


def sync_cleaning_cycles(db: Database, source_mode: str, rooms: list[dict], day: str) -> None:
    """End coverage on cleaning, or retire it when another dirty cycle starts that day."""
    dirty = {r["room_no"] for r in rooms if r["status"] == "dirty"}
    with db.transaction(immediate=True) as conn:
        rows = conn.execute("SELECT deduction_key,room_no,cleared_on FROM pms_checkout_deductions "
                            "WHERE source_mode=? AND (cleared_on IS NULL OR cleared_on=?)", (source_mode, day)).fetchall()
        for row in rows:
            if row["cleared_on"] is None and row["room_no"] not in dirty:
                cleared = day
            elif row["cleared_on"] == day and row["room_no"] in dirty:
                cleared = ""  # A later, independent round now owns the room.
            else:
                continue
            conn.execute("UPDATE pms_checkout_deductions SET cleared_on=? WHERE deduction_key=?",
                         (cleared, row["deduction_key"]))


def _desired_tasks(rooms: list[dict], bookings: list[dict], forecast_rows: list[dict], today: date,
                   now_cn: datetime | None, cutoff_hour: int,
                   rules: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """Each key names a currently true condition. A later occurrence gets a fresh work order."""
    cfg = normalize_ops_rules(rules, default_cutoff_hour=cutoff_hour)
    task_rules = cfg["auto_tasks"]
    desired: dict[str, dict[str, Any]] = {}
    by_room = {r["room_no"]: r for r in rooms}
    day = today.isoformat()

    def add(kind: str, target: str, title: str, detail: str, payload: dict, *, room_no: str = "",
            booking_id: int | None = None, item: str = "", priority: str = "normal", owner: str = "housekeeping") -> None:
        rule = task_rules.get(kind)
        if rule is not None and not rule["enabled"]:
            return
        eff_priority = rule["priority"] if (rule and kind != "consumables_replenish") else priority
        eff_owner = rule["assignee_type"] if rule else owner
        desired[f"{kind}:{target}"] = dict(task_type=kind, room_no=room_no, booking_id=booking_id,
            item=item, priority=eff_priority, assignee_type=eff_owner, title=title, detail=detail,
            payload_json=json.dumps(payload, ensure_ascii=False, sort_keys=True))

    for room in rooms:
        if room["status"] == "dirty" and task_rules["turnover_clean"]["enabled"]:
            no, rt = room["room_no"], room["room_type"]
            guests = arrival_guests(bookings, no, day)
            add("turnover_clean", no, f"{no} 室翻房清洁与补给", "完成清洁、核对耗材并确认房态。",
                {"room_no": no, "room_type": rt, "scenario": "checkout_turnover",
                 "bom": catalog_bom(forecast_rows, rt, "checkout_turnover", guest_count=guests)}, room_no=no, priority="high")
        if room["status"] == "maintenance" and task_rules["maintenance_check"]["enabled"]:
            no, rt = room["room_no"], room["room_type"]
            add("maintenance_check", no, f"{no} 室维修巡检", "确认维修进度与预计恢复可售时间。",
                {"room_no": no, "room_type": rt}, room_no=no, priority="high", owner="engineering")

    for bk in bookings:
        if (bk["status"] != "reserved" or (bk.get("check_in") or day) > day
                or (bk.get("check_out") or "9999-12-31") <= day):
            continue
        no = bk["room_no"]
        if no not in by_room:
            continue
        room = by_room[no]
        ready = room["status"] == "vacant_clean"
        kind = "pre_arrival_prep" if ready else "rush_turnover"
        if not task_rules[kind]["enabled"]:
            continue
        scenario = "pre_arrival" if ready else "checkout_turnover"
        guests = bk.get("guest_count")
        bom = catalog_bom(forecast_rows, room["room_type"], scenario, guest_count=guests)
        if not ready:
            for row in forecast_rows:
                key = row["item"]
                if (row.get("pre_arrival") or 0) > bom.get(key, 0):
                    bom[key] = row["pre_arrival"]
        add(kind, f"{no}:{_booking_ident(bk)}",
            f"{no} 室今日预抵备房" if ready else f"{no} 室加急抢房清洁",
            "按清单核对布草及客房用品。" if ready else "前台确认客房已腾空后，客房部优先清洁并备房。",
            {"room_no": no, "room_type": room["room_type"], "scenario": scenario,
             "bom": bom}, room_no=no,
            booking_id=None if bk.get("external_key") else bk["id"], priority="normal" if ready else "urgent")

    if task_rules["overdue_followup"]["enabled"]:
        for exc in detect_pms_exceptions(rooms, bookings, today, now_cn=now_cn, cutoff_hour=cutoff_hour, rules=cfg):
            if exc["type"] != "overdue_checkout":
                continue
            no = exc["room_no"]
            ident = f"ext:{exc['external_key']}" if exc.get("external_key") else f"bk:{exc['booking_id']}"
            add("overdue_followup", f"{no}:{ident}", f"{no} 室超时未退跟进", exc["message"],
                {k: exc[k] for k in ("room_no", "booking_id", "booking_ref", "check_out")}, room_no=no,
                booking_id=None if exc.get("external_key") else exc["booking_id"], priority="urgent", owner="front_desk")

    if task_rules["consumables_replenish"]["enabled"]:
        replenish_base_priority = task_rules["consumables_replenish"]["priority"]
        for row in forecast_rows:
            if not row["reorder_triggered"] and not row["in_transit_qty"]:
                continue
            item, qty = row["item"], row["recommended_order_qty"]
            title = f"{row['label_zh']}补货（建议 {qty} {row['unit']}）" if qty else f"{row['label_zh']}待收货"
            detail = (f"现存 {row['stock']} {row['unit']}，触发点 {row['reorder_point']}，"
                      f"安全库存 {row['safety']}，基准库存 {row['par_level']}")
            if advance := row.get("advance_plan"):
                title = f"{row['label_zh']}补货（优先协调提前到货）"
                detail += (f"。若可提前 {advance['advance_qty']} {row['unit']}，需另购 "
                           f"{advance['order_qty']} {row['unit']}。维持原交期需另购 {qty} {row['unit']}")
            if row["in_transit_qty"]:
                detail += f"。待收 {row['in_transit_qty']}，预测期内可抵 {row['incoming_qty']}"
                if row["next_eta"]:
                    detail += f"，最近预计 {row['next_eta']} 到货"
                if row["overdue_qty"]:
                    title += " · 到货逾期"
                    detail += f"，逾期 {row['overdue_qty']}，请先核对原单"
            prio = "urgent" if row["overdue_qty"] or row["stock"] < row["safety"] else (
                replenish_base_priority if qty else "normal"
            )
            add("consumables_replenish", item, title, detail,
                {k: row[k] for k in ("item", "label_zh", "unit", "stock", "safety", "reorder_point", "par_level",
                                      "replenish_qty", "recommended_order_qty", "trigger_reason", "pending_issue",
                                      "in_transit_qty", "incoming_qty", "overdue_qty", "next_eta", "shortage_date")},
                item=item, priority=prio, owner="purchasing")
    return desired


def _legacy_task_key(row: Any) -> str:
    """Adopt open work orders from a pre-active_key database without changing their IDs."""
    kind = row["task_type"]
    if kind == "consumables_replenish":
        return f"{kind}:{row['item']}"
    key = f"{kind}:{row['room_no']}"
    if kind == "turnover_clean":
        return key
    if row["booking_id"] is not None:
        return f"{key}:bk:{row['booking_id']}"
    external = row["idempotency_key"].partition(":ext:")[2].split(":")[0]
    return f"{key}:ext:{external}"


def reconcile_tasks(db: Database, source_mode: str, rooms: list[dict], bookings: list[dict],
                    forecast_rows: list[dict], today: date, *, now_cn: datetime | None = None,
                    cutoff_hour: int = 14, rules: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Keep one ticket per continuous condition, including an employee's acknowledgement."""
    desired = _desired_tasks(rooms, bookings, forecast_rows, today, now_cn, cutoff_hour, rules=rules)
    kits, _ = db.checkout_allocations(source_mode, today.isoformat())
    active_items = {row["item"] for row in forecast_rows}
    still_short = {row["item"] for row in forecast_rows if row["reorder_triggered"] or row["in_transit_qty"]}
    still_overdue = {
        f"{exc['room_no']}:{'ext:' + str(exc['external_key']) if exc.get('external_key') else 'bk:' + str(exc['booking_id'])}"
        for exc in detect_pms_exceptions(rooms, bookings, today, now_cn=now_cn, cutoff_hour=cutoff_hour, rules=rules)
        if exc["type"] == "overdue_checkout"
    }
    for ticket in desired.values():
        no = ticket["room_no"]
        if no in kits and ticket["task_type"] in {"pre_arrival_prep", "rush_turnover"}:
            payload = json.loads(ticket["payload_json"])
            guests = arrival_guests(bookings, no, today.isoformat())
            payload["bom"] = arrival_supplement(payload["room_type"], guests, kits[no], forecast_rows)
            ticket["detail"] += " 本轮已配翻房物料，清单仅列新增用量。"
            ticket["payload_json"] = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    # Link the cleaning order to the actual checkout, retaining the issue breakdown for staff.
    with db.transaction() as conn:
        for allocation in conn.execute(
            "SELECT room_no, booking_id, items_json, pending_json FROM pms_checkout_deductions "
            "WHERE source_mode=? AND cleared_on IS NULL ORDER BY rowid", (source_mode,),
        ):
            ticket = desired.get(f"turnover_clean:{allocation['room_no']}")
            if ticket is not None:
                ticket["booking_id"] = allocation["booking_id"]
                payload = json.loads(ticket["payload_json"])
                payload["issued"] = json.loads(allocation["items_json"])
                payload["pending"] = json.loads(allocation["pending_json"])
                payload["bom"] = {k: v + payload["pending"].get(k, 0) for k, v in payload["issued"].items()}
                ticket["payload_json"] = json.dumps(payload, ensure_ascii=False, sort_keys=True)
    expected_keys = set(desired)
    arrived = {f"{b['room_no']}:{_booking_ident(b)}" for b in bookings if b["status"] == "checked_in"}
    clean = {r["room_no"] for r in rooms if r["status"] == "vacant_clean"}
    ts = now_iso()
    created = []
    with db.transaction(immediate=True) as conn:
        existing = conn.execute(
            "SELECT * FROM pms_tasks WHERE source_mode=? AND COALESCE(origin, 'auto')='auto' "
            "AND (active_key IS NOT NULL OR status IN ('pending','dispatched','in_progress')) "
            "ORDER BY active_key IS NULL, id DESC", (source_mode,),
        ).fetchall()
        for row in existing:
            key = row["active_key"] or _legacy_task_key(row)
            wanted = desired.pop(key, None)
            if wanted is not None:
                if not row["active_key"]:
                    conn.execute("UPDATE pms_tasks SET active_key=? WHERE id=?", (key, row["id"]))
                if row["status"] in OPEN_TASK_STATUSES and any(row[k] != v for k, v in wanted.items()):
                    conn.execute("UPDATE pms_tasks SET priority=:priority, assignee_type=:assignee_type, "
                                 "title=:title, detail=:detail, booking_id=:booking_id, payload_json=:payload_json, "
                                 "updated_at=:ts WHERE id=:id",
                                 {**wanted, "ts": ts, "id": row["id"]})
                continue
            if row["status"] not in OPEN_TASK_STATUSES:
                conn.execute("UPDATE pms_tasks SET active_key=NULL WHERE id=?", (row["id"],))
                continue
            kind, _, target = key.partition(":")
            fulfilled = ((kind == "overdue_followup" and target not in still_overdue)
                         or (kind == "consumables_replenish" and row["item"] in active_items
                             and row["item"] not in still_short)
                         or (kind == "turnover_clean" and row["room_no"] in clean)
                         or (kind == "rush_turnover" and f"pre_arrival_prep:{target}" in expected_keys)
                         or target in arrived)
            conn.execute("UPDATE pms_tasks SET active_key=NULL, status=?, updated_at=?, completed_at=? WHERE id=?",
                         ("completed" if fulfilled else "cancelled", ts, ts, row["id"]))
        for key, fields in desired.items():
            cur = conn.execute(
                "INSERT INTO pms_tasks (source_mode,idempotency_key,active_key,task_type,room_no,booking_id,item,"
                "priority,status,assignee_type,title,detail,payload_json,created_at,updated_at) "
                "VALUES (:source,:uid,:key,:task_type,:room_no,:booking_id,:item,:priority,'dispatched',"
                ":assignee_type,:title,:detail,:payload_json,:ts,:ts)",
                {**fields, "source": source_mode, "uid": f"{source_mode}:{key}:{uuid4().hex}", "key": key, "ts": ts},
            )
            created.append(db.get_pms_task(source_mode, cur.lastrowid))
    return created
