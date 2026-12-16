"""Staff settings, local activity calendar and daily front-desk reminders."""

import asyncio
import json
import logging
import re
import sqlite3
import unicodedata
from datetime import date as Date, timedelta
from http.client import HTTPException as HTTPError
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import Field, StrictBool, StrictInt, field_validator, model_validator

from . import sandbox, sources, tasks


Clock = Annotated[str, Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")]
Category = Literal["concert", "sports", "expo", "culture", "other"]


class Settings(sandbox.Input):
    auto_query: StrictBool
    query_time: Clock
    popup_enabled: StrictBool
    popup_time: Clock
    days: StrictInt = Field(ge=1, le=30)
    radius_km: StrictInt = Field(ge=1, le=100)
    categories: list[Category] = Field(min_length=1, max_length=5)
    holiday_enabled: StrictBool
    holiday_factor: float = Field(strict=True, ge=1, le=3, multiple_of=0.01)

    @field_validator("categories")
    @classmethod
    def unique_categories(cls, values):
        if len(set(values)) != len(values):
            raise ValueError("Duplicate category")
        return values


DEFAULTS = Settings(auto_query=True, query_time="07:30", popup_enabled=True, popup_time="08:00",
                    days=7, radius_km=20, categories=list(sources.LABELS["categories"]),
                    holiday_enabled=True, holiday_factor=1.15)


class Activity(sandbox.Input, str_strip_whitespace=True):
    title: str = Field(min_length=1, max_length=120)
    venue: str = Field(min_length=1, max_length=100)
    category: Category
    date: Date
    end_date: Date | None = None
    time: Clock | None = None
    distance_km: float | None = Field(default=None, strict=True, ge=0, le=999, multiple_of=0.1)
    cancelled: StrictBool

    @field_validator("date", "end_date", mode="before")
    @classmethod
    def calendar_date(cls, value):
        if value is None or isinstance(value, Date):
            return value
        if not isinstance(value, str) or Date.fromisoformat(value).isoformat() != value:
            raise ValueError("Invalid date")
        return value

    @model_validator(mode="after")
    def validate_period(self):
        self.end_date = self.end_date or self.date
        if self.end_date < self.date:
            raise ValueError("Invalid date range")
        return self

    def key(self):
        title = re.sub(sources.LABELS["date_prefix"], "", unicodedata.normalize("NFKC", self.title))
        for word in sources.LABELS["ticket_options"]:
            title = title.replace(f"({word})", "")
        venue = next((key for key in sources.LABELS["venues"] if key in self.venue), self.venue)
        parts = (title, venue, self.date.isoformat(), self.time or "")
        return "|".join("".join(c for c in part.casefold() if c.isalnum()) for part in parts)


class Reminder(sandbox.Input):
    action: Literal["show", "later", "dismiss"]


def initialize(path):
    with sandbox.transaction(path, write=True) as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS preferences(
            id INTEGER PRIMARY KEY CHECK(id=1), settings TEXT NOT NULL,
            last_query TEXT, results TEXT DEFAULT '{}', notified_day TEXT, remind_after TEXT)""")
        conn.execute("INSERT OR IGNORE INTO preferences(id, settings) VALUES(1, ?)",
                     (DEFAULTS.model_dump_json(),))
        conn.execute("""CREATE TABLE IF NOT EXISTS activities(
            id INTEGER PRIMARY KEY, fingerprint TEXT UNIQUE NOT NULL,
            details TEXT NOT NULL, source TEXT NOT NULL, source_url TEXT UNIQUE,
            corrected INTEGER NOT NULL DEFAULT 0)""")
        conn.execute("""CREATE TABLE IF NOT EXISTS activity_links(
            url TEXT PRIMARY KEY, activity_id INTEGER NOT NULL REFERENCES activities(id))""")


def holiday_factor(conn):
    options = json.loads(conn.execute("SELECT settings FROM preferences").fetchone()[0])
    return options["holiday_factor"] if options["holiday_enabled"] else 1


def _display(row):
    item = json.loads(row["details"])
    label = sources.LABELS["names"][row["source"]]
    if row["corrected"] and row["source_url"]:
        label += sources.LABELS["corrected"]
    return dict(item, id=row["id"], source=label, source_url=row["source_url"],
                category_label=sources.LABELS["categories"][item["category"]])


def _save(conn, item, activity_id=None):
    values = (item.key(), item.model_dump_json())
    try:
        if activity_id is None:
            activity_id = conn.execute("""
                INSERT INTO activities(fingerprint, details, source) VALUES(?, ?, 'manual')
            """, values).lastrowid
        else:
            result = conn.execute("""
                UPDATE activities SET fingerprint=?, details=?, corrected=1 WHERE id=?
            """, (*values, activity_id))
            if not result.rowcount:
                raise HTTPException(404, "activity_not_found")
    except sqlite3.IntegrityError:
        raise HTTPException(409, "activity_conflict") from None
    return _display(conn.execute("SELECT * FROM activities WHERE id=?", (activity_id,)).fetchone())


def snapshot(conn, now):
    state = conn.execute("SELECT * FROM preferences").fetchone()
    options = json.loads(state["settings"])
    results = json.loads(state["results"])
    feeds = [dict(name=sources.LABELS["names"][key], url=url,
                  **results.get(key, {"status": "waiting", "last_success": None}))
             for key, url in sources.URLS.items()]
    today = now.date().isoformat()
    stop = (now.date() + timedelta(days=options["days"])).isoformat()
    upcoming, others, history = [], [], []
    for row in conn.execute("SELECT * FROM activities"):
        item = _display(row)
        if item["end_date"] < today:
            history.append(item)
        elif (not item["cancelled"] and item["date"] < stop
              and item["category"] in options["categories"] and item["distance_km"] is not None
              and item["distance_km"] <= options["radius_km"]):
            upcoming.append(item)
        else:
            others.append(item)

    def by_time(row):
        return row["date"], row["time"] or "23:59", row["id"]

    due = (options["popup_enabled"] and bool(upcoming) and now.strftime("%H:%M") >= options["popup_time"]
           and state["notified_day"] != today
           and (not state["remind_after"] or now.isoformat() >= state["remind_after"]))
    return {"settings": options, "today": today, "last_query": state["last_query"],
            "sources": feeds, "reminder_due": due,
            "upcoming": sorted(upcoming, key=lambda r: (r["date"] < today, by_time(r))),
            "others": sorted(others, key=by_time), "history": sorted(history, key=by_time, reverse=True)}


def _remind(conn, action, now):
    # Claim once for the entire front desk, even with multiple tabs or devices.
    if action == "show" and not snapshot(conn, now)["reminder_due"]:
        return {"show": False}
    day, after = now.date().isoformat(), None
    if action == "later":
        day, after = None, (now + timedelta(minutes=15)).isoformat()
    conn.execute("UPDATE preferences SET notified_day=?, remind_after=?", (day, after))
    return {"show": action == "show"}


def _fetch(source):
    items = []
    try:
        for link, row in sources.listings(source):
            items.append((link, Activity(**row)))
    except (OSError, HTTPError, ValueError, OverflowError, KeyError, TypeError, AttributeError):
        # An unavailable or changed public page must not clear earlier entries.
        return items, False
    return items, True


def _store(path, responses, now):
    with sandbox.transaction(path, write=True) as conn:
        results = json.loads(conn.execute("SELECT results FROM preferences").fetchone()[0])
        for source, (items, ok) in zip(sources.URLS, responses):
            last = results.get(source, {}).get("last_success")
            results[source] = {"status": "ok" if ok else "failed",
                               "last_success": now.isoformat() if ok else last}
            for link, item in items:
                # Remember secondary listings so they cannot recreate the old
                # date after an edit, postponement or cancellation.
                previous = conn.execute("""
                    SELECT a.* FROM activities a JOIN activity_links l ON a.id=l.activity_id
                    WHERE l.url=?""", (link,)).fetchone()
                if previous:
                    if not previous["corrected"] and previous["source_url"] == link:
                        conn.execute("""UPDATE OR IGNORE activities SET fingerprint=?, details=?
                                        WHERE id=?""", (item.key(), item.model_dump_json(), previous["id"]))
                elif item.end_date >= now.date():
                    conn.execute("""INSERT OR IGNORE INTO activities
                        (fingerprint, details, source, source_url) VALUES(?, ?, ?, ?)""",
                        (item.key(), item.model_dump_json(), source, link))
                    conn.execute("""INSERT INTO activity_links(url,activity_id)
                                    SELECT ?, id FROM activities WHERE fingerprint=?""",
                                 (link, item.key()))
        conn.execute("UPDATE preferences SET last_query=?, results=?",
                     (now.isoformat(), json.dumps(results)))


def _scheduled(path):
    with sandbox.transaction(path) as conn:
        state = conn.execute("SELECT settings, last_query FROM preferences").fetchone()
    now = tasks.now()
    settings = json.loads(state["settings"])
    due = now.date().isoformat() + "T" + settings["query_time"]
    return settings["auto_query"] and (state["last_query"] or "") < due <= now.isoformat()


def register(app, path):
    lock = asyncio.Lock()

    async def query():
        async with lock:
            responses = await asyncio.gather(*(asyncio.to_thread(_fetch, key) for key in sources.URLS))
            await asyncio.to_thread(_store, path, responses, tasks.now())

    async def schedule():
        while True:
            try:
                if await asyncio.to_thread(_scheduled, path) and not lock.locked():
                    await query()
            except sqlite3.Error:
                logging.getLogger(__name__).warning("Activity calendar database unavailable")
            await asyncio.sleep(15)

    @app.get("/api/staff/activities", include_in_schema=False)
    def read():
        with sandbox.transaction(path) as conn:
            return snapshot(conn, tasks.now())

    @app.put("/api/staff/settings", include_in_schema=False)
    def update(body: Settings):
        with sandbox.transaction(path, write=True) as conn:
            conn.execute("UPDATE preferences SET settings=?", (body.model_dump_json(),))
        return body

    @app.post("/api/staff/activities/manual", include_in_schema=False)
    def add(body: Activity):
        with sandbox.transaction(path, write=True) as conn:
            return _save(conn, body)

    @app.put("/api/staff/activities/{id}", include_in_schema=False)
    def edit(id: int, body: Activity):
        with sandbox.transaction(path, write=True) as conn:
            return _save(conn, body, id)

    @app.post("/api/staff/activities/refresh", include_in_schema=False)
    async def refresh():
        if lock.locked():
            raise HTTPException(409, "query_busy")
        await query()
        return await asyncio.to_thread(read)

    @app.post("/api/staff/activities/reminder", include_in_schema=False)
    def reminder(body: Reminder):
        with sandbox.transaction(path, write=True) as conn:
            return _remind(conn, body.action, tasks.now())

    return schedule
