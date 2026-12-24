"""Translate validated Hub program items to Bridge calls, never to chassis goals."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from ..nanhu_nav.nanhu.navigation.hub import protocol
from .bridge_client import BridgeError, checked_clearance, error_code, unavailable
from .interfaces import ActionState, BridgeClientProtocol, ClearanceReport

RESOURCE_MAP = Path(__file__).with_name("resource_map.json")
RESOURCES = {
    "set_expression": ("expressions", "expression_id"),
    "play_action": ("actions", "action_id"),
    "play_dance": ("dances", "dance_id"),
    "checkin_gesture": ("gestures", "gesture_target"),
}
TTS_STATUSES = {
    "STARTED": "STARTED", "BEGIN": "STARTED", "PLAYING": "STARTED", "QUEUED": "STARTED", "INQUE": "STARTED",
    "COMPLETED": "COMPLETED", "FINISHED": "COMPLETED", "END": "COMPLETED",
    "STOP": "ABORTED", "STOPPED": "ABORTED", "ABORTED": "ABORTED",
    "FAILED": "FAILED", "ERROR": "FAILED",
}


def _privacy_hold(kind: str, data: dict) -> bool:
    return kind == "checkin_gesture" and data.get("gesture_target") == "step_back_privacy"


def action_state(kind: str, data: dict, status: str, error=None) -> ActionState:
    checkin = kind == "checkin_gesture"
    return ActionState(data.get("cmd_id"), kind,
                       data.get("session_id" if checkin else "program_id"),
                       0 if checkin else data.get("item_index"), status, error)


class AimdkActionDriver:
    def __init__(self, bridge: BridgeClientProtocol, resource_map=RESOURCE_MAP, *, before_send=None):
        self.bridge = bridge
        self.before_send = before_send
        self.resources = (resource_map if isinstance(resource_map, dict) else
                          json.loads(Path(resource_map).read_text(encoding="utf-8")))
        self._active: ActionState | None = None
        self._tts_playing = False
        self._tts_missing = 0
        self.stop_unconfirmed = False
        self.last_clearance: ClearanceReport | None = None

    def is_busy(self) -> bool:
        return self._active is not None

    def active_action(self) -> ActionState | None:
        return self._active

    def _resource(self, kind, data):
        group, key = RESOURCES[kind]
        entries = self.resources.get(group)
        return entries.get(data[key]) if isinstance(entries, dict) else None

    def validate_command(self, kind: str, payload: dict) -> str | None:
        if kind not in protocol.PROGRAM:
            return "UNSUPPORTED_COMMAND"
        if not protocol.identifier(payload.get("cmd_id")):
            return "INVALID_CMD_ID"
        reason = protocol.validate(kind, payload)
        if reason:
            return reason
        if self.stop_unconfirmed:
            return "STOP_UNCONFIRMED"
        if self.is_busy():
            return "BUSY"
        if _privacy_hold(kind, payload):
            return None  # Telemetry only, independent of the gesture resource map.
        if kind in RESOURCES:
            resource = self._resource(kind, payload)
            # These motion IDs have conflicting direction labels on A3-Ultra V3.3.
            if kind in ("play_action", "checkin_gesture") and str(resource).strip() in ("161", "162"):
                return "RESOURCE_UNMAPPED"
            if not ((type(resource) is int and resource > 0)
                    or (isinstance(resource, str) and resource.strip())):
                return "RESOURCE_UNMAPPED"
        return None

    def check_clearance(self, radius_m: float = 2.0) -> ClearanceReport:
        try:
            return checked_clearance(self.bridge.clearance(radius_m), radius_m)
        except (BridgeError, OSError, AttributeError, ValueError, TypeError):
            return unavailable()

    def start(self, kind: str, payload: dict) -> ActionState:
        self.last_clearance = None
        reason = self.validate_command(kind, payload)
        if reason:
            return action_state(kind, payload, "FAILED", reason)
        state = action_state(kind, payload, "STARTED")
        if kind in ("play_dance", "play_action"):
            self.last_clearance = self.check_clearance(2.0)
            if not self.last_clearance.clearance_ok:
                return replace(state, status="FAILED", error=self.last_clearance.reason)
        if _privacy_hold(kind, payload):
            # Never dispatch an action, even if this slot has a resource ID.
            try:
                sample = self.bridge.telemetry()
            except (BridgeError, OSError):
                sample = {}
            if (sample.get("ok") is True and sample.get("stationary") is True
                    and sample.get("motion_free") is True and sample.get("estop") is False):
                return replace(state, status="COMPLETED")
            return replace(state, status="FAILED", error="NOT_STATIONARY")

        # A sensor read may cross the Hub deadline or lose the HDU lease.
        if self.before_send:
            reason = self.before_send()
            if reason:
                return replace(state, status="FAILED", error=reason)
        self._active = state
        try:
            if kind == "play_tts":
                self._tts_playing = False
                self._tts_missing = 0
                reply = self.bridge.aimdk_tts(dict(trace_id=state.cmd_id, text=payload["text"],
                                                   lang=payload["lang"], speed=payload["speed"]))
            else:
                _, key = RESOURCES[kind]
                request = dict(cmd_id=state.cmd_id, program_id=state.program_id,
                               item_index=state.item_index, resource_id=self._resource(kind, payload))
                request[key] = payload[key]
                if kind == "set_expression":
                    request["duration_sec"] = payload["duration_sec"]
                    reply = self.bridge.aimdk_expression(request)
                else:
                    request.update(kind=kind.removeprefix("play_"),
                                   require_clearance_2m=kind in ("play_action", "play_dance"))
                    reply = self.bridge.aimdk_action(request)
            if reply.get("accepted") is False:
                self._active = None
                return replace(state, status="FAILED", error=error_code(reply, "ACTION_REJECTED"))
            if reply.get("ok") is not True or reply.get("accepted") is not True:
                return self._fail("ACTION_UNCONFIRMED")
            return self._result(reply, initial=True)
        except (BridgeError, OSError) as exc:
            return self._fail(getattr(exc, "code", "BRIDGE_UNAVAILABLE"))

    def _result(self, reply: dict, *, initial=False) -> ActionState:
        state = self._active
        tts = state.kind == "play_tts"
        if (reply.get("ok") is not True or reply.get("trace_id" if tts else "cmd_id") != state.cmd_id):
            return self._fail("ACTION_RECEIPT_MISMATCH")
        status = reply.get("tts_status" if tts else "status", "STARTED" if initial else None)
        if tts and isinstance(status, str):
            raw = status.upper().removeprefix("TTSSTATUSTYPE_")
            if raw == "NOTINQUE":
                # Older bridges can expose the vendor enum directly. Do not
                # complete an accepted trace before its asynchronous enqueue.
                self._tts_missing += 1
                if not self._tts_playing and self._tts_missing >= 8:
                    return self._fail("TTS_END_UNCONFIRMED")
                status = "COMPLETED" if self._tts_playing else "STARTED"
            else:
                self._tts_missing = 0
                self._tts_playing |= raw in ("BEGIN", "PLAYING")
                status = TTS_STATUSES.get(raw)
        if status == "STARTED":
            return state
        if status not in ("COMPLETED", "FAILED", "ABORTED"):
            return self._fail("ACTION_STATUS_UNKNOWN")
        self._active = None
        return replace(state, status=status, error=None if status == "COMPLETED"
                       else error_code(reply, "ACTION_" + status))

    def poll(self) -> ActionState | None:
        state = self._active
        if state is None:
            return None
        if state.kind in ("play_action", "play_dance"):
            self.last_clearance = self.check_clearance(2.0)
            if not self.last_clearance.clearance_ok:
                return self.abort(self.last_clearance.reason)
        try:
            if state.kind == "play_tts":
                reply = self.bridge.aimdk_tts_status(state.cmd_id)
            else:
                reply = self.bridge.aimdk_action_status(state.cmd_id)
            return self._result(reply)
        except (BridgeError, OSError) as exc:
            return self._fail(getattr(exc, "code", "BRIDGE_UNAVAILABLE"))

    def _fail(self, reason: str) -> ActionState:
        return replace(self.abort(reason), status="FAILED")

    def abort(self, reason: str) -> ActionState | None:
        state = self._active
        if not state:
            return None
        self._active = None
        try:
            if state.kind == "play_tts":
                reply = self.bridge.aimdk_tts_stop(state.cmd_id)
                stopped = reply.get("stopped") is True and reply.get("trace_id") == state.cmd_id
            else:
                reply = self.bridge.aimdk_stop(reason)
                stopped = reply.get("stopped_action") is True
            self.stop_unconfirmed |= reply.get("ok") is not True or not stopped
        except (BridgeError, OSError):
            self.stop_unconfirmed = True
        return replace(state, status="ABORTED", error=reason)
