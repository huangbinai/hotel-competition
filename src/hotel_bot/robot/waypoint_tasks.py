"""Declarative, allow-listed arrival cues for user-created lobby waypoints."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any


def public_text(value: str, *, limit: int) -> str:
    # The dialogue package imports RobotService during application startup.
    from ..dialogue.privacy import private_text
    from ..programs.plan import safe_text

    clean = value.strip()
    if (len(clean) > limit or private_text(clean) != clean
            or any(ord(c) < 32 for c in clean)):
        raise ValueError(f"请使用不超过 {limit} 字的公共场所用语，勿填写姓名、房号或证件、电话等个人信息")
    return safe_text(clean, "点位内容", limit)


@dataclass(frozen=True)
class WaypointTask:
    speech: str = ""
    lang: str = "zh"
    expression: str = ""
    gesture: str = ""

    @classmethod
    def parse(cls, value: Any) -> WaypointTask | None:
        """None uses the standard arrival. An explicit empty task means silent arrival."""
        if value is None:
            return None
        from .service import GESTURE_CATALOG, HEAD_SCREEN_CATALOG

        if (not isinstance(value, dict) or set(value) - set(cls.__dataclass_fields__)
                or any(not isinstance(v, str) for v in value.values())):
            raise ValueError("空间任务仅支持播报、语言、表情和已登记的动作")
        task = cls(**value)
        if task.lang not in ("zh", "en", "ja", "ko"):
            raise ValueError("请选择中文、英语、日语或韩语")
        if task.expression and not any(
            item["asset_id"] == task.expression and item["asset_id"].startswith("hotel_expr_")
            for item in HEAD_SCREEN_CATALOG
        ):
            raise ValueError("请选择已登记的酒店表情")
        if task.gesture and not any(
            item["id"] == task.gesture and item["kind"] == "action" for item in GESTURE_CATALOG
        ):
            raise ValueError("请选择已登记的到点动作")
        return cls(public_text(task.speech, limit=160), task.lang, task.expression, task.gesture)

    @classmethod
    def normalized(cls, value: Any) -> dict[str, str] | None:
        task = cls.parse(value)
        return asdict(task) if task is not None else None
