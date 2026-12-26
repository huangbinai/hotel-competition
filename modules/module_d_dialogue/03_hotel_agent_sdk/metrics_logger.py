from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from controlled_policy import detect_policy_language
from guide_confirmation import (
    GuideConfirmation,
    GuideTurn,
    direct_guide_accepted_reply,
    guide_rejected_reply,
    nav_cancel_failed_reply,
    nav_cancel_idle_reply,
    turn_key as guide_key,
)
from hub_bridge import (
    HubBridge,
    VALID_TRIGGER_TYPES,
    build_dialogue_metrics_event,
    build_nav_cancel_event,
    build_nav_request_event,
    measured_first_audio,
    opaque_id,
)

logger = logging.getLogger(__name__)
CN_TZ = timezone(timedelta(hours=8))

DEFAULT_LOG_PATH = Path(__file__).resolve().parent / "logs" / "dialogue_metrics.jsonl"
_CONTRACTS_POI_PATH = (
    Path(__file__).resolve().parents[3] / "contracts" / "poi_catalog.json"
)

# Priority order prevents substring collisions (e.g. self_checkin before front_desk).
_POI_MATCH_ORDER: tuple[str, ...] = (
    "welcome_origin",
    "self_checkin",
    "restaurant",
    "charging_station",
    "front_desk",
    "elevator",
    "restroom",
    "luggage",
    "ballroom",
)

_FALLBACK_POI_CATALOG: list[dict[str, Any]] = [
    {
        "poi_id": "welcome_origin",
        "name_zh": "迎宾原点",
        "voice_triggers": ["迎宾原点", "回原点", "归位", "原点", "welcome origin", "home"],
    },
    {
        "poi_id": "front_desk",
        "name_zh": "前台",
        "voice_triggers": ["前台", "总台", "办入住", "开发票", "退房", "人工办理", "front desk", "フロント", "프런트"],
    },
    {
        "poi_id": "self_checkin",
        "name_zh": "自助入住机",
        "voice_triggers": ["自助入住机", "入住机", "自助入住", "自助机", "刷身份证机", "房卡机", "self-check-in", "kiosk", "セルフチェックイン", "셀프 체크인"],
    },
    {
        "poi_id": "elevator",
        "name_zh": "电梯口",
        "voice_triggers": ["电梯口", "电梯", "上楼", "去客房", "乘梯", "elevator", "エレベーター", "엘리베이터"],
    },
    {
        "poi_id": "restroom",
        "name_zh": "洗手间",
        "voice_triggers": ["洗手间", "卫生间", "厕所", "WC", "restroom", "toilet", "お手洗い", "トイレ", "화장실"],
    },
    {
        "poi_id": "luggage",
        "name_zh": "行李寄存处",
        "voice_triggers": ["行李寄存", "存包", "放行李", "寄行李", "luggage", "荷物預かり", "수하물"],
    },
    {
        "poi_id": "restaurant",
        "name_zh": "全日餐厅",
        "voice_triggers": ["全日餐厅", "早餐厅"],
    },
    {
        "poi_id": "ballroom",
        "name_zh": "四季国际宴会厅",
        "voice_triggers": ["四季国际宴会厅", "宴会厅", "四季宴会厅", "四季厅", "会议室", "ballroom"],
    },
    {
        "poi_id": "charging_station",
        "name_zh": "机器人充电桩",
        "voice_triggers": ["机器人充电桩", "回充点"],
    },
]

_NAV_INTENT_TRIGGERS: tuple[str, ...] = (
    "带我去",
    "带我到",
    "带路",
    "怎么走",
    "怎么去",
    "在哪",
    "在哪里",
    "哪里有",
    "去哪里",
    "前往",
    "回原点",
    "返回迎宾原点",
    "回到迎宾原点",
    "回迎宾原点",
    "返回迎宾位",
    "回到迎宾位",
    "回迎宾位",
    "归位",
    "guide me",
    "show me the way",
    "take me to",
    "where is",
    "how to get to",
    "案内",
    "どこ",
    "길 안내",
    "안내해",
    "어디",
)

