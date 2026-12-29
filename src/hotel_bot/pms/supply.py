"""Local purchasing and daily issue observations, scoped to the active PMS ledger."""

from __future__ import annotations

from datetime import date
import sqlite3

from ..db import Database

EWMA_ALPHA = 0.30
EWMA_MIN_DAYS = 3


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
        for row in days:
            if not row["excluded"] and row["planned"] > 0 and row["issued"] > 0:
                ratio = max(0.5, min(1.5, row["issued"] / row["planned"]))
                conn.execute(
                    "UPDATE pms_inventory SET ewma_factor=CASE WHEN ewma_samples=0 THEN ? "
                    "ELSE ? * ? + (1 - ?) * ewma_factor END, ewma_samples=ewma_samples+1, "
                    "ewma_last_day=?, revision=revision+1 WHERE item=?",
                    (ratio, EWMA_ALPHA, ratio, EWMA_ALPHA, row["day"], row["item"]),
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
