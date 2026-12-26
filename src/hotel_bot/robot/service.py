"""Safety-gated robot service with priority task mutex and full V1 M13.5 arrival lifecycle."""

from __future__ import annotations

import json
import logging
from pathlib import Path
import re
import threading
from typing import Any
from uuid import uuid4

from ..db import Database
from ..state import AppState, TaskPriority, priority_label
from .backend import MCAP_ACTION_META, RobotBackend, RobotBackendError


logger = logging.getLogger(__name__)

DEFAULT_MOTION_CLEARANCE_M = 2.0
ARRIVAL_GESTURE_CLEARANCE_M = 0.5
LOW_BATTERY_THRESHOLD_PCT = 15

# All 11 verified gestures + 5 verified dances matching hdu_bridge/resource_map.json verbatim.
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
    "simple_action_dance": ("dance", "灵创-简单动作", DEFAULT_MOTION_CLEARANCE_M),
    "solo_dance_01": ("dance", "灵创-duwu", DEFAULT_MOTION_CLEARANCE_M),
    "welcome_dance_01": ("dance", "放克派对", DEFAULT_MOTION_CLEARANCE_M),
    "wedding_celebration_01": ("dance", "babyshark6_finetune", DEFAULT_MOTION_CLEARANCE_M),
    "festival_dance_01": ("dance", "灵创-太极", DEFAULT_MOTION_CLEARANCE_M),
}

# Verified V1 M13.5 onsite arrival pointing gestures by POI (0.5m tiered clearance).
ARRIVAL_GESTURE_BY_POI: dict[str, str] = {
    "restroom": "/agibot/data/resources/default/motion/guide_towards/wbc.mcap",
    "front_desk": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
    "luggage": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
    "self_checkin": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
    "elevator": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
    "restaurant": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
    "ballroom": "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap",
}
ARRIVAL_GESTURE_META: dict[str, tuple[str, int]] = dict(MCAP_ACTION_META)

