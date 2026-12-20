"""Exercise the exact generated program with synthetic RPCs, never a live HDU."""

from contextlib import redirect_stdout
import http.client
import io
import json
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from deploy.scripts import tts_trial as trial


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    def forbidden(*args, **kw):
        pytest.fail("unexpected I/O")

    monkeypatch.setattr(trial.voice, "HOME", tmp_path)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(http.client, "HTTPConnection", forbidden)
    monkeypatch.setattr(trial, "query", trial.voice.query)
    monkeypatch.setitem(sys.modules, "resource", SimpleNamespace(RLIMIT_CORE=1, setrlimit=lambda *a: None))


def simulate(monkeypatch, *, play=True, replace=None, ack=None, states=()):
    calls, sleeps = [], []
    trace = "a" * 32
    responses = {
        "GetAction": {"header": {"code": "0"}, "info": {"current_action": "MotionControlAction_PASSIVE",
                                                        "status": "MotionControlActionStatus_RUNNING"}},
        "GetAlertList": {"data": {"alerts": []}},
        "GetAgentPropertiesRequest": {"header": {"code": "0"}, "contents": {"properties": {"2": "normal"}}},
        "GetVoiceEnable": {"header": {"code": "0"}, "enable_voice": False},
        "PlayTTS": {"trace_id": trace + "_suffix", "text": trial.PHRASE, "domain": "nanhu",
                    "is_sucess": True, "error_message": "", **(ack or {})},
        **(replace or {}),
    }
    statuses = iter(states)

    class FakeHTTP:
        def __init__(self, host, port, timeout):
            assert timeout == 1.5
            self.address = (host, port)

        def request(self, method, path, payload, headers):
            self.name = path.rsplit("/", 1)[-1]
            assert method == "POST"
            if self.name in ("GetAction", "GetAlertList"):
                assert self.address == ("10.42.10.12", 56322 if self.name == "GetAction" else 50587)
            else:
                assert self.address == ("10.42.10.10", 59301)
            calls.append(self.name)
            body = json.loads(payload)
            if self.name == "PlayTTS":
                assert body == {"text": "您好，这是酒店语音测试。", "domain": "nanhu", "trace_id": trace,
                                "priority_level": "INTERACTION_L6", "is_interrupted": False}
            elif self.name == "GetAudioStatus":
                assert body == {"trace_id": trace}
            elif self.name == "GetAgentPropertiesRequest":
                assert body == {"property_ids": [2]}
            else:
                assert body == {}

        def getresponse(self):
            if self.name == "GetAudioStatus":
                value = next(statuses)
                obj = value if isinstance(value, dict) else {"trace_id": trace, "tts_status": "TTSStatusType_" + value}
                value = {"tts_status": obj}
            else:
                value = responses[self.name]
            if isinstance(value, Exception):
                raise value
            return SimpleNamespace(status=200, read=lambda n: json.dumps(value).encode()[:n])

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", FakeHTTP)
    monkeypatch.setattr(time, "sleep", sleeps.append)
    monkeypatch.setattr(trial.secrets, "token_hex", lambda n: trace)
    cmd, source = trial.request("test-only", play)
    assert cmd[-2] == "test-only" and "StrictHostKeyChecking=yes" in cmd
    assert (b"PlayTTS" in source) is play
    for word in (b"SetAction", b"SetVoice", b"SetAgent", b"StopTTS", b"ConfigControl", b"open(", b"PlayMedia"):
        assert word not in source
    with redirect_stdout(io.StringIO()) as out:
        exec(compile(source, "<synthetic-hdu>", "exec"), {})
    text = out.getvalue()
    assert trace not in text and "private" not in text and text.startswith(trial.PREFIX.decode())
    result = trial.validated(json.loads(text.removeprefix(trial.PREFIX.decode())), play)
    assert calls.count("PlayTTS") <= 1 and calls.count("GetAudioStatus") <= 6
    assert len(sleeps) == max(0, calls.count("GetAudioStatus") - 1) and all(x > 1 for x in sleeps)
    return result, calls


def test_read_only_mode_excludes_playback_source(monkeypatch):
    result, calls = simulate(monkeypatch, play=False)
    assert result == {"guard": True, "mode": "normal", "voice_enabled": False}
    assert calls == ["GetAction", "GetAlertList", "GetAgentPropertiesRequest", "GetVoiceEnable"]


