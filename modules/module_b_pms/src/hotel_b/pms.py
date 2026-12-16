"""Read-only hotel data contract. Only allowlisted, masked fields leave this module."""

import json
import unicodedata
from datetime import date, timedelta
from pathlib import Path


_NAMES = json.loads((Path(__file__).parent / "data" / "surnames.json").read_text(encoding="utf-8"))
_PREFIXES = sorted(_NAMES["family_first"], key=len, reverse=True)
_SUFFIXES = sorted(_NAMES["family_last"], key=len, reverse=True)


def _surname(name: str) -> str:
    """Only infer a family name from recognizable formats, never from length alone."""
    if name.endswith("**"):
        family = name[:-2]
        if family in _PREFIXES or family in _SUFFIXES:
            return family
        return ""
    if name.count(",") == 1:
        family, given = name.split(",")
        return family.strip() if given.strip() else ""
    first, _, remainder = name.partition(" ")
    if first in _PREFIXES and remainder and remainder.isalpha():
        return first
    if name.isalpha():
        for family in _PREFIXES:
            if name.startswith(family) and len(name) > len(family):
                return family
    for family in _SUFFIXES:
        if name.casefold().endswith(" " + family.casefold()):
            return family
    return ""


def masked_name(value: str = "", *, family_name: str | None = None) -> str:
    """Use the PMS family-name field first. Never return an unrecognized full name."""
    name = unicodedata.normalize("NFC", " ".join((value or "").split()))
    family = " ".join((family_name or "").split()) or _surname(name)
    family = unicodedata.normalize("NFC", family)
    if not family or not family[0].isalpha():
        return "***"
    if any(not (ch.isalpha() or unicodedata.category(ch).startswith("M")
                or ch in " -'\u2019\u00b7") for ch in family):
        return "***"
    return family + "**"


def period(row) -> tuple[str, str]:
    return (row["check_in_date"] + "T" + row["check_in_time"],
            row["check_out_date"] + "T" + row["check_out_time"])


def normalize_order(row: dict) -> dict:
    """Keep provider-only fields (including unmasked names) out of business data."""
    return {
        "order_id": row["order_id"],
        "guest_name": masked_name(row.get("guest_name"), family_name=row.get("family_name")),
        "room_no": None if row["status"] == "C" else row["room_no"],
        "room_type": row["room_type"],
        "status": row["status"],
        "is_vip": bool(row["is_vip"]),
        "booked_on": row["booked_on"],
        "check_in_date": row["check_in_date"],
        "check_out_date": row["check_out_date"],
        "check_in_time": row["check_in_time"],
        "check_out_time": row["check_out_time"],
    }


def orders(conn, order_id: str | None = None) -> list[dict]:
    query = """
        SELECT o.order_id, o.guest_name, o.room_no, o.room_type, o.status,
               o.is_vip, o.booked_on, o.check_in_date, o.check_out_date,
               o.check_in_time, o.check_out_time
        FROM orders o
    """
    if order_id is not None:
        query += " WHERE order_id=?"
    rows = conn.execute(query, () if order_id is None else (order_id,))
    return [normalize_order(dict(row)) for row in rows]


def rooms(conn, now) -> list[dict]:
    stamp = now.strftime("%Y-%m-%dT%H:%M")
    rows = conn.execute("""
        SELECT room_no, room_type,
            CASE WHEN EXISTS (SELECT 1 FROM orders o WHERE o.room_no=r.room_no
                              AND o.status='I') THEN 'occupied'
                 WHEN EXISTS (SELECT 1 FROM orders o WHERE o.room_no=r.room_no
                              AND o.status='R' AND check_in_date||'T'||check_in_time<=?
                              AND check_out_date||'T'||check_out_time>?) THEN 'reserved'
                 ELSE 'available' END AS state
        FROM rooms r ORDER BY room_no
    """, (stamp, stamp))
    return [dict(row) for row in rows]


def calendar(conn, now, first: date) -> dict:
    start = first.isoformat()
    end = (first + timedelta(days=7)).isoformat()
    stamp = now.strftime("%Y-%m-%dT%H:%M")
    current = {r["room_no"]: dict(r, stays=[]) for r in rooms(conn, now)}
    pending = []
    rows = conn.execute("""
        SELECT order_id, status, room_no, room_type, check_in_date,
               check_in_time, check_out_date, check_out_time
        FROM orders WHERE status!='C'
        ORDER BY check_in_date, check_in_time, order_id
    """)
    for row in rows:
        begin, finish = period(row)
        visible = begin < end + "T00:00" and finish > start + "T00:00"
        entry = dict(order_id=row["order_id"], status=row["status"], start=begin, end=finish)
        if row["room_no"]:
            if visible or row["status"] == "I" or (row["status"] == "R" and finish > stamp):
                current[row["room_no"]]["stays"].append(entry)
        elif visible and row["status"] == "R" and finish > stamp:
            pending.append(dict(entry, room_type=row["room_type"]))
    return dict(today=now.date().isoformat(), now=stamp, start=start, end=end,
                rooms=list(current.values()), unassigned=pending)


def occupancy(day: date, bookings: list[dict], total: int) -> dict:
    today = day.isoformat()
    active = [o for o in bookings if o["status"] == "I"]
    future = {}
    for offset in (1, 2, 3):
        target = (day + timedelta(days=offset)).isoformat()
        future[target] = sum(o["status"] == "R" and o["check_in_date"] == target for o in bookings)
    return {
        "date": today, "total": total, "occupied": len(active),
        "occupancy_rate": round(100 * len(active) / total, 1) if total else 0,
        "stayovers": sum(o["check_in_date"] < today < o["check_out_date"] for o in active),
        "checked_out": sum(o["status"] == "O" and o["check_out_date"] == today for o in bookings),
        "bookings": future,
    }
