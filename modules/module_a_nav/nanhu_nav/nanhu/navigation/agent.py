"""Single-owner route runner. The default port simulates motion and never contacts a device."""

import json
import math
import sqlite3
from copy import deepcopy
from datetime import datetime
from time import monotonic
from uuid import uuid4

from . import model
from .model import require


class Conflict(ValueError):
    pass


CHARGING = ("前往充电区", "确认到桩", "插枪中", "充电中", "拔枪中", "回充完成")
ALERTS = {"critical": "严重低电", "estop": "急停触发", "lost": "定位丢失", "alarm": "硬件告警",
          "wrong": "任务回执不匹配", "charge_fail": "回充失败"}
ACTIVE = {"moving", "arrival", "waiting", "paused", "charging", "pausing", "resuming"}
PORT_ERRORS = (ValueError, OSError, TypeError, KeyError, AttributeError, RuntimeError, ArithmeticError)


def pose(point):
    return {key: point[key] for key in ("x", "y", "yaw")}


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


class Agent:
    def __init__(self, path, *, clock=monotonic, port=None, readonly_editor=False, trial=None):
        require(not (port and readonly_editor), "只读编辑器不能绑定执行接口")
        require(trial is None or port and trial in ("trial-demo", "trial-field"), "试行存档类型无效")
        self.trial = trial
        self.readonly_editor = readonly_editor
        self.clock = clock
        self.port = port
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=.25)
        try:
            self._open()
        except sqlite3.OperationalError as error:
            self.db.close()
            raise Conflict("存档已被占用或无法读写，请检查已有进程与本地目录。") from error
        except BaseException:
            self.db.close()
            raise

    def _open(self):
        self.db.execute("PRAGMA locking_mode=EXCLUSIVE")
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runner (id INTEGER PRIMARY KEY, kind TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS maps (key TEXT PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS station (id INTEGER PRIMARY KEY, version INTEGER, selected TEXT,
                published TEXT, active INTEGER, history TEXT, night TEXT, owner TEXT);
        """)
        self.owner = uuid4().hex
        self.phase = "idle"
        self.index = -1
        self.steps = []
        self.route = self.ticket = self.fault = ""
        self.charge_index = -1
        self.elapsed = self.duration = 0
        self.cue = None
        self.batteries = [86, 92]
        if self.port:
            self.batteries = []
        self.last = self.clock()
        self.token = uuid4().hex
        self.pending = False
        self.run_id = ""
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            kind = self.trial or ("editor" if self.readonly_editor else "adapter" if self.port else "simulator")
            self.db.execute("INSERT OR IGNORE INTO runner VALUES (1, ?)", (kind,))
            require(self.db.execute("SELECT kind FROM runner WHERE id=1").fetchone() == (kind,),
                    "接口验证与模拟控制台必须使用独立存档。")
            row = self.db.execute("SELECT version,selected,published,active,history,night FROM station WHERE id=1").fetchone()
            if row:
                self.version, self.selected, raw, interrupted, events, self.night = row
                self._normalize_keys()
                self.published = model.validate(json.loads(raw)) if raw and not self.trial else None
                self.events = json.loads(events)
                self.db.execute("UPDATE station SET owner=? WHERE id=1", (self.owner,))
            else:
                doc = model.example()
                self.selected = model.fingerprint(doc)
                self.version, self.published, self.events, self.night = 0, None, [], ""
                self.db.execute("INSERT INTO maps VALUES (?,?)", (self.selected, encode(doc)))
                self.db.execute("INSERT INTO station VALUES (1,0,?,NULL,0,'[]','',?)", (self.selected, self.owner))
                interrupted = False
            self.layout = self.published or self.draft()
            self.position = pose(self.point(self.layout["home"]))
            if self.port:
                self.position = {}
            self.key = model.fingerprint(self.layout)
            if interrupted:
                self.phase, self.fault = "hold", "上次任务未结束，请复核后归位"
                self._event("重启隔离，未重新派单", "warning")
            elif self.port and self.published:
                self.port.verify_map(self.layout)
                self._guard()

    def _normalize_keys(self):
        keys = [row[0] for row in self.db.execute("SELECT key FROM maps")]
        known = set(keys)
        for stored in keys:
            canonical = model.fingerprint(self.draft(stored))
            if canonical != stored and canonical not in known:
                self.db.execute("UPDATE maps SET key=? WHERE key=?", (canonical, stored))
                known.add(canonical)
                if self.selected == stored:
                    self.selected = canonical
                    self.db.execute("UPDATE station SET selected=? WHERE id=1", (canonical,))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.db.close()

    def _owner(self):
        if self.db.execute("SELECT owner FROM station WHERE id=1").fetchone() != (self.owner,):
            raise Conflict("已有另一实例接管，请关闭旧实例。")

    def draft(self, key=None):
        row = self.db.execute("SELECT data FROM maps WHERE key=?", (key or self.selected,)).fetchone()
        require(row, "未找到地图存档。")
        return model.validate(json.loads(row[0]))

    def workspace(self, key=None):
        self._owner()
        maps = [{"key": key_id, "name": name, "id": identifier}
                for key_id, name, identifier in self.db.execute(
                    "SELECT key,json_extract(data,'$.map.name'),json_extract(data,'$.map.id') FROM maps ORDER BY rowid")]
        return {"version": self.version, "doc": self.draft(key), "maps": maps, "selected": key or self.selected,
                "status": self.status()}

    def save(self, doc, version):
        model.validate(doc)
        key = model.fingerprint(doc)
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            self._owner()
            if type(version) is not int or version != self.version:
                raise Conflict("配置已被修改，请导出当前草稿后刷新页面。")
            self.db.execute("INSERT INTO maps VALUES (?,?) ON CONFLICT(key) DO UPDATE SET data=excluded.data",
                            (key, encode(doc)))
            self.db.execute("UPDATE station SET version=version+1,selected=? WHERE id=1", (key,))
        self.selected, self.version = key, version + 1
        if not self.published and self.phase == "idle" and self.key != key:
            self._use(doc)
        return {"version": self.version, "selected": key}

    def point(self, identifier):
        return next(point for point in self.layout["points"] if point["id"] == identifier)

    def _use(self, doc):
        self.layout = deepcopy(model.validate(doc))
        key = model.fingerprint(doc)
        if key != self.key and not self.port:
            self.position = pose(self.point(doc["home"]))
        self.key = key

    def _event(self, detail, kind="info"):
        self.token = uuid4().hex
        self.events.insert(0, {"at": datetime.now().strftime("%m-%d %H:%M:%S"), "text": detail,
                               "kind": kind, "run": self.run_id, "ticket": self.ticket})
        del self.events[120:]
        with self.db:
            result = self.db.execute("UPDATE station SET active=?,history=?,night=? WHERE id=1 AND owner=?",
                                     (self.phase != "idle", encode(self.events), self.night, self.owner))
            if not result.rowcount:
                raise Conflict("已有另一实例接管。")

    def publish(self, doc):
        require(not self.readonly_editor, "只读编辑器不能发布执行配置")
        require(self.phase == "idle", "请先结束任务或处理告警。")
        self._owner()
        model.validate(doc)
        if self.port:
            self.port.verify_map(doc)
            observed = self.port.observe(doc)
            require(min(observed[1]) > doc["energy"]["critical"], "电量不足，发布已阻止。")
            self.position, self.batteries = observed
        with self.db:
            self.db.execute("UPDATE station SET published=? WHERE id=1 AND owner=?", (encode(doc), self.owner))
        self._use(doc)
        self.published = self.layout
        self._event("已发布「" + doc["map"]["name"] + "」，等待启动")

    def status(self):
        target = self.point(self.steps[self.index]["point"]) if 0 <= self.index < len(self.steps) else None
        following = self.point(self.steps[self.index + 1]["point"]) if 0 <= self.index + 1 < len(self.steps) else None
        progress = min(1, self.elapsed / self.duration) if not self.port and self.duration and self.phase == "moving" else 0
        return {"simulation": self.port is None, "motion_authorized": False, "token": self.token,
                "phase": self.phase, "fault": self.fault, "position": self.position.copy(), "target": target,
                "next": following["name"] if following else "",
                "index": self.index, "total": len(self.steps), "route": self.route, "ticket": self.ticket,
                "published": bool(self.published), "mapKey": self.key, "batteries": self.batteries.copy(),
                "progress": round(progress, 4), "pending": self.pending, "cue": self.cue,
                "charge": CHARGING[self.charge_index] if self.phase == "charging" else "",
                "remaining": max(0, math.ceil(self.duration - self.elapsed)), "events": self.events[:40]}

    def _guard(self):
        self._owner()
        if self.port:
            self.position, self.batteries = self.port.observe(self.layout)
        require(min(self.batteries) > self.layout["energy"]["critical"], "电量不足")

    def start(self, route_id, single=None, station=-1):
        require(self.phase == "idle" and self.published is not None, "需先发布配置并确认空闲。")
        self._owner()
        self._guard()
        require(min(self.batteries) > self.layout["energy"]["warn"], "低电预警期间不接新单。")
        route = next((row for row in self.layout["routes"] if row["id"] == route_id), None)
        require(route is not None, "路线不存在。")
        require(type(station) is int and station >= -1, "站序错误。")
        if single is not None:
            require(any(item["id"] == single for item in self.layout["points"]), "点位不存在。")
            if station >= 0:
                require(station < len(route["stops"]) and route["stops"][station]["point"] == single, "站点不匹配。")
                steps = [route["stops"][station]]
            else:
                steps = [next((item for item in route["stops"] if item["point"] == single), model.stop(single))]
            name = "单点 · " + self.point(single)["name"]
        else:
            steps, name = route["stops"], route["name"]
        require(steps, "请先添加站点。")
        self._begin(name, steps)

    def _begin(self, name, steps):
        if self.port:
            self.port.prepare(steps)
        self.steps, self.index, self.route = steps, -1, name
        self.run_id = uuid4().hex[:12]
        self.last = self.clock()
        self._attempt(self._next)

    def _attempt(self, operation):
        try:
            operation()
        except Conflict:
            raise
        except PORT_ERRORS:
            if not self.port:
                raise
            self._hold("机端操作结果未确认")

    def _emit(self, key):
        cue = self.steps[self.index][key]
        self.cue = None
        if not any(cue.values()):
            return
        self.cue = {**cue, "id": uuid4().hex, "when": key}
        if self.port:
            self.port.play(self.cue)
        self._event(("途中" if key == "travel" else "到达") + " · " +
                    " / ".join(value for value in (cue["text"] or cue["media"], cue["face"], cue["gesture"]) if value))

    def _next(self):
        self.index += 1
        self.cue = None
        if self.index == len(self.steps):
            self._idle("路线完成 · " + self.route)
            if self.pending:
                self._charge()
            return
        self._guard()
        target = self.point(self.steps[self.index]["point"])
        self.phase, self.elapsed = "moving", 0
        self.origin = self.position.copy()
        self.duration = max(1.2, min(9, math.hypot(target["x"] - self.origin["x"], target["y"] - self.origin["y"]) / 2.8))
        self.ticket = str(uuid4().int >> 64 or 1)
        self._event(f"前往 {target['name']} · 第 {self.index + 1} 站")
        if self.port:
            self.port.navigate(target, self.ticket)
        self._emit("travel")

    def _idle(self, message):
        self.phase = "idle"
        self._event(message)
        self.index, self.steps, self.ticket, self.cue = -1, [], "", None
        self.run_id = self.route = self.fault = ""
        self.duration = self.elapsed = 0

    def _hold(self, message):
        if self.port and self.phase in ACTIVE:
            try:
                self.port.interrupt()
                message += "，停稳未确认"
            except PORT_ERRORS:
                message += "，中止结果未确认"
        self.phase, self.fault, self.cue = "hold", message, None
        self._event(message + " · 等待人工复核", "warning")

    def command(self, action, value=None):
        require(not self.readonly_editor, "只读编辑器不能执行指令")
        self._owner()
        if action == "pause":
            require(self.phase in ("moving", "arrival"), "当前不可暂停。")
            if self.port and self.phase == "moving":
                self.phase = "pausing"
                self._event("已申请暂停，等待状态确认")
                self._attempt(self.port.pause)
                return
            self.previous, self.phase = self.phase, "paused"
            self._event("已暂停")
        elif action == "resume":
            require(self.phase in ("waiting", "paused"), "当前不可继续。")
            self._guard()
            self.last = self.clock()
            if self.phase == "waiting":
                self._attempt(self._next)
            else:
                if self.port and self.previous == "moving":
                    self.phase = "resuming"
                    self._event("已申请继续，等待状态确认")
                    self._attempt(self.port.resume)
                    return
                self.phase = self.previous
                self._event("继续执行")
        elif action == "cancel":
            require(self.phase in ACTIVE, "当前没有执行中的任务。")
            if self.port:
                self._hold("已申请取消，请核实终止和停稳")
            elif min(self.batteries) <= self.layout["energy"]["warn"]:
                self._hold("低电期间已取消，需复核剩余电量")
            else:
                self._idle("已取消，未记为到达")
                self.pending = False
        elif action == "home":
            require(self.phase == "idle" and self.published, "请先结束当前任务并发布。")
            self._guard()
            self._begin("返回迎宾原点", [model.stop(self.layout["home"])])
        elif action == "charge":
            require(self.phase == "idle" and self.published, "请先结束当前任务并发布。")
            self._attempt(self._charge)
        elif self.port:
            raise ValueError("现场异常需由机端复核。")
        elif action == "review":
            require(self.phase == "hold", "当前没有待复核事项。")
            self.position = pose(self.point(self.layout["home"]))
            self.batteries, self.pending = [86, 92], False
            self._idle("模拟人工确认归位并恢复电量，未计入成功")
        elif action == "pose":
            require(self.phase == "idle" and type(value) is dict and model.inside(self.layout["map"], value),
                    "只能在空闲时设置图内模拟位置。")
            self.position = pose(value)
            self._event("已调整模拟机器人位置")
        elif action in ALERTS:
            require(self.phase != "hold", "请先处理原有告警。")
            if action == "critical":
                self.batteries[0] = self.layout["energy"]["critical"]
            self._hold(ALERTS[action])
        elif action in ("warning", "night"):
            require(self.phase not in ("charging", "hold") and self.published, "当前无法模拟回充触发。")
            if action == "warning":
                self.batteries[0] = self.layout["energy"]["warn"]
            self._request_charge("低电预警" if action == "warning" else "夜间时段")
        else:
            raise ValueError("未知操作。")

    def _request_charge(self, reason):
        self.pending = True
        self._event(reason + " · 停接新单，当前引导结束后回充", "warning")
        if self.phase == "idle":
            self._charge()

    def _charge(self):
        require(not self.trial, "导航试行期间禁止回充")
        self._guard()
        self.pending = False
        if not self.layout["dock"]:
            self._hold("未配置充电等待点")
            return
        self.phase, self.charge_index, self.elapsed = "charging", 0, 0
        self.last, self.run_id = self.clock(), uuid4().hex[:12]
        self._event("回充 · " + CHARGING[0])
        if self.port:
            self.port.charge(low=min(self.batteries) <= self.layout["energy"]["warn"])

    def _charging(self):
        if self.port:
            self._guard()
            previous = self.charge_index
            self.charge_index, finished = self.port.charging()
            if previous != self.charge_index:
                self._event("回充 · " + CHARGING[self.charge_index])
            if not finished:
                return
            require(min(self.batteries) == 100, "电池充满状态未确认")
        elif self.elapsed >= 2:
            self.elapsed = 0
            self.charge_index += 1
            if self.charge_index == 1:
                self.position = pose(self.point(self.layout["dock"]))
            if self.charge_index == 4:
                self.batteries = [100, 100]
            if self.charge_index < len(CHARGING):
                self._event("回充 · " + CHARGING[self.charge_index])
                return
        else:
            return
        self._idle("回充流程已完成")
        if self.layout["energy"]["autoReturn"]:
            self.command("home")

    def _advance(self, now):
        step = self.steps[self.index]
        if self.phase == "moving":
            target = self.point(step["point"])
            if self.port:
                if not self.port.arrived(target, self.ticket):
                    return
            else:
                ratio = min(1, self.elapsed / self.duration)
                self.position = {key: start + (target[key] - start) * ratio for key, start in self.origin.items()}
                if ratio < 1:
                    return
            self.phase, self.elapsed = "arrival", 0
            self._event("到达 · " + target["name"], "success")
            self._emit("arrival")
            cue = step["arrival"]
            speech = max(1, len(cue["text"]) / 5) if cue["text"] or cue["media"] else 0
            self.duration = step["wait"] + (0 if self.port else max(
                speech if step["afterSpeech"] else 0, 2 if cue["gesture"] else 0))
        elif self.phase == "arrival":
            if self.port and not self.port.ready(step["afterSpeech"]):
                self.elapsed = 0
                return
            if self.elapsed >= self.duration:
                if step["manual"]:
                    self.phase = "waiting"
                    self._event("等待人工确认")
                else:
                    self._next()

    def tick(self, wall=None):
        now = self.clock()
        if self.phase in ("moving", "arrival", "charging"):
            self.elapsed += max(0, now - self.last)
        self.last = now
        if self.phase == "hold" or not self.published:
            return
        self._owner()
        energy = self.layout["energy"]
        wall = wall or datetime.now()
        try:
            if self.phase == "charging":
                self._charging()
                return
            self._guard()
            if self.port and self.phase == "paused" and self.previous == "moving":
                self.port.check_paused()
            if self.phase in ("pausing", "resuming"):
                paused = self.phase == "pausing"
                if self.port.confirmed(paused):
                    self.previous = "moving"
                    self.phase = "paused" if paused else "moving"
                    self._event("已确认暂停" if paused else "已确认继续")
                return
            if not self.pending and min(self.batteries) <= energy["warn"]:
                self._request_charge("低电预警")
            if energy["night"] and wall.strftime("%H:%M") == energy["clock"] and self.night != str(wall.date()):
                self.night = str(wall.date())
                if not self.pending and self.phase != "charging":
                    self._request_charge("夜间时段")
            if self.phase in ("moving", "arrival"):
                self._advance(now)
        except Conflict:
            raise
        except PORT_ERRORS:
            self._hold("关键观测或任务回执异常")
