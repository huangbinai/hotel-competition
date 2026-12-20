"""Supervised single-phrase AimDK check. No SDK, audio capture or configuration writes."""

from datetime import datetime
import inspect
import json
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from deploy.scripts import voice_probe as voice
from deploy.scripts.voice_probe import query


PHRASE = "您好，这是酒店语音测试。"
STATES = ("Begin", "Playing", "End", "Stop", "Error", "InQue", "NOTInQue")
PREFIX = b"NANHU_TTS "


def precheck():
    mdu, hdu = "10.42.10.12", "10.42.10.10"
    motion = query(mdu, 56322, "MotionControlActionService/GetAction", {}).get("info")
    alerts = query(mdu, 50587, "HDSService/GetAlertList", {}, optional_header=True).get("data")
    guard = (isinstance(motion, dict) and motion.get("current_action") == "MotionControlAction_PASSIVE"
             and motion.get("status") == "MotionControlActionStatus_RUNNING"
             and isinstance(alerts, dict) and alerts.get("alerts") == [])
    result = {"guard": guard, "mode": None, "voice_enabled": None}
    if guard:
        data = query(hdu, 59301, "AgentControlService/GetAgentPropertiesRequest", {"property_ids": [2]})
        contents = data.get("contents")
        properties = contents.get("properties") if isinstance(contents, dict) else None
        if isinstance(properties, dict) and properties.get("2") in ("normal", "voice_face", "only_voice"):
            result["mode"] = properties["2"]
        data = query(hdu, 59301, "AgentControlService/GetVoiceEnable", {})
        if type(data.get("enable_voice")) is bool and not any(
                isinstance(data.get(key), dict) and "enable_voice" in data[key] for key in ("data", "contents")):
            result["voice_enabled"] = data["enable_voice"]
    return result


def single_phrase(result):
    # This hearing trial is approved only with interaction still silent.
    if not result["guard"] or result["mode"] != "normal" or result["voice_enabled"] is not False:
        return result
    trace = secrets.token_hex(16)
    body = {"trace_id": trace, "domain": "nanhu", "priority_level": "INTERACTION_L6",
            "text": PHRASE, "is_interrupted": False}
    result.update(attempted=True, accepted=False, states=[])
    ack = query("10.42.10.10", 59301, "TTSService/PlayTTS", body, optional_header=True)
    returned = ack.get("trace_id")
    flags = [ack[k] for k in ("is_sucess", "is_success") if k in ack]
    if (not flags or not all(flag is True for flag in flags) or ack.get("error_message", "") != ""
            or ack.get("domain") != "nanhu" or ack.get("text") != PHRASE
            or not isinstance(returned, str) or not re.fullmatch(trace + r"(?:_[A-Za-z0-9_-]{1,96})?", returned)):
        return result
    result["accepted"] = True
    # The status RPC takes the caller-supplied ID. Some firmware omits the echo.
    for index in range(6):
        if index:
            time.sleep(1.1)  # vendor's short-window poll rate is strictly below 1 Hz
        reply = query("10.42.10.10", 59301, "TTSService/GetAudioStatus", {"trace_id": trace}, optional_header=True)
        obj = reply.get("tts_status")
        if not isinstance(obj, dict):
            break
        ids = [row["trace_id"] for row in (reply, obj) if "trace_id" in row]
        state = next((s for s in STATES if obj.get("tts_status") == "TTSStatusType_" + s), None)
        if not state or any(value not in ("", trace, returned) for value in ids):
            break
        if obj.get("error_message", "") or reply.get("error_message", ""):
            state = "Error"
        result["states"].append([state, any(ids)])
        # A first NOTInQue can precede asynchronous queue insertion. Never resend.
        if state in ("Stop", "Error", "End"):
            break
    return result


