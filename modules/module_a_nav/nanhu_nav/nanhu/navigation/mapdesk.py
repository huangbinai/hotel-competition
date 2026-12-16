"""Attended A3 map selection and relocalization. No motion or map editing RPCs."""

from collections import deque
from hashlib import sha256
from http.client import HTTPConnection, HTTPException
import json
import math
import secrets
from threading import Lock
from time import time_ns
from uuid import UUID

from ..aimdk import _identifier
from . import model
from .model import require
from .hdu.wire import ADU, millis, parse


def accepted(reply):
    header = reply.get("header")
    require(isinstance(header, dict) and header.get("code") == "0" and header.get("msg") in ("", "Success"),
            "机端回执异常，须现场复核。")


def stored_maps(reply):
    if "header" in reply:
        accepted(reply)
    rows = reply["data"]["map_lists"]
    require(type(rows) is list and len(rows) <= 512, "地图列表异常。")
    result, seen = [], set()
    for row in rows:
        number, name = row["map_id"], row["map_name"]
        require(str(_identifier(number)) == number and number not in seen and model.text(name), "地图编号或名称异常。")
        uid = str(UUID(row["map_uuid"])) if "map_uuid" in row and type(row["map_uuid"]) is str else ""
        require(uid or "map_uuid" not in row, "地图版本无效。")
        identity = sha256(json.dumps([number, name, uid]).encode()).hexdigest()
        result.append(dict(id=number, name=name, identity=identity))
        seen.add(number)
    return result


