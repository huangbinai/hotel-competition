"""Review a minimized A3 Ultra field export on stdin. No robot connection or motion clearance."""

import argparse
import json
import re
import sys

from .mapcheck import _read, check_snapshot
from .telemetry import ACTION_RPC, ALARM_FLAGS, BMS_TOPIC, CHANNELS, EMERGENCY_TOPIC, STOP_FLAGS, assess


def _template() -> dict:
    payloads = {
        BMS_TOPIC: {"bms_datas": [dict.fromkeys(("bms_state", "charge", "abnormal_state")) for _ in range(2)]},
        EMERGENCY_TOPIC: {"data": dict.fromkeys(("active", "reason", *STOP_FLAGS, *ALARM_FLAGS))},
        ACTION_RPC: {"header": {"code": None}, "info": {"current_action": None, "status": None}},
    }
    return {
        "device": dict.fromkeys(("model", "devkit", "software", "checked_on_site")),
        "telemetry": {name: {"received_ms": None, "payload": payload} for name, payload in payloads.items()},
    }


def _only(value: object, *keys: str) -> dict:
    if type(value) is not dict or value.keys() - set(keys):
        raise ValueError("请只提供允许的脱敏字段")
    return value


def _telemetry(value: object) -> dict:
    frames = _only(value, *CHANNELS.values())
    for name, frame in frames.items():
        payload = _only(frame, "received_ms", "payload").get("payload", {})
        if name == BMS_TOPIC:
            packs = _only(payload, "bms_datas").get("bms_datas", [])
            if type(packs) is not list:
                raise ValueError("电池记录应为数组")
            for pack in packs:
                _only(pack, "charge", "bms_state", "abnormal_state", "capacity", "power_supply_status")
        elif name == EMERGENCY_TOPIC:
            _only(_only(payload, "data").get("data", {}), "active", "reason", *STOP_FLAGS, *ALARM_FLAGS)
        elif name == ACTION_RPC:
            _only(payload, "header", "info")
            _only(payload.get("header", {}), "code")
            _only(payload.get("info", {}), "current_action", "status")
        else:
            _only(_only(payload, "data").get("data", {}), "map_id")
    return frames


def _topology(value: object) -> str:
    record = _only(value, "config", "snapshot")
    snapshot = record.get("snapshot")
    result = check_snapshot(record.get("config"), snapshot)
    data = snapshot["topology"]["data"]
    if data.get("paths", []) != [] or data.get("regions", []) != []:
        raise ValueError("请勿提供地图路径和区域")
    for point in data["points"]:
        _only(point, "point_id", "point_type", "map_id")
    return result["map_id"]


def field_check(bundle: object, *, now_ms: int) -> dict:
    bundle = _only(bundle, "device", "telemetry", "topology")
    device = _only(bundle.get("device", {}), "model", "devkit", "software", "checked_on_site")
    readings = assess(_telemetry(bundle.get("telemetry", {})), now_ms=now_ms)
    blockers = [item for item in readings["unverified"] if item.startswith(("bms.", "emergency.", "action."))]
    if device.get("checked_on_site") is not True:
        blockers.append("device.unconfirmed")
    if device.get("model") != "A3 Ultra" or device.get("devkit") is not True:
        blockers.append("device.devkit")
    version = device.get("software")
    if not isinstance(version, str) or not re.fullmatch(r"3\.3\.(0|[1-9][0-9]*)", version):
        blockers.append("device.software")
    for index, charge in enumerate(readings["battery_pct"]):
        if charge is not None and charge <= 20:
            blockers.append(f"bms.{index}.low")
    if readings["estop_active"] is True:
        blockers.append("emergency.active")
    if readings["asserted_flags"]:
        blockers.append("emergency.asserted_flags")
    basic_complete = not blockers
    map_match = None
    if "topology" in bundle:
        try:
            expected = _topology(bundle["topology"])
        except ValueError:
            blockers.append("topology.invalid")
            map_match = False
        else:
            map_match = expected == readings["map_id"]
            if not map_match:
                blockers.append("topology.no_fresh_map" if readings["map_id"] is None else "topology.wrong_map")
    next_checks = ["现场核对设备身份、采集来源、急停与告警；离线读数不证明实际状态。"]
    if readings["motion_action"] != "MotionControlAction_MOTION":
        next_checks.append("未确认 MC 处于 MOTION；首检无需改变运控模式。")
    if map_match is not True:
        next_checks.append("有授权地图后另核对同图点位；基础首检无需酒店地图。")
    next_checks.append("独立验证定位、现场通行条件与人工接管；本报告不授权运动。")
    return {
        "source": "offline", "source_verified": False, "localization_verified": False,
        "motion_allowed": False, "basic_complete": basic_complete, "map_match": map_match,
        "blockers": blockers, "next_checks": next_checks,
        **{key: readings[key] for key in ("ages_ms", "battery_connected", "battery_pct", "battery_normal",
                                         "estop_active", "estop_clear_confirmed", "asserted_flags", "motion_action")},
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="生成空白首检表或核验标准输入中的脱敏资料，不连接设备", allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--template", action="store_true", help="只输出空白 JSON，不读取资料、不执行首检")
    mode.add_argument("--now-ms", type=int, help="同一单调时钟的回放时刻")
    args = parser.parse_args(argv)
    if args.template:
        print(json.dumps(_template(), indent=2, allow_nan=False))
        return 0
    try:
        result = field_check(_read(sys.stdin.buffer), now_ms=args.now_ms)
    except (ValueError, OSError, RecursionError):
        print("无效的脱敏首检资料或回放时刻。", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    return 1 if result["blockers"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
