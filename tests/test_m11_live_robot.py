"""Offline M11.1 CLI tests. No subprocess or network connection leaves this fixture."""

from __future__ import annotations

import builtins
import hashlib
import http.client
import json
import os
from pathlib import Path
import shlex
import subprocess
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from zipfile import ZipFile

import pytest

from deploy.scripts import live_robot as live


BRIDGE_TOKEN = "Bridge-secret-'$=&"
DEVICE_TOKEN = "Robot-secret-123"
INGEST_TOKEN = "Ingest-secret-456"
DEFAULT_ENV = {
    "HOTEL_HDU_SSH_HOST": "a3u-test-robot",
    "HOTEL_HDU_REMOTE_DIR": "/tmp/nanhu-m10-bridge",
    "HOTEL_HDU_BRIDGE_PORT": "18739",
    "HOTEL_HDU_BRIDGE_TOKEN": "",
    "HOTEL_HDU_POINTCLOUD_TOPIC": "/perception/pcl_filtered_body",
    "HOTEL_HDU_ROBOT_FRAME": "pelvis_link",
    "ROBOT_HUB_URL": "ws://127.0.0.1:18080",
    "ROBOT_DEVICE_ID": "a3u-nanhu-01",
    "ROBOT_DEVICE_TOKEN": "",
    "HOTEL_A_BINDINGS_PATH": "",
}


def assert_clean(text):
    for token in (BRIDGE_TOKEN, DEVICE_TOKEN, INGEST_TOKEN):
        assert token not in text


def bindings(tmp_path, *, source="live_capture"):
    path = tmp_path / "test bindings.json"
    pois = {key: {"target": dict(id=i, source=source, x=i, y=i + .5, yaw=0.0),
                  "floor": "1F", "map_id": "demo"}
            for i, key in enumerate(sorted(live.nav_executor.POI_IDS), 1)}
    path.write_text(json.dumps(dict(map_id="demo", pois=pois)), encoding="utf-8")
    return path


class Child:
    def __init__(self, pid, command, kwargs):
        self.pid, self.command, self.kwargs = pid, command, kwargs
        self.returncode = None
        self.terminated = self.killed = 0

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated += 1
        self.returncode = -15

    def kill(self):
        self.killed += 1
        self.returncode = -9

    def wait(self, timeout):
        assert self.returncode is not None
        return self.returncode


class Harness:
    def __init__(self, home):
        self.home = home
        self.home.mkdir(parents=True)
        self.children, self.workers, self.threads = [], [], []
        self.commands, self.acls, self.requests, self.uploads = [], [], [], []
        self.fail_remote = None
        self.fail_child = None
        self.responses = {
            "health": {"ok": True, "allow_motion": False, "version": "1.0", "estop_latched": False},
            "telemetry": {"ok": True, "battery_pct": [70, 81], "map_id": "demo",
                          "localization_ok": True, "pose": {"floor": "1F", "x": 23.4}},
            "clearance": {"ok": True, "clearance_ok": True, "min_obstacle_m": 2.6,
                          "age_ms": 75, "source": "pointcloud", "reason": None, "sample_count": 12},
        }
        self.configure()

    def configure(self, **updates):
        values = dict(DEFAULT_ENV, ROBOT_DEVICE_TOKEN=DEVICE_TOKEN, HOTEL_HDU_BRIDGE_TOKEN=BRIDGE_TOKEN)
        values.update(updates)
        (self.home / "live-a.env").write_text(
            "\n".join(f"{k}={v}" for k, v in values.items()) + "\n", encoding="utf-8", newline="\n")

    def state(self):
        return json.loads((self.home / "live-a-state.json").read_text(encoding="utf-8"))

    def run(self, command, **kwargs):
        if command[0] == "icacls":
            self.acls.append(command)
            return subprocess.CompletedProcess(command, 0)
        assert command[0] in ("ssh", "scp")
        assert_clean(str(command))
        assert not set(live.SECRETS).intersection(kwargs["env"])
        assert kwargs["capture_output"] and not kwargs.get("shell")
        self.commands.append((command, {"input": kwargs.get("input")}))
        if command[0] == "scp":
            self.uploads.append((Path(command[1]).read_bytes(), Path(command[2]).read_bytes()))
        if self.fail_remote == len(self.commands):
            return subprocess.CompletedProcess(command, 1, b"", BRIDGE_TOKEN.encode())
        return subprocess.CompletedProcess(command, 0, b"24680\n", b"")

    def popen(self, command, **kwargs):
        assert_clean(str(command))
        assert kwargs["stdout"] == kwargs["stderr"] == subprocess.DEVNULL
        assert kwargs["stdin"] == subprocess.DEVNULL and not kwargs.get("shell")
        if "_supervise" in command:
            # Re-enter the real worker code against the temporary directory. Only
            # the OS process handles and HTTP/SSH transports are simulated.
            assert command[3] == "_supervise" and command[5] == "start"
            worker = Child(2000 + len(self.workers), command, kwargs)
            self.workers.append(worker)

            def worker_main():
                try:
                    worker.returncode = live.main(command[5:], worker_run=command[4])
                finally:
                    if worker.returncode is None:
                        worker.returncode = 99

            thread = threading.Thread(target=worker_main, daemon=True)
            self.threads.append(thread)
            thread.start()
            return worker
        assert command[0] == "ssh" or command[2:4] == ["-m", "modules.module_a_nav.live"]
        child = Child(3000 + len(self.children), command, kwargs)
        if self.fail_child == len(self.children):
            child.returncode = 3
        self.children.append(child)
        return child

    def connection(self, host, port, *, timeout):
        assert (host, port) == ("127.0.0.1", 18739) and timeout > 0
        conn = Mock()

        def request(method, url, body, headers):
            assert method == "GET" and body is None
            assert url.startswith("/api/v1/")
            endpoint = url.split("?", 1)[0].rsplit("/", 1)[1]
            self.requests.append((url, dict(headers)))
            payload = self.responses[endpoint]
            if isinstance(payload, Exception):
                raise payload
            conn.getresponse.return_value.status = 200 if payload["ok"] else 401
            conn.getresponse.return_value.read.return_value = json.dumps(payload).encode()

        conn.request.side_effect = request
        return conn


