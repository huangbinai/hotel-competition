"""Desktop client of an already authorized, local-only HDU relay."""

import re
from http.client import HTTPConnection, HTTPException

from . import model
from ..aimdk import _identifier
from ..telemetry import _ACTIONS
from .hdu.feed import EDIT_ONLY, MAP_SCOPES
from .hdu.station import PORT
from .hdu.wire import millis, parse
from .model import require


def local_fetch(path):
    require(path in ("/v1/status", "/v1/map"), "未知读取地址")
    timeout = .45 if path.endswith("status") else 5
    connection = HTTPConnection("127.0.0.1", PORT, timeout=timeout)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        require(response.status == 200, "机端尚未就绪")
        return parse(response.read(8388609))
    except (HTTPException, OSError, RecursionError) as error:
        raise ValueError("本机未接通 HDU 只读服务。") from error
    finally:
        connection.close()


class FieldClient:
    def __init__(self, *, demo=False, fetch=local_fetch):
        self.demo = demo
        self.fetch = fetch

    def report(self):
        started = millis()
        try:
            remote = self.fetch("/v1/status")
            require(type(remote) is dict, "机端回执格式不符")
            scoped = remote.get("version") == 2
            fields = ("version demo motion_authorized map_id map_key generation position can_record "
                      "action batteries estop ages blockers missing")
            model.fields(remote, fields + (" scope" if scoped else ""))
            require(type(remote["version"]) is int and remote["version"] in (1, 2)
                    and remote["demo"] is self.demo and remote["motion_authorized"] is False
                    and type(remote["generation"]) is int and remote["generation"] >= 0
                    and (remote["map_id"] is None or str(_identifier(remote["map_id"])) == remote["map_id"])
                    and (remote["map_key"] == "" or re.fullmatch("[a-f0-9]{64}", remote["map_key"]))
                    and (remote["action"] is None or remote["action"] in _ACTIONS)
                    and type(remote["can_record"]) is bool and type(remote["blockers"]) is list
                    and type(remote["missing"]) is list and all(type(key) is str for key in remote["missing"])
                    and all(type(item) is str for item in remote["blockers"])
                    and type(remote["batteries"]) is list and len(remote["batteries"]) == 2
                    and all(item is None or type(item) is int and 0 <= item <= 100 for item in remote["batteries"])
                    and (remote["estop"] is None or type(remote["estop"]) is bool), "机端模式或字段不符")
            if remote["position"] is not None:
                model.fields(remote["position"], "x y yaw")
                require(all(model.number(value) for value in remote["position"].values())
                        and abs(remote["position"]["yaw"]) <= 180, "定位数值无效")
            delay = millis() - started
            model.fields(remote["ages"], "position action bms emergency map")
            if scoped:
                require(not self.demo and remote["scope"] in MAP_SCOPES and EDIT_ONLY in remote["blockers"]
                        and not remote["can_record"] and remote["estop"] is None and remote["action"] is None
                        and remote["batteries"] == [None, None] and not remote["missing"]
                        and all(remote["ages"][name] is None for name in ("bms", "emergency", "action"))
                        and (remote["scope"] == "map-tf" or remote["position"] is None),
                        "地图编辑模式不应提供完整首检读数")
            for name, age in remote["ages"].items():
                require(age is None or type(age) is int and age >= 0, "读数时间无效")
                if age is not None:
                    remote["ages"][name] += delay
            require(0 <= delay <= 500, "机端读数超时")
            limits = {"position": 500, "bms": 1000, "emergency": 1000, "map": 6500, "action": 6500}
            for name, limit in limits.items():
                age = remote["ages"][name]
                if age is None or age > limit:
                    remote["can_record"] = False
                    if name == "emergency":
                        remote["estop"] = None
                    if name == "bms":
                        remote["batteries"] = [None, None]
                    if name == "action":
                        remote["action"] = None
                    if name in ("position", "map"):
                        remote["position"] = None
                    if name == "map":
                        remote["map_key"], remote["map_id"] = "", None
                    if not remote["blockers"]:
                        remote["blockers"].append(name + ".unavailable")
            connected = [value for value in remote["batteries"] if value is not None]
            remote["can_record"] = bool(remote["can_record"] and remote["position"] and remote["map_key"]
                                        and remote["action"] and remote["map_id"] and connected and min(connected) > 20
                                        and remote["estop"] is False and not remote["blockers"] and not remote["missing"])
            if scoped:
                remote["can_pin_pose"] = bool(remote["scope"] == "map-tf" and remote["position"]
                                              and remote["map_key"] and remote["map_id"]
                                              and remote["blockers"] == [EDIT_ONLY])
            return remote
        except (ValueError, TypeError, KeyError, OSError):
            return {"demo": self.demo, "motion_authorized": False, "position": None, "batteries": [None, None],
                    "can_record": False, "map_id": None, "action": None, "estop": None, "ages": {},
                    "map_key": "", "blockers": ["source.unavailable"], "missing": []}

    def layout(self):
        result = self.fetch("/v1/map")
        model.fields(result, "doc key generation demo")
        doc = result["doc"]
        require(result["demo"] is self.demo and type(doc) is dict, "样例与真机数据源不一致。")
        model.fields(doc, "map points home dock routes energy")
        if doc.get("points"):
            model.validate(doc)
        else:
            model.check_map(doc["map"])
            require(doc == model.document(doc["map"], [], ""), "空地图格式错误。")
        require(self.demo or doc["map"]["image"], "真机模式不接受示例底图。")
        status = self.report()
        require(result["key"] == model.fingerprint(doc) == status["map_key"] and status["map_id"] == doc["map"]["id"]
                and result["generation"] == status["generation"], "地图版本已变化，请重新读取。")
        return doc

    def status(self, agent):
        report = self.report()
        return {**agent.status(), "simulation": False, "field": report, "mapKey": report["map_key"],
                "position": report["position"], "batteries": report["batteries"], "motion_authorized": False}
