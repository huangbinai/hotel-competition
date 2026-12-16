"""Local front-desk bookings. Call within the caller's database transaction."""

import re
from datetime import date
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field, StrictBool, StrictInt

from . import pms, tasks


RoomType = Literal["king", "twin", "family", "suite"]


class Booking(BaseModel, extra="forbid", str_strip_whitespace=True, hide_input_in_errors=True):
    full_name: str = Field(min_length=1, max_length=80)
    phone: str
    document_type: Literal["id_card", "passport", "other"]
    document_no: str
    is_vip: StrictBool
    room_type: RoomType
    guest_count: StrictInt = Field(ge=1, le=10)
    check_in_date: str
    check_out_date: str
    check_in_time: str
    check_out_time: str
    channel: Literal["frontdesk", "phone", "ctrip", "meituan", "other"]
    nightly_rate_cents: StrictInt = Field(ge=0, le=99999999)
    payment_method: Literal["unset", "cash", "wechat", "alipay", "card", "online"]
    payment_status: Literal["unpaid", "paid", "refunded"]
    notes: str = Field(max_length=500)


def validate_dates(start, end, arrival, departure, today):
    try:
        for value in (start, end):
            if date.fromisoformat(value).isoformat() != value:
                raise ValueError
    except ValueError:
        raise HTTPException(422, "invalid_dates") from None
    if end <= start or start < today or not all(
            re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock) for clock in (arrival, departure)):
        raise HTTPException(422, "invalid_dates")


def _overlaps(conn, start, end, exclude_id):
    """Use planned departures for advance allocations, but never release overdue stays."""
    now = tasks.now().strftime("%Y-%m-%dT%H:%M")
    rows = conn.execute("""
        SELECT room_no,room_type,status,check_in_date,check_in_time,check_out_date,check_out_time
        FROM orders WHERE status IN ('R','I') AND order_id IS NOT ?
    """, (exclude_id,))
    for row in rows:
        begin, finish = pms.period(row)
        if row["status"] == "I":
            begin = min(begin, now)
            if finish <= now:
                finish = end
        if begin < end and start < finish:
            yield row["room_type"], row["room_no"], max(begin, start), min(finish, end)


def availability(conn, start, end, exclude_id=None):
    """Respect both peak demand and rooms already fixed for part of the stay."""
    capacity = dict(conn.execute("SELECT room_type, COUNT(*) FROM rooms GROUP BY room_type"))
    changes = {kind: [] for kind in capacity}
    blocked = {kind: set() for kind in capacity}
    for kind, number, begin, finish in _overlaps(conn, start, end, exclude_id):
        changes[kind].extend(((begin, 1), (finish, -1)))
        if number:
            blocked[kind].add(number)
    for kind, points in changes.items():
        used = peak = 0
        # At an equal timestamp a departure (-1) precedes an arrival (+1).
        for _, delta in sorted(points):
            used += delta
            peak = max(peak, used)
        capacity[kind] = max(0, capacity[kind] - max(peak, len(blocked[kind])))
    return capacity


def require_capacity(conn, room_type, start, end, exclude_id=None):
    if not availability(conn, start, end, exclude_id).get(room_type):
        raise HTTPException(409, "room_type_full")


def candidates(conn, order, start, end):
    busy = {number for _, number, _, _ in _overlaps(conn, start, end, order["order_id"])}
    rows = conn.execute("SELECT room_no FROM rooms WHERE room_type=? ORDER BY room_no",
                        (order["room_type"],))
    return [row["room_no"] for row in rows if row["room_no"] not in busy]


def ready(order, now, mode):
    if order["status"] != "R":
        raise HTTPException(409, "invalid_status")
    start, end = pms.period(order)
    stamp = now.strftime("%Y-%m-%dT%H:%M")
    if stamp >= end or (mode == "check_in" and order["check_in_date"] > stamp[:10]):
        raise HTTPException(409, "not_due_today")
    return (stamp if mode == "check_in" else start), end


def room_options(conn, order_id, mode):
    orders = pms.orders(conn, order_id)
    if not orders:
        raise HTTPException(404, "order_not_found")
    order = orders[0]
    start, end = ready(order, tasks.now(), mode)
    rooms = candidates(conn, order, start, end)
    if not availability(conn, start, end, order_id).get(order["room_type"]):
        rooms = []
    return {key: order[key] for key in (
        "order_id", "room_no", "room_type", "check_in_date", "check_in_time",
        "check_out_date", "check_out_time"
    )} | {"rooms": [room for room in rooms if room != order["room_no"]]}


def require_room(conn, order, room_no, start, end):
    room = conn.execute("SELECT room_type FROM rooms WHERE room_no=?", (room_no,)).fetchone()
    if not room:
        raise HTTPException(404, "room_not_found")
    if room["room_type"] != order["room_type"]:
        raise HTTPException(409, "room_type_mismatch")
    if room_no not in candidates(conn, order, start, end):
        raise HTTPException(409, "room_unavailable")


