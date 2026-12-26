"""M11 control-PC owner for Module A, its SSH forward and an optional HDU bridge."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.module_a_nav.live import nav_executor, package_bridge
from modules.module_a_nav.live.bridge_client import DEFAULT_URL, BridgeClient, BridgeError


HOME = ROOT / "runtime/hotelctl"
DEFAULTS = {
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
SECRETS = ("HOTEL_HDU_BRIDGE_TOKEN", "ROBOT_DEVICE_TOKEN", "HUB_INGEST_TOKEN")
STATE_KEYS = (
    "run_id", "status", "mode", "allow_live_motion", "ssh_host", "bridge_url", "hub_url",
    "device_id", "bindings_path", "controller_pid", "tunnel_pid", "started_at", "updated_at",
)
PROGRAM = "hdu-live-bridge.pyz"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)
TUNNEL_RECONNECT_MAX = 12


class LiveError(Exception):
    """Only fixed, safe diagnostics may reach the CLI or the log."""


class CLIParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse otherwise echoes arbitrary invalid arguments, including credentials.
        super().error("参数缺失或无效，请使用 --help 查看用法。")


def now_iso():
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def read_env():
    values = DEFAULTS.copy()
    path = HOME / "live-a.env"
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            key, separator, value = line.partition("=")
            key, value = key.strip(), value.strip()
            if not separator or not key:
                raise LiveError("live-a.env 存在无效配置行。")
            if key in values:
                if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                    value = value[1:-1]
                values[key] = value
    return {key: os.environ.get(key, value) for key, value in values.items()}


def redact(value, env):
    if isinstance(value, dict):
        return {k: "***" if "token" in k.lower() else redact(v, env) for k, v in value.items()}
    if isinstance(value, list):
        return [redact(v, env) for v in value]
    if isinstance(value, str):
        for key in SECRETS:
            token = env.get(key) or os.environ.get(key)
            if token:
                value = value.replace(token, "***")
    return value


def log(event):
    # Never forward child stdout/stderr, remote diagnostics or exception text.
    with (HOME / "live-a.log").open("a", encoding="utf-8", newline="\n") as stream:
        stream.write(f"{now_iso()} {event}\n")


def private_file(path):
    if os.name != "nt":
        path.chmod(0o600)
        return
    user = os.environ.get("USERNAME")
    if not user:
        raise LiveError("无法确定当前 Windows 用户。")
    domain = os.environ.get("USERDOMAIN")
    account = f"{domain}\\{user}" if domain else user
    proc = subprocess.run(
        ["icacls", str(path), "/inheritance:r", "/grant:r", f"{account}:(F)"],
        stdin=subprocess.DEVNULL, capture_output=True, creationflags=HIDDEN, check=False,
    )
    if proc.returncode:
        raise LiveError("无法锁定 live-a.env 的私有 ACL。")


def atomic_write(path, text, *, private=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        with tmp.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text + "\n")
        if private:
            private_file(tmp)
        # A simultaneous status read on Windows may briefly deny DELETE sharing.
        for attempt in range(10):
            try:
                tmp.replace(path)
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(.02)
    finally:
        tmp.unlink(missing_ok=True)


def read_json(name):
    try:
        data = json.loads((HOME / name).read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, RecursionError):
        return {}


def read_state():
    data = read_json("live-a-state.json")
    return {key: data.get(key) for key in STATE_KEYS} if data else {}


def write_state(state, status):
    state.update(status=status, updated_at=now_iso())
    atomic_write(HOME / "live-a-state.json", json.dumps(
        {key: state[key] for key in STATE_KEYS}, ensure_ascii=False, indent=2))


@contextmanager
def acquire_lock():
    """The supervisor owns byte zero until both children have been reaped."""
    HOME.mkdir(parents=True, exist_ok=True)
    with (HOME / "live-a.lock").open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield stream


def is_locked():
    try:
        with acquire_lock():
            return False
    except (PermissionError, BlockingIOError):
        return True


def init_env(force):
    path = HOME / "live-a.env"
    with acquire_lock():
        if path.is_symlink():
            raise LiveError("拒绝通过链接写入 live-a.env。")
        if path.exists() and not force:
            private_file(path)
            print("live-a.env 已存在，未覆盖。")
            return
        atomic_write(path, "\n".join(f"{k}={v}" for k, v in DEFAULTS.items()), private=True)
    print("已初始化私有 runtime/hotelctl/live-a.env，请填写 ROBOT_DEVICE_TOKEN。")


def ssh_host(value):
    if not re.fullmatch(r"(?:[a-zA-Z0-9_][\w.-]*@)?[a-zA-Z0-9_][\w.-]*", value, re.ASCII):
        raise LiveError("SSH 别名无效。")
    return value


def remote_dir(value):
    # Only dedicated absolute subdirectories. Check canonical paths again on the HDU.
    if (not re.fullmatch(r"/(?:tmp|home/[a-zA-Z0-9_-]+)(?:/[a-zA-Z0-9_-][a-zA-Z0-9_.-]*)+", value)
            or "da2df29" in value.lower() or "nanhu_nav" in value.lower().split("/")
            or re.search(r"/hdu/(?:readonly|mapdesk|trial)(?:/|$)", value.lower())):
        raise LiveError("仅允许 /tmp 或用户主目录下的独立目录，禁止系统及原包路径。")
    return value


def build_tunnel_command(host):
    return [
        "ssh", "-N", "-L", "127.0.0.1:18739:127.0.0.1:18739",
        "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=3", ssh_host(host),
    ]


def check_forward_port():
    # Do not send a token to a pre-existing listener while ssh is starting.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        if os.name == "nt":
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", 18739))
        except OSError:
            raise LiveError("本机回环端口 18739 不可用，未启动桥接或隧道。") from None


def child_env():
    # Only inherit OS, SSH agent and interpreter settings. In particular do not
    # pass the control PC's unrelated service credentials to ssh/scp or children.
    names = {
        "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
        "HOME", "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "USERNAME", "USERDOMAIN", "USER",
        "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
        "LANG", "LC_ALL", "LC_CTYPE", "SSH_AUTH_SOCK", "SHELL", "VIRTUAL_ENV",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "PYTHONUTF8", "PYTHONDONTWRITEBYTECODE",
    }
    return {k: v for k, v in os.environ.items() if k.upper() in names}


def run_remote(command, *, data=None):
    result = subprocess.run(
        command, input=data, stdin=subprocess.DEVNULL if data is None else None,
        capture_output=True, env=child_env(), timeout=25, check=False, creationflags=HIDDEN,
    )
    if result.returncode != 0:
        raise LiveError("HDU 命令失败，请检查 SSH、目录权限、桥接进程及校验和。")
    return result.stdout


def build_bridge(directory):
    if directory is None:
        HOME.mkdir(parents=True, exist_ok=True)
        directory = Path(tempfile.mkdtemp(prefix="live-a-build-", dir=HOME))
    directory = Path(directory).resolve()
    if directory.is_relative_to(ROOT) and not directory.is_relative_to((ROOT / "runtime").resolve()):
        raise LiveError("仓库内的构建输出仅允许放在 runtime 下。")
    program = package_bridge.build(directory)
    return program, hashlib.sha256(program.read_bytes()).hexdigest()


def deploy_bridge(args, env):
    host = ssh_host(args.ssh_host if args.ssh_host is not None else env["HOTEL_HDU_SSH_HOST"])
    dest = remote_dir(args.remote_dir if args.remote_dir is not None else env["HOTEL_HDU_REMOTE_DIR"])
    HOME.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="live-a-deploy-", dir=HOME) as directory:
        program, digest = build_bridge(directory)
        stage = f"{dest}/.upload-{uuid4().hex}"
        # Never scp onto existing files or links. Publish only after verifying both
        # the uploaded manifest and the digest computed on this control PC.
        prepare = (f'set -eu; umask 077; test "$(realpath -m -- {dest})" = {dest}; '
                   f'mkdir -p -- {dest}; test "$(stat -c %u -- {dest})" = "$(id -u)"; '
                   f'test -w {dest}; mkdir -- {stage}')
        verify = (f'set -eu; cd {stage}; '
                  f'test "$(cat SHA256SUMS)" = "{digest}  {PROGRAM}"; sha256sum -c SHA256SUMS; '
                  f'mv -fT {PROGRAM} ../{PROGRAM}; mv -fT SHA256SUMS ../SHA256SUMS; '
                  f'cd ..; rmdir {stage}')
        commands = [
            ["ssh", "-T", host, prepare],
            ["scp", str(program), str(program.with_name("SHA256SUMS")), f"{host}:{stage}/"],
            ["ssh", "-T", host, verify],
        ]
        for command in commands:
            if args.dry_run:
                print(redact(shlex.join(command), env))
            else:
                run_remote(command)
        if not args.dry_run:
            print(redact(f"已校验 {host}:{dest}/{PROGRAM} SHA-256 {digest}", env))


DEFAULT_HEAD_SCREEN_SRC = ROOT / "runtime" / "head_screen_assets"
DEFAULT_HEAD_SCREEN_REMOTE = "/home/agi/Desktop/hotel-head-screen"


def deploy_head_screen(args, env):
    host = ssh_host(args.ssh_host if args.ssh_host is not None else env["HOTEL_HDU_SSH_HOST"])
    src = Path(args.src).resolve()
    dest = remote_dir(args.remote_dir)
    manifest_path = src / "manifest.json"
    if not manifest_path.is_file():
        raise LiveError(f"未找到头屏素材清单：{manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    items = manifest.get("items")
    if not isinstance(items, list) or len(items) != 21:
        raise LiveError("头屏素材清单须包含 21 项标准素材。")
    checks = []
    rel_paths = ["manifest.json"]
    for item in items:
        name = str(item.get("name") or "")
        md5 = str(item.get("md5") or "").lower()
        if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,127}", name) or not re.fullmatch(r"[0-9a-f]{32}", md5):
            raise LiveError(f"头屏素材清单条目无效：{name!r}")
        for fname in ("emoticon.mp4", "cover.png", "description.yaml"):
            fpath = src / name / fname
            if not fpath.is_file():
                raise LiveError(f"缺少头屏素材文件：{fpath}")
            rel_paths.append(f"{name}/{fname}")
        mp4 = src / name / "emoticon.mp4"
        actual_md5 = hashlib.md5(mp4.read_bytes()).hexdigest()
        if actual_md5 != md5:
            raise LiveError(f"本地素材 MD5 不一致：{name}/emoticon.mp4")
        checks.append(f"{md5}  {name}/emoticon.mp4")

    verify_lines = "\n".join(checks) + "\n"
    remote_cmd = (
        f'set -eu; umask 022; test "$(realpath -m -- {dest})" = {dest}; '
        f'mkdir -p -- {dest}; tar -xzf - -C {dest}; cd {dest}; '
        f"md5sum -c - <<'EOF'\n{verify_lines}EOF"
    )
    tar_cmd = ["tar", "-czf", "-", "-C", str(src), *rel_paths]
    ssh_cmd = ["ssh", "-T", host, remote_cmd]
    if args.dry_run:
        print(redact(f"{shlex.join(tar_cmd)} | {shlex.join(['ssh', '-T', host, f'mkdir -p {dest} && tar -xzf - -C {dest} && md5sum -c ({len(checks)} items)'])}", env))
        return
    tar_proc = subprocess.Popen(tar_cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert tar_proc.stdout is not None
    try:
        ssh_proc = subprocess.run(ssh_cmd, stdin=tar_proc.stdout, capture_output=True, text=True, timeout=180, check=False)
        tar_proc.stdout.close()
        tar_stderr = tar_proc.stderr.read().decode("utf-8", errors="replace") if tar_proc.stderr else ""
        tar_rc = tar_proc.wait(timeout=10)
    except Exception:
        tar_proc.kill()
        tar_proc.wait()
        raise
    if tar_rc != 0:
        raise LiveError(f"打包头屏素材失败（rc={tar_rc}）：{tar_stderr.strip()[:200]}")
    if ssh_proc.returncode != 0:
        raise LiveError(f"上传或校验头屏素材失败（rc={ssh_proc.returncode}）：{(ssh_proc.stderr or '').strip()[:200]}")
    print(redact(f"已上传并校验 {host}:{dest} 共 {len(checks)} 套头屏素材。", env))


# The bridge token travels on SSH stdin, never in a command line or remote file.
# These short programs run with the HDU's existing Python 3.11 standard library.
REMOTE_START = """\
import os, pathlib, subprocess, sys
run, path = sys.argv[1:3]
program = pathlib.Path(path)
if program.resolve(strict=True) != program or program.parent.stat().st_uid != os.geteuid():
    sys.exit(1)
