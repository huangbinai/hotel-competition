"""Single-owner A module for robot_ws_protocol v1.0."""

from collections import deque
from time import monotonic

from ..model import catalog, number, require, text
from .backend import Observer, Simulation
from .journal import Journal, digest
from .protocol import PHASES, PROGRAM, envelope, identifier, timestamp, valid_frame, validate


class Controller:
    def __init__(self, device, path, backend, *, clock=monotonic):
        require(identifier(device), "设备编号无效")
        self.device, self.backend, self.clock = device, backend, clock
        self.journal = Journal(path, device, backend.simulation)
        self.pending = self.journal.pending
        self.sent = self.journal.sent
        self.pongs = deque(maxlen=256)
        self.server_time = None
        self.last_pong = None
        self.nav = self.action = self.escort = None
        self.catalog = {row["poi_id"] for row in catalog()["pois"]}
        if backend.simulation and self.journal.stopped():
            backend.emergency()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        try:
            self.disconnected()
        finally:
            self.journal.db.close()
            self.backend.close()

    def connected(self):
        if self.last_pong is not None:
            # A replacement connection cannot inherit work from the previous session.
            self.disconnected()
        self.last_pong = self.clock()
        self.server_time = None

    def disconnected(self):
        self.last_pong = None
        if not (self.nav or self.action or self.escort):
            return
        with self.journal.db:
            if self.nav:
                self.backend.stop_remote_navigation()
                self._navigation("CANCELLED", "HUB_DISCONNECTED", terminal=True)
            if self.escort:
                self._end_escort("HUB_DISCONNECTED")
            if self.action:
                self._end_action("ABORTED", "HUB_DISCONNECTED")

    def watchdog(self):
        if self.last_pong is not None and self.clock() - self.last_pong >= 5:
            self.disconnected()
        return self.last_pong is not None

    def heartbeat(self):
        data = self.backend.snapshot()
        if self.nav:
            data["current_task_id"] = self.nav["task_id"]
        if self.action:
            data["active_mode"] = "CHECKIN_GUIDE" if self.action["kind"] == "checkin_gesture" else "PROGRAM_PERFORMING"
        if self.escort and data["active_mode"] == "IDLE":
            data.update(active_mode="ELEVATOR_ESCORT", current_task_id=self.escort["task_id"])
        return envelope(self.device, "robot.heartbeat", data)

    def ack(self, cmd, reason):
        return envelope(self.device, "cmd.ack", dict(cmd_id=cmd, accepted=reason is None, reject_reason=reason))

    def receive(self, frame):
        if not valid_frame(self.device, frame) or not self.watchdog():
            return None
        kind, data = frame["type"], frame["payload"]
        if kind == "hub.pong":
            try:
                server_time = timestamp(data.get("server_time"))
            except (ValueError, OverflowError):
                return None
            if frame["msg_id"] not in self.pongs and (self.server_time is None or server_time > self.server_time):
                self.server_time = server_time
                self.last_pong = self.clock()
                self.pongs.append(frame["msg_id"])
            return None
        if not kind.startswith("cmd."):
            return None
        kind = kind[4:]
        cmd = data.get("cmd_id")
        if not identifier(cmd):
            return self.ack(None, "INVALID_CMD_ID")
        try:
            signature = digest(kind, data)
        except (ValueError, RecursionError):
            return self.ack(cmd, "INVALID_PAYLOAD")
        with self.journal.db:
            known = self.journal.lookup(cmd)
            if known:
                previous, reason, last, active = known
                if previous != signature:
                    return self.ack(cmd, "CMD_ID_CONFLICT")
                if last and not active:
                    self.journal.queue(last)
                return self.ack(cmd, reason)
            reason = validate(kind, data)
            clearance = None
            if not reason:
                if kind == "sync_floor_whitelist":
                    reason = self.journal.sync(data)
                elif kind in ("check_clearance_2m", "play_dance"):
                    clearance = self._clearance(data)
                    if kind == "play_dance" or clearance["min_obstacle_m"] is None:
                        reason = clearance["reason"]
                if not reason and kind not in ("sync_floor_whitelist", "check_clearance_2m", "check_floor_access", "display_head_screen"):
                    reason = self._check(kind, data)
            task = data["task_id"] if kind == "goto_poi" and not reason else None
            self.journal.record(cmd, signature, reason, task)
            if clearance:
                self.journal.emit("safety.clearance_2m_result", clearance, cmd)
            if not reason:
                self._execute(kind, data)
            return self.ack(cmd, reason)

    def _check(self, kind, data):
        if not self.backend.simulation:
            return "OBSERVE_ONLY"
        if kind == "estop":
            return None
        if kind == "cancel_task":
            if self.escort and self.escort["task_id"] == data["task_id"]:
                return None
            if not self.nav or self.nav["task_id"] != data["task_id"]:
                return "TASK_NOT_ACTIVE"
            if self.backend.agent.phase == "charging":
                return "RECHARGE_PROTECTED"
            return None
        if kind == "goto_poi":
            if self.journal.known_task(data["task_id"]):
                return "TASK_ID_CONFLICT"
            name = data["poi_id"]
            if name not in self.catalog:
                return "UNKNOWN_POI"
            bindings = self.backend.bindings
            if name not in bindings or data["auto_return_origin"] and "welcome_origin" not in bindings:
                return "POI_UNBOUND"
        if self.nav or self.action or self.escort:
            return "BUSY"
        reason = self.backend.ready()
        if not reason and kind == "play_action":
            # All gestures can sweep outside the standing footprint. Keep this check local.
            return self._clearance(data)["reason"]
        return reason

    def _clearance(self, data):
        try:
            distance = self.backend.measure() if self.backend.simulation else None
        except Exception:
            # A failing measurement provider must not bypass admission or leave a dance running.
            distance = None
        if not number(distance) or distance < 0:
            distance, reason = None, "CLEARANCE_UNAVAILABLE"
        else:
            reason = None if distance >= 2 else "CLEARANCE_BLOCKED"
        return dict(cmd_id=data["cmd_id"], program_id=data["program_id"], clearance_ok=reason is None,
                    min_obstacle_m=distance, reason=reason)

    def _execute(self, kind, data):
        if kind == "display_head_screen":
            return
        if kind == "check_floor_access":
            task = data["task_id"]
            role = data["role"]
            floor = data["target_floor"]
            policy = self.journal.policy()
            allowed = floor in policy.get(role + "_floors", [])
            role_label = "员工" if role == "staff" else "宾客"
            if allowed:
                self.journal.escort_status(dict(
                    task_id=task, role=role, target_floor=floor, phase="ARRIVED_FLOOR",
                    detail=f"{floor}F 在{role_label}白名单内，本机权限核验放行（未启用物理梯控）",
                ))
            else:
                prompt = "该楼层未授权，请联系前台。"
                self.journal.escort_status(dict(
                    task_id=task, role=role, target_floor=floor, phase="WHITELIST_BLOCKED",
                    detail=prompt,
                ))
                if self.backend.simulation:
                    self.backend.prompt(prompt)
        elif kind == "goto_poi":
            self.nav = dict(task_id=data["task_id"], poi_id=data["poi_id"], cmd_id=data["cmd_id"],
                            started=self.clock(), run=self.backend.navigate(data), ticket=self.backend.agent.ticket,
                            arrived=False, auto=data["auto_return_origin"] and data["poi_id"] != "welcome_origin")
            self._navigation("STARTED")
        elif kind == "cancel_task":
            if self.escort:
                self._end_escort("HUB_CANCELLED")
                return
            self.backend.agent.command("cancel")
            self._navigation("CANCELLED", "HUB_CANCELLED", terminal=True)
        elif kind == "estop":
            self.journal.latch()
            self.backend.emergency()
            if self.action:
                self._end_action("ABORTED", "ESTOP")
            if self.nav:
                self._navigation("FAILED", "ESTOP", terminal=True)
            if self.escort:
                self._end_escort("ESTOP")
        elif kind in PROGRAM:
            checkin = kind == "checkin_gesture"
            self.backend.play(kind, data)
            self.action = dict(cmd_id=data["cmd_id"], kind=kind,
                               program_id=data["session_id"] if checkin else data["program_id"],
                               item_index=0 if checkin else data["item_index"])
            self._progress("STARTED", None)

    def _progress(self, status, error):
        data = {key: self.action[key] for key in ("cmd_id", "program_id", "item_index")}
        self.journal.emit("action.progress", dict(data, status=status, error=error),
                          data["cmd_id"], active=status == "STARTED")

    def _end_action(self, status, reason):
        self.backend.stop_performance()
        self._progress(status, reason)
        self.action = None

    def _navigation(self, status, reason=None, terminal=False):
        job = self.nav
        data = dict(task_id=job["task_id"], poi_id=job["poi_id"], status=status, reason=reason,
                    elapsed_ms=int((self.clock() - job["started"]) * 1000))
        self.journal.emit("nav.status", data, job["cmd_id"], active=not terminal)
        if terminal:
            self.nav = None

    def obstacle(self, run, blocked):
        if not self.nav or run != self.nav["run"] or type(blocked) is not bool:
            return False
        agent = self.backend.agent
        if agent.run_id != run or agent.ticket != self.nav["ticket"]:
            return False
        if blocked and agent.phase == "moving":
            agent.command("pause")
            with self.journal.db:
                self._navigation("AVOIDING_OBSTACLE")
            return True
        if not blocked and agent.phase == "paused" and self.watchdog():
            agent.command("resume")
            return True
        return False

    def _advance_navigation(self):
        agent, job = self.backend.agent, self.nav
        if agent.phase == "hold":
            self._navigation("FAILED", "NAVIGATION_INTERRUPTED", terminal=True)
        elif job["arrived"] and job["auto"] and agent.phase == "moving":
            if agent.steps[agent.index]["point"] != self.backend.bindings["welcome_origin"]:
                agent._hold("返程目标不符")
                self._navigation("FAILED", "RETURN_MISMATCH", terminal=True)
                return
            job.update(poi_id="welcome_origin", run=agent.run_id, ticket=agent.ticket, arrived=False, auto=False)
            self._navigation("RETURNING_ORIGIN")
        elif job["run"] != agent.run_id or job["ticket"] != agent.ticket:
            agent._hold("任务回执不匹配")
            self._navigation("FAILED", "TICKET_MISMATCH", terminal=True)
        elif agent.phase == "charging":
            if agent.charge_index >= 1 and not job["arrived"]:
                job["arrived"] = True
                self._navigation("ARRIVED", terminal=not job["auto"])
        elif agent.phase == "arrival" and not job["arrived"]:
            job["arrived"] = True
            self._navigation("ARRIVED", terminal=not job["auto"])

    def tick(self):
        self.watchdog()
        if not self.backend.simulation:
            return
        with self.journal.db:
            self.backend.tick()
            if self.escort and self.backend.agent.phase != "idle":
                self._end_escort("LOCAL_PROTECTION")
            if self.nav:
                self._advance_navigation()
            if self.action:
                # The last tick must still be clear before the timer can complete a dance.
                if self.action["kind"] == "play_dance":
                    reason = self._clearance(self.action)["reason"]
                    if reason:
                        self._end_action("ABORTED", reason)
                        return
                if self.backend.agent.phase != "idle":
                    self._end_action("FAILED", "LOCAL_PROTECTION")
                elif self.clock() >= self.backend.ends_at:
                    self._end_action("COMPLETED", None)

    def _end_escort(self, reason):
        self.journal.escort_status(dict(self.escort, phase="FAILED", detail=reason))
        self.escort = None

    def elevator(self, task, role, floor, phase, detail=""):
        require(identifier(task) and phase in PHASES and (detail == "" or text(detail, 500)), "梯控状态无效")
        if not self.watchdog() or (self.escort and self.escort["task_id"] != task):
            return False
        if self.backend.simulation and (self.nav or self.action or self.backend.ready()):
            return False
        matches = self.journal.escort_allowed(task, role, floor)
        if not self.escort and not matches:
            # Late callbacks for a closed escort must not create another terminal event.
            return False
        policy = self.journal.policy()
        valid_floor = type(floor) is int and abs(floor) <= 10000
        allowed = (role in ("guest", "staff") and valid_floor and matches
                   and floor in policy.get(role + "_floors", []) and phase != "WHITELIST_BLOCKED")
        if not allowed:
            phase, detail = "WHITELIST_BLOCKED", "该楼层未授权，请联系前台。"
            if self.backend.simulation:
                self.backend.prompt(detail)
        data = dict(task_id=task, role=role if role in ("guest", "staff") else None,
                    target_floor=floor if valid_floor else None, phase=phase, detail=detail)
        self.escort = data if allowed and phase not in ("EXITING_RETURNING", "FAILED") else None
        with self.journal.db:
            self.journal.escort_status(data)
        return allowed
