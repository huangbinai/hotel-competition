"""One-click ARM64 HDU deployer for Hotel Bot V2 (user-level systemd, auto-start on boot).

Deploys strictly inside ~/hotel-bot-v2/ and ~/.config/systemd/user/.
Never touches OS configuration, system Python, MDU, or company a3u-linksoul/a3u-rag.
"""

from __future__ import annotations

import argparse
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
_HOST_RE = re.compile(r"^(?:[a-zA-Z0-9_][\w.-]*@)?[a-zA-Z0-9_][\w.-]*$")


def render_bridge_unit(*, remote_home: str = "%h", port: int = 18739) -> str:
    base = f"{remote_home}/{REMOTE_DIR}"
    return "\n".join(
        [
            "[Unit]",
            "Description=Hotel Bot V2 ultra-thin HDU ROS2/AimDK bridge",
            "After=network-online.target",
            "",
            "[Service]",
            "Type=simple",
            f"WorkingDirectory={base}",
            (
                "ExecStart=/bin/bash -lc '"
                "set -e; "
                "for f in /opt/ros/jazzy/setup.bash /opt/ros/humble/setup.bash /agibot/software/v0/entry/bin/setup.bash; "
                "do [ -f \"$f\" ] && source \"$f\" >/dev/null 2>&1 || true; done; "
                f"exec python3 {base}/hdu-live-bridge.pyz --allow-motion --port {port} "
                f"--token-file {base}/.bridge-token'"
            ),
            "Restart=always",
            "RestartSec=2",
            "Environment=PYTHONUNBUFFERED=1",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ]
    )


def render_app_unit(*, remote_home: str = "%h", port: int = 8080) -> str:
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


def build_remote_env_text(local_env_text: str, *, bridge_port: int = 18739) -> str:
    """Rewrite local PC .env for standalone HDU operation (never prints values)."""
    overrides = {
        "HOTEL_MOCK": "false",
        "ROBOT_BRIDGE_URL": f"http://127.0.0.1:{bridge_port}",
        "ROBOT_SSH_HOST": "",
    }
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
        else:
            lines.append(raw)
            seen.add(k)
    for k, v in overrides.items():
        if k not in seen:
            lines.append(f"{k}={v}")
    return "\n".join(lines) + "\n"