# A POI hint covers questions as well as requests. Motion needs a full imperative
# with one exact destination, never a substring of a conditional or a quotation.
_GUIDE_PATTERNS = {
    "zh": r"(?:(?:你好|您好)[，,]\s*)?(?:请|麻烦你?)?带我[去到]\s*(.+?)",
    "en": r"(?:please\s+)?(?:take|guide)\s+me\s+to\s+(?:the\s+)?(.+?)",
    "ja": r"(.+?)(?:まで|へ|に)案内してください",
    "ko": r"(.+?)(?:으로|로)\s*안내해\s*주세요",
}

def load_poi_catalog() -> list[dict[str, Any]]:
    """Load the 9 standard POIs from contracts/poi_catalog.json with built-in fallback."""
    if _CONTRACTS_POI_PATH.exists():
        try:
            data = json.loads(_CONTRACTS_POI_PATH.read_text(encoding="utf-8"))
            pois = data.get("pois")
            if isinstance(pois, list) and pois:
                return pois
        except Exception:  # noqa: BLE001
            logger.exception("poi_catalog_load_failed path=%s", _CONTRACTS_POI_PATH)
    return list(_FALLBACK_POI_CATALOG)


def get_poi_catalog_map() -> dict[str, dict[str, Any]]:
    """Return poi_id -> POI definition mapping."""
    return {str(poi["poi_id"]): poi for poi in load_poi_catalog() if "poi_id" in poi}


def _build_poi_rules(catalog) -> list[tuple[str, tuple[str, ...]]]:
    ordered_ids = [pid for pid in _POI_MATCH_ORDER if pid in catalog]
    for pid in catalog:
        if pid not in ordered_ids:
            ordered_ids.append(pid)

    rules: list[tuple[str, tuple[str, ...]]] = []
    for pid in ordered_ids:
        entry = catalog[pid]
        triggers = [str(t).strip().lower() for t in entry.get("voice_triggers", []) if str(t).strip()]
        name_zh = str(entry.get("name_zh") or "").strip().lower()
        if name_zh and name_zh not in triggers:
            triggers.insert(0, name_zh)
        rules.append((pid, tuple(triggers)))
    return rules


def _read_information_only() -> dict[str, int]:
    try:
        data = json.loads(_CONTRACTS_POI_PATH.read_text(encoding="utf-8"))
        return {name: row["floor"] for row in data.get("information_only", []) for name in row["aliases"]}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return {}


_INFO_ONLY = _read_information_only()


def _location_reply(text: str) -> str:
    cleaned = text.strip().rstrip("。！.!?？")
    match = re.fullmatch(_GUIDE_PATTERNS["zh"], cleaned)
    if match:
        name = match[1].strip()
    elif re.search(r"带我去|带我到|带我过去|带路|领我去|带我找|带我一趟", cleaned) and not re.search(
        r"在哪|哪里|几楼|几层|怎么走", cleaned
    ):
        # Catch natural phrasings around ambiguous or info-only targets (e.g. "麻烦带我去一下南湖厅").
        if re.search(r"汽车充电|新能源充电|电车充电|充电桩", cleaned):
            name = "充电桩"
        else:
            hit = next((alias for alias in sorted(_INFO_ONLY, key=len, reverse=True) if alias in cleaned), "")
            if hit:
                name = hit
            elif "会议区" in cleaned:
                name = "会议区"
            elif "餐厅" in cleaned and not any(k in cleaned for k in ("全日餐厅", "早餐厅")):
                name = "餐厅"
            else:
                return ""
    else:
        return ""
    if name in {"餐厅", "会议区"}:
        return "您想去的是哪一处？请告诉我具体名称，我可以先帮您确认位置。"
    if name in {"充电桩", "汽车充电桩", "新能源充电桩"}:
        return "如需车辆充电，请向前台确认停车场充电位置。"
    if name not in _INFO_ONLY:
        return ""
    floor = _INFO_ONLY[name]
    direction = "请从一楼大堂乘电梯前往。" if floor > 1 else ""
    return f"{name}在{floor}楼。{direction}如需协助，请联系前台。"


_CATALOG = get_poi_catalog_map()
_POI_RULES: list[tuple[str, tuple[str, ...]]] = _build_poi_rules(_CATALOG)


