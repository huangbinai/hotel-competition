"""Exercise only copied templates, temporary configuration and simulated Linux processes."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from dotenv import dotenv_values

from deploy.scripts import linux_services as svc


@pytest.fixture
def sandbox(tmp_path):
    root = tmp_path / "deployment test"
    root.mkdir()
    shutil.copyfile(svc.ROOT / ".env.example", root / ".env.example")
    b_dir = root / "modules/module_b_pms/config"
    b_dir.mkdir(parents=True)
    (b_dir / "config.ini").write_text("[server]\nhost=127.0.0.1\nport=8082\n", encoding="utf-8")
    (root / "runtime/pids").mkdir(parents=True)
    return root


@pytest.mark.parametrize(("args", "base", "ws", "hub_port"), [
    (["cloud_nginx", "--domain", "hotel.example.com"], "https://hotel.example.com", "wss://hotel.example.com", 8080),
    (["lan_fallback", "--ip", "192.168.10.25"], "https://192.168.10.25", "wss://192.168.10.25", 8080),
    (["lan_fallback", "--domain", "hotel.lan", "--port", "8443"], "https://hotel.lan:8443", "wss://hotel.lan:8443", 8080),
    (["lan_fallback", "--ip", "127.0.0.1", "--port", "18080"], "http://127.0.0.1:18080", "ws://127.0.0.1:18080", 18080),
])
def test_mode_switch_stages_then_validates(sandbox, args, base, ws, hub_port, monkeypatch):
    monkeypatch.setenv("HUB_HOST", "0.0.0.0")
    svc.switch_mode(sandbox, svc.parse_cli(["switch", *args]))
    path = sandbox / ".env"
    cfg, _ = svc.read_config(path)
    assert cfg.public_ws_url == ws and cfg.public_base_url == base
    assert cfg.hub_host == "127.0.0.1" and cfg.hub_port == hub_port
    assert cfg.hub_cors_origins == [base] and cfg.pms_public_view_url == base + "/pms/"
    assert dotenv_values(path)["HUB_NAV_REQUEST_URL"] == f"http://127.0.0.1:{hub_port}/api/hub/events/nav-request"
    assert not list(sandbox.glob(".env.candidate.*")) and b"\r" not in path.read_bytes()
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("args", [
    ["cloud_nginx", "--domain", "hotel.local/other"], ["lan_fallback", "--ip", "0.0.0.0"],
    ["lan_fallback", "--ip", "8.8.8.8"], ["lan_fallback", "--ip", "192.168.10.1", "--port", "0"],
    ["lan_fallback", "--ip", "192.168.10.1", "--port", "65536"],
    ["lan_fallback", "--ip", "192.168.10.1", "--bind-all"],
    ["lan_fallback", "--ip", "127.0.0.1", "--port", "8082"],
    ["cloud_nginx", "--ip", "127.0.0.1"], ["cloud_nginx", "--domain", "x.y\nHUB_PORT=9999"],
])
def test_rejected_switch_does_not_touch_existing_or_missing_env(sandbox, args):
    path = sandbox / ".env"
    for existing in (False, True):
        if existing:
            path.write_bytes(b"# keep me\nROBOT_DEVICE_ID=unit1\n")
        with pytest.raises((svc.GuardError, SystemExit, ValueError)):
            svc.switch_mode(sandbox, svc.parse_cli(["switch", *args]))
        assert path.exists() == existing
        if existing:
            assert path.read_bytes() == b"# keep me\nROBOT_DEVICE_ID=unit1\n"
        assert not list(sandbox.glob(".env.bak.*")) and not list(sandbox.glob(".env.candidate.*"))


def test_malformed_candidate_and_unrelated_values_are_preserved(sandbox, capsys):
    path = sandbox / ".env"
    original = b"# local settings\nKEEP='$(touch should-not-run)'\nADMIN_PASSWORD=fake-sensitive-value\n"
    args = svc.parse_cli(["switch", "lan_fallback", "--ip", "10.1.2.3"])
    for bad in (b"JWT_EXPIRE_MINUTES=no\n", b"HUB_HOST=x\nHUB_HOST=y\n", b"OTA_SCREEN_HOST=0.0.0.0\n"):
        path.write_bytes(original + bad)
        with pytest.raises((svc.GuardError, ValueError)):
            svc.switch_mode(sandbox, args)
        assert path.read_bytes() == original + bad
    path.write_bytes(original)
    svc.switch_mode(sandbox, args)
    assert path.read_bytes().startswith(original)
    backup, = sandbox.glob(".env.bak.*")
    assert backup.read_bytes() == original
    assert not (sandbox / "should-not-run").exists()
    assert "fake-sensitive-value" not in capsys.readouterr().out


def _bash():
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    if git:
        bash = Path(git).resolve().parents[1] / "bin/bash.exe"
        if bash.is_file():
            return str(bash)
    return None


@pytest.mark.skipif(not _bash(), reason="Bash not installed")
def test_shell_entrypoints_are_parseable_and_switch_works_in_copy(sandbox):
    scripts = sandbox / "deploy/scripts"
    scripts.mkdir(parents=True)
    for name in ("start_all", "stop_all", "health_check", "switch_mode"):
        path = scripts / f"{name}.sh"
        shutil.copyfile(svc.ROOT / "deploy/scripts" / path.name, path)
        subprocess.run([_bash(), "-n", path.name], cwd=scripts, check=True)
    shutil.copyfile(svc.ROOT / "deploy/scripts/linux_services.py", scripts / "linux_services.py")
    (sandbox / "hub").mkdir()
    shutil.copyfile(svc.ROOT / "hub/config.py", sandbox / "hub/config.py")
    interpreter = sandbox / ".venv/bin/python"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_bytes(b'#!/usr/bin/env bash\nexec "$TEST_PYTHON" "$@"\n')
    interpreter.chmod(0o700)
    result = subprocess.run(
        [_bash(), "switch_mode.sh", "lan_fallback", "--ip", "192.168.10.25"],
        cwd=scripts, env={**os.environ, "TEST_PYTHON": Path(sys.executable).as_posix()},
        check=True, capture_output=True, text=True, timeout=15,
    )
    assert "wss://192.168.10.25/ws/robot" in result.stdout
    assert "CHANGE_ME" not in result.stdout and (sandbox / ".env").is_file()


@pytest.fixture
def fake_linux(sandbox, monkeypatch):
    cfg = svc.HubConfig(admin_password="demo", jwt_secret="test", robot_device_token="unit-only")
    monkeypatch.setattr(svc, "unit_active", lambda name: False)
    monkeypatch.setattr(svc, "processes", lambda: [])
    monkeypatch.setattr(svc.socket, "socket", lambda: FakeSocket())
    monkeypatch.setattr(svc, "ready", lambda *args: {})
    commands = []

    class FakeSocket:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def setsockopt(self, *_):
            pass

        def bind(self, pair):
            assert pair[0] == "127.0.0.1"

    def spawn(command, **kwargs):
        commands.append((command, kwargs))
        return SimpleNamespace(pid=1000 + len(commands), poll=lambda: None)

    monkeypatch.setattr(svc.subprocess, "Popen", spawn)
    monkeypatch.setattr(svc, "os", SimpleNamespace(
        pidfd_open=lambda pid: pid + 1, close=lambda _: None, environ={"PATH": "test-only"},
    ))
    monkeypatch.setattr(svc, "identity", lambda pid, role, marker, root: {
        "pid": pid, "marker": marker, "ticks": "7777", "boot": "first-boot", "mock": False,
    })
    return cfg, commands, sandbox / "runtime/pids"


def test_default_only_b_server_and_hub_repeat_start_and_unique_d(sandbox, fake_linux):
    cfg, commands, pids = fake_linux
    for _ in range(2):
        svc.start(sandbox, pids, svc.parse_cli(["start"]), cfg, 8765)
    assert len(commands) == 2
    assert commands[0][0][-2:] == ["-m", "hotel_b"]
    assert commands[1][0][commands[1][0].index("--host") + 1] == "127.0.0.1"
    assert commands[1][1]["env"]["MOCK_ROBOT_ENABLED"] == "false"
    assert not (pids / "module_d.pid").exists()
    with pytest.raises(svc.GuardError, match="Running A mode differs"):
        svc.start(sandbox, pids, svc.parse_cli(["start", "--with-mock-a"]), cfg, 8765)
    for _ in range(2):
        svc.start(sandbox, pids, svc.parse_cli(["start", "--with-d", "--confirm-d-unique"]), cfg, 8765)
    assert len(commands) == 3 and commands[-1][0][-1] == "main.py"
    assert commands[-1][1]["env"]["OTA_SCREEN_HOST"] == "127.0.0.1"
    assert all(cfg.robot_device_token not in " ".join(cmd) for cmd, _ in commands)


@pytest.mark.parametrize("flags", [["--with-d"], ["--confirm-d-unique"], ["--skip-d", "--with-d"]])
def test_d_requires_an_explicit_unique_instance_confirmation(flags):
    with pytest.raises(SystemExit):
        svc.parse_cli(["start", *flags])


@pytest.mark.parametrize("conflict", ["receiver", "module_d", "systemd", "b_host", "placeholder"])
def test_preflight_conflicts_do_not_launch_any_service(sandbox, fake_linux, monkeypatch, conflict):
    cfg, commands, pids = fake_linux
    monkeypatch.setattr(svc, "processes", lambda: [(conflict, 1234)])
    if conflict == "systemd":
        monkeypatch.setattr(svc, "unit_active", lambda name: name == "hub_c")
    elif conflict == "b_host":
        (sandbox / "modules/module_b_pms/config/config.ini").write_text("[server]\nhost=auto\nport=8082\n")
    elif conflict == "placeholder":
        cfg.admin_password = "CHANGE_ME_STRONG_PASSWORD"
    with pytest.raises(svc.GuardError):
        svc.start(sandbox, pids, svc.parse_cli(["start", "--with-d", "--confirm-d-unique"]), cfg, 8765)
    assert not commands


def test_unknown_and_reused_pid_remain_untouched_and_only_verified_pidfd_gets_term(fake_linux, monkeypatch):
    _, _, pids = fake_linux
    path = pids / "hub_c.pid"
    send = Mock()
    monkeypatch.setattr(svc.signal, "pidfd_send_signal", send, raising=False)
    monkeypatch.setattr(svc.select, "select", lambda read, *a: (read, (), ()))
    record = {"pid": 1234, "marker": "a" * 32, "ticks": "7777", "boot": "first-boot", "mock": False}
    for bad in (1234, -1, {**record, "boot": "previous-boot"}, {**record, "ticks": "5555"}):
        path.write_text(json.dumps(bad))
        with pytest.raises(svc.GuardError):
            svc.stop_one(pids, "hub_c")
        assert path.is_file()
        send.assert_not_called()
    path.write_text(json.dumps(record))
    svc.stop_one(pids, "hub_c")
    send.assert_called_once_with(1235, svc.signal.SIGTERM)
    assert not path.exists()


def test_wrong_launch_marker_refuses_foreign_process_and_detects_d_and_receiver(sandbox, monkeypatch):
    proc = sandbox / "fake-proc"
    monkeypatch.setattr(svc, "PROC", proc)
    for pid, line in enumerate((b"python\0-m\0hotel_b.receiver\0", b"python\0/opt/03_hotel_agent_sdk/main.py\0",
                                b"python\0-X\0unrelated\0"), start=125):
        location = proc / str(pid)
        location.mkdir(parents=True)
        (location / "cmdline").write_bytes(line)
    assert set(svc.processes()) == {("receiver", 125), ("module_d", 126)}
    monkeypatch.setattr(svc.os, "geteuid", lambda: location.stat().st_uid, raising=False)
    (location / "cwd").mkdir()
    with pytest.raises(svc.GuardError, match="Foreign or reused"):
        svc.identity(127, "hub_c", "f" * 32, location / "cwd")


def test_startup_failure_rolls_back_only_services_launched_this_time(sandbox, fake_linux, monkeypatch):
    cfg, commands, pids = fake_linux
    svc.start(sandbox, pids, svc.parse_cli(["start", "--skip-b"]), cfg, 8765)
    assert len(commands) == 1
    stopped = []
    monkeypatch.setattr(svc, "stop_one", lambda folder, name: stopped.append(name))
    # D becomes active under a different manager while B is starting.
    checks = iter([[], [("module_d", 276)]])
    monkeypatch.setattr(svc, "processes", lambda: next(checks))
    with pytest.raises(svc.GuardError, match="became active"):
        svc.start(sandbox, pids, svc.parse_cli(["start", "--with-d", "--confirm-d-unique"]), cfg, 8765)
    assert stopped == ["module_b"] and len(commands) == 2
    assert (pids / "hub_c.pid").is_file()


def test_health_uses_readonly_db_and_d_is_optional(sandbox, monkeypatch, capsys):
    path = sandbox / "runtime/temporary.sqlite"
    cfg = svc.HubConfig(hub_db_path=path)
    monkeypatch.setattr(svc, "processes", lambda: [])

    def fetch(port, route):
        if port == 8765:
            raise ConnectionRefusedError
        return {"status": "ok", "deploy_mode": cfg.deploy_mode, "db_ok": True, "kpis": {},
                "robot": {"online": False}, "mutex": {"idle": True}, "secret": "never-print"}

    monkeypatch.setattr(svc, "fetch", fetch)
    with pytest.raises(sqlite3.OperationalError):
        svc.health(cfg, 8765, False)
    assert not path.exists()
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE events (id int)")
    db.close()
    svc.health(cfg, 8765, False)
    with pytest.raises(svc.GuardError, match="D HTTP"):
        svc.health(cfg, 8765, True)
    assert "never-print" not in capsys.readouterr().out
