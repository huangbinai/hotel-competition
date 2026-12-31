"""Loopback HDU bridge v1.0. Run directly or as hdu-live-bridge.pyz.

--rpc-routes reads a local JSON object with two optional dictionaries:
  routes: RPC name -> absolute HTTP URL on 10.42.10.x (null disables a route)
  resources: kind -> {logical_id: verified_resource_id}

The four resource kinds are expression, action, dance and checkin_gesture.
Named motions and dances use MotionControlMotionService on the HDU.
Legacy players require their execution routes plus ActionStatus and ActionStop.
Integer expression/action resources without a legacy route use the ROS players.
Named playback uses stamped local MotionControlMotionInfoChannel transitions.
Telemetry combines stamped ROS samples with read-only map, action and alert
RPCs. A configured or injected normalized Telemetry RPC takes precedence.
No URL, executable RPC name or unverified resource ID is taken from the wire.
"""

import argparse
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import math
import os
import re
import signal
import struct
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from socketserver import TCPServer
from typing import Protocol
from urllib.parse import parse_qs, urlsplit

if __package__:
    from . import hfa_face, linkcraft, resource_inventory, ros_rpc
else:
    # Both an isolated (-I) script and the zipapp have sibling hfa_face and ros_rpc.
    sys.path.insert(0, str(Path(__file__).parent))
    try:
        import hfa_face
        import linkcraft
        import resource_inventory
        import ros_rpc
    finally:
        sys.path.pop(0)


ADDRESS = ("127.0.0.1", 18739)
VERSION = "1.0"
MAX_BODY = 65536
MAP_ROOT = Path("/agibot/data/var/MapManagerModule")
MAP_IMAGE_LIMIT = 8 * 1024 * 1024
MAP_TOPOLOGY_LIMIT = 2 * 1024 * 1024
POLL_MS = 5000
# A fresh wheel sample can request an earlier status read for the same running job.
# It never supplies the arrival result. Diagnostic and error backoff remain independent.
PNC_SETTLE_POLL_MS = 500
PNC_SETTLE_MAX_READS = 3
# One active utterance can be shorter than a second (photo countdown).
# Keep the slow navigation/diagnostic budget independent of its receipts.
ACTIVE_TTS_POLL_MS = 200
TELEMETRY_RPC_POLL_MS = 5000
MAX_AGE_MS = 500
RPC_CLOCK_SKEW_MS = 250  # MDU clock can lead HDU slightly (~17ms observed on V3.3.23)
SELF_RADIUS = 0.35
ODOM_TOPIC = "/slam/localization/odometry"
BMS_TOPIC = "/aima/bms/data/pb_3Aaimdk_2Eprotocol_2EBmsStateChannel"
ESTOP_TOPIC = "/hal_state/emergency/pb_3Aaimdk_2Eprotocol_2EEmergencyStateChannel"
ALERT_TOPIC = "/aima/hds/alert/pb_3Aaimdk_2Eprotocol_2EAlertChannel"
MOTION_TOPIC = "/mc/state/motion_info/pb_3Aaimdk_2Eprotocol_2EMotionControlMotionInfoChannel"
ROS_SOURCES = {ODOM_TOPIC: "ODOMETRY", BMS_TOPIC: "BMS", ESTOP_TOPIC: "ESTOP"}
PNC_STATES = {"PncServiceState_" + name: "SUCCEEDED" if name == "SUCCESS" else name
              for name in ("IDLE", "RUNNING", "PAUSED", "SUCCESS", "FAILED", "UNDEFINED")}
TTS_STATES = {
    "InQue": "QUEUED", "Begin": "PLAYING", "Playing": "PLAYING",
    "End": "FINISHED", "Finished": "FINISHED", "Completed": "FINISHED",
    "Stopped": "ABORTED", "Stop": "ABORTED", "Interrupted": "ABORTED", "Aborted": "ABORTED",
    "Failed": "FAILED", "Error": "FAILED",
}
TTS_FLAGS = ("is_sucess", "is_success")  # Both spellings occur on A3 firmware.
TTS_MISSING_LIMIT = 8
TTS_FIRST_STATUS_DELAY_MS = 750
ACTION_METHODS = {
    "expression": ("Expression", "expression_id"),
    "action": ("Action", "action_id"),
    "dance": ("Dance", "dance_id"),
    "checkin_gesture": ("CheckinGesture", "gesture_target"),
}
PNC_GOALS = ("PlanningNaviToGoal", "PlanningNaviToPose2D")
CONTROLS = {"pause": "ActionPause", "resume": "ActionResume", "cancel": "ActionCancel"}
ACTION_STATES = ("STARTED", "COMPLETED", "FAILED", "ABORTED")
SKILLPILOT_MOTION_METHOD = "SendMotionCommand"
DEFAULT_MOTION_CLEARANCE_M = 2.0
ARRIVAL_GESTURE_CLEARANCE_M = 0.5
MCAP_DURATION_MIN_MS = 1000
MCAP_DURATION_MAX_MS = 30_000
MCAP_DEFAULT_DURATION_MS = 8000
MCAP_PATH_RE = re.compile(
    r"^/agibot/data/resources/(?:default|custom)/motion/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)*\.mcap$"
)
MOTION_STOPS = {"PlayMotion": "StopMotion", "SelectDanceType": "SetMotionInterrupt",
                ros_rpc.PLAYER_MOTION: "StopMotion",
                ros_rpc.SEND_MOTION_COMMAND: ros_rpc.SEND_MOTION_COMMAND,
                SKILLPILOT_MOTION_METHOD: SKILLPILOT_MOTION_METHOD}
ROS_PLAYERS = {"expression": ros_rpc.PLAYER_EMOTICON, "action": ros_rpc.PLAYER_MOTION}
# Default hotel resource bindings used only by main() when --rpc-routes is omitted.
DEFAULT_HOTEL_RESOURCES = {
    "expression": {"smile": 3, "welcome": 11, "happy": 12, "apology": None, "neutral": 3},
    "action": {
        "wave_hands": "v32_danhui_Skeleton0_ta",
        "bow_welcome": "v31_jugongzhixie2_Skeleton1",
        "hand_heart": "v31_heart_pose",
        "point_left": "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap",
        "point_right": "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap",
        "point_front": "/agibot/data/resources/default/motion/guide_towards/wbc.mcap",
        "photo_pose": "v31_heart_pose",
        "greet_wave": "mc:见面招手.db",
        "taiji_pose": "mc:打太极拳.db",
        "shrug_apology": "mc:摊手.db",
        "look_around": "mc:观望.db",
    },
    "dance": {
        "simple_action_dance": "灵创-简单动作",
        "solo_dance_01": "灵创-duwu",
        "welcome_dance_01": "放克派对",
        "wedding_celebration_01": "babyshark6_finetune",
        "festival_dance_01": "灵创-太极",
    },
    "checkin_gesture": {
        "kiosk_screen": "v32_danhui_Skeleton0_ta",
        "id_reader": "v32_danhui_Skeleton0_ta",
        "camera": "v32_danhui_Skeleton0_ta",
        "card_slot": "v32_danhui_Skeleton0_ta",
        "step_back_privacy": None,
        "wave_hands": "v32_danhui_Skeleton0_ta",
        "apology": "v31_jugongzhixie2_Skeleton1",
        "point_front_desk": "v32_danhui_Skeleton0_ta",
    },
}
_RESOURCE_MAP_KEYS = {
    "expressions": "expression",
    "actions": "action",
    "dances": "dance",
    "gestures": "checkin_gesture",
}
_TOKEN_RE = re.compile(r"^[!-~]{1,2048}$")


def load_default_resources():
    """Load verified hotel resource bindings from sibling resource_map.json (disk or zipapp)."""
    raw = None
    disk_path = Path(__file__).with_name("resource_map.json")
    if disk_path.is_file():
        raw = disk_path.read_bytes()
    else:
        loader = globals().get("__loader__")
        get_data = getattr(loader, "get_data", None)
        if callable(get_data):
            candidates = (os.path.join(os.path.dirname(__file__), "resource_map.json"), "resource_map.json")
            for candidate in candidates:
                try:
                    raw = get_data(candidate)
                    break
                except OSError:
                    continue
    if raw is None:
        return deepcopy(DEFAULT_HOTEL_RESOURCES)
    data = decode_object(raw)
    normalized = {}
    for src_key, dst_key in _RESOURCE_MAP_KEYS.items():
        section = data.get(src_key, data.get(dst_key))
        if not isinstance(section, dict):
            raise ValueError(f"invalid resource_map.json section: {src_key}")
        normalized[dst_key] = dict(section)
    return normalized


def read_token_file(path):
    """Read a bridge auth token from a regular file without echoing secret values."""
    target = Path(path)
    try:
        if not target.is_file():
            raise ValueError("token file does not exist or is not a regular file")
        raw = target.read_bytes()
    except OSError:
        raise ValueError("unable to read token file") from None
    if len(raw) > 4096:
        raise ValueError("token file is too large")
    try:
        value = raw.decode("utf-8-sig").strip()
    except UnicodeDecodeError:
        raise ValueError("token file must be UTF-8 text") from None
    if not _TOKEN_RE.fullmatch(value):
        raise ValueError("token file must contain a single non-empty printable ASCII token")
    return value.encode("ascii")


def valid_mcap_path(value):
    return isinstance(value, str) and ".." not in value and bool(MCAP_PATH_RE.fullmatch(value))
# The longest dance observed in the V3.3 catalogue is 64 seconds. A timeout
# is a reason to stop, never evidence that the robot completed a routine.
MOTION_TIMEOUT_MS = 75_000


def monotonic_ms():
    return time.monotonic_ns() // 1_000_000


class BridgeError(Exception):
    def __init__(self, status, error):
        super().__init__(error)
        self.status = status
        self.error = error


def require(condition):
    if not condition:
        raise BridgeError(400, "INVALID_REQUEST")


def text(value):
    require(isinstance(value, str) and value.strip())
    return value


def task_id(data):
    value = data.get("task_id")
    require(type(value) is int and value > 0)
    return value


def decode_object(body):
    def unique(pairs):
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate JSON key")
        return result

    obj = json.loads(body.decode("utf-8"), object_pairs_hook=unique)
    if not isinstance(obj, dict):
        raise ValueError("expected a JSON object")
    # Also reject overflowed numbers such as 1e999 and lone surrogates.
    encode(obj)
    return obj


