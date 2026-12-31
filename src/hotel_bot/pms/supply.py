"""Local purchasing and daily issue observations, scoped to the active PMS ledger."""

from __future__ import annotations

from datetime import date, timedelta
import sqlite3

from ..db import Database
from .errors import PmsValidationError

EWMA_ALPHA = 0.30
EWMA_MIN_DAYS = 3


def next_factor(planned: int, issued: int, previous: float | None) -> float:
    ratio = max(0.5, min(1.5, issued / planned))
    return ratio if previous is None else EWMA_ALPHA * ratio + (1 - EWMA_ALPHA) * previous


def record_usage(conn: sqlite3.Connection, source: str, day: str, item: str, planned: int,
                 issued: int, *, stockout: bool) -> None:
    """Freeze the uncorrected plan on the first independent issue, then aggregate by day."""
    conn.execute(
        "INSERT INTO pms_daily_usage(source_mode,day,item,planned,issued,excluded) VALUES (?,?,?,?,?,?) "
        "ON CONFLICT(source_mode,day,item) DO UPDATE SET issued=issued+excluded.issued, "
        "excluded=max(pms_daily_usage.excluded,excluded.excluded) WHERE sealed=0",
        (source, day, item, planned, issued, int(stockout or not planned)),
    )


def seal_usage(db: Database, source: str, today: date) -> None:
    """Close only finished Beijing business days. No issues means no new observation."""
    with db.transaction(immediate=True) as conn:
        days = conn.execute(
            "SELECT * FROM pms_daily_usage WHERE source_mode=? AND sealed=0 AND day<? ORDER BY day",
            (source, today.isoformat()),
        ).fetchall()
        factors: dict[str, float | None] = {}
        for row in days:
            if not row["excluded"] and row["planned"] > 0 and row["issued"] > 0:
                item = row["item"]
                if item not in factors:
                    current = conn.execute("SELECT ewma_samples,ewma_factor FROM pms_inventory WHERE item=?",
                                           (item,)).fetchone()
                    if current is None:
                        raise ValueError(f"Missing inventory for usage item {item}")
                    factors[item] = current["ewma_factor"] if current["ewma_samples"] else None
                factors[item] = next_factor(row["planned"], row["issued"], factors[item])
                conn.execute(
                    "UPDATE pms_inventory SET ewma_factor=?, ewma_samples=ewma_samples+1, "
                    "ewma_last_day=?, revision=revision+1 WHERE item=?",
                    (factors[item], row["day"], item),
                )
            conn.execute("UPDATE pms_daily_usage SET sealed=1 WHERE source_mode=? AND day=? AND item=?",
                         (source, row["day"], row["item"]))


def inventory_for_day(db: Database, source: str, today: date) -> list[dict]:
    with db.transaction() as conn:
        return [dict(row) for row in conn.execute(
            "SELECT i.*, coalesce(u.issued,0) AS issued_today, u.planned AS ewma_today_plan, "
            "u.excluded AS ewma_today_excluded, last.planned AS ewma_last_plan, last.issued AS ewma_last_issued "
            "FROM pms_inventory i "
            "LEFT JOIN pms_daily_usage u ON u.item=i.item AND u.source_mode=? AND u.day=? "
            "LEFT JOIN pms_daily_usage last ON last.item=i.item AND last.source_mode=? AND last.day=i.ewma_last_day "
            "WHERE i.active=1 ORDER BY i.rowid", (source, today.isoformat(), source),
        )]


def purchase_view(row: sqlite3.Row, day: str) -> dict:
    remaining = row["quantity"] - row["received"] if row["status"] == "open" else 0
    return {**dict(row), "remaining": remaining, "overdue": bool(remaining and row["eta"] < day)}


def list_purchases(db: Database, source: str, today: date, *, history: bool = False) -> list[dict]:
    with db.transaction() as conn:
        orders = conn.execute(
            "SELECT * FROM pms_purchases WHERE source_mode=? AND status='open' ORDER BY eta,id", (source,),
        ).fetchall()
        if history:
            orders.extend(conn.execute(
                "SELECT * FROM pms_purchases WHERE source_mode=? AND status<>'open' "
                "ORDER BY updated_at DESC,id DESC LIMIT 30", (source,),
            ).fetchall())
        return [purchase_view(row, today.isoformat()) for row in orders]


def inventory_history(conn: sqlite3.Connection, item: str, today: date, days: int, *,
                      simulation: bool = False) -> dict:
    """Reconstruct balances from the full local ledger, including quiet days after a known balance."""
    if days not in (7, 14, 30) and not (simulation and days == 90):
        raise PmsValidationError("INVALID_WINDOW", "请选择近 7、14、30 或 90 天" if simulation else "请选择近 7、14 或 30 天")
    current = conn.execute("SELECT stock,safety,revision FROM pms_inventory WHERE item=? AND active=1",
                           (item,)).fetchone()
    if not current:
        raise PmsValidationError("UNKNOWN_ITEM", "找不到该耗材", http_status=404)
    start = today - timedelta(days=days - 1)
    anchor = conn.execute(
        "SELECT stock_after,safety_after FROM pms_inventory_moves WHERE item=? AND ts<? "
        "ORDER BY ts DESC,id DESC LIMIT 1", (item, start.isoformat()),
    ).fetchone()
    # All inventory writes use now_iso() in Beijing time. Order ties by the ledger sequence.
    moves = conn.execute(
        "SELECT ts,operation,stock_before,stock_after,safety_after FROM pms_inventory_moves "
        "WHERE item=? AND ts>=? AND ts<? ORDER BY ts,id",
        (item, start.isoformat(), (today + timedelta(days=1)).isoformat()),
    )
    balance, safety = tuple(anchor) if anchor else (None, None)
    next_move = next(moves, None)
    daily = []
    for index in range(days):
        day = (start + timedelta(days=index)).isoformat()
        row = {"day": day, "received": 0, "issued": 0, "turnover": 0, "adjustment": 0, "moves": 0}
        while next_move and next_move["ts"][:10] == day:
            balance, safety = next_move["stock_after"], next_move["safety_after"]
            delta = balance - next_move["stock_before"]
            operation = next_move["operation"]
            if operation == "receive":
                row["received"] += delta
            elif operation in ("issue", "night_audit"):
                row["issued"] -= delta
            elif operation == "checkout_deduct":
                row["turnover"] -= delta
            else:
                row["adjustment"] += delta
            row["moves"] += 1
            next_move = next(moves, None)
        if day == today.isoformat():
            balance, safety = current["stock"], current["safety"]
        daily.append({**row, "stock": balance, "safety": safety})
    return {"item": item, "revision": current["revision"], "days": days, "daily": daily}