@pytest.mark.parametrize("replacement", [
    {"GetAction": {}}, {"GetAlertList": {"data": {"alerts": ["private"]}}},
    {"GetAgentPropertiesRequest": {"header": {"code": "0"}, "contents": {"properties": {"2": "only_voice"}}}},
    {"GetAgentPropertiesRequest": {"contents": {"properties": {"2": "normal"}}}},
    {"GetVoiceEnable": {"header": {"code": "0"}, "enable_voice": True}},
    {"GetVoiceEnable": {"header": {"code": "0"}, "enable_voice": 0}},
    {"GetVoiceEnable": {"header": {"code": "0"}, "enable_voice": False, "data": {"enable_voice": False}}},
    {"GetVoiceEnable": OSError("private")},
])
def test_guard_never_plays_on_mismatch_or_unknown(monkeypatch, replacement):
    result, calls = simulate(monkeypatch, replace=replacement)
    assert not result.get("attempted") and "PlayTTS" not in calls and "GetAudioStatus" not in calls


@pytest.mark.parametrize("change", [
    {"is_sucess": 1}, {"is_success": False}, {"text": "private"}, {"domain": "private"},
    {"trace_id": "private"}, {"error_message": "private"}, {"header": {"code": "1"}},
])
def test_bad_acceptance_never_causes_resend(monkeypatch, change):
    result, calls = simulate(monkeypatch, ack=change)
    assert result["attempted"] and not result["accepted"] and result["states"] == []
    assert calls.count("PlayTTS") == 1 and calls[-1] == "PlayTTS"


@pytest.mark.parametrize("states, expected", [
    (["NOTInQue", "Playing", "End"], [["NOTInQue", True], ["Playing", True], ["End", True]]),
    (["NOTInQue"] * 6, [["NOTInQue", True]] * 6),
    (["Playing", "Stop"], [["Playing", True], ["Stop", True]]),
    ([{"tts_status": "TTSStatusType_End", "trace_id": "private"}], []),
    ([{"tts_status": "TTSStatusType_End", "trace_id": ""}], [["End", False]]),
    ([{"tts_status": "TTSStatusType_End", "trace_id": "a" * 32 + "_suffix"}], [["End", True]]),
    ([{"tts_status": "TTSStatusType_End", "trace_id": "a" * 32, "error_message": "private"}], [["Error", True]]),
])
def test_trace_boundaries_and_no_replay(monkeypatch, states, expected):
    result, calls = simulate(monkeypatch, states=states)
    assert calls.count("PlayTTS") == 1 and result["accepted"] and result["states"] == expected


@pytest.mark.parametrize("states, code", [([["End", True]], 0), ([["End", False]], 1),
                                        ([["Playing", True], ["NOTInQue", True]], 1), ([], 1)])
def test_cli_separates_hearing_from_protocol(monkeypatch, capsys, states, code):
    packet = {"guard": True, "mode": "normal", "voice_enabled": False, "attempted": True,
              "accepted": True, "states": states}
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(stdout=trial.PREFIX + json.dumps(packet).encode())

    monkeypatch.setattr(subprocess, "run", fake_run)
    args = ["--ssh-alias", "test-only", "--supervised-once", "--json"]
    assert trial.main(args) == code
    data = json.loads(capsys.readouterr().out)
    assert data["matched_end"] is (code == 0) and data["heard"] is data["first_audio_ms"] is None
    assert not data["binding_verified"] and not data["motion_authorized"] and not data["field_accepted"]
    assert trial.main(args) == 1 and json.loads(capsys.readouterr().out)["issue"] == "busy"
    assert len(calls) == 1


def test_transport_failure_keeps_attempt_unknown_and_cooldown(monkeypatch, capsys):
    def failed(command, **kwargs):
        raise subprocess.TimeoutExpired(command, 40, output=b"private")

    monkeypatch.setattr(subprocess, "run", failed)
    args = ["--ssh-alias", "test-only", "--supervised-once", "--json"]
    assert trial.main(args) == 1
    text = capsys.readouterr().out
    assert "private" not in text and json.loads(text)["attempted"] is None
    assert trial.main(args) == 1 and json.loads(capsys.readouterr().out)["issue"] == "busy"


def test_rejects_unknown_switches_and_tampered_results(capsys):
    with pytest.raises(SystemExit):
        trial.main(["--ssh-alias", "test-only", "--text", "private"])
    assert "private" not in capsys.readouterr().err
    for change in ({"heard": True}, {"mode": "private"}, {"states": [["End", 1]]}, {"guard": False},
                   {"states": [["Stop", True], ["End", True]]}, {"states": [["InQue", True]] * 7}):
        with pytest.raises(ValueError):
            trial.validated({"guard": True, "mode": "normal", "voice_enabled": False, "attempted": True,
                             "accepted": True, "states": [], **change}, True)
