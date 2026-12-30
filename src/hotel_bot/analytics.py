"""Executive dashboard analytics aggregator and mock-only hotel showcase seeder.

HARD INVARIANT: `seed_mock_showcase()` MUST NEVER run when `state.mock` is False.
Robot activity is separate from the full-hotel demonstration ledger.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import logging
import math
import re
from typing import Any

from .config import Settings
from .db import Database
from .dialogue.fast_channel import FastChannel
from .dialogue.routing import protected_answer
from .guest_labels import sanitize_guest_label
from .pms.sources import PmsReader
from .robot.service import RobotService, _extract_battery_min_pct
from .state import AppState


logger = logging.getLogger(__name__)
CN_TZ = timezone(timedelta(hours=8))

DEMAND_CATEGORIES = (
    "早餐与餐饮",
    "大堂带路",
    "周边游玩",
    "客房设施",
    "入住与退房",
    "停车与充电",
    "礼仪互动",
    "其他咨询",
)

_CATEGORY_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "早餐与餐饮",
        re.compile(
            r"早餐|早饭|自助餐|嘉咖啡|嘉·咖啡|云禾|中餐厅|西餐厅|大堂吧|下午茶|送餐|吃饭|晚餐|午餐|餐厅|"
            r"breakfast|dining|restaurant|cafe|dinner|lunch|朝食|レストラン|조식|레스토랑",
            re.IGNORECASE,
        ),
    ),
    (
        "周边游玩",
        re.compile(
            r"南湖|槜李湖|月河|博物馆|子城|瓶山|天主堂|文生修道院|湘家荡|梅花洲|西塘|乌镇|景点|游玩|散步|高铁|南站|酱鸭|粽子|"
            r"park|scenic|museum|attraction|sightseeing|station|walk|観光|公園|관광|공원",
            re.IGNORECASE,
        ),
    ),
    (
        "停车与充电",
        re.compile(
            r"停车|车位|车牌|新能源|充电桩|充电|parking|charger|ev\b|駐車|주차",
            re.IGNORECASE,
        ),
    ),
    (
        "入住与退房",
        re.compile(
            r"入住|退房|开发票|发票|身份证|自助入住|房卡|续住|钟点房|押金|行李寄存|存包|外宾|护照|未成年|"
            r"check-?in|check-?out|invoice|luggage|baggage|passport|チェックイン|チェックアウト|체크인|체크아웃",
            re.IGNORECASE,
        ),
    ),
    (
        "客房设施",
        re.compile(
            r"健身房|洗衣房|洗衣|wi-?fi|无线网|泳池|嬉水池|儿童乐园|保险柜|安静|投屏|窗帘|洗漱|雨伞|轮椅|抽烟|吸烟|无烟|会议室|宴会厅|包厢|"
            r"gym|laundry|wifi|pool|smoke|room|ballroom|meeting|ジム|ランドリー|피트니스|세탁",
            re.IGNORECASE,
        ),
    ),
    (
        "礼仪互动",
        re.compile(
            r"比心|挥手|鞠躬|跳舞|合影|打太极|表扬|好评|满意|谢谢|感谢|"
            r"wave|heart|bow|dance|photo|thank|wonderful|great|ハート|踊って|감사|하트",
            re.IGNORECASE,
        ),
    ),
    (
        "大堂带路",
        re.compile(
            r"带我去|带路|洗手间|卫生间|厕所|电梯口|电梯|前台|总台|怎么走|"
            r"guide\s+me|take\s+me|restroom|toilet|elevator|front\s+desk|reception|案内|お手洗い|トイレ|안내|화장실|엘리베이터",
            re.IGNORECASE,
        ),
    ),
)


def classify_demand_category(
    *,
    intent: str = "",
    normalized_text: str = "",
    tool_calls: list[dict[str, Any]] | None = None,
) -> str:
    """Classify a dialogue turn into one of the 8 official Chinese hotel demand categories."""
    tool_names = {str(tc.get("name") or "") for tc in (tool_calls or []) if isinstance(tc, dict)}
    if (
        intent in ("guide", "guide_to", "guide_tour", "start_lobby_tour", "cancel_return", "stop_hold",
                   "wake_hold", "resume_guide")
        or tool_names.intersection({"guide_to", "guide_tour", "start_lobby_tour", "pause_guide", "resume_guide"})
    ):
        return "大堂带路"
    if intent in ("gesture", "perform_gesture", "trigger_ota") or (
        "perform_gesture" in tool_names or "trigger_ota" in tool_names
    ):
        return "礼仪互动"
    text = normalized_text or ""
    for category, pattern in _CATEGORY_RULES:
        if pattern.search(text):
            return category
    return "其他咨询"


def _percentile(sorted_vals: list[float], pct: float) -> float | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return round(sorted_vals[0], 1)
    idx = math.ceil((pct / 100.0) * len(sorted_vals)) - 1
    idx = max(0, min(idx, len(sorted_vals) - 1))
    return round(sorted_vals[idx], 1)


def _build_first_audio_group(latencies: list[float]) -> dict[str, Any]:
    count = len(latencies)
    if count == 0:
        return {
            "turns": 0,
            "samples": 0,
            "count": 0,
            "avg_ms": None,
            "mean_ms": None,
            "p95_ms": None,
            "under_2s_count": 0,
            "under_2s_rate": None,
            "within_2s_pct": None,
        }
    ordered = sorted(latencies)
    avg_ms = round(sum(ordered) / count, 1)
    p95_ms = _percentile(ordered, 95.0)
    under_2s = sum(1 for v in ordered if v <= 2000.0)
    rate = round(under_2s / count, 3)
    return {
        "turns": count,
        "samples": count,
        "count": count,
        "avg_ms": avg_ms,
        "mean_ms": avg_ms,
        "p95_ms": p95_ms,
        "under_2s_count": under_2s,
        "under_2s_rate": rate,
        "within_2s_pct": round(rate * 100.0, 1),
    }


def _parse_ts_cn(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
        return dt.astimezone(CN_TZ) if dt.tzinfo is not None else dt.replace(tzinfo=CN_TZ)
    except ValueError:
        return None


def _resolve_active_mode(state: AppState, telemetry: dict[str, Any], active_task: dict[str, Any] | None) -> str:
    if telemetry.get("estop") is True:
        return "ESTOP"
    if active_task and active_task.get("phase") in ("GUEST_STOPPING", "STOP_UNCONFIRMED"):
        return str(active_task["phase"])
    if state.unconfirmed_privacy_session:
        return "STOP_UNCONFIRMED"
    if telemetry.get("charging") is True:
        return "RECHARGING"
    if state.motion_paused:
        return "PAUSED"
    if state.privacy_session_id:
        return "CHECKIN_PRIVACY"
    if active_task:
        kind = str(active_task.get("kind") or "")
        if kind == "program":
            return "PROGRAM_PERFORMING"
        if kind == "checkin":
            return "CHECKIN_GUIDE"
        if kind in ("nav", "action"):
            phase = str(active_task.get("phase") or "")
            if phase in ("WAITING_GUEST", "GUEST_RESUMING", "RETURN_PAUSED", "RETURNING_ORIGIN",
                         "ARRIVED", "SPEAKING_ARRIVAL", "DWELLING", "WAITING_CONVERSATION", "STARTING"):
                return phase
            return "NAVIGATING"
    return "IDLE"


def build_dashboard_summary(
    db: Database,
    robot: RobotService,
    state: AppState,
    pms: PmsReader,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build executive dashboard summary directly from live SQLite tables and runtime state."""
    current = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)
    today_date = current.date()
    yesterday_date = today_date - timedelta(days=1)

    robot_status = robot.get_status()
    robot.refresh_wait_status()
    telemetry = robot_status.get("telemetry") if isinstance(robot_status.get("telemetry"), dict) else {}
    if not telemetry:
        telemetry = dict(state.robot_telemetry)
    active_task = state.get_active_task()
    pose = telemetry.get("pose") if isinstance(telemetry.get("pose"), dict) else {}
    battery_min = _extract_battery_min_pct(telemetry.get("battery_pct"))

    # --- Dialogue stats & top demands ---
    turns = db.list_dialogue_turns(limit=2000)
    by_lang: dict[str, int] = {"zh": 0, "en": 0, "ja": 0, "ko": 0}
    latencies_all: list[float] = []
    latencies_by_lang: dict[str, list[float]] = {"zh": [], "en": [], "ja": [], "ko": []}
    hourly_today = [0] * 24
    today_total = 0
    yesterday_total = 0
    resolved_turns = 0
    escalated_count = 0
    ota_from_turns = 0
    demand_counts: dict[str, int] = {cat: 0 for cat in DEMAND_CATEGORIES}

    for turn in turns:
        lang = str(turn.get("lang") or "zh")
        if lang not in by_lang:
            lang = "zh"
        by_lang[lang] += 1

        reply_text = str(turn.get("reply_text") or "").strip()
        if reply_text:
            resolved_turns += 1

        tool_calls = turn.get("tool_calls") if isinstance(turn.get("tool_calls"), list) else []
        tool_names = {str(tc.get("name") or "") for tc in tool_calls if isinstance(tc, dict)}
        if "trigger_ota" in tool_names:
            ota_from_turns += 1
        if "escalate_staff" in tool_names:
            escalated_count += 1

        elapsed = turn.get("elapsed_ms")
        if isinstance(elapsed, (int, float)) and not isinstance(elapsed, bool) and elapsed >= 0:
            val = float(elapsed)
            latencies_all.append(val)
            latencies_by_lang[lang].append(val)

        dt = _parse_ts_cn(turn.get("ts"))
        if dt is not None:
            d = dt.date()
            if d == today_date:
                today_total += 1
                hourly_today[dt.hour] += 1
            elif d == yesterday_date:
                yesterday_total += 1

        cat = classify_demand_category(
            intent=str(turn.get("intent") or ""),
            normalized_text=str(turn.get("normalized_text") or turn.get("user_text") or ""),
            tool_calls=tool_calls,
        )
        demand_counts[cat] = demand_counts.get(cat, 0) + 1

    # --- Navigation, OTA, Program & Check-in completion rates ---
    tracked_events = db.list_events_by_categories(("nav", "ota", "checkin"), limit=2000)
    ota_events = sum(1 for ev in tracked_events if ev["category"] == "ota" and ev["name"] == "ota_triggered")
    ota_triggered_count = max(ota_from_turns, ota_events)

    nav_arrived = sum(1 for ev in tracked_events if ev["category"] == "nav" and ev["name"] == "arrived")
    nav_failed_or_cancelled = sum(
        1
        for ev in tracked_events
        if ev["category"] == "nav"
        and ev["name"] == "ended"
        and str((ev.get("payload") or {}).get("status") or "").upper() in ("FAILED", "ABORTED", "CANCELLED", "CANCELED")
    )
    nav_total_terminal = nav_arrived + nav_failed_or_cancelled
    nav_success_rate = round(nav_arrived / nav_total_terminal, 3) if nav_total_terminal > 0 else 0.0

    prog_runs = db.list_program_runs(limit=100)
    prog_completed = sum(1 for r in prog_runs if r.get("status") == "completed")
    prog_terminal = sum(1 for r in prog_runs if r.get("status") in ("completed", "stopped", "blocked", "failed"))

    checkin_sessions = db.list_checkin_sessions(limit=100)
    chk_completed = sum(1 for s in checkin_sessions if s.get("status") == "completed")
    chk_terminal = sum(
        1 for s in checkin_sessions if s.get("status") in ("completed", "handoff", "cancelled", "timed_out")
    )

    task_num = nav_arrived + prog_completed + chk_completed
    task_den = nav_total_terminal + prog_terminal + chk_terminal
    task_completion_rate = round(task_num / task_den, 3) if task_den > 0 else 0.0

    total_turns = len(turns)
    avg_response_ms = round(sum(latencies_all) / len(latencies_all), 1) if latencies_all else None
    ota_conversion_rate = round(ota_triggered_count / total_turns, 3) if total_turns > 0 else 0.0

    top_demands = [
        {"category": cat, "count": cnt}
        for cat, cnt in sorted(demand_counts.items(), key=lambda kv: (-kv[1], DEMAND_CATEGORIES.index(kv[0])))
        if cnt > 0
    ]

    # --- PMS occupancy & replenishment alerts ---
    view = pms.overview(today_date)
    rooms, bookings, forecast = view["rooms"], view["bookings"], view["forecast"]
    pms_stats = view.get("stats") if isinstance(view.get("stats"), dict) else {}

    total_rooms = len(rooms)
    occupied_rooms = sum(1 for r in rooms if r.get("status") == "occupied")
    dirty_rooms = sum(1 for r in rooms if r.get("status") == "dirty")
    checked_out_count = sum(1 for b in bookings if b["status"] == "checked_out"
                            and (b.get("departed_on") or b["check_out"]) == today_date.isoformat())
    checked_in_today_bookings = sum(1 for b in bookings if b["status"] == "checked_in"
                                  and (b.get("arrived_on") or b["check_in"]) == today_date.isoformat())
    stayovers = max(0, occupied_rooms - checked_in_today_bookings)

    shortage_rows = [f for f in forecast if f.get("reorder_triggered") or int(f.get("replenish_qty") or 0) > 0]
    shortage_rows.sort(key=lambda f: (-int(f.get("recommended_order_qty", f["replenish_qty"])), int(f["stock"]) - int(f["safety"])))
    replenishment_alerts = [
        {
            "item": f["item"],
            "label_zh": f["label_zh"],
            "stock": int(f["stock"]),
            "safety": int(f["safety"]),
            "demand_3d": int(f["demand_3d"]),
            "suggested": int(f.get("recommended_order_qty", f["replenish_qty"])),
            "advance_qty": (f.get("advance_plan") or {}).get("advance_qty", 0),
            "after_advance_qty": (f.get("advance_plan") or {}).get("order_qty"),
            "incoming_qty": f.get("incoming_qty", 0),
            "overdue_qty": f.get("overdue_qty", 0),
            "next_eta": f.get("next_eta"),
            "unit": f["unit"],
            "level": "urgent" if int(f["stock"]) <= int(f["safety"]) else "warning",
        }
        for f in shortage_rows
    ]

    today_str = today_date.isoformat()
    raw_core = pms_stats.get("core_status_counts")
    if isinstance(raw_core, dict):
        core_status_counts = {
            "vacant_clean": int(raw_core.get("vacant_clean") or 0),
            "occupied": int(raw_core.get("occupied") or 0),
            "expected_arrival": int(raw_core.get("expected_arrival") or 0),
            "expected_departure": int(raw_core.get("expected_departure") or 0),
        }
    else:
        due_out_set = {
            str(b.get("room_no") or "")
            for b in bookings
            if b.get("status") == "checked_in" and b.get("check_out") and str(b["check_out"]) <= today_str
        }
        arr_set = {
            str(b.get("room_no") or "")
            for b in bookings
            if b.get("status") == "reserved"
            and (not b.get("check_in") or str(b["check_in"]) <= today_str)
            and (not b.get("check_out") or str(b["check_out"]) > today_str)
        }
        core_status_counts = {
            "vacant_clean": sum(
                1
                for r in rooms
                if r.get("status") == "vacant_clean"
                and r.get("room_no") not in due_out_set
                and r.get("room_no") not in arr_set
            ),
            "occupied": occupied_rooms,
            "expected_arrival": sum(1 for r in rooms if r.get("room_no") in arr_set),
            "expected_departure": sum(1 for r in rooms if r.get("room_no") in due_out_set),
        }

    raw_exceptions = view.get("exceptions") if isinstance(view.get("exceptions"), list) else []
    safe_exception_items = [
        {
            "id": str(ex.get("id") or ""),
            "type": str(ex.get("type") or ""),
            "label_zh": str(ex.get("label_zh") or ""),
            "severity": str(ex.get("severity") or ""),
            "room_no": str(ex.get("room_no") or ""),
            "booking_id": ex.get("booking_id"),
            "booking_ref": str(ex.get("booking_ref") or ""),
            "guest_label": sanitize_guest_label(str(ex.get("guest_label") or "")) if ex.get("guest_label") else "",
            "check_in": ex.get("check_in"),
            "check_out": ex.get("check_out"),
            "room_status": str(ex.get("room_status") or ""),
            "message": str(ex.get("message") or ""),
            "suggested_action": str(ex.get("suggested_action") or ""),
        }
        for ex in raw_exceptions[:20]
        if isinstance(ex, dict)
    ]
    overdue_checkout_count = int(
        pms_stats.get("overdue_checkout_count")
        if pms_stats.get("overdue_checkout_count") is not None
        else sum(1 for e in safe_exception_items if e["type"] == "overdue_checkout")
    )
    rush_room_count = int(
        pms_stats.get("rush_room_count")
        if pms_stats.get("rush_room_count") is not None
        else sum(1 for e in safe_exception_items if e["type"] == "rush_room")
    )
    exception_total = int(
        pms_stats.get("exception_count")
        if pms_stats.get("exception_count") is not None
        else len(raw_exceptions)
    )

    return {
        "generated_at": current.isoformat(timespec="seconds"),
        "mock": bool(state.mock),
        "robot": {
            "online": bool(robot_status.get("online")),
            "active_mode": _resolve_active_mode(state, telemetry, active_task),
            "battery_pct": int(round(battery_min)) if battery_min is not None else None,
            "charging": telemetry.get("charging") if isinstance(telemetry.get("charging"), bool) else None,
            "estop": telemetry.get("estop") if isinstance(telemetry.get("estop"), bool) else None,
            "localization_ok": bool(telemetry.get("localization_ok")) if telemetry else False,
            "floor": str(pose.get("floor") or ""),
            "motion_paused": bool(state.motion_paused),
            "motion_pause_reason": state.motion_pause_reason,
            "proactive_muted": bool(state.proactive_muted),
            "active_task": active_task,
        },
        "kpis": {
            "total_dialogue_turns": total_turns,
            "avg_response_ms": avg_response_ms,
            "ota_triggered_count": ota_triggered_count,
            "nav_arrived_count": nav_arrived,
            "nav_total_terminal": nav_total_terminal,
            "nav_success_rate": nav_success_rate,
            "task_completion_rate": task_completion_rate,
        },
        "top_demands": top_demands,
        "dialogue_stats": {
            "total_turns": total_turns,
            "resolved_turns": resolved_turns,
            "escalated_count": escalated_count,
            "by_lang": by_lang,
            "ota_triggered_count": ota_triggered_count,
            "ota_conversion_rate": ota_conversion_rate,
            "hourly_today": hourly_today,
            "today_total": today_total,
            "yesterday_total": yesterday_total,
            "first_audio": {
                "overall": _build_first_audio_group(latencies_all),
                "by_lang": {code: _build_first_audio_group(latencies_by_lang[code]) for code in ("zh", "en", "ja", "ko")},
            },
        },
        "pms_summary": {
            "source_label": view["stats"]["label"],
            "horizon_days": view.get("horizon_days", 3),
            "open_tasks_count": pms_stats.get("open_tasks_count", 0),
            "overdue_purchases": pms_stats.get("overdue_purchases", 0),
            "sync_error": view["stats"]["sync_error"],
            "synced_at": view["stats"]["synced_at"],
            "source_revision": view.get("source_revision"),
            "occupancy": {
                "occupied": occupied_rooms,
                "total": total_rooms,
                "occupancy_rate": round(occupied_rooms / total_rooms, 3) if total_rooms else 0.0,
                "stayovers": stayovers,
                "checked_out": checked_out_count,
                "dirty": dirty_rooms,
                "date": today_date.isoformat(),
            },
            "shortage_items": len(shortage_rows),
            "replenishment_alerts": replenishment_alerts,
            "core_status_counts": core_status_counts,
            "exceptions": {
                "overdue_checkout_count": overdue_checkout_count,
                "rush_room_count": rush_room_count,
                "total": exception_total,
                "items": safe_exception_items,
            },
        },
        "unacked_alerts_count": db.count_unacked_alerts(),
        "recent_events": db.list_events(limit=25),
    }


