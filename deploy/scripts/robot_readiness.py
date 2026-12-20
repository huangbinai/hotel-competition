"""Offline A3 inventory. Check a pinned read-only kit and replay local exports only."""

from __future__ import annotations

import argparse
from copy import deepcopy
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[2]
NAV = ROOT / "modules/module_a_nav/nanhu_nav"
KIT = NAV / "hdu/readonly"
# Pin the reviewed, two-file read-only kit. Never follow arbitrary manifest paths.
MANIFEST_SHA256 = "f69baeb4f3ffeaf4ccbcdbb91d3ae3a07ff2ab64814db50c769a341b4ee756ab"
ARCHIVE = "nanhu-hdu-readonly.pyz"
POIS = {"welcome_origin", "front_desk", "self_checkin", "elevator", "restroom", "luggage",
        "lobby_bar", "restaurant", "ballroom", "meeting_stairs", "charging_station"}
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
sys.path.insert(0, str(NAV))
from nanhu import telemetry  # noqa: E402
from nanhu.fieldcheck import _telemetry, _template, field_check  # noqa: E402
from nanhu.mapcheck import _read  # noqa: E402
from nanhu.navigation import model  # noqa: E402
from nanhu.navigation.field import FieldClient  # noqa: E402
from nanhu.navigation.hdu.feed import Feed, MAP_TF_FRAMES  # noqa: E402
from nanhu.navigation.hdu.station import summarize, summarize_map  # noqa: E402

DEMO_KEY = model.fingerprint(model.example())
EMERGENCY_FIELDS = ("active", "reason", *telemetry.STOP_FLAGS, *telemetry.ALARM_FLAGS)


def _kit_checks() -> tuple[bool, bool | None]:
    try:
        manifest = (KIT / "SHA256SUMS").read_bytes()
        if sha256(manifest).hexdigest() != MANIFEST_SHA256:
            return False, None
        for line, expected_name in zip(manifest.decode("ascii").splitlines(), (ARCHIVE, "check.sh"), strict=True):
            digest, name = line.split("  ")
            if name != expected_name or sha256((KIT / expected_name).read_bytes()).hexdigest() != digest:
                return False, None
    except (OSError, ValueError):
        return False, None
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-S", str(KIT / ARCHIVE), "selftest"],
            stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=False,
        )
        result = json.loads(proc.stdout)
        ok = (proc.returncode == 0 and not proc.stderr and type(result) is dict
              and result.get("test") == "offline_missing_source" and result.get("passed") is True
              and result.get("motion_authorized") is False)
        return True, ok
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return True, False


def _poi_names() -> list[str]:
    try:
        catalog = json.loads((ROOT / "contracts/poi_catalog.json").read_bytes())
        copy = json.loads((NAV / "nanhu/navigation/poi_catalog.json").read_bytes())
        pois = catalog["pois"]
        if (copy != catalog or len(pois) != 11 or {poi["poi_id"] for poi in pois} != POIS
                or not all(isinstance(p["name_zh"], str) and p["name_zh"] for p in pois)):
            return []
        return [poi["name_zh"] for poi in pois]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def inventory() -> dict:
    verified, selftest = _kit_checks()
    names = _poi_names()
    checks = {"readonly_manifest": verified, "readonly_selftest": selftest, "poi_contract": bool(names)}
    return {
        "schema": "hotel.robot-readiness.v1", "source": "offline", "evidence": "none",
        "source_verified": False, "field_accepted": False, "motion_authorized": False,
        "localization_verified": False, "software_ok": all(checks.values()), "checks": checks,
        "basic_complete": None, "map_match": None, "software_version": None,
        "status_scope": None, "snapshot_complete": None,
        "blockers": [key for key, ok in checks.items() if ok is False],
        "poi_names": names,
        "capabilities": {
            "开发版与整机版本": "待现场核对", "工作图与拓扑": "未测", "定位与坐标系": "未测",
            "双槽电池": "未测", "急停与报警位": "未测", "运控状态": "未测",
            "点位标定及往返": "待逐点签收", "导航与回充驱动": "待授权适配",
            "四语首音与播报、手势、舞蹈": "待实机适配与实测",
            "本机避障、净空、失联停稳": "待监护实测", "楼层限权与梯控": "待实梯签收",
        },
    }


