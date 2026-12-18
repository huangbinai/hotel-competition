"""Run the repository's offline checks with one Python interpreter and isolated output."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
FRONTEND = ROOT / "modules" / "module_c_dashboard" / "frontend"
BACKGROUND_ERROR = re.compile(
    r"exception was never retrieved|task was destroyed but it is pending|"
    r"coroutine .* was never awaited|Traceback \(most recent call last\)|"
    r"Exception in thread|ERROR:\s+Exception in ASGI application",
    re.IGNORECASE,
)


def main() -> int:
    out = Path(tempfile.mkdtemp(prefix="nanhu-offline-"))
    print(f"本次检查的日志和前端构建目录为 {out}", flush=True)
    env = os.environ.copy()
    for name in ("PYTEST_ADDOPTS", "PYTHONOPTIMIZE", "DEPLOY_MODE", "HUB_HOST", "HUB_PORT",
                 "HUB_DB_PATH", "PUBLIC_BASE_URL", "PUBLIC_WS_URL", "MOCK_ROBOT_ENABLED",
                 "DEFAULT_FLOOR_WHITELIST", "HUB_INGEST_TOKEN"):
        env.pop(name, None)
    env.update(
        PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1",
        NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost",
        PMS_BASE_URL="http://127.0.0.1:1", DIALOGUE_BASE_URL="http://127.0.0.1:1",
        DIALOGUE_METRICS_PUSH_URL="", OTA_SCREEN_WEBHOOK_URL="", HUB_NAV_REQUEST_URL="",
        NPM_CONFIG_OFFLINE="true",
    )
    for path in sorted((ROOT / "contracts").glob("*.json")):
        json.loads(path.read_text(encoding="utf-8"))
        print(f"[PASS] {path.name}")
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    checks = [
        ("pytest", ROOT, [sys.executable, "-m", "pytest", "-v", "tests/"]),
        ("rehearsal", ROOT, [sys.executable, "deploy/scripts/rehearsal_smoke.py"]),
        ("frontend", FRONTEND, [npm or "npm", "run", "build", "--", "--outDir", str(out / "dist")]),
        ("diff", ROOT, ["git", "diff", "--check"]),
    ]
    failed = []
    for name, cwd, cmd in checks:
        print(f"\n[{name}] {subprocess.list2cmdline(cmd)}", flush=True)
        log = out / f"{name}.log"
        try:
            with log.open("wb") as stream:
                result = subprocess.run(cmd, cwd=cwd, env=env, stdout=stream, stderr=subprocess.STDOUT)
        except OSError as exc:
            failed.append(name)
            print(f"[FAIL] {name} 无法启动，{exc}")
            continue
        text = log.read_text(encoding="utf-8", errors="replace")
        issues = BACKGROUND_ERROR.findall(text)
        if result.returncode or issues:
            failed.append(name)
            print(f"[FAIL] {name} 退出码 {result.returncode}，后台异常标记 {len(issues)}，详见 {log}")
        else:
            print(f"[PASS] {name}")
        print("\n".join(text.splitlines()[-(35 if name in failed else 15):]), flush=True)
    if failed:
        print("未通过的检查包括 " + "、".join(failed))
        return 1
    print(f"全部离线检查通过。日志与构建产物保留在 {out}。现场签收仍需单独进行。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
