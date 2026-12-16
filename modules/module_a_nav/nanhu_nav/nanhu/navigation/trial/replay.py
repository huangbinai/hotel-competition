"""Virtual-clock rehearsal. No sockets, device reads or persistent changes."""

import json
from dataclasses import replace
from io import BytesIO

from ... import telemetry
from ...aimdk import _PNC
from ..hdu.feed import Feed
from .executor import Session, TrialPort


class Reply(BytesIO):
    status = 200


class Fixture:
    def __init__(self, plan):
        self.plan = replace(plan, live=False)
        self.clock = 10000
        self.state = "SUCCESS"
        self.log = []
        self.feed = Feed(demo=True)
        doc = self.plan.doc
        self.feed.install(doc)
        self.points = self.plan.points
        self.current = next(point for point in doc["points"] if point["id"] == doc["home"])
        self.port = TrialPort(self.plan, self.feed, self.proof, self.connection, clock=lambda: self.clock)
        self.frame(0)
        self.frame(600)

    def connection(self, *args, **kwargs):
        return self

    def request(self, method, path, body, headers):
        self.log.append((path.removeprefix(_PNC), json.loads(body)["task_id"]))

    def getresponse(self):
        name, ticket = self.log[-1]
        state = "PncServiceState_" + self.state if name == "ActionGetState" else "CommonState_SUCCESS"
        return Reply(json.dumps({"task_id": str(ticket), "state": state}).encode())

    def close(self):
        pass

    def proof(self):
        return {"order_digest": self.plan.digest, "at_ms": self.clock, "map_key": self.plan.key,
                "clearance_m": 3, "permitted": True, "localized": True, "motion_free": True, "stationary": True}

    def frame(self, delta):
        self.clock += delta
        pack = {"bms_state": "BatteryStatus_Connected", "charge": 100, "charger_state": "ChargerNotPulgin",
                "abnormal_state": "PowerAbnormalStatus_NORMAL"}
        flags = dict.fromkeys(telemetry.STOP_FLAGS + telemetry.ALARM_FLAGS, False)
        self.feed.put(telemetry.BMS_TOPIC, {"bms_datas": [pack, pack.copy()]}, self.clock)
        self.feed.put(telemetry.EMERGENCY_TOPIC, {"data": {**flags, "active": False, "reason": "Reason_UNDEFINED"}},
                      self.clock)
        self.feed.put(telemetry.MAP_RPC, {"data": {"map_id": self.port.rpc.map_id}}, self.clock)
        self.feed.put(telemetry.ACTION_RPC, {"header": {"code": "0"}, "info": {"current_action": "MotionControlAction_MOTION",
                       "status": "MotionControlActionStatus_RUNNING"}}, self.clock)
        self.feed.position(self.current["x"], self.current["y"], self.current["yaw"], self.clock)


def rehearse(plan):
    rig = Fixture(plan)
    manual = 0
    with Session(":memory:", rig.plan, rig.port) as session:
        session.start()
        for _ in range(sum(40 + item["wait"] for item in plan.doc["routes"][0]["stops"])):
            phase = session.agent.phase
            if phase in ("hold", "idle"):
                break
            if phase == "moving":
                rig.current = rig.points[session.agent.index]
            if phase == "waiting":
                manual += 1
                session.command("resume")
                continue
            rig.frame(1000 if phase == "arrival" else 250)
            session.tick()
        issued = [ticket for name, ticket in rig.log if name.startswith("Planning")]
        completed = rig.port.rpc.index
        return {"source": "synthetic", "passed": session.finished and len(set(issued)) == len(issued)
                == completed == len(rig.points), "motion_authorized": False, "issued": len(issued),
                "completed": completed, "manual_simulated": manual, "fault": session.agent.fault}
