"""A ↔ Hub v1.0 frames and command validation."""

import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from types import MappingProxyType
from uuid import uuid4

from ..model import number, require, text


EXPRESSIONS = (
    "smile", "welcome", "happy", "apology", "neutral",
    "love", "celebrate", "wink", "guiding", "listening", "farewell",
)
ACTIONS = (
    "wave_hands", "bow_welcome", "hand_heart", "point_left", "point_right", "point_front", "photo_pose",
    "greet_wave", "taiji_pose", "shrug_apology", "look_around",
)
DANCES = (
    "simple_action_dance", "solo_dance_01", "welcome_dance_01", "wedding_celebration_01", "festival_dance_01",
)
HEAD_SCREEN_ASSETS = (
    "hotel_expr_neutral", "hotel_expr_smile", "hotel_expr_welcome", "hotel_expr_happy",
    "hotel_expr_love", "hotel_expr_celebrate", "hotel_expr_wink", "hotel_expr_guiding",
    "hotel_expr_listening", "hotel_expr_farewell", "hotel_expr_apology",
    "hotel_photo_countdown_321",
    "hotel_ota_qr_zh", "hotel_ota_qr_en", "hotel_ota_qr_ja", "hotel_ota_qr_ko",
    "hotel_banner_welcome", "hotel_banner_wedding", "hotel_banner_gala",
    "hotel_banner_festival", "hotel_banner_clearance_warn",
)
PHASES = ("WHITELIST_BLOCKED", "CALLING_ELEVATOR", "ENTERING_CAR", "PRESSING_FLOOR",
          "ASKING_BYSTANDER", "ARRIVED_FLOOR", "EXITING_RETURNING", "FAILED")
PROGRAM = ("play_tts", "set_expression", "play_action", "play_dance", "checkin_gesture")


def _load_checkin_gestures():
    """A standalone installation without the hotel contract cannot accept check-in gestures."""
    try:
        path = Path(__file__).resolve().parents[6] / "contracts" / "checkin_fsm.schema.json"
        states = json.loads(path.read_text(encoding="utf-8"))["states"]
        require(isinstance(states, dict) and states, "入住状态表无效")
        gestures = {state: spec["a_gesture"] for state, spec in states.items()}
        require(all(text(state, 128) and text(target, 128) for state, target in gestures.items()),
                "入住手势映射无效")
        return gestures
    except (IndexError, OSError, ValueError, TypeError, KeyError):
        logging.getLogger(__name__).warning("入住契约缺失或无效，禁止入住手势。")
        return {}


CHECKIN_GESTURES = MappingProxyType(_load_checkin_gestures())
TARGETS = tuple(dict.fromkeys(CHECKIN_GESTURES.values()))


def identifier(value):
    return isinstance(value, str) and bool(re.fullmatch(r"[a-zA-Z0-9:_-][a-zA-Z0-9:_.-]{0,127}", value))


def timestamp(value):
    require(text(value, 48) and "T" in value, "INVALID_TIME")
    parsed = datetime.fromisoformat(value.removesuffix("Z") + ("+00:00" if value.endswith("Z") else ""))
    require(parsed.tzinfo is not None, "INVALID_TIME")
    return parsed


def envelope(device, kind, payload):
    return {"msg_id": uuid4().hex, "type": kind, "device_id": device,
            "timestamp": datetime.now(timezone.utc).isoformat(), "payload": payload}


def valid_frame(device, frame):
    try:
        if (not isinstance(frame, dict) or frame.get("device_id") != device
                or not identifier(frame.get("msg_id")) or not identifier(frame.get("type"))
                or not isinstance(frame.get("payload"), dict)):
            return False
        timestamp(frame.get("timestamp"))
        return True
    except (ValueError, OverflowError):
        return False


def action_valid(kind, data):
    if kind == "checkin_gesture":
        state = data.get("state")
        return (identifier(data.get("session_id")) and text(state, 128)
                and state in CHECKIN_GESTURES and data.get("gesture_target") == CHECKIN_GESTURES[state])
    if not (identifier(data.get("program_id")) and type(data.get("item_index")) is int
            and 0 <= data["item_index"] <= 2**31 - 1):
        return False
    if kind == "play_tts":
        return (text(data.get("text"), 2000) and text(data.get("lang"), 32)
                and number(data.get("speed")) and .1 <= data["speed"] <= 10)
    if kind == "set_expression":
        return (data.get("expression_id") in EXPRESSIONS and number(data.get("duration_sec"))
                and data["duration_sec"] > 0)
    if kind == "play_action":
        return data.get("action_id") in ACTIONS
    return data.get("dance_id") in DANCES and data.get("require_clearance_2m") is True


VALID_LANGS = ("zh", "en", "ja", "ko")


def validate(kind, data):
    if kind == "goto_poi":
        lang = data.get("lang")
        arrival = data.get("arrival_spoken")
        valid = (identifier(data.get("task_id")) and identifier(data.get("poi_id"))
                 and type(data.get("auto_return_origin")) is bool
                 and (data.get("spoken_intro") == "" or text(data.get("spoken_intro"), 500))
                 and (lang is None or lang in VALID_LANGS)
                 and (arrival is None or arrival == "" or text(arrival, 500)))
    elif kind in ("cancel_task", "estop", "clear_estop"):
        lang = data.get("lang")
        ret = data.get("return_origin")
        valid = (text(data.get("reason"), 500)
                 and (kind in ("estop", "clear_estop") or (identifier(data.get("task_id"))
                                                           and (ret is None or type(ret) is bool)
                                                           and (lang is None or lang in VALID_LANGS))))
    elif kind == "check_clearance_2m":
        valid = identifier(data.get("program_id")) and data.get("radius_m") == 2
    elif kind in PROGRAM:
        valid = action_valid(kind, data)
    elif kind == "sync_floor_whitelist":
        valid = all(type(data.get(key)) is list and len(data[key]) <= 512
                    and all(type(floor) is int and abs(floor) <= 10000 for floor in data[key])
                    for key in ("guest_floors", "staff_floors"))
        try:
            timestamp(data.get("updated_at"))
        except (ValueError, OverflowError):
            valid = False
    elif kind == "check_floor_access":
        valid = (identifier(data.get("task_id"))
                 and data.get("role") in ("guest", "staff")
                 and type(data.get("target_floor")) is int
                 and -5 <= data["target_floor"] <= 100)
    elif kind == "display_head_screen":
        prio = data.get("priority", 100)
        valid = (data.get("asset_id") in HEAD_SCREEN_ASSETS
                 and data.get("repeat") in (-1, 1)
                 and number(data.get("duration_sec")) and 0 <= data["duration_sec"] <= 3600
                 and type(prio) is int and 1 <= prio <= 1000)
    else:
        return "UNSUPPORTED_COMMAND"
    return None if valid else "INVALID_PAYLOAD"
