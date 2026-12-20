"""One bounded, read-only inspection of the HDU voice and expression interfaces."""

import argparse
from datetime import datetime
from http.client import HTTPConnection, HTTPException
import inspect
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys


if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from deploy.scripts.hotelctl import HOME
from deploy.scripts.robot_observe import WindowBusy, observation_slot


AUDIO_STATES = ("TTSStatusType_NOTInQue", "TTSStatusType_InQue", "TTSStatusType_Begin",
                "TTSStatusType_Playing", "TTSStatusType_End")
PREFIX = "NANHU_VOICE "


class ProbeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "语音核查参数无效，请用 --help 查看说明。\n")


def unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate key")
    return result


def query(host, port, method, payload, *, optional_header=False):
    conn = HTTPConnection(host, port, timeout=1.5)
    try:
        conn.request("POST", "/rpc/aimdk.protocol." + method, json.dumps(payload).encode(),
                     {"Content-Type": "application/json"})
        response = conn.getresponse()
        raw = response.read(262145)
        if response.status != 200 or len(raw) > 262144:
            return {}
        value = json.loads(raw, object_pairs_hook=unique_object)
        if not isinstance(value, dict) or ("code" in value and value["code"] != "0"):
            return {}
        if optional_header and "header" not in value:
            return value
        header = value.get("header")
        return value if isinstance(header, dict) and header.get("code") == "0" else {}
    except (OSError, HTTPException, ValueError, RecursionError):
        return {}
    finally:
        conn.close()


def inspect_hdu():
    """This function runs on the HDU. Only the four allowlisted fields leave it."""
    mdu, hdu = "10.42.10.12", "10.42.10.10"
    motion = query(mdu, 56322, "MotionControlActionService/GetAction", {})
    alerts = query(mdu, 50587, "HDSService/GetAlertList", {}, optional_header=True)
    info, data = motion.get("info"), alerts.get("data")
    passive = (isinstance(info, dict) and info.get("current_action") == "MotionControlAction_PASSIVE"
               and info.get("status") == "MotionControlActionStatus_RUNNING")
    items = data.get("alerts") if isinstance(data, dict) else None
    count = len(items) if isinstance(items, list) else None
    result = {"before": {"passive_running": passive, "alerts": count},
              "voice_enabled": None, "audio_status": None, "expression_count": None}
    if not passive or count != 0:
        return result

    voice = query(hdu, 59301, "AgentControlService/GetVoiceEnable", {})
    values = [obj["enable_voice"] for obj in (voice, voice.get("data"), voice.get("contents"))
              if isinstance(obj, dict) and "enable_voice" in obj]
    if len(values) == 1 and type(values[0]) is bool:
        result["voice_enabled"] = values[0]

    # Never look up a business trace or treat NOTInQue as evidence of global silence.
    trace = secrets.token_hex(16)
    audio = query(hdu, 59301, "TTSService/GetAudioStatus", {"trace_id": trace}, optional_header=True)
    status = audio.get("tts_status")
    if isinstance(status, dict):
        state = status.get("tts_status")
        ids = [obj["trace_id"] for obj in (audio, status) if "trace_id" in obj]
        if (state in AUDIO_STATES and all(t == trace or t == "" for t in ids)
                and (state == "TTSStatusType_NOTInQue" or trace in ids)):
            result["audio_status"] = state

    resources = query(hdu, 51049, "ResourceService/GetResourceList", {"resource_type": 2}).get("resources")
    if isinstance(resources, list) and all(
            isinstance(row, dict) and (row.get("resource_type") == "RESOURCE_TYPE_EMOTICON"
                                       or type(row.get("resource_type")) is int and row["resource_type"] == 2)
            for row in resources):
        result["expression_count"] = len(resources)
    return result


