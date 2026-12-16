"""A3 Ultra V3.3 protocol adapter with explicitly supplied I/O and local evidence."""

import math
from collections import deque
from dataclasses import dataclass
from time import monotonic

from ..aimdk import PncState, _PNC, accept_goal, plan_goal, read_state
from ..observation import Fix, Pose, at_point
from ..pnc_control import ControlAck, control_request, read_control_ack
from ..skills import ChargeMonitor
from ..telemetry import assess
from . import model
from .model import require


TTS = "/rpc/aimdk.protocol.TTSService/"
CHARGE = "/rpc/aimdk.protocol.SkillPilotService/AutoCharging"
STAGES = {2: 0, 3: 1, 5: 2, 6: 2, 8: 3, 9: 4, 10: 4, 12: 5, 1: 5}


def navigation_request(map_id, point, ticket):
    remote = point["source"] == "map"
    goal = plan_goal(map_id, point["id"][2:] if remote else 0, ticket)
    if remote:
        return goal, goal.path, goal.payload
    return goal, _PNC + "PlanningNaviToPose2D", {
        "task_id": goal.task_id, "map_id": goal.map_id, "ackerman_mode": False,
        "pose": {"position": {"x": point["x"], "y": point["y"]}, "angle": math.radians(point["yaw"])}}


@dataclass(frozen=True)
class Reading:
    frames: dict
    fix: Fix
    map_key: str
    clearance_m: float
    motion_free: bool
    reserve_ok: bool
    charge: dict | None = None
    gesture_done: str = ""