def build_bundle_bytes(root: Path = ROOT) -> bytes:
    """Create a deterministic tar.gz bundle containing V2 code, configs, frontend dist, and bridge."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for rel in ("pyproject.toml", "src/hotel_bot", "config", "frontend/dist", "hdu_bridge"):
            target = root / rel
            if not target.exists():
                continue
            tar.add(
                target,
                arcname=rel,
                filter=lambda info: None
                if any(part in ("__pycache__", ".pytest_cache") for part in Path(info.name).parts)
                or info.name.endswith((".pyc", ".pyo", ".pyz"))
                else info,
            )
        # Include pure-Python linksoul_agentsdk from local .venv if present.
        ls_pkg = root / ".venv" / "Lib" / "site-packages" / "linksoul_agentsdk"
        if not ls_pkg.is_dir():
            ls_pkg = next((root / ".venv" / "lib").glob("python*/site-packages/linksoul_agentsdk"), Path("__missing__"))
        if ls_pkg.is_dir():
            tar.add(
                ls_pkg,
                arcname="vendor/linksoul_agentsdk",
                filter=lambda info: None if info.name.endswith(".pyc") else info,
            )
    return buf.getvalue()


def _validate_host(host: str) -> str:
    cleaned = host.strip()
    if not _HOST_RE.match(cleaned):
        raise ValueError(f"Invalid SSH host alias: {host!r}")
    return cleaned


def _ssh(host: str, script: str, *, stdin_bytes: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    cmd = ["ssh", "-o", "ConnectTimeout=8", host, script]
    res = subprocess.run(cmd, input=stdin_bytes, capture_output=True, check=False)
    if check and res.returncode != 0:
        err = res.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"SSH command failed (rc={res.returncode}): {err}")
    return res


def deploy(host: str, *, port: int = 8080, bridge_port: int = 18739, dry_run: bool = False) -> dict[str, Any]:
    target = _validate_host(host)
    bridge_unit = render_bridge_unit(port=bridge_port)
    app_unit = render_app_unit(port=port)
    plan = {
        "host": target,
        "remote_dir": f"~/{REMOTE_DIR}",
        "bridge_unit": BRIDGE_UNIT,
        "app_unit": APP_UNIT,
        "bridge_port": bridge_port,
        "app_port": port,
        "auto_start_on_boot": True,
        "dry_run": dry_run,
    }
    if dry_run:
        return {**plan, "units": {BRIDGE_UNIT: bridge_unit, APP_UNIT: app_unit}}

    # Build hdu-live-bridge.pyz cleanly via local package_bridge.
    sys.path.insert(0, str(HERE))
    try:
        import package_bridge  # type: ignore[import-not-found]
    finally:
        sys.path.pop(0)

    with tempfile.TemporaryDirectory(prefix="hotel-hdu-deploy-") as td:
        pyz_path = package_bridge.build(Path(td) / "bridge")
        pyz_bytes = pyz_path.read_bytes()

    bundle = build_bundle_bytes(ROOT)
    print(f"[1/4] Uploading V2 bundle ({len(bundle) // 1024} KiB) to {target}:~/{REMOTE_DIR} ...")
    _ssh(target, f"mkdir -p ~/{REMOTE_DIR}/runtime ~/.config/systemd/user && tar -xzf - -C ~/{REMOTE_DIR}", stdin_bytes=bundle)
    _ssh(target, f"cat > ~/{REMOTE_DIR}/hdu-live-bridge.pyz", stdin_bytes=pyz_bytes)

    env_path = ROOT / ".env"
    if env_path.is_file():
        print("[2/4] Syncing standalone .env and bindings (values never echoed) ...")
        remote_env = build_remote_env_text(env_path.read_text(encoding="utf-8"), bridge_port=bridge_port)
        _ssh(target, f"umask 077 && cat > ~/{REMOTE_DIR}/.env", stdin_bytes=remote_env.encode("utf-8"))
        # Extract bridge token into .bridge-token if configured.
        token_line = next((l for l in remote_env.splitlines() if l.startswith("ROBOT_BRIDGE_TOKEN=")), "")
        token_val = token_line.split("=", 1)[1].strip() if "=" in token_line else ""
        if token_val:
            _ssh(target, f"umask 077 && cat > ~/{REMOTE_DIR}/.bridge-token", stdin_bytes=token_val.encode("utf-8"))
    bindings = ROOT / "runtime" / "bindings-hotel.json"
    if bindings.is_file():
        _ssh(target, f"umask 077 && cat > ~/{REMOTE_DIR}/runtime/bindings-hotel.json", stdin_bytes=bindings.read_bytes())

    print("[3/4] Installing isolated .venv and systemd user services ...")
    _ssh(target, f"cat > ~/.config/systemd/user/{BRIDGE_UNIT}", stdin_bytes=bridge_unit.encode("utf-8"))
    _ssh(target, f"cat > ~/.config/systemd/user/{APP_UNIT}", stdin_bytes=app_unit.encode("utf-8"))
    setup_cmd = (
        f"set -e; cd ~/{REMOTE_DIR}; "
        "if [ ! -x .venv/bin/python ]; then python3 -m venv .venv; fi; "
        ".venv/bin/pip install --quiet --upgrade pip; "
        ".venv/bin/pip install --quiet -e .; "
        "if [ -d vendor/linksoul_agentsdk ]; then "
        "SP=$(.venv/bin/python -c 'import site; print(site.getsitepackages()[0])'); "
        "rm -rf \"$SP/linksoul_agentsdk\" && cp -r vendor/linksoul_agentsdk \"$SP/linksoul_agentsdk\"; "
        "fi"
    )
    _ssh(target, setup_cmd)

    print("[4/4] Enabling and starting auto-start systemd services ...")
    enable_cmd = (
        f"systemctl --user daemon-reload && "
        f"systemctl --user enable --now {BRIDGE_UNIT} {APP_UNIT} && "
        "(loginctl enable-linger \"$USER\" 2>/dev/null || true) && "
        f"systemctl --user status --no-pager {BRIDGE_UNIT} {APP_UNIT} || true"
    )
    res = _ssh(target, enable_cmd, check=False)
    print(res.stdout.decode("utf-8", errors="replace"))
    if res.stderr:
        print(res.stderr.decode("utf-8", errors="replace"), file=sys.stderr)
    return {**plan, "ok": res.returncode == 0}


def remote_action(host: str, action: str) -> int:
    target = _validate_host(host)
    if action == "status":
        cmd = f"systemctl --user status --no-pager {BRIDGE_UNIT} {APP_UNIT}"
    elif action == "restart":
        cmd = f"systemctl --user restart {BRIDGE_UNIT} {APP_UNIT}"
    elif action == "stop":
        cmd = f"systemctl --user stop {APP_UNIT} {BRIDGE_UNIT}"
    elif action == "logs":
        cmd = f"journalctl --user -u {BRIDGE_UNIT} -u {APP_UNIT} -n 80 --no-pager"
    else:
        raise ValueError(f"Unknown action: {action}")
    res = _ssh(target, cmd, check=False)
    sys.stdout.write(res.stdout.decode("utf-8", errors="replace"))
    sys.stderr.write(res.stderr.decode("utf-8", errors="replace"))
    return res.returncode


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="One-click ARM64 HDU deployer for Hotel Bot V2.")
    parser.add_argument("--host", default="a3u-hotel", help="SSH host alias (default: a3u-hotel).")
    sub = parser.add_subparsers(dest="action", required=True)
    p_dep = sub.add_parser("deploy", help="Bundle, deploy, enable on boot, and start services on HDU.")
    p_dep.add_argument("--port", type=int, default=8080)
    p_dep.add_argument("--bridge-port", type=int, default=18739)
    p_dep.add_argument("--dry-run", action="store_true")
    p_dep.add_argument("--json", action="store_true")
    for act in ("status", "restart", "stop", "logs"):
        sub.add_parser(act, help=f"Run remote systemctl/journalctl {act}.")
    args = parser.parse_args(argv)
    if args.action == "deploy":
        result = deploy(args.host, port=args.port, bridge_port=args.bridge_port, dry_run=args.dry_run)
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(f"Deploy plan complete for {result['host']} (dry_run={result['dry_run']}).")
        return 0 if result.get("ok", True) else 1
    return remote_action(args.host, args.action)


if __name__ == "__main__":
    raise SystemExit(main())
