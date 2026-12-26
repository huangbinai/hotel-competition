"""Single outstanding, destination-specific confirmation (ZH/EN/JA/KO). No SDK, audio or network I/O."""

from __future__ import annotations

from dataclasses import dataclass
import re
from threading import Lock
import time

from controlled_policy import detect_policy_language
from hub_bridge import VALID_TRIGGER_TYPES, opaque_id


WINDOW = 20.0
_DESTINATIONS = frozenset({
    "front_desk", "self_checkin", "luggage", "ballroom", "restroom",
    "elevator", "restaurant",
})
_CONFIRM_EXTRA_ALIASES: dict[str, tuple[str, ...]] = {
    "ballroom": ("宴会厅", "四季厅", "会议室", "ballroom", "meeting room"),
    "welcome_origin": ("迎宾原点", "迎宾位", "原点", "welcome origin", "迎賓原点", "환영 위치"),
    "luggage": ("存包", "放行李", "寄行李", "行李处"),
    "restaurant": ("餐厅", "早餐厅", "西餐厅"),
}

_DECLINED_BY_LANG = {
    "zh": "这次没有申请带路。如需带路，请重新说出目的地。",
    "en": "No guidance request was submitted. Please state your destination again if you still need guidance.",
    "ja": "ご案内は申請されませんでした。ご希望の場合はもう一度目的地をお伝えください。",
    "ko": "안내 요청이 접수되지 않았습니다. 안내가 필요하시면 목적지를 다시 말씀해 주세요.",
}
_CANCEL_WORDS = frozenset({
    "取消", "算了", "不用了", "不要了",
    "cancel", "never mind",
    "キャンセル",
    "취소",
})
_CANCEL_RETURN_REPLY = {
    "zh": "好的，已为您取消带路，我先停稳，随后返回迎宾位。",
    "en": "Okay, guidance is cancelled. I will stop safely and then return to the welcome origin.",
    "ja": "承知いたしました。ご案内を中止し、停止してから迎賓位置へ戻ります。",
    "ko": "알겠습니다. 안내를 취소하고 안전하게 멈춘 뒤 환영 위치로 돌아가겠습니다.",
}
_STOP_HOLD_REPLY = {
    "zh": "好的，我先原地停稳。",
    "en": "Okay, I will stay right here.",
    "ja": "承知いたしました。ここで停止してお待ちします。",
    "ko": "알겠습니다. 이 자리에 멈춰 있겠습니다.",
}
_NAV_CANCEL_IDLE_REPLY = {
    "zh": "好的，我目前在原地待命，有需要随时叫我。",
    "en": "Okay, I am standing by right here. Let me know anytime if you need help.",
    "ja": "承知いたしました。こちらで待機しております。ご用がございましたらいつでもお声がけください。",
    "ko": "알겠습니다. 이곳에서 대기하고 있겠습니다. 필요하시면 언제든 불러 주세요.",
}
_NAV_CANCEL_FAILED_REPLY = {
    "zh": "抱歉，暂时未能确认导航取消状态，如需立即停止请告知现场工作人员。",
    "en": "Sorry, I could not confirm the navigation cancellation right now. Please alert nearby staff if you need an immediate stop.",
    "ja": "申し訳ございません。案内の中止を確認できませんでした。すぐ停止が必要な場合はお近くのスタッフにお知らせください。",
    "ko": "죄송합니다. 안내 취소 상태를 확인하지 못했습니다. 즉시 정지가 필요하시면 근처 직원에게 알려 주세요.",
}


def nav_cancel_idle_reply(lang: str) -> str:
    return _NAV_CANCEL_IDLE_REPLY.get(lang, _NAV_CANCEL_IDLE_REPLY["zh"])


def nav_cancel_failed_reply(lang: str) -> str:
    return _NAV_CANCEL_FAILED_REPLY.get(lang, _NAV_CANCEL_FAILED_REPLY["zh"])