# Verified V1 M13.5 4-language arrival TTS prompts.
ARRIVAL_PROMPTS: dict[str, dict[str, str]] = {
    "restroom": {
        "zh": "洗手间就在前方通道内，您直接往里走即可，有需要随时叫我。",
        "en": "The restroom is right down the hallway ahead—please go straight in. Let me know anytime if you need assistance.",
        "ja": "お手洗いは前方の通路を進んだ先にございます。ご用がございましたらいつでもお声がけください。",
        "ko": "화장실은 앞쪽 통로 안쪽에 있습니다. 그대로 들어가시면 됩니다. 도움이 필요하시면 언제든 불러 주세요.",
    },
    "front_desk": {
        "zh": "已到达前台，请您在此办理入住、退房或咨询，祝您入住愉快，有需要随时叫我。",
        "en": "We have arrived at the Front Desk. You can check in, check out, or ask for assistance here. Enjoy your stay!",
        "ja": "フロントに到着いたしました。チェックインやお手続きはこちらで承ります。どうぞごゆっくりお過ごしください。",
        "ko": "프런트에 도착했습니다. 체크인 및 각종 문의는 이곳에서 도와드립니다. 즐거운 투숙 되세요.",
    },
    "luggage": {
        "zh": "已到达前台，行李寄存可直接请前台工作人员为您办理，有需要随时叫我。",
        "en": "We have arrived at the Front Desk—our staff here will be happy to store your luggage. Let me know if you need anything else!",
        "ja": "フロントに到着いたしました。お荷物のお預かりはフロントスタッフにお申し付けください。",
        "ko": "프런트에 도착했습니다. 수하물 보관은 프런트 직원에게 바로 요청하시면 됩니다.",
    },
    "self_checkin": {
        "zh": "已到达自助入住机，请在屏幕点击“有预订入住”并按提示刷身份证办理，祝您办理顺利。",
        "en": "We have arrived at the Self Check-in Kiosk. Please tap check-in on the screen and follow the prompts to scan your ID.",
        "ja": "セルフチェックイン機に到着いたしました。画面の案内に沿って手続きを進めてください。",
        "ko": "셀프 체크인 기기에 도착했습니다. 화면 안내에 따라 신분증을 스캔하고 체크인을 진행해 주세요.",
    },
    "elevator": {
        "zh": "已到达一楼电梯口，请您乘梯前往对应楼层，祝您入住愉快，有需要随时叫我。",
        "en": "We have arrived at the first-floor elevator lobby. Please take the elevator to your floor. Enjoy your stay!",
        "ja": "1階のエレベーター前に到着いたしました。目的の階までエレベーターでお上がりください。",
        "ko": "1층 엘리베이터 앞에 도착했습니다. 원하시는 층으로 엘리베이터를 이용해 이동해 주세요.",
    },
    "restaurant": {
        "zh": "已到达一楼电梯口。餐厅在楼上，机器人无法进电梯，请您自行乘电梯前往，祝您用餐愉快。",
        "en": "We have arrived at the first-floor elevator lobby. The restaurant is upstairs and I cannot enter the elevator—please take the elevator up. Enjoy your meal!",
        "ja": "1階のエレベーター前に到着しました。レストランは上の階にありロボットは乗れませんので、エレベーターでお上がりください。お食事をお楽しみください。",
        "ko": "1층 엘리베이터 앞에 도착했습니다. 레스토랑은 위층에 있어 로봇은 탑승할 수 없으니 엘리베이터를 이용해 올라가 주세요. 즐거운 식사 되세요.",
    },
    "ballroom": {
        "zh": "已到达四季国际宴会厅，请向前进入会议与宴会区域，祝您参会愉快，有需要随时叫我。",
        "en": "We have arrived at the Four Seasons Ballroom. Please head right inside for the conference and banquet area. Have a wonderful event!",
        "ja": "フォーシーズンズ宴会場に到着いたしました。前方の会議・宴会エリアへお進みください。",
        "ko": "포시즌스 연회장에 도착했습니다. 앞쪽 회의 및 연회 구역으로 입장해 주세요. 즐거운 행사 되세요.",
    },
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


def _extract_battery_min_pct(raw: Any) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if isinstance(raw, (list, tuple)):
        vals = [float(v) for v in raw if isinstance(v, (int, float)) and not isinstance(v, bool)]
        if vals:
            return min(vals)
    return None


def localized_poi_name(poi: dict[str, Any] | None, poi_id: str, lang: str = "zh") -> str:
    if not poi:
        return poi_id
    if lang == "en":
        return str(poi.get("guide_name_en") or poi.get("name_en") or poi_id)
    if lang in ("ja", "ko"):
        key = f"name_{lang}"
        if poi.get(key):
            return str(poi[key])
        script = r"[\u3040-\u30ff]" if lang == "ja" else r"[\uac00-\ud7af]"
        for trig in poi.get("voice_triggers") or []:
            if isinstance(trig, str) and re.search(script, trig):
                return trig
        return str(poi.get("name_en") or poi_id)
    return str(poi.get("name_zh") or poi_id)


def arrival_prompt_text(poi_id: str, lang: str, pois_by_id: dict[str, dict[str, Any]] | None = None) -> str:
    norm_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
    prompts = ARRIVAL_PROMPTS.get(poi_id)
    if prompts:
        return prompts[norm_lang]
    name = localized_poi_name((pois_by_id or {}).get(poi_id), poi_id, norm_lang)
    if norm_lang == "en":
        return f"We have arrived at the {name}. Enjoy your stay, and let me know anytime if you need assistance."
    if norm_lang == "ja":
        return f"{name}に到着いたしました。ご用がございましたらいつでもお声がけください。"
    if norm_lang == "ko":
        return f"{name}에 도착했습니다. 도움이 필요하시면 언제든 불러 주세요."
    return f"已到达{name}，祝您一切顺利，有需要随时叫我。"


class SafetyDenied(RuntimeError):
    """Raised cleanly when a hard safety interlock blocks motion."""

    def __init__(self, code: str, message: str) -> None:
        self.code = code
        self.message = message
        super().__init__(f"{code}: {message}")


class RobotService:
    """Single owner of motion interlocks, robot commands, and arrival guidance lifecycle."""

    def __init__(
        self,
        backend: RobotBackend,
        state: AppState,
        db: Database,
        *,
        pois: list[dict[str, Any]],
        bindings_path: str = "",
        auto_return_origin: bool = True,
        return_dwell_sec: float = 3.0,
        arrival_gesture_enabled: bool = True,
        nav_poll_interval_sec: float | None = None,
        auto_monitor: bool = True,
    ) -> None:
        self.backend = backend
        self.state = state
        self.db = db
        self._pois = {str(p["poi_id"]): p for p in pois if p.get("poi_id")}
        self._bindings = self._load_bindings(bindings_path)
        self.last_head_screen = "hotel_expr_neutral"
        self.auto_return_origin = bool(auto_return_origin)
        self.return_dwell_sec = max(0.0, float(return_dwell_sec))
        self.arrival_gesture_enabled = bool(arrival_gesture_enabled)
        self.nav_poll_interval_sec = (
            float(nav_poll_interval_sec)
            if nav_poll_interval_sec is not None
            else (0.2 if state.mock else 1.5)
        )
        self.auto_monitor = bool(auto_monitor)

        self._nav_lock = threading.RLock()
        self._nav_stop_event: threading.Event | None = None
        self._nav_monitor_thread: threading.Thread | None = None
        self._nav_owner_id: str | None = None
        self._nav_task_id: int | None = None
        self._nav_in_motion: bool = False
        self._arrival_gesture_active: bool = False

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
        if not isinstance(data, dict):
            return {}
        top_map_id = data.get("map_id")
        # Support official V1/M13.5 {"map_id", "pois": {...}} AND legacy {"goals": {...}}.
        raw_map = data.get("pois") if isinstance(data.get("pois"), dict) else data.get("goals")
        if not isinstance(raw_map, dict):
            return {}
        bindings: dict[str, dict[str, Any]] = {}
        for key, entry in raw_map.items():
            if not isinstance(entry, dict):
                continue
            item = dict(entry)
            if "map_id" not in item and top_map_id is not None:
                item["map_id"] = top_map_id
            bindings[str(key)] = item
        return bindings

    def _check_motion_interlocks(self, *, require_clearance_m: float | None = None) -> dict[str, Any]:
        """Enforce always-on fail-closed safety rules before ANY physical motion."""
        if self.state.motion_paused:
            reason = self.state.motion_pause_reason or "看板已开启暂停运动"
            raise SafetyDenied("MOTION_PAUSED", reason)

        telemetry = self.backend.telemetry()
        self.state.update_telemetry(telemetry)

        if telemetry.get("estop") is True:
            self.db.record_alert("CRITICAL", "ESTOP_ACTIVE", "机器人急停已触发，禁止所有运动")
            raise SafetyDenied("ESTOP_ACTIVE", "硬件急停已触发")

        if telemetry.get("ok") is False:
            raise SafetyDenied("TELEMETRY_UNAVAILABLE", "机器人遥测不可用，禁止运动")

        if telemetry.get("estop") is not False:
            raise SafetyDenied("ESTOP_UNCONFIRMED", "硬件急停状态未确认，禁止运动")

        if telemetry.get("charging") is True:
            raise SafetyDenied("ROBOT_CHARGING", "机器人正在充电，禁止运动")

        if telemetry.get("charging") is not False:
            raise SafetyDenied("CHARGING_UNCONFIRMED", "充电状态未确认，禁止运动")

        battery = _extract_battery_min_pct(telemetry.get("battery_pct"))
        if battery is not None and battery < LOW_BATTERY_THRESHOLD_PCT:
            raise SafetyDenied("LOW_BATTERY", f"机器人电量过低（{battery:.0f}%），禁止运动")

        pose = telemetry.get("pose")
        if telemetry.get("localization_ok") is False:
            raise SafetyDenied("LOCALIZATION_UNAVAILABLE", "机器人定位未就绪，禁止运动")

        floor = str((pose or {}).get("floor") or "").upper() if isinstance(pose, dict) else ""
        if floor and floor != "1F":
            raise SafetyDenied("NON_1F_FLOOR", f"当前楼层为 {floor}，仅允许在 1F 执行运动")

        if require_clearance_m is not None:
            clr = self.backend.clearance(require_clearance_m)
            min_dist = clr.get("min_obstacle_m")
            ok = (
                bool(clr.get("clearance_ok"))
                and isinstance(min_dist, (int, float))
                and not isinstance(min_dist, bool)
                and min_dist >= require_clearance_m
            )
            if not ok:
                raise SafetyDenied(
                    "CLEARANCE_BLOCKED",
                    f"净空不足（当前 {min_dist} m，要求 >= {require_clearance_m:.1f} m）",
                )
        return telemetry

    def _safe_head_screen(self, asset_id: str) -> None:
        if asset_id not in HEAD_SCREEN_MAP:
            return
        try:
            self.play_head_screen(asset_id)
        except Exception:
            logger.debug("head_screen_best_effort_failed asset=%s", asset_id)

    def _stop_arrival_gesture(self, reason: str) -> None:
        with self._nav_lock:
            was_active = self._arrival_gesture_active
            self._arrival_gesture_active = False
        if not was_active:
            return
        try:
            self.backend.stop_aimdk(reason, include_tts=False)
        except RobotBackendError as exc:
            logger.warning("stop_arrival_gesture_failed reason=%s detail=%s", reason, exc.detail)

    def _preempt_nav(self, owner_id: str, reason: str) -> None:
        """Preemption callback invoked by AppState when higher priority preempts navigation."""
        with self._nav_lock:
            if self._nav_owner_id != owner_id:
                return
            stop_ev = self._nav_stop_event
            task_id = self._nav_task_id
            in_motion = self._nav_in_motion
            self._nav_owner_id = None
            self._nav_task_id = None
            self._nav_in_motion = False
            self._nav_stop_event = None
        if stop_ev is not None:
            stop_ev.set()
        self._stop_arrival_gesture(reason)
        if task_id is not None and in_motion:
            try:
                self.backend.cancel_nav(task_id)
            except RobotBackendError as exc:
                logger.warning("preempt_cancel_nav_failed task_id=%s detail=%s", task_id, exc.detail)
        self._safe_head_screen("hotel_expr_neutral")

    def _busy_response(self, blocking: dict[str, Any] | None) -> dict[str, Any]:
        b_kind = str((blocking or {}).get("kind") or "task")
        b_prio = int((blocking or {}).get("priority") or int(TaskPriority.NAV))
        label = priority_label(b_prio)
        return {
            "ok": False,
            "error": "TASK_BUSY",
            "detail": f"当前正在执行更高或同级任务 {b_kind}（{label}），请稍后再试",
            "blocking_task": blocking,
        }

    def goto_poi(
        self,
        poi_id: str,
        *,
        lang: str = "zh",
        priority: TaskPriority | int = TaskPriority.NAV,
        owner_id: str | None = None,
        auto_return: bool | None = None,
    ) -> dict[str, Any]:
        if poi_id not in self._pois:
            return {"ok": False, "error": "UNKNOWN_POI", "detail": f"未知点位: {poi_id}"}
        if poi_id == "charging_station":
            return {"ok": False, "error": "OPS_ONLY_POI", "detail": "充电桩仅限运维控制，不对客导览"}

        poi = self._pois[poi_id]
        target_poi = str(poi.get("colocated_with") or poi_id)
        try:
            self._check_motion_interlocks(require_clearance_m=None)
        except SafetyDenied as exc:
            logger.warning("goto_denied poi=%s code=%s msg=%s", poi_id, exc.code, exc.message)
            self.state.publish_event("safety", "goto_denied", {"poi_id": poi_id, "code": exc.code, "message": exc.message})
            return {"ok": False, "error": exc.code, "detail": exc.message}
        except RobotBackendError as exc:
            logger.error("goto_telemetry_failed poi=%s code=%s detail=%s", poi_id, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        nav_owner = owner_id or f"nav:{poi_id}:{uuid4().hex[:8]}"
        task_kind = "vip_welcome" if int(priority) == int(TaskPriority.PMS_VIP) else "nav"
        pending_task = {
            "kind": task_kind,
            "owner_id": nav_owner,
            "poi_id": poi_id,
            "target_poi": target_poi,
            "lang": lang,
            "phase": "STARTING",
        }
        acquired, blocking = self.state.acquire_task(
            pending_task,
            priority,
            owner_id=nav_owner,
            on_preempt=lambda reason: self._preempt_nav(nav_owner, reason),
            reason=f"preempted_by_goto_{poi_id}",
        )
        if not acquired:
            return self._busy_response(blocking)

        try:
            goal = self._bindings.get(target_poi) or self._bindings.get(poi_id)
            res = self.backend.navigate(target_poi, goal)
        except RobotBackendError as exc:
            self.state.release_task(nav_owner)
            logger.error("goto_failed poi=%s code=%s detail=%s", poi_id, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        task_id = res.get("task_id")
        stop_event = threading.Event()
        with self._nav_lock:
            self._nav_owner_id = nav_owner
            self._nav_task_id = int(task_id) if isinstance(task_id, int) else None
            self._nav_in_motion = True
            self._nav_stop_event = stop_event

        self.state.update_active_task(
            nav_owner,
            {"task_id": task_id, "phase": "NAVIGATING"},
            emit_event=True,
        )
        if poi_id != "welcome_origin":
            self._safe_head_screen("hotel_expr_guiding")

        eff_auto_return = self.auto_return_origin if auto_return is None else bool(auto_return)
        if self.auto_monitor and isinstance(task_id, int):
            monitor = threading.Thread(
                target=self._monitor_nav_worker,
                args=(nav_owner, task_id, poi_id, lang, eff_auto_return, stop_event),
                name=f"hotel-nav-{task_id}",
                daemon=True,
            )
            with self._nav_lock:
                self._nav_monitor_thread = monitor
            monitor.start()

        return {
            "ok": True,
            "kind": task_kind,
            "owner_id": nav_owner,
            "priority": int(priority),
            "task_id": task_id,
            "poi_id": poi_id,
            "target_poi": target_poi,
            "lang": lang,
            "phase": "NAVIGATING",
        }

    def _poll_leg_until_terminal(
        self,
        task_id: int,
        stop_event: threading.Event,
    ) -> str:
        """Poll pnc/state until terminal state or stop_event is set."""
        while not stop_event.is_set() and not self.state.motion_paused:
            if stop_event.wait(self.nav_poll_interval_sec):
                return "CANCELLED"
            if self.state.motion_paused:
                return "PAUSED"
            try:
                reply = self.backend.pnc_state(task_id)
            except RobotBackendError as exc:
                if exc.code in ("POLL_RATE_LIMITED", "TASK_PENDING"):
                    continue
                logger.warning("nav_poll_failed task_id=%s code=%s detail=%s", task_id, exc.code, exc.detail)
                return "FAILED"
            state_str = str(reply.get("state") or "").upper()
            if state_str in ("SUCCEEDED", "COMPLETED", "ARRIVED"):
                return "SUCCEEDED"
            if state_str in ("CANCELLED", "CANCELED"):
                return "CANCELLED"
            if state_str in ("FAILED", "ABORTED", "UNDEFINED"):
                return "FAILED"
        return "CANCELLED"

    def _monitor_nav_worker(
        self,
        owner_id: str,
        task_id: int,
        poi_id: str,
        lang: str,
        auto_return: bool,
        stop_event: threading.Event,
    ) -> None:
        """Non-blocking V1 M13.5 arrival lifecycle: TTS -> 0.5m .mcap -> dwell -> auto-return."""
        try:
            outcome = self._poll_leg_until_terminal(task_id, stop_event)
            with self._nav_lock:
                if self._nav_owner_id == owner_id:
                    self._nav_in_motion = False

            if stop_event.is_set() or not self.state.can_run_under_owner(owner_id):
                return

            if outcome != "SUCCEEDED":
                self.state.publish_event(
                    "nav",
                    "ended",
                    {"task_id": task_id, "poi_id": poi_id, "status": outcome},
                )
                self._safe_head_screen("hotel_expr_neutral")
                self.state.release_task(owner_id)
                return

            if poi_id == "welcome_origin":
                self.state.publish_event(
                    "nav",
                    "returned_origin",
                    {"task_id": task_id, "poi_id": poi_id, "lang": lang},
                )
                self._safe_head_screen("hotel_expr_neutral")
                self.state.release_task(owner_id)
                return

            # Arrived at guest destination: head-screen -> 4-lang TTS -> 0.5m .mcap -> dwell -> return.
            self.state.update_active_task(owner_id, {"phase": "ARRIVED"}, emit_event=True)
            self.state.publish_event(
                "nav",
                "arrived",
                {"task_id": task_id, "poi_id": poi_id, "lang": lang},
            )
            self._safe_head_screen("hotel_expr_welcome")

            prompt = arrival_prompt_text(poi_id, lang, self._pois)
            self.play_tts(prompt, lang=lang)

            if self.arrival_gesture_enabled and not stop_event.is_set():
                mcap_path = ARRIVAL_GESTURE_BY_POI.get(poi_id)
                if mcap_path:
                    g_res = self.play_arrival_mcap(mcap_path)
                    if g_res.get("ok"):
                        with self._nav_lock:
                            if self._nav_owner_id == owner_id:
                                self._arrival_gesture_active = True

            if not auto_return or stop_event.is_set() or self.state.motion_paused:
                self.state.release_task(owner_id)
                return

            self.state.update_active_task(
                owner_id,
                {"phase": "DWELLING", "dwell_sec": self.return_dwell_sec},
                emit_event=True,
            )
            if self.return_dwell_sec > 0 and stop_event.wait(self.return_dwell_sec):
                self._stop_arrival_gesture("dwell_cancelled")
                return

            if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
                self._stop_arrival_gesture("dwell_interrupted")
                return

            self._stop_arrival_gesture("nav_returning_origin")
            try:
                self._check_motion_interlocks(require_clearance_m=None)
                origin_goal = self._bindings.get("welcome_origin")
                ret = self.backend.navigate("welcome_origin", origin_goal)
            except (SafetyDenied, RobotBackendError) as exc:
                logger.warning("auto_return_origin_skipped err=%s", exc)
                self._safe_head_screen("hotel_expr_neutral")
                self.state.release_task(owner_id)
                return

            ret_task_id = ret.get("task_id")
            with self._nav_lock:
                if self._nav_owner_id != owner_id:
                    return
                self._nav_task_id = int(ret_task_id) if isinstance(ret_task_id, int) else None
                self._nav_in_motion = True

            self._safe_head_screen("hotel_expr_guiding")
            self.state.update_active_task(
                owner_id,
                {
                    "task_id": ret_task_id,
                    "poi_id": "welcome_origin",
                    "target_poi": "welcome_origin",
                    "phase": "RETURNING_ORIGIN",
                },
                emit_event=True,
            )
            self.state.publish_event(
                "nav",
                "returning_origin",
                {"task_id": ret_task_id, "from_poi": poi_id, "lang": lang},
            )

            if isinstance(ret_task_id, int):
                ret_outcome = self._poll_leg_until_terminal(ret_task_id, stop_event)
                with self._nav_lock:
                    if self._nav_owner_id == owner_id:
                        self._nav_in_motion = False
                if not stop_event.is_set() and self.state.can_run_under_owner(owner_id):
                    self.state.publish_event(
                        "nav",
                        "returned_origin" if ret_outcome == "SUCCEEDED" else "ended",
                        {"task_id": ret_task_id, "poi_id": "welcome_origin", "status": ret_outcome},
                    )
                    self._safe_head_screen("hotel_expr_neutral")
                    self.state.release_task(owner_id)
        except Exception:
            logger.exception("nav_arrival_monitor_failed owner=%s poi=%s", owner_id, poi_id)
            self._stop_arrival_gesture("monitor_error")
            self.state.release_task(owner_id)
        finally:
            with self._nav_lock:
                if self._nav_owner_id == owner_id and not self.state.can_run_under_owner(owner_id):
                    self._nav_owner_id = None
                    self._nav_task_id = None
                    self._nav_in_motion = False
                    self._nav_stop_event = None

    def cancel_nav(self, *, return_origin: bool = True, lang: str = "zh") -> dict[str, Any]:
        """Cancel active navigation or arrival dwell. Never blocked by motion_paused."""
        active = self.state.get_active_task()
        with self._nav_lock:
            owner_id = self._nav_owner_id
            stop_ev = self._nav_stop_event
            tracked_task_id = self._nav_task_id
            in_motion = self._nav_in_motion
            self._nav_owner_id = None
            self._nav_task_id = None
            self._nav_in_motion = False
            self._nav_stop_event = None

        if stop_ev is not None:
            stop_ev.set()
        self._stop_arrival_gesture("nav_cancelled")

        active_kind = active.get("kind") if active else None
        is_nav_task = active_kind in ("nav", "vip_welcome")
        task_id = tracked_task_id if tracked_task_id is not None else (
            active.get("task_id") if active and is_nav_task else None
        )
        was_at_origin = bool(active and active.get("poi_id") == "welcome_origin")

        cancelled = True
        detail = ""
        try:
            if task_id is not None and (in_motion or tracked_task_id is None):
                self.backend.cancel_nav(task_id)
        except RobotBackendError as exc:
            cancelled = False
            detail = exc.detail
            logger.error("cancel_nav_failed task_id=%s detail=%s", task_id, exc.detail)
        finally:
            if owner_id is not None:
                self.state.release_task(owner_id)
            elif is_nav_task:
                self.state.release_task(kind=str(active_kind))

        returned = False
        if return_origin and cancelled and not self.state.motion_paused and not was_at_origin:
            ret = self.goto_poi("welcome_origin", lang=lang, auto_return=False)
            returned = bool(ret.get("ok"))
        if not returned:
            self._safe_head_screen("hotel_expr_neutral")
        return {
            "ok": cancelled,
            "cancelled_task_id": task_id,
            "returning_origin": returned,
            "detail": detail,
        }

    def perform_gesture(
        self,
        gesture_id: str,
        *,
        lang: str = "zh",
        priority: TaskPriority | int = TaskPriority.NAV,
        owner_id: str | None = None,
    ) -> dict[str, Any]:
        spec = GESTURE_RESOURCES.get(gesture_id)
        if spec is None:
            return {"ok": False, "error": "UNKNOWN_GESTURE", "detail": f"未知动作: {gesture_id}"}
        kind, resource_id, min_clearance = spec
        try:
            self._check_motion_interlocks(require_clearance_m=min_clearance)
        except SafetyDenied as exc:
            logger.warning("gesture_denied id=%s code=%s msg=%s", gesture_id, exc.code, exc.message)
            self.state.publish_event(
                "safety",
                "gesture_denied",
                {"gesture_id": gesture_id, "code": exc.code, "message": exc.message},
            )
            return {"ok": False, "error": exc.code, "detail": exc.message}
        except RobotBackendError as exc:
            logger.error("gesture_telemetry_failed id=%s code=%s detail=%s", gesture_id, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        reused_owner = bool(owner_id and self.state.can_run_under_owner(owner_id))
        temp_owner: str | None = None
        if not reused_owner:
            temp_owner = owner_id or f"action:{gesture_id}:{uuid4().hex[:8]}"
            acquired, blocking = self.state.acquire_task(
                {"kind": "action", "gesture_id": gesture_id, "action_kind": kind, "lang": lang},
                priority,
                owner_id=temp_owner,
                on_preempt=lambda reason: self.abort_actions(reason, include_tts=False),
                reason=f"preempted_by_gesture_{gesture_id}",
            )
            if not acquired:
                return self._busy_response(blocking)

        try:
            is_mcap = kind == "action" and isinstance(resource_id, str) and resource_id.endswith(".mcap")
            clearance_tier = "arrival_gesture" if is_mcap else "standard"
            duration_ms = ARRIVAL_GESTURE_META.get(resource_id, (gesture_id, 8000))[1] if is_mcap else None
            res = self.backend.play_action(
                kind,
                gesture_id,
                clearance_m=min_clearance,
                resource_id=resource_id,
                clearance_tier=clearance_tier,
                duration_ms=duration_ms,
            )
        except RobotBackendError as exc:
            logger.error("gesture_failed id=%s code=%s detail=%s", gesture_id, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}
        finally:
            if temp_owner is not None:
                self.state.release_task(temp_owner)

        self.state.publish_event(
            "robot",
            "gesture_started",
            {"gesture_id": gesture_id, "kind": kind, "lang": lang, "cmd_id": res.get("cmd_id")},
        )
        return {"ok": True, "gesture_id": gesture_id, "kind": kind, "cmd_id": res.get("cmd_id")}

    def play_arrival_mcap(self, path: str) -> dict[str, Any]:
        """Play arrival pointing gesture with 0.5m tiered clearance (silent skip on deny)."""
        action_id, duration_ms = ARRIVAL_GESTURE_META.get(path, ("point_front", 8000))
        try:
            self._check_motion_interlocks(require_clearance_m=ARRIVAL_GESTURE_CLEARANCE_M)
            res = self.backend.play_mcap(
                path,
                clearance_m=ARRIVAL_GESTURE_CLEARANCE_M,
                action_id=action_id,
                duration_ms=duration_ms,
            )
            return {"ok": True, "skipped": False, "action_id": action_id, "cmd_id": res.get("cmd_id")}
        except SafetyDenied as exc:
            logger.info("arrival_mcap_skipped code=%s msg=%s path=%s", exc.code, exc.message, path)
            return {"ok": False, "skipped": True, "error": exc.code, "detail": exc.message}
        except RobotBackendError as exc:
            logger.warning("arrival_mcap_failed code=%s detail=%s", exc.code, exc.detail)
            return {"ok": False, "skipped": True, "error": exc.code, "detail": exc.detail}

    def abort_actions(self, reason: str = "STOP", *, include_tts: bool = True) -> dict[str, Any]:
        """Abort in-flight aimdk action and optionally TTS."""
        try:
            res = self.backend.stop_aimdk(reason, include_tts=include_tts)
            return {"ok": True, **res}
        except RobotBackendError as exc:
            logger.warning("abort_actions_failed reason=%s detail=%s", reason, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def play_tts(self, text: str, *, lang: str = "zh", is_interrupted: bool = False) -> dict[str, Any]:
        """TTS is never blocked by motion_paused."""
        try:
            res = self.backend.play_tts(text, lang=lang, is_interrupted=is_interrupted)
            return {"ok": True, **res}
        except RobotBackendError as exc:
            logger.error("tts_failed code=%s detail=%s", exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def play_head_screen(self, asset_id: str, *, repeat: int | None = None, priority: int = 100) -> dict[str, Any]:
        item = HEAD_SCREEN_MAP.get(asset_id)
        if item is None:
            return {"ok": False, "error": "UNKNOWN_ASSET", "detail": f"未知头屏素材: {asset_id}"}
        raw_repeat = item["default_repeat"] if repeat is None else repeat
        if isinstance(raw_repeat, bool) or int(raw_repeat) not in (-1, 1):
            return {"ok": False, "error": "INVALID_REPEAT", "detail": "repeat 必须为 -1 或 1"}
        effective_repeat = int(raw_repeat)
        try:
            res = self.backend.play_head_screen(asset_id, repeat=effective_repeat, priority=priority)
        except RobotBackendError as exc:
            logger.warning("head_screen_failed asset=%s detail=%s", asset_id, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}
        self.last_head_screen = asset_id
        self.state.publish_event("head_screen", "played", {"asset_id": asset_id, "repeat": effective_repeat})
        return {"ok": True, "asset_id": asset_id, "repeat": effective_repeat, "result": res}

    def trigger_estop(self, reason: str = "dashboard_estop") -> dict[str, Any]:
        # P0 Estop unconditionally preempts every task and pauses motion.
        self.state.preempt_all(TaskPriority.ESTOP, f"estop:{reason}")
        self.state.set_motion_paused(True, f"急停触发: {reason}")
        self.db.record_alert("CRITICAL", "ESTOP_TRIGGERED", reason)
        try:
            res = self.backend.trigger_estop(reason)
            return {"ok": True, "reason": reason, **res}
        except RobotBackendError as exc:
            logger.error("estop_backend_failed detail=%s", exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def clear_estop(self, reason: str = "dashboard_unlock") -> dict[str, Any]:
        try:
            res = self.backend.clear_estop(reason)
        except RobotBackendError as exc:
            logger.error("clear_estop_failed detail=%s", exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}
        self.state.set_motion_paused(False, "")
        self.state.publish_event("safety", "estop_cleared", {"reason": reason})
        return {"ok": True, "reason": reason, **res}

    def shutdown(self) -> None:
        with self._nav_lock:
            stop_ev = self._nav_stop_event
            thread = self._nav_monitor_thread
            self._nav_stop_event = None
            self._nav_monitor_thread = None
        if stop_ev is not None:
            stop_ev.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)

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
