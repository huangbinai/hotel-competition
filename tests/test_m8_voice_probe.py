"""Synthetic RPC and SSH replies only. Do not access a device or any network."""

import http.client
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from deploy.scripts import voice_probe as voice
from deploy.scripts.robot_observe import WindowBusy, observation_slot


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected external I/O")

    monkeypatch.setattr(voice, "HOME", tmp_path)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(http.client, "HTTPConnection", forbidden)
    monkeypatch.setattr(voice, "HTTPConnection", forbidden)


def replies():
    return [
        {"header": {"code": "0"}, "info": {"current_action": "MotionControlAction_PASSIVE",
                                            "status": "MotionControlActionStatus_RUNNING"}},
        {"data": {"alerts": []}},
        {"header": {"code": "0"}, "enable_voice": False},
        {"tts_status": {"tts_status": "TTSStatusType_NOTInQue", "trace_id": ""}},
        {"header": {"code": "0"}, "resources": [{"resource_type": "RESOURCE_TYPE_EMOTICON", "name": "private"},
                                               {"resource_type": 2, "path": "private"}]},
    ]


def fake_hdu(monkeypatch, data):
    calls = []

    class Connection:
        def __init__(self, host, port, timeout):
            assert timeout == 1.5
            self.host, self.port = host, port

        def request(self, method, path, payload, headers):
            assert method == "POST" and headers == {"Content-Type": "application/json"}
            assert path.startswith("/rpc/aimdk.protocol.")
            calls.append((self.host, self.port, path.split(".")[-1], json.loads(payload)))

        def getresponse(self):
            body = data[len(calls) - 1]
            if isinstance(body, Exception):
                raise body
            status = 200
            if isinstance(body, tuple):
                status, body = body
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            return SimpleNamespace(status=status, read=lambda limit: body[:limit])

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    monkeypatch.setattr(voice, "HTTPConnection", Connection)
    return calls


def test_device_source_is_bounded_and_minimizes_before_returning(monkeypatch, capsys):
    calls = fake_hdu(monkeypatch, replies())
    command, source = voice.ssh_request("approved-hdu")
    assert command[0] == "ssh" and command[-2] == "approved-hdu"
    assert command[-1] == "timeout -k 3s 15s /usr/bin/python3 -I -B -S -"
    assert {"BatchMode=yes", "ClearAllForwardings=yes", "StrictHostKeyChecking=yes", "UpdateHostKeys=no",
            "ForwardAgent=no", "ForwardX11=no", "ConnectTimeout=8"} <= set(command)
    for blocked in (b"approved-hdu", b"PlayTTS", b"SetVoice", b"SetAction", b"CreateResource",
                    b"DeleteResource", b"SetEmergency", b"rclpy", b"open("):
        assert blocked not in source
    monkeypatch.setitem(sys.modules, "resource", SimpleNamespace(RLIMIT_CORE=1, setrlimit=lambda *args: None))
    exec(compile(source, "<synthetic-hdu>", "exec"), {})
    output = capsys.readouterr().out
    assert output.startswith(voice.PREFIX) and "private" not in output
    event = json.loads(output[len(voice.PREFIX):])
    assert event == {"before": {"passive_running": True, "alerts": 0}, "voice_enabled": False,
                     "audio_status": "TTSStatusType_NOTInQue", "expression_count": 2}
    trace = calls[3][3]["trace_id"]
    assert len(trace) == 32 and trace not in output
    assert calls == [
        ("10.42.10.12", 56322, "MotionControlActionService/GetAction", {}),
        ("10.42.10.12", 50587, "HDSService/GetAlertList", {}),
        ("10.42.10.10", 59301, "AgentControlService/GetVoiceEnable", {}),
        ("10.42.10.10", 59301, "TTSService/GetAudioStatus", {"trace_id": trace}),
        ("10.42.10.10", 51049, "ResourceService/GetResourceList", {"resource_type": 2}),
    ]