@pytest.fixture(autouse=True)
def lab(tmp_path, monkeypatch):
    fixture = Harness(tmp_path / "runtime/hotelctl")
    monkeypatch.setattr(live, "HOME", fixture.home)
    for key in DEFAULT_ENV:
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("HUB_INGEST_TOKEN", INGEST_TOKEN)
    monkeypatch.setattr(subprocess, "run", fixture.run)
    monkeypatch.setattr(subprocess, "Popen", fixture.popen)
    monkeypatch.setattr(http.client, "HTTPConnection", fixture.connection)
    fixture.sock = Mock()
    factory = MagicMock()
    factory.return_value.__enter__.return_value = fixture.sock
    monkeypatch.setattr(live, "socket", SimpleNamespace(
        socket=factory, AF_INET=2, SOCK_STREAM=1, SOL_SOCKET=1, SO_EXCLUSIVEADDRUSE=4))
    monkeypatch.setattr(live, "time", SimpleNamespace(
        sleep=lambda seconds: time.sleep(min(seconds, .01)), monotonic=time.monotonic))
    yield fixture
    for child in fixture.children:
        child.returncode = 1
    for thread in fixture.threads:
        thread.join(timeout=3)
        assert not thread.is_alive()
    for path in fixture.home.glob("live-a*"):
        if path.is_file() and path.suffix != ".env":
            assert_clean(path.read_text(encoding="utf-8"))


def test_init_private_defaults_force_and_preserve(lab, capsys):
    path = lab.home / "live-a.env"
    before = path.read_bytes()
    assert live.main(["init-env"]) == 0
    assert path.read_bytes() == before
    assert live.main(["init-env", "--force"]) == 0
    assert dict(line.split("=", 1) for line in path.read_text().splitlines()) == DEFAULT_ENV
    assert b"\r" not in path.read_bytes()
    path.unlink()
    assert live.main(["init-env"]) == 0 and path.is_file()
    if os.name == "nt":
        assert len(lab.acls) == 3
        for cmd in lab.acls:
            assert cmd[2:4] == ["/inheritance:r", "/grant:r"] and cmd[4].endswith(":(F)")
    else:
        assert path.stat().st_mode & 0o777 == 0o600
    assert not list(lab.home.glob("*.tmp"))
    assert_clean(str(capsys.readouterr()))


def test_acl_failure_preserves_private_config(lab, monkeypatch, capsys):
    original = (lab.home / "live-a.env").read_bytes()
    monkeypatch.setattr(live, "private_file", Mock(side_effect=OSError(DEVICE_TOKEN)))
    assert live.main(["init-env", "--force"]) == 1
    assert (lab.home / "live-a.env").read_bytes() == original
    assert not list(lab.home.glob("*.tmp"))
    assert_clean(str(capsys.readouterr()))


def test_atomic_replace_retries_sharing_violation_and_keeps_previous_state(lab, monkeypatch):
    path = lab.home / "live-a-state.json"
    path.write_bytes(b'{"status":"stopped"}\n')
    original = Path.replace
    attempts = []

    def sharing_violation(tmp, target):
        attempts.append(tmp)
        assert tmp.parent == target.parent and target == path
        assert json.loads(path.read_bytes()) == {"status": "stopped"}
        if len(attempts) < 3:
            raise PermissionError("file in use")
        return original(tmp, target)

    monkeypatch.setattr(Path, "replace", sharing_violation)
    live.atomic_write(path, '{"status":"running"}')
    assert len(attempts) == 3 and path.read_bytes() == b'{"status":"running"}\n'
    monkeypatch.setattr(Path, "replace", Mock(side_effect=PermissionError("busy")))
    with pytest.raises(PermissionError):
        live.atomic_write(path, '{"status":"degraded"}')
    assert path.read_bytes() == b'{"status":"running"}\n' and not list(lab.home.glob("*.tmp"))


