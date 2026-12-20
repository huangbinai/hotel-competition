"""One HDU diagnostic window. Streamed over stdin, no installation or listener service."""

import hashlib
from contextlib import contextmanager
from functools import partial
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import time


KIT_DIGEST = "9286cbb2d3dc5245a69192b960bc7e8581a5933ec04eb6d9ff6f58547db18df7"
QUERIES = {
    "motion": (56322, "/rpc/aimdk.protocol.MotionControlActionService/GetAction"),
    "alerts": (50587, "/rpc/aimdk.protocol.HDSService/GetAlertList"),
}


def query(kind):
    port, path = QUERIES[kind]
    conn = HTTPConnection("10.42.10.12", port, timeout=1.5)
    try:
        conn.request("POST", path, b"{}", {"Content-Type": "application/json"})
        reply = conn.getresponse()
        body = reply.read(65537)
        if reply.status != 200 or len(body) > 65536:
            return {}
        value = json.loads(body)
        return value if type(value) is dict else {}
    except (HTTPException, OSError, ValueError):
        return {}
    finally:
        conn.close()


def guard():
    motion, alerts = query("motion"), query("alerts")
    info = motion.get("info", {})
    passive = (motion.get("header", {}).get("code") == "0"
               and info.get("current_action") == "MotionControlAction_PASSIVE"
               and info.get("status") == "MotionControlActionStatus_RUNNING")
    items = alerts.get("data", {}).get("alerts")
    code_ok = "header" not in alerts or alerts["header"].get("code") == "0"
    return {"passive_running": passive, "alerts": len(items) if code_ok and type(items) is list else None}


def millis():
    return time.monotonic_ns() // 1000000


class Window:
    def __init__(self):
        self.pending = [None, None]
        self.counts = [0, 0]
        self.ages = [[], []]
        self.frames = []
        self.ticks = []

    def receive(self, channel, message):
        if message.serialization_type != "pb" or not 0 < len(message.data) <= 65536:
            raise ValueError("envelope")
        data = message.data
        raw = b"".join(data) if isinstance(data[0], bytes) else bytes(data)
        if not 0 < len(raw) <= 65536:
            raise ValueError("payload")
        self.pending[channel] = (millis(), raw)
        self.counts[channel] += 1

    def take(self, now):
        if self.ticks and not 400 <= now - self.ticks[-1] <= 750:
            raise ValueError("cadence")
        pair = []
        for channel, entry in enumerate(self.pending):
            if entry is None or not 0 <= now - entry[0] <= 1000:
                raise ValueError("missing or stale")
            self.ages[channel].append(now - entry[0])
            pair.append(entry[1].hex())
        self.pending = [None, None]  # Never credit the same callback twice.
        self.ticks.append(now)
        self.frames.append(pair)


def transform_age(transform, frame, now, latest, projection):
    """Only an age may cross the HDU boundary. Keep the last source stamp on gaps."""
    if transform.header.frame_id != "map" or transform.child_frame_id != frame:
        return None
    stamp = transform.header.stamp
    if not 0 <= stamp.nanosec < 1000000000:
        return None
    source = stamp.sec * 1000 + stamp.nanosec // 1000000
    if source <= latest.get(frame, 0):
        return None
    p, q = transform.transform.translation, transform.transform.rotation
    projection(p.x, p.y, (q.x, q.y, q.z, q.w), source, now)
    latest[frame] = source
    return now - source


def tf_reader(node):
    from nanhu.navigation.hdu.feed import projection
    from rclpy.time import Time
    from tf2_ros import Buffer, TransformException, TransformListener

    buffer, latest = Buffer(), {}
    listener = TransformListener(buffer, node, spin_thread=False)

    def sample():
        result = {}
        for name in ("base_link", "pelvis_link"):
            try:
                transform = buffer.lookup_transform("map", name, Time())
                now = node.get_clock().now().nanoseconds // 1000000
                result[name] = transform_age(transform, name, now, latest, projection)
            except (TransformException, ValueError):
                result[name] = None
        return result

    return sample, listener


