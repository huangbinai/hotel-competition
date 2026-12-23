"""A3-Ultra HDU read-only survey. Run this file directly on the control PC.

Only the standard library and the system SSH client are needed on the PC.
The same source is streamed to HDU stdin. Its optional ROS target is the
robot's own Jazzy runtime, never a PC package or a newly installed SDK.
No node publishes application messages, calls ROS services or starts a daemon.
"""

import argparse
import collections
import datetime
import http.client
import importlib
import json
import math
import os
from pathlib import Path
import platform
import re
import signal
import struct
import subprocess
import sys
import time


TARGETS = ("a3u-test-robot", "agi@192.168.1.108")
MARKER = b"M10_HDU_REPORT "
# Session-local A3 Ultra discovery settings from the HDU's stock entry/env.
# Do not execute the robot startup script or use the persistent ROS CLI daemon.
REMOTE = """export PYTHONDONTWRITEBYTECODE=1
if test -r /opt/ros/jazzy/setup.bash; then
    . /opt/ros/jazzy/setup.bash >/dev/null 2>&1
    p=/opt/agibot/share/ros2_package/aimrt_protocol_ros2_package
    export PYTHONPATH="$p/lib/python3.11/site-packages:$PYTHONPATH"
    export LD_LIBRARY_PATH="$p/lib:$LD_LIBRARY_PATH" AMENT_PREFIX_PATH="$p:$AMENT_PREFIX_PATH"
    export ROS_SUPER_CLIENT=1 ROS_DOMAIN_ID=232
    export ROS_DISCOVERY_SERVER="10.42.10.10:11811;10.42.10.12:11811"
    export FASTRTPS_DEFAULT_PROFILES_FILE=/opt/agibot/entry/cfg/ros_dds_configuration.xml
fi
exec /usr/bin/python3 -B -"""

RESOURCE = "ResourceService/GetResourceList"
RESOURCE_TYPES = {"RESOURCE_TYPE_MOTION": 1, "RESOURCE_TYPE_EMOTICON": 2}
# HDU HTTP listeners in the V3.3 deployment manifest. Never try arbitrary TCP
# listeners or infer a write route from a generic 200 response.
PLAYER_HTTP_PORTS = (51048, 51049, 59301, 64515, 50588, 50593, 51260, 52583,
                     53463, 56424, 56430, 56666, 57408, 57902)
PLAYER_LISTS = {"RcEmoticonPlayerService/GetEmoticonList": "emoticon_list",
                "RcMotionPlayerService/GetMotionList": "motion_list"}
# Names discovered in the ROS graph are never used to construct HTTP calls.
QUERIES = {
    "TTSService/GetAudioStatus": (10, 59301),
    "AgentControlService/GetVoiceEnable": (10, 59301),
    RESOURCE: (10, 51049),
    "MappingService/GetCurrentWorkingMap": (11, 50807),
    "SLAMMappingService/SLAMGetCurrentMappingState": (11, 50807),
    "SLAMLocalizationService/SLAMGetCurrentLocalizationState": (11, 50807),
    "PncService/ActionGetState": (11, 53176),
    "MotionControlActionService/GetAction": (12, 56322),
    "MotionControlActionService/GetAvailableActions": (12, 56322),
    "MotionControlMotionService/GetDanceTypeList": (12, 56322),
    "MotionControlMotionService/GetMotionList": (12, 56322),
    "HDSService/GetAlertList": (12, 50587),
}
RPC_TIMEOUT = 1.4
MAX_REPLY = 2 * 1024 * 1024
SCAN = "sensor_msgs/msg/LaserScan"
CLOUD = "sensor_msgs/msg/PointCloud2"
WRAPPER = "ros2_plugin_proto/msg/RosMsgWrapper"
ROBOT_FRAMES = ("pelvis_link", "base_link")
PRIMARY = (
    "/perception/pcl_filtered_body", "/perception/lidar_perception/filtered",
    "/hal/neck_middle_livox_lidar/pointcloud", "/hal/head_middle_hesai_lidar/pointcloud",
    "/perception/pcl_rgbd_for_collision", "/slam/localization/odometry",
)
# Restrict text export to built-in catalogue vocabulary, even for rows marked
# "default". New/custom resources still contribute their numeric ID.
PUBLIC_LABEL = re.compile(
    r"指示-[左右正前后上下侧方从至三个点]{1,12}|指路_正前|引导-向[左右]请|向右指引|"
    r"剪刀石头布[123]|唱歌新动作[1-4]|[双右]手点赞|儿歌表演[12]|双手讲解[1-6]?|"
    r"右手(?:加油|比耶|握手|挥手)|向[左右](?:看看|碰拳)|歌曲表演[12]|点头认可|"
    r"看看手表|礼节|讲解告别|谢谢夸奖2?|手指比心|鞠躬感谢|四处看看|"
    r"(?:工作中|已唤醒|讲话中|唤醒词\((?:英文|中文)\)|身外化身(?:放大招|初始化)|"
    r"初始化|语音已禁用|潮鲨律动|舞蹈通用|放克派对)(?:\((?:拟人风|科技风)\))?"
)