def test_cli_errors_and_inherited_environment_do_not_expose_secrets(monkeypatch, capsys):
    monkeypatch.setenv("UNRELATED_CREDENTIAL", INGEST_TOKEN)
    assert "UNRELATED_CREDENTIAL" not in live.child_env()
    for args in (["start", "--mode", DEVICE_TOKEN], ["health", "--token", BRIDGE_TOKEN],
                 ["deploy-bridge", "--unexpected", INGEST_TOKEN]):
        with pytest.raises(SystemExit) as exc:
            live.main(args)
        assert exc.value.code == 2
        assert_clean(str(capsys.readouterr()))


@pytest.mark.parametrize("argv", [
    ["start", "--allow-live-mot"], ["start", "--no-tun"], ["deploy-bridge", "--dry"],
    ["init-env", "--for"], ["health", "--js"], ["stop", "--stop-remote"],
])
def test_no_abbreviated_options(argv):
    with pytest.raises(SystemExit) as exc:
        live.main(argv)
    assert exc.value.code == 2


def test_reproducible_build_and_output_paths(lab, tmp_path, capsys):
    out = tmp_path / "output"
    assert live.main(["build-bridge", "--out-dir", str(out)]) == 0
    archive = out / "hdu-live-bridge.pyz"
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert (out / "SHA256SUMS").read_bytes() == f"{digest}  {archive.name}\n".encode()
    with ZipFile(archive) as app:
        assert set(app.namelist()) == {"__main__.py", "hdu_bridge.py", "ros_rpc.py", "hfa_face.py"}
    output = capsys.readouterr().out
    assert str(archive) in output and digest in output
    assert live.main(["build-bridge"]) == 0
    assert next(lab.home.glob("live-a-build-*/*.pyz")).read_bytes() == archive.read_bytes()
    assert live.main(["build-bridge", "--out-dir", str(out)]) == 1
    assert live.main(["build-bridge", "--out-dir", str(live.ROOT / "contracts")]) == 1
    assert not lab.commands


def test_deploy_dry_run_then_upload_and_verify(lab, capsys):
    argv = ["deploy-bridge", "--ssh-host", "operator@hdu", "--remote-dir", "/home/operator/bridge"]
    assert live.main([*argv, "--dry-run"]) == 0
    plan = capsys.readouterr().out
    assert "scp " in plan and "ssh " in plan and "sha256sum -c SHA256SUMS" in plan
    assert "operator@hdu:/home/operator/bridge/" in plan
    assert not lab.commands and not lab.workers and not lab.uploads
    assert_clean(plan)
    assert live.main(argv) == 0
    prepare, upload, verify = [cmd for cmd, _ in lab.commands]
    assert prepare[:3] == verify[:3] == ["ssh", "-T", "operator@hdu"]
    assert "realpath -m" in prepare[-1] and "stat -c %u" in prepare[-1] and "test -w" in prepare[-1]
    assert upload[0] == "scp" and upload[-1].startswith("operator@hdu:/home/operator/bridge/.upload-")
    archive, manifest = lab.uploads[0]
    digest = hashlib.sha256(archive).hexdigest()
    assert manifest == f"{digest}  hdu-live-bridge.pyz\n".encode()
    assert digest in verify[-1] and verify[-1].index("sha256sum -c") < verify[-1].index("mv -fT")
    assert digest in capsys.readouterr().out
    assert not list(lab.home.glob("live-a-deploy-*"))


@pytest.mark.parametrize("failed_step", [1, 2, 3])
def test_deploy_fails_closed_and_suppresses_remote_output(lab, failed_step, capsys):
    lab.fail_remote = failed_step
    assert live.main(["deploy-bridge"]) == 1
    assert len(lab.commands) == failed_step
    assert not list(lab.home.glob("live-a-deploy-*"))
    assert_clean(str(capsys.readouterr()))


@pytest.mark.parametrize("unsafe", [
    "/", "/etc/robot", "/tmp", "/usr/local/bin", "/opt/bridge", "/home/user", "relative",
    "/tmp/../etc", "/tmp/link/../../usr", "/tmp/orig-da2df29", "/tmp/DA2DF29/x",
    "/tmp/path;touch", "/tmp/a b", "/tmp/$(id)", "/tmp/nanhu_nav/hdu/readonly",
    "/home/user/work/hdu/trial", "/tmp//nested", "/tmp/bridge\nid",
])
def test_reject_remote_dirs_for_deploy_and_start(lab, unsafe):
    assert live.main(["deploy-bridge", "--remote-dir", unsafe]) == 1
    lab.configure(HOTEL_HDU_REMOTE_DIR=unsafe)
    assert live.main(["start"]) == 1
    assert not lab.commands and not lab.workers and not lab.requests


@pytest.mark.parametrize("host", ["-oProxyCommand=bad", "hdu;id", "user@host:1234", "a b", ""])
def test_untrusted_ssh_alias(lab, host):
    assert live.main(["deploy-bridge", f"--ssh-host={host}"]) == 1
    assert live.main(["start", f"--ssh-host={host}"]) == 1
    assert not lab.commands and not lab.workers


