"""Minimal script-based language detection and per-turn language lock directive.

Safety, allergy, and delivery-privacy rules now live directly in
config/hotel_knowledge_full.md for pure-cloud CAG. Stdlib only, zero I/O.
"""

from __future__ import annotations

import re
import unicodedata


def detect_policy_language(text: str) -> str:
    """Match metrics_logger.detect_language without importing extra modules."""
    if re.search(r"[\u3040-\u30ff]", text):
        return "ja"
    if re.search(r"[\uac00-\ud7af]", text):
        return "ko"
    if re.search(r"[\u4e00-\u9fff]", text):
        return "zh"
    if re.search(r"[A-Za-z]", text):
        return "en"
    return "zh"


def build_language_lock_directive(text: str) -> str:
    """Return a concise single-line language lock matched to the guest's script."""
    lang = detect_policy_language(unicodedata.normalize("NFKC", text))
    if lang == "ko":
        return "【本轮语种：한국어】只用韩语自然回答，严禁出现日语假名或汉字；历史对话仅作理解，不沿用其中语种。"
    if lang == "ja":
        return "【本轮语种：日本語】自然な日本語（常用漢字とひらがな・カタカナ）で丁寧に回答してください。時間は「7時から10時まで」「10時30分」のように日本語で表記し、中国語の地名・施設名のみカタカナ（例：ジア・カフェ、ユンハー）を使用してください。歴史会話は理解のみに使い、言語を引き継がないでください。"
    if lang == "en":
        return "【本轮语种：English】Reply strictly in natural English（只用英语回答）; ignore languages in history."
    return "【本轮语种：中文】只用中文自然口语回答；历史对话仅作理解，不沿用其中语种。"