env = dict(os.environ)
if os.path.isfile('/bin/bash'):
    setup = (
        'for f in /opt/ros/jazzy/setup.bash /agibot/software/v0/entry/env/env.sh '
        '/agibot/software/v0/share/ros2_package/aimrt_protocol_ros2_package/share/ros2_plugin_proto/local_setup.bash; do '
        '[ -r "$f" ] && . "$f" >/dev/null 2>&1 || true; '
        'done; '
        'export ROS_SUPER_CLIENT=1 ROS_DOMAIN_ID=232; '
        'exec env -0'
    )
    loaded = subprocess.run(['/bin/bash', '-c', setup], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=5, check=False)
    if loaded.returncode == 0:
        for entry in loaded.stdout.split(b'\\0'):
            if b'=' in entry:
                key, value = entry.split(b'=', 1)
                env[key.decode('utf-8', 'surrogateescape')] = value.decode('utf-8', 'surrogateescape')
env['HOTEL_LIVE_A_RUN_ID'] = run
env['HOTEL_HDU_BRIDGE_TOKEN'] = sys.stdin.buffer.read().decode('ascii')
bridge_args = list(sys.argv[2:])
routes = program.with_name('rpc_routes.json')
if (routes.is_file() and routes.resolve(strict=True) == routes
        and routes.stat().st_uid == os.geteuid() and '--rpc-routes' not in bridge_args):
    bridge_args.extend(['--rpc-routes', str(routes)])