# Safety exclusions: never offer motion for quoted, conditional, negated, multi-stop, or upper-floor escort text.
_QUOTE_RE = re.compile(r'["“”「」]|什么意思|what\s+does\b.{0,40}\bmean', re.IGNORECASE)
_CONDITIONAL_RE = re.compile(r"如果|假如|要是|万一|\bif\b|もし|만약", re.IGNORECASE)
_NEGATION_RE = re.compile(
    r"不想|不要|不用|别带|不带|不能带|没必要|无需|不确认|不去"
    r"|\bdon'?t\b|\bdo\s+not\b|\bnot\s+(?:guide|take|confirm)\b|\bno\b"
    r"|いらない|不要|行かない|案内しないで"
    r"|필요\s*없|안\s*가|원하지\s*않",
    re.IGNORECASE,
)
_MULTI_DEST_RE = re.compile(r"再去|然后去|还是|再上楼|\bor\b", re.IGNORECASE)
_UPPER_FLOOR_ESCORT_RE = re.compile(
    r"带我.{0,6}(?:坐电梯|乘梯|乘电梯)?上\s*(?:[2-9]|1\d|2[0-2]|[二三四五六七八九十]+)\s*[楼层]"
)
_LUGGAGE_INTENT_RE = re.compile(r"寄存.{0,3}行李|存包|放行李|寄行李")
_CHARGING_NON_POI_RE = re.compile(r"汽车充电|新能源|电车充电")

_GUIDE_ACTION_RE = {
    "zh": re.compile(r"带我去|带我到|带我过去|带我走|带路|领我去|领我过去|引路|带我找|带我一趟"),
    "en": re.compile(r"\b(?:guide|take|lead|escort|walk)\s+me\s+to\b|\bshow\s+me\s+the\s+way\s+to\b", re.IGNORECASE),
    "ja": re.compile(r"案内して(?:もらえ|いただけ|くれ|ください)|連れて行(?:って|き)"),
    "ko": re.compile(r"안내해\s*(?:주실|주세요|줘|줄)|데려다\s*(?:주실|주세요|줘|줄)"),
}

# Explicit return-to-origin requests ALWAYS go through 2-turn confirmation.
_ORIGIN_RETURN_RE = {
    "zh": re.compile(r"(?:回|返回|回到|归位到?|退回到?)(?:迎宾原点|迎宾位|原点)"),
    "en": re.compile(r"\b(?:return|go\s+back)\s+to\s+(?:the\s+)?(?:welcome\s+origin|origin)\b", re.IGNORECASE),
    "ja": re.compile(r"(?:迎賓原点|ウェルカム原点|原点)(?:に|へ)戻(?:って|れ)"),
    "ko": re.compile(r"(?:웰컴\s*원점|환영\s*위치|원점)(?:으로|로)\s*돌아가"),
}

# Dual-semantic mid-navigation voice control. Bare "停止"/"stop" is excluded so ScopeRoute.STOP stays intact.
_CANCEL_AND_RETURN_RE = {
    "zh": re.compile(
        r"取消带路|取消导航|取消引导|不用带(?:路)?了|不用带我(?:去|到|走)?了?"
        r"|不带了|不去了|算了[，,、\s]*(?:不用带|不带|不去)"
    ),
    "en": re.compile(
        r"\bcancel\s+(?:guidance|navigation|escort)\b|\bno\s+need\s+to\s+(?:guide|take)\b|\bdon'?t\s+(?:guide|take)\s+me\s+(?:anymore|any\s+more|there)\b",
        re.IGNORECASE,
    ),
    "ja": re.compile(r"案内を?(?:キャンセル|中止|やめて)|もう案内は?いらない|連れて行かなくていい"),
    "ko": re.compile(r"안내\s*(?:취소|그만|중지)|안내해\s*주지\s*않아도|안\s*가도\s*돼"),
}
_STOP_HOLD_RE = {
    "zh": re.compile(r"停一下|别动|先停住|站住|停下(?:来)?别动|先别走|等一下别走"),
    "en": re.compile(r"\b(?:stop\s+moving|don'?t\s+move|stay\s+here|stay\s+still|hold\s+position)\b", re.IGNORECASE),
    "ja": re.compile(r"ちょっと止まって|動かないで|そこに止まって|少し止まって"),
    "ko": re.compile(r"잠깐\s*멈춰|움직이지\s*마|거기\s*서|잠시\s*멈춰"),
}