def ssh_request(alias):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,62}", alias):
        raise ValueError("alias")
    command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes",
               "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "ConnectTimeout=8",
               "-o", "ForwardAgent=no", "-o", "ForwardX11=no", alias,
               "timeout -k 3s 15s /usr/bin/python3 -I -B -S -"]
    source = ("import json, resource, secrets\nfrom http.client import HTTPConnection, HTTPException\n"
              "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
              f"AUDIO_STATES = {AUDIO_STATES!r}\n"
              + "\n".join(inspect.getsource(fn) for fn in (unique_object, query, inspect_hdu))
              + f"\nprint({PREFIX!r} + json.dumps(inspect_hdu(), allow_nan=False))\n")
    return command, source.encode()


def summarize(data):
    if type(data) is not dict or set(data) != {"before", "voice_enabled", "audio_status", "expression_count"}:
        raise ValueError("shape")
    guard = data["before"]
    if type(guard) is not dict or set(guard) != {"passive_running", "alerts"}:
        raise ValueError("guard")
    voice, audio = data["voice_enabled"], data["audio_status"]
    if (type(guard["passive_running"]) is not bool or (voice is not None and type(voice) is not bool)
            or (audio is not None and audio not in AUDIO_STATES)):
        raise ValueError("status")
    for count in (guard["alerts"], data["expression_count"]):
        if count is not None and not (type(count) is int and 0 <= count <= 65536):
            raise ValueError("count")
    fields = ("voice_enabled", "audio_status", "expression_count")
    if guard != {"passive_running": True, "alerts": 0}:
        if any(data[k] is not None for k in fields):
            raise ValueError("guard bypass")
        issues = ["before"]
    else:
        issues = [k for k in fields if data[k] is None]
    return {**data, "capture_complete": not issues, "issues": issues}


def capture(alias):
    command, source = ssh_request(alias)
    with observation_slot(HOME) as reserve:
        proc = subprocess.run(command, input=source, capture_output=True, timeout=30, check=True)
        lines = [line[len(PREFIX):] for line in proc.stdout.splitlines() if line.startswith(PREFIX.encode())]
        if len(lines) != 1 or len(lines[0]) > 1024:
            raise ValueError("response")
        result = summarize(json.loads(lines[0], object_pairs_hook=unique_object))
        reserve(5.1)
        return result


def main(argv=None):
    parser = ProbeParser(description="单次核对已授权 HDU 的语音与表情接口，不播报、不切换模式。",
                         allow_abbrev=False)
    parser.add_argument("--ssh-alias", required=True, help="已核实的 SSH 主机别名")
    parser.add_argument("--json", action="store_true", help="仅输出脱敏摘要")
    args = parser.parse_args(argv)
    report = {"capture_complete": False, "motion_authorized": False, "field_accepted": False,
              "playback_verified": False, "first_audio_ms": None,
              "start": datetime.now().astimezone().isoformat(timespec="seconds")}
    try:
        report.update(capture(args.ssh_alias))
    except WindowBusy:
        report["issues"] = ["busy"]
    except (OSError, subprocess.SubprocessError):
        report["issues"] = ["transport"]
    except (TypeError, KeyError, ValueError, RecursionError):
        report["issues"] = ["invalid"]
    report["end"] = datetime.now().astimezone().isoformat(timespec="seconds")
    if args.json:
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    else:
        print("A3U 语音与表情只读核查 · 未播报 · 首音未测 · 不授权运动")
        if "before" in report:
            guard = report["before"]
            print("运控", "PASSIVE / RUNNING" if guard["passive_running"] else "被动运行未确认",
                  "· 当前告警数", guard["alerts"] if guard["alerts"] is not None else "未知")
            if "before" not in report["issues"]:
                print("语音开关", {True: "开", False: "关", None: "未知"}[report["voice_enabled"]],
                      "· 查询号状态", report["audio_status"] or "未知",
                      "· 表情列表项数", report["expression_count"] if report["expression_count"] is not None else "未知")
        if report["issues"]:
            print("待核查", "、".join(report["issues"]))
    return int(not report["capture_complete"])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