def identifier(value):
    """Allow ROS identifiers only. Never copy arbitrary diagnostic strings."""
    if (isinstance(value, str) and re.fullmatch(r"[A-Za-z_/][A-Za-z0-9_./-]{0,191}", value)
            and not re.search(r"\d{9}|password|passwd|api_?key|secret|token|credential", value, re.I)):
        return value
    return None


def enum(value, prefix):
    if isinstance(value, str) and re.fullmatch(prefix + r"[A-Za-z_0-9]{1,55}", value):
        return identifier(value)
    return None


def listening_ports(output):
    ports = {"tcp": set(), "udp": set()}
    hdu_http = set()
    for line in output.splitlines():
        fields = line.split()
        if len(fields) >= 5 and fields[0] in ports:
            port = fields[4].rpartition(":")[2]
            if port.isdigit() and 0 < int(port) <= 65535:
                ports[fields[0]].add(int(port))
                address = fields[4].rpartition(":")[0]
                if (fields[0] == "tcp" and address in ("10.42.10.10", "0.0.0.0", "*", "[::]")
                        and int(port) in PLAYER_HTTP_PORTS):
                    hdu_http.add(int(port))
    # Conservative across all local addresses, including wildcard and IPv6.
    return {"tcp_listen": sorted(ports["tcp"]), "udp_unconnected": sorted(ports["udp"]),
            "hdu_http_listen": sorted(hdu_http),
            "loopback_18739_free": 18739 not in ports["tcp"] if ports["tcp"] else None,
            "check": "ss -H -lnut, TCP listener snapshot only, no bind attempted"}


def environment():
    result = {"python": platform.python_version(), "ros_distro": identifier(os.getenv("ROS_DISTRO")),
              "ros_domain_id": 232 if os.getenv("ROS_DOMAIN_ID") == "232" else None}
    try:
        output = subprocess.check_output(["ss", "-H", "-lnut"], timeout=3, stderr=subprocess.DEVNULL)
        result.update(listening_ports(output.decode("ascii", "replace")))
    except (OSError, subprocess.SubprocessError):
        result.update(loopback_18739_free=None, port_error="SS_UNAVAILABLE")
    return result


def resource_rows(rows, kind):
    # The numeric resource_id is scoped by type and (for faces) style.
    # Do not export custom names, paths, UUIDs, URLs, keys or descriptions.
    result = []
    extra = "motion_extra_info" if kind == "RESOURCE_TYPE_MOTION" else "emoticon_extra_info"
    for item in rows:
        rid = item.get("resource_id")
        if item.get("resource_type") != kind or type(rid) is not int or not 0 <= rid < 10**8:
            continue
        row = {"resource_id": rid}
        if item.get("source") == "default":
            info = item.get(extra, {})
            display = info.get("display_name", {})
            label = display.get("zh_CN") or item.get("resource_name")
            if isinstance(label, str) and PUBLIC_LABEL.fullmatch(label):
                row["label"] = label
                if re.match("指示|指路|引导|向右指引|右手|双手点赞|手指|向.碰拳", label):
                    row["gesture_candidate"] = True
                if (label, display.get("en_US")) in (
                        ("引导-向右请", "Guide-to_left"), ("引导-向左请", "Guide-to_right")):
                    row.update(label_en=display["en_US"], direction_conflict=True)
            if item.get("style") in ("style_anthropomorphic", "style_tech"):
                row["style"] = item["style"]
        result.append(row)
    return sorted(result, key=lambda row: (row["resource_id"], row.get("style", "")))