def encode(obj):
    return json.dumps(obj, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def scan_distances(scan):
    low = getattr(scan, "range_min", 0.0)
    high = getattr(scan, "range_max", math.inf)
    for distance in scan.ranges:
        if math.isfinite(distance) and distance > SELF_RADIUS and low <= distance <= high:
            yield distance


def cloud_distances(cloud, z_min, z_max):
    """Read the organized or unorganized XYZ FLOAT32 layout, including padding."""
    width, height = cloud.width, cloud.height
    step, stride = cloud.point_step, cloud.row_step
    data = memoryview(cloud.data).cast("B")
    if (width <= 0 or height <= 0 or step < 12 or stride < width * step
            or len(data) != height * stride):
        return
    offsets = {}
    for field in cloud.fields:
        if field.name in ("x", "y", "z"):
            if (field.name in offsets or field.datatype != 7 or field.count != 1
                    or not 0 <= field.offset <= step - 4):
                return
            offsets[field.name] = field.offset
    ordered = sorted(offsets.values())
    if len(ordered) != 3 or any(b - a < 4 for a, b in zip(ordered, ordered[1:])):
        return
    read = struct.Struct(">f" if cloud.is_bigendian else "<f").unpack_from
    dx, dy, dz = (offsets[name] for name in "xyz")
    for row in range(height):
        start = row * stride
        for pos in range(start, start + width * step, step):
            z = read(data, pos + dz)[0]
            if not z_min <= z <= z_max:
                continue
            # Signed X/Y coordinates are valid in every quadrant of the robot frame.
            r = math.hypot(read(data, pos + dx)[0], read(data, pos + dy)[0])
            if math.isfinite(r) and r > SELF_RADIUS:
                yield r


class ClearanceSensor:
    def __init__(self, *, z_min=0.1, z_max=2.0, clock=monotonic_ms):
        if not (math.isfinite(z_min) and math.isfinite(z_max) and z_min < z_max):
            raise ValueError("invalid Z band")
        self.z_min, self.z_max, self.clock = z_min, z_max, clock
        self.ros_available = False
        self.source = None
        self._sample = None
        self._lock = threading.Lock()

    def update(self, kind, message, *, source=None, stamp_ms=None):
        stamp = self.clock() if stamp_ms is None else stamp_ms
        nearest, count = math.inf, 0
        try:
            if kind == "scan":
                distances = scan_distances(message)
            elif kind == "pointcloud":
                distances = cloud_distances(message, self.z_min, self.z_max)
            else:
                raise ValueError("unknown sensor")
            for distance in distances:
                nearest = min(nearest, distance)
                count += 1
        except (AttributeError, TypeError, ValueError, OverflowError, struct.error, BufferError):
            count = 0
        with self._lock:
            self.source = source or kind
            self._sample = (stamp, nearest, count, self.source) if count else None

    def invalidate(self):
        with self._lock:
            self._sample = None

    def update_ros(self, kind, message, topic, frame, now_ns):
        stamp = message.header.stamp
        ns = stamp.sec * 1_000_000_000 + stamp.nanosec
        age_ns = now_ns - ns
        if (message.header.frame_id != frame or ns <= 0
                or not 0 <= age_ns <= MAX_AGE_MS * 1_000_000):
            self.invalidate()
            return
        self.update(kind, message, source=topic, stamp_ms=self.clock() - math.ceil(age_ns / 1_000_000))

    def report(self, radius_m=2.0):
        require(math.isfinite(radius_m) and radius_m > 0)
        with self._lock:
            if self._sample is not None:
                stamp, nearest, count, source = self._sample
                age = self.clock() - stamp
                if 0 <= age <= MAX_AGE_MS:
                    clear = nearest >= radius_m
                    return dict(ok=True, clearance_ok=clear, min_obstacle_m=nearest,
                                age_ms=age, source=source, sample_count=count,
                                reason=None if clear else "CLEARANCE_BLOCKED")
        return dict(ok=True, clearance_ok=False, min_obstacle_m=None, age_ms=None,
                    source=None, reason="CLEARANCE_UNAVAILABLE", sample_count=0)


def _pb(raw, schema, *, repeated=None, strict=False):
    """Bounded proto3 field reader for the stock HDU without aimdk-proto.

    Only decode fields selected by number and wire type. Reject malformed or
    duplicate singular safety fields instead of silently accepting a default.
    """
    if not isinstance(raw, bytes) or len(raw) > MAX_BODY:
        raise ValueError
    pos = 0

    def varint():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            if pos >= len(raw):
                raise ValueError
            byte = raw[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128 and value < 2**64:
                if strict and shift and byte == 0:
                    raise ValueError
                return value
        raise ValueError

    result = {}
    while pos < len(raw):
        number, wire = divmod(varint(), 8)
        if not 0 < number < 2**29 or wire not in (0, 1, 2, 5):
            raise ValueError
        if wire == 0:
            value = varint()
        else:
            size = varint() if wire == 2 else (8 if wire == 1 else 4)
            if pos + size > len(raw):
                raise ValueError
            value = raw[pos:pos + size]
            pos += size
        if number not in schema:
            if strict:
                raise ValueError
            continue
        if wire != schema[number] or number in result and number != repeated:
            raise ValueError
        if number == repeated:
            result.setdefault(number, []).append(value)
        else:
            result[number] = value
    return result


def _timestamp_ns(seconds, nanos, millis):
    if not all(type(n) is int and n >= 0 for n in (seconds, nanos, millis)) or nanos >= 10**9:
        raise ValueError
    ns = seconds * 10**9 + nanos
    if ns and millis and ns // 10**6 != millis:
        raise ValueError
    return ns or millis * 10**6


def _battery(packs):
    # hal_bms_channel: charge (float), supply, abnormal, charger and pack state.
    if len(packs) != 2:
        raise ValueError
    slots, charging, blockers = [], [], []
    for index, raw in enumerate(packs):
        pack = _pb(raw, {7: 5, 9: 0, 12: 0, 13: 0, 14: 0})
        supply, charger, connected = (pack.get(n, 0) for n in (9, 13, 14))
        charge = struct.unpack("<f", pack[7])[0] if 7 in pack else None
        if connected == 1 and charge is not None and 0 <= charge <= 100:
            slots.append(int(charge))
        else:
            slots.append(None)
            blockers.append(f"BATTERY_{index}_UNAVAILABLE")
        if pack.get(12, 0):
            blockers.append(f"BATTERY_{index}_ABNORMAL")
        if charger == 1 or supply == 1:
            charging.append(True)
        elif connected == 1 and charger == 0 and supply in (0, 2):
            charging.append(False)
        else:
            charging.append(None)
    # An attached charger is protected even when both packs have reached full.
    value = True if True in charging else (None if None in charging else False)
    if value is None:
        blockers.append("CHARGING_UNAVAILABLE")
    return dict(battery_pct=slots, charging=value, blockers=blockers)


def _emergency(raw):
    # A present but empty EmergencyState is the proto3 all-clear encoding.
    flags = _pb(raw, dict.fromkeys(range(1, 22), 0))
    if any(v not in (0, 1) for k, v in flags.items() if k != 2):
        raise ValueError
    reason = flags.get(2, 0)
    if any(flags.get(n) for n in (1, 19, 20, 21)) or reason in (1, 2, 19, 20, 21):
        return dict(estop=True)
    if reason or any(flags.values()):
        return dict(estop=None, blockers=["EMERGENCY_ALARM"])
    return dict(estop=False)


# HDU libaimdk_protocol_alert_channel_type_support.so. AlertChannel has
# no Header. Validate embedded messages too, without retaining diagnostics.
_HDS_STRINGS = {1: str, 2: str}  # AlertSolution and both string map entries
_HDS_EXCEPTION = {1: {1: int, 2: int, 3: int}, 2: int, 3: int, 4: int, 5: str, 6: str}
_HDS_ALERT = {1: str, 2: int, 3: int, 4: str, 5: int, 6: _HDS_EXCEPTION, 7: str,
              8: int, 9: int, 10: int, 11: _HDS_STRINGS, 12: _HDS_STRINGS, 13: _HDS_STRINGS}


def _hds_message(raw, schema, repeated=()):
    fields = ros_rpc.decode_wire_fields(raw)
    for number, values in fields.items():
        kind = schema.get(number)
        if kind is None or (number not in repeated and len(values) != 1):
            raise ValueError
        for value in values:
            if type(value) is not (int if kind is int else bytes):
                raise ValueError
            if kind is str:
                value.decode("utf-8")
            elif isinstance(kind, dict):
                _hds_message(value, kind)
    return {n: values[0] for n, values in fields.items() if n not in repeated}


def _alert_channel(raw):
    outer = _hds_message(raw, {1: bytes, 2: int})
    count = outer.get(2, 0)
    if count >= 2**32:
        raise ValueError
    alert = _hds_message(outer.get(1, b""), _HDS_ALERT, repeated=(6, 11, 12, 13))
    state = alert.get(5, 0)
    if state not in range(5) or alert.get(9, 0) not in (0, 1):
        raise ValueError
    # Proto3 omits a zero count. Only CLEARED (2) or an explicit empty
    # channel can clear. ACTIVE, ExceptionChanged and Recovering all block.
    cleared = state == 2
    present = bool(outer.get(1))
    if not present and 2 not in outer:
        raise ValueError
    active = count > 0 or (present and not cleared)
    code = alert.get(4, b"")
    safe_code = code.decode("ascii") if not cleared and re.fullmatch(rb"A[0-9]{7}", code) else "HDS_ALERT"
    # These uint64 event times have no declared unit. Compare like with
    # like for delayed clears. Use ROS receipt time for cross-source ordering.
    return dict(alerts=[{"code": safe_code}] if active else [],
                event_time=alert.get(3 if cleared else 2, 0))


def _motion_info(raw):
    # V3.3 mc_info_channel.proto. Both submessages must be present. Only
    # within a validated submessage does an omitted proto3 bool mean false.
    outer = _pb(raw, {1: 2, 2: 2, 3: 2, 4: 0, 5: 0, 6: 2, 7: 0, 8: 2, 9: 2}, strict=True)
    header = _pb(outer[1], {1: 0, 2: 2, 3: 2, 4: 0, 5: 2}, strict=True)
    stamp = _pb(header[2], {1: 0, 2: 0, 3: 0}, strict=True)
    ns = _timestamp_ns(*(stamp.get(n, 0) for n in (1, 2, 3)))
    dance = _pb(outer[3], {1: 0, 2: 2, 3: 1, 4: 1}, strict=True)
    motion = _pb(outer[8], {1: 0, 2: 0, 3: 2, 4: 1}, strict=True)
    if any(v not in (0, 1) for v in (dance.get(1, 0), motion.get(1, 0), motion.get(2, 0),
                                     outer.get(5, 0), outer.get(7, 0))):
        raise ValueError

    def number(fields, key):
        if key not in fields:
            return None
        value, = struct.unpack("<d", fields[key])
        if not math.isfinite(value):
            raise ValueError
        return value

    name = dance.get(2, b"").decode("utf-8")
    if dance.get(1) and not name.strip():
        raise ValueError
    number(motion, 4)
    return ns, dict(motion_running=bool(motion.get(1)), motion_paused=bool(motion.get(2)),
                    motion_name=motion.get(3, b"").decode("utf-8"),
                    is_dancing=bool(dance.get(1)), dance_name=name,
                    dance_progress=number(dance, 3), dance_duration=number(dance, 4))


def safety_fields(topic, wrapper):
    if wrapper.serialization_type != "pb" or not 0 < len(wrapper.data) <= MAX_BODY:
        raise ValueError
    if topic == ALERT_TOPIC:
        return None, _alert_channel(ros_rpc.wrapper_octets(wrapper.data))
    if topic == MOTION_TOPIC:
        return _motion_info(ros_rpc.wrapper_octets(wrapper.data))
    raw = b"".join(wrapper.data) if isinstance(wrapper.data[0], bytes) else bytes(wrapper.data)
    outer = _pb(raw, {1: 2, 2: 2, 3: 2}, repeated=3)
    header = _pb(outer[1], {2: 2})
    stamp = _pb(header[2], {1: 0, 2: 0, 3: 0})
    ns = _timestamp_ns(*(stamp.get(n, 0) for n in (1, 2, 3)))
    if topic == BMS_TOPIC:
        return ns, _battery(outer[3])
    if topic == ESTOP_TOPIC:
        return ns, _emergency(outer[2])
    raise ValueError


def verified_lobby_map(bindings):
    """Only an explicitly single-floor hotel binding can identify the ROS map frame."""
    if not isinstance(bindings, dict):
        return None
    map_id = bindings.get("map_id")
    if type(map_id) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", str(map_id)):
        return None
    entries = bindings.get("pois", bindings.get("goals"))
    if not isinstance(entries, dict) or not entries or bindings.get("floor", "1F") != "1F":
        return None
    for point in entries.values():
        if (not isinstance(point, dict) or point.get("floor", bindings.get("floor")) != "1F"
                or str(point.get("map_id", map_id)) != str(map_id)):
            return None
        payload = point.get("payload", {})
        if not isinstance(payload, dict) or str(payload.get("map_id", map_id)) != str(map_id):
            return None
    return str(map_id)


def odometry_fields(message):
    stamp = message.header.stamp
    ns = _timestamp_ns(stamp.sec, stamp.nanosec, 0)
    p, q = message.pose.pose.position, message.pose.pose.orientation
    if (message.header.frame_id != "map" or not all(map(math.isfinite, (p.x, p.y)))
            or not .999 <= math.hypot(q.x, q.y, q.z, q.w) <= 1.001):
        raise ValueError
    yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
    # Odometry alone only locates the robot in the active map, not on a floor.
    fields = dict(pose=dict(x=p.x, y=p.y, yaw=yaw, floor=None), localization_ok=True)
    try:
        twist = message.twist.twist
        linear, angular = (math.hypot(v.x, v.y, v.z) for v in (twist.linear, twist.angular))
        if not math.isfinite(linear + angular):
            raise ValueError
        fields["stationary"] = linear <= .02 and angular <= .05
    except (AttributeError, ValueError, TypeError, OverflowError):
        fields.update(stationary=None, blockers=["VELOCITY_UNAVAILABLE"])
    return ns, fields


@dataclass
class PendingAlert:
    received_ms: int
    receipt_ns: int
    event_time: int
    alerts: list


class RosTelemetry:
    """Independent source times; a failed callback invalidates only its own channel."""

    def __init__(self, clock=monotonic_ms, on_motion=None, on_skill=None):
        self.clock = clock
        self._lock = threading.Lock()
        self._samples = {}
        self._pending_alert = None
        self._motion_ns = 0
        self._on_motion = on_motion
        self._on_skill = on_skill
        self._skill_seen = None

    def skill_publishers(self, count):
        with self._lock:
            self._skill_seen = self.clock() if count == 1 else None

    def skill_connected(self):
        with self._lock:
            return self._skill_seen is not None and 0 <= self.clock() - self._skill_seen <= MAX_AGE_MS

    def receive(self, topic, message, now_ns):
        received = self.clock()
        if topic == linkcraft.TOPIC:
            if not self._on_skill:
                return
            try:
                if message.serialization_type != "pb" or not 0 < len(message.data) <= 1024:
                    raise ValueError("invalid skill status wrapper")
                event = linkcraft.status(ros_rpc.decode_wire_fields(ros_rpc.wrapper_octets(message.data)))
            except (ValueError, TypeError, AttributeError, OverflowError):
                self.skill_publishers(0)
                self._on_skill(None, received)
                return
            if event is not None:
                self._on_skill(event, received)
            return
        try:
            ns, fields = (odometry_fields(message) if topic == ODOM_TOPIC else safety_fields(topic, message))
            if topic == ALERT_TOPIC:
                ns = now_ns
            if ns <= 0 or ns > now_ns:
                raise ValueError
            sample = (received - math.ceil((now_ns - ns) / 10**6), fields)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, struct.error):
            sample = None
        with self._lock:
            if topic == MOTION_TOPIC and sample is not None:
                if ns <= self._motion_ns or received - sample[0] > MAX_AGE_MS:
                    sample = None
                else:
                    self._motion_ns = ns
            if topic == ALERT_TOPIC and sample is not None:
                # HDS publishes events. Keep a positive event even if the next
                # callback fails to decode or an older empty frame arrives late.
                pending = self._pending_alert
                event_time = fields["event_time"]
                if fields["alerts"]:
                    if pending:
                        event_time = max(event_time, pending.event_time)
                        ns = max(ns, pending.receipt_ns)
                    self._pending_alert = PendingAlert(received, ns, event_time, fields["alerts"])
                elif pending and (ns < pending.receipt_ns or 0 < event_time < pending.event_time):
                    return
                else:
                    self._pending_alert = None
            self._samples[topic] = sample
        # Never enter Bridge under the sample lock. Record even very short
        # running edges between watchdog ticks without doing I/O on ROS.
        if topic == MOTION_TOPIC and self._on_motion:
            self._on_motion(sample)

    def motion(self):
        with self._lock:
            sample = self._samples.get(MOTION_TOPIC)
            if sample is not None and 0 <= self.clock() - sample[0] <= MAX_AGE_MS:
                return sample[1].copy()
            return None

    def clear(self):
        with self._lock:
            self._samples.clear()
            self._motion_ns = 0
            self._skill_seen = None

    def confirm_no_alerts(self, started_ms, stamp_ns):
        """Only a new, successful empty GetAlertList can retire a ROS alarm."""
        with self._lock:
            pending = self._pending_alert
            if (pending and started_ms > pending.received_ms
                    and (stamp_ns is None or stamp_ns > pending.receipt_ns)):
                self._pending_alert = None

    def _alerts(self):
        # Silence is normal. Only GetAlertList supplies the all-clear baseline.
        invalid = ALERT_TOPIC in self._samples and self._samples[ALERT_TOPIC] is None
        result = {"blockers": ["ALERTS_UNAVAILABLE"] if invalid else []}
        if self._pending_alert:
            result["alerts"] = deepcopy(self._pending_alert.alerts)
        return result

    def alerts(self):
        with self._lock:
            return self._alerts()

    def snapshot(self):
        with self._lock:
            now = self.clock()
            fields = self._alerts()
            blockers = fields.pop("blockers")
            sources = ROS_SOURCES.items()
            if MOTION_TOPIC in self._samples:
                sources = (*sources, (MOTION_TOPIC, "MOTION_INFO"))
            for topic, source in sources:
                sample = self._samples.get(topic)
                if sample is None:
                    blockers.append(source + ("_INVALID" if topic in self._samples else "_UNAVAILABLE"))
                elif not 0 <= now - sample[0] <= MAX_AGE_MS:
                    blockers.append(source + "_STALE")
                else:
                    fields.update(sample[1])
                    if topic == ODOM_TOPIC:
                        # Same clock as the cancellation receipt. A fresh HTTP response
                        # alone does not prove that the wheels were sampled after braking.
                        fields["velocity_sample_ms"] = sample[0]
                    blockers.extend(fields.pop("blockers", []))
        return dict(fields, blockers=blockers)


def run_ros(sensor, kind, topic, frame, done, telemetry):
    """Optional ROS worker. Use acquisition time, not just callback arrival time."""
    try:
        import rclpy
        from rclpy.context import Context
        from rclpy.executors import SingleThreadedExecutor
        from rclpy.qos import qos_profile_sensor_data
    except (ImportError, OSError):
        return
    context = Context()
    node = executor = None
    try:
        context.init(args=[], initialize_logging=False)
        node = rclpy.create_node("hotel_hdu_bridge", context=context, enable_rosout=False,
                                 start_parameter_services=False)
        executor = SingleThreadedExecutor(context=context)
        executor.add_node(node)

        def receive(message):
            sensor.update_ros(kind, message, topic, frame, node.get_clock().now().nanoseconds)

        def subscribe(source, msg_type):
            def update(message):
                telemetry.receive(source, message, node.get_clock().now().nanoseconds)

            return node.create_subscription(msg_type, source, update, qos_profile_sensor_data)

        if kind != "none":
            try:
                from sensor_msgs.msg import LaserScan, PointCloud2
                msg_type = LaserScan if kind == "scan" else PointCloud2
                node.create_subscription(msg_type, topic, receive, qos_profile_sensor_data)
                sensor.source = topic
            except (ImportError, OSError, RuntimeError):
                sensor.invalidate()
        try:
            from nav_msgs.msg import Odometry
            subscribe(ODOM_TOPIC, Odometry)
        except (ImportError, OSError, RuntimeError):
            pass
        skill_subscription = None
        try:
            from ros2_plugin_proto.msg import RosMsgWrapper
        except (ImportError, OSError, RuntimeError):
            telemetry.receive(ALERT_TOPIC, None, 0)
        else:
            for source in (BMS_TOPIC, ESTOP_TOPIC, ALERT_TOPIC, MOTION_TOPIC):
                try:
                    subscribe(source, RosMsgWrapper)
                except (ImportError, OSError, RuntimeError):
                    telemetry.receive(source, None, 0)
            try:
                skill_subscription = subscribe(linkcraft.TOPIC, RosMsgWrapper)
            except (ImportError, OSError, RuntimeError):
                logging.exception("SkillStatus subscription unavailable")
        sensor.ros_available = True
        next_skill_check = 0.0
        while not done.is_set() and context.ok():
            executor.spin_once(timeout_sec=0.1)
            if skill_subscription is not None and time.monotonic() >= next_skill_check:
                next_skill_check = time.monotonic() + .15
                try:
                    telemetry.skill_publishers(skill_subscription.get_publisher_count())
                except (AttributeError, RuntimeError, OSError):
                    logging.exception("SkillStatus publisher check failed")
                    telemetry.skill_publishers(0)
                    skill_subscription = None
    finally:
        sensor.ros_available = False
        sensor.invalidate()
        telemetry.clear()
        if executor is not None:
            executor.shutdown()
        if node is not None:
            node.destroy_node()
        if context.ok():
            context.shutdown()


# Service prefixes are deployment defaults. Override them with the probe results.
DEFAULT_ROUTES = {
    **{name: f"http://10.42.10.11:53176/rpc/aimdk.protocol.PncService/{name}"
       for name in (*PNC_GOALS, "ActionGetState", *CONTROLS.values())},
    **{name: f"http://10.42.10.10:59301/rpc/aimdk.protocol.TTSService/{name}"
       for name in ("PlayTTS", "PlayMediaFile", "GetAudioStatus", "StopTTSTraceId")},
    **{name: f"http://10.42.10.12:56322/rpc/aimdk.protocol.MotionControlMotionService/{name}"
       for name in ("SelectDanceType", "PlayMotion", "PauseMotion", "ResumeMotion", "StopMotion",
                    "SetMotionInterrupt", "GetDanceTypeList", "GetMotionList")},
    SKILLPILOT_MOTION_METHOD: "http://10.42.10.12:52893/rpc/aimdk.protocol.MotionCommandService/SendMotionCommand",
    linkcraft.METHOD: "http://10.42.10.12:52893/rpc/aimdk.protocol.SkillPilotService/SkillPackage",
    "GetCurrentWorkingMap": "http://10.42.10.11:50807/rpc/aimdk.protocol.MappingService/GetCurrentWorkingMap",
    "GetResourceMaps": "http://10.42.10.11:50807/rpc/aimdk.protocol.MappingService/GetResourceMaps",
    "GetAction": "http://10.42.10.12:56322/rpc/aimdk.protocol.MotionControlActionService/GetAction",
    "GetAlertList": "http://10.42.10.12:50587/rpc/aimdk.protocol.HDSService/GetAlertList",
    "GetResourceList": "http://10.42.10.10:51049/rpc/aimdk.protocol.ResourceService/GetResourceList",
}


class RpcTransport(Protocol):
    def call(self, method: str, payload: dict) -> dict: ...


def upstream_ok(reply, *, allow_unknown_state=False):
    if not isinstance(reply, dict) or not reply:
        return False
    if "header" in reply:
        header = reply["header"]
        if (not isinstance(header, dict) or type(header.get("code")) not in (int, str)
                or header["code"] not in (0, "0")):
            return False
    state = reply.get("state")
    allowed_states = ("CommonState_SUCCESS", "CommonState_UNKNOWN") if allow_unknown_state else ("CommonState_SUCCESS",)
    if isinstance(state, str) and state.startswith("CommonState_") and state not in allowed_states:
        return False
    return (reply.get("ok", True) is True and reply.get("accepted", True) is True
            and reply.get("success", True) is True and not reply.get("error")
            and type(reply.get("code", 0)) in (int, str) and reply.get("code", 0) in (0, "0", "OK"))


def acknowledged(reply, *, stop=False, allow_unknown_state=False):
    """Treat an unknown or contradictory write receipt as unconfirmed."""
    allowed_states = ("CommonState_SUCCESS", "CommonState_UNKNOWN") if allow_unknown_state else ("CommonState_SUCCESS",)
    if (not upstream_ok(reply, allow_unknown_state=allow_unknown_state)
            or reply.get("state", "CommonState_SUCCESS") not in allowed_states):
        return False
    if allow_unknown_state and reply.get("state") == "CommonState_UNKNOWN" and "header" not in reply:
        return False
    flags = ("ok", "success", "accepted")
    states = ("OK", "STARTED", "COMPLETED", "ACCEPTED")
    if stop:
        flags += ("stopped", "aborted", "cancelled", "canceled",
                  "action_aborted", "tts_stopped", "pnc_cancelled")
        states = ("OK", "STOPPED", "ABORTED", "CANCELLED", "CANCELED", "COMPLETED")
    if "status" in reply and reply["status"] not in states:
        return False
    return (all(reply.get(k, True) is True for k in flags)
            and ("header" in reply or "code" in reply or reply.get("state") == "CommonState_SUCCESS"
                 or any(k in reply for k in flags) or reply.get("status") in states))


def matches_id(reply, key, expected):
    value = reply.get(key, expected)
    # Protobuf JSON serializes uint64 as a decimal string. Never coerce traces.
    return (type(value) is type(expected) and value == expected
            or key == "task_id" and value == str(expected))


def motion_receipt(reply):
    """Expose the result without upstream trace IDs, timestamps or free text."""
    if reply is None:
        return None
    data = {k: reply[k] for k in ("ok", "accepted", "stopped", "success") if type(reply.get(k)) is bool}
    if isinstance(reply.get("header"), dict):
        code = reply["header"].get("code")
        data["header"] = {"code": code if re.fullmatch(r"-?\d{1,10}", str(code)) else None}
    for key in ("state", "status", "code"):
        if key in reply and re.fullmatch(r"[A-Za-z_0-9]{1,48}", str(reply[key])):
            data[key] = reply[key]
    return data


def tts_acknowledged(reply, *, stop=False, allow_unknown_state=False):
    """Keep vendor-specific success flags scoped to the audio service."""
    if reply.get("error_message", "") != "":
        return False
    flags = [reply[key] for key in TTS_FLAGS if key in reply]
    if flags:
        if not all(flag is True for flag in flags):
            return False
        # Retain any contradictory legacy status, code or success field.
        reply = {"success": True, **reply}
    return acknowledged(reply, stop=stop, allow_unknown_state=allow_unknown_state)


def tts_echo_matches(reply, payload):
    trace = payload["trace_id"]
    # A native echo is not an acknowledgement by itself. A transport header
    # can still say success when the speech service did not accept the text.
    vendor = any(key in reply for key in TTS_FLAGS)
    if not vendor and ("text" in reply or "domain" in reply) and not any(
            key in reply for key in ("ok", "accepted", "success")):
        return False
    if "trace_id" in reply:
        returned = reply["trace_id"]
        if not isinstance(returned, str) or not re.fullmatch(
                re.escape(trace) + r"(?:_[A-Za-z0-9_-]{1,96})?", returned):
            return False
    elif vendor:
        return False
    return all(key not in reply or reply[key] == payload[key] for key in ("domain", "text"))


def rpc_telemetry(method, reply):
    """Project only safe contract fields. Unknown modes never grant motion."""
    if not upstream_ok(reply):
        raise ValueError
    stamp = reply.get("header", {}).get("timestamp")
    ns = None
    if stamp is not None:
        parts = [stamp.get(k, 0) for k in ("seconds", "nanos", "ms_since_epoch")]
        if not all(type(v) in (int, str) and re.fullmatch(r"[0-9]{1,20}", str(v)) for v in parts):
            raise ValueError
        ns = _timestamp_ns(*map(int, parts))
        if not -RPC_CLOCK_SKEW_MS * 10**6 <= time.time_ns() - ns <= MAX_AGE_MS * 10**6:
            raise TimeoutError
    if method == "GetCurrentWorkingMap":
        value = reply["data"]["map_id"]
        if (type(value) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", str(value))
                or int(value) >= 2**64):
            raise ValueError
        return dict(map_id=value)
    if method == "GetAction":
        info = reply["info"]
        action, status = info["current_action"], info["status"]
        if not isinstance(action, str) or not re.fullmatch(r"MotionControlAction_[A-Z_0-9]{1,48}", action):
            raise ValueError
        if status not in ("MotionControlActionStatus_RUNNING", "MotionControlActionStatus_PREPARE",
                          "MotionControlActionStatus_DONE") or action == "MotionControlAction_UNKNOWN":
            return dict(motion_action=action, motion_free=None, blockers=["MOTION_STATE_UNKNOWN"])
        # Same navigation mode requirement as the A3 trial executor. PASSIVE
        # running (e.g. parked on a charger) does not establish readiness.
        return dict(motion_action=action, motion_free=action == "MotionControlAction_MOTION"
                    and status == "MotionControlActionStatus_RUNNING" and info.get("ext_action", "") == "")
    if method == "GetAlertList":
        alerts = reply["data"]["alerts"]
        if not isinstance(alerts, list):
            raise ValueError
        # Keep one entry per alert, without arbitrary diagnostic or guest text.
        result = []
        for item in alerts:
            code = item.get("code", item.get("alert_code")) if isinstance(item, dict) else item
            if type(code) in (int, str) and re.fullmatch(r"[A-Z_0-9]{1,48}", str(code)) and not re.search(
                    r"\d{9}", str(code)):
                result.append({"code": code})
            else:
                result.append({"code": "HDS_ALERT"})
        return dict(alerts=result, alert_stamp_ns=ns)
    raise ValueError


class HttpRpc:
    def __init__(self, routes=None, *, connect=HTTPConnection):
        self.connect = connect
        self.routes = {}
        self.disabled = {key for key, value in (routes or {}).items() if value is None}
        for method, url in (DEFAULT_ROUTES | (routes or {})).items():
            if url is None:
                continue
            uri = urlsplit(url)
            if (uri.scheme != "http" or not uri.hostname or uri.username is not None
                    or not uri.port or not uri.path.startswith("/") or uri.query or uri.fragment
                    or ipaddress.ip_address(uri.hostname) not in ipaddress.ip_network("10.42.10.0/24")):
                raise ValueError("invalid internal RPC URL")
            self.routes[method] = (uri.hostname, uri.port, uri.path)

    def call(self, method, payload):
        if method not in self.routes:
            raise BridgeError(409, "RESOURCE_UNMAPPED")
        host, port, path = self.routes[method]
        if method in resource_inventory.READS or method == "GetResourceMaps":
            rpc_timeout = 1.5
        elif method in TELEMETRY_RPCS:
            rpc_timeout = .25
        elif method in ("ActionCancel", "ActionPause", "ActionResume"):
            rpc_timeout = 1.2
        else:
            rpc_timeout = .4
        conn = self.connect(host, port, timeout=rpc_timeout)
        try:
            conn.request("POST", path, encode(payload), {"Content-Type": "application/json"})
            response = conn.getresponse()
            # A single additional creation can take the list over 64 KiB.
            limit = (MAP_TOPOLOGY_LIMIT if method == "GetResourceMaps" else
                     2 * 1024 * 1024 if method in resource_inventory.READS else MAX_BODY)
            raw = response.read(limit + 1)
            if response.status != 200 or len(raw) > limit:
                raise BridgeError(502, "UPSTREAM_ERROR")
            return decode_object(raw)
        finally:
            conn.close()


@dataclass
class Job:
    identifier: int | str
    pending: bool = True
    interrupted: bool = False
    stops_pending: int = 0


class EmoticonJob(Job):
    """The ROS receipt alone provides no playback or stop confirmation."""


class LegacyMotionJob(Job):
    """Legacy Action, Dance and CheckinGesture still occupy the physical motion channel."""


@dataclass
class MotionJob(Job):
    name: str | None = None
    method: str = "PlayMotion"
    motion_cmd_id: str | None = None
    started_ms: int = 0
    last_frame_ms: int = 0
    deadline: int = 0
    seen_running: bool = False
    ended: bool = False
    invalid: bool = False
    interrupt_ms: int | None = None
    interrupt_idle: bool = False
    clearance_radius_m: float = DEFAULT_MOTION_CLEARANCE_M
    mcap_end_ms: int | None = None
    soft_interrupt: bool = False
    skill: linkcraft.Session | None = None
    first_fault: str | None = None
    last_poll_ms: int = 0

    def invalidate(self, cause):
        # Preserve the first observation. A later software latch must not
        # replace the initiating fault with a supposed hardware E-stop.
        self.invalid = True
        self.first_fault = self.first_fault or cause


@dataclass
class TtsJob(Job):
    returned_trace: str | None = None
    status_trace: str | None = None
    playing: bool = False
    missing_polls: int = 0
    last_status: str = "STARTED"
    started_ms: int = 0
    estimated_end_ms: int = 0

    def lookup_trace(self):
        # A short phrase can leave the queue before the second 5 s poll.
        # Try the exact bound PlayTTS echo first, alternate only on absence,
        # and pin the lookup that actually observed queue/playback evidence.
        if self.status_trace:
            return self.status_trace
        if self.returned_trace and self.missing_polls % 2 == 0:
            return self.returned_trace
        return self.identifier


STOP_METHODS = {
    "pnc": ("ActionCancel", "task_id"),
    "tts": ("StopTTSTraceId", "trace_id"),
    "action": ("ActionStop", "cmd_id"),
}
TELEMETRY_RPCS = {"GetCurrentWorkingMap": "MAP", "GetAction": "MOTION", "GetAlertList": "ALERTS"}


class Bridge:
    """State shared by request threads and the local, independent lease timer."""

    def __init__(self, rpc: RpcTransport | None = None, *, allow_motion=False,
                 sensor=None, resources=None, clock=monotonic_ms, ros_client=None,
                 observe_motion_status=True, head_screen=None, floor_bindings=None):
        self.rpc = rpc if rpc is not None else HttpRpc()
        self.allow_motion = allow_motion is True
        self._lobby_map = verified_lobby_map(floor_bindings)
        self.clock = clock
        self.sensor = sensor or ClearanceSensor(clock=clock)
        self.ros = RosTelemetry(clock, on_motion=self._motion_frame, on_skill=self._skill_frame)
        self._ros_client = ros_client
        self._head_screen = head_screen
        # The former diagnostic option remains accepted for old route files.
        # It cannot disable local monitoring. GetMotionStatus field 4 is neck enable.
        self.resources = resources or {}
        self.inventory_instance = os.urandom(12).hex()
        self._inventory_lock = threading.Lock()
        self._map_read_lock = threading.Lock()
        self._lock = threading.Condition()
        self._closed = False
        self._session = self._deadline = self._expired_session = None
        self._expiry_pending = False
        self._estop = False
        self._estop_revision = 0
        self._estop_pending = 0
        self._motion_lock_reason = None
        self._active: dict[str, Job] = {}
        # A stop must also invalidate requests still reading telemetry/resources,
        # before they have a Job in _active. An action-only stop leaves speech alone.
        self._stop_epochs = {"pnc": 0, "action": 0, "tts": 0}
        self._last_action = None
        self._poll_lock = threading.Lock()
        self._tts_poll_lock = threading.Lock()
        self._next_audio_poll = 0
        self._action_poll_lock = threading.Lock()
        self._next_action_poll = 0
        self._telemetry_lock = threading.Lock()
        self._next_telemetry_poll = 0
        self._telemetry_cache = None
        self._next_normalized_poll = 0
        self._normalized_cache = None
        self._next_poll = 0
        self._pnc_generation = 0
        self._pnc_checks = set()
        self._cancelled_pnc = {}
        self._cancelled_media = {}
        self._cached_generation = None
        self._settle_reads = 0
        self._cached = None
        # A Control PC may use a canonical path or its locally configured alias.
        # Never use a caller-supplied URL as the destination of an RPC.
        self._goals = {urlsplit(DEFAULT_ROUTES[name]).path: name for name in PNC_GOALS}
        if isinstance(self.rpc, HttpRpc):
            for name in PNC_GOALS:
                if name in self.rpc.routes:
                    path = self.rpc.routes[name][2]
                    if self._goals.setdefault(path, name) != name:
                        raise ValueError("ambiguous PNC route")

    def _ros_rpc(self, *, stopping=False):
        with self._lock:
            # Shutdown closes admission first, then brakes any running motion
            # through its existing client before tearing down the ROS node.
            if self._closed and (not stopping or self._ros_client is None):
                raise BridgeError(503, "CLIENT_CLOSED")
            if self._ros_client is None:
                self._ros_client = ros_rpc.RosRpcClient(allow_write=self.allow_motion, timeout_sec=.25,
                                                        write_guard=self._ros_write_ready)
            return self._ros_client

    def _ros_write_ready(self):
        # Called by the native worker after discovery, just before call_async.
        with self._lock:
            try:
                self._gate()
            except BridgeError:
                return False
            job = self._active.get("action")
            if not job or job.interrupted or not job.pending:
                return False
            return isinstance(job, EmoticonJob) or isinstance(job, MotionJob) and not self._motion_hazard(job)

    def _call(self, method, payload):
        try:
            reply = self.rpc.call(method, payload)
            if not isinstance(reply, dict):
                raise BridgeError(502, "UPSTREAM_ERROR")
            return reply
        except BridgeError:
            raise
        except Exception as exc:
            # An injected adapter must never kill the watchdog or skip other stops.
            raise BridgeError(502, "UPSTREAM_ERROR") from exc

    def watchdog(self):
        while True:
            with self._lock:
                if self._closed:
                    return
                if self._deadline is None:
                    job = self._active.get("action")
                    if isinstance(job, MotionJob) and job.interrupted:
                        if job.interrupt_idle and not job.stops_pending:
                            self._finish("action", job, "FAILED")
                            continue
                        self._lock.wait(0.05)
                        continue
                    self._lock.wait()
                    continue
                remaining = self._deadline - self.clock()
                job = self._active.get("action")
                if remaining > 0:
                    monitor = isinstance(job, MotionJob) and (not job.interrupted or job.interrupt_ms is not None)
                    self._lock.wait(min(remaining, 50) / 1000 if monitor else remaining / 1000)
            self.expire()

    def _skill_frame(self, event, stamp):
        with self._lock:
            job = self._active.get("action")
            if not isinstance(job, MotionJob) or not job.skill:
                return
            if event is None:
                job.invalidate("SKILL_FRAME_INVALID")
            elif stamp >= job.started_ms:
                job.skill.receive(*event, stamp)
            self._lock.notify_all()

    def _motion_frame(self, sample):
        with self._lock:
            job = self._active.get("action")
            if not isinstance(job, MotionJob) or not job.name:
                return
            if sample is None:
                job.invalidate("MOTION_FRAME_INVALID")
            elif sample[0] > job.last_frame_ms:
                stamp, info = sample
                if stamp - job.last_frame_ms > MAX_AGE_MS:
                    job.invalidate("MOTION_FRAME_STALE")
                job.last_frame_ms = stamp
                if job.skill:
                    # The motion name in a package need not match its display name.
                    if (info["motion_paused"] or info["motion_running"]) and not job.skill.stop_sent:
                        job.invalidate("SKILL_MOTION_CONFLICT")
                    if info["is_dancing"] and job.skill.success_ms is None and not job.skill.stop_sent:
                        job.seen_running = True
                    job.skill.motion(stamp, info)
                    job.interrupt_idle = job.skill.stop_sent and job.skill.idle
                    job.ended = job.seen_running and job.skill.idle and not job.skill.stop_sent
                    self._lock.notify_all()
                    return
                dance = job.method == "SelectDanceType"
                running = info["is_dancing"] if dance else info["motion_running"]
                name = info["dance_name"] if dance else info["motion_name"]
                if (running and name and name != job.name) or (
                        info["motion_running"] if dance else info["is_dancing"]):
                    job.invalidate("MOTION_RESOURCE_CONFLICT")
                elif job.interrupt_ms is not None:
                    if stamp > job.interrupt_ms:
                        job.interrupt_idle = not running and not info["motion_paused"]
                elif not job.interrupted:
                    if running:
                        job.seen_running = True
                        job.ended = False
                    elif job.seen_running and not info["motion_paused"]:
                        job.ended = True
            self._lock.notify_all()

    def _motion_hazard(self, job):
        if self.clock() >= job.deadline:
            return "MOTION_TIMEOUT"
        clearance = self.sensor.report(job.clearance_radius_m)
        if not clearance["clearance_ok"]:
            return clearance["reason"]
        if job.invalid or (job.name and self.ros.motion() is None):
            return "MOTION_STATUS_UNAVAILABLE"
        if job.skill and (not self.ros.skill_connected() or job.skill.failed
                          or job.skill.success_ms is not None and not job.seen_running
                          or not (job.skill.running and job.seen_running) and self.clock() - job.started_ms > 3000):
            return "SKILL_STATUS_UNCONFIRMED"
        # The ROS callbacks and this timer are local to the HDU. A PC which
        # keeps renewing leases but stops polling cannot bypass the guard.
        if isinstance(self.rpc, HttpRpc) and "Telemetry" not in self.rpc.routes:
            sample = self.ros.snapshot()
            if sample.get("estop") is True:
                return "ESTOP"
            if sample.get("charging") is not False or sample.get("estop") is not False:
                return "MOTION_UNSAFE"
        else:
            sample = self.ros.alerts()
        if sample.get("alerts") or sample["blockers"]:
            return "MOTION_UNSAFE"
        return None

    def _latch_motion(self, job, reason):
        """Called under the bridge lock. Never log names, commands or vendor payloads."""
        if not self._estop or self._motion_lock_reason is None:
            self._estop_revision += 1
        self._estop = True
        if self._motion_lock_reason is None:
            self._motion_lock_reason = job.first_fault or reason
            logging.error("motion_guard_latched cause=%s elapsed_ms=%d seen_running=%s",
                          self._motion_lock_reason, self.clock() - job.started_ms, job.seen_running)

    def _retire_interrupted_action_locked(self):
        job = self._active.get("action")
        if (isinstance(job, MotionJob) and job.interrupted
                and job.interrupt_idle and not job.stops_pending):
            self._finish("action", job, "FAILED")
            return True
        return False

    def expire(self):
        soft_reasons = ("CLEARANCE_BLOCKED", "CLEARANCE_UNAVAILABLE", "MOTION_TIMEOUT")
        mc_poll = None
        with self._lock:
            self._retire_interrupted_action_locked()
            if self._deadline is None:
                return
            expired = self.clock() >= self._deadline
            if expired:
                self._expired_session = self._session
                self._session = self._deadline = None
                self._expiry_pending = True
            else:
                job = self._active.get("action")
                if not isinstance(job, MotionJob):
                    return
                reason = self._motion_hazard(job)
                if job.interrupted:
                    # A refused or unconfirmed interrupt never frees the
                    # robot for another start. Continue guarding until idle.
                    if reason and not (job.soft_interrupt and reason in soft_reasons):
                        self._latch_motion(job, reason)
                    if (not job.stops_pending and not job.pending
                            and job.method == SKILLPILOT_MOTION_METHOD
                            and job.mcap_end_ms is not None and self.clock() >= job.mcap_end_ms):
                        job.interrupt_idle = True
                    if job.interrupt_idle and not job.stops_pending:
                        self._finish("action", job, "FAILED")
                    return
                if not reason:
                    if job.method == SKILLPILOT_MOTION_METHOD and not job.pending and job.mcap_end_ms is not None:
                        if self.clock() >= job.mcap_end_ms:
                            job.ended = True
                            self._finish("action", job, "COMPLETED")
                    elif job.method == ros_rpc.SEND_MOTION_COMMAND and not job.pending:
                        now = self.clock()
                        if job.last_poll_ms == 0:
                            job.last_poll_ms = job.started_ms or now
                        elif now - job.last_poll_ms >= 250:
                            job.last_poll_ms = now
                            mc_poll = (job.identifier, job)
                    elif job.ended and not job.pending:
                        self._finish("action", job, "COMPLETED")
                    if mc_poll is None:
                        return
                else:
                    if not (job.soft_interrupt and reason in soft_reasons):
                        self._latch_motion(job, reason)
                    job.interrupted = True
        if mc_poll is not None:
            if self._action_poll_lock.acquire(blocking=False):
                try:
                    self._poll_motion_cmd_status(mc_poll[0], mc_poll[1])
                except BridgeError:
                    pass
                finally:
                    self._action_poll_lock.release()
            return
        if expired:
            # A new lease must not be installed between expiry and capturing
            # the old session's jobs. The physical stops run without _lock.
            try:
                self._abort("LEASE_EXPIRED", lease_expiry=True)
            finally:
                with self._lock:
                    self._expiry_pending = False
                    self._lock.notify_all()
        else:
            self._stop("action", job.identifier, reason, expected=job)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._lock.notify_all()
        try:
            self._abort("SHUTDOWN")
        finally:
            try:
                if self._head_screen is not None:
                    self._head_screen.close()
            finally:
                if self._ros_client is not None:
                    self._ros_client.close()

    def _head_screen_status(self):
        if self._head_screen is None:
            return dict(connected=False, mqtt_host=hfa_face.DEFAULT_MQTT_HOST,
                        mqtt_port=hfa_face.DEFAULT_MQTT_PORT,
                        asset_dirs=list(hfa_face.DEFAULT_ASSET_DIRS),
                        available_assets=[], current=None)
        return self._head_screen.status()

    def _head_screen_play(self, data):
        cmd = text(data.get("cmd_id"))
        asset_id = text(data.get("asset_id"))
        repeat = data.get("repeat", -1)
        priority = data.get("priority", 100)
        require(type(repeat) is int and repeat in (-1, 1) and type(priority) is int and 1 <= priority <= 1000)
        if self._head_screen is None:
            raise BridgeError(503, "HEAD_SCREEN_UNAVAILABLE")
        try:
            played = self._head_screen.play(asset_id, repeat=repeat, priority=priority)
        except hfa_face.AssetNotFoundError:
            raise BridgeError(409, "ASSET_NOT_FOUND") from None
        except hfa_face.HeadScreenUnavailableError:
            raise BridgeError(503, "HEAD_SCREEN_UNAVAILABLE") from None
        return dict(ok=True, accepted=True, cmd_id=cmd, **played)

    def _velocity_clock_ms(self):
        # Native ROS acquisition times have already been translated to the bridge
        # clock. Normalized adapters supply epoch milliseconds on the source frame.
        if isinstance(self.rpc, HttpRpc) and "Telemetry" not in self.rpc.routes:
            return self.clock()
        return time.time_ns() // 1_000_000

    def _pnc_pending_locked(self):
        job = self._active.get("pnc")
        return bool(self._pnc_checks or (job and job.pending))

    def health(self):
        with self._lock:
            def active(channel):
                job = self._active.get(channel)
                return job.identifier if job else None

            return dict(ok=True, version=VERSION, allow_motion=self.allow_motion,
                        inventory_instance=self.inventory_instance,
                        skill_status_connected=self.ros.skill_connected(),
                        program_resources={
                            kind: sorted(name for name, value in self.resources.get(kind, {}).items()
                                         if value and isinstance(name, str))
                            for kind in ("action", "dance")
                        },
                        estop_latched=self._estop, estop_revision=self._estop_revision,
                        lease_expired=self._expired_session is not None,
                        active_session_id=self._session, ros_available=self.sensor.ros_available,
                        sensor_source=self.sensor.source, active_pnc_task_id=active("pnc"),
                        pnc_pending=self._pnc_pending_locked(),
                        velocity_clock_ms=self._velocity_clock_ms(),
                        active_action_cmd_id=active("action"), active_tts_trace_id=active("tts"))

    def _telemetry_rpcs(self, *, force_fresh: bool = False):
        # Keep the telemetry lock independent of leases/stops and start
        # the cooldown *after* the slowest read, even
        # on failure. Validate wire timestamps once, at acquisition.
        with self._telemetry_lock:
            if not force_fresh and self._telemetry_cache is not None and self.clock() < self._next_telemetry_poll:
                return self._telemetry_cache
            names = TELEMETRY_RPCS
            fields, blockers = {}, []
            started_ms = self.clock()
            with ThreadPoolExecutor(max_workers=len(names)) as pool:
                reads = {name: pool.submit(self._call, name, {}) for name in names}
            for name, future in reads.items():
                try:
                    reply = future.result()
                    detail = rpc_telemetry(name, reply)
                    if name == "GetAlertList":
                        stamp_ns = detail.pop("alert_stamp_ns")
                        if detail["alerts"] == []:
                            self.ros.confirm_no_alerts(started_ms, stamp_ns)
                    blockers.extend(detail.pop("blockers", []))
                    fields.update(detail)
                except TimeoutError:
                    blockers.append(TELEMETRY_RPCS[name] + "_STALE")
                except (BridgeError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
                    blockers.append(TELEMETRY_RPCS[name] + "_UNAVAILABLE")
            self._telemetry_cache = dict(fields, blockers=blockers)
            self._next_telemetry_poll = self.clock() + TELEMETRY_RPC_POLL_MS
            return self._telemetry_cache

    @staticmethod
    def _merge_ros(fields, sample):
        # A cache hit never acknowledges events. Missing ROS events leave the
        # HTTP baseline intact, including failures and nonempty alert lists.
        fields = deepcopy(fields)
        local = sample.pop("alerts", [])
        blockers = fields.get("blockers", [])
        if not isinstance(blockers, list) or not all(isinstance(b, str) for b in blockers):
            blockers = ["INVALID_TELEMETRY"]
        blockers = list(dict.fromkeys(blockers + sample.pop("blockers")))
        if local:
            remote = fields.get("alerts")
            remote = remote if isinstance(remote, list) else []
            # The same HDS code may already be in the HTTP list. Preserve
            # its original cardinality and add only distinct local events.
            fields["alerts"] = remote + [deepcopy(item) for item in local if item not in remote]
        elif "ALERTS_UNAVAILABLE" in blockers and not fields.get("alerts"):
            fields.pop("alerts", None)
        return dict(fields, **sample, blockers=blockers)

    def _live_fields(self, *, force_fresh: bool = False):
        fields = self._telemetry_rpcs(force_fresh=force_fresh)
        merged = self._merge_ros(fields, self.ros.snapshot())
        if isinstance(merged.get("pose"), dict):
            verified = self._lobby_map and str(fields.get("map_id")) == self._lobby_map
            merged["pose"] = dict(merged["pose"], floor="1F" if verified else None)
        return merged

    def _normalized_fields(self, *, force_fresh: bool = False):
        # An injected adapter can supply its own live snapshots. Only actual
        # HTTP routes consume a poll budget.
        http = isinstance(self.rpc, HttpRpc)
        with self._telemetry_lock:
            if (not force_fresh and http and self._normalized_cache is not None
                    and self.clock() < self._next_normalized_poll):
                return deepcopy(self._normalized_cache)
            try:
                reply = self._call("Telemetry", {})
                fields = reply.get("data", reply) if upstream_ok(reply) else {}
                if not isinstance(fields, dict) or reply.get("cached") or fields.get("cached"):
                    fields = {}
            except BridgeError:
                fields = {}
            if http:
                self._normalized_cache = deepcopy(fields)
                # Normalized frames carry their own freshness deadline. Do not
                # serve a 500 ms pose from the 5 s diagnostic RPC cache.
                self._next_normalized_poll = self.clock() + min(TELEMETRY_RPC_POLL_MS, MAX_AGE_MS // 2)
            return fields

    def telemetry(self, *, _include_soft_estop: bool = True, force_fresh: bool = False):
        live = isinstance(self.rpc, HttpRpc) and "Telemetry" not in self.rpc.routes
        fields = self._live_fields(force_fresh=force_fresh) if live else self._normalized_fields(force_fresh=force_fresh)
        if not live:
            local = self.ros.alerts()
            if local.get("alerts") or local["blockers"]:
                fields = self._merge_ros(fields, local)
        blockers = fields.get("blockers", [])
        if not isinstance(blockers, list) or not all(isinstance(b, str) for b in blockers):
            blockers = ["INVALID_TELEMETRY"]
        now_ms = time.time_ns() // 1_000_000
        if not live:
            stamp = fields.get("timestamp_ms", now_ms)
            if type(stamp) is not int or not 0 <= now_ms - stamp <= MAX_AGE_MS:
                fields, blockers = {}, ["TELEMETRY_STALE"]
            elif not fields:
                blockers = ["TELEMETRY_UNAVAILABLE"]

        def boolean(key):
            value = fields.get(key)
            return value if type(value) is bool else None

        battery = fields.get("battery_pct")
        if not (isinstance(battery, list) and len(battery) == 2
                and all(b is None or type(b) is int and 0 <= b <= 100 for b in battery)):
            battery = None
        pose = fields.get("pose")
        if (not isinstance(pose, dict) or "floor" not in pose
                or not all(type(pose.get(k)) in (float, int) and -1e308 <= pose[k] <= 1e308
                           for k in ("x", "y", "yaw"))):
            pose = None
        if self._lobby_map and str(fields.get("map_id")) != self._lobby_map and pose:
            pose = dict(pose, floor=None)
        alerts = fields.get("alerts")
        hardware_estop = boolean("estop")
        with self._lock:
            estop = True if (_include_soft_estop and self._estop) else hardware_estop
        result = dict(map_id=fields.get("map_id"), pose=pose,
                      localization_ok=boolean("localization_ok") if pose is not None else None,
                      stationary=boolean("stationary"), motion_free=boolean("motion_free"),
                      battery_pct=battery, charging=boolean("charging"), estop=estop,
                      motion_action=fields.get("motion_action"), alerts=alerts if isinstance(alerts, list) else None)
        if fields and not live:
            blockers = list(dict.fromkeys([*blockers, *(key.upper() + "_UNAVAILABLE" for key, value in result.items()
                                                       if value is None and key != "motion_action")]))
        motion = self.ros.motion()
        with self._lock:
            job = self._active.get("action")
            if isinstance(job, MotionJob):
                cause = None
                if hardware_estop is not False:
                    cause = "HARDWARE_ESTOP_ACTIVE" if hardware_estop else "ESTOP_UNCONFIRMED"
                elif result["charging"] is not False:
                    cause = "CHARGING_OR_UNKNOWN"
                elif result["motion_action"] != "MotionControlAction_MOTION":
                    cause = "MOTION_MODE_CHANGED" if result["motion_action"] else "MOTION_MODE_UNAVAILABLE"
                elif result["motion_free"] is None:
                    cause = "MOTION_STATE_UNKNOWN"
                elif result["alerts"] != [] or blockers:
                    cause = "TELEMETRY_BLOCKED"
                elif not self._located_on_lobby(result):
                    cause = "FLOOR_UNCONFIRMED"
                elif result["estop"] is not False:
                    cause = "ESTOP_LATCHED"
                if cause:
                    job.invalidate(cause)
                    self._lock.notify_all()
        if isinstance(job, MotionJob) and job.invalid:
            self.expire()
        if motion is not None:
            result.update(motion_running=motion["motion_running"], motion_paused=motion["motion_paused"],
                          is_dancing=motion["is_dancing"], dance_progress=motion["dance_progress"])
            if motion["dance_name"] in self.resources.get("dance", {}).values():
                result["dance_name"] = motion["dance_name"]
            if motion["motion_running"] or motion["is_dancing"] or motion["motion_paused"]:
                result["motion_free"] = False
        elif live and self.allow_motion:
            result["motion_free"] = None
            if not any(b.startswith("MOTION_INFO_") for b in blockers):
                blockers = [*blockers, "MOTION_INFO_UNAVAILABLE"]
        # expire() above can latch the guard while the caller is reading this
        # very sample. Report the latch on that response, not a poll later.
        with self._lock:
            active = self._active.get("action")
            pending_stop = isinstance(active, MotionJob) and active.interrupted
            result.update(hardware_estop=hardware_estop, estop_latched=self._estop,
                          motion_lock_reason=self._motion_lock_reason, motion_stop_unconfirmed=pending_stop)
            if _include_soft_estop and self._estop:
                result["estop"] = True
            # Only the dashboard's opaque command IDs are suitable for export.
            # No paths, names, skill session IDs or raw replies cross this boundary.
            if isinstance(active, MotionJob):
                receipt = (active.identifier, "STOP_UNCONFIRMED" if pending_stop else
                           "PENDING" if active.pending else "STARTED")
            else:
                receipt = self._last_action
            if receipt and isinstance(receipt[0], str) and re.fullmatch(r"[0-9a-f]{12,16}", receipt[0]):
                result["action_receipt"] = dict(cmd_id=receipt[0], status=receipt[1])
        velocity_stamp = fields.get("velocity_sample_ms" if live else "timestamp_ms")
        return dict(ok=any(fields.get(k) is not None and v is not None for k, v in result.items()),
                    timestamp_ms=now_ms, velocity_sample_ms=velocity_stamp if type(velocity_stamp) is int else None,
                    **result, blockers=blockers)

    def _lease(self, data):
        session = text(data.get("session_id"))
        ttl = data.get("ttl_ms")
        reset = data.get("reset_expired", False)
        require(type(ttl) is int and 1000 <= ttl <= 5000 and type(reset) is bool)
        with self._lock:
            expired = self._expired_session
            if self._expiry_pending:
                raise BridgeError(409, "RESET_UNSAFE")
        if expired is not None:
            if not reset or expired == session:
                raise BridgeError(409, "LEASE_EXPIRED")
            snapshot = self.telemetry()
            if (not snapshot["ok"] or not snapshot["stationary"] or not snapshot["motion_free"]
                    or snapshot["estop"] is not False or snapshot["charging"] is not False
                    or snapshot["alerts"] != [] or snapshot["blockers"]):
                raise BridgeError(409, "RESET_UNSAFE")
        with self._lock:
            now = self.clock()
            if self._closed:
                raise BridgeError(409, "BRIDGE_CLOSED")
            if self._estop:
                raise BridgeError(409, "ESTOP_LATCHED")
            if self._expiry_pending or expired != self._expired_session or self._deadline is not None and now >= self._deadline:
                raise BridgeError(409, "LEASE_EXPIRED")
            if self._session not in (None, session):
                raise BridgeError(409, "LEASE_BUSY")
            if expired is not None and (self._active or self._estop):
                raise BridgeError(409, "RESET_UNSAFE")
            self._expired_session = None
            self._session, self._deadline = session, now + ttl
            self._lock.notify_all()
            return dict(ok=True, session_id=session, ttl_ms=ttl, expires_in_ms=ttl,
                        dispatch_permits={key: self._dispatch_permit(key) for key in self._stop_epochs},
                        lease_expired=False, estop_latched=self._estop)

    def _clear_estop(self, data):
        if not self.allow_motion:
            raise BridgeError(403, "MOTION_NOT_AUTHORIZED")
        cmd = text(data.get("cmd_id"))
        text(data.get("reason", "operator_unlock"))
        with self._lock:
            revision = self._estop_revision
            if self._closed:
                raise BridgeError(409, "BRIDGE_CLOSED")
            if self._estop_pending or self._expiry_pending or data.get("estop_revision", revision) != revision:
                raise BridgeError(409, "ESTOP_CHANGED")
            active_action = self._active.get("action")
            check_mc_idle = (
                isinstance(active_action, MotionJob)
                and active_action.interrupted
                and not active_action.stops_pending
                and not active_action.pending
                and active_action.method == ros_rpc.SEND_MOTION_COMMAND
            )
        mc_idle_confirmed = False
        if check_mc_idle:
            try:
                mc_resp = self._ros_rpc().call(ros_rpc.GET_MOTION_STATUS, b"", timeout_sec=.25)
                if isinstance(mc_resp, dict) and mc_resp.get("ok") is True:
                    mc_info = ros_rpc.decode_motion_status_response(mc_resp.get("data", b""))
                    mc_idle_confirmed = mc_info["status"] in (ros_rpc.MC_STATUS_IDLE, ros_rpc.MC_STATUS_STOP)
            except Exception:
                logging.exception("clear_estop_motion_status_check_failed")
                mc_idle_confirmed = False
        snapshot = self.telemetry(_include_soft_estop=False, force_fresh=True)
        if snapshot.get("estop") is True:
            raise BridgeError(409, "HARDWARE_ESTOP_ACTIVE")
        if snapshot.get("estop") is not False:
            raise BridgeError(409, "TELEMETRY_UNAVAILABLE")
        motion_snapshot_idle = (
            snapshot.get("stationary") is True and snapshot.get("motion_free") is True
            and snapshot.get("motion_action") == "MotionControlAction_MOTION"
            and not snapshot.get("blockers") and snapshot.get("alerts") == []
            and all(snapshot.get(key) is False for key in ("is_dancing", "motion_running", "motion_paused"))
        )
        with self._lock:
            if self._closed:
                raise BridgeError(409, "BRIDGE_CLOSED")
            if self._estop_pending or self._expiry_pending or revision != self._estop_revision:
                raise BridgeError(409, "ESTOP_CHANGED")
            self._retire_interrupted_action_locked()
            remaining = self._active.get("action")
            if (isinstance(remaining, MotionJob) and remaining.interrupted
                    and not remaining.stops_pending and not remaining.pending
                    and remaining.name is None and motion_snapshot_idle
                    and (remaining.method != ros_rpc.SEND_MOTION_COMMAND or mc_idle_confirmed)):
                remaining.interrupt_idle = True
                self._retire_interrupted_action_locked()
            if self._active:
                raise BridgeError(409, "CHANNEL_BUSY")
            if self._motion_lock_reason and not motion_snapshot_idle:
                raise BridgeError(409, "STOP_UNCONFIRMED")
            self._estop = False
            self._estop_revision += 1
            self._motion_lock_reason = None
            self._expired_session = None
            self._session = None
            self._deadline = None
            self._lock.notify_all()
        return dict(ok=True, cmd_id=cmd, estop_latched=False, lease_expired=False)

    def _dispatch_permit(self, channel):
        # An idle timeout may be recovered only by the last lease holder.
        # This comparison never authorizes a write without a live deadline.
        session = self._session or self._expired_session
        return [self.inventory_instance, session, self._stop_epochs[channel], self._estop_revision]

    def _gate(self, channel=None, permit=None, *, request=None):
        """Capture/check dispatch authority under _lock, including the final job reservation."""
        if not self.allow_motion:
            raise BridgeError(403, "MOTION_NOT_AUTHORIZED")
        if self._estop or self._closed:
            raise BridgeError(409, "ESTOP_LATCHED")
        current = (self._session, self._stop_epochs[channel], self._estop_revision) if channel else None
        if permit is not None and permit != current:
            raise BridgeError(409, "INTERRUPTED")
        # Check the original grant *before* returning a retryable lease error.
        # In particular, clearing an emergency stop also clears the lease.
        if (request is not None and "_dispatch_permit" in request
                and request["_dispatch_permit"] != self._dispatch_permit(channel)):
            raise BridgeError(409, "INTERRUPTED")
        if self._expired_session is not None or self._deadline is not None and self.clock() >= self._deadline:
            raise BridgeError(409, "LEASE_EXPIRED")
        if self._deadline is None:
            raise BridgeError(409, "LEASE_REQUIRED")
        return current

    def _finish(self, channel, job, status=None):
        with self._lock:
            if self._active.get(channel) is job and not job.pending:
                del self._active[channel]
                if channel == "action":
                    self._last_action = (job.identifier, status)

    def _remember_media_stop_locked(self, channel, identifier):
        # A timed-out HTTP start may still be waiting in the server or reading
        # telemetry. Keep its wire ID long past the request/lease timeout.
        now = self.clock()
        self._cancelled_media = {key: stamp for key, stamp in self._cancelled_media.items()
                                 if stamp >= now - 60_000}
        self._cancelled_media[channel, identifier] = now

    def _stop(self, channel, identifier, reason, *, expected=None):
        method, key = STOP_METHODS[channel]
        with self._lock:
            job = self._active.get(channel)
            if expected is not None and job is not expected:
                return False, None, "TASK_NOT_ACTIVE"
            if job and job.identifier == identifier:
                job.interrupted = True
                if channel == "pnc":
                    # Invalidate any poll already in progress. Never wait for its
                    # network read before acknowledging the independent stop RPC.
                    self._pnc_generation += 1
                if isinstance(job, MotionJob):
                    if job.skill:
                        # A package stop is scoped to the session returned by Start.
                        # A late Start response is reconciled by _play_work itself.
                        if not job.skill.sid or job.skill.stop_sent:
                            self._latch_motion(job, "STOP_UNCONFIRMED")
                            return False, None, "STOP_UNCONFIRMED"
                        job.skill.stop_sent = True
                        job.skill.idle = False
                    if job.method == "SelectDanceType":
                        if job.interrupt_ms is not None:
                            return False, None, "STOP_UNCONFIRMED"
                        job.interrupt_ms = self.clock()
                if channel == "action":
                    job.stops_pending += 1
            elif channel == "action":
                # StopMotion is global. Never stop a different or later job.
                return False, None, "TASK_NOT_ACTIVE"
            else:
                job = None
        payload = {key: identifier}
        native = isinstance(job, MotionJob)
        is_mc = native and job.method == ros_rpc.SEND_MOTION_COMMAND
        is_http_mcap = native and job.method == SKILLPILOT_MOTION_METHOD
        if native and job.skill:
            return self._stop_work(job)
        if is_http_mcap:
            method = SKILLPILOT_MOTION_METHOD
            payload = {
                "motion_id": job.motion_cmd_id,
                "duration_ms": 0,
                "cmd_end": True,
                "cmd_pause": True,
                "cmd_reset": True,
                "cmd_repeat": False,
            }
        elif native and not is_mc:
            method, payload = MOTION_STOPS[job.method], {}
        elif channel == "action" and not is_mc:
            if (isinstance(job, EmoticonJob) and isinstance(self.rpc, HttpRpc)
                    and method not in self.rpc.routes):
                with self._lock:
                    job.stops_pending -= 1
                    if not job.stops_pending:
                        self._finish(channel, job, "FAILED")
                return False, None, "ACTION_STOP_UNAVAILABLE"
            payload["reason"] = reason
        reply = None
        call_error = None
        try:
            if is_mc:
                reply = self._stop_motion_cmd(job.motion_cmd_id)
            else:
                reply = self._call(method, payload)
        except BridgeError as exc:
            if native:
                logging.exception("motion_stop_rpc_failed")
                with self._lock:
                    job.stops_pending -= 1
                    if job.method == "PlayMotion" and job.interrupt_ms is None:
                        job.interrupt_ms = self.clock()
                    self._latch_motion(job, "STOP_FAILED")
                return False, None, "STOP_FAILED"
            call_error = exc.error
        if reply is None:
            stopped = False
        elif channel == "tts":
            matches = matches_id(reply, key, identifier) or (
                job is not None and job.returned_trace is not None and reply.get(key) == job.returned_trace)
            stopped = matches and tts_acknowledged(reply, stop=True, allow_unknown_state=True)
        elif channel == "pnc":
            stopped = (
                acknowledged(reply, stop=True, allow_unknown_state=True)
                and matches_id(reply, key, identifier)
                and not reply.get("cached")
                and reply.get("error_message", "") == ""
            )
        else:
            stopped = acknowledged(reply, stop=True, allow_unknown_state=is_http_mcap) and matches_id(
                reply, key, identifier
            )
        if not stopped and channel == "tts" and job is not None:
            status_reply = None
            try:
                status_reply = self._call("GetAudioStatus", {"trace_id": job.lookup_trace()})
            except BridgeError:
                status_reply = None
            ended_by_status = False
            if isinstance(status_reply, dict):
                nested = status_reply.get("tts_status")
                detail = nested if isinstance(nested, dict) else status_reply
                raw = detail.get("tts_status", detail.get("status"))
                rows = (status_reply, detail) if detail is not status_reply else (status_reply,)
                ids = [row["trace_id"] for row in rows if "trace_id" in row]
                valid_ids = ("", identifier, job.returned_trace or identifier)
                status_ok = upstream_ok(status_reply) and all(isinstance(i, str) and i in valid_ids for i in ids)
                absent = raw == "TTSStatusType_NOTInQue"
                state = raw
                if isinstance(raw, str) and raw.startswith("TTSStatusType_"):
                    state = TTS_STATES.get(raw.removeprefix("TTSStatusType_"))
                ended_by_status = status_ok and (
                    absent or state in ("FINISHED", "COMPLETED", "STOPPED", "ABORTED", "FAILED")
                )
            if ended_by_status or self.clock() >= job.estimated_end_ms:
                self._finish("tts", job, "ABORTED")
                return True, (status_reply if status_reply is not None else reply), None
            return False, reply, call_error or "STOP_FAILED"
        if not stopped and channel == "pnc":
            state_reply = None
            try:
                state_reply = self._call("ActionGetState", {"task_id": identifier})
            except BridgeError:
                state_reply = None
            if isinstance(state_reply, dict):
                raw_state = state_reply.get("state")
                if isinstance(raw_state, str) and raw_state.startswith("PncServiceState_"):
                    norm_state = PNC_STATES.get(raw_state) or raw_state.removeprefix("PncServiceState_")
                else:
                    norm_state = raw_state
                terminal_states = (
                    "IDLE", "SUCCEEDED", "COMPLETED", "CANCELLED", "CANCELED",
                    "FAILED", "ABORTED",
                )
                if (upstream_ok(state_reply) and "task_id" in state_reply
                        and matches_id(state_reply, "task_id", identifier)
                        and not state_reply.get("cached") and not state_reply.get("error_message")
                        and norm_state in terminal_states):
                    if job:
                        self._finish("pnc", job, norm_state)
                    if self._poll_lock.acquire(blocking=False):
                        try:
                            with self._lock:
                                active_pnc = self._active.get("pnc")
                                generation = self._pnc_generation
                            if active_pnc is None:
                                self._next_poll = self.clock() + POLL_MS
                                self._cached_generation = generation
                                self._cached = dict(ok=True, task_id=identifier, state=norm_state, cached=False,
                                                    next_poll_in_ms=POLL_MS, reply=state_reply, error=None)
                        finally:
                            self._poll_lock.release()
                    return True, state_reply, None
            return False, reply, call_error or "STOP_FAILED"
        if channel == "action" and not native:
            # Some legacy stops are global despite carrying a cmd_id. Do not
            # release the slot while another stop can still hit the next job.
            with self._lock:
                job.stops_pending -= 1
                if stopped and not job.stops_pending:
                    self._finish(channel, job, "ABORTED")
            return stopped, reply, None if stopped else call_error or "STOP_FAILED"
        if reply is None:
            return False, None, call_error or "STOP_FAILED"
        if native:
            # A zero transport code cannot override an explicit refusal.
            stopped = stopped and reply.get("is_success", True) is True
            if is_http_mcap:
                stopped = stopped and "header" in reply and reply.get("error_message", "") == ""
            else:
                stopped = (stopped and reply.get("state") == "CommonState_SUCCESS"
                           and reply.get("error_message", "") == "" and "header" in reply)
            with self._lock:
                if stopped and job.interrupt_ms is not None:
                    # An RPC ack alone cannot prove that a dance stopped.
                    # Keep the guard live and never replay this global write.
                    self._lock.wait_for(lambda: job.interrupt_idle or job.invalid, timeout=.28)
                    stopped = (job.seen_running and job.interrupt_idle and not job.invalid
                               and self.ros.motion() is not None)
                    if not stopped:
                        job.stops_pending -= 1
                        self._latch_motion(job, "STOP_UNCONFIRMED")
                        logging.error("dance_stop_unconfirmed acknowledged=True idle_frame=%s invalid=%s",
                                      job.interrupt_idle, job.invalid)
                        if job.interrupt_idle and not job.pending:
                            self._finish(channel, job, "FAILED")
                        return False, reply, "STOP_UNCONFIRMED"
                job.stops_pending -= 1
                if not stopped:
                    if job.method == "PlayMotion" and job.interrupt_ms is None:
                        job.interrupt_ms = self.clock()
                    self._latch_motion(job, "STOP_FAILED")
                    logging.error("motion_stop_unconfirmed acknowledged=False")
                elif not job.stops_pending:
                    self._finish(channel, job, "ABORTED")
        elif stopped and job:
            self._finish(channel, job, "ABORTED")
            if channel == "pnc" and self._poll_lock.acquire(blocking=False):
                try:
                    if self._cached and self._cached.get("task_id") == identifier:
                        self._cached = None
                        self._next_poll = 0
                finally:
                    self._poll_lock.release()
        return stopped, reply, None if stopped else "STOP_FAILED"

    def _abort(self, reason, *, include_pnc=True, include_tts=True, lease_expiry=False):
        # Capture IDs under the lock. No I/O under this lock, even on a stuck start.
        with self._lock:
            targets = {}
            for key in self._stop_epochs:
                if (key == "pnc" and not include_pnc) or (key == "tts" and not include_tts):
                    continue
                # Losing the session already invalidates in-flight preflights.
                # Keep idle channels recoverable, but never replay a stopped job.
                if not lease_expiry or key in self._active or (key == "pnc" and self._pnc_checks):
                    self._stop_epochs[key] += 1
                if key in self._active:
                    targets[key] = self._active[key]
            native = isinstance(self._active.get("action"), MotionJob)
        result = dict(pnc=False, tts=False, action=False, error=None)
        if not targets:
            return result

        def stop_channel(key, job):
            try:
                outcome = self._stop(key, job.identifier, reason, expected=job)
            except Exception:
                logging.exception("bridge_stop_failed channel=%s", key)
                outcome = False, None, "STOP_FAILED"
            with self._lock:
                outcomes[key] = outcome

        # Brake the chassis (or the action if stationary) on the caller.
        # If starting a helper fails, still stop every remaining channel once.
        outcomes, workers = {}, []
        pending = iter(targets.items())
        inline = [next(pending)]
        for key, job in pending:
            try:
                worker = threading.Thread(target=stop_channel, args=(key, job), name=f"bridge-stop-{key}")
                worker.start()
                workers.append(worker)
            except RuntimeError:
                logging.exception("bridge_stop_worker_unavailable channel=%s", key)
                inline.append((key, job))
        for key, job in inline:
            stop_channel(key, job)
        for worker in workers:
            worker.join()
        for key in targets:
            result[key], reply, error = outcomes[key]
            if key == "action" and native:
                result["motion_reply"] = motion_receipt(reply)
            result["error"] = result["error"] or error
        return result

    def _play_ros(self, service, resource, *, status=ros_rpc.MC_STATUS_START):
        if service == ros_rpc.PLAYER_EMOTICON:
            encoded = ros_rpc.encode_emoticon_request(resource)
        elif service == ros_rpc.SEND_MOTION_COMMAND:
            encoded = ros_rpc.encode_motion_command_request(resource, status)
        else:
            encoded = ros_rpc.encode_motion_request(resource)
        try:
            stopping = service == ros_rpc.SEND_MOTION_COMMAND and status == ros_rpc.MC_STATUS_STOP
            response = self._ros_rpc(stopping=stopping).call(service, encoded, timeout_sec=.25)
        except BridgeError:
            raise
        except ImportError as exc:
            raise BridgeError(503, "ROS_UNAVAILABLE") from exc
        except Exception as exc:
            raise BridgeError(502, "RPC_ERROR") from exc
        if not isinstance(response, dict):
            raise BridgeError(502, "INVALID_WRAPPER")
        error = response.get("error")
        if error in ("SERVICE_UNAVAILABLE", "ROS_UNAVAILABLE", "RPC_BUSY", "CLIENT_CLOSED", "WRITE_DISABLED"):
            raise BridgeError(503, error)
        if (response.get("ok") is not True or error
                or any(type(response.get(key)) is not int or response[key] != 0
                       for key in ("wrapper_code", "header_code"))):
            raise BridgeError(502, error if error in ("RPC_TIMEOUT", "INVALID_PROTOBUF", "WRAPPER_ERROR",
                                                     "HEADER_ERROR", "INVALID_SERIALIZATION") else "RPC_ERROR")
        # No protobuf bytes or arbitrary strings cross the HTTP boundary.
        return {"header": {"code": 0}, "status": "STARTED"}

    def _stop_motion_cmd(self, motion_id):
        if not isinstance(motion_id, str) or not motion_id:
            raise BridgeError(409, "RESOURCE_UNMAPPED")
        self._play_ros(ros_rpc.SEND_MOTION_COMMAND, motion_id, status=ros_rpc.MC_STATUS_STOP)
        return {"header": {"code": 0}, "state": "CommonState_SUCCESS", "error_message": ""}

    def _submit(self, channel, identifier, method, payload, *, control=False, permit=None,
                clearance_radius_m=DEFAULT_MOTION_CLEARANCE_M, soft_interrupt=False):
        # Reserve before sending. If a stop overtakes the start, repeat the stop
        # after its reply to cover delivery in either order.
        player = method in ros_rpc.WRITE_SERVICES
        native = channel == "action" and method in MOTION_STOPS
        legacy_motion = channel == "action" and method in ("Action", "Dance", "CheckinGesture")
        stale_pnc = None
        with self._lock:
            permit = self._gate(channel, permit)
            if isinstance(self.rpc, HttpRpc):
                required = [method, STOP_METHODS[channel][0]]
                if native:
                    required = [method, MOTION_STOPS[method], "ActionStatus" if "ActionStatus" in self.rpc.routes
                                else "GetAction"]
                elif method == ros_rpc.PLAYER_EMOTICON:
                    required = []
                elif channel == "action":
                    required.append("ActionStatus")
                elif channel == "tts":
                    required.append("GetAudioStatus")
                if any(name not in self.rpc.routes and name not in ros_rpc.WRITE_SERVICES for name in required):
                    raise BridgeError(409, "RESOURCE_UNMAPPED")
            job = self._active.get(channel)
            if channel == "pnc" and not control and job is not None and job.interrupted and not job.pending:
                stale_pnc = job
        if stale_pnc is not None:
            self._stop("pnc", stale_pnc.identifier, "STALE_RECONCILE", expected=stale_pnc)
        with self._lock:
            self._gate(channel, permit)
            job = self._active.get(channel)
            current = self._active.get("action")
            if isinstance(current, MotionJob) and current.skill and channel == "tts":
                raise BridgeError(409, "CHANNEL_BUSY")
            if channel == "pnc" and identifier in self._cancelled_pnc:
                raise BridgeError(409, "INTERRUPTED")
            if (channel, identifier) in self._cancelled_media:
                raise BridgeError(409, "INTERRUPTED")
            if control:
                if not job or job.identifier != identifier or job.pending or job.interrupted:
                    raise BridgeError(409, "TASK_NOT_ACTIVE")
                job.pending = True
            else:
                if (job or (native or legacy_motion) and "pnc" in self._active
                        or channel == "pnc" and isinstance(current, (MotionJob, LegacyMotionJob))):
                    raise BridgeError(409, "CHANNEL_BUSY")
                if native:
                    started = self.clock()
                    if method == SKILLPILOT_MOTION_METHOD:
                        duration = payload["duration_ms"]
                        job = MotionJob(identifier, name=None, method=method,
                                        motion_cmd_id=payload["motion_id"], started_ms=started,
                                        last_frame_ms=started,
                                        deadline=started + max(duration + 5000, MOTION_TIMEOUT_MS),
                                        clearance_radius_m=clearance_radius_m,
                                        mcap_end_ms=started + duration + 500,
                                        soft_interrupt=bool(soft_interrupt))
                    elif method == ros_rpc.SEND_MOTION_COMMAND:
                        job = MotionJob(identifier, name=None, method=method,
                                        motion_cmd_id=payload["motion_id"], started_ms=started,
                                        last_frame_ms=started, deadline=started + MOTION_TIMEOUT_MS,
                                        clearance_radius_m=clearance_radius_m,
                                        soft_interrupt=bool(soft_interrupt),
                                        last_poll_ms=started)
                    else:
                        job = MotionJob(identifier, name=payload.get("motion_name", payload.get("dance_name")),
                                        method=method, started_ms=started,
                                        last_frame_ms=started, deadline=started + MOTION_TIMEOUT_MS,
                                        clearance_radius_m=clearance_radius_m,
                                        soft_interrupt=bool(soft_interrupt))
                    hazard = self._motion_hazard(job)
                    if hazard:
                        raise BridgeError(409, hazard)
                    if job.name:
                        info = self.ros.motion()
                        if not info or info["motion_running"] or info["is_dancing"] or info["motion_paused"]:
                            raise BridgeError(409, "MOTION_UNSAFE")
                elif legacy_motion:
                    clearance = self.sensor.report(clearance_radius_m)
                    if not clearance["clearance_ok"]:
                        raise BridgeError(409, clearance["reason"])
                    job = LegacyMotionJob(identifier)
                elif method == ros_rpc.PLAYER_EMOTICON:
                    job = EmoticonJob(identifier)
                elif channel == "tts":
                    started = self.clock()
                    est_dur = (
                        max(3000, min(20000, len(str(payload.get("text") or "")) * 220 + 2500))
                        if method == "PlayTTS"
                        else 15000
                    )
                    job = TtsJob(identifier, started_ms=started, estimated_end_ms=started + est_dur)
                else:
                    job = Job(identifier)
                self._active[channel] = job
                self._lock.notify_all()
                if channel == "pnc":
                    self._pnc_generation += 1
        try:
            if player:
                target = payload["motion_id"] if method == ros_rpc.SEND_MOTION_COMMAND else payload["resource_id"]
                reply = self._play_ros(method, target)
            else:
                reply = self._call(method, payload)
        except BridgeError as exc:
            with self._lock:
                job.pending = False
                if player and exc.status == 503:
                    # Import/discovery/guard failures happen before dispatch.
                    # In particular never issue a global stop for a missing player.
                    self._finish(channel, job, "FAILED")
                    raise
            # An unconfirmed write can have reached the robot.
            self._stop(channel, identifier, "UNCONFIRMED", expected=job)
            raise
        self.expire()
        with self._lock:
            job.pending = False
            cancelled = job.interrupted or self._estop or self._closed or self._expired_session is not None
            id_key = STOP_METHODS[channel][1]
            if method == "PlayTTS":
                matches = tts_echo_matches(reply, payload)
                accepted = matches and tts_acknowledged(reply)
                if accepted:
                    job.returned_trace = reply.get("trace_id", identifier)
                    if isinstance(self.rpc, HttpRpc) and job.returned_trace != identifier:
                        # Give asynchronous enqueue a chance without sleeping
                        # under the lock or shortening a previous poll cooldown.
                        self._next_audio_poll = max(self._next_audio_poll,
                                                    self.clock() + TTS_FIRST_STATUS_DELAY_MS)
            else:
                allow_unknown = method == SKILLPILOT_MOTION_METHOD
                matches = matches_id(reply, id_key, identifier)
                accepted = matches and acknowledged(reply, allow_unknown_state=allow_unknown) and reply.get("status") != "ABORTED"
                if native:
                    accepted = accepted and reply.get("error_message", "") == ""
            rejected = (reply.get("status") in ("FAILED", "ABORTED", "REJECTED", "ERROR", "TIMEOUT")
                        or (native and reply.get("error_message", "") != "")
                        or bool(reply) and not upstream_ok(reply, allow_unknown_state=(method == SKILLPILOT_MOTION_METHOD)))
            ambiguous = not matches or not (accepted or rejected)
            if not cancelled and not control and not accepted and not ambiguous:
                self._finish(channel, job, "FAILED")
            if not cancelled and accepted and channel == "action" and not native and reply.get("status") == "COMPLETED":
                self._finish(channel, job, "COMPLETED")
        if cancelled:
            self._stop(channel, identifier, "INTERRUPTED", expected=job)
            raise BridgeError(409, "INTERRUPTED")
        if ambiguous:
            self._stop(channel, identifier, "UNCONFIRMED", expected=job)
            raise BridgeError(502, "UPSTREAM_UNCONFIRMED")
        return dict(ok=accepted, accepted=accepted, reply=reply,
                    error=None if accepted else "UPSTREAM_REJECTED")

    def _pnc_state(self, number):
        # Failures, diagnostics and changes of task ID share the original global cooldown.
        with self._poll_lock:
            with self._lock:
                job = self._active.get("pnc")
                generation = self._pnc_generation
                if number in self._pnc_checks or (job and job.identifier == number and job.pending):
                    raise BridgeError(409, "TASK_PENDING")
            now = self.clock()
            wait = self._next_poll - now
            same_running = (
                job is not None and job.identifier == number and not job.pending and not job.interrupted
                and self._cached and generation == self._cached_generation
                and self._cached["task_id"] == number and self._cached["ok"] is True
                and self._cached["state"] == "RUNNING"
            )
            if generation != self._cached_generation:
                self._settle_reads = 0
            if same_running and 0 < wait <= POLL_MS - PNC_SETTLE_POLL_MS:
                # Local ROS snapshot only. Do not fetch extra telemetry RPCs or infer
                # success from a pause, a stall, a coordinate or the wheel speed.
                frame = self.ros.snapshot()
                stamp = frame.get("velocity_sample_ms")
                if (type(stamp) in (int, float) and self._next_poll - POLL_MS < stamp <= now
                        and now - stamp <= MAX_AGE_MS):
                    # A blocked corridor can leave the wheels still for minutes.
                    # Limit the burst until a new moving sample or another job.
                    if frame.get("stationary") is False:
                        self._settle_reads = 0
                    elif frame.get("stationary") is True and self._settle_reads < PNC_SETTLE_MAX_READS:
                        self._settle_reads += 1
                        wait = 0
            if wait > 0:
                if (self._cached and self._cached["task_id"] == number
                        and generation == self._cached_generation):
                    result = dict(self._cached, cached=True, next_poll_in_ms=wait)
                    if same_running:
                        result["next_check_in_ms"] = min(wait, PNC_SETTLE_POLL_MS)
                    return result
                return dict(ok=False, task_id=number, cached=True, next_poll_in_ms=wait,
                            reply=None, state=None, error="POLL_RATE_LIMITED")
            with self._lock:
                if generation != self._pnc_generation or (job is not None and job.interrupted):
                    return dict(ok=False, task_id=number, cached=False, state=None, error="TASK_CHANGED")
            try:
                reply = self._call("ActionGetState", {"task_id": number})
                state = reply.get("state")
                if isinstance(state, str) and state.startswith("PncServiceState_"):
                    state = PNC_STATES.get(state)
                ok = (upstream_ok(reply) and not reply.get("cached") and not reply.get("error_message")
                      and isinstance(state, str) and "task_id" in reply and matches_id(reply, "task_id", number))
                error = None if ok else "UPSTREAM_ERROR"
            except BridgeError as exc:
                reply = state = None
                ok, error = False, exc.error
            with self._lock:
                if generation != self._pnc_generation:
                    return dict(ok=False, task_id=number, cached=False, state=None, error="TASK_CHANGED")
            self._next_poll = self.clock() + POLL_MS
            self._cached_generation = generation
            self._cached = dict(ok=ok, task_id=number, state=state, cached=False,
                                next_poll_in_ms=POLL_MS, reply=reply, error=error)
            if ok and job and job.identifier == number and state == "RUNNING" and not job.interrupted:
                self._cached["next_check_in_ms"] = PNC_SETTLE_POLL_MS
            if (ok and job and job.identifier == number
                    and state in ("COMPLETED", "SUCCEEDED", "CANCELED", "CANCELLED", "FAILED", "ABORTED")):
                self._finish("pnc", job)
            return self._cached.copy()

    def _navigate(self, data):
        with self._lock:
            permit = self._gate("pnc", request=data)
        number = task_id(data)
        path = text(data.get("path"))
        method = self._goals.get(path, path)
        require(method in PNC_GOALS)
        require(type(data.get("map_id")) in (int, str) and data["map_id"] != "")
        require(isinstance(data.get("target"), dict) and data["target"])
        payload = data.get("payload")
        require(isinstance(payload, dict))
        if "task_id" in payload:
            require(task_id(payload) == number)
        if "map_id" in payload:
            require(type(payload["map_id"]) in (int, str) and payload["map_id"] == data["map_id"])
        with self._lock:
            if self._pnc_checks:
                raise BridgeError(409, "CHANNEL_BUSY")
            self._pnc_checks.add(number)
        try:
            sample = self._motion_snapshot()
            if str(sample["map_id"]) != str(data["map_id"]):
                raise BridgeError(409, "FLOOR_UNCONFIRMED")
            result = self._submit("pnc", number, method, dict(payload, task_id=number), permit=permit)
            return dict(result, task_id=number)
        finally:
            with self._lock:
                self._pnc_checks.discard(number)

    def _control(self, data):
        number, action = task_id(data), text(data.get("action"))
        require(action in CONTROLS)
        if action == "cancel":
            # HTTP delivery can invert the two requests, even before _submit reserves
            # a job. Never dispatch a cancelled number after a slow motion snapshot.
            with self._lock:
                cutoff = self.clock() - 60_000
                self._cancelled_pnc = {tid: at for tid, at in self._cancelled_pnc.items()
                                       if at >= cutoff or tid in self._pnc_checks}
                self._cancelled_pnc[number] = self.clock()
            ok, reply, error = self._stop("pnc", number, "CANCEL")
            with self._lock:
                result = dict(ok=ok, accepted=ok, reply=reply, error=error,
                              velocity_clock_ms=self._velocity_clock_ms(), pnc_pending=self._pnc_pending_locked())
        else:
            with self._lock:
                permit = self._gate("pnc", request=data)
            if action == "resume":
                self._motion_snapshot()
            result = self._submit("pnc", number, CONTROLS[action], {"task_id": number}, control=True, permit=permit)
        return dict(result, task_id=number, action=action)

    def _tts(self, data):
        with self._lock:
            permit = self._gate("tts", request=data)
        trace = text(data.get("trace_id"))
        require(bool(data.get("text")) != bool(data.get("file_name")))
        media = bool(data.get("file_name"))
        key = "file_name" if media else "text"
        value = text(data.get(key))
        if media:
            require(not any(c in value for c in ("/", "\\", ":", "..", "\x00")))
        allowed = ("trace_id", key, "priority_level", "domain", "is_interrupted")
        if media:
            allowed += ("lang", "speed")
        payload = {k: data[k] for k in allowed if k in data}
        if not media:
            payload.setdefault("domain", "nanhu")
            payload.setdefault("priority_level", "INTERACTION_L6")
            payload.setdefault("is_interrupted", False)
            text(payload["domain"])
            require(type(payload["is_interrupted"]) is bool)
        with self._lock:
            self._gate("tts", permit)
            if ("tts", trace) in self._cancelled_media:
                raise BridgeError(409, "INTERRUPTED")
            prev = self._active.get("tts")
            prev_action = None
            reconcile_interrupted = False
            if isinstance(prev, TtsJob) and not prev.pending:
                if payload.get("is_interrupted") is True:
                    prev_action = ("TTS_PREEMPTED", "ABORTED")
                elif self.clock() >= prev.estimated_end_ms:
                    prev_action = ("TTS_STALE_REAP", "FINISHED")
                elif prev.interrupted:
                    reconcile_interrupted = True
        if prev_action is not None:
            stop_reason, final_status = prev_action
            self._stop("tts", prev.identifier, stop_reason, expected=prev)
            self._finish("tts", prev, final_status)
        elif reconcile_interrupted:
            self._stop("tts", prev.identifier, "TTS_STALE_RECONCILE", expected=prev)
        result = self._submit("tts", trace, "PlayMediaFile" if media else "PlayTTS", payload, permit=permit)
        return dict(result, trace_id=trace)

    def _tts_status(self, trace):
        # Serialize reads only. Stops and the lease watchdog must never wait on a poll.
        with self._tts_poll_lock:
            return self._read_tts_status(trace)

    def _read_tts_status(self, trace):
        with self._lock:
            job = self._active.get("tts")
            if job and job.identifier != trace:
                raise BridgeError(409, "TASK_NOT_ACTIVE")
            if job and job.pending:
                raise BridgeError(409, "TASK_PENDING")
            if isinstance(self.rpc, HttpRpc) and self.clock() < self._next_audio_poll:
                if not job:
                    raise BridgeError(429, "POLL_RATE_LIMITED")
                if job.interrupted:
                    raise BridgeError(409, "INTERRUPTED")
                return dict(ok=True, trace_id=trace, tts_status=job.last_status,
                            cached=True, reply=None, error=None)
            lookup = job.lookup_trace() if job else trace
        # Only the read can use the bound echo. Client IDs and stop targets
        # remain the caller's original trace.
        try:
            reply = self._call("GetAudioStatus", {"trace_id": lookup})
        finally:
            self._next_audio_poll = self.clock() + (ACTIVE_TTS_POLL_MS if job else POLL_MS)
        nested = reply.get("tts_status")
        detail = nested if isinstance(nested, dict) else reply
        raw = detail.get("tts_status", detail.get("status"))
        rows = (reply, detail) if detail is not reply else (reply,)
        ids = [row["trace_id"] for row in rows if "trace_id" in row]
        valid_ids = ("", trace, job.returned_trace if job else trace)
        ok = upstream_ok(reply) and all(isinstance(i, str) and i in valid_ids for i in ids)
        absent = raw == "TTSStatusType_NOTInQue"
        state = raw
        if isinstance(raw, str) and raw.startswith("TTSStatusType_"):
            state = TTS_STATES.get(raw.removeprefix("TTSStatusType_"))
        known = absent or state in ("STARTED", "QUEUED", "PLAYING", "FINISHED",
                                     "STOPPED", "COMPLETED", "ABORTED", "FAILED")
        has_error = any(row.get("error_message", "") != "" for row in rows)
        if not ok or not (known or has_error):
            raise BridgeError(502, "UPSTREAM_ERROR")
        if has_error:
            state, absent = "FAILED", False
        with self._lock:
            if job and self._active.get("tts") is not job:
                raise BridgeError(409, "INTERRUPTED")
            if absent:
                if not job:
                    raise BridgeError(409, "TASK_NOT_ACTIVE")
                # An accepted short utterance can skip Playing and go straight
                # to End. Absence alone cannot distinguish that from delayed
                # enqueueing. Keep the channel reserved and never replay.
                job.missing_polls += 1
                if job.playing or self.clock() >= job.estimated_end_ms:
                    state = "FINISHED"
                elif job.missing_polls >= TTS_MISSING_LIMIT:
                    self._finish("tts", job, "FAILED")
                    if job.interrupted:
                        raise BridgeError(409, "INTERRUPTED")
                    raise BridgeError(502, "TTS_END_UNCONFIRMED")
                else:
                    state = "STARTED"
            if job:
                if not absent:
                    job.missing_polls = 0
                    if state in ("QUEUED", "PLAYING"):
                        job.status_trace = lookup
                job.playing |= state == "PLAYING"
                job.last_status = state
                if state in ("COMPLETED", "STOPPED", "FINISHED", "FAILED", "ABORTED"):
                    self._finish("tts", job, state)
                if job.interrupted:
                    raise BridgeError(409, "INTERRUPTED")
        # Never return free-form speech, diagnostics or unrelated trace IDs.
        if not known:
            raw = None
        safe_reply = {"tts_status": {"tts_status": raw}} if detail is not reply else {"tts_status": raw}
        return dict(ok=True, trace_id=trace, tts_status=state, reply=safe_reply, error=None)

    @staticmethod
    def _located_on_lobby(sample):
        return (sample.get("localization_ok") is True and isinstance(sample.get("pose"), dict)
                and sample["pose"].get("floor") == "1F")

    def _motion_snapshot(self):
        # Only a fresh reading may authorize a write, including a legacy RPC.
        # Cancels, pauses and emergency stops must remain usable without it.
        sample = self.telemetry(force_fresh=True)
        if not self._located_on_lobby(sample):
            raise BridgeError(409, "FLOOR_UNCONFIRMED")
        if (sample.get("ok") is not True or sample.get("estop") is not False
                or sample.get("charging") is not False or sample.get("alerts") != [] or sample.get("blockers")):
            raise BridgeError(409, "MOTION_UNSAFE")
        return sample

    @staticmethod
    def _map_files(mid):
        """Only fixed, regular files in a direct numeric MapManager directory."""
        folder = MAP_ROOT / mid
        if (not folder.is_dir() or folder.is_symlink()
                or folder.resolve().parent != MAP_ROOT.resolve()):
            return {}
        files = {}
        for name, limit in (("occupancy_map.png", MAP_IMAGE_LIMIT), ("occupancy_map.yaml", MAX_BODY),
                            ("topology_info.json", MAP_TOPOLOGY_LIMIT)):
            path = folder / name
            if path.is_symlink() or not path.is_file() or path.resolve().parent != folder.resolve():
                continue
            stat = path.stat()
            if not 0 < stat.st_size <= limit:
                raise BridgeError(409, "MAP_FILE_INVALID")
            files[name] = (stat.st_ino, stat.st_mtime_ns, stat.st_size)
        return files

    def _read_maps(self, selected=None):
        """Read-only map selector and a bounded snapshot for an off-board V2 process."""
        numeric = re.compile(r"[1-9][0-9]{0,19}")
        require(selected is None or numeric.fullmatch(selected))
        if not self._map_read_lock.acquire(timeout=2):
            raise BridgeError(409, "MAP_READ_BUSY")
        try:
            reply = self.rpc.call("GetResourceMaps", {})
            if not upstream_ok(reply) or not isinstance(reply.get("maps"), list):
                raise BridgeError(502, "MAP_LIST_UNCONFIRMED")
            resources = {}
            for item in reply["maps"]:
                mid = str(item.get("map_id") or "") if isinstance(item, dict) else ""
                if not numeric.fullmatch(mid):
                    continue
                if mid in resources:
                    raise BridgeError(409, "MAP_ID_AMBIGUOUS")
                resources[mid] = item
            ids = set(resources)
            if MAP_ROOT.is_dir():
                ids.update(d.name for d in MAP_ROOT.iterdir()
                           if numeric.fullmatch(d.name) and d.is_dir() and not d.is_symlink())
            rows = []
            for mid in sorted(ids):
                if selected and mid != selected:
                    continue
                item = resources.get(mid, {})
                try:
                    files = self._map_files(mid)
                except (OSError, BridgeError):
                    if selected:
                        raise
                    logging.exception("map assets unavailable map_id=%s", mid)
                    files = {}
                available = "occupancy_map.png" in files and "occupancy_map.yaml" in files
                topology = item.get("topology_info") or ""
                if not isinstance(topology, str):
                    raise BridgeError(502, "MAP_TOPOLOGY_INVALID")
                name = str(item.get("map_name") or mid)[:128]
                stamp = hashlib.sha256(encode([mid, name, item.get("map_uuid"), item.get("map_version"),
                                                topology, files])).hexdigest()
                row = dict(map_id=mid, map_name=name, available=available, source_revision=stamp)
                if not selected:
                    rows.append(row)
                    continue
                if not available:
                    break

                def read(name):
                    with (MAP_ROOT / mid / name).open("rb") as stream:
                        content = stream.read(files[name][2] + 1)
                    if len(content) != files[name][2]:
                        raise BridgeError(409, "MAP_CHANGED")
                    return content

                png = read("occupancy_map.png")
                if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                    raise BridgeError(409, "MAP_FILE_INVALID")
                meta = read("occupancy_map.yaml").decode("utf-8")
                if "topology_info.json" in files:
                    topology = read("topology_info.json").decode("utf-8")
                if self._map_files(mid) != files:
                    raise BridgeError(409, "MAP_CHANGED")
                return dict(ok=True, **row, png_base64=base64.b64encode(png).decode("ascii"),
                            yaml_text=meta, topology_info=topology)
            if selected:
                raise BridgeError(404, "MAP_NOT_FOUND")
            return dict(ok=True, maps=rows)
        except BridgeError:
            raise
        except Exception as exc:
            logging.exception("robot map read failed")
            raise BridgeError(502, "MAP_READ_FAILED") from exc
        finally:
            self._map_read_lock.release()

    def _inventory(self):
        if not self._inventory_lock.acquire(blocking=False):
            raise BridgeError(409, "INVENTORY_BUSY")
        try:
            catalog = resource_inventory.collect(self._call, self.resources)
            for item in catalog["items"]:
                if item["eligible"] and not self._supports_named(item["kind"]):
                    item["eligible"] = False
                if "package" in item:
                    package = item["package"]
                    package.update(feedback=self.ros.skill_connected(), player=self._has_player())
                    item["eligible"] = bool(package["check"] == "verified" and package["feedback"]
                                            and package["player"] and item["interruptible"]
                                            and item["seconds"] and item["seconds"] <= 65)
            return dict(ok=True, instance=self.inventory_instance, **catalog)
        except (BridgeError, ValueError, TypeError, KeyError, AttributeError, OverflowError, OSError) as exc:
            logging.exception("robot inventory unavailable")
            raise BridgeError(502, "INVENTORY_UNAVAILABLE") from exc
        finally:
            self._inventory_lock.release()

    def _has_player(self):
        return (self.allow_motion and isinstance(self.rpc, HttpRpc) and linkcraft.METHOD in self.rpc.routes)

    def _play_work(self, data, logical, cmd, *, permit=None):
        if (not linkcraft.WORK_KEY.fullmatch(logical)
                or data.get("resource_id") != self.inventory_instance + ":" + logical
                or data.get("clearance_tier") != "standard" or data.get("require_clearance_2m") is not True
                or set(data) - {"cmd_id", "kind", "dance_id", "resource_id", "require_clearance_2m", "clearance_tier"}):
            raise BridgeError(409, "RESOURCE_UNMAPPED")
        with self._lock:
            permit = self._gate("action", permit)
            lease = self._session
            if not self._has_player() or not self.ros.skill_connected():
                raise BridgeError(409, "SKILL_STATUS_UNAVAILABLE")
        try:
            path = resource_inventory.resolve_work(self._call, logical)
        except (ValueError, TypeError, KeyError, OverflowError, AttributeError) as exc:
            logging.exception("LinkCraft package recheck failed")
            raise BridgeError(409, "RESOURCE_CHANGED") from exc
        sample = self._motion_snapshot()
        if (sample.get("motion_free") is not True or sample.get("stationary") is not True
                or sample.get("motion_action") != "MotionControlAction_MOTION"):
            raise BridgeError(409, "MOTION_UNSAFE")
        with self._lock:
            self._gate("action", permit)
            if ("action", cmd) in self._cancelled_media:
                raise BridgeError(409, "INTERRUPTED")
            if self._last_action and self._last_action[0] == cmd:
                raise BridgeError(409, "DUPLICATE_COMMAND")
            if self._active or self._pnc_checks:
                raise BridgeError(409, "CHANNEL_BUSY")
            now = self.clock()
            job = MotionJob(cmd, name=logical, method=linkcraft.METHOD, started_ms=now, last_frame_ms=now,
                            deadline=now + MOTION_TIMEOUT_MS, skill=linkcraft.Session())
            hazard = self._motion_hazard(job)
            if hazard:
                raise BridgeError(409, hazard)
            info = self.ros.motion()
            if not info or info["motion_running"] or info["is_dancing"] or info["motion_paused"]:
                raise BridgeError(409, "MOTION_UNSAFE")
            self._active["action"] = job
            self._lock.notify_all()
        # One Start, no retry. A response without a usable session cannot be
        # repaired by stopping an unrelated global motion or guessing an ID.
        try:
            reply = self._call(linkcraft.METHOD, dict(source="custom", command="Start", path=path, session_id=""))
        except BridgeError:
            with self._lock:
                job.pending = False
                job.interrupted = True
                self._latch_motion(job, "SKILL_START_UNCONFIRMED")
            raise
        with self._lock:
            job.pending = False
            sid = reply.get("session_id")
            rejected = (
                "header" in reply
                and (not acknowledged(reply)
                     or reply.get("is_success", True) is not True
                     or bool(reply.get("error_message")))
            )
            if rejected and not sid:
                self._finish("action", job, "FAILED")
                raise BridgeError(502, "UPSTREAM_REJECTED")
            try:
                job.skill.bind(sid)
            except ValueError as exc:
                job.interrupted = True
                self._latch_motion(job, "SKILL_START_UNCONFIRMED")
                raise BridgeError(502, "SKILL_START_UNCONFIRMED") from exc
            cancelled = (job.interrupted or self._closed or self._estop or self._session != lease
                         or self._deadline is None or self.clock() >= self._deadline
                         or "header" not in reply or not acknowledged(reply) or reply.get("error_message")
                         or reply.get("is_success", True) is not True
                         or self._motion_hazard(job))
            if not cancelled:
                return dict(ok=True, accepted=True, cmd_id=cmd, status="STARTED", error=None)
        self._stop("action", cmd, "SKILL_START_UNCONFIRMED", expected=job)
        raise BridgeError(409, "SKILL_START_UNCONFIRMED")

    def _stop_work(self, job):
        session = job.skill
        try:
            reply = self._call(linkcraft.METHOD, dict(source="custom", command="Stop", path="", session_id=session.sid))
        except BridgeError:
            logging.exception("LinkCraft stop request failed")
            reply = None
        matched = (reply is not None and "header" in reply and acknowledged(reply, stop=True)
                   and reply.get("is_success", True) is True
                   and not reply.get("error_message") and reply.get("session_id") == session.sid)
        with self._lock:
            job.stops_pending -= 1
            if matched:
                self._lock.wait_for(lambda: session.idle, timeout=.6)
            if (matched and session.stopped_ms is not None and session.idle
                    and self.ros.motion() is not None and self.ros.skill_connected()):
                self._finish("action", job, "ABORTED")
                return True, motion_receipt(reply), None
            self._latch_motion(job, "STOP_UNCONFIRMED")
            return False, motion_receipt(reply), "STOP_UNCONFIRMED"

    def _supports_named(self, kind):
        method = "SelectDanceType" if kind == "dance" else "PlayMotion"
        return (isinstance(self.rpc, HttpRpc) and {method, MOTION_STOPS[method]} <= self.rpc.routes.keys()
                and bool({"GetAction", "ActionStatus"} & self.rpc.routes.keys()))

    def _resolve_native(self, kind, logical, data):
        # Bind a show to this bridge lifetime and re-read the native list before
        # the usual telemetry / clearance checks. Never accept a supplied name or path.
        if (kind not in resource_inventory.NAMED or not self._supports_named(kind)
                or data.get("resource_id") != self.inventory_instance + ":" + logical
                or data.get("clearance_tier") != "standard" or data.get("require_clearance_2m") is not True):
            raise BridgeError(409, "RESOURCE_UNMAPPED")
        try:
            matches = [item["name"] for item in resource_inventory.named(self._call, kind, self.resources)
                       if item["key"] == logical and item["eligible"]]
        except (ValueError, TypeError, KeyError, OverflowError) as exc:
            logging.exception("native resource recheck failed")
            raise BridgeError(502, "INVENTORY_UNAVAILABLE") from exc
        if len(matches) != 1:
            raise BridgeError(409, "RESOURCE_CHANGED")
        return matches[0]

    def _action(self, data, expression):
        with self._lock:
            permit = self._gate("action", request=data)
        if "_dispatch_permit" in data:
            data = {key: value for key, value in data.items() if key != "_dispatch_permit"}
        cmd = text(data.get("cmd_id"))
        kind = "expression" if expression else text(data.get("kind"))
        require(kind in ACTION_METHODS and (expression or kind != "expression"))
        method, field = ACTION_METHODS[kind]
        logical = data.get(field)
        require(type(logical) in (str, int) and logical != "")
        if kind == "checkin_gesture" and logical == "step_back_privacy":
            # The driver verifies stationary telemetry. Never turn this hold
            # into a motion, even if a deployment accidentally maps it.
            raise BridgeError(409, "RESOURCE_UNMAPPED")
        synced = isinstance(logical, str) and logical.startswith("sync_")
        if synced and kind == "dance" and logical.startswith("sync_work_"):
            return self._play_work(data, logical, cmd, permit=permit)
        resource = (self._resolve_native(kind, logical, data) if synced
                    else self.resources.get(kind, {}).get(str(logical)))
        if (type(resource) not in (str, int) or not str(resource).strip()
                or type(resource) is int and not 0 < resource < 2**32
                or not expression and str(resource).strip() in ("161", "162")
                or not synced and data.get("resource_id") is not None and (
                    type(data["resource_id"]) is not type(resource) or data["resource_id"] != resource)):
            raise BridgeError(409, "RESOURCE_UNMAPPED")
        http = isinstance(self.rpc, HttpRpc)
        motion_cmd_id = None
        if isinstance(resource, str) and resource.startswith("mc:"):
            if kind not in ("action", "checkin_gesture"):
                raise BridgeError(409, "RESOURCE_UNMAPPED")
            motion_cmd_id = resource[3:].strip()
            if not motion_cmd_id or (not http and self._ros_client is None):
                raise BridgeError(409, "RESOURCE_UNMAPPED")
            method = ros_rpc.SEND_MOTION_COMMAND
        elif isinstance(resource, str) and (resource.endswith(".mcap") or resource.startswith("/")):
            if kind not in ("action", "checkin_gesture") or not valid_mcap_path(resource):
                raise BridgeError(409, "RESOURCE_UNMAPPED")
            method = SKILLPILOT_MOTION_METHOD
        elif http:
            if kind == "dance" and "SelectDanceType" in self.rpc.routes:
                method = "SelectDanceType"
            elif (kind in ("action", "checkin_gesture") and isinstance(resource, str)
                  and "PlayMotion" in self.rpc.routes):
                method = "PlayMotion"
        if type(resource) is int and kind in ROS_PLAYERS:
            # Explicit legacy routes (including null disables) take priority.
            player = ROS_PLAYERS[kind]
            if http and (method in self.rpc.disabled or player.rsplit("/", 1)[1] in self.rpc.disabled):
                raise BridgeError(409, "RESOURCE_UNMAPPED")
            if (http and method not in self.rpc.routes) or (not http and self._ros_client is not None):
                method = player
        clearance_tier = data.get("clearance_tier")
        require(clearance_tier in (None, "standard", "arrival_gesture"))
        if clearance_tier == "arrival_gesture":
            require(
                kind == "action" and method == SKILLPILOT_MOTION_METHOD
                and logical in ("point_left", "point_right", "point_front")
                and resource == DEFAULT_HOTEL_RESOURCES["action"][logical]
            )
        duration_ms = data.get("duration_ms")
        if duration_ms is not None:
            require(type(duration_ms) is int and MCAP_DURATION_MIN_MS <= duration_ms <= MCAP_DURATION_MAX_MS)
        mcap_duration_ms = duration_ms if duration_ms is not None else MCAP_DEFAULT_DURATION_MS
        clearance_radius = (ARRIVAL_GESTURE_CLEARANCE_M if clearance_tier == "arrival_gesture"
                            else DEFAULT_MOTION_CLEARANCE_M)
        native = method in MOTION_STOPS
        check = data.get("require_clearance_2m", False)
        require(type(check) is bool)
        clearance = None
        if not expression:
            clearance = self.sensor.report(clearance_radius)
            if not clearance["clearance_ok"]:
                return dict(ok=False, cmd_id=cmd, accepted=False, status="FAILED",
                            clearance=clearance, error=clearance["reason"])
            sample = self._motion_snapshot()
            if (sample["motion_free"] is not True or sample["stationary"] is not True
                    or sample["motion_action"] != "MotionControlAction_MOTION"):
                raise BridgeError(409, "MOTION_UNSAFE")
        if native:
            if (http and method not in (ros_rpc.SEND_MOTION_COMMAND, SKILLPILOT_MOTION_METHOD)
                    and (MOTION_STOPS[method] not in self.rpc.routes
                         or not ({"GetAction", "ActionStatus"} & self.rpc.routes.keys()))):
                raise BridgeError(409, "RESOURCE_UNMAPPED")
            if method == ros_rpc.PLAYER_MOTION:
                payload = dict(resource_id=resource)
            elif method == ros_rpc.SEND_MOTION_COMMAND:
                payload = dict(motion_id=motion_cmd_id)
            elif method == SKILLPILOT_MOTION_METHOD:
                payload = dict(motion_id=resource, duration_ms=mcap_duration_ms,
                               cmd_end=True, cmd_pause=False, cmd_reset=False, cmd_repeat=False)
            elif method == "SelectDanceType":
                payload = dict(dance_name=str(resource), disable_walk_after_dance=True)
            else:
                payload = dict(motion_name=resource)
            result = self._submit(
                "action", cmd, method, payload,
                permit=permit,
                clearance_radius_m=clearance_radius,
                soft_interrupt=(clearance_tier == "arrival_gesture"),
            )
            return dict(result, cmd_id=cmd, status="STARTED" if result["accepted"] else "FAILED",
                        reply=motion_receipt(result["reply"]), clearance=clearance)
        payload = {k: data[k] for k in ("cmd_id", "program_id", "item_index", field, "duration_sec")
                   if k in data}
        payload["resource_id"] = resource
        if not expression:
            payload["kind"] = kind
        result = self._submit("action", cmd, method, payload, permit=permit)
        status = result["reply"].get("status", "STARTED") if result["accepted"] else "FAILED"
        if status not in ACTION_STATES:
            self._stop("action", cmd, "INVALID_STATUS")
            raise BridgeError(502, "INVALID_STATUS")
        return dict(result, cmd_id=cmd, status=status, clearance=clearance)

    def _action_status(self, cmd):
        with self._action_poll_lock:
            return self._read_action_status(cmd)

    def _read_action_status(self, cmd):
        with self._lock:
            job = self._active.get("action")
            if not job or job.identifier != cmd:
                if self._last_action and self._last_action[0] == cmd:
                    return dict(ok=True, cmd_id=cmd, status=self._last_action[1], error=None)
                raise BridgeError(404, "ACTION_NOT_FOUND")
            if isinstance(job, MotionJob) and job.interrupted:
                raise BridgeError(409, "STOP_UNCONFIRMED")
            if job.pending or job.interrupted:
                raise BridgeError(409, "TASK_PENDING" if job.pending else "INTERRUPTED")
            is_motion_command = isinstance(job, MotionJob) and job.method == ros_rpc.SEND_MOTION_COMMAND
            if isinstance(job, MotionJob) and job.method == SKILLPILOT_MOTION_METHOD:
                if job.mcap_end_ms is not None and self.clock() >= job.mcap_end_ms:
                    job.ended = True
                    self._finish("action", job, "COMPLETED")
                    return dict(ok=True, cmd_id=cmd, status="COMPLETED", error=None)
                return dict(ok=True, cmd_id=cmd, status="STARTED", error=None)
            if not is_motion_command and isinstance(job, MotionJob) and job.name:
                # dispatch() already checked the lease, safety and completion.
                # Neither GetAction nor the unrelated motion player supplies
                # playback evidence for MotionControlMotionService.
                matched = job.seen_running and (not job.skill or job.skill.running)
                return dict(ok=True, cmd_id=cmd, status="STARTED", error=None,
                            reply={"info": {"resource_matched": matched}})
        if is_motion_command:
            # A blocked status RPC must not hold the emergency/lease mutex.
            return self._poll_motion_cmd_status(cmd, job)
        http = isinstance(self.rpc, HttpRpc)
        if http and "ActionStatus" not in self.rpc.routes:
            if isinstance(job, EmoticonJob):
                self._finish("action", job, "FAILED")
                raise BridgeError(502, "ACTION_STATUS_UNAVAILABLE")
            return dict(ok=True, cmd_id=cmd, status="STARTED", error=None)
        if http and self.clock() < self._next_action_poll:
            return dict(ok=True, cmd_id=cmd, status="STARTED", cached=True, error=None)
        return self._legacy_action_status(cmd, job)

    def _poll_motion_cmd_status(self, cmd, job):
        try:
            response = self._ros_rpc().call(ros_rpc.GET_MOTION_STATUS, b"", timeout_sec=.25)
        except BridgeError:
            raise
        except ImportError as exc:
            raise BridgeError(503, "ROS_UNAVAILABLE") from exc
        except Exception as exc:
            raise BridgeError(502, "RPC_ERROR") from exc
        if not isinstance(response, dict) or response.get("ok") is not True:
            error = response.get("error") if isinstance(response, dict) else "INVALID_WRAPPER"
            raise BridgeError(503 if error in ("SERVICE_UNAVAILABLE", "ROS_UNAVAILABLE") else 502,
                              error or "RPC_ERROR")
        try:
            info = ros_rpc.decode_motion_status_response(response.get("data", b""))
        except ValueError as exc:
            raise BridgeError(502, "INVALID_PROTOBUF") from exc
        status = info["status"]
        with self._lock:
            if self._active.get("action") is not job or job.interrupted:
                raise BridgeError(409, "INTERRUPTED")
            if status in (ros_rpc.MC_STATUS_START, ros_rpc.MC_STATUS_OPERATING):
                job.seen_running = True
                return dict(ok=True, cmd_id=cmd, status="STARTED", error=None,
                            reply={"info": {"resource_matched": True, "mc_status": status}})
            if status in (ros_rpc.MC_STATUS_IDLE, ros_rpc.MC_STATUS_STOP):
                elapsed = self.clock() - job.started_ms
                if job.seen_running or (info["time_to_end_ms"] == 0 and elapsed >= 500):
                    final = "COMPLETED"
                    self._finish("action", job, final)
                    return dict(ok=True, cmd_id=cmd, status=final, error=None,
                                reply={"info": {"resource_matched": job.seen_running, "mc_status": status}})
            return dict(ok=True, cmd_id=cmd, status="STARTED", error=None,
                        reply={"info": {"resource_matched": job.seen_running, "mc_status": status}})

    def _legacy_action_status(self, cmd, job):
        try:
            reply = self._call("ActionStatus", {"cmd_id": cmd})
        finally:
            self._next_action_poll = self.clock() + POLL_MS
        status = reply.get("status")
        if (status not in ACTION_STATES or reply.get("cmd_id", cmd) != cmd
                or not upstream_ok(reply) and status not in ("FAILED", "ABORTED")):
            raise BridgeError(502, "UPSTREAM_ERROR")
        with self._lock:
            if self._active.get("action") is not job or job.interrupted:
                raise BridgeError(409, "INTERRUPTED")
            if status != "STARTED":
                self._finish("action", job, status)
        return dict(ok=True, cmd_id=cmd, status=status, error=reply.get("error"))

    def dispatch(self, method, url, data=None):
        """Dispatch an authenticated request. The HTTP boundary verifies the token."""
        data = {} if data is None else data
        try:
            self.expire()
            uri = urlsplit(url)
            require(not uri.scheme and not uri.netloc and not uri.fragment)
            path = uri.path
            if method == "GET":
                query = parse_qs(uri.query, keep_blank_values=True)

                def param(name, default=None):
                    values = query.get(name, [default])
                    require(len(values) == 1)
                    return text(values[0])

                if path == "/api/v1/health":
                    return 200, self.health()
                if path == "/api/v1/resources":
                    require(not query)
                    return 200, self._inventory()
                if path == "/api/v1/maps":
                    require(set(query) <= {"map_id"})
                    return 200, self._read_maps(param("map_id") if query else None)
                if path == "/api/v1/telemetry":
                    return 200, self.telemetry(force_fresh=param("fresh", "0") == "1")
                if path == "/api/v1/clearance":
                    return 200, self.sensor.report(float(param("radius_m", "2.0")))
                if path == "/api/v1/aimdk/tts/status":
                    return 200, self._tts_status(param("trace_id"))
                if path == "/api/v1/aimdk/action/status":
                    return 200, self._action_status(param("cmd_id"))
                if path == "/api/v1/head_screen/status":
                    return 200, dict(ok=True, **self._head_screen_status())
            elif method == "POST":
                require(isinstance(data, dict))
                if path == "/api/v1/head_screen/play":
                    return 200, self._head_screen_play(data)
                if path == "/api/v1/lease":
                    return 200, self._lease(data)
                if path == "/api/v1/pnc/navigate":
                    return 200, self._navigate(data)
                if path == "/api/v1/pnc/state":
                    return 200, self._pnc_state(task_id(data))
                if path == "/api/v1/pnc/control":
                    return 200, self._control(data)
                if path == "/api/v1/aimdk/tts":
                    return 200, self._tts(data)
                if path == "/api/v1/aimdk/tts/stop":
                    trace = text(data.get("trace_id"))
                    with self._lock:
                        self._remember_media_stop_locked("tts", trace)
                    ok, reply, error = self._stop("tts", trace, "STOP")
                    return 200, dict(ok=ok, trace_id=trace, stopped=ok, reply=reply, error=error)
                if path in ("/api/v1/aimdk/expression", "/api/v1/aimdk/action"):
                    return 200, self._action(data, path.endswith("/expression"))
                if path == "/api/v1/aimdk/action/stop":
                    cmd = text(data.get("cmd_id"))
                    with self._lock:
                        self._remember_media_stop_locked("action", cmd)
                        job = self._active.get("action")
                        if job is None or job.identifier != cmd:
                            return 200, dict(ok=True, cmd_id=cmd, stopped=False, inactive=True)
                    # Several upstream players implement only a global stop.
                    # Bind the actual job again at the point of interruption.
                    ok, _, error = self._stop("action", cmd, "MANUAL_STOP", expected=job)
                    if error == "TASK_NOT_ACTIVE":
                        return 200, dict(ok=True, cmd_id=cmd, stopped=False, inactive=True)
                    return 200, dict(ok=ok, cmd_id=cmd, stopped=ok, error=error)
                if path == "/api/v1/aimdk/stop":
                    include_tts = data.get("include_tts", True)
                    require(type(include_tts) is bool)
                    result = self._abort(text(data.get("reason", "STOP")), include_pnc=False, include_tts=include_tts)
                    return 200, dict(ok=not result["error"], stopped_tts=result["tts"],
                                     stopped_action=result["action"], error=result["error"],
                                     **({"motion_reply": result["motion_reply"]} if "motion_reply" in result else {}))
                if path == "/api/v1/estop":
                    with self._lock:
                        self._estop = True
                        self._estop_revision += 1
                        self._estop_pending += 1
                    try:
                        result = self._abort("ESTOP")
                    finally:
                        with self._lock:
                            self._estop_pending -= 1
                    return 200, dict(ok=not result["error"], cmd_id=data.get("cmd_id"),
                                     estop_latched=True, pnc_cancelled=result["pnc"],
                                     tts_stopped=result["tts"], action_aborted=result["action"],
                                     error=result["error"],
                                     **({"motion_reply": result["motion_reply"]} if "motion_reply" in result else {}))
                if path == "/api/v1/estop/clear":
                    return 200, self._clear_estop(data)
            raise BridgeError(404, "NOT_FOUND")
        except BridgeError as exc:
            return exc.status, dict(ok=False, error=exc.error)
        except (ValueError, OverflowError):
            return 400, dict(ok=False, error="INVALID_REQUEST")


class Handler(BaseHTTPRequestHandler):
    timeout = 2

    def log_message(self, *args):
        pass  # Do not log credentials, query strings or guest data.

    def _handle(self):
        try:
            token = self.server.token
            if token and not (self.command == "GET" and self.path.partition("?")[0] == "/api/v1/health"):
                provided = self.headers.get_all("X-Bridge-Token", [])
                if len(provided) != 1 or not hmac.compare_digest(provided[0].encode("latin-1"), token):
                    raise BridgeError(401, "UNAUTHORIZED")
            lengths = self.headers.get_all("Content-Length", [])
            require(len(lengths) <= 1 and "Transfer-Encoding" not in self.headers)
            length = int(lengths[0]) if lengths else 0
            require(0 <= length <= MAX_BODY and (self.command == "POST" or length == 0))
            raw = self.rfile.read(length)
            require(len(raw) == length)
            data = decode_object(raw) if raw else {}
            status, result = self.server.bridge.dispatch(self.command, self.path, data)
        except BridgeError as exc:
            status, result = exc.status, dict(ok=False, error=exc.error)
        except (ValueError, RecursionError, TimeoutError):
            status, result = 400, dict(ok=False, error="INVALID_REQUEST")
        body = encode(result)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        try:
            self.end_headers()
            self.wfile.write(body)
        except ConnectionError:
            # The caller can time out before an upstream device read finishes.
            # The command has already been dispatched, never replay it here.
            self.close_connection = True
            logging.warning("bridge_client_disconnected_before_reply status=%d", status, exc_info=True)

    do_GET = do_POST = _handle


class BridgeServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = False

    def __init__(self, bridge, address=ADDRESS, *, token=None):
        if address != ADDRESS:
            raise ValueError("bridge must bind to 127.0.0.1:18739")
        self.bridge = bridge
        if token is None:
            self.token = os.environ.get("HOTEL_HDU_BRIDGE_TOKEN", "").encode("utf-8")
        elif isinstance(token, bytes):
            self.token = token
        elif isinstance(token, str):
            self.token = token.encode("utf-8")
        else:
            raise ValueError("invalid bridge token")
        self._timer = threading.Thread(target=bridge.watchdog, name="lease-watchdog", daemon=True)
        super().__init__(ADDRESS, Handler)
        try:
            self._timer.start()
        except BaseException:
            self.server_close()
            raise

    def server_bind(self):
        # Fixed loopback bind: skip HTTPServer's blocking socket.getfqdn() reverse DNS lookup.
        TCPServer.server_bind(self)
        self.server_name = ADDRESS[0]
        self.server_port = ADDRESS[1]

    def server_close(self):
        try:
            self.bridge.close()
        finally:
            try:
                if self._timer.ident is not None:
                    self._timer.join()
            finally:
                super().server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="HDU live bridge v1.0", allow_abbrev=False)
    parser.add_argument("--bind", default=ADDRESS[0], choices=[ADDRESS[0]])
    parser.add_argument("--port", type=int, default=ADDRESS[1], choices=[ADDRESS[1]])
    parser.add_argument("--allow-motion", action="store_true", help="enable leased writes under supervision")
    parser.add_argument("--token-file", type=Path,
                        help="file containing bridge auth token (overrides HOTEL_HDU_BRIDGE_TOKEN)")
    parser.add_argument("--rpc-routes", type=Path, help="JSON file with routes and resources")
    parser.add_argument("--floor-bindings", type=Path, help="hotel POI bindings for the verified 1F working map")
    parser.add_argument("--scan-topic", help="LaserScan topic in the robot frame")
    parser.add_argument("--pointcloud-topic", help="PointCloud2 topic in the robot frame")
    parser.add_argument("--sensor-source", choices=("scan", "pointcloud", "none"))
    parser.add_argument("--robot-frame", default="pelvis_link")
    parser.add_argument("--z-min", type=float, default=0.1)
    parser.add_argument("--z-max", type=float, default=2.0)
    parser.add_argument("--head-screen-dir", action="append", default=[],
                        help="head-screen MP4 asset directory (defaults to /home/agi/Desktop/hotel-head-screen)")
    parser.add_argument("--head-screen-mqtt-host", default=hfa_face.DEFAULT_MQTT_HOST)
    parser.add_argument("--head-screen-mqtt-port", type=int, default=hfa_face.DEFAULT_MQTT_PORT)
    parser.add_argument("--disable-head-screen", action="store_true")
    args = parser.parse_args(argv)
    topics = {"scan": args.scan_topic, "pointcloud": args.pointcloud_topic}
    configured = [kind for kind, topic in topics.items() if topic]
    if len(configured) > 1 and not args.sensor_source:
        parser.error("select --sensor-source when configuring both topics")
    kind = args.sensor_source or (configured[0] if configured else "none")
    if kind != "none" and (not topics[kind] or not args.robot_frame):
        parser.error("the selected sensor requires a topic and robot frame")
    try:
        token = read_token_file(args.token_file) if args.token_file is not None else None
        config = decode_object(args.rpc_routes.read_bytes()) if args.rpc_routes else {}
        bindings = decode_object(args.floor_bindings.read_bytes()) if args.floor_bindings else None
        if set(config) - {"routes", "resources", "observe_motion_status"}:
            raise ValueError("unknown RPC configuration key")
        if args.rpc_routes and "resources" in config:
            resources = {} if config["resources"] is None else config["resources"]
        else:
            resources = load_default_resources()
        observe = config.get("observe_motion_status", True)
        if (type(observe) is not bool or not isinstance(config.get("routes", {}), dict) or not isinstance(resources, dict)
                or any(k not in ACTION_METHODS or not isinstance(v, dict) for k, v in resources.items())):
            raise ValueError("invalid RPC configuration")
        sensor = ClearanceSensor(z_min=args.z_min, z_max=args.z_max)
        head_screen = None
        if not args.disable_head_screen:
            dirs = tuple(args.head_screen_dir) + tuple(
                d for d in hfa_face.DEFAULT_ASSET_DIRS if d not in args.head_screen_dir
            )
            head_screen = hfa_face.HfaFaceClient(
                mqtt_host=args.head_screen_mqtt_host,
                mqtt_port=args.head_screen_mqtt_port,
                asset_dirs=dirs,
            )
            head_screen.start()
        bridge = Bridge(HttpRpc(config.get("routes")), allow_motion=args.allow_motion,
                        sensor=sensor, resources=resources, observe_motion_status=observe,
                        head_screen=head_screen, floor_bindings=bindings)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        parser.error(str(exc))

    done = threading.Event()
    with BridgeServer(bridge, (args.bind, args.port), token=token) as server:
        worker = threading.Thread(target=run_ros, daemon=True, name="hdu-ros",
                                  args=(sensor, kind, topics.get(kind), args.robot_frame, done, bridge.ros))
        worker.start()
        signal.signal(signal.SIGTERM, lambda *_: done.set())
        server.timeout = 0.1
        try:
            while not done.is_set():
                server.handle_request()
        except KeyboardInterrupt:
            pass
        finally:
            done.set()
    worker.join(timeout=2)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
