"""Hotel business management HTTP interface."""

import asyncio
import json
from contextlib import asynccontextmanager, suppress
from datetime import date
from ipaddress import IPv4Interface
from pathlib import Path
from typing import Annotated, Literal

from fastapi import Body, FastAPI, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field, StrictBool, StrictInt

from . import activities, pms, sandbox, staff, tasks
from .config import PROJECT_ROOT, team_mode
from .forecast import forecast


ROOT = Path(__file__).parent
DISPLAY_FIELDS = {"room_type", "status", "state", "kind", "target", "item", "level"}


class Claim(sandbox.Input):
    target: Literal["reception", "housekeeping"] | None = None


class Receipt(sandbox.Input):
    claim_token: str = Field(pattern=r"^[0-9a-f]{32}$")
    success: StrictBool


class Stock(sandbox.Input):
    item: Literal[
        "water", "dental", "slippers", "shampoo", "wash", "paper",
        "comb", "shower_cap", "shaving_kit", "child_dental", "child_slippers", "coffee", "tea",
    ]
    stock: StrictInt = Field(ge=0, le=999999)


class Reset(sandbox.Input):
    confirm: StrictBool


def document_api(app: FastAPI, labels: dict) -> None:
    """Share examples, descriptions and error semantics with the offline docs."""
    catalog = json.loads((ROOT / "static/i18n/api.zh.json").read_text(encoding="utf-8"))
    spec = app.openapi()
    schemas = spec["components"]["schemas"]
    # Our validation handler returns the same small error object as business errors.
    schemas.pop("HTTPValidationError", None)
    schemas.pop("ValidationError", None)
    for ep in catalog["endpoints"]:
        op = spec["paths"][ep["path"]][ep["method"].lower()]
        op.update(summary=ep["title"], description=ep["description"], tags=[ep["group"]])
        params = {row[0]: row for row in ep["params"]}
        for field in op.get("parameters", []):
            row = params[field["name"]]
            field.update(description=row[4], example=row[5])
            field["schema"]["title"] = field["name"]
        if "requestBody" in op:
            data = op["requestBody"]["content"]["application/json"]
            data["example"] = ep["body"]
            schema = data["schema"]
            schema.pop("title", None)
            for ref in schema.get("oneOf", [schema]):
                model = schemas[ref["$ref"].split("/")[-1]]
                model["title"] = ep["title"]
                for name, field in model["properties"].items():
                    field.update(title=name, description=params[name][4])
        rows = ep["returns"] + [r for key in ep["refs"] for r in catalog["fields"][key]]
        op["responses"] = {"200": {
            "description": labels["output"] + "\n\n" + "\n".join(
                f"- `{key}` ({kind}) {explanation}" for key, kind, explanation in rows),
            "content": {"application/json": {"example": ep["example"]}},
        }}
        for status, code, description in ep["errors"]:
            error = op["responses"].setdefault(str(status), {
                "description": "", "content": {"application/json": {
                    "schema": {"type": "object", "properties": {
                        "detail": {"type": "string", "description": labels["errorCode"]}}},
                    "examples": {}}},
            })
            error["description"] += f"- `{code}` {description}\n"
            error["content"]["application/json"]["examples"][code] = {"value": {"detail": code}}


