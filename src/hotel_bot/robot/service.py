"""Safety-gated robot service with priority task mutex and full V1 M13.5 arrival lifecycle."""

from __future__ import annotations

import json
import logging
import math
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from ..db import Database
from ..state import AppState, TaskPriority, priority_label
from .backend import MCAP_ACTION_META, RobotBackend, RobotBackendError
from .head_screen import HeadScreenCoordinator, HeadScreenPriority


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
    "point_left": ("action", "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap", ARRIVAL_GESTURE_CLEARANCE_M),
    "point_right": ("action", "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap", ARRIVAL_GESTURE_CLEARANCE_M),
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
# Single source of truth: maps each POI to a logical action ID, then derives .mcap paths from GESTURE_RESOURCES.
ARRIVAL_GESTURE_ACTION_BY_POI: dict[str, str] = {
    "restroom": "point_front",
    "front_desk": "point_left",
    "luggage": "point_left",
    "self_checkin": "point_left",
    "elevator": "point_left",
    "restaurant": "point_left",
    "ballroom": "point_right",
}
ARRIVAL_GESTURE_BY_POI: dict[str, str] = {
    poi: GESTURE_RESOURCES[aid][1] for poi, aid in ARRIVAL_GESTURE_ACTION_BY_POI.items()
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

# Verified 4-language polite obstacle excuse and stall-abort prompts.
STALL_WARN_PROMPTS: dict[str, str] = {
    "zh": "前方通道受阻，请借过一下，谢谢。",
    "en": "Excuse me, the path ahead is blocked. Could you please make way? Thank you.",
    "ja": "恐れ入りますが、前方の通路がふさがっております。少しお通しいただけますでしょうか。",
    "ko": "실례합니다. 앞쪽 통로가 막혀 있어 잠시 길을 비켜 주시겠어요? 감사합니다.",
}

STALL_ABORT_PROMPTS: dict[str, str] = {
    "zh": "抱歉，前方通道持续受阻，本次带路暂已停止，如需帮助请随时叫我或联系前台。",
    "en": "Sorry, the path ahead remains blocked, so I have stopped guiding for now. Please call me anytime or ask the Front Desk for help.",
    "ja": "申し訳ございません。前方の通路が引き続きふさがっているため、ご案内をいったん中止いたしました。ご用の際はいつでもお声がけいただくかフロントまでお知らせください。",
    "ko": "죄송합니다. 앞쪽 통로가 계속 막혀 있어 안내를 잠시 중단했습니다. 도움이 필요하시면 언제든 불러 주시거나 프런트에 문의해 주세요.",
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


def _extract_pose_xy(telemetry: dict[str, Any] | None) -> tuple[float, float] | None:
    if not isinstance(telemetry, dict):
        return None
    pose = telemetry.get("pose")
    if not isinstance(pose, dict):
        return None
    x, y = pose.get("x"), pose.get("y")
    if (
        isinstance(x, (int, float))
        and not isinstance(x, bool)
        and isinstance(y, (int, float))
        and not isinstance(y, bool)
        and math.isfinite(x)
        and math.isfinite(y)
    ):
        return float(x), float(y)
    return None


def stall_warn_prompt_text(lang: str) -> str:
    norm = lang if lang in STALL_WARN_PROMPTS else "zh"
    return STALL_WARN_PROMPTS[norm]


def stall_abort_prompt_text(lang: str) -> str:
    norm = lang if lang in STALL_ABORT_PROMPTS else "zh"
    return STALL_ABORT_PROMPTS[norm]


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
        nav_leg_timeout_sec: float = 120.0,
        nav_poll_max_consecutive_errors: int = 3,
        nav_stall_enabled: bool | None = None,
        nav_stall_warn_sec: float = 12.0,
        nav_stall_warn_cooldown_sec: float = 15.0,
        nav_stall_abort_sec: float = 40.0,
        nav_stall_move_eps_m: float = 0.10,
        arrival_tts_wait_max_sec: float = 10.0,
        arrival_tts_poll_interval_sec: float | None = None,
        arrival_mcap_settle_max_sec: float = 2.0,
        arrival_gesture_wait_max_sec: float = 10.0,
        aimdk_voice_yield_max_sec: float = 3.0,
        return_voice_defer_max_sec: float = 15.0,
        arrival_screen_hold_sec: float = 8.0,
        return_chat_idle_sec: float = 10.0,
        return_chat_farewell_sec: float = 3.0,
        return_chat_max_hold_sec: float = 60.0,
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
        self.nav_leg_timeout_sec = max(0.01, float(nav_leg_timeout_sec))
        self.nav_poll_max_consecutive_errors = max(1, int(nav_poll_max_consecutive_errors))
        self.nav_stall_enabled = (not state.mock) if nav_stall_enabled is None else bool(nav_stall_enabled)
        self.nav_stall_warn_sec = max(0.01, float(nav_stall_warn_sec))
        self.nav_stall_warn_cooldown_sec = max(0.01, float(nav_stall_warn_cooldown_sec))
        self.nav_stall_abort_sec = max(self.nav_stall_warn_sec, float(nav_stall_abort_sec))
        self.nav_stall_move_eps_m = max(0.0, float(nav_stall_move_eps_m))
        self.arrival_tts_wait_max_sec = max(0.0, float(arrival_tts_wait_max_sec))
        self.arrival_tts_poll_interval_sec = (
            max(0.005, float(arrival_tts_poll_interval_sec))
            if arrival_tts_poll_interval_sec is not None
            else (0.05 if state.mock else 0.5)
        )
        self.arrival_mcap_settle_max_sec = max(0.0, float(arrival_mcap_settle_max_sec))
        self.arrival_gesture_wait_max_sec = max(0.0, float(arrival_gesture_wait_max_sec))
        self.aimdk_voice_yield_max_sec = max(0.0, float(aimdk_voice_yield_max_sec))
        self.return_voice_defer_max_sec = max(0.0, float(return_voice_defer_max_sec))
        self.arrival_screen_hold_sec = max(0.0, float(arrival_screen_hold_sec))
        self.return_chat_idle_sec = max(0.01, float(return_chat_idle_sec))
        self.return_chat_farewell_sec = max(0.01, float(return_chat_farewell_sec))
        self.return_chat_max_hold_sec = max(self.return_chat_farewell_sec, float(return_chat_max_hold_sec))
        self.auto_monitor = bool(auto_monitor)

        self._nav_lock = threading.RLock()
        self._nav_stop_event: threading.Event | None = None
        self._nav_monitor_thread: threading.Thread | None = None
        self._nav_owner_id: str | None = None
        self._nav_task_id: int | None = None
        self._nav_target_poi: str | None = None
        self._nav_in_motion: bool = False
        self._arrival_gesture_active: bool = False
        self._return_pause_event: threading.Event | None = None
        self._leg_wake_event: threading.Event | None = None
        self._chat_activity_event: threading.Event | None = None
        self._chat_last_activity_at: float = 0.0
        self._chat_farewell_hint: bool = False
        self._tts_observer: Callable[[str, str], None] | None = None
        self._tts_done_observer: Callable[[], None] | None = None
        self._voice_busy_checker: Callable[[], bool] | None = None
        self._head_screen = HeadScreenCoordinator(
            self._backend_play_head_screen,
            on_played=self._on_head_screen_played,
        )

    def _backend_play_head_screen(self, asset_id: str, repeat: int, priority: int) -> dict[str, Any]:
        return self.backend.play_head_screen(asset_id, repeat=repeat, priority=priority)

    def _on_head_screen_played(self, asset_id: str, repeat: int, source: str, layer: int) -> None:
        self.last_head_screen = asset_id
        self.state.publish_event(
            "head_screen",
            "played",
            {"asset_id": asset_id, "repeat": repeat, "source": source, "layer": layer},
        )

    def set_tts_observer(self, cb: Callable[[str, str], None] | None) -> None:
        """Register callback(text, lang) fired before AimDK TTS so voice echo guard arms."""
        with self._nav_lock:
            self._tts_observer = cb

    def set_tts_done_observer(self, cb: Callable[[], None] | None) -> None:
        """Register callback() fired once AimDK arrival TTS finishes/cancels."""
        with self._nav_lock:
            self._tts_done_observer = cb

    def set_voice_busy_checker(self, cb: Callable[[], bool] | None) -> None:
        """Register callback() returning True while LinkSoul voice channel is actively busy."""
        with self._nav_lock:
            self._voice_busy_checker = cb

    def _fire_tts_done_observer(self) -> None:
        with self._nav_lock:
            cb = self._tts_done_observer
        if cb is not None:
            try:
                cb()
            except Exception:
                logger.exception("tts_done_observer_failed")

    def _is_voice_busy(self) -> bool:
        with self._nav_lock:
            checker = self._voice_busy_checker
        if checker is None:
            return False
        try:
            return bool(checker())
        except Exception:
            logger.exception("voice_busy_checker_failed")
            return False

    def _renew_lease_if_supported(self) -> None:
        ensure = getattr(self.backend, "ensure_lease", None)
        if not callable(ensure):
            return
        try:
            ensure()
        except Exception:
            logger.debug("lease_renew_best_effort_failed", exc_info=True)

    def _wait_voice_idle(self, stop_event: threading.Event, max_sec: float) -> bool:
        """Wait cancellably for LinkSoul voice channel to become idle, up to max_sec."""
        if max_sec <= 0:
            return not self._is_voice_busy()
        deadline = time.monotonic() + max_sec
        poll_step = 0.05 if self.state.mock else 0.2
        while not stop_event.is_set():
            if not self._is_voice_busy():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            self._renew_lease_if_supported()
            if stop_event.wait(min(poll_step, remaining)):
                return False
        return False

    def navigation_mode(self) -> str:
        """Return fine-grained navigation mode: outbound | returning | return_paused | dwelling | idle."""
        active = self.state.get_active_task()
        phase = str((active or {}).get("phase") or "").upper() if isinstance(active, dict) else ""
        active_kind = str((active or {}).get("kind") or "") if isinstance(active, dict) else ""
        active_poi = str((active or {}).get("poi_id") or "") if isinstance(active, dict) else ""
        active_target = str((active or {}).get("target_poi") or active_poi) if isinstance(active, dict) else ""

        with self._nav_lock:
            in_motion = self._nav_in_motion
            nav_target = self._nav_target_poi

        if in_motion:
            if nav_target == "welcome_origin" or phase == "RETURNING_ORIGIN" or active_target == "welcome_origin":
                return "returning"
            return "outbound"

        if active_kind in ("nav", "vip_welcome"):
            if phase == "RETURNING_ORIGIN":
                return "returning"
            if phase == "RETURN_PAUSED":
                return "return_paused"
            if phase in ("DWELLING", "WAITING_CONVERSATION"):
                return "dwelling"
            if phase in ("STARTING", "NAVIGATING"):
                if active_poi == "welcome_origin" or active_target == "welcome_origin":
                    return "returning"
                return "outbound"
        return "idle"

    def is_navigating(self) -> bool:
        """Return True while the robot is actively moving in an outbound or return leg."""
        return self.navigation_mode() in ("outbound", "returning")

    def note_chat_activity(self, *, is_farewell: bool = False) -> None:
        """Record guest conversation activity to refresh RETURN_PAUSED / DWELLING timers."""
        with self._nav_lock:
            self._chat_last_activity_at = time.monotonic()
            self._chat_farewell_hint = bool(is_farewell)
            ev = self._chat_activity_event
        if ev is not None:
            ev.set()

    def pause_return_for_chat(self, reason: str = "guest_voice_intercept") -> dict[str, Any]:
        """Synchronously brake an empty return leg to welcome_origin and hold in RETURN_PAUSED."""
        active = self.state.get_active_task()
        active_kind = str((active or {}).get("kind") or "") if isinstance(active, dict) else ""
        active_phase = str((active or {}).get("phase") or "").upper() if isinstance(active, dict) else ""

        with self._nav_lock:
            owner_id = self._nav_owner_id
            task_id = self._nav_task_id
            in_motion = self._nav_in_motion
            target_poi = self._nav_target_poi
            pause_ev = self._return_pause_event
            wake_ev = self._leg_wake_event

            is_returning = (
                owner_id is not None
                and in_motion
                and target_poi == "welcome_origin"
                and (active_kind in ("nav", "vip_welcome") or active_phase == "RETURNING_ORIGIN")
            )
            if not is_returning:
                return {"ok": False, "paused": False, "reason": "not_returning"}

            self._nav_in_motion = False
            self._chat_last_activity_at = time.monotonic()
            self._chat_farewell_hint = False

        if pause_ev is not None:
            pause_ev.set()
        if wake_ev is not None:
            wake_ev.set()

        if task_id is not None:
            try:
                self.backend.cancel_nav(task_id)
            except RobotBackendError as exc:
                logger.error("pause_return_cancel_nav_failed task_id=%s reason=%s detail=%s", task_id, reason, exc.detail)

        self.state.update_active_task(
            owner_id,
            {"phase": "RETURN_PAUSED", "pause_reason": reason},
            emit_event=True,
        )
        self._safe_clear_head_screen("nav", "nav_stall")
        self.state.publish_event(
            "nav",
            "return_paused",
            {"task_id": task_id, "reason": reason},
        )
        return {"ok": True, "paused": True, "task_id": task_id}

    @staticmethod
    def _is_yieldable_nav_task(task: dict[str, Any]) -> bool:
        """Return True for P4 nav states that may seamlessly yield to a new guest goto_poi."""
        if not isinstance(task, dict):
            return False
        if task.get("kind") not in ("nav", "vip_welcome"):
            return False
        phase = str(task.get("phase") or "").upper()
        return phase in ("DWELLING", "WAITING_CONVERSATION", "RETURNING_ORIGIN", "RETURN_PAUSED")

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

    def _safe_head_screen(
        self,
        asset_id: str,
        *,
        layer: int | HeadScreenPriority = HeadScreenPriority.WORKFLOW,
        source: str = "nav",
        ttl_sec: float | None = None,
    ) -> None:
        if asset_id not in HEAD_SCREEN_MAP:
            return
        try:
            self.play_head_screen(asset_id, layer=layer, source=source, ttl_sec=ttl_sec)
        except Exception:
            logger.debug("head_screen_best_effort_failed asset=%s source=%s", asset_id, source)

    def _safe_clear_head_screen(self, *sources: str) -> None:
        try:
            self._head_screen.clear_sources(list(sources))
        except Exception:
            logger.debug("head_screen_clear_best_effort_failed sources=%s", sources)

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
        """Preemption callback invoked by AppState when higher/yieldable priority preempts navigation."""
        with self._nav_lock:
            if self._nav_owner_id != owner_id:
                return
            stop_ev = self._nav_stop_event
            wake_ev = self._leg_wake_event
            chat_ev = self._chat_activity_event
            task_id = self._nav_task_id
            in_motion = self._nav_in_motion
            self._nav_owner_id = None
            self._nav_task_id = None
            self._nav_target_poi = None
            self._nav_in_motion = False
            self._nav_stop_event = None
            self._return_pause_event = None
            self._leg_wake_event = None
            self._chat_activity_event = None
        if stop_ev is not None:
            stop_ev.set()
        if wake_ev is not None:
            wake_ev.set()
        if chat_ev is not None:
            chat_ev.set()
        self._stop_arrival_gesture(reason)
        if task_id is not None and in_motion:
            try:
                self.backend.cancel_nav(task_id)
            except RobotBackendError as exc:
                logger.warning("preempt_cancel_nav_failed task_id=%s detail=%s", task_id, exc.detail)
        self._safe_clear_head_screen("nav", "nav_stall")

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

        # Short-circuit: already arrived at the same (or colocated) POI during DWELLING / WAITING_CONVERSATION,
        # or already actively returning to welcome_origin.
        active_now = self.state.get_active_task()
        if isinstance(active_now, dict) and active_now.get("kind") in ("nav", "vip_welcome"):
            active_phase = str(active_now.get("phase") or "").upper()
            active_target = str(active_now.get("target_poi") or active_now.get("poi_id") or "")
            if active_phase in ("DWELLING", "WAITING_CONVERSATION") and active_target == target_poi:
                self.note_chat_activity(is_farewell=False)
                mcap_path = ARRIVAL_GESTURE_BY_POI.get(poi_id) if self.arrival_gesture_enabled else None
                with self._nav_lock:
                    gesture_busy = self._arrival_gesture_active
                if mcap_path and not gesture_busy:
                    def _replay_pointing(path: str = mcap_path) -> None:
                        res_g = self.play_arrival_mcap(path)
                        if res_g.get("ok"):
                            with self._nav_lock:
                                self._arrival_gesture_active = True

                    threading.Thread(
                        target=_replay_pointing,
                        name=f"hotel-already-here-mcap-{poi_id}",
                        daemon=True,
                    ).start()
                return {
                    "ok": True,
                    "already_here": True,
                    "poi_id": poi_id,
                    "target_poi": target_poi,
                    "lang": lang,
                    "phase": active_phase,
                }
            if poi_id == "welcome_origin" and (
                active_phase == "RETURNING_ORIGIN" or self.navigation_mode() == "returning"
            ):
                return {
                    "ok": True,
                    "already_returning": True,
                    "poi_id": "welcome_origin",
                    "target_poi": "welcome_origin",
                    "task_id": active_now.get("task_id"),
                    "lang": lang,
                    "phase": "RETURNING_ORIGIN",
                }

        try:
            self._check_motion_interlocks(require_clearance_m=None)
        except SafetyDenied as exc:
            logger.warning("goto_denied poi=%s code=%s msg=%s", poi_id, exc.code, exc.message)
            if exc.code == "CLEARANCE_BLOCKED":
                self._safe_head_screen(
                    "hotel_banner_clearance_warn",
                    layer=HeadScreenPriority.SAFETY,
                    source="safety_clearance",
                    ttl_sec=6.0,
                )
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
            allow_same_priority_if=self._is_yieldable_nav_task,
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
        initial_phase = "RETURNING_ORIGIN" if poi_id == "welcome_origin" else "NAVIGATING"
        stop_event = threading.Event()
        pause_event = threading.Event()
        wake_event = threading.Event()
        chat_event = threading.Event()
        with self._nav_lock:
            self._nav_owner_id = nav_owner
            self._nav_task_id = int(task_id) if isinstance(task_id, int) else None
            self._nav_target_poi = target_poi
            self._nav_in_motion = True
            self._nav_stop_event = stop_event
            self._return_pause_event = pause_event
            self._leg_wake_event = wake_event
            self._chat_activity_event = chat_event
            self._chat_farewell_hint = False

        self.state.update_active_task(
            nav_owner,
            {"task_id": task_id, "phase": initial_phase},
            emit_event=True,
        )
        self._safe_head_screen(
            "hotel_expr_guiding",
            layer=HeadScreenPriority.WORKFLOW,
            source="nav",
        )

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
            "phase": initial_phase,
        }

    def _best_effort_cancel_runaway(self, task_id: int, reason: str) -> None:
        """Ensure the physical robot never keeps moving unsupervised after abnormal leg exit."""
        try:
            self.backend.cancel_nav(task_id)
        except RobotBackendError as exc:
            logger.error("nav_runaway_cancel_failed task_id=%s reason=%s detail=%s", task_id, reason, exc.detail)

    def _best_effort_stop_tts(self, trace_id: str) -> None:
        stop_fn = getattr(self.backend, "stop_tts", None)
        if not callable(stop_fn):
            return
        try:
            stop_fn(trace_id)
        except RobotBackendError as exc:
            logger.debug("arrival_tts_stop_failed trace_id=%s detail=%s", trace_id, exc.detail)

    def _wait_for_tts_done(
        self,
        tts_result: dict[str, Any],
        stop_event: threading.Event,
    ) -> None:
        """Wait (cancellably) for AimDK arrival TTS to complete before dwell/return."""
        trace_id = tts_result.get("trace_id") if isinstance(tts_result, dict) else None
        try:
            if not tts_result.get("ok"):
                return
            if not isinstance(trace_id, str) or not trace_id.strip():
                return
            initial_status = str(tts_result.get("status") or tts_result.get("tts_status") or "").upper()
            if initial_status in ("FINISHED", "COMPLETED", "STOPPED", "ABORTED", "FAILED"):
                return
            if self.arrival_tts_wait_max_sec <= 0:
                return

            status_fn = getattr(self.backend, "aimdk_tts_status", None) or getattr(self.backend, "tts_status", None)
            if not callable(status_fn):
                return

            deadline = time.monotonic() + self.arrival_tts_wait_max_sec
            while not stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning("arrival_tts_wait_timeout trace_id=%s max_sec=%.1f", trace_id, self.arrival_tts_wait_max_sec)
                    self._best_effort_stop_tts(trace_id)
                    return
                self._renew_lease_if_supported()
                try:
                    reply = status_fn(trace_id)
                except RobotBackendError as exc:
                    if exc.code in ("POLL_RATE_LIMITED", "TASK_PENDING"):
                        wait_sec = min(self.arrival_tts_poll_interval_sec, max(0.005, deadline - time.monotonic()))
                        if stop_event.wait(wait_sec):
                            self._best_effort_stop_tts(trace_id)
                            return
                        continue
                    if exc.code == "TASK_NOT_ACTIVE":
                        return
                    logger.warning("arrival_tts_status_failed trace_id=%s code=%s detail=%s", trace_id, exc.code, exc.detail)
                    return
                state_str = str(reply.get("tts_status") or reply.get("status") or "").upper()
                if state_str in ("FINISHED", "COMPLETED", "STOPPED", "ABORTED", "FAILED"):
                    return
                wait_sec = min(self.arrival_tts_poll_interval_sec, max(0.005, deadline - time.monotonic()))
                if stop_event.wait(wait_sec):
                    self._best_effort_stop_tts(trace_id)
                    return
            if stop_event.is_set():
                self._best_effort_stop_tts(trace_id)
        finally:
            if tts_result.get("ok"):
                self._fire_tts_done_observer()

    def _wait_for_arrival_gesture_done(
        self,
        gesture_result: dict[str, Any],
        stop_event: threading.Event,
    ) -> None:
        """Wait cancellably for an arrival .mcap action to finish via action_status polling."""
        if not gesture_result.get("ok"):
            return
        cmd_id = gesture_result.get("cmd_id")
        if not isinstance(cmd_id, str) or not cmd_id.strip():
            return
        initial_status = str(gesture_result.get("status") or "").upper()
        if initial_status in ("COMPLETED", "FAILED", "ABORTED"):
            with self._nav_lock:
                self._arrival_gesture_active = False
            return
        if self.arrival_gesture_wait_max_sec <= 0:
            return
        status_fn = getattr(self.backend, "action_status", None)
        if not callable(status_fn):
            return

        duration_ms = gesture_result.get("duration_ms")
        dur_cap = (float(duration_ms) / 1000.0 + 1.5) if isinstance(duration_ms, (int, float)) else self.arrival_gesture_wait_max_sec
        max_wait = min(self.arrival_gesture_wait_max_sec, max(0.05, dur_cap))
        deadline = time.monotonic() + max_wait
        poll_step = 0.05 if self.state.mock else 0.4

        while not stop_event.is_set():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                logger.warning("arrival_gesture_wait_timeout cmd_id=%s max_sec=%.2f", cmd_id, max_wait)
                return
            self._renew_lease_if_supported()
            try:
                reply = status_fn(cmd_id)
            except RobotBackendError as exc:
                if exc.code in ("POLL_RATE_LIMITED", "TASK_PENDING"):
                    if stop_event.wait(min(poll_step, max(0.005, deadline - time.monotonic()))):
                        return
                    continue
                if exc.code in ("ACTION_NOT_FOUND", "TASK_NOT_ACTIVE"):
                    with self._nav_lock:
                        self._arrival_gesture_active = False
                    return
                logger.warning("arrival_gesture_status_failed cmd_id=%s code=%s detail=%s", cmd_id, exc.code, exc.detail)
                return
            state_str = str(reply.get("status") or "").upper()
            if state_str in ("COMPLETED", "FAILED", "ABORTED"):
                with self._nav_lock:
                    self._arrival_gesture_active = False
                return
            if stop_event.wait(min(poll_step, max(0.005, deadline - time.monotonic()))):
                return

    def _wait_cancellable_with_lease(self, stop_event: threading.Event, duration_sec: float) -> bool:
        """Wait for duration_sec while periodically keeping HDU lease alive. Returns True if cancelled."""
        if duration_sec <= 0:
            return stop_event.is_set()
        deadline = time.monotonic() + duration_sec
        step = 1.5 if duration_sec > 1.5 else duration_sec
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return stop_event.is_set()
            if stop_event.wait(min(step, remaining)):
                return True
            if time.monotonic() < deadline:
                self._renew_lease_if_supported()

    def _poll_leg_until_terminal(
        self,
        task_id: int,
        stop_event: threading.Event,
        *,
        poi_id: str = "",
        lang: str = "zh",
        pause_event: threading.Event | None = None,
        wake_event: threading.Event | None = None,
    ) -> str:
        """Poll pnc/state with hard timeout, transient error tolerance, pause-for-chat, and stall recovery."""
        now = time.monotonic()
        leg_deadline = now + self.nav_leg_timeout_sec
        consecutive_errors = 0
        waiter = wake_event if wake_event is not None else stop_event

        progress_pose: tuple[float, float] | None = None
        progress_at: float = now
        last_stall_warn_at: float | None = None
        if self.nav_stall_enabled:
            try:
                init_tel = self.backend.telemetry()
                self.state.update_telemetry(init_tel)
                progress_pose = _extract_pose_xy(init_tel)
            except RobotBackendError:
                progress_pose = None

        while not stop_event.is_set() and not self.state.motion_paused:
            if pause_event is not None and pause_event.is_set():
                return "CHAT_PAUSED"
            now = time.monotonic()
            if now >= leg_deadline:
                logger.warning("nav_leg_timeout task_id=%s poi=%s timeout_sec=%.1f", task_id, poi_id, self.nav_leg_timeout_sec)
                return "TIMEOUT"

            wait_sec = min(self.nav_poll_interval_sec, max(0.005, leg_deadline - now))
            if waiter.wait(wait_sec):
                if stop_event.is_set():
                    return "CANCELLED"
                if pause_event is not None and pause_event.is_set():
                    return "CHAT_PAUSED"
            if stop_event.is_set():
                return "CANCELLED"
            if pause_event is not None and pause_event.is_set():
                return "CHAT_PAUSED"
            if self.state.motion_paused:
                return "PAUSED"

            now = time.monotonic()
            if now >= leg_deadline:
                logger.warning("nav_leg_timeout task_id=%s poi=%s timeout_sec=%.1f", task_id, poi_id, self.nav_leg_timeout_sec)
                return "TIMEOUT"

            self._renew_lease_if_supported()

            if self.nav_stall_enabled:
                try:
                    tel = self.backend.telemetry()
                    self.state.update_telemetry(tel)
                    pose_xy = _extract_pose_xy(tel)
                except RobotBackendError:
                    pose_xy = None
                if pose_xy is not None:
                    if progress_pose is None:
                        progress_pose = pose_xy
                        progress_at = now
                    elif math.hypot(pose_xy[0] - progress_pose[0], pose_xy[1] - progress_pose[1]) >= self.nav_stall_move_eps_m:
                        if last_stall_warn_at is not None:
                            self._safe_clear_head_screen("nav_stall")
                        progress_pose = pose_xy
                        progress_at = now
                        last_stall_warn_at = None
                    else:
                        stalled_sec = now - progress_at
                        if stalled_sec >= self.nav_stall_abort_sec:
                            logger.warning(
                                "nav_stalled_abort task_id=%s poi=%s stalled_sec=%.2f",
                                task_id,
                                poi_id,
                                stalled_sec,
                            )
                            return "STALLED"
                        if stalled_sec >= self.nav_stall_warn_sec and (
                            last_stall_warn_at is None or (now - last_stall_warn_at) >= self.nav_stall_warn_cooldown_sec
                        ):
                            last_stall_warn_at = now
                            self.state.publish_event(
                                "nav",
                                "stall_warn",
                                {"task_id": task_id, "poi_id": poi_id, "lang": lang, "stalled_sec": round(stalled_sec, 2)},
                            )
                            self._safe_head_screen(
                                "hotel_expr_apology",
                                layer=HeadScreenPriority.WORKFLOW,
                                source="nav_stall",
                                ttl_sec=8.0,
                            )
                            self.play_tts(stall_warn_prompt_text(lang), lang=lang, is_interrupted=True)

            try:
                reply = self.backend.pnc_state(task_id)
                consecutive_errors = 0
            except RobotBackendError as exc:
                if exc.code in ("POLL_RATE_LIMITED", "TASK_PENDING"):
                    continue
                consecutive_errors += 1
                logger.warning(
                    "nav_poll_failed task_id=%s attempt=%d/%d code=%s detail=%s",
                    task_id,
                    consecutive_errors,
                    self.nav_poll_max_consecutive_errors,
                    exc.code,
                    exc.detail,
                )
                if consecutive_errors >= self.nav_poll_max_consecutive_errors:
                    return "POLL_FAILED"
                continue

            state_str = str(reply.get("state") or "").upper()
            if stop_event.is_set():
                return "CANCELLED"
            if pause_event is not None and pause_event.is_set():
                return "CHAT_PAUSED"
            if state_str in ("SUCCEEDED", "COMPLETED", "ARRIVED"):
                return "SUCCEEDED"
            if state_str in ("CANCELLED", "CANCELED"):
                return "CANCELLED"
            if state_str in ("FAILED", "ABORTED", "UNDEFINED"):
                return "FAILED"
        if stop_event.is_set():
            return "CANCELLED"
        if pause_event is not None and pause_event.is_set():
            return "CHAT_PAUSED"
        return "PAUSED" if self.state.motion_paused else "CANCELLED"

    def _handle_abnormal_leg_exit(
        self,
        owner_id: str,
        task_id: int,
        poi_id: str,
        lang: str,
        outcome: str,
    ) -> None:
        """Cancel runaway robot motion, emit alerts/events/apology, and release active_task."""
        if outcome not in ("SUCCEEDED", "CANCELLED"):
            self._best_effort_cancel_runaway(task_id, outcome)
        if outcome == "STALLED":
            self.db.record_alert(
                "WARN",
                "NAV_STALLED",
                f"导航前往 {poi_id} 通道持续受阻超过 {self.nav_stall_abort_sec:.0f}s，已自动停止",
            )
            self.state.publish_event(
                "nav",
                "stalled",
                {"task_id": task_id, "poi_id": poi_id, "lang": lang, "status": outcome},
            )
            self.play_tts(stall_abort_prompt_text(lang), lang=lang, is_interrupted=True)
        elif outcome == "TIMEOUT":
            self.db.record_alert(
                "WARN",
                "NAV_LEG_TIMEOUT",
                f"导航前往 {poi_id} 超时（>{self.nav_leg_timeout_sec:.0f}s），已取消并释放任务锁",
            )
            self.state.publish_event(
                "nav",
                "ended",
                {"task_id": task_id, "poi_id": poi_id, "status": outcome},
            )
        else:
            self.state.publish_event(
                "nav",
                "ended",
                {"task_id": task_id, "poi_id": poi_id, "status": outcome},
            )
        self._safe_clear_head_screen("nav", "nav_stall")
        self.state.release_task(owner_id)

    def _wait_return_paused_chat(self, owner_id: str, stop_event: threading.Event) -> bool:
        """Hold in RETURN_PAUSED while guest chats; returns True when ready to resume returning."""
        max_deadline = time.monotonic() + self.return_chat_max_hold_sec
        quiet_since: float | None = None
        poll_step = 0.05 if self.state.mock else 0.15

        while not stop_event.is_set() and not self.state.motion_paused:
            if not self.state.can_run_under_owner(owner_id):
                return False
            now = time.monotonic()
            if now >= max_deadline:
                return True
            self._renew_lease_if_supported()

            if self._is_voice_busy():
                quiet_since = None
            else:
                if quiet_since is None:
                    quiet_since = now
                with self._nav_lock:
                    last_act = self._chat_last_activity_at
                    farewell = self._chat_farewell_hint
                    chat_ev = self._chat_activity_event
                    if chat_ev is not None:
                        chat_ev.clear()
                anchor = max(quiet_since, last_act)
                target_idle = self.return_chat_farewell_sec if farewell else self.return_chat_idle_sec
                if (now - anchor) >= target_idle:
                    return True
                rem_idle = max(0.005, target_idle - (now - anchor))
                rem_max = max(0.005, max_deadline - now)
                wait_sec = min(poll_step, rem_idle, rem_max)
                if stop_event.wait(wait_sec):
                    return False
                continue

            rem_max = max(0.005, max_deadline - now)
            if stop_event.wait(min(poll_step, rem_max)):
                return False
        return False

    def _run_return_to_origin_loop(
        self,
        owner_id: str,
        initial_task_id: int | None,
        lang: str,
        stop_event: threading.Event,
        *,
        from_poi: str | None = None,
    ) -> None:
        """Unified return-to-origin loop supporting pause-for-chat -> idle/farewell auto-resume."""
        current_task_id = initial_task_id
        first_leg = True

        while not stop_event.is_set() and not self.state.motion_paused:
            if not self.state.can_run_under_owner(owner_id):
                return

            if current_task_id is None:
                self._stop_arrival_gesture("nav_returning_origin")
                try:
                    self._check_motion_interlocks(require_clearance_m=None)
                    origin_goal = self._bindings.get("welcome_origin")
                    ret = self.backend.navigate("welcome_origin", origin_goal)
                except (SafetyDenied, RobotBackendError) as exc:
                    logger.warning("auto_return_origin_skipped err=%s", exc)
                    self._safe_clear_head_screen("nav", "nav_stall")
                    self.state.release_task(owner_id)
                    return

                raw_tid = ret.get("task_id")
                current_task_id = int(raw_tid) if isinstance(raw_tid, int) else None
                pause_event = threading.Event()
                wake_event = threading.Event()
                chat_event = threading.Event()
                with self._nav_lock:
                    if self._nav_owner_id != owner_id:
                        if current_task_id is not None:
                            self._best_effort_cancel_runaway(current_task_id, "owner_changed")
                        return
                    self._nav_task_id = current_task_id
                    self._nav_target_poi = "welcome_origin"
                    self._nav_in_motion = True
                    self._return_pause_event = pause_event
                    self._leg_wake_event = wake_event
                    self._chat_activity_event = chat_event
                    self._chat_farewell_hint = False

                self._safe_head_screen(
                    "hotel_expr_guiding",
                    layer=HeadScreenPriority.WORKFLOW,
                    source="nav",
                )
                self.state.update_active_task(
                    owner_id,
                    {
                        "task_id": current_task_id,
                        "poi_id": "welcome_origin",
                        "target_poi": "welcome_origin",
                        "phase": "RETURNING_ORIGIN",
                    },
                    emit_event=True,
                )
                ev_payload: dict[str, Any] = {"task_id": current_task_id, "lang": lang}
                if from_poi and first_leg:
                    ev_payload["from_poi"] = from_poi
                self.state.publish_event(
                    "nav",
                    "returning_origin" if first_leg else "return_resumed",
                    ev_payload,
                )
            else:
                with self._nav_lock:
                    if self._nav_owner_id != owner_id:
                        return
                    if self._return_pause_event is None:
                        self._return_pause_event = threading.Event()
                    if self._leg_wake_event is None:
                        self._leg_wake_event = threading.Event()
                    if self._chat_activity_event is None:
                        self._chat_activity_event = threading.Event()
                    pause_event = self._return_pause_event
                    wake_event = self._leg_wake_event

            first_leg = False
            if current_task_id is None:
                self._safe_clear_head_screen("nav", "nav_stall")
                self.state.release_task(owner_id)
                return

            ret_outcome = self._poll_leg_until_terminal(
                current_task_id,
                stop_event,
                poi_id="welcome_origin",
                lang=lang,
                pause_event=pause_event,
                wake_event=wake_event,
            )
            with self._nav_lock:
                if self._nav_owner_id == owner_id:
                    self._nav_in_motion = False

            if stop_event.is_set() or not self.state.can_run_under_owner(owner_id):
                if ret_outcome not in ("SUCCEEDED", "CANCELLED", "CHAT_PAUSED"):
                    self._best_effort_cancel_runaway(current_task_id, ret_outcome)
                return

            if ret_outcome == "CHAT_PAUSED":
                # Already braked synchronously in pause_return_for_chat(); hold until chat completes.
                should_resume = self._wait_return_paused_chat(owner_id, stop_event)
                if not should_resume or stop_event.is_set() or self.state.motion_paused:
                    return
                if not self.state.can_run_under_owner(owner_id):
                    return
                current_task_id = None
                continue

            if ret_outcome == "SUCCEEDED":
                self.state.publish_event(
                    "nav",
                    "returned_origin",
                    {"task_id": current_task_id, "poi_id": "welcome_origin", "status": ret_outcome, "lang": lang},
                )
                self._safe_clear_head_screen("nav", "nav_stall")
                self.state.release_task(owner_id)
                return

            self._handle_abnormal_leg_exit(owner_id, current_task_id, "welcome_origin", lang, ret_outcome)
            return

    def _monitor_nav_worker(
        self,
        owner_id: str,
        task_id: int,
        poi_id: str,
        lang: str,
        auto_return: bool,
        stop_event: threading.Event,
    ) -> None:
        """Non-blocking V1 M13.5 arrival lifecycle + Wave 6 pause-for-chat & seamless handoff."""
        try:
            if poi_id == "welcome_origin":
                self._run_return_to_origin_loop(owner_id, task_id, lang, stop_event)
                return

            with self._nav_lock:
                wake_ev = self._leg_wake_event
            outcome = self._poll_leg_until_terminal(
                task_id,
                stop_event,
                poi_id=poi_id,
                lang=lang,
                wake_event=wake_ev,
            )
            with self._nav_lock:
                if self._nav_owner_id == owner_id:
                    self._nav_in_motion = False

            if stop_event.is_set() or not self.state.can_run_under_owner(owner_id):
                if outcome not in ("SUCCEEDED", "CANCELLED"):
                    self._best_effort_cancel_runaway(task_id, outcome)
                return

            if outcome != "SUCCEEDED":
                self._handle_abnormal_leg_exit(owner_id, task_id, poi_id, lang, outcome)
                return

            # Arrived at guest destination: welcome screen -> yield to LinkSoul -> parallel TTS + 0.5m .mcap -> dual-wait -> dwell -> voice-aware return.
            self.state.update_active_task(owner_id, {"phase": "ARRIVED"}, emit_event=True)
            self.state.publish_event(
                "nav",
                "arrived",
                {"task_id": task_id, "poi_id": poi_id, "lang": lang},
            )
            self._safe_clear_head_screen("nav_stall")
            self._safe_head_screen(
                "hotel_expr_welcome",
                layer=HeadScreenPriority.WORKFLOW,
                source="nav",
            )

            # Briefly yield to active LinkSoul speech before firing AimDK arrival TTS.
            if self._is_voice_busy():
                self._wait_voice_idle(stop_event, self.aimdk_voice_yield_max_sec)
            if stop_event.is_set() or not self.state.can_run_under_owner(owner_id):
                self._safe_clear_head_screen("nav", "nav_stall")
                return

            prompt = arrival_prompt_text(poi_id, lang, self._pois)
            mcap_path = ARRIVAL_GESTURE_BY_POI.get(poi_id) if self.arrival_gesture_enabled else None

            tts_holder: dict[str, Any] = {}
            gesture_holder: dict[str, Any] = {}

            def _launch_tts() -> None:
                tts_holder["res"] = self.play_tts(prompt, lang=lang, is_interrupted=True)

            def _launch_mcap() -> None:
                if not mcap_path or stop_event.is_set():
                    return
                g_res = self.play_arrival_mcap(mcap_path, stop_event=stop_event)
                gesture_holder["res"] = g_res
                if g_res.get("ok"):
                    with self._nav_lock:
                        if self._nav_owner_id == owner_id:
                            self._arrival_gesture_active = True

            if mcap_path and not stop_event.is_set():
                t_tts = threading.Thread(target=_launch_tts, name=f"hotel-arr-tts-{task_id}", daemon=True)
                t_mcap = threading.Thread(target=_launch_mcap, name=f"hotel-arr-mcap-{task_id}", daemon=True)
                t_tts.start()
                t_mcap.start()
                t_tts.join()
                t_mcap.join()
            else:
                _launch_tts()

            tts_res = tts_holder.get("res") or {"ok": False}
            gesture_res = gesture_holder.get("res") or {"ok": False}

            # Dual-wait cancellably for BOTH arrival TTS and arrival .mcap before starting dwell / turning away.
            need_tts_wait = bool(
                self.arrival_tts_wait_max_sec > 0
                and tts_res.get("ok")
                and tts_res.get("trace_id")
                and str(tts_res.get("status") or tts_res.get("tts_status") or "").upper()
                not in ("FINISHED", "COMPLETED", "STOPPED", "ABORTED", "FAILED")
            )
            need_gesture_wait = bool(
                self.arrival_gesture_wait_max_sec > 0
                and gesture_res.get("ok")
                and gesture_res.get("cmd_id")
                and str(gesture_res.get("status") or "").upper()
                not in ("COMPLETED", "FAILED", "ABORTED")
            )

            if need_tts_wait or need_gesture_wait:
                if need_tts_wait:
                    self.state.update_active_task(owner_id, {"phase": "SPEAKING_ARRIVAL"}, emit_event=True)
                waiters: list[threading.Thread] = []
                if need_tts_wait:
                    waiters.append(
                        threading.Thread(
                            target=self._wait_for_tts_done,
                            args=(tts_res, stop_event),
                            name=f"hotel-wait-tts-{task_id}",
                            daemon=True,
                        )
                    )
                elif tts_res.get("ok"):
                    self._fire_tts_done_observer()
                if need_gesture_wait:
                    waiters.append(
                        threading.Thread(
                            target=self._wait_for_arrival_gesture_done,
                            args=(gesture_res, stop_event),
                            name=f"hotel-wait-mcap-{task_id}",
                            daemon=True,
                        )
                    )
                for w in waiters:
                    w.start()
                for w in waiters:
                    w.join()
            elif tts_res.get("ok"):
                self._fire_tts_done_observer()

            if stop_event.is_set() or not self.state.can_run_under_owner(owner_id):
                self._stop_arrival_gesture("tts_wait_cancelled")
                return

            if not auto_return or self.state.motion_paused:
                self._safe_head_screen(
                    "hotel_expr_welcome",
                    layer=HeadScreenPriority.WORKFLOW,
                    source="nav",
                    ttl_sec=self.arrival_screen_hold_sec,
                )
                self.state.release_task(owner_id)
                return

            dwell_started = time.monotonic()
            dwell_cap = dwell_started + max(self.return_dwell_sec, self.return_chat_max_hold_sec)
            self.state.update_active_task(
                owner_id,
                {"phase": "DWELLING", "dwell_sec": self.return_dwell_sec},
                emit_event=True,
            )
            if self._wait_cancellable_with_lease(stop_event, self.return_dwell_sec):
                self._stop_arrival_gesture("dwell_cancelled")
                return

            # If guest chatted during dwell, hold until return_dwell_sec elapses after last activity (capped).
            while not stop_event.is_set() and not self.state.motion_paused and self.state.can_run_under_owner(owner_id):
                now = time.monotonic()
                if now >= dwell_cap:
                    break
                with self._nav_lock:
                    last_act = self._chat_last_activity_at
                if last_act <= dwell_started:
                    break
                rem_after_chat = (last_act + self.return_dwell_sec) - now
                if rem_after_chat <= 0:
                    break
                if self._wait_cancellable_with_lease(stop_event, min(rem_after_chat, dwell_cap - now)):
                    self._stop_arrival_gesture("dwell_cancelled")
                    return

            if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
                self._stop_arrival_gesture("dwell_interrupted")
                return

            # Defer return-to-origin while a guest is actively speaking with LinkSoul.
            if self._is_voice_busy() and self.return_voice_defer_max_sec > 0:
                self.state.update_active_task(
                    owner_id,
                    {"phase": "WAITING_CONVERSATION"},
                    emit_event=True,
                )
                defer_deadline = time.monotonic() + self.return_voice_defer_max_sec
                idle_ok = self._wait_voice_idle(stop_event, self.return_voice_defer_max_sec)
                if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
                    self._stop_arrival_gesture("conversation_defer_interrupted")
                    return
                if idle_ok:
                    grace = min(1.0, max(0.0, defer_deadline - time.monotonic()))
                    if grace > 0.05 and not self.state.mock:
                        if self._wait_cancellable_with_lease(stop_event, grace):
                            self._stop_arrival_gesture("conversation_grace_cancelled")
                            return
                        if self._is_voice_busy():
                            rem = max(0.0, defer_deadline - time.monotonic())
                            if rem > 0:
                                self._wait_voice_idle(stop_event, rem)

            if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
                self._stop_arrival_gesture("return_interrupted")
                return

            self._run_return_to_origin_loop(
                owner_id,
                None,
                lang,
                stop_event,
                from_poi=poi_id,
            )
        except Exception:
            logger.exception("nav_arrival_monitor_failed owner=%s poi=%s", owner_id, poi_id)
            with self._nav_lock:
                active_tid = self._nav_task_id if self._nav_owner_id == owner_id else None
                was_moving = self._nav_in_motion if self._nav_owner_id == owner_id else False
            if active_tid is not None and was_moving:
                self._best_effort_cancel_runaway(active_tid, "monitor_error")
            self._stop_arrival_gesture("monitor_error")
            self._safe_clear_head_screen("nav", "nav_stall")
            self.state.release_task(owner_id)
        finally:
            with self._nav_lock:
                if self._nav_owner_id == owner_id and not self.state.can_run_under_owner(owner_id):
                    self._nav_owner_id = None
                    self._nav_task_id = None
                    self._nav_target_poi = None
                    self._nav_in_motion = False
                    self._nav_stop_event = None
                    self._return_pause_event = None
                    self._leg_wake_event = None
                    self._chat_activity_event = None

    def cancel_nav(self, *, return_origin: bool = True, lang: str = "zh") -> dict[str, Any]:
        """Cancel active navigation or arrival dwell. Never moves to origin when already idle."""
        active = self.state.get_active_task()
        with self._nav_lock:
            owner_id = self._nav_owner_id
            stop_ev = self._nav_stop_event
            wake_ev = self._leg_wake_event
            chat_ev = self._chat_activity_event
            tracked_task_id = self._nav_task_id
            in_motion = self._nav_in_motion
            self._nav_owner_id = None
            self._nav_task_id = None
            self._nav_target_poi = None
            self._nav_in_motion = False
            self._nav_stop_event = None
            self._return_pause_event = None
            self._leg_wake_event = None
            self._chat_activity_event = None

        active_kind = active.get("kind") if active else None
        is_nav_task = active_kind in ("nav", "vip_welcome")

        if owner_id is None and not is_nav_task:
            if stop_ev is not None:
                stop_ev.set()
            if wake_ev is not None:
                wake_ev.set()
            if chat_ev is not None:
                chat_ev.set()
            self._stop_arrival_gesture("idle_cancel")
            return {
                "ok": True,
                "was_idle": True,
                "cancelled_task_id": None,
                "returning_origin": False,
                "detail": "",
            }

        if stop_ev is not None:
            stop_ev.set()
        if wake_ev is not None:
            wake_ev.set()
        if chat_ev is not None:
            chat_ev.set()
        self._stop_arrival_gesture("nav_cancelled")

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
            self.db.record_alert("WARN", "NAV_CANCEL_FAILED", f"取消导航任务 {task_id} 失败: {exc.detail}")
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
            self._safe_clear_head_screen("nav", "nav_stall")
        return {
            "ok": cancelled,
            "was_idle": False,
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
            if exc.code == "CLEARANCE_BLOCKED":
                self._safe_head_screen(
                    "hotel_banner_clearance_warn",
                    layer=HeadScreenPriority.SAFETY,
                    source="safety_clearance",
                    ttl_sec=6.0,
                )
            self.state.publish_event(
                "safety",
                "gesture_denied",
                {"gesture_id": gesture_id, "code": exc.code, "message": exc.message},
            )
            return {"ok": False, "error": exc.code, "detail": exc.message}
        except RobotBackendError as exc:
            logger.error("gesture_telemetry_failed id=%s code=%s detail=%s", gesture_id, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        # Allow gestures while parked in DWELLING / WAITING_CONVERSATION / RETURN_PAUSED
        # without clobbering active_task or breaking auto-return.
        effective_owner = owner_id
        if effective_owner is None:
            active_now = self.state.get_active_task()
            with self._nav_lock:
                moving_now = self._nav_in_motion
            if (
                isinstance(active_now, dict)
                and active_now.get("kind") in ("nav", "vip_welcome")
                and str(active_now.get("phase") or "").upper() in ("DWELLING", "WAITING_CONVERSATION", "RETURN_PAUSED")
                and not moving_now
            ):
                effective_owner = str(active_now.get("owner_id") or "")
                self.note_chat_activity(is_farewell=False)

        reused_owner = bool(effective_owner and self.state.can_run_under_owner(effective_owner))
        temp_owner: str | None = None
        if not reused_owner:
            temp_owner = effective_owner or f"action:{gesture_id}:{uuid4().hex[:8]}"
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

    def play_arrival_mcap(self, path: str, *, stop_event: threading.Event | None = None) -> dict[str, Any]:
        """Play arrival pointing gesture with 0.5m tiered clearance (cancellable settle retry on MOTION_UNSAFE/CHANNEL_BUSY)."""
        action_id, duration_ms = ARRIVAL_GESTURE_META.get(path, ("point_front", 8000))
        deadline = time.monotonic() + self.arrival_mcap_settle_max_sec
        retry_step = 0.05 if self.state.mock else 0.25
        while True:
            if stop_event is not None and stop_event.is_set():
                return {"ok": False, "skipped": True, "error": "CANCELLED", "detail": "cancelled before arrival mcap"}
            try:
                self._check_motion_interlocks(require_clearance_m=ARRIVAL_GESTURE_CLEARANCE_M)
                res = self.backend.play_mcap(
                    path,
                    clearance_m=ARRIVAL_GESTURE_CLEARANCE_M,
                    action_id=action_id,
                    duration_ms=duration_ms,
                )
                return {
                    "ok": True,
                    "skipped": False,
                    "action_id": action_id,
                    "cmd_id": res.get("cmd_id"),
                    "status": res.get("status", "STARTED"),
                    "duration_ms": duration_ms,
                }
            except SafetyDenied as exc:
                logger.info("arrival_mcap_skipped code=%s msg=%s path=%s", exc.code, exc.message, path)
                return {"ok": False, "skipped": True, "error": exc.code, "detail": exc.message}
            except RobotBackendError as exc:
                remaining = deadline - time.monotonic()
                if exc.code in ("MOTION_UNSAFE", "CHANNEL_BUSY") and remaining > 0:
                    logger.info("arrival_mcap_settle_retry code=%s remaining=%.2fs path=%s", exc.code, remaining, path)
                    wait_sec = min(retry_step, remaining)
                    if stop_event is not None:
                        if stop_event.wait(wait_sec):
                            return {"ok": False, "skipped": True, "error": "CANCELLED", "detail": "cancelled during settle"}
                    else:
                        time.sleep(wait_sec)
                    continue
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
        """TTS is never blocked by motion_paused. Fires registered echo-guard observer."""
        with self._nav_lock:
            observer = self._tts_observer
        if observer is not None:
            try:
                observer(text, lang)
            except Exception:
                logger.exception("tts_observer_failed lang=%s", lang)
        try:
            res = self.backend.play_tts(text, lang=lang, is_interrupted=is_interrupted)
            return {"ok": True, **res}
        except RobotBackendError as exc:
            logger.error("tts_failed code=%s detail=%s", exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def play_head_screen(
        self,
        asset_id: str,
        *,
        repeat: int | None = None,
        priority: int = 100,
        layer: int | HeadScreenPriority | None = None,
        source: str = "manual",
        ttl_sec: float | None = None,
    ) -> dict[str, Any]:
        item = HEAD_SCREEN_MAP.get(asset_id)
        if item is None:
            return {"ok": False, "error": "UNKNOWN_ASSET", "detail": f"未知头屏素材: {asset_id}"}
        raw_repeat = item["default_repeat"] if repeat is None else repeat
        if isinstance(raw_repeat, bool) or int(raw_repeat) not in (-1, 1):
            return {"ok": False, "error": "INVALID_REPEAT", "detail": "repeat 必须为 -1 或 1"}
        effective_repeat = int(raw_repeat)
        eff_layer = HeadScreenPriority.WORKFLOW if layer is None else layer
        clean_source = str(source or "manual").strip() or "manual"
        try:
            if clean_source == "manual" and asset_id == "hotel_expr_neutral":
                return self._head_screen.clear_sources(["manual", "ota", "dialogue"])
            return self._head_screen.set_slot(
                clean_source,
                asset_id,
                repeat=effective_repeat,
                wire_priority=priority,
                layer=eff_layer,
                ttl_sec=ttl_sec,
            )
        except RobotBackendError as exc:
            logger.warning("head_screen_failed asset=%s source=%s detail=%s", asset_id, clean_source, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def clear_head_screen_source(self, source: str) -> dict[str, Any]:
        try:
            return self._head_screen.clear_source(source)
        except RobotBackendError as exc:
            logger.warning("head_screen_clear_failed source=%s detail=%s", source, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

    def show_ota_qr(self, lang: str = "zh", *, ttl_sec: float = 15.0) -> dict[str, Any]:
        norm = lang if lang in ("zh", "en", "ja", "ko") else "zh"
        return self.play_head_screen(
            f"hotel_ota_qr_{norm}",
            repeat=-1,
            layer=HeadScreenPriority.OTA,
            source="ota",
            ttl_sec=ttl_sec,
        )

    def trigger_estop(self, reason: str = "dashboard_estop") -> dict[str, Any]:
        # P0 Estop unconditionally preempts every task and pauses motion.
        self.state.preempt_all(TaskPriority.ESTOP, f"estop:{reason}")
        self.state.set_motion_paused(True, f"急停触发: {reason}")
        self.db.record_alert("CRITICAL", "ESTOP_TRIGGERED", reason)
        self._safe_head_screen(
            "hotel_banner_clearance_warn",
            layer=HeadScreenPriority.SAFETY,
            source="safety_estop",
            ttl_sec=None,
        )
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
        self._safe_clear_head_screen("safety_estop")
        self.state.publish_event("safety", "estop_cleared", {"reason": reason})
        return {"ok": True, "reason": reason, **res}

    def shutdown(self) -> None:
        with self._nav_lock:
            stop_ev = self._nav_stop_event
            wake_ev = self._leg_wake_event
            chat_ev = self._chat_activity_event
            thread = self._nav_monitor_thread
            self._nav_stop_event = None
            self._return_pause_event = None
            self._leg_wake_event = None
            self._chat_activity_event = None
            self._nav_monitor_thread = None
        if stop_ev is not None:
            stop_ev.set()
        if wake_ev is not None:
            wake_ev.set()
        if chat_ev is not None:
            chat_ev.set()
        if thread is not None and thread.is_alive():
            thread.join(timeout=1.0)
        self._head_screen.shutdown()
        close_fn = getattr(self.backend, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                logger.exception("robot_backend_close_failed")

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
