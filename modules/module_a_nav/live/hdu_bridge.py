"""Loopback HDU bridge v1.0. Run directly or as hdu-live-bridge.pyz.

--rpc-routes reads a local JSON object with two optional dictionaries:
  routes: RPC name -> absolute HTTP URL on 10.42.10.x (null disables a route)
  resources: kind -> {logical_id: verified_resource_id}

The four resource kinds are expression, action, dance and checkin_gesture.
Configure their execution routes plus ActionStatus and ActionStop together.
Telemetry combines stamped ROS samples with read-only map, action and alert
RPCs. A configured or injected normalized Telemetry RPC takes precedence.
No URL, executable RPC name or unverified resource ID is taken from the wire.
"""

import argparse
import hmac
import ipaddress
import json
import math
import os
import re
import signal
import struct
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Protocol
from urllib.parse import parse_qs, urlsplit


ADDRESS = ("127.0.0.1", 18739)
VERSION = "1.0"
MAX_BODY = 65536
POLL_MS = 5000
MAX_AGE_MS = 500
SELF_RADIUS = 0.35
ODOM_TOPIC = "/slam/localization/odometry"
BMS_TOPIC = "/aima/bms/data/pb_3Aaimdk_2Eprotocol_2EBmsStateChannel"
ESTOP_TOPIC = "/hal_state/emergency/pb_3Aaimdk_2Eprotocol_2EEmergencyStateChannel"
ROS_SOURCES = {ODOM_TOPIC: "ODOMETRY", BMS_TOPIC: "BMS", ESTOP_TOPIC: "ESTOP"}
PNC_STATES = {"PncServiceState_" + name: "SUCCEEDED" if name == "SUCCESS" else name
              for name in ("IDLE", "RUNNING", "PAUSED", "SUCCESS", "FAILED", "UNDEFINED")}
TTS_STATES = {
    "InQue": "QUEUED", "Begin": "PLAYING", "Playing": "PLAYING",
    "End": "FINISHED", "Finished": "FINISHED", "Completed": "FINISHED",
    "Stopped": "ABORTED", "Stop": "ABORTED", "Interrupted": "ABORTED",
    "Failed": "FAILED", "Error": "FAILED",
}
ACTION_METHODS = {
    "expression": ("Expression", "expression_id"),
    "action": ("Action", "action_id"),
    "dance": ("Dance", "dance_id"),
    "checkin_gesture": ("CheckinGesture", "gesture_target"),
}
PNC_GOALS = ("PlanningNaviToGoal", "PlanningNaviToPose2D")
CONTROLS = {"pause": "ActionPause", "resume": "ActionResume", "cancel": "ActionCancel"}
ACTION_STATES = ("STARTED", "COMPLETED", "FAILED", "ABORTED")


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


def _pb(raw, schema, *, repeated=None):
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


def safety_fields(topic, wrapper):
    if wrapper.serialization_type != "pb" or not 0 < len(wrapper.data) <= MAX_BODY:
        raise ValueError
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


def odometry_fields(message):
    stamp = message.header.stamp
    ns = _timestamp_ns(stamp.sec, stamp.nanosec, 0)
    p, q = message.pose.pose.position, message.pose.pose.orientation
    if (message.header.frame_id != "map" or not all(map(math.isfinite, (p.x, p.y)))
            or not .999 <= math.hypot(q.x, q.y, q.z, q.w) <= 1.001):
        raise ValueError
    yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
    fields = dict(pose=dict(x=p.x, y=p.y, yaw=yaw, floor="1F"), localization_ok=True)
    try:
        twist = message.twist.twist
        linear, angular = (math.hypot(v.x, v.y, v.z) for v in (twist.linear, twist.angular))
        if not math.isfinite(linear + angular):
            raise ValueError
        fields["stationary"] = linear <= .02 and angular <= .05
    except (AttributeError, ValueError, TypeError, OverflowError):
        fields.update(stationary=None, blockers=["VELOCITY_UNAVAILABLE"])
    return ns, fields


