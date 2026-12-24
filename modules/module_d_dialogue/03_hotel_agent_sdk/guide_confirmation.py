"""Single outstanding, destination-specific confirmation (ZH/EN/JA/KO). No SDK, audio or network I/O."""

from __future__ import annotations

from dataclasses import dataclass
import re
from threading import Lock
import time

from controlled_policy import detect_policy_language
from hub_bridge import VALID_TRIGGER_TYPES, opaque_id


WINDOW = 20.0
_DESTINATIONS = frozenset({"front_desk", "self_checkin", "luggage", "ballroom", "restroom", "elevator", "lobby_bar"})

_DECLINED_BY_LANG = {
    "zh": "这次没有申请带路。如需带路，请重新说出目的地。",
    "en": "No guidance request was submitted. Please state your destination again if you still need guidance.",
    "ja": "ご案内は申請されませんでした。ご希望の場合はもう一度目的地をお伝えください。",
    "ko": "안내 요청이 접수되지 않았습니다. 안내가 필요하시면 목적지를 다시 말씀해 주세요.",
}
_GENERIC_WORDS = frozenset({
    "好", "好的", "是", "确认", "取消", "算了", "走吧",
    "yes", "ok", "okay", "confirm", "cancel",
    "はい", "キャンセル",
    "네", "확인", "취소",
})

# Safety exclusions: never offer motion for quoted, conditional, negated, multi-stop, or upper-floor escort text.
_QUOTE_RE = re.compile(r'["“”「」]|什么意思|what\s+does\b.{0,40}\bmean', re.IGNORECASE)
_CONDITIONAL_RE = re.compile(r"如果|假如|要是|万一|\bif\b|もし|만약", re.IGNORECASE)
_NEGATION_RE = re.compile(
    r"不想|不要|不用|别带|不带|不能带|没必要|无需"
    r"|\bdon'?t\b|\bdo\s+not\b|\bnot\s+(?:guide|take)\b"
    r"|いらない|不要"
    r"|필요\s*없|안\s*가",
    re.IGNORECASE,
)
_MULTI_DEST_RE = re.compile(r"再去|然后去|还是|\bor\b", re.IGNORECASE)
_UPPER_FLOOR_ESCORT_RE = re.compile(
    r"带我.{0,6}(?:坐电梯|乘梯|乘电梯)?上\s*(?:[2-9]|1\d|2[0-2]|[二三四五六七八九十]+)\s*[楼层]"
)
_LUGGAGE_INTENT_RE = re.compile(r"寄存.{0,3}行李|存包|放行李|寄行李")
_CHARGING_NON_POI_RE = re.compile(r"汽车充电|新能源|电车充电")

_GUIDE_ACTION_RE = {
    "zh": re.compile(r"带我去|带我到|带我过去|带我走|带路|领我去|领我过去|引路"),
    "en": re.compile(r"\b(?:guide|take|lead|escort|walk)\s+me\s+to\b|\bshow\s+me\s+the\s+way\s+to\b", re.IGNORECASE),
    "ja": re.compile(r"案内して(?:もらえ|いただけ|くれ|ください)|連れて行(?:って|き)"),
    "ko": re.compile(r"안내해\s*(?:주실|주세요|줘|줄)|데려다\s*(?:주실|주세요|줘|줄)"),
}


def _strip_declarative_end(text: str) -> str:
    return text.strip().rstrip("。！.!")


def _localized_label(row: dict, lang: str) -> str:
    if lang == "zh":
        return str(row.get("name_zh") or "").strip()
    if lang == "en":
        return str(row.get("guide_name_en") or row.get("name_en") or "").strip()
    script = r"[\u3040-\u30ff]" if lang == "ja" else r"[\uac00-\ud7af]"
    return next((str(s).strip() for s in row.get("voice_triggers", []) if re.search(script, str(s))), "")


def _offer_reply(poi: str, lang: str, name: str) -> str:
    if lang == "en":
        limit = "I can only guide you to the first-floor elevator lobby. " if poi == "elevator" else ""
        return f'{limit}If you would like me to guide you, please say "confirm going to {name}".'
    if lang == "ja":
        limit = "1階ロビーのエレベーター前までのご案内となります。" if poi == "elevator" else ""
        return f"{limit}ご案内をご希望の場合は、「{name}へ案内を確認」とお伝えください。"
    if lang == "ko":
        limit = "1층 로비 엘리베이터 앞까지만 안내해 드릴 수 있습니다. " if poi == "elevator" else ""
        return f'{limit}안내를 원하시면 "{name} 안내 확인"이라고 말씀해 주세요.'
    limit = "只能带您到大堂电梯口。" if poi == "elevator" else ""
    return f"{limit}如需带路，请说“确认去{name}”。"


def _confirmed_reply(lang: str, name: str) -> str:
    if lang == "en":
        return f"I will request guidance to the {name}. Please wait for confirmation."
    if lang == "ja":
        return f"{name}までのご案内を申請します。確認をお待ちください。"
    if lang == "ko":
        return f"{name} 안내를 요청하겠습니다. 확인을 기다려 주세요."
    return f"我会尝试申请带您去{name}，请等候确认。"


