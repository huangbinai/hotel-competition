"""Safety-gated robot service with priority task mutex and full V1 M13.5 arrival lifecycle."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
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
from .backend import HduHttpBackend, MCAP_ACTION_META, RobotBackend, RobotBackendError
from .head_screen import HeadScreenCoordinator, HeadScreenPriority
from .library import ResourceLibrary
from .waypoint_tasks import WaypointTask, public_text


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
    "niandai": "point_front",
    "hecheng": "point_left",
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
    "niandai": {
        "zh": "请向正前方直走，到道路尽头右转即是年代厅。",
        "en": "Go straight ahead and turn right at the end of the hallway. You’ll see Niandai Hall there.",
        "ja": "正面の通路をまっすぐお進みください。突き当たりを右に曲がると、年代ホールがございます。",
        "ko": "정면으로 쭉 가시다가 통로 끝에서 오른쪽으로 도시면 녠다이홀이 있습니다.",
    },
    "hecheng": {
        "zh": "您好，请从我左前方进入走廊，右转后一直往前走，走廊尽头左手边就是禾城会客厅啦。",
        "en": "Enter the hallway just ahead on my left. Turn right and walk straight to the end. The Hecheng Reception Room is on your left.",
        "ja": "私の左斜め前にある廊下に入り、右に曲がってまっすぐお進みください。突き当たりの左手がホーチョン応接室です。",
        "ko": "제 왼쪽 앞에 있는 복도로 들어가서 오른쪽으로 돌아 쭉 가세요. 복도 끝 왼편에 허청 응접실이 있습니다.",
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
        "zh": "这里是自助入住机，请按屏幕提示办理。如需协助，请联系一楼前台。",
        "en": "Here is the self check-in kiosk. Follow the screen or ask the front desk for assistance.",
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
        "zh": "我们到了，这里就是大堂迎宾处。有需要随时叫我。",
        "en": "Here we are at the welcome area in the lobby. Let me know if you need anything.",
        "ja": "ロビーのお迎えの場所に着きました。ご用の際はいつでもお声がけください。",
        "ko": "로비 안내 공간에 도착했습니다. 도움이 필요하시면 언제든 불러 주세요.",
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
    "zh": "抱歉，前面的路暂时走不通，我已经停下了。需要帮助的话，请联系前台。",
    "en": "Sorry, the path ahead remains blocked, so I have stopped guiding for now. Please call me anytime or ask the Front Desk for help.",
    "ja": "申し訳ございません。前方の通路が引き続きふさがっているため、ご案内をいったん中止いたしました。ご用の際はいつでもお声がけいただくかフロントまでお知らせください。",
    "ko": "죄송합니다. 앞쪽 통로가 계속 막혀 있어 안내를 잠시 중단했습니다. 도움이 필요하시면 언제든 불러 주시거나 프런트에 문의해 주세요.",
}

STOP_FAILED_PROMPTS = {
    "zh": "尚未确认停稳，请立即联系现场人员，必要时使用硬件急停。",
    "en": "I can’t confirm a safe stop. Alert staff now and use the emergency stop if needed.",
    "ja": "停止を確認できません。係員を呼び、必要に応じて非常停止ボタンを押してください。",
    "ko": "정지 여부를 확인할 수 없습니다. 직원을 부르고 필요시 비상 정지 버튼을 누르세요.",
}

GUIDE_TIMEOUT_PROMPTS = {
    "zh": "抱歉，这次没能带您到目的地，我已经停下了。需要帮助的话，请联系前台。",
    "en": "I’m sorry I couldn’t get you there. I’ve stopped here. Please ask the front desk for help.",
    "ja": "目的地までご案内できず、申し訳ございません。こちらで停止しました。お困りの際はフロントにお声がけください。",
    "ko": "목적지까지 안내해 드리지 못해 죄송합니다. 여기서 멈췄습니다. 도움이 필요하시면 프런트에 문의해 주세요.",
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
    # A healthy pack cannot vouch for another pack with an invalid reading.
    values = raw if isinstance(raw, (list, tuple)) else (raw,)
    if not values or not all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= v <= 100 for v in values
    ):
        return None
    return float(min(values))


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


def _playback_uncertain(reply: dict[str, Any]) -> bool:
    # A lost response is not a rejection. The device may already be playing.
    error = str(reply.get("error") or "")
    return bool(reply.get("cached") or error.startswith(("BRIDGE_", "HTTP_5")) or error in (
        "ACTION_UNCONFIRMED", "TTS_UNCONFIRMED", "UPSTREAM_UNCONFIRMED", "UPSTREAM_ERROR",
        "RPC_TIMEOUT", "RPC_ERROR", "INVALID_STATUS", "INVALID_WRAPPER", "INVALID_PROTOBUF",
    ))


def _arrival_receipt(reply: dict[str, Any], *, waiting: bool = False) -> str:
    """Reduce device feedback to a dashboard status, never an ID, error body or transcript."""
    if _playback_uncertain(reply):
        return "unconfirmed"
    if reply.get("error") == "CLEARANCE_BLOCKED":
        return "clearance_blocked"
    if reply.get("error") == "CLEARANCE_UNAVAILABLE":
        return "clearance_unknown"
    status = str(reply.get("tts_status") or reply.get("status") or "").upper()
    if status in ("STOPPED", "ABORTED", "CANCELLED") or reply.get("error") == "CANCELLED":
        return "interrupted"
    if reply.get("ok") is False or reply.get("accepted") is False or reply.get("error") or status == "FAILED":
        return "skipped" if reply.get("skipped") else "failed"
    if status in ("FINISHED", "COMPLETED") and reply.get("ok") is True:
        receipt_id = reply.get("trace_id") or reply.get("cmd_id")
        if isinstance(receipt_id, str) and receipt_id.strip() and not reply.get("cached"):
            return "completed"
        return "unconfirmed"
    if waiting:
        return "running" if status in ("PLAYING", "RUNNING", "STARTED") else "awaiting"
    return "unconfirmed"


def _consistent_tts_receipt(reply: dict[str, Any]) -> bool:
    statuses = {str(reply[key]).upper() for key in ("status", "tts_status") if reply.get(key)}
    return (reply.get("ok") is True and reply.get("accepted", True) is True and not reply.get("error")
            and not reply.get("cached") and not reply.get("skipped")
            and (len(statuses) <= 1 or statuses <= {"FINISHED", "COMPLETED"}))


class SafetyDenied(RuntimeError):
    """Raised cleanly when a hard safety interlock blocks motion."""

    def __init__(self, code: str, message: str, *, min_obstacle_m: float | None = None) -> None:
        self.code = code
        self.message = message
        self.min_obstacle_m = min_obstacle_m
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class _RouteLeg:
    """The logical destination survives cancellation of an individual PNC task."""

    poi_id: str
    lang: str
    auto_return: bool
    dining: DiningVenue | None = None
    stops: tuple[str, ...] = ()
    index: int = 0
    voice_session: str | None = field(default=None, repr=False)
    custom_goal: dict[str, Any] | None = None
    custom_label: str | None = None
    waypoint_id: str = ""
    map_id: str = ""
    map_revision: str = ""
    arrival: WaypointTask | None = field(default=None, repr=False)
    confirmed_target: tuple[float, float, float] | None = None
    kiosk_return: Callable[[], bool] | None = field(default=None, repr=False)

    # A guest escort and an unattended return can share the same physical stop.
    returning: bool = False


@dataclass(frozen=True)
class _RoutePlan:
    goal: dict[str, Any] | None
    map_id: str = ""
    revision: str = ""
    waypoint_id: str = ""
    target: tuple[float, float, float] | None = None


@dataclass
class _GuestWait:
    """A single stop round. Its owner survives until submission and braking both settle."""

    owner: str
    leg: _RouteLeg
    session_id: str | None
    reason: str
    token: str = field(default_factory=lambda: uuid4().hex)
    phase: str = "GUEST_STOPPING"
    obsolete: threading.Event = field(default_factory=threading.Event)
    stop_checked: threading.Event = field(default_factory=threading.Event)
    completion: Future[dict[str, Any]] = field(default_factory=Future)
    generation: int = 0
    safety_epoch: int = 0
    end_route: bool = False
    return_origin: bool = False
    settling: bool = False
    voice_started: float = 0.0
    voice_last: float = 0.0
    voice_expired: bool = False
    resumed_by_voice: bool = False
    takeover: bool = False
    terminal_reason: str | None = None
    source_phase: str = ""
    source_revision: str = ""
    stopped_revision: str = ""
