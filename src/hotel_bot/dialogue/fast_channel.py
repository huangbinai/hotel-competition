"""Source-backed FAQ answers, local emergency guidance and narrowly scoped lobby commands."""

from __future__ import annotations

from dataclasses import dataclass, replace
import json
from pathlib import Path
import re
import threading
import time
from typing import Any

import yaml

from ..knowledge import HotelKnowledge, question_key, spoken_floor
from ..robot.service import GESTURE_RESOURCES, arrival_prompt_text, dining_route_poi, localized_poi_name
from .asr_corrector import compile_patterns, is_spurious_asr_fragment, resolve_phonetic_poi_alias
from .dining import DiningGuide
from .models import FastMatchResult, ToolCall, detect_language
from .routing import (
    clarify, complex_request, emergency, floors_in, navigation_question, protected_answer,
    simple_venue_lookup, venue_category,
)


_FILE_CACHE_LOCK = threading.Lock()
_FILE_CACHE: dict[tuple[Any, ...], "FastChannel"] = {}

_MEETING_POI_ROWS = {"ballroom": 64, "niandai": 65, "hecheng": 66}
_NAMED_VENUE_POIS = frozenset(_MEETING_POI_ROWS) | {"restaurant"}
_MEETING_REQUEST = re.compile(
    r"(?:现在|请你?|麻烦你?|帮我|能不能|可不可以|可以|能){0,3}"
    r"(?:(?:带|领|送|陪)我们?(?:去|到|前往|找)|(?:导航|带路)(?:去|到|至)|(?:我想|我要|想|要)?(?:去|到|前往))"
    r"(?:一下)?(?:(?:一|1)(?:楼|层|f)的?)?(?P<name>.+?)(?:吧|好吗|可以吗|行吗|吗)?"
)
_MULTI_QUESTION_RE = re.compile(r"[?？].*[?？]")
_MULTI_CLAUSE_PUNCT_RE = re.compile(r"[，,；;？?]")
_CJK_ALL_RE = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9'-]*")
_STRIP_EDGE_PUNCT_RE = re.compile(r"^[\s.。!！?？,，、;；:：…·\-—~～()（）\[\]【】\"'“”‘’]+|[\s.。!！?？,，、;；:：…·\-—~～()（）\[\]【】\"'“”‘’]+$")

_ISOLATED_FILLER_RE = re.compile(
    r"^(?:"
    r"好的?|行(?:的|吧)?|是的?|对(?:的)?|嗯+|哦+|啊+|谢谢(?:你|您)?|多谢|感谢|再见|拜拜|没关系|没事(?:了)?|"
    r"可以|知道了|不用了|不要了|算了|好的谢谢|"
    r"ok|okay|yes|yeah|yep|no|nope|thanks|thank\s+you|bye|goodbye|alright|sure|"
    r"はい|いいえ|ありがとう(?:ございます)?|さようなら|わかりました|"
    r"네|아니요|감사합니다|고마워요|고맙습니다|알겠습니다"
    r")$",
    re.IGNORECASE,
)

_GREETING_CALLOUT_RE = re.compile(
    r"(?:你好|您好|机器人|小智|服务员|打扰一下|请问|麻烦|帮我|帮忙|我想问|"
    r"\b(?:hello|hi\s+there|excuse\s+me|hey\s+robot|robot|help\s+me)\b|"
    r"こんにちは|すみません|お願いします|"
    r"안녕하세요|저기요|도와주세요)",
    re.IGNORECASE,
)

_QUESTION_CUE_RE = re.compile(
    r"(?:[?？]|吗|呢|什么|怎么|哪里|哪儿|几楼|几点|多少|可以|能不能|有没有|是否|"
    r"\b(?:what|where|when|how|can|could|which|who|is|are|do|does)\b|"
    r"どこ|何|いつ|どう|"
    r"어디|몇|어떻게|무엇)",
    re.IGNORECASE,
)

_FAREWELL_RE = re.compile(
    r"(?:谢谢|多谢|感谢|再见|拜拜|不用了|没事了|"
    r"\b(?:thank\s+you|thanks|goodbye|bye|that'?s\s+all)\b|"
    r"ありがとう|さようなら|またね|"
    r"감사합니다|고맙습니다|안녕히)",
    re.IGNORECASE,
)

_SPEECH_ONLY_STOP_RE = re.compile(
    r"^(?:"
    r"\s*(?:别说了|别讲(?:了)?|闭嘴|安静|静音)\s*[。！!.\s]*"
    r"|.*(?:别讲.{0,8}了|(?:停止|暂停)(?:播报|说话|讲话)|stop (?:talking|speaking)).*"
    r"|\s*(?:quiet|mute|shut\s+up)[!.\s]*"
    r"|\s*黙って[!！。\s]*"
    r"|\s*조용히?[!！。\s]*"
    r")$",
    re.IGNORECASE,
)

_BARE_HOLD_STOP_RE = re.compile(
    r"^\s*(?:停止|暂停|stop)\s*[。！!.\s]*$",
    re.IGNORECASE,
)

_WAKE_PREFIX = re.compile(r"^(?:小[森孙][，,、。！!\s]*)+")
_CONTROL_MENTION = re.compile(
    r"(?:如果|假如|假设|要是|怎么让|如何让|我(?:刚才)?(?:没说|说的是)|你刚才说|听到.{0,6}说)"
    r"|\b(?:what if|how (?:can|do|would) I|if I (?:ask|say)|you said|I (?:said|didn['’]?t say))\b"
    r"|と言ったら|と言うと|と言いました|라고 (?:말하|하면)|라고 했", re.I,
)
_CONTROL_NEGATED = re.compile(
    r"(?:别|不(?:要|用|能|想|必|可以)?|无需|没有|禁止|没让你|不是让你|不需要)\s*(?:再|去|给我|把)?"
    r"(?:导航|带路|引导|导览)?(?:停|取消|结束|终止|暂停|等|继续(?!走)|恢复)|"
    r"(?:怎么|如何|什么时候|为什么|如果|假如|能否|是否|教我|我说的是|听到|说了).{0,10}(?:停|取消|继续|等我)|"
    r"\b(?:do not|don['’]?t|never|not to|how (?:to|do)|what if|when|why)\s+(?:you\s+)?(?:stop|pause|cancel|wait|resume|continue)\b|"
    r"(?:止まら|やめな|待た|キャンセルしな|中止しな|再開しな)いで|(?:멈추|취소하지|중단하지|기다리지|계속하지)\s*(?:지\s*)?마",
    re.I,
)
_CONTROL_PUNCT = " \t\r\n。，,、！？!?；;.…~～"
_CHANGE_COMMAND = re.compile(
    r"(?:(?:请你?|麻烦你?|你|先|我想|我要|那就|现在)[，,、\s]*){0,3}"
    r"(?P<prefix>停一下|停下来|等一下|换个(?:地方|目的地)|(?:不|不要)去[^，,、。！？!?]{1,15}?了)?[，,、\s]*"
    r"(?:(?:请你?|麻烦你?)[，,、\s]*)?"
    r"(?P<verb>改成去|改为去|改去|改到|换到|换去|改带我们?去|带我们?去|领我们?去|导航到)"
    r"(?P<target>.+)"
)
_ESCORT_COMMAND = re.compile(
    r"(?:(?:请你?|麻烦你?|帮我|你|现在)[，,、\s]*){0,3}"
    r"(?:带我们?|领我们?|送我们?|导航)(?:去|到|至)(?P<target>.+)"
)
_LOBBY_ESCORT = re.compile(
    r"(?:(?:你好|您好|请问|请你?|麻烦你?|帮我|你|您|现在|那就)[，,、\s]*){0,3}"
    r"(?:(?P<polite>能不能|可不可以|可以|能)?(?:带我们?|领我们?|送我们?|导航)(?:去|到|至|找)|"
    r"(?:我想|我要|要)?(?:去|到))(?:一下)?(?:(?:一|1)楼的?)?"
    r"(?P<target>[\u3400-\u9fff]{2,6}?)(?:吧|谢谢|(?P<question>吗[？?]?))?"
)
_CHANGE_YES = re.compile(
    r"(?:对的?|是的?|好(?:的|啊)?|可以|确认(?:改带|改道|更改)?|没问题|就去那(?:里|儿))"
    r"(?:[，,、\s]*(?:请)?(?:带我去|带我过去|就去那(?:里|儿)|改带)(?:吧)?)?"
)
_CHANGE_NO = re.compile(r"(?:不(?:是|要|用|改|换)(?:了)?|算了|不对|还是原路线|取消改带)")
_QUESTION_END = re.compile(r"[?？]|(?:吗|么|呢|的话|好不好|行不行)[。！!]*$")
_RETURN_TOPIC = re.compile(
    r"酒店|附近|周边|景点|好玩|推荐|吃饭的地方|前台|大堂|客房|房间|入住|退房|早餐|餐厅|餐饮|停车场|"
    r"洗手间|卫生间|厕所|电梯|行李|包厢|开会|会议|宴会|楼层|健身|游泳|无线网|wifi|机器人|小[森孙]", re.I,
)