def assign(conn, order_id, room_no, previous_room_no):
    # Read the assignment and check it again inside the same write transaction.
    matches = pms.orders(conn, order_id)
    if not matches:
        raise HTTPException(404, "order_not_found")
    order = matches[0]
    if order["status"] != "R":
        raise HTTPException(409, "invalid_status")
    if previous_room_no != order["room_no"] or room_no == previous_room_no:
        raise HTTPException(409, "assignment_changed")
    if room_no:
        start, end = ready(order, tasks.now(), "assign")
        require_room(conn, order, room_no, start, end)
        require_capacity(conn, order["room_type"], start, end, order_id)
    conn.execute("UPDATE orders SET room_no=? WHERE order_id=?", (room_no, order_id))
    return pms.orders(conn, order_id)[0]


def _validate(conn, body: Booking, today: str, previous: dict | None = None) -> dict:
    data = body.model_dump()
    if previous:
        if previous["status"] in ("O", "C"):
            raise HTTPException(409, "order_read_only")
        if previous["status"] == "I":
            locked = ("is_vip", "room_type", "check_in_date", "check_out_date",
                      "check_in_time", "check_out_time", "channel", "nightly_rate_cents")
            if any(previous[key] != data[key] for key in locked):
                raise HTTPException(409, "booking_locked")

    if not re.fullmatch(r"1[0-9]{10}|\+[1-9][0-9]{6,14}", body.phone):
        raise HTTPException(422, "invalid_phone")
    if body.document_type == "id_card":
        if not re.fullmatch(r"[0-9]{17}[0-9Xx]", body.document_no):
            raise HTTPException(422, "invalid_document")
        data["document_no"] = body.document_no.upper()
    elif not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{3,31}", body.document_no):
        raise HTTPException(422, "invalid_document")

    if not previous or previous["status"] == "R":
        validate_dates(body.check_in_date, body.check_out_date, body.check_in_time,
                       body.check_out_time, today)
        if previous and previous["room_no"]:
            if body.room_type != previous["room_type"]:
                raise HTTPException(409, "room_type_mismatch")
            require_room(conn, previous, previous["room_no"], *pms.period(data))
        require_capacity(conn, body.room_type, *pms.period(data), previous and previous["order_id"])
    return data


def detail(conn, order_id: str) -> dict:
    row = conn.execute("""
        SELECT d.*, o.room_no, o.room_type, o.status, o.is_vip,
               o.check_in_date, o.check_out_date, o.check_in_time, o.check_out_time
        FROM orders o JOIN order_details d USING (order_id)
        WHERE o.order_id=?
    """, (order_id,)).fetchone()
    if row is None:
        raise HTTPException(404, "order_not_found")
    # Read live dates so that extensions and early departures update the total.
    days = date.fromisoformat(row["check_out_date"]) - date.fromisoformat(row["check_in_date"])
    nights = max(1, days.days)
    return dict(row, is_vip=bool(row["is_vip"]),
                room_no=None if row["status"] == "C" else row["room_no"],
                nights=nights, total_cents=nights * row["nightly_rate_cents"])


def next_order_id(conn) -> str:
    number = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] + 1
    return f"ORD-{number:03d}"


def insert_details(conn, order_id, data, booked_at):
    conn.execute("""
        INSERT INTO order_details(order_id, full_name, phone, document_type, document_no,
            guest_count, channel, nightly_rate_cents, payment_method, payment_status, notes, booked_at)
        VALUES(:order_id, :full_name, :phone, :document_type, :document_no,
            :guest_count, :channel, :nightly_rate_cents, :payment_method, :payment_status, :notes, :booked_at)
    """, dict(data, order_id=order_id, booked_at=booked_at))


def insert_order(conn, order_id, data, booked_at, status="R"):
    conn.execute("""
        INSERT INTO orders(order_id, guest_name, room_type, room_no, status, is_vip, booked_on,
                           check_in_date, check_out_date, check_in_time, check_out_time)
        VALUES(:order_id, :guest_name, :room_type, :room_no, :status, :is_vip, :booked_on,
               :check_in_date, :check_out_date, :check_in_time, :check_out_time)
    """, dict(data, order_id=order_id, room_no=data.get("room_no"), guest_name=pms.masked_name(data["full_name"]),
              status=status, booked_on=booked_at[:10]))
    insert_details(conn, order_id, data, booked_at)


def create(conn, body: Booking) -> dict:
    now = tasks.now()
    data = _validate(conn, body, now.date().isoformat())
    order_id = next_order_id(conn)
    booked_at = now.isoformat(timespec="seconds")
    insert_order(conn, order_id, data, booked_at)
    return detail(conn, order_id)


def update(conn, order_id: str, body: Booking) -> dict:
    previous = detail(conn, order_id)
    today = tasks.now().date().isoformat()
    data = _validate(conn, body, today, previous)
    data["order_id"] = order_id
    conn.execute("""
        UPDATE orders SET guest_name=:guest_name, room_type=:room_type, is_vip=:is_vip,
            check_in_date=:check_in_date, check_out_date=:check_out_date,
            check_in_time=:check_in_time, check_out_time=:check_out_time WHERE order_id=:order_id
    """, dict(data, guest_name=pms.masked_name(body.full_name)))
    conn.execute("""
        UPDATE order_details SET full_name=:full_name, phone=:phone, document_type=:document_type,
            document_no=:document_no, guest_count=:guest_count, channel=:channel,
            nightly_rate_cents=:nightly_rate_cents, payment_method=:payment_method,
            payment_status=:payment_status, notes=:notes WHERE order_id=:order_id
    """, data)
    return detail(conn, order_id)