def create_app(path: Path = PROJECT_ROOT / "runtime" / "hotel.sqlite3", *,
               lan: IPv4Interface | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app):
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        app.state.staff_password = staff.password_file(path.with_name("frontdesk-password.txt"))
        app.state.lan_password = (staff.password_file(path.with_name("frontdesk-lan-password.txt"))
                                  if team_mode() else None)
        if not path.exists():
            path.touch(mode=0o600, exist_ok=False)
        path.chmod(0o600)
        sandbox.initialize(path)
        activities.initialize(path)
        worker = asyncio.create_task(schedule())
        try:
            yield
        finally:
            worker.cancel()
            with suppress(asyncio.CancelledError):
                await worker

    labels = json.loads((ROOT / "static/i18n/zh.json").read_text(encoding="utf-8"))
    desk = json.loads((ROOT / "static/i18n/desk.zh.json").read_text(encoding="utf-8"))

    def display(record: dict) -> dict:
        """Add human-readable fields at the HTTP boundary, leaving source codes intact."""
        result = {}
        for key, value in record.items():
            result[key] = value
            if key in DISPLAY_FIELDS:
                result[key + "_label"] = labels[value]
            if key == "item":
                result["unit"] = labels["units"][value]
        return result

    def supply_report(conn, day, bookings):
        report = forecast(conn, day, bookings, activities.holiday_factor(conn))
        report["items"] = [display(row) for row in report["items"]]
        return report

    app = FastAPI(title=labels["brand"] + " · " + labels["api"]["title"],
                  description=labels["address"] + " · " + labels["api"]["info"],
                  lifespan=lifespan, docs_url=None, redoc_url=None)
    staff.register(app, path, labels, desk, lan)
    schedule = activities.register(app, path)
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")

    @app.exception_handler(RequestValidationError)
    async def invalid_request(request, exc):
        # Never reflect untrusted input or personal data in an error response.
        return JSONResponse({"detail": "invalid_request"}, status_code=422)

    @app.get("/", include_in_schema=False)
    def home():
        return FileResponse(ROOT / "static" / "index.html")

    @app.get("/docs", include_in_schema=False)
    @app.get("/redoc", include_in_schema=False)
    def docs():
        return FileResponse(ROOT / "static" / "docs.html")

    @app.get("/health")
    def health():
        with sandbox.transaction(path) as conn:
            activities.holiday_factor(conn)
        return display({"status": "ok"})

    @app.get("/api/orders/{order_id}")
    def order(order_id: str):
        with sandbox.transaction(path) as conn:
            matches = pms.orders(conn, order_id)
            if not matches:
                raise HTTPException(404, "order_not_found")
            return display(matches[0])

    @app.get("/api/rooms")
    def rooms():
        with sandbox.transaction(path) as conn:
            return [display(room) for room in pms.rooms(conn, tasks.now())]

    @app.get("/api/rooms/calendar")
    def calendar(start: str | None = None):
        now = tasks.now()
        try:
            first = date.fromisoformat(start) if start is not None else now.date()
            if start is not None and first.isoformat() != start:
                raise ValueError
            with sandbox.transaction(path) as conn:
                result = pms.calendar(conn, now, first)
        except (ValueError, OverflowError):
            raise HTTPException(422, "invalid_dates") from None
        result["rooms"] = [display(room) for room in result["rooms"]]
        for room in result["rooms"]:
            room["stays"] = [display(stay) for stay in room["stays"]]
        result["unassigned"] = [display(row) for row in result["unassigned"]]
        return result

    @app.get("/api/occupancy")
    def occupancy():
        with sandbox.transaction(path) as conn:
            now = tasks.now()
            return pms.occupancy(now.date(), pms.orders(conn), len(pms.rooms(conn, now)))

    @app.get("/api/tasks")
    def task_list():
        with sandbox.transaction(path) as conn:
            return [display(task) for task in tasks.list_tasks(conn)]

    @app.post("/api/tasks/claim")
    def claim(body: Claim):
        with sandbox.transaction(path, write=True) as conn:
            task = tasks.claim(conn, body.target)
            return {"task": display(task) if task else None}

    @app.post("/api/tasks/{task_id}/ack")
    def receipt(task_id: str, body: Receipt):
        with sandbox.transaction(path, write=True) as conn:
            return display(tasks.acknowledge(conn, task_id, body.claim_token, body.success))

    @app.get("/api/forecast")
    def prediction():
        with sandbox.transaction(path) as conn:
            return supply_report(conn, tasks.now().date(), pms.orders(conn))

    @app.get("/api/replenishment")
    def replenishment():
        report = prediction()
        return {
            "date": report["days"][0]["date"],
            "items": [
                {key: row[key] for key in ("item", "item_label", "unit", "stock", "safety",
                                           "suggested", "level", "level_label", "shortage_date")}
                | {"needed": row["demand"][0]}
                for row in report["items"]
            ],
        }

    @app.get("/api/sandbox")
    def snapshot():
        with sandbox.transaction(path) as conn:
            now = tasks.now()
            orders = pms.orders(conn)
            rooms = pms.rooms(conn, now)
            booked = dict(conn.execute("SELECT order_id, booked_at FROM order_details"))
            return {
                "occupancy": pms.occupancy(now.date(), orders, len(rooms)),
                "orders": [display(order) | {"booked_at": booked[order["order_id"]]} for order in orders],
                "rooms": [display(room) for room in rooms],
                "tasks": [display(task) for task in tasks.list_tasks(conn)],
                "forecast": supply_report(conn, now.date(), orders),
            }

    @app.post("/api/sandbox/events")
    def simulate(event: Annotated[sandbox.OrderEvent | sandbox.Reservation, Body(discriminator="type")]):
        with sandbox.transaction(path, write=True) as conn:
            return sandbox.process(conn, event)

    @app.post("/api/sandbox/stock")
    def stock(body: Stock):
        with sandbox.transaction(path, write=True) as conn:
            sandbox.set_stock(conn, body.item, body.stock)
        return display(body.model_dump())

    @app.post("/api/sandbox/reset")
    def reset(body: Reset):
        if not body.confirm:
            raise HTTPException(400, "confirmation_required")
        with sandbox.transaction(path, write=True) as conn:
            sandbox.reset(conn)
        return {"reset": True}

    document_api(app, labels["api"])
    return app