_SHORT_WISH_TRAIL_RE = re.compile(r"[吧呀啊啦呢\s。！!.]+$")
_SHORT_WISH_BAD_PREFIX_RE = re.compile(r"^(?:不|没|过|了|着|完|哪|怎么|什么|几|谁|别)")

_ALREADY_HERE_REPLIES: dict[str, dict[str, str]] = {
    "luggage": {
        "zh": "我们已经在前台这里了，请向工作人员咨询行李寄存。",
        "en": "We are at reception. Please ask the staff about luggage storage.",
        "ja": "フロントに到着しました。お荷物のお預かりについてご相談ください。",
        "ko": "프런트에 도착했습니다. 수하물 보관은 직원에게 문의해 주세요.",
    },
    "default": {
        "zh": "我们已经在{name}这里了，您可以直接办理或使用，有需要随时叫我。",
        "en": "We are already right here at the {name}. Let me know anytime if you need anything else.",
        "ja": "すでに{name}に到着しております。ご用がございましたらいつでもお声がけください。",
        "ko": "이미 {name}에 도착해 있습니다. 추가로 도움이 필요하시면 언제든 불러 주세요.",
    },
}


def _alias_position(text_lower: str, alias: str) -> int:
    token = alias.strip().lower()
    if not token:
        return -1
    if token in ("大堂", "大厅"):
        # A lobby can be a landmark in another destination, notably 大堂吧.
        match = re.search(
            rf"{token}(?=[，,\s]*(?:和|跟|与|或|及|、|再去|再到|再带|然后|还要去|还有|也去)|"
            r"(?:(?<=厅)吧|谢谢|吗|在哪[里儿]?|怎么走)?[。！!？?.\s]*$)", text_lower,
        )
        return match.start() if match else -1
    # ASCII aliases use word boundaries so "hi" or "wc" never matches inside words.
    if token.isascii() and token.replace("-", "").replace(" ", "").isalnum():
        # "Hecheng Reception Room" is a venue. A separate "reception" can still
        # be a front-desk stop later in the same multi-stop request.
        suffix = r"(?![\s-]+rooms?\b)" if token == "reception" else ""
        match = re.search(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9]){suffix}", text_lower, re.I)
        return match.start() if match else -1
    return text_lower.find(token)


def _matches_alias(text_lower: str, alias: str) -> bool:
    return _alias_position(text_lower, alias) >= 0


@dataclass(frozen=True)
class _PendingGuide:
    poi_id: str
    expires_at: float
    dining_id: str | None = None
    revision: str | None = None
    awaiting_delivery: object | None = None
    delivered_at: float | None = None
    return_origin: bool = False


_GESTURE_TRIGGER_RE = re.compile(
    r"挥手|挥挥手|招手|比.{0,2}心|爱心|鞠躬|行礼|致意|手势|打.{0,2}招呼|跳.{0,3}舞|舞蹈|太极|表演|摆.{0,3}姿势|"
    r"合影|握手|指.{0,3}边|摊手|观望|\b(?:wave|bow|heart|dance|gesture|pose|point|perform|greet)\b|"
    r"ハート|お辞儀|おじぎ|手を振|ポーズ|踊|ダンス|하트|춤|손.{0,3}흔들|인사|포즈",
    re.I,
)


