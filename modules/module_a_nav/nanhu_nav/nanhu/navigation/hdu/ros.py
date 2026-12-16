"""Lazy imports for the preinstalled AimDK Python environment on an authorized HDU."""

import importlib
import importlib.metadata as metadata
import os
import platform
import re
import sys
from threading import Thread

from ... import telemetry
from ..model import require
from .feed import MAP_SCOPES, projection
from .wire import millis


MESSAGES = {telemetry.BMS_TOPIC: "BmsStateChannel", telemetry.EMERGENCY_TOPIC: "EmergencyStateChannel"}


def message_types():
    distribution = metadata.distribution("aimdk-proto")
    found = {}
    for entry in distribution.files or ():
        name = str(entry)
        if not re.fullmatch(r"aimdk/protocol/(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+_pb2\.py", name):
            continue
        source = entry.locate().read_bytes()
        for topic, expected in MESSAGES.items():
            if expected.encode() not in source:
                continue
            module = importlib.import_module(name[:-3].replace("/", "."))
            kind = getattr(module, expected, None)
            if kind is not None and kind.DESCRIPTOR.full_name == "aimdk.protocol." + expected:
                found[topic] = kind
        if len(found) == len(MESSAGES):
            break
    require(found.keys() == MESSAGES.keys(), "未匹配到电池和急停协议绑定")
    return found


def _protobuf():
    try:
        version = metadata.version("protobuf")
    except metadata.PackageNotFoundError:
        return None, "当前 Python 缺少 protobuf，请使用配套的 RK3588 Python 环境"
    if not isinstance(version, str) or not re.fullmatch(r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}", version):
        return None, "无法核对 protobuf 正式版版本号"
    if importlib.import_module("google.protobuf").__version__ != version:
        return version, "protobuf 实际加载版本与安装记录不一致，请检查 Python 搜索路径"
    major, minor, _ = map(int, version.split("."))
    if major != 6 or minor < 31:
        return version, "请使用配套的 protobuf 6.31 至 7 之前的版本"
    return version, None


def doctor(*, scope=None):
    require(scope is None or scope in MAP_SCOPES, "未知检查范围")
    checks = {
        "python_3_10": sys.version_info >= (3, 10),
        "linux_arm64": sys.platform == "linux" and platform.machine() in ("aarch64", "arm64"),
    }
    hints = {
        "python_3_10": "需要 Python 3.10 或更高版本",
        "linux_arm64": "请在 HDU 的 Linux ARM64 环境检查",
        "ros_jazzy": "请先加载 ROS 2 Jazzy 环境",
        "super_client": "请在当前会话设置 ROS_SUPER_CLIENT=1",
        "rclpy": "核对 ROS 2 Jazzy 与解释器版本",
        "tf2_ros": "核对 Jazzy 的 tf2_ros 环境",
        "ros2_plugin_proto.msg": "请加载 ros2_plugin_proto 的 local_setup.bash",
        "google.protobuf.json_format": "当前 Python 无法加载 protobuf 的 MessageToDict",
        "aimdk_bindings": "无法加载电池和急停绑定，请核对配套的协议包和 protobuf",
    }
    modules = []
    if scope != "map-only":
        checks["ros_jazzy"] = os.getenv("ROS_DISTRO") == "jazzy"
        checks["super_client"] = os.getenv("ROS_SUPER_CLIENT") == "1"
        modules.extend([("rclpy", "spin_once"), ("tf2_ros", "TransformListener")])
    if scope is None:
        modules.extend([("ros2_plugin_proto.msg", "RosMsgWrapper"), ("google.protobuf.json_format", "MessageToDict")])
    for module, symbol in modules:
        try:
            value = getattr(importlib.import_module(module), symbol)
            if module == "ros2_plugin_proto.msg":
                hints[module] = "ROS 消息本地类型支持加载失败，请核对 Jazzy 和原厂动态库环境"
                importlib.import_module("rclpy.type_support").check_for_type_support(value)
            checks[module] = value is not None
        except Exception:
            checks[module] = False
    if scope:
        issues = {key: hints[key] for key, passed in checks.items() if not passed}
        return {"passed": not issues, "scope": scope, "checks": checks, "issues": issues,
                "motion_authorized": False}
    try:
        version, error = _protobuf()
    except Exception:
        version, error = None, "无法加载 protobuf，请检查解释器及配套运行环境"
    checks["protobuf_6_31"] = error is None
    hints["protobuf_6_31"] = error
    try:
        checks["aimdk_bindings"] = bool(message_types())
    except metadata.PackageNotFoundError as exc:
        checks["aimdk_bindings"] = False
        if exc.name == "aimdk-proto":
            hints["aimdk_bindings"] = "当前 Python 缺少 aimdk-proto，请使用匹配的官方 RK3588 环境"
    except Exception:
        checks["aimdk_bindings"] = False
    issues = {key: hints[key] for key, passed in checks.items() if not passed}
    return {"passed": not issues, "checks": checks, "issues": issues,
            "protobuf_version": version, "motion_authorized": False}


