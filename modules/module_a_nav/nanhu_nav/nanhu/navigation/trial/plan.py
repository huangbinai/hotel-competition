"""Convert one operator-selected order into a fixed navigation-only itinerary."""

import json
import math
from dataclasses import dataclass
from hashlib import sha256
from uuid import UUID

from ...mapcheck import _read
from ...observation import Pose
from .. import model
from ..model import require


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


@dataclass(frozen=True)
class Plan:
    identifier: str
    digest: str
    key: str
    live: bool
    encoded: bytes
    skipped: tuple

    @property
    def doc(self):
        return json.loads(self.encoded)

    @property
    def points(self):
        doc = self.doc
        points = {point["id"]: point for point in doc["points"]}
        return [points[step["point"]] for step in doc["routes"][0]["stops"]]

    @property
    def targets(self):
        return [point["name"] for point in self.points]

    def summary(self):
        steps = self.doc["routes"][0]["stops"]
        return {"order": self.identifier, "digest": self.digest, "map_key": self.key,
                "source": "field" if self.live else "demo", "motion_authorized": False,
                "stations": [{"name": point["name"], "source": point["source"], "id": point["id"],
                              "x": point["x"], "y": point["y"], "yaw": point["yaw"],
                              "manual": step["manual"], "wait": step["wait"]}
                             for point, step in zip(self.points, steps)],
                "cues_replaced_by_manual": list(self.skipped)}


def compile_plan(data):
    model.fields(data, "schema id source kind route station doc")
    require(type(data["schema"]) is int and data["schema"] == 1 and data["source"] in ("demo", "field"),
            "试行单格式或来源不正确")
    identifier = data["id"]
    require(type(identifier) is str and len(identifier) == 36 and UUID(identifier).version == 4
            and str(UUID(identifier)) == identifier, "试行单编号无效")
    original = model.validate(data["doc"])
    digest = sha256(canonical(data)).hexdigest()
    doc = json.loads(canonical(original))
    live = data["source"] == "field"
    require(not live or doc["map"]["image"], "现场试行禁止使用示例地图")
    route = next((item for item in doc["routes"] if item["id"] == data["route"]), None)
    require(route is not None, "未找到选定路线")
    kind, index = data["kind"], data["station"]
    if kind == "single":
        require(type(index) is int and 0 <= index < len(route["stops"]), "选定的单站无效")
        chosen = [route["stops"][index]]
    else:
        require(kind in ("route", "home") and index is None, "试行范围不正确")
        chosen = route["stops"] if kind == "route" else [model.stop(doc["home"])]
    require(chosen, "路线中没有可执行站点")
    poses = {point["id"]: Pose(point["x"], point["y"], math.radians(point["yaw"])) for point in doc["points"]}
    home = poses[doc["home"]]
    require(home.valid() and sum(home.distance(other) <= .4 and home.angle(other) <= math.pi / 12
                                 for other in poses.values()) == 1, "迎宾原点与其他点重合，无法复核归位")
    skipped, stops = [], []
    for number, step in enumerate(chosen, 1):
        location = poses[step["point"]]
        require(location.valid() and sum(location.distance(other) <= .4 and location.angle(other) <= math.pi / 12
                                         for other in poses.values()) == 1, f"第 {number} 站存在重合点，无法唯一判断到达")
        has_cue = any(any(step[key].values()) for key in ("travel", "arrival"))
        if has_cue:
            skipped.append(number)
        stop = model.stop(step["point"], wait=step["wait"])
        stop["manual"] = step["manual"] or has_cue or step["afterSpeech"]
        stops.append(stop)
    doc["routes"] = [{"name": route["name"] if kind != "home" else "返回迎宾原点", "id": "trial", "stops": stops}]
    doc["energy"].update(night=False, autoReturn=False)
    return Plan(identifier, digest, model.fingerprint(doc), live, canonical(model.validate(doc)), tuple(skipped))


def load_order(path):
    with path.open("rb") as stream:
        return compile_plan(_read(stream))
