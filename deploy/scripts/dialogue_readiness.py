"""Read-only check for the local Windows pure-cloud CAG Module D runtime. Standard library only."""

import argparse
from importlib import metadata
import json
import os
from pathlib import Path
import re
import stat
import sys


ROOT = Path(__file__).resolve().parents[2]
APP = ROOT / "modules/module_d_dialogue/03_hotel_agent_sdk"
MINIMUM = {"websocket-client": (1, 7, 0), "PyJWT": (2, 8, 0)}


def present(path):
    try:
        info = path.lstat()
        return stat.S_ISREG(info.st_mode) and info.st_size > 0 and os.access(path, os.R_OK)
    except OSError:
        return False


def version_ok(package, version):
    if package == "linksoul-agentsdk":
        return bool(re.fullmatch(r"1\.5\.0(?:a[1-9]\d*|(?:b|rc)\d+|\.post\d+)?", version))
    if package == "openai":
        return version == "2.48.0"
    minimum = MINIMUM[package]
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)(?:\.post\d+)?", version)
    return bool(match and tuple(map(int, match.groups())) >= minimum)


def local_windows_checks(app):
    venv = app / ".venv"
    venv_python = venv / "Scripts" / "python.exe"
    checks = {
        "windows": os.name == "nt",
        "python_311_or_312": sys.version_info[:2] in ((3, 11), (3, 12)),
        "dedicated_venv": (not venv.is_symlink() and Path(sys.prefix).resolve() == venv.resolve()
                           and sys.prefix != sys.base_prefix and present(venv / "pyvenv.cfg")
                           and present(venv_python)),
        "writable_logs": (app / "logs").is_dir() and not (app / "logs").is_symlink()
                         and os.access(app / "logs", os.W_OK),
        "private_env_present": present(app / ".env"),
        "asr_corrections": present(app / "config/asr_confusion_map.json"),
        "inline_knowledge": present(app / "config/hotel_knowledge_full.md"),
    }
    for name in ("linksoul-agentsdk", "openai", *MINIMUM):
        checks[name] = False
        if checks["dedicated_venv"]:
            try:
                dist = metadata.distribution(name)
                checks[name] = (Path(dist.locate_file("")).resolve().is_relative_to(venv.resolve())
                                and version_ok(name, dist.version or ""))
            except metadata.PackageNotFoundError:
                pass
    return checks


def main():
    cli = argparse.ArgumentParser(description="Check the local Windows CAG Module D runtime without reading .env.")
    cli.add_argument("--local-win", action="store_true", help="Kept for compatibility; local Windows CAG check is default.")
    cli.parse_args()
    try:
        checks = local_windows_checks(APP)
    except (OSError, ValueError, TypeError, RuntimeError):
        print("Runtime files or package metadata unreadable.", file=sys.stderr)
        return 2
    print(json.dumps({"checks": checks, "missing": [k for k, ok in checks.items() if not ok],
                      "secrets_read": False, "sdk_started": False, "production_ready": False}))
    return int(not all(checks.values()))


if __name__ == "__main__":
    raise SystemExit(main())