_ZH_CONFIRM_PREFIX = r"(?:(?:好的|好|嗯|对|是的|行|可以|麻烦|麻烦你|请|我)[，,、\s]*)*"
_ZH_AFFIRM_PREFIX = r"(?:(?:好的|好|嗯|对|是的|行|可以)[，,、\s]+)"
_ZH_CONFIRM_SUFFIX = r"(?:[，,、\s]*(?:吧|呀|啊|哦|谢谢|谢谢你|麻烦了|辛苦了))*"
_ZH_CONFIRM_ATTEMPT_RE = re.compile(
    rf"^{_ZH_CONFIRM_PREFIX}确认[，,、\s]*(?:去|前往|到)"
)
_ZH_AFFIRM_GO_ATTEMPT_RE = re.compile(rf"^{_ZH_AFFIRM_PREFIX}(?:去|前往|到)")
_EN_CONFIRM_ATTEMPT_RE = re.compile(
    r"^(?:(?:yes|yeah|ok|okay|sure|please)[,\s]+)*confirm\s+going\s+to\s+",
    re.IGNORECASE,
)
_JA_CONFIRM_ATTEMPT_RE = re.compile(r"へ案内を確認")
_KO_CONFIRM_ATTEMPT_RE = re.compile(r"안내 확인")


def _has_confirmation_blocker(text: str) -> bool:
    return bool(
        _QUOTE_RE.search(text)
        or _CONDITIONAL_RE.search(text)
        or _NEGATION_RE.search(text)
        or _MULTI_DEST_RE.search(text)
        or re.search(r"[?？]|(?:吗|呢)\s*$", text.strip())
    )


def _is_confirmation_attempt(text: str, *, has_pending: bool = False) -> bool:
    stripped = text.strip()
    if (
        stripped.startswith("确认去")
        or stripped.lower().startswith("confirm going to ")
        or "へ案内を確認" in stripped
        or "안내 확인" in stripped
        or _ZH_CONFIRM_ATTEMPT_RE.search(stripped)
        or _EN_CONFIRM_ATTEMPT_RE.search(stripped)
    ):
        return True
    if has_pending and _ZH_AFFIRM_GO_ATTEMPT_RE.search(stripped):
        return True
    return False


def _matches_exact_confirmation(text: str, lang: str, name: str) -> bool:
    # Only strip declarative punctuation; trailing question marks or blockers must NOT confirm motion.
    cleaned = _strip_declarative_end(text)
    if _has_confirmation_blocker(cleaned):
        return False
    escaped = re.escape(name)
    if lang == "en":
        return bool(re.fullmatch(
            rf"(?:(?:yes|yeah|ok|okay|sure|please)[,\s]+)*confirm\s+going\s+to\s+(?:the\s+)?{escaped}(?:[,\s]+(?:please|thanks|thank\s+you))*",
            cleaned,
            re.IGNORECASE,
        ))
    if lang == "ja":
        return bool(re.fullmatch(
            rf"(?:(?:はい|ええ|お願いします)[、,\s]*)*{escaped}へ案内を確認(?:します|お願いします|ください)?",
            cleaned,
        ))
    if lang == "ko":
        return bool(re.fullmatch(
            rf"(?:(?:네|예|좋아요)[,\s]*)*{escaped}\s*안내 확인(?:합니다|해요|해\s*주세요|부탁합니다)?",
            cleaned,
        ))
    return bool(re.fullmatch(
        rf"(?:{_ZH_CONFIRM_PREFIX}确认[，,、\s]*|{_ZH_AFFIRM_PREFIX})(?:去|前往|到){escaped}{_ZH_CONFIRM_SUFFIX}",
        cleaned,
    ))


def _poi_aliases_for_match(poi: str, row: dict) -> tuple[str, ...]:
    keys = list(row.get("guide_targets", []))
    if poi not in _DESTINATIONS:
        keys.extend(row.get("voice_triggers", []))
    elif row.get("name_zh"):
        keys.append(row["name_zh"])
    return tuple(dict.fromkeys(str(k).strip().lower() for k in keys if str(k).strip()))


def extract_guide_request(
    text: str,
    lang: str,
    catalog: dict[str, dict],
    info_only_aliases: tuple[str, ...] = (),
) -> str | None:
    """Return a unique guidable 1F POI for a safe, unambiguous guide request in ZH/EN/JA/KO."""
    if not text or lang not in _GUIDE_ACTION_RE:
        return None
    if (
        _QUOTE_RE.search(text)
        or _CONDITIONAL_RE.search(text)
        or _NEGATION_RE.search(text)
        or _MULTI_DEST_RE.search(text)
        or _UPPER_FLOOR_ESCORT_RE.search(text)
        or _CHARGING_NON_POI_RE.search(text)
    ):
        return None
    lowered = text.lower()
    if any(alias and alias.lower() in lowered for alias in info_only_aliases):
        return None
    if not _GUIDE_ACTION_RE[lang].search(text):
        return None

    matched: set[str] = set()
    for pid, row in catalog.items():
        if any(alias in lowered for alias in _poi_aliases_for_match(pid, row)):
            matched.add(pid)
    if _LUGGAGE_INTENT_RE.search(text) and "luggage" in catalog:
        matched.add("luggage")

    if len(matched) != 1:
        return None
    (poi,) = matched
    if poi not in _DESTINATIONS:
        return None
    row = catalog[poi]
    if row.get("name_zh") not in row.get("guide_targets", []):
        return None
    if not _localized_label(row, lang):
        return None
    return poi


