"""Three-day housekeeping demand and next-day replenishment."""

import json
from datetime import date, timedelta
from fractions import Fraction
from math import ceil
from pathlib import Path
from sqlite3 import Connection


CALENDAR = json.loads((Path(__file__).parent / "data" / "calendar.zh.json").read_text(encoding="utf-8"))
ITEMS = (
    "water", "dental", "slippers", "shampoo", "wash", "paper",
    "comb", "shower_cap", "shaving_kit", "child_dental", "child_slippers", "coffee", "tea",
)
# Full turnover and daily stayover quotas, both in ITEMS order.
QUOTAS = {
    "king":   ((2, 2, 2, 1, 1, 1, 1, 1, 1, 0, 0, 2, 2),
               (1, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)),
    "twin":   ((2, 2, 2, 1, 1, 1, 1, 1, 1, 0, 0, 2, 2),
               (1, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)),
    "family": ((3, 3, 3, 2, 2, 2, 1, 1, 1, 1, 1, 2, 2),
               (2, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 1, 1)),
    "suite":  ((4, 4, 4, 2, 2, 2, 2, 2, 1, 0, 0, 4, 4),
               (2, 0, 0, 1, 1, 1, 0, 0, 0, 0, 0, 2, 2)),
}


def seed_supplies(conn: Connection, today: date) -> None:
    # Item, stock, safety stock, typical daily quota, observed daily deviation.
    samples = [
        ("water", 20, 20, 40, 4),
        ("dental", 36, 10, 20, 1),
        ("slippers", 120, 10, 20, -1),
        ("shampoo", 15, 5, 25, 0),
        ("wash", 110, 5, 25, 1),
        ("paper", 50, 10, 25, 2),
        ("comb", 20, 5, 10, 0),
        ("shower_cap", 12, 4, 10, -1),
        ("shaving_kit", 35, 5, 10, -2),
        ("child_dental", 4, 2, 3, 0),
        ("child_slippers", 10, 2, 3, 0),
        ("coffee", 30, 10, 40, 2),
        ("tea", 75, 10, 40, 0),
    ]
    # Seed history only once, when a supply is first added to the inventory.
    existing = {row[0] for row in conn.execute("SELECT item FROM inventory")}
    for item, stock, safety, quota, bias in samples:
        if item in existing:
            continue
        conn.execute("INSERT INTO inventory(item, stock, safety) VALUES (?, ?, ?)",
                     (item, stock, safety))
        for offset, change in enumerate((-2, -1, 0, 1, 3, 1, -2), start=1):
            day = (today - timedelta(days=offset)).isoformat()
            expected = quota + change
            conn.execute("INSERT INTO history(day, item, actual, theoretical) VALUES (?, ?, ?, ?)",
                         (day, item, expected + bias, expected))


def _workload(orders: list[dict], day: str) -> tuple[dict, list[int]]:
    arrivals, departures, stays = [], [], []
    for order in orders:
        if order["status"] not in ("R", "I"):
            continue
        start, end = order["check_in_date"], order["check_out_date"]
        if start == day:
            arrivals.append(order)
        elif end == day:
            departures.append(order)
        elif start < day < end:
            stays.append(order["room_type"])

    # Count every booking even when its room is unknown. Estimate same-day
    # reuse only when type, fixed room numbers and turnover time permit it.
    turnovers = [order["room_type"] for order in departures]
    free = sorted(departures, key=lambda o: (o["room_no"] is None, o["check_out_time"]))
    for arrival in sorted(arrivals, key=lambda o: (o["room_no"] is None, o["check_in_time"])):
        for leaving in free:
            if leaving["room_type"] != arrival["room_type"]:
                continue
            if leaving["room_no"] and arrival["room_no"] and leaving["room_no"] != arrival["room_no"]:
                continue
            if leaving["check_out_time"] <= arrival["check_in_time"]:
                free.remove(leaving)
                break
        else:
            turnovers.append(arrival["room_type"])
    kits = [QUOTAS[kind][0] for kind in turnovers]
    kits.extend(QUOTAS[kind][1] for kind in stays)
    counts = {
        "date": day, "arrivals": len(arrivals), "departures": len(departures),
        "turnovers": len(turnovers), "stayovers": len(stays),
    }
    return counts, [sum(kit[i] for kit in kits) for i in range(len(ITEMS))]


def day_info(day: date, holiday_factor: float) -> dict:
    schedule = CALENDAR["years"].get(str(day.year))
    key = day.isoformat()[5:]
    kind = "weekend" if day.weekday() >= 5 else "workday"
    if schedule and key in schedule["makeup"]:
        kind = "makeup"
    label = CALENDAR["labels"][kind]
    if schedule:
        for start, end, name in schedule["holidays"]:
            if start <= key <= end:
                kind, label = "holiday", name
                break
    return {
        "weekday": CALENDAR["weekdays"][day.weekday()],
        "day_type": kind,
        "day_label": label,
        "calendar_known": schedule is not None,
        "holiday_factor": holiday_factor if kind in ("weekend", "holiday") else 1,
    }


def forecast(conn: Connection, today: date, orders: list[dict], holiday_factor: float) -> dict:
    days, quotas = [], []
    for offset in (1, 2, 3):
        target = today + timedelta(days=offset)
        day, totals = _workload(orders, target.isoformat())
        days.append(day | day_info(target, holiday_factor))
        quotas.append(totals)

    rows = conn.execute("""
        SELECT i.item, i.stock, i.safety, COUNT(h.day) AS days,
               SUM(h.actual) AS actual, SUM(h.theoretical) AS theoretical
        FROM inventory i LEFT JOIN history h
          ON i.item = h.item AND h.day >= ? AND h.day < ?
        GROUP BY i.item
    """, ((today - timedelta(days=7)).isoformat(), today.isoformat()))
    inventory = {row["item"]: row for row in rows}

    # Keep exact ratios through the final ceiling, including the holiday uplift.
    uplifts = [Fraction(str(day["holiday_factor"])) for day in days]
    items = []
    for i, item in enumerate(ITEMS):
        row = inventory[item]
        factor = 1
        if row["days"] == 7 and row["theoretical"]:
            factor = Fraction(row["actual"], row["theoretical"])
        base = [daily[i] for daily in quotas]
        demand = [ceil(count * factor * uplift) for count, uplift in zip(base, uplifts)]
        stock, safety = row["stock"], row["safety"]
        remaining, shortage = stock, None
        for day, needed in zip(days, demand):
            remaining -= needed
            if remaining < 0 and shortage is None:
                shortage = day["date"]
        if stock < demand[0]:
            level = "urgent"
        elif remaining < safety:
            level = "watch"
        else:
            level = "normal"
        items.append({
            "item": item, "stock": stock, "safety": safety, "factor": float(factor),
            "base": base, "demand": demand, "level": level, "shortage_date": shortage,
            "suggested": max(0, demand[0] + safety - stock),
        })
    return {"days": days, "items": items}
