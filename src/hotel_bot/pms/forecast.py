"""Rolling multi-day hotel consumables demand forecasting with 3-scenario BOM."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from .bom import arrival_supplement, catalog_bom
from .supply import EWMA_ALPHA, EWMA_MIN_DAYS


def _advance_plan(days: list[str], daily: list[int], incoming: list[int], *,
                  stock: int, safety: int, extra: int) -> dict | None:
    """Try splitting scheduled deliveries, with any unavoidable new stock arriving today.

    Draw the latest delivery first so that advancing a batch never creates a second
    avoidable gap at its old date. A moved unit is removed from that date immediately.
    """
    revised = incoming.copy()
    balance = stock + extra
    moves = []
    closing = []
    for i, need in enumerate(daily):
        balance += revised[i] - need
        for j in range(len(days) - 1, i, -1):
            if balance >= safety:
                break
            qty = min(safety - balance, revised[j])
            if qty:
                revised[j] -= qty
                revised[i] += qty
                balance += qty
                moves.append({"from_date": days[j], "to_date": days[i], "quantity": qty})
        closing.append(balance)
    if not moves:
        return None
    return {
        "advance_qty": sum(move["quantity"] for move in moves),
        "order_qty": extra,
        "moves": moves,
        "incoming_daily": revised,
        "projected_daily_stock": closing,
    }


def _supply_plan(days: list[str], daily: list[int], orders: list[dict], *,
                 stock: int, safety: int, par_level: int, reorder_point: int) -> dict:
    # A later delivery can restore the closing balance, but cannot erase an earlier shortfall.
    scheduled: dict[str, int] = {}
    for order in orders:
        eta = order["eta"]
        scheduled[eta] = scheduled.get(eta, 0) + order["remaining"]
    incoming = [scheduled.get(day, 0) for day in days]
    overdue = sum(qty for eta, qty in scheduled.items() if eta < days[0])
    balance = stock
    closing = []
    gap = 0
    shortage_date = None
    for day, need, delivery in zip(days, daily, incoming, strict=True):
        balance += delivery - need
        closing.append(balance)
        if balance < safety:
            shortage_date = shortage_date or day
            gap = max(gap, safety - balance)

    available = stock + sum(incoming)
    par_gap = max(0, par_level - available)
    reorder_gap = max(0, reorder_point + 1 - available) if reorder_point > 0 else 0
    triggered = gap > 0 or reorder_gap > 0
    recommended = max(gap, par_gap, reorder_gap) if triggered else 0
    # Reordering is still required if even moving all in-period deliveries to day one
    # cannot cover final demand, or the stock position still hits the reorder point.
    final_gap = max(0, safety - balance)
    extra = max(final_gap, par_gap, reorder_gap) if final_gap or reorder_gap else 0
    advance = (_advance_plan(days, daily, incoming, stock=stock, safety=safety, extra=extra)
               if gap > extra else None)
    if gap:
        reason = "below_safety" if stock < safety else "projected_shortage"
    else:
        reason = "below_reorder_point" if reorder_gap else "ok"
    return {
        "incoming_daily": incoming,
        "incoming_qty": sum(incoming),
        "in_transit_qty": sum(scheduled.values()),
        "overdue_qty": overdue,
        "next_eta": min((eta for eta in scheduled if eta >= days[0]), default=None),
        "projected_end_stock": balance,
        "projected_daily_stock": closing,
        "minimum_stock": min(closing),
        "stockout_date": next((day for day, qty in zip(days, closing, strict=True) if qty < 0), None),
        "advance_plan": advance,
        "par_gap": par_gap,
        "replenish_qty": gap,
        "recommended_order_qty": recommended,
        "reorder_triggered": triggered,
        "trigger_reason": reason,
        "status": "shortage" if gap else ("reorder" if triggered else "ok"),
        "shortage_date": shortage_date,
    }


def forecast_with_scenarios(
    rooms: list[dict[str, Any]],
    bookings: list[dict[str, Any]],
    inventory: list[dict[str, Any]],
    today: date,
    *,
    horizon_days: int = 3,
    deducted_dirty_rooms: set[str] | frozenset[str] = frozenset(),
    pending_issues: dict[str, int] | None = None,
    purchases: list[dict] | None = None,
    allocated_kits: dict[str, dict[str, int]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Compute per-item replenishment forecast, legacy 2-bucket plan, and 3-scenario plan."""
    if type(horizon_days) is not int or not (1 <= horizon_days <= 14):
        raise ValueError("horizon_days must be an integer between 1 and 14")

    days = [(today + timedelta(days=i)).isoformat() for i in range(horizon_days)]
    types = {r["room_no"]: r["room_type"] for r in rooms if r["status"] != "maintenance"}
    stays: dict[str, list[dict[str, Any]]] = {}
    for booking in bookings:
        if booking["status"] in {"reserved", "checked_in"}:
            stays.setdefault(booking["room_no"], []).append(booking)

    inventory = [row for row in inventory if row.get("active", True)]
    keys = [row["item"] for row in inventory]
    kits = allocated_kits or {}
    deducted = set(deducted_dirty_rooms) | kits.keys()
    demand = [{key: 0 for key in keys} for _ in days]
    manual = [{key: 0 for key in keys} for _ in days]
    scenario_totals: dict[str, dict[str, int]] = {
        key: {"stayover": 0, "checkout_turnover": 0, "pre_arrival": 0}
        for key in keys
    }
    plan: list[dict[str, Any]] = []
    scenario_plan: list[dict[str, Any]] = []

    for i, day in enumerate(days):
        checkout_turnover: set[str] = set()
        pre_arrival: set[str] = set()
        stayover: set[str] = set()
        guests: dict[str, int] = {}
        arrivals: dict[str, int | None] = {}

        for room in rooms:
            number = room["room_no"]
            if number not in types:
                continue
            if i == 0 and room["status"] == "dirty" and number not in deducted:
                checkout_turnover.add(number)

            reservations = stays.get(number, [])
            # Imported occupancy may lack a departure date or an associated booking.
            if room["status"] == "occupied" and not any(b["status"] == "checked_in" for b in reservations):
                stayover.add(number)

            for bk in reservations:
                start, end = bk.get("check_in"), bk.get("check_out")
                count = bk.get("guest_count")
                if bk["status"] == "checked_in":
                    if end and day == max(end, days[0]):
                        checkout_turnover.add(number)
                        if count:
                            guests[number] = count
                    elif day == (bk.get("arrived_on") or start):
                        pre_arrival.add(number)
                        arrivals[number] = count
                    elif not end or day < end:
                        stayover.add(number)
                        if count:
                            guests[number] = count
                elif not end or end > days[0]:
                    # A delayed arrival is still possible until the booking expires.
                    expected = max(start or days[0], days[0])
                    if end and day == end:
                        checkout_turnover.add(number)
                        if count:
                            guests[number] = count
                    elif day == expected:
                        pre_arrival.add(number)
                        arrivals[number] = count
                    elif end and expected < day < end:
                        stayover.add(number)
                        if count:
                            guests[number] = count

        if i == 0:
            # Only the unallocated part of the arrival kit remains to be issued.
            for number in pre_arrival.intersection(kits):
                extras = arrival_supplement(types[number], arrivals.get(number), kits[number], inventory)
                for key, count in extras.items():
                    demand[i][key] += count
                    manual[i][key] += count
                    scenario_totals[key]["pre_arrival"] += count
            pre_arrival.difference_update(deducted)
        # A custom arrival quota can exceed its turnover quota, including an arrival-only amenity.
        for number in pre_arrival & checkout_turnover:
            for row in inventory:
                delta = (row.get("pre_arrival") or 0) - (row.get("checkout_turnover") or 0)
                if delta > 0:
                    key = row["item"]
                    demand[i][key] += delta
                    manual[i][key] += delta
                    scenario_totals[key]["pre_arrival"] += delta
        pre_arrival.difference_update(checkout_turnover)
        stayover.difference_update(checkout_turnover | pre_arrival)

        plan.append({
            "date": day,
            "turnovers": len(checkout_turnover | pre_arrival),
            "stayovers": len(stayover),
        })
        scenario_plan.append({
            "date": day,
            "stayovers": len(stayover),
            "checkout_turnovers": len(checkout_turnover),
            "pre_arrivals": len(pre_arrival),
        })

        for scenario_name, numbers in (
            ("checkout_turnover", checkout_turnover),
            ("pre_arrival", pre_arrival),
            ("stayover", stayover),
        ):
            for number in numbers:
                room_bom = catalog_bom(inventory, types[number], scenario_name,
                                        guest_count=arrivals.get(number, guests.get(number)))
                for key, count in room_bom.items():
                    if count:
                        demand[i][key] += count
                        if scenario_name != "checkout_turnover":
                            manual[i][key] += count
                        scenario_totals[key][scenario_name] += count

    by_item: dict[str, list[dict]] = {}
    for order in purchases or []:
        if order["status"] == "open":
            by_item.setdefault(order["item"], []).append(order)
    rows: list[dict[str, Any]] = []
    for inv in inventory:
        item_key = inv["item"]
        stock = int(inv["stock"])
        safety = int(inv["safety"])
        bias = int(inv["daily_bias"])
        par_level = int(inv.get("par_level") or 0)
        reorder_point = int(inv.get("reorder_point") or 0)

        base = [d[item_key] for d in demand]
        manual_base = [d[item_key] for d in manual]
        samples = int(inv.get("ewma_samples", 0))
        factor = float(inv.get("ewma_factor", 1.0))
        enabled = bool(inv.get("ewma_enabled", True))
        ready = samples >= EWMA_MIN_DAYS
        # Only independently issued stock is comparable. Turnover kits keep the exact BOM.
        suggested = [int(n * factor + 0.5) - n if ready else 0 for n in manual_base]
        corrections = suggested if enabled else [0] * horizon_days
        pending = (pending_issues or {}).get(item_key, 0)
        daily = [max(0, n + bias + corrections[i]) for i, n in enumerate(base)]
        issued_today = int(inv.get("issued_today", 0))
        covered_today = min(issued_today, manual_base[0] + corrections[0])
        daily[0] = max(0, daily[0] - covered_today)
        # Physical backorders must not disappear under a negative statistical correction.
        base[0] += pending
        daily[0] += pending
        scenario_totals[item_key]["checkout_turnover"] += pending
        demand_horizon = sum(daily)

        rows.append({
            **inv,
            "par_level": par_level,
            "reorder_point": reorder_point,
            "base_demand": base,
            "manual_base": manual_base,
            "issued_today": issued_today,
            "ewma_enabled": enabled,
            "ewma_factor": round(factor, 6),
            "ewma_samples": samples,
            "ewma_min_days": EWMA_MIN_DAYS,
            "ewma_alpha": EWMA_ALPHA,
            "ewma_suggested": suggested,
            "ewma_applied": corrections,
            "pending_issue": pending,
            "daily_demand": daily,
            "day1_demand": daily[0],
            "day2_demand": daily[1] if horizon_days >= 2 else 0,
            "day3_demand": daily[2] if horizon_days >= 3 else 0,
            "demand_3d": sum(daily[:3]),
            "demand_horizon": demand_horizon,
            "horizon_days": horizon_days,
            "scenario_demand": dict(scenario_totals[item_key]),
            **_supply_plan(days, daily, by_item.get(item_key, []), stock=stock, safety=safety,
                           par_level=par_level, reorder_point=reorder_point),
        })
    return rows, plan, scenario_plan


def forecast(
    rooms: list[dict[str, Any]],
    bookings: list[dict[str, Any]],
    inventory: list[dict[str, Any]],
    today: date,
    *,
    horizon_days: int = 3,
    deducted_dirty_rooms: set[str] | frozenset[str] = frozenset(),
    pending_issues: dict[str, int] | None = None,
    purchases: list[dict] | None = None,
    allocated_kits: dict[str, dict[str, int]] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows, plan, _ = forecast_with_scenarios(
        rooms,
        bookings,
        inventory,
        today,
        horizon_days=horizon_days,
        deducted_dirty_rooms=deducted_dirty_rooms,
        pending_issues=pending_issues,
        purchases=purchases,
        allocated_kits=allocated_kits,
    )
    return rows, plan
