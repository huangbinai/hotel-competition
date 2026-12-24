"""M12.6 unified field operations console for Module D, Module A-Live, and Cloud Hub."""

from __future__ import annotations

import argparse
from collections import deque
import http.client
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
from urllib.parse import urlsplit
import webbrowser

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deploy.scripts import live_robot, local_dialogue  # noqa: E402


HERE = Path(__file__).resolve().parent
HOME = ROOT / "runtime/hotelctl"
DEFAULT_CLOUD_HUB_URL = "https://mozai.sparkrobot.cloud/hotel"
DEFAULT_DASHBOARD_URL = "https://mozai.sparkrobot.cloud/hotel/"
DEFAULT_SCREEN_URL = "https://mozai.sparkrobot.cloud/hotel/screen"
SECRET_ENV_NAMES = (
    "HOTEL_HDU_BRIDGE_TOKEN",
    "ROBOT_DEVICE_TOKEN",
    "HUB_INGEST_TOKEN",
    "AGIBOT_APP_SECRET",
    "AGIBOT_APP_KEY",
    "VOLC_ASR_API_KEY",
    "SCOPE_ROUTER_LLM_API_KEY",
    "GENERAL_CHAT_LLM_API_KEY",
    "BUSINESS_LLM_API_KEY",
)
_TOKEN_PARAM_RE = re.compile(r"(?i)(token|secret|api[_-]?key|password|authorization)=([^\s&;\"']+)")

CHECK_LABELS = {
    "poi_catalog_sync": "POI 目录同步 (11 点位)",
    "da2df29_integrity": "原包 da2df29 完整性",
    "module_d_isolation": "模块 D 隔离与回调配置",
    "module_a_bindings": "A 模块点位绑定校验",
    "module_a_bridge": "A 模块 HDU 桥接连通",
    "hub_health": "云端共享站 Hub 健康",
}
CHECK_FIX_HINTS = {
    "poi_catalog_sync": "检查 contracts/poi_catalog.json 与 module_a_nav 内镜像是否字节一致。",
    "da2df29_integrity": "严禁改动 da2df29 原包，请通过 git checkout 恢复对应文件。",
    "module_d_isolation": "运行 .\\hotelctl.cmd local-d check 核对 HOTEL_SKILL_ISOLATION=true 与回环 hook URL。",
    "module_a_bindings": "运行 .\\hotelctl.cmd bindings validate <bindings.json> 检查 11 点位标定。",
    "module_a_bridge": "确认 HDU 桥接与 18739 SSH 隧道在线：.\\hotelctl.cmd live-a health。",
    "hub_health": "检查酒店 Wi-Fi / 5G 热点连通性，或切换网络后重试。",
}


class SafeParser(argparse.ArgumentParser):
    def error(self, message: str):
        # Never echo arbitrary CLI tokens back to stdout/stderr.
        super().error("参数缺失或无效，请使用 --help 查看用法。")


def _collect_secrets() -> list[str]:
    values: list[str] = []
    for source in (os.environ, local_dialogue.read_env_file(local_dialogue.ENV_PATH), live_robot.read_env()):
        for name in SECRET_ENV_NAMES:
            raw = source.get(name, "") if isinstance(source, dict) else ""
            if isinstance(raw, str) and raw.strip():
                values.append(raw.strip())
    return sorted(set(values), key=len, reverse=True)


def redact(value: Any, secrets: list[str] | None = None) -> Any:
    if secrets is None:
        secrets = _collect_secrets()
    if isinstance(value, dict):
        return {
            k: "***" if any(tag in k.lower() for tag in ("token", "secret", "password", "api_key")) else redact(v, secrets)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v, secrets) for v in value]
    if isinstance(value, str):
        out = value
        for secret in secrets:
            out = out.replace(secret, "***")
        out = _TOKEN_PARAM_RE.sub(r"\1=***", out)
        return out
    return value


