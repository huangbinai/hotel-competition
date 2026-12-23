"""Only the explicit, local simulation backend has execution methods."""

import math
from time import monotonic

from .. import model
from ..agent import Agent


def alert(code, message):
    return dict(code=code, severity="warn", message=message)


def heartbeat(position, battery, charging, estop, mode, alerts):
    pose = None
    if position:
        pose = dict(x=position["x"], y=position["y"], yaw=math.radians(position["yaw"]), floor="1F")
    return dict(pose=pose, localization_ok=bool(pose), battery_pct=battery, charging=charging,
                estop=estop, active_mode=mode, alerts=alerts, current_task_id=None)


class Observer:
    simulation = False

    def __init__(self, doc, report):
        self.key = model.fingerprint(model.validate(doc))
        self.report = report
        self.doc = doc

    def snapshot(self):
        sample = self.report()
        alerts = [alert("OBSERVE_ONLY", "只读联调，未授权执行。")]
        if sample.get("demo") is not False:
            sample = {}
        position = sample.get("position") if sample.get("map_key") == self.key else None
        blocked = any(code.startswith(("map.", "position.")) or code == "map" for code in sample.get("blockers", []))
        if blocked or not position or not model.inside(self.doc["map"], position):
            alerts.append(alert("LOCALIZATION_UNKNOWN", "地图或定位待核实。"))
            position = None
        packs = sample.get("batteries", [])
        battery = min(packs) if len(packs) == 2 and all(type(pack) is int and 0 <= pack <= 100 for pack in packs) else None
        estop = sample.get("estop")
        if type(estop) is not bool:
            estop = None
        if battery is None or estop is None:
            alerts.append(alert("TELEMETRY_UNKNOWN", "电池或急停读数不完整。"))
        alerts.append(alert("CHARGING_UNKNOWN", "未接入充电状态。"))
        return heartbeat(position, battery, None, estop, "ESTOP" if estop else "FAULT", alerts)

    def close(self):
        pass


class Simulation:
    simulation = True

    def __init__(self, doc, *, clock=monotonic, measure=lambda: None):
        self.clock = clock
        self.measure = measure
        self.agent = Agent(":memory:", clock=clock)
        self.agent.publish(doc)
        self.doc = self.agent.layout
        self.bindings = self.doc.get("poi", {}).get("bindings", {})
        self.prompts = []
        self.safe_pose = True
        self.estop = False
        self.ends_at = None
        self.charge_policy = None

    def snapshot(self):
        agent = self.agent
        mode = "IDLE"
        if self.estop:
            mode = "ESTOP"
        elif agent.phase == "hold":
            mode = "FAULT"
        elif agent.phase == "charging":
            mode = "RECHARGING"
        elif agent.phase != "idle":
            mode = "NAVIGATING"
        battery = min(agent.batteries)
        alerts = [alert("SIMULATION", "本机演练，全部为模拟数据。")]
        if battery <= self.doc["energy"]["warn"]:
            alerts.append(alert("LOW_BATTERY", "低电，停止接单。"))
        if agent.fault:
            alerts.append(alert("SIM_FAULT", agent.fault))
        return heartbeat(agent.position, battery, agent.phase == "charging" and agent.charge_index == 3,
                         self.estop, mode, alerts)

    def ready(self):
        if self.estop or self.agent.phase == "hold":
            return "SAFETY_LOCKED"
        if self.agent.phase != "idle" or self.ends_at is not None:
            return "BUSY"
        if min(self.agent.batteries) <= self.doc["energy"]["warn"]:
            return "LOW_BATTERY"
        return None

    def navigate(self, data):
        name = data["poi_id"]
        if name == "charging_station":
            self.charge_policy = self.doc["energy"]["autoReturn"]
            self.doc["energy"]["autoReturn"] = data["auto_return_origin"]
            self.agent.command("charge")
        else:
            step = model.stop(self.bindings[name])
            step["travel"]["text"] = data["spoken_intro"]
            steps = [step]
            if data["auto_return_origin"] and name != "welcome_origin":
                steps.append(model.stop(self.bindings["welcome_origin"]))
            self.agent._begin("Hub 模拟引导", steps)
        return self.agent.run_id

    def stop_remote_navigation(self):
        """Retire the simulated route without releasing local safety interlocks."""
        agent = self.agent
        if agent.phase == "charging":
            # Keep docking/charging. Drop only the Hub-requested home leg for this cycle.
            if self.charge_policy is not None:
                self.doc["energy"]["autoReturn"] = False
        elif agent.phase in ("paused", "pausing", "resuming"):
            # A late obstacle-clear callback must never restart the interrupted route.
            agent._hold("避障期间 Hub 断连，导航已中止")
        elif agent.phase in ("moving", "arrival", "waiting"):
            if agent.pending and min(agent.batteries) > self.doc["energy"]["critical"]:
                # Normal cancel clears a scheduled charge. Hand off as at route end.
                agent._idle("Hub 断连，导航已中止，保留本机回充")
                agent.command("charge")
            else:
                agent.command("cancel")

    def tick(self):
        self.agent.tick()
        if self.charge_policy is not None and self.agent.phase != "charging":
            self.doc["energy"]["autoReturn"] = self.charge_policy
            self.charge_policy = None

    def play(self, kind, data):
        seconds = 12 if kind == "play_dance" else 2
        if kind == "play_tts":
            seconds = max(1, len(data["text"]) / (5 * data["speed"]))
        elif kind == "set_expression":
            seconds = data["duration_sec"]
        self.ends_at = self.clock() + seconds
        # Payment privacy is a stationary hold. Never translate it into a navigation step.
        self.safe_pose = kind == "checkin_gesture" and data["gesture_target"] == "step_back_privacy"

    def stop_performance(self):
        self.safe_pose = True
        self.ends_at = None

    def emergency(self):
        self.estop = True
        if self.agent.phase != "hold":
            self.agent.command("estop")

    def prompt(self, message):
        self.prompts.append(message)

    def close(self):
        self.agent.db.close()