def rpc_summary(method, data, selector):
    if method in PLAYER_LISTS:
        field = PLAYER_LISTS[method]
        if not isinstance(data[field], list) or not all(isinstance(row, dict) for row in data[field]):
            raise ValueError("invalid player catalogue")
        return {"list_field": field, "count": len(data[field])}
    if method == RESOURCE:
        rows = resource_rows(data["resources"], selector)
        return {"resource_type": selector, "type_id": RESOURCE_TYPES[selector],
                "count": len(data["resources"]), "resources": rows}
    if method.endswith("/GetAudioStatus"):
        return {"tts_status": enum(data["tts_status"]["tts_status"], "TTSStatusType_")}
    if method.endswith("/GetVoiceEnable"):
        return {"enable_voice": data["enable_voice"] if type(data["enable_voice"]) is bool else None}
    if method.endswith("/GetCurrentWorkingMap"):
        return {"working_map_present": str(data["data"]["map_id"]).isdigit()
                and int(data["data"]["map_id"]) > 0}
    if method.endswith("/ActionGetState"):
        return {"state": enum(data["state"], "PncServiceState_"), "specific_task_queried": False}
    if method.endswith("/GetAction"):
        info = data["info"]
        return {"action": enum(info["current_action"], "MotionControlAction_"),
                "status": enum(info["status"], "MotionControlActionStatus_")}
    if method.endswith("/GetAvailableActions"):
        return {"actions": [enum(row["action"], "MotionControlAction_") for row in data["commands"]]}
    if method.endswith(("/GetMotionList", "/GetDanceTypeList")):
        kind = "dance" if method.endswith("/GetDanceTypeList") else "motion"
        items = []
        for item in data[kind + "_list"]:
            name = item[kind + "_name"]
            duration = item[kind + "_duration"]
            # Keep only known vendor catalogue identifiers, never user filenames.
            pattern = (r"放克派对|babyshark6_finetune|灵创-(?:太极|简单动作|bapaizheguwu|daqiwu|"
                       r"duwu|hou_tuan|jieweiduixing|qian_tuan)|A3-[a-z]{2,24}|"
                       r"v3[12]_(?:heart_pose|danhui_Skeleton0_ta|jugongzhixie2_Skeleton1)")
            row = {"name": name if re.fullmatch(pattern, name) else None}
            if type(duration) in (float, int) and 0 <= duration <= 3600:
                row["duration_s"] = round(duration, 3)
            items.append(row)
        return {"count": len(items), "items": items, "identifier_field": kind + "_name"}
    if method.endswith("/GetAlertList"):
        return {"alert_count": len(data["data"]["alerts"])}
    return {"state": enum(data.get("state"), r"(?:SLAM|Mapping|Localization)")}


def deadline_expired(*_):
    raise TimeoutError


def query(method, selector=None, *, port=None):
    allowed = RESOURCE_TYPES if method == RESOURCE else (None,)
    if method in PLAYER_LISTS and selector is None and type(port) is int and port in PLAYER_HTTP_PORTS:
        last = 10
    elif method in QUERIES and port is None and selector in allowed:
        last, port = QUERIES[method]
    else:
        raise ValueError("Query not allowed")
    host = f"10.42.10.{last}"
    path = "/rpc/aimdk.protocol." + method
    body = {"resource_type": selector} if selector else {}
    result = {"endpoint": f"{host}:{port}", "path": path, "request": body, "ok": False}
    conn = http.client.HTTPConnection(host, port, timeout=RPC_TIMEOUT)
    start = time.monotonic()
    # HDU Linux main thread. Bound the whole call even for a trickling peer.
    if hasattr(signal, "setitimer"):
        previous = signal.signal(signal.SIGALRM, deadline_expired)
        signal.setitimer(signal.ITIMER_REAL, RPC_TIMEOUT)
    try:
        conn.request("POST", path, json.dumps(body).encode(), {"Content-Type": "application/json"})
        reply = conn.getresponse()
        result["http_status"] = reply.status
        if reply.status != 200:
            result["error"] = "HTTP_STATUS"
            return result
        raw = reply.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            result["error"] = "REPLY_TOO_LARGE"
            return result
        data = json.loads(raw)
        if "header" in data:
            code = str(data["header"].get("code"))
            result["header_code"] = code if re.fullmatch(r"-?\d{1,8}", code) else None
            if code != "0":
                result["error"] = "RPC_STATUS"
                return result
        result.update(rpc_summary(method, data, selector))
        result["ok"] = True
    except TimeoutError:
        result["error"] = "TIMEOUT"
    except (OSError, http.client.HTTPException):
        result["error"] = "TRANSPORT"
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        result["error"] = "UNEXPECTED_REPLY"
    finally:
        if hasattr(signal, "setitimer"):
            signal.setitimer(signal.ITIMER_REAL, 0)
            signal.signal(signal.SIGALRM, previous)
        conn.close()
        result["elapsed_ms"] = round((time.monotonic() - start) * 1000, 1)
    return result


def tags_for(name, types):
    tags = [t.rsplit("/", 1)[1] for t in (SCAN, CLOUD) if t in types]
    for tag, pattern in (
        ("depth", "depth|disparity"),
        ("localization", r"localiz|/loc/|odomet|/odom\b|/amcl_pose|/mapping/state|estimate_pose"),
        ("tf", r"^/tf(?:_static)?$|TFMessage"),
        ("bms", "bms|battery"),
        ("estop", "e_?stop|emergency|urgent_stop"),
        ("motion_player", r"/motion/player/|emoticon|motion_player|gesture|guesture|dance"),
    ):
        if re.search(pattern, name, re.I) or any(re.search(pattern, t, re.I) for t in types):
            tags.append(tag)
    return tags