# --- Mock-Only Realistic Hotel Showcase Seeder (Jiaxing Nanhu Landison Hotel) ---

# Synthetic dashboard history only. Empty fast replies are rendered by the real offline matcher.
_DEMO_DIALOGUE_TURNS: tuple[tuple[str, str, str, str, list[dict[str, Any]], str, float, int], ...] = (
    # (lang, channel, user_text, intent, tool_calls, reply_text, elapsed_ms, hour_slot)
    ("zh", "fast", "带我去前台", "guide", [{"name": "guide_to", "arguments": {"poi_id": "front_desk"}}], "", 28.4, 7),
    ("zh", "fast", "早餐几点开始", "faq", [], "", 19.2, 7),
    ("en", "fast", "What are the breakfast hours?", "faq", [], "", 24.5, 7),
    ("zh", "fast", "带我去全日餐厅", "guide", [{"name": "guide_to", "arguments": {"poi_id": "restaurant"}}], "", 31.0, 8),
    ("ja", "fast", "朝食は何時からですか", "faq", [], "", 26.8, 8),
    ("zh", "slow", "嘉咖啡自助早餐儿童怎么收费？", "llm", [], "@faq:24", 840.5, 8),
    ("zh", "fast", "带我去洗手间", "guide", [{"name": "guide_to", "arguments": {"poi_id": "restroom"}}], "", 22.1, 8),
    ("ko", "fast", "화장실 안내해 주세요", "guide", [{"name": "guide_to", "arguments": {"poi_id": "restroom"}}], "", 29.7, 9),
    ("zh", "slow", "去南湖景区怎么走，大概要多久？", "llm", [], "您打算自驾还是乘坐公共交通？", 910.2, 9),
    ("en", "slow", "How far is Jiaxing South Station from here?", "llm", [], "Do you need a driving estimate or a route by public transport?", 1120.4, 9),
    ("zh", "fast", "几点退房", "faq", [], "", 18.6, 9),
    ("zh", "fast", "带我去自助入住机", "guide", [{"name": "guide_to", "arguments": {"poi_id": "self_checkin"}}], "", 25.3, 10),
    ("zh", "slow", "地下停车场免费吗？有新能源充电桩吗？", "llm", [], "充电费用及空位情况请向前台确认。", 965.0, 10),
    ("en", "fast", "Please guide me to the elevator", "guide", [{"name": "guide_to", "arguments": {"poi_id": "elevator"}}], "", 30.2, 10),
    ("zh", "fast", "健身房几点开", "faq", [], "", 20.8, 10),
    ("ja", "slow", "近くに散歩できる公園はありますか？", "llm", [], "どれくらいお時間がありますか。", 1190.6, 11),
    ("zh", "fast", "带我去行李寄存处", "guide", [{"name": "guide_to", "arguments": {"poi_id": "luggage"}}], "", 27.4, 11),
    ("zh", "slow", "12楼云禾中餐厅中午几点营业？", "llm", [], "@faq:56", 880.3, 11),
    ("zh", "fast", "带我去四季国际宴会厅", "guide", [{"name": "guide_to", "arguments": {"poi_id": "ballroom"}}], "", 24.9, 12),
    ("zh", "slow", "你们大堂服务真贴心，体验非常棒！", "trigger_ota", [{"name": "trigger_ota", "arguments": {"reason": "guest_praise"}}], "非常感谢您的认可！欢迎离店后在原预订平台分享您的真实入住体验。", 790.4, 12),
    ("en", "slow", "Thank you, the staff and robot service here are wonderful!", "trigger_ota", [{"name": "trigger_ota", "arguments": {"reason": "guest_praise"}}], "Thank you so much for your kind words! You are welcome to share your stay experience on your booking platform.", 1040.0, 12),
    ("zh", "fast", "洗衣房在哪", "faq", [], "", 19.5, 13),
    ("ko", "slow", "체크아웃 후 짐 보관이 가능한가요?", "llm", [], "수하물 보관 조건과 요금은 프런트에 문의해 주세요.", 1260.0, 13),
    ("zh", "slow", "退房后想顺便去月河历史街区逛逛，推荐吗？", "llm", [], "您有多少时间？需要预留赶车时间吗？", 930.8, 13),
    ("zh", "fast", "比心", "gesture", [{"name": "perform_gesture", "arguments": {"gesture_id": "hand_heart"}}], "", 33.2, 14),
    ("zh", "slow", "下午茶几点开始？需要预约吗？", "llm", [], "@faq:60", 870.1, 14),
    ("en", "fast", "Where is the Chinese restaurant?", "faq", [], "", 23.4, 14),
    ("ja", "slow", "とても親切な案内をありがとうございます！", "trigger_ota", [{"name": "trigger_ota", "arguments": {"reason": "guest_praise"}}], "温かいお言葉をありがとうございます。チェックアウト後にご予約サイトでご感想をお寄せいただけますと幸いです。", 1140.5, 15),
    ("zh", "slow", "酒店有室内泳池吗？小朋友想玩水", "llm", [], "室内泳池信息暂未收录，请向前台确认。", 1015.0, 15),
    ("zh", "fast", "哪里可以抽烟", "faq", [], "", 21.6, 15),
    ("zh", "slow", "入住体验很满意，服务特别周到", "trigger_ota", [{"name": "trigger_ota", "arguments": {"reason": "guest_praise"}}], "非常感谢您的好评与认可！欢迎离店后在原预订平台分享真实入住体验。", 760.2, 16),
    ("en", "slow", "We need help arranging a corporate banquet room on 2F.", "escalate_staff", [{"name": "escalate_staff", "arguments": {"reason": "banquet_sales_inquiry"}}], "Your request has been logged. Please contact reception for immediate assistance.", 1350.0, 16),
    ("zh", "fast", "挥挥手", "gesture", [{"name": "perform_gesture", "arguments": {"gesture_id": "wave_hands"}}], "", 26.0, 17),
    ("ko", "slow", "친절한 서비스 정말 감사합니다!", "trigger_ota", [{"name": "trigger_ota", "arguments": {"reason": "guest_praise"}}], "따뜻한 칭찬 감사드립니다. 체크아웃 후 예약 플랫폼에 소중한 후기를 남겨 주시면 감사하겠습니다.", 1290.0, 17),
    ("zh", "slow", "外宾持护照入住可以在自助机办理吗？今天服务很棒", "trigger_ota", [{"name": "trigger_ota", "arguments": {"reason": "guest_praise"}}], "自助机是否支持护照请向前台确认，感谢您的肯定！", 1480.0, 18),
    ("en", "slow", "Is underground parking free for hotel guests? Great hotel!", "trigger_ota", [{"name": "trigger_ota", "arguments": {"reason": "guest_praise"}}], "Please check with reception for help with parking. Thank you!", 1620.0, 19),
    ("ja", "fast", "フロントまで案内してください", "guide", [{"name": "guide_to", "arguments": {"poi_id": "front_desk"}}], "", 30.5, 19),
)

