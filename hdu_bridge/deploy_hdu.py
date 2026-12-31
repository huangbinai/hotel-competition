"""One-click ARM64 HDU deployer for Hotel Bot V2 (user-level systemd, auto-start on boot).

Deploys strictly inside ~/hotel-bot-v2/ and ~/.config/systemd/user/.
Never touches OS configuration, system Python, MDU, or company a3u-linksoul/a3u-rag.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
REMOTE_DIR = "hotel-bot-v2"
BRIDGE_UNIT = "hotel-hdu-bridge.service"
APP_UNIT = "hotel-bot.service"
BRIDGE_PORT_REQUIRED = 18739
DEFAULT_POINTCLOUD_TOPIC = "/perception/pcl_filtered_body"
DEFAULT_ROBOT_FRAME = "pelvis_link"
DEFAULT_ROS_DOMAIN_ID = 232
MIN_FREE_DISK_MIB = 300

_HOST_RE = re.compile(r"^(?:[a-zA-Z0-9_][\w.-]*@)?[a-zA-Z0-9_][\w.-]*$")
_TOPIC_RE = re.compile(r"^/[A-Za-z0-9_/-]+$")
_FRAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")

# Non-interactive SSH shells often lack user systemd bus variables.
SYSTEMD_USER_ENV_PREFIX = (
    'UID_NUM="$(id -u)"; '
    'export XDG_RUNTIME_DIR="/run/user/${UID_NUM}" '
    'DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${UID_NUM}/bus"; '
)

_AIMRT_SETUP_FILES = (
    "/opt/ros/jazzy/setup.bash",
    "/opt/ros/humble/setup.bash",
    "/agibot/software/v0/entry/env/env.sh",
    "/agibot/software/v0/entry/bin/setup.bash",
    "/agibot/software/v0/share/ros2_package/aimrt_protocol_ros2_package/share/ros2_plugin_proto/local_setup.bash",
)


def _validate_ports(port: int, bridge_port: int) -> None:
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError(f"Invalid app port: {port!r}")
    if type(bridge_port) is not int or bridge_port != BRIDGE_PORT_REQUIRED:
        raise ValueError(f"HDU bridge must bind to fixed loopback port {BRIDGE_PORT_REQUIRED}, got: {bridge_port!r}")


def _validate_sensor(pointcloud_topic: str, robot_frame: str) -> None:
    if not _TOPIC_RE.fullmatch(pointcloud_topic):
        raise ValueError(f"Invalid ROS pointcloud topic: {pointcloud_topic!r}")
    if not _FRAME_RE.fullmatch(robot_frame):
        raise ValueError(f"Invalid ROS robot frame: {robot_frame!r}")


def render_bridge_unit(
    *,
    remote_home: str = "%h",
    port: int = BRIDGE_PORT_REQUIRED,
    pointcloud_topic: str = DEFAULT_POINTCLOUD_TOPIC,
    robot_frame: str = DEFAULT_ROBOT_FRAME,
    ros_domain_id: int = DEFAULT_ROS_DOMAIN_ID,
) -> str:
    _validate_ports(8080, port)
    _validate_sensor(pointcloud_topic, robot_frame)
    if type(ros_domain_id) is not int or not 0 <= ros_domain_id <= 232:
        raise ValueError(f"Invalid ROS_DOMAIN_ID: {ros_domain_id!r}")
    base = f"{remote_home}/{REMOTE_DIR}"
    setup_list = " ".join(_AIMRT_SETUP_FILES)
    # Escape every shell `$` as `$$` so systemd passes literal `$f` / `$@` to bash.
    exec_cmd = (
        "ExecStart=/bin/bash -c '"
        f"for f in {setup_list}; do if [ -r \"$$f\" ]; then . \"$$f\" >/dev/null 2>&1 || true; fi; done; "
        f"export ROS_SUPER_CLIENT=1 ROS_DOMAIN_ID={ros_domain_id}; "
        "set --; "
        f"if [ -s \"{base}/.bridge-token\" ]; then set -- \"$$@\" --token-file \"{base}/.bridge-token\"; fi; "
        f"if [ -f \"{base}/rpc_routes.json\" ]; then set -- \"$$@\" --rpc-routes \"{base}/rpc_routes.json\"; fi; "
        f"if [ -f \"{base}/runtime/bindings-hotel.json\" ]; then set -- \"$$@\" --floor-bindings \"{base}/runtime/bindings-hotel.json\"; fi; "
        f"exec python3 -B {base}/hdu-live-bridge.pyz --allow-motion --port {port} "
        f"--head-screen-dir \"{base}/frontend/dist/program-media\" "
        f"--pointcloud-topic {pointcloud_topic} --robot-frame {robot_frame} \"$$@\"'"
    )
    return "\n".join(
        [
            "[Unit]",
            "Description=Hotel Bot V2 ultra-thin HDU ROS2/AimDK bridge",
            "After=network-online.target",
            "",
            "[Service]",
            "Type=simple",
            f"WorkingDirectory={base}",
            "Environment=PYTHONUNBUFFERED=1",
            "Environment=ROS_SUPER_CLIENT=1",
            f"Environment=ROS_DOMAIN_ID={ros_domain_id}",
            exec_cmd,
            "Restart=always",
            "RestartSec=2",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
    )


def render_app_unit(*, remote_home: str = "%h", port: int = 8080) -> str:
    _validate_ports(port, BRIDGE_PORT_REQUIRED)
    base = f"{remote_home}/{REMOTE_DIR}"
    return "\n".join(
        [
            "[Unit]",
            "Description=Hotel Bot V2 single-process assistant (Dashboard + Voice + Safety + PMS)",
            f"After=network-online.target {BRIDGE_UNIT}",
            f"Wants={BRIDGE_UNIT}",
            "",
            "[Service]",
            "Type=simple",
            f"WorkingDirectory={base}",
            f"Environment=PYTHONPATH={base}/src",
            "Environment=PYTHONUTF8=1",
            "Environment=PYTHONUNBUFFERED=1",
            f"ExecStart={base}/.venv/bin/python -B -m hotel_bot --host 0.0.0.0 --port {port}",
            "Restart=always",
            "RestartSec=3",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
    )


def _strip_env_quotes(value: str) -> str:
    cleaned = value.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ("'", '"'):
        return cleaned[1:-1]
    return cleaned


def extract_bridge_token(env_text: str) -> str:
    """Extract ROBOT_BRIDGE_TOKEN (or legacy HOTEL_HDU_BRIDGE_TOKEN) without echoing secrets."""
    parsed: dict[str, str] = {}
    for raw in env_text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in raw:
            continue
        key, _, val = raw.partition("=")
        k = key.strip()
        if k in ("ROBOT_BRIDGE_TOKEN", "HOTEL_HDU_BRIDGE_TOKEN"):
            parsed[k] = _strip_env_quotes(val)
    return parsed.get("ROBOT_BRIDGE_TOKEN") or parsed.get("HOTEL_HDU_BRIDGE_TOKEN") or ""


def extract_env_secrets(env_text: str) -> tuple[str, ...]:
    """Collect secret values from .env text for redaction (never logged)."""
    tags = ("token", "secret", "password", "api_key", "app_key")
    found: list[str] = []
    for raw in env_text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in raw:
            continue
        key, _, val = raw.partition("=")
        if any(tag in key.strip().lower() for tag in tags):
            cleaned = _strip_env_quotes(val)
            if cleaned:
                found.append(cleaned)
    return tuple(found)


def build_remote_env_text(
    local_env_text: str,
    *,
    bridge_port: int = BRIDGE_PORT_REQUIRED,
    has_bindings: bool = False,
) -> str:
    """Rewrite local PC .env for standalone HDU operation (never prints values)."""
    _validate_ports(8080, bridge_port)
    overrides = {
        "HOTEL_MOCK": "false",
        "ROBOT_BRIDGE_URL": f"http://127.0.0.1:{bridge_port}",
        "ROBOT_SSH_HOST": "",
        "HOTEL_HDU_SSH_HOST": "",
    }
    if has_bindings:
        overrides["ROBOT_BINDINGS_PATH"] = "runtime/bindings-hotel.json"
    seen: set[str] = set()
    lines: list[str] = []
    for raw in local_env_text.splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or "=" not in raw:
            lines.append(raw)
            continue
        key, _, val = raw.partition("=")
        k = key.strip()
        if k in overrides:
            lines.append(f"{k}={overrides[k]}")
            seen.add(k)
        elif k == "ROBOT_BINDINGS_PATH" and val.strip():
            lines.append("ROBOT_BINDINGS_PATH=runtime/bindings-hotel.json")
            seen.add(k)
        elif k == "HOTEL_A_BINDINGS_PATH":
            lines.append("HOTEL_A_BINDINGS_PATH=")
            seen.add(k)
        else:
            lines.append(raw)
            seen.add(k)
    for k, v in overrides.items():
        if k not in seen:
            lines.append(f"{k}={v}")
    return "\n".join(lines) + "\n"


def _find_site_packages(root: Path) -> Path | None:
    win_sp = root / ".venv" / "Lib" / "site-packages"
    if win_sp.is_dir():
        return win_sp
    posix_lib = root / ".venv" / "lib"
    if posix_lib.is_dir():
        return next(posix_lib.glob("python*/site-packages"), None)
    return None


def _bundle_filter(info: tarfile.TarInfo) -> tarfile.TarInfo | None:
    parts = Path(info.name).parts
    if any(part in ("__pycache__", ".pytest_cache") for part in parts):
        return None
    if info.name.endswith((".pyc", ".pyo", ".pyz")):
        return None
    return info


def build_bundle_bytes(root: Path = ROOT) -> bytes:
    """Create a deterministic tar.gz bundle containing V2 code, configs, frontend dist, bridge, and vendor SDK."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for rel in ("pyproject.toml", "src/hotel_bot", "config", "frontend/dist", "hdu_bridge"):
            target = root / rel
            if not target.exists():
                continue
            tar.add(target, arcname=rel, filter=_bundle_filter)

        # Include pure-Python linksoul_agentsdk AND its .dist-info metadata from local .venv if present.
        sp = _find_site_packages(root)
        if sp is not None:
            ls_pkg = sp / "linksoul_agentsdk"
            if ls_pkg.is_dir():
                tar.add(ls_pkg, arcname="vendor/linksoul_agentsdk", filter=_bundle_filter)
            for dist_info in sorted(sp.glob("linksoul_agentsdk-*.dist-info")):
                if dist_info.is_dir():
                    tar.add(dist_info, arcname=f"vendor/{dist_info.name}", filter=_bundle_filter)
    return buf.getvalue()


