"""A3 Ultra 3.3 read-only offline replay. No ROS, RPC client or motion authorization."""

import argparse
import json
import sys
from collections.abc import Callable

from .aimdk import PncError, _identifier


BMS_TOPIC = "/aima/bms/data/pb_3Aaimdk_2Eprotocol_2EBmsStateChannel"
EMERGENCY_TOPIC = "/hal_state/emergency/pb_3Aaimdk_2Eprotocol_2EEmergencyStateChannel"
ACTION_RPC = "/rpc/aimdk.protocol.MotionControlActionService/GetAction"
MAP_RPC = "/rpc/aimdk.protocol.MappingService/GetCurrentWorkingMap"
CHANNELS = {"bms": BMS_TOPIC, "emergency": EMERGENCY_TOPIC, "action": ACTION_RPC, "map": MAP_RPC}
STOP_FLAGS = ("wired_emergency_stop", "wireless_emergency_stop", "software_emergency_stop")
ALARM_FLAGS = (
    "left_front_sensor_alarm", "right_front_sensor_alarm", "left_sensor_alarm", "right_sensor_alarm",
    "left_back_sensor_alarm", "right_back_sensor_alarm", "lift_upper_limit_alarm", "lift_lower_limit_alarm",
    "tray_limit_alarm", "front_left_tof_alarm", "front_right_tof_alarm", "right_front_tof_alarm",
    "right_back_tof_alarm", "back_tof_alarm", "left_back_tof_alarm", "left_front_tof_alarm",
)
_STOP_REASONS = ("Reason_ESTOP", "Reason_WIRELESS_ESTOP", "Reason_SOFTWARE_ESTOP")
_ACTIONS = tuple("MotionControlAction_" + action for action in (
    "PASSIVE", "DAMPING", "PD_STAND", "MOTION", "SIT_DOWN", "STAND_UP", "LIE_DOWN", "GET_UP",
    "PACKAGE_LIE_DOWN", "PACKAGE_GET_UP",
))
_MAX_BYTES = 64 * 1024


def _record(value: object) -> dict:
    return value if type(value) is dict else {}


def _batteries(payload: dict, unknown: list[str]) -> dict:
    packs = payload.get("bms_datas")
    connected = [None, None]
    percentages = [None, None]
    normal = [None, None]
    if type(packs) is not list or len(packs) != 2:
        unknown.append("bms.dual_pack")
    else:
        for index, item in enumerate(packs):
            pack = _record(item)
            state = pack.get("bms_state")
            charge = pack.get("charge")
            if state == "BatteryStatus_NotPulgin":
                connected[index] = False
                if charge is not None and (type(charge) is not int or charge != 0):
                    unknown.append(f"bms.{index}.disconnected_charge")
            elif state == "BatteryStatus_Connected":
                connected[index] = True
                if type(charge) is int and 0 <= charge <= 100:
                    percentages[index] = charge
                else:
                    unknown.append(f"bms.{index}.charge")
                if pack.get("abnormal_state") == "PowerAbnormalStatus_NORMAL":
                    normal[index] = True
                else:
                    unknown.append(f"bms.{index}.normal")
            else:
                unknown.append(f"bms.{index}.connection")
        if not any(connected):
            unknown.append("bms.no_connected_pack")
    return {"battery_pct": percentages, "battery_connected": connected, "battery_normal": normal}


def _emergency(payload: dict, unknown: list[str]) -> dict:
    data = _record(payload.get("data"))
    flags = STOP_FLAGS + ALARM_FLAGS
    asserted = [name for name in flags if data.get(name) is True]
    if (data.get("active") is True or data.get("reason") in _STOP_REASONS
            or any(data.get(name) is True for name in STOP_FLAGS)):
        active = True
    elif (payload.keys() == {"data"} and data.keys() == {"active", "reason", *flags}
          and data["active"] is False and data["reason"] == "Reason_UNDEFINED"
          and all(data[name] is False for name in flags)):
        active = False
    else:
        active = None
        unknown.append("emergency.clear_state")
    return {"estop_active": active, "estop_clear_confirmed": active is False, "asserted_flags": asserted}


def _action(payload: dict) -> str | None:
    info = _record(payload.get("info"))
    action = info.get("current_action")
    if (payload.keys() == {"header", "info"} and _record(payload["header"]).get("code") == "0"
            and info.get("status") == "MotionControlActionStatus_RUNNING" and action in _ACTIONS):
        return action
    return None


def _map_id(payload: dict) -> str | None:
    data = _record(payload.get("data"))
    if payload.keys() == {"data"} and data.keys() == {"map_id"}:
        try:
            return str(_identifier(data["map_id"]))
        except PncError:
            return None
    return None


def assess(snapshot: dict, *, now_ms: int, max_age_ms: int = 1000) -> dict:
    """Evaluate a single replay instant; receipt times belong to the same monotonic clock."""
    if type(snapshot) is not dict or snapshot.keys() - set(CHANNELS.values()):
        raise ValueError("仅接收允许的四类脱敏遥测")
    if type(now_ms) is not int or now_ms < 0 or type(max_age_ms) is not int or not 1 <= max_age_ms <= 1000:
        raise ValueError("回放时钟或时效上限无效")
    unknown = ["source_authenticity", "localization"]
    payloads = {}
    ages = {}
    for name, channel in CHANNELS.items():
        frame = _record(snapshot.get(channel))
        stamp = frame.get("received_ms")
        age = now_ms - stamp if type(stamp) is int and 0 <= stamp <= now_ms else None
        if frame.keys() != {"received_ms", "payload"} or type(frame.get("payload")) is not dict:
            age = None
        ages[name] = age
        if age is None or age > max_age_ms:
            unknown.append(name + (".stale" if age is not None else ".missing_or_invalid"))
            payloads[name] = {}
        else:
            payloads[name] = frame["payload"]
    action = _action(payloads["action"])
    map_id = _map_id(payloads["map"])
    if action is None:
        unknown.append("action.current_action")
    if map_id is None:
        unknown.append("map.map_id")
    return {
        "source": "offline", "source_verified": False, "motion_allowed": False,
        "localization_verified": False, "motion_action": action, "map_id": map_id,
        "ages_ms": ages, "fresh": all(age is not None and age <= max_age_ms for age in ages.values()),
        **_batteries(payloads["bms"], unknown), **_emergency(payloads["emergency"], unknown),
        "unverified": unknown,
    }


def inspect_source(read: Callable[[], dict], *, now_ms: int, max_age_ms: int = 1000) -> dict:
    """Read exactly one snapshot from an injected offline fixture."""
    return assess(read(), now_ms=now_ms, max_age_ms=max_age_ms)


def _unique(pairs: list) -> dict:
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("重复字段")
    return record


def _invalid_number(value: str):
    raise ValueError("非有限数值")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="离线回放单帧遥测，不连接设备，不授权运动", allow_abbrev=False)
    parser.add_argument("--now-ms", type=int, required=True, help="导出时同一单调时钟的回放时刻")
    parser.add_argument("--max-age-ms", type=int, default=1000, help="内部时效上限 1 至 1000 毫秒")
    args = parser.parse_args(argv)
    try:
        raw = sys.stdin.buffer.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("输入过长")
        snapshot = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique, parse_constant=_invalid_number)
        report = assess(snapshot, now_ms=args.now_ms, max_age_ms=args.max_age_ms)
    except (OSError, ValueError, RecursionError):
        print("离线遥测输入无效，请检查脱敏快照与时钟。", file=sys.stderr)
        return 2
    print(json.dumps(report, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
