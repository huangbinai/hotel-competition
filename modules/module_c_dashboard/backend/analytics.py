"""Module C dashboard aggregation queries and cross-module summaries."""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from bisect import bisect_right
from datetime import datetime, timedelta
from statistics import mean
from typing import Any

from hub.config import now_iso, now_shanghai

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


def _payload(row, integrity: dict) -> dict | None:
    try:
        payload = json.loads(row["payload_json"])
        for field in ("nav_status", "poi_id", "pms_status", "pms_task_id", "kind"):
            if payload.get(field) is not None and not isinstance(payload[field], str):
                raise TypeError("invalid_business_field")
        return payload
    except (ValueError, TypeError, AttributeError, RecursionError):
        integrity["corrupt_event_rows"] += 1
        return None


def _nav_outcomes(conn: sqlite3.Connection, integrity: dict) -> tuple[dict[str | int, bool], dict[str, int]]:
    """Count each journey once, including its return leg when requested."""
    targets: dict[str | int, str] = {}
    destinations: dict[str | int, str] = {}
    origins: set[str | int] = set()
    returning: set[str | int] = set()
    outcomes: dict[str | int, bool] = {}
    requests, accepted, failed, arrived = {}, set(), set(), set()
    for row in conn.execute(
        "SELECT rowid, source_module, task_id, payload_json FROM events WHERE event_type='nav_task_event' ORDER BY rowid"
    ):
        # Integer rowids keep legacy events without a task ID distinct from string IDs.
        key = row["task_id"] or row["rowid"]
        payload = _payload(row, integrity)
        if payload is None:
            continue
        status = payload.get("nav_status")
        poi_id = payload.get("poi_id")
        source = row["source_module"]
        if source == "module_d" and payload.get("dispatch_requested") is True:
            requests[key] = poi_id
            if not row["task_id"]:
                failed.add(key)
        if source == "hub" and payload.get("reason") == "guide_accepted":
            accepted.add(key)
            continue
        if status in {"FAILED", "CANCELLED"} and source in {"module_a", "hub"}:
            failed.add(key)
        if source == "module_a" and status == "ARRIVED" and requests.get(key) == poi_id:
            arrived.add(key)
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
    return outcomes, {
        "requested": len(requests), "accepted": len(accepted & requests.keys()),
        "arrived": len(arrived & requests.keys()), "failed": len(failed & requests.keys()),
    }


def _pms_outcomes(conn: sqlite3.Connection, integrity: dict) -> tuple[dict, int, dict]:
    """Track accepted tasks separately from their eventual execution results."""
    phases = {}
    vip_tasks: set[str | int] = set()
    for row in conn.execute(
        "SELECT rowid, task_id, payload_json FROM events WHERE event_type='pms_task_event' ORDER BY rowid"
    ):
        payload = _payload(row, integrity)
        if payload is None:
            continue
        task_id = payload.get("pms_task_id")
        key = f"pms_{task_id}" if task_id else row["task_id"] or row["rowid"]
        if payload.get("kind") == "vip_welcome":
            vip_tasks.add(key)
        status = payload.get("pms_status")
        if phases.get(key) not in ("failed", "cancelled", "needs_review", "completed"):
            phases[key] = status
    degraded = 0
    for row in conn.execute("SELECT pms_task_id,kind,phase,tts_status,nav_status FROM reception_runs"):
        if row["phase"] in ("failed", "needs_review") and (row["tts_status"] in ("failed", "unknown")
                                                         or row["nav_status"] in ("failed", "unknown")):
            degraded += 1
        key = "pms_" + row["pms_task_id"]
        phases[key] = row["phase"]
        if row["kind"] == "vip_welcome":
            vip_tasks.add(key)
    outcomes = {k: (v == "completed" if v in ("completed", "cancelled", "failed", "needs_review") else None)
                for k, v in phases.items()}
    counts = {f"{phase}_count": sum(p == phase for p in phases.values())
              for phase in ("failed", "cancelled", "needs_review", "cancel_requested")}
    return outcomes, len(vip_tasks), {**counts, "numerator": sum(v is True for v in outcomes.values()),
        "denominator": sum(v is not None for v in outcomes.values()), "degraded_count": degraded,
        "in_progress_count": sum(v is None for v in outcomes.values())}