def decode(wrapper, kind, to_dict):
    require(wrapper.serialization_type == "pb" and 0 < len(wrapper.data) <= 65536, "无效消息封装")
    raw = b"".join(wrapper.data) if isinstance(wrapper.data[0], bytes) else bytes(wrapper.data)
    require(len(raw) <= 65536, "消息体过长")
    message = kind()
    message.ParseFromString(raw)
    return to_dict(message, preserving_proto_field_name=True)


def _subscribe_safety(node, feed):
    from google.protobuf.json_format import MessageToDict
    from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy
    from ros2_plugin_proto.msg import RosMsgWrapper

    qos = QoSProfile(history=HistoryPolicy.KEEP_LAST, depth=10, reliability=ReliabilityPolicy.BEST_EFFORT)

    def subscribe(topic, kind):
        def receive(message):
            received = millis()
            try:
                value = decode(message, kind, MessageToDict)
            except Exception:
                feed.invalidate("bms" if topic == telemetry.BMS_TOPIC else "emergency")
                return
            feed.put(topic, value, received)

        return node.create_subscription(RosMsgWrapper, topic, receive, qos)

    return [subscribe(topic, kind) for topic, kind in message_types().items()]


def consume(feed, stop, *, tf_only=False):
    import rclpy
    from rclpy.time import Time
    from tf2_ros import Buffer, TransformException, TransformListener

    rclpy.init(args=[])
    node = rclpy.create_node("nanhu_navigation_observer")
    try:
        buffer = Buffer()
        listener = TransformListener(buffer, node)
        subscriptions = [] if tf_only else _subscribe_safety(node, feed)
        last = last_tf = 0
        while rclpy.ok() and not stop.is_set():
            rclpy.spin_once(node, timeout_sec=.05)
            if millis() - last < 50:
                continue
            last = millis()
            try:
                pose = buffer.lookup_transform("map", feed.tf_frame, Time())
                require(pose.header.frame_id == "map" and pose.child_frame_id == feed.tf_frame, "定位坐标系不匹配")
                stamp = pose.header.stamp.sec * 1000 + pose.header.stamp.nanosec // 1_000_000
                clock = node.get_clock().now().nanoseconds // 1_000_000
                offset = pose.transform.translation
                rotation = pose.transform.rotation
                coords = projection(offset.x, offset.y, (rotation.x, rotation.y, rotation.z, rotation.w), stamp, clock)
                if stamp < last_tf:
                    feed.invalidate("position")
                if stamp > last_tf:
                    feed.position(*coords, last - (clock - stamp))
                    last_tf = stamp
            except (TransformException, ValueError):
                feed.invalidate("position")
        for subscription in subscriptions:
            node.destroy_subscription(subscription)
        listener.unregister()
    finally:
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


def start_ros(feed, stop, *, tf_only=False):
    def watch():
        try:
            consume(feed, stop, tf_only=tf_only)
        finally:
            feed.invalidate("position")
            if not tf_only:
                feed.invalidate("bms")
                feed.invalidate("emergency")
            if not stop.is_set():
                feed.invalidate("ros.stopped")

    worker = Thread(target=watch, name="nanhu-telemetry", daemon=True)
    worker.start()
    return worker
