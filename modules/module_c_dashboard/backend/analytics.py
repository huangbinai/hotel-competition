"""Module C dashboard aggregation queries and cross-module summaries."""

from __future__ import annotations

import json
from typing import Any

from hub.config import now_iso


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
                COALESCE(AVG(COALESCE(wakeup_to_first_audio_ms, total_elapsed_ms)), 0.0) AS avg_ms,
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

        nav_rows = conn.execute(
            "SELECT payload_json FROM events WHERE event_type='nav_task_event'"
        ).fetchall()
        nav_arrived = 0
        nav_failed = 0
        nav_cancelled = 0
        for r in nav_rows:
            payload = json.loads(r["payload_json"])
            st = payload.get("nav_status")
            if st == "ARRIVED":
                nav_arrived += 1
            elif st == "FAILED":
                nav_failed += 1
            elif st == "CANCELLED":
                nav_cancelled += 1
        nav_terminal = nav_arrived + nav_failed + nav_cancelled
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

        pms_rows = conn.execute(
            "SELECT payload_json FROM events WHERE event_type='pms_task_event'"
        ).fetchall()
        pms_ok = 0
        pms_fail = 0
        vip_welcome_count = 0
        for r in pms_rows:
            p_payload = json.loads(r["payload_json"])
            st = p_payload.get("pms_status")
            if p_payload.get("kind") == "vip_welcome":
                vip_welcome_count += 1
            if st in {"acknowledged", "completed"}:
                pms_ok += 1
            elif st in {"failed", "cancelled"}:
                pms_fail += 1

        unacked_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM alerts WHERE acknowledged=0"
        ).fetchone()

    total_dlg = int(dlg_row["total_turns"])
    resolved_dlg = int(dlg_row["resolved_turns"])
    chk_done = int(chk_row["done_cnt"])
    chk_terminal = chk_done + int(chk_row["escalated_cnt"])
    prog_ok = int(prog_row["completed_cnt"])
    prog_terminal = prog_ok + int(prog_row["failed_cnt"])

    overall_completed = resolved_dlg + nav_arrived + chk_done + prog_ok + pms_ok
    overall_total = total_dlg + nav_terminal + chk_terminal + prog_terminal + pms_ok + pms_fail
    task_completion_rate = round(100.0 * overall_completed / overall_total, 1) if overall_total else 0.0

    rep_cache = pms_bridge.replenishment_cache or {}
    rep_items = rep_cache.get("items") or []
    urgent_replenishment = [
        item for item in rep_items if item.get("level") in {"urgent", "warning"}
    ]

    return {
        "generated_at": now_iso(),
        "kpis": {
            "avg_response_ms": round(float(dlg_row["avg_ms"] or 0.0), 1),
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
            "replenishment_date": rep_cache.get("date"),
            "vip_welcome_count": vip_welcome_count,
            "public_view_url": app_state.config.pms_public_view_url,
        },
        "robot": robot_gateway.snapshot(),
        "mutex": mutex_lock.snapshot(),
        "recent_alerts": db.list_alerts(unacknowledged_only=False, limit=10),
    }
