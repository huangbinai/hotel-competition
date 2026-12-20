"""In-process hotel hooks. The voice host owns all state, queues and listeners."""

from __future__ import annotations

import inspect
import json
import threading
from typing import Any, Protocol

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, Router

from hub_bridge import CHECKIN_FSM_SPEECH_MAP, VALID_LANGS, DialogueControlState, opaque_id
from ota_manager import OtaReviewManager


class HotelRuntime(Protocol):
    control_state: DialogueControlState
    ota_manager: OtaReviewManager

    def is_proactive_blocked(self) -> bool:
        """Read the gate used by the host's active greeting path."""
        ...

    def accept_checkin(self, record: dict[str, Any]) -> bool:
        """Synchronously confirm that the host accepted this cue for playback."""
        ...


class _Rejected(Exception):
    def __init__(self, status: int = 400):
        self.status = status


def _require(condition, status=400):
    if not condition:
        raise _Rejected(status)


def _direct(request):
    server = request.scope.get("server")
    if not request.client or request.client.host != "127.0.0.1" or not server or server[0] != "127.0.0.1":
        return False
    host, port = server
    default_port = 443 if request.scope["scheme"] == "https" else 80
    authority = host if port in (None, default_port) else f"{host}:{port}"
    return (request.headers.getlist("host") == [authority]
            and not any(name in {"forwarded", "x-real-ip", "origin"} or name.startswith("x-forwarded-")
                        for name in request.headers))


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


