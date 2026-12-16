"""Front-desk session and private order endpoints, separate from robot reads."""

import os
import secrets
from datetime import timedelta
from ipaddress import IPv4Interface, ip_address
from pathlib import Path
from time import monotonic
from typing import Literal

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import Field

from . import bookings, sandbox, tasks


COOKIE = "hotel_b_staff"
LIFETIME = 1800


class Login(sandbox.Input):
    password: str = Field(min_length=1, max_length=256)


class Assignment(sandbox.Input):
    room_no: str | None = Field(pattern=r"^[0-9]{4}$")
    previous_room_no: str | None = Field(pattern=r"^[0-9]{4}$")


def password_file(key: Path) -> bytes:
    if not key.exists():
        with os.fdopen(os.open(key, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as stream:
            stream.write(secrets.token_urlsafe(18) + "\n")
    key.chmod(0o600)
    password = key.read_text(encoding="utf-8").strip()
    if not 1 <= len(password) <= 256:
        raise ValueError(f"{key.name} must contain 1 to 256 characters.")
    return password.encode()


def register(app: FastAPI, path: Path, labels: dict, desk: dict, lan: IPv4Interface | None) -> None:
    sessions = {}
    failures = {}

    def session(request: Request):
        token = (request.client.host, request.cookies.get(COOKIE))
        expires = sessions.get(token)
        if expires and expires <= tasks.now():
            sessions.pop(token, None)
            expires = None
        return {"authenticated": bool(expires), "expires_at": expires.isoformat() if expires else None}

    @app.middleware("http")
    async def protect(request: Request, call_next):
        if lan:
            client = ip_address(request.client.host) if request.client else None
            if not client or not (client.is_loopback or client in lan.network):
                return JSONResponse({"detail": "outside_lan"}, 403)
            if request.url.hostname not in ("127.0.0.1", "localhost", str(lan.ip)):
                return JSONResponse({"detail": "invalid_origin"}, 403)
        url = request.url
        private = url.path.startswith("/api/staff/")
        local_write = url.path.startswith("/api/sandbox/") and request.method == "POST"
        origin = request.headers.get("origin")
        if (private or request.method == "POST") and origin and origin != f"{url.scheme}://{url.netloc}":
            return JSONResponse({"detail": "invalid_origin"}, 403)
        if not private and not local_write:
            return await call_next(request)
        if url.path not in ("/api/staff/login", "/api/staff/session", "/api/staff/logout") and not session(request)["authenticated"]:
            return JSONResponse({"detail": "staff_required"}, 401)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/api/staff/session", include_in_schema=False)
    async def current(request: Request):
        state = session(request)
        if lan:
            state["lan_url"] = f"http://{lan.ip}:{request.scope['server'][1]}"
        return state

    @app.post("/api/staff/login", include_in_schema=False)
    async def login(body: Login, request: Request, response: Response):
        client = request.client.host if request.client else ""
        now = monotonic()
        for address, (_, until) in list(failures.items()):
            if now >= until:
                failures.pop(address)
        count, _ = failures.get(client, (0, 0))
        if count >= 5:
            raise HTTPException(429, "too_many_attempts", headers={"Retry-After": "60"})
        password = app.state.staff_password if ip_address(client).is_loopback else app.state.lan_password
        if not password or not secrets.compare_digest(body.password.encode(), password):
            failures[client] = (count + 1, now + 60)
            raise HTTPException(401, "invalid_password")
        failures.pop(client, None)
        sessions.pop((client, request.cookies.get(COOKIE)), None)
        for key, until in list(sessions.items()):
            if until <= tasks.now():
                sessions.pop(key)
        token = secrets.token_urlsafe(32)
        expires = tasks.now() + timedelta(seconds=LIFETIME)
        sessions[client, token] = expires
        response.set_cookie(COOKIE, token, max_age=LIFETIME, httponly=True,
                            secure=request.url.scheme == "https", samesite="strict", path="/api")
        return {"authenticated": True, "expires_at": expires.isoformat()}

    @app.post("/api/staff/logout", include_in_schema=False)
    async def logout(request: Request, response: Response):
        sessions.pop((request.client.host, request.cookies.get(COOKIE)), None)
        response.delete_cookie(COOKIE, path="/api")
        return {"authenticated": False, "expires_at": None}

    def display(record):
        for key in ("room_type", "status"):
            if key in record:
                record[key + "_label"] = labels[record[key]]
        for key in ("document_type", "channel", "payment_method", "payment_status"):
            if key in record:
                record[key + "_label"] = desk[key][record[key]]
        return record

    @app.get("/api/staff/availability", include_in_schema=False)
    def available(check_in_date: str, check_in_time: str, check_out_date: str, check_out_time: str,
                  exclude_id: str | None = None):
        bookings.validate_dates(check_in_date, check_out_date, check_in_time, check_out_time,
                                tasks.now().date().isoformat())
        with sandbox.transaction(path) as conn:
            if exclude_id is not None:
                order = bookings.detail(conn, exclude_id)
                if order["status"] != "R":
                    raise HTTPException(409, "booking_locked")
            counts = bookings.availability(conn, check_in_date + "T" + check_in_time,
                                           check_out_date + "T" + check_out_time, exclude_id)
            return [display(dict(room_type=kind, available=count)) for kind, count in counts.items()]

    @app.get("/api/staff/orders/{order_id}/rooms", include_in_schema=False)
    def options(order_id: str, mode: Literal["assign", "check_in"] = "assign"):
        with sandbox.transaction(path) as conn:
            return display(bookings.room_options(conn, order_id, mode))

    @app.put("/api/staff/orders/{order_id}/room", include_in_schema=False)
    def assign(order_id: str, body: Assignment):
        with sandbox.transaction(path, write=True) as conn:
            return display(bookings.assign(conn, order_id, body.room_no, body.previous_room_no))

    @app.get("/api/staff/orders/{order_id}", include_in_schema=False)
    def detail(order_id: str):
        with sandbox.transaction(path) as conn:
            return display(bookings.detail(conn, order_id))

    @app.post("/api/staff/orders", include_in_schema=False)
    def create(body: bookings.Booking):
        with sandbox.transaction(path, write=True) as conn:
            return display(bookings.create(conn, body))

    @app.put("/api/staff/orders/{order_id}", include_in_schema=False)
    def edit(order_id: str, body: bookings.Booking):
        with sandbox.transaction(path, write=True) as conn:
            return display(bookings.update(conn, order_id, body))
