"""Declarative Fast Channel backed by config/fast_intents.yaml and config/pois.json.

Handles high-confidence deterministic intents in <50ms without invoking the LLM.
Strict guardrails ensure negated, quoted, multi-stop, compound, or non-1F queries
always fall through safely to the Slow Channel LLM.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import threading
import time
from typing import Any

import yaml

from ..robot.service import arrival_prompt_text, localized_poi_name
from .asr_corrector import compile_patterns, is_spurious_asr_fragment, resolve_phonetic_poi_alias
from .models import FastMatchResult, detect_language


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
    r"|.*(?:别讲.{0,8}了|停止播报).*"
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

_SHORT_WISH_TRAIL_RE = re.compile(r"[吧呀啊啦呢\s。！!.]+$")
_SHORT_WISH_BAD_PREFIX_RE = re.compile(r"^(?:不|没|过|了|着|完|哪|怎么|什么|几|谁|别)")

_ALREADY_HERE_REPLIES: dict[str, dict[str, str]] = {
    "luggage": {
        "zh": "我们已经在前台这里了，行李寄存可直接请前台工作人员为您办理。",
        "en": "We are already at the front desk—our staff here will be happy to store your luggage.",
        "ja": "すでにフロントに到着しております。お荷物のお預かりはこちらのスタッフにお申し付けください。",
        "ko": "이미 프런트에 도착해 있습니다. 수하물 보관은 이곳 직원에게 바로 요청하시면 됩니다.",
    },
    "default": {
        "zh": "我们已经在{name}这里了，您可以直接办理或使用，有需要随时叫我。",
        "en": "We are already right here at the {name}. Let me know anytime if you need anything else.",
        "ja": "すでに{name}に到着しております。ご用がございましたらいつでもお声がけください。",
        "ko": "이미 {name}에 도착해 있습니다. 추가로 도움이 필요하시면 언제든 불러 주세요.",
    },
}


def _matches_alias(text_lower: str, alias: str) -> bool:
    token = alias.strip().lower()
    if not token:
        return False
    # ASCII aliases use word boundaries so "hi" or "wc" never matches inside words.
    if token.isascii() and token.replace("-", "").replace(" ", "").isalnum():
        pattern = re.compile(rf"(?<![a-z0-9]){re.escape(token)}(?![a-z0-9])", re.IGNORECASE)
        return bool(pattern.search(text_lower))
    return token in text_lower


class FastChannel:
    """High-confidence rule matcher with 20s pending guide confirmation memory."""

    def __init__(self, intents: dict[str, Any], poi_catalog: dict[str, Any]) -> None:
        self._intents = intents
        self._pois = [p for p in poi_catalog.get("pois", []) if isinstance(p, dict)]
        self._pois_by_id = {str(p["poi_id"]): p for p in self._pois if p.get("poi_id")}
        self._pending_ttl = float(intents.get("pending_confirm_ttl_sec", 20.0))
        self._pending_guides: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

        self._noise_res = compile_patterns(intents.get("noise_patterns", []))
        guardrails = intents.get("guardrails") or {}
        self._negation_res = compile_patterns(guardrails.get("negation_patterns", []))
        self._quote_res = compile_patterns(guardrails.get("quote_patterns", []))
        self._multi_stop_res = compile_patterns(guardrails.get("multi_stop_patterns", []))
        self._faq_exclude_res = compile_patterns(intents.get("faq_exclude_patterns", []))

        nav_cancel = intents.get("nav_cancel") or {}
        self._nav_cancel_rules: list[tuple[str, list[re.Pattern[str]], dict[str, str]]] = []
        self._nav_cancel_replies: dict[str, dict[str, str]] = {}
        self._stop_speech_res: list[re.Pattern[str]] = []
        for action in ("cancel_return", "stop_hold", "stop_speech"):
            block = nav_cancel.get(action) or {}
            replies = dict(block.get("replies") or {})
            pats = compile_patterns(block.get("patterns", []))
            self._nav_cancel_replies[action] = replies
            self._nav_cancel_rules.append((action, pats, replies))
            if action == "stop_speech":
                self._stop_speech_res = pats

        guide_cfg = intents.get("guide") or {}
        self._guide_action_res = compile_patterns((guide_cfg.get("action_patterns") or {}).values())
        self._guide_wish_res = compile_patterns((guide_cfg.get("wish_patterns") or {}).values())
        self._guide_short_wish_res = compile_patterns((guide_cfg.get("short_wish_patterns") or {}).values())
        self._location_inquiry_res = compile_patterns((guide_cfg.get("location_inquiry_patterns") or {}).values())
        self._return_origin_res = compile_patterns(guide_cfg.get("return_origin_patterns", []))
        self._confirm_res = compile_patterns(guide_cfg.get("confirm_positive_patterns", []))
        self._departure_replies: dict[str, dict[str, str]] = {
            str(k): dict(v) for k, v in (guide_cfg.get("departure_replies") or {}).items()
        }
        self._location_offer_replies: dict[str, dict[str, str]] = {
            str(k): dict(v) for k, v in (guide_cfg.get("location_offer_replies") or {}).items()
        }
        self._return_origin_confirm_replies: dict[str, str] = dict(
            guide_cfg.get("return_origin_confirm_replies") or {}
        )

        tour_cfg = intents.get("guide_tour") or {}
        self._guide_tour_res = compile_patterns(tour_cfg.get("patterns", []))
        raw_tour_stops = [
            str(p).strip()
            for p in (tour_cfg.get("default_stops") or [])
            if isinstance(p, str) and p.strip()
        ]
        self._guide_tour_stops: tuple[str, ...] = tuple(
            p for p in raw_tour_stops if p in self._pois_by_id and p != "charging_station"
        ) or ("front_desk", "self_checkin", "ballroom", "elevator", "restroom")
        self._guide_tour_replies: dict[str, str] = dict(tour_cfg.get("replies") or {})

        self._info_only_aliases: list[str] = []
        for item in poi_catalog.get("information_only", []):
            if isinstance(item, dict):
                for alias in item.get("aliases", []):
                    if isinstance(alias, str) and alias.strip():
                        self._info_only_aliases.append(alias.strip())

        self._guide_aliases: list[tuple[str, str]] = []
        for poi in self._pois:
            pid = str(poi.get("poi_id") or "")
            if not pid or pid == "charging_station":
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

        self._gestures = list(intents.get("gestures") or [])
        self._gestures_by_id = {
            str(g.get("id")): dict(g.get("replies") or {})
            for g in self._gestures
            if isinstance(g, dict) and g.get("id")
        }
        self._faqs = list(intents.get("faqs") or [])

    @classmethod
    def from_files(cls, intents_path: Path | str, pois_path: Path | str) -> "FastChannel":
        intents = yaml.safe_load(Path(intents_path).read_text(encoding="utf-8")) or {}
        pois = json.loads(Path(pois_path).read_text(encoding="utf-8"))
        return cls(intents, pois)

    def set_pending_guide(self, session_id: str, poi_id: str, *, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            self._pending_guides[session_id] = (poi_id, ts + self._pending_ttl)

    def pop_pending_guide(self, session_id: str, *, now: float | None = None) -> str | None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            entry = self._pending_guides.get(session_id)
            if not entry:
                return None
            poi_id, expires_at = entry
            if ts > expires_at:
                self._pending_guides.pop(session_id, None)
                return None
            self._pending_guides.pop(session_id, None)
            return poi_id

    def _peek_pending_guide(self, session_id: str, *, now: float | None = None) -> str | None:
        ts = time.monotonic() if now is None else now
        with self._lock:
            entry = self._pending_guides.get(session_id)
            if not entry:
                return None
            poi_id, expires_at = entry
            if ts > expires_at:
                self._pending_guides.pop(session_id, None)
                return None
            return poi_id

    def _localized_poi_name(self, poi_id: str, lang: str) -> str:
        return localized_poi_name(self._pois_by_id.get(poi_id), poi_id, lang)

    def guide_reply(self, poi_id: str, lang: str) -> str:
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

    def guide_tour_reply(self, poi_ids: tuple[str, ...] | list[str], lang: str) -> str:
        norm_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        stops = tuple(p for p in poi_ids if isinstance(p, str) and p.strip())
        if stops == self._guide_tour_stops and self._guide_tour_replies:
            reply = self._guide_tour_replies.get(norm_lang) or self._guide_tour_replies.get("zh")
            if reply:
                return reply
        if len(stops) == 1:
            return self.guide_reply(stops[0], norm_lang)
        names = [self._localized_poi_name(pid, norm_lang) for pid in stops]
        if norm_lang == "en":
            return f"Okay, I will guide you sequentially to {', '.join(names)}. Please follow me."
        if norm_lang == "ja":
            return f"承知いたしました。{'、'.join(names)}の順にご案内いたします。どうぞお越しください。"
        if norm_lang == "ko":
            return f"알겠습니다. {', '.join(names)} 순서로 안내해 드리겠습니다. 따라오세요."
        return f"好的，我带您依次前往{'、'.join(names)}，请随我来。"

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
            or "需要我返回迎宾原点吗？确认请说好的。"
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

    def is_interrupt_command(self, text: str) -> bool:
        """Non-consuming check: True if text is a stop/cancel command that must bypass echo/moving guards."""
        cleaned = (text or "").strip()
        if not cleaned:
            return False
        for _action, patterns, _replies in self._nav_cancel_rules:
            if any(pat.search(cleaned) for pat in patterns):
                return True
        return False

    def is_stop_speech_command(
        self,
        text: str,
        *,
        is_navigating: bool = False,
        has_active_nav: bool | None = None,
    ) -> bool:
        """Non-consuming check: True if text should interrupt speech only (without needing nav cancel)."""
        cleaned = (text or "").strip()
        if not cleaned:
            return False
        if not any(pat.search(cleaned) for pat in self._stop_speech_res):
            return False
        active_nav = is_navigating if has_active_nav is None else bool(has_active_nav)
        if not active_nav:
            return True
        return self._is_speech_only_stop(cleaned)

    def _is_speech_only_stop(self, cleaned: str) -> bool:
        return bool(_SPEECH_ONLY_STOP_RE.match(cleaned))

    def is_explicit_guide_command(self, text: str) -> bool:
        """Pure non-consuming check: True if text is an explicit guide/guide_tour command."""
        res = self._match_impl(
            text,
            session_id="__guide_probe__",
            now=None,
            is_navigating=False,
            has_active_nav=None,
            mutate=False,
        )
        return res is not None and res.intent in ("guide", "guide_tour")

    def is_return_origin_command(self, text: str) -> bool:
        """Pure non-consuming check: True if text is a non-negated return-to-origin command."""
        cleaned = (text or "").strip()
        if not cleaned or is_spurious_asr_fragment(cleaned, self._noise_res):
            return False
        if self.is_interrupt_command(cleaned):
            return False
        if self._hit_guardrails(cleaned, cleaned.lower()):
            return False
        return any(pat.search(cleaned) for pat in self._return_origin_res)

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

        text_lower = cleaned.lower()

        # 1. Guide action (including clipped "带我去。") / wish / short <去|到><POI> / location inquiry / return-origin / guide_tour.
        if any(pat.search(cleaned) for pat in self._return_origin_res):
            return True
        if any(pat.search(cleaned) for pat in self._guide_tour_res) and not self._hit_guardrails(cleaned, text_lower):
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
        if self._is_faq_eligible(cleaned):
            for faq in self._faqs:
                fid = str(faq.get("id") or "")
                triggers = faq.get("triggers") or []
                if fid and any(_matches_alias(text_lower, str(t)) for t in triggers):
                    return True

        # 3. Explicit greeting / call-out.
        if _GREETING_CALLOUT_RE.search(cleaned):
            return True

        cjk_count = len(_CJK_ALL_RE.findall(stripped))
        latin_words = len(_LATIN_WORD_RE.findall(stripped))

        # 4. Question cue with >=3 non-punct CJK chars or >=2 Latin words.
        if _QUESTION_CUE_RE.search(cleaned) and (cjk_count >= 3 or latin_words >= 2):
            return True

        # 5. Substantive sentence: >=4 non-punct CJK chars or >=2 Latin words.
        if cjk_count >= 4 or latin_words >= 2:
            return True

        return False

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

    def already_here_reply(self, poi_id: str, lang: str) -> str:
        """Natural 4-language reply when robot is already dwelling at the requested (or colocated) POI."""
        norm_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        if poi_id in ("elevator", "restaurant", "restroom"):
            return arrival_prompt_text(poi_id, norm_lang, self._pois_by_id)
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
        return self._disambiguate_pois(matched, text_lower)

    def _is_faq_eligible(self, cleaned: str) -> bool:
        if len(cleaned) > 30:
            return False
        if _MULTI_QUESTION_RE.search(cleaned):
            return False
        if any(pat.search(cleaned) for pat in self._faq_exclude_res):
            return False
        return True

    def match(
        self,
        text: str,
        *,
        session_id: str = "default",
        now: float | None = None,
        is_navigating: bool = False,
        has_active_nav: bool | None = None,
    ) -> FastMatchResult | None:
        return self._match_impl(
            text,
            session_id=session_id,
            now=now,
            is_navigating=is_navigating,
            has_active_nav=has_active_nav,
            mutate=True,
        )

    def _match_impl(
        self,
        text: str,
        *,
        session_id: str,
        now: float | None,
        is_navigating: bool,
        has_active_nav: bool | None,
        mutate: bool,
    ) -> FastMatchResult | None:
        cleaned = (text or "").strip()
        lang = detect_language(cleaned)
        if is_spurious_asr_fragment(cleaned, self._noise_res):
            return FastMatchResult(intent="noise", reply="", lang=lang)

        active_nav = is_navigating if has_active_nav is None else bool(has_active_nav)

        # 1. Stop / cancel always runs before guardrails so guests can interrupt safely.
        for action, patterns, replies in self._nav_cancel_rules:
            if any(pat.search(cleaned) for pat in patterns):
                if mutate:
                    self.pop_pending_guide(session_id, now=now)
                if action == "stop_speech" and active_nav:
                    if self._is_speech_only_stop(cleaned):
                        reply = replies.get(lang) or replies.get("zh") or ""
                        return FastMatchResult(intent="stop_speech", reply=reply, lang=lang)
                    if _BARE_HOLD_STOP_RE.match(cleaned):
                        return FastMatchResult(
                            intent="stop_hold",
                            reply=self.nav_cancel_reply("stop_hold", lang),
                            lang=lang,
                        )
                    return FastMatchResult(
                        intent="cancel_return",
                        reply=self.nav_cancel_reply("cancel_return", lang),
                        lang=lang,
                    )
                reply = replies.get(lang) or replies.get("zh") or ""
                return FastMatchResult(intent=action, reply=reply, lang=lang)

        # 2. Pending 20s confirmation for a single offered 1F destination (or welcome_origin return).
        pending_poi = self._peek_pending_guide(session_id, now=now) if mutate else None
        if pending_poi and any(pat.search(cleaned) for pat in self._confirm_res):
            self.pop_pending_guide(session_id, now=now)
            return FastMatchResult(
                intent="guide",
                poi_id=pending_poi,
                reply=self._guide_reply(pending_poi, lang),
                lang=lang,
            )

        text_lower = cleaned.lower()

        # 3. Strict safety guardrails: let Slow Channel handle complex/negated/non-1F text.
        if self._hit_guardrails(cleaned, text_lower):
            if mutate and pending_poi and any(pat.search(cleaned) for pat in self._negation_res):
                self.pop_pending_guide(session_id, now=now)
            return None

        # 3b. Return-to-origin command ("回迎宾原点", "归位", "return to welcome origin", etc.).
        # When robot is idle, ask 20s confirmation to prevent accidental lobby walk-offs.
        if any(pat.search(cleaned) for pat in self._return_origin_res):
            if is_navigating:
                if mutate:
                    self.pop_pending_guide(session_id, now=now)
                return FastMatchResult(
                    intent="guide",
                    poi_id="welcome_origin",
                    reply=self._guide_reply("welcome_origin", lang),
                    lang=lang,
                )
            if mutate:
                self.set_pending_guide(session_id, "welcome_origin", now=now)
            return FastMatchResult(
                intent="guide_offer",
                poi_id="welcome_origin",
                reply=self.return_origin_confirm_reply(lang),
                lang=lang,
            )

        # 3c. Explicit whole-lobby multi-point tour request.
        if any(pat.search(cleaned) for pat in self._guide_tour_res):
            if mutate:
                self.pop_pending_guide(session_id, now=now)
            stops = self._guide_tour_stops
            return FastMatchResult(
                intent="guide_tour",
                poi_id=stops[0] if stops else None,
                poi_ids=stops,
                reply=self.guide_tour_reply(stops, lang),
                lang=lang,
            )

        # 4. Location inquiry on a single 1F guidable POI runs BEFORE guide action
        # ("我想去洗手间在哪里" offers guidance without premature physical walk-off).
        if (
            len(cleaned) <= 32
            and not _MULTI_QUESTION_RE.search(cleaned)
            and any(pat.search(cleaned) for pat in self._location_inquiry_res)
        ):
            pois = self._matched_guide_pois(text_lower, cleaned)
            pois.discard("welcome_origin")
            if len(pois) == 1:
                poi_id = next(iter(pois))
                if mutate:
                    self.set_pending_guide(session_id, poi_id, now=now)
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

        # 6. High-confidence deterministic FAQs (guarded against compound/unanswered-aspect queries).
        if self._is_faq_eligible(cleaned):
            for faq in self._faqs:
                fid = str(faq.get("id") or "")
                triggers = faq.get("triggers") or []
                if fid and any(_matches_alias(text_lower, str(t)) for t in triggers):
                    replies = faq.get("replies") or {}
                    reply = replies.get(lang) or replies.get("zh") or ""
                    return FastMatchResult(intent="faq", faq_id=fid, reply=reply, lang=lang)

        return None
