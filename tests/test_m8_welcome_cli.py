"""The single-operator entry point keeps live checks explicit and secrets out of tools."""

import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest

from deploy.scripts import hotelctl


@pytest.mark.parametrize("command, script, args", [
    ("voice", "voice_probe.py", ["--ssh-alias", "test-only", "--json"]),
    ("tts", "tts_trial.py", ["--ssh-alias", "test-only", "--json"]),
    ("callbacks", "bridge_rehearsal.py", ["--json"]),
    ("qa-window", "qa_window.py", ["--template"]),
    ("dialogue", "dialogue_rehearsal.py", ["--json"]),
    ("audio", "audio_evidence.py", ["--input", "synthetic record.json", "--json"]),
])
def test_delegation_uses_isolated_interpreter_and_preserves_result(monkeypatch, command, script, args):
    for key in ("AGIBOT_APP_ID", "DIALOGUE_BASE_URL", "VOLC_ASR_API_KEY", "HUB_INGEST_TOKEN",
                "PYTHONPATH", "HTTP_PROXY", "HDU_ALIAS"):
        monkeypatch.setenv(key, "private-value")
    monkeypatch.setenv("PROGRAMDATA", "system-folder")
    runner = Mock(return_value=1)
    monkeypatch.setattr(hotelctl.subprocess, "call", runner)
    assert hotelctl.main([command, *args]) == 1
    runner.assert_called_once()
    argv, = runner.call_args.args
    assert argv == [sys.executable, "-B", str(hotelctl.HERE / script), *args]
    env = runner.call_args.kwargs["env"]
    assert "private-value" not in env.values()
    assert env.get("PROGRAMDATA") == ("system-folder" if command in {"voice", "tts"} else None)
    assert env["PYTHONUTF8"] == "1" and env["NO_PROXY"] == "127.0.0.1,localhost"


def test_menu_runs_only_offline_welcome_commands(monkeypatch):
    answers = iter(("15", "16", "17", "18", "0"))
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    runner = Mock(return_value=1)
    monkeypatch.setattr(hotelctl.subprocess, "call", runner)
    assert hotelctl.main(["menu"]) == 0
    assert [Path(c.args[0][2]).name for c in runner.call_args_list] == [
        "dialogue_rehearsal.py", "audio_evidence.py", "bridge_rehearsal.py", "qa_window.py"]


@pytest.mark.parametrize("args, expected", [
    (["voice", "--json"], 2), (["audio", "--json"], 1), (["audio", "--template"], 0),
    (["tts", "--supervised-once"], 2),
])
def test_command_without_field_inputs_never_implies_a_measurement(args, expected, tmp_path):
    result = subprocess.run([sys.executable, "-B", hotelctl.__file__, *args],
                            capture_output=True, timeout=20, cwd=tmp_path)
    assert result.returncode == expected
    if expected == 2:
        assert not result.stdout and result.stderr
    else:
        data = json.loads(result.stdout)
        if expected == 1:
            assert data["status"] == "not_sampled" and not data["field_accepted"]
            assert data["first_audio"]["samples"] == 0 and data["first_audio"]["p95_ms"] is None
        else:
            assert data["source"] == "blank" and data["declared_turns"] is None
    assert not list(tmp_path.iterdir())
