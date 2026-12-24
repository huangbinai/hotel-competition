"""Manage a private rehearsal instance and delegate explicit, bounded field checks."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import http.client
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from uuid import uuid4


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FRONTEND = ROOT / "modules/module_c_dashboard/frontend"
HOME = ROOT / "runtime/hotelctl"
TOOLS = {"report": "competition_report.py", "robot": "robot_readiness.py", "observe": "robot_observe.py",
         "voice": "voice_probe.py", "dialogue": "dialogue_rehearsal.py", "audio": "audio_evidence.py",
         "callbacks": "bridge_rehearsal.py", "qa-window": "qa_window.py", "tts": "tts_trial.py",
         "test": "verify_offline.py", "rehearse": "rehearsal_smoke.py",
         "preflight": "linux_services.py", "qa": "hotel_qa.py",
         "sdk": "sdk_evidence.py", "release": "hotel_release.py", "ai": "hotel_ai_check.py",
         "local-d": "local_dialogue.py", "live-a": "live_robot.py", "bindings": "live_bindings.py",
         "live-rehearse": "live_e2e_rehearsal.py", "cloud-sync": "cloud_sync_check.py",
         "ops": "ops_console.py"}
LOOPBACK = "127.0.0.1"


class ControlError(Exception):
    pass


@contextmanager
def exclusive(path):
    """Locks are released by the OS even if a supervisor crashes."""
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


def running(home):
    try:
        with exclusive(home / "simulation.lock"):
            return False
    except (PermissionError, BlockingIOError):
        return True


def read_state(home):
    if not running(home):
        return None
    try:
        data = json.loads((home / "instance.json").read_text(encoding="utf-8"))
        if (isinstance(data, dict) and re.fullmatch("[a-f0-9]{32}", str(data.get("run", "")))
                and type(data.get("ui")) is bool and isinstance(data.get("login_file"), str)
                and type(data.get("port")) is int and 0 < data["port"] < 65536):
            return data
    except (OSError, ValueError):
        pass
    raise ControlError("仿真实例正在初始化或状态不完整，未向任何进程发送信号。")


def health(port):
    conn = http.client.HTTPConnection(LOOPBACK, port, timeout=1)
    try:
        conn.request("GET", "/api/health")
        response = conn.getresponse()
        if response.status == 200:
            data = json.loads(response.read(65536))
            if (isinstance(data, dict) and data.get("mock_robot_enabled") is True
                    and all(isinstance(data.get(k), dict) for k in ("robot", "mutex", "pms"))):
                return data
    except (ValueError, OSError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    return {}


def ready(data):
    return (data.get("status") == "ok" and data.get("db_ok") is True
            and data.get("robot", {}).get("online") is True
            and bool(data["robot"].get("last_heartbeat_at"))
            and data.get("pms", {}).get("online") is True)


def status(home):
    state = read_state(home)
    if not state:
        print("本机隔离仿真未运行。")
        return 0
    data = health(state["port"])
    if not data:
        raise ControlError("仿真进程仍在，Hub 健康检查未通过。请查看 logs。")
    robot = data["robot"]
    print("本机隔离仿真 · 禁止真实运动 · D 为模拟接口 · 未连接 LinkSoul")
    print(f"Hub+C  http://{LOOPBACK}:{state['port']}/" + ("" if state.get("ui") else "  仅 API"))
    print("数据库", "正常" if data.get("db_ok") else "异常", " · 临时 PMS",
          "在线" if data["pms"].get("online") else "离线", " · 模拟机器人",
          robot.get("active_mode") if robot.get("online") and robot.get("last_heartbeat_at") else "未收到心跳")
    print("任务", "空闲" if data["mutex"].get("idle") else "占用或未知",
          " · 模拟急停", {True: "已触发", False: "未触发"}.get(robot.get("estop"), "未知"))
    print("店长账号 manager，临时店长与前台口令文件", state["login_file"])
    return 0 if ready(data) else 1


def isolated_env():
    # Do not propagate deployment overrides, proxies or SDK credentials into the demo.
    names = {"PATH", "SYSTEMROOT", "COMSPEC", "PATHEXT", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
             "HOMEDRIVE", "HOMEPATH", "HOME", "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "WINDIR"}
    env = {k: v for k, v in os.environ.items() if k.upper() in names}
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1", PYTHONUNBUFFERED="1",
               NO_PROXY="127.0.0.1,localhost", NPM_CONFIG_OFFLINE="true")
    return env


def start(home, port, *, ui=True):
    if running(home):
        print("已有托管仿真，沿用原实例。")
        return status(home)
    run = uuid4().hex
    dist = home / "ui" / run
    if ui:
        npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
        if not npm:
            raise ControlError("找不到 npm，请运行 doctor。")
        print("正在构建独立看板…", flush=True)
        result = subprocess.run([npm, "run", "build", "--", "--outDir", str(dist)],
                                cwd=FRONTEND, env=isolated_env())
        if result.returncode or not (dist / "index.html").is_file():
            raise ControlError("看板构建失败，未启动仿真。")
    worker = [sys.executable, "-B", str(HERE / "hotel_simulation.py"), str(home), run, str(port)]
    if ui:
        worker.append("--ui")
    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen(worker, cwd=ROOT, env=isolated_env(), stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **flags)
    deadline = time.monotonic() + 30
    try:
        while proc.poll() is None and time.monotonic() < deadline:
            try:
                state = read_state(home)
            except ControlError:
                state = None
            if state and state["run"] == run and ready(health(state["port"])):
                return status(home)
            time.sleep(.12)
    except BaseException:
        (home / f"stop-{run}").touch()
        raise
    if proc.poll() is None:
        (home / f"stop-{run}").touch()
    raise ControlError("启动未就绪，请检查 logs、端口和本机依赖。没有接管其他服务。")


def stop(home):
    state = read_state(home)
    if not state:
        print("无需停止，本机隔离仿真未运行。")
        return 0
    # Only our worker watches this run-specific file. Never signal a PID or a port.
    (home / f"stop-{state['run']}").touch()
    deadline = time.monotonic() + 15
    while running(home) and time.monotonic() < deadline:
        time.sleep(.1)
    if running(home):
        raise ControlError("停止请求已写入，未确认退出。请检查 logs。")
    print("本机隔离仿真已退出。")
    return 0


def doctor():
    checks = {"Python 3.11+": sys.version_info >= (3, 11),
              "Git": bool(shutil.which("git")), "Node.js": bool(shutil.which("node")),
              "npm": bool(shutil.which("npm.cmd" if os.name == "nt" else "npm")),
              "看板依赖": all((FRONTEND / "node_modules" / p / "package.json").is_file()
                            for p in ("vite", "vitest", "vue-tsc", "vue"))}
    for package in ("fastapi", "uvicorn", "httpx", "websockets", "dotenv", "jsonschema", "pytest", "pytest_asyncio"):
        checks[package] = importlib.util.find_spec(package) is not None
    for path in sorted((ROOT / "contracts").glob("*.json")):
        try:
            checks[path.name] = isinstance(json.loads(path.read_text(encoding="utf-8")), dict)
        except (OSError, ValueError):
            checks[path.name] = False
    for name, ok in checks.items():
        print("[OK]" if ok else "[缺失或异常]", name)
    for module, name in (("openpyxl", "openpyxl"), ("docx", "python-docx")):
        print("[OK]" if importlib.util.find_spec(module) else "[可选依赖缺失]", "酒店资料导入", name)
    print("仅检查本机开发环境。生产配置、真机及 LinkSoul 未检查。")
    return int(not all(checks.values()))


def menu():
    items = [("检查开发环境", "doctor"), ("启动本机仿真和看板", "start"),
             ("运行状态", "status"), ("近期仿真日志", "logs"), ("六线离线彩排", "rehearse"),
             ("全量离线回归", "test"), ("生成比赛报告", "report"),
             ("离线核验只读工具", "robot"), ("停止本机仿真", "stop"),
             ("离线检查 Linux 部署材料", "preflight"), ("准备 120 题离线评测", "qa"),
             ("列出 A3U 配套证据缺项", "sdk"), ("查看本机候选包用法", "release"),
             ("离线核对纯云端 CAG 知识与四语回调", "ai"),
             ("离线彩排四语问答和带路请求", "dialogue"), ("查看声学首音证据缺项", "audio"),
             ("离线核对同进程酒店回调", "callbacks"), ("查看 120 题实测缺项", "qa-window"),
             ("查看酒店资料版本", "content"),
             ("本机模块 D 与云端隧道管理", "local-d"),
             ("控制机 A-Live 编排与隧道管理", "live-a"),
             ("11 点位标定与全链路只读自检", "bindings"),
             ("四端真协议 6 主线闭环彩排", "live-rehearse"),
             ("云端共享站候选包与契约核验", "cloud-sync"),
             ("现场一键总控台（D + A-Live + 云端）", "ops")]
    while True:
        print("\n南湖酒店机器人  ·  本机运维\n")
        for i, (label, _) in enumerate(items, 1):
            print(f"  {i}  {label}")
        choice = input("  0  退出菜单，保留仿真\n请选择 > ").strip()
        if choice == "0":
            return 0
        if choice in {str(i) for i in range(1, len(items) + 1)}:
            action = items[int(choice) - 1][1]
            result = main([action, "--help"] if action in ("release", "local-d", "live-a", "bindings") else [action])
            if not result and action == "start":
                state = read_state(HOME)
                if state and state["ui"]:
                    import webbrowser
                    webbrowser.open(f"http://{LOOPBACK}:{state['port']}/")


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] == "content":
        if len(args) == 1:
            args = ["content", "list"]
        return subprocess.call([sys.executable, "-B", "-X", "utf8", str(HERE / "hotel_content.py"), *args[1:]],
                               cwd=ROOT, env=isolated_env())
    if args and args[0] in TOOLS:
        if args[0] in ("test", "rehearse") and len(args) > 1:
            raise SystemExit("离线回归和彩排无需额外参数。")
        forwarded = args if args[0] == "preflight" else args[1:]
        flags = ["-B", "-S"] if args[0] == "sdk" else ["-B"]
        env = isolated_env()
        if args[0] in ("observe", "voice", "tts", "local-d", "live-a", "ops") and "PROGRAMDATA" in os.environ:
            # Windows OpenSSH needs this even for ssh -V. Do not inherit deployment secrets.
            env["PROGRAMDATA"] = os.environ["PROGRAMDATA"]
        if args[0] in ("local-d", "live-a", "ops", "test"):
            for name in ("USERNAME", "USERDOMAIN"):
                if name in os.environ:
                    env[name] = os.environ[name]
        return subprocess.call([sys.executable, *flags, str(HERE / TOOLS[args[0]]), *forwarded],
                               cwd=ROOT if args[0] in ("test", "rehearse", "live-a", "bindings",
                                                       "live-rehearse", "cloud-sync", "ops") else None, env=env)
    parser = argparse.ArgumentParser(description="南湖酒店机器人 · 单人运维。仅托管本机仿真。", allow_abbrev=False)
    commands = parser.add_subparsers(dest="command", required=True)
    launch = commands.add_parser("start", help="启动隔离仿真，默认构建独立看板", allow_abbrev=False)
    launch.add_argument("--profile", choices=["simulation"], default="simulation")
    launch.add_argument("--port", type=int, default=0, help="回环端口，默认由系统分配")
    launch.add_argument("--api-only", action="store_true", help="跳过前端构建")
    for key, label in {"content": "酒店资料导入、审核、回退及导出", "doctor": "检查依赖", "status": "查看仿真状态", "stop": "停止托管仿真",
                       "logs": "近期生命周期日志", "robot": "离线首检", "report": "比赛评测报告",
                       "observe": "显式指定 SSH 别名，短时只读采集真机信息，可加 --dashboard 打开本机观测看板",
                       "voice": "显式指定 SSH 别名，只读核对语音状态和表情资源，不播放",
                       "tts": "指定别名只读核对交互模式。现场单句听测须另加 --supervised-once",
                       "callbacks": "在内存中检查酒店回调候选及宿主门控",
                       "qa-window": "按题号和全量知识摘要核对四语 120 题实测记录",
                       "dialogue": "用合成模型流离线彩排纯云端 CAG 酒店 D 问答及带路请求",
                       "audio": "核验脱敏声学首音记录，可用 --template 生成空表",
                       "test": "全量离线回归", "rehearse": "六线离线彩排", "menu": "交互菜单",
                       "preflight": "静态检查 Linux 部署材料，不启停服务",
                       "release": "本机生成或验证 Hub+C 候选包，禁止自动发布",
                       "local-d": "管理本机 Windows 模块 D（纯云端 CAG + 可选双向云端 Hub 隧道）",
                       "live-a": "管理控制机 A-Live（HDU Bridge 部署、18739 隧道与 LiveController，默认 observe）",
                       "ops": "现场一键总控台（联动 local-d / live-a / stack-check / 公网看板大屏与安全停机）",
                       "bindings": "11 点位 bindings.json 模板/采录/校验及 6 项只读全链路自检（stack-check）",
                       "live-rehearse": "四端真协议（D↔Hub+C↔B↔A LiveController）6 主线隔离回环彩排",
                       "cloud-sync": "离线核验 Hub+C 云端候选包、回退阻断与双机隧道/WSS 契约（不自动发生产）",
                       "qa": "离线核对全量知识文件及 120 题评测材料",
                       "ai": "离线核对全量知识文件与本机四语回环钩子，不接入语音服务",
                       "sdk": "离线检查 RK3588 归档及协议 wheel，不执行包内程序"}.items():
        commands.add_parser(key, help=label)
    opts = parser.parse_args(args)
    if opts.command == "menu":
        return menu()
    if opts.command == "doctor":
        return doctor()
    if opts.command == "logs":
        path = HOME / "simulation.log"
        if not path.is_file():
            print("暂无托管仿真日志。")
        else:
            from collections import deque
            with path.open(encoding="utf-8") as stream:
                print("".join(deque(stream, 30)).rstrip())
        return 0
    try:
        with exclusive(HOME / "control.lock"):
            if opts.command == "status":
                return status(HOME)
            if opts.command == "stop":
                return stop(HOME)
            if not 0 <= opts.port <= 65535:
                parser.error("端口必须在 0 到 65535 范围内。")
            return start(HOME, opts.port, ui=not opts.api_only)
    except (ControlError, OSError) as exc:
        print(str(exc) if isinstance(exc, ControlError) else f"本机管理操作失败或正在执行，{type(exc).__name__}。",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