# Pure affirmative replies allowed ONLY during a valid 20s pending confirmation window.
_ZH_AFFIRM_WORD = (
    r"(?:好的|好呀|好啊|好|嗯嗯|嗯|对的|对|是的|行|可以|没问题|走吧|出发吧|确认|"
    r"麻烦了|麻烦你了|有劳了|请带路|带路吧)"
)
_ZH_POLITE_TAIL = r"(?:[，,、\s]*(?:吧|呀|啊|哦|谢谢|谢谢你|麻烦了|麻烦你了|辛苦了|走吧|出发吧))*"
_ZH_PURE_AFFIRM_RE = re.compile(
    rf"^(?:{_ZH_AFFIRM_WORD}[，,、\s]*)+{_ZH_POLITE_TAIL}$"
)
_EN_PURE_AFFIRM_RE = re.compile(
    r"^(?:(?:yes|yeah|yep|ok|okay|sure|please|go\s+ahead|let'?s\s+go|confirm|confirmed|sounds\s+good)[,.\s]*)+$",
    re.IGNORECASE,
)
_JA_PURE_AFFIRM_RE = re.compile(
    r"^(?:(?:はい|ええ|お願いします|お願い|わかりました|いいですよ|確認|確認します|行きましょう)[、,.\s]*)+$"
)
_KO_PURE_AFFIRM_RE = re.compile(
    r"^(?:(?:네|예|좋아요|알겠습니다|확인|확인합니다|확인해요|가요|부탁해요|부탁합니다)[,.\s]*)+$"
)

_ZH_CONFIRM_PREFIX = r"(?:(?:好的|好呀|好啊|好|嗯|嗯嗯|对|是的|行|可以|没问题|麻烦|麻烦你|请|我)[，,、\s]*)*"
_ZH_AFFIRM_PREFIX = r"(?:(?:好的|好呀|好啊|好|嗯|对|是的|行|可以|没问题)[，,、\s]*)"
_ZH_CONFIRM_SUFFIX = r"(?:[，,、\s]*(?:吧|呀|啊|哦|谢谢|谢谢你|麻烦了|辛苦了))*"
_ZH_CONFIRM_ATTEMPT_RE = re.compile(rf"^{_ZH_CONFIRM_PREFIX}确认[，,、\s]*(?:去|前往|到|返回|回)")
_ZH_AFFIRM_GO_ATTEMPT_RE = re.compile(rf"^{_ZH_AFFIRM_PREFIX}(?:带我)?(?:去|前往|到|返回|回)")
_EN_CONFIRM_ATTEMPT_RE = re.compile(
    r"^(?:(?:yes|yeah|yep|ok|okay|sure|please)[,\s]+)*confirm\s+(?:going|returning)\s+to\s+",
    re.IGNORECASE,
)
_JA_CONFIRM_ATTEMPT_RE = re.compile(r"へ案内を確認|戻ることを確認")
_KO_CONFIRM_ATTEMPT_RE = re.compile(r"안내 확인|복귀 확인")


def _strip_declarative_end(text: str) -> str:
    return text.strip().rstrip("。！.!")


def _localized_label(row: dict, lang: str) -> str:
    if lang == "zh":
        return str(row.get("guide_name_zh") or row.get("name_zh") or "").strip()
    if lang == "en":
        return str(row.get("guide_name_en") or row.get("name_en") or "").strip()
    script = r"[\u3040-\u30ff]" if lang == "ja" else r"[\uac00-\ud7af]"
    return next((str(s).strip() for s in row.get("voice_triggers", []) if re.search(script, str(s))), "")


def _offer_reply(poi: str, lang: str, name: str) -> str:
    if poi == "welcome_origin":
        if lang == "en":
            return 'Would you like me to return to the welcome origin? Please say "yes" or "confirm returning to the welcome origin".'
        if lang == "ja":
            return "迎賓原点へ戻りますか？よろしければ「はい」とお伝えください。"
        if lang == "ko":
            return "환영 위치로 돌아갈까요? 원하시면 \"네\"라고 말씀해 주세요."
        return "需要我返回迎宾原点吗？如需返回，请说“好的”或“确认返回迎宾原点”。"
    if lang == "en":
        limit = "I can only guide you to the first-floor elevator lobby. " if poi == "elevator" else ""
        return f'{limit}Would you like me to guide you to the {name}? Please say "yes" or "confirm going to {name}".'
    if lang == "ja":
        limit = "1階ロビーのエレベーター前までのご案内となります。" if poi == "elevator" else ""
        return f"{limit}{name}までご案内しましょうか？よろしければ「はい」または「{name}へ案内を確認」とお伝えください。"
    if lang == "ko":
        limit = "1층 로비 엘리베이터 앞까지만 안내해 드릴 수 있습니다. " if poi == "elevator" else ""
        return f'{limit}{name}(으)로 안내해 드릴까요? 원하시면 "네" 또는 "{name} 안내 확인"이라고 말씀해 주세요.'
    limit = "只能带您到大堂电梯口。" if poi == "elevator" else ""
    return f"{limit}需要我带您去{name}吗？如需带路，请说“好的”或“确认去{name}”。"