class FastChannel:
    """High-confidence rule matcher with 20s pending guide confirmation memory."""

    def __init__(self, intents: dict[str, Any], poi_catalog: dict[str, Any], knowledge: HotelKnowledge) -> None:
        self._intents = intents
        self.knowledge = knowledge
        self._pois = [p for p in poi_catalog.get("pois", []) if isinstance(p, dict)]
        self._pois_by_id = {str(p["poi_id"]): p for p in self._pois if p.get("poi_id")}
        self._guidable = {
            pid for pid, poi in self._pois_by_id.items()
            if pid != "charging_station" and poi.get("floor") == "1F" and poi.get("guide_targets")
        }
        for pid, row in _MEETING_POI_ROWS.items():
            if pid in self._guidable and knowledge.floor(row) != 1:
                raise ValueError(f"{self._pois_by_id[pid]['name_zh']}的资料楼层与导航标定不一致，请先复核点位")
        self._pending_ttl = float(intents.get("pending_confirm_ttl_sec", 20.0))
        self._pending_guides: dict[str, _PendingGuide] = {}
        self._lock = threading.Lock()

        self._noise_res = compile_patterns(intents.get("noise_patterns", []))
        guardrails = intents.get("guardrails") or {}
        self._negation_res = compile_patterns(guardrails.get("negation_patterns", []))
        self._quote_res = compile_patterns(guardrails.get("quote_patterns", []))
        self._multi_stop_res = compile_patterns(guardrails.get("multi_stop_patterns", []))

        nav_cancel = intents.get("nav_cancel") or {}
        self._active_end_res = compile_patterns((nav_cancel.get("end_here") or {}).get("active_patterns", []))
        self._active_stop_res = compile_patterns((nav_cancel.get("stop_hold") or {}).get("active_patterns", []))
        self._held_cancel_res = compile_patterns((nav_cancel.get("cancel_return") or {}).get("held_patterns", []))
        self._nav_cancel_rules: list[tuple[str, list[re.Pattern[str]], dict[str, str]]] = []
        self._nav_cancel_replies: dict[str, dict[str, str]] = {}
        for action in ("end_here", "stop_hold", "cancel_return", "stop_speech", "wake_hold", "resume_return", "resume_guide"):
            block = nav_cancel.get(action) or {}
            replies = dict(block.get("replies") or {})
            pats = compile_patterns(block.get("patterns", []))
            if action == "cancel_return":
                pats.extend(self._held_cancel_res)
            self._nav_cancel_replies[action] = replies
            self._nav_cancel_rules.append((action, pats, replies))

        guide_cfg = intents.get("guide") or {}
        self.dining = DiningGuide(knowledge, poi_catalog, guide_cfg)
        self._guide_action_res = compile_patterns((guide_cfg.get("action_patterns") or {}).values())
        self._guide_wish_res = compile_patterns((guide_cfg.get("wish_patterns") or {}).values())
        self._checkin_wish_res = compile_patterns((guide_cfg.get("checkin_wish_patterns") or {}).values())
        self._guide_short_wish_res = compile_patterns((guide_cfg.get("short_wish_patterns") or {}).values())
        self._location_inquiry_res = compile_patterns((guide_cfg.get("location_inquiry_patterns") or {}).values())
        self._return_origin_res = compile_patterns(guide_cfg.get("return_origin_patterns", []))
        self._escort_back_res = compile_patterns(guide_cfg["escort_back_patterns"])
        self._escort_back_confirm_replies = guide_cfg["escort_back_confirm_replies"]
        self._return_origin_replies = guide_cfg["return_origin_replies"]
        self._confirm_res = compile_patterns(guide_cfg.get("confirm_positive_patterns", []))
        self._departure_replies: dict[str, dict[str, str]] = {
            str(k): dict(v) for k, v in (guide_cfg.get("departure_replies") or {}).items()
        }
        self._location_offer_replies: dict[str, dict[str, str]] = {
            str(k): dict(v) for k, v in (guide_cfg.get("location_offer_replies") or {}).items()
        }
        for messages in (self._departure_replies, self._location_offer_replies):
            for pid, row in _MEETING_POI_ROWS.items():
                for lang, template in messages.get(pid, {}).items():
                    messages[pid][lang] = template.format(floor=spoken_floor(knowledge.floor(row), lang))
        self._return_origin_confirm_replies: dict[str, str] = dict(
            guide_cfg.get("return_origin_confirm_replies") or {}
        )

        clarify_cfg = intents["guide_destination_clarification"]
        self._destination_res = compile_patterns(clarify_cfg["patterns"])
        self._destination_replies = clarify_cfg["replies"]

        self._info_only_aliases = sorted(self.dining.exclusions)
        for item in poi_catalog.get("information_only", []):
            if isinstance(item, dict):
                for alias in item.get("aliases", []):
                    if isinstance(alias, str) and alias.strip():
                        self._info_only_aliases.append(alias.strip())

        self._guide_aliases: list[tuple[str, str]] = []
        for poi in self._pois:
            pid = str(poi.get("poi_id") or "")
            if pid not in self._guidable:
                continue
            candidates = list(poi.get("guide_targets") or [])
            if pid == "welcome_origin":
                # Exclude bare "home" from loose guide aliases to prevent false matches.
                candidates.extend(
                    t for t in (poi.get("voice_triggers") or [])
                    if isinstance(t, str) and t.strip().lower() != "home"
                )
            for name_key in ("name_zh", "name_en"):
                if poi.get(name_key):
                    candidates.append(str(poi[name_key]))
            for alias in {c.strip() for c in candidates if isinstance(c, str) and c.strip()}:
                self._guide_aliases.append((alias, pid))
        self._guide_aliases.sort(key=lambda item: len(item[0]), reverse=True)

        # Never rewrite these ASR results into literal names. Both the fast path
        # and the model's tool validator must still see that consent is missing.
        self._meeting_candidates: dict[str, str] = {}
        for pid, variants in guide_cfg.get("meeting_name_candidates", {}).items():
            if pid not in _MEETING_POI_ROWS or pid not in self._guidable:
                raise ValueError(f"未登记的会场纠错目标：{pid}")
            for variant in variants:
                if (not variant or variant in self._meeting_candidates or self._named_targets(variant)
                        or variant in self._info_only_aliases):
                    raise ValueError(f"会场纠错名称冲突：{variant}")
                self._meeting_candidates[variant] = pid

        self._gestures = list(intents.get("gestures") or [])
        self._gestures_by_id = {
            str(g.get("id")): dict(g.get("replies") or {})
            for g in self._gestures
            if isinstance(g, dict) and g.get("id")
        }
        self._faqs = {
            question_key(trigger): faq for faq in intents.get("faqs", [])
            for trigger in faq["triggers"]
        }

    def clone(self) -> "FastChannel":
        """Return an isolated FastChannel reusing compiled immutable rules and knowledge."""
        copy = object.__new__(type(self))
        for key, value in self.__dict__.items():
            if key in ("_pending_guides", "_lock"):
                continue
            setattr(copy, key, value)
        copy._pending_guides = {}
        copy._lock = threading.Lock()
        return copy

    @classmethod
    def from_files(cls, intents_path: Path | str, pois_path: Path | str) -> "FastChannel":
        ip = Path(intents_path).resolve()
        pp = Path(pois_path).resolve()
        kp = ip.with_name("hotel_knowledge.md").resolve()
        try:
            si, sp, sk = ip.stat(), pp.stat(), kp.stat()
            cache_key: tuple[Any, ...] | None = (
                str(ip), str(pp), str(kp),
                si.st_mtime_ns, si.st_size,
                sp.st_mtime_ns, sp.st_size,
                sk.st_mtime_ns, sk.st_size,
            )
        except OSError:
            cache_key = None
        if cache_key is not None:
            with _FILE_CACHE_LOCK:
                cached = _FILE_CACHE.get(cache_key)
            if cached is not None:
                return cached.clone()
        intents = yaml.safe_load(ip.read_text(encoding="utf-8")) or {}
        pois = json.loads(pp.read_text(encoding="utf-8"))
        corpus = kp.read_text(encoding="utf-8")
        built = cls(intents, pois, HotelKnowledge(corpus, intents.get("faq_patterns", {})))
        if cache_key is not None:
            with _FILE_CACHE_LOCK:
                _FILE_CACHE[cache_key] = built
            return built.clone()
        return built

    @property
    def confirmation_ttl(self) -> float:
        return self._pending_ttl

    def set_pending_guide(self, session_id: str, poi_id: str, *, now: float | None = None,
                          dining_id: str | None = None, revision: str | None = None,
                          awaiting_delivery: object | None = None, return_origin: bool = False) -> None:
        if poi_id not in self._guidable:
            raise ValueError("不能为未登记的带路目标设置确认")
        if dining_id is not None:
            venue = self.knowledge.dining.get(dining_id)
            if poi_id != "elevator" or not venue or dining_route_poi(venue) != poi_id:
                raise ValueError("不能为该目标设置餐饮指引")
        ts = time.monotonic() if now is None else now
        with self._lock:
            self._pending_guides[session_id] = _PendingGuide(
                poi_id, ts + self._pending_ttl, dining_id, revision, awaiting_delivery,
                ts if awaiting_delivery is None else None, return_origin=return_origin,
            )

    def mark_offer_delivered(self, session_id: str, delivery: object, *, now: float,
                             paused_revision: str | None = None) -> None:
        """A late callback must never recreate an offer consumed or replaced by another turn."""
        with self._lock:
            entry = self._pending_guides.get(session_id)
            if entry and delivery is not None and entry.awaiting_delivery is delivery:
                self._pending_guides[session_id] = replace(entry, awaiting_delivery=None, delivered_at=now,
                                                          revision=paused_revision or entry.revision)

    def _take_pending_guide(self, session_id: str, now: float | None,
                            captured_at: float | None = None) -> _PendingGuide | None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            entry = self._pending_guides.pop(session_id, None)
        # A late final transcript of “yes” recorded before the question is not consent.
        if not entry or entry.delivered_at is None or ts > entry.expires_at:
            return None
        return entry if captured_at is None or entry.delivered_at <= captured_at else None

    def pop_pending_guide(self, session_id: str, *, now: float | None = None) -> str | None:
        entry = self._take_pending_guide(session_id, now)
        return entry.poi_id if entry else None

    def _localized_poi_name(self, poi_id: str, lang: str) -> str:
        return localized_poi_name(self._pois_by_id.get(poi_id), poi_id, lang)

    def guide_reply(self, poi_id: str, lang: str) -> str:
        if poi_id == "restaurant":
            return self.dining.response(poi_id, lang, offer=False).reply
        specific = self._departure_replies.get(poi_id)
        if specific and specific.get(lang):
            return specific[lang]
        if specific and specific.get("zh"):
            return specific["zh"]
        default = self._departure_replies.get("default") or {}
        name = self._localized_poi_name(poi_id, lang)
        template = default.get(lang) or default.get("zh") or "好的，我带您前往{name}，请随我来。"
        return template.format(name=name)

    def _guide_reply(self, poi_id: str, lang: str) -> str:
        return self.guide_reply(poi_id, lang)

    def destination_question(self, lang: str) -> str:
        return self._destination_replies.get(lang) or self._destination_replies["zh"]

    def _is_declarative_guide_wish(self, cleaned: str) -> bool:
        if not self._guide_wish_res:
            return False
        if _QUESTION_CUE_RE.search(cleaned) or _MULTI_CLAUSE_PUNCT_RE.search(cleaned):
            return False
        return any(pat.search(cleaned) for pat in self._guide_wish_res)

    def _hits_phonetic_info_only(self, text: str) -> bool:
        if not self._info_only_aliases or not text:
            return False
        probe = resolve_phonetic_poi_alias(
            f"{text} 迎宾点",
            [("迎宾点", "__ok__")],
            info_only_aliases=self._info_only_aliases,
        )
        return not probe

    def location_offer_reply(self, poi_id: str, lang: str) -> str:
        if poi_id == "restaurant":
            return self.dining.response(poi_id, lang, offer=True).reply
        specific = self._location_offer_replies.get(poi_id)
        if specific and specific.get(lang):
            return specific[lang]
        if specific and specific.get("zh") and lang == "zh":
            return specific["zh"]
        default = self._location_offer_replies.get("default") or {}
        name = self._localized_poi_name(poi_id, lang)
        template = default.get(lang) or default.get("zh") or "{name}就在一楼大堂，需要我带您过去吗？"
        return template.format(name=name)

    def return_origin_confirm_reply(self, lang: str) -> str:
        return (
            self._return_origin_confirm_replies.get(lang)
            or self._return_origin_confirm_replies.get("zh")
            or "需要我回迎宾处吗？"
        )

    def gesture_reply(self, gesture_id: str, lang: str) -> str:
        replies = self._gestures_by_id.get(gesture_id) or {}
        if replies.get(lang):
            return replies[lang]
        if replies.get("zh") and lang == "zh":
            return replies["zh"]
        fallback = {
            "zh": "好的，马上为您演示。",
            "en": "Sure, I will perform that for you right away.",
            "ja": "かしこまりました。ただいま実演いたします。",
            "ko": "네, 바로 보여드리겠습니다.",
        }
        return fallback.get(lang, fallback["zh"])

    def nav_cancel_reply(self, action: str, lang: str) -> str:
        replies = self._nav_cancel_replies.get(action) or {}
        if replies.get(lang):
            return replies[lang]
        return replies.get("zh") or ""

    # --- Pure non-consuming predicates (safe before DialogueEngine without mutating pending_guide) ---

    def is_noise_text(self, text: str) -> bool:
        """Non-consuming check: True if input is empty, non-4-lang noise, or configured noise filler."""
        return is_spurious_asr_fragment(text, self._noise_res)

    @staticmethod
    def is_emergency(text: str) -> bool:
        return emergency(text, detect_language(text)) is not None

    def navigation_control(self, text: str, *, active: bool) -> str | None:
        """One non-consuming classifier for audio, direct text and the fast channel."""
        raw = (text or "").strip(_CONTROL_PUNCT)
        if not raw or any(p.search(raw) for p in self._quote_res):
            return None
        cleaned = _WAKE_PREFIX.sub("", raw).strip(_CONTROL_PUNCT)
        cleaned = re.sub(r"(?<=[\u3400-\u9fff])\s+(?=[\u3400-\u9fff])", "", cleaned)
        if _CONTROL_MENTION.search(cleaned):
            return None
        if self.has_change_brake(cleaned):
            return "stop_hold"
        clauses = [s.strip() for s in re.split(r"[，,。！!、；;]+", cleaned) if s.strip()]
        question = text.rstrip().endswith(("?", "？"))
        for action, patterns, _ in self._nav_cancel_rules:
            if action == "wake_hold":
                if active and any(p.fullmatch(raw) for p in patterns):
                    return action
                continue
            if not cleaned:
                continue
            if action == "end_here":
                if not question and (any(p.fullmatch(cleaned) for p in patterns)
                                     or active and any(p.fullmatch(cleaned) for p in self._active_end_res)):
                    return action
                continue
            if question and action in ("resume_guide", "resume_return", "cancel_return"):
                continue
            if action == "resume_return" and not active and not re.search(
                r"(?:继续|恢复|接着)(?:返航|返回|回去)|\b(?:resume|continue)\b|再開|재개", cleaned, re.I
            ):
                # Idle requests to go home still require a separate confirmation.
                continue
            if action == "resume_guide":
                if not active and not re.search(r"继续(?:带路|导航|返航|导览)|恢复(?:带路|导航)|\bresume\b|再開|재개", cleaned, re.I):
                    continue
            samples = [cleaned]
            if active and action == "stop_hold":
                samples += clauses
                # “不要继续” negates movement. “不要停” negates braking. Only complete
                # imperative clauses may override the general negation filter.
                if any(any(p.fullmatch(c) for p in self._active_stop_res) for c in samples):
                    return "stop_hold"
                if any(_BARE_HOLD_STOP_RE.fullmatch(c) or re.fullmatch(r"取消|cancel|キャンセル|취소", c, re.I)
                       for c in clauses):
                    return "stop_hold"
                samples = [s for s in samples if not _CONTROL_NEGATED.search(s)]
            elif (_CONTROL_NEGATED.search(cleaned)
                  or re.search(r"取消(?:导航|带路)(?:吗|是什么|怎么|的|会)|(?:如何|怎样|怎么|能否).{0,8}导航", cleaned)):
                continue
            if not any(p.search(s) for p in patterns for s in samples):
                continue
            if action == "stop_speech" and active and not self._is_speech_only_stop(cleaned):
                return "stop_hold"
            return action
        return None

    def is_interrupt_command(self, text: str) -> bool:
        return self.navigation_control(text, active=True) in ("stop_hold", "cancel_return", "end_here", "stop_speech", "wake_hold")

    def is_guide_confirmation(self, text: str) -> bool:
        return any(pat.search(text) for pat in self._confirm_res)

    def can_return_from_voice_wait(self, text: str) -> bool:
        if text.rstrip().endswith(("?", "？")):
            return False
        command = _WAKE_PREFIX.sub("", text).strip(_CONTROL_PUNCT)
        return any(p.fullmatch(command) for p in self._held_cancel_res)

    @staticmethod
    def redirect_answer(text: str) -> str | None:
        command = _WAKE_PREFIX.sub("", text).strip(" \t\r\n。，,、！!；;.…~～")
        if _CHANGE_YES.fullmatch(command):
            return "yes"
        if _CHANGE_NO.fullmatch(command):
            return "no"
        return None

    @staticmethod
    def requests_escort_resume(text: str) -> bool:
        return bool(re.search(r"带路|引导|导览|带我走|\b(?:guidance|guiding|tour)\b|案内|안내", text, re.I))

    def is_stop_speech_command(
        self,
        text: str,
        *,
        is_navigating: bool = False,
        has_active_nav: bool | None = None,
    ) -> bool:
        """Non-consuming check: True if text should interrupt speech only (without needing nav cancel)."""
        active_nav = is_navigating if has_active_nav is None else bool(has_active_nav)
        return self.navigation_control(text, active=active_nav) == "stop_speech"

    def _is_speech_only_stop(self, cleaned: str) -> bool:
        return bool(_SPEECH_ONLY_STOP_RE.match(cleaned))

    def is_explicit_guide_command(self, text: str) -> bool:
        """Pure non-consuming check: True if text is an explicit single-destination command."""
        res = self._match_impl(
            text,
            session_id="__guide_probe__",
            now=None,
            is_navigating=False,
            has_active_nav=None,
            mutate=False,
        )
        return res is not None and res.intent == "guide"

    def change_command(self, text: str, *, outbound: bool = False) -> str | None:
        """Recognize a change request without turning ordinary passer-by speech into a brake."""
        if _CONTROL_MENTION.search(text) or any(p.search(text) for p in self._quote_res):
            return None
        raw = text.strip()
        command = _WAKE_PREFIX.sub("", raw)
        match = _CHANGE_COMMAND.fullmatch(command)
        if not match:
            return None
        if not (match["prefix"] or match["verb"].startswith(("改", "换")) or (outbound and command != raw)):
            return None
        return "带我去" + match["target"]

    @staticmethod
    def has_change_brake(text: str) -> bool:
        match = _CHANGE_COMMAND.fullmatch(_WAKE_PREFIX.sub("", text))
        return bool(match and match["prefix"] in ("停一下", "停下来", "等一下"))

    def literal_guide(self, command: str) -> FastMatchResult | None:
        """Resolve only a complete, single, named request, without history or pending offers."""
        if _QUESTION_END.search(command):
            return None
        match = self._match_impl(command, session_id="", now=None, is_navigating=False,
                                 has_active_nav=False, mutate=False)
        return match if match and self.is_named_redirect(command, match) else None

    def escort_command(self, text: str, *, waiting: bool = False) -> str:
        """Normalize polite and plural forms only when the complete destination is registered."""
        if waiting and not self.has_change_brake(text) and (change := self.change_command(text)):
            return change
        match = _ESCORT_COMMAND.fullmatch(_WAKE_PREFIX.sub("", text))
        if match:
            canonical = "带我去" + match["target"]
            if canonical != text and self.literal_guide(canonical):
                return canonical
        return text

    def return_request_matches(self, command: str, poi_id: str, dining_id: str | None = None) -> bool:
        """A guest can interrupt an empty return only for the venue they actually requested."""
        if self.is_guide_confirmation(command) or (poi_id == "welcome_origin" and self.is_return_origin_command(command)):
            return True
        if detect_language(command) != "zh":
            return True  # The existing language-specific rules already resolved this request.
        text = _WAKE_PREFIX.sub("", command)
        short = re.fullmatch(r"(?:请|麻烦|帮我)?(?:我想|我要|要)?(?:去|到)(?:一下)?(.+)", text)
        polite = re.fullmatch(
            r"(?:请问[，,]?)?(?:你|您)?(?:能不能|可不可以|可以|能)(?:带|领)我们?(?:去|到)(.+?)(?:吗|嘛|呢)?[？?。！!]*", text,
        )
        if short or polite:
            text = "带我去" + (short or polite)[1]
        target = self.literal_guide(text)
        return bool(target and (target.poi_id, target.dining_id) == (poi_id, dining_id))

    def redirect_question(self, target: FastMatchResult) -> str:
        poi = target.poi_id
        venue = self.knowledge.dining.get(target.dining_id or poi)
        if venue:
            return f"已停稳。您要改去{venue.spoken_name('zh')}，由我带到一楼电梯通道口吗？"
        if poi == "welcome_origin":
            return "已停稳。接下来要我带您去大堂迎宾处吗？"
        if poi == "niandai":
            return "已停稳。您要改去年代厅，让我带您走一段再给您指路吗？"
        name = self._pois_by_id[poi]["name_zh"]
        stop = self._localized_poi_name(poi, "zh")
        suffix = f"，由我带到{stop}" if name != stop else ""
        return f"已停稳。您要改去{name}{suffix}吗？"

    def is_named_redirect(self, text: str, match: FastMatchResult) -> bool:
        """A saved route can change only on a new, literal, single-destination escort request."""
        if (match.intent != "guide" or match.poi_id not in self._guidable
                or not any(p.search(text) for p in self._guide_action_res)
                or complex_request(text) or _QUESTION_END.search(text.rstrip()) or _CONTROL_MENTION.search(text)
                or any(p.search(text) for p in self._negation_res + self._quote_res + self._multi_stop_res)):
            return False
        if match.dining_id or match.poi_id == "restaurant":
            # Resolve without conversational context so no prior selection can authorize a move.
            dining = self.dining.match(text, match.lang)
            return bool(dining and dining.intent == "guide" and dining.poi_id == match.poi_id
                        and dining.dining_id == match.dining_id)
        if self._named_targets(text) != {match.poi_id} or not self._floor_allowed(text, {match.poi_id}):
            return False
        return self._literal_escort(text, match.poi_id)

    def _literal_escort(self, text: str, poi_id: str) -> bool:
        # A POI used as a landmark or in reported speech is insufficient. Consume
        # the complete command, including the name, without phonetic fallback.
        target = "|".join(re.escape(a) for a, pid in self._guide_aliases if pid == poi_id)
        patterns = (
            rf"(?:请|麻烦|你|帮我|那就|改为|改成|现在)*(?:带我|领我|送我|导航)(?:去|到|回|至|找)(?:(?:一|1)楼的?)?(?:{target})(?:吧|谢谢)?",
            rf"(?:please )?(?:take|guide|lead|escort|walk|show) me (?:the way )?to (?:the )?(?:{target})(?: please)?",
            rf"(?:{target})(?:に|へ|まで)(?:案内してください|連れて行って(?:ください)?)",
            rf"(?:{target})(?:으로|로|까지|에)?\s*(?:안내해|데려다)\s*(?:주세요|줘)",
        )
        command = _WAKE_PREFIX.sub("", text).strip(_CONTROL_PUNCT)
        return any(re.fullmatch(pattern, command, re.I) for pattern in patterns)

    def _is_lobby_escort(self, text: str) -> bool:
        """Only direct requests can start an escort. “带我回…” has its own confirmation."""
        if detect_language(text) != "zh":
            return self._literal_escort(text, "welcome_origin")
        command = _WAKE_PREFIX.sub("", text).strip(" \t\r\n。，,、！!；;.…~～")
        match = _LOBBY_ESCORT.fullmatch(command)
        if not match or "大堂吧" in command or (match["question"] and not match["polite"]):
            return False
        target = match["target"]
        # Restrict homophones to the whole destination, never a substring of a longer phrase.
        aliases = [(a, pid) for a, pid in self._guide_aliases if len(a) == len(target)
                   and a not in ("归位", "回原点")]
        return (target, "welcome_origin") in aliases or resolve_phonetic_poi_alias(
            target, aliases, info_only_aliases=self._info_only_aliases,
        ) == {"welcome_origin"}

    def is_return_origin_command(self, text: str) -> bool:
        """Pure non-consuming check: True if text is a non-negated return-to-origin command."""
        cleaned = (text or "").strip()
        if not cleaned or is_spurious_asr_fragment(cleaned, self._noise_res):
            return False
        if self.is_interrupt_command(cleaned):
            return False
        if self._hit_guardrails(cleaned, cleaned.lower()):
            return False
        return self._matches_origin_request(cleaned, self._return_origin_res)

    def is_escort_back_command(self, text: str) -> bool:
        return "welcome_origin" in self._guidable and self._matches_origin_request(text, self._escort_back_res)

    @staticmethod
    def _matches_origin_request(text: str, patterns: list[re.Pattern[str]]) -> bool:
        command = _WAKE_PREFIX.sub("", text).strip(" \t\r\n。，,、！!；;.…~～")
        return "大堂吧" not in command and any(p.fullmatch(command) for p in patterns)

    def is_valid_return_interception(self, text: str) -> bool:
        """Pure non-consuming check deciding whether guest speech during empty return justifies braking.

        Strictly rejects noise and isolated short fillers/acknowledgements to prevent
        accidental mid-lobby stops from ambient passerby chatter.
        """
        cleaned = (text or "").strip()
        if not cleaned or self.is_noise_text(cleaned):
            return False

        stripped = _STRIP_EDGE_PUNCT_RE.sub("", cleaned)
        if not stripped or _ISOLATED_FILLER_RE.fullmatch(stripped):
            return False

        if self.is_interrupt_command(cleaned):
            return True
        if (_CONTROL_MENTION.search(cleaned) or _CONTROL_NEGATED.search(cleaned)
                or any(p.search(cleaned) for p in self._quote_res)):
            return False
        if self.change_command(cleaned):
            return True
        cleaned = self.escort_command(cleaned)
        if self.literal_guide(cleaned):
            return True

        text_lower = cleaned.lower()

        # 1. Guide action (including clipped "带我去。") / wish / short <去|到><POI> / location inquiry / return-origin / destination clarification.
        if (self._matches_origin_request(cleaned, self._return_origin_res)
                or self._matches_origin_request(cleaned, self._escort_back_res)):
            return True
        if any(pat.search(cleaned) for pat in self._destination_res) and not self._hit_guardrails(cleaned, text_lower):
            return True
        if any(pat.search(cleaned) for pat in self._guide_action_res) and not self._hit_guardrails(cleaned, text_lower):
            return True
        if self._match_short_guide_wish(cleaned) and not self._hit_guardrails(cleaned, text_lower):
            return True
        if self._is_declarative_guide_wish(cleaned) and self._matched_guide_pois(text_lower, cleaned):
            return True
        if any(pat.search(cleaned) for pat in self._location_inquiry_res) and self._matched_guide_pois(text_lower, cleaned):
            return True

        # 2. Configured gesture trigger (same length/punct rule as match) OR eligible FAQ trigger.
        if len(cleaned) <= 14 and not re.search(r"[，,；;。？?]", cleaned):
            for gesture in self._gestures:
                gid = str(gesture.get("id") or "")
                triggers = gesture.get("triggers") or []
                if gid and any(_matches_alias(text_lower, str(t)) for t in triggers):
                    return True
        if self.knowledge.lookup(cleaned) or self._project_faq(cleaned, detect_language(cleaned)):
            return True

        # 3. Explicit greeting / call-out.
        if _GREETING_CALLOUT_RE.search(cleaned):
            return True

        cjk_count = len(_CJK_ALL_RE.findall(stripped))
        latin_words = len(_LATIN_WORD_RE.findall(stripped))

        # Sentence length alone is not evidence that somebody is addressing the robot.
        if detect_language(cleaned) == "zh":
            return bool(_QUESTION_CUE_RE.search(cleaned) and _RETURN_TOPIC.search(cleaned))
        if _QUESTION_CUE_RE.search(cleaned) and (cjk_count >= 3 or latin_words >= 2):
            return True
        return bool(self.knowledge.translated_lookup(cleaned, detect_language(cleaned))
                    or re.search(r"\bplease\b|お願いします|주세요|몇\s*시", cleaned, re.I))

    def is_farewell_only(self, text: str) -> bool:
        """Pure non-consuming check: True for farewell/thanks utterances without a follow-up question or guide request."""
        cleaned = (text or "").strip()
        if not cleaned or not _FAREWELL_RE.search(cleaned):
            return False
        if _QUESTION_CUE_RE.search(cleaned):
            return False
        text_lower = cleaned.lower()
        if any(pat.search(cleaned) for pat in self._guide_action_res) and self._matched_guide_pois(text_lower, cleaned):
            return False
        if any(pat.search(cleaned) for pat in self._location_inquiry_res) and self._matched_guide_pois(text_lower, cleaned):
            return False
        return True

    def guide_stop(self, poi_id: str) -> str:
        return str(self._pois_by_id.get(poi_id, {}).get("colocated_with") or poi_id)

    def already_here_reply(self, poi_id: str, lang: str, dining_id: str | None = None) -> str:
        """Natural 4-language reply when robot is already dwelling at the requested (or colocated) POI."""
        norm_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        if poi_id in ("elevator", "restaurant", "restroom", "niandai", "hecheng", "welcome_origin"):
            return arrival_prompt_text(poi_id, norm_lang, self._pois_by_id,
                                       dining=self.knowledge.dining.get(dining_id or poi_id))
        specific = _ALREADY_HERE_REPLIES.get(poi_id)
        if specific and specific.get(norm_lang):
            return specific[norm_lang]
        name = self._localized_poi_name(poi_id, norm_lang)
        template = _ALREADY_HERE_REPLIES["default"][norm_lang]
        return template.format(name=name)

    def _hit_guardrails(self, text: str, text_lower: str) -> bool:
        if any(pat.search(text) for pat in self._negation_res):
            return True
        if any(pat.search(text) for pat in self._quote_res):
            return True
        if any(pat.search(text) for pat in self._multi_stop_res):
            return True
        if any(_matches_alias(text_lower, alias) for alias in self._info_only_aliases):
            return True
        if self._hits_phonetic_info_only(text):
            return True
        return False

    def _disambiguate_pois(self, matched: set[str], text_lower: str) -> set[str]:
        # Disambiguate colocated parent when guest specifically asks for luggage/restaurant.
        if "luggage" in matched and "front_desk" in matched:
            matched.discard("front_desk")
        if "restaurant" in matched and "elevator" in matched:
            matched.discard("elevator")
        # If "大厅" matched welcome_origin alongside a specific 1F facility (e.g. "大厅前台"), keep the facility.
        if (
            "welcome_origin" in matched
            and len(matched) > 1
            and "迎宾" not in text_lower
            and "原点" not in text_lower
            and "和" not in text_lower
            and "跟" not in text_lower
        ):
            matched.discard("welcome_origin")
        return matched

    def _match_short_guide_wish(self, cleaned: str) -> set[str]:
        if not self._guide_short_wish_res or len(cleaned) > 12:
            return set()
        if _QUESTION_CUE_RE.search(cleaned) or _MULTI_CLAUSE_PUNCT_RE.search(cleaned):
            return set()
        m: re.Match[str] | None = None
        for pat in self._guide_short_wish_res:
            m = pat.search(cleaned)
            if m is not None:
                break
        if m is None:
            return set()
        remainder = _SHORT_WISH_TRAIL_RE.sub("", cleaned[m.end() :].strip()).strip()
        if not remainder or _SHORT_WISH_BAD_PREFIX_RE.search(remainder) or self._hits_phonetic_info_only(cleaned):
            return set()
        remainder_lower = remainder.lower()
        literal_pois: set[str] = set()
        terminal_pois: set[str] = set()
        for alias, pid in self._guide_aliases:
            if _matches_alias(remainder_lower, alias):
                literal_pois.add(pid)
                alias_l = alias.strip().lower()
                if remainder_lower == alias_l or re.fullmatch(
                    rf"(?:一楼|1楼|大堂|大厅)?{re.escape(alias_l)}",
                    remainder_lower,
                ):
                    terminal_pois.add(pid)
        if literal_pois:
            matched = terminal_pois
        elif len(remainder) <= 6:
            matched = resolve_phonetic_poi_alias(
                remainder,
                self._guide_aliases,
                info_only_aliases=self._info_only_aliases,
            )
            matched.difference_update(_NAMED_VENUE_POIS)
        else:
            matched = set()
        return self._disambiguate_pois(matched, remainder_lower)

    def _matched_guide_pois(self, text_lower: str, raw_text: str | None = None) -> set[str]:
        probe_text = raw_text or text_lower
        if self._hits_phonetic_info_only(probe_text):
            return set()
        matched: set[str] = set()
        for alias, pid in self._guide_aliases:
            if _matches_alias(text_lower, alias):
                matched.add(pid)
        if not matched:
            matched = resolve_phonetic_poi_alias(
                probe_text,
                self._guide_aliases,
                info_only_aliases=self._info_only_aliases,
            )
            matched.difference_update(_NAMED_VENUE_POIS)
        return self._disambiguate_pois(matched, text_lower)

    def _project_faq(self, text: str, lang: str) -> FastMatchResult | None:
        key = question_key(text)
        faq = self._faqs.get(re.sub(r"(?:是多少|是什么|有哪些)$", "", key))
        if faq and lang in faq["replies"]:
            return FastMatchResult("faq", faq["replies"][lang], lang, faq_id=faq["id"])
        if quick := self.knowledge.quick_extract(text, lang):
            return FastMatchResult("faq", quick[1], lang, faq_id=quick[0])
        return None

    def checkout_reply(self, lang: str) -> str:
        return self._faqs[question_key("退房时间")]["replies"][lang]

    def _named_targets(self, text: str) -> set[str]:
        lower = text.lower()
        return {pid for alias, pid in self._guide_aliases if _matches_alias(lower, alias)}

    def _floor_allowed(self, text: str, targets: set[str]) -> bool:
        floors = floors_in(text)
        if not floors:
            return True
        if targets == {"restaurant"}:
            return floors == {self.knowledge.cafe_floor}
        return floors == {1} and "restaurant" not in targets

    def _meeting_candidate(self, text: str) -> str | None:
        compact = re.sub(r"\s+", "", text)
        return next((v for v in self._meeting_candidates if v in compact), None)

    def _verify_meeting_name(self, text: str, variant: str, previous: str) -> FastMatchResult | None:
        request = _WAKE_PREFIX.sub("", text)
        if complex_request(request) or self._hit_guardrails(request, request.lower()):
            return None
        pid = self._meeting_candidates[variant]
        row = _MEETING_POI_ROWS[pid]
        name = self._pois_by_id[pid]["name_zh"]
        key = question_key(request)
        # A name alone can clarify the location, but must not promise an escort.
        if key == variant or self.knowledge.lookup(key.replace(variant, name)) == row:
            floor = spoken_floor(self.knowledge.floor(row), "zh")
            return FastMatchResult("faq", f"您说的可能是{name}，在{floor}楼。", "zh", faq_id=f"faq_{row:03}")
        # Only a complete, single-destination request may create a pending offer.
        match = _MEETING_REQUEST.fullmatch(key)
        if not match or match["name"] != variant:
            return None
        if not floors_in(request) and (conflict := self.conflicting_followup(previous, name, "zh")):
            return conflict
        return FastMatchResult("guide_offer", self.location_offer_reply(pid, "zh"), "zh", poi_id=pid)

    def _ambiguous_venue(self, text: str) -> str | None:
        if self._meeting_candidate(text):
            return "meeting"
        # Remove explicit names first. A remaining generic word can belong to a second request.
        remainder = text.lower()
        for alias, pid in self._guide_aliases:
            if pid in _NAMED_VENUE_POIS:
                remainder = remainder.replace(alias.lower(), "")
        return venue_category(remainder)

    def conflicting_followup(self, previous: str, text: str, lang: str) -> FastMatchResult | None:
        """A new name alone must not silently override the floor just used for clarification."""
        requested = self._named_targets(text) & _NAMED_VENUE_POIS
        if (not requested or floors_in(text) or navigation_question(text)
                or any(p.search(text) for p in self._negation_res + self._quote_res)):
            return None
        kind = self._ambiguous_venue(previous)
        floors = floors_in(previous)
        expected = {"meeting": _MEETING_POI_ROWS.keys(), "dining": {"restaurant"}}.get(kind, set())
        if (kind and expected & requested and len(floors) == 1 and simple_venue_lookup(previous)
                and not complex_request(previous) and not self._floor_allowed(previous, requested)):
            return clarify(kind, lang, floors, self.knowledge.venues[kind])
        return None

    def allows_other_motion(self, text: str, call: ToolCall) -> bool:
        if call.name in ("cancel_guide", "pause_guide", "resume_guide"):
            # Only a local command may change or release an existing route.
            return False
        if call.name != "perform_gesture":
            return True
        gid = call.arguments.get("gesture_id")
        if not isinstance(gid, str) or gid not in GESTURE_RESOURCES:
            return False
        if any(p.search(text) for p in self._negation_res + self._quote_res):
            return False
        return bool(_GESTURE_TRIGGER_RE.search(text))

    def allows_navigation(self, text: str, call: ToolCall) -> bool:
        """Validate the actual plan, even when a model ignores the tool schema or adds a stop."""
        if call.name != "guide_to":
            return False
        stops = [call.arguments.get("poi_id")]
        if any(not isinstance(p, str) or p not in self._guidable for p in stops):
            return False
        lower = text.lower()
        if (navigation_question(text) or "想知道" in text
                or any(p.search(text) for p in self._negation_res + self._quote_res + self._multi_stop_res)
                or any(_matches_alias(lower, a) for a in self._info_only_aliases)
                or self._hits_phonetic_info_only(text) or self._ambiguous_venue(text)
                or not self._floor_allowed(text, set(stops))):
            return False
        if not (any(p.search(text) for p in self._guide_action_res + self._guide_wish_res + self._guide_short_wish_res)
                or re.search(r"先去|领我|带我|陪我|escort me|一緒に行|案内して|같이 가|안내해", lower)):
            return False
        named = self._named_targets(text)
        if "welcome_origin" in named and len(named) > 1:
            return False
        if re.search(r"柜台|レセプション|안내 데스크", text):
            named.add("front_desk")
        if stops[0] == "restaurant":
            route = self.dining.match(text, detect_language(text))
            return bool(route and route.intent == "guide" and route.poi_id == "restaurant")
        if stops[0] == "welcome_origin" and not self._is_lobby_escort(text):
            return False
        return set(stops) == self._disambiguate_pois(named, lower)

    def needs_navigation_review(self, text: str) -> bool:
        """Delay speech on sensitive turns until any proposed tool plan has been checked."""
        return bool(venue_category(text) or self._meeting_candidate(text) or floors_in(text) or self._named_targets(text)
                    or self._hit_guardrails(text, text.lower()) or _GESTURE_TRIGGER_RE.search(text) or re.search(
                        r"领我|带我|陪我|柜台|一緒に行|안내|같이 가|guide me|take me|escort me", text, re.I,
                    ))

    def match(
        self,
        text: str,
        *,
        session_id: str = "default",
        now: float | None = None,
        is_navigating: bool = False,
        has_active_nav: bool | None = None,
        previous: str = "",
        revision: str | None = None,
        offer_delivery: object | None = None,
        captured_at: float | None = None,
    ) -> FastMatchResult | None:
        result = self._match_impl(
            text,
            session_id=session_id,
            now=now,
            is_navigating=is_navigating,
            has_active_nav=has_active_nav,
            mutate=True,
            previous=previous,
            revision=revision,
            captured_at=captured_at,
        )
        if result and result.intent == "guide_offer" and result.poi_id:
            self.set_pending_guide(session_id, result.poi_id, now=now, dining_id=result.dining_id,
                                   revision=revision, awaiting_delivery=offer_delivery, return_origin=result.return_origin)
        return result

    def _match_impl(
        self,
        text: str,
        *,
        session_id: str,
        now: float | None,
        is_navigating: bool,
        has_active_nav: bool | None,
        mutate: bool,
        previous: str = "",
        revision: str | None = None,
        captured_at: float | None = None,
    ) -> FastMatchResult | None:
        cleaned = (text or "").strip()
        lang = detect_language(cleaned)
        if is_spurious_asr_fragment(cleaned, self._noise_res):
            return FastMatchResult(intent="noise", reply="", lang=lang)

        active_nav = is_navigating if has_active_nav is None else bool(has_active_nav)
        if urgent := emergency(cleaned, lang):
            if mutate:
                self.pop_pending_guide(session_id, now=now)
            return urgent

        if action := self.navigation_control(cleaned, active=active_nav):
            if mutate:
                self.pop_pending_guide(session_id, now=now)
            return FastMatchResult(intent=action, reply=self.nav_cancel_reply(action, lang), lang=lang)

        # 2. Pending 20s confirmation for a single offered 1F destination (or welcome_origin return).
        # Atomically consume an offer on the next substantive utterance, including a topic change.
        pending = self._take_pending_guide(session_id, now, captured_at) if mutate else None
        if pending and pending.revision == revision and self.is_guide_confirmation(cleaned):
            if pending.return_origin and re.search(r"带我|领我|带路|案内|안내", cleaned):
                # “好的，带我过去” corrects the assumption that the robot should go alone.
                return FastMatchResult("guide_offer", self._escort_back_confirm_replies[lang], lang,
                                       poi_id="welcome_origin")
            if pending.dining_id:
                return self.dining.response(pending.dining_id, lang, offer=False)
            return FastMatchResult(
                intent="guide",
                poi_id=pending.poi_id,
                reply=(self._return_origin_replies[lang] if pending.return_origin
                       else self._guide_reply(pending.poi_id, lang)),
                return_origin=pending.return_origin,
                lang=lang,
            )

        text_lower = cleaned.lower()
        if ("self_checkin" in self._guidable and not active_nav
                and any(p.fullmatch(text_lower.strip(" 。.!！?？")) for p in self._checkin_wish_res)):
            return FastMatchResult("guide_offer", self.location_offer_reply("self_checkin", lang), lang,
                                   poi_id="self_checkin")

        # Full-source questions can contain two clauses or words such as "拒绝".
        # An unrelated clause cannot match a partial question or suppress an emergency.
        row = self.knowledge.lookup(cleaned) if lang == "zh" else None
        if row in (50, 52):
            return emergency(cleaned, lang, row)
        if lang != "zh" and (translated := self.knowledge.translated_lookup(cleaned, lang)):
            row, reply = translated
            return FastMatchResult("faq", reply, lang, faq_id=f"faq_{row:03}")
        if row:
            fid = "breakfast_hours" if row == 55 else f"faq_{row:03}"
            if row == 64:
                return FastMatchResult("guide_offer", self.location_offer_reply("ballroom", lang),
                                       lang, poi_id="ballroom", faq_id=fid)
            return FastMatchResult("faq", protected_answer(row, self.knowledge.answers[row]), lang, faq_id=fid)
        if faq := self._project_faq(cleaned, lang):
            return faq

        # 3. Strict safety guardrails: let Slow Channel handle complex/negated/non-1F text.
        if any(p.search(cleaned) for p in self._negation_res + self._quote_res):
            return None
        # These full-utterance rules include the wake word and polite question forms.
        # Never let a “take me back” request fall through to an immediate departure.
        if self.is_escort_back_command(cleaned):
            return FastMatchResult("guide_offer", self._escort_back_confirm_replies[lang], lang,
                                   poi_id="welcome_origin")
        if "welcome_origin" in self._guidable and self._matches_origin_request(cleaned, self._return_origin_res):
            return FastMatchResult(
                "guide" if is_navigating else "guide_offer",
                self._return_origin_replies[lang] if is_navigating else self.return_origin_confirm_reply(lang),
                lang, poi_id="welcome_origin", return_origin=True,
            )
        named = self._named_targets(cleaned)
        if (any(p.search(cleaned) for p in self._destination_res)
                or (len(named) > 1 and not navigation_question(cleaned)
                    and (re.search(r"先去|再去|再到|然后去|再带|还要去|也去|\bthen\b|次に|그다음", cleaned, re.I)
                         or "welcome_origin" in named and re.search(r"和|跟|与|及|、|还有", cleaned)))):
            if mutate:
                self.pop_pending_guide(session_id, now=now)
            return FastMatchResult(intent="clarify", reply=self.destination_question(lang), lang=lang)
        if variant := self._meeting_candidate(cleaned):
            return self._verify_meeting_name(cleaned, variant, previous)
        if dining := self.dining.match(cleaned, lang, previous):
            if dining.poi_id and dining.poi_id not in self._guidable:
                return None
            return dining
        # An unmatched restaurant phrase can name an entirely different venue.
        # Do not retry it as a substring match on “西餐厅” or “嘉咖啡”.
        if "restaurant" in named:
            return None
        if complex_request(cleaned):
            return None
        floors = floors_in(cleaned)
        if self._hit_guardrails(cleaned, text_lower):
            return None
        if kind := self._ambiguous_venue(cleaned):
            if (len(floors) > 1 or -1 in floors or named - {"welcome_origin"}
                    or not simple_venue_lookup(cleaned)):
                return None
            return clarify(kind, lang, floors, self.knowledge.venues[kind])
        if "想知道" in cleaned or not self._floor_allowed(cleaned, named):
            return None

        # 4. Location inquiry on a single 1F guidable POI runs BEFORE guide action
        # ("我想去洗手间在哪里" offers guidance without premature physical walk-off).
        if (
            len(cleaned) <= 32
            and not _MULTI_QUESTION_RE.search(cleaned)
            and any(pat.search(cleaned) for pat in self._location_inquiry_res)
        ):
            pois = self._matched_guide_pois(text_lower, cleaned)
            if len(pois) == 1:
                poi_id = next(iter(pois))
                return FastMatchResult(
                    intent="guide_offer",
                    poi_id=poi_id,
                    reply=self.location_offer_reply(poi_id, lang),
                    lang=lang,
                )

        # 4b. Explicit 1F guide request (strong action verb, declarative wish, or bounded short <去|到><POI> -> immediate departure).
        is_action_or_wish = any(pat.search(cleaned) for pat in self._guide_action_res) or self._is_declarative_guide_wish(cleaned)
        if is_action_or_wish:
            pois = self._matched_guide_pois(text_lower, cleaned)
            if len(pois) == 1:
                poi_id = next(iter(pois))
                if poi_id == "welcome_origin" and not self._is_lobby_escort(cleaned):
                    return None
                if mutate:
                    self.pop_pending_guide(session_id, now=now)
                return FastMatchResult(
                    intent="guide",
                    poi_id=poi_id,
                    reply=self._guide_reply(poi_id, lang),
                    lang=lang,
                )
            # Ambiguous or multi-POI guide request goes to Slow Channel.
            return None

        short_pois = self._match_short_guide_wish(cleaned)
        if len(short_pois) == 1:
            poi_id = next(iter(short_pois))
            if poi_id == "welcome_origin" and not self._is_lobby_escort(cleaned):
                return None
            if mutate:
                self.pop_pending_guide(session_id, now=now)
            return FastMatchResult(
                intent="guide",
                poi_id=poi_id,
                reply=self._guide_reply(poi_id, lang),
                lang=lang,
            )

        # 5. Explicit gesture / dance request (keep short/direct so compound sentences go to LLM).
        if len(cleaned) <= 14 and not re.search(r"[，,；;。？?]", cleaned):
            for gesture in self._gestures:
                gid = str(gesture.get("id") or "")
                triggers = gesture.get("triggers") or []
                if gid and any(_matches_alias(text_lower, str(t)) for t in triggers):
                    replies = gesture.get("replies") or {}
                    reply = replies.get(lang) or replies.get("zh") or ""
                    return FastMatchResult(intent="gesture", gesture_id=gid, reply=reply, lang=lang)

        return None
