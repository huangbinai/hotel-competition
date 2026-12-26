"""ASR proper-noun normalization and stray noise filtering."""

from __future__ import annotations

import json
from pathlib import Path
import re
from typing import Iterable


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


def is_noise_fragment(text: str, patterns: Iterable[re.Pattern[str]]) -> bool:
    cleaned = (text or "").strip()
    if not cleaned:
        return True
    return any(pat.search(cleaned) for pat in patterns)