def _confirmed_reply(poi: str, lang: str, name: str) -> str:
    return direct_guide_accepted_reply(poi, lang, name)


def direct_guide_accepted_reply(poi: str, lang: str, name: str) -> str:
    """Natural 4-language departure speech emitted only after Hub accepts the nav command."""
    if poi == "welcome_origin":
        if lang == "en":
            return "Okay, returning to the welcome origin now."
        if lang == "ja":
            return "承知いたしました。迎賓原点へ戻ります。"
        if lang == "ko":
            return "알겠습니다. 환영 위치로 돌아가겠습니다."
        return "好的，我先返回迎宾原点。"
    if poi == "restaurant":
        if lang == "en":
            return "The restaurant is upstairs—let me guide you to the first-floor elevator lobby. Please follow me."
        if lang == "ja":
            return "レストランは上の階にございます。まず1階のエレベーター前までご案内いたします。どうぞお越しください。"
        if lang == "ko":
            return "레스토랑은 위층에 있어 먼저 1층 엘리베이터 앞까지 안내해 드리겠습니다. 따라오세요."
        return "餐厅在楼上，我先带您到一楼电梯口，请随我来。"
    if poi == "luggage":
        if lang == "en":
            return "Luggage storage is handled at the front desk. Please follow me to the front desk."
        if lang == "ja":
            return "お荷物のお預かりはフロントで承ります。フロントまでご案内いたします。"
        if lang == "ko":
            return "수하물 보관은 프런트에서 도와드립니다. 프런트로 안내해 드리겠습니다."
        return "行李寄存可在前台办理，请随我前往前台。"
    if lang == "en":
        return f"Sure, please follow me to the {name}."
    if lang == "ja":
        return f"承知いたしました。{name}までご案内いたします。どうぞお越しください。"
    if lang == "ko":
        return f"네, {name}(으)로 안내해 드리겠습니다. 따라오세요."
    return f"好的，请随我前往{name}。"


def guide_rejected_reply(poi: str, lang: str, name: str, reason: str | None) -> str:
    """Truthful 4-language fallback speech when Hub/A rejects or times out on a nav request."""
    code = str(reason or "").strip()
    if code in {"robot_busy", "BUSY", "preempted"}:
        if lang == "en":
            return "Sorry, I am currently busy with another task and cannot guide you right now. Please try again shortly."
        if lang == "ja":
            return "申し訳ございません。ただいま別の作業中のためご案内できません。少し経ってからもう一度お声がけください。"
        if lang == "ko":
            return "죄송합니다. 현재 다른 작업을 수행 중이라 안내가 어렵습니다. 잠시 후 다시 요청해 주세요."
        return "抱歉，当前我正在执行其他任务，暂时无法带路，请稍后再试。"
    if code in {"robot_offline", "hub_disabled", "hub_unreachable", "hub_timeout", "dispatch_disabled", "stale_request"}:
        if poi == "welcome_origin":
            if lang == "en":
                return "Sorry, the navigation system is temporarily unavailable, so I cannot return automatically right now."
            if lang == "ja":
                return "申し訳ございません。現在ナビゲーションに接続できないため、自動で戻ることができません。"
            if lang == "ko":
                return "죄송합니다. 내비게이션 시스템에 일시적으로 연결되지 않아 자동으로 복귀할 수 없습니다."
            return "抱歉，导航系统暂时未连接，我暂时无法自动返航。"
        if lang == "en":
            return f"Sorry, the navigation system is temporarily unavailable. The {name} is in the 1F lobby—please ask the front desk if you need assistance."
        if lang == "ja":
            return f"申し訳ございません。ただいまナビゲーションに応答がありません。{name}は1階ロビーにございます。ご用がございましたらフロントまでお尋ねください。"
        if lang == "ko":
            return f"죄송합니다. 현재 내비게이션 응답이 없어 안내가 어렵습니다. {name}은(는) 1층 로비에 있으며 도움이 필요하시면 프런트에 문의해 주세요."
        return f"抱歉，导航系统暂时未响应，暂时无法带路。{name}在一楼大堂，如需帮助请咨询前台。"
    if lang == "en":
        return "Sorry, I am not ready to move right now and cannot guide you. Please ask our front desk staff for assistance."
    if lang == "ja":
        return "申し訳ございません。ただいま移動できる状態ではないためご案内できません。1階フロントスタッフにお声がけください。"
    if lang == "ko":
        return "죄송합니다. 현재 이동할 수 있는 상태가 아니라 안내가 어렵습니다. 1층 프런트 직원에게 문의해 주세요."
    return "抱歉，当前机器人暂不满足移动条件，暂时无法带路，请联系一楼前台工作人员协助。"


