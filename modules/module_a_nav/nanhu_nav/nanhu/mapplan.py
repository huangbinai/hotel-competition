"""Offline review of A3 Ultra §7.8 evidence. No transport or executable requests."""

from math import hypot

from .aimdk import _identifier


_BUILD = ("StartMapping", "GetRealtimeMapData", "StopMapping")
_SELECT = "SetCurrentWorkingMap"
_CURRENT = "GetCurrentWorkingMap"
_GLOBAL = "StartGlobalRelocalization"
_MANUAL = ("SLAMStartNormalRelocalization", "SLAMStopNormalRelocalization")
_ODOM = "/slam/localization/odometry"
_PREVIEW = {
    _BUILD[0]: "核对 no_realtime_data=true；已在建图时不要重复开始",
    _BUILD[1]: "核对建图中的 map_info 与现场覆盖范围",
    _BUILD[2]: "仅审查已有保存回执、地图名及新 ID；§7.8.7 保存命令冲突，待厂家确认",
    _SELECT: "核对拟切换的 map_id；回执不能替代当前地图回读",
    _CURRENT: "独立核对当前工作地图 ID",
    _GLOBAL: "仅限刚回读的工作地图；空消息不能证明定位成功",
    _MANUAL[0]: "核对 related_map_dir 对应当前工作地图",
    _MANUAL[1]: "核对 command_type=0、已复核位姿；不以返回值判定定位成功",
    _ODOM: "核对独立、连续且晚于重定位的同图里程计记录",
}


def _record(value: object, *keys: str) -> dict:
    if type(value) is not dict or (keys and value.keys() != set(keys)):
        raise ValueError("离线记录字段不完整或有歧义")
    return value


def _pose(value: object) -> dict:
    pose = _record(value, "position", "orientation")
    position = _record(pose["position"], "x", "y", "z")
    rotation = _record(pose["orientation"], "x", "y", "z", "w")
    for component in (*position.values(), *rotation.values()):
        if type(component) not in (int, float) or not -1e6 <= component <= 1e6:
            raise ValueError("位姿分量异常")
    if abs(hypot(*rotation.values()) - 1) > 0.001:
        raise ValueError("非单位四元数")
    return pose


def _ack(value: object, *, data: bool = False) -> dict:
    reply = _record(value, "header", "data") if data else _record(value, "header")
    header = _record(reply["header"])
    if (header.keys() - {"code", "msg", "timestamp", "trace_id", "domin"}
            or header.get("code") != "0" or header.get("msg") != ""):
        raise ValueError("回执异常或重复开始，停止复核")
    return _record(reply["data"]) if data else {}


def review_plan(events: list[dict], *, now_ms: int, map_id: int | str | None = None,
                map_name: str | None = None, switch: bool = False, manual_pose: dict | None = None) -> dict:
    """Review an ordered prefix of exported evidence. A fresh call rechecks the entire prefix."""
    if type(now_ms) is not int or now_ms < 0 or type(switch) is not bool:
        raise ValueError("回放时刻或切图选项无效")
    if (map_name is None) == (map_id is None):
        raise ValueError("新建地图名称与已有地图 ID 必须且只能提供一项")
    if map_name is not None and (type(map_name) is not str or not map_name.strip() or not map_name.isprintable()):
        raise ValueError("地图名称无效")
    target = _identifier(map_id) if map_id is not None else None
    if manual_pose is not None:
        _pose(manual_pose)
    steps = (_BUILD if map_name is not None else ()) + ((_SELECT,) if switch else ()) + (_CURRENT,)
    steps += (_MANUAL if manual_pose is not None else (_GLOBAL,)) + (_ODOM, _ODOM)
    if type(events) is not list or len(events) > len(steps):
        raise ValueError("非法记录或重复提交")
    previous = last_sample = -1
    for step, event in zip(steps, events):
        event = _record(event, "step", "at_ms", "evidence")
        stamp = event["at_ms"]
        if event["step"] != step or type(stamp) is not int or not previous < stamp <= now_ms:
            raise ValueError("跳步、重放或回放时间异常")
        evidence = _record(event["evidence"])
        if step in (_GLOBAL, _MANUAL[0]) and stamp - previous > 1000:
            raise ValueError("重定位前工作地图回读已过期")
        if step == _BUILD[0]:
            _ack(evidence)
        elif step == _BUILD[1]:
            info = _record(_ack(evidence, data=True).get("map_info"))
            if any(type(info.get(key)) is not int or info[key] <= 0 for key in ("width", "height", "resolution")):
                raise ValueError("缺少有效建图数据")
        elif step == _BUILD[2]:
            if _record(evidence, "map_name", "reply")["map_name"] != map_name:
                raise ValueError("保存的地图名称不匹配")
            target = _identifier(_record(_ack(evidence["reply"], data=True), "map_id")["map_id"])
        elif step in (_SELECT, _GLOBAL):
            if _identifier(_record(evidence, "map_id", "reply")["map_id"]) != target:
                raise ValueError("请求地图与目标地图不匹配")
            _ack(evidence["reply"])
        elif step == _CURRENT:
            current = _record(_record(evidence, "data")["data"], "map_id")
            if _identifier(current["map_id"]) != target:
                raise ValueError("当前工作地图与目标不匹配")
        elif step == _MANUAL[0]:
            directory = _record(evidence, "related_map_dir")["related_map_dir"]
            if directory != f"/agibot/data/var/MapManagerModule/{target}/":
                raise ValueError("手动重定位地图目录不匹配")
        elif step == _MANUAL[1]:
            _record(evidence, "map_id", "command_type", "reloc_pose")
            if (_identifier(evidence["map_id"]) != target or type(evidence["command_type"]) is not int
                    or evidence["command_type"] != 0 or _pose(evidence["reloc_pose"]) != manual_pose):
                raise ValueError("手动重定位参数不匹配")
        else:
            _record(evidence, "map_id", "sample_ms", "pose")
            sample = evidence["sample_ms"]
            baseline = previous if last_sample < 0 else last_sample
            if (_identifier(evidence["map_id"]) != target or type(sample) is not int
                    or not baseline < sample <= stamp or now_ms - sample > 1000
                    or (last_sample >= 0 and sample - last_sample > 500)):
                raise ValueError("里程计证据跨图、过期、重放或不连续")
            _pose(evidence["pose"])
            last_sample = sample
        previous = stamp
    next_step = steps[len(events)] if len(events) < len(steps) else None
    if next_step in (_GLOBAL, _MANUAL[0]) and now_ms - previous > 1000:
        raise ValueError("当前地图回读已过期")
    return {
        "preview_only": True, "map_id": str(target) if target is not None else None,
        "next_step": next_step, "review": _PREVIEW.get(next_step, "记录齐全，仍需现场独立复核"),
        "odometry_evidence_complete": next_step is None,
        "localization_verified": False, "motion_authorized": False,
    }