def explicit_guide_target(text: str) -> str | None:
    utterance = text.strip().lower().rstrip("。.!！").strip()
    lang = detect_language(utterance)
    match = re.fullmatch(_GUIDE_PATTERNS[lang], utterance)
    if not match:
        return None
    target = match.group(1).strip().replace("二楼会议室", "2楼会议室")
    if detect_language(target) != lang:
        return None
    matches = [pid for pid, row in _CATALOG.items()
               if target in {word.lower() for word in row.get("guide_targets", [])}]
    if len(matches) == 1 and matches[0] not in {"charging_station", "welcome_origin"}:
        return matches[0]
    return None


detect_language = detect_policy_language


def detect_demand_category(text: str) -> str:
    t = text.lower()
    if re.search(r"带我[去到]|带路|(?:take|guide) me to|案内してください|안내해\s*주세요", t):
        return "大堂带路"
    if re.search(r"在哪|几楼|几层|怎么走|哪里有|where (?:is|are)|どこ|어디", t) and not re.search(
        r"景点|博物馆|古镇|梅花洲|南湖景区|槜李湖|月河历史", t
    ):
        return "楼层包厢"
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
    t = text.lower().replace("二楼会议室", "2楼会议室")
    if any(name in t for name in _INFO_ONLY) or re.search(r"汽车充电|新能源|电车充电", t):
        return None
    if not any(trigger in t for trigger in _NAV_INTENT_TRIGGERS):
        return None
    for poi_id, keywords in _POI_RULES:
        if any(k in t for k in keywords):
            return poi_id
    return None


def direct_guide_reply(raw: str, normalized: str) -> str:
    """Use only catalog names. Allow ASR-corrected normalized text when it names a unique guidable POI."""
    del raw
    poi = explicit_guide_target(normalized)
    if not poi or detect_nav_poi(normalized) != poi:
        return ""
    lang = detect_language(normalized)
    entry = _CATALOG[poi]
    if lang == "zh":
        name = entry.get("guide_name_zh") or entry.get("name_zh")
        return direct_guide_accepted_reply(poi, lang, str(name)) if name else ""
    if lang == "en":
        name = entry.get("guide_name_en") or entry.get("name_en")
        return direct_guide_accepted_reply(poi, lang, str(name)) if name else ""
    # For Japanese and Korean, use the first localized label in the POI contract.
    script = r"[\u3040-\u30ff]" if lang == "ja" else r"[\uac00-\ud7af]"
    name = next((s for s in entry["voice_triggers"] if re.search(script, s)), None)
    if not name:
        return ""
    return direct_guide_accepted_reply(poi, lang, str(name))


