"""Offline check for pure-cloud CAG knowledge verification and locally bound hotel hooks."""

import json
import subprocess
import sys

import pytest

from deploy.scripts import hotel_ai_check as ai


def test_command_checks_knowledge_and_all_four_languages(tmp_path):
    args = [sys.executable, "-B", str(ai.ROOT / "deploy/scripts/hotelctl.py"), "ai", "--json"]
    proc = subprocess.run(args, cwd=tmp_path, capture_output=True, timeout=35)
    assert proc.returncode == 0 and not proc.stderr
    data = json.loads(proc.stdout)
    assert data["knowledge"]["provider"] == "inline_context"
    assert data["cases"] == 120
    assert data["loopback"] == {"mute_roundtrips": 4, "languages": 4, "checkin": 40,
                                "service_completed": 8, "ota_triggers": 12}
    assert not data["voice_ownership_verified"] and not data["production_ready"]


def test_cli_rejects_removed_legacy_flags(capsys):
    with pytest.raises(SystemExit) as error:
        ai.main(["--routes", "https://sensitive.invalid"])
    assert error.value.code == 2
    streams = capsys.readouterr()
    assert not streams.out and "sensitive" not in streams.err