def _without_aimrt_defaults(data: object) -> dict:
    """A minimized field export can contain values printed even for an empty message."""
    if type(data) is not dict:
        raise ValueError
    bundle = deepcopy(data)
    frames = _telemetry(bundle.get("telemetry", {}))
    packs = frames.get(telemetry.BMS_TOPIC, {}).get("payload", {}).get("bms_datas", [])
    for pack in packs:
        if pack.get("bms_state") == "BatteryStatus_NotPulgin":
            pack["bms_state"] = None
        if pack.get("abnormal_state") == "PowerAbnormalStatus_NORMAL":
            pack["abnormal_state"] = None
        if type(pack.get("charge")) is int and pack["charge"] == 0:
            pack["charge"] = None

    flags = frames.get(telemetry.EMERGENCY_TOPIC, {}).get("payload", {}).get("data", {})
    for key in ("active", *telemetry.STOP_FLAGS, *telemetry.ALARM_FLAGS):
        if flags.get(key) is False:
            flags[key] = None
    if flags.get("reason") == "Reason_UNDEFINED":
        flags["reason"] = None
    return bundle


def _review_field(report: dict, data: object, now_ms: int, *, aimrt_json: bool = False) -> None:
    if aimrt_json:
        data = _without_aimrt_defaults(data)
    result = field_check(data, now_ms=now_ms)
    report.update(evidence="fieldcheck", basic_complete=result["basic_complete"], map_match=result["map_match"])
    # field_check generates these codes itself. Never copy raw input or next_checks.
    issues = result["blockers"]
    report["blockers"].extend(issues)
    frames = data.get("telemetry", {})
    flags = frames.get(telemetry.EMERGENCY_TOPIC, {}).get("payload", {}).get("data", {})
    diagnostics = [f"emergency.missing.{key}" for key in EMERGENCY_FIELDS if flags.get(key) is None]
    if aimrt_json:
        diagnostics.append("aimrt.defaults_unverified")
    for key in ("active", *telemetry.STOP_FLAGS, *telemetry.ALARM_FLAGS):
        if flags.get(key) is not None and type(flags[key]) is not bool:
            diagnostics.append(f"emergency.invalid.{key}")
    diagnostics.extend(f"emergency.asserted.{key}" for key in result["asserted_flags"])
    diagnostics.extend(f"bms.{n}.disconnected" for n, value in enumerate(result["battery_connected"])
                       if value is False)
    report["diagnostics"] = diagnostics
    # Use only A's time-checked interpretation, never infer a zero charge or a clear bit.
    def asserted_count(keys):
        age = result["ages_ms"]["emergency"]
        if age is None or age > 1000 or not all(type(flags.get(k)) is bool for k in keys):
            return None
        return sum(k in result["asserted_flags"] for k in keys)

    report["field_readings"] = {
        "slots": [{"connected": connected, "charge_pct": charge, "normal": normal}
                  for connected, charge, normal in zip(result["battery_connected"], result["battery_pct"],
                                                       result["battery_normal"], strict=True)],
        "estop_active": result["estop_active"],
        "stop_flags_asserted": asserted_count(telemetry.STOP_FLAGS),
        "alarms_asserted": asserted_count(telemetry.ALARM_FLAGS),
    }
    version = data.get("device", {}).get("software")
    if isinstance(version, str) and re.fullmatch(r"3\.3\.(0|[1-9][0-9]{0,3})", version):
        report["software_version"] = version
    elif "device.software" not in issues:
        report["blockers"].append("device.software")
        report["basic_complete"] = False
    caps = report["capabilities"]
    for name, prefix in (("开发版与整机版本", "device."), ("双槽电池", "bms."),
                         ("急停与报警位", "emergency."), ("运控状态", "action.")):
        caps[name] = "缺项或异常" if any(x.startswith(prefix) for x in report["blockers"]) else "仅导出值符合"
    if result["motion_action"] and result["motion_action"] != "MotionControlAction_MOTION":
        caps["运控状态"] = "有读数，未处于 MOTION"
    if result["map_match"] is not None:
        caps["工作图与拓扑"] = "仅导出同图" if result["map_match"] else "缺项或不一致"