def request(alias, play):
    command, _ = voice.ssh_request(alias)
    command[-1] = "timeout -k 3s 24s /usr/bin/python3 -I -B -S -"
    source = ("import json, resource, secrets, re, time\nfrom http.client import HTTPConnection, HTTPException\n"
              "resource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n"
              + "\n".join(inspect.getsource(fn) for fn in (voice.unique_object, query, precheck))
              + "\nresult = precheck()\n")
    if play:
        source += (f"PHRASE = {ascii(PHRASE)}\nSTATES = {STATES!r}\n" + inspect.getsource(single_phrase)
                   + "\nsingle_phrase(result)\n")
    source += f"print({PREFIX.decode()!r} + json.dumps(result, allow_nan=False))\n"
    return command, source.encode()


def validated(packet, play):
    if (not isinstance(packet, dict) or type(packet.get("guard")) is not bool
            or packet.get("mode") not in (None, "normal", "voice_face", "only_voice")
            or type(packet.get("voice_enabled")) not in (bool, type(None))):
        raise ValueError()
    keys = {"guard", "mode", "voice_enabled"}
    if not packet["guard"] and (packet["mode"] is not None or packet["voice_enabled"] is not None):
        raise ValueError()
    attempted = play and packet["guard"] and packet["mode"] == "normal" and packet["voice_enabled"] is False
    if attempted:
        keys.update(("attempted", "accepted", "states"))
        if (packet.get("attempted") is not True or type(packet.get("accepted")) is not bool
                or not isinstance(packet.get("states"), list) or len(packet["states"]) > 6
                or (not packet["accepted"] and packet["states"])):
            raise ValueError()
        for i, pair in enumerate(packet["states"]):
            if (not isinstance(pair, list) or len(pair) != 2 or pair[0] not in STATES or type(pair[1]) is not bool
                    or (pair[0] in ("Stop", "Error", "End") and i != len(packet["states"]) - 1)):
                raise ValueError()
    if set(packet) != keys:
        raise ValueError()
    return packet


def capture(alias, play):
    cmd, source = request(alias, play)
    with voice.observation_slot(voice.HOME) as reserve:
        proc = subprocess.run(cmd, input=source, capture_output=True, timeout=40, check=True)
        lines = [x[len(PREFIX):] for x in proc.stdout.splitlines() if x.startswith(PREFIX)]
        if len(lines) != 1 or len(lines[0]) > 1024:
            raise ValueError()
        data = validated(json.loads(lines[0], object_pairs_hook=voice.unique_object), play)
        reserve(55 if play else 5.1)
        return data


def main(argv=None):
    parser = voice.ProbeParser(description="默认只读检查。现场有人监护、无其他播报或试验且交互静默时才可单句听测。",
                               allow_abbrev=False)
    parser.add_argument("--ssh-alias", required=True)
    parser.add_argument("--supervised-once", action="store_true", help=f"确认本次已获授权，仅播一次“{PHRASE}”")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    play = args.supervised_once
    report = {"start": datetime.now().astimezone().isoformat(timespec="seconds"),
              "supervised_once": play, "attempted": None if play else False, "accepted": None,
              "matched_end": False, "first_audio_ms": None, "heard": None, "field_accepted": False,
              "motion_authorized": False, "binding_verified": False}
    try:
        data = capture(args.ssh_alias, play)
        report.update(attempted=False)
        report.update(data)
        report["matched_end"] = data.get("states", [])[-1:] == [["End", True]]
        if not data["guard"] or data["mode"] is None or data["voice_enabled"] is None:
            report["issue"] = "precheck"
        elif play and not report["attempted"]:
            report["issue"] = "mode_changed"
        elif play and not report["accepted"]:
            report["issue"] = "acceptance_unconfirmed"
        elif play and not report["matched_end"]:
            report["issue"] = "end_unconfirmed"
    except voice.WindowBusy:
        report.update(attempted=False, issue="busy")
    except (OSError, subprocess.SubprocessError):
        report["issue"] = "transport"
    except (KeyError, ValueError, TypeError, RecursionError):
        report["issue"] = "invalid"
    report["end"] = datetime.now().astimezone().isoformat(timespec="seconds")
    if not args.json:
        print("单句听测，禁止自动重发。" if play else "交互模式只读核查。", "实际听感需现场确认。")
    print(json.dumps(report, allow_nan=False))
    return int("issue" in report)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
