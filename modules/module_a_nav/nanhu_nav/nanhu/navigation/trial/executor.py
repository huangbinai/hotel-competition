"""One approved order, one local owner, persistent dispatch history and independent evidence."""

import math
import sqlite3
from collections import deque

from ...aimdk import PncState
from ...observation import Fix, Pose, at_point
from ...telemetry import BMS_TOPIC
from ..agent import ACTIVE, Agent
from ..bridge import A3Port, Reading
from ..hdu.wire import millis
from ..model import require
from .supervision import check_sample
from .transport import PncTransport


class TrialPort(A3Port):
    def __init__(self, plan, feed, evidence, connect, *, clock=millis):
        require(feed.demo is (not plan.live), "现场与样例来源不一致")
        self.plan, self.feed, self.evidence = plan, feed, evidence
        sender = PncTransport(plan, connect, clock=clock)
        super().__init__(sender, None, approved_map=plan.key, now_ms=clock)
        self.last_proof = None
        self.generation = None
        self.terminal = None
        self.fixes = deque(maxlen=64)

    def verify_map(self, doc):
        require(doc == self.plan.doc and self.feed.key == self.key, "已核准地图或任务版本不符")
        self.layout = self.plan.doc
        self.generation = self.feed.generation
        self.fixes.clear()

    def _proof(self):
        proof = self.evidence()
        now = self.now()
        check_sample(proof, now)
        require(self.last_proof is None or proof == self.last_proof or proof["at_ms"] > self.last_proof["at_ms"],
                "现场监督时间倒退")
        require(proof["map_key"] == self.key and proof["order_digest"] == self.plan.digest
                and proof["permitted"] is True and proof["localized"] is True, "未取得同图同单的现场定位和许可")
        require(proof["clearance_m"] >= 2, "两米净空未核实")
        self.last_proof = proof.copy()
        return proof

    def observe(self, layout):
        proof = self._proof()
        with self.feed.lock:
            report = self.feed.report(self.now())
            require(report["map_key"] == self.key and report["generation"] == self.generation
                    and report["map_id"] == layout["map"]["id"] and report["demo"] is (not self.plan.live),
                    "地图变化或信号中断")
            require(not set(report["blockers"]) - {"position.unstable"} and report["position"]
                    and report["estop"] is False and report["action"] == "MotionControlAction_MOTION",
                    "急停、定位、运控或遥测不满足试行条件")
            batteries = [value for value in report["batteries"] if value is not None]
            require(batteries and min(batteries) > layout["energy"]["warn"], "导航试行电量低于接单要求")
            packs = self.feed.frames[BMS_TOPIC]["payload"]["bms_datas"]
            require(all(pack.get("charger_state") == "ChargerNotPulgin"
                        and pack.get("power_supply_status") != "PowerSupplyStatus_CHARGING"
                        for pack in packs), "未确认充电器已断开，禁止试行")
            position = report["position"]
            stamp = self.feed.fixes[-1][0]
            fix = Fix(int(report["map_id"]), stamp,
                      Pose(position["x"], position["y"], math.radians(position["yaw"])),
                      True, proof["stationary"] and report["can_record"])
            require(not self.fixes or fix == self.fixes[-1] or stamp > self.fixes[-1].at_ms, "定位倒序或同帧冲突")
            if not self.fixes or stamp > self.fixes[-1].at_ms:
                self.fixes.append(fix)
            self.sample = Reading({}, fix, self.key, proof["clearance_m"], proof["motion_free"], False)
        return position, batteries

    def require_rest(self):
        self.observe(self.layout)
        self._available()

    def _matches(self, target, earlier, latest, issued):
        points = self.layout["points"]
        poses = {index: Pose(item["x"], item["y"], math.radians(item["yaw"])) for index, item in enumerate(points)}
        match = at_point(poses, earlier, latest, map_id=int(self.layout["map"]["id"]), now_ms=self.now(),
                         issued_ms=issued)
        return match is not None and points[match]["id"] == target

    def verify_home(self):
        with self.feed.lock:
            self.require_rest()
            latest = self.sample.fix
            sample = next(((stamp, pose) for stamp, pose in reversed(self.feed.fixes)
                           if 500 <= latest.at_ms - stamp <= 1500), None)
            require(sample is not None, "缺少归位前后两帧")
            stamp, point = sample
            earlier = Fix(latest.map_id, stamp, Pose(point["x"], point["y"], math.radians(point["yaw"])), True, True)
            require(self._matches(self.layout["home"], earlier, latest, 0), "未唯一确认迎宾原点位置及朝向")

    def navigate(self, point, ticket):
        self.require_rest()
        self.rpc.stage(point, ticket)
        super().navigate(point, ticket)

    def resume(self):
        self.observe(self.layout)
        super().resume()

    def arrived(self, target, ticket):
        require(self.ticket and str(self.ticket.task_id) == ticket and target == self.destination,
                "任务或目标不匹配")
        if self.terminal is None:
            state = self._poll()
            if state in (None, PncState.RUNNING):
                return False
            require(state is PncState.SUCCESS, "无导航成功回执")
            self.terminal = self.now()
            self.fixes.clear()
            return False
        now = self.now()
        require(now - self.terminal <= 4000, "成功回执后未收到独立停稳证据")
        latest = self.sample.fix
        if not latest.stationary or not self.sample.motion_free:
            return False
        earlier = next((fix for fix in reversed(self.fixes) if fix.at_ms > self.terminal and fix.stationary
                        and 500 <= latest.at_ms - fix.at_ms <= 1500), None)
        if earlier is None:
            return False
        require(self._matches(target["id"], earlier, latest, self.terminal), "独立定位未唯一命中本次目标")
        self.rpc.release(ticket)
        self.ticket = self.terminal = None
        return True

    def charge(self, low=False):
        raise ValueError("试行端无充电接口")


