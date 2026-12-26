"""Map Hub `ui_screen_action` events to A3-Ultra curved head-screen MP4 assets.

Dual-track friendly:
- When `HEAD_SCREEN_ENABLED=false` (default), `handle_screen_action()` is a no-op
  and `/hotel/screen` remains unchanged.
- `play_asset()` lets operators audition individual assets on the robot head screen
  before flipping the global switch.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import suppress
from typing import Any

logger = logging.getLogger(__name__)

VALID_EXPRESSIONS = (
    "neutral", "smile", "welcome", "happy", "love", "celebrate",
    "wink", "guiding", "listening", "farewell", "apology",
)
VALID_LANGS = ("zh", "en", "ja", "ko")

HEAD_SCREEN_CATALOG: tuple[dict[str, Any], ...] = (
    {"asset_id": "hotel_expr_neutral", "group": "酒店表情", "label_zh": "待机守候", "default_repeat": -1},
    {"asset_id": "hotel_expr_smile", "group": "酒店表情", "label_zh": "礼貌微笑", "default_repeat": -1},
    {"asset_id": "hotel_expr_welcome", "group": "酒店表情", "label_zh": "热情迎宾", "default_repeat": -1},
    {"asset_id": "hotel_expr_happy", "group": "酒店表情", "label_zh": "开心庆祝", "default_repeat": -1},
    {"asset_id": "hotel_expr_love", "group": "酒店表情", "label_zh": "比心祝福", "default_repeat": -1},
    {"asset_id": "hotel_expr_celebrate", "group": "酒店表情", "label_zh": "盛典欢呼", "default_repeat": -1},
    {"asset_id": "hotel_expr_wink", "group": "酒店表情", "label_zh": "俏皮眨眼", "default_repeat": -1},
    {"asset_id": "hotel_expr_guiding", "group": "酒店表情", "label_zh": "引导指路", "default_repeat": -1},
    {"asset_id": "hotel_expr_listening", "group": "酒店表情", "label_zh": "倾听专注", "default_repeat": -1},
    {"asset_id": "hotel_expr_farewell", "group": "酒店表情", "label_zh": "礼貌送别", "default_repeat": -1},
    {"asset_id": "hotel_expr_apology", "group": "酒店表情", "label_zh": "安抚致歉", "default_repeat": -1},
    {"asset_id": "hotel_photo_countdown_321", "group": "活动互动", "label_zh": "合影倒计时 3-2-1", "default_repeat": 1},
    {"asset_id": "hotel_ota_qr_zh", "group": "评价引导", "label_zh": "OTA 扫码（中文）", "default_repeat": -1},
    {"asset_id": "hotel_ota_qr_en", "group": "评价引导", "label_zh": "OTA 扫码（EN）", "default_repeat": -1},
    {"asset_id": "hotel_ota_qr_ja", "group": "评价引导", "label_zh": "OTA 扫码（JA）", "default_repeat": -1},
    {"asset_id": "hotel_ota_qr_ko", "group": "评价引导", "label_zh": "OTA 扫码（KO）", "default_repeat": -1},
    {"asset_id": "hotel_banner_welcome", "group": "主题横幅", "label_zh": "大堂迎宾主题屏", "default_repeat": -1},
    {"asset_id": "hotel_banner_wedding", "group": "主题横幅", "label_zh": "婚宴喜庆主题屏", "default_repeat": -1},
    {"asset_id": "hotel_banner_gala", "group": "主题横幅", "label_zh": "盛典年会主题屏", "default_repeat": -1},
    {"asset_id": "hotel_banner_festival", "group": "主题横幅", "label_zh": "佳节庆典主题屏", "default_repeat": -1},
    {"asset_id": "hotel_banner_clearance_warn", "group": "安全警示", "label_zh": "2米净空警示屏", "default_repeat": -1},
)
HEAD_SCREEN_MAP: dict[str, dict[str, Any]] = {item["asset_id"]: item for item in HEAD_SCREEN_CATALOG}


def map_screen_action_to_head_screen(
    payload: dict[str, Any],
    *,
    last_asset_id: str | None = None,
) -> dict[str, Any] | None:
    """Translate a `ui_screen_action` payload into a head-screen command dict, or None to skip."""
    action = str(payload.get("action") or "IDLE")
    try:
        raw_dur = float(payload.get("duration_sec") or 0.0)
    except (TypeError, ValueError):
        raw_dur = 0.0
    duration_sec = max(0.0, raw_dur)

    if action == "IDLE":
        return {"asset_id": "hotel_expr_neutral", "repeat": -1, "duration_sec": 0.0}

    if action == "SHOW_OTA_QR":
        lang = str(payload.get("lang") or "zh").lower()
        if lang not in VALID_LANGS:
            lang = "zh"
        return {
            "asset_id": f"hotel_ota_qr_{lang}",
            "repeat": -1,
            "duration_sec": max(5.0, duration_sec or 30.0),
        }

    if action == "SHOW_COUNTDOWN":
        try:
            countdown_sec = int(payload.get("countdown_sec") or 0)
        except (TypeError, ValueError):
            countdown_sec = 0
        # Avoid restarting the 5s 3-2-1-CHEESE video on tick 2 and 1.
        if last_asset_id == "hotel_photo_countdown_321" and 0 < countdown_sec < 3:
            return None
        return {"asset_id": "hotel_photo_countdown_321", "repeat": 1, "duration_sec": 5.0}

    if action == "SHOW_EVENT_BANNER":
        expr = str(payload.get("expression_id") or "").strip().lower()
        if expr in VALID_EXPRESSIONS:
            return {
                "asset_id": f"hotel_expr_{expr}",
                "repeat": -1,
                "duration_sec": max(1.0, duration_sec),
            }
        text = f"{payload.get('title') or ''} {payload.get('subtitle') or ''}".lower()
        if "净空" in text or "clearance" in text:
            asset_id = "hotel_banner_clearance_warn"
        elif "婚宴" in text or "婚礼" in text or "wedding" in text:
            asset_id = "hotel_banner_wedding"
        elif "年会" in text or "盛典" in text or "banquet" in text or "gala" in text:
            asset_id = "hotel_banner_gala"
        elif "节庆" in text or "佳节" in text or "新春" in text or "中秋" in text or "festival" in text:
            asset_id = "hotel_banner_festival"
        else:
            asset_id = "hotel_banner_welcome"
        return {"asset_id": asset_id, "repeat": -1, "duration_sec": max(1.0, duration_sec)}

    return None


class HeadScreenCoordinator:
    """Best-effort coordinator forwarding Hub screen actions to A3-Ultra head screen."""

    def __init__(self, robot_gateway: Any, *, enabled: bool = False) -> None:
        self.robot_gateway = robot_gateway
        self.enabled = bool(enabled)
        self.last_asset_id: str | None = None
        self._tasks: set[asyncio.Task[Any]] = set()
        self._revert_task: asyncio.Task[None] | None = None
        self._send_lock = asyncio.Lock()
        self._seq: int = 0

    def snapshot(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "robot_online": bool(self.robot_gateway.is_online),
            "last_asset_id": self.last_asset_id,
            "items": list(HEAD_SCREEN_CATALOG),
        }

    def _cancel_revert(self) -> None:
        if self._revert_task is not None and not self._revert_task.done():
            self._revert_task.cancel()
        self._revert_task = None

    def _schedule_revert(self, duration_sec: float, asset_id: str, *, seq: int) -> None:
        self._cancel_revert()
        if duration_sec <= 0 or asset_id == "hotel_expr_neutral":
            return

        async def _revert() -> None:
            try:
                await asyncio.sleep(duration_sec)
                if seq == self._seq and self.robot_gateway.is_online:
                    await self._send_safe("hotel_expr_neutral", repeat=-1, duration_sec=0.0, seq=seq)
            except asyncio.CancelledError:
                raise

        try:
            loop = asyncio.get_running_loop()
            self._revert_task = loop.create_task(_revert(), name="hub-head-screen-revert")
        except RuntimeError:
            pass

    async def _send_safe(
        self, asset_id: str, *, repeat: int, duration_sec: float, priority: int = 100, seq: int | None = None,
    ) -> dict[str, Any]:
        async with self._send_lock:
            if seq is not None and seq != self._seq:
                return {"ok": False, "asset_id": asset_id, "reason": "superseded"}
            try:
                ack = await self.robot_gateway.display_head_screen(
                    asset_id,
                    repeat=repeat,
                    duration_sec=duration_sec,
                    priority=priority,
                )
                if ack.get("accepted") is True:
                    self.last_asset_id = asset_id
                    return {"ok": True, "asset_id": asset_id, "repeat": repeat, "duration_sec": duration_sec}
                reason = str(ack.get("reject_reason") or "command_rejected")
                logger.warning("head_screen_rejected asset=%s reason=%s", asset_id, reason)
                return {"ok": False, "asset_id": asset_id, "reason": reason}
            except Exception as exc:
                reason = type(exc).__name__
                logger.warning("head_screen_send_failed asset=%s err=%s", asset_id, reason)
                return {"ok": False, "asset_id": asset_id, "reason": reason}

    def handle_screen_action(self, payload: dict[str, Any]) -> None:
        """Non-blocking hook invoked from EventBus `ui_screen_action` handler."""
        if not self.enabled or not self.robot_gateway.is_online:
            return
        mapped = map_screen_action_to_head_screen(payload, last_asset_id=self.last_asset_id)
        if mapped is None:
            return
        self._seq += 1
        seq = self._seq
        self.last_asset_id = mapped["asset_id"]
        self._schedule_revert(mapped["duration_sec"], mapped["asset_id"], seq=seq)
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        task = loop.create_task(
            self._send_safe(
                mapped["asset_id"],
                repeat=mapped["repeat"],
                duration_sec=mapped["duration_sec"],
                seq=seq,
            ),
            name=f"hub-head-screen-{mapped['asset_id']}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def play_asset(
        self,
        asset_id: str,
        *,
        repeat: int | None = None,
        duration_sec: float = 0.0,
        priority: int = 100,
    ) -> dict[str, Any]:
        """On-demand audition API (works regardless of `HEAD_SCREEN_ENABLED`)."""
        meta = HEAD_SCREEN_MAP.get(asset_id)
        if meta is None:
            raise ValueError(f"unknown_asset_id:{asset_id}")
        use_repeat = int(meta["default_repeat"] if repeat is None else repeat)
        if use_repeat not in (-1, 1):
            raise ValueError("repeat must be -1 or 1")
        if not (0.0 <= float(duration_sec) <= 3600.0):
            raise ValueError("duration_sec must be between 0 and 3600")
        if not self.robot_gateway.is_online:
            return {"ok": False, "asset_id": asset_id, "reason": "robot_offline"}
        self._seq += 1
        seq = self._seq
        self._cancel_revert()
        result = await self._send_safe(
            asset_id, repeat=use_repeat, duration_sec=float(duration_sec), priority=priority, seq=seq,
        )
        if result.get("ok") and float(duration_sec) > 0 and seq == self._seq:
            self._schedule_revert(float(duration_sec), asset_id, seq=seq)
        return result

    async def close(self) -> None:
        self._cancel_revert()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        for task in tasks:
            with suppress(asyncio.CancelledError):
                await task
        self._tasks.clear()