@pytest.mark.parametrize("index, bad", [
    (0, {"header": {"code": "0"}, "info": {"current_action": "MotionControlAction_MOTION",
                                          "status": "MotionControlActionStatus_RUNNING"}}),
    (0, {"header": {"code": "0"}, "info": {"current_action": "MotionControlAction_PASSIVE"}}),
    (0, {"header": {"code": "1"}, "info": replies()[0]["info"]}),
    (0, {"info": replies()[0]["info"]}),
    (1, {"header": {"code": "1"}, "data": {"alerts": []}}),
    (1, {"code": "1", "data": {"alerts": []}}),
    (1, {"data": {"alerts": [{"text": "private"}]}}),
    (1, {"data": {"alerts": 0}}),
    (1, b'{"data":{"alerts":[{}],"alerts":[]}}'),
    (1, {"data": {}}), (1, (503, replies()[1])), (1, OSError("private")),
])
def test_guard_stops_before_hdu_queries(monkeypatch, index, bad):
    data = replies()
    data[index] = bad
    calls = fake_hdu(monkeypatch, data)
    saved = voice.summarize(voice.inspect_hdu())
    assert len(calls) == 2 and saved["issues"] == ["before"] and not saved["capture_complete"]
    assert all(saved[k] is None for k in ("voice_enabled", "audio_status", "expression_count"))
    assert "private" not in json.dumps(saved)


@pytest.mark.parametrize("index, bad, key", [
    (2, {"header": {"code": "0"}, "enable_voice": 0}, "voice_enabled"),
    (2, {"header": {"code": "0"}, "enable_voice": "false"}, "voice_enabled"),
    (2, {"header": {"code": "0"}, "enable_voice": False, "data": {"enable_voice": True}}, "voice_enabled"),
    (2, {"header": {"code": "1"}, "enable_voice": True}, "voice_enabled"),
    (3, {"header": {"code": "1"}, **replies()[3]}, "audio_status"),
    (3, {"code": "1", **replies()[3]}, "audio_status"),
    (3, {"tts_status": {"tts_status": "private"}}, "audio_status"),
    (3, {"tts_status": {"tts_status": "TTSStatusType_Playing", "trace_id": ""}}, "audio_status"),
    (3, {"tts_status": {"tts_status": "TTSStatusType_Playing"}}, "audio_status"),
    (3, {"trace_id": "private", **replies()[3]}, "audio_status"),
    (3, {"tts_status": {"tts_status": "TTSStatusType_NOTInQue", "trace_id": "private"}}, "audio_status"),
    (3, {"tts_status": "TTSStatusType_NOTInQue"}, "audio_status"),
    (4, {"resources": []}, "expression_count"),
    (4, {"header": {"code": "0"}, "resources": [{"resource_type": 2}, {"resource_type": 1}]}, "expression_count"),
    (4, {"header": {"code": "0"}, "resources": [{"resource_type": 2.0}]}, "expression_count"),
    (4, {"header": {"code": "0"}, "resources": ["private"]}, "expression_count"),
    (4, {"header": {"code": "0"}, "resources": None}, "expression_count"),
    pytest.param(4, b" " * 262145, "expression_count", id="oversize"),
])
def test_missing_or_untrusted_values_remain_unknown(monkeypatch, index, bad, key):
    data = replies()
    data[index] = bad
    fake_hdu(monkeypatch, data)
    saved = voice.summarize(voice.inspect_hdu())
    assert saved[key] is None and saved["issues"] == [key]
    assert not saved["capture_complete"] and "private" not in json.dumps(saved)


def test_explicit_empty_results_and_exact_query_trace(monkeypatch):
    data = replies()
    data[4]["resources"] = []
    monkeypatch.setattr(voice.secrets, "token_hex", lambda _: "probe-trace")
    data[3]["tts_status"].update(tts_status="TTSStatusType_Begin", trace_id="probe-trace")
    fake_hdu(monkeypatch, data)
    summary = voice.summarize(voice.inspect_hdu())
    assert summary["capture_complete"] and summary["expression_count"] == 0
    assert summary["audio_status"] == "TTSStatusType_Begin" and "probe-trace" not in json.dumps(summary)


