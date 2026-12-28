"""Three hotel business dates, one allocation per physical room and day."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any


ITEMS_ORDER = (
    "water", "dental", "slippers", "shampoo", "wash", "paper",
    "comb", "shower_cap", "shaving_kit", "child_dental", "child_slippers", "coffee", "tea",
)

# Full turnover and daily stayover quotas. Accessible rooms use the standard room quota.
QUOTAS: dict[str, tuple[tuple[int, ...], tuple[int, ...]]] = {
    "king":   ((2, 2, 2, 1, 1, 1, 1, 1, 1, 0, 0, 2, 2), (1, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)),
    "twin":   ((2, 2, 2, 1, 1, 1, 1, 1, 1, 0, 0, 2, 2), (1, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)),
    "family": ((3, 3, 3, 2, 2, 2, 1, 1, 1, 1, 1, 2, 2), (2, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)),
    "suite":  ((4, 4, 4, 2, 2, 2, 2, 2, 1, 0, 0, 4, 4), (2, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 2, 2)),
}
QUOTAS["accessible"] = QUOTAS["twin"]


def forecast(rooms: list[dict[str, Any]], bookings: list[dict[str, Any]],
             inventory: list[dict[str, Any]], today: date) -> tuple[list[dict], list[dict]]:
    days = [(today + timedelta(days=i)).isoformat() for i in range(3)]
    types = {r["room_no"]: r["room_type"] for r in rooms if r["status"] != "maintenance"}
    stays: dict[str, list[dict]] = {}
    for booking in bookings:
        if booking["status"] in {"reserved", "checked_in"}:
            stays.setdefault(booking["room_no"], []).append(booking)

    demand = [{key: 0 for key in ITEMS_ORDER} for _ in days]
    plan = []
    for i, day in enumerate(days):
        turnover: set[str] = set()
        stayover: set[str] = set()
        for room in rooms:
            number = room["room_no"]
            if number not in types:
                continue
            if i == 0 and room["status"] == "dirty":
                turnover.add(number)
            reservations = stays.get(number, [])
            # Imported occupancy may lack a departure date or an associated booking.
            if room["status"] == "occupied" and not any(b["status"] == "checked_in" for b in reservations):
                stayover.add(number)
            for bk in reservations:
                start, end = bk["check_in"], bk["check_out"]
                if bk["status"] == "checked_in":
                    if day == (bk.get("arrived_on") or start) or (end and day == max(end, days[0])):
                        turnover.add(number)
                    elif not end or day < end:
                        stayover.add(number)
                elif not end or end > days[0]:
                    # A delayed arrival is still possible until the booking expires.
                    expected = max(start or days[0], days[0])
                    if day in (expected, end):
                        turnover.add(number)
                    elif end and expected < day < end:
                        stayover.add(number)
        stayover.difference_update(turnover)
        plan.append({"date": day, "turnovers": len(turnover), "stayovers": len(stayover)})
        for quota, numbers in enumerate((turnover, stayover)):
            for number in numbers:
                for key, count in zip(ITEMS_ORDER, QUOTAS[types[number]][quota], strict=True):
                    demand[i][key] += count

    rows = []
    for inv in inventory:
        stock, safety, bias = inv["stock"], inv["safety"], inv["daily_bias"]
        base = [d[inv["item"]] for d in demand]
        daily = [max(0, n + bias) for n in base]
        needed = max(0, sum(daily) + safety - stock)
        rows.append({
            **inv, "base_demand": base, "daily_demand": daily, "day1_demand": daily[0],
            "day2_demand": daily[1], "day3_demand": daily[2], "demand_3d": sum(daily),
            "replenish_qty": needed, "status": "shortage" if needed else "ok",
            "shortage_date": next((day for i, day in enumerate(days) if stock - sum(daily[:i+1]) < safety), None),
        })
    return rows, plan