class Session:
    def __init__(self, path, plan, port):
        require(port.plan == plan, "试行端未绑定本单")
        self.plan, self.port = plan, port
        self.started = self.finished = False
        self.last = None
        self.agent = Agent(path, port=port, clock=lambda: port.now() / 1000,
                           trial="trial-field" if plan.live else "trial-demo")
        try:
            self.agent.db.execute("""CREATE TABLE IF NOT EXISTS attempts
                (identifier TEXT PRIMARY KEY, digest TEXT UNIQUE, result TEXT NOT NULL)""")
        except BaseException:
            self.agent.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *args):
        try:
            if self.agent.phase in ACTIVE:
                self.agent._hold("试行控制端退出")
        finally:
            self.agent.db.close()

    def unresolved(self):
        row = self.agent.db.execute("SELECT digest FROM attempts WHERE result='open'").fetchone()
        return row[0] if row else None

    def start(self):
        require(not self.started and not self.unresolved() and self.agent.phase == "idle", "试行中或存在待复核任务")
        db = self.agent.db
        require(not db.execute("SELECT 1 FROM attempts WHERE identifier=? OR digest=?",
                               (self.plan.identifier, self.plan.digest)).fetchone(), "本试行单已使用")
        self.agent.publish(self.plan.doc)
        self.port.require_rest()
        with db:
            db.execute("INSERT INTO attempts VALUES (?,?,'open')", (self.plan.identifier, self.plan.digest))
        self.started = True
        self.last = self.port.now()
        self.agent.start("trial")

    def review(self, digest):
        require(not self.started and self.unresolved() == self.plan.digest == digest, "需复核原试行单")
        self.port.verify_map(self.plan.doc)
        self.port.verify_home()
        with self.agent.db:
            self.agent.db.execute("UPDATE attempts SET result='reviewed' WHERE digest=?", (digest,))
            self.agent.db.execute("UPDATE station SET active=0 WHERE id=1 AND owner=?", (self.agent.owner,))
        self.agent._idle("现场人工复核结束，原任务不记成功，不重发")

    def _finish(self):
        if self.started and not self.finished and self.agent.phase == "idle":
            require(self.port.rpc.index == len(self.port.rpc.targets) and self.port.ticket is None,
                    "路线与已确认票据数量不符")
            with self.agent.db:
                self.agent.db.execute("UPDATE attempts SET result='completed' WHERE digest=?", (self.plan.digest,))
            self.finished = True

    def _monitor(self):
        now = self.port.now()
        require(0 <= now - self.last <= 1000, "试行循环中断")
        self.last = now
        if self.agent.phase in ("waiting", "arrival") or (
                self.agent.phase == "paused" and self.agent.previous == "arrival"):
            self.port.require_rest()
            destination = self.port.destination
            expected = Pose(destination["x"], destination["y"], math.radians(destination["yaw"]))
            pose = self.port.sample.fix.pose
            require(expected.distance(pose) <= .4 and expected.angle(pose) <= math.pi / 12, "停靠期间偏离目标")

    def tick(self):
        if self.agent.phase not in ACTIVE:
            return
        try:
            self._monitor()
            self.agent.tick()
            self._finish()
        except (ValueError, OSError, TypeError, KeyError, RuntimeError, sqlite3.Error):
            self.agent._hold("现场监督或会话异常")

    def command(self, action):
        require(action in ("pause", "resume", "cancel") and self.agent.phase in ACTIVE, "试行操作不适用")
        if action != "cancel":
            try:
                self._monitor()
            except (ValueError, OSError, TypeError, KeyError):
                self.agent._hold("试行监督未通过")
                return
            require(self.port.terminal is None, "正在核对终点，仅允许取消")
        self.agent.command(action)
        self._finish()