def build_systemd_command(action: str) -> str:
    """Build a non-interactive SSH command for user-level systemd with D-Bus/XDG env."""
    if action == "status":
        body = f"systemctl --user status --no-pager {BRIDGE_UNIT} {APP_UNIT}"
    elif action == "restart":
        body = f"systemctl --user restart {BRIDGE_UNIT} {APP_UNIT}"
    elif action == "stop":
        body = f"systemctl --user stop {APP_UNIT} {BRIDGE_UNIT}"
    elif action == "logs":
        body = f"journalctl --user -u {BRIDGE_UNIT} -u {APP_UNIT} -n 80 --no-pager"
    elif action == "enable_and_restart":
        body = (
            "set -eu; "
            '(loginctl enable-linger "$USER" 2>/dev/null || true); '
            f"systemctl --user daemon-reload; "
            f"systemctl --user enable {BRIDGE_UNIT} {APP_UNIT}; "
            f"systemctl --user restart {BRIDGE_UNIT} {APP_UNIT}"
        )
    else:
        raise ValueError(f"Unknown systemd action: {action!r}")
    return SYSTEMD_USER_ENV_PREFIX + body


def build_health_check_command(*, port: int = 8080, bridge_port: int = BRIDGE_PORT_REQUIRED, wait_sec: int = 15) -> str:
    """Build remote post-deploy health check command for both HDU bridge and V2 app."""
    _validate_ports(port, bridge_port)
    if type(wait_sec) is not int or not 1 <= wait_sec <= 120:
        raise ValueError(f"Invalid wait_sec: {wait_sec!r}")
    bridge_url = f"http://127.0.0.1:{bridge_port}/api/v1/health"
    app_url = f"http://127.0.0.1:{port}/api/health"
    return (
        "set -eu; "
        "bridge_ok=0; app_ok=0; "
        f'for _ in $(seq 1 {wait_sec}); do '
        f'if [ "$bridge_ok" -eq 0 ] && curl -fsS --max-time 2 "{bridge_url}" >/dev/null 2>&1; then bridge_ok=1; fi; '
        f'if [ "$app_ok" -eq 0 ] && curl -fsS --max-time 2 "{app_url}" >/dev/null 2>&1; then app_ok=1; fi; '
        'if [ "$bridge_ok" -eq 1 ] && [ "$app_ok" -eq 1 ]; then break; fi; '
        "sleep 1; "
        "done; "
        'printf "BRIDGE_HEALTH=%s\\nAPP_HEALTH=%s\\n" "$bridge_ok" "$app_ok"; '
        f'if [ "$bridge_ok" -eq 1 ]; then curl -fsS --max-time 2 "{bridge_url}"; printf "\\n"; fi; '
        f'if [ "$app_ok" -eq 1 ]; then curl -fsS --max-time 2 "{app_url}"; printf "\\n"; fi; '
        '[ "$bridge_ok" -eq 1 ] && [ "$app_ok" -eq 1 ]'
    )


