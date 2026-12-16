"""Local fixtures and simulated PMS events. No calls to a hotel or robot."""

import json
import sqlite3
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, Field, StrictInt, model_validator

from . import bookings, pms, tasks
from .forecast import seed_supplies


_SAMPLES = json.loads((Path(__file__).parent / "data" / "sample_names.json").read_text(encoding="utf-8"))
_RATES = {"king": 39800, "twin": 42800, "family": 57800, "suite": 89800}


@contextmanager
def transaction(path: Path, *, write=False):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        with conn:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
    finally:
        conn.close()


def initialize(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with transaction(path, write=True) as conn:
        for definition in (
            "rooms(room_no TEXT PRIMARY KEY, room_type TEXT)",
            """orders(order_id TEXT PRIMARY KEY, guest_name TEXT, room_no TEXT, room_type TEXT NOT NULL,
                      status TEXT, is_vip INTEGER, booked_on TEXT, check_in_date TEXT,
                      check_out_date TEXT,
                      check_in_time TEXT NOT NULL, check_out_time TEXT NOT NULL)""",
            """order_details(order_id TEXT PRIMARY KEY REFERENCES orders(order_id),
                      full_name TEXT NOT NULL, phone TEXT NOT NULL, document_type TEXT NOT NULL,
                      document_no TEXT NOT NULL, guest_count INTEGER NOT NULL, channel TEXT NOT NULL,
                      nightly_rate_cents INTEGER NOT NULL, payment_method TEXT NOT NULL,
                      payment_status TEXT NOT NULL, notes TEXT NOT NULL, booked_at TEXT NOT NULL)""",
            "events(event_id TEXT PRIMARY KEY, request TEXT, order_id TEXT)",
            """tasks(task_id TEXT PRIMARY KEY, event_id TEXT UNIQUE, order_id TEXT,
                     kind TEXT, target TEXT, room_no TEXT, status TEXT, created_at TEXT,
                     claimed_at TEXT, expires_at TEXT, received_at TEXT, claim_token TEXT)""",
            "inventory(item TEXT PRIMARY KEY, stock INTEGER, safety INTEGER)",
            "history(day TEXT, item TEXT, actual INTEGER, theoretical INTEGER, PRIMARY KEY(day,item))",
        ):
            conn.execute("CREATE TABLE IF NOT EXISTS " + definition)
        if "room_type" not in {row["name"] for row in conn.execute("PRAGMA table_info(orders)")}:
            conn.execute("ALTER TABLE orders ADD COLUMN room_type TEXT")
            conn.execute("ALTER TABLE orders ADD COLUMN check_in_time TEXT NOT NULL DEFAULT '14:00'")
            conn.execute("ALTER TABLE orders ADD COLUMN check_out_time TEXT NOT NULL DEFAULT '12:00'")
            conn.execute("""UPDATE orders SET room_type=(
                SELECT room_type FROM rooms WHERE rooms.room_no=orders.room_no)""")
            if conn.execute("SELECT 1 FROM orders WHERE room_type IS NULL").fetchone():
                raise ValueError("Cannot migrate an order without a known room type")
            conn.execute("UPDATE orders SET room_no=NULL WHERE status='R' AND arrived=0")
            conn.execute("""UPDATE orders SET check_in_time=check_out_time
                            WHERE status='O' AND check_in_date=check_out_date""")
        if not conn.execute("SELECT 1 FROM rooms").fetchone():
            reset(conn)
        else:
            _fill_missing_details(conn)
            seed_supplies(conn, tasks.now().date())


def set_stock(conn, item: str, stock: int) -> None:
    conn.execute("UPDATE inventory SET stock=? WHERE item=?", (stock, item))


def _sample_details(order_id: str, room_type: str, status: str, booked_on: str):
    n = int(order_id[4:])
    sample = (n - 1) % len(_SAMPLES)
    passport = sample in (5, 11, 18, 30)
    paid = status in ("I", "O")
    channel = ("frontdesk", "phone", "ctrip", "meituan", "other")[sample % 5]
    data = {
        "full_name": _SAMPLES[sample],
        "phone": f"100{n:08d}",
        "document_type": "passport" if passport else "id_card",
        "document_no": f"TEST{n:08d}" if passport else f"00000019900101{n % 10000:04d}",
        "guest_count": 3 if room_type == "family" else 2,
        "channel": channel,
        "nightly_rate_cents": _RATES[room_type],
        "payment_method": "online" if paid else "unset",
        "payment_status": "paid" if paid else "unpaid",
        "notes": "",
    }
    if n <= len(_SAMPLES):
        booked_at = f"{booked_on}T{9 + n // 5:02d}:{n:02d}:{n:02d}+08:00"
    else:
        booked_at = booked_on + "T" + tasks.now().timetz().isoformat(timespec="seconds")
    return data, booked_at


def _fill_missing_details(conn):
    # Existing local orders have only masked names. Keep those rows and all events intact.
    rows = conn.execute("""
        SELECT o.order_id, o.room_type, o.status, o.booked_on FROM orders o
        LEFT JOIN order_details d USING (order_id)
        WHERE d.order_id IS NULL
    """).fetchall()
    for row in rows:
        data, booked_at = _sample_details(**dict(row))
        bookings.insert_details(conn, row["order_id"], data, booked_at)


def _add_order(conn, room_type: str, status: str, booked: date, start: date, end: date,
               vip=False, room=None) -> str:
    order_id = bookings.next_order_id(conn)
    data, booked_at = _sample_details(order_id, room_type, status, booked.isoformat())
    arrival = min("14:00", tasks.now().strftime("%H:%M")) if status == "I" and start == tasks.now().date() else "14:00"
    data.update(room_type=room_type, room_no=room, is_vip=vip, check_in_date=start.isoformat(),
                check_out_date=end.isoformat(), check_in_time=arrival, check_out_time="12:00")
    bookings.insert_order(conn, order_id, data, booked_at, status)
    return order_id


def reset(conn):
    for table in ("tasks", "events", "order_details", "orders", "rooms", "inventory", "history"):
        conn.execute("DELETE FROM " + table)
    today = tasks.now().date()
    types = ("king", "twin", "family", "suite", "king", "twin", "king", "family", "twin", "king")
    rooms = [f"{floor:02d}{n:02d}" for floor in (8, 9, 10) for n in range(1, 11)]
    conn.executemany("INSERT INTO rooms VALUES(?,?)",
                     [(room, types[i % 10]) for i, room in enumerate(rooms)])

    def seed(n, status, start, end, vip=False):
        _add_order(conn, types[(n - 1) % 10], status, today - timedelta(days=6),
                   today + timedelta(days=start), today + timedelta(days=end), vip,
                   rooms[n - 1] if status in ("I", "O") else None)

    for n in range(1, 5):
        seed(n, "R", 0, 2 if n <= 2 else 3, n in (1, 3))
    for n in range(5, 25):
        seed(n, "I", -2 if n <= 22 else 0, 1 + (n - 5) // 5)
    for n in range(25, 28):
        seed(n, "O", -2, 0)
    seed(28, "C", 0, 2)
    for offset, numbers in [(1, (6, 25, 26, 27)), (2, (11, 28, 2)), (3, (16, 7))]:
        for n in numbers:
            seed(n, "R", offset, offset + 2)
    seed_supplies(conn, today)


class Input(BaseModel, extra="forbid"):
    pass


class OrderEvent(Input):
    type: Literal["start_check_in", "check_in", "extend", "check_out", "cancel"]
    event_id: UUID
    order_id: str = Field(pattern=r"^ORD-[0-9]{3,8}$")
    room_no: str | None = Field(default=None, pattern=r"^[0-9]{4}$")
    previous_room_no: str | None = Field(default=None, pattern=r"^[0-9]{4}$")

    @model_validator(mode="after")
    def validate_rooms(self):
        supplied = self.model_fields_set & {"room_no", "previous_room_no"}
        if supplied and (self.type != "check_in" or len(supplied) != 1
                         or not (self.room_no or self.previous_room_no)):
            raise ValueError("Choose a room or confirm the previous assignment at check-in")
        return self


class Reservation(Input):
    type: Literal["reserve"]
    event_id: UUID
    room_type: bookings.RoomType
    day_offset: StrictInt = Field(ge=1, le=3)


def _change_order(conn, now, event: OrderEvent):
    # Local event controls must never act on a booking from an external PMS.
    order = conn.execute("""
        SELECT order_id, room_type, room_no, status, is_vip, check_in_date, check_out_date,
               check_in_time, check_out_time
        FROM orders WHERE order_id=?
    """, (event.order_id,)).fetchone()
    if order is None:
        raise HTTPException(404, "order_not_found")
    order = dict(order)
    oid, kind = order["order_id"], event.type
    day = now.date().isoformat()
    clock = now.strftime("%H:%M")
    required = "I" if kind in ("extend", "check_out") else "R"
    if order["status"] != required:
        raise HTTPException(409, "invalid_status")
    if kind in ("start_check_in", "check_in"):
        start, end = bookings.ready(order, now, "check_in")
        # The greeting is tied to registration, not a room or an order status.
        dispatched = conn.execute("""
            SELECT 1 FROM tasks WHERE order_id=? AND target='reception'
        """, (oid,)).fetchone()
        if not dispatched:
            tasks.dispatch(conn, str(event.event_id),
                           "vip_welcome" if order["is_vip"] else "guide_check_in", order)
        if kind == "start_check_in":
            return bool(dispatched)
        if (event.previous_room_no and event.previous_room_no != order["room_no"]) or (
                event.room_no and order["room_no"]):
            raise HTTPException(409, "assignment_changed")
        room = event.room_no or order["room_no"]
        if not room:
            raise HTTPException(409, "assignment_required")
        bookings.require_room(conn, order, room, start, end)
        bookings.require_capacity(conn, order["room_type"], start, end, oid)
        conn.execute("""UPDATE orders SET status='I',room_no=?,check_in_date=?,check_in_time=?
                        WHERE order_id=?""", (room, day, clock, oid))
    elif kind == "extend":
        end = order["check_out_date"]
        if end == date.max.isoformat():
            raise HTTPException(422, "invalid_dates")
        new_end = (date.fromisoformat(end) + timedelta(days=1)).isoformat()
        start = pms.period(order)[1]
        finish = new_end + "T" + order["check_out_time"]
        if order["room_no"] not in bookings.candidates(conn, order, start, finish):
            raise HTTPException(409, "room_unavailable")
        bookings.require_capacity(conn, order["room_type"], start, finish, oid)
        conn.execute("UPDATE orders SET check_out_date=? WHERE order_id=?", (new_end, oid))
    elif kind == "check_out":
        conn.execute("UPDATE orders SET status='O',check_out_date=?,check_out_time=? WHERE order_id=?",
                     (day, clock, oid))
        tasks.cancel(conn, oid, undelivered_only=True)
        tasks.dispatch(conn, str(event.event_id), "prepare_room", order)
    elif kind == "cancel":
        conn.execute("UPDATE orders SET status='C',room_no=NULL WHERE order_id=?", (oid,))
        tasks.cancel(conn, oid)
    return False


def process(conn, event: OrderEvent | Reservation) -> dict:
    key = str(event.event_id)
    request = event.model_dump_json(exclude={"event_id"}, exclude_none=True)
    previous = conn.execute("SELECT * FROM events WHERE event_id=?", (key,)).fetchone()
    if previous:
        if previous["request"] != request:
            raise HTTPException(409, "event_conflict")
        return {"order_id": previous["order_id"], "duplicate": True}
    now = tasks.now()
    today = now.date()
    if isinstance(event, Reservation):
        start = today + timedelta(days=event.day_offset)
        end = start + timedelta(days=1)
        bookings.require_capacity(conn, event.room_type, start.isoformat() + "T14:00",
                                  end.isoformat() + "T12:00")
        oid = _add_order(conn, event.room_type, "R", today, start, end)
        duplicate = False
    else:
        oid = event.order_id
        duplicate = _change_order(conn, now, event)
    conn.execute("INSERT INTO events VALUES(?,?,?)", (key, request, oid))
    return {"order_id": oid, "duplicate": duplicate}
