"""One-day-ahead, per-item evaluation of independently issued guestroom supplies."""

from __future__ import annotations

from datetime import date, timedelta
import sqlite3

from .bom import catalog_bom
from .errors import PmsValidationError
from .supply import EWMA_MIN_DAYS, next_factor


def save_tomorrow(conn: sqlite3.Connection, source: str, today: date, forecast: list[dict]) -> None:
    """Only reconciliation writes a projection. Opening a chart never changes a forecast."""
    target = (today + timedelta(days=1)).isoformat()
    conn.execute(
        "DELETE FROM pms_forecast_history WHERE source_mode=? AND day=? "
        "AND item IN (SELECT item FROM pms_inventory WHERE active=0)", (source, target),
    )
    records = []
    for row in forecast:
        baseline = row["manual_base"][1]
        stage = ("disabled" if not row["ewma_enabled"] else
                 "warming" if row["ewma_samples"] < row["ewma_min_days"] else "ready")
        adjusted = baseline + row["ewma_applied"][1] if stage == "ready" else None
        records.append((source, target, row["item"], baseline, adjusted, stage))
    conn.executemany(
        "INSERT INTO pms_forecast_history(source_mode,day,item,baseline,calibrated,stage) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(source_mode,day,item) DO UPDATE SET baseline=excluded.baseline, "
        "calibrated=excluded.calibrated,stage=excluded.stage "
        "WHERE baseline<>excluded.baseline OR calibrated IS NOT excluded.calibrated OR stage<>excluded.stage",
        records,
    )


def _ledger(conn: sqlite3.Connection, source: str, item: str, start: date, today: date) -> list[dict]:
    args = source, item, start.isoformat(), today.isoformat()
    plans = {r["day"]: r for r in conn.execute(
        "SELECT day,baseline,calibrated,stage FROM pms_forecast_history "
        "WHERE source_mode=? AND item=? AND day>=? AND day<?", args)}
    usage = {r["day"]: r for r in conn.execute(
        "SELECT day,issued,excluded,sealed FROM pms_daily_usage "
        "WHERE source_mode=? AND item=? AND day>=? AND day<?", args)}
    result = []
    for i in range((today - start).days):
        day = (start + timedelta(days=i)).isoformat()
        plan, actual = plans.get(day), usage.get(day)
        if not plan:
            status = "no_snapshot"
        elif not actual or not actual["issued"]:
            status = "unrecorded"
        elif not actual["sealed"]:
            status = "unsealed"
        elif actual["excluded"]:
            status = "excluded"
        else:
            status = plan["stage"]
        result.append({
            "day": day, "baseline": plan["baseline"] if plan else None,
            "calibrated": plan["calibrated"] if plan else None,
            "issued": actual["issued"] if actual and actual["sealed"] else None, "status": status,
        })
    return result


def _example(today: date, inventory: dict) -> list[dict]:
    """Deterministic mock-only replay. Day D's projection can use issues through D-2."""
    item = inventory["item"]
    quotas = [
        catalog_bom([inventory], room, scenario).get(item, 0)
        for room in ("twin", "family", "suite") for scenario in ("stayover", "pre_arrival")
    ]
    if not any(quotas):
        return []
    factor = None
    previous = None
    result = []
    for i in range(30 + EWMA_MIN_DAYS + 1):
        day = today - timedelta(days=30 + EWMA_MIN_DAYS + 1 - i)
        weekend = day.weekday() in (4, 5)
        rooms = (83 + (i * 17 % 33) + 23 * weekend, 13 + (i * 11 % 19) + 7 * weekend,
                 3 + i % 3, 1 + i % 2, 4 + i % 2, 1 + i % 3)
        baseline = sum(q * n for q, n in zip(quotas, rooms, strict=True))
        adjusted = int(baseline * factor + 0.5) if factor is not None else None
        # Complete yesterday only after freezing today's prior-day forecast.
        if previous:
            factor = next_factor(*previous, factor)
        variation = (1.16, 1.08, 1.24, 0.99, 1.13, 1.21, 1.11, 1.18, 1.03, 1.25, 1.15)
        issued = int(baseline * variation[i % len(variation)] + 0.5)
        previous = (baseline, issued)
        if i >= EWMA_MIN_DAYS + 1:
            result.append({"day": day.isoformat(), "baseline": baseline, "calibrated": adjusted,
                           "issued": issued, "status": "ready"})
    return result


def validation_report(conn: sqlite3.Connection, source: str, item: str, today: date, *,
                      days: int, example: bool, allow_example: bool, simulation: bool = False) -> dict:
    if days not in (7, 14, 30) and not (simulation and not example and days == 90):
        raise PmsValidationError("INVALID_WINDOW", "请选择近 7、14、30 或 90 天" if simulation else "请选择近 7、14 或 30 天")
    if example and not allow_example:
        raise PmsValidationError("EXAMPLE_DISABLED", "仅模拟模式可查看示例回测", http_status=403)
    inventory = conn.execute("SELECT * FROM pms_inventory WHERE item=? AND active=1", (item,)).fetchone()
    if not inventory:
        raise PmsValidationError("UNKNOWN_ITEM", "找不到该耗材", http_status=404)
    start = today - timedelta(days=days)
    rows = (_example(today, dict(inventory))[-days:] if example else
            _ledger(conn, source, item, start, today))
    matched = [row for row in rows if row["status"] == "ready"]
    recorded = [row for row in rows if row["status"] in {"ready", "warming", "disabled"}]

    def errors(field: str, observations: list[dict]) -> dict:
        total = sum(r["issued"] for r in observations)
        absolute = sum(abs(r[field] - r["issued"]) for r in observations)
        return {
            "wape": round(100 * absolute / total, 4) if total else None,
            "mae": round(absolute / len(observations), 2) if observations else None,
        }

    return {
        "item": item, "example": example, "days": days, "start": start.isoformat(),
        "end": (today - timedelta(days=1)).isoformat(), "matched_days": len(matched),
        "baseline": errors("baseline", matched), "calibrated": errors("calibrated", matched),
        "all_baseline": {"days": len(recorded), **errors("baseline", recorded)}, "daily": rows,
    }