def build_venv_setup_command() -> str:
    """Build isolated ARM64 .venv setup command (uses --no-cache-dir, TUNA default mirror, copies SDK + .dist-info)."""
    return (
        f"set -eu; cd ~/{REMOTE_DIR}; "
        'export PIP_INDEX_URL="${PIP_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}"; '
        'export PIP_DEFAULT_TIMEOUT="30"; '
        "if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi; "
        ".venv/bin/pip install --no-cache-dir --disable-pip-version-check --timeout 30 --quiet -e .; "
        "if [ -d vendor/linksoul_agentsdk ]; then "
        "SP=\"$(.venv/bin/python -c 'import site; print(site.getsitepackages()[0])')\"; "
        'rm -rf "$SP/linksoul_agentsdk" "$SP"/linksoul_agentsdk-*.dist-info; '
        'cp -r vendor/linksoul_agentsdk "$SP/linksoul_agentsdk"; '
        "for di in vendor/linksoul_agentsdk-*.dist-info; do "
        'if [ -d "$di" ]; then cp -r "$di" "$SP/$(basename "$di")"; fi; '
        "done; "
        "fi"
    )


def _atomic_private_write_cmd(remote_rel_path: str) -> str:
    """Write stdin atomically to a chmod 600 file inside ~/hotel-bot-v2/ without echoing secrets."""
    return (
        "set -eu; umask 077; "
        f'dst="$HOME/{REMOTE_DIR}/{remote_rel_path}"; '
        'mkdir -p "$(dirname "$dst")"; '
        'tmp="$(mktemp "$(dirname "$dst")/.tmp.XXXXXX")"; '
        'trap \'rm -f "$tmp"\' EXIT; '
        'cat > "$tmp"; '
        'chmod 600 "$tmp"; '
        'mv -f "$tmp" "$dst"; '
        "trap - EXIT"
    )


