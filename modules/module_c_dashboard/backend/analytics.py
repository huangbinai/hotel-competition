"""Module C dashboard aggregation queries and cross-module summaries."""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from bisect import bisect_right
from statistics import mean
from typing import Any

from hub.config import now_iso

_LANGUAGES = ("zh", "en", "ja", "ko")
_VALID_AUDIO_SQL = (
    "typeof(wakeup_to_first_audio_ms) IN ('integer', 'real') "
    "AND wakeup_to_first_audio_ms BETWEEN 0 AND ?"
)


def _audio_group(turns: int, values: list[float]) -> dict[str, int | float | None]:
    """Values arrive sorted. Use the nearest rank, without interpolating latency."""
    samples = len(values)
    within = bisect_right(values, 2000)
    return {
        "turns": turns,
        "samples": samples,
        "missing_or_invalid": turns - samples,
        "coverage_pct": round(100 * samples / turns, 2) if turns else None,
        "mean_ms": round(mean(values), 2) if samples else None,
        "p95_ms": values[math.ceil(0.95 * samples) - 1] if samples else None,
        "within_2s": within,
        "within_2s_pct": round(100 * within / samples, 2) if samples else None,
        "within_2s_all_turns_pct": round(100 * within / turns, 2) if turns else None,
    }


def _wake_word_audio(conn: sqlite3.Connection, turns: dict[str, int]) -> dict[str, Any]:
    """Share one ordered query across the overall and per-language distributions."""
    overall: list[float] = []
    by_lang: dict[str, list[float]] = {lang: [] for lang in _LANGUAGES}
    total = sum(turns.values())
    if total:
        for row in conn.execute(
            f"""
            SELECT lang, wakeup_to_first_audio_ms AS ms
            FROM dialogue_metrics
            WHERE trigger_type = 'wake_word' AND {_VALID_AUDIO_SQL}
            ORDER BY wakeup_to_first_audio_ms
            """,
            (sys.float_info.max,),
        ):
            overall.append(row["ms"])
            if row["lang"] in by_lang:
                by_lang[row["lang"]].append(row["ms"])
    return {
        "overall": _audio_group(total, overall),
        "by_lang": {lang: _audio_group(turns.get(lang, 0), values) for lang, values in by_lang.items()},
    }


def _nav_outcomes(conn: sqlite3.Connection) -> dict[str | int, bool]:
    """Count each journey once, including its return leg when requested."""
    targets: dict[str | int, str] = {}
    destinations: dict[str | int, str] = {}
    origins: set[str | int] = set()
    returning: set[str | int] = set()
    outcomes: dict[str | int, bool] = {}
    for row in conn.execute(
        "SELECT rowid, task_id, payload_json FROM events WHERE event_type='nav_task_event'"
    ):
        # Integer rowids keep legacy events without a task ID distinct from string IDs.
        key = row["task_id"] or row["rowid"]
        payload = json.loads(row["payload_json"])
        status = payload.get("nav_status")
        poi_id = payload.get("poi_id")
        if status == "STARTED" and poi_id:
            targets[key] = poi_id
        if payload.get("auto_return_origin") is True or status == "RETURNING_ORIGIN":
            returning.add(key)
        if status in {"FAILED", "CANCELLED"}:
            # A delayed ARRIVED must not revive an interrupted journey.
            outcomes[key] = False
        elif status == "ARRIVED":
            if poi_id == "welcome_origin":
                origins.add(key)
            else:
                destinations[key] = poi_id

    for key in origins | (destinations.keys() - returning):
        # A return alone cannot prove that the requested destination was visited.
        target = targets.get(key)
        reached = target is None or (
            key in origins if target == "welcome_origin" else destinations.get(key) == target
        )
        outcomes.setdefault(key, reached)
    return outcomes


def _pms_outcomes(conn: sqlite3.Connection) -> tuple[dict[str | int, bool | None], int]:
    """Track accepted tasks separately from their eventual execution results."""
    outcomes: dict[str | int, bool | None] = {}
    vip_tasks: set[str | int] = set()
    for row in conn.execute(
        "SELECT rowid, task_id, payload_json FROM events WHERE event_type='pms_task_event' ORDER BY rowid"
    ):
        payload = json.loads(row["payload_json"])
        task_id = payload.get("pms_task_id")
        key = f"pms_{task_id}" if task_id else row["task_id"] or row["rowid"]
        if payload.get("kind") == "vip_welcome":
            vip_tasks.add(key)
        status = payload.get("pms_status")
        if status in {"completed", "failed", "cancelled"}:
            outcomes[key] = status == "completed"
        else:
            outcomes.setdefault(key, None)
    return outcomes, len(vip_tasks)


