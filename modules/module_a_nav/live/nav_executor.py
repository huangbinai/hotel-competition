"""Single-owner PNC legs. Only local bindings can supply an HDU target or RPC body.

Binding JSON: {"map_id": ..., "pois": {"welcome_origin": {
    "target": {"source": ..., "id": ..., "x": ..., "y": ..., "yaw": ...},
    "path": ".../PlanningNaviToGoal", "payload": {...}}, ...}}.
The path and payload pair can be omitted for a bridge that builds requests from target.
"""

from __future__ import annotations

import json
import secrets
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
    ORIGIN, "front_desk", "self_checkin", "elevator", "restroom", "luggage",
    "lobby_bar", "restaurant", "ballroom", "meeting_stairs", "charging_station",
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
    if (len(rows) != 11 or {row["poi_id"] for row in rows} != POI_IDS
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


@dataclass(frozen=True)
class NavEvent:
    cmd_id: str
    payload: dict
    terminal: bool


class NavExecutor:
    def __init__(self, bridge: BridgeClientProtocol, bindings: dict, *, clock=monotonic,
                 catalog_path=CATALOG, return_dwell_sec: float = 0.0):
        if not finite(return_dwell_sec) or return_dwell_sec < 0:
            raise ValueError("INVALID_RETURN_DWELL")
        self.bridge = bridge
        self.clock = clock
        self.return_dwell_sec = float(return_dwell_sec)
        self.map_id, self.goals = validate_bindings(bindings, catalog_path)
        self.active: Leg | None = None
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
        self.active = Leg(data["cmd_id"], data["task_id"], name,
                          data["auto_return_origin"] and name != ORIGIN, self.clock(),
                          lang=lang, arrival_spoken=arrival_spoken)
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
            self.active = Leg(job.cmd_id, job.task_id, ORIGIN, False, job.started, lang=job.lang)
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
                    self.active = Leg(job.cmd_id, job.task_id, ORIGIN, False, job.started)
                    events.append(self._launch(stamp, "RETURNING_ORIGIN"))
            return events
        if self.clock() < self.next_poll:
            return []
        try:
            reply = self.bridge.pnc_state(job.ticket)
        except (BridgeError, OSError) as exc:
            return [self.abort(getattr(exc, "code", "BRIDGE_UNAVAILABLE"))]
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
            return []
        job.awaiting_state = False
        if state in ("ARRIVED", "SUCCEEDED", PncState.SUCCESS.value):
            job.arrived = True
            job.last_stamp = sample["timestamp_ms"]
        elif state == "AVOIDING_OBSTACLE":
            if not job.avoiding:
                job.avoiding = True
                return [self._event(state)]
        elif state in ("STARTED", "RUNNING", "NAVIGATING", "PAUSED", "PENDING", "ACTIVE",
                       PncState.RUNNING.value, PncState.PAUSED.value):
            job.avoiding = False
        elif state in ("CANCELLED", "CANCELED"):
            return [self._event("CANCELLED", "PNC_CANCELLED", terminal=True)]
        elif state in ("FAILED", PncState.FAILED.value):
            return [self.abort(error_code(reply, "PNC_FAILED"))]
        elif state in ("UNDEFINED", PncState.UNDEFINED.value):
            # UNDEFINED, even on the first poll, is never a startup grace state.
            return [self.abort(error_code(reply, "PNC_UNDEFINED"))]
        else:
            return [self.abort(error_code(reply, "PNC_STATE_UNCONFIRMED"))]
        return []