def _validate_host(host: str) -> str:
    cleaned = host.strip()
    if not _HOST_RE.match(cleaned):
        raise ValueError(f"Invalid SSH host alias: {host!r}")
    return cleaned


def _redact(text: str, secrets: tuple[str, ...] = ()) -> str:
    out = text
    for secret in sorted({s for s in secrets if s and len(s) >= 4}, key=len, reverse=True):
        out = out.replace(secret, "***")
    return out


def _ssh(
    host: str,
    script: str,
    *,
    stdin_bytes: bytes | None = None,
    check: bool = True,
    secrets: tuple[str, ...] = (),
    timeout: int = 300,
) -> subprocess.CompletedProcess[bytes]:
    cmd = ["ssh", "-T", "-o", "ConnectTimeout=8", host, script]
    res = subprocess.run(cmd, input=stdin_bytes, capture_output=True, check=False, timeout=timeout)
    if check and res.returncode != 0:
        err = _redact(res.stderr.decode("utf-8", errors="replace").strip(), secrets)
        raise RuntimeError(f"SSH command failed (rc={res.returncode}): {err}")
    return res


def deploy(
    host: str,
    *,
    port: int = 8080,
    bridge_port: int = BRIDGE_PORT_REQUIRED,
    rpc_routes: Path | None = None,
    keep_remote_config: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    target = _validate_host(host)
    _validate_ports(port, bridge_port)
    rpc_routes_bytes: bytes | None = None
    if rpc_routes is not None:
        raw_routes = Path(rpc_routes).read_bytes()
        parsed_routes = json.loads(raw_routes.decode("utf-8"))
        if not isinstance(parsed_routes, dict):
            raise ValueError("rpc_routes file must contain a JSON object")
        rpc_routes_bytes = raw_routes.replace(b"\r\n", b"\n")

    bridge_unit = render_bridge_unit(port=bridge_port)
    app_unit = render_app_unit(port=port)
    systemd_cmd = build_systemd_command("enable_and_restart")
    health_cmd = build_health_check_command(port=port, bridge_port=bridge_port)
    venv_cmd = build_venv_setup_command()
    plan = {
        "host": target,
        "remote_dir": f"~/{REMOTE_DIR}",
        "bridge_unit": BRIDGE_UNIT,
        "app_unit": APP_UNIT,
        "bridge_port": bridge_port,
        "app_port": port,
        "keep_remote_config": keep_remote_config,
        "auto_start_on_boot": True,
        "dry_run": dry_run,
        "health_endpoints": {
            "bridge": f"http://127.0.0.1:{bridge_port}/api/v1/health",
            "app": f"http://127.0.0.1:{port}/api/health",
        },
    }
    if dry_run:
        return {
            **plan,
            "units": {BRIDGE_UNIT: bridge_unit, APP_UNIT: app_unit},
            "commands": {
                "venv_setup": venv_cmd,
                "systemd_enable_and_restart": systemd_cmd,
                "health_check": health_cmd,
            },
        }

    dist_index = ROOT / "frontend" / "dist" / "index.html"
    if not dist_index.is_file():
        raise FileNotFoundError(
            f"Missing built frontend at {dist_index}; run `npm run build` in frontend/ before deploying."
        )

    # Build hdu-live-bridge.pyz cleanly via local package_bridge.
    sys.path.insert(0, str(HERE))
    try:
        import package_bridge  # type: ignore[import-not-found]
    finally:
        sys.path.pop(0)

    with tempfile.TemporaryDirectory(prefix="hotel-hdu-deploy-") as td:
        pyz_path = package_bridge.build(Path(td) / "bridge")
        pyz_bytes = pyz_path.read_bytes()
    pyz_sha256 = hashlib.sha256(pyz_bytes).hexdigest()

    bundle = build_bundle_bytes(ROOT)
    print(f"[1/5] Checking HDU disk space and uploading V2 bundle ({len(bundle) // 1024} KiB) to {target}:~/{REMOTE_DIR} ...")
    disk_cmd = (
        f'free_mb=$(df -Pm "$HOME" | awk \'NR==2 {{print $4}}\'); '
        f'if [ "${{free_mb:-0}}" -lt {MIN_FREE_DISK_MIB} ]; then '
        f'echo "Insufficient disk space on HDU: ${{free_mb:-0}} MiB free (need >= {MIN_FREE_DISK_MIB} MiB)" >&2; exit 1; '
        "fi"
    )
    _ssh(target, disk_cmd)
    _ssh(
        target,
        f"set -eu; mkdir -p ~/{REMOTE_DIR}/runtime ~/.config/systemd/user; "
        f"rm -rf ~/{REMOTE_DIR}/src/hotel_bot ~/{REMOTE_DIR}/hdu_bridge "
        f"~/{REMOTE_DIR}/vendor ~/{REMOTE_DIR}/frontend/dist; "
        f"tar -xzf - -C ~/{REMOTE_DIR}",
        stdin_bytes=bundle,
    )
    pyz_install_cmd = (
        f"set -eu; cd ~/{REMOTE_DIR}; "
        "trap 'rm -f .hdu-live-bridge.pyz.tmp' EXIT; "
        "cat > .hdu-live-bridge.pyz.tmp; "
        f"printf '%s  .hdu-live-bridge.pyz.tmp\\n' '{pyz_sha256}' | sha256sum -c -; "
        "chmod 644 .hdu-live-bridge.pyz.tmp; "
        "mv -f .hdu-live-bridge.pyz.tmp hdu-live-bridge.pyz; "
        "trap - EXIT; "
        f"printf '%s  hdu-live-bridge.pyz\\n' '{pyz_sha256}' > SHA256SUMS"
    )
    _ssh(target, pyz_install_cmd, stdin_bytes=pyz_bytes)

    secrets_seen: list[str] = []
    if keep_remote_config:
        print("[2/5] Keeping existing remote .env, .bridge-token, and runtime/bindings-hotel.json ...")
    else:
        env_path = ROOT / ".env"
        bindings = ROOT / "runtime" / "bindings-hotel.json"
        if env_path.is_file():
            print("[2/5] Syncing standalone .env, bridge token, and bindings (chmod 600 via stdin, values never echoed) ...")
            remote_env = build_remote_env_text(
                env_path.read_text(encoding="utf-8"),
                bridge_port=bridge_port,
                has_bindings=bindings.is_file(),
            )
            secrets_seen.extend(extract_env_secrets(remote_env))
            token_val = extract_bridge_token(remote_env)
            if token_val and token_val not in secrets_seen:
                secrets_seen.append(token_val)
            _ssh(
                target,
                _atomic_private_write_cmd(".env"),
                stdin_bytes=remote_env.encode("utf-8"),
                secrets=tuple(secrets_seen),
            )
            if token_val:
                _ssh(
                    target,
                    _atomic_private_write_cmd(".bridge-token"),
                    stdin_bytes=(token_val + "\n").encode("utf-8"),
                    secrets=tuple(secrets_seen),
                )
            else:
                _ssh(target, f"rm -f ~/{REMOTE_DIR}/.bridge-token")
        if bindings.is_file():
            _ssh(
                target,
                _atomic_private_write_cmd("runtime/bindings-hotel.json"),
                stdin_bytes=bindings.read_bytes(),
            )
    if rpc_routes_bytes is not None:
        _ssh(
            target,
            _atomic_private_write_cmd("rpc_routes.json"),
            stdin_bytes=rpc_routes_bytes,
        )

    print("[3/5] Installing isolated ARM64 .venv, vendor SDK (.dist-info), and user systemd units ...")
    _ssh(target, f"set -eu; cat > ~/.config/systemd/user/{BRIDGE_UNIT}; chmod 644 ~/.config/systemd/user/{BRIDGE_UNIT}",
         stdin_bytes=bridge_unit.encode("utf-8"))
    _ssh(target, f"set -eu; cat > ~/.config/systemd/user/{APP_UNIT}; chmod 644 ~/.config/systemd/user/{APP_UNIT}",
         stdin_bytes=app_unit.encode("utf-8"))
    _ssh(target, venv_cmd)

    print("[4/5] Enabling linger and restarting auto-start user systemd services ...")
    _ssh(target, systemd_cmd)

    print("[5/5] Verifying live HDU bridge and V2 dashboard health endpoints ...")
    health_res = _ssh(target, health_cmd, check=False, secrets=tuple(secrets_seen))
    health_stdout = _redact(health_res.stdout.decode("utf-8", errors="replace"), tuple(secrets_seen))
    health_stderr = _redact(health_res.stderr.decode("utf-8", errors="replace"), tuple(secrets_seen))
    if health_stdout:
        print(health_stdout)
    if health_stderr:
        print(health_stderr, file=sys.stderr)

    status_res = _ssh(target, build_systemd_command("status"), check=False, secrets=tuple(secrets_seen))
    status_out = _redact(status_res.stdout.decode("utf-8", errors="replace"), tuple(secrets_seen))
    if status_out:
        print(status_out)
    if health_res.returncode != 0:
        logs_res = _ssh(target, build_systemd_command("logs"), check=False, secrets=tuple(secrets_seen))
        logs_out = _redact(logs_res.stdout.decode("utf-8", errors="replace"), tuple(secrets_seen))
        if logs_out:
            print(logs_out, file=sys.stderr)

    bridge_healthy = "BRIDGE_HEALTH=1" in health_stdout
    app_healthy = "APP_HEALTH=1" in health_stdout
    return {
        **plan,
        "bridge_sha256": pyz_sha256,
        "bridge_healthy": bridge_healthy,
        "app_healthy": app_healthy,
        "ok": health_res.returncode == 0 and bridge_healthy and app_healthy,
    }


def remote_action(host: str, action: str) -> int:
    target = _validate_host(host)
    if action not in ("status", "restart", "stop", "logs"):
        raise ValueError(f"Unknown action: {action}")
    cmd = build_systemd_command(action)
    env_path = ROOT / ".env"
    secrets = extract_env_secrets(env_path.read_text(encoding="utf-8", errors="replace")) if env_path.is_file() else ()
    res = _ssh(target, cmd, check=False, secrets=secrets)
    sys.stdout.write(_redact(res.stdout.decode("utf-8", errors="replace"), secrets))
    sys.stderr.write(_redact(res.stderr.decode("utf-8", errors="replace"), secrets))
    return res.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One-click ARM64 HDU deployer for Hotel Bot V2.")
    parser.add_argument("--host", default="a3u-hotel", help="SSH host alias (default: a3u-hotel).")
    sub = parser.add_subparsers(dest="action", required=True)
    p_dep = sub.add_parser("deploy", help="Bundle, deploy, enable on boot, and start services on HDU.")
    p_dep.add_argument("--port", type=int, default=8080)
    p_dep.add_argument("--bridge-port", type=int, default=BRIDGE_PORT_REQUIRED)
    p_dep.add_argument("--rpc-routes", type=Path, default=None, help="Optional local rpc_routes.json to upload to HDU.")
    p_dep.add_argument("--keep-remote-config", action="store_true", help="Keep remote .env, .bridge-token, and bindings-hotel.json untouched.")
    p_dep.add_argument("--dry-run", action="store_true")
    p_dep.add_argument("--json", action="store_true")
    for act in ("status", "restart", "stop", "logs"):
        sub.add_parser(act, help=f"Run remote systemctl/journalctl {act}.")
    args = parser.parse_args(argv)
    if args.action == "deploy":
        result = deploy(
            args.host,
            port=args.port,
            bridge_port=args.bridge_port,
            rpc_routes=args.rpc_routes,
            keep_remote_config=args.keep_remote_config,
            dry_run=args.dry_run,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"Deploy plan complete for {result['host']} (dry_run={result['dry_run']}).")
        return 0 if result.get("ok", True) else 1
    return remote_action(args.host, args.action)


if __name__ == "__main__":
    raise SystemExit(main())