def build_dashboard_summary(app_state: Any) -> dict[str, Any]:
    """Aggregate Challenge 4 KPIs, B read-only PMS summary, D stats, and A health."""
    db = app_state.db
    robot_gateway = app_state.robot_gateway
    mutex_lock = app_state.mutex_lock
    pms_bridge = app_state.pms_bridge

    with db.transaction(write=False) as conn:
        dlg_row = conn.execute(
            f"""
            SELECT
                COUNT(*) AS total_turns,
                AVG(CASE WHEN {_VALID_AUDIO_SQL} THEN wakeup_to_first_audio_ms END) AS avg_ms,
                COALESCE(SUM(CASE WHEN resolved = 1 THEN 1 ELSE 0 END), 0) AS resolved_turns,
                COALESCE(SUM(CASE WHEN ota_triggered = 1 THEN 1 ELSE 0 END), 0) AS ota_count,
                COALESCE(SUM(CASE WHEN escalated_to_human = 1 THEN 1 ELSE 0 END), 0) AS escalated_count
            FROM dialogue_metrics
            """,
            (sys.float_info.max,),
        ).fetchone()
        avg_ms = dlg_row["avg_ms"]
        if avg_ms is not None and not math.isfinite(avg_ms):
            # SQLite AVG can overflow its intermediate sum even for finite samples.
            avg_ms = mean(row[0] for row in conn.execute(
                f"SELECT wakeup_to_first_audio_ms FROM dialogue_metrics WHERE {_VALID_AUDIO_SQL}",
                (sys.float_info.max,),
            ))

        lang_rows = conn.execute(
            """
            SELECT lang, COUNT(*) AS cnt,
                   COUNT(CASE WHEN trigger_type = 'wake_word' THEN 1 END) AS wake_turns
            FROM dialogue_metrics GROUP BY lang
            """
        ).fetchall()
        by_lang = dict.fromkeys(_LANGUAGES, 0)
        for r in lang_rows:
            by_lang[str(r["lang"])] = int(r["cnt"])
        first_audio = _wake_word_audio(conn, {r["lang"]: r["wake_turns"] for r in lang_rows})

        demand_rows = conn.execute(
            """
            SELECT demand_category, COUNT(*) AS cnt
            FROM dialogue_metrics
            GROUP BY demand_category
            ORDER BY cnt DESC, demand_category ASC
            LIMIT 8
            """
        ).fetchall()
        top_demands = [
            {"category": str(r["demand_category"]), "count": int(r["cnt"])}
            for r in demand_rows
        ]

        nav_outcomes = _nav_outcomes(conn)
        nav_arrived = sum(nav_outcomes.values())
        nav_terminal = len(nav_outcomes)
        nav_success_rate = round(100.0 * nav_arrived / nav_terminal, 1) if nav_terminal else 0.0

        chk_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN current_state='DONE' THEN 1 ELSE 0 END), 0) AS done_cnt,
                COALESCE(SUM(CASE WHEN escalated=1 THEN 1 ELSE 0 END), 0) AS escalated_cnt
            FROM checkin_sessions
            """
        ).fetchone()

        prog_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN status='COMPLETED' THEN 1 ELSE 0 END), 0) AS completed_cnt,
                COALESCE(SUM(CASE WHEN status IN ('FAILED', 'CLEARANCE_BLOCKED', 'STOPPED') THEN 1 ELSE 0 END), 0) AS failed_cnt
            FROM program_runs
            """
        ).fetchone()

        pms_outcomes, vip_welcome_count = _pms_outcomes(conn)

        unacked_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM alerts WHERE acknowledged=0"
        ).fetchone()

    total_dlg = int(dlg_row["total_turns"])
    resolved_dlg = int(dlg_row["resolved_turns"])
    chk_done = int(chk_row["done_cnt"])
    chk_terminal = chk_done + int(chk_row["escalated_cnt"])
    prog_ok = int(prog_row["completed_cnt"])
    prog_terminal = prog_ok + int(prog_row["failed_cnt"])

    # The enclosing PMS result supersedes its navigation leg for the overall KPI.
    tasks = {**nav_outcomes, **pms_outcomes}
    overall_completed = resolved_dlg + chk_done + prog_ok + sum(v is True for v in tasks.values())
    overall_total = total_dlg + chk_terminal + prog_terminal + sum(v is not None for v in tasks.values())
    task_completion_rate = round(100.0 * overall_completed / overall_total, 1) if overall_total else 0.0

    rep_cache = pms_bridge.replenishment_cache or {}
    rep_items = rep_cache.get("items") or []
    urgent_replenishment = [
        item for item in rep_items if item.get("level") in {"urgent", "watch", "warning"}
    ]

    return {
        "generated_at": now_iso(),
        "kpis": {
            "avg_response_ms": round(avg_ms, 1) if avg_ms is not None else None,
            "nav_success_rate": nav_success_rate,
            "task_completion_rate": task_completion_rate,
            "total_dialogue_turns": total_dlg,
            "nav_arrived_count": nav_arrived,
            "nav_total_terminal": nav_terminal,
            "ota_triggered_count": int(dlg_row["ota_count"]),
            "unacknowledged_alerts": int(unacked_row["cnt"]),
        },
        "top_demands": top_demands,
        "dialogue_stats": {
            "total_turns": total_dlg,
            "resolved_turns": resolved_dlg,
            "ota_triggered_count": int(dlg_row["ota_count"]),
            "escalated_count": int(dlg_row["escalated_count"]),
            "by_lang": by_lang,
            "first_audio": first_audio,
        },
        "pms_summary": {
            "bridge": pms_bridge.snapshot(),
            "occupancy": pms_bridge.occupancy_cache,
            "replenishment_alerts": urgent_replenishment,
            "replenishment_items": rep_items,
            "replenishment_date": rep_cache.get("date"),
            "vip_welcome_count": vip_welcome_count,
            "public_view_url": app_state.config.pms_public_view_url,
        },
        "robot": robot_gateway.snapshot(),
        "mutex": mutex_lock.snapshot(),
        "recent_alerts": db.list_alerts(unacknowledged_only=False, limit=10),
    }