def collect(topics, on_sample=None):
    import rclpy
    from rclpy.qos import HistoryPolicy, QoSProfile, ReliabilityPolicy
    from ros2_plugin_proto.msg import RosMsgWrapper

    window = Window()
    rclpy.init(args=["--ros-args", "--disable-rosout-logs", "--disable-external-lib-logs"])
    node = listener = None
    try:
        node = rclpy.create_node("nanhu_readonly_battery_window", enable_rosout=False,
                                 start_parameter_services=False)
        qos = QoSProfile(history=HistoryPolicy.KEEP_LAST, depth=10, reliability=ReliabilityPolicy.BEST_EFFORT)
        for index, topic in enumerate(topics):
            node.create_subscription(RosMsgWrapper, topic, partial(window.receive, index), qos)
        if on_sample:
            sample_tf, listener = tf_reader(node)
        start = millis()
        due = start + 3000
        while rclpy.ok() and millis() - start < 14500 and len(window.frames) < 20:
            rclpy.spin_once(node, timeout_sec=.02)
            now = millis()
            if now >= due:
                if any(node.count_publishers(topic) != 1 for topic in topics):
                    raise ValueError("ambiguous source")
                window.take(now)
                if on_sample:
                    on_sample(window, sample_tf())
                due += 500
        if len(window.frames) != 20:
            raise ValueError("short window")
    finally:
        if listener is not None:
            listener.unregister()
        if node is not None:
            node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()
    return window


def decoder_command(source, telemetry, stream):
    # Keep vendor shared libraries out of the ROS process.
    env = os.environ.copy()
    env["LD_LIBRARY_PATH"] = "/agibot/software/v0/bin:" + env.get("LD_LIBRARY_PATH", "")
    code = source + f"\ndecode({telemetry.STOP_FLAGS!r}, {telemetry.ALARM_FLAGS!r}, stream={stream!r})\n"
    return ["/usr/bin/python3", "-s", "-B", "-c", code], env


def decode_window(source, frames, telemetry):
    command, env = decoder_command(source, telemetry, False)
    child = subprocess.run(command, cwd="/", env=env,
                           input=json.dumps(frames).encode(), capture_output=True, timeout=5)
    if child.returncode or len(child.stdout) > 65536:
        raise ValueError("decoder failed")
    return json.loads(child.stdout)


@contextmanager
def streaming_decoder(source, telemetry, before):
    command, env = decoder_command(source, telemetry, True)
    with subprocess.Popen(command, cwd="/", env=env, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as child:
        def read(timeout):
            if not select.select([child.stdout], [], [], timeout)[0]:
                raise ValueError("decoder timeout")
            line = child.stdout.readline(4097)
            if not line.endswith(b"\n") or len(line) > 4096:
                raise ValueError("decoder response")
            return line

        def send(window, tf):
            child.stdin.write(json.dumps(window.frames[-1]).encode() + b"\n")
            child.stdin.flush()
            event = {"seq": len(window.ticks), "tick": window.ticks[-1], "before": before,
                     "ages": [row[-1] for row in window.ages], "counts": window.counts,
                     "tf": tf, "frame": json.loads(read(1))}
            print("NANHU_SAMPLE " + json.dumps(event, allow_nan=False), flush=True)

        try:
            if read(5) != b"READY\n":
                raise ValueError("decoder startup")
            yield send
            if child.wait(timeout=2):
                raise ValueError("decoder exit")
        finally:
            if child.poll() is None:
                child.kill()
                child.wait()


def observe(decoder, *, stream=False):
    kit = Path.home() / "Desktop/hotel-competition/modules/module_a_nav/nanhu_nav/hdu/readonly/nanhu-hdu-readonly.pyz"
    if hashlib.sha256(kit.read_bytes()).hexdigest() != KIT_DIGEST:
        return {"error": "kit"}
    sys.path.insert(0, str(kit))
    from nanhu import telemetry

    result = {"before": guard()}
    if result["before"] != {"passive_running": True, "alerts": 0}:
        return {**result, "error": "before"}
    started = millis()
    try:
        topics = (telemetry.BMS_TOPIC, telemetry.EMERGENCY_TOPIC)
        if stream:
            with streaming_decoder(decoder, telemetry, result["before"]) as send:
                window = collect(topics, send)
        else:
            window = collect(topics)
    except Exception:
        result["error"] = "window"
    finally:
        # Do not re-query either service within its five-second minimum period.
        if millis() - started >= 5100:
            result["after"] = guard()
    if "error" in result:
        return result
    if stream:
        return {**result, "counts": window.counts}
    result.update(counts=window.counts, ticks=window.ticks, ages=window.ages)
    try:
        result["frames"] = decode_window(decoder, window.frames, telemetry)
    except Exception:
        result["error"] = "decoder"
    return result


def emit(decoder, *, stream=False):
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    try:
        result = observe(decoder, stream=stream)
    except Exception:
        result = {"error": "environment"}
    print("NANHU_WINDOW " + json.dumps(result, allow_nan=False))