def _has_confirmation_blocker(text: str) -> bool:
    return bool(
        _QUOTE_RE.search(text)
        or _CONDITIONAL_RE.search(text)
        or _NEGATION_RE.search(text)
        or _MULTI_DEST_RE.search(text)
        or re.search(r"[?？]|(?:吗|呢)\s*$", text.strip())
    )


def _is_pure_affirmation(text: str, lang: str) -> bool:
    cleaned = _strip_declarative_end(text)
    if not cleaned or _has_confirmation_blocker(cleaned):
        return False
    if lang == "en":
        return bool(_EN_PURE_AFFIRM_RE.fullmatch(cleaned))
    if lang == "ja":
        return bool(_JA_PURE_AFFIRM_RE.fullmatch(cleaned))
    if lang == "ko":
        return bool(_KO_PURE_AFFIRM_RE.fullmatch(cleaned))
    return bool(_ZH_PURE_AFFIRM_RE.fullmatch(cleaned))


def _is_confirmation_attempt(text: str, *, has_pending: bool = False) -> bool:
    stripped = text.strip()
    if (
        stripped.startswith("确认去")
        or stripped.startswith("确认返回")
        or stripped.lower().startswith("confirm going to ")
        or stripped.lower().startswith("confirm returning to ")
        or "へ案内を確認" in stripped
        or "戻ることを確認" in stripped
        or "안내 확인" in stripped
        or _ZH_CONFIRM_ATTEMPT_RE.search(stripped)
        or _EN_CONFIRM_ATTEMPT_RE.search(stripped)
    ):
        return True
    if has_pending and _ZH_AFFIRM_GO_ATTEMPT_RE.search(stripped):
        return True
    return False


def _confirm_aliases_for_poi(poi: str, row: dict) -> tuple[str, ...]:
    keys: list[str] = []
    for field in ("name_zh", "guide_name_zh", "name_en", "guide_name_en"):
        if row.get(field):
            keys.append(str(row[field]))
    keys.extend(str(k) for k in row.get("guide_targets", []))
    keys.extend(str(k) for k in row.get("voice_triggers", []))
    keys.extend(_CONFIRM_EXTRA_ALIASES.get(poi, ()))
    return tuple(dict.fromkeys(k.strip().lower() for k in keys if k and k.strip()))