class RosTelemetry:
    """Independent source times; a failed callback invalidates only its own channel."""

    def __init__(self, clock=monotonic_ms):
        self.clock = clock
        self._lock = threading.Lock()
        self._samples = {}

    def receive(self, topic, message, now_ns):
        received = self.clock()
        try:
            ns, fields = (odometry_fields(message) if topic == ODOM_TOPIC else safety_fields(topic, message))
            if ns <= 0 or ns > now_ns:
                raise ValueError
            sample = (received - math.ceil((now_ns - ns) / 10**6), fields)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError, OverflowError, struct.error):
            sample = None
        with self._lock:
            self._samples[topic] = sample

    def clear(self):
        with self._lock:
            self._samples.clear()

    def snapshot(self):
        fields, blockers = {}, []
        with self._lock:
            now = self.clock()
            for topic, source in ROS_SOURCES.items():
                sample = self._samples.get(topic)
                if sample is None:
                    blockers.append(source + ("_INVALID" if topic in self._samples else "_UNAVAILABLE"))
                elif not 0 <= now - sample[0] <= MAX_AGE_MS:
                    blockers.append(source + "_STALE")
                else:
                    fields.update(sample[1])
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

            node.create_subscription(msg_type, source, update, qos_profile_sensor_data)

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
        try:
            from ros2_plugin_proto.msg import RosMsgWrapper
            subscribe(BMS_TOPIC, RosMsgWrapper)
            subscribe(ESTOP_TOPIC, RosMsgWrapper)
        except (ImportError, OSError, RuntimeError):
            pass
        sensor.ros_available = True
        while not done.is_set() and context.ok():
            executor.spin_once(timeout_sec=0.1)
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
       for name in ("SelectDanceType", "PlayMotion", "PauseMotion", "ResumeMotion", "StopMotion")},
    "GetCurrentWorkingMap": "http://10.42.10.11:50807/rpc/aimdk.protocol.MappingService/GetCurrentWorkingMap",
    "GetAction": "http://10.42.10.12:56322/rpc/aimdk.protocol.MotionControlActionService/GetAction",
    "GetAlertList": "http://10.42.10.12:50587/rpc/aimdk.protocol.HDSService/GetAlertList",
    "GetResourceList": "http://10.42.10.10:51049/rpc/aimdk.protocol.ResourceService/GetResourceList",
}


class RpcTransport(Protocol):
    def call(self, method: str, payload: dict) -> dict: ...


def upstream_ok(reply):
    if not isinstance(reply, dict) or not reply:
        return False
    if "header" in reply:
        header = reply["header"]
        if (not isinstance(header, dict) or type(header.get("code")) not in (int, str)
                or header["code"] not in (0, "0")):
            return False
    state = reply.get("state")
    if isinstance(state, str) and state.startswith("CommonState_") and state != "CommonState_SUCCESS":
        return False
    return (reply.get("ok", True) is True and reply.get("accepted", True) is True
            and reply.get("success", True) is True and not reply.get("error")
            and type(reply.get("code", 0)) in (int, str) and reply.get("code", 0) in (0, "0", "OK"))


def acknowledged(reply, *, stop=False):
    """Treat an unknown or contradictory write receipt as unconfirmed."""
    if not upstream_ok(reply) or reply.get("state", "CommonState_SUCCESS") != "CommonState_SUCCESS":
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


def rpc_telemetry(method, reply):
    """Project only safe contract fields. Unknown modes never grant motion."""
    if not upstream_ok(reply):
        raise ValueError
    stamp = reply.get("header", {}).get("timestamp")
    if stamp is not None:
        parts = [stamp.get(k, 0) for k in ("seconds", "nanos", "ms_since_epoch")]
        if not all(type(v) in (int, str) and re.fullmatch(r"[0-9]{1,20}", str(v)) for v in parts):
            raise ValueError
        ns = _timestamp_ns(*map(int, parts))
        if not 0 <= time.time_ns() - ns <= MAX_AGE_MS * 10**6:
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
                    and status == "MotionControlActionStatus_RUNNING")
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
        return dict(alerts=result)
    raise ValueError


class HttpRpc:
    def __init__(self, routes=None, *, connect=HTTPConnection):
        self.connect = connect
        self.routes = {}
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
        conn = self.connect(host, port, timeout=.25 if method in TELEMETRY_RPCS else .4)
        try:
            conn.request("POST", path, encode(payload), {"Content-Type": "application/json"})
            response = conn.getresponse()
            raw = response.read(MAX_BODY + 1)
            if response.status != 200 or len(raw) > MAX_BODY:
                raise BridgeError(502, "UPSTREAM_ERROR")
            return decode_object(raw)
        finally:
            conn.close()


