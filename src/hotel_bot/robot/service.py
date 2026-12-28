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
from ..config import Settings
from ..knowledge import DiningVenue, HotelKnowledge, spoken_floor
from ..state import AppState, TaskPriority, priority_label
from .backend import MCAP_ACTION_META, RobotBackend, RobotBackendError
from .head_screen import HeadScreenCoordinator, HeadScreenPriority


logger = logging.getLogger(__name__)

DEFAULT_MOTION_CLEARANCE_M = 2.0
ARRIVAL_GESTURE_CLEARANCE_M = 0.5
LOW_BATTERY_THRESHOLD_PCT = 15
DEFAULT_LOBBY_TOUR_POIS: tuple[str, ...] = ("front_desk", "self_checkin", "ballroom", "elevator", "restroom")

# All 11 verified gestures + 5 verified dances matching hdu_bridge/resource_map.json verbatim.
GESTURE_RESOURCES: dict[str, tuple[str, str, float]] = {
    "wave_hands": ("action", "v32_danhui_Skeleton0_ta", DEFAULT_MOTION_CLEARANCE_M),
    "bow_welcome": ("action", "v31_jugongzhixie2_Skeleton1", DEFAULT_MOTION_CLEARANCE_M),
    "hand_heart": ("action", "v31_heart_pose", DEFAULT_MOTION_CLEARANCE_M),
    "photo_pose": ("action", "v31_heart_pose", DEFAULT_MOTION_CLEARANCE_M),
    "point_left": ("action", "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap", DEFAULT_MOTION_CLEARANCE_M),
    "point_right": ("action", "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap", DEFAULT_MOTION_CLEARANCE_M),
    "point_front": ("action", "/agibot/data/resources/default/motion/guide_towards/wbc.mcap", DEFAULT_MOTION_CLEARANCE_M),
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

# Arrival pointing gestures by POI (0.5m tiered clearance).
# Single source of truth: maps each POI to a logical action ID, then derives .mcap paths from GESTURE_RESOURCES.
ARRIVAL_GESTURE_ACTION_BY_POI: dict[str, str] = {
    "restroom": "point_front",
    "front_desk": "point_left",
    "luggage": "point_left",
    "self_checkin": "point_left",
    "elevator": "point_front",
    "restaurant": "point_front",
    "ballroom": "point_right",
}
ARRIVAL_GESTURE_BY_POI: dict[str, str] = {
    poi: GESTURE_RESOURCES[aid][1] for poi, aid in ARRIVAL_GESTURE_ACTION_BY_POI.items()
}
ARRIVAL_GESTURE_META: dict[str, tuple[str, int]] = dict(MCAP_ACTION_META)

# On-site directions from the existing corridor entrance. The bar has no robot POI.
LOBBY_BAR_ARRIVAL_PROMPTS = {
    "zh": "您好，请沿着我正前方的通道往前走，左手边就是{name}啦。祝您度过愉快的时光！",
    "en": "Please follow the hallway straight ahead of me. You’ll find {name} on your left. Enjoy your visit!",
    "ja": "正面の通路をまっすぐお進みください。左手に{name}がございます。どうぞごゆっくりお過ごしください。",
    "ko": "정면의 통로를 따라 쭉 가시면 왼쪽에 {name}가 있습니다. 즐거운 시간 보내세요!",
}

# Directions refer to the robot's final pose. Only speak them after arrival.
ARRIVAL_PROMPTS: dict[str, dict[str, str]] = {
    "restroom": {
        "zh": "卫生间就在我正前方，您可以留意墙上的标识哦。",
        "en": "The restroom is straight ahead. Just follow the signs on the wall.",
        "ja": "お手洗いはこの先です。壁の案内表示をご覧ください。",
        "ko": "화장실은 바로 앞에 있습니다. 벽에 있는 안내 표지를 따라가시면 됩니다.",
    },
    "front_desk": {
        "zh": "您好，这边就是酒店前台，入住、退房都可以在这里办理。",
        "en": "Here’s the front desk. You can check in or check out here.",
        "ja": "こちらがフロントです。チェックインもチェックアウトもこちらで承ります。",
        "ko": "여기가 프런트입니다. 여기서 체크인과 체크아웃을 하실 수 있습니다.",
    },
    "luggage": {
        "zh": "这边就是前台，请向工作人员咨询行李寄存。",
        "en": "Here’s the front desk. Please ask the staff about luggage storage.",
        "ja": "こちらがフロントです。お荷物のお預かりについてご相談ください。",
        "ko": "여기가 프런트입니다. 수하물 보관은 직원에게 문의해 주세요.",
    },
    "self_checkin": {
        "zh": "已到达自助入住机，请在屏幕点击“有预订入住”并按提示刷身份证办理，祝您办理顺利。",
        "en": "We have arrived at the Self Check-in Kiosk. Please tap check-in on the screen and follow the prompts to scan your ID.",
        "ja": "セルフチェックイン機に到着いたしました。画面の案内に沿って手続きを進めてください。",
        "ko": "셀프 체크인 기기에 도착했습니다. 화면 안내에 따라 신분증을 스캔하고 체크인을 진행해 주세요.",
    },
    "elevator": {
        "zh": "您好，请沿着我正前方的通道直走。看到告示牌后向右转，就是电梯啦。",
        "en": "Go straight down the hallway ahead of me. Turn right at the notice board and you’ll see the elevators.",
        "ja": "正面の通路をまっすぐお進みください。掲示板のところを右に曲がると、エレベーターがございます。",
        "ko": "정면의 통로를 따라 쭉 가세요. 안내판에서 오른쪽으로 도시면 엘리베이터가 보입니다.",
    },
    "restaurant": {
        "zh": "请沿着我正前方的通道直走，在告示牌处右转。前往{name}，请乘电梯到{floor}楼。祝您用餐愉快！",
        "en": "Go straight down the hallway ahead of me and turn right at the notice board. Take the elevator to the {floor} floor for {name}. Enjoy your meal!",
        "ja": "正面の通路をまっすぐ進み、掲示板のところを右にお曲がりください。{name}へはエレベーターで{floor}階にお上がりください。",
        "ko": "정면의 통로를 따라 쭉 가다가 안내판에서 오른쪽으로 도세요. {name}에 가시려면 엘리베이터를 타고 {floor}층으로 올라가세요. 맛있게 드세요!",
    },
    "ballroom": {
        "zh": "已到达四季国际宴会厅，请向前进入会议与宴会区域，祝您参会愉快，有需要随时叫我。",
        "en": "We have arrived at the Four Seasons Ballroom. Please head right inside for the conference and banquet area. Have a wonderful event!",
        "ja": "フォーシーズンズ宴会場に到着いたしました。前方の会議・宴会エリアへお進みください。",
        "ko": "포시즌스 연회장에 도착했습니다. 앞쪽 회의 및 연회 구역으로 입장해 주세요. 즐거운 행사 되세요.",
    },
    "welcome_origin": {
        "zh": "已到达大堂迎宾原点，随时欢迎为您提供迎宾引导与酒店咨询。",
        "en": "We have arrived at the Welcome Origin in the lobby. Let me know anytime if I can assist you.",
        "ja": "ロビーのウェルカム原点に到着いたしました。ご案内やご質問がございましたらお気軽にお声がけください。",
        "ko": "로비 웰컴 원점에 도착했습니다. 안내나 문의가 있으시면 언제든 말씀해 주세요.",
    },
}

TOUR_SAFETY_APOLOGY_PROMPTS: dict[str, str] = {
    "zh": "抱歉，当前安全保护已拦截本次移动（{reason}），多点位导览暂已停止，如需帮助请联系前台。",
    "en": "Sorry, motion was blocked by safety protection, so this lobby tour has stopped. Please contact the Front Desk for help.",
    "ja": "申し訳ございません。安全保護により移動が制限されたため、ロビー案内を停止いたしました。フロントまでお声がけください。",
    "ko": "죄송합니다. 안전 보호로 이동이 제한되어 로비 안내를 중단했습니다. 도움이 필요하시면 프런트에 문의해 주세요.",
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

TOUR_TRANSITION_PROMPTS: dict[str, str] = {
    "zh": "下一站为您介绍{name}，请随我来。",
    "en": "Next stop: the {name}. Please follow me.",
    "ja": "次は{name}をご案内いたします。どうぞついてお越しください。",
    "ko": "다음 안내 지점은 {name}입니다. 저를 따라와 주세요.",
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
    {"id": "point_left", "label": "左向指引", "kind": "action", "clearance_m": 2.0},
    {"id": "point_right", "label": "右向指引", "kind": "action", "clearance_m": 2.0},
    {"id": "point_front", "label": "前方指引", "kind": "action", "clearance_m": 2.0},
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
# Internal program clips share the existing HFA player, not the manual asset palette.
PHOTO_CLIPS = {n: f"hotel_p2_countdown_{n}" for n in range(1, 11)}
HEAD_SCREEN_MAP.update({key: {"asset_id": key, "default_repeat": 1} for key in PHOTO_CLIPS.values()})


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
    if name := poi.get(f"guide_name_{lang}"):
        return str(name)
    if lang == "en":
        return str(poi.get("name_en") or poi_id)
    if lang in ("ja", "ko"):
        key = f"name_{lang}"
        if poi.get(key):
            return str(poi[key])
        script = r"[\u3040-\u30ff]" if lang == "ja" else r"[\uac00-\ud7af]"
        for trig in list(poi.get("guide_targets") or []) + list(poi.get("voice_triggers") or []):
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


def tour_safety_apology_text(reason: str, lang: str) -> str:
    norm = lang if lang in TOUR_SAFETY_APOLOGY_PROMPTS else "zh"
    if norm == "zh":
        return TOUR_SAFETY_APOLOGY_PROMPTS["zh"].format(reason=reason)
    return TOUR_SAFETY_APOLOGY_PROMPTS[norm]


def tour_transition_prompt_text(
    poi_id: str,
    lang: str,
    pois_by_id: dict[str, dict[str, Any]] | None = None,
) -> str:
    norm = lang if lang in TOUR_TRANSITION_PROMPTS else "zh"
    name = localized_poi_name((pois_by_id or {}).get(poi_id), poi_id, norm)
    return TOUR_TRANSITION_PROMPTS[norm].format(name=name)


def dining_route_poi(venue: DiningVenue) -> str | None:
    """Apply the same stop policy to requests, confirmations and motion dispatch."""
    if venue.key == "lobby_bar":
        # The on-site walking directions apply only while FAQ 063 places the bar on 1F.
        return "elevator" if venue.floor == 1 else None
    if venue.floor <= 1:
        return None
    return "restaurant" if venue.key == "restaurant" else "elevator"


def arrival_prompt_text(poi_id: str, lang: str, pois_by_id: dict[str, dict[str, Any]] | None = None,
                        *, dining: DiningVenue | None = None) -> str:
    norm_lang = lang if lang in ("zh", "en", "ja", "ko") else "zh"
    prompts = ARRIVAL_PROMPTS.get(poi_id)
    if poi_id == "restaurant" and dining is None:
        dining = HotelKnowledge(Settings().load_knowledge_text(), {}).dining["restaurant"]
    if dining and poi_id in ("restaurant", "elevator"):
        if dining.key == "lobby_bar":
            return LOBBY_BAR_ARRIVAL_PROMPTS[norm_lang].format(name=dining.spoken_name(norm_lang))
        return ARRIVAL_PROMPTS["restaurant"][norm_lang].format(
            name=dining.spoken_name(norm_lang), floor=spoken_floor(dining.floor, norm_lang),
        )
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

    def __init__(self, code: str, message: str, *, min_obstacle_m: float | None = None) -> None:
        self.code = code
        self.message = message
        self.min_obstacle_m = min_obstacle_m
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
        knowledge: HotelKnowledge | None = None,
        bindings_path: str = "",
        auto_return_origin: bool = True,
        return_dwell_sec: float = 3.0,
        tour_stop_dwell_sec: float | None = None,
        arrival_gesture_enabled: bool = True,
        nav_poll_interval_sec: float | None = None,
        nav_leg_timeout_sec: float = 120.0,
        nav_poll_max_consecutive_errors: int = 3,
        nav_stall_enabled: bool | None = None,
        nav_stall_warn_sec: float = 12.0,
        nav_stall_warn_cooldown_sec: float = 15.0,
        nav_stall_abort_sec: float = 40.0,
        nav_stall_move_eps_m: float = 0.15,
        arrival_tts_wait_max_sec: float = 15.0,
        arrival_tts_poll_interval_sec: float | None = None,
        arrival_mcap_settle_max_sec: float = 1.5,
        arrival_gesture_wait_max_sec: float = 10.0,
        aimdk_voice_yield_max_sec: float = 1.5,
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
        self._knowledge = knowledge
        self._bindings = self._load_bindings(bindings_path)
        self.last_head_screen = "hotel_expr_neutral"
        self.auto_return_origin = bool(auto_return_origin)
        self.return_dwell_sec = max(0.0, float(return_dwell_sec))
        self.tour_stop_dwell_sec = (
            max(0.0, float(tour_stop_dwell_sec))
            if tour_stop_dwell_sec is not None
            else (0.05 if state.mock else 0.8)
        )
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
        self._uncancelled_nav_task_id: int | None = None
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
        self._nav_cue_checker: Callable[[], bool] | None = None
        self._tts_wake_event = threading.Event()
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

    def set_nav_cue_checker(self, cb: Callable[[], bool] | None) -> None:
        """Register callback() returning True when active LinkSoul speech is only a nav departure cue."""
        with self._nav_lock:
            self._nav_cue_checker = cb

    def notify_external_tts_activity(self) -> None:
        """Wake any active AimDK TTS status poll immediately (never marks AimDK TTS complete by itself)."""
        self._tts_wake_event.set()

    def on_external_tts_finished(self) -> None:
        """Alias for notify_external_tts_activity()."""
        self.notify_external_tts_activity()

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

    def _is_nav_departure_cue_only(self) -> bool:
        with self._nav_lock:
            checker = self._nav_cue_checker
        if checker is None:
            return False
        try:
            return bool(checker())
        except Exception:
            logger.exception("nav_cue_checker_failed")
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
        active_mode = str((active or {}).get("mode") or "").lower() if isinstance(active, dict) else ""
        active_poi = str((active or {}).get("poi_id") or "") if isinstance(active, dict) else ""
        active_target = str((active or {}).get("target_poi") or active_poi) if isinstance(active, dict) else ""

        with self._nav_lock:
            in_motion = self._nav_in_motion
            nav_target = self._nav_target_poi

        if in_motion:
            if active_mode == "tour" and phase in ("STARTING", "NAVIGATING"):
                return "outbound"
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
                if active_mode == "tour":
                    return "outbound"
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
        active_mode = str((active or {}).get("mode") or "").lower() if isinstance(active, dict) else ""

        with self._nav_lock:
            owner_id = self._nav_owner_id
            task_id = self._nav_task_id
            in_motion = self._nav_in_motion
            target_poi = self._nav_target_poi
            pause_ev = self._return_pause_event
            wake_ev = self._leg_wake_event

            is_returning = (
                owner_id is not None
                and target_poi == "welcome_origin"
                and not (pause_ev is not None and pause_ev.is_set())
                and (in_motion or active_phase == "RETURNING_ORIGIN")
                and not (active_mode == "tour" and active_phase in ("STARTING", "NAVIGATING"))
                and (active_kind in ("nav", "vip_welcome") or active_phase == "RETURNING_ORIGIN")
            )
            if not is_returning:
                return {"ok": False, "paused": False, "reason": "not_returning"}

            self._nav_in_motion = False
            self._chat_last_activity_at = time.monotonic()
            self._chat_farewell_hint = False
            if pause_ev is not None:
                pause_ev.set()

        if task_id is not None:
            try:
                self.backend.cancel_nav(task_id)
                with self._nav_lock:
                    if self._uncancelled_nav_task_id == task_id:
                        self._uncancelled_nav_task_id = None
            except RobotBackendError as exc:
                with self._nav_lock:
                    self._uncancelled_nav_task_id = task_id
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
        if wake_ev is not None:
            wake_ev.set()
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

    def _navigation_goal(self, poi_id: str, target_poi: str) -> dict[str, Any] | None:
        """Keep the arrival directions paired with the intended physical stop."""
        goal = self._bindings.get(target_poi) or self._bindings.get(poi_id)
        source = self._pois.get(target_poi, {}).get("required_pose_source")
        if not source or goal is None:
            return goal

        # A restored map-point binding would still send guests down the corridor
        # even after editing its display coordinates. The bridge sends payload.pose.
        target = goal.get("target")
        payload = goal.get("payload")
        if (
            goal.get("path") != "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D"
            or not isinstance(target, dict)
            or target.get("source") != source
            or not all(type(target.get(k)) in (float, int) and math.isfinite(target[k]) for k in ("x", "y", "yaw"))
            or not isinstance(payload, dict)
            or "target_id" in payload
            or payload.get("pose") != {
                "position": {"x": target["x"], "y": target["y"]},
                "angle": target["yaw"],
            }
        ):
            raise RobotBackendError("INVALID_BINDING", f"点位 {target_poi} 的导航绑定与指引站位 {source} 不符")
        return goal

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

        floor = str(pose.get("floor") or "").strip().upper() if isinstance(pose, dict) else ""
        if not floor:
            raise SafetyDenied("FLOOR_UNCONFIRMED", "未确认机器人位于 1F，禁止运动")
        if floor != "1F":
            raise SafetyDenied("NON_1F_FLOOR", f"当前楼层为 {floor}，仅允许在 1F 执行运动")
        if telemetry.get("localization_ok") is not True:
            raise SafetyDenied("LOCALIZATION_UNAVAILABLE", "机器人定位状态未确认，禁止运动")

        if require_clearance_m is not None:
            clr = self.backend.clearance(require_clearance_m)
            min_dist = clr.get("min_obstacle_m")
            measured = (
                isinstance(min_dist, (int, float))
                and not isinstance(min_dist, bool)
                and math.isfinite(min_dist) and min_dist >= 0
            )
            if clr.get("ok") is False or not measured:
                raise SafetyDenied("CLEARANCE_UNAVAILABLE", "净空数据不可用，请核对传感器后重试")
            if clr.get("clearance_ok") is not True or min_dist < require_clearance_m:
                raise SafetyDenied(
                    "CLEARANCE_BLOCKED",
                    f"净空不足（当前 {min_dist} m，要求 >= {require_clearance_m:.1f} m）",
                    min_obstacle_m=float(min_dist),
                )
        return telemetry

    def check_program_motion(self) -> None:
        """Recheck the same hard interlocks while a program action is running."""
        self._check_motion_interlocks(require_clearance_m=DEFAULT_MOTION_CLEARANCE_M)

    def check_program_output(self) -> None:
        """Static output can bypass clearance, never pause or an unconfirmed E-stop."""
        if self.state.motion_paused:
            raise SafetyDenied("MOTION_PAUSED", "看板已暂停运动")
        telemetry = self.backend.telemetry()
        self.state.update_telemetry(telemetry)
        if telemetry.get("estop") is True:
            raise SafetyDenied("ESTOP_ACTIVE", "急停已激活，演出已拦截")
        if telemetry.get("ok") is False or telemetry.get("estop") is not False:
            raise SafetyDenied("ESTOP_UNCONFIRMED", "急停状态未确认，请检查设备连接")

    def program_channel_status(self, channel: str, identifier: str) -> dict[str, Any]:
        """Read only the command that was actually submitted by the program."""
        if channel == "speech":
            return self.backend.tts_status(identifier)
        if channel == "motion":
            return self.backend.action_status(identifier)
        raise ValueError("未知演出通道")

    def program_speech_finished(self) -> None:
        self._fire_tts_done_observer()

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
            logger.exception("head_screen_best_effort_failed asset=%s source=%s", asset_id, source)

    def _safe_clear_head_screen(self, *sources: str) -> None:
        try:
            self._head_screen.clear_sources(list(sources))
        except Exception:
            logger.exception("head_screen_clear_best_effort_failed sources=%s", sources)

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
            uncancelled_tid = self._uncancelled_nav_task_id
            self._nav_owner_id = None
            self._nav_task_id = None
            self._uncancelled_nav_task_id = None
            self._nav_target_poi = None
            self._nav_in_motion = False
            self._nav_stop_event = None
            self._return_pause_event = None
            self._leg_wake_event = None
            self._chat_activity_event = None
        if stop_ev is not None:
            stop_ev.set()
        self._tts_wake_event.set()
        if wake_ev is not None:
            wake_ev.set()
        if chat_ev is not None:
            chat_ev.set()
        self._stop_arrival_gesture(reason)
        to_cancel: list[int] = []
        if task_id is not None and (in_motion or task_id == uncancelled_tid):
            to_cancel.append(task_id)
        if uncancelled_tid is not None and uncancelled_tid not in to_cancel:
            to_cancel.append(uncancelled_tid)
        for tid in to_cancel:
            try:
                self.backend.cancel_nav(tid)
            except RobotBackendError as exc:
                logger.warning("preempt_cancel_nav_failed task_id=%s detail=%s", tid, exc.detail)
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
        dining_id: str | None = None,
    ) -> dict[str, Any]:
        if poi_id not in self._pois:
            return {"ok": False, "error": "UNKNOWN_POI", "detail": f"未知点位: {poi_id}"}
        if poi_id == "charging_station":
            return {"ok": False, "error": "OPS_ONLY_POI", "detail": "充电桩仅限运维控制，不对客导览"}

        poi = self._pois[poi_id]
        target_poi = str(poi.get("colocated_with") or poi_id)
        dining = None
        directions = {}
        if dining_id is not None:
            if self._knowledge is None:
                self._knowledge = HotelKnowledge(Settings().load_knowledge_text(), {})
            dining = self._knowledge.dining.get(dining_id) if isinstance(dining_id, str) else None
            if (poi_id != "elevator" or target_poi != "elevator" or poi.get("floor") != "1F"
                    or not dining or dining_route_poi(dining) != poi_id):
                return {"ok": False, "error": "INVALID_DINING_ROUTE", "detail": "无法确认餐饮指引目的地"}
            directions = {"dining_id": dining.key, "dining_name": dining.name, "dining_floor": dining.floor}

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
                    **directions,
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
            **directions,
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
            goal = self._navigation_goal(poi_id, target_poi)
            res = self._navigate_with_reconcile(target_poi, goal, reason=f"pre_nav_{target_poi}")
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
            self._uncancelled_nav_task_id = None
            self._nav_target_poi = target_poi
            self._nav_in_motion = False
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
        with self._nav_lock:
            if self._nav_owner_id == nav_owner and not stop_event.is_set() and not pause_event.is_set():
                self._nav_in_motion = True
        if not pause_event.is_set():
            self._safe_head_screen(
                "hotel_expr_guiding",
                layer=HeadScreenPriority.WORKFLOW,
                source="nav",
            )

        eff_auto_return = self.auto_return_origin if auto_return is None else bool(auto_return)
        if self.auto_monitor and isinstance(task_id, int):
            monitor = threading.Thread(
                target=self._monitor_nav_worker,
                args=(nav_owner, task_id, poi_id, lang, eff_auto_return, stop_event, dining),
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
            **directions,
        }

    def start_lobby_tour(
        self,
        poi_ids: list[str] | tuple[str, ...],
        *,
        lang: str = "zh",
        priority: TaskPriority | int = TaskPriority.NAV,
        owner_id: str | None = None,
        auto_return: bool | None = None,
    ) -> dict[str, Any]:
        """Execute a sequential multi-point 1F lobby tour with per-stop arrival & safety gates."""
        if not isinstance(poi_ids, (list, tuple)) or not poi_ids:
            return {"ok": False, "error": "INVALID_TOUR", "detail": "导览点位列表不能为空"}

        raw_ids = [p.strip() for p in poi_ids if isinstance(p, str) and p.strip()]
        if len(raw_ids) != len(poi_ids):
            return {"ok": False, "error": "INVALID_TOUR", "detail": "导览点位列表包含无效点位"}

        for pid in raw_ids:
            if pid not in self._pois:
                return {"ok": False, "error": "UNKNOWN_POI", "detail": f"未知点位: {pid}"}
            if pid == "charging_station":
                return {"ok": False, "error": "OPS_ONLY_POI", "detail": "充电桩仅限运维控制，不对客导览"}

        # Collapse consecutive colocated stops with identical physical target_poi.
        stops: list[str] = []
        last_target: str | None = None
        for pid in raw_ids:
            target = str(self._pois[pid].get("colocated_with") or pid)
            if target == last_target:
                # Both requests share the entrance. Keep the restaurant's floor directions.
                if pid == "restaurant":
                    stops[-1] = pid
                continue
            stops.append(pid)
            last_target = target

        if len(stops) == 1:
            return self.goto_poi(
                stops[0],
                lang=lang,
                priority=priority,
                owner_id=owner_id,
                auto_return=auto_return,
            )

        try:
            self._check_motion_interlocks(require_clearance_m=None)
        except SafetyDenied as exc:
            logger.warning("tour_denied pois=%s code=%s msg=%s", stops, exc.code, exc.message)
            if exc.code == "CLEARANCE_BLOCKED":
                self._safe_head_screen(
                    "hotel_banner_clearance_warn",
                    layer=HeadScreenPriority.SAFETY,
                    source="safety_clearance",
                    ttl_sec=6.0,
                )
            self.state.publish_event("safety", "goto_denied", {"poi_id": stops[0], "code": exc.code, "message": exc.message})
            return {"ok": False, "error": exc.code, "detail": exc.message}
        except RobotBackendError as exc:
            logger.error("tour_telemetry_failed pois=%s code=%s detail=%s", stops, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        first_poi = stops[0]
        first_target = str(self._pois[first_poi].get("colocated_with") or first_poi)
        tour_owner = owner_id or f"tour:{first_poi}:{uuid4().hex[:8]}"
        pending_task = {
            "kind": "nav",
            "mode": "tour",
            "owner_id": tour_owner,
            "poi_id": first_poi,
            "target_poi": first_target,
            "tour_stops": list(stops),
            "tour_index": 0,
            "total_stops": len(stops),
            "lang": lang,
            "phase": "STARTING",
        }
        acquired, blocking = self.state.acquire_task(
            pending_task,
            priority,
            owner_id=tour_owner,
            on_preempt=lambda reason: self._preempt_nav(tour_owner, reason),
            reason=f"preempted_by_tour_{first_poi}",
            allow_same_priority_if=self._is_yieldable_nav_task,
        )
        if not acquired:
            return self._busy_response(blocking)

        try:
            goal = self._navigation_goal(first_poi, first_target)
            res = self._navigate_with_reconcile(first_target, goal, reason=f"pre_tour_{first_target}")
        except RobotBackendError as exc:
            self.state.release_task(tour_owner)
            logger.error("tour_start_failed poi=%s code=%s detail=%s", first_poi, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        raw_tid = res.get("task_id")
        first_task_id = int(raw_tid) if isinstance(raw_tid, int) else None
        stop_event = threading.Event()
        pause_event = threading.Event()
        wake_event = threading.Event()
        chat_event = threading.Event()
        with self._nav_lock:
            self._nav_owner_id = tour_owner
            self._nav_task_id = first_task_id
            self._uncancelled_nav_task_id = None
            self._nav_target_poi = first_target
            self._nav_in_motion = True
            self._nav_stop_event = stop_event
            self._return_pause_event = pause_event
            self._leg_wake_event = wake_event
            self._chat_activity_event = chat_event
            self._chat_farewell_hint = False

        self.state.update_active_task(
            tour_owner,
            {"task_id": raw_tid, "phase": "NAVIGATING"},
            emit_event=True,
        )
        self._safe_head_screen(
            "hotel_expr_guiding",
            layer=HeadScreenPriority.WORKFLOW,
            source="nav",
        )

        eff_auto_return = self.auto_return_origin if auto_return is None else bool(auto_return)
        if self.auto_monitor and first_task_id is not None:
            monitor = threading.Thread(
                target=self._monitor_tour_worker,
                args=(tour_owner, first_task_id, tuple(stops), lang, eff_auto_return, stop_event),
                name=f"hotel-tour-{first_task_id}",
                daemon=True,
            )
            with self._nav_lock:
                self._nav_monitor_thread = monitor
            monitor.start()

        return {
            "ok": True,
            "kind": "nav",
            "mode": "tour",
            "owner_id": tour_owner,
            "priority": int(priority),
            "task_id": raw_tid,
            "poi_ids": list(stops),
            "poi_id": first_poi,
            "target_poi": first_target,
            "lang": lang,
            "phase": "NAVIGATING",
        }

    def _best_effort_cancel_runaway(self, task_id: int, reason: str) -> bool:
        """Ensure the physical robot never keeps moving unsupervised after abnormal leg exit."""
        retry_delay = 0.01 if self.state.mock else 0.15
        last_exc: RobotBackendError | None = None
        for attempt in range(3):
            try:
                self.backend.cancel_nav(task_id)
                return True
            except RobotBackendError as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(retry_delay)
        try:
            probe = self.backend.pnc_state(task_id)
            state_str = str(probe.get("state") or "").upper()
            if state_str.startswith("PNCSERVICESTATE_"):
                state_str = "SUCCEEDED" if state_str == "PNCSERVICESTATE_SUCCESS" else state_str[len("PNCSERVICESTATE_"):]
            if state_str in (
                "SUCCEEDED",
                "COMPLETED",
                "ARRIVED",
                "CANCELLED",
                "CANCELED",
                "FAILED",
                "ABORTED",
                "UNDEFINED",
                "IDLE",
            ):
                logger.info(
                    "nav_runaway_already_terminal task_id=%s reason=%s state=%s",
                    task_id,
                    reason,
                    state_str,
                )
                return True
        except RobotBackendError as probe_exc:
            logger.debug(
                "nav_runaway_state_probe_failed task_id=%s reason=%s code=%s detail=%s",
                task_id,
                reason,
                probe_exc.code,
                probe_exc.detail,
            )
        logger.error(
            "nav_runaway_cancel_failed task_id=%s reason=%s detail=%s",
            task_id,
            reason,
            last_exc.detail if last_exc else "",
        )
        return False

    def _reconcile_orphaned_pnc_task(self, *, reason: str = "orphan_reconcile") -> tuple[int | None, bool]:
        """Reconcile any stale active_pnc_task_id lingering on hdu_bridge after abnormal exits."""
        try:
            health = self.backend.health()
        except RobotBackendError as exc:
            logger.warning("orphan_pnc_health_failed reason=%s code=%s detail=%s", reason, exc.code, exc.detail)
            return None, True
        raw_tid = health.get("active_pnc_task_id") if isinstance(health, dict) else None
        if raw_tid is None or isinstance(raw_tid, bool):
            return None, True
        try:
            orphan_tid = int(raw_tid)
        except (TypeError, ValueError):
            return None, True
        if orphan_tid <= 0:
            return None, True
        logger.warning("reconciling_orphaned_pnc_task task_id=%s reason=%s", orphan_tid, reason)
        ok = self._best_effort_cancel_runaway(orphan_tid, reason)
        logger.info("reconciled_orphaned_pnc_task task_id=%s reason=%s ok=%s", orphan_tid, reason, ok)
        return orphan_tid, ok

    def _navigate_with_reconcile(
        self,
        target_poi: str,
        goal: dict[str, Any] | None,
        *,
        reason: str,
    ) -> dict[str, Any]:
        """Reconcile any orphaned bridge PNC task after acquiring AppState, then navigate (retrying once on CHANNEL_BUSY)."""
        self._reconcile_orphaned_pnc_task(reason=reason)
        try:
            return self.backend.navigate(target_poi, goal)
        except RobotBackendError as exc:
            if exc.code != "CHANNEL_BUSY":
                raise
            orphan_tid, _ = self._reconcile_orphaned_pnc_task(reason=f"{reason}_channel_busy")
            if orphan_tid is None:
                time.sleep(0.01 if self.state.mock else 0.15)
            return self.backend.navigate(target_poi, goal)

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

            with self._nav_lock:
                is_own_stop = stop_event is self._nav_stop_event

            def _wait_poll_slice(wait_sec: float) -> bool:
                if is_own_stop:
                    woke = self._tts_wake_event.wait(wait_sec)
                    if woke:
                        self._tts_wake_event.clear()
                    return stop_event.is_set()
                slice_deadline = time.monotonic() + wait_sec
                while not stop_event.is_set():
                    if self._tts_wake_event.is_set():
                        self._tts_wake_event.clear()
                        return stop_event.is_set()
                    rem_slice = slice_deadline - time.monotonic()
                    if rem_slice <= 0:
                        return stop_event.is_set()
                    if stop_event.wait(min(0.02, rem_slice)):
                        return True
                return True

            deadline = time.monotonic() + self.arrival_tts_wait_max_sec
            while not stop_event.is_set():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    logger.warning("arrival_tts_wait_timeout trace_id=%s max_sec=%.1f", trace_id, self.arrival_tts_wait_max_sec)
                    self._best_effort_stop_tts(trace_id)
                    return
                self._tts_wake_event.clear()
                if stop_event.is_set():
                    self._best_effort_stop_tts(trace_id)
                    return
                self._renew_lease_if_supported()
                try:
                    reply = status_fn(trace_id)
                except RobotBackendError as exc:
                    if exc.code in ("POLL_RATE_LIMITED", "TASK_PENDING"):
                        wait_sec = min(self.arrival_tts_poll_interval_sec, max(0.005, deadline - time.monotonic()))
                        if _wait_poll_slice(wait_sec):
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
                if _wait_poll_slice(wait_sec):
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

        anchor_pose: tuple[float, float] | None = None
        progress_pose: tuple[float, float] | None = None
        progress_at: float = now
        last_stall_warn_at: float | None = None
        pnc_paused_since: float | None = None
        pnc_resume_attempted: bool = False
        last_paused_warn_at: float | None = None
        seen_active_pnc_state: bool = False
        idle_poll_count: int = 0
        if self.nav_stall_enabled:
            try:
                init_tel = self.backend.telemetry()
                self.state.update_telemetry(init_tel)
                anchor_pose = _extract_pose_xy(init_tel)
                progress_pose = anchor_pose
            except RobotBackendError:
                anchor_pose = None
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
                    progress_pose = pose_xy
                    if anchor_pose is None:
                        anchor_pose = pose_xy
                        progress_at = now
                    elif math.hypot(pose_xy[0] - anchor_pose[0], pose_xy[1] - anchor_pose[1]) >= self.nav_stall_move_eps_m:
                        if last_stall_warn_at is not None:
                            self._safe_clear_head_screen("nav_stall")
                        anchor_pose = pose_xy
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
            if state_str.startswith("PNCSERVICESTATE_"):
                state_str = "SUCCEEDED" if state_str == "PNCSERVICESTATE_SUCCESS" else state_str[len("PNCSERVICESTATE_"):]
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
            if state_str == "PAUSED":
                seen_active_pnc_state = True
                idle_poll_count = 0
                if pnc_paused_since is None:
                    pnc_paused_since = now
                paused_sec = now - pnc_paused_since
                if paused_sec >= self.nav_stall_abort_sec:
                    logger.warning(
                        "nav_pnc_paused_abort task_id=%s poi=%s paused_sec=%.2f",
                        task_id,
                        poi_id,
                        paused_sec,
                    )
                    return "STALLED"
                if paused_sec >= self.nav_stall_warn_sec:
                    if not pnc_resume_attempted:
                        pnc_resume_attempted = True
                        try:
                            self.backend.pnc_control(task_id, "resume")
                            logger.info("nav_pnc_resume_requested task_id=%s poi=%s", task_id, poi_id)
                        except RobotBackendError as exc:
                            logger.warning(
                                "nav_pnc_resume_failed task_id=%s poi=%s code=%s detail=%s",
                                task_id,
                                poi_id,
                                exc.code,
                                exc.detail,
                            )
                    if last_paused_warn_at is None or (now - last_paused_warn_at) >= self.nav_stall_warn_cooldown_sec:
                        last_paused_warn_at = now
                        self.state.publish_event(
                            "nav",
                            "stall_warn",
                            {
                                "task_id": task_id,
                                "poi_id": poi_id,
                                "lang": lang,
                                "stalled_sec": round(paused_sec, 2),
                                "pnc_state": "PAUSED",
                            },
                        )
                        self._safe_head_screen(
                            "hotel_expr_apology",
                            layer=HeadScreenPriority.WORKFLOW,
                            source="nav_stall",
                            ttl_sec=8.0,
                        )
                        self.play_tts(stall_warn_prompt_text(lang), lang=lang, is_interrupted=True)
                continue

            if pnc_paused_since is not None:
                pnc_paused_since = None
                pnc_resume_attempted = False
                if last_paused_warn_at is not None:
                    last_paused_warn_at = None
                    self._safe_clear_head_screen("nav_stall")

            if state_str == "RUNNING":
                seen_active_pnc_state = True
                idle_poll_count = 0
            elif state_str == "IDLE":
                if seen_active_pnc_state:
                    logger.warning("nav_pnc_dropped_to_idle task_id=%s poi=%s", task_id, poi_id)
                    return "FAILED"
                if reply.get("cached") is False:
                    idle_poll_count += 1
                    if idle_poll_count >= 2:
                        logger.warning(
                            "nav_pnc_idle_unregistered task_id=%s poi=%s polls=%d",
                            task_id,
                            poi_id,
                            idle_poll_count,
                        )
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
                with self._nav_lock:
                    uncancelled_tid = self._uncancelled_nav_task_id if self._nav_owner_id == owner_id else None
                if uncancelled_tid is not None:
                    try:
                        self.backend.cancel_nav(uncancelled_tid)
                        with self._nav_lock:
                            if self._uncancelled_nav_task_id == uncancelled_tid:
                                self._uncancelled_nav_task_id = None
                    except RobotBackendError as exc:
                        logger.warning(
                            "return_resume_cancel_uncancelled_failed task_id=%s detail=%s",
                            uncancelled_tid,
                            exc.detail,
                        )
                try:
                    self._check_motion_interlocks(require_clearance_m=None)
                    if stop_event.is_set() or not self.state.can_run_under_owner(owner_id) or self.state.motion_paused:
                        return
                    origin_goal = self._bindings.get("welcome_origin")
                    ret = self._navigate_with_reconcile("welcome_origin", origin_goal, reason="return_origin_resume")
                except (SafetyDenied, RobotBackendError) as exc:
                    logger.warning("auto_return_origin_skipped err=%s", exc)
                    self._safe_clear_head_screen("nav", "nav_stall")
                    self.state.release_task(owner_id)
                    return

                with self._nav_lock:
                    if self._nav_owner_id == owner_id:
                        self._uncancelled_nav_task_id = None

                raw_tid = ret.get("task_id")
                current_task_id = int(raw_tid) if isinstance(raw_tid, int) else None
                if current_task_id is None:
                    self._safe_clear_head_screen("nav", "nav_stall")
                    self.state.release_task(owner_id)
                    return

                pause_event = threading.Event()
                wake_event = threading.Event()
                chat_event = threading.Event()
                cancel_tid: int | None = None
                with self._nav_lock:
                    if self._nav_owner_id != owner_id or stop_event.is_set():
                        cancel_tid = current_task_id
                    else:
                        self._nav_task_id = current_task_id
                        self._nav_target_poi = "welcome_origin"
                        self._return_pause_event = pause_event
                        self._leg_wake_event = wake_event
                        self._chat_activity_event = chat_event
                        self._chat_farewell_hint = False
                if cancel_tid is not None:
                    self._best_effort_cancel_runaway(cancel_tid, "owner_changed")
                    return

                # Update active_task BEFORE exposing _nav_in_motion = True (and outside _nav_lock
                # to preserve state._lock -> _nav_lock ordering and avoid ABBA deadlocks).
                if not self.state.update_active_task(
                    owner_id,
                    {
                        "task_id": current_task_id,
                        "poi_id": "welcome_origin",
                        "target_poi": "welcome_origin",
                        "phase": "RETURNING_ORIGIN",
                    },
                    emit_event=False,
                ):
                    self._best_effort_cancel_runaway(current_task_id, "owner_changed")
                    return

                with self._nav_lock:
                    if self._nav_owner_id != owner_id or stop_event.is_set():
                        cancel_tid = current_task_id
                    elif not pause_event.is_set():
                        self._nav_in_motion = True
                if cancel_tid is not None:
                    self._best_effort_cancel_runaway(cancel_tid, "owner_changed")
                    return

                if not pause_event.is_set():
                    # The return can be paused while the display is switching.
                    # Publish the current phase, never a stale pre-pause snapshot.
                    self._safe_head_screen(
                        "hotel_expr_guiding",
                        layer=HeadScreenPriority.WORKFLOW,
                        source="nav",
                    )
                if not pause_event.is_set() and not stop_event.is_set():
                    if not self.state.update_active_task(owner_id, {}, emit_event=True):
                        self._best_effort_cancel_runaway(current_task_id, "owner_changed")
                        return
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

    def _perform_stop_arrival(
        self,
        owner_id: str,
        task_id: int,
        poi_id: str,
        lang: str,
        stop_event: threading.Event,
        *,
        tour_index: int | None = None,
        total_stops: int | None = None,
        dining: DiningVenue | None = None,
    ) -> bool:
        """Execute arrival screen, voice yield, parallel TTS + 0.5m .mcap, and dual-wait."""
        self.state.update_active_task(owner_id, {"phase": "ARRIVED"}, emit_event=True)
        arrived_payload: dict[str, Any] = {"task_id": task_id, "poi_id": poi_id, "lang": lang}
        if dining:
            arrived_payload.update(dining_id=dining.key, dining_name=dining.name, dining_floor=dining.floor)
        if tour_index is not None and total_stops is not None:
            arrived_payload["tour_index"] = tour_index
            arrived_payload["total_stops"] = total_stops
        self.state.publish_event("nav", "arrived", arrived_payload)
        if tour_index is not None and total_stops is not None:
            self.state.publish_event("nav", "tour_stop_arrived", dict(arrived_payload))

        self._safe_clear_head_screen("nav_stall")
        self._safe_head_screen(
            "hotel_expr_welcome",
            layer=HeadScreenPriority.WORKFLOW,
            source="nav",
        )

        # Briefly yield to active LinkSoul speech unless it is only our own nav departure cue.
        if self._is_voice_busy() and not self._is_nav_departure_cue_only():
            self._wait_voice_idle(stop_event, self.aimdk_voice_yield_max_sec)
        if stop_event.is_set() or not self.state.can_run_under_owner(owner_id):
            self._safe_clear_head_screen("nav", "nav_stall")
            return False

        if poi_id == "restaurant" and self._knowledge:
            dining = self._knowledge.dining["restaurant"]
        prompt = arrival_prompt_text(poi_id, lang, self._pois, dining=dining)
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
            return False
        return True

    def _dwell_and_defer_voice(
        self,
        owner_id: str,
        stop_event: threading.Event,
        dwell_sec: float,
        *,
        extend_with_chat: bool,
    ) -> bool:
        """Dwell cancellably and yield to active LinkSoul speech. Returns True if still active to continue."""
        dwell_started = time.monotonic()
        dwell_cap = dwell_started + max(dwell_sec, self.return_chat_max_hold_sec)
        self.state.update_active_task(
            owner_id,
            {"phase": "DWELLING", "dwell_sec": dwell_sec},
            emit_event=True,
        )
        if self._wait_cancellable_with_lease(stop_event, dwell_sec):
            self._stop_arrival_gesture("dwell_cancelled")
            return False

        if extend_with_chat and dwell_sec > 0:
            while not stop_event.is_set() and not self.state.motion_paused and self.state.can_run_under_owner(owner_id):
                now = time.monotonic()
                if now >= dwell_cap:
                    break
                with self._nav_lock:
                    last_act = self._chat_last_activity_at
                if last_act <= dwell_started:
                    break
                rem_after_chat = (last_act + dwell_sec) - now
                if rem_after_chat <= 0:
                    break
                if self._wait_cancellable_with_lease(stop_event, min(rem_after_chat, dwell_cap - now)):
                    self._stop_arrival_gesture("dwell_cancelled")
                    return False

        if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
            self._stop_arrival_gesture("dwell_interrupted")
            return False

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
                return False
            if idle_ok:
                grace = min(1.0, max(0.0, defer_deadline - time.monotonic()))
                if grace > 0.05 and not self.state.mock:
                    if self._wait_cancellable_with_lease(stop_event, grace):
                        self._stop_arrival_gesture("conversation_grace_cancelled")
                        return False
                    if self._is_voice_busy():
                        rem = max(0.0, defer_deadline - time.monotonic())
                        if rem > 0:
                            self._wait_voice_idle(stop_event, rem)

        if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
            self._stop_arrival_gesture("return_interrupted")
            return False
        return True

    def _monitor_tour_worker(
        self,
        owner_id: str,
        first_task_id: int,
        stops: tuple[str, ...],
        lang: str,
        auto_return: bool,
        stop_event: threading.Event,
    ) -> None:
        """Execute a sequential multi-point 1F lobby tour across stops, then optionally auto-return."""
        try:
            current_task_id: int | None = first_task_id
            total_stops = len(stops)

            for idx, stop_poi in enumerate(stops):
                if idx > 0:
                    if stop_event.is_set() or self.state.motion_paused or not self.state.can_run_under_owner(owner_id):
                        self._stop_arrival_gesture("tour_interrupted")
                        if self.state.motion_paused and self.state.can_run_under_owner(owner_id):
                            self._safe_clear_head_screen("nav", "nav_stall")
                            self.state.release_task(owner_id)
                        return

                    with self._nav_lock:
                        if self._nav_owner_id != owner_id:
                            return

                    self._stop_arrival_gesture("tour_next_leg")
                    try:
                        self._check_motion_interlocks(require_clearance_m=None)
                    except SafetyDenied as exc:
                        logger.warning("tour_leg_denied idx=%d poi=%s code=%s msg=%s", idx, stop_poi, exc.code, exc.message)
                        if exc.code == "CLEARANCE_BLOCKED":
                            self._safe_head_screen(
                                "hotel_banner_clearance_warn",
                                layer=HeadScreenPriority.SAFETY,
                                source="safety_clearance",
                                ttl_sec=6.0,
                            )
                        self.db.record_alert(
                            "WARN",
                            exc.code,
                            f"多点位导览第 {idx + 1} 站（{stop_poi}）触发安全拦截: {exc.message}",
                        )
                        self.state.publish_event(
                            "safety",
                            "goto_denied",
                            {"poi_id": stop_poi, "code": exc.code, "message": exc.message, "tour_index": idx},
                        )
                        self.play_tts(tour_safety_apology_text(exc.message, lang), lang=lang, is_interrupted=True)
                        self._safe_clear_head_screen("nav", "nav_stall")
                        self.state.release_task(owner_id)
                        return
                    except RobotBackendError as exc:
                        logger.error("tour_leg_telemetry_failed idx=%d poi=%s code=%s detail=%s", idx, stop_poi, exc.code, exc.detail)
                        self._safe_clear_head_screen("nav", "nav_stall")
                        self.state.release_task(owner_id)
                        return

                    target_poi = str(self._pois[stop_poi].get("colocated_with") or stop_poi)
                    try:
                        goal = self._navigation_goal(stop_poi, target_poi)
                        res = self.backend.navigate(target_poi, goal)
                    except RobotBackendError as exc:
                        logger.error("tour_leg_navigate_failed idx=%d poi=%s code=%s detail=%s", idx, stop_poi, exc.code, exc.detail)
                        self._safe_clear_head_screen("nav", "nav_stall")
                        self.state.release_task(owner_id)
                        return

                    raw_tid = res.get("task_id")
                    new_tid = int(raw_tid) if isinstance(raw_tid, int) else None
                    wake_event = threading.Event()
                    with self._nav_lock:
                        if self._nav_owner_id != owner_id or stop_event.is_set():
                            if new_tid is not None:
                                self._best_effort_cancel_runaway(new_tid, "preempted_mid_tour")
                            return
                        self._nav_task_id = new_tid
                        self._nav_target_poi = target_poi
                        self._nav_in_motion = True
                        self._leg_wake_event = wake_event

                    self.state.update_active_task(
                        owner_id,
                        {
                            "task_id": raw_tid,
                            "poi_id": stop_poi,
                            "target_poi": target_poi,
                            "tour_index": idx,
                            "phase": "NAVIGATING",
                        },
                        emit_event=True,
                    )
                    self._safe_head_screen(
                        "hotel_expr_guiding",
                        layer=HeadScreenPriority.WORKFLOW,
                        source="nav",
                    )
                    if not stop_event.is_set() and self.state.can_run_under_owner(owner_id):
                        self.play_tts(
                            tour_transition_prompt_text(stop_poi, lang, self._pois),
                            lang=lang,
                            is_interrupted=True,
                        )
                    current_task_id = new_tid

                if current_task_id is None:
                    self._safe_clear_head_screen("nav", "nav_stall")
                    self.state.release_task(owner_id)
                    return

                with self._nav_lock:
                    wake_ev = self._leg_wake_event
                outcome = self._poll_leg_until_terminal(
                    current_task_id,
                    stop_event,
                    poi_id=stop_poi,
                    lang=lang,
                    wake_event=wake_ev,
                )
                with self._nav_lock:
                    if self._nav_owner_id == owner_id:
                        self._nav_in_motion = False

                if stop_event.is_set() or not self.state.can_run_under_owner(owner_id):
                    if outcome not in ("SUCCEEDED", "CANCELLED"):
                        self._best_effort_cancel_runaway(current_task_id, outcome)
                    return

                if outcome != "SUCCEEDED":
                    self._handle_abnormal_leg_exit(owner_id, current_task_id, stop_poi, lang, outcome)
                    return

                if not self._perform_stop_arrival(
                    owner_id,
                    current_task_id,
                    stop_poi,
                    lang,
                    stop_event,
                    tour_index=idx,
                    total_stops=total_stops,
                ):
                    return

                if idx < total_stops - 1:
                    if self.state.motion_paused:
                        self._stop_arrival_gesture("dwell_interrupted")
                        self._safe_clear_head_screen("nav", "nav_stall")
                        self.state.release_task(owner_id)
                        return
                    if not self._dwell_and_defer_voice(
                        owner_id,
                        stop_event,
                        self.tour_stop_dwell_sec,
                        extend_with_chat=False,
                    ):
                        if self.state.motion_paused and self.state.can_run_under_owner(owner_id):
                            self._safe_clear_head_screen("nav", "nav_stall")
                            self.state.release_task(owner_id)
                        return

            self.state.publish_event(
                "nav",
                "tour_completed",
                {"poi_ids": list(stops), "lang": lang},
            )

            if not auto_return or self.state.motion_paused or stops[-1] == "welcome_origin":
                self._safe_head_screen(
                    "hotel_expr_welcome",
                    layer=HeadScreenPriority.WORKFLOW,
                    source="nav",
                    ttl_sec=self.arrival_screen_hold_sec,
                )
                self.state.release_task(owner_id)
                return

            if not self._dwell_and_defer_voice(
                owner_id,
                stop_event,
                self.return_dwell_sec,
                extend_with_chat=True,
            ):
                if self.state.motion_paused and self.state.can_run_under_owner(owner_id):
                    self._safe_clear_head_screen("nav", "nav_stall")
                    self.state.release_task(owner_id)
                return

            self._run_return_to_origin_loop(
                owner_id,
                None,
                lang,
                stop_event,
                from_poi=stops[-1],
            )
        except Exception:
            logger.exception("tour_monitor_failed owner=%s stops=%s", owner_id, stops)
            with self._nav_lock:
                active_tid = self._nav_task_id if self._nav_owner_id == owner_id else None
                was_moving = self._nav_in_motion if self._nav_owner_id == owner_id else False
            if active_tid is not None and was_moving:
                self._best_effort_cancel_runaway(active_tid, "tour_monitor_error")
            self._stop_arrival_gesture("tour_monitor_error")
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

    def _monitor_nav_worker(
        self,
        owner_id: str,
        task_id: int,
        poi_id: str,
        lang: str,
        auto_return: bool,
        stop_event: threading.Event,
        dining: DiningVenue | None = None,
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

            if not self._perform_stop_arrival(owner_id, task_id, poi_id, lang, stop_event, dining=dining):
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

            if not self._dwell_and_defer_voice(
                owner_id,
                stop_event,
                self.return_dwell_sec,
                extend_with_chat=True,
            ):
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
            uncancelled_tid = self._uncancelled_nav_task_id
            self._nav_owner_id = None
            self._nav_task_id = None
            self._uncancelled_nav_task_id = None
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
            self._tts_wake_event.set()
            if wake_ev is not None:
                wake_ev.set()
            if chat_ev is not None:
                chat_ev.set()
            self._stop_arrival_gesture("idle_cancel")
            if uncancelled_tid is not None:
                try:
                    self.backend.cancel_nav(uncancelled_tid)
                except RobotBackendError as exc:
                    logger.error("idle_cancel_uncancelled_failed task_id=%s detail=%s", uncancelled_tid, exc.detail)
            orphan_tid, reconciled_ok = self._reconcile_orphaned_pnc_task(reason="idle_cancel_reconcile")
            idle_res: dict[str, Any] = {
                "ok": reconciled_ok,
                "was_idle": True,
                "cancelled_task_id": orphan_tid,
                "returning_origin": False,
                "detail": "" if reconciled_ok else f"取消残留导航任务 {orphan_tid} 失败",
            }
            if not reconciled_ok:
                idle_res["error"] = "NAV_CANCEL_FAILED"
            return idle_res

        if stop_ev is not None:
            stop_ev.set()
        self._tts_wake_event.set()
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
        error_code = ""
        to_cancel: list[int] = []
        if task_id is not None and (in_motion or tracked_task_id is None or task_id == uncancelled_tid):
            to_cancel.append(task_id)
        if uncancelled_tid is not None and uncancelled_tid not in to_cancel:
            to_cancel.append(uncancelled_tid)
        try:
            for tid in to_cancel:
                self.backend.cancel_nav(tid)
        except RobotBackendError as exc:
            cancelled = False
            error_code = exc.code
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
        out: dict[str, Any] = {
            "ok": cancelled,
            "was_idle": False,
            "cancelled_task_id": task_id,
            "returning_origin": returned,
            "detail": detail,
        }
        if not cancelled:
            out["error"] = error_code or "NAV_CANCEL_FAILED"
        return out

    def perform_gesture(
        self,
        gesture_id: str,
        *,
        lang: str = "zh",
        priority: TaskPriority | int = TaskPriority.NAV,
        owner_id: str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        spec = GESTURE_RESOURCES.get(gesture_id)
        if spec is None:
            return {"ok": False, "error": "UNKNOWN_GESTURE", "detail": f"未知动作: {gesture_id}"}
        kind, resource_id, min_clearance = spec
        program = priority == TaskPriority.PROGRAM
        if program:
            min_clearance = DEFAULT_MOTION_CLEARANCE_M
        try:
            self._check_motion_interlocks(require_clearance_m=min_clearance)
        except SafetyDenied as exc:
            logger.warning("gesture_denied id=%s code=%s msg=%s", gesture_id, exc.code, exc.message)
            if exc.code == "CLEARANCE_BLOCKED" and not program:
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
            return {"ok": False, "error": exc.code, "detail": exc.message, "min_obstacle_m": exc.min_obstacle_m}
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
        if program and owner_id and not reused_owner:
            return {"ok": False, "error": "OWNER_LOST", "detail": "演出已被中止"}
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
            # Only play_arrival_mcap, called by the arrival workflow, may
            # request the reduced radius. A manual pointing cue needs 2 m.
            clearance_tier = "standard"
            duration_ms = ARRIVAL_GESTURE_META.get(resource_id, (gesture_id, 8000))[1] if is_mcap else None
            if (cancel_event and cancel_event.is_set()) or self.state.motion_paused or (
                program and owner_id and not self.state.can_run_under_owner(owner_id)
            ):
                return {"ok": False, "error": "CANCELLED", "detail": "动作下发前已取消"}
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

        if res.get("ok") is not True or res.get("error") or res.get("accepted") is False or res.get("status") in ("FAILED", "ABORTED"):
            return {"ok": False, "error": res.get("error") or "ACTION_REJECTED", "detail": "机器人未接受动作"}
        self.state.publish_event(
            "robot",
            "gesture_started",
            {"gesture_id": gesture_id, "kind": kind, "lang": lang, "cmd_id": res.get("cmd_id")},
        )
        return {"ok": True, "gesture_id": gesture_id, "kind": kind, "cmd_id": res.get("cmd_id"),
                "status": res.get("status", "STARTED"), "duration_ms": duration_ms}

    def play_arrival_mcap(self, path: str, *, stop_event: threading.Event | None = None) -> dict[str, Any]:
        """Play arrival pointing gesture with 0.5m tiered clearance (cancellable settle retry on MOTION_UNSAFE/CHANNEL_BUSY)."""
        action_id, duration_ms = ARRIVAL_GESTURE_META.get(path, ("point_front", 8000))
        deadline = time.monotonic() + self.arrival_mcap_settle_max_sec
        retry_step = 0.05 if self.state.mock else 0.15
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
            if res.get("ok") is not True or res.get("accepted") is False or res.get("error"):
                return {**res, "ok": False, "error": res.get("error") or "STOP_UNCONFIRMED"}
            return res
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
        # Gate first. A blocked preemption callback, full database or failed
        # alert write must never delay or suppress the emergency bridge call.
        pause_reason = f"急停触发: {reason}"
        self.state.latch_emergency_pause(pause_reason)
        try:
            res = self.backend.trigger_estop(reason)
            if res.get("ok") is not True or res.get("estop_latched") is not True or res.get("error"):
                return {**res, "ok": False, "error": res.get("error") or "ESTOP_UNCONFIRMED",
                        "detail": "急停未获确认，请立即使用硬件急停并现场核实"}
            return {"reason": reason, **res}
        except RobotBackendError as exc:
            logger.error("estop_backend_failed detail=%s", exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}
        finally:
            try:
                self.state.preempt_all(TaskPriority.ESTOP, f"estop:{reason}")
                self.state.set_motion_paused(True, pause_reason)
            except Exception:
                logger.exception("estop_state_notification_failed")
            try:
                self.db.record_alert("CRITICAL", "ESTOP_TRIGGERED", reason)
            except Exception:
                logger.exception("estop_alert_persist_failed")
            self._safe_head_screen(
                "hotel_banner_clearance_warn",
                layer=HeadScreenPriority.SAFETY,
                source="safety_estop",
                ttl_sec=None,
            )

    def clear_estop(self, reason: str = "dashboard_unlock") -> dict[str, Any]:
        try:
            res = self.backend.clear_estop(reason)
        except RobotBackendError as exc:
            logger.error("clear_estop_failed detail=%s", exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}
        if res.get("ok") is not True or res.get("error") or res.get("estop") is True or res.get("estop_latched") is not False:
            return {**res, "ok": False, "detail": "机器人未确认解除急停，请现场核实"}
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
        self._tts_wake_event.set()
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