def _review_rpc(report: dict, data: object) -> None:
    """Review independently timed, already redacted observations, never a live snapshot."""
    if type(data) is not dict or not data.keys() <= {"motion", "hds", "working_map", "status", "checked_at"}:
        raise ValueError
    motion, hds, working = (data.get(key, {}) for key in ("motion", "hds", "working_map"))
    if not all(type(item) is dict for item in (motion, hds, working)):
        raise ValueError
    # Never relay a response body, free-text fault, timestamp, device or map identifier.
    mode = None
    if (motion.get("http") == 200 and motion.get("rpc_ok") is True and motion.get("running") is True
            and motion.get("mode") in ("PASSIVE", "DAMPING", "PD_STAND", "MOTION", "SIT_DOWN",
                                       "STAND_UP", "LIE_DOWN", "GET_UP", "PACKAGE_LIE_DOWN", "PACKAGE_GET_UP")):
        mode = motion["mode"]
    total = hds.get("total")
    if not (hds.get("http") == 200 and hds.get("rpc_ok", True) is True and hds.get("explicit_list") is True
            and type(total) is int and 0 <= total <= 65536
            and ("alerts" not in hds or (type(hds["alerts"]) is list and len(hds["alerts"]) == total))):
        total = None
    selected = (working.get("map_id_present") if working.get("http") == 200
                and working.get("rpc_ok") is True and type(working.get("map_id_present")) is bool else None)
    report.update(evidence="rpc", rpc={"mode": mode, "alert_count": total, "working_map_present": selected})
    caps = report["capabilities"]
    caps["运控状态"] = f"单次回执 {mode} / RUNNING" if mode else "缺项或异常"
    caps["当前告警列表"] = f"单次回执 {total} 条" if total is not None else "缺项或异常"
    caps["工作图与拓扑"] = "仅有工作图标识，拓扑未核" if selected else "未确认工作图"
    blockers = report["blockers"]
    blockers.extend(("device.unverified", "bms.unverified", "emergency.unverified", "position.unverified"))
    if mode is None:
        blockers.append("action.unverified")
    if total is None:
        blockers.append("hds.unverified")
    elif total:
        blockers.append("hds.alerts_present")
    if not selected:
        blockers.append("map.unverified")


def _decode_status(data: object) -> dict | None:
    if not isinstance(data, dict):
        raise ValueError
    if data.get("demo") is True or data.get("map_key") == DEMO_KEY:
        return None
    # Missing sensitive fields stay unknown after redaction. Use the project's
    # decoder with a local copy. It adjusts ages and blockers in place.
    data = {"map_id": None, "map_key": "", "position": None, **deepcopy(data)}
    status = FieldClient(fetch=lambda _: data).report()
    if "version" not in status:
        raise ValueError
    return status


def _status_diagnostics(status: dict) -> list[str]:
    # FieldClient invalidates stale readings. Give an actionable reason without
    # forwarding arbitrary remote blocker text or identifiers.
    limits = {"position": 500, "map": 6500}
    diagnostics = []
    if "scope" not in status:
        limits.update(bms=1000, emergency=1000, action=6500)
        diagnostics.extend(f"emergency.missing.{key}" for key in EMERGENCY_FIELDS if key in status["missing"])
        for index, value in enumerate(status["batteries"]):
            if value is None:
                diagnostics.append(f"bms.{index}.unavailable")
            elif value <= 20:
                diagnostics.append(f"bms.{index}.low")
        if status["estop"] is not False:
            diagnostics.append("emergency.active" if status["estop"] else "emergency.unknown")
        if status["action"] is None:
            diagnostics.append("action.unavailable")
    for name, limit in limits.items():
        age = status["ages"][name]
        if age is None or age > limit:
            diagnostics.append(f"{name}.missing" if age is None else f"{name}.stale")
    return diagnostics