class MapRpc:
    def __init__(self, connect=HTTPConnection, clock=millis):
        self.connect, self.clock = connect, clock
        self.next_list = 0
        self.cached = None

    def _post(self, method, payload, *, slam=False, limit=65536):
        connection = self.connect(ADU[0], 50583 if slam else ADU[1], timeout=2)
        try:
            connection.request("POST", "/rpc/aimdk.protocol." + method, json.dumps(payload, allow_nan=False).encode(),
                               {"Content-Type": "application/json"})
            response = connection.getresponse()
            raw = response.read(limit + 1)
            require(response.status == 200 and len(raw) <= limit, "地图接口不可用。")
            return parse(raw)
        except (HTTPException, RecursionError) as error:
            raise ValueError("地图回执不可用。") from error
        finally:
            connection.close()

    def maps(self):
        if self.clock() >= self.next_list:
            self.cached = None
            self.next_list = self.clock() + 5100
            response = self._post("MappingService/GetStoredMapNames", {"command": "MappingCommand_GET_STORED_MAP_NAME"},
                                  limit=8388608)
            self.cached = stored_maps(response)
        require(self.cached is not None, "请稍后重新读取地图列表。")
        return self.cached

    def send(self, action, target, pose):
        number = _identifier(target)
        if action == "manual":
            angle = math.radians(pose["yaw"]) / 2
            position = {key: pose[key] for key in ("x", "y", "z")}
            orientation = dict(x=0, y=0, z=math.sin(angle), w=math.cos(angle))
            prefix = "SLAMRelocalizationService/SLAM"
            start = self._post(prefix + "StartNormalRelocalization",
                               dict(header={}, related_map_dir=f"/agibot/data/var/MapManagerModule/{number}/"), slam=True)
            if "header" in start:
                accepted(start)
            else:
                require(not start, "手动重定位启动回执未知。")
            stop = self._post(prefix + "StopNormalRelocalization",
                              dict(header={}, command_type=0, reloc_pose=dict(position=position, orientation=orientation)),
                              slam=True)
            if "header" in stop:
                accepted(stop)
            return
        require(action in ("switch", "global") and pose is None, "不支持此操作。")
        method, command = (("MappingService/SetCurrentWorkingMap", "MappingCommand_SET_CURRENT_WORKING_MAP")
                           if action == "switch" else
                           ("RelocalizationService/StartGlobalRelocalization", "RelocalizationCommand_GLOBAL_START"))
        stamp = dict(seconds="0", nanos=0, ms_since_epoch=str(time_ns() // 1_000_000))
        accepted(self._post(method, dict(header=dict(timestamp=stamp), command=command, map_id=number)))


def close_pose(first, second, distance=.1, degrees=5):
    return (math.hypot(first["x"] - second["x"], first["y"] - second["y"]) <= distance
            and abs(math.remainder(first["yaw"] - second["yaw"], 360)) <= degrees)


class Odom:
    def __init__(self):
        self.lock = Lock()
        self.frames = deque(maxlen=256)

    def clear(self):
        with self.lock:
            self.frames.clear()

    def put(self, stamp, pose, height):
        with self.lock:
            if self.frames and stamp == self.frames[-1][0]:
                return
            if self.frames and not 0 < stamp - self.frames[-1][0] <= 500:
                self.frames.clear()
            if not model.number(height) or not all(model.number(pose[key]) for key in ("x", "y", "yaw")):
                self.frames.clear()
                return
            self.frames.append((stamp, pose.copy(), height))

    def stable(self, now, after=0):
        with self.lock:
            rows = [row for row in self.frames if row[0] > after and 0 <= now - row[0] <= 1500]
        if (len(rows) < 3 or now - rows[-1][0] > 500 or rows[-1][0] - rows[0][0] < 500
                or any(not close_pose(item[1], rows[-1][1], .05, 3) for item in rows)):
            return None
        return rows[-1]


class MapDesk:
    def __init__(self, field, rpc, odom, *, writable=False, clock=millis):
        self.field, self.rpc, self.odom = field, rpc, odom
        self.writable, self.clock = writable, clock
        self.pending = None
        self.phase = "idle"
        self.action = self.target = self.origin = self.pose = self.reference = None
        self.started = 0
        self.review_token = None

    def maps(self):
        rows = self.rpc.maps()
        report = self.field.report()
        return dict(maps=rows, current=report["map_id"], generation=report.get("generation"),
                    key=report["map_key"], writable=self.writable, operation=self.progress())

    @staticmethod
    def _source(report):
        return report["map_id"], report["map_key"], report.get("generation")

    def _validate(self, request):
        model.fields(request, "action target identity key generation pose")
        action, target, pose = request["action"], request["target"], request["pose"]
        require(action in ("check", "switch", "global", "manual") and (self.writable or action == "check"),
                "机端仅允许核对定位。")
        row = next((item for item in self.rpc.maps() if item["id"] == target), None)
        require(row and row["identity"] == request["identity"], "目标地图已变化，请刷新列表。")
        doc = self.field.layout() if action == "manual" else None
        report = self.field.report()
        require(report.get("scope") == "map-tf" and report["demo"] is False and report["map_key"]
                and report["map_key"] == request["key"] and type(request["generation"]) is int
                and report["generation"] == request["generation"], "工作图已变化或只读端未就绪。")
        require((target != report["map_id"]) == (action == "switch"), "请核对目标地图与操作。")
        require(not set(report["blockers"]) - {"scope.map_edit", "position.unavailable", "position"},
                "定位不稳定或设备异常，暂不可操作。")
        if action == "manual":
            model.fields(pose, "x y yaw")
            require(model.fingerprint(doc) == report["map_key"] and model.inside(doc["map"], pose),
                    "请在当前工作图内指定位置和方向。")
            sample = self.odom.stable(self.clock())
            require(sample and report.get("can_pin_pose") and close_pose(sample[1], report["position"]),
                    "缺少稳定的同图里程计和高度，请先尝试全局重定位。")
            pose = {**pose, "z": sample[2]}
        else:
            require(pose is None, "本操作不接收指定坐标。")
        return self._source(report), row, pose

    def prepare(self, request):
        require(self.progress()["phase"] not in ("switching", "observing", "unknown"), "请先完成或现场复核上次操作。")
        source, row, pose = self._validate(request)
        token = secrets.token_hex(16)
        self.pending = (token, self.clock(), request.copy(), source, pose)
        return dict(token=token, action=request["action"], current=source[0], target=row, pose=pose, expires=30)

    def commit(self, data):
        model.fields(data, "token confirmed")
        require(self.pending and data["confirmed"] is True and self.pending[0] == data["token"], "确认已失效，请重新预览。")
        _, prepared, request, source, pose = self.pending
        self.pending = None
        current, row, latest = self._validate(request)
        require(0 <= self.clock() - prepared <= 30000 and source == current
                and (not pose or abs(latest["z"] - pose["z"]) <= .05), "现场条件变化或确认超时，未发送。")
        self.action, self.target, self.origin, self.pose = request["action"], row["id"], source, pose
        self.selection = row
        self.review_token = secrets.token_hex(16)
        self.reference = None
        self.phase = "unknown"
        self.started = self.clock()
        if self.action != "check":
            try:
                self.rpc.send(self.action, self.target, self.pose)
            except (ValueError, OSError, KeyError, TypeError, OverflowError):
                return self.progress()
        self.started = self.clock()
        self.phase = "switching" if self.action == "switch" else "observing"
        return self.progress()

    def review(self, data):
        model.fields(data, "token confirmed")
        require(self.phase == "unknown" and data["confirmed"] is True and data["token"] == self.review_token,
                "请先核对机端实际状态。")
        self.phase = "reviewed"
        return self.progress()

    def progress(self):
        report = self.field.report()
        now = self.clock()
        source = self._source(report)
        elapsed = now - self.started
        age = report["ages"].get("map")
        fresh_map = bool(source[1] and age is not None and 0 <= age < elapsed)
        if self.phase in ("switching", "observing") and not 0 <= elapsed <= 60000:
            self.phase = "unknown"
        if self.phase == "switching" and fresh_map:
            if source[0] == self.target and source[1] != self.origin[1] and source[2] > self.origin[2]:
                self.phase = "unknown"
                try:
                    doc = self.field.layout()
                    if (doc["map"]["id"] == self.target and doc["map"]["name"] == self.selection["name"]
                            and model.fingerprint(doc) == source[1] and self.selection in self.rpc.maps()
                            and self._source(self.field.report()) == source):
                        self.phase, self.reference = "switched", source
                except (ValueError, TypeError, KeyError, OSError):
                    self.phase = "unknown"
            elif source != self.origin:
                self.phase = "unknown"
        if self.phase in ("observing", "observed"):
            if source[1] and source != self.origin:
                self.phase = "unknown"
            else:
                fix = self.odom.stable(now, self.started)
                position = report.get("position")
                age = report["ages"].get("position")
                matched = (fresh_map and source == self.origin and fix and position and report.get("can_pin_pose")
                           and age is not None and 0 <= age < elapsed and close_pose(fix[1], position)
                           and (not self.pose or close_pose(self.pose, position, .4, 15)))
                if matched:
                    self.phase = "observed"
                elif self.phase == "observed":
                    self.phase = "unknown"
        if self.phase == "switched" and self.reference != source:
            self.phase = "unknown"
        if self.phase == "unknown":
            self.pending = None
        return dict(phase=self.phase, action=self.action, target=self.target,
                    elapsed_ms=elapsed if self.action else 0, position=report.get("position"),
                    review_token=self.review_token if self.phase == "unknown" else None,
                    motion_authorized=False)