def test_not_in_queue_can_omit_trace_without_proving_playback(monkeypatch):
    data = replies()
    del data[3]["tts_status"]["trace_id"]
    fake_hdu(monkeypatch, data)
    summary = voice.summarize(voice.inspect_hdu())
    assert summary["capture_complete"] and summary["audio_status"] == "TTSStatusType_NOTInQue"


@pytest.mark.parametrize("change", [
    {"expression_count": True}, {"expression_count": -1}, {"expression_count": 65537},
    {"before": {"passive_running": 1, "alerts": 0}}, {"before": {"passive_running": True, "alerts": False}},
    {"before": {"passive_running": False, "alerts": 0}}, {"before": {"passive_running": True, "alerts": 1}},
    {"voice_enabled": "private"}, {"audio_status": "private"}, {"raw": "private"}, {"motion_authorized": True},
])
def test_forbidden_or_invalid_remote_summary(monkeypatch, change):
    fake_hdu(monkeypatch, replies())
    with pytest.raises(ValueError):
        voice.summarize({**voice.inspect_hdu(), **change})


@pytest.mark.parametrize("mode", ["ok", "timeout", "duplicate", "missing", "malformed", "exit"])
def test_single_capture_uses_shared_cooldown_and_never_prints_raw(monkeypatch, capsys, mode):
    fake_hdu(monkeypatch, replies())
    packet = voice.inspect_hdu()
    now = 111
    monkeypatch.setattr("deploy.scripts.robot_observe.time.time", lambda: now)
    calls = []

    def fake(command, *, input, capture_output, check, timeout):
        calls.append(command)
        assert check and timeout == 30 and capture_output and input
        if mode == "timeout":
            raise subprocess.TimeoutExpired(command, timeout, output=b"private")
        if mode == "exit":
            raise subprocess.CalledProcessError(1, command, output=b"private")
        raw = b'{"private":1}' if mode == "malformed" else json.dumps(packet).encode()
        line = voice.PREFIX.encode() + raw + b"\n"
        return subprocess.CompletedProcess(command, 0, b"private\n" + line * {"duplicate": 2, "missing": 0}.get(mode, 1),
                                           b"private")

    monkeypatch.setattr(subprocess, "run", fake)
    options = ["--ssh-alias", "test-hdu", "--json"]
    assert voice.main(options) == int(mode != "ok")
    output = capsys.readouterr()
    assert "private" not in output.out and "test-hdu" not in output.out and not output.err
    saved = json.loads(output.out)
    assert saved["first_audio_ms"] is None
    assert all(saved[k] is False for k in ("playback_verified", "motion_authorized", "field_accepted"))
    assert saved["capture_complete"] is (mode == "ok")
    assert saved["issues"] == ([] if mode == "ok" else ["transport" if mode in ("timeout", "exit") else "invalid"])
    assert voice.main(options) == 1 and json.loads(capsys.readouterr().out)["issues"] == ["busy"]
    assert len(calls) == 1
    now += 6
    if mode == "ok":
        with observation_slot(voice.HOME):
            pass
    else:
        with pytest.raises(WindowBusy), observation_slot(voice.HOME):
            pytest.fail("failed transport or invalid reply shortened the lease")


def test_invalid_alias_and_observe_lock_never_open_ssh(capsys):
    for alias in ("other user", "user@host", "1.2.3.4", "host\nother", "-T"):
        with pytest.raises(ValueError):
            voice.ssh_request(alias)
    with pytest.raises(SystemExit):
        voice.main([])
    with pytest.raises(SystemExit) as exc:
        voice.main(["--ssh-alias", "test-hdu", "--play", "private"])
    assert exc.value.code == 2 and "private" not in capsys.readouterr().err
    with observation_slot(voice.HOME):
        assert voice.main(["--ssh-alias", "test-hdu", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["issues"] == ["busy"]
