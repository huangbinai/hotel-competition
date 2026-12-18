"""Module C dashboard aggregation queries and cross-module summaries."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from hub.config import now_iso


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
            """
            SELECT
                COUNT(*) AS total_turns,
                AVG(wakeup_to_first_audio_ms) AS avg_ms,
                COALESCE(SUM(CASE WHEN resolved = 1 THEN 1 ELSE 0 END), 0) AS resolved_turns,
                COALESCE(SUM(CASE WHEN ota_triggered = 1 THEN 1 ELSE 0 END), 0) AS ota_count,
                COALESCE(SUM(CASE WHEN escalated_to_human = 1 THEN 1 ELSE 0 END), 0) AS escalated_count
            FROM dialogue_metrics
            """
        ).fetchone()

        lang_rows = conn.execute(
            "SELECT lang, COUNT(*) AS cnt FROM dialogue_metrics GROUP BY lang"
        ).fetchall()
        by_lang = {"zh": 0, "en": 0, "ja": 0, "ko": 0}
        for r in lang_rows:
            by_lang[str(r["lang"])] = int(r["cnt"])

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
            "avg_response_ms": round(dlg_row["avg_ms"], 1) if dlg_row["avg_ms"] is not None else None,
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