@pytest.mark.parametrize("case", ["no_authorization", "no_path", "missing", "malformed",
                                  "invalid_pois", "wrong_floor", "duplicate", "template"])
def test_live_guards_before_any_side_effect(lab, tmp_path, case, capsys):
    args = ["start", "--mode", "live"]
    if case != "no_authorization":
        args.append("--allow-live-motion")
    path = bindings(tmp_path, source="uncalibrated_template" if case == "template" else "capture")
    if case != "no_path":
        args += ["--bindings", str(path)]
    if case == "missing":
        path.unlink()
    if case == "malformed":
        path.write_text("{", encoding="utf-8")
    if case == "invalid_pois":
        path.write_text('{"map_id":1,"pois":{}}', encoding="utf-8")
    if case == "wrong_floor":
        path.write_text(path.read_text().replace("1F", "2F"), encoding="utf-8")
    if case == "duplicate":
        path.write_text('{"map_id":"demo",' + path.read_text()[1:], encoding="utf-8")
    assert live.main(args) == 1
    assert not lab.workers and not lab.commands and not lab.requests
    assert not (lab.home / "live-a-state.json").exists()
    assert ("--allow-live-motion" if case == "no_authorization" else "bindings") in capsys.readouterr().err


@pytest.mark.parametrize("url", [
    "ws://192.0.2.1:18080", "http://127.0.0.1:18080", "ws://127.0.0.1.evil.test",
    "wss://user:pass@hub.example", pytest.param(f"wss://hub.example?token={DEVICE_TOKEN}", id="query-token"),
    "wss://hub.example:99999",
])
def test_hub_requires_valid_root_and_cross_machine_wss(lab, url, capsys):
    assert live.main(["start", "--hub-url", url]) == 1
    assert not lab.workers and not lab.commands
    assert_clean(str(capsys.readouterr()))


@pytest.mark.parametrize("key,value", [
    ("ROBOT_DEVICE_TOKEN", ""), ("ROBOT_DEVICE_TOKEN", "bad token"), ("HOTEL_HDU_BRIDGE_TOKEN", "bad token"),
    ("HOTEL_HDU_BRIDGE_PORT", "18734"), ("HOTEL_HDU_BRIDGE_PORT", "18738"),
    ("HOTEL_HDU_BRIDGE_PORT", "8080"), ("HOTEL_HDU_BRIDGE_PORT", "12345"),
    ("HOTEL_HDU_ROBOT_FRAME", "--allow-motion"), ("HOTEL_HDU_POINTCLOUD_TOPIC", "invalid;id"),
])
def test_bad_config_rejected_before_launch(lab, key, value):
    lab.configure(**{key: value})
    assert live.main(["start"]) == 1
    assert not lab.workers and not lab.commands and not lab.requests


def test_observe_start_frozen_state_duplicate_stop_then_remote(lab, capsys):
    assert live.main(["start"]) == 0
    state = lab.state()
    assert list(state) == [
        "run_id", "status", "mode", "allow_live_motion", "ssh_host", "bridge_url", "hub_url",
        "device_id", "bindings_path", "controller_pid", "tunnel_pid", "started_at", "updated_at",
    ]
    assert len(state["run_id"]) == 32 and int(state["run_id"], 16) > 0
    assert state["started_at"].endswith("+08:00") and state["updated_at"] >= state["started_at"]
    assert state["status"] == "running" and state["mode"] == "observe"
    assert state["allow_live_motion"] is False and state["bindings_path"] is None
    assert state["ssh_host"] == "a3u-test-robot" and state["bridge_url"] == "http://127.0.0.1:18739"
    assert state["hub_url"] == "ws://127.0.0.1:18080" and state["device_id"] == "a3u-nanhu-01"
    assert b"\r" not in (lab.home / "live-a-state.json").read_bytes()
    assert not list(lab.home.glob("*.tmp"))
    lab.sock.bind.assert_called_once_with(("127.0.0.1", 18739))
    tunnel, controller = lab.children
    assert (tunnel.pid, controller.pid) == (state["tunnel_pid"], state["controller_pid"])
    assert tunnel.command == [
        "ssh", "-N", "-L", "127.0.0.1:18739:127.0.0.1:18739", "-o", "ExitOnForwardFailure=yes",
        "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3", "a3u-test-robot",
    ]
    assert not set(live.SECRETS).intersection(tunnel.kwargs["env"])
    assert controller.command[2:6] == ["-m", "modules.module_a_nav.live", "--mode", "observe"]
    assert "--allow-live-motion" not in controller.command
    assert Path(controller.command[controller.command.index("--journal") + 1]).parent == lab.home
    assert controller.kwargs["env"]["ROBOT_DEVICE_TOKEN"] == DEVICE_TOKEN
    assert controller.kwargs["env"]["HOTEL_HDU_BRIDGE_TOKEN"] == BRIDGE_TOKEN
    assert "HUB_INGEST_TOKEN" not in controller.kwargs["env"]
    (cmd, opts), = lab.commands
    assert cmd[:3] == ["ssh", "-T", "a3u-test-robot"]
    remote = shlex.split(cmd[-1])
    assert remote[4:] == [state["run_id"], "/tmp/nanhu-m10-bridge/hdu-live-bridge.pyz", "--port", "18739",
                          "--pointcloud-topic", "/perception/pcl_filtered_body", "--robot-frame", "pelvis_link"]
    assert "--allow-motion" not in cmd[-1] and opts["input"] == BRIDGE_TOKEN.encode()
    assert live.main(["start"]) == 1 and len(lab.workers) == 1
    assert live.main(["stop"]) == 0
    assert len(lab.commands) == 1 and tunnel.terminated == controller.terminated == 1
    assert lab.state()["status"] == "stopped" and lab.state()["run_id"] == state["run_id"]
    assert lab.state()["controller_pid"] is lab.state()["tunnel_pid"] is None
    assert not list(lab.home.glob("*.stop"))
    assert live.main(["stop", "--stop-remote-bridge"]) == 0
    assert len(lab.commands) == 2
    remote_stop = shlex.split(lab.commands[-1][0][-1])
    assert remote_stop[4:] == [state["run_id"], "/tmp/nanhu-m10-bridge/hdu-live-bridge.pyz", "24680"]
    assert "pidfd_send_signal" in remote_stop[3] and "HOTEL_LIVE_A_RUN_ID=" in remote_stop[3]
    assert live.main(["stop", "--stop-remote-bridge"]) == 0 and len(lab.commands) == 2
    assert_clean(str(capsys.readouterr()))


