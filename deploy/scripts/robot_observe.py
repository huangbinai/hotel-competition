"""Explicit, one-shot, read-only A3U diagnostics. Never used by the offline inventory."""

import argparse
from contextlib import contextmanager, ExitStack
from datetime import datetime
import json
from pathlib import Path
import re
import shlex
import subprocess
import sys
import time


HERE = Path(__file__).resolve().parent
if not __package__:
    sys.path.insert(0, str(HERE.parents[1]))

from hub.observation import summarize
from deploy.scripts.hotelctl import HOME, exclusive


SETUPS = (
    "/opt/ros/jazzy/setup.bash",
    "/agibot/software/v0/entry/env/env.sh",
    "/agibot/software/v0/share/ros2_package/aimrt_protocol_ros2_package/share/ros2_plugin_proto/local_setup.bash",
)
ERRORS = {
    "kit": "机上只读子包指纹不符",
    "before": "未确认被动模式及空告警列表，未采样",
    "window": "消息来源、时效、封装或连续采样不符合要求",
    "decoder": "隔离解码失败，请核对协议库指纹、运行环境及空消息对照",
    "environment": "机上只读环境或回执格式异常",
    "transport": "只读连接失败或超时，未取得有效结果",
    "invalid": "读数不完整或回执无效",
    "busy": "本机已有观测窗口或仍在查询冷却期，未重复连接",
    "viewer": "本机看板构建、打开或保存失败，请核对浏览器和前端依赖",
}


class WindowBusy(Exception):
    pass


@contextmanager
def observation_slot(home):
    # One lock for all aliases. A killed worker must also leave time for the
    # remote timeout and the device's minimum interval before another query.
    with ExitStack() as stack:
        try:
            stack.enter_context(exclusive(home / "observation.lock"))
        except (BlockingIOError, PermissionError) as exc:
            raise WindowBusy from exc
        until = home / "observation.until"
        if until.exists() and time.time() < float(until.read_text(encoding="ascii")):
            raise WindowBusy

        def reserve(seconds=55):
            until.write_text(str(time.time() + seconds), encoding="ascii")

        reserve()
        yield reserve


def ssh_request(alias, *, stream=False):
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,62}", alias):
        raise ValueError("alias")
    setup = " && ".join(f"source {name} </dev/null >/dev/null" for name in SETUPS)
    script = ("unset PYTHONHOME PYTHONPATH; export PYTHONDONTWRITEBYTECODE=1; "
              + setup + " && export ROS_SUPER_CLIENT=1 && exec /usr/bin/python3 -s -B -")
    command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ClearAllForwardings=yes",
               "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no", "-o", "ConnectTimeout=8",
               "-o", "ForwardAgent=no", "-o", "ForwardX11=no", alias,
               "timeout -k 3s 30s bash --noprofile --norc -c " + shlex.quote(script)]
    observer = (HERE / "hdu_window.py").read_text(encoding="utf-8")
    decoder = (HERE / "hdu_aimrt.py").read_text(encoding="utf-8")
    source = observer + f"\nemit({decoder!r}, stream={stream!r})\n"
    return command, source.encode()


def capture(alias):
    command, source = ssh_request(alias)
    proc = subprocess.run(command, input=source, capture_output=True, timeout=45)
    if proc.returncode:
        return {"error": "transport"}
    prefix = b"NANHU_WINDOW "
    lines = [line[len(prefix):] for line in proc.stdout.splitlines() if line.startswith(prefix)]
    if len(lines) != 1 or len(lines[0]) > 65536:
        raise ValueError("response")
    return json.loads(lines[0])


def display(report):
    def span(values, unit):
        if values is None:
            return "未知"
        low, high = values
        return f"{low}{unit}" if low == high else f"{low} 至 {high}{unit}"

    print("A3U 短时只读观测 · 未签收 · 不授权运动")
    if "dashboard" in report:
        print("本机离线回看", report["dashboard"])
    for frame, values in report.get("tf", {}).items():
        print(f"map → {frame}  有效 {values['valid']}/{report['samples']}  来源年龄 {span(values['age_ms'], ' ms')}")
    for stage, label in (("before", "采样前"), ("after", "采样后")):
        if stage in report:
            state = report[stage]
            mode = "PASSIVE / RUNNING" if state["passive_running"] else "被动模式未确认"
            count = state["alerts"] if state["alerts"] is not None else "未知"
            print(f"{label}  {mode}  当前告警数 {count}")
    if "error" in report:
        print(ERRORS[report["error"]])
        return
    for s in report["slots"]:
        direction = {"unknown": "待核", "charging": "充电", "discharging": "放电"}[s["direction"]]
        print(f"数组下标 {s['index']}  电量 {span(s['charge_pct'], '%')}  电流 {span(s['current_ma'], ' mA')}"
              f"  非零电流 {s['current_samples']}/20"
              f"  充电器连接 {s['plug_samples']}/20  充电状态 {s['charging_status_samples']}/20  {direction}")
    print("电池异常位", "观察到异常" if any(s["abnormal_observed"] for s in report["slots"]) else "正常未确认")
    print("急停", "观察到触发" if report["estop_observed"] else "解除未确认")
    if report["issues"]:
        print("需核查", "、".join(report["issues"]))


def main(argv=None):
    parser = argparse.ArgumentParser(description="仅限已授权的 HDU，短时只读采样，无控制功能。", allow_abbrev=False)
    parser.add_argument("--ssh-alias", required=True, help="已核实并预先配置的 SSH 主机别名")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--dashboard", action="store_true", help="打开本机只读看板，单次采集并生成脱敏离线报告")
    args = parser.parse_args(argv)
    started = datetime.now().astimezone().isoformat(timespec="seconds")
    try:
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,62}", args.ssh_alias):
            raise ValueError("alias")
        with observation_slot(HOME) as reserve:
            if args.dashboard:
                from deploy.scripts.observation_dashboard import run
                report = run(ssh_request(args.ssh_alias, stream=True), reserve)
            else:
                report = summarize(capture(args.ssh_alias))
            # A broken channel may outlive local SSH. Only shorten the lease after a valid remote reply.
            if report.get("error") not in ("transport", "invalid"):
                reserve(5.1)
    except WindowBusy:
        report = {**summarize({"error": "invalid"}), "error": "busy"}
    except (OSError, subprocess.SubprocessError):
        report = {**summarize({"error": "transport"}), "error": "viewer" if args.dashboard else "transport"}
    except (TypeError, KeyError, ValueError, RecursionError):
        report = summarize({"error": "invalid"})
    report.update(start=started, end=datetime.now().astimezone().isoformat(timespec="seconds"))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    else:
        display(report)
    return int(bool(report.get("error") or report.get("issues")))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
