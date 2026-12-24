"""M11.4 Wave 2 integration checks for hotelctl wiring and cross-lane state interoperability."""

from __future__ import annotations

import json
import sys

import pytest

from deploy.scripts import hotelctl as ctl
from deploy.scripts import live_bindings as lb
from deploy.scripts import live_robot as lr
from modules.module_a_nav.live.nav_executor import POI_IDS


M11_COMMANDS = {
    "live-a": "live_robot.py",
    "bindings": "live_bindings.py",
    "live-rehearse": "live_e2e_rehearsal.py",
    "cloud-sync": "cloud_sync_check.py",
}


def _calibrated_bindings(map_id: int = 17) -> dict:
    return {
        "map_id": map_id,
        "pois": {
            poi: {
                "target": {
                    "source": "live_capture",
                    "id": idx,
                    "x": float(idx),
                    "y": float(idx) * 0.5,
                    "yaw": 0.0,
                },
                "floor": "1F",
            }
            for idx, poi in enumerate(sorted(POI_IDS), 1)
        },
    }


def test_hotelctl_registers_all_m11_tools():
    for command, script in M11_COMMANDS.items():
        assert ctl.TOOLS[command] == script
        assert (ctl.HERE / script).is_file()


def test_live_a_forwarding_passes_windows_identity_env_and_strips_secrets(monkeypatch):
    captured: dict = {}

    def fake_call(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return 0

    monkeypatch.setattr(ctl.subprocess, "call", fake_call)
    monkeypatch.setenv("PROGRAMDATA", "C:\\ProgramData")
    monkeypatch.setenv("USERNAME", "operator")
    monkeypatch.setenv("USERDOMAIN", "WORKGROUP")
    monkeypatch.setenv("AGIBOT_APP_ID", "must-not-leak")
    monkeypatch.setenv("HUB_DB_PATH", "C:\\must-not-leak.sqlite3")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")

    assert ctl.main(["live-a", "status", "--json"]) == 0
    assert captured["argv"] == [sys.executable, "-B", str(ctl.HERE / "live_robot.py"), "status", "--json"]
    assert captured["kwargs"]["cwd"] == ctl.ROOT
    child_env = captured["kwargs"]["env"]
    assert child_env["PROGRAMDATA"] == "C:\\ProgramData"
    assert child_env["USERNAME"] == "operator"
    assert child_env["USERDOMAIN"] == "WORKGROUP"
    assert not {"AGIBOT_APP_ID", "HUB_DB_PATH", "HTTP_PROXY"} & child_env.keys()


@pytest.mark.parametrize("command,args", [
    ("bindings", ["validate", "runtime/fake.json", "--json"]),
    ("live-rehearse", ["--json"]),
    ("cloud-sync", ["--json"]),
])
def test_other_m11_commands_forward_args_with_repo_cwd(monkeypatch, command, args):
    captured: dict = {}

    def fake_call(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return 0

    monkeypatch.setattr(ctl.subprocess, "call", fake_call)
    assert ctl.main([command, *args]) == 0
    assert captured["argv"] == [sys.executable, "-B", str(ctl.HERE / M11_COMMANDS[command]), *args]
    assert captured["kwargs"]["cwd"] == ctl.ROOT


def test_hotelctl_bindings_stack_check_runs_readonly_json(tmp_path, capfd):
    rc = ctl.main([
        "bindings",
        "stack-check",
        "--d-env", str(tmp_path / "missing.env"),
        "--live-a-state", str(tmp_path / "missing-a.json"),
        "--local-d-state", str(tmp_path / "missing-d.json"),
        "--json",
    ])
    assert rc == 0
    report = json.loads(capfd.readouterr().out)
    assert report["ok"] is True
    by_name = {row["name"]: row["status"] for row in report["checks"]}
    assert by_name["poi_catalog_sync"] == "pass"
    assert by_name["da2df29_integrity"] == "pass"
    assert by_name["module_a_bindings"] == "skip"
    assert by_name["module_a_bridge"] == "skip"


def test_live_robot_state_interoperates_with_live_bindings_stack_check(tmp_path, monkeypatch, capsys):
    bindings_file = tmp_path / "bindings.json"
    bindings_file.write_text(json.dumps(_calibrated_bindings(), indent=2) + "\n", encoding="utf-8")

    monkeypatch.setattr(lr, "HOME", tmp_path)
    state = {
        "run_id": "a" * 32,
        "mode": "observe",
        "allow_live_motion": False,
        "ssh_host": "a3u-test-robot",
        "bridge_url": "http://127.0.0.1:18739",
        "hub_url": "ws://127.0.0.1:18080",
        "device_id": "a3u-nanhu-01",
        "bindings_path": str(bindings_file),
        "controller_pid": None,
        "tunnel_pid": None,
        "started_at": "2026-12-24T13:00:00+08:00",
    }
    lr.write_state(state, "stopped")

    rc = lb.main([
        "stack-check",
        "--live-a-state", str(tmp_path / "live-a-state.json"),
        "--d-env", str(tmp_path / "missing.env"),
        "--local-d-state", str(tmp_path / "missing-d.json"),
        "--json",
    ])
    assert rc == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True
    by_name = {row["name"]: row["status"] for row in report["checks"]}
    assert by_name["module_a_bindings"] == "pass"
    assert by_name["module_a_bridge"] == "skip"
