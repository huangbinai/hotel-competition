"""Calendar calculations in hotel local time. No hardware or database side effects."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterator

from ..db import CN_TZ


def _parse_cron_field(expr: str, low: int, high: int) -> set[int]:
    values: set[int] = set()
    for part in expr.split(","):
        token = part.strip()
        if not token:
            raise ValueError(f"empty cron token in {expr!r}")
        step = 1
        if "/" in token:
            base, step_raw = token.split("/", 1)
            step = int(step_raw)
            if step <= 0:
                raise ValueError(f"invalid cron step in {expr!r}")
        else:
            base = token
        if base == "*":
            start, end = low, high
        elif "-" in base:
            s_raw, e_raw = base.split("-", 1)
            start, end = int(s_raw), int(e_raw)
        else:
            start = end = int(base)
        if not (low <= start <= end <= high):
            raise ValueError(f"cron value out of range [{low}, {high}]: {expr!r}")
        values.update(range(start, end + 1, step))
    if not values:
        raise ValueError(f"cron field matched nothing: {expr!r}")
    return values


def parse_cron_expression(cron_expr: str) -> tuple[set[int], set[int], set[int], set[int], set[int]]:
    """Parse standard 5-field cron expression: minute hour day-of-month month day-of-week (0=Sun or 7=Sun)."""
    fields = (cron_expr or "").strip().split()
    if len(fields) != 5:
        raise ValueError("cron_expr must have exactly 5 fields: min hour dom month dow")
    mins = _parse_cron_field(fields[0], 0, 59)
    hours = _parse_cron_field(fields[1], 0, 23)
    doms = _parse_cron_field(fields[2], 1, 31)
    months = _parse_cron_field(fields[3], 1, 12)
    raw_dows = _parse_cron_field(fields[4], 0, 7)
    dows = {0 if d == 7 else d for d in raw_dows}
    return mins, hours, doms, months, dows


def cron_matches(cron_expr: str, dt: datetime) -> bool:
    mins, hours, doms, months, dows = parse_cron_expression(cron_expr)
    # Python weekday(): Mon=0..Sun=6 -> cron dow: Sun=0, Mon=1..Sat=6
    cron_dow = (dt.weekday() + 1) % 7
    return (
        dt.minute in mins
        and dt.hour in hours
        and dt.day in doms
        and dt.month in months
        and cron_dow in dows
    )


def _parse_iso_dt(raw: str) -> datetime:
    dt = datetime.fromisoformat(raw.strip())
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=CN_TZ)
    return dt.astimezone(CN_TZ)


def hotel_time(value: datetime | None = None) -> datetime:
    dt = value or datetime.now(CN_TZ)
    return dt.astimezone(CN_TZ) if dt.tzinfo else dt.replace(tzinfo=CN_TZ)


def stamp(dt: datetime) -> str:
    return hotel_time(dt).isoformat(timespec="seconds")


def occurrences(schedule: dict[str, Any], start: datetime, end: datetime) -> Iterator[datetime]:
    """Yield starts in [start, end). Iterate eligible days, not individual seconds."""
    if schedule.get("run_at"):
        dt = _parse_iso_dt(schedule["run_at"])
        if start <= dt < end:
            yield dt
        return
    minutes, hours, dom, months, dow = parse_cron_expression(schedule["cron_expr"])
    slots = [(h, m) for h in sorted(hours) for m in sorted(minutes)]
    day = start.replace(hour=0, minute=0, second=0, microsecond=0)
    while day < end:
        if day.month in months and day.day in dom and (day.weekday() + 1) % 7 in dow:
            for hour, minute in slots:
                point = day.replace(hour=hour, minute=minute)
                if start <= point < end:
                    yield point
        day += timedelta(days=1)


def next_time(schedule: dict[str, Any], start: datetime) -> datetime | None:
    if schedule.get("run_at"):
        return _parse_iso_dt(schedule["run_at"])
    return next(occurrences(schedule, start, start + timedelta(days=366 * 8)), None)


def repeats_too_soon(schedule: dict[str, Any], first: datetime, reserved_sec: float) -> bool:
    """Compare all gaps in the daily pattern, including midnight on adjacent eligible dates."""
    if not schedule.get("cron_expr") or reserved_sec <= 60:
        return False
    minutes, hours, dom, months, dow = parse_cron_expression(schedule["cron_expr"])
    slots = [h * 60 + m for h in sorted(hours) for m in sorted(minutes)]
    if any((b - a) * 60 < reserved_sec for a, b in zip(slots, slots[1:])):
        return True
    # Shows plus their buffer are under 24 hours. Only consecutive days
    # can overlap the final and initial slots.
    if (1440 + slots[0] - slots[-1]) * 60 >= reserved_sec:
        return False
    previous = True
    for offset in range(1, 366 * 8):
        day = first + timedelta(days=offset)
        eligible = day.month in months and day.day in dom and (day.weekday() + 1) % 7 in dow
        if previous and eligible:
            return True
        previous = eligible
    return False


def overlaps(left: dict[str, Any], right: dict[str, Any], now: datetime) -> bool:
    """Exact for one-shot, daily and weekly, including overnight and far-future one-shots."""
    length_a = timedelta(seconds=max(1, left.get("reserved_sec", left["duration_sec"])))
    length_b = timedelta(seconds=max(1, right.get("reserved_sec", right["duration_sec"])))
    if left.get("run_at") or right.get("run_at"):
        instant = _parse_iso_dt(left.get("run_at") or right["run_at"])
        start, end = instant - length_a - length_b, instant + length_a + length_b
    else:
        weekly = all(s["cron_expr"].split()[2:4] == ["*", "*"] for s in (left, right))
        start, end = now, now + timedelta(days=8 if weekly else 366 * 2)
    a, b = occurrences(left, start, end), occurrences(right, start, end)
    x, y = next(a, None), next(b, None)
    while x and y:
        if x + length_a <= y:
            x = next(a, None)
        elif y + length_b <= x:
            y = next(b, None)
        else:
            return True
    return False