async def _body(request):
    _require(request.headers.get("content-type", "").split(";")[0].strip().lower() == "application/json", 415)
    data = bytearray()
    async for chunk in request.stream():
        _require(len(data) + len(chunk) <= 16384, 413)
        data.extend(chunk)
    try:
        body = json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
        _require(isinstance(body, dict))
        # Reject lone surrogates before any state change or queue submission.
        json.dumps(body, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return body
    except (ValueError, RecursionError):
        raise _Rejected() from None


def _identifier(value):
    return isinstance(value, str) and bool(value.strip())


def create_hotel_callbacks(runtime: HotelRuntime) -> Router:
    """Construct once in the voice process. Mount on a direct loopback-only endpoint."""
    control = getattr(runtime, "control_state", None)
    manager = getattr(runtime, "ota_manager", None)
    for obj, methods in ((control, ("get_proactive_mute", "set_proactive_mute", "handle_checkin_fsm")),
                         (manager, ("get_snapshot", "trigger_screen")),
                         (runtime, ("is_proactive_blocked", "accept_checkin"))):
        for method in methods:
            fn = getattr(obj, method, None)
            if not callable(fn) or inspect.iscoroutinefunction(fn):
                raise TypeError("Missing synchronous hotel runtime binding")
    if getattr(control, "_on_checkin_fsm", None) is not None:
        # D's legacy callback has no delivery result and could double-enqueue a cue.
        raise TypeError("Check-in delivery must use one acknowledged queue")

    mute_lock = threading.Lock()
    screen_lock = threading.Lock()

    def mute(body):
        if body is not None:
            muted, owner = body.get("muted"), body.get("program_id")
            _require(set(body) == {"muted", "program_id", "reason"} and type(muted) is bool
                     and _identifier(owner) and body["reason"] == ("program_performing" if muted else "program_ended"))
        with mute_lock:
            state = control.get_proactive_mute()
            current = state["proactive_muted"]
            _require(type(current) is bool and (not current or _identifier(state["program_id"])), 503)
            if body is not None:
                # A different show can take ownership only after a successful release.
                _require((not current and muted) or state["program_id"] == owner, 409)
                if muted and not current:
                    _require(runtime.is_proactive_blocked() is False, 503)
                ack = control.set_proactive_mute(muted, reason=body["reason"], program_id=owner)
                state = control.get_proactive_mute()
                _require(all(item["program_id"] == owner and item["proactive_muted"] is muted
                             for item in (ack, state)), 503)
            _require(runtime.is_proactive_blocked() is state["proactive_muted"], 503)
            return {key: state[key] for key in ("proactive_muted", "program_id")}

    def show(event, lang, session, duration=None):
        with screen_lock:
            previous = manager.get_snapshot()["total_triggers"]
            _require(type(previous) is int and previous >= 0, 503)
            seconds = duration if duration is not None else manager.default_duration_sec
            _require(type(seconds) is int and 0 < seconds < threading.TIMEOUT_MAX, 503)
            ack = manager.trigger_screen(trigger_source=event, lang=lang, session_id=session, duration_sec=duration)
            state = manager.get_snapshot()
            for item in (ack, state):
                _require(item["active"] is True and item["action"] == "SHOW_OTA_QR"
                         and item["trigger_source"] == event and item["lang"] == lang
                         and item["session_id"] == opaque_id("d_session", session)
                         and type(item["duration_sec"]) is int and item["duration_sec"] == max(5, seconds)
                         and type(item["total_triggers"]) is int and item["total_triggers"] == previous + 1, 503)
            return {key: state[key] for key in ("active", "action", "trigger_source", "lang", "session_id",
                                                "total_triggers", "duration_sec")}

    def checkin(body):
        name, retry = body.get("state"), body.get("retry_count")
        _require(body.keys() <= {"session_id", "state", "retry_count", "lang", "detail"}
                 and isinstance(name, str) and name in CHECKIN_FSM_SPEECH_MAP and type(retry) is int and retry >= 0
                 and (body.get("detail") is None or isinstance(body["detail"], str)))
        session, lang = body["session_id"], body["lang"]
        spec = CHECKIN_FSM_SPEECH_MAP[name]
        record = control.handle_checkin_fsm(name, session_id=session, lang=lang, retry_count=retry)
        _require(record["session_id"] == session and record["state"] == name and record["lang"] == lang
                 and record["retry_count"] == retry and record["speech_text"] == spec["speech"][lang]
                 and record["d_speech_key"] == spec["d_speech_key"] and record["a_gesture"] == spec["a_gesture"]
                 and record["ota_triggered"] is spec["trigger_ota"]
                 and record["escalated_to_human"] is spec["create_front_desk_alert"], 503)
        cue = {key: record[key] for key in ("session_id", "state", "lang", "retry_count", "speech_text",
                                            "d_speech_key", "a_gesture", "ota_triggered", "escalated_to_human")}
        _require(runtime.accept_checkin(dict(cue)) is True, 503)
        if cue["ota_triggered"]:
            show("checkin_done", lang, session)
        return cue

    def completed(body):
        event, duration = body.get("event"), body.get("duration_sec")
        _require(body.keys() <= {"session_id", "event", "lang", "duration_sec", "spoken_text"}
                 and event in ("checkin_done", "nav_arrived") and isinstance(body.get("spoken_text", ""), str)
                 and ("duration_sec" not in body or type(duration) is int and 0 < duration < threading.TIMEOUT_MAX))
        return {"state": show(event, body["lang"], body["session_id"], duration)}

    def endpoint(handler):
        async def handle(request: Request):
            try:
                _require(_direct(request), 403)
                body = await _body(request) if request.method == "POST" else None
                _require(runtime.control_state is control and runtime.ota_manager is manager, 503)
                if handler is not mute:
                    _require(_identifier(body.get("session_id")) and isinstance(body.get("lang"), str)
                             and body["lang"] in VALID_LANGS)
                result = await run_in_threadpool(handler, body)
                return JSONResponse({"ok": True, **result})
            except _Rejected as exc:
                return JSONResponse({"ok": False}, status_code=exc.status)
            except Exception:
                # Host exceptions can include private session identifiers and text.
                return JSONResponse({"ok": False}, status_code=503)

        return handle

    return Router(routes=[
        Route("/api/control/proactive-mute", endpoint(mute), methods=["GET", "POST"]),
        Route("/api/event/checkin_fsm", endpoint(checkin), methods=["POST"]),
        Route("/api/event/service_completed", endpoint(completed), methods=["POST"]),
    ], redirect_slashes=False)
