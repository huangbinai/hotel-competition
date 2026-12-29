"""Only display a neutral greeting or a masked courtesy name in public views."""

from __future__ import annotations

import re
import unicodedata


def sanitize_guest_label(raw: str) -> str:
    text = unicodedata.normalize("NFKC", raw or "").strip()
    if text in {"宾客", "住客", "客人", "访客", "先生", "女士", "现场登记"}:
        return text
    # Preserve a single surname and an explicitly supplied title. Never infer gender.
    match = re.fullmatch(r"([\u3400-\u9fff])(?:[\u3400-\u9fff]{0,3})(先生|女士|小姐|\*)", text)
    if match:
        return "".join(match.groups())
    if re.fullmatch(r"[\u3400-\u9fff]{1,5}", text):
        return text[0] + "*"
    # Numbers, mixed scripts, arbitrary notes and foreign full names are not labels.
    return "宾客"


def sanitize_optional_guest_label(raw: str | None) -> str:
    """Return '' for blank room labels, otherwise apply lossy guest-label masking."""
    text = unicodedata.normalize("NFKC", raw or "").strip()
    if not text:
        return ""
    return sanitize_guest_label(text)