def _pms_summary(bridge, config, vip_count):
    snapshot = bridge.snapshot()
    now = now_shanghai()
    interval = getattr(config, "pms_summary_sync_sec", 10)
    try:
        last = datetime.fromisoformat(snapshot.get("last_sync_at") or "")
        age = (now - last).total_seconds()
        fresh = (snapshot.get("online") and snapshot.get("summary_sync_ok", True)
                 and last.astimezone(now.tzinfo).date() == now.date() and 0 <= age <= max(30, interval * 3))
    except (TypeError, ValueError, OverflowError):
        fresh = False

    def state(valid, day, offset=0):
        if not valid:
            return "missing"
        expected = (now.date() + timedelta(days=offset)).isoformat()
        return "current" if fresh and day == expected else "stale"

    occupancy = bridge.occupancy_cache or {}
    total, occupied = occupancy.get("total"), occupancy.get("occupied")
    has_rooms = (snapshot.get("has_occupancy_cache") and type(total) is int and total > 0
                 and type(occupied) is int and 0 <= occupied <= total)
    if snapshot.get("occupancy_consistent") is False:
        has_rooms, occupancy = False, {}
    if has_rooms:
        occupancy = {**occupancy, "occupancy_rate": round(100 * occupied / total, 1)}
    report = bridge.replenishment_cache or {}
    items = report.get("items") or []
    items = [r for r in items if isinstance(r, dict)] if isinstance(items, list) else []
    complete = (snapshot.get("has_replenishment_cache") and items and items == report["items"] and all(
        r.get("item") and r.get("item_label") and r.get("unit") and r.get("level") in ("normal", "urgent", "watch", "warning")
        and all(type(r.get(k)) is int and r[k] >= 0 for k in ("stock", "suggested")) for r in items
    ))
    source = getattr(config, "pms_inventory_source", "unknown")
    return {
        "bridge": snapshot,
        "inventory_source": source if source in {"sandbox", "connected"} else "unknown",
        "occupancy_state": state(has_rooms, occupancy.get("date")),
        "occupancy": occupancy or None,
        "replenishment_state": state(complete, report.get("date"), 1),
        "replenishment_items": items,
        "replenishment_alerts": [r for r in items if r.get("level") in ("urgent", "watch", "warning")],
        "replenishment_date": report.get("date"),
        "vip_welcome_count": vip_count,
        "public_view_url": config.pms_public_view_url,
    }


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
                   COUNT(CASE WHEN trigger_type = 'wake_word' THEN 1 END) AS wake_turns,
                   COUNT(CASE WHEN trigger_type = 'asr2llm' THEN 1 END) AS asr_turns,
                   COUNT(CASE WHEN trigger_type = 'audio2llm' THEN 1 END) AS audio_turns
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

        corrupt = conn.execute("""SELECT count(*) FROM events WHERE event_type NOT IN ('nav_task_event','pms_task_event')
            AND CASE WHEN json_valid(payload_json) THEN json_type(payload_json)!='object' ELSE 1 END""").fetchone()[0]
        integrity = {"corrupt_event_rows": corrupt}
        nav_outcomes, guide_stats = _nav_outcomes(conn, integrity)
        nav_arrived = sum(nav_outcomes.values())
        nav_terminal = len(nav_outcomes)
        nav_success_rate = round(100.0 * nav_arrived / nav_terminal, 1) if nav_terminal else 0.0

        checkin = dict(conn.execute("""
            SELECT COUNT(CASE WHEN lifecycle='completed' AND guidance_outcome='completed_verified'
                          AND degraded=0 AND gesture_status='completed' AND prompt_status='confirmed'
                          AND proof_source IN ('manual_staff_confirmed','simulated_kiosk','kiosk_receipt')
                          THEN 1 END) AS numerator,
                COUNT(CASE WHEN lifecycle!='active' THEN 1 END) AS denominator,
                COUNT(CASE WHEN degraded=1 OR guidance_outcome='completed_degraded' THEN 1 END) AS degraded_count,
                COUNT(CASE WHEN lifecycle='suspended' THEN 1 END) AS needs_review_count,
                COUNT(CASE WHEN lifecycle='completed' AND guidance_outcome IS NULL THEN 1 END) AS legacy_count,
                COUNT(CASE WHEN lifecycle='handed_over' THEN 1 END) AS handed_over_count,
                COUNT(CASE WHEN lifecycle='cancelled' THEN 1 END) AS cancelled_count,
                COUNT(CASE WHEN lifecycle='expired' THEN 1 END) AS expired_count,
                COUNT(CASE WHEN lifecycle='active' THEN 1 END) AS in_progress_count
            FROM checkin_sessions
            """).fetchone())

        prog_row = conn.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(CASE WHEN status='COMPLETED' THEN 1 ELSE 0 END), 0) AS completed_cnt,
                COALESCE(SUM(CASE WHEN status IN ('FAILED', 'CLEARANCE_BLOCKED', 'STOPPED') THEN 1 ELSE 0 END), 0) AS failed_cnt
            FROM program_runs
            """
        ).fetchone()

        pms_outcomes, vip_welcome_count, reception = _pms_outcomes(conn, integrity)

        unacked_row = conn.execute(
            "SELECT COUNT(*) AS cnt FROM alerts WHERE acknowledged=0"
        ).fetchone()

    total_dlg = int(dlg_row["total_turns"])
    resolved_dlg = int(dlg_row["resolved_turns"])
    chk_done, chk_terminal = checkin["numerator"], checkin["denominator"]
    prog_ok = int(prog_row["completed_cnt"])
    prog_terminal = prog_ok + int(prog_row["failed_cnt"])

    # The enclosing PMS result supersedes its navigation leg for the overall KPI.
    tasks = {**nav_outcomes, **pms_outcomes}
    overall_completed = resolved_dlg + chk_done + prog_ok + sum(v is True for v in tasks.values())
    overall_total = total_dlg + chk_terminal + prog_terminal + sum(v is not None for v in tasks.values())
    task_completion_rate = round(100.0 * overall_completed / overall_total, 1) if overall_total else 0.0

    if overall_completed < overall_total:
        task_completion_rate = min(task_completion_rate, 99.9)
    as_of = now_iso()
    return {
        "generated_at": as_of, "as_of": as_of,
        "data_integrity": {**integrity, "complete": not integrity["corrupt_event_rows"]},
        "checkin_breakdown": checkin, "reception_breakdown": reception,
        "completion_breakdown": {"numerator": overall_completed, "denominator": overall_total},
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
        "guide_stats": guide_stats,
        "dialogue_stats": {
            "total_turns": total_dlg,
            "resolved_turns": resolved_dlg,
            "ota_triggered_count": int(dlg_row["ota_count"]),
            "escalated_count": int(dlg_row["escalated_count"]),
            "by_lang": by_lang,
            "asr2llm_by_lang": {**dict.fromkeys(_LANGUAGES, 0), **{r["lang"]: r["asr_turns"] for r in lang_rows}},
            "audio2llm_by_lang": {**dict.fromkeys(_LANGUAGES, 0), **{r["lang"]: r["audio_turns"] for r in lang_rows}},
            "first_audio": first_audio,
        },
        "pms_summary": _pms_summary(pms_bridge, app_state.config, vip_welcome_count),
        "robot": robot_gateway.snapshot(),
        "mutex": mutex_lock.snapshot(),
        "recent_alerts": db.list_alerts(unacknowledged_only=False, limit=10),
    }