@dataclass
class Job:
    identifier: int | str
    pending: bool = True
    interrupted: bool = False
    playing: bool = False


STOP_METHODS = {
    "pnc": ("ActionCancel", "task_id"),
    "tts": ("StopTTSTraceId", "trace_id"),
    "action": ("ActionStop", "cmd_id"),
}
TELEMETRY_RPCS = {"GetCurrentWorkingMap": "MAP", "GetAction": "MOTION", "GetAlertList": "ALERTS"}


class Bridge:
    """State shared by request threads and the local, independent lease timer."""

    def __init__(self, rpc: RpcTransport | None = None, *, allow_motion=False,
                 sensor=None, resources=None, clock=monotonic_ms):
        self.rpc = rpc if rpc is not None else HttpRpc()
        self.allow_motion = allow_motion is True
        self.clock = clock
        self.sensor = sensor or ClearanceSensor(clock=clock)
        self.ros = RosTelemetry(clock)
        self.resources = resources or {}
        self._lock = threading.Condition()
        self._closed = False
        self._session = self._deadline = self._expired_session = None
        self._estop = False
        self._active: dict[str, Job] = {}
        self._last_action = None
        self._poll_lock = threading.Lock()
        self._next_poll = 0
        self._pnc_generation = 0
        self._cached_generation = None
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
                    self._lock.wait()
                    continue
                remaining = self._deadline - self.clock()
                if remaining > 0:
                    self._lock.wait(remaining / 1000)
                    continue
            self.expire()

    def expire(self):
        with self._lock:
            if self._deadline is None or self.clock() < self._deadline:
                return
            self._expired_session = self._session
            self._session = self._deadline = None
        self._abort("LEASE_EXPIRED")

    def close(self):
        with self._lock:
            self._closed = True
            self._lock.notify_all()
        self._abort("SHUTDOWN")

    def health(self):
        with self._lock:
            def active(channel):
                job = self._active.get(channel)
                return job.identifier if job else None

            return dict(ok=True, version=VERSION, allow_motion=self.allow_motion,
                        estop_latched=self._estop, lease_expired=self._expired_session is not None,
                        active_session_id=self._session, ros_available=self.sensor.ros_available,
                        sensor_source=self.sensor.source, active_pnc_task_id=active("pnc"),
                        active_action_cmd_id=active("action"), active_tts_trace_id=active("tts"))

    def _live_fields(self):
        # Parallel reads stay within the PC client's deadline when a service is
        # unavailable. Sample ROS last so network delay never hides stale data.
        with ThreadPoolExecutor(max_workers=len(TELEMETRY_RPCS)) as pool:
            reads = {name: pool.submit(self._call, name, {}) for name in TELEMETRY_RPCS}
        fields = self.ros.snapshot()
        blockers = fields.pop("blockers")
        for name, future in reads.items():
            try:
                detail = rpc_telemetry(name, future.result())
                blockers.extend(detail.pop("blockers", []))
                fields.update(detail)
            except TimeoutError:
                blockers.append(TELEMETRY_RPCS[name] + "_STALE")
            except (BridgeError, KeyError, TypeError, ValueError, AttributeError, OverflowError):
                blockers.append(TELEMETRY_RPCS[name] + "_UNAVAILABLE")
        return dict(fields, blockers=blockers)

    def telemetry(self):
        live = isinstance(self.rpc, HttpRpc) and "Telemetry" not in self.rpc.routes
        if live:
            fields = self._live_fields()
        else:
            try:
                reply = self._call("Telemetry", {})
                fields = reply.get("data", reply) if upstream_ok(reply) else {}
                if not isinstance(fields, dict):
                    fields = {}
            except BridgeError:
                fields = {}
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
        alerts = fields.get("alerts")
        with self._lock:
            estop = True if self._estop else boolean("estop")
        result = dict(map_id=fields.get("map_id"), pose=pose,
                      localization_ok=boolean("localization_ok") if pose is not None else None,
                      stationary=boolean("stationary"), motion_free=boolean("motion_free"),
                      battery_pct=battery, charging=boolean("charging"), estop=estop,
                      motion_action=fields.get("motion_action"), alerts=alerts if isinstance(alerts, list) else None)
        if fields and not live:
            blockers = [*blockers, *(key.upper() + "_UNAVAILABLE" for key, value in result.items()
                                      if value is None and key != "motion_action")]
        return dict(ok=any(fields.get(k) is not None and v is not None for k, v in result.items()),
                    timestamp_ms=now_ms, **result, blockers=blockers)

    def _lease(self, data):
        session = text(data.get("session_id"))
        ttl = data.get("ttl_ms")
        reset = data.get("reset_expired", False)
        require(type(ttl) is int and 1000 <= ttl <= 5000 and type(reset) is bool)
        with self._lock:
            expired = self._expired_session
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
            if expired != self._expired_session or self._deadline is not None and now >= self._deadline:
                raise BridgeError(409, "LEASE_EXPIRED")
            if self._session not in (None, session):
                raise BridgeError(409, "LEASE_BUSY")
            if expired is not None and (self._active or self._estop):
                raise BridgeError(409, "RESET_UNSAFE")
            self._expired_session = None
            self._session, self._deadline = session, now + ttl
            self._lock.notify_all()
            return dict(ok=True, session_id=session, ttl_ms=ttl, expires_in_ms=ttl,
                        lease_expired=False, estop_latched=self._estop)

    def _gate(self):
        if not self.allow_motion:
            raise BridgeError(403, "MOTION_NOT_AUTHORIZED")
        if self._estop or self._closed:
            raise BridgeError(409, "ESTOP_LATCHED")
        if self._expired_session is not None or self._deadline is not None and self.clock() >= self._deadline:
            raise BridgeError(409, "LEASE_EXPIRED")
        if self._deadline is None:
            raise BridgeError(409, "LEASE_REQUIRED")

    def _finish(self, channel, job, status=None):
        with self._lock:
            if self._active.get(channel) is job and not job.pending:
                del self._active[channel]
                if channel == "action":
                    self._last_action = (job.identifier, status)

    def _stop(self, channel, identifier, reason):
        method, key = STOP_METHODS[channel]
        with self._lock:
            job = self._active.get(channel)
            if job and job.identifier == identifier:
                job.interrupted = True
            else:
                job = None
        payload = {key: identifier}
        if channel == "action":
            payload["reason"] = reason
        try:
            reply = self._call(method, payload)
        except BridgeError as exc:
            return False, None, exc.error
        stopped = acknowledged(reply, stop=True) and matches_id(reply, key, identifier)
        if stopped and job:
            self._finish(channel, job, "ABORTED")
        return stopped, reply, None if stopped else "STOP_FAILED"

    def _abort(self, reason, *, include_pnc=True):
        # Capture IDs under the lock. No I/O under this lock, even on a stuck start.
        with self._lock:
            targets = {key: job.identifier for key, job in self._active.items()
                       if include_pnc or key != "pnc"}
        result = dict(pnc=False, tts=False, action=False, error=None)
        if targets:
            with ThreadPoolExecutor(max_workers=len(targets)) as pool:
                calls = {key: pool.submit(self._stop, key, value, reason)
                         for key, value in targets.items()}
                for key, call in calls.items():
                    result[key], _, error = call.result()
                    result["error"] = result["error"] or error
        return result

    def _submit(self, channel, identifier, method, payload, *, control=False):
        # Reserve before sending. If a stop overtakes the start, repeat the stop
        # after its reply to cover delivery in either order.
        with self._lock:
            self._gate()
            if isinstance(self.rpc, HttpRpc):
                required = [method, STOP_METHODS[channel][0]]
                if channel == "action":
                    required.append("ActionStatus")
                if any(name not in self.rpc.routes for name in required):
                    raise BridgeError(409, "RESOURCE_UNMAPPED")
            job = self._active.get(channel)
            if control:
                if not job or job.identifier != identifier or job.pending or job.interrupted:
                    raise BridgeError(409, "TASK_NOT_ACTIVE")
                job.pending = True
            else:
                if job:
                    raise BridgeError(409, "CHANNEL_BUSY")
                job = self._active[channel] = Job(identifier)
                if channel == "pnc":
                    self._pnc_generation += 1
        try:
            reply = self._call(method, payload)
        except BridgeError:
            with self._lock:
                job.pending = False
            # An unconfirmed write can have reached the robot.
            self._stop(channel, identifier, "UNCONFIRMED")
            raise
        self.expire()
        with self._lock:
            job.pending = False
            cancelled = job.interrupted or self._estop or self._closed or self._expired_session is not None
            id_key = STOP_METHODS[channel][1]
            matches = matches_id(reply, id_key, identifier)
            accepted = matches and acknowledged(reply) and reply.get("status") != "ABORTED"
            rejected = (reply.get("status") in ("FAILED", "ABORTED", "REJECTED")
                        or bool(reply) and not upstream_ok(reply))
            ambiguous = not matches or not (accepted or rejected)
            if not cancelled and not control and not accepted and not ambiguous:
                self._finish(channel, job, "FAILED")
            if not cancelled and accepted and channel == "action" and reply.get("status") == "COMPLETED":
                self._finish(channel, job, "COMPLETED")
        if cancelled:
            self._stop(channel, identifier, "INTERRUPTED")
            raise BridgeError(409, "INTERRUPTED")
        if ambiguous:
            self._stop(channel, identifier, "UNCONFIRMED")
            raise BridgeError(502, "UPSTREAM_UNCONFIRMED")
        return dict(ok=accepted, accepted=accepted, reply=reply,
                    error=None if accepted else "UPSTREAM_REJECTED")

    def _pnc_state(self, number):
        # This limit is global, including failed requests and changes of task ID.
        with self._poll_lock:
            with self._lock:
                job = self._active.get("pnc")
                generation = self._pnc_generation
            wait = self._next_poll - self.clock()
            if wait > 0:
                if (self._cached and self._cached["task_id"] == number
                        and generation == self._cached_generation):
                    return dict(self._cached, cached=True, next_poll_in_ms=wait)
                return dict(ok=False, task_id=number, cached=True, next_poll_in_ms=wait,
                            reply=None, state=None, error="POLL_RATE_LIMITED")
            if job and job.identifier == number and job.pending:
                raise BridgeError(409, "TASK_PENDING")
            try:
                reply = self._call("ActionGetState", {"task_id": number})
                state = reply.get("state")
                if isinstance(state, str) and state.startswith("PncServiceState_"):
                    state = PNC_STATES.get(state)
                ok = upstream_ok(reply) and isinstance(state, str) and matches_id(reply, "task_id", number)
                error = None if ok else "UPSTREAM_ERROR"
            except BridgeError as exc:
                reply = state = None
                ok, error = False, exc.error
            self._next_poll = self.clock() + POLL_MS
            self._cached_generation = generation
            self._cached = dict(ok=ok, task_id=number, state=state, cached=False,
                                next_poll_in_ms=POLL_MS, reply=reply, error=error)
            if (ok and job and job.identifier == number
                    and state in ("COMPLETED", "SUCCEEDED", "CANCELED", "CANCELLED", "FAILED", "ABORTED")):
                self._finish("pnc", job)
            return self._cached.copy()

    def _navigate(self, data):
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
        result = self._submit("pnc", number, method, dict(payload, task_id=number))
        return dict(result, task_id=number)

    def _control(self, data):
        number, action = task_id(data), text(data.get("action"))
        require(action in CONTROLS)
        if action == "cancel":
            ok, reply, error = self._stop("pnc", number, "CANCEL")
            result = dict(ok=ok, accepted=ok, reply=reply, error=error)
        else:
            result = self._submit("pnc", number, CONTROLS[action], {"task_id": number}, control=True)
        return dict(result, task_id=number, action=action)

    def _tts(self, data):
        trace = text(data.get("trace_id"))
        require(bool(data.get("text")) != bool(data.get("file_name")))
        media = bool(data.get("file_name"))
        key = "file_name" if media else "text"
        value = text(data.get(key))
        if media:
            require(not any(c in value for c in ("/", "\\", ":", "..", "\x00")))
        allowed = ("trace_id", key, "lang", "speed", "priority_level", "domain", "is_interrupted")
        payload = {k: data[k] for k in allowed if k in data}
        result = self._submit("tts", trace, "PlayMediaFile" if media else "PlayTTS", payload)
        return dict(result, trace_id=trace)

    def _tts_status(self, trace):
        with self._lock:
            job = self._active.get("tts")
        reply = self._call("GetAudioStatus", {"trace_id": trace})
        nested = reply.get("tts_status")
        detail = nested if isinstance(nested, dict) else reply
        state = detail.get("tts_status", detail.get("status"))
        absent = state == "TTSStatusType_NOTInQue"
        if absent:
            # Disappearance alone is not proof of completed speech.
            state = "FINISHED" if job and job.identifier == trace and job.playing else "FAILED"
        elif isinstance(state, str) and state.startswith("TTSStatusType_"):
            state = TTS_STATES.get(state.removeprefix("TTSStatusType_"))
        ok = (upstream_ok(reply) and isinstance(state, str)
              and all(matches_id(row, "trace_id", trace) or absent and row.get("trace_id") == ""
                      for row in (reply, detail)))
        if ok and job and job.identifier == trace and state == "PLAYING":
            with self._lock:
                job.playing = True
        if (ok and job and job.identifier == trace
                and state in ("COMPLETED", "STOPPED", "FINISHED", "FAILED", "ABORTED")):
            self._finish("tts", job)
        if detail is not reply:
            # The shared audio service may include another application's speech.
            reply = {"tts_status": {"tts_status": detail.get("tts_status")}}
        return dict(ok=ok, trace_id=trace, tts_status=state, reply=reply,
                    error=None if ok else "UPSTREAM_ERROR")

    def _action(self, data, expression):
        cmd = text(data.get("cmd_id"))
        kind = "expression" if expression else text(data.get("kind"))
        require(kind in ACTION_METHODS and (expression or kind != "expression"))
        method, field = ACTION_METHODS[kind]
        logical = data.get(field)
        require(type(logical) in (str, int) and logical != "")
        resource = self.resources.get(kind, {}).get(str(logical))
        if (type(resource) not in (str, int) or resource == ""
                or data.get("resource_id") is not None and data["resource_id"] != resource):
            raise BridgeError(409, "RESOURCE_UNMAPPED")
        check = data.get("require_clearance_2m", False)
        require(type(check) is bool)
        clearance = None
        if not expression and (check or kind == "dance"):
            clearance = self.sensor.report(2.0)
            if not clearance["clearance_ok"]:
                return dict(ok=False, cmd_id=cmd, accepted=False, status="FAILED",
                            clearance=clearance, error=clearance["reason"])
        payload = {k: data[k] for k in ("cmd_id", "program_id", "item_index", field, "duration_sec")
                   if k in data}
        payload["resource_id"] = resource
        if not expression:
            payload["kind"] = kind
        result = self._submit("action", cmd, method, payload)
        status = result["reply"].get("status", "STARTED") if result["accepted"] else "FAILED"
        if status not in ACTION_STATES:
            self._stop("action", cmd, "INVALID_STATUS")
            raise BridgeError(502, "INVALID_STATUS")
        return dict(result, cmd_id=cmd, status=status, clearance=clearance)

    def _action_status(self, cmd):
        with self._lock:
            job = self._active.get("action")
            if not job or job.identifier != cmd:
                if self._last_action and self._last_action[0] == cmd:
                    return dict(ok=True, cmd_id=cmd, status=self._last_action[1], error=None)
                raise BridgeError(404, "ACTION_NOT_FOUND")
        reply = self._call("ActionStatus", {"cmd_id": cmd})
        status = reply.get("status")
        if (status not in ACTION_STATES or reply.get("cmd_id", cmd) != cmd
                or not upstream_ok(reply) and status not in ("FAILED", "ABORTED")):
            raise BridgeError(502, "UPSTREAM_ERROR")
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
                if path == "/api/v1/telemetry":
                    return 200, self.telemetry()
                if path == "/api/v1/clearance":
                    return 200, self.sensor.report(float(param("radius_m", "2.0")))
                if path == "/api/v1/aimdk/tts/status":
                    return 200, self._tts_status(param("trace_id"))
                if path == "/api/v1/aimdk/action/status":
                    return 200, self._action_status(param("cmd_id"))
            elif method == "POST":
                require(isinstance(data, dict))
                controlled = path == "/api/v1/pnc/control" and data.get("action") != "cancel"
                if controlled or path in ("/api/v1/pnc/navigate", "/api/v1/aimdk/tts",
                                          "/api/v1/aimdk/expression", "/api/v1/aimdk/action"):
                    with self._lock:
                        self._gate()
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
                    ok, reply, error = self._stop("tts", trace, "STOP")
                    return 200, dict(ok=ok, trace_id=trace, stopped=ok, reply=reply, error=error)
                if path in ("/api/v1/aimdk/expression", "/api/v1/aimdk/action"):
                    return 200, self._action(data, path.endswith("/expression"))
                if path == "/api/v1/aimdk/stop":
                    result = self._abort(text(data.get("reason", "STOP")), include_pnc=False)
                    return 200, dict(ok=not result["error"], stopped_tts=result["tts"],
                                     stopped_action=result["action"], error=result["error"])
                if path == "/api/v1/estop":
                    with self._lock:
                        self._estop = True
                    result = self._abort("ESTOP")
                    return 200, dict(ok=not result["error"], cmd_id=data.get("cmd_id"),
                                     estop_latched=True, pnc_cancelled=result["pnc"],
                                     tts_stopped=result["tts"], action_aborted=result["action"],
                                     error=result["error"])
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
        self.end_headers()
        self.wfile.write(body)

    do_GET = do_POST = _handle


class BridgeServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"
    daemon_threads = False

    def __init__(self, bridge, address=ADDRESS):
        if address != ADDRESS:
            raise ValueError("bridge must bind to 127.0.0.1:18739")
        self.bridge = bridge
        self.token = os.environ.get("HOTEL_HDU_BRIDGE_TOKEN", "").encode("utf-8")
        self._timer = threading.Thread(target=bridge.watchdog, name="lease-watchdog", daemon=True)
        super().__init__(ADDRESS, Handler)
        self._timer.start()

    def server_close(self):
        self.bridge.close()
        if self._timer.ident is not None:
            self._timer.join()
        super().server_close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="HDU live bridge v1.0", allow_abbrev=False)
    parser.add_argument("--bind", default=ADDRESS[0], choices=[ADDRESS[0]])
    parser.add_argument("--port", type=int, default=ADDRESS[1], choices=[ADDRESS[1]])
    parser.add_argument("--allow-motion", action="store_true", help="enable leased writes under supervision")
    parser.add_argument("--rpc-routes", type=Path, help="JSON file with routes and resources")
    parser.add_argument("--scan-topic", help="LaserScan topic in the robot frame")
    parser.add_argument("--pointcloud-topic", help="PointCloud2 topic in the robot frame")
    parser.add_argument("--sensor-source", choices=("scan", "pointcloud", "none"))
    parser.add_argument("--robot-frame", default="pelvis_link")
    parser.add_argument("--z-min", type=float, default=0.1)
    parser.add_argument("--z-max", type=float, default=2.0)
    args = parser.parse_args(argv)
    topics = {"scan": args.scan_topic, "pointcloud": args.pointcloud_topic}
    configured = [kind for kind, topic in topics.items() if topic]
    if len(configured) > 1 and not args.sensor_source:
        parser.error("select --sensor-source when configuring both topics")
    kind = args.sensor_source or (configured[0] if configured else "none")
    if kind != "none" and (not topics[kind] or not args.robot_frame):
        parser.error("the selected sensor requires a topic and robot frame")
    try:
        config = decode_object(args.rpc_routes.read_bytes()) if args.rpc_routes else {}
        if set(config) - {"routes", "resources"}:
            raise ValueError("unknown RPC configuration key")
        resources = config.get("resources", {})
        if (not isinstance(config.get("routes", {}), dict) or not isinstance(resources, dict)
                or any(k not in ACTION_METHODS or not isinstance(v, dict) for k, v in resources.items())):
            raise ValueError("invalid RPC configuration")
        sensor = ClearanceSensor(z_min=args.z_min, z_max=args.z_max)
        bridge = Bridge(HttpRpc(config.get("routes")), allow_motion=args.allow_motion,
                        sensor=sensor, resources=resources)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        parser.error(str(exc))

    done = threading.Event()
    with BridgeServer(bridge, (args.bind, args.port)) as server:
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