def execution_metadata(services):
    selected = []
    for name, types in services:
        if not identifier(name):
            continue
        if re.search(r"MotionCommandService/|Rc(?:Emoticon|Motion)PlayerService/(?:Player|Get)|"
                     r"MotionControlMotionService/(?:Play|Select|Get|SetHand|Stop|Pause|Resume)|"
                     r"MotionControlActionService/|motion_5Fplayer/|ResourceService/Get(?:Emoticon|Motion)|"
                     r"SLAMGetCurrent|ExpressionService/|EmoticonService/|GestureService/", name):
            selected.append({"service": name, "types": [t for t in types if identifier(t)]})
    return selected


def request_metadata():
    """Verify a few named protobuf fields in installed AimDK type descriptors.

    This does not load a library, read resource files or invoke a player.
    ResourceService IDs and player IDs have not been proven interchangeable.
    """
    requests = (
        ("remote_player", "RcPlayerMotionRequest", {"motion_id": (2, 13)}),
        ("remote_player", "RcPlayerEmoticonRequest", {"emoticon_id": (2, 13), "is_need_data": (3, 8)}),
        ("motion_control_motion_dance", "MotionControlDanceTypeRequest",
         {"dance_name": (2, 9), "disable_walk_after_dance": (3, 8)}),
        ("motion_control_motion_dance", "MotionControlPlayMotionRequest", {"motion_name": (2, 9)}),
    )
    confirmed = {}
    for library, message, fields in requests:
        path = Path("/opt/agibot/bin") / f"libaimdk_protocol_{library}_type_support.so"
        try:
            data = path.read_bytes()
        except OSError:
            continue
        # These descriptor names, field numbers and wire types fit a one-byte varint.
        prefix = b"\n" + bytes([len(message)]) + message.encode()
        start = data.find(prefix)
        if start < 0:
            continue
        section = data[start + len(prefix):start + len(prefix) + 512]
        section = re.split(rb"\n.[A-Z][A-Za-z0-9_]{2,64}\x12", section, 1, flags=re.S)[0]
        for name, (number, kind) in fields.items():
            mark = b"\n" + bytes([len(name)]) + name.encode() + bytes([24, number, 32, 1, 40, kind])
            if mark in section:
                confirmed.setdefault(message, {})[name] = {13: "uint32", 8: "bool", 9: "string"}[kind]
    return confirmed