def _review_status(report: dict, data: object) -> None:
    report.update(evidence="status", snapshot_complete=False)
    status = _decode_status(data)
    if status is None:
        report["blockers"].append("status.demo")
        return
    report["diagnostics"] = _status_diagnostics(status)
    scope = status.get("scope", "full")
    report["status_scope"] = scope
    caps = report["capabilities"]
    missing = report["blockers"]
    if scope != "full":
        missing.append("status.map_edit_only")
    if status["blockers"] and status["blockers"] != ["scope.map_edit"]:
        missing.append("status.blocked")
    if status["missing"]:
        missing.append("status.missing")
    if status["map_id"] and status["map_key"]:
        caps["工作图与拓扑"] = "有地图摘要，未核拓扑"
    else:
        missing.append("status.map_unavailable")
    if status["position"] and status["map_key"] and status["map_id"]:
        caps["定位与坐标系"] = "仅单帧定位，坐标系未核"
    else:
        missing.append("status.position_unavailable")
    if scope == "full":
        for name, present, code in (
            ("双槽电池", all(n is not None and n > 20 for n in status["batteries"]), "bms"),
            ("急停与报警位", status["estop"] is False and not status["missing"], "emergency"),
            ("运控状态", status["action"] is not None, "action"),
        ):
            caps[name] = "仅单帧摘要" if present else "缺项或异常"
            if not present:
                missing.append(f"status.{code}")
        if not status["can_record"]:
            missing.append("status.not_recordable")
        report["snapshot_complete"] = not any(code.startswith("status.") for code in missing)


def _review_layout(summary: dict, statuses: list[dict], doc: object, problems: set[str]) -> None:
    summary.update(layout_match=False, bindings_complete=False)
    try:
        model.validate(doc)
    except (ValueError, TypeError, KeyError, OverflowError):
        problems.add("layout.invalid")
        return
    if not doc["map"]["image"]:
        problems.add("layout.demo")
        return
    key = model.fingerprint(doc)
    if any(item["map_key"] != key or item["map_id"] != doc["map"]["id"] for item in statuses):
        problems.add("layout.wrong_map")
        return
    summary["layout_match"] = True
    if not all(item["position"] and model.inside(doc["map"], item["position"]) for item in statuses):
        problems.add("layout.position_outside")
        summary["position_usable"] = False
    # A permits partial drafts. A competition binding check requires all eleven,
    # including distinct home and charging waiting points validated by A.
    summary["bindings_complete"] = doc.get("poi", {}).get("bindings", {}).keys() == POIS
    if not summary["bindings_complete"]:
        problems.add("layout.bindings_incomplete")