def _matches_pending_confirmation(text: str, lang: str, poi: str, catalog: dict[str, dict]) -> bool:
    cleaned = _strip_declarative_end(text)
    if not cleaned or _has_confirmation_blocker(cleaned):
        return False
    # Pure affirmation (only accepted when a live pending offer exists).
    if _is_pure_affirmation(cleaned, lang):
        return True
    lowered = cleaned.lower()
    if poi not in catalog:
        return False
    target_aliases = _confirm_aliases_for_poi(poi, catalog[poi])
    # Reject immediately if text mentions a different POI without being part of target aliases.
    for other_poi, other_row in catalog.items():
        if other_poi == poi:
            continue
        for alias in _confirm_aliases_for_poi(other_poi, other_row):
            if alias in lowered and not any(alias in t for t in target_aliases):
                return False
    matched_alias = next((alias for alias in sorted(target_aliases, key=len, reverse=True) if alias in lowered), None)
    if matched_alias is None:
        return False
    escaped = re.escape(matched_alias)
    if lang == "en":
        return bool(re.fullmatch(
            rf"(?:(?:yes|yeah|yep|ok|okay|sure|please)[,\s]+)*(?:confirm\s+(?:going|returning)\s+to|go\s+to|guide\s+me\s+to|return\s+to)\s+(?:the\s+)?{escaped}(?:[,\s]+(?:please|thanks|thank\s+you))*",
            lowered,
            re.IGNORECASE,
        ))
    if lang == "ja":
        return bool(re.fullmatch(
            rf"(?:(?:はい|ええ|お願いします|わかりました)[、,\s]*)*{escaped}(?:へ|に)?(?:案内を確認|案内して|戻ることを確認|戻って)(?:します|お願いします|ください)?",
            lowered,
        ))
    if lang == "ko":
        return bool(re.fullmatch(
            rf"(?:(?:네|예|좋아요|알겠습니다)[,\s]*)*{escaped}\s*(?:으로|로)?\s*(?:안내 확인|안내해\s*줘|안내해\s*주세요|복귀 확인|돌아가)(?:합니다|해요|해\s*주세요|부탁합니다)?",
            lowered,
        ))
    return bool(re.fullmatch(
        rf"(?:{_ZH_CONFIRM_PREFIX}确认[，,、\s]*|{_ZH_AFFIRM_PREFIX})(?:带我)?(?:去|前往|到|返回|回){escaped}{_ZH_CONFIRM_SUFFIX}",
        lowered,
    ))


def _poi_aliases_for_match(poi: str, row: dict) -> tuple[str, ...]:
    keys = list(row.get("guide_targets", []))
    if poi not in _DESTINATIONS:
        keys.extend(row.get("voice_triggers", []))
    else:
        for field in ("name_zh", "guide_name_zh"):
            if row.get(field):
                keys.append(row[field])
    return tuple(dict.fromkeys(str(k).strip().lower() for k in keys if str(k).strip()))


def extract_nav_control(text: str, lang: str) -> str | None:
    """Detect explicit mid-navigation voice control: cancel_and_return or stop_hold.

    Bare '停止'/'stop' intentionally returns None so ScopeRoute.STOP keeps working.
    """
    cleaned = (text or "").strip()
    if not cleaned or _QUOTE_RE.search(cleaned) or _CONDITIONAL_RE.search(cleaned):
        return None
    if re.search(r"[?？]|(?:吗|呢)\s*$", cleaned):
        return None
    cancel_re = _CANCEL_AND_RETURN_RE.get(lang) or _CANCEL_AND_RETURN_RE["zh"]
    if cancel_re.search(cleaned):
        return "cancel_and_return"
    hold_re = _STOP_HOLD_RE.get(lang) or _STOP_HOLD_RE["zh"]
    if hold_re.search(cleaned):
        return "stop_hold"
    return None


def extract_guide_request(
    text: str,
    lang: str,
    catalog: dict[str, dict],
    info_only_aliases: tuple[str, ...] = (),
) -> str | None:
    """Return a unique guidable 1F POI (or welcome_origin for 2-turn return) in ZH/EN/JA/KO."""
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
    if _ORIGIN_RETURN_RE[lang].search(text) and "welcome_origin" in catalog:
        return "welcome_origin"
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
    nav_control: str | None = None
    dispatch_ready: bool = False


def turn_key(session_id, event_id, user_text, normalized_text, trigger_type):
    return opaque_id("guide", session_id, event_id, user_text, normalized_text, trigger_type)