def protobuf_fields(raw):
    """Read wire values only for the two A3 V3.3 safety envelopes, no SDK."""
    if len(raw) > 65536:
        raise ValueError
    pos = 0

    def varint():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            byte = raw[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError

    fields = collections.defaultdict(list)
    while pos < len(raw):
        number, wire = divmod(varint(), 8)
        if number == 0 or wire not in (0, 1, 2, 5):
            raise ValueError
        if wire == 0:
            value = varint()
        else:
            size = varint() if wire == 2 else {1: 8, 5: 4}[wire]
            if pos + size > len(raw):
                raise ValueError
            value = raw[pos:pos + size]
            pos += size
        fields[number].append(value)
    return fields


def safety_sample(name, raw):
    """Field numbers verified against HDU hal_bms/hal_state channel descriptors."""
    outer = protobuf_fields(raw)
    header = protobuf_fields(outer[1][0])
    stamp = protobuf_fields(header[2][0])
    ms = stamp.get(3, [0])[0] or stamp.get(1, [0])[0] * 1000 + stamp.get(2, [0])[0] // 1_000_000
    details = {"frame_id": identifier(header.get(3, [b""])[0].decode("ascii"))}
    if name.endswith("BmsStateChannel"):
        charges = []
        for pack in outer[3][:2]:
            fields = protobuf_fields(pack)
            charge = struct.unpack("<f", fields[7][0])[0] if 7 in fields else None
            charges.append(round(charge, 1) if charge is not None and 0 <= charge <= 100 else None)
        details["battery_pct"] = charges or None
    elif name.endswith("EmergencyStateChannel"):
        flags = protobuf_fields(outer[2][0])
        for key, field in (("active", 1), ("wired_stop", 19), ("wireless_stop", 20), ("software_stop", 21)):
            value = flags.get(field, [0])[0]  # proto3 scalar defaults
            details[key] = bool(value) if value in (0, 1) else None
    return ms, details


def cloud_xyz(message, *, sparse=False):
    fields = {f.name: f for f in message.fields if f.name in ("x", "y", "z")}
    if (len(fields) != 3 or sum(f.name in fields for f in message.fields) != 3
            or message.height <= 0 or message.width <= 0):
        return
    if (message.row_step < message.width * message.point_step
            or len(message.data) != message.row_step * message.height):
        return
    endian = ">" if message.is_bigendian else "<"
    readers = []
    for key in "xyz":
        field = fields[key]
        if field.datatype not in (7, 8) or field.count != 1:
            return
        reader = struct.Struct(endian + ("f" if field.datatype == 7 else "d"))
        if field.offset < 0 or field.offset + reader.size > message.point_step:
            return
        readers.append((reader, field.offset))
    spans = sorted((offset, offset + reader.size) for reader, offset in readers)
    if any(a[1] > b[0] for a, b in zip(spans, spans[1:])):
        return
    total = message.width * message.height
    for index in range(0, total, max(1, total // 256) if sparse else 1):
        row, col = divmod(index, message.width)
        base = row * message.row_step + col * message.point_step
        x, y, z = (reader.unpack_from(message.data, base + offset)[0] for reader, offset in readers)
        if all(map(math.isfinite, (x, y, z))):
            yield x, y, z


def valid_geometry(message, kind):
    """Evidence of usable ranges only. No clearance verdict or stored XYZ."""
    if kind == SCAN:
        return any(math.isfinite(r) and r > .35 and message.range_min <= r <= message.range_max
                   for r in message.ranges) and message.range_max >= 2
    return any(math.hypot(x, y) > .35 for x, y, _ in cloud_xyz(message, sparse=True))


class StaticCloud:
    """Pool finite Z values over fresh advancing frames. Never export XYZ or poses."""

    def __init__(self):
        self.frames = []
        self.heights = []
        self.last_stamp = 0
        self.speeds = []

    def odometry(self, message):
        age = time.time_ns() // 1_000_000 - stamp_ms(message.header)
        if message.header.frame_id == "map" and 0 <= age <= 500:
            twist = message.twist.twist
            speeds = tuple(math.hypot(v.x, v.y, v.z) for v in (twist.linear, twist.angular))
            if all(map(math.isfinite, speeds)):
                self.speeds.append(speeds)

    def receive(self, message):
        stamp = stamp_ms(message.header)
        age = time.time_ns() // 1_000_000 - stamp
        if (message.header.frame_id != "pelvis_link" or stamp <= self.last_stamp
                or not 0 <= age <= 500 or len(self.frames) >= 10):
            return
        count, nearest = 0, math.inf
        before = len(self.heights)
        for x, y, z in cloud_xyz(message):
            self.heights.append(z)
            if .1 <= z <= 2:
                r = math.hypot(x, y)
                if math.isfinite(r) and r > .35:
                    count += 1
                    nearest = min(nearest, r)
        if len(self.heights) > before:
            self.last_stamp = stamp
            self.frames.append({"points": message.width * message.height, "source_age_ms": age,
                                "filtered_points": count, "min_obstacle_m": round(nearest, 5) if count else None})

    def summary(self):
        z = sorted(self.heights)
        distances = [row["min_obstacle_m"] for row in self.frames if row["filtered_points"]]
        maxima = [max(values) for values in zip(*self.speeds)]
        return {"topic": PRIMARY[0], "frame_id": "pelvis_link" if self.frames else None,
                "frames": self.frames, "frame_count": len(self.frames), "finite_xyz_count": len(z),
                "z_m": {key: round(z[round((len(z) - 1) * p / 100)], 5) for key, p in
                        (("min", 0), ("p01", 1), ("p05", 5), ("p25", 25), ("p50", 50),
                         ("p75", 75), ("p95", 95), ("p99", 99), ("max", 100))} if z else None,
                "filter": "XY hypot > 0.35 m, 0.1 <= z <= 2.0 m; pooled finite XYZ, nearest-index quantiles",
                "min_obstacle_m": min(distances, default=None),
                "odometry_samples": len(self.speeds),
                "max_linear_m_s": maxima[0] if maxima else None,
                "max_angular_rad_s": maxima[1] if maxima else None,
                "stationary": (maxima[0] <= .02 and maxima[1] <= .05) if maxima else None}


def stamp_ms(header):
    return header.stamp.sec * 1000 + header.stamp.nanosec // 1_000_000


def tf_chain(edges, target, now_ms):
    graph = collections.defaultdict(list)
    for (parent, child), stamp in edges.items():
        graph[parent].append((child, stamp))
        graph[child].append((parent, stamp))
    pending = collections.deque([(["map"], [])])
    visited = {"map"}
    while pending:
        path, ages = pending.popleft()
        if path[-1] == target:
            return {"observed": True, "frames": path, "oldest_dynamic_age_ms": max(ages, default=None),
                    "fresh": bool(ages) and all(0 <= age <= 500 for age in ages)}
        for child, stamp in graph[path[-1]]:
            if child not in visited:
                visited.add(child)
                pending.append((path + [child], ages + ([] if stamp is None else [now_ms - stamp])))
    return {"observed": False}


class Sample:
    def __init__(self, topic, kind, edges):
        self.topic, self.kind, self.edges = topic, kind, edges
        self.first = self.last = self.stamp = self.first_stamp = None
        self.count = self.errors = 0
        self.details = {}

    def receive(self, msg):
        now = time.monotonic()
        self.count += 1
        self.first = self.first or now
        self.last = now
        self.stamp = None
        self.details = {}
        try:
            if self.kind == "tf2_msgs/msg/TFMessage":
                for tf in msg.transforms:
                    a, b = identifier(tf.header.frame_id), identifier(tf.child_frame_id)
                    if a and b:
                        self.edges[a, b] = None if self.topic == "/tf_static" else stamp_ms(tf.header)
            elif self.kind == WRAPPER:
                if msg.serialization_type != "pb" or not 0 < len(msg.data) <= 65536:
                    raise ValueError
                raw = b"".join(msg.data) if isinstance(msg.data[0], bytes) else bytes(msg.data)
                self.stamp, self.details = safety_sample(self.topic, raw)
            elif hasattr(msg, "header"):
                self.stamp = stamp_ms(msg.header)
                self.details["frame_id"] = identifier(msg.header.frame_id)
                if hasattr(msg, "child_frame_id"):
                    self.details["child_frame_id"] = identifier(msg.child_frame_id)
                if self.kind in (CLOUD, SCAN):
                    self.details["valid_geometry"] = valid_geometry(msg, self.kind)
            if self.stamp and self.first_stamp is None:
                self.first_stamp = self.stamp
        except (ValueError, TypeError, AttributeError, IndexError, KeyError, struct.error, OverflowError):
            self.errors += 1
            self.stamp = None
            self.details = {}

    def summary(self, end, now_ms):
        hz = (self.count - 1) / (self.last - self.first) if self.count > 1 and self.last > self.first else None
        return {"count": self.count, "hz": round(hz, 2) if hz else None,
                "receipt_age_ms": round((end - self.last) * 1000) if self.last else None,
                "source_age_ms": now_ms - self.stamp if self.stamp else None,
                "stamp_advanced": bool(self.stamp and self.first_stamp and self.stamp > self.first_stamp),
                "decode_errors": self.errors, **self.details}


def clearance_candidates(topics):
    candidates = []
    for topic in topics:
        sample = topic.get("sample", {})
        age = sample.get("source_age_ms")
        if (not set(topic["types"]).intersection((SCAN, CLOUD)) or not sample.get("valid_geometry")
                or not sample.get("stamp_advanced") or sample.get("decode_errors")
                or age is None or not 0 <= age <= 500 or sample.get("frame_id") not in ROBOT_FRAMES):
            continue
        if not (topic["name"].startswith(("/hal/", "/perception/")) or SCAN in topic["types"]):
            continue
        if re.search("debug|/dbg|pedestrian|ped_follow|map|exploration|prediction", topic["name"]):
            continue
        candidates.append(topic["name"])
    return sorted(candidates, key=lambda name: PRIMARY.index(name) if name in PRIMARY else len(PRIMARY))


def sample_group(ros, node, group, duration, edges):
    qos = importlib.import_module("rclpy.qos")
    active = []
    try:
        for topic in group:
            name, kind = topic["name"], topic["types"][0]
            try:
                package, _, message = kind.split("/")
                cls = getattr(importlib.import_module(package + ".msg"), message)
                profile = qos.QoSProfile(depth=60 if name.startswith("/tf") else 2,
                                         reliability=qos.ReliabilityPolicy.BEST_EFFORT)
                if name == "/tf_static":
                    profile.durability = qos.DurabilityPolicy.TRANSIENT_LOCAL
                    profile.reliability = qos.ReliabilityPolicy.RELIABLE
                sample = Sample(name, kind, edges)
                sub = node.create_subscription(cls, name, sample.receive, profile)
                active.append((sub, topic, sample))
            except Exception:
                topic["sample_error"] = "SUBSCRIPTION_UNAVAILABLE"
        until = time.monotonic() + duration
        while active and time.monotonic() < until:
            ros.spin_once(node, timeout_sec=.04)
        end, now_ms = time.monotonic(), time.time_ns() // 1_000_000
        for _, topic, sample in active:
            topic["sample"] = sample.summary(end, now_ms)
            topic["sample"]["window_s"] = duration
    finally:
        for sub, _, _ in active:
            node.destroy_subscription(sub)


def observe_ros(ros, node, report):
    time.sleep(4)
    report["service_metadata_only"] = execution_metadata(node.get_service_names_and_types())
    groups = collections.defaultdict(list)
    supported = {CLOUD, SCAN, WRAPPER, "nav_msgs/msg/Odometry", "nav_msgs/msg/Path",
                 "sensor_msgs/msg/Image", "sensor_msgs/msg/CompressedImage", "sensor_msgs/msg/BatteryState",
                 "tf2_msgs/msg/TFMessage", "std_msgs/msg/String", "std_msgs/msg/Bool"}
    for name, types in sorted(node.get_topic_names_and_types()):
        if not identifier(name) or not all(identifier(t) for t in types):
            report["withheld_topics"] += 1
            continue
        topic = {"name": name, "types": types}
        report["topics"].append(topic)
        tags = tags_for(name, types)
        if not tags:
            continue
        topic["tags"] = tags
        topic["publishers"] = node.count_publishers(name)
        if topic["publishers"] == 0:
            topic["sample_skipped"] = "NO_PUBLISHER"
        elif (len(types) != 1 or types[0] not in supported
              or WRAPPER in types and not name.endswith(("BmsStateChannel", "EmergencyStateChannel"))):
            topic["sample_skipped"] = "METADATA_ONLY"
        elif name in PRIMARY or set(tags).intersection(("bms", "estop", "tf", "LaserScan")):
            groups["primary"].append(topic)
        elif re.search(r"^/(exploration|semantic_mapping|reloc)/|/ped_follow/|map_global|pcl_global", name):
            topic["sample_skipped"] = "MAP_PLANNER_OR_TRACKING_DEBUG"
        else:
            groups["secondary"].append(topic)
    edges = {}
    # Match the primary sensors together before cycling through debug subscriptions.
    sample_group(ros, node, groups["primary"], 5.0, edges)
    now = time.time_ns() // 1_000_000
    report["tf_from_map"] = {frame: tf_chain(edges, frame, now) for frame in ROBOT_FRAMES}
    report["primary_window_end_utc"] = datetime.datetime.fromtimestamp(
        now / 1000, datetime.timezone.utc).isoformat(timespec="milliseconds")
    report["discovery_complete"] = bool(groups["primary"])
    # Keep image/cloud traffic bounded. Never retain images, paths, poses or raw messages.
    for i in range(0, len(groups["secondary"]), 5):
        sample_group(ros, node, groups["secondary"][i:i + 5], 2.0, edges)
    report["topic_counts"] = {}
    for tag in ("LaserScan", "PointCloud2", "depth", "localization", "tf", "bms", "estop"):
        rows = [t for t in report["topics"] if tag in t.get("tags", [])]
        report["topic_counts"][tag] = {
            "listed": len(rows), "subscribed": sum("sample" in t for t in rows),
            "received": sum(bool(t.get("sample", {}).get("count")) for t in rows),
        }


def observe_players_and_cloud(ros, node, report):
    from nav_msgs.msg import Odometry
    from rclpy.qos import qos_profile_sensor_data
    from sensor_msgs.msg import PointCloud2

    sample = StaticCloud()
    node.create_subscription(PointCloud2, PRIMARY[0], sample.receive, qos_profile_sensor_data)
    node.create_subscription(Odometry, "/slam/localization/odometry", sample.odometry, qos_profile_sensor_data)
    start = time.monotonic()
    while time.monotonic() - start < 7:
        ros.spin_once(node, timeout_sec=.05)
        if len(sample.frames) >= 10 and sample.speeds and time.monotonic() - start >= 4:
            break
    report["static_cloud"] = sample.summary()
    report["service_metadata_only"] = [
        row for row in execution_metadata(node.get_service_names_and_types())
        if "RcEmoticonPlayerService/" in row["service"] or "RcMotionPlayerService/" in row["service"]]
    report["discovery_complete"] = bool(sample.frames and report["service_metadata_only"])


def ros_probe(env, *, supplement=False):
    report = {"discovery_complete": False}
    if not supplement:
        report.update(topics=[], withheld_topics=0,
                      sampling="Observed receipt Hz. Ages at end of each topic's observation window on HDU.",
                      tf_method="Observed TF edges in either direction, no pose or coordinates retained.")
    env["rclpy"] = False
    context = node = None
    try:
        # Inspect only the preinstalled HDU ROS target. No import on PC, SDK,
        # pip packages, ROS CLI daemon, logging backend or persistent settings.
        ros = importlib.import_module("rclpy")
        env["rclpy"] = callable(ros.spin_once)
        context = ros.get_default_context()
        context.init(args=[], initialize_logging=False)
        node = ros.create_node("m10_hdu_read_only_probe", enable_rosout=False, start_parameter_services=False)
        if supplement:
            observe_players_and_cloud(ros, node, report)
        else:
            observe_ros(ros, node, report)
    except Exception:
        report["error"] = "ROS_OBSERVATION_FAILED" if env["rclpy"] else "RCLPY_UNAVAILABLE"
    finally:
        if node is not None:
            node.destroy_node()
        if context is not None and context.ok():
            context.shutdown()
    return report


def hdu_survey(*, supplement=False):
    env = environment()
    if supplement:
        ports = env.get("hdu_http_listen", [])
        rpc = [query(method, port=p) for p in ports for method in PLAYER_LISTS]
        ros = ros_probe(env, supplement=True)
        wrappers = {row["service"] for row in ros.get("service_metadata_only", [])
                    if "ros2_plugin_proto/srv/RosRpcWrapper" in row["types"]}
        transports = {
            name: {"http_endpoints": [r["endpoint"] for r in rpc if r["ok"] and r["path"].endswith("." + name)],
                   "ros_rpc_wrapper_listed": "/aimdk_2Eprotocol_2E" + name in wrappers}
            for name in PLAYER_LISTS}
        return {"observed_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
                "http_scope": "V3.3 HDU HTTP entries listening on 10.42.10.10 or wildcard; Get lists only. "
                              "No ROS service calls, playback or coverage verification.",
                "http_ports": ports, "transports": transports, "rpc": rpc, "ros2": ros,
                "execution_verified": False, "motion_authorized": False}
    rpc = [query(method, selector) for method in QUERIES
           for selector in (RESOURCE_TYPES if method == RESOURCE else (None,))]
    ros = ros_probe(env)
    candidates = clearance_candidates(ros["topics"]) if ros["discovery_complete"] else []
    return {"observed_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
            "environment": env, "ros2": ros, "rpc": rpc, "rpc_timeout_seconds": RPC_TIMEOUT,
            "aimdk_request_fields_observed": request_metadata(),
            "execution_verified": False,
            "resource_scope": "IDs scoped by resource_type and style. Gesture labels are candidates. "
                              "Player ID equivalence and physical directions are unverified. "
                              "Dance catalogue names are not numeric resource IDs.",
            "clearance_2m_ready": bool(candidates), "clearance_2m_candidates": candidates,
            "clearance_scope": "Source availability only. Advancing timestamps, age 0..500 ms, "
                               "robot frame and finite returns outside 0.35 m. No Z band or coverage "
                               "validated. No assertion of 2 m free space or permission to move.",
            "motion_authorized": False}


def via_ssh(source, *, supplement=False):
    for index, target in enumerate(TARGETS):
        command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
                   "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
                   "-o", "ClearAllForwardings=yes", "-o", "ForwardAgent=no",
                   target, REMOTE + (" --supplement" if supplement else "")]
        try:
            run = subprocess.run(command, input=source, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=120, check=False)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if run.returncode != 0:
            continue
        for line in reversed(run.stdout.splitlines()):
            if line.startswith(MARKER):
                try:
                    report = json.loads(line[len(MARKER):])
                    if isinstance(report, dict) and report.get("motion_authorized") is False:
                        report["ssh"] = "alias" if index == 0 else "direct"
                        return report
                except (ValueError, RecursionError):
                    break
    raise RuntimeError("No HDU report received via SSH. Existing report preserved.")


def main(supplement=False):
    source = Path(__file__).resolve()
    destination = source.parents[3] / "runtime" / "reports" / "m10-hdu-probe.json"
    report = json.loads(destination.read_bytes()) if supplement else {}
    result = via_ssh(source.read_bytes(), supplement=supplement)
    if supplement:
        if not result.get("rpc") or not result["ros2"]["discovery_complete"]:
            raise RuntimeError("Supplement incomplete. Existing report preserved.")
        report["player_cloud_supplement"] = result
        print("Player list HTTP matches =", sum(row["ok"] for row in result["rpc"]),
              "cloud frames =", result["ros2"]["static_cloud"]["frame_count"])
    else:
        report = result
    text = json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)
    destination.write_text(text + "\n", encoding="utf-8", newline="\n")
    print("HDU report saved. Topics =", len(report["ros2"]["topics"]),
          "clearance_2m_ready =", report["clearance_2m_ready"])
    return 0 if report["ros2"]["discovery_complete"] else 2


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--supplement", action="store_true", help="only check player lists and static body cloud")
    args = parser.parse_args()
    if __file__ == "<stdin>":
        print(MARKER.decode() + json.dumps(hdu_survey(supplement=args.supplement),
                                           allow_nan=False, separators=(",", ":")))
    else:
        sys.exit(main(args.supplement))
