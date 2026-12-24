"""Manage local Windows Module D (pure-cloud CAG + optional bidirectional SSH tunnel to cloud Hub)."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from typing import Any
from uuid import uuid4


ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "modules/module_d_dialogue/03_hotel_agent_sdk"
ENV_PATH = APP / ".env"
VENV_PYTHON = APP / ".venv" / "Scripts" / "python.exe"
LOGS_DIR = APP / "logs"
LOG_FILE = LOGS_DIR / "local_d.log"
READINESS_SCRIPT = Path(__file__).resolve().with_name("dialogue_readiness.py")
HOME = ROOT / "runtime/hotelctl"
LOCK_FILE = HOME / "local-d.lock"
STATE_FILE = HOME / "local-d-state.json"
STOP_FILE = HOME / "local-d.stop"
TUNNEL_STOP_FILE = HOME / "local-d-tunnel.stop"
CN_TZ = timezone(timedelta(hours=8))

DEFAULT_CLOUD_ENV = "/opt/white-dew/hotel-competition/.env"
DEFAULT_LOCAL_PORT = 8765
DEFAULT_FORWARD_PORT = 18080
DEFAULT_REVERSE_PORT = 18765
DEFAULT_CLOUD_HUB_PORT = 8080
TUNNEL_HEALTH_POLL_SEC = 1.5
TUNNEL_STALE_FAIL_LIMIT = 4
TUNNEL_CONNECT_FAIL_LIMIT = 8
TUNNEL_BACKOFF_INITIAL_SEC = 1.5
TUNNEL_BACKOFF_MAX_SEC = 15.0

COMPETITION_AGENT_CODE = "AI_AGENT_4d183159"
DEFAULT_LLM_BASE_URL = "https://ark.cn-beijing.volces.com/api/v3"
DEFAULT_LLM_MODEL = "deepseek-v4-1-flash-261214"

DEFAULT_ENV_ENTRIES: list[tuple[str, str]] = [
    ("AGIBOT_APP_ID", ""),
    ("AGIBOT_APP_KEY", ""),
    ("AGIBOT_APP_SECRET", ""),
    ("AGIBOT_AGENT_CODE", COMPETITION_AGENT_CODE),
    ("HOTEL_INPUT_MODE", "audio2llm"),
    ("VOLC_ASR_API_KEY", ""),
    ("VOLC_ASR_URL", "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async"),
    ("HOTEL_IGNORE_WHILE_SPEAKING", "false"),
    ("HOTEL_FAST_ROUTE", "true"),
    ("HOTEL_SKILL_ISOLATION", "true"),
    ("NO_PROXY", "127.0.0.1,localhost"),
    ("HOTEL_LLM_BASE_URL", DEFAULT_LLM_BASE_URL),
    ("HOTEL_LLM_MODEL", DEFAULT_LLM_MODEL),
    ("HOTEL_LLM_THINK_MODE", "ark"),
    ("SCOPE_ROUTER_LLM_API_KEY", ""),
    ("GENERAL_CHAT_LLM_API_KEY", ""),
    ("BUSINESS_LLM_API_KEY", ""),
    ("HOTEL_KB_PROVIDER", "inline_context"),
    ("HOTEL_KB_INLINE_PATH", "config/hotel_knowledge_full.md"),
    ("OTA_SCREEN_ENABLED", "true"),
    ("OTA_SCREEN_HOST", "127.0.0.1"),
    ("OTA_SCREEN_PORT", str(DEFAULT_LOCAL_PORT)),
    ("OTA_DISPLAY_DURATION_SEC", "30"),
    ("HOTEL_CLOUD_SSH_HOST", ""),
    ("HOTEL_CLOUD_FORWARD_PORT", str(DEFAULT_FORWARD_PORT)),
    ("HOTEL_CLOUD_REVERSE_PORT", str(DEFAULT_REVERSE_PORT)),
    ("DIALOGUE_METRICS_PUSH_URL", f"http://127.0.0.1:{DEFAULT_FORWARD_PORT}/api/hub/events/dialogue"),
    ("HUB_NAV_REQUEST_URL", f"http://127.0.0.1:{DEFAULT_FORWARD_PORT}/api/hub/events/nav-request"),
    ("OTA_SCREEN_WEBHOOK_URL", f"http://127.0.0.1:{DEFAULT_FORWARD_PORT}/api/hub/events/ota-screen"),
    ("HUB_INGEST_TOKEN", ""),
    ("HUB_PUSH_TIMEOUT_SEC", "2.0"),
]

REQUIRED_SECRET_KEYS = (
    "AGIBOT_APP_ID",
    "AGIBOT_APP_KEY",
    "AGIBOT_APP_SECRET",
    "VOLC_ASR_API_KEY",
    "VOLC_ASR_URL",
    "SCOPE_ROUTER_LLM_API_KEY",
    "GENERAL_CHAT_LLM_API_KEY",
    "BUSINESS_LLM_API_KEY",
)

INSPECTED_KEYS = (
    "AGIBOT_APP_ID",
    "AGIBOT_APP_KEY",
    "AGIBOT_APP_SECRET",
    "AGIBOT_AGENT_CODE",
    "HOTEL_INPUT_MODE",
    "VOLC_ASR_API_KEY",
    "VOLC_ASR_URL",
    "HOTEL_IGNORE_WHILE_SPEAKING",
    "HOTEL_FAST_ROUTE",
    "HOTEL_SKILL_ISOLATION",
    "HOTEL_KB_PROVIDER",
    "HOTEL_KB_INLINE_PATH",
    "HOTEL_LLM_BASE_URL",
    "HOTEL_LLM_MODEL",
    "HOTEL_LLM_THINK_MODE",
    "SCOPE_ROUTER_LLM_API_KEY",
    "GENERAL_CHAT_LLM_API_KEY",
    "BUSINESS_LLM_API_KEY",
    "OTA_SCREEN_HOST",
    "OTA_SCREEN_PORT",
    "HOTEL_CLOUD_SSH_HOST",
    "HOTEL_CLOUD_FORWARD_PORT",
    "HOTEL_CLOUD_REVERSE_PORT",
    "DIALOGUE_METRICS_PUSH_URL",
    "HUB_NAV_REQUEST_URL",
    "HUB_NAV_CANCEL_URL",
    "OTA_SCREEN_WEBHOOK_URL",
    "HUB_INGEST_TOKEN",
)

HUB_HOOK_KEYS = (
    "DIALOGUE_METRICS_PUSH_URL",
    "HUB_NAV_REQUEST_URL",
    "HUB_NAV_CANCEL_URL",
    "OTA_SCREEN_WEBHOOK_URL",
    "HUB_INGEST_TOKEN",
)


def now_iso() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


def parse_env_text(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def read_env_file(path: Path = ENV_PATH) -> dict[str, str]:
    if not path.is_file():
        return {}
    return parse_env_text(path.read_text(encoding="utf-8"))


def format_env_entries(values: dict[str, str]) -> str:
    lines = [
        "# Local Windows Module D (pure-cloud CAG + Volcengine SAUC + optional SSH tunnel).",
        "# Private file: NEVER commit to Git or echo secret values in logs/chat.",
    ]
    seen: set[str] = set()
    for key, default in DEFAULT_ENV_ENTRIES:
        val = values.get(key, default)
        lines.append(f"{key}={val}")
        seen.add(key)
    for key, val in values.items():
        if key not in seen:
            lines.append(f"{key}={val}")
    return "\n".join(lines) + "\n"


def lock_private_file(path: Path) -> bool:
    """Restrict file ACL to the current Windows user (best-effort on POSIX)."""
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
            return True
        except OSError:
            return False
    icacls = shutil.which("icacls")
    user = os.environ.get("USERNAME", "").strip()
    if not user:
        import getpass
        try:
            user = getpass.getuser().strip()
        except Exception:  # noqa: BLE001
            user = ""
    if not icacls or not user:
        return False
    domain = os.environ.get("USERDOMAIN", "").strip()
    principal = f"{domain}\\{user}" if domain and "\\" not in user else user
    res = subprocess.run(
        [icacls, str(path), "/inheritance:r", "/grant:r", f"{principal}:(F)"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
    )
    return res.returncode == 0


def write_env_file(values: dict[str, str], path: Path = ENV_PATH) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    content = format_env_entries(values).encode("utf-8")
    tmp = path.with_suffix(".env.tmp")
    tmp.write_bytes(content)
    lock_private_file(tmp)
    tmp.replace(path)
    return lock_private_file(path)


def init_env_file(
    path: Path = ENV_PATH,
    *,
    merge_defaults: bool = False,
    cloud_ssh: str | None = None,
) -> tuple[bool, bool]:
    """Create or optionally merge missing default keys into local .env.

    Returns (changed, acl_locked). Never overwrites existing non-empty keys.
    """
    existing = read_env_file(path)
    if path.is_file() and not merge_defaults:
        return False, lock_private_file(path)
    merged: dict[str, str] = {}
    for key, default in DEFAULT_ENV_ENTRIES:
        merged[key] = existing[key] if key in existing else default
    for key, val in existing.items():
        if key not in merged:
            merged[key] = val
    if cloud_ssh:
        merged["HOTEL_CLOUD_SSH_HOST"] = cloud_ssh.strip()
    locked = write_env_file(merged, path)
    return True, locked


def merge_env_updates(
    existing: dict[str, str],
    updates: dict[str, str],
    *,
    overwrite: bool = True,
) -> dict[str, str]:
    merged: dict[str, str] = {}
    for key, default in DEFAULT_ENV_ENTRIES:
        merged[key] = existing[key] if key in existing else default
    for key, val in existing.items():
        if key not in merged:
            merged[key] = val
    for key, val in updates.items():
        if overwrite or not merged.get(key, "").strip():
            merged[key] = val
    return merged


def print_env_status(values: dict[str, str]) -> None:
    print("本机 .env 字段状态（仅显示 SET/EMPTY，绝不回显密钥值）：")
    for key in INSPECTED_KEYS:
        state = "SET" if values.get(key, "").strip() else "EMPTY"
        print(f"  {key}={state}")


def ssh_executable() -> str | None:
    return shutil.which("ssh")


def check_port_free(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.5)
        return sock.connect_ex((host, port)) != 0


def check_http_health(port: int, path: str = "/api/health", timeout: float = 1.0) -> tuple[bool, dict[str, Any]]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read(65536)
        if resp.status != 200:
            return False, {}
        data = json.loads(body.decode("utf-8"))
        return isinstance(data, dict) and data.get("status") == "ok", data if isinstance(data, dict) else {}
    except (OSError, ValueError, http.client.HTTPException):
        return False, {}
    finally:
        conn.close()


def run_readiness_check() -> tuple[bool, dict[str, Any]]:
    if not VENV_PYTHON.is_file():
        return False, {"missing": ["dedicated_venv"], "checks": {"dedicated_venv": False}}
    flag = "--local-win" if os.name == "nt" else ""
    cmd = [str(VENV_PYTHON), "-I", "-B", str(READINESS_SCRIPT)]
    if flag:
        cmd.append(flag)
    res = subprocess.run(
        cmd,
        cwd=APP,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    try:
        payload = json.loads(res.stdout) if res.stdout.strip() else {}
    except ValueError:
        payload = {}
    return res.returncode == 0, payload


def build_tunnel_command(
    ssh_host: str,
    *,
    forward_port: int = DEFAULT_FORWARD_PORT,
    reverse_port: int = DEFAULT_REVERSE_PORT,
    local_d_port: int = DEFAULT_LOCAL_PORT,
    cloud_hub_port: int = DEFAULT_CLOUD_HUB_PORT,
    ssh_bin: str = "ssh",
) -> list[str]:
    return [
        ssh_bin,
        "-N",
        "-T",
        "-o", "ExitOnForwardFailure=yes",
        "-o", "TCPKeepAlive=yes",
        "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=2",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=5",
        "-L", f"127.0.0.1:{forward_port}:127.0.0.1:{cloud_hub_port}",
        "-R", f"127.0.0.1:{reverse_port}:127.0.0.1:{local_d_port}",
        ssh_host.strip(),
    ]


def build_child_env(
    env_values: dict[str, str],
    *,
    standalone: bool,
    forward_port: int = DEFAULT_FORWARD_PORT,
) -> dict[str, str]:
    env = dict(os.environ)
    env.update(env_values)
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["NO_PROXY"] = env_values.get("NO_PROXY") or "127.0.0.1,localhost"
    if standalone:
        for key in HUB_HOOK_KEYS:
            env[key] = ""
    else:
        env.setdefault("DIALOGUE_METRICS_PUSH_URL", f"http://127.0.0.1:{forward_port}/api/hub/events/dialogue")
        env.setdefault("HUB_NAV_REQUEST_URL", f"http://127.0.0.1:{forward_port}/api/hub/events/nav-request")
        env.setdefault("OTA_SCREEN_WEBHOOK_URL", f"http://127.0.0.1:{forward_port}/api/hub/events/ota-screen")
    return env


def parse_port(values: dict[str, str], key: str, default: int) -> int:
    raw = values.get(key, "").strip()
    if not raw:
        return default
    try:
        port = int(raw)
        return port if 0 < port < 65536 else default
    except ValueError:
        return default


@contextmanager
def acquire_lock(path: Path = LOCK_FILE):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as stream:
        if os.name == "nt":
            import msvcrt
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def is_locked(path: Path = LOCK_FILE) -> bool:
    try:
        with acquire_lock(path):
            return False
    except (PermissionError, BlockingIOError):
        return True


def is_pid_alive(pid: int | None) -> bool:
    if not isinstance(pid, int) or pid <= 0:
        return False
    if os.name == "nt":
        res = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
        )
        return str(pid) in res.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


_STATE_LOCK = threading.Lock()


def read_state() -> dict[str, Any]:
    with _STATE_LOCK:
        if not STATE_FILE.is_file():
            return {}
        try:
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}


def _write_state_unlocked(state: dict[str, Any]) -> None:
    HOME.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(STATE_FILE)


def write_state(state: dict[str, Any]) -> None:
    with _STATE_LOCK:
        _write_state_unlocked(state)


def update_state(**fields: Any) -> dict[str, Any]:
    with _STATE_LOCK:
        cur: dict[str, Any] = {}
        if STATE_FILE.is_file():
            try:
                loaded = json.loads(STATE_FILE.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    cur = loaded
            except (OSError, ValueError):
                cur = {}
        cur.update(fields)
        _write_state_unlocked(cur)
        return cur


def terminate_pid(pid: int | None, timeout_sec: float = 8.0) -> None:
    if not is_pid_alive(pid):
        return
    assert pid is not None
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            check=False,
        )
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + timeout_sec
    while time.monotonic() < deadline and is_pid_alive(pid):
        time.sleep(0.1)
    if is_pid_alive(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


def _append_log(message: str) -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    stamp = now_iso()
    with LOG_FILE.open("a", encoding="utf-8") as log:
        log.write(f"{stamp} INFO local_dialogue {message}\n")


def _tunnel_supervisor_loop(
    ssh_host: str,
    forward_port: int,
    reverse_port: int,
    local_port: int,
    stop_event: threading.Event,
) -> None:
    backoff = TUNNEL_BACKOFF_INITIAL_SEC
    reconnects = 0
    ssh = ssh_executable() or "ssh"
    while not stop_event.is_set() and not TUNNEL_STOP_FILE.exists():
        cmd = build_tunnel_command(
            ssh_host,
            forward_port=forward_port,
            reverse_port=reverse_port,
            local_d_port=local_port,
            ssh_bin=ssh,
        )
        _append_log(f"ssh_tunnel_starting forward={forward_port}->{DEFAULT_CLOUD_HUB_PORT} reverse={reverse_port}->{local_port}")
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        last_error: str | None = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=flags,
            )
            update_state(tunnel_pid=proc.pid, tunnel_state="connecting")
            started = time.monotonic()
            was_connected = False
            consecutive_fails = 0
            while proc.poll() is None and not stop_event.is_set() and not TUNNEL_STOP_FILE.exists():
                healthy, _ = check_http_health(forward_port, timeout=0.8)
                cur = read_state()
                if healthy:
                    consecutive_fails = 0
                    was_connected = True
                    backoff = TUNNEL_BACKOFF_INITIAL_SEC
                    if (
                        cur.get("tunnel_state") != "connected"
                        or cur.get("last_tunnel_error") is not None
                        or cur.get("tunnel_reconnects") != reconnects
                    ):
                        update_state(
                            tunnel_state="connected",
                            last_hub_ok_at=now_iso(),
                            last_tunnel_error=None,
                            tunnel_reconnects=reconnects,
                        )
                    else:
                        update_state(last_hub_ok_at=now_iso())
                else:
                    consecutive_fails += 1
                    desired = "connecting" if not was_connected else "reconnecting"
                    if cur.get("tunnel_state") != desired:
                        update_state(tunnel_state=desired)
                    limit = TUNNEL_STALE_FAIL_LIMIT if was_connected else TUNNEL_CONNECT_FAIL_LIMIT
                    if consecutive_fails >= limit:
                        last_error = "tunnel_stale_recycled"
                        _append_log(
                            f"ssh_tunnel_stale_recycle consecutive_fails={consecutive_fails} was_connected={was_connected}"
                        )
                        terminate_pid(proc.pid)
                        break
                stop_event.wait(TUNNEL_HEALTH_POLL_SEC)
            if stop_event.is_set() or TUNNEL_STOP_FILE.exists():
                terminate_pid(proc.pid)
                break
            reconnects += 1
            uptime = time.monotonic() - started
            if last_error is None:
                last_error = f"ssh_exit_{proc.returncode}"
                backoff = TUNNEL_BACKOFF_INITIAL_SEC if uptime > 20.0 else min(TUNNEL_BACKOFF_MAX_SEC, backoff * 1.5)
            _append_log(f"ssh_tunnel_exited rc={proc.returncode} err={last_error} retry_in={backoff:.1f}s")
        except OSError as exc:
            reconnects += 1
            last_error = f"ssh_os_error_{type(exc).__name__}"
            _append_log(f"ssh_tunnel_error type={type(exc).__name__} retry_in={backoff:.1f}s")
        update_state(
            tunnel_pid=None,
            tunnel_state="reconnecting",
            tunnel_reconnects=reconnects,
            last_tunnel_error=last_error,
        )
        stop_event.wait(backoff)


def cmd_init_env(args: argparse.Namespace) -> int:
    changed, locked = init_env_file(
        ENV_PATH,
        merge_defaults=args.merge_defaults,
        cloud_ssh=args.cloud_ssh,
    )
    if changed:
        print(f"已生成/更新本机私有配置：{ENV_PATH}（ACL 锁定：{'成功' if locked else '未确认'}）")
    else:
        print(f"本机 .env 已存在，未覆盖（如需补齐缺失默认键请加 --merge-defaults）。ACL 锁定：{'成功' if locked else '未确认'}")
    print_env_status(read_env_file(ENV_PATH))
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    ok_rt, payload = run_readiness_check()
    print("本机运行时自检：", "通过" if ok_rt else "未通过")
    if payload.get("missing"):
        print("  缺失项：", ", ".join(payload["missing"]))
    values = read_env_file(ENV_PATH)
    missing_secrets = [k for k in REQUIRED_SECRET_KEYS if not values.get(k, "").strip()]
    if ENV_PATH.is_file():
        print_env_status(values)
    else:
        print("本机 .env 不存在，请先运行：hotelctl.cmd local-d init-env")
    local_port = parse_port(values, "OTA_SCREEN_PORT", DEFAULT_LOCAL_PORT)
    port_free = check_port_free(local_port)
    print(f"本机端口 127.0.0.1:{local_port}：", "空闲" if port_free else "已占用")
    if missing_secrets:
        print("待填必填密钥：", ", ".join(missing_secrets))
    return 0 if (ok_rt and not missing_secrets) else 1


def _fetch_remote_env_silent(host: str, command: str, *, interactive: bool = False) -> dict[str, str] | None:
    ssh = ssh_executable()
    if not ssh:
        return None
    cmd = [ssh, "-T" if not interactive else "-t", "-o", "StrictHostKeyChecking=yes", host, command]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", check=False)
    if res.returncode != 0:
        return None
    return parse_env_text(res.stdout)


def sync_cloud_credentials(cloud_host: str, env_path: Path = ENV_PATH) -> tuple[bool, bool, dict[str, str]]:
    """Silently sync HUB_INGEST_TOKEN and HOTEL_CLOUD_SSH_HOST into local .env.

    Returns (token_synced, acl_locked, merged_values). Never prints secret values.
    """
    host = cloud_host.strip()
    if not host:
        raise ValueError("cloud_ssh is required")
    cloud_values = _fetch_remote_env_silent(
        host,
        f"grep -E '^HUB_INGEST_TOKEN=' {DEFAULT_CLOUD_ENV}",
    )
    updates: dict[str, str] = {"HOTEL_CLOUD_SSH_HOST": host}
    token = (cloud_values or {}).get("HUB_INGEST_TOKEN", "").strip()
    if token:
        updates["HUB_INGEST_TOKEN"] = token
    merged = merge_env_updates(read_env_file(env_path), updates, overwrite=True)
    locked = write_env_file(merged, env_path)
    return bool(token), locked, merged


def cmd_sync_cloud(args: argparse.Namespace) -> int:
    cloud_host = (args.cloud_ssh or read_env_file(ENV_PATH).get("HOTEL_CLOUD_SSH_HOST", "")).strip()
    if not cloud_host:
        print("请提供 --cloud-ssh <user@cloud-host> 或先在 .env 配置 HOTEL_CLOUD_SSH_HOST。", file=sys.stderr)
        return 1
    print("正在静默同步云端共享站连接信息与 HUB_INGEST_TOKEN（绝不回显明文）...")
    token_synced, locked, merged = sync_cloud_credentials(cloud_host, ENV_PATH)
    print(f"已更新本机 {ENV_PATH}（ACL 锁定：{'成功' if locked else '未确认'}，HUB_INGEST_TOKEN：{'已同步' if token_synced else '未读取到'}）")
    print_env_status(merged)
    return 0 if token_synced else 1


def _run_supervisor(args: argparse.Namespace) -> int:
    values = read_env_file(ENV_PATH)
    local_port = parse_port(values, "OTA_SCREEN_PORT", DEFAULT_LOCAL_PORT)
    forward_port = parse_port(values, "HOTEL_CLOUD_FORWARD_PORT", DEFAULT_FORWARD_PORT)
    reverse_port = parse_port(values, "HOTEL_CLOUD_REVERSE_PORT", DEFAULT_REVERSE_PORT)
    cloud_ssh = (args.cloud_ssh or values.get("HOTEL_CLOUD_SSH_HOST", "")).strip()
    standalone = bool(args.standalone) or not cloud_ssh
    if not args.standalone and not cloud_ssh:
        print("提示：未配置 HOTEL_CLOUD_SSH_HOST 或 --cloud-ssh，自动以 --standalone 模式运行。")

    STOP_FILE.unlink(missing_ok=True)
    TUNNEL_STOP_FILE.unlink(missing_ok=True)
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    stop_event = threading.Event()
    tunnel_thread: threading.Thread | None = None
    state: dict[str, Any] = {
        "mode": "standalone" if standalone else "cloud_tunnel",
        "local_port": local_port,
        "forward_port": None if standalone else forward_port,
        "reverse_port": None if standalone else reverse_port,
        "supervisor_pid": os.getpid(),
        "d_pid": None,
        "tunnel_pid": None,
        "tunnel_state": "disabled" if standalone else "starting",
        "tunnel_reconnects": 0,
        "last_tunnel_error": None,
        "last_hub_ok_at": None,
        "started_at": now_iso(),
    }
    write_state(state)

    def handle_signal(_signum: int, _frame: Any) -> None:
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, handle_signal)
        except (ValueError, OSError):
            pass

    if not standalone:
        tunnel_thread = threading.Thread(
            target=_tunnel_supervisor_loop,
            args=(cloud_ssh, forward_port, reverse_port, local_port, stop_event),
            name="local-d-ssh-tunnel",
            daemon=True,
        )
        tunnel_thread.start()

    child_env = build_child_env(values, standalone=standalone, forward_port=forward_port)
    _append_log(f"module_d_starting mode={state['mode']} port={local_port}")
    with LOG_FILE.open("ab") as log_fp:
        d_proc = subprocess.Popen(
            [str(VENV_PYTHON), "-B", "main.py"],
            cwd=APP,
            env=child_env,
            stdin=subprocess.DEVNULL,
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        update_state(d_pid=d_proc.pid)
        try:
            while d_proc.poll() is None and not stop_event.is_set() and not STOP_FILE.exists():
                time.sleep(0.3)
        finally:
            stop_event.set()
            TUNNEL_STOP_FILE.touch()
            terminate_pid(d_proc.pid)
            if tunnel_thread is not None:
                tunnel_thread.join(timeout=5.0)
            cur = read_state()
            terminate_pid(cur.get("tunnel_pid"))
            STOP_FILE.unlink(missing_ok=True)
            TUNNEL_STOP_FILE.unlink(missing_ok=True)
            STATE_FILE.unlink(missing_ok=True)
            _append_log(f"module_d_stopped rc={d_proc.returncode}")
    return 0 if d_proc.returncode in (0, None, 1, -15) else int(d_proc.returncode)


def cmd_start(args: argparse.Namespace) -> int:
    if is_locked(LOCK_FILE):
        print("本机模块 D 已在运行，请勿重复启动（可使用 status 或 stop）。")
        return 1
    if not ENV_PATH.is_file():
        print("缺少本机 .env，请先运行：hotelctl.cmd local-d init-env。", file=sys.stderr)
        return 1
    ok_rt, payload = run_readiness_check()
    if not ok_rt:
        print("本机运行时未就绪：", ", ".join(payload.get("missing", ["unknown"])), file=sys.stderr)
        return 1
    values = read_env_file(ENV_PATH)
    missing_secrets = [k for k in REQUIRED_SECRET_KEYS if not values.get(k, "").strip()]
    if missing_secrets:
        print("缺少必填密钥，拒绝启动：", ", ".join(missing_secrets), file=sys.stderr)
        return 1
    local_port = parse_port(values, "OTA_SCREEN_PORT", DEFAULT_LOCAL_PORT)
    if not check_port_free(local_port):
        print(f"本机端口 127.0.0.1:{local_port} 已被占用，请先停止占用进程。", file=sys.stderr)
        return 1

    if args.foreground:
        with acquire_lock(LOCK_FILE):
            return _run_supervisor(args)

    worker_cmd = [sys.executable, "-B", str(Path(__file__).resolve()), "_supervise"]
    if args.standalone:
        worker_cmd.append("--standalone")
    if args.cloud_ssh:
        worker_cmd.extend(["--cloud-ssh", args.cloud_ssh])
    flags = (
        (subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS)
        if os.name == "nt"
        else 0
    )
    HOME.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        worker_cmd,
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        close_fds=True,
        creationflags=flags,
    )
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline and proc.poll() is None:
        ok, _ = check_http_health(local_port, timeout=0.8)
        if ok:
            print(f"本机模块 D 已启动并就绪：http://127.0.0.1:{local_port}/api/health")
            return cmd_status(args)
        time.sleep(0.3)
    print("启动超时或已退出，请运行：hotelctl.cmd local-d logs 查看脱敏日志。", file=sys.stderr)
    return 1


def cmd_status(_args: argparse.Namespace) -> int:
    state = read_state()
    if not is_locked(LOCK_FILE):
        if state:
            STATE_FILE.unlink(missing_ok=True)
            print("本机模块 D 未运行（已清理过期状态文件）。")
        else:
            print("本机模块 D 未运行。")
        return 0
    local_port = int(state.get("local_port") or DEFAULT_LOCAL_PORT)
    d_ok, d_health = check_http_health(local_port, timeout=1.0)
    print(f"模式：{state.get('mode', 'unknown')} · 启动时间：{state.get('started_at', 'unknown')}")
    print(f"模块 D（127.0.0.1:{local_port}）：{'正常' if d_ok else '未就绪'} · PID：{state.get('d_pid')} · 静音：{d_health.get('proactive_muted')}")
    forward_port = state.get("forward_port")
    if forward_port:
        hub_ok, _ = check_http_health(int(forward_port), timeout=1.0)
        t_state = state.get("tunnel_state", "unknown")
        print(
            f"云端隧道（正向 127.0.0.1:{forward_port}->8080 / 反向 {state.get('reverse_port')}->{local_port}）："
            f"{t_state} · 云端 Hub 健康：{'正常' if hub_ok else '暂不可达（语音不受影响）'}"
        )
        if t_state != "connected":
            print(
                f"  提示：隧道重连次数={state.get('tunnel_reconnects', 0)}，"
                f"最近异常={state.get('last_tunnel_error') or '无'}；"
                "若刚切换 Wi-Fi/5G 热点，将在约 5–10 秒内自动重连（本地语音不受影响）。"
            )
    else:
        print("云端隧道：未启用（standalone 独立模式）")
    return 0 if d_ok else 1


def cmd_stop(_args: argparse.Namespace) -> int:
    state = read_state()
    if not state and not is_locked(LOCK_FILE):
        print("本机模块 D 未运行，无需停止。")
        return 0
    STOP_FILE.touch()
    TUNNEL_STOP_FILE.touch()
    deadline = time.monotonic() + 10.0
    while is_locked(LOCK_FILE) and time.monotonic() < deadline:
        time.sleep(0.15)
    if is_locked(LOCK_FILE):
        terminate_pid(state.get("d_pid"))
        terminate_pid(state.get("tunnel_pid"))
        terminate_pid(state.get("supervisor_pid"))
    STOP_FILE.unlink(missing_ok=True)
    TUNNEL_STOP_FILE.unlink(missing_ok=True)
    STATE_FILE.unlink(missing_ok=True)
    print("本机模块 D 与托管隧道已停止。")
    return 0


def post_local_ota(
    port: int,
    path: str,
    payload: dict[str, Any] | None = None,
    timeout: float = 2.0,
) -> tuple[bool, dict[str, Any]]:
    body = json.dumps(payload or {}, ensure_ascii=False).encode("utf-8")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        raw = resp.read(65536)
        data = json.loads(raw.decode("utf-8") or "{}")
        return resp.status == 200 and isinstance(data, dict) and data.get("ok") is True, (
            data if isinstance(data, dict) else {}
        )
    except (OSError, ValueError, http.client.HTTPException):
        return False, {}
    finally:
        conn.close()


def _local_ota_url() -> tuple[int, str]:
    values = read_env_file(ENV_PATH)
    port = parse_port(values, "OTA_SCREEN_PORT", DEFAULT_LOCAL_PORT)
    return port, f"http://127.0.0.1:{port}/ota-screen"


def cmd_ota_trigger(args: argparse.Namespace) -> int:
    port, _ = _local_ota_url()
    ok, data = post_local_ota(
        port,
        "/api/ota/trigger",
        {"lang": args.lang, "duration_sec": args.duration, "trigger_source": "manual_demo"},
    )
    if not ok:
        print(f"未能触发本机 OTA 屏（127.0.0.1:{port}），请先启动本机模块 D。", file=sys.stderr)
        return 1
    state = data.get("state") or {}
    print(f"已触发 OTA 弹码：lang={state.get('lang', args.lang)} active={state.get('active')} remaining_sec={state.get('remaining_sec', args.duration)}")
    return 0


def cmd_ota_dismiss(_args: argparse.Namespace) -> int:
    port, _ = _local_ota_url()
    ok, data = post_local_ota(port, "/api/ota/dismiss")
    if not ok:
        print(f"未能收起本机 OTA 屏（127.0.0.1:{port}），请先启动本机模块 D。", file=sys.stderr)
        return 1
    state = data.get("state") or {}
    print(f"已收起 OTA 弹码，恢复待机：active={state.get('active')}")
    return 0


CLOUD_SCREEN_URL = "https://mozai.sparkrobot.cloud/hotel/screen"


def cmd_menu(_args: argparse.Namespace) -> int:
    import webbrowser

    while True:
        local_port, local_url = _local_ota_url()
        print("\n嘉兴南湖雷迪森酒店 · 本机语音与 OTA 大屏控制")
        print(f"  1  一键启动（语音 + OTA 大屏 + 云端隧道，并打开本机 OTA 屏）")
        print(f"  2  独立模式启动（不连云端，仅本机语音 + 本机 OTA 屏）")
        print(f"  3  一键关闭（停止语音、OTA 服务与托管隧道）")
        print(f"  4  查看运行状态")
        print(f"  5  打开本机 OTA 大屏（{local_url}）")
        print(f"  6  打开云端大堂公屏（{CLOUD_SCREEN_URL}）")
        print(f"  7  手动触发 OTA 弹码演示（30 秒）")
        print(f"  8  手动收起 OTA 弹码回待机")
        print(f"  9  查看近期脱敏日志")
        print(f"  0  退出菜单（保留后台运行）")
        try:
            choice = input("请选择 > ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if choice == "0":
            return 0
        if choice in ("1", "2"):
            standalone = choice == "2"
            if is_locked(LOCK_FILE):
                cmd_status(argparse.Namespace())
                webbrowser.open(local_url)
            else:
                rc = cmd_start(argparse.Namespace(standalone=standalone, cloud_ssh="", foreground=False))
                if rc == 0:
                    webbrowser.open(local_url)
        elif choice == "3":
            cmd_stop(argparse.Namespace())
        elif choice == "4":
            cmd_status(argparse.Namespace())
        elif choice == "5":
            webbrowser.open(local_url)
            print(f"已打开：{local_url}")
        elif choice == "6":
            webbrowser.open(CLOUD_SCREEN_URL)
            print(f"已打开：{CLOUD_SCREEN_URL}")
        elif choice == "7":
            cmd_ota_trigger(argparse.Namespace(lang="zh", duration=30))
        elif choice == "8":
            cmd_ota_dismiss(argparse.Namespace())
        elif choice == "9":
            cmd_logs(argparse.Namespace(lines=30))
        else:
            print(f"无效选项：{choice}（请输入 0–9）")


def cmd_logs(args: argparse.Namespace) -> int:
    if not LOG_FILE.is_file():
        print("暂无本机模块 D 日志。")
        return 0
    from collections import deque
    with LOG_FILE.open(encoding="utf-8", errors="replace") as stream:
        print("".join(deque(stream, max(1, args.lines))).rstrip())
    return 0


def build_parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        description="本机 Windows 模块 D（纯云端 CAG + 可选双向云端 Hub SSH 隧道）管理。",
        allow_abbrev=False,
    )
    sub = cli.add_subparsers(dest="action", required=True)

    p_init = sub.add_parser("init-env", help="生成或补齐本机私有 .env 模板并锁定 ACL", allow_abbrev=False)
    p_init.add_argument("--merge-defaults", action="store_true", help="仅补齐缺失键，不覆盖已有值")
    p_init.add_argument("--cloud-ssh", default="", help="写入 HOTEL_CLOUD_SSH_HOST（仅保存本地私有 .env）")

    sub.add_parser("check", help="无密钥泄露自检本机环境与 .env 字段状态", allow_abbrev=False)

    p_sync = sub.add_parser("sync-cloud", help="免密静默同步云端连接信息与 HUB_INGEST_TOKEN 到本机 .env", allow_abbrev=False)
    p_sync.add_argument("--cloud-ssh", default="", help="云端 SSH 目标（仅写入本地私有 .env）")

    p_start = sub.add_parser("start", help="启动本机模块 D（默认按配置拉起双向 SSH 隧道）", allow_abbrev=False)
    p_start.add_argument("--standalone", action="store_true", help="独立模式：不连云端隧道，清空 Hub 上报 URL")
    p_start.add_argument("--cloud-ssh", default="", help="覆盖 .env 中的 HOTEL_CLOUD_SSH_HOST")
    p_start.add_argument("--foreground", action="store_true", help="前台运行监督进程")

    p_sup = sub.add_parser("_supervise", help=argparse.SUPPRESS, allow_abbrev=False)
    p_sup.add_argument("--standalone", action="store_true")
    p_sup.add_argument("--cloud-ssh", default="")

    sub.add_parser("status", help="查看本机模块 D 与云端隧道状态", allow_abbrev=False)
    sub.add_parser("stop", help="停止本机模块 D 与托管隧道", allow_abbrev=False)

    p_logs = sub.add_parser("logs", help="查看近期脱敏日志", allow_abbrev=False)
    p_logs.add_argument("--lines", type=int, default=40)

    p_ota_trig = sub.add_parser("ota-trigger", help="手动触发本机 OTA 弹码演示", allow_abbrev=False)
    p_ota_trig.add_argument("--lang", choices=("zh", "en", "ja", "ko"), default="zh")
    p_ota_trig.add_argument("--duration", type=int, default=30)

    sub.add_parser("ota-dismiss", help="手动收起本机 OTA 弹码回待机", allow_abbrev=False)
    sub.add_parser("menu", help="交互式本机语音与 OTA 大屏控制菜单", allow_abbrev=False)
    return cli


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.action == "init-env":
        return cmd_init_env(args)
    if args.action == "check":
        return cmd_check(args)
    if args.action == "sync-cloud":
        return cmd_sync_cloud(args)
    if args.action == "start":
        return cmd_start(args)
    if args.action == "_supervise":
        with acquire_lock(LOCK_FILE):
            return _run_supervisor(args)
    if args.action == "status":
        return cmd_status(args)
    if args.action == "stop":
        return cmd_stop(args)
    if args.action == "logs":
        return cmd_logs(args)
    if args.action == "ota-trigger":
        return cmd_ota_trigger(args)
    if args.action == "ota-dismiss":
        return cmd_ota_dismiss(args)
    if args.action == "menu":
        return cmd_menu(args)
    return 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
