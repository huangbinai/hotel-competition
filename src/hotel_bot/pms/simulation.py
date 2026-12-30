"""Isolated, append-only daily supply simulation for the mock dashboard."""

from __future__ import annotations

import csv
from datetime import date, timedelta
import io
from pathlib import Path
from random import Random
import sqlite3
from uuid import uuid4

from ..db import Database, demo_rooms
from .errors import PmsValidationError, conflict
from .forecast import forecast_with_scenarios
from .supply import EWMA_MIN_DAYS, inventory_history, list_purchases, record_usage, seal_usage
from .validation import save_tomorrow, validation_report

SOURCE = "daily_simulation"
HISTORY_DAYS = 90
DAY = timedelta(days=1)
ROOMS = [(number, kind) for number, _, kind, _, _ in demo_rooms()]


def _night(seed: str, day: date) -> set[str]:
    """Stable by date, including dates shared by two different forecast horizons."""
    rng = Random(f"{seed}:{day}:rooms")
    rate = (0.65, 0.69, 0.72, 0.75, 0.85, 0.90, 0.68)[day.weekday()]
    count = round(len(ROOMS) * (rate + rng.uniform(-0.065, 0.065)))
    return {number for number, _ in rng.sample(ROOMS, count)}


def _stays(seed: str, today: date, horizon: int) -> tuple[list[dict], list[dict], int]:
    """Build contiguous stays. A departing guest and a new guest can share a room on one day."""
    previous = _night(seed, today - DAY)
    rooms = [{"room_no": no, "room_type": kind, "status": "occupied" if no in previous else "vacant_clean"}
             for no, kind in ROOMS]
    active = {no: today - DAY for no in previous}
    bookings = []
    occupied = 0
    for i in range(horizon + 1):
        day = today + DAY * i
        tonight = _night(seed, day) if i < horizon else set()
        if not i:
            occupied = len(tonight)
        rng = Random(f"{seed}:{day}:turnover")
        for no, _ in ROOMS:
            if no in active and (no not in tonight or rng.random() < 0.14):
                start = active.pop(no)
                bookings.append({"room_no": no, "check_in": start.isoformat(), "check_out": day.isoformat(),
                                 "status": "checked_in" if start < today else "reserved"})
            if no in tonight:
                active.setdefault(no, day)
    return rooms, bookings, occupied