class MetricsLogger:
    """Append structured JSONL turn metrics and asynchronously push to Hub."""

    def __init__(
        self,
        log_path: Path | str = DEFAULT_LOG_PATH,
        *,
        hub_bridge: HubBridge | None = None,
        auto_hub_bridge: bool = True,
    ) -> None:
        self._path = Path(log_path)
        self._guide = GuideConfirmation(get_poi_catalog_map())
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._hub_bridge = hub_bridge if hub_bridge is not None else (
            HubBridge.from_env() if auto_hub_bridge else None
        )

    @property
    def hub_bridge(self) -> HubBridge | None:
        return self._hub_bridge

    def begin_guide(self, *, session_id, event_id, user_text, normalized_text,
                    trigger_type="asr2llm", mute=(False, 0)) -> GuideTurn:
        return self._guide.begin(
            session_id, event_id, user_text, normalized_text, trigger_type,
            detect_nav_poi(normalized_text), mute, _location_reply(normalized_text),
            is_direct_command=bool(explicit_guide_target(normalized_text)),
            info_only_aliases=tuple(_INFO_ONLY.keys()),
        )

    def clear_guide(self):
        self._guide.clear()

    def dispatch_guide_sync(
        self,
        *,
        session_id: str,
        event_id: str,
        user_text: str,
        normalized_text: str,
        trigger_type: str = "asr2llm",
        guide_turn: GuideTurn,
        mute: tuple[bool, int] = (False, 0),
        timeout_sec: float = 2.0,
    ) -> tuple[bool, str | None, str]:
        """Synchronously dispatch a ready guide turn to Hub and return (dispatched, reason, speech)."""
        key = guide_key(session_id, event_id, user_text, normalized_text, trigger_type)
        poi = self._guide.consume_for_sync_dispatch(guide_turn, key, mute)
        lang = guide_turn.lang
        if poi is None:
            fallback_poi = guide_turn.poi or ""
            label = self._guide.label_for(fallback_poi, lang) if fallback_poi else ""
            return False, "dispatch_invalidated", guide_rejected_reply(fallback_poi, lang, label, "dispatch_disabled")
        label = self._guide.label_for(poi, lang)
        if self._hub_bridge is None:
            return False, "hub_disabled", guide_rejected_reply(poi, lang, label, "hub_disabled")
        stable_turn = bool(session_id.strip() and event_id.strip())
        session_key = opaque_id("d_session", session_id)
        turn_id = event_id if stable_turn else uuid4().hex
        poi_meta = get_poi_catalog_map().get(poi, {})
        ts = datetime.now(CN_TZ).isoformat(timespec="seconds")
        nav_event = build_nav_request_event(
            poi_id=poi,
            poi_name=str(poi_meta.get("name_zh") or poi),
            session_id=session_key,
            event_id=opaque_id("navreq", session_id, turn_id),
            dispatch_requested=True,
            origin_return_confirmed=(poi == "welcome_origin"),
            lang=lang,
            timestamp=ts,
        )
        ack = self._hub_bridge.dispatch_nav_request_sync(nav_event, timeout_sec=timeout_sec)
        if isinstance(ack, dict) and ack.get("dispatched") is True:
            return True, None, guide_turn.reply
        reason = ack.get("reason") if isinstance(ack, dict) else "hub_unreachable"
        return False, str(reason or "hub_unreachable"), guide_rejected_reply(poi, lang, label, reason)

    def dispatch_nav_cancel_sync(
        self,
        *,
        session_id: str,
        event_id: str,
        guide_turn: GuideTurn,
        timeout_sec: float = 2.0,
    ) -> tuple[bool, str | None, str]:
        """Synchronously send nav-cancel to Hub so idle hosts never claim 'guidance cancelled'."""
        lang = guide_turn.lang
        action = guide_turn.nav_control or "stop_hold"
        if self._hub_bridge is None:
            return False, "hub_disabled", nav_cancel_failed_reply(lang)
        stable_turn = bool(session_id.strip() and event_id.strip())
        session_key = opaque_id("d_session", session_id)
        turn_id = event_id if stable_turn else uuid4().hex
        ts = datetime.now(CN_TZ).isoformat(timespec="seconds")
        cancel_event = build_nav_cancel_event(
            action=action,
            session_id=session_key,
            event_id=opaque_id("navcan", session_id, turn_id),
            lang=lang,
            timestamp=ts,
        )
        ack = self._hub_bridge.dispatch_nav_cancel_sync(cancel_event, timeout_sec=timeout_sec)
        if isinstance(ack, dict) and ack.get("cancelled") is True:
            return True, ack.get("reason"), guide_turn.reply
        if isinstance(ack, dict) and ack.get("reason") == "no_active_nav":
            return False, "no_active_nav", nav_cancel_idle_reply(lang)
        reason = ack.get("reason") if isinstance(ack, dict) else "hub_unreachable"
        return False, str(reason or "hub_unreachable"), nav_cancel_failed_reply(lang)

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
        wakeup_to_first_audio_ms: float | None = None,
        trigger_type: str = "asr2llm",
        escalated_to_human: bool = False,
        ota_triggered: bool | None = None,
        reply_succeeded: bool = True,
        guide_turn: GuideTurn | None = None,
        mute: tuple[bool, int] = (False, 0),
        nav_dispatched_sync: bool = False,
    ) -> dict[str, Any]:
        lang = detect_language(normalized_text)
        total_ms = round(max(0.0, float(elapsed_ms)), 1)
        first_audio_ms = measured_first_audio(wakeup_to_first_audio_ms)
        nav_poi_hint = detect_nav_poi(normalized_text)
        demand_category = detect_demand_category(normalized_text)
        resolved = bool(reply_succeeded is True and assistant_text.strip() and route != "timeout")
        stable_turn = bool(session_id.strip() and event_id.strip())
        session_key = opaque_id("d_session", session_id)
        turn_id = event_id if stable_turn else uuid4().hex
        turn_key = opaque_id("d_turn", session_id, turn_id)
        eligible = (
            stable_turn and resolved and not escalated_to_human
            and trigger_type in VALID_TRIGGER_TYPES and trigger_type != "proactive_vision"
            and route in {"business", "rag_llm"} and not mute[0]
        )
        direct, confirmed = False, None
        nav_control_action = None
        if guide_turn is not None:
            cand_control = guide_turn.nav_control
            direct, confirmed = self._guide.finish(
                guide_turn, guide_key(session_id, event_id, user_text, normalized_text, trigger_type),
                eligible, assistant_text, mute, already_dispatched=nav_dispatched_sync,
            )
            if cand_control and eligible and assistant_text.strip() == guide_turn.reply and mute == (False, guide_turn.epoch):
                nav_control_action = cand_control
        else:
            self.clear_guide()
        if confirmed:
            nav_poi_hint, demand_category = confirmed, "大堂带路"
        elif nav_dispatched_sync and guide_turn is not None and guide_turn.poi:
            nav_poi_hint, demand_category = guide_turn.poi, "大堂带路"
        expected_reply = (direct_guide_reply(user_text, normalized_text)
                          if eligible and direct and nav_poi_hint else "")
        dispatch_requested = confirmed is not None or bool(expected_reply and assistant_text.strip() == expected_reply)
        if trigger_type not in VALID_TRIGGER_TYPES:
            trigger_type = "asr2llm"
        if not re.fullmatch(r"[a-z][a-z_]{0,47}", route):
            route = "unknown"
        ota_flag = (
            bool(ota_triggered)
            if ota_triggered is not None
            else any(k in assistant_text for k in ("好评", "5-star", "レビュー", "리뷰"))
        )
        ts = datetime.now(CN_TZ).isoformat(timespec="seconds")

        payload: dict[str, Any] = {
            "event": "dialogue_turn_metrics",
            "session_id": session_key,
            "event_id": turn_key,
            "timestamp": ts,
            "trigger_type": trigger_type,
            "lang": lang,
            "wakeup_to_first_audio_ms": first_audio_ms,
            "total_elapsed_ms": total_ms,
            "route": route,
            "demand_category": demand_category,
            "nav_poi_hint": nav_poi_hint,
            "ota_triggered": ota_flag,
            "resolved": resolved,
            "escalated_to_human": bool(escalated_to_human),
            "reply_chars": len(assistant_text),
        }
        try:
            with self._path.open("a", encoding="utf-8", newline="\n") as f:
                f.write(json.dumps(payload, ensure_ascii=False) + "\n")
        except Exception:  # noqa: BLE001
            logger.exception("metrics_write_failed")

        if self._hub_bridge is not None:
            hub_event = build_dialogue_metrics_event(
                event_id=turn_key,
                session_id=session_key,
                lang=lang,
                route=route,
                demand_category=demand_category,
                resolved=resolved,
                wakeup_to_first_audio_ms=first_audio_ms,
                total_elapsed_ms=total_ms,
                trigger_type=trigger_type,
                nav_poi_hint=nav_poi_hint,
                ota_triggered=ota_flag,
                escalated_to_human=escalated_to_human,
                timestamp=ts,
            )
            self._hub_bridge.push_dialogue_metrics(hub_event)

            if nav_control_action is not None and not nav_dispatched_sync:
                cancel_event = build_nav_cancel_event(
                    action=nav_control_action,
                    session_id=session_key,
                    event_id=opaque_id("navcan", session_id, turn_id),
                    lang=guide_turn.lang if guide_turn is not None else lang,
                    timestamp=ts,
                )
                self._hub_bridge.push_nav_cancel(cancel_event)
            elif nav_poi_hint is not None and not nav_dispatched_sync:
                poi_meta = get_poi_catalog_map().get(nav_poi_hint, {})
                nav_lang = (guide_turn.lang if (confirmed and guide_turn is not None) else lang)
                nav_event = build_nav_request_event(
                    poi_id=nav_poi_hint,
                    poi_name=str(poi_meta.get("name_zh") or nav_poi_hint),
                    session_id=session_key,
                    event_id=opaque_id("navreq", session_id, turn_id),
                    dispatch_requested=dispatch_requested,
                    origin_return_confirmed=(confirmed == "welcome_origin"),
                    lang=nav_lang,
                    timestamp=ts,
                )
                self._hub_bridge.push_nav_request(nav_event)

        return payload
