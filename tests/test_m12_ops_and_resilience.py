"""M12.6 tests: unified ops console, stale-lock cleanup, tunnel self-healing, and WSS diagnostics."""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import socket
import ssl
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from websockets.exceptions import ConnectionClosedError, InvalidStatus
from websockets.frames import Close
from websockets.http11 import Response

from deploy.scripts import hotelctl as ctl
from deploy.scripts import live_robot as lr
from deploy.scripts import local_dialogue as ld
from deploy.scripts import ops_console as ops
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub import client as ws_client

# Reuse Harness fixture from sibling test_m11_live_robot without requiring tests/__init__.py.
from pathlib import Path
_TESTS_DIR = str(Path(__file__).resolve().parent)
if _TESTS_DIR not in sys.path:
    sys.path.insert(0, _TESTS_DIR)

from test_m11_live_robot import (
    BRIDGE_TOKEN,
    DEVICE_TOKEN,
    Harness,
    INGEST_TOKEN,
    assert_clean,
    bindings as make_bindings,
)


@pytest.fixture
def live_lab(tmp_path, monkeypatch):
    fixture = Harness(tmp_path / "runtime/hotelctl")
    monkeypatch.setattr(lr, "HOME", fixture.home)
    for key in lr.DEFAULTS:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HUB_INGEST_TOKEN", INGEST_TOKEN)
    monkeypatch.setattr(subprocess, "run", fixture.run)
    monkeypatch.setattr(subprocess, "Popen", fixture.popen)
    monkeypatch.setattr(http.client, "HTTPConnection", fixture.connection)
    fixture.sock = Mock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = fixture.sock
    monkeypatch.setattr(lr, "socket", SimpleNamespace(
        socket=factory, AF_INET=2, SOCK_STREAM=1, SOL_SOCKET=1, SO_EXCLUSIVEADDRUSE=4))
    monkeypatch.setattr(lr, "time", SimpleNamespace(
        sleep=lambda seconds: time.sleep(min(seconds, .01)), monotonic=time.monotonic))
    yield fixture
    for child in fixture.children:
        child.returncode = 1
    for thread in fixture.threads:
        thread.join(timeout=3)
        assert not thread.is_alive()


def test_hotelctl_registers_ops_with_safe_env_forwarding(monkeypatch):
    assert ctl.TOOLS["ops"] == "ops_console.py"
    assert (ctl.HERE / "ops_console.py").is_file()
    captured: dict = {}

    def fake_call(argv, **kwargs):
        captured["argv"] = argv
        captured["kwargs"] = kwargs
        return 0

    monkeypatch.setattr(ctl.subprocess, "call", fake_call)
    monkeypatch.setenv("PROGRAMDATA", "C:\\ProgramData")
    monkeypatch.setenv("USERNAME", "op")
    monkeypatch.setenv("USERDOMAIN", "DOM")
    monkeypatch.setenv("AGIBOT_APP_SECRET", "must-not-leak")
    monkeypatch.setenv("HUB_INGEST_TOKEN", "must-not-leak-2")

    assert ctl.main(["ops", "status", "--no-hub"]) == 0
    assert captured["argv"] == [sys.executable, "-B", str(ctl.HERE / "ops_console.py"), "status", "--no-hub"]
    assert captured["kwargs"]["cwd"] == ctl.ROOT
    env = captured["kwargs"]["env"]
    assert env["PROGRAMDATA"] == "C:\\ProgramData"
    assert env["USERNAME"] == "op" and env["USERDOMAIN"] == "DOM"
    assert "AGIBOT_APP_SECRET" not in env and "HUB_INGEST_TOKEN" not in env