class GuideConfirmation:
    def __init__(self, catalog):
        self._catalog = dict(catalog)
        self._names = {
            pid: str(row.get("guide_name_zh") or row["name_zh"])
            for pid, row in catalog.items()
            if pid == "welcome_origin" or (pid in _DESTINATIONS and row.get("name_zh") in row.get("guide_targets", []))
        }
        self._labels = {
            pid: {lang: _localized_label(row, lang) or self._names[pid] for lang in ("zh", "en", "ja", "ko")}
            for pid, row in catalog.items()
            if pid in self._names
        }
        self._lock = Lock()
        self._current = self._pending = None
        self._seen = {}

    def label_for(self, poi: str, lang: str) -> str:
        labels = self._labels.get(poi)
        if not labels:
            return poi
        return labels.get(lang) or self._names.get(poi, poi)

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
            text = normalized_text.strip() or user_text.strip()
            lang = detect_policy_language(text)
            turn = GuideTurn(key, session, epoch, direct_allowed=bool(eligible and not pending), lang=lang)
            if eligible and text:
                nav_control = extract_nav_control(text, lang)
                if nav_control is not None:
                    reply = (_CANCEL_RETURN_REPLY if nav_control == "cancel_and_return" else _STOP_HOLD_REPLY)[lang]
                    turn = GuideTurn(key, session, epoch, reply, lang=lang, nav_control=nav_control)
                elif location_reply:
                    turn = GuideTurn(key, session, epoch, location_reply, lang=lang)
                elif pending and _matches_pending_confirmation(text, pending[0].lang, pending[0].poi, self._catalog):
                    earlier, deadline = pending
                    name = self._labels[earlier.poi].get(earlier.lang) or self._names[earlier.poi]
                    if earlier.session == session and earlier.epoch == epoch and now <= deadline:
                        turn = GuideTurn(
                            key, session, epoch,
                            _confirmed_reply(earlier.poi, earlier.lang, name),
                            earlier.poi, deadline, lang=earlier.lang, dispatch_ready=True,
                        )
                    else:
                        declined = _DECLINED_BY_LANG.get(lang, _DECLINED_BY_LANG["zh"])
                        turn = GuideTurn(key, session, epoch, declined, lang=lang)
                elif _is_confirmation_attempt(text, has_pending=bool(pending)):
                    declined = _DECLINED_BY_LANG.get(lang, _DECLINED_BY_LANG["zh"])
                    turn = GuideTurn(key, session, epoch, declined, lang=lang)
                elif pending and _strip_declarative_end(text).lower() in _CANCEL_WORDS:
                    declined = _DECLINED_BY_LANG.get(lang, _DECLINED_BY_LANG["zh"])
                    turn = GuideTurn(key, session, epoch, declined, lang=lang)
                else:
                    candidate = extract_guide_request(text, lang, self._catalog, info_only_aliases)
                    if candidate == "welcome_origin" and (hint is None or hint == candidate):
                        name = self._labels[candidate][lang]
                        turn = GuideTurn(
                            key, session, epoch,
                            _offer_reply(candidate, lang, name),
                            candidate, lang=lang,
                        )
                    elif candidate in _DESTINATIONS and (hint is None or hint == candidate):
                        name = self._labels[candidate][lang]
                        turn = GuideTurn(
                            key, session, epoch,
                            direct_guide_accepted_reply(candidate, lang, name),
                            candidate, now + WINDOW, direct_allowed=True,
                            lang=lang, dispatch_ready=True,
                        )
                    elif is_direct_command:
                        turn = GuideTurn(key, session, epoch, direct_allowed=bool(not pending), lang=lang)
            self._current = turn
            return turn

    def finish(self, turn, key, success, reply, mute, *, already_dispatched: bool = False):
        """Consume the turn once. A later input or mute transition invalidates slow replies."""
        with self._lock:
            if self._current is not turn:
                return False, None
            self._current = None
            if not success or turn.key != key or mute != (False, turn.epoch):
                return False, None
            if turn.nav_control is not None or already_dispatched:
                return False, None
            if not turn.poi or (not turn.dispatch_ready and reply != turn.reply):
                return turn.direct_allowed, None
            now = time.monotonic()
            if turn.deadline is None:
                self._pending = (turn, now + WINDOW)
            elif turn.dispatch_ready:
                if reply == turn.reply and now <= turn.deadline:
                    return False, turn.poi
                return False, None
            elif now <= turn.deadline:
                return False, turn.poi
            return False, None

    def consume_for_sync_dispatch(self, turn, key, mute) -> str | None:
        """Consume a dispatch_ready turn before calling Hub synchronously."""
        with self._lock:
            if self._current is not turn:
                return None
            self._current = None
            if (
                not turn.dispatch_ready or not turn.poi or turn.key != key
                or mute != (False, turn.epoch)
            ):
                return None
            if turn.deadline is not None and time.monotonic() > turn.deadline:
                return None
            return turn.poi
