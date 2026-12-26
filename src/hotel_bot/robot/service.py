"""Safety-gated robot service callable directly from Web API, workflows, and DialogueEngine."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from ..db import Database
from ..state import AppState
from .backend import RobotBackend, RobotBackendError


logger = logging.getLogger(__name__)

DEFAULT_MOTION_CLEARANCE_M = 2.0
ARRIVAL_GESTURE_CLEARANCE_M = 0.5

# All 11 verified gestures + 5 verified dances matching hdu_bridge/resource_map.json.
GESTURE_RESOURCES: dict[str, tuple[str, str, float]] = {
    "wave_hands": ("action", "v32_danhui_Skeleton0_ta", DEFAULT_MOTION_CLEARANCE_M),
    "bow_welcome": ("action", "v31_jugongzhixie2_Skeleton1", DEFAULT_MOTION_CLEARANCE_M),
    "hand_heart": ("action", "v31_heart_pose", DEFAULT_MOTION_CLEARANCE_M),
    "photo_pose": ("action", "v31_heart_pose", DEFAULT_MOTION_CLEARANCE_M),
    "point_left": ("action", "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap", ARRIVAL_GESTURE_CLEARANCE_M),
    "point_right": ("action", "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap", ARRIVAL_GESTURE_CLEARANCE_M),
    "point_front": ("action", "/agibot/data/resources/default/motion/guide_towards/wbc.mcap", ARRIVAL_GESTURE_CLEARANCE_M),
    "greet_wave": ("action", "mc:见面招手.db", DEFAULT_MOTION_CLEARANCE_M),
    "taiji_pose": ("action", "mc:打太极拳.db", DEFAULT_MOTION_CLEARANCE_M),
    "shrug_apology": ("action", "mc:摊手.db", DEFAULT_MOTION_CLEARANCE_M),
    "look_around": ("action", "mc:观望.db", DEFAULT_MOTION_CLEARANCE_M),
    "simple_action_dance": ("dance", "simple_action_dance", DEFAULT_MOTION_CLEARANCE_M),
    "solo_dance_01": ("dance", "solo_dance_01", DEFAULT_MOTION_CLEARANCE_M),
    "welcome_dance_01": ("dance", "welcome_dance_01", DEFAULT_MOTION_CLEARANCE_M),
    "wedding_celebration_01": ("dance", "wedding_celebration_01", DEFAULT_MOTION_CLEARANCE_M),
    "festival_dance_01": ("dance", "festival_dance_01", DEFAULT_MOTION_CLEARANCE_M),
}

GESTURE_CATALOG: list[dict[str, Any]] = [
    {"id": "wave_hands", "label": "挥手致意", "kind": "action", "clearance_m": 2.0},
    {"id": "bow_welcome", "label": "轻躬身礼", "kind": "action", "clearance_m": 2.0},
    {"id": "hand_heart", "label": "比心礼仪", "kind": "action", "clearance_m": 2.0},
    {"id": "greet_wave", "label": "见面招手", "kind": "action", "clearance_m": 2.0},
    {"id": "taiji_pose", "label": "打太极拳", "kind": "action", "clearance_m": 2.0},
    {"id": "shrug_apology", "label": "摊手致意", "kind": "action", "clearance_m": 2.0},
    {"id": "look_around", "label": "观望巡视", "kind": "action", "clearance_m": 2.0},
    {"id": "photo_pose", "label": "合影比心", "kind": "action", "clearance_m": 2.0},
    {"id": "point_left", "label": "左向指引", "kind": "action", "clearance_m": 0.5},
    {"id": "point_right", "label": "右向指引", "kind": "action", "clearance_m": 0.5},
    {"id": "point_front", "label": "前方指引", "kind": "action", "clearance_m": 0.5},
]

DANCE_CATALOG: list[dict[str, Any]] = [
    {"id": "simple_action_dance", "label": "轻快简单舞", "duration_sec": 15, "clearance_m": 2.0},
    {"id": "solo_dance_01", "label": "活力独舞", "duration_sec": 21, "clearance_m": 2.0},
    {"id": "wedding_celebration_01", "label": "婚宴庆典迎宾舞", "duration_sec": 28, "clearance_m": 2.0},
    {"id": "festival_dance_01", "label": "太极韵律主题舞", "duration_sec": 41, "clearance_m": 2.0},
    {"id": "welcome_dance_01", "label": "放克派对迎宾舞", "duration_sec": 46, "clearance_m": 2.0},
]

HEAD_SCREEN_CATALOG: list[dict[str, Any]] = [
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
]
HEAD_SCREEN_MAP = {item["asset_id"]: item for item in HEAD_SCREEN_CATALOG}


class SafetyDenied(RuntimeError):
    """Raised cleanly when a hard safety interlock blocks motion."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class RobotService:
    """Single owner of motion interlocks and robot commands."""

    def __init__(
        self,
        backend: RobotBackend,
        state: AppState,
        db: Database,
        *,
        pois: list[dict[str, Any]],
        bindings_path: str = "",
    ) -> None:
        self.backend = backend
        self.state = state
        self.db = db
        self._pois = {str(p["poi_id"]): p for p in pois if p.get("poi_id")}
        self._bindings = self._load_bindings(bindings_path)
        self.last_head_screen = "hotel_expr_neutral"

    def _load_bindings(self, raw_path: str) -> dict[str, dict[str, Any]]:
        if not raw_path:
            return {}
        path = Path(raw_path)
        if not path.is_file():
            logger.warning("bindings_file_missing path=%s", path)
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("bindings_file_unreadable path=%s err=%s", path, exc)
            return {}
        goals = data.get("goals") if isinstance(data, dict) else None
        if isinstance(goals, dict):
            return {str(k): v for k, v in goals.items() if isinstance(v, dict)}
        return {}

    def _check_motion_interlocks(self, *, require_clearance_m: float | None = None) -> dict[str, Any]:
        """Enforce always-on safety rules before ANY physical motion."""
        if self.state.motion_paused:
            reason = self.state.motion_pause_reason or "看板已开启暂停运动"
            raise SafetyDenied("MOTION_PAUSED", reason)

        telemetry = self.backend.telemetry()
        self.state.update_telemetry(telemetry)

        if telemetry.get("estop") is True:
            self.db.record_alert("CRITICAL", "ESTOP_ACTIVE", "机器人急停已触发，禁止所有运动")
            raise SafetyDenied("ESTOP_ACTIVE", "硬件急停已触发")

        if telemetry.get("charging") is True:
            raise SafetyDenied("ROBOT_CHARGING", "机器人正在充电，禁止运动")

        floor = str((telemetry.get("pose") or {}).get("floor") or "").upper()
        if floor and floor != "1F":
            raise SafetyDenied("NON_1F_FLOOR", f"当前楼层为 {floor}，仅允许在 1F 执行运动")

        if require_clearance_m is not None:
            clr = self.backend.clearance(require_clearance_m)
            min_dist = clr.get("min_obstacle_m")
            ok = bool(clr.get("clearance_ok")) and (
                isinstance(min_dist, (int, float)) and min_dist >= require_clearance_m
            )
            if not ok:
                raise SafetyDenied(
                    "CLEARANCE_BLOCKED",
                    f"净空不足（当前 {min_dist} m，要求 >= {require_clearance_m:.1f} m）",
                )
        return telemetry

    def goto_poi(self, poi_id: str, *, lang: str = "zh") -> dict[str, Any]:
        if poi_id not in self._pois:
            return {"ok": False, "error": "UNKNOWN_POI", "detail": f"未知点位: {poi_id}"}
        if poi_id == "charging_station":
            return {"ok": False, "error": "OPS_ONLY_POI", "detail": "充电桩仅限运维控制，不对客导览"}

        poi = self._pois[poi_id]
        target_poi = str(poi.get("colocated_with") or poi_id)
        try:
            self._check_motion_interlocks(require_clearance_m=None)
            goal = self._bindings.get(target_poi) or self._bindings.get(poi_id)
            res = self.backend.navigate(target_poi, goal)
        except SafetyDenied as exc:
            logger.warning("goto_denied poi=%s code=%s msg=%s", poi_id, exc.code, exc.message)
            self.state.publish_event("safety", "goto_denied", {"poi_id": poi_id, "code": exc.code, "message": exc.message})
            return {"ok": False, "error": exc.code, "detail": exc.message}
        except RobotBackendError as exc:
            logger.error("goto_failed poi=%s code=%s detail=%s", poi_id, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        task = {
            "kind": "nav",
            "task_id": res.get("task_id"),
            "poi_id": poi_id,
            "target_poi": target_poi,
            "lang": lang,
        }
        self.state.set_active_task(task)
        return {"ok": True, **task}

    def cancel_nav(self, *, return_origin: bool = True, lang: str = "zh") -> dict[str, Any]:
        """Cancel active navigation. Never blocked by motion_paused."""
        active = self.state.active_task
        task_id = active.get("task_id") if active else None
        cancelled = True
        detail = ""
        try:
            if task_id is not None:
                self.backend.cancel_nav(task_id)
        except RobotBackendError as exc:
            cancelled = False
            detail = exc.detail
            logger.error("cancel_nav_failed task_id=%s detail=%s", task_id, exc.detail)
        finally:
            self.state.set_active_task(None)

        returned = False
        if return_origin and cancelled and not self.state.motion_paused:
            ret = self.goto_poi("welcome_origin", lang=lang)
            returned = bool(ret.get("ok"))
        return {
            "ok": cancelled,
            "cancelled_task_id": task_id,
            "returning_origin": returned,
            "detail": detail,
        }

    def perform_gesture(self, gesture_id: str, *, lang: str = "zh") -> dict[str, Any]:
        spec = GESTURE_RESOURCES.get(gesture_id)
        if spec is None:
            return {"ok": False, "error": "UNKNOWN_GESTURE", "detail": f"未知动作: {gesture_id}"}
        kind, resource_id, min_clearance = spec
        try:
            self._check_motion_interlocks(require_clearance_m=min_clearance)
            res = self.backend.play_action(kind, resource_id, clearance_m=min_clearance)
        except SafetyDenied as exc:
            logger.warning("gesture_denied id=%s code=%s msg=%s", gesture_id, exc.code, exc.message)
            self.state.publish_event(
                "safety",
                "gesture_denied",
                {"gesture_id": gesture_id, "code": exc.code, "message": exc.message},
            )
            return {"ok": False, "error": exc.code, "detail": exc.message}
        except RobotBackendError as exc:
            logger.error("gesture_failed id=%s code=%s detail=%s", gesture_id, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        self.state.publish_event(
            "robot",
            "gesture_started",
            {"gesture_id": gesture_id, "kind": kind, "lang": lang, "cmd_id": res.get("cmd_id")},
        )
        return {"ok": True, "gesture_id": gesture_id, "kind": kind, "cmd_id": res.get("cmd_id")}

    def play_arrival_mcap(self, path: str) -> dict[str, Any]:
        """Play arrival pointing gesture with 0.5m tiered clearance (silent skip on deny)."""
        try:
            self._check_motion_interlocks(require_clearance_m=ARRIVAL_GESTURE_CLEARANCE_M)
            res = self.backend.play_mcap(path, clearance_m=ARRIVAL_GESTURE_CLEARANCE_M)
            return {"ok": True, "skipped": False, "cmd_id": res.get("cmd_id")}
        except SafetyDenied as exc:
            logger.info("arrival_mcap_skipped code=%s msg=%s path=%s", exc.code, exc.message, path)
            return {"ok": False, "skipped": True, "error": exc.code, "detail": exc.message}
        except RobotBackendError as exc:
            logger.warning("arrival_mcap_failed code=%s detail=%s", exc.code, exc.detail)
            return {"ok": False, "skipped": True, "error": exc.code, "detail": exc.detail}

    def play_tts(self, text: str, *, lang: str = "zh") -> dict[str, Any]:
        """TTS is never blocked by motion_paused."""
        try:
            res = self.backend.play_tts(text, lang=lang)
            return {"ok": True, **res}
        except RobotBackendError as exc:
            logger.error("tts_failed code=%s detail=%s", exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def play_head_screen(self, asset_id: str, *, repeat: int | None = None, priority: int = 100) -> dict[str, Any]:
        item = HEAD_SCREEN_MAP.get(asset_id)
        if item is None:
            return {"ok": False, "error": "UNKNOWN_ASSET", "detail": f"未知头屏素材: {asset_id}"}
        effective_repeat = int(item["default_repeat"] if repeat is None else repeat)
        try:
            res = self.backend.play_head_screen(asset_id, repeat=effective_repeat, priority=priority)
        except RobotBackendError as exc:
            logger.warning("head_screen_failed asset=%s detail=%s", asset_id, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}
        self.last_head_screen = asset_id
        self.state.publish_event("head_screen", "played", {"asset_id": asset_id, "repeat": effective_repeat})
        return {"ok": True, "asset_id": asset_id, "repeat": effective_repeat, "result": res}

    def trigger_estop(self, reason: str = "dashboard_estop") -> dict[str, Any]:
        self.state.set_motion_paused(True, f"急停触发: {reason}")
        self.state.set_active_task(None)
        self.db.record_alert("CRITICAL", "ESTOP_TRIGGERED", reason)
        try:
            res = self.backend.trigger_estop(reason)
            return {"ok": True, "reason": reason, **res}
        except RobotBackendError as exc:
            logger.error("estop_backend_failed detail=%s", exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def clear_estop(self, reason: str = "dashboard_unlock") -> dict[str, Any]:
        try:
            res = self.backend.clear_estop()
        except RobotBackendError as exc:
            logger.error("clear_estop_failed detail=%s", exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}
        self.state.set_motion_paused(False, "")
        self.state.publish_event("safety", "estop_cleared", {"reason": reason})
        return {"ok": True, "reason": reason, **res}

    def get_floor_whitelist(self) -> dict[str, list[str]]:
        return {
            "guest_floors": self.db.get_floor_whitelist("guest"),
            "staff_floors": self.db.get_floor_whitelist("staff"),
        }

    def update_floor_whitelist(self, guest_floors: list[str], staff_floors: list[str]) -> dict[str, list[str]]:
        g = self.db.set_floor_whitelist("guest", guest_floors)
        s = self.db.set_floor_whitelist("staff", staff_floors)
        self.state.publish_event("safety", "whitelist_updated", {"guest_floors": g, "staff_floors": s})
        return {"guest_floors": g, "staff_floors": s}

    def check_floor_access(self, role: str, floor: str) -> dict[str, Any]:
        target = floor.strip().upper()
        allowed = self.db.get_floor_whitelist(role)
        permitted = target in allowed
        if not permitted:
            self.state.publish_event(
                "safety",
                "floor_access_blocked",
                {"role": role, "floor": target, "allowed_floors": allowed},
            )
            return {"ok": False, "error": "WHITELIST_BLOCKED", "role": role, "floor": target, "allowed": allowed}
        return {"ok": True, "role": role, "floor": target, "allowed": allowed}

    def get_status(self) -> dict[str, Any]:
        try:
            health = self.backend.health()
            tel = self.backend.telemetry()
            self.state.update_telemetry(tel)
            return {"online": True, "health": health, "telemetry": tel, "last_head_screen": self.last_head_screen}
        except RobotBackendError as exc:
            return {"online": False, "error": exc.code, "detail": exc.detail, "last_head_screen": self.last_head_screen}
