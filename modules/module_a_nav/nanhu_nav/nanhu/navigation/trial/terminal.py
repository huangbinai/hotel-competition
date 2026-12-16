"""Attended HDU console. Only the explicitly approved local terminal may initiate a trial."""

import os
import select
import signal
import socket
import stat
import sys
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path

from ..hdu.ros import doctor
from ..hdu.station import PORT, sampling
from ..hdu.wire import millis, parse
from ..model import require
from .executor import Session, TrialPort


def read_proof(path):
    require(path.is_absolute(), "现场监督源必须使用绝对路径")
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        info = os.fstat(descriptor)
        require(stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o077
                and 0 < info.st_size <= 4096, "现场监督文件的所有者、权限、类型或长度不符合要求")
        raw = os.read(descriptor, 4097)
        require(len(raw) == info.st_size, "现场监督数据发生变化")
        return parse(raw)
    finally:
        os.close(descriptor)


def receive(timeout):
    if not select.select([sys.stdin], [], [], timeout)[0]:
        return ""
    raw = os.read(sys.stdin.fileno(), 256)
    if not raw:
        return None
    require(raw.count(b"\n") == 1 and raw.endswith(b"\n") and len(raw) < 256, "每次仅允许输入一条完整命令")
    return raw.decode("ascii").strip()


def display(text):
    print(text, flush=True)


def interact(session, read=receive, show=display, *, review=False):
    agent, plan = session.agent, session.plan
    key = plan.identifier[:8]
    if review:
        require(session.unresolved() == plan.digest, "没有匹配的未结试行单")
        show(f"须由现场人员核实终止、停稳与归位。仅结案、不续跑。确认后输入 review {key}")
    else:
        require(not session.unresolved() and agent.phase == "idle", "存在未结任务，禁止新派单")
        show(f"现场人员核对目标、避障、净空、急停及监护后，输入 start {key}。输入 cancel 退出。")
    deadline = session.port.now() + 30000
    while session.port.now() <= deadline:
        line = read(.1)
        if line in (None, "cancel"):
            return 1
        if not line:
            continue
        if review:
            require(line == "review " + key, "复核命令不匹配")
            session.review(plan.digest)
            show("已人工结案，未计为导航成功。")
            return 0
        require(line == "start " + key, "启动命令不匹配")
        session.start()
        break
    require(session.started, "启动确认超时")
    previous = None
    while not session.finished and agent.phase != "hold":
        verifying = session.port.terminal is not None
        marker = (agent.token, verifying)
        if previous != marker:
            previous = marker
            info = agent.status()
            phase = "等待两帧停稳定位" if verifying else info["phase"]
            show(f"{info['index'] + 1}/{info['total']} {info['target']['name']} · {phase} · 票号 {info['ticket']}")
            if verifying:
                show("正在核对终点，尚未确认到达。仅可输入 cancel 取消")
            elif agent.phase in ("waiting", "paused"):
                show(f"核实后输入 resume {agent.token[:8]} 继续，或输入 cancel 取消")
            elif agent.phase in ("moving", "arrival"):
                show("输入 pause 暂停，或输入 cancel 取消")
        line = read(.1)
        if line in ("cancel", None):
            session.command("cancel")
        elif line == "pause" and agent.phase in ("moving", "arrival") and session.port.terminal is None:
            session.command("pause")
        elif line == "resume " + agent.token[:8] and agent.phase in ("waiting", "paused"):
            session.command("resume")
        elif line:
            show("当前阶段不接受该命令，未执行。")
        session.tick()
    if session.finished:
        show("全部指定站次已核验完成。")
        return 0
    show(agent.fault + "。请现场核实本体，软件状态不能证明停稳。")
    return 1


def interrupted(signum, frame):
    raise KeyboardInterrupt


@contextmanager
def observe_order(plan, safety, *, verified_trial_pelvis=False):
    require(sys.stdin.isatty() and sys.stdout.isatty(), "必须使用有人值守的交互终端")
    require(doctor()["passed"], "HDU 运行环境未通过检查")
    require(plan.live, "演练单禁止下发")
    with socket.socket() as reserve:
        reserve.bind(("127.0.0.1", PORT))

        def read():
            return read_proof(safety)

        require(read().get("order_digest") == plan.digest, "现场监督源未绑定本单")
        with sampling(demo=False, verified_trial_pelvis=verified_trial_pelvis) as (feed, stop):
            deadline = millis() + 30000
            while millis() < deadline:
                state = feed.report(millis())
                if state["can_record"]:
                    break
                stop.wait(.2)
            else:
                raise ValueError("30 秒内没有取得稳定的同图读数，请退回只读首检")
            yield feed, read, stop.wait


def check_window(plan, feed, read, wait, *, clock=millis):
    def disabled(*args, **kwargs):
        raise ValueError("预检禁止调用导航接口")

    observer = TrialPort(plan, feed, read, disabled, clock=clock)
    observer.verify_map(plan.doc)
    for _ in range(20):
        started = clock()
        wait(.25)
        require(200 <= clock() - started <= 1000, "预检采样中断")
        observer.require_rest()
    return {"passed": True, "samples": 20, "motion_authorized": False}


def precheck(plan, safety, *, verified_trial_pelvis=False):
    with observe_order(plan, safety, verified_trial_pelvis=verified_trial_pelvis) as (feed, read, wait):
        return check_window(plan, feed, read, wait)


def run_field(plan, safety, review, *, verified_trial_pelvis=False):
    with observe_order(plan, safety, verified_trial_pelvis=verified_trial_pelvis) as (feed, read, wait):
        signal.signal(signal.SIGTERM, interrupted)
        signal.signal(signal.SIGHUP, interrupted)
        check_window(plan, feed, read, wait)
        directory = Path("/agibot/data/home/nanhu-navigation")
        directory.mkdir(mode=0o700, exist_ok=True)
        identity = directory.lstat()
        require(stat.S_ISDIR(identity.st_mode) and identity.st_uid == os.geteuid()
                and not identity.st_mode & 0o077, "试行日志目录需要当前用户独占")
        database = directory / "trials.sqlite"
        require(not database.is_symlink(), "试行日志路径不正确")
        port = TrialPort(plan, feed, read, HTTPConnection)
        port.verify_map(plan.doc)
        port.require_rest()
        with Session(database, plan, port) as session:
            return interact(session, review=review)