def _review_series(report: dict, data: object, layout_path: str | None) -> None:
    model.fields(data, "tf_frame samples")
    samples = data["samples"]
    if type(samples) is not list:
        raise ValueError
    summary = {
        "samples": len(samples), "valid": None, "complete": False, "position_usable": False,
        "telemetry_complete": None, "layout_match": None, "bindings_complete": None,
    }
    report.update(evidence="status", series=summary, diagnostics=[])
    if len(samples) != 20:
        report["blockers"].append("series.sample_count")
        return
    problems, diagnostics = set(), set()
    if data["tf_frame"] not in MAP_TF_FRAMES:
        problems.add("series.tf_frame")
    statuses, seen, source_times = [], set(), {}
    readings = {key: {} for key in (*telemetry.CHANNELS, "position")}
    previous_ms = None
    # Feed._pose applies A's stationary recording tolerance, including wrapped
    # degrees. Reconstruct fix times from the original ages, before decoding.
    feed = Feed()
    for sample in samples:
        model.fields(sample, "at_ms status")
        at_ms, raw = sample["at_ms"], sample["status"]
        if type(at_ms) is not int or at_ms < 0:
            raise ValueError
        if previous_ms is not None:
            if at_ms <= previous_ms:
                problems.add("series.clock_order")
            elif not 400 <= at_ms - previous_ms <= 750:
                problems.add("series.sample_interval")
        previous_ms = at_ms
        try:
            status = _decode_status(raw)
        except (ValueError, TypeError, KeyError, OverflowError):
            problems.add("series.invalid_status")
            continue
        if status is None:
            problems.add("status.demo")
            continue
        statuses.append(status)
        diagnostics.update(_status_diagnostics(status))
        digest = sha256(json.dumps(raw, sort_keys=True).encode()).digest()
        if digest in seen:
            problems.add("series.repeated_frame")
        seen.add(digest)
        for name, age in raw["ages"].items():
            if age is None:
                continue
            stamp = at_ms - age
            if stamp < 0:
                problems.add("series.clock_invalid")
            # Slow RPCs may serve a cached reading. A source clock can stay
            # unchanged, but an older reading cannot supersede a newer one.
            if name in source_times and stamp < source_times[name]:
                problems.add("series.source_clock_order")
            # Report the number of distinct source readings, not the number of polls.
            # Compare only fresh decoded values. A stale value is deliberately erased.
            value = {"bms": status["batteries"], "emergency": status["estop"],
                     "action": status["action"], "position": status["position"], "map": status["map_id"]}[name]
            if stamp >= 0 and value is not None and value != [None, None]:
                if stamp in readings[name] and readings[name][stamp] != value:
                    problems.add("series.source_conflict")
                    diagnostics.add(f"{name}.same_time_conflict")
                readings[name][stamp] = value
            source_times[name] = stamp
        if not status["map_key"] or not status["map_id"] or not status["generation"]:
            problems.add("series.map_unavailable")
        if not status["position"]:
            problems.add("series.position_unavailable")
            continue
        stamp = at_ms - raw["ages"]["position"]
        if feed.fixes and stamp <= feed.fixes[-1][0]:
            problems.add("series.repeated_fix")
            continue
        feed.fixes.append((stamp, status["position"]))
        if stamp - feed.fixes[0][0] >= 500 and not feed._pose(stamp)[1]:
            problems.add("series.position_unstable")

    report["distinct_readings"] = {key: len(values) for key, values in readings.items()}
    report["diagnostics"] = sorted(diagnostics)
    scopes = {item.get("scope", "full") for item in statuses}
    if len(scopes) > 1:
        problems.add("series.scope_changed")
    if len(statuses) != 20 or len(scopes) != 1:
        report["blockers"].extend(sorted(problems))
        return
    scope = report["status_scope"] = scopes.pop()
    if len({(s["map_id"], s["map_key"], s["generation"]) for s in statuses}) != 1:
        problems.add("series.map_changed")
    result = summarize(statuses) if scope == "full" else summarize_map(statuses, scope)
    if not result["passed"]:
        problems.add("series.blocked")
    if scope == "full":
        # The A decoder permits a known disconnected slot. A status-only export
        # cannot distinguish that from a missing slot. Require both as in --status.
        summary["valid"] = sum(s["can_record"] and None not in s["batteries"] for s in statuses)
        summary["telemetry_complete"] = not problems and summary["valid"] == 20
        if summary["valid"] != 20:
            problems.add("series.telemetry_incomplete")
    else:
        summary["valid"] = sum(bool(item.get("can_pin_pose")) for item in statuses)
        if scope != "map-tf" or summary["valid"] != 20:
            problems.add("series.position_unavailable")
    summary["position_usable"] = not problems
    if layout_path is not None:
        _review_layout(summary, statuses, _local_input(layout_path), problems)
    summary["complete"] = not problems
    report["blockers"].extend(sorted(problems))
    caps = report["capabilities"]
    caps["工作图与拓扑"] = "仅回放同图，拓扑未核" if summary["position_usable"] else "连续帧待核"
    caps["定位与坐标系"] = "仅回放连续定位，坐标系未核" if summary["position_usable"] else "连续帧待核"
    if scope == "full":
        for name in ("双槽电池", "急停与报警位", "运控状态"):
            caps[name] = "仅回放摘要" if summary["telemetry_complete"] else "连续帧待核"


def _local_input(name: str) -> object:
    if name == "-":
        return _read(sys.stdin.buffer)
    if "://" in name or name.replace("\\", "/").startswith("//"):
        raise ValueError
    path = Path(name).absolute()
    if os.name == "nt":
        from ctypes import windll
        # Mapped network drives and Windows device namespaces are not local exports.
        if not re.fullmatch(r"[A-Za-z]:", path.drive) or windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3):
            raise ValueError
    if any(p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
           for p in (*reversed(path.parents), path)) or not path.is_file():
        raise ValueError
    with path.open("rb") as stream:
        return _read(stream)


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse otherwise echoes paths, unknown switches and invalid values.
        self.exit(2, "参数无效，请运行 robot --help 查看离线用法。\n")


