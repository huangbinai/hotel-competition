"""ASR proper-noun normalization, non-4-lang noise rejection, and stray fragment filtering."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Iterable


# Allowed scripts: zh (CJK), en (ASCII Latin + common hotel accented loanwords), ja (Kana), ko (Hangul).
_DISALLOWED_SCRIPT_RE = re.compile(
    r"["
    r"\u0400-\u04ff"  # Cyrillic
    r"\u0590-\u05ff"  # Hebrew
    r"\u0600-\u06ff"  # Arabic
    r"\u0900-\u097f"  # Devanagari
    r"\u0e00-\u0e7f"  # Thai
    r"\u1000-\u109f"  # Myanmar
    r"\u0370-\u03ff"  # Greek
    r"¡¿"
    r"]"
)
_ACCENTED_LATIN_RE = re.compile(r"[\u00c0-\u024f\u1e00-\u1eff]")
_ALLOWED_ACCENTED_WORDS = frozenset({"café", "cafe", "entrée", "entree", "résumé", "resume", "naïve", "touché"})
_ACCENTED_WORD_RE = re.compile(r"[A-Za-z\u00c0-\u024f\u1e00-\u1eff]+")
_PUNCT_ONLY_RE = re.compile(
    r"^[\s.。!！?？,，、;；:：…·\-—~～()（）\[\]【】\"'“”‘’/\\|_*#@]+$"
)
_FOREIGN_FILLER_RE = re.compile(
    r"^\s*[!！¡¿]*\s*(?:chau|chao|ciao|hola|gracias|por\s+favor|merci|bonjour|salut|danke|bitte|privet|spasibo)\s*[!！.。?？]*\s*$",
    re.IGNORECASE,
)


class AsrCorrector:
    """Replaces known hotel/local ASR homophone errors using longer matches first."""

    def __init__(self, replacements: list[tuple[str, str]] | None = None) -> None:
        pairs = list(replacements or [])
        pairs.sort(key=lambda item: len(item[0]), reverse=True)
        self._pairs = pairs

    @classmethod
    def from_file(cls, path: Path | str) -> "AsrCorrector":
        target = Path(path)
        if not target.is_file():
            return cls([])
        data = json.loads(target.read_text(encoding="utf-8"))
        pairs: list[tuple[str, str]] = []
        if isinstance(data, dict):
            for canonical, variants in data.items():
                if not isinstance(canonical, str) or not isinstance(variants, list):
                    continue
                for wrong in variants:
                    if isinstance(wrong, str) and wrong.strip() and wrong != canonical:
                        pairs.append((wrong.strip(), canonical))
        return cls(pairs)

    def normalize(self, text: str) -> str:
        out = (text or "").strip()
        for wrong, canonical in self._pairs:
            if wrong in out:
                out = out.replace(wrong, canonical)
        return out


def compile_patterns(patterns: Iterable[str]) -> list[re.Pattern[str]]:
    return [re.compile(p, re.IGNORECASE) for p in patterns if p]


def is_spurious_asr_fragment(
    text: str,
    patterns: Iterable[re.Pattern[str]] = (),
) -> bool:
    """Reject empty/punctuation-only input, non-4-lang scripts, stray accented hallucinations, and noise fillers.

    Pure non-consuming check safe to invoke BEFORE `on_asr_final` and BEFORE `DialogueEngine`.
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    if _PUNCT_ONLY_RE.fullmatch(cleaned):
        return True
    if _FOREIGN_FILLER_RE.fullmatch(cleaned):
        return True
    if _DISALLOWED_SCRIPT_RE.search(cleaned):
        return True
    if _ACCENTED_LATIN_RE.search(cleaned):
        # Allow accented characters ONLY when every accented token is an allowlisted English loanword.
        accented_tokens = [
            m.group(0).lower()
            for m in _ACCENTED_WORD_RE.finditer(cleaned)
            if _ACCENTED_LATIN_RE.search(m.group(0))
        ]
        if any(tok not in _ALLOWED_ACCENTED_WORDS for tok in accented_tokens):
            return True
    if any(pat.search(cleaned) for pat in patterns):
        return True
    return False


def is_noise_fragment(text: str, patterns: Iterable[re.Pattern[str]]) -> bool:
    return is_spurious_asr_fragment(text, patterns)
