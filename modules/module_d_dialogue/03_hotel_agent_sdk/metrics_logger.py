from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
CN_TZ = timezone(timedelta(hours=8))

DEFAULT_LOG_PATH = Path(__file__).resolve().parent / "logs" / "dialogue_metrics.jsonl"

_POI_RULES: list[tuple[str, tuple[str, ...]]] = [
    ("self_checkin", ("自助入住", "自助机", "房卡机", "self-check-in", "kiosk", "セルフチェックイン", "셀프 체크인")),
    ("front_desk", ("前台", "总台", "front desk", "フロント", "프런트")),
    ("restroom", ("洗手间", "卫生间", "厕所", "restroom", "toilet", "お手洗い", "トイレ", "화장실")),
    ("luggage", ("行李寄存", "存包", "寄行李", "luggage", "荷物預かり", "수하물")),
    ("elevator", ("电梯", "elevator", "エレベーター", "엘리베이터")),
    ("lobby_bar", ("大堂吧", "下午茶", "lobby lounge", "ロビーラウンジ", "로비 라운지")),
    ("ballroom", ("四季国际宴会厅", "宴会厅", "年代厅", "草坪", "ballroom")),
]


def detect_language(text: str) -> str:
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh"
    if re.search(r"[A-Za-z]", text):
        return "en"
    return "zh"


def detect_demand_category(text: str) -> str:
    t = text.lower()
    if any(k in t for k in ("早", "餐", "吃", "午", "晚", "下午茶", "送餐", "breakfast", "dinner", "朝食", "조식")):
        return "餐饮时间"
    if any(k in t for k in ("包厢", "楼", "厅", "健身", "洗衣", "乐园", "嬉水", "floor", "gym", "laundry")):
        return "楼层包厢"
    if any(k in t for k in ("南湖", "月河", "槜李", "博物馆", "天主堂", "西塘", "乌镇", "湘家荡", "梅花洲", "子城", "瓶山", "玩", "景点", "路线")):
        return "周边游玩"
    if any(k in t for k in ("带我去", "在哪", "怎么走", "引导", "guide", "way")):
        return "大堂带路"
    if any(k in t for k in ("入住", "退房", "身份证", "护照", "人脸", "未成年", "押金", "发票", "吸烟", "雪茄", "passport", "check in")):
        return "入住政策"
    if any(k in t for k in ("会议", "婚宴", "团建", "草坪")):
        return "会议婚宴"
    if any(k in t for k in ("停车", "充电", "外卖", "快递", "雨伞", "借", "parking", "주차")):
        return "设施借用"
    return "其他"


def detect_nav_poi(text: str) -> str | None:
    t = text.lower()
    if not any(k in t for k in ("带我去", "带我到", "带路", "怎么走", "guide me", "show me the way", "案内", "길 안내")):
        return None
    for poi_id, keywords in _POI_RULES:
        if any(k in t for k in keywords):
            return poi_id
    return None


class MetricsLogger:
    """Append structured JSONL turn metrics matching intent_and_api_contract.md."""

    def __init__(self, log_path: Path | str = DEFAULT_LOG_PATH) -> None:
        self._path = Path(log_path)
        self._path.parent.mkdir(parents=True, exist_ok=True)

    def record(
        self,
        *,
        session_id: str,
        event_id: str,
        user_text: str,
        normalized_text: str,
        route: str,
        assistant_text: str,
        elapsed_ms: float,
    ) -> None:
        payload: dict[str, Any] = {
            "event": "dialogue_turn_metrics",
            "session_id": session_id,
            "event_id": event_id,
            "timestamp": datetime.now(CN_TZ).isoformat(timespec="seconds"),
            "lang": detect_language(normalized_text),
            "total_elapsed_ms": round(elapsed_ms, 1),
            "route": route,
            "demand_category": detect_demand_category(normalized_text),
            "nav_poi_hint": detect_nav_poi(normalized_text),
            "ota_triggered": any(k in assistant_text for k in ("好评", "5-star", "レビュー", "리뷰")),
            "resolved": bool(assistant_text.strip()),
            "user_text": user_text,
            "normalized_text": normalized_text,
            "reply_chars": len(assistant_text),
        }
        try:
            with self._path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001
            logger.exception("metrics_write_failed")