@pytest.mark.parametrize("via_env", [False, True])
def test_live_authorization_validates_and_propagates_only_with_both_gates(lab, tmp_path, via_env, monkeypatch):
    path = bindings(tmp_path)
    validate = Mock(wraps=live.nav_executor.validate_bindings)
    monkeypatch.setattr(live.nav_executor, "validate_bindings", validate)
    lab.responses["health"]["allow_motion"] = True
    argv = ["start", "--mode", "live", "--allow-live-motion", "--ssh-host", "test-hdu",
            "--hub-url", "wss://hub.example"]
    if via_env:
        lab.configure(HOTEL_A_BINDINGS_PATH=f'"{path}"')
    else:
        argv.extend(["--bindings", str(path)])
    assert live.main(argv) == 0 and validate.called
    state = lab.state()
    assert state["allow_live_motion"] is True and state["mode"] == "live"
    assert state["bindings_path"] == str(path.resolve()) and state["hub_url"] == "wss://hub.example"
    assert state["ssh_host"] == "test-hdu" and lab.children[0].command[-1] == "test-hdu"
    assert shlex.split(lab.commands[0][0][-1])[-1] == "--allow-motion"
    command = lab.children[1].command
    assert command[4:6] == ["--mode", "live"]
    assert command[-3:] == ["--allow-live-motion", "--bindings", str(path.resolve())]
    assert live.main(["stop", "--stop-remote-bridge"]) == 0
    assert lab.commands[-1][0][2] == "test-hdu"


def test_external_bridge_without_forward_no_remote_operations(lab):
    assert live.main(["start", "--allow-live-motion", "--no-remote-bridge", "--no-tunnel"]) == 0
    assert len(lab.children) == 1 and lab.state()["tunnel_pid"] is None
    assert lab.state()["allow_live_motion"] is False
    assert "--allow-live-motion" not in lab.children[0].command
    assert live.main(["stop", "--stop-remote-bridge"]) == 0
    assert not lab.commands and lab.children[0].terminated == 1
    lab.sock.bind.assert_not_called()


