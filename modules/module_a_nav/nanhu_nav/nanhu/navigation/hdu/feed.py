"""Separate source clocks for passive telemetry, management RPCs and map-frame positions."""

import math
from collections import deque
from threading import RLock

from ... import telemetry
from .. import model
from ..model import require


MAP_SCOPES = ("map-only", "map-tf")
DEFAULT_TF_FRAME = "base_link"
MAP_TF_FRAMES = (DEFAULT_TF_FRAME, "pelvis_link")
EDIT_ONLY = "scope.map_edit"


def projection(east, north, rotation, stamp, now):
    require(type(now) is int and type(stamp) is int and stamp > 0 and 0 <= now - stamp <= 500,
            "坐标系时间不同步")
    require(len(rotation) == 4 and all(model.number(value) for value in (east, north, *rotation))
            and abs(sum(value ** 2 for value in rotation) - 1) <= .001, "位姿或四元数异常")
    roll, pitch, vertical, scalar = rotation
    yaw = math.atan2(2 * (scalar * vertical + roll * pitch), 1 - 2 * (pitch ** 2 + vertical ** 2))
    return east, north, math.degrees(yaw)


class Feed:
    def __init__(self, *, demo=False, scope=None, tf_frame=DEFAULT_TF_FRAME, verified_trial_pelvis=False):
        require(scope is None or not demo and scope in MAP_SCOPES, "无效的只读模式")
        require(tf_frame == DEFAULT_TF_FRAME or scope == "map-tf" and tf_frame in MAP_TF_FRAMES,
                "仅地图定位模式可选择已核实的本体坐标系")
        require(type(verified_trial_pelvis) is bool and (not verified_trial_pelvis or not demo and scope is None),
                "试行坐标系仅可用于完整真机遥测。")
        self.tf_frame = "pelvis_link" if verified_trial_pelvis else tf_frame
        self.scope = scope
        self.demo = demo
        self.lock = RLock()
        self.frames = {}
        self.map_uuid = None
        self.doc = None
        self.key = ""
        self.fixes = deque(maxlen=128)
        self.failures = set()
        self.generation = 0

    def install(self, doc):
        digest = model.fingerprint(doc)
        with self.lock:
            if digest != self.key:
                self.fixes.clear()
                self.generation += 1
            self.key, self.doc = digest, doc
            self.failures.discard("map.snapshot")

    def invalidate(self, source):
        with self.lock:
            self.failures.add(source)
            self.frames.pop(telemetry.CHANNELS.get(source), None)
            if source in ("map", "map.snapshot"):
                self.doc, self.key = None, ""
                self.generation += 1
            if source in ("map", "map.snapshot", "position"):
                self.fixes.clear()

    def put(self, path, payload, received, *, map_uuid=None):
        with self.lock:
            if self.scope and path != telemetry.MAP_RPC:
                return
            source = next(name for name, channel in telemetry.CHANNELS.items() if channel == path)
            if (type(received) is not int or received < 0 or type(payload) is not dict
                    or received < self.frames.get(path, {}).get("received_ms", 0)):
                self.invalidate(source)
                return
            if source == "map":
                if self.doc and (self.map_uuid != map_uuid or telemetry._map_id(payload) != self.doc["map"]["id"]):
                    self.invalidate("map.snapshot")
                self.map_uuid = map_uuid
            self.frames[path] = {"received_ms": received, "payload": payload}
            self.failures.discard(source)

    def position(self, east, north, yaw, stamp):
        with self.lock:
            point = {"x": east, "y": north, "yaw": yaw}
            if not self.doc or self.scope == "map-only":
                return
            if not model.inside(self.doc["map"], point) or type(stamp) is not int or stamp < 0:
                self.invalidate("position")
                return
            if self.fixes and stamp <= self.fixes[-1][0]:
                return
            self.fixes.append((stamp, point))
            self.failures.discard("position")

    def _pose(self, now):
        if not self.fixes or not 0 <= now - self.fixes[-1][0] <= 500:
            return None, False
        end, latest = self.fixes[-1]
        previous = [pose for stamp, pose in self.fixes if 0 <= end - stamp <= 1500]
        stable = any(500 <= end - stamp <= 1500 for stamp, _ in self.fixes) and all(
            math.hypot(point["x"] - latest["x"], point["y"] - latest["y"]) <= .05
            and abs(math.remainder(point["yaw"] - latest["yaw"], 360)) <= 3 for point in previous)
        return latest.copy(), stable

    def report(self, now):
        with self.lock:
            status = telemetry.assess(self.frames, now_ms=now)
            ages = status["ages_ms"]
            missing = []
            if ages["emergency"] is not None and ages["emergency"] <= 1000:
                flags = self.frames[telemetry.EMERGENCY_TOPIC]["payload"].get("data")
                if isinstance(flags, dict):
                    missing = sorted({"active", "reason", *telemetry.STOP_FLAGS, *telemetry.ALARM_FLAGS} - flags.keys())
            blockers = sorted(self.failures)
            if self.scope:
                blockers.append(EDIT_ONLY)
            else:
                blockers.extend(item for item in status["unverified"] if item.startswith(("bms.", "emergency.")))

            def cached(name, decode):
                age = ages[name]
                frame = self.frames.get(telemetry.CHANNELS[name])
                value = decode(frame["payload"]) if age is not None and age <= 6500 and frame else None
                if value is None:
                    blockers.append(name + ".unavailable")
                return value

            identifier = cached("map", telemetry._map_id)
            action = None if self.scope else cached("action", telemetry._action)
            same = bool(self.doc and identifier == self.doc["map"]["id"])
            point, steady = self._pose(now) if same else (None, False)
            if not same:
                blockers.append("map.unconfirmed")
            if self.scope != "map-only":
                if point is None:
                    blockers.append("position.unavailable")
                elif not steady:
                    blockers.append("position.unstable")
            if status["estop_active"] or status["asserted_flags"]:
                blockers.append("emergency.asserted")
            if any(value is not None and value <= 20 for value in status["battery_pct"]):
                blockers.append("battery.low")
            header = {"version": 2, "scope": self.scope} if self.scope else {"version": 1}
            return {**header, "demo": self.demo, "motion_authorized": False,
                    "map_id": identifier, "map_key": self.key if same else "", "generation": self.generation,
                    "position": point, "can_record": steady and not blockers, "action": action,
                    "batteries": status["battery_pct"], "estop": status["estop_active"],
                    "ages": {**ages, "position": now - self.fixes[-1][0] if point else None},
                    "missing": missing, "blockers": list(dict.fromkeys(blockers))}
