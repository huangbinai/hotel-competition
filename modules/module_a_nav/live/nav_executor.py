"""Single-owner PNC legs. Only local bindings can supply an HDU target or RPC body.

Binding JSON: {"map_id": ..., "pois": {"welcome_origin": {
    "target": {"source": ..., "id": ..., "x": ..., "y": ..., "yaw": ...},
    "path": ".../PlanningNaviToGoal", "payload": {...}}, ...}}.
The path and payload pair can be omitted for a bridge that builds requests from target.
"""

from __future__ import annotations

import json
import math
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Any

from ..nanhu_nav.nanhu.aimdk import PncState
from .bridge_client import BridgeError, error_code, finite
from .interfaces import BridgeClientProtocol

CATALOG = Path(__file__).resolve().parents[3] / "contracts" / "poi_catalog.json"
ORIGIN = "welcome_origin"
POI_IDS = frozenset((
    ORIGIN, "front_desk", "self_checkin", "elevator", "restroom",
    "luggage", "restaurant", "ballroom", "charging_station",
))


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate binding key")
        result[key] = value
    return result


def load_bindings(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"), object_pairs_hook=_unique)


def _valid_id(value) -> bool:
    return type(value) is int or (isinstance(value, str) and bool(value.strip()))


def validate_bindings(bindings: dict, catalog_path: Path = CATALOG) -> tuple[Any, dict]:
    rows = json.loads(Path(catalog_path).read_text(encoding="utf-8"))["pois"]
    if (len(rows) != 9 or {row["poi_id"] for row in rows} != POI_IDS
            or any(row.get("is_origin") is not (row["poi_id"] == ORIGIN) for row in rows)):
        raise ValueError("INVALID_POI_CATALOG")
    if not isinstance(bindings, dict) or not _valid_id(bindings.get("map_id")):
        raise ValueError("INVALID_MAP_ID")
    map_id, pois = bindings["map_id"], bindings.get("pois")
    if not isinstance(pois, dict) or set(pois) != POI_IDS:
        raise ValueError("POI_UNBOUND")
    goals = {}
    for name, entry in pois.items():
        if (not isinstance(entry, dict) or entry.get("map_id", map_id) != map_id
                or entry.get("floor", "1F") != "1F"):
            raise ValueError(f"MAP_MISMATCH: {name}")
        target = entry.get("target", entry)
        if (not isinstance(target, dict) or not _valid_id(target.get("id"))
                or not isinstance(target.get("source"), str) or not target["source"].strip()
                or not all(finite(target.get(k)) for k in ("x", "y", "yaw"))
                or target.get("map_id", map_id) != map_id or target.get("floor", "1F") != "1F"):
            raise ValueError(f"INVALID_TARGET: {name}")
        goal = {"map_id": map_id, "target": {k: target[k] for k in ("source", "id", "x", "y", "yaw")}}
        if "path" in entry or "payload" in entry:
            path, body = entry.get("path"), entry.get("payload")
            if (not isinstance(path, str) or path.rsplit("/", 1)[-1] not in
                    ("PlanningNaviToGoal", "PlanningNaviToPose2D")
                    or "://" in path or ".." in path or not isinstance(body, dict)
                    or body.get("map_id", map_id) != map_id):
                raise ValueError(f"INVALID_PNC_REQUEST: {name}")
            goal.update(path=path, payload=body)
        goals[name] = goal
    return map_id, goals


def battery_pct(sample: dict) -> float | None:
    slots = sample.get("battery_pct")
    if not isinstance(slots, list) or len(slots) != 2:
        return None
    values = [v for v in slots if v is not None]
    if not values or not all(finite(v) and 0 <= v <= 100 for v in values):
        return None
    return min(values)


def protection(sample: dict, map_id, *, starting=False) -> str | None:
    if sample.get("estop") is True:
        return "ESTOP"
    if (sample.get("ok") is not True or sample.get("estop") is not False
            or type(sample.get("timestamp_ms")) is not int or sample["timestamp_ms"] < 0):
        return "TELEMETRY_UNAVAILABLE"
    level = battery_pct(sample)
    if level is None:
        return "BATTERY_UNKNOWN"
    if level < 20:
        return "LOW_BATTERY"
    if sample.get("charging") is not False:
        return "RECHARGE_PROTECTED"
    if not _valid_id(sample.get("map_id")) or sample["map_id"] != map_id:
        return "MAP_MISMATCH"
    pose = sample.get("pose")
    if (sample.get("localization_ok") is not True or not isinstance(pose, dict)
            or pose.get("floor") != "1F" or not all(finite(pose.get(k)) for k in ("x", "y", "yaw"))):
        return "LOCALIZATION_UNAVAILABLE"
    if sample.get("blockers") or sample.get("alerts"):
        return "LOCAL_PROTECTION"
    if starting and (sample.get("stationary") is not True or sample.get("motion_free") is not True):
        return "NOT_STATIONARY"
    return None


VALID_LANGS = frozenset(("zh", "en", "ja", "ko"))


@dataclass
class Leg:
    cmd_id: str
    task_id: str
    poi_id: str
    auto: bool
    started: float
    lang: str = "zh"
    arrival_spoken: str = ""
    ticket: int = 0
    arrived: bool = False
    stationary_frames: int = 0
    last_stamp: int = -1
    avoiding: bool = False
    paused: bool = False
    awaiting_state: bool = False
    waiting_tts: bool = False
    tts_deadline: float | None = None
    cancel_returning: bool = False
    return_at: float | None = None
    poll_failures: int = 0
    first_poll_failure_at: float | None = None
    progress_pose: tuple[float, float] | None = None
    progress_at: float = 0.0
    stall_warned: bool = False
    pnc_paused_since: float | None = None
    pnc_resume_attempted: bool = False


def _pose_xy(sample: dict) -> tuple[float, float] | None:
    pose = sample.get("pose")
    if isinstance(pose, dict) and finite(pose.get("x")) and finite(pose.get("y")):
        return (float(pose["x"]), float(pose["y"]))
    return None


@dataclass(frozen=True)
class NavEvent:
    cmd_id: str
    payload: dict
    terminal: bool


class NavExecutor:
    def __init__(self, bridge: BridgeClientProtocol, bindings: dict, *, clock=monotonic,
                 catalog_path=CATALOG, return_dwell_sec: float = 0.0,
                 before_return: Callable[[], None] | None = None,
                 stall_warn_sec: float = 12.0, stall_abort_sec: float = 30.0,
                 stall_move_m: float = 0.20, poll_retry_max: int = 3,
                 poll_retry_window_sec: float = 4.0):
        if not finite(return_dwell_sec) or return_dwell_sec < 0:
            raise ValueError("INVALID_RETURN_DWELL")
        self.bridge = bridge
        self.clock = clock
        self.return_dwell_sec = float(return_dwell_sec)
        self.before_return = before_return
        self.stall_warn_sec = float(stall_warn_sec)
        self.stall_abort_sec = float(stall_abort_sec)
        self.stall_move_m = float(stall_move_m)
        self.poll_retry_max = max(1, int(poll_retry_max))
        self.poll_retry_window_sec = float(poll_retry_window_sec)
        self.map_id, self.goals = validate_bindings(bindings, catalog_path)
        self.active: Leg | None = None
        self.last_lang: str = "zh"
        self._ticket = secrets.randbelow(2**31 - 1)
        self.next_poll = 0.0
        self.stop_unconfirmed = False

    def validate_command(self, data: dict, sample: dict) -> str | None:
        if self.active:
            return "BUSY"
        if self.stop_unconfirmed:
            return "STOP_UNCONFIRMED"
        if data.get("poi_id") not in self.goals:
            return "UNKNOWN_POI"
        return protection(sample, self.map_id, starting=True)

    def _event(self, status: str, reason=None, *, terminal=False) -> NavEvent:
        job = self.active
        payload = dict(task_id=job.task_id, poi_id=job.poi_id, status=status, reason=reason,
                       elapsed_ms=int((self.clock() - job.started) * 1000))
        if terminal:
            self.active = None
        return NavEvent(job.cmd_id, payload, terminal)

    def start(self, data: dict, sample: dict) -> NavEvent:
        reason = self.validate_command(data, sample)
        if reason:
            raise ValueError(reason)
        name = data["poi_id"]
        raw_lang = data.get("lang")
        lang = raw_lang if raw_lang in VALID_LANGS else "zh"
        arrival_spoken = str(data.get("arrival_spoken") or "").strip()
        now = self.clock()
        self.last_lang = lang
        self.active = Leg(data["cmd_id"], data["task_id"], name,
                          data["auto_return_origin"] and name != ORIGIN, now,
                          lang=lang, arrival_spoken=arrival_spoken,
                          progress_pose=_pose_xy(sample), progress_at=now)
        return self._launch(sample["timestamp_ms"], "STARTED")

    def begin_tts_wait(self, timeout_sec: float = 10.0) -> None:
        job = self.active
        if job and (job.return_at is not None or job.cancel_returning or job.waiting_tts):
            job.waiting_tts = True
            job.tts_deadline = self.clock() + max(0.5, float(timeout_sec))
            job.return_at = None

    def finish_tts_wait(self) -> None:
        job = self.active
        if job and job.waiting_tts:
            job.waiting_tts = False
            job.tts_deadline = None
            job.return_at = self.clock() + self.return_dwell_sec

    def _launch(self, stamp: int, status: str) -> NavEvent:
        job = self.active
        self._ticket = self._ticket % (2**31 - 1) + 1
        job.ticket = self._ticket
        job.last_stamp = stamp
        try:
            request = dict(self.goals[job.poi_id], task_id=job.ticket)
            if "task_id" in request.get("payload", {}):
                request["payload"] = dict(request["payload"], task_id=job.ticket)
            reply = self.bridge.pnc_navigate(request)
            if type(reply.get("task_id")) is not int or reply["task_id"] != job.ticket:
                return self.abort("PNC_TASK_MISMATCH")
            if reply.get("accepted") is False:
                return self._event("FAILED", error_code(reply, "PNC_REJECTED"), terminal=True)
            if reply.get("ok") is not True or reply.get("accepted") is not True:
                return self.abort("PNC_UNCONFIRMED")
        except (BridgeError, OSError) as exc:
            # Sending a goal may have succeeded even when its reply was lost.
            return self.abort(getattr(exc, "code", "BRIDGE_UNAVAILABLE"))
        self.next_poll = max(self.next_poll, self.clock() + 5)
        return self._event(status)

    def _control(self, action: str) -> bool:
        ticket = self.active.ticket
        try:
            reply = self.bridge.pnc_control(ticket, action)
            return (reply.get("ok") is True and reply.get("accepted") is True
                    and type(reply.get("task_id")) is int and reply["task_id"] == ticket
                    and reply.get("action") == action)
        except (BridgeError, OSError):
            return False

    def cancel_task(self, task_id: str, *, return_origin: bool = False, lang: str | None = None) -> NavEvent:
        if not self.active or task_id != self.active.task_id:
            raise ValueError("TASK_NOT_ACTIVE")
        job = self.active
        holding = job.return_at is not None or job.waiting_tts or job.cancel_returning
        if not return_origin:
            if holding:
                # Arrival PNC leg already finished; do not cancel an inactive ticket.
                return self._event("CANCELLED", "HUB_CANCELLED", terminal=True)
            return self.abort("HUB_CANCELLED")
        if job.poi_id == ORIGIN:
            return self._event("RETURNING_ORIGIN", "ALREADY_RETURNING", terminal=False)
        if not holding:
            if not self._control("cancel"):
                self.stop_unconfirmed = True
                return self._event("FAILED", "CANCEL_UNCONFIRMED", terminal=True)
        job.auto = True
        job.arrived = False
        job.paused = False
        job.avoiding = False
        job.stationary_frames = 0
        job.cancel_returning = True
        if lang in VALID_LANGS:
            job.lang = lang
        job.waiting_tts = False
        job.tts_deadline = None
        job.return_at = self.clock() + self.return_dwell_sec
        return self._event("CANCELLED", "CANCEL_RETURNING_ORIGIN", terminal=False)

    def abort(self, reason: str) -> NavEvent:
        confirmed = self._control("cancel")
        self.stop_unconfirmed |= not confirmed
        if reason == "HUB_CANCELLED" and not confirmed:
            reason = "CANCEL_UNCONFIRMED"
        status = "CANCELLED" if reason in ("HUB_CANCELLED", "HUB_DISCONNECTED") else "FAILED"
        return self._event(status, reason, terminal=True)

    def tick(self, sample: dict) -> list[NavEvent]:
        job = self.active
        if not job:
            return []
        reason = protection(sample, self.map_id)
        # Only resume a pause issued here. Native PNC avoidance owns its own resume.
        obstacle = (reason == "LOCAL_PROTECTION" and not sample.get("alerts")
                    and sample.get("blockers") == ["OBSTACLE"])
        if reason and not obstacle:
            return [self.abort(reason)]
        if obstacle:
            job.stationary_frames = 0
            if job.paused:
                return []
            if not self._control("pause"):
                return [self.abort("PAUSE_UNCONFIRMED")]
            job.paused = True
            return [self._event("AVOIDING_OBSTACLE")]
        if job.paused:
            if not self._control("resume"):
                return [self.abort("RESUME_UNCONFIRMED")]
            job.paused = False
        if job.waiting_tts:
            if job.tts_deadline is not None and self.clock() < job.tts_deadline:
                return []
            job.waiting_tts = False
            job.tts_deadline = None
            job.return_at = self.clock() + self.return_dwell_sec
            return []
        if job.return_at is not None:
            if self.clock() < job.return_at:
                return []
            if self.before_return is not None:
                self.before_return()
            now = self.clock()
            self.active = Leg(job.cmd_id, job.task_id, ORIGIN, False, job.started, lang=job.lang,
                              progress_pose=_pose_xy(sample), progress_at=now)
            return [self._launch(sample["timestamp_ms"], "RETURNING_ORIGIN")]
        if job.arrived:
            stamp = sample["timestamp_ms"]
            if stamp <= job.last_stamp:
                return []
            job.last_stamp = stamp
            if sample.get("stationary") is not True or sample.get("motion_free") is not True:
                job.stationary_frames = 0
                return []
            job.stationary_frames += 1
            if job.stationary_frames < 2:
                return []
            events = [self._event("ARRIVED", terminal=not job.auto)]
            if job.auto:
                if self.return_dwell_sec > 0:
                    job.arrived = False
                    job.return_at = self.clock() + self.return_dwell_sec
                else:
                    if self.before_return is not None:
                        self.before_return()
                    now = self.clock()
                    self.active = Leg(job.cmd_id, job.task_id, ORIGIN, False, job.started,
                                      progress_pose=_pose_xy(sample), progress_at=now)
                    events.append(self._launch(stamp, "RETURNING_ORIGIN"))
            return events
        now = self.clock()
        events: list[NavEvent] = []
        pose_xy = _pose_xy(sample)
        if pose_xy is not None:
            if job.progress_pose is None:
                job.progress_pose = pose_xy
                job.progress_at = now
            elif math.hypot(pose_xy[0] - job.progress_pose[0], pose_xy[1] - job.progress_pose[1]) >= self.stall_move_m:
                job.progress_pose = pose_xy
                job.progress_at = now
                job.stall_warned = False
                job.avoiding = False
                job.pnc_paused_since = None
                job.pnc_resume_attempted = False
            elif sample.get("stationary") is True:
                stalled = now - job.progress_at
                if stalled >= self.stall_abort_sec:
                    return [self.abort("NAV_STALL_TIMEOUT")]
                if stalled >= self.stall_warn_sec and not job.stall_warned:
                    job.stall_warned = True
                    job.avoiding = True
                    events.append(self._event("AVOIDING_OBSTACLE", "STALL_PROMPT"))
        if now < self.next_poll:
            return events
        try:
            reply = self.bridge.pnc_state(job.ticket)
        except (BridgeError, OSError) as exc:
            code = getattr(exc, "code", "BRIDGE_UNAVAILABLE")
            if code == "POLL_RATE_LIMITED":
                job.poll_failures += 1
                if job.first_poll_failure_at is None:
                    job.first_poll_failure_at = now
                if job.poll_failures < self.poll_retry_max:
                    self.next_poll = now + 5.0
                    return events
            elif code in ("BRIDGE_TIMEOUT", "BRIDGE_UNAVAILABLE"):
                job.poll_failures += 1
                if job.first_poll_failure_at is None:
                    job.first_poll_failure_at = now
                if (job.poll_failures < self.poll_retry_max
                        and (now - job.first_poll_failure_at) < self.poll_retry_window_sec):
                    self.next_poll = now + 1.0
                    return events
            return [self.abort(code)]
        job.poll_failures = 0
        job.first_poll_failure_at = None
        # The HDU starts its five-second throttle after the upstream RPC returns.
        self.next_poll = self.clock() + 5
        if (reply.get("ok") is not True or type(reply.get("task_id")) is not int
                or reply["task_id"] != job.ticket or type(reply.get("cached")) is not bool):
            return [self.abort("PNC_STATE_UNCONFIRMED")]
        state = reply.get("state")
        # IDLE can race goal registration. Allow just one more scheduled poll
        # for a fresh task state. Cached replies cannot confirm or extend it.
        if reply["cached"] or state in ("IDLE", PncState.IDLE.value):
            if job.awaiting_state:
                return [self.abort("PNC_STATE_UNCONFIRMED" if reply["cached"] else "PNC_IDLE_TIMEOUT")]
            job.awaiting_state = True
            return events
        job.awaiting_state = False
        if state in ("ARRIVED", "SUCCEEDED", PncState.SUCCESS.value):
            job.arrived = True
            job.last_stamp = sample["timestamp_ms"]
            job.pnc_paused_since = None
            job.pnc_resume_attempted = False
        elif state == "AVOIDING_OBSTACLE":
            if not job.avoiding:
                job.avoiding = True
                events.append(self._event(state))
        elif state in ("PAUSED", PncState.PAUSED.value):
            if job.pnc_paused_since is None:
                job.pnc_paused_since = now
            paused_for = now - job.pnc_paused_since
            if paused_for >= self.stall_abort_sec:
                return [self.abort("PNC_PAUSED_TIMEOUT")]
            if paused_for >= self.stall_warn_sec:
                if not job.pnc_resume_attempted:
                    job.pnc_resume_attempted = True
                    self._control("resume")
                if not job.stall_warned:
                    job.stall_warned = True
                    job.avoiding = True
                    events.append(self._event("AVOIDING_OBSTACLE", "PNC_PAUSED_STALL"))
        elif state in ("STARTED", "RUNNING", "NAVIGATING", "PENDING", "ACTIVE",
                       PncState.RUNNING.value):
            job.avoiding = False
            job.pnc_paused_since = None
            job.pnc_resume_attempted = False
        elif state in ("CANCELLED", "CANCELED"):
            return [self._event("CANCELLED", "PNC_CANCELLED", terminal=True)]
        elif state in ("FAILED", PncState.FAILED.value):
            return [self.abort(error_code(reply, "PNC_FAILED"))]
        elif state in ("UNDEFINED", PncState.UNDEFINED.value):
            # UNDEFINED, even on the first poll, is never a startup grace state.
            return [self.abort(error_code(reply, "PNC_UNDEFINED"))]
        else:
            return [self.abort(error_code(reply, "PNC_STATE_UNCONFIRMED"))]
        return events