def test_status_reads_only_selected_d_fields_and_filters_tokens(lab, capsys):
    path = lab.home / "local-d-state.json"
    path.write_text(json.dumps(dict(d_pid=451, tunnel_pid=452, mode="cloud_tunnel", tunnel_state="connected",
                                    forward_port=18080, HUB_INGEST_TOKEN=INGEST_TOKEN, arbitrary="omit")),
                    encoding="utf-8")
    before = path.read_bytes(), path.stat().st_mtime_ns
    assert live.main(["status", "--json"]) == 0
    stopped = json.loads(capsys.readouterr().out)
    assert stopped["live_a"]["status"] == "stopped" and not lab.requests
    assert live.main(["start", "--no-remote-bridge"]) == 0
    lab.responses["telemetry"]["map_id"] = f"oops-{DEVICE_TOKEN}"
    lab.responses["health"]["version"] = BRIDGE_TOKEN
    capsys.readouterr()
    assert live.main(["status", "--json"]) == 0
    text = capsys.readouterr().out
    assert_clean(text)
    report = json.loads(text)
    assert report["live_a"] == lab.state()
    assert report["local_d"] == dict(d_pid=451, tunnel_pid=452, mode="cloud_tunnel",
                                     tunnel_state="connected", forward_port=18080)
    assert report["bridge"]["health"]["version"] == "***"
    assert report["bridge"]["clearance"]["clearance_ok"] is True
    assert live.main(["stop", "--stop-remote-bridge"]) == 0
    assert not lab.commands and (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert live.main(["status"]) == 0
    assert_clean(str(capsys.readouterr()))


def test_health_three_gets_token_and_summary(lab, capsys):
    assert live.main(["health", "--bridge-url", "http://localhost:18739/", "--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is True and report["health"]["allow_motion"] is False
    assert report["telemetry"]["floor"] == "1F" and report["telemetry"]["battery_pct"] == [70, 81]
    assert "pose" not in report["telemetry"]
    assert report["clearance"]["min_obstacle_m"] == 2.6 and report["clearance"]["clearance_ok"] is True
    assert [url for url, _ in lab.requests] == [
        "/api/v1/health", "/api/v1/telemetry", "/api/v1/clearance?radius_m=2.0",
    ]
    assert all(headers.get("X-Bridge-Token") == BRIDGE_TOKEN for _, headers in lab.requests)
    lab.requests.clear()
    lab.configure(HOTEL_HDU_BRIDGE_TOKEN="")
    lab.responses["clearance"]["age_ms"] = 501
    assert live.main(["health"]) == 0
    assert all("X-Bridge-Token" not in headers for _, headers in lab.requests)
    text = capsys.readouterr().out
    assert "2 米净空" in text and '"clearance_ok": false' in text and "CLEARANCE_UNAVAILABLE" in text


def test_health_partial_failure_does_not_echo_token_or_skip_probes(lab, capsys):
    lab.responses["health"] = TimeoutError(DEVICE_TOKEN)
    lab.responses["telemetry"] = {"ok": False, "error": "UNAUTHORIZED", "detail": BRIDGE_TOKEN}
    lab.responses["clearance"].update(source=BRIDGE_TOKEN, clearance_ok=False, min_obstacle_m=1.6)
    assert live.main(["health", "--json"]) == 1
    text = capsys.readouterr().out
    assert_clean(text)
    result = json.loads(text)
    assert len(lab.requests) == 3 and result["ok"] is False
    assert result["health"]["error"] == "BRIDGE_TIMEOUT"
    assert result["telemetry"]["http_status"] == 401
    assert result["clearance"]["source"] == "***" and result["clearance"]["clearance_ok"] is False


@pytest.mark.parametrize("url", [
    "http://127.0.0.1:18734", "http://127.0.0.1:18738", "http://127.0.0.1:8080",
    "http://192.0.2.1:18739", "http://127.0.0.1:18739/other",
    pytest.param(f"http://{BRIDGE_TOKEN}@localhost:18739", id="credentials"),
])
def test_health_never_contacts_wrong_listener(lab, capsys, url):
    assert live.main(["health", "--bridge-url", url, "--json"]) == 1
    output = capsys.readouterr().out
    assert json.loads(output)["ok"] is False and not lab.requests
    assert_clean(output)


def test_port_conflict_prevents_remote_launch(lab):
    lab.sock.bind.side_effect = OSError("busy")
    assert live.main(["start"]) == 1
    assert not lab.commands and not lab.children and not lab.requests


@pytest.mark.parametrize("failure", ["tunnel", "controller", "mode", "health"])
def test_startup_failure_reaps_only_owned_children_and_rolls_back_bridge(lab, failure):
    if failure == "mode":
        lab.responses["health"]["allow_motion"] = True
    elif failure == "health":
        lab.responses["health"] = OSError(BRIDGE_TOKEN)
    else:
        lab.fail_child = 0 if failure == "tunnel" else 1
    assert live.main(["start"]) == 1
    assert lab.state()["status"] == "degraded"
    assert lab.state()["controller_pid"] is lab.state()["tunnel_pid"] is None
    assert all(child.returncode is not None for child in lab.children)
    assert not live.is_locked() and len(lab.commands) == 2
    assert "pidfd_send_signal" in lab.commands[-1][0][-1]
    assert live.main(["stop", "--stop-remote-bridge"]) == 0 and len(lab.commands) == 2


def test_stale_pid_state_and_unrelated_markers_are_never_killed(lab, capsys):
    assert live.main(["stop", "--stop-remote-bridge"]) == 0
    assert live.main(["start", "--no-remote-bridge"]) == 0
    state = lab.state()
    for name, pid in (("live-a.stop", state["controller_pid"]), ("live-a-tunnel.stop", state["tunnel_pid"])):
        live.atomic_write(lab.home / name, json.dumps({"run_id": "b" * 32, "pid": pid}))
    assert not live.stop_requested(state)
    live.atomic_write(lab.home / "live-a.stop", json.dumps({"run_id": state["run_id"], "pid": 8080}))
    assert not live.stop_requested(state)
    assert live.main(["stop"]) == 0
    live.write_state(state, "running")
    assert live.main(["stop", "--stop-remote-bridge"]) == 1
    assert not lab.commands and all(child.terminated == 1 for child in lab.children)
    capsys.readouterr()
    assert live.main(["status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["live_a"]["status"] == "degraded"


def test_remote_stop_requires_run_host_and_positive_pid(lab):
    assert live.main(["start", "--no-tunnel"]) == 0
    assert live.main(["stop"]) == 0
    state = lab.state()
    owner = dict(run_id=state["run_id"], ssh_host=state["ssh_host"], remote_dir="/tmp/test", pid=123)
    for mismatch in ({"run_id": "a" * 32}, {"ssh_host": "other"}, {"pid": 1}, {"pid": -1},
                     {"pid": True}, {"remote_dir": "/etc/bridge"}):
        with live.acquire_lock() as lock:
            live.save_remote(lock, {**owner, **mismatch})
        assert live.main(["stop", "--stop-remote-bridge"]) == 1
        assert len(lab.commands) == 1


def test_remote_stop_failure_retains_owner_for_retry(lab):
    assert live.main(["start"]) == 0
    lab.fail_remote = 2
    assert live.main(["stop", "--stop-remote-bridge"]) == 1
    assert lab.state()["status"] == "stopped"
    assert live.main(["stop", "--stop-remote-bridge"]) == 0
    assert lab.commands[1][0] == lab.commands[2][0]
    assert all(child.terminated == 1 for child in lab.children)


@pytest.mark.parametrize("other", ["run", "command", "gone", "none"])
def test_remote_pid_reuse_checked_before_signalling_a_pinned_handle(other):
    # Run the actual SSH payload with a completely synthetic Linux /proc and
    # signal API. Its imports cannot access the host OS or any real process.
    run = "a" * 32
    path = "/tmp/bridge/hdu-live-bridge.pyz"
    proc = {
        "environ": f"HOTEL_LIVE_A_RUN_ID={run if other != 'run' else 'b' * 32}\0".encode(),
        "cmdline": b"python3\0-B\0" + (b"/tmp/other.pyz" if other == "command" else path.encode()) + b"\0",
    }
    root = MagicMock()
    root.__truediv__.return_value.__truediv__.side_effect = lambda name: Mock(
        read_bytes=Mock(return_value=proc[name]))
    pidfd = Mock(return_value=94, side_effect=ProcessLookupError if other == "gone" else None)
    send = Mock()
    modules = {
        "sys": SimpleNamespace(argv=["-c", run, path, "1234"], exit=lambda code: exit_with(code)),
        "os": SimpleNamespace(pidfd_open=pidfd),
        "pathlib": SimpleNamespace(Path=lambda _: root),
        "select": SimpleNamespace(poll=Mock(return_value=Mock(poll=Mock(return_value=[(94, 1)]))), POLLIN=1),
        "signal": SimpleNamespace(pidfd_send_signal=send, SIGTERM=15),
    }

    def exit_with(code):
        raise SystemExit(code)

    restricted = {**vars(builtins), "__import__": lambda name, *_: modules[name]}
    try:
        exec(compile(live.REMOTE_STOP, "<mock HDU stop>", "exec"), {"__builtins__": restricted})
    except SystemExit as exc:
        assert exc.code == (0 if other == "none" else 1)
    else:
        assert other == "gone"
    pidfd.assert_called_once_with(1234)
    if other == "none":
        send.assert_called_once_with(94, 15)
    else:
        send.assert_not_called()


def test_tunnel_exit_degrades_state_and_stops_only_the_owned_controller(lab):
    assert live.main(["start"]) == 0
    tunnel, controller = lab.children
    tunnel.returncode = 255
    lab.threads[0].join(timeout=3)
    assert lab.workers[0].returncode == 1 and lab.state()["status"] == "degraded"
    assert controller.terminated == 1 and tunnel.terminated == 0
    assert len(lab.commands) == 1
    assert live.main(["stop", "--stop-remote-bridge"]) == 0
    assert len(lab.commands) == 2 and lab.state()["status"] == "stopped"


@pytest.mark.parametrize("case", ["loaded", "bash_missing", "bash_failed"])
def test_remote_start_loads_ros2_env_without_exposing_token_to_bash(case):
    run = "a" * 32
    path = "/tmp/bridge/hdu-live-bridge.pyz"
    token = "synthetic-bridge-token"
    printed = []
    run_calls = []
    popen_calls = []

    class FakeProc:
        pid = 43210

        def wait(self, timeout):
            raise subprocess.TimeoutExpired("bridge", timeout)

    class NullCtx:
        def __enter__(self):
            return object()

        def __exit__(self, *args):
            return False

    def fake_run(argv, **kwargs):
        run_calls.append((argv, kwargs))
        if case == "loaded":
            return SimpleNamespace(
                returncode=0,
                stdout=b"ROS_DOMAIN_ID=232\0PYTHONPATH=/opt/ros/jazzy/lib/python3.11/site-packages\0",
            )
        return SimpleNamespace(returncode=1, stdout=b"")

    def fake_popen(argv, **kwargs):
        popen_calls.append((argv, kwargs))
        return FakeProc()

    program = Mock()
    program.resolve.return_value = program
    program.parent.stat.return_value = SimpleNamespace(st_uid=1000)
    missing_routes = Mock()
    missing_routes.is_file.return_value = False
    program.with_name.return_value = missing_routes

    def exit_with(code):
        raise SystemExit(code)

    modules = {
        "sys": SimpleNamespace(
            executable="/usr/bin/python3",
            argv=["-c", run, path, "--port", "18739"],
            stdin=SimpleNamespace(buffer=SimpleNamespace(read=lambda: token.encode("ascii"))),
            exit=exit_with,
        ),
        "os": SimpleNamespace(
            environ={"PATH": "/usr/bin"},
            geteuid=lambda: 1000,
            devnull="/dev/null",
            path=SimpleNamespace(isfile=lambda target: target == "/bin/bash" and case != "bash_missing"),
        ),
        "pathlib": SimpleNamespace(Path=lambda _: program),
        "subprocess": SimpleNamespace(
            DEVNULL=-1,
            TimeoutExpired=subprocess.TimeoutExpired,
            run=fake_run,
            Popen=fake_popen,
        ),
    }
    restricted = {
        **vars(builtins),
        "__import__": lambda name, *_args: modules[name],
        "open": lambda *_args, **_kwargs: NullCtx(),
        "print": printed.append,
    }
    exec(compile(live.REMOTE_START, "<mock HDU start>", "exec"), {"__builtins__": restricted})

    assert printed == [43210]
    assert len(popen_calls) == 1
    popen_argv, popen_kwargs = popen_calls[0]
    assert popen_argv == ["/usr/bin/python3", "-B", path, "--port", "18739"]
    assert popen_kwargs["start_new_session"] is True
    assert popen_kwargs["env"]["HOTEL_LIVE_A_RUN_ID"] == run
    assert popen_kwargs["env"]["HOTEL_HDU_BRIDGE_TOKEN"] == token

    if case == "bash_missing":
        assert run_calls == []
        assert "ROS_DOMAIN_ID" not in popen_kwargs["env"]
    else:
        assert len(run_calls) == 1
        bash_argv, bash_kwargs = run_calls[0]
        assert bash_argv[0] == "/bin/bash" and bash_argv[1] == "-c"
        assert "ROS_DOMAIN_ID=232" in bash_argv[2] and "exec env -0" in bash_argv[2]
        assert token not in bash_argv[2]
        assert bash_kwargs["stdin"] == -1
        assert "env" not in bash_kwargs
        if case == "loaded":
            assert popen_kwargs["env"]["ROS_DOMAIN_ID"] == "232"
            assert popen_kwargs["env"]["PYTHONPATH"] == "/opt/ros/jazzy/lib/python3.11/site-packages"
        else:
            assert "ROS_DOMAIN_ID" not in popen_kwargs["env"]


@pytest.mark.parametrize("case", ["valid", "symlink", "wrong_owner", "explicit"])
def test_remote_start_auto_mounts_owned_rpc_routes_only(case):
    run = "a" * 32
    path = "/tmp/bridge/hdu-live-bridge.pyz"
    routes_path = "/tmp/bridge/rpc_routes.json"
    popen_calls = []

    class FakeProc:
        pid = 43211

        def wait(self, timeout):
            raise subprocess.TimeoutExpired("bridge", timeout)

    class NullCtx:
        def __enter__(self):
            return object()

        def __exit__(self, *args):
            return False

    program = Mock()
    program.resolve.return_value = program
    program.parent.stat.return_value = SimpleNamespace(st_uid=1000)
    routes = Mock()
    routes.is_file.return_value = True
    routes.resolve.return_value = Mock() if case == "symlink" else routes
    routes.stat.return_value = SimpleNamespace(st_uid=2000 if case == "wrong_owner" else 1000)
    routes.__str__ = lambda _self: routes_path
    program.with_name.return_value = routes

    argv = ["-c", run, path, "--port", "18739"]
    if case == "explicit":
        argv.extend(["--rpc-routes", "/tmp/bridge/custom.json"])

    modules = {
        "sys": SimpleNamespace(
            executable="/usr/bin/python3",
            argv=argv,
            stdin=SimpleNamespace(buffer=SimpleNamespace(read=lambda: b"tok")),
            exit=lambda code: (_ for _ in ()).throw(SystemExit(code)),
        ),
        "os": SimpleNamespace(
            environ={"PATH": "/usr/bin"},
            geteuid=lambda: 1000,
            devnull="/dev/null",
            path=SimpleNamespace(isfile=lambda _target: False),
        ),
        "pathlib": SimpleNamespace(Path=lambda _: program),
        "subprocess": SimpleNamespace(
            DEVNULL=-1,
            TimeoutExpired=subprocess.TimeoutExpired,
            run=Mock(),
            Popen=lambda cmd, **kw: popen_calls.append(cmd) or FakeProc(),
        ),
    }
    restricted = {
        **vars(builtins),
        "__import__": lambda name, *_args: modules[name],
        "open": lambda *_args, **_kwargs: NullCtx(),
        "print": lambda *_args: None,
    }
    exec(compile(live.REMOTE_START, "<mock HDU start routes>", "exec"), {"__builtins__": restricted})
    launched = popen_calls[0]
    if case == "valid":
        assert launched[-2:] == ["--rpc-routes", routes_path]
    elif case == "explicit":
        assert launched.count("--rpc-routes") == 1 and launched[-1] == "/tmp/bridge/custom.json"
    else:
        assert "--rpc-routes" not in launched