def _print_summary(report: dict) -> None:
    print("本机离线盘点 · 未核实设备来源 · 未签收 · 禁止运动")
    for name, key in (("只读子包校验", "readonly_manifest"), ("缺源保护自检", "readonly_selftest"),
                      ("11 点位目录一致性", "poi_contract")):
        print(name, {True: "符合", False: "异常", None: "未执行"}[report["checks"][key]])
    print("资料来源", report["evidence"], "整机版本", report["software_version"] or "待核")
    if "field_readings" in report:
        readings = report["field_readings"]
        for index, slot in enumerate(readings["slots"]):
            charge = slot["charge_pct"]
            print("电池槽", index, {True: "已接", False: "未接", None: "未知"}[slot["connected"]],
                  "电量未知" if charge is None else f"{charge}%",
                  {True: "异常位正常", None: "异常位未确认"}[slot["normal"]])
        print("急停", {True: "触发", False: "导出值明确解除", None: "未知"}[readings["estop_active"]])
        for name, key in (("触发的急停位", "stop_flags_asserted"), ("触发的报警位", "alarms_asserted")):
            print(name, readings[key] if readings[key] is not None else "未知")
    if "distinct_readings" in report:
        print("按源时间去重的读数", report["distinct_readings"])
    if report["status_scope"]:
        print("快照范围", report["status_scope"])
    if "series" in report:
        series = report["series"]
        print("回放帧数", series["samples"], "单帧有效", series["valid"] if series["valid"] is not None else "待核")
        for name, key in (("离线窗口", "complete"), ("定位可用性", "position_usable"),
                          ("完整遥测摘要", "telemetry_complete"), ("同图文档", "layout_match"),
                          ("11 点绑定", "bindings_complete")):
            print(name, {True: "仅回放符合", False: "未通过", None: "未核"}[series[key]])
    for key, value in report["capabilities"].items():
        print(f"  {key}  {value}")
    if report["poi_names"]:
        print("待逐点签收  " + "、".join(report["poi_names"]))
    if report["blockers"]:
        print("阻断项  " + "、".join(report["blockers"]))
    if report.get("diagnostics"):
        print("读数诊断  " + "、".join(report["diagnostics"]))


def main(argv=None) -> int:
    parser = _Parser(description="离线盘点 A 只读包和脱敏资料，不连接设备。", allow_abbrev=False)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--field-template", action="store_true", help="仅输出 A 的空白首检 JSON，不连接设备")
    source.add_argument("--rpc", metavar="FILE", help="回看脱敏运控、告警数和工作图存在性摘要，不作安全判定")
    source.add_argument("--field", metavar="FILE", help="脱敏 fieldcheck 导出，AimRT 转写须加 --aimrt-json，- 代表标准输入")
    source.add_argument("--status", metavar="FILE", help="已采集的只读状态 JSON，- 代表标准输入")
    source.add_argument("--series", metavar="FILE", help="离线核验同一坐标系的连续 20 帧状态")
    parser.add_argument("--layout", metavar="FILE", help="仅与 --series 配套，核对 A 本地导航文档及 11 点绑定")
    parser.add_argument("--now-ms", type=int, help="仅与 --field 配套，使用导出端同一单调时钟")
    parser.add_argument("--aimrt-json", action="store_true", help="仅与 --field 配套，将 AimRT 可自动填入的安全读数视为未知")
    parser.add_argument("--json", action="store_true", help="仅在标准输出写脱敏 JSON")
    args = parser.parse_args(argv)
    if (args.field is not None) != (args.now_ms is not None) or (args.now_ms or 0) < 0:
        parser.error("clock")
    if args.aimrt_json and args.field is None:
        parser.error("aimrt")
    if args.layout is not None and (args.series is None or args.series == args.layout == "-"):
        parser.error("layout")
    if args.field_template:
        print(json.dumps(_template(), indent=2))
        return 0
    report = inventory()
    try:
        if args.rpc is not None:
            _review_rpc(report, _local_input(args.rpc))
        elif args.field is not None:
            _review_field(report, _local_input(args.field), args.now_ms, aimrt_json=args.aimrt_json)
        elif args.status is not None:
            _review_status(report, _local_input(args.status))
        elif args.series is not None:
            _review_series(report, _local_input(args.series), args.layout)
        else:
            report["blockers"].append("field.not_sampled")
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        print("本机资料格式、路径或回放时钟无效，未作现场判定。", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    else:
        _print_summary(report)
    return int(not report["software_ok"] or (report["evidence"] != "none" and bool(report["blockers"])))


if __name__ == "__main__":
    raise SystemExit(main())