def _child_env() -> dict[str, str]:
    names = {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
        "HOME", "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "USERNAME", "USERDOMAIN", "USER",
        "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "LANG", "LC_ALL", "LC_CTYPE", "SSH_AUTH_SOCK", "SHELL", "VIRTUAL_ENV",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE",
    }
    env = {k: v for k, v in os.environ.items() if k.upper() in names}
    env["PYTHONUTF8"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.setdefault("NO_PROXY", "127.0.0.1,localhost")
    return env


def _run_script(script_name: str, args: list[str], *, capture: bool = False) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-B", str(HERE / script_name), *args]
    return subprocess.run(
        cmd,
        cwd=ROOT,
        env=_child_env(),
        capture_output=capture,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def _ota_url() -> str:
    values = local_dialogue.read_env_file(local_dialogue.ENV_PATH)
    port = local_dialogue.parse_port(values, "OTA_SCREEN_PORT", local_dialogue.DEFAULT_LOCAL_PORT)
    return f"http://127.0.0.1:{port}/ota-screen"


def _resolve_urls(target: str) -> list[tuple[str, str]]:
    ota_url = _ota_url()
    mapping = {
        "dashboard": [("云端看板", DEFAULT_DASHBOARD_URL)],
        "screen": [("云端大屏", DEFAULT_SCREEN_URL)],
        "ota": [("本机 OTA 屏", ota_url)],
        "all": [
            ("云端看板", DEFAULT_DASHBOARD_URL),
            ("云端大屏", DEFAULT_SCREEN_URL),
            ("本机 OTA 屏", ota_url),
        ],
    }
    return mapping[target]


def probe_cloud_hub(url: str, timeout: float = 3.0) -> dict[str, Any]:
    parts = urlsplit(url.strip())
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or parts.username is not None
        or parts.query
        or parts.fragment
    ):
        return {"ok": False, "url": url, "error": "INVALID_HUB_URL"}
    conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    path = parts.path.rstrip("/") + "/api/health"
    conn = conn_cls(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request("GET", path, headers={"Accept": "application/json"})
        resp = conn.getresponse()
        raw = resp.read(262144)
        if resp.status != 200:
            return {"ok": False, "url": url, "http_status": resp.status, "error": "HUB_HTTP_ERROR"}
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            return {"ok": False, "url": url, "error": "HUB_INVALID_BODY"}
        robot = data.get("robot") if isinstance(data.get("robot"), dict) else {}
        pms = data.get("pms") if isinstance(data.get("pms"), dict) else {}
        mutex = data.get("mutex") if isinstance(data.get("mutex"), dict) else {}
        return {
            "ok": data.get("status") == "ok" and data.get("db_ok", True) is True,
            "url": url,
            "status": data.get("status"),
            "db_ok": data.get("db_ok"),
            "robot": {
                "online": robot.get("online"),
                "active_mode": robot.get("active_mode"),
                "estop": robot.get("estop"),
            },
            "pms": {"online": pms.get("online")},
            "mutex": {"idle": mutex.get("idle")},
        }
    except (OSError, ValueError, http.client.HTTPException) as exc:
        return {"ok": False, "url": url, "error": f"HUB_UNREACHABLE:{type(exc).__name__}"}
    finally:
        conn.close()


def collect_status(*, hub_url: str = DEFAULT_CLOUD_HUB_URL, no_hub: bool = False) -> dict[str, Any]:
    d_locked = local_dialogue.is_locked(local_dialogue.LOCK_FILE)
    d_state = local_dialogue.read_state()
    local_port = int(d_state.get("local_port") or local_dialogue.DEFAULT_LOCAL_PORT)
    d_ok, d_health = local_dialogue.check_http_health(local_port, timeout=1.0) if d_locked else (False, {})
    forward_port = d_state.get("forward_port")
    forward_ok = False
    if d_locked and forward_port:
        forward_ok, _ = local_dialogue.check_http_health(int(forward_port), timeout=1.0)
    local_d_info: dict[str, Any] = {
        "locked": d_locked,
        "status": "running" if d_locked and d_ok else ("degraded" if d_locked else "stopped"),
        "mode": d_state.get("mode"),
        "local_port": local_port,
        "health_ok": d_ok,
        "proactive_muted": d_health.get("proactive_muted"),
        "forward_port": forward_port,
        "reverse_port": d_state.get("reverse_port"),
        "tunnel_state": d_state.get("tunnel_state"),
        "tunnel_reconnects": d_state.get("tunnel_reconnects", 0),
        "last_tunnel_error": d_state.get("last_tunnel_error"),
        "forward_hub_ok": forward_ok if forward_port else None,
        "d_pid": d_state.get("d_pid"),
        "tunnel_pid": d_state.get("tunnel_pid"),
    }

    a_locked = live_robot.is_locked()
    a_state = live_robot.read_state() or {"status": "stopped"}
    if a_state.get("status") == "running" and not a_locked:
        a_state = {**a_state, "status": "degraded"}
    live_a_info: dict[str, Any] = {
        "locked": a_locked,
        "status": a_state.get("status", "stopped"),
        "mode": a_state.get("mode"),
        "allow_live_motion": a_state.get("allow_live_motion"),
        "ssh_host": a_state.get("ssh_host"),
        "hub_url": a_state.get("hub_url"),
        "device_id": a_state.get("device_id"),
        "controller_pid": a_state.get("controller_pid"),
        "tunnel_pid": a_state.get("tunnel_pid"),
        "bridge": None,
    }
    if a_state.get("status") == "running":
        try:
            env = live_robot.read_env()
            live_a_info["bridge"] = live_robot.health(env)
        except Exception as exc:  # noqa: BLE001
            live_a_info["bridge"] = {"ok": False, "error": f"BRIDGE_PROBE_FAILED:{type(exc).__name__}"}

    cloud_hub_info = None if no_hub else probe_cloud_hub(hub_url)
    report = {
        "local_d": local_d_info,
        "live_a": live_a_info,
        "cloud_hub": cloud_hub_info,
    }
    return redact(report)


def _print_status(report: dict[str, Any]) -> None:
    d = report["local_d"]
    a = report["live_a"]
    hub = report["cloud_hub"]
    print("=== 南湖酒店机器人 · 四端状态总览 ===")
    print(
        f"[模块 D] {d['status']} · 模式={d.get('mode') or '-'} · PID={d.get('d_pid') or '-'} · "
        f"健康={'正常' if d.get('health_ok') else '未就绪/未启动'} · 静音={d.get('proactive_muted')}"
    )
    if d.get("forward_port"):
        print(
            f"[D 隧道] {d.get('tunnel_state') or '-'} · 正向={d['forward_port']}->8080 "
            f"({'可达' if d.get('forward_hub_ok') else '暂不可达'}) · 重连={d.get('tunnel_reconnects', 0)}"
            + (f" · 最近异常={d['last_tunnel_error']}" if d.get("last_tunnel_error") else "")
        )
        if d.get("locked") and d.get("tunnel_state") != "connected":
            print("  提示：若刚切换 Wi-Fi/5G 热点，D 隧道将在约 5–10 秒内自动恢复，本地语音不受影响。")
    print(
        f"[模块 A] {a['status']} · 模式={a.get('mode') or '-'} · 运动授权={a.get('allow_live_motion')} · "
        f"控制器 PID={a.get('controller_pid') or '-'} · 隧道 PID={a.get('tunnel_pid') or '-'}"
    )
    if isinstance(a.get("bridge"), dict):
        br = a["bridge"]
        tel = br.get("telemetry") if isinstance(br.get("telemetry"), dict) else {}
        clr = br.get("clearance") if isinstance(br.get("clearance"), dict) else {}
        print(
            f"[HDU 桥] {'正常' if br.get('ok') else '异常'} · 电量={tel.get('battery_pct')} · "
            f"急停={tel.get('estop')} · 2m 净空={clr.get('clearance_ok')} ({clr.get('min_obstacle_m')}m)"
        )
    if hub is not None:
        if hub.get("ok"):
            r = hub.get("robot") or {}
            p = hub.get("pms") or {}
            m = hub.get("mutex") or {}
            print(
                f"[云端 Hub] 正常 · db_ok={hub.get('db_ok')} · A 在线={r.get('online')} "
                f"({r.get('active_mode') or '-'}, 急停={r.get('estop')}) · PMS 在线={p.get('online')} · 互斥空闲={m.get('idle')}"
            )
        else:
            print(f"[云端 Hub] 暂不可达 ({hub.get('error') or hub.get('http_status')}) · {hub.get('url')}")
            print("  提示：请检查酒店 Wi-Fi 或切换 5G 热点；网络恢复后 D 隧道与 A-Live WSS 会自动重连。")


def cmd_start(args: argparse.Namespace) -> int:
    if not args.skip_a and args.mode == "live" and not args.allow_live_motion:
        print(
            "安全门禁拦截：--mode live 必须同时显式传入 --allow-live-motion（并确认现场有人监护且可随时硬件急停）。",
            file=sys.stderr,
        )
        return 1

    ok = True
    if not args.skip_d:
        if local_dialogue.is_locked(local_dialogue.LOCK_FILE):
            print("模块 D 已在运行，复用现有实例。")
        else:
            d_args = ["start"]
            if args.standalone:
                d_args.append("--standalone")
            if args.cloud_ssh:
                d_args.extend(["--cloud-ssh", args.cloud_ssh])
            print("正在启动本机模块 D（语音 + OTA 大屏 + 云端隧道）...")
            res = _run_script("local_dialogue.py", d_args)
            if res.returncode != 0:
                ok = False
                print(
                    "模块 D 启动未完成。排查建议：运行 .\\hotelctl.cmd local-d check 与 .\\hotelctl.cmd local-d logs。",
                    file=sys.stderr,
                )

    if not args.skip_a:
        if live_robot.is_locked():
            print("A-Live 已在运行，复用现有实例。")
        else:
            a_args = ["start", "--mode", args.mode]
            if args.allow_live_motion:
                a_args.append("--allow-live-motion")
            if args.bindings:
                a_args.extend(["--bindings", args.bindings])
            if args.ssh_host:
                a_args.extend(["--ssh-host", args.ssh_host])
            if args.hub_url:
                a_args.extend(["--hub-url", args.hub_url])
            if args.no_remote_bridge:
                a_args.append("--no-remote-bridge")
            if args.no_tunnel:
                a_args.append("--no-tunnel")
            want_reconnect = (
                bool(args.auto_reconnect_tunnel)
                or (args.mode == "observe" and not args.no_tunnel)
            )
            if want_reconnect and not args.no_tunnel:
                a_args.append("--auto-reconnect-tunnel")
            print(f"正在启动控制机 A-Live（模式：{args.mode}）...")
            res = _run_script("live_robot.py", a_args)
            if res.returncode != 0:
                ok = False
                print(
                    "A-Live 启动未完成。排查建议：运行 .\\hotelctl.cmd live-a status 与查看 runtime/hotelctl/live-a.log。",
                    file=sys.stderr,
                )

    if args.open:
        for label, url in _resolve_urls("dashboard") + _resolve_urls("screen"):
            webbrowser.open(url)
            print(f"已打开{label}：{url}")
    return 0 if ok else 1


def cmd_stop(args: argparse.Namespace) -> int:
    ok = True
    if not args.skip_a:
        a_args = ["stop"]
        if args.stop_remote_bridge:
            a_args.append("--stop-remote-bridge")
        if args.clear_stale:
            a_args.append("--clear-stale")
        print("正在停止控制机 A-Live...")
        if _run_script("live_robot.py", a_args).returncode != 0:
            ok = False
            print("A-Live 停止返回异常；若确认托管锁已丢失且进程已退出，可加 --clear-stale。", file=sys.stderr)
    if not args.skip_d:
        print("正在停止本机模块 D 与云端隧道...")
        if _run_script("local_dialogue.py", ["stop"]).returncode != 0:
            ok = False
            print("模块 D 停止返回异常，请运行 .\\hotelctl.cmd local-d status 核对。", file=sys.stderr)
    return 0 if ok else 1


def cmd_status(args: argparse.Namespace) -> int:
    report = collect_status(hub_url=args.hub_url, no_hub=args.no_hub)
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        _print_status(report)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    sc_args = ["stack-check", "--json"]
    if not args.no_hub and args.hub_url:
        sc_args.extend(["--hub-url", args.hub_url])
    if args.bridge_url:
        sc_args.extend(["--bridge-url", args.bridge_url])
    if args.bindings:
        sc_args.extend(["--bindings", args.bindings])
    res = _run_script("live_bindings.py", sc_args, capture=True)
    raw = (res.stdout or "").strip()
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        data = {}
    safe = redact(data)
    if args.json:
        print(json.dumps(safe if isinstance(safe, dict) else {"ok": False, "checks": []}, ensure_ascii=False))
        return 0 if res.returncode == 0 else 1
    checks = safe.get("checks") if isinstance(safe, dict) else None
    if not isinstance(checks, list):
        print("自检输出无法解析，请直接运行 .\\hotelctl.cmd bindings stack-check --json。", file=sys.stderr)
        return 1
    print("=== 南湖酒店机器人 · 6 项只读全链路自检 ===")
    status_tag = {"pass": "[PASS]", "skip": "[SKIP]", "warn": "[WARN]", "fail": "[FAIL]"}
    failed: list[str] = []
    for item in checks:
        name = str(item.get("name") or "")
        st = str(item.get("status") or "fail")
        label = CHECK_LABELS.get(name, name)
        detail = json.dumps(item.get("detail"), ensure_ascii=False)
        print(f"  {status_tag.get(st, '[INFO]')} {label}: {detail}")
        if st == "fail":
            failed.append(name)
    if failed:
        print("\n修复建议：")
        for name in failed:
            hint = CHECK_FIX_HINTS.get(name)
            if hint:
                print(f"  - {CHECK_LABELS.get(name, name)}：{hint}")
    return 0 if res.returncode == 0 else 1


def cmd_open(args: argparse.Namespace) -> int:
    targets = _resolve_urls(args.target)
    for label, url in targets:
        if args.dry_run:
            print(f"{label}: {url}")
        else:
            webbrowser.open(url)
            print(f"已打开{label}：{url}")
    return 0


def _tail_redacted(path: Path, lines: int, secrets: list[str]) -> str:
    if not path.is_file():
        return "（暂无日志）"
    with path.open(encoding="utf-8", errors="replace") as stream:
        content = "".join(deque(stream, max(1, lines))).rstrip()
    return redact(content, secrets) if content else "（日志为空）"


def cmd_logs(args: argparse.Namespace) -> int:
    secrets = _collect_secrets()
    count = max(1, int(args.lines))
    print(f"=== 本机模块 D 日志（最近 {count} 行，已脱敏） ===")
    print(_tail_redacted(local_dialogue.LOG_FILE, count, secrets))
    print(f"\n=== 控制机 A-Live 日志（最近 {count} 行，已脱敏） ===")
    print(_tail_redacted(HOME / "live-a.log", count, secrets))
    return 0


def _prompt_live_start() -> int:
    print("\n[高危动作确认] live 模式将允许真机运动使能！")
    confirm = input("请确认现场有人监护、周围已清场且可随时按硬件急停，输入 YES 继续 > ").strip()
    if confirm != "YES":
        print("已取消 live 模式启动。")
        return 0
    default_bindings = live_robot.read_env().get("HOTEL_A_BINDINGS_PATH", "").strip()
    prompt = f"请输入已标定 bindings.json 路径（回车使用 {default_bindings}）> " if default_bindings else "请输入已标定 bindings.json 路径 > "
    bindings = input(prompt).strip() or default_bindings
    if not bindings:
        print("未提供 bindings.json 路径，已取消启动。")
        return 1
    args = argparse.Namespace(
        mode="live", allow_live_motion=True, bindings=bindings, ssh_host="", hub_url="",
        cloud_ssh="", standalone=False, no_remote_bridge=False, no_tunnel=False,
        auto_reconnect_tunnel=False, skip_d=False, skip_a=False, open=False,
    )
    return cmd_start(args)


def cmd_menu(_args: argparse.Namespace) -> int:
    while True:
        print("\n嘉兴南湖雷迪森酒店 · 一键总控台（M12.6）")
        print("  1  一键启动（只读观察 observe + 本机语音 D）")
        print("  2  现场监护启动（真机使能 live + 本机语音 D）")
        print("  3  一键 6 项只读自检（stack-check）")
        print("  4  四端状态总览（D / 隧道 / A / 云端 Hub）")
        print(f"  5  打开公网店长看板（{DEFAULT_DASHBOARD_URL}）")
        print(f"  6  打开公网大堂大屏（{DEFAULT_SCREEN_URL}）")
        print(f"  7  打开本机 OTA 大屏（{_ota_url()}）")
        print("  8  一键安全停机（停止 A-Live 控制器与隧道 + 本机 D）")
        print("  9  一键完全停机（同上，并停止远端 HDU 桥接）")
        print("  10 查看近期脱敏日志（D + A）")
        print("  0  退出菜单（保留后台运行）")
        try:
            choice = input("请选择 > ").strip()
        except (EOFError, KeyboardInterrupt):
            return 0
        if choice == "0":
            return 0
        if choice == "1":
            cmd_start(argparse.Namespace(
                mode="observe", allow_live_motion=False, bindings="", ssh_host="", hub_url="",
                cloud_ssh="", standalone=False, no_remote_bridge=False, no_tunnel=False,
                auto_reconnect_tunnel=True, skip_d=False, skip_a=False, open=False,
            ))
        elif choice == "2":
            _prompt_live_start()
        elif choice == "3":
            cmd_check(argparse.Namespace(hub_url=DEFAULT_CLOUD_HUB_URL, no_hub=False, bridge_url="", bindings="", json=False))
        elif choice == "4":
            cmd_status(argparse.Namespace(hub_url=DEFAULT_CLOUD_HUB_URL, no_hub=False, json=False))
        elif choice == "5":
            cmd_open(argparse.Namespace(target="dashboard", dry_run=False))
        elif choice == "6":
            cmd_open(argparse.Namespace(target="screen", dry_run=False))
        elif choice == "7":
            cmd_open(argparse.Namespace(target="ota", dry_run=False))
        elif choice == "8":
            cmd_stop(argparse.Namespace(stop_remote_bridge=False, clear_stale=False, skip_d=False, skip_a=False))
        elif choice == "9":
            cmd_stop(argparse.Namespace(stop_remote_bridge=True, clear_stale=False, skip_d=False, skip_a=False))
        elif choice == "10":
            cmd_logs(argparse.Namespace(lines=30))
        else:
            print(f"无效选项：{choice}（请输入 0–10）")


def build_parser() -> argparse.ArgumentParser:
    parser = SafeParser(
        description="嘉兴南湖雷迪森酒店 · 一键总控台（联动 local-d / live-a / bindings / 云端 Hub）。",
        allow_abbrev=False,
    )
    sub = parser.add_subparsers(dest="action")

    p_start = sub.add_parser("start", help="启动本机 D 与控制机 A-Live（默认 observe 只读）", allow_abbrev=False)
    p_start.add_argument("--mode", choices=("observe", "live"), default="observe")
    p_start.add_argument("--allow-live-motion", action="store_true", help="live 模式必须显式传入")
    p_start.add_argument("--bindings", default="")
    p_start.add_argument("--ssh-host", default="")
    p_start.add_argument("--hub-url", default="")
    p_start.add_argument("--cloud-ssh", default="")
    p_start.add_argument("--standalone", action="store_true")
    p_start.add_argument("--no-remote-bridge", action="store_true")
    p_start.add_argument("--no-tunnel", action="store_true")
    p_start.add_argument("--auto-reconnect-tunnel", action="store_true")
    p_start.add_argument("--skip-d", action="store_true")
    p_start.add_argument("--skip-a", action="store_true")
    p_start.add_argument("--open", action="store_true", help="启动后打开公网看板与大屏")

    p_stop = sub.add_parser("stop", help="按安全顺序停止 A-Live 与本机 D", allow_abbrev=False)
    p_stop.add_argument("--stop-remote-bridge", action="store_true")
    p_stop.add_argument("--clear-stale", action="store_true")
    p_stop.add_argument("--skip-d", action="store_true")
    p_stop.add_argument("--skip-a", action="store_true")

    p_status = sub.add_parser("status", help="四端状态只读总览", allow_abbrev=False)
    p_status.add_argument("--hub-url", default=DEFAULT_CLOUD_HUB_URL)
    p_status.add_argument("--no-hub", action="store_true")
    p_status.add_argument("--json", action="store_true")

    p_check = sub.add_parser("check", help="执行 6 项只读全链路自检", allow_abbrev=False)
    p_check.add_argument("--hub-url", default=DEFAULT_CLOUD_HUB_URL)
    p_check.add_argument("--no-hub", action="store_true")
    p_check.add_argument("--bridge-url", default="")
    p_check.add_argument("--bindings", default="")
    p_check.add_argument("--json", action="store_true")

    p_open = sub.add_parser("open", help="打开公网看板、公网大屏或本机 OTA 屏", allow_abbrev=False)
    p_open.add_argument("--target", choices=("dashboard", "screen", "ota", "all"), default="all")
    p_open.add_argument("--dry-run", action="store_true")

    p_logs = sub.add_parser("logs", help="查看 D 与 A-Live 近期脱敏日志", allow_abbrev=False)
    p_logs.add_argument("--lines", type=int, default=30)

    sub.add_parser("menu", help="交互式现场一键总控菜单", allow_abbrev=False)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    action = args.action or "menu"
    if action == "start":
        return cmd_start(args)
    if action == "stop":
        return cmd_stop(args)
    if action == "status":
        return cmd_status(args)
    if action == "check":
        return cmd_check(args)
    if action == "open":
        return cmd_open(args)
    if action == "logs":
        return cmd_logs(args)
    if action == "menu":
        return cmd_menu(args)
    return 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