with open(os.devnull, 'r+b') as null:
    proc = subprocess.Popen([sys.executable, '-B', *bridge_args], env=env, stdin=null, stdout=null,
                            stderr=null, start_new_session=True)
    try:
        proc.wait(timeout=0.8)
        sys.exit(1)
    except subprocess.TimeoutExpired:
        print(proc.pid)
"""

REMOTE_STOP = """\
import os, pathlib, select, signal, sys
run, path, pid = sys.argv[1], sys.argv[2], int(sys.argv[3])
try:
    fd = os.pidfd_open(pid)
    root = pathlib.Path('/proc') / str(pid)
    env = (root / 'environ').read_bytes().split(b'\\0')
    argv = (root / 'cmdline').read_bytes().split(b'\\0')
    if (b'HOTEL_LIVE_A_RUN_ID=' + run.encode() not in env or argv[1:3] != [b'-B', path.encode()]):
        sys.exit(1)
    signal.pidfd_send_signal(fd, signal.SIGTERM)
    poll = select.poll()
    poll.register(fd, select.POLLIN)
    sys.exit(0 if poll.poll(8000) else 1)
except (ProcessLookupError, FileNotFoundError):
    pass
"""


def remote_python(host, script, *args):
    return ["ssh", "-T", ssh_host(host), shlex.join(["/usr/bin/python3", "-B", "-c", script, *args])]


def save_remote(lock, owner):
    # Keep private ownership metadata outside the frozen public state schema.
    lock.seek(1)
    lock.truncate()
    if owner:
        lock.write(json.dumps(owner).encode("ascii"))
    lock.flush()


def start_remote(lock, state, env):
    directory = remote_dir(env["HOTEL_HDU_REMOTE_DIR"])
    params = [state["run_id"], f"{directory}/{PROGRAM}", "--port", "18739",
              "--pointcloud-topic", env["HOTEL_HDU_POINTCLOUD_TOPIC"],
              "--robot-frame", env["HOTEL_HDU_ROBOT_FRAME"]]
    if state["allow_live_motion"]:
        params.append("--allow-motion")
    output = run_remote(remote_python(state["ssh_host"], REMOTE_START, *params),
                        data=env["HOTEL_HDU_BRIDGE_TOKEN"].encode("ascii"))
    if not re.fullmatch(rb"[1-9][0-9]{0,8}", output.strip()) or int(output) <= 1:
        raise LiveError("未收到有效的远端桥接 PID。")
    save_remote(lock, dict(run_id=state["run_id"], ssh_host=state["ssh_host"],
                           remote_dir=directory, pid=int(output)))


def stop_remote(lock, state):
    lock.seek(1)
    raw = lock.read()
    if not raw:
        return
    owner = json.loads(raw)
    if (not isinstance(owner, dict) or owner.get("run_id") != state.get("run_id")
            or owner.get("ssh_host") != state.get("ssh_host")
            or type(owner.get("pid")) is not int or not 1 < owner["pid"] < 10**9
            or not re.fullmatch(r"[0-9a-f]{32}", str(owner.get("run_id")))):
        raise LiveError("远端桥接归属不匹配，拒绝停止。")
    path = remote_dir(owner["remote_dir"]) + "/" + PROGRAM
    run_remote(remote_python(owner["ssh_host"], REMOTE_STOP, owner["run_id"], path, str(owner["pid"])))
    save_remote(lock, None)


def bridge_client(env, url=DEFAULT_URL):
    if env["HOTEL_HDU_BRIDGE_PORT"] != "18739":
        raise LiveError("HDU 桥接端口固定为 18739。")
    client = BridgeClient(url, env["HOTEL_HDU_BRIDGE_TOKEN"], timeout=1.5)
    if client.port != 18739:
        raise LiveError("仅允许查询 127.0.0.1:18739。")
    return client


def health(env, url=DEFAULT_URL):
    client = bridge_client(env, url)
    report = {"ok": True}
    for name, fetch, fields in (
        ("health", client.health, ("ok", "version", "allow_motion", "estop_latched",
                                   "lease_expired", "ros_available", "sensor_source")),
        ("telemetry", client.telemetry, ("ok", "timestamp_ms", "map_id", "localization_ok",
                                         "stationary", "motion_free", "battery_pct", "charging", "estop")),
        ("clearance", client.clearance, ()),
    ):
        try:
            data = fetch()
            if name == "clearance":
                report[name] = {"ok": True, **asdict(data)}
            else:
                report[name] = {key: data[key] for key in fields if key in data}
                if name == "telemetry" and isinstance(data.get("pose"), dict):
                    report[name]["floor"] = data["pose"].get("floor")
        except BridgeError as exc:
            report[name] = {"ok": False, "error": exc.code, "http_status": exc.status}
            report["ok"] = False
    return report


def status(env):
    state = read_state() or {"status": "stopped"}
    if state["status"] == "running" and not is_locked():
        state["status"] = "degraded"
    local_d = read_json("local-d-state.json")
    result = {"live_a": state, "local_d": {
        k: local_d[k] for k in ("mode", "status", "supervisor_pid", "d_pid", "tunnel_pid", "forward_port",
                                 "reverse_port", "local_port", "tunnel_state", "started_at") if k in local_d
    }}
    if state["status"] == "running":
        result["bridge"] = health(env)
    return result


def show_report(result, as_json):
    if as_json:
        print(json.dumps(result, ensure_ascii=False))
        return
    if "live_a" in result:
        state, local = result["live_a"], result["local_d"]
        print(f"A-Live {state['status']} · 模式 {state.get('mode') or '-'} · "
              f"控制器 PID {state.get('controller_pid') or '-'} · 隧道 PID {state.get('tunnel_pid') or '-'}")
        print(f"本机 D · 模式 {local.get('mode') or '-'} · PID {local.get('d_pid') or '-'} · "
              f"隧道 {local.get('tunnel_state') or '-'}")
        if "bridge" not in result:
            return
        result = result["bridge"]
    for name, label in (("health", "桥接"), ("telemetry", "遥测"), ("clearance", "2 米净空")):
        print(label, json.dumps(result[name], ensure_ascii=False))


def prepare_start(args, env, run_id):
    if args.mode == "live" and not args.allow_live_motion:
        raise LiveError("--mode live 必须显式提供 --allow-live-motion。")
    path = args.bindings if args.bindings is not None else env["HOTEL_A_BINDINGS_PATH"]
    if args.mode == "live":
        if not path:
            raise LiveError("--mode live 必须提供 --bindings 或 HOTEL_A_BINDINGS_PATH。")
        try:
            _, goals = nav_executor.validate_bindings(nav_executor.load_bindings(path))
            if any(g["target"]["source"] == "uncalibrated_template" for g in goals.values()):
                raise LiveError("禁止将未标定的 bindings 模板用于 live。")
        except (OSError, ValueError, RecursionError):
            raise LiveError("无法读取或校验 --bindings，请核对 11 个 POI 绑定。") from None
    if not re.fullmatch(r"[!-~]{1,2048}", env["ROBOT_DEVICE_TOKEN"]):
        raise LiveError("缺少或无效的 ROBOT_DEVICE_TOKEN。")
    bridge_client(env)
    hub = args.hub_url if args.hub_url is not None else env["ROBOT_HUB_URL"]
    device = env["ROBOT_DEVICE_ID"]
    from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub.client import endpoint
    try:
        endpoint(hub, device, False)
    except ValueError:
        raise LiveError("请提供有效的 Hub 根地址与设备编号，跨机必须使用 wss://。") from None
    host = ssh_host(args.ssh_host if args.ssh_host is not None else env["HOTEL_HDU_SSH_HOST"])
    if not args.no_remote_bridge:
        remote_dir(env["HOTEL_HDU_REMOTE_DIR"])
        for key in ("HOTEL_HDU_POINTCLOUD_TOPIC", "HOTEL_HDU_ROBOT_FRAME"):
            if not re.fullmatch(r"/?[a-zA-Z0-9_][a-zA-Z0-9_/]*", env[key]):
                raise LiveError("点云话题或机器人坐标系无效。")
    return dict(run_id=run_id, mode=args.mode, allow_live_motion=args.mode == "live",
                ssh_host=host, bridge_url=DEFAULT_URL, hub_url=hub, device_id=device,
                bindings_path=str(Path(path).resolve()) if path else None,
                controller_pid=None, tunnel_pid=None, started_at=now_iso())


def controller_command(state):
    device, mode = state["device_id"], state["mode"]
    journal = HOME / f"live-a-{device.replace(':', '_')}-{mode}.sqlite3"
    command = [sys.executable, "-B", "-m", "modules.module_a_nav.live", "--mode", mode,
               "--hub-url", state["hub_url"], "--device-id", device, "--bridge-url", DEFAULT_URL,
               "--journal", str(journal)]
    if state["allow_live_motion"]:
        command += ["--allow-live-motion", "--bindings", state["bindings_path"]]
    return command


def spawn(command, env, *, detached=False):
    flags = HIDDEN
    if detached and os.name == "nt":
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    return subprocess.Popen(
        command, cwd=ROOT, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, close_fds=True, creationflags=flags,
        start_new_session=detached and os.name != "nt",
    )


def terminate_child(proc):
    # Only a Popen handle created by this supervisor is ever signalled. Never
    # look up or kill a PID from disk, a port owner, an image name or a tree.
    if proc is not None and proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=3)


def stop_requested(state):
    for name, key in (("live-a.stop", "controller_pid"), ("live-a-tunnel.stop", "tunnel_pid")):
        if state[key] is None:
            continue
        marker = read_json(name)
        if marker.get("run_id") != state["run_id"] or marker.get("pid") != state[key]:
            return False
    return state["controller_pid"] is not None


def await_bridge(env, tunnel, state):
    client = bridge_client(env)
    for _ in range(30):
        if tunnel is not None and tunnel.poll() is not None:
            raise LiveError("SSH 隧道已退出，请检查 18739 转发。")
        try:
            data = client.health()
        except BridgeError:
            time.sleep(.2)
            continue
        if data.get("allow_motion") is not state["allow_live_motion"]:
            raise LiveError("桥接运动授权与所选模式不匹配。")
        return
    raise LiveError("HDU 桥接未就绪。")


def _sleep_or_stop(seconds, state, controller):
    deadline = time.monotonic() + max(0.0, seconds)
    while time.monotonic() < deadline:
        if controller.poll() is not None or stop_requested(state):
            return True
        time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
    return controller.poll() is not None or stop_requested(state)


def supervise(args, state, env):
    with acquire_lock() as lock:
        controller = tunnel = None
        started_remote = ready = stopped = False
        if not args.no_tunnel:
            check_forward_port()
        if not args.no_remote_bridge:
            # A previous `stop` may have deliberately left the bridge running.
            # Keep its run ID and PID recoverable if starting a new bridge fails.
            start_remote(lock, state, env)
            started_remote = True
        try:
            write_state(state, "degraded")
            if not args.no_tunnel:
                tunnel = spawn(build_tunnel_command(state["ssh_host"]), child_env())
                state["tunnel_pid"] = tunnel.pid
            await_bridge(env, tunnel, state)
            controller = spawn(controller_command(state), {**child_env(), **env, "PYTHONUTF8": "1"})
            state["controller_pid"] = controller.pid
            time.sleep(.6)
            tunnel_attempts = 0
            tunnel_started_at = time.monotonic()
            tunnel_restored_logged = True
            while controller.poll() is None:
                if not ready and (tunnel is None or tunnel.poll() is None):
                    write_state(state, "running")
                    ready = True
                    log(f"running run={state['run_id']} mode={state['mode']}")
                if stop_requested(state):
                    stopped = True
                    break
                if tunnel is not None:
                    if tunnel.poll() is None:
                        if not tunnel_restored_logged and time.monotonic() - tunnel_started_at >= 10.0:
                            tunnel_attempts = 0
                            tunnel_restored_logged = True
                            log(f"tunnel_restored run={state['run_id']}")
                        elif not tunnel_restored_logged:
                            try:
                                bridge_client(env).health()
                            except BridgeError:
                                pass
                            else:
                                tunnel_restored_logged = True
                                log(f"tunnel_restored run={state['run_id']}")
                    elif getattr(args, "auto_reconnect_tunnel", False):
                        if tunnel_attempts >= TUNNEL_RECONNECT_MAX:
                            break
                        tunnel_attempts += 1
                        delay = min(8.0, float(2 ** min(3, tunnel_attempts - 1)))
                        log(f"tunnel_reconnecting run={state['run_id']} attempt={tunnel_attempts}")
                        if _sleep_or_stop(delay, state, controller):
                            if stop_requested(state):
                                stopped = True
                            break
                        tunnel = spawn(build_tunnel_command(state["ssh_host"]), child_env())
                        state["tunnel_pid"] = tunnel.pid
                        tunnel_started_at = time.monotonic()
                        tunnel_restored_logged = False
                        write_state(state, "running")
                        continue
                    else:
                        break
                time.sleep(.2)
            if not stopped:
                raise LiveError("控制器或 SSH 隧道意外退出。")
        finally:
            try:
                terminate_child(controller)
            finally:
                terminate_child(tunnel)
                if started_remote and not ready:
                    stop_remote(lock, state)
                state.update(controller_pid=None, tunnel_pid=None)
                write_state(state, "stopped" if stopped else "degraded")
                log(f"{state['status']} run={state['run_id']}")
                for name in ("live-a.stop", "live-a-tunnel.stop"):
                    (HOME / name).unlink(missing_ok=True)
    return 0


def start(args, state, env):
    if is_locked():
        raise LiveError("A-Live 已被托管，请勿重复启动。")
    command = [sys.executable, "-B", str(Path(__file__).resolve()), "_supervise",
               state["run_id"], "start", "--mode", args.mode, "--hub-url", state["hub_url"],
               "--ssh-host", state["ssh_host"]]
    if state["bindings_path"]:
        command.extend(["--bindings", state["bindings_path"]])
    if state["allow_live_motion"]:
        command.append("--allow-live-motion")
    if args.no_tunnel:
        command.append("--no-tunnel")
    if args.no_remote_bridge:
        command.append("--no-remote-bridge")
    if getattr(args, "auto_reconnect_tunnel", False):
        command.append("--auto-reconnect-tunnel")
    worker = spawn(command, {**child_env(), **env}, detached=True)
    deadline = time.monotonic() + 90
    while worker.poll() is None and time.monotonic() < deadline:
        current = read_state()
        if current.get("run_id") == state["run_id"] and current.get("status") == "running":
            print(f"A-Live 已启动，模式 {args.mode}，PID {current['controller_pid']}。")
            return 0
        time.sleep(.15)
    if worker.poll() is None:
        raise LiveError("启动超时，请用 status 核对托管状态。")
    raise LiveError("A-Live 启动失败，请查看 runtime/hotelctl/live-a.log。")


def stop(stop_remote_bridge, clear_stale=False):
    state = read_state()
    if not state and not (HOME / "live-a-state.json").exists() and not is_locked():
        print("A-Live 未运行。")
        return
    if not re.fullmatch(r"[0-9a-f]{32}", str(state.get("run_id"))):
        raise LiveError("无法确认 A-Live 归属，拒绝停止。")
    if is_locked():
        if state["status"] != "running":
            raise LiveError("A-Live 尚在启动或退出中，请稍后重试。")
        for name, key in (("live-a.stop", "controller_pid"), ("live-a-tunnel.stop", "tunnel_pid")):
            pid = state[key]
            if type(pid) is int and pid > 1:
                atomic_write(HOME / name, json.dumps({"run_id": state["run_id"], "pid": pid}))
        for _ in range(120):
            if not is_locked():
                break
            time.sleep(.15)
        else:
            raise LiveError("托管进程未确认退出，拒绝按裸 PID 强制停止。")
    with acquire_lock() as lock:
        current = read_state()
        if current.get("run_id") != state["run_id"]:
            raise LiveError("运行实例已变化，拒绝停止。")
        stale = current["status"] == "running" or current["controller_pid"] or current["tunnel_pid"]
        if stale and not clear_stale:
            raise LiveError("托管锁已丢失，拒绝按裸 PID 停止（若确认进程已退出，请改用 stop --clear-stale 清理过期状态）。")
        if stop_remote_bridge:
            stop_remote(lock, current)
        if stale and clear_stale:
            current.update(controller_pid=None, tunnel_pid=None)
            for name in ("live-a.stop", "live-a-tunnel.stop"):
                (HOME / name).unlink(missing_ok=True)
            write_state(current, "stopped")
            log(f"stale_state_cleared run={current['run_id']}")
            print("已清理过期的 A-Live 状态（未触碰任何裸 PID）。")
            return
        write_state(current, "stopped")
    print("A-Live 托管进程已停止。")


def build_parser():
    parser = CLIParser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    init = commands.add_parser("init-env", allow_abbrev=False)
    init.add_argument("--force", action="store_true")
    build = commands.add_parser("build-bridge", allow_abbrev=False)
    build.add_argument("--out-dir", type=Path)
    deploy = commands.add_parser("deploy-bridge", allow_abbrev=False)
    deploy.add_argument("--ssh-host")
    deploy.add_argument("--remote-dir")
    deploy.add_argument("--dry-run", action="store_true")
    hs = commands.add_parser("deploy-head-screen", allow_abbrev=False)
    hs.add_argument("--ssh-host")
    hs.add_argument("--src", type=Path, default=DEFAULT_HEAD_SCREEN_SRC)
    hs.add_argument("--remote-dir", default=DEFAULT_HEAD_SCREEN_REMOTE)
    hs.add_argument("--dry-run", action="store_true")
    launch = commands.add_parser("start", allow_abbrev=False)
    launch.add_argument("--mode", choices=("observe", "live"), default="observe")
    launch.add_argument("--allow-live-motion", action="store_true", help="仅限现场监护且可随时硬件急停")
    launch.add_argument("--bindings")
    launch.add_argument("--ssh-host")
    launch.add_argument("--hub-url")
    launch.add_argument("--no-remote-bridge", action="store_true")
    launch.add_argument("--no-tunnel", action="store_true")
    launch.add_argument("--auto-reconnect-tunnel", action="store_true",
                        help="SSH 隧道异常退出时自动退避重连（仅在控制器仍存活且未请求停止时生效）")
    halt = commands.add_parser("stop", allow_abbrev=False)
    halt.add_argument("--stop-remote-bridge", action="store_true")
    halt.add_argument("--clear-stale", action="store_true",
                      help="当托管锁已丢失且确认进程已退出时，安全清理过期状态文件（不按裸 PID 发信号）")
    info = commands.add_parser("status", allow_abbrev=False)
    info.add_argument("--json", action="store_true")
    probe = commands.add_parser("health", allow_abbrev=False)
    probe.add_argument("--bridge-url", default=DEFAULT_URL)
    probe.add_argument("--json", action="store_true")
    return parser


def main(argv=None, *, worker_run=None):
    args = build_parser().parse_args(argv)
    try:
        if args.action == "init-env":
            init_env(args.force)
        elif args.action == "stop":
            stop(args.stop_remote_bridge, args.clear_stale)
        else:
            env = read_env()
            if args.action == "build-bridge":
                program, digest = build_bridge(args.out_dir)
                print(redact(f"{program} SHA-256 {digest}", env))
            elif args.action == "deploy-bridge":
                deploy_bridge(args, env)
            elif args.action == "deploy-head-screen":
                deploy_head_screen(args, env)
            elif args.action == "start":
                state = prepare_start(args, env, worker_run or uuid4().hex)
                if worker_run:
                    return supervise(args, state, env)
                return start(args, state, env)
            else:
                result = status(env) if args.action == "status" else health(env, args.bridge_url)
                show_report(redact(result, env), args.json)
                return int(result.get("ok") is False)
    except (LiveError, OSError, ValueError, KeyError, TypeError, ImportError, subprocess.SubprocessError) as exc:
        message = str(exc) if isinstance(exc, LiveError) else f"A-Live 操作失败 ({type(exc).__name__})。"
        if worker_run:
            log(message)
        elif getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": message}, ensure_ascii=False))
        else:
            print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    for output in (sys.stdout, sys.stderr):
        if hasattr(output, "reconfigure"):
            output.reconfigure(encoding="utf-8")
    argv = sys.argv[1:]
    if len(argv) >= 3 and argv[0] == "_supervise" and re.fullmatch(r"[0-9a-f]{32}", argv[1]):
        raise SystemExit(main(argv[2:], worker_run=argv[1]))
    raise SystemExit(main(argv))
