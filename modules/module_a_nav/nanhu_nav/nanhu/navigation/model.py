"""Versioned map-local route documents. Coordinates use metres and degrees."""

import base64
import json
import math
import re
from hashlib import sha256
from pathlib import Path

from ..aimdk import _identifier
from ..embodiment import RESERVE_PERCENT


def require(condition, message):
    if not condition:
        raise ValueError(message)


def number(value):
    return type(value) in (int, float) and abs(value) <= 1e8


def text(value, limit=48):
    return type(value) is str and 0 < len(value.strip()) <= limit and len(value) <= limit and value.isprintable()


def fields(value, keys):
    require(type(value) is dict and value.keys() == set(keys.split()), "配置字段缺失或多余，请检查文件版本。")


def unique(items, high):
    require(type(items) is list and 1 <= len(items) <= high, f"请保留 1 至 {high} 个条目。")
    ids = set()
    for item in items:
        require(type(item) is dict and text(item.get("name")) and text(item.get("id"), 64)
                and re.fullmatch(r"[a-zA-Z0-9:_-]+", item["id"]) and item["id"] not in ids, "名称为空或编号重复。")
        ids.add(item["id"])
    return ids


def check_map(layout):
    fields(layout, "id name width height resolution origin_x origin_y image rotation")
    require(number(layout["rotation"]), "地图旋转信息无效。")
    require(type(layout["id"]) is str and str(_identifier(layout["id"])) == layout["id"]
            and text(layout["name"]), "无效的地图名称或编号。")
    width, height = layout["width"], layout["height"]
    require(all(type(size) is int and 0 < size <= 12000 for size in (width, height)) and width * height <= 36000000
            and all(number(layout[key]) for key in ("resolution", "origin_x", "origin_y"))
            and layout["resolution"] > 0, "地图大小或比例不正确。")
    image = layout["image"]
    if image == "":
        require(layout == DEMO, "仅内置示例可省略底图。")
    else:
        require(type(image) is str and len(image) <= 7200000, "请提供不超过 5 MB 的 PNG 底图。")
        raw = base64.b64decode(image, validate=True)
        require(raw.startswith(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
                and raw[16:24] == width.to_bytes(4, "big") + height.to_bytes(4, "big")
                and raw.endswith(b"IEND\xaeB\x60\x82"), "底图格式或尺寸与地图信息不符。")


def inside(layout, point):
    return (all(number(point.get(key)) for key in ("x", "y", "yaw")) and -180 <= point["yaw"] <= 180
            and 0 <= layout["origin_x"] + point["x"] * layout["resolution"] < layout["width"]
            and 0 <= layout["origin_y"] - point["y"] * layout["resolution"] < layout["height"])


def catalog():
    try:
        raw = Path(__file__).with_name("poi_catalog.json").read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError("缺少标准点位注册表。") from error
    return json.loads(raw)


def check_bindings(doc, ids):
    config = doc["poi"]
    fields(config, "map_key bindings")
    require(config["map_key"] == fingerprint(doc), "地图版本变化，请重新绑定标准点位。")
    bindings = config["bindings"]
    known = {item["poi_id"] for item in catalog()["pois"]}
    require(type(bindings) is dict and bindings.keys() <= known, "标准点位绑定编号无效。")
    used = set()
    reserved = {"welcome_origin": doc["home"], "charging_station": doc["dock"]}
    for name, target in bindings.items():
        require(type(target) is str and target in ids and target not in used, "绑定点位不存在或重复。")
        require((reserved[name] == target if name in reserved else target not in reserved.values()),
                "绑定与原点或充电等待点冲突，请先解除对应绑定。")
        used.add(target)


def validate(doc):
    has_poi = type(doc) is dict and "poi" in doc
    fields(doc, "map points home dock routes energy" + (" poi" if has_poi else ""))
    check_map(doc["map"])
    ids = unique(doc["points"], 256)
    for point in doc["points"]:
        fields(point, "id name x y yaw source")
        require(inside(doc["map"], point), "点位超出底图或朝向无效。")
        if point["source"] == "map":
            require(point["id"].startswith("r:"), "原图点位编号错误。")
            _identifier(point["id"][2:], allow_zero=True)
        else:
            require(point["source"] in ("pin", "record") and point["id"].startswith("l:"), "未知点位来源。")
    require(type(doc["home"]) is str and doc["home"] in ids and type(doc["dock"]) is str
            and (not doc["dock"] or doc["dock"] in ids - {doc["home"]}), "请指定有效且不同的迎宾原点和充电等待点。")
    if has_poi:
        check_bindings(doc, ids)
    unique(doc["routes"], 32)
    for route in doc["routes"]:
        fields(route, "id name stops")
        require(type(route["stops"]) is list and len(route["stops"]) <= 64, "每条路线最多 64 站。")
        for item in route["stops"]:
            fields(item, "point travel arrival wait manual afterSpeech")
            require(type(item["point"]) is str and item["point"] in ids, "路线中有不存在的点位。")
            require(type(item["wait"]) is int and 0 <= item["wait"] <= 3600
                    and type(item["manual"]) is bool and type(item["afterSpeech"]) is bool,
                    "停留时间需为 0 至 3600 的整数秒，请检查继续条件。")
            for phase in ("travel", "arrival"):
                cue = item[phase]
                fields(cue, "text media face gesture")
                require(type(cue["text"]) is str and len(cue["text"]) <= 500
                        and type(cue["media"]) is str and (not cue["media"] or re.fullmatch(r"[\w-]{1,64}\.pcm", cue["media"]))
                        and cue["face"] in ("", "微笑", "专注", "眨眼")
                        and cue["gesture"] in ("", "招手", "指引", "挥手")
                        and (phase == "arrival" or not cue["gesture"]), "请检查话术、表情、动作或 PCM 文件名。")
    energy = doc["energy"]
    fields(energy, "warn critical night clock autoReturn")
    require(type(energy["warn"]) is int and type(energy["critical"]) is int
            and RESERVE_PERCENT <= energy["critical"] < energy["warn"] < 100
            and type(energy["night"]) is bool and type(energy["autoReturn"]) is bool
            and type(energy["clock"]) is str and re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", energy["clock"]),
            f"请设置 {RESERVE_PERCENT}% 以上的严重低电值、更高的预警值和有效回充时间。")
    return doc


def fingerprint(doc):
    def canonical(record):
        return {key: int(value) if type(value) is float and value.is_integer() else value
                for key, value in record.items()}

    content = [canonical(doc["map"]), sorted((canonical(point) for point in doc["points"]
                                              if point["source"] == "map"), key=lambda point: point["id"])]
    return sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def stop(point, speech="", wait=0, gesture=""):
    return {"point": point, "travel": {"text": "", "media": "", "face": "", "gesture": ""},
            "arrival": {"text": speech, "media": "", "face": "微笑" if speech else "", "gesture": gesture},
            "wait": wait, "manual": False, "afterSpeech": bool(speech)}


def document(layout, points, home, dock="", stops=None):
    draft = {"map": layout, "points": points, "home": home, "dock": dock,
                     "routes": [{"id": "tour", "name": "大堂引导路线", "stops": stops or []}],
                     "energy": {"warn": 30, "critical": RESERVE_PERCENT, "night": False,
                                "clock": "22:00", "autoReturn": True}}
    return validate(draft) if points else draft


DEMO = {"id": "1", "name": "南湖酒店 · 一层大堂", "width": 1040, "height": 850,
        "resolution": 32, "origin_x": 520, "origin_y": 692, "rotation": 0, "image": ""}


def example():
    marks = [("迎宾原点", 520, 692, 90), ("前台", 241, 465, 90), ("自助入住机", 484, 275, 90),
             ("电梯口", 803, 360, 90), ("行李寄存", 135, 250, 90), ("餐厅", 320, 155, 0),
             ("会议室", 672, 160, 0), ("卫生间", 905, 206, 0), ("充电区", 875, 663, 0)]
    points = [{"id": f"r:{index}", "name": name, "x": (left - 520) / 32, "y": (692 - top) / 32,
               "yaw": yaw, "source": "map"} for index, (name, left, top, yaw) in enumerate(marks, 1)]
    stops = [stop("r:2", "前台到了，您可以在这里办理入住。", 3, "指引"),
             stop("r:3", "这里是自助入住机，请根据屏幕提示操作。", 2),
             stop("r:4", "电梯口到了，祝您入住愉快。", 2, "挥手"), stop("r:1")]
    stops[0]["travel"]["text"] = "请跟我来，前方是酒店前台。"
    return document(DEMO.copy(), points, "r:1", "r:9", stops)


def from_aimdk(bundle):
    """Extract only the current map bitmap and stored navigation points from §7.8 replies."""
    try:
        current = _identifier(bundle["current"]["data"]["map_id"])
        whole = bundle["whole"]["data"]
        topology = bundle["topology"]["data"]
        require(current == _identifier(whole["map_id"]) == _identifier(bundle["topology_request"]["map_id"])
                == _identifier(topology.get("map_id", current))
                and bundle["topology_request"]["command"] == "TopoCommand_GET_TOPO_MSG", "底图和点位不属于同一张地图。")
        layout = {key: whole[key] for key in ("width", "height", "resolution", "origin_x", "origin_y")}
        layout.update(id=str(current), name=whole["map_name"], image=whole["map_data"],
                      rotation=whole.get("rotate_angle", 0))
        require(layout["image"], "缺少地图底图。")
        check_map(layout)
        points = []
        require(type(topology["points"]) is list, "导航点格式错误。")
        for item in topology["points"]:
            if item["point_type"] != "NaviPointType_NAVI_POINT":
                continue
            require(_identifier(item.get("map_id", current)) == current, "点位跨地图。")
            position = item["pose"]["position"]
            pixel = item["pixel_pose"]["position"]
            east, north = position["x"], position["y"]
            require(number(east) and number(north) and number(pixel["u"]) and number(pixel["v"])
                    and abs(layout["origin_x"] + east * layout["resolution"] - pixel["u"]) <= 2
                    and abs(layout["origin_y"] - north * layout["resolution"] - pixel["v"]) <= 2,
                    "点位像素和世界坐标不一致，请核对地图比例和原点。")
            angle = item["pose"].get("angle")
            require(angle is None or number(angle), "点位朝向错误。")
            points.append({"id": "r:" + str(_identifier(item["point_id"], allow_zero=True)),
                           "name": item["name"], "source": "map", "x": east, "y": north,
                           "yaw": round((math.degrees(angle or 0) + 180) % 360 - 180, 3)})
        return document(layout, points, points[0]["id"] if points else "")
    except (KeyError, TypeError, AttributeError, IndexError, OverflowError) as error:
        raise ValueError("需要同一地图的 current、whole、topology_request 和 topology 回执。") from error


def read_map(rpc):
    """A read-only map snapshot using an injected A3 RPC function."""
    mapping = "/rpc/aimdk.protocol.MappingService/"

    def current():
        return rpc(mapping + "GetCurrentWorkingMap", {"command": "MappingCommand_GET_CURRENT_WORKING_MAP"})

    try:
        before = current()
        number_id = _identifier(before["data"]["map_id"])
        whole = rpc(mapping + "Get2DWholeMap", {"command": "MappingCommand_GET_2D_WHOLE_MAP", "map_id": str(number_id)})
        request = {"command": "TopoCommand_GET_TOPO_MSG", "map_id": number_id}
        topology = rpc("/rpc/aimdk.protocol.LocalizationService/GetTopoMsgs", request.copy())
        require(_identifier(current()["data"]["map_id"]) == number_id, "读取期间工作地图已切换。")
        return from_aimdk({"current": before, "whole": whole, "topology_request": request, "topology": topology})
    except (KeyError, TypeError, OSError) as error:
        raise ValueError("未能取得完整的只读地图数据。") from error
