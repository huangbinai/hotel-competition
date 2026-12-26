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

from .asr_corrector import compile_patterns, is_noise_fragment
from .models import FastMatchResult, detect_language


_MULTI_QUESTION_RE = re.compile(r"[?？].*[?？]")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_HANGUL_RE = re.compile(r"[\uac00-\ud7af]")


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
        for action in ("cancel_return", "stop_hold", "stop_speech"):
            block = nav_cancel.get(action) or {}
            replies = dict(block.get("replies") or {})
            self._nav_cancel_replies[action] = replies
            self._nav_cancel_rules.append(
                (action, compile_patterns(block.get("patterns", [])), replies)
            )

        guide_cfg = intents.get("guide") or {}
        self._guide_action_res = compile_patterns((guide_cfg.get("action_patterns") or {}).values())
        self._return_origin_res = compile_patterns(guide_cfg.get("return_origin_patterns", []))
        self._confirm_res = compile_patterns(guide_cfg.get("confirm_positive_patterns", []))
        self._departure_replies: dict[str, dict[str, str]] = {
            str(k): dict(v) for k, v in (guide_cfg.get("departure_replies") or {}).items()
        }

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
        poi = self._pois_by_id.get(poi_id, {})
        if lang == "en":
            return str(poi.get("name_en") or poi_id)
        if lang in ("ja", "ko"):
            script_re = _KANA_RE if lang == "ja" else _HANGUL_RE
            for trig in list(poi.get("guide_targets") or []) + list(poi.get("voice_triggers") or []):
                if isinstance(trig, str) and script_re.search(trig):
                    return trig
            return str(poi.get("name_en") or poi_id)
        return str(poi.get("name_zh") or poi_id)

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

    def is_interrupt_command(self, text: str) -> bool:
        """Return True if text is a stop/cancel command that must bypass echo-guard."""
        cleaned = (text or "").strip()
        if not cleaned:
            return False
        for _action, patterns, _replies in self._nav_cancel_rules:
            if any(pat.search(cleaned) for pat in patterns):
                return True
        return False

    def _hit_guardrails(self, text: str, text_lower: str) -> bool:
        if any(pat.search(text) for pat in self._negation_res):
            return True
        if any(pat.search(text) for pat in self._quote_res):
            return True
        if any(pat.search(text) for pat in self._multi_stop_res):
            return True
        if any(_matches_alias(text_lower, alias) for alias in self._info_only_aliases):
            return True
        return False

    def _matched_guide_pois(self, text_lower: str) -> set[str]:
        matched: set[str] = set()
        for alias, pid in self._guide_aliases:
            if _matches_alias(text_lower, alias):
                matched.add(pid)
        # Disambiguate colocated parent when guest specifically asks for luggage/restaurant.
        if "luggage" in matched and "front_desk" in matched:
            matched.discard("front_desk")
        if "restaurant" in matched and "elevator" in matched:
            matched.discard("elevator")
        return matched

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
    ) -> FastMatchResult | None:
        cleaned = (text or "").strip()
        lang = detect_language(cleaned)
        if is_noise_fragment(cleaned, self._noise_res):
            return FastMatchResult(intent="noise", reply="", lang=lang)

        # 1. Stop / cancel always runs before guardrails so guests can interrupt safely.
        for action, patterns, replies in self._nav_cancel_rules:
            if any(pat.search(cleaned) for pat in patterns):
                self.pop_pending_guide(session_id, now=now)
                reply = replies.get(lang) or replies.get("zh") or ""
                return FastMatchResult(intent=action, reply=reply, lang=lang)

        # 2. Pending 20s confirmation for a single offered 1F destination.
        pending_poi = self._peek_pending_guide(session_id, now=now)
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
            if pending_poi and any(pat.search(cleaned) for pat in self._negation_res):
                self.pop_pending_guide(session_id, now=now)
            return None

        # 3b. Explicit return-to-origin command ("回迎宾原点", "归位", "return to welcome origin", etc.).
        if any(pat.search(cleaned) for pat in self._return_origin_res):
            self.pop_pending_guide(session_id, now=now)
            return FastMatchResult(
                intent="guide",
                poi_id="welcome_origin",
                reply=self._guide_reply("welcome_origin", lang),
                lang=lang,
            )

        # 4. Explicit 1F guide request (strong action verb + exactly 1 guidable POI).
        if any(pat.search(cleaned) for pat in self._guide_action_res):
            pois = self._matched_guide_pois(text_lower)
            if len(pois) == 1:
                poi_id = next(iter(pois))
                self.pop_pending_guide(session_id, now=now)
                return FastMatchResult(
                    intent="guide",
                    poi_id=poi_id,
                    reply=self._guide_reply(poi_id, lang),
                    lang=lang,
                )
            # Ambiguous or multi-POI guide request goes to Slow Channel.
            return None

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
