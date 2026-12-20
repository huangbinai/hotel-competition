"""Linux service management for the four Bash entry points. No shell evaluation of .env."""

from __future__ import annotations

import argparse
import configparser
import ipaddress
import json
import os
import re
import select
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, contextmanager, nullcontext
from http.client import HTTPConnection, HTTPException
from pathlib import Path
from urllib.parse import quote, urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
if __name__ == "__main__" and sys.argv[1:2] == ["preflight"]:
    sys.dont_write_bytecode = True

from dotenv import dotenv_values
from dotenv.parser import parse_stream
from hub.config import HubConfig

LOOPBACK = "127.0.0.1"
UNITS = {"module_b": "hotel-pms-server", "hub_c": "hotel-hub-c", "module_d": "hotel-dialogue-d"}
DIRECTORIES = {
    "module_b": Path("modules/module_b_pms/src"),
    "hub_c": Path("."),
    "module_d": Path("modules/module_d_dialogue/03_hotel_agent_sdk"),
}
PROC = Path("/proc")


class GuardError(RuntimeError):
    """Safe, operator-facing diagnostics. Never include configuration values."""


def require(condition, message):
    if not condition:
        raise GuardError(message)


def parse_cli(argv):
    parser = argparse.ArgumentParser(allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    start = actions.add_parser("start", allow_abbrev=False)
    start.add_argument("--skip-b", action="store_true")
    start.add_argument("--build-frontend", action="store_true")
    start.add_argument("--with-mock-a", action="store_true", help="Use the Hub's embedded simulator")
    group = start.add_mutually_exclusive_group()
    group.add_argument("--skip-d", action="store_true", help="Default. Do not launch LinkSoul")
    group.add_argument("--with-d", action="store_true")
    start.add_argument("--confirm-d-unique", action="store_true",
                       help="Confirm every OTHER instance for this AGIBOT_APP_ID is stopped")
    actions.add_parser("stop")
    actions.add_parser("health").add_argument("--require-d", action="store_true")
    check = actions.add_parser("preflight", allow_abbrev=False, help="Read staged files only, offline")
    check.add_argument("--root", type=Path, default=ROOT, help="Local deployment snapshot")
    check.add_argument("--nginx", type=Path, help="Prepared local site file")
    check.add_argument("--shared-entry", type=Path, metavar="DIST",
                       help="Only check /hotel/ entry settings and the local Vite build")
    check.add_argument("--cert", type=Path, help="Optional local public PEM certificate, leaf first")
    check.add_argument("--with-d", action="store_true", help="Also verify the staged D configuration")
    check.add_argument("--confirm-d-unique", action="store_true", help="Operator attests no other D instance")
    check.add_argument("--json", action="store_true")
    switch = actions.add_parser("switch", allow_abbrev=False)
    switch.add_argument("mode", choices=("cloud_nginx", "lan_fallback"))
    hosts = switch.add_mutually_exclusive_group(required=True)
    hosts.add_argument("--domain")
    hosts.add_argument("--ip")
    switch.add_argument("--port", type=int, help="TLS listener (443), or local Hub port for 127.0.0.1")
    args = parser.parse_args(argv)
    if args.action == "start" and args.with_d != args.confirm_d_unique:
        parser.error("D requires both --with-d and --confirm-d-unique")
    if args.action == "preflight" and args.confirm_d_unique and not args.with_d:
        parser.error("--confirm-d-unique requires --with-d")
    if args.action == "preflight" and args.shared_entry and (args.nginx or args.cert or args.with_d):
        parser.error("--shared-entry checks entry settings and assets only. Omit --nginx, --cert and --with-d")
    return args


def mode_updates(args):
    local = args.ip == LOOPBACK
    port = args.port if args.port is not None else (8080 if local else 443)
    require(1 <= port <= 65535, "Invalid port")
    if args.domain:
        host = args.domain.lower()
        require(len(host) <= 253 and "." in host and not re.fullmatch(r"[0-9.]+", host)
                and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part)
                        for part in host.split(".")), "Expected a DNS name without scheme or port")
    else:
        require(args.mode == "lan_fallback" and args.ip, "Cloud mode requires --domain")
        address = ipaddress.IPv4Address(args.ip)
        require(local or any(address in ipaddress.ip_network(net)
                             for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")),
                "LAN requires a private IPv4 address or local loopback")
        host = str(address)
    hub_port = port if local else 8080
    require(local or port not in {8080, 8082, 8765}, "Use a separate Nginx TLS port")
    authority = host if not local and port == 443 else f"{host}:{port}"
    base = ("http://" if local else "https://") + authority
    ws = ("ws://" if local else "wss://") + authority
    internal = f"http://{LOOPBACK}:{hub_port}/api/hub/events"
    return {
        "DEPLOY_MODE": args.mode, "HUB_HOST": LOOPBACK, "HUB_PORT": str(hub_port),
        "PUBLIC_BASE_URL": base, "PUBLIC_WS_URL": ws, "HUB_CORS_ORIGINS": base,
        "PMS_PUBLIC_VIEW_URL": base + "/pms/", "DIALOGUE_METRICS_PUSH_URL": internal + "/dialogue",
        "OTA_SCREEN_WEBHOOK_URL": internal + "/ota-screen", "HUB_NAV_REQUEST_URL": internal + "/nav-request",
    }


def bindings(path):
    require(path.is_file() and not path.is_symlink(), "Expected a regular .env file")
    with path.open(encoding="utf-8") as stream:
        seen = set()
        for item in parse_stream(stream):
            require(not item.error and (item.key is None or item.value is not None),
                    f"Invalid .env syntax at line {item.original.line}")
            if item.key:
                require(item.key not in seen and re.fullmatch(r"[A-Z][A-Z0-9_]*", item.key),
                        f"Duplicate or invalid setting at line {item.original.line}")
                seen.add(item.key)
            yield item


def read_config(path):
    list(bindings(path))
    values = dotenv_values(path)
    # Match HubConfig without inheriting unrelated service overrides from the shell.
    defaults = HubConfig()
    overrides = {key: values.get(key.upper(), getattr(defaults, key)) for key in defaults.__dataclass_fields__}
    cfg = HubConfig.from_env(env_file=path, overrides=overrides)
    d_port = int(values.get("OTA_SCREEN_PORT", "8765"))
    require(cfg.hub_host == LOOPBACK and values.get("OTA_SCREEN_HOST", LOOPBACK) == LOOPBACK,
            "Hub and D must bind to 127.0.0.1")
    require(1 <= cfg.hub_port <= 65535 and 1 <= d_port <= 65535 and len({cfg.hub_port, d_port, 8082}) == 3,
            "Invalid or overlapping service ports")
    require(cfg.pms_base_url == "http://127.0.0.1:8082" and cfg.dialogue_base_url == f"http://127.0.0.1:{d_port}",
            "PMS and D must use their local endpoints")
    base = urlsplit(cfg.public_base_url)
    local = cfg.deploy_mode == "lan_fallback" and base.hostname == LOOPBACK and base.port == cfg.hub_port
    require(base.hostname and base.username is None and not base.path and not base.query and not base.fragment
            and base.scheme == ("http" if local else "https")
            and cfg.public_ws_url == ("ws://" if local else "wss://") + base.netloc,
            "Use matching HTTPS/WSS origins, or HTTP/WS on loopback only")
    require(cfg.hub_cors_origins and all(
        origin == cfg.public_base_url or (
            origin.startswith("https://") and "*" not in origin and urlsplit(origin).hostname
        ) for origin in cfg.hub_cors_origins
    ), "CORS requires explicit, trusted origins")
    require(cfg.pms_public_view_url == cfg.public_base_url + "/pms/"
            or cfg.pms_public_view_url.startswith("https://"), "PMS public view requires HTTPS")
    return cfg, d_port


def switch_mode(root, args):
    updates = mode_updates(args)
    target = root / ".env"
    require(not target.is_symlink(), "Refusing to replace a linked .env")
    source = target if target.exists() else root / ".env.example"
    lines = []
    for item in bindings(source):
        if item.key in updates:
            # python-dotenv attaches preceding blank lines to a binding.
            lines.append("\n" * (len(item.original.string) - len(item.original.string.lstrip("\n"))))
            lines.append(f"{item.key}={updates.pop(item.key)}\n")
        else:
            lines.append(item.original.string)
    text = "".join(lines).rstrip("\n") + "\n"
    text += "".join(f"{key}={value}\n" for key, value in updates.items())
    with tempfile.NamedTemporaryFile(dir=root, prefix=".env.candidate.", delete=False) as stream:
        candidate = Path(stream.name)
    try:
        candidate.write_bytes(text.encode("utf-8"))
        cfg, _ = read_config(candidate)
        if target.exists():
            backup = root / f".env.bak.{time.strftime('%Y%m%d_%H%M%S')}.{uuid4().hex[:8]}"
            with backup.open("xb") as dest:
                os.chmod(backup, 0o600)
                dest.write(target.read_bytes())
            print("[OK] Prior configuration saved in", backup.name)
        os.replace(candidate, target)
    finally:
        candidate.unlink(missing_ok=True)
    print("[OK]", cfg.deploy_mode, cfg.public_base_url, f"Hub {LOOPBACK}:{cfg.hub_port}")
    print(f"[A] {cfg.public_ws_url}/ws/robot?device_id={quote(cfg.robot_device_id, safe='')}")
    print("[NEXT] Check Nginx and certificate trust separately. Restart using the original service manager.")


def processes():
    """Only inspect command names and working directories. Never read process environments."""
    for proc in PROC.glob("[0-9]*"):
        try:
            argv = os.fsdecode((proc / "cmdline").read_bytes()).rstrip("\0").split("\0")
            if "hotel_b.receiver" in argv or any(arg.endswith("hotel_b/receiver.py") for arg in argv):
                yield "receiver", int(proc.name)
            elif any(arg.endswith("03_hotel_agent_sdk/main.py") for arg in argv) or (
                any(arg in {"main.py", "./main.py"} for arg in argv)
                and (proc / "cwd").resolve(strict=True).name == "03_hotel_agent_sdk"
            ):
                yield "module_d", int(proc.name)
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue


def unit_active(name):
    if not Path("/run/systemd/system").exists():
        return False
    result = subprocess.run(["systemctl", "list-units", "--no-pager", "--no-legend", "--plain",
                             f"{UNITS[name]}.service"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=5)
    require(result.returncode == 0, "Cannot verify systemd unit status")
    return bool(result.stdout.strip())


def identity(pid, name, marker, root):
    require(type(pid) is int and pid > 1 and isinstance(marker, str) and re.fullmatch("[0-9a-f]{32}", marker),
            f"Invalid {name} ownership record")
    proc = PROC / str(pid)
    cmd = os.fsdecode((proc / "cmdline").read_bytes()).split("\0")
    require(name in DIRECTORIES and proc.stat().st_uid == os.geteuid()
            and (proc / "cwd").resolve(strict=True) == (root / DIRECTORIES[name]).resolve()
            and cmd[1:3] == ["-X", f"hotel_{name}={marker}"],
            f"Foreign or reused PID for {name}, no signal sent")
    # /proc/stat field 2 (comm) may contain spaces and parentheses.
    ticks = (proc / "stat").read_text().rsplit(")", 1)[1].split()[19]
    return {"pid": pid, "marker": marker, "ticks": ticks, "mock": "hotel_mock_a" in cmd,
            "boot": (PROC / "sys/kernel/random/boot_id").read_text().strip()}


@contextmanager
def owned_process(path, name):
    """Pin the PID first. Even reuse during the checks cannot redirect a signal."""
    if not path.exists():
        yield None
        return
    require(not path.is_symlink(), "Refusing linked service record")
    record = json.loads(path.read_text(encoding="utf-8"))
    require(isinstance(record, dict) and type(record.get("pid")) is int and 1 < record["pid"] < 2**31,
            f"Legacy or malformed {name} PID file. Verify it manually")
    try:
        fd = os.pidfd_open(record["pid"])
    except ProcessLookupError:
        path.unlink()
        yield None
        return
    try:
        require(record == identity(record["pid"], name, record.get("marker"), path.parents[2]),
                f"Stale {name} identity")
        yield fd
    finally:
        os.close(fd)


def stop_one(pid_dir, name):
    path = pid_dir / f"{name}.pid"
    with owned_process(path, name) as fd:
        if fd is None:
            return
        signal.pidfd_send_signal(fd, signal.SIGTERM)
        require(select.select([fd], [], [], 10)[0], f"{name} still stopping, retained ownership record")
        path.unlink()
        print("[STOP]", name)


def fetch(port, path):
    # HTTPConnection bypasses proxies and never follows redirects off loopback.
    with closing(HTTPConnection(LOOPBACK, port, timeout=2)) as conn:
        conn.request("GET", path)
        response = conn.getresponse()
        require(response.status == 200, f"Local HTTP check failed on port {port}")
        return json.load(response)


def ready(name, port, mock=False):
    data = fetch(port, "/health" if name == "module_b" else "/api/health")
    require(isinstance(data, dict) and data.get("status") == "ok"
            and (name != "hub_c" or data.get("db_ok") is True)
            and (not mock or data.get("robot", {}).get("online") is True), f"{name} is not ready")
    return data


def service_command(root, name, port, marker, mock=False):
    cwd = root / DIRECTORIES[name]
    venv = (cwd.parent if name == "module_b" else cwd) / ".venv/bin/python"
    command = [str(venv if venv.is_file() else sys.executable), "-X", f"hotel_{name}={marker}", "-u"]
    if name == "module_b":
        command += ["-m", "hotel_b"]
    elif name == "hub_c":
        if mock:
            command += ["-X", "hotel_mock_a"]
        command += ["-m", "uvicorn", "modules.module_c_dashboard.backend.main:app",
                    "--host", LOOPBACK, "--port", str(port), "--proxy-headers", "--no-access-log"]
    else:
        command += ["main.py"]
    return cwd, command


def service_environment(name, cfg, port, mock):
    env = {key: os.environ[key] for key in ("PATH", "HOME", "LANG", "LC_ALL", "TZ") if key in os.environ}
    env.update(NO_PROXY="127.0.0.1,localhost", PYTHONUNBUFFERED="1")
    if name == "hub_c":
        env["MOCK_ROBOT_ENABLED"] = "true" if mock else "false"
    elif name == "module_d":
        hook = f"http://127.0.0.1:{cfg.hub_port}/api/hub/events"
        env.update(OTA_SCREEN_HOST=LOOPBACK, OTA_SCREEN_PORT=str(port), OTA_SCREEN_ENABLED="true",
                   HUB_INGEST_TOKEN=cfg.hub_ingest_token, DIALOGUE_METRICS_PUSH_URL=hook + "/dialogue",
                   OTA_SCREEN_WEBHOOK_URL=hook + "/ota-screen", HUB_NAV_REQUEST_URL=hook + "/nav-request")
    return env


def start(root, pid_dir, args, cfg, d_port):
    for secret in (cfg.admin_password, cfg.jwt_secret, cfg.robot_device_token):
        require(secret.strip() and not secret.startswith("CHANGE_ME"), "Replace placeholder credentials in .env")
    require(not cfg.mock_robot_enabled or args.with_mock_a, "Explicit --with-mock-a required for configured Mock A")
    services = {}
    if not args.skip_b:
        b = configparser.ConfigParser(interpolation=None)
        b.read(root / "modules/module_b_pms/config/config.ini", encoding="utf-8-sig")
        require(b.get("server", "host") == LOOPBACK and b.getint("server", "port") == 8082,
                "B server must use 127.0.0.1:8082")
        services["module_b"] = 8082
    services["hub_c"] = cfg.hub_port
    if args.with_d:
        services["module_d"] = d_port
    running = list(processes())
    require(not any(role == "receiver" for role, _ in running), "Prohibited B receiver detected")
    pending = {}
    for name, port in services.items():
        require(not unit_active(name), f"{name} is systemd-managed. Use its original manager")
        path = pid_dir / f"{name}.pid"
        with owned_process(path, name) as fd:
            if fd is not None:
                managed = json.loads(path.read_text(encoding="utf-8"))
                if name == "hub_c":
                    require(managed["mock"] == args.with_mock_a,
                            "Running A mode differs. Stop the managed Hub before switching modes")
                if name == "module_d":
                    require(all(pid == managed["pid"] for role, pid in running if role == name),
                            "Another D instance is present")
                ready(name, port, name == "hub_c" and args.with_mock_a)
                print("[SKIP]", name, "already managed")
                continue
        if name == "module_d":
            require(not any(role == name for role, _ in running), "D instance already present")
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((LOOPBACK, port))
        pending[name] = port
    if args.build_frontend:
        subprocess.run(["npm", "run", "build"], cwd=root / "modules/module_c_dashboard/frontend", check=True)
    elif not (root / "modules/module_c_dashboard/frontend/dist/index.html").is_file():
        print("[WARN] Frontend dist missing. Use --build-frontend to serve the UI")
    logs = root / "runtime/logs"
    logs.mkdir(parents=True, exist_ok=True)
    launched = []
    try:
        for name, port in pending.items():
            marker = uuid4().hex
            cwd, command = service_command(root, name, port, marker, args.with_mock_a)
            env = service_environment(name, cfg, port, args.with_mock_a)
            if name == "module_d":
                require(not unit_active(name) and not any(role == name for role, _ in processes()),
                        "D became active during startup")
            with (logs / f"{name}.log").open("ab") as log:
                child = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=log,
                                         stderr=subprocess.STDOUT, start_new_session=True)
            try:
                record = identity(child.pid, name, marker, root)
                with (pid_dir / f"{name}.pid").open("x", encoding="utf-8") as out:
                    json.dump(record, out)
            except BaseException:
                child.terminate()
                raise
            launched.append(name)
            deadline = time.monotonic() + 30
            while child.poll() is None:
                try:
                    ready(name, port, name == "hub_c" and args.with_mock_a)
                    print("[START]", name, "ready")
                    break
                except (GuardError, OSError, ValueError, HTTPException):
                    require(time.monotonic() < deadline, f"{name} health timeout")
                    time.sleep(0.2)
            else:
                raise GuardError(f"{name} exited during startup")
    except BaseException:
        for name in reversed(launched):
            try:
                stop_one(pid_dir, name)
            except Exception:
                print("[WARN] Inspect managed service", name, file=sys.stderr)
        raise


def health(cfg, d_port, require_d):
    require(not any(role == "receiver" for role, _ in processes()), "Prohibited B receiver detected")
    ready("module_b", 8082)
    hub = ready("hub_c", cfg.hub_port)
    require(hub.get("deploy_mode") == cfg.deploy_mode, "Running Hub mode differs from .env")
    require(isinstance(fetch(cfg.hub_port, "/api/dashboard/summary").get("kpis"), dict), "Missing KPIs")
    with closing(sqlite3.connect(cfg.hub_db_path.as_uri() + "?mode=ro", uri=True, timeout=3)) as db:
        require(db.execute("PRAGMA quick_check").fetchone() == ("ok",), "SQLite quick_check failed")
        db.execute("SELECT COUNT(*) FROM events").fetchone()
    print("[OK] B, Hub+C, dashboard, SQLite. robot_online=%s mutex_idle=%s" %
          (hub["robot"].get("online") is True, hub["mutex"].get("idle") is True))
    try:
        ready("module_d", d_port)
        print("[OK] D HTTP hook available. LinkSoul connectivity is unverified")
    except (OSError, GuardError, ValueError, HTTPException):
        require(not require_d, "D HTTP hook unavailable")
        print("[SKIP] Optional D HTTP hook unavailable")


@contextmanager
def management_lock(pid_dir):
    import fcntl
    pid_dir.mkdir(parents=True, exist_ok=True)
    with (pid_dir / "manager.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def main(argv=None):
    args = parse_cli(argv)
    if args.action == "preflight":
        from deploy.scripts.deploy_preflight import preflight
        return preflight(args)
    os.umask(0o077)
    if args.action == "switch":
        with management_lock(ROOT / "runtime/pids") if sys.platform == "linux" else nullcontext():
            switch_mode(ROOT, args)
        return
    require(sys.platform == "linux", "Service management requires Linux")
    if args.action == "health":
        health(*read_config(ROOT / ".env"), args.require_d)
        return
    require(hasattr(os, "pidfd_open") and hasattr(signal, "pidfd_send_signal"), "Linux pidfd support required")
    os.close(os.pidfd_open(os.getpid()))
    pid_dir = ROOT / "runtime/pids"
    with management_lock(pid_dir):
        if args.action == "start":
            start(ROOT, pid_dir, args, *read_config(ROOT / ".env"))
        else:
            failed = False
            for name in ("mock_a", "module_d", "hub_c", "module_b"):
                try:
                    stop_one(pid_dir, name)
                except (GuardError, OSError, ValueError) as exc:
                    print("[WARN]", name, str(exc) if isinstance(exc, GuardError) else type(exc).__name__)
                    failed = True
            require(not failed, "Unverified or busy processes left untouched. Check their original manager")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except GuardError as exc:
        sys.exit(f"[ERROR] {exc}")
    except (OSError, ValueError, HTTPException, configparser.Error, sqlite3.Error, subprocess.SubprocessError) as exc:
        sys.exit(f"[ERROR] {type(exc).__name__}. Check service configuration, ownership and ports")