@dataclass(frozen=True)
class GuideTurn:
    key: str
    session: str
    epoch: int
    reply: str = ""
    poi: str | None = None
    deadline: float | None = None
    direct_allowed: bool = False
    lang: str = "zh"


def turn_key(session_id, event_id, user_text, normalized_text, trigger_type):
    return opaque_id("guide", session_id, event_id, user_text, normalized_text, trigger_type)


class GuideConfirmation:
    def __init__(self, catalog):
        self._catalog = dict(catalog)
        self._names = {
            pid: row["name_zh"]
            for pid, row in catalog.items()
            if pid in _DESTINATIONS and row.get("name_zh") in row.get("guide_targets", [])
        }
        self._labels = {
            pid: {lang: _localized_label(row, lang) for lang in ("zh", "en", "ja", "ko")}
            for pid, row in catalog.items()
            if pid in self._names
        }
        self._lock = Lock()
        self._current = self._pending = None
        self._seen = {}

    def clear(self):
        with self._lock:
            self._current = self._pending = None

    def begin(
        self,
        session_id,
        event_id,
        user_text,
        normalized_text,
        trigger_type,
        hint,
        mute,
        location_reply="",
        *,
        is_direct_command: bool = False,
        info_only_aliases: tuple[str, ...] = (),
    ):
        with self._lock:
            now = time.monotonic()
            pending, self._pending = self._pending, None
            muted, epoch = mute
            key = turn_key(session_id, event_id, user_text, normalized_text, trigger_type)
            session = opaque_id("d_session", session_id)
            event = opaque_id("d_turn", session_id, event_id)
            self._seen = {k: v for k, v in self._seen.items() if v >= now}
            eligible = (
                session_id.strip() and event_id.strip() and not muted
                and trigger_type in VALID_TRIGGER_TYPES and trigger_type != "proactive_vision"
                and event not in self._seen and len(self._seen) < 2048
            )
            if len(self._seen) < 2048:
                self._seen.setdefault(event, now + 2 * WINDOW)
            raw, text = user_text.strip(), normalized_text.strip()
            lang = detect_policy_language(text)
            turn = GuideTurn(key, session, epoch, direct_allowed=bool(eligible and not pending), lang=lang)
            if eligible and raw == text:
                if location_reply:
                    turn = GuideTurn(key, session, epoch, location_reply, lang=lang)
                elif _is_confirmation_attempt(text, has_pending=bool(pending)):
                    declined = _DECLINED_BY_LANG.get(lang, _DECLINED_BY_LANG["zh"])
                    turn = GuideTurn(key, session, epoch, declined, lang=lang)
                    if pending:
                        earlier, deadline = pending
                        name = self._labels[earlier.poi].get(earlier.lang) or self._names[earlier.poi]
                        if (
                            earlier.session == session
                            and earlier.epoch == epoch
                            and now <= deadline
                            and _matches_exact_confirmation(text, earlier.lang, name)
                        ):
                            turn = GuideTurn(
                                key, session, epoch,
                                _confirmed_reply(earlier.lang, name),
                                earlier.poi, deadline, lang=earlier.lang,
                            )
                elif not is_direct_command:
                    candidate = extract_guide_request(text, lang, self._catalog, info_only_aliases)
                    if candidate is not None and (hint is None or hint == candidate):
                        name = self._labels[candidate][lang]
                        turn = GuideTurn(
                            key, session, epoch,
                            _offer_reply(candidate, lang, name),
                            candidate, lang=lang,
                        )
                    elif pending and _strip_declarative_end(text).lower() in _GENERIC_WORDS:
                        declined = _DECLINED_BY_LANG.get(lang, _DECLINED_BY_LANG["zh"])
                        turn = GuideTurn(key, session, epoch, declined, lang=lang)
                elif pending and _strip_declarative_end(text).lower() in _GENERIC_WORDS:
                    declined = _DECLINED_BY_LANG.get(lang, _DECLINED_BY_LANG["zh"])
                    turn = GuideTurn(key, session, epoch, declined, lang=lang)
            self._current = turn
            return turn

    def finish(self, turn, key, success, reply, mute):
        """Consume the turn once. A later input or mute transition invalidates slow replies."""
        with self._lock:
            if self._current is not turn:
                return False, None
            self._current = None
            if not success or turn.key != key or mute != (False, turn.epoch):
                return False, None
            if not turn.poi or reply != turn.reply:
                return turn.direct_allowed, None
            now = time.monotonic()
            if turn.deadline is None:
                self._pending = (turn, now + WINDOW)
            elif now <= turn.deadline:
                return False, turn.poi
            return False, None