_DEMO_NAV_ARRIVALS: tuple[tuple[str, str], ...] = (
    ("front_desk", "zh"),
    ("restaurant", "zh"),
    ("restroom", "zh"),
    ("restroom", "ko"),
    ("self_checkin", "zh"),
    ("elevator", "en"),
    ("luggage", "zh"),
    ("ballroom", "zh"),
    ("front_desk", "ja"),
    ("elevator", "zh"),
    ("front_desk", "zh"),
)


def seed_mock_showcase(
    db: Database,
    state: AppState,
    *,
    force_reset: bool = False,
    fast: FastChannel | None = None,
    now: datetime | None = None,
) -> bool:
    """Populate realistic Jiaxing Nanhu Landison showcase data in --mock mode ONLY.

    Strictly refuses to execute when `state.mock` is False.
    """
    if not state.mock:
        raise PermissionError("Mock showcase seeding is strictly forbidden in real robot mode")

    current = (now or datetime.now(CN_TZ)).astimezone(CN_TZ)

    def _ago(minutes: float) -> str:
        clamped = max(0.5, float(minutes))
        return (current - timedelta(minutes=clamped)).isoformat(timespec="seconds")

    # Spread 37 dialogue turns chronologically across the past ~10 hours ending 3 minutes ago,
    # guaranteeing every timestamp is strictly <= current (splitting naturally across
    # yesterday_total + today_total in early-morning hours, and never populating future hours).
    if fast is None:
        settings = Settings()
        fast = FastChannel.from_files(settings.fast_intents_path, settings.pois_path)
    total_demo = len(_DEMO_DIALOGUE_TURNS)
    span_minutes = min(600, max(120, current.hour * 45 + 180)) if current.hour >= 8 else 600

    with db.transaction(immediate=True):
        if force_reset:
            db.reset_showcase()
        elif db.count_dialogue_turns() > 0:
            return False

        # Seed realistic 4-lang dialogue turns chronologically (oldest -> newest, all <= current).
        # Reserve the last 4 turns within the last 25 minutes so even at 00:30 today_total > 0.
        pending_events: list[tuple[datetime, str, str, dict[str, Any]]] = []
        for idx, (lang, channel, user_text, intent, tool_calls, reply_text, elapsed_ms, _hour_slot) in enumerate(
            _DEMO_DIALOGUE_TURNS
        ):
            if channel == "fast" and not reply_text:
                result = fast.match(user_text, session_id="__demo_only__")
                if not result:
                    raise ValueError(f"快答演示第 {idx + 1} 条未匹配，请复核示例问法")
                reply_text = result.reply
            elif reply_text.startswith("@faq:"):
                row = int(reply_text.removeprefix("@faq:"))
                reply_text = protected_answer(row, fast.knowledge.answers[row])
            if idx >= total_demo - 4:
                mins_ago = 3 + (total_demo - 1 - idx) * 6
            else:
                frac = 1.0 - (idx / max(1, total_demo - 4))
                mins_ago = 28 + round(frac * (span_minutes - 28))
            dt = current - timedelta(minutes=mins_ago)
            ts = dt.isoformat(timespec="seconds")
            db.record_dialogue_turn(
                session_id=f"demo_guest_{(idx % 12) + 1:02d}",
                lang=lang,
                channel=channel,
                user_text=user_text,
                normalized_text=user_text,
                intent=intent,
                tool_calls=tool_calls,
                reply_text=reply_text,
                elapsed_ms=elapsed_ms,
                cached_tokens=1850 if channel == "slow" else None,
                ts=ts,
            )
            if any(tc.get("name") == "trigger_ota" for tc in tool_calls):
                pending_events.append((dt, "ota", "ota_triggered", {"reason": "guest_praise", "lang": lang}))

        # Queue realistic nav arrival events (11 arrived + 1 cancelled -> 91.7% success), all <= current.
        for idx, (poi_id, lang) in enumerate(_DEMO_NAV_ARRIVALS):
            mins_ago = 12 + (len(_DEMO_NAV_ARRIVALS) - idx) * 24
            dt = current - timedelta(minutes=mins_ago)
            pending_events.append((dt, "nav", "arrived", {"task_id": 200 + idx, "poi_id": poi_id, "lang": lang}))
        pending_events.append(
            (
                current - timedelta(minutes=95),
                "nav",
                "ended",
                {"task_id": 299, "poi_id": "ballroom", "status": "CANCELLED"},
            )
        )

        # Seed completed program runs & check-in sessions + chronological business events.
        db.record_program_run(
            "prog_nanhu_wedding_welcome",
            "南湖婚宴迎宾主持",
            "completed",
            "全程顺利完成",
            ts=_ago(140),
        )
        db.record_program_run(
            "prog_lobby_solo_dance",
            "大堂活力迎宾快闪",
            "completed",
            "大堂迎宾互动完成",
            ts=_ago(35),
        )
        db.upsert_checkin_session(
            session_id="chk_demo_01",
            guest_label="王女士",
            lang="zh",
            step="completed",
            status="completed",
            retries=0,
        )
        db.upsert_checkin_session(
            session_id="chk_demo_02",
            guest_label="林女士",
            lang="en",
            step="completed",
            status="completed",
            retries=0,
        )
        pending_events.append(
            (
                current - timedelta(minutes=34),
                "program",
                "run_finished",
                {"program_id": "prog_lobby_solo_dance", "name": "大堂活力迎宾快闪", "status": "completed"},
            )
        )
        pending_events.append(
            (current - timedelta(minutes=8), "head_screen", "played", {"asset_id": "hotel_expr_welcome", "repeat": -1})
        )

        # Insert all events in strict chronological order so `ORDER BY id DESC` is always newest-first.
        pending_events.sort(key=lambda item: item[0])
        for dt, cat, name, payload in pending_events:
            db.record_event(cat, name, payload, ts=dt.isoformat(timespec="seconds"))

        # Seed 1 mild unacknowledged sample alert 11 minutes ago (strictly <= current).
        db.record_alert(
            "WARN",
            "CHECKIN_DOCUMENT_TIP",
            "演示提醒 · 如需护照核验协助，请联系一楼前台",
            ts=_ago(11),
        )
    logger.info("mock_showcase_seeded turns=%d", len(_DEMO_DIALOGUE_TURNS))
    return True