def test_ops_start_default_observe_and_live_dual_gate(monkeypatch, capsys):
    calls: list[tuple[str, list[str]]] = []

    def fake_run(script, args, *, capture=False):
        calls.append((script, args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ops, "_run_script", fake_run)
    monkeypatch.setattr(ops.local_dialogue, "is_locked", lambda _p=None: False)
    monkeypatch.setattr(ops.live_robot, "is_locked", lambda: False)

    # live without --allow-live-motion must fail closed before touching D or A.
    assert ops.main(["start", "--mode", "live"]) == 1
    assert calls == []
    assert "allow-live-motion" in capsys.readouterr().err

    # Default observe starts D then A-Live with --auto-reconnect-tunnel.
    assert ops.main(["start"]) == 0
    assert calls == [
        ("local_dialogue.py", ["start"]),
        ("live_robot.py", ["start", "--mode", "observe", "--auto-reconnect-tunnel"]),
    ]

    # live with --allow-live-motion forwards flags and does not force auto-reconnect unless asked.
    calls.clear()
    assert ops.main(["start", "--mode", "live", "--allow-live-motion", "--bindings", "runtime/b.json"]) == 0
    assert calls == [
        ("local_dialogue.py", ["start"]),
        ("live_robot.py", ["start", "--mode", "live", "--allow-live-motion", "--bindings", "runtime/b.json"]),
    ]


def test_ops_stop_order_and_flags(monkeypatch):
    calls: list[tuple[str, list[str]]] = []

    def fake_run(script, args, *, capture=False):
        calls.append((script, args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(ops, "_run_script", fake_run)
    assert ops.main(["stop", "--stop-remote-bridge", "--clear-stale"]) == 0
    assert calls == [
        ("live_robot.py", ["stop", "--stop-remote-bridge", "--clear-stale"]),
        ("local_dialogue.py", ["stop"]),
    ]


def test_ops_status_aggregates_redacts_and_shows_hub_hint(monkeypatch, capsys):
    monkeypatch.setattr(ops.local_dialogue, "is_locked", lambda _p=None: True)
    monkeypatch.setattr(ops.local_dialogue, "read_state", lambda: {
        "mode": "cloud_tunnel", "local_port": 8765, "forward_port": 18080, "reverse_port": 18765,
        "tunnel_state": "reconnecting", "tunnel_reconnects": 2, "last_tunnel_error": "ssh_exit_255",
        "d_pid": 111, "tunnel_pid": None,
    })
    monkeypatch.setattr(ops.local_dialogue, "check_http_health", lambda port, timeout=1.0: (port == 8765, {"proactive_muted": False}))
    monkeypatch.setattr(ops.live_robot, "is_locked", lambda: False)
    monkeypatch.setattr(ops.live_robot, "read_state", lambda: {"status": "stopped"})
    monkeypatch.setattr(ops.live_robot, "read_env", lambda: {"ROBOT_DEVICE_TOKEN": "tok-super-secret"})
    monkeypatch.setattr(ops.local_dialogue, "read_env_file", lambda _p=None: {"HUB_INGEST_TOKEN": "ing-secret"})
    monkeypatch.setattr(ops, "probe_cloud_hub", lambda url: {"ok": False, "url": f"{url}?token=tok-super-secret", "error": "HUB_UNREACHABLE:TimeoutError"})

    assert ops.main(["status", "--json"]) == 0
    raw = capsys.readouterr().out
    assert "tok-super-secret" not in raw and "ing-secret" not in raw
    data = json.loads(raw)
    assert data["local_d"]["tunnel_state"] == "reconnecting"
    assert data["local_d"]["tunnel_reconnects"] == 2
    assert data["cloud_hub"]["ok"] is False

    assert ops.main(["status"]) == 0
    human = capsys.readouterr().out
    assert "Wi-Fi/5G" in human and "HUB_UNREACHABLE" in human


def test_ops_check_and_open_dry_run(monkeypatch, capsys):
    payload = {
        "ok": False,
        "checks": [
            {"name": "poi_catalog_sync", "status": "pass", "detail": {"poi_count": 11}},
            {"name": "hub_health", "status": "fail", "detail": "HUB_UNAVAILABLE"},
        ],
    }
    monkeypatch.setattr(ops, "_run_script", lambda script, args, *, capture=False: SimpleNamespace(
        returncode=1, stdout=json.dumps(payload), stderr="",
    ))
    assert ops.main(["check", "--json"]) == 1
    assert json.loads(capsys.readouterr().out)["ok"] is False
    assert ops.main(["check"]) == 1
    out = capsys.readouterr().out
    assert "[PASS]" in out and "[FAIL]" in out and "修复建议" in out

    monkeypatch.setattr(ops.local_dialogue, "read_env_file", lambda _p=None: {"OTA_SCREEN_PORT": "9876"})
    assert ops.main(["open", "--target", "all", "--dry-run"]) == 0
    urls = capsys.readouterr().out
    assert ops.DEFAULT_DASHBOARD_URL in urls
    assert ops.DEFAULT_SCREEN_URL in urls
    assert "http://127.0.0.1:9876/ota-screen" in urls


def test_live_robot_clear_stale_without_killing_bare_pid(live_lab, capsys):
    assert lr.main(["start"]) == 0
    state = live_lab.state()
    assert lr.main(["stop"]) == 0
    # Simulate crashed supervisor leaving status=running & PIDs without holding lock.
    lr.write_state({**state, "controller_pid": 99999, "tunnel_pid": 88888}, "running")
    assert lr.main(["stop"]) == 1
    assert "clear-stale" in capsys.readouterr().err
    assert lr.main(["stop", "--clear-stale", "--stop-remote-bridge"]) == 0
    after = live_lab.state()
    assert after["status"] == "stopped"
    assert after["controller_pid"] is None and after["tunnel_pid"] is None
    assert len(live_lab.commands) == 2
    assert "stale_state_cleared" in (live_lab.home / "live-a.log").read_text(encoding="utf-8")


def test_live_robot_auto_reconnect_tunnel_respawns_then_stops(live_lab):
    assert lr.main(["start", "--auto-reconnect-tunnel"]) == 0
    first_tunnel, controller = live_lab.children
    first_tunnel.returncode = 255
    deadline = time.monotonic() + 3.0
    while len(live_lab.children) < 3 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(live_lab.children) == 3
    new_tunnel = live_lab.children[2]
    assert live_lab.state()["tunnel_pid"] == new_tunnel.pid
    assert controller.terminated == 0
    log_text = (live_lab.home / "live-a.log").read_text(encoding="utf-8")
    assert "tunnel_reconnecting" in log_text
    assert lr.main(["stop", "--stop-remote-bridge"]) == 0
    assert new_tunnel.terminated == 1 and controller.terminated == 1
    assert live_lab.state()["status"] == "stopped"


def test_local_dialogue_fast_keepalive_and_standalone_clears_nav_cancel():
    cmd = ld.build_tunnel_command("user@cloud.invalid", ssh_bin="ssh")
    assert "TCPKeepAlive=yes" in cmd
    assert "ServerAliveInterval=5" in cmd
    assert "ServerAliveCountMax=2" in cmd
    assert "ConnectTimeout=5" in cmd
    assert "ExitOnForwardFailure=yes" in cmd
    assert cmd[-1] == "user@cloud.invalid"

    assert "HUB_NAV_CANCEL_URL" in ld.HUB_HOOK_KEYS
    assert "HUB_NAV_CANCEL_URL" in ld.INSPECTED_KEYS
    standalone = ld.build_child_env(
        {
            "HUB_NAV_REQUEST_URL": "http://127.0.0.1:18080/api/hub/events/nav-request",
            "HUB_NAV_CANCEL_URL": "http://127.0.0.1:18080/api/hub/events/nav-cancel",
        },
        standalone=True,
    )
    assert standalone["HUB_NAV_CANCEL_URL"] == ""
    assert standalone["HUB_NAV_REQUEST_URL"] == ""


def test_local_dialogue_tunnel_supervisor_recycles_stale_tunnel(tmp_path, monkeypatch):
    monkeypatch.setattr(ld, "HOME", tmp_path)
    monkeypatch.setattr(ld, "STATE_FILE", tmp_path / "local-d-state.json")
    monkeypatch.setattr(ld, "TUNNEL_STOP_FILE", tmp_path / "local-d-tunnel.stop")
    monkeypatch.setattr(ld, "LOGS_DIR", tmp_path)
    monkeypatch.setattr(ld, "LOG_FILE", tmp_path / "local_d.log")
    monkeypatch.setattr(ld, "TUNNEL_HEALTH_POLL_SEC", 0.01)
    monkeypatch.setattr(ld, "TUNNEL_BACKOFF_INITIAL_SEC", 0.01)
    monkeypatch.setattr(ld, "TUNNEL_STALE_FAIL_LIMIT", 2)

    ld.write_state({
        "mode": "cloud_tunnel", "local_port": 8765, "forward_port": 18080, "reverse_port": 18765,
        "tunnel_state": "starting", "tunnel_reconnects": 0, "last_tunnel_error": None,
    })
    health_seq = iter([True, False, False, True])
    spawned: list = []
    terminated: list[int] = []
    stop_event = threading.Event()

    class FakeProc:
        def __init__(self, pid):
            self.pid = pid
            self.returncode = None

        def poll(self):
            return self.returncode

    def fake_popen(*_args, **_kwargs):
        proc = FakeProc(500 + len(spawned))
        spawned.append(proc)
        return proc

    def fake_health(_port, timeout=0.8):
        try:
            ok = next(health_seq)
        except StopIteration:
            stop_event.set()
            return True, {"status": "ok"}
        return ok, {"status": "ok"} if ok else {}

    def fake_term(pid, timeout_sec=8.0):
        terminated.append(pid)
        for p in spawned:
            if p.pid == pid:
                p.returncode = -15

    monkeypatch.setattr(ld.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(ld, "check_http_health", fake_health)
    monkeypatch.setattr(ld, "terminate_pid", fake_term)

    ld._tunnel_supervisor_loop("user@cloud.invalid", 18080, 18765, 8765, stop_event)
    assert len(spawned) == 2
    assert 500 in terminated
    state = ld.read_state()
    assert state["tunnel_reconnects"] == 1
    assert state["tunnel_state"] == "connected"
    assert state["last_tunnel_error"] is None
    log_text = (tmp_path / "local_d.log").read_text(encoding="utf-8")
    assert "ssh_tunnel_stale_recycle" in log_text


def test_ws_client_disconnect_reason_is_safe_and_specific():
    assert ws_client._disconnect_reason(None) == "心跳超时或对端关闭"
    assert ws_client._disconnect_reason(asyncio.TimeoutError()) == "握手或发送超时"
    assert "域名" in ws_client._disconnect_reason(socket.gaierror(11001, "host-secret.example"))
    assert "TLS" in ws_client._disconnect_reason(ssl.SSLError("bad cert"))
    assert "网络" in ws_client._disconnect_reason(ConnectionRefusedError("127.0.0.1"))
    denied = InvalidStatus(Response(401, "Unauthorized", []))
    assert "401/403" in ws_client._disconnect_reason(denied)
    closed = ConnectionClosedError(Close(1006, "token=secret"), None)
    msg = ws_client._disconnect_reason(closed)
    assert msg == "WebSocket 连接断开" and "secret" not in msg