class A3Port:
    """No built-in transport. RPC paths and telemetry are exercised using a synthetic rig."""

    def __init__(self, rpc, read, *, approved_map, now_ms=lambda: int(monotonic() * 1000),
                 pcm=(), allow_tts=False, skill=None):
        self.rpc, self.read, self.clock = rpc, read, now_ms
        self.key = approved_map
        self.pcm, self.allow_tts, self.skill = frozenset(pcm), allow_tts, skill
        self.last = self.poll_at = self.audio_at = 0
        self.fixes = deque(maxlen=32)
        self.ticket = self.monitor = self.sample = self.layout = None
        self.trace = self.gesture = ""
        self.uncertain = False

    def now(self):
        stamp = self.clock()
        require(type(stamp) is int and stamp >= self.last, "机端时钟无效")
        self.last = stamp
        return stamp

    def _call(self, path, payload):
        started = self.now()
        reply = self.rpc(path, payload)
        require(self.now() - started < 2000, "接口回执超时")
        return reply

    def verify_map(self, doc):
        require(doc["map"]["image"] and model.fingerprint(model.validate(doc)) == self.key,
                "地图未通过校准复核")
        require(model.fingerprint(model.read_map(self.rpc)) == self.key, "工作地图或原图点位已变更")
        self.layout = doc
        self.fixes.clear()

    def observe(self, layout):
        sample = self.read()
        now = self.now()
        require(isinstance(sample, Reading) and sample.map_key == self.key and self.layout is not None,
                "缺少有效地图观测")
        status = assess(sample.frames, now_ms=now)
        require(status["fresh"] and status["unverified"] == ["source_authenticity", "localization"]
                and status["motion_action"] == "MotionControlAction_MOTION"
                and status["estop_clear_confirmed"] and not status["asserted_flags"]
                and status["map_id"] == layout["map"]["id"] == self.layout["map"]["id"], "关键状态异常")
        fix = sample.fix
        require(isinstance(fix, Fix) and type(fix.map_id) is int and str(fix.map_id) == status["map_id"]
                and fix.localized is True and type(fix.at_ms) is int and 0 <= now - fix.at_ms <= 500
                and fix.at_ms >= 0 and type(fix.stationary) is bool and isinstance(fix.pose, Pose) and fix.pose.valid(),
                "定位失效或过期")
        coordinates = {"x": fix.pose.east, "y": fix.pose.north, "yaw": math.remainder(math.degrees(fix.pose.yaw), 360)}
        require(model.inside(layout["map"], coordinates) and model.number(sample.clearance_m)
                and sample.clearance_m >= 2, "定位越界或净空不足")
        require(not self.fixes or fix == self.fixes[-1] or fix.at_ms > self.fixes[-1].at_ms, "定位帧倒序")
        if not self.fixes or fix != self.fixes[-1]:
            self.fixes.append(fix)
        self.sample = sample
        batteries = [value for value in status["battery_pct"] if value is not None]
        require(batteries and (self.monitor or min(batteries) > layout["energy"]["warn"] or sample.reserve_ok is True),
                "回充余量未经确认")
        return coordinates, batteries

    def prepare(self, steps):
        for item in steps:
            for phase in ("travel", "arrival"):
                cue = item[phase]
                require(not cue["media"] or cue["media"] in self.pcm, "未核准离线音频")
                require(not cue["text"] or self.allow_tts is True or cue["media"], "缺少离线播报资源")
                require(self.skill or not (cue["gesture"] or cue["face"]), "动作或表情资源尚未核对")

    def _available(self):
        require(self.sample and self.sample.motion_free is True and self.sample.fix.stationary is True
                and not (self.uncertain or self.ticket or self.monitor or self.gesture), "运动通道未就绪")

    def navigate(self, point, ticket):
        self._available()
        goal, path, payload = navigation_request(self.layout["map"]["id"], point, ticket)
        self.uncertain = True
        self.ticket = accept_goal(goal, self._call(path, payload))
        self.issued = self.now()
        self.poll_at = max(self.poll_at, self.issued + 5000)
        self.destination = point.copy()
        self.uncertain = False

    def _poll(self):
        now = self.now()
        require(self.ticket and now - self.issued <= 300000, "导航状态超时")
        if now < self.poll_at:
            return None
        query = self.ticket.query()
        self.poll_at = now + 5000
        return read_state(self.ticket, self._call(query.path, query.payload))

    def arrived(self, target, ticket):
        require(self.ticket and str(self.ticket.task_id) == ticket and target == self.destination, "任务不匹配")
        state = self._poll()
        if state in (None, PncState.RUNNING):
            return False
        require(state == PncState.SUCCESS, "未取得导航成功回执")
        now = self.now()
        points = self.layout["points"]
        positions = {index: Pose(item["x"], item["y"], math.radians(item["yaw"])) for index, item in enumerate(points)}
        previous = next((fix for fix in reversed(self.fixes) if self.sample.fix.at_ms - fix.at_ms >= 500), None)
        index = at_point(positions, previous, self.sample.fix, map_id=self.ticket.goal.map_id, now_ms=now,
                         issued_ms=self.issued)
        require(index is not None and points[index] == target and self.sample.motion_free is True,
                "到达位置、朝向或停稳状态未确认")
        self.ticket = None
        self.trace = ""
        return True

    def _control(self, action):
        request = control_request(self.ticket, action)
        self.uncertain = True
        reply = self._call(request.path, request.payload)
        require(read_control_ack(self.ticket, reply) is ControlAck.ACCEPTED, "控制回执异常")
        self.uncertain = False
        self.control_at = self.now()

    def pause(self):
        self._control("pause")

    def resume(self):
        self.check_paused()
        self._control("resume")

    def confirmed(self, paused):
        require(self.now() - self.control_at <= 15000, "控制状态未确认")
        state = self._poll()
        if state is None:
            return False
        require(state == (PncState.PAUSED if paused else PncState.RUNNING), "控制状态不匹配")
        if paused:
            if not self.sample.fix.stationary or self.now() - self.sample.fix.at_ms > 500:
                return False
            self.pause_pose = self.sample.fix.pose
        return True

    def check_paused(self):
        fix = self.sample.fix
        require(fix.stationary and self.pause_pose.distance(fix.pose) <= .05
                and self.pause_pose.angle(fix.pose) <= .05, "暂停中位姿变化")
        require(self._poll() in (None, PncState.PAUSED) and self.now() - fix.at_ms <= 500,
                "暂停证据已失效")

    def interrupt(self):
        if self.ticket:
            self._control("cancel")
        elif self.monitor:
            self._call(CHARGE, {"header": 3, "command": 3, "trigger": 1})
        if self.trace:
            self._call(TTS + "StopTTSTraceId", {"trace_id": self.trace})
        require(not self.uncertain, "指令结果未确认")

    def play(self, cue):
        self.trace = ""
        if cue["gesture"]:
            self._available()
            require(cue["when"] == "arrival" and self.sample.clearance_m >= 2, "动作未获许可")
        if cue["gesture"] or cue["face"]:
            require(self.skill and self.skill(cue["id"], cue["face"], cue["gesture"]) is True, "技能未受理")
            if cue["gesture"]:
                self.gesture = cue["id"]
        if cue["media"] or cue["text"]:
            speech = self.allow_tts is True and cue["text"]
            require(speech or cue["media"] in self.pcm, "缺少核准的离线播报")
            payload = {"priority_level": "INTERACTION_L6", "domain": "nanhu", "trace_id": cue["id"],
                       "is_interrupted": True}
            payload.update({"text": cue["text"]} if speech else {"file_name": cue["media"]})
            result = self._call(TTS + ("PlayTTS" if speech else "PlayMediaFile"), payload)
            require(isinstance(result, dict) and type(result.get("trace_id")) is str and result["trace_id"], "播报未受理")
            self.trace = cue["id"]
            self.playing = False
        self.started = self.now()

    def ready(self, after_speech):
        now = self.now()
        if self.gesture:
            require(now - self.started <= 30000, "动作结束超时")
            if self.sample.gesture_done != self.gesture or self.sample.motion_free is not True:
                return False
            self.gesture = ""
        if not self.trace or not after_speech:
            return True
        require(now - self.started <= 180000, "播报状态超时")
        if now < self.audio_at:
            return False
        self.audio_at = now + 5000
        reply = self._call(TTS + "GetAudioStatus", {"trace_id": self.trace})
        state = reply["tts_status"]["tts_status"]
        if state in ("TTSStatusType_Begin", "TTSStatusType_Playing", "TTSStatusType_InQue"):
            self.playing |= state != "TTSStatusType_InQue"
            return False
        require(state == "TTSStatusType_End" or self.playing and state == "TTSStatusType_NOTInQue", "播报结果未确认")
        self.trace = ""
        return True

    def charge(self, low=False):
        self._available()
        self.uncertain = True
        reply = self._call(CHARGE, {"header": 3, "command": 1, "trigger": 3 if low else 1})
        self.monitor = ChargeMonitor(reply, scheduled_ms=self.now())
        self.last_charge, self.stage = None, 0
        self.uncertain = False

    def charging(self):
        now = self.now()
        reading = self.sample.charge
        require(self.monitor.watchdog(now_ms=now), "回充状态断流")
        if reading is None or reading == self.last_charge:
            return self.stage, False
        model.fields(reading, "status at_ms session plugged bms_charging")
        finished = self.monitor.observe(now_ms=now, **reading)
        require(not self.monitor.hold, "回充阶段或会话异常")
        self.last_charge = reading.copy()
        self.stage = STAGES[reading["status"]]
        if finished:
            self.monitor = None
        return self.stage, finished