class SupplySimulation:
    """Only constructed in mock mode. No reference to the active PMS database or any of its writers."""

    def __init__(self, directory: Path) -> None:
        self.path = directory / "pms-supply-simulation.sqlite3"
        self.db = Database(self.path)
        self._opened = False

    def close(self) -> None:
        self.db.close()
        self._opened = False

    def _open(self) -> None:
        if self._opened:
            return
        self.db.open()
        with self.db.transaction(immediate=True) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS simulation_state (id INTEGER PRIMARY KEY CHECK(id=1), "
                         "seed TEXT NOT NULL, as_of TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS simulation_days (day TEXT PRIMARY KEY, "
                         "occupied INTEGER NOT NULL, stayovers INTEGER NOT NULL, "
                         "checkout_turnovers INTEGER NOT NULL, pre_arrivals INTEGER NOT NULL)")
        self._opened = True

    def advance(self, today: date) -> None:
        """A single commit includes the day cursor, orders, receipts, issues and frozen forecasts."""
        self._open()
        with self.db.transaction(immediate=True) as conn:
            state = conn.execute("SELECT seed,as_of FROM simulation_state WHERE id=1").fetchone()
            if state is None:
                seed = uuid4().hex
                # Four warm-up days keep the first visible prediction independent of its own actuals.
                cursor = today - DAY * (HISTORY_DAYS + EWMA_MIN_DAYS + 1)
                conn.execute("INSERT INTO simulation_state VALUES (1,?,?)", (seed, cursor.isoformat()))
                self._initial_stock(conn, seed, cursor)
            else:
                seed, cursor = state["seed"], date.fromisoformat(state["as_of"])
            if cursor > today:
                raise conflict("SIMULATION_DATE_CHANGED", "模拟账本的日期晚于当前营业日，请核对系统日期")
            while cursor < today:
                self._complete_day(conn, seed, cursor)
                cursor += DAY
                conn.execute("UPDATE simulation_state SET as_of=? WHERE id=1", (cursor.isoformat(),))

    def _initial_stock(self, conn: sqlite3.Connection, seed: str, start: date) -> None:
        rooms, bookings, _ = _stays(seed, start, 7)
        rows, _, _ = forecast_with_scenarios(rooms, bookings, self.db.list_inventory(), start, horizon_days=7)
        for row in rows:
            typical = max(1, round(sum(row["base_demand"]) / 7))
            rng = Random(f"{seed}:{row['item']}:opening")
            row["safety"] = max(1, round(typical * 0.65))
            row["stock"] = 0
            self._move(conn, row, start.isoformat() + "T00:00:00+08:00", "count",
                       round(typical * rng.uniform(2, 5)))
            conn.execute("UPDATE pms_inventory SET stock=?,safety=?,reorder_point=?,par_level=?,daily_bias=0 "
                         "WHERE item=?", (row["stock"], row["safety"], round(typical * 1.5), typical * 4, row["item"]))

    @staticmethod
    def _move(conn: sqlite3.Connection, row: dict, stamp: str, operation: str, delta: int,
              purchase_id: int | None = None) -> None:
        if not delta:
            return
        before = row["stock"]
        row["stock"] += delta
        conn.execute(
            "INSERT INTO pms_inventory_moves(ts,item,operation,stock_before,stock_after,safety_before,"
            "safety_after,bias_before,bias_after,purchase_id) VALUES (?,?,?,?,?,?,?,0,0,?)",
            (stamp, row["item"], operation, before, row["stock"], row["safety"], row["safety"], purchase_id),
        )

    def _complete_day(self, conn: sqlite3.Connection, seed: str, day: date) -> None:
        rooms, bookings, occupied = _stays(seed, day, 2)
        rows, _, plan = forecast_with_scenarios(rooms, bookings, self.db.list_inventory(), day, horizon_days=2)
        save_tomorrow(conn, SOURCE, day, rows)
        stamp = day.isoformat()
        conn.execute("INSERT INTO simulation_days VALUES (?,?,?,?,?)",
                     (stamp, occupied, plan[0]["stayovers"], plan[0]["checkout_turnovers"], plan[0]["pre_arrivals"]))
        orders = {o["item"]: o for o in list_purchases(self.db, SOURCE, day)}
        for row in rows:
            item = row["item"]
            rng = Random(f"{seed}:{day}:{item}")
            order = orders.get(item)
            # A delayed delivery remains open until the next morning.
            if order and (order["overdue"] or (order["eta"] == stamp and rng.random() < 0.9)):
                ts = stamp + "T07:30:00+08:00"
                self._move(conn, row, ts, "receive", order["remaining"], order["id"])
                conn.execute("UPDATE pms_purchases SET received=quantity,status='received',updated_at=?,"
                             "revision=revision+1 WHERE id=?", (ts, order["id"]))
                order = None

            regular = row["manual_base"][0]
            turnover = min(row["stock"], row["base_demand"][0] - regular)
            self._move(conn, row, stamp + "T10:00:00+08:00", "checkout_deduct", -turnover)
            # Stable item preferences with independent daily noise, unrelated to the fitted factor.
            preference = Random(f"{seed}:{item}:preference").uniform(0.84, 1.19)
            requested = round(regular * preference * rng.uniform(0.86, 1.14))
            issued = min(row["stock"], requested)
            if issued:
                self._move(conn, row, stamp + "T14:30:00+08:00", "issue", -issued)
                record_usage(conn, SOURCE, stamp, item, regular, issued, stockout=row["stock"] == 0)

            if not order and row["stock"] <= row["reorder_point"]:
                eta = day + DAY * rng.choice((1, 1, 1, 2))
                quantity = row["par_level"] - row["stock"]
                ts = stamp + "T17:00:00+08:00"
                conn.execute("INSERT INTO pms_purchases(source_mode,item,quantity,eta,status,created_at,updated_at) "
                             "VALUES (?,?,?,?,'open',?,?)", (SOURCE, item, quantity, eta.isoformat(), ts, ts))
            conn.execute("UPDATE pms_inventory SET stock=?,revision=revision+1 WHERE item=?", (row["stock"], item))
        seal_usage(self.db, SOURCE, day + DAY)

    @staticmethod
    def _revision(conn: sqlite3.Connection, expected: str | None = None) -> str:
        seed, as_of = conn.execute("SELECT seed,as_of FROM simulation_state WHERE id=1").fetchone()
        revision = f"sim-{seed}-{as_of}"
        if expected is not None and revision != expected:
            raise conflict("SIMULATION_CHANGED", "模拟数据已跨日更新，请刷新后再试")
        return revision

    def overview(self, today: date, horizon: int) -> dict:
        if horizon not in (3, 5, 7):
            raise PmsValidationError("INVALID_HORIZON", "模拟预测请选择 3、5 或 7 天")
        with self.db.transaction() as conn:
            seed = conn.execute("SELECT seed FROM simulation_state WHERE id=1").fetchone()[0]
            rooms, bookings, occupied = _stays(seed, today, horizon)
            orders = list_purchases(self.db, SOURCE, today)
            forecast, plan, scenarios = forecast_with_scenarios(
                rooms, bookings, self.db.list_inventory(), today, horizon_days=horizon, purchases=orders,
            )
            return {
                "source_revision": self._revision(conn), "business_date": today.isoformat(),
                "simulation": {"days": HISTORY_DAYS, "start": (today - HISTORY_DAYS * DAY).isoformat(),
                               "end": (today - DAY).isoformat(), "occupied": occupied},
                "validation_supported": True, "inventory_history_supported": True,
                "catalog_supported": False, "purchases_supported": False, "staff_tasks_supported": False,
                "horizon_days": horizon, "forecast": forecast, "plan": plan, "scenario_plan": scenarios,
                "inventory_moves": [dict(r) for r in conn.execute(
                    "SELECT * FROM pms_inventory_moves ORDER BY ts DESC,id DESC LIMIT 30"
                )],
                "rooms": [], "bookings": [], "sources": [],
                "stats": {"mode": SOURCE, "label": "每日模拟", "total_rooms": len(ROOMS), "read_only": True,
                          "occupied_rooms": occupied, "occupancy_rate": round(occupied / len(ROOMS), 3),
                          "total_bookings": len(bookings), "shortage_items": sum(r["reorder_triggered"] for r in forecast)},
            }

    def history(self, today: date, item: str, days: int, expected: str) -> dict:
        with self.db.transaction() as conn:
            revision = self._revision(conn, expected)
            data = inventory_history(conn, item, today - DAY, days, simulation=True)
            occupancy = dict(conn.execute("SELECT day,occupied FROM simulation_days WHERE day>=? AND day<?",
                                          ((today - DAY * days).isoformat(), today.isoformat())))
            for row in data["daily"]:
                row["occupied"] = occupancy[row["day"]]
            return {**data, "source_revision": revision, "simulation": True}

    def validation(self, today: date, item: str, days: int, expected: str) -> dict:
        with self.db.transaction() as conn:
            revision = self._revision(conn, expected)
            report = validation_report(conn, SOURCE, item, today, days=days, example=False, allow_example=False,
                                       simulation=True)
            return {**report, "source_revision": revision, "simulation": True}

    def export(self, today: date, expected: str) -> str:
        """Export exactly the same closed-day observations used by the charts."""
        with self.db.transaction() as conn:
            self._revision(conn, expected)
            days = conn.execute("SELECT * FROM simulation_days WHERE day>=? AND day<? ORDER BY day",
                                ((today - HISTORY_DAYS * DAY).isoformat(), today.isoformat())).fetchall()
            output = io.StringIO()
            writer = csv.writer(output, lineterminator="\n")
            writer.writerow(["来源", "营业日", "入住间数", "续住间数", "翻房间数", "单独预抵间数", "耗材编码", "耗材", "单位",
                             "期初库存", "到货", "常规领用", "翻房扣减", "期末库存", "安全库存", "原始定额", "校准预测", "验证状态"])
            states = {"ready": "计入对比", "warming": "校准采样中", "unrecorded": "无常规领用", "excluded": "库存触底"}
            for item in self.db.list_inventory():
                history = self.history(today, item["item"], HISTORY_DAYS, expected)["daily"]
                validation = self.validation(today, item["item"], HISTORY_DAYS, expected)["daily"]
                for day, balance, observed in zip(days, history, validation, strict=True):
                    opening = balance["stock"] + balance["issued"] + balance["turnover"] - balance["received"]
                    writer.writerow(["每日模拟", *day, item["item"], item["label_zh"], item["unit"], opening,
                                     balance["received"], balance["issued"], balance["turnover"], balance["stock"],
                                     balance["safety"], observed["baseline"], observed["calibrated"],
                                     states.get(observed["status"], "未计入")])
            return output.getvalue()
