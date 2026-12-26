"""Module C REST, WebSocket (/ws/dashboard), and SSE (/api/screen/stream) routes."""

from __future__ import annotations

import asyncio
import json
import math
import re
import time
from contextlib import suppress
from datetime import datetime
from http.cookies import CookieError, SimpleCookie
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import jsonschema
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from hub.db import StaleWrite

from hub.a_ws_gateway import RobotOfflineError
from hub.checkin_fsm import CheckinConflictError, CheckinFsmError
from hub.config import CONTRACTS_DIR, get_poi_map, now_iso, now_shanghai
from hub.event_bus import make_event
from hub.mutex_lock import TaskPriority
from hub.navigation import GuideRejected, dispatch_guide
from hub.program_runner import ProgramBusyError

from .analytics import build_dashboard_summary
from .hotel_content import current_content
from .auth import (
    create_access_token,
    manager_claims,
    require_hub_ingest_token,
    require_manager,
    require_shared_manager,
    shared_hotel,
    verify_manager_credentials,
)

router = APIRouter()
_MANAGER_READ = [Depends(require_shared_manager)]
_DIALOGUE_FIELDS = json.loads((CONTRACTS_DIR / "events.schema.json").read_text(encoding="utf-8"))[
    "$defs"
]["dialogue_turn_metrics"]["properties"]


class LoginBody(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class BusinessBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class AlertResolveBody(BusinessBody):
    resolution_code: str


class CheckinStartBody(BusinessBody):
    start_request_id: str
    lang: str
    arrival_source: str
    guest_salutation: str | None = None
    pms_task_id: str | None = None


class CheckinTransitionBody(BusinessBody):
    request_id: str
    expected_version: int = Field(ge=1)
    target_state: str
    proof_source: str
    reason_code: str | None = None
    lang: str | None = None


class CheckinStopBody(BusinessBody):
    request_id: str
    expected_version: int = Field(ge=1)
    reason_code: str


class WhitelistUpdateBody(BaseModel):
    guest_floors: list[int] = Field(min_length=1)
    staff_floors: list[int] = Field(min_length=1)
    auto_sync: bool = True


class FloorAccessCheckBody(BaseModel):
    role: Literal["guest", "staff"]
    target_floor: int = Field(ge=-5, le=100)


class HeadScreenPlayBody(BaseModel):
    asset_id: str = Field(min_length=1, max_length=128)
    repeat: Literal[-1, 1] | None = None
    duration_sec: float = Field(default=0.0, ge=0.0, le=3600.0)
    priority: int = Field(default=100, ge=1, le=1000)


class ProgramStartBody(BaseModel):
    trigger_source: str = "manual"
    time_scale: float = Field(default=1.0, gt=0.0, le=10.0)


class ProgramStopBody(BaseModel):
    reason: str = "manager_estop"


class RobotEstopBody(BaseModel):
    reason: str = "manager_estop"


class GotoPoiBody(BaseModel):
    poi_id: str = Field(min_length=1)
    auto_return_origin: bool = True
    spoken_intro: str = ""


class CancelNavBody(BaseModel):
    reason: str = "manager_cancel_nav"
    return_origin: bool = False


@router.post("/api/auth/login")
async def login(body: LoginBody, request: Request) -> dict[str, Any]:
    cfg = request.app.state.config
    if not verify_manager_credentials(body.username, body.password, cfg):
        raise HTTPException(status_code=401, detail="invalid_credentials")
    token, expires_in = create_access_token(body.username, cfg)
    return {
        "access_token": token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "username": body.username,
    }


@router.get("/api/auth/me")
async def auth_me(manager: str = Depends(require_manager)) -> dict[str, str]:
    return {"username": manager, "role": "manager"}


# --- Hub internal event ingest endpoints (from Module D) ---


@router.post("/api/hub/events/dialogue")
async def ingest_dialogue_event(
    request: Request,
    _: None = Depends(require_hub_ingest_token),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="invalid_event_body")

    # Both legacy and enveloped events pass the same metadata allowlist.
    data = body.get("payload", body)
    if not isinstance(data, dict) or body.get("event_type", "dialogue_turn_metrics") != "dialogue_turn_metrics":
        raise HTTPException(status_code=422, detail="invalid_dialogue_event")
    payload = {key: data[key] for key in _DIALOGUE_FIELDS if key in data}
    for key, default in (("lang", "zh"), ("trigger_type", "asr2llm"), ("demand_category", "其他")):
        if payload.get(key) not in _DIALOGUE_FIELDS[key]["enum"]:
            payload[key] = default
    if not re.fullmatch(r"[a-z][a-z_]{0,47}", str(payload.get("route", ""))):
        payload["route"] = "unknown"
    if str(payload.get("nav_poi_hint")) not in get_poi_map():
        payload["nav_poi_hint"] = None
    for key in ("resolved", "ota_triggered", "escalated_to_human"):
        payload[key] = payload.get(key, key == "resolved") is True
    for key in ("wakeup_to_first_audio_ms", "total_elapsed_ms"):
        value = payload.get(key)
        if value is not None and (type(value) not in (int, float) or not 0 <= value < math.inf):
            raise HTTPException(status_code=422, detail="invalid_dialogue_duration")
    event = make_event(
        "dialogue_turn_metrics", "module_d", payload, event_id=body.get("event_id"),
        session_id=body.get("session_id"), timestamp=body.get("timestamp"),
        elapsed_ms=payload.get("total_elapsed_ms"),
        status="escalated" if payload["escalated_to_human"] else "succeeded" if payload["resolved"] else "failed",
    )

    try:
        normalized, is_new = await request.app.state.event_bus.publish(event)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"ok": True, "event_id": normalized["event_id"], "deduplicated": not is_new}


@router.post("/api/hub/events/ota-screen")
async def ingest_ota_screen_event(
    request: Request,
    _: None = Depends(require_hub_ingest_token),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="invalid_event_body")

    data = body.get("payload", body)
    if not isinstance(data, dict) or body.get("event_type", "ui_screen_action") != "ui_screen_action":
        raise HTTPException(status_code=422, detail="invalid_ota_event")
    action = data.get("action", "SHOW_OTA_QR")
    lang = data.get("lang", "zh")
    duration = data.get("duration_sec", 30)
    if (action not in ("SHOW_OTA_QR", "IDLE") or lang not in _DIALOGUE_FIELDS["lang"]["enum"]
            or type(duration) is not int or duration < 1):
        raise HTTPException(status_code=422, detail="invalid_ota_action")
    source = data.get("trigger_source")
    if source not in ("manual_demo", "explicit_inquiry", "dialogue_end", "llm_invited",
                      "checkin_done", "nav_arrived"):
        source = "ota_webhook"
    reference = str(body.get("session_id") or "")
    if (source == "checkin_done" and action == "SHOW_OTA_QR" and
            (reference.startswith("chk_") or request.app.state.checkin_fsm.owns_ota(reference))):
        # Managed sessions publish their one screen event with the verified terminal transaction.
        return {"ok": True, "deduplicated": True, "event_id": None}
    event = make_event(
        "ui_screen_action", "module_d",
        {"action": action, "lang": lang, "duration_sec": duration, "trigger_source": source},
        event_id=body.get("event_id"), session_id=body.get("session_id"), timestamp=body.get("timestamp"),
        status="in_progress" if action != "IDLE" else "succeeded",
    )

    try:
        normalized, is_new = await request.app.state.event_bus.publish(event)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"ok": True, "event_id": normalized["event_id"], "deduplicated": not is_new}


@router.post("/api/hub/events/nav-request")
async def ingest_nav_request_event(
    request: Request,
    _: None = Depends(require_hub_ingest_token),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="invalid_event_body")

    state = request.app.state
    data = body.get("payload", body)
    if (not isinstance(data, dict) or body.get("event_type", "nav_task_event") != "nav_task_event"
            or body.get("source_module", "module_d") != "module_d"
            or data.get("nav_status", "STARTED") != "STARTED"
            or body.get("status", "started") != "started"):
        raise HTTPException(status_code=422, detail="invalid_nav_request")
    poi_id = str(data.get("poi_id") or "")
    poi = get_poi_map().get(poi_id)
    if poi is None:
        raise HTTPException(status_code=422, detail="unknown_poi_id")
    requested = data.get("dispatch_requested") is True
    event_id = body.get("event_id")
    if requested and (not isinstance(event_id, str) or not event_id.strip()):
        raise HTTPException(status_code=422, detail="missing_event_id")
    skip_reason = None
    if not requested:
        skip_reason = "intent_only"
    elif not state.config.hub_ingest_token.strip():
        skip_reason = "dispatch_disabled"
    else:
        try:
            age_sec = (now_shanghai() - datetime.fromisoformat(body.get("timestamp", ""))).total_seconds()
            if abs(age_sec) > 10:
                skip_reason = "stale_request"
        except (ValueError, TypeError, OverflowError):
            skip_reason = "invalid_timestamp"
    task_id = None if skip_reason else f"nav_d_{uuid4().hex[:16]}"
    event = make_event(
        "nav_task_event", "module_d",
        {"poi_id": poi_id, "poi_name": poi["name_zh"], "nav_status": "STARTED",
         "dispatch_requested": requested, "reason": skip_reason or "dialogue_nav_intent"},
        event_id=event_id, session_id=body.get("session_id"), task_id=task_id, status="started",
    )
    normalized, is_new = await state.event_bus.publish(event)
    result = {"ok": True, "event_id": normalized["event_id"], "deduplicated": not is_new,
              "task_id": task_id, "dispatched": False}
    if not is_new:
        original = state.db.get_event(normalized["event_id"])
        return {**result, "task_id": original["task_id"], "reason": "duplicate"}
    if task_id is None:
        return {**result, "reason": skip_reason}
    raw_lang = str(data.get("lang") or "")
    if raw_lang not in {"zh", "en", "ja", "ko"}:
        raw_reason = str(data.get("reason") or "")
        suffix = raw_reason.rsplit(":", 1)[-1] if ":" in raw_reason else ""
        raw_lang = suffix if suffix in {"zh", "en", "ja", "ko"} else "zh"
    origin_return_confirmed = data.get("origin_return_confirmed") is True
    try:
        await dispatch_guide(
            state.robot_gateway,
            task_id=task_id,
            poi_id=poi_id,
            auto_return_origin=(poi_id != "welcome_origin"),
            lang=raw_lang,
            origin_return_confirmed=origin_return_confirmed,
        )
    except GuideRejected as exc:
        await state.event_bus.publish(make_event(
            "nav_task_event", "hub", {"poi_id": poi_id, "nav_status": "FAILED", "reason": str(exc)},
            task_id=task_id, status="failed",
        ))
        return {**result, "reason": str(exc)}
    await state.event_bus.publish(make_event(
        "nav_task_event", "hub", {"poi_id": poi_id, "nav_status": "STARTED", "reason": "guide_accepted"},
        task_id=task_id, status="started",
    ))
    return {**result, "dispatched": True}


@router.post("/api/hub/events/nav-cancel")
async def ingest_nav_cancel_event(
    request: Request,
    _: None = Depends(require_hub_ingest_token),
) -> dict[str, Any]:
    """Dual-semantic voice cancel endpoint for Module D: cancel_and_return | stop_hold."""
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="invalid_event_body")
    state = request.app.state
    data = body.get("payload", body)
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail="invalid_nav_cancel")
    action = str(data.get("action") or "")
    if action not in {"cancel_and_return", "stop_hold"}:
        raise HTTPException(status_code=422, detail="invalid_nav_cancel_action")
    raw_lang = str(data.get("lang") or "zh")
    lang = raw_lang if raw_lang in {"zh", "en", "ja", "ko"} else "zh"
    event_id = body.get("event_id")
    if not isinstance(event_id, str) or not event_id.strip():
        raise HTTPException(status_code=422, detail="missing_event_id")
    try:
        age_sec = (now_shanghai() - datetime.fromisoformat(body.get("timestamp", ""))).total_seconds()
        if abs(age_sec) > 10:
            return {"ok": True, "event_id": event_id, "cancelled": False, "reason": "stale_request"}
    except (ValueError, TypeError, OverflowError):
        return {"ok": True, "event_id": event_id, "cancelled": False, "reason": "invalid_timestamp"}

    return_origin = action == "cancel_and_return"
    lease = state.mutex_lock.current_lease()
    active_task = (
        lease.task_id
        if (lease is not None and lease.priority == TaskPriority.NAV_GOTO and lease.metadata.get("nav_pending"))
        else None
    )
    poi_id = str((lease.metadata.get("poi_id") if lease is not None else None) or "welcome_origin")
    event = make_event(
        "nav_task_event",
        "module_d",
        {
            "poi_id": poi_id,
            "nav_status": "CANCELLED",
            "action": action,
            "return_origin": return_origin,
            "lang": lang,
            "reason": f"dialogue_{action}",
        },
        event_id=event_id,
        session_id=body.get("session_id"),
        task_id=active_task,
        status="cancelled",
    )
    normalized, is_new = await state.event_bus.publish(event)
    if not is_new:
        return {"ok": True, "event_id": normalized["event_id"], "deduplicated": True,
                "cancelled": False, "reason": "duplicate"}
    if active_task is None:
        return {"ok": True, "event_id": normalized["event_id"], "deduplicated": False,
                "cancelled": False, "return_origin": return_origin, "reason": "no_active_nav"}
    try:
        ack = await state.robot_gateway.cancel_task(
            active_task,
            reason=f"dialogue_{action}",
            return_origin=return_origin,
            lang=lang,
            wait_ack=True,
        )
    except (RobotOfflineError, TimeoutError, OSError):
        return {"ok": True, "event_id": normalized["event_id"], "task_id": active_task,
                "cancelled": False, "return_origin": return_origin, "reason": "cancel_unconfirmed"}
    return {
        "ok": True,
        "event_id": normalized["event_id"],
        "deduplicated": False,
        "task_id": active_task,
        "cancelled": ack.get("accepted") is True,
        "return_origin": return_origin,
        "reason": ack.get("reject_reason") if ack.get("accepted") is not True else action,
    }


# --- Challenge 4 Dashboard & Alerts ---


@router.get("/api/dashboard/content", dependencies=[Depends(require_manager)])
def hotel_content(request: Request, response: Response) -> dict[str, Any]:
    response.headers["Cache-Control"] = "private, no-store"
    return current_content(request.app.state.config.hotel_content_db_path)


@router.get("/api/dashboard/summary", dependencies=_MANAGER_READ)
async def dashboard_summary(request: Request) -> dict[str, Any]:
    return build_dashboard_summary(request.app.state)


@router.get("/api/events", dependencies=_MANAGER_READ)
async def list_events(
    request: Request,
    event_type: str | None = Query(default=None),
    source_module: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    items = request.app.state.db.list_events(
        event_type=event_type,
        source_module=source_module,
        limit=limit,
    )
    return {"items": items, "count": len(items)}


@router.get("/api/alerts", dependencies=_MANAGER_READ)
async def list_alerts(
    request: Request,
    unacknowledged_only: bool = Query(default=False),
    limit: int = Query(default=100, ge=1, le=500),
) -> dict[str, Any]:
    items = request.app.state.db.list_alerts(
        unacknowledged_only=unacknowledged_only,
        limit=limit,
    )
    return {"items": items, "count": len(items)}


async def _disposition(request: Request, alert_id: str, manager: str, resolution: str | None = None):
    state = request.app.state
    try:
        alert = (state.db.resolve_alert(alert_id, manager, resolution) if resolution is not None
                 else state.db.acknowledge_alert(alert_id, manager))
    except ValueError:
        raise HTTPException(422, "invalid_resolution_code") from None
    except StaleWrite as exc:
        raise HTTPException(409, str(exc)) from None
    if not alert:
        raise HTTPException(404, "alert_not_found")
    duplicate = "already_resolved" if resolution else "already_acknowledged"
    if not alert[duplicate]:
        event = state.db.get_event(f"alert:{alert_id}:{'resolve' if resolution else 'ack'}")
        await state.event_bus.publish(event, persist=False)
    return {"ok": True, "alert": alert, duplicate: alert[duplicate]}


@router.post("/api/alerts/{alert_id}/ack")
async def acknowledge_alert(alert_id: str, request: Request, body: BusinessBody | None = None,
                            manager: str = Depends(require_manager)):
    return await _disposition(request, alert_id, manager)


@router.post("/api/alerts/{alert_id}/resolve")
async def resolve_alert(alert_id: str, request: Request, body: AlertResolveBody,
                        manager: str = Depends(require_manager)):
    return await _disposition(request, alert_id, manager, body.resolution_code)


@router.get("/api/reception/runs", dependencies=[Depends(require_manager)])
async def reception_runs(request: Request, limit: int = Query(100, ge=1, le=500)):
    items = request.app.state.db.list_reception_runs(limit)
    return {"items": items, "count": len(items)}


@router.post("/api/reception/runs/{pms_task_id}/cancel", dependencies=[Depends(require_manager)])
async def cancel_reception(pms_task_id: str, request: Request):
    run = await request.app.state.reception.cancel(pms_task_id)
    if run is None:
        raise HTTPException(404, "reception_not_found")
    return {"ok": True, "run": run}


# --- Challenge 2 Self Check-in FSM ---


@router.get("/api/checkin/sessions", dependencies=[Depends(require_manager)])
async def list_checkin_sessions(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    items = request.app.state.checkin_fsm.list_sessions(limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/api/checkin/sessions/{session_id}", dependencies=[Depends(require_manager)])
async def get_checkin_session(session_id: str, request: Request) -> dict[str, Any]:
    sess = request.app.state.checkin_fsm.get_session(session_id)
    if sess is None:
        raise HTTPException(status_code=404, detail="checkin_session_not_found")
    return sess


async def _checkin_write(request: Request, operation, session_id: str | None = None):
    try:
        return {"ok": True, "session": await operation}
    except KeyError:
        raise HTTPException(404, "checkin_session_not_found") from None
    except CheckinFsmError as exc:
        raise HTTPException(422, str(exc)) from None
    except (CheckinConflictError, StaleWrite) as exc:
        current = request.app.state.checkin_fsm.get_session(session_id) if session_id else getattr(exc, "session", None)
        return JSONResponse({"detail": str(exc), "session": current}, status_code=409)


@router.post("/api/checkin/sessions", dependencies=[Depends(require_manager)])
async def start_checkin_session(body: CheckinStartBody, request: Request):
    return await _checkin_write(request, request.app.state.checkin_fsm.start_session(**body.model_dump()))


@router.post("/api/checkin/sessions/{session_id}/transition", dependencies=[Depends(require_manager)])
async def transition_checkin_session(session_id: str, body: CheckinTransitionBody, request: Request):
    return await _checkin_write(request, request.app.state.checkin_fsm.transition(session_id, **body.model_dump()), session_id)


@router.post("/api/checkin/sessions/{session_id}/cancel", dependencies=[Depends(require_manager)])
async def cancel_checkin_session(session_id: str, body: CheckinStopBody, request: Request):
    return await _checkin_write(request, request.app.state.checkin_fsm.cancel_session(session_id, **body.model_dump()), session_id)


@router.post("/api/checkin/sessions/{session_id}/handoff", dependencies=[Depends(require_manager)])
async def handoff_checkin_session(session_id: str, body: CheckinStopBody, request: Request):
    return await _checkin_write(request, request.app.state.checkin_fsm.handoff_session(session_id, **body.model_dump()), session_id)


# --- Challenge 3 Floor Whitelist ---


@router.get("/api/whitelist/floors", dependencies=_MANAGER_READ)
async def get_floor_whitelist(request: Request) -> dict[str, Any]:
    mgr = request.app.state.whitelist_sync
    return {
        "whitelist": mgr.get_whitelist(),
        "elevator_events": mgr.list_elevator_events(limit=30),
    }


@router.put("/api/whitelist/floors")
async def update_floor_whitelist(
    body: WhitelistUpdateBody,
    request: Request,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    mgr = request.app.state.whitelist_sync
    try:
        return await mgr.update_and_sync(
            body.guest_floors,
            body.staff_floors,
            auto_sync=body.auto_sync,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.post("/api/whitelist/floors/sync")
async def sync_floor_whitelist(
    request: Request,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    return await request.app.state.whitelist_sync.sync_to_robot()


@router.post("/api/whitelist/floors/check")
async def check_floor_access(
    body: FloorAccessCheckBody,
    request: Request,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    mgr = request.app.state.whitelist_sync
    try:
        return await mgr.check_floor_access(body.role, body.target_floor)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


@router.get("/api/head-screen/assets", dependencies=_MANAGER_READ)
async def list_head_screen_assets(request: Request) -> dict[str, Any]:
    return request.app.state.head_screen.snapshot()


@router.post("/api/head-screen/play")
async def play_head_screen_asset(
    body: HeadScreenPlayBody,
    request: Request,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    try:
        return await request.app.state.head_screen.play_asset(
            body.asset_id,
            repeat=body.repeat,
            duration_sec=body.duration_sec,
            priority=body.priority,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None


# --- Bonus P2 Program Timeline & Runner ---


@router.get("/api/programs", dependencies=_MANAGER_READ)
async def list_programs(request: Request) -> dict[str, Any]:
    items = request.app.state.program_runner.list_programs()
    return {"items": items, "count": len(items)}


@router.get("/api/programs/{program_id}", dependencies=_MANAGER_READ)
async def get_program(program_id: str, request: Request) -> dict[str, Any]:
    prog = request.app.state.program_runner.get_program(program_id)
    if prog is None:
        raise HTTPException(status_code=404, detail="program_not_found")
    return prog


@router.post("/api/programs")
async def create_program(
    request: Request,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    body = await request.json()
    try:
        saved = request.app.state.program_runner.save_program(body)
    except jsonschema.ValidationError as exc:
        raise HTTPException(status_code=422, detail=f"invalid_program_schema: {exc.message}") from None
    return {"ok": True, "program": saved}


@router.put("/api/programs/{program_id}")
async def update_program(
    program_id: str,
    request: Request,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=422, detail="invalid_program_body")
    body["program_id"] = program_id
    try:
        saved = request.app.state.program_runner.save_program(body)
    except jsonschema.ValidationError as exc:
        raise HTTPException(status_code=422, detail=f"invalid_program_schema: {exc.message}") from None
    return {"ok": True, "program": saved}


@router.delete("/api/programs/{program_id}")
async def delete_program(
    program_id: str,
    request: Request,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    deleted = request.app.state.program_runner.delete_program(program_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="program_not_found")
    return {"ok": True, "program_id": program_id}


@router.post("/api/programs/{program_id}/start")
async def start_program(
    program_id: str,
    request: Request,
    body: ProgramStartBody | None = None,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    opts = body or ProgramStartBody()
    try:
        run = await request.app.state.program_runner.start_program(
            program_id,
            trigger_source=opts.trigger_source,
            time_scale=opts.time_scale,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="program_not_found") from None
    except ProgramBusyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"ok": True, "run": run}


@router.post("/api/programs/stop")
async def stop_active_program(
    request: Request,
    body: ProgramStopBody | None = None,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    opts = body or ProgramStopBody()
    return await request.app.state.program_runner.stop_active_program(reason=opts.reason)


@router.get("/api/programs/{program_id}/runs", dependencies=_MANAGER_READ)
async def list_program_runs_for_program(
    program_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    items = request.app.state.program_runner.list_runs(program_id=program_id, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/api/program-runs", dependencies=_MANAGER_READ)
async def list_all_program_runs(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    items = request.app.state.program_runner.list_runs(limit=limit)
    return {"items": items, "count": len(items)}


@router.post("/api/robot/estop")
async def trigger_robot_estop(
    request: Request,
    body: RobotEstopBody | None = None,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    """Manager-initiated soft E-STOP halting active programs and notifying Module A."""
    reason = (body.reason if body is not None else "manager_estop") or "manager_estop"
    program_stopped, robot_notified = await request.app.state.program_runner.manager_estop(manager=manager)
    gw = request.app.state.robot_gateway
    alert_id = f"alt_{uuid4().hex[:12]}"
    message = ("店长发起软急停，机器人已受理，请现场确认停稳。" if robot_notified
               else "店长发起软急停，机器人未确认受理，请立即现场检查并按需使用本机急停。")
    category = {"crowd_safety": "大堂客流密集", "operator_takeover": "前台人工接管",
                "abnormal_motion": "机器人动作异常"}.get(reason)
    if category:
        message = f"{category}。{message}"
    request.app.state.db.insert_alert(
        {
            "alert_id": alert_id,
            "source_module": "module_c",
            "category": "robot_health",
            "code": "MANAGER_ESTOP",
            "severity": "urgent",
            "location_poi": None,
            "message": message,
        }
    )
    await request.app.state.event_bus.publish(
        make_event(
            "robot_health_alert",
            "module_c",
            {
                "device_id": gw.state.device_id,
                "online": gw.is_online,
                "battery_pct": gw.state.battery_pct,
                "charging": gw.state.charging,
                "estop": gw.state.estop,
                "localization_ok": gw.state.localization_ok,
                "active_mode": gw.state.active_mode,
                "alerts": [{"code": "MANAGER_ESTOP", "severity": "critical", "message": message}],
            },
            status="failed",
        )
    )
    return {
        "ok": True,
        "reason": reason,
        "triggered_by": manager,
        "program_stopped": program_stopped,
        "robot_notified": robot_notified,
        "alert_id": alert_id,
    }


@router.post("/api/robot/unlock")
async def unlock_robot_safety(
    request: Request,
    body: RobotEstopBody | None = None,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    """Manager-initiated unlock of software estop/fault lock after on-site verification."""
    reason = (body.reason if body is not None else "manager_unlock") or "manager_unlock"
    gw = request.app.state.robot_gateway
    result = await gw.clear_safety_lock(manager=manager, reason=reason)
    if result.get("unlocked"):
        message = (
            "管理员已确认现场安全并解除安全锁定。"
            if result.get("robot_notified")
            else "机器人当前离线，已仅解除云端手动锁定。"
        )
        await request.app.state.event_bus.publish(
            make_event(
                "robot_health_alert",
                "module_c",
                {
                    "device_id": gw.state.device_id,
                    "online": gw.is_online,
                    "battery_pct": gw.state.battery_pct,
                    "charging": gw.state.charging,
                    "estop": gw.state.estop,
                    "localization_ok": gw.state.localization_ok,
                    "active_mode": gw.state.active_mode,
                    "alerts": [{"code": "MANAGER_UNLOCK", "severity": "info", "message": message}],
                },
                status="succeeded",
            )
        )
        return {**result, "reason": result.get("reason") or reason, "triggered_by": manager}
    return {**result, "triggered_by": manager}


@router.post("/api/robot/goto-poi")
async def dispatch_robot_goto_poi(
    body: GotoPoiBody,
    request: Request,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    """Manager-initiated lobby navigation dispatch to one of the 11 standard POIs."""
    poi_id = body.poi_id.strip()
    poi_map = get_poi_map()
    if poi_id not in poi_map:
        raise HTTPException(status_code=422, detail=f"unknown_poi_id:{poi_id}")

    gw = request.app.state.robot_gateway
    poi_meta = poi_map[poi_id]
    poi_name = str(poi_meta.get("name_zh") or poi_id)
    task_id = f"nav_mgr_{uuid4().hex[:10]}"
    try:
        ack = await dispatch_guide(
            gw, task_id=task_id, poi_id=poi_id, auto_return_origin=body.auto_return_origin,
            manager=manager, spoken_intro=body.spoken_intro,
        )
    except GuideRejected as exc:
        raise HTTPException(status_code=409, detail=f"带路指令未获受理（{exc}）") from None

    await request.app.state.event_bus.publish(
        make_event(
            "nav_task_event",
            "module_c",
            {
                "poi_id": poi_id,
                "poi_name": poi_name,
                "nav_status": "STARTED",
                "reason": "manager_dispatch",
                "auto_return_origin": body.auto_return_origin,
                "manager": manager,
            },
            task_id=task_id,
            status="started",
        )
    )
    return {
        "ok": True,
        "task_id": task_id,
        "poi_id": poi_id,
        "poi_name": poi_name,
        "auto_return_origin": body.auto_return_origin,
        "ack": ack,
    }


@router.post("/api/robot/cancel-nav")
async def cancel_robot_nav(
    request: Request,
    body: CancelNavBody | None = None,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    """Only A's navigation terminal may confirm cancellation and free the lease."""
    mutex_lock = request.app.state.mutex_lock
    gw = request.app.state.robot_gateway

    lease = mutex_lock.current_lease()
    if (lease is None or lease.priority not in {TaskPriority.NAV_GOTO, TaskPriority.PMS_RECEPTION}
            or not lease.metadata.get("nav_pending")):
        raise HTTPException(status_code=409, detail="当前没有可取消的带路任务")
    if lease.priority == TaskPriority.PMS_RECEPTION:
        run = await request.app.state.reception.cancel(lease.task_id[4:])
        return {"ok": True, "task_id": lease.task_id, "robot_notified": bool(run and run["cancel_status"] in
                ("sent", "confirmed")), "lock_released": False, "run": run}
    return_origin = bool(body.return_origin) if body is not None else False
    reason = (body.reason.strip() if (body is not None and body.reason.strip()) else "manager_cancel_nav")
    try:
        ack = await gw.cancel_task(
            lease.task_id, reason=reason, return_origin=return_origin, wait_ack=True,
        )
    except (RobotOfflineError, TimeoutError, OSError):
        raise HTTPException(status_code=409, detail="未收到机器人取消回执，请现场确认") from None
    if ack.get("accepted") is not True:
        raise HTTPException(status_code=409, detail="机器人未受理取消请求，请检查当前任务")
    return {
        "ok": True,
        "task_id": lease.task_id,
        "robot_notified": True,
        "return_origin": return_origin,
        "lock_released": mutex_lock.current_lease() is not lease,
    }


# --- /screen state & SSE stream + /ws/dashboard ---


@router.get("/api/screen/state")
async def get_screen_state(request: Request) -> dict[str, Any]:
    return dict(request.app.state.screen_state)


@router.get("/api/screen/stream")
async def stream_screen(request: Request) -> StreamingResponse:
    event_bus = request.app.state.event_bus
    queue = event_bus.subscribe(event_type="ui_screen_action")

    async def _gen():
        try:
            initial = json.dumps(request.app.state.screen_state, ensure_ascii=False)
            yield f"data: {initial}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=15.0)
                    payload = dict(evt.get("payload") or {})
                    payload.setdefault("timestamp", evt.get("timestamp") or now_iso())
                    payload.setdefault("event_id", evt.get("event_id"))
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            raise
        finally:
            event_bus.unsubscribe(queue)

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.websocket("/ws/dashboard")
async def dashboard_ws(websocket: WebSocket) -> None:
    cfg = websocket.app.state.config
    protected = shared_hotel(cfg)
    if protected:
        base = urlsplit(cfg.public_base_url)
        if websocket.headers.getlist("origin") != [f"{base.scheme}://{base.netloc}"]:
            await websocket.close(code=1008)
            return
    await websocket.accept()
    if not protected:
        await _serve_dashboard(websocket)
        return
    try:
        frame = await asyncio.wait_for(websocket.receive_json(), timeout=5)
        if (not isinstance(frame, dict) or frame.get("type") != "dashboard.auth"
                or not isinstance(frame.get("token"), str)):
            raise ValueError("missing authentication")
        claims = manager_claims(frame["token"], cfg)
        remaining = int(claims["exp"]) - time.time()
    except WebSocketDisconnect:
        return
    except (ValueError, TimeoutError, TypeError, KeyError, OverflowError, RecursionError):
        await websocket.close(code=1008)
        return
    try:
        await asyncio.wait_for(_serve_dashboard(websocket), timeout=remaining)
    except asyncio.TimeoutError:
        with suppress(RuntimeError, WebSocketDisconnect, OSError):
            await websocket.close(code=1008)


async def _serve_dashboard(websocket: WebSocket) -> None:
    app_state = websocket.app.state
    event_bus = app_state.event_bus
    queue = event_bus.subscribe()

    async def _forward_events() -> None:
        while True:
            try:
                evt = await asyncio.wait_for(queue.get(), timeout=30.0)
                await websocket.send_json({"type": "hub.event", "event": evt})
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "hub.ping", "timestamp": now_iso()})

    forward_task: asyncio.Task[None] | None = None
    try:
        await websocket.send_json(
            {
                "type": "dashboard.snapshot",
                "data": build_dashboard_summary(app_state),
            }
        )
        forward_task = asyncio.create_task(_forward_events(), name="ws-dashboard-push")
        while True:
            msg = await websocket.receive_text()
            if msg.strip().lower() == "refresh":
                await websocket.send_json(
                    {
                        "type": "dashboard.snapshot",
                        "data": build_dashboard_summary(app_state),
                    }
                )
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        if forward_task is not None:
            forward_task.cancel()
            with suppress(asyncio.CancelledError):
                await forward_task
        event_bus.unsubscribe(queue)


_PMS_EMBED_BRIDGE = """<script>
(function(){
  var prefix = "__PMS_PREFIX__";
  var params = new URLSearchParams(location.search);
  var embedded = params.get("embed") === "1" && window.parent !== window;
  var tabs = ["#lobby", "#rooms", "#tasks", "#supplies"];
  function normalizeTab(hash) {
    return tabs.includes(hash) ? hash.slice(1) : "lobby";
  }
  function applyEmbedTab() {
    if (!embedded) return;
    document.documentElement.setAttribute("data-embed-tab", normalizeTab(location.hash));
  }
  if (embedded) {
    applyEmbedTab();
    var st = document.createElement("style");
    st.textContent = [
      "html, body { background: #f4f7f6 !important; }",
      "#top, #guide, #lobby > .heading, #maintenance, footer { display: none !important; }",
      "main.wrap { width: 100% !important; max-width: 1320px !important; margin: 0 auto !important; padding: 4px 12px 24px !important; }",
      "@media (min-width: 640px) { main.wrap { padding-inline: 24px !important; } }",
      "@media (min-width: 1280px) { main.wrap { padding-inline: 32px !important; } }",
      "#rooms > .heading { padding: 4px 0 14px !important; }",
      "#rooms > .heading h1 { font-size: 18px !important; font-weight: 600 !important; }",
      'html[data-embed-tab="lobby"] #tasks, html[data-embed-tab="lobby"] #supplies { display: none !important; }',
      'html[data-embed-tab="lobby"] #orders { height: auto !important; min-height: 300px !important; max-height: clamp(320px, calc(100vh - 340px), 560px) !important; }',
      'html[data-embed-tab="tasks"] #lobby > .summary, html[data-embed-tab="tasks"] #lobby > .grid, html[data-embed-tab="tasks"] #supplies { display: none !important; }',
      'html[data-embed-tab="tasks"] #tasks { margin-top: 0 !important; }',
      'html[data-embed-tab="tasks"] #records { max-height: calc(100vh - 210px) !important; min-height: 260px !important; }',
      'html[data-embed-tab="supplies"] #lobby > .summary, html[data-embed-tab="supplies"] #lobby > .grid, html[data-embed-tab="supplies"] #tasks { display: none !important; }',
      'html[data-embed-tab="supplies"] #supplies { margin-top: 0 !important; }',
      "::-webkit-scrollbar { width: 6px; height: 6px; }",
      "::-webkit-scrollbar-thumb { background: rgba(22, 49, 42, 0.24); border-radius: 9999px; }",
      "::-webkit-scrollbar-track { background: rgba(228, 221, 208, 0.3); }"
    ].join("\\n");
    document.head.appendChild(st);
  }
  var origFetch = window.fetch;
  window.fetch = function(input, init) {
    if (typeof input === "string") {
      if (input.indexOf("/api/") === 0 || input.indexOf("/static/") === 0) {
        input = prefix + input;
      }
    } else if (input && typeof input.url === "string") {
      try {
        var u = new URL(input.url, location.origin);
        if (u.origin === location.origin && (u.pathname.indexOf("/api/") === 0 || u.pathname.indexOf("/static/") === 0)) {
          input = new Request(prefix + u.pathname + u.search, input);
        }
      } catch (e) {}
    }
    return origFetch.call(this, input, init);
  };
  if (!embedded) return;
  function postStatus() {
    var acc = document.getElementById("account");
    var text = acc ? (acc.textContent || "").trim() : "";
    var loggedIn = acc ? acc.classList.contains("active") || (text.indexOf("退出") !== -1) : false;
    window.parent.postMessage({ type: "pms:status", loggedIn: loggedIn, hash: "#" + normalizeTab(location.hash) }, location.origin);
  }
  window.addEventListener("message", function(ev) {
    if (ev.source !== window.parent || ev.origin !== location.origin || !ev.data || typeof ev.data !== "object") return;
    if (ev.data.type === "pms:nav" && tabs.includes(ev.data.hash)) {
      var target = ev.data.hash;
      location.hash = target;
      applyEmbedTab();
      window.scrollTo({ top: 0, behavior: "auto" });
      if (window.requestAnimationFrame) {
        window.requestAnimationFrame(function() { window.scrollTo(0, 0); });
      }
      postStatus();
    } else if (ev.data.type === "pms:click" && ["settings", "account", "nearby"].includes(ev.data.id)) {
      var btn = document.getElementById(ev.data.id);
      if (btn) btn.click();
    }
  });
  window.addEventListener("hashchange", function() {
    applyEmbedTab();
    if (embedded) {
      window.scrollTo(0, 0);
    }
    postStatus();
  });
  document.addEventListener("DOMContentLoaded", function() {
    applyEmbedTab();
    postStatus();
    var acc = document.getElementById("account");
    if (acc && window.MutationObserver) {
      new MutationObserver(postStatus).observe(acc, { childList: true, characterData: true, subtree: true, attributes: true });
    }
  });
})();
</script>"""


def _pms_prefix(request: Request) -> str:
    public = urlsplit(request.app.state.config.pms_public_view_url)
    if public.path.rstrip("/") not in ("/pms", "/hotel/pms") or public.query or public.fragment:
        raise HTTPException(status_code=503, detail="invalid_pms_public_path")
    return public.path.rstrip("/")


def _rewrite_pms_html(html: str, prefix: str = "/pms") -> str:
    if prefix not in ("/pms", "/hotel/pms"):
        raise ValueError("Unsupported public PMS prefix")
    rewritten = html.replace('href="/static/', f'href="{prefix}/static/').replace('src="/static/', f'src="{prefix}/static/')
    script = _PMS_EMBED_BRIDGE.replace("__PMS_PREFIX__", prefix)
    if "</head>" in rewritten:
        return rewritten.replace("</head>", f"{script}\n</head>", 1)
    return script + rewritten


@router.get("/pms", include_in_schema=False)
async def redirect_pms_root(request: Request) -> RedirectResponse:
    qs = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(url=f"{_pms_prefix(request)}/{qs}", status_code=307)


@router.api_route("/pms/", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
@router.api_route("/pms/{subpath:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"], include_in_schema=False)
async def proxy_module_b_pms(request: Request, subpath: str = "") -> Response:
    """Transparently proxy Module B (Hotel-PMS) under /pms/ without modifying B source."""
    bridge = request.app.state.pms_bridge
    prefix = _pms_prefix(request)
    public = urlsplit(request.app.state.config.pms_public_view_url)
    origin = request.headers.get("origin")
    if (request.headers.get("sec-fetch-site") == "cross-site"
            or (origin is not None and origin != f"{public.scheme}://{public.netloc}")):
        raise HTTPException(status_code=403, detail="invalid_origin")
    if any(part in (".", "..") for part in subpath.split("/")) or "\\" in subpath:
        raise HTTPException(status_code=400, detail="invalid_pms_path")
    subpath = subpath.lstrip("/")
    # The front desk must never compete with Hub for claim/ack.
    if request.method != "GET" and not subpath.startswith(("api/staff/", "api/sandbox/")):
        raise HTTPException(status_code=403, detail="not_frontdesk_operation")
    staff = request.cookies.get("hotel_b_staff", "")
    try:
        if (request.app.state.config.pms_inventory_source != "sandbox" and
                re.match(r"^api/(orders|rooms|tasks)(/|$)", subpath)):
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", staff):
                raise HTTPException(401, "staff_session_required")
            verified = await bridge.request_frontdesk("GET", "api/staff/session", b"", body=b"",
                content_type=None, accept="application/json", staff_session=staff)
            try:
                authenticated = verified.is_success and verified.json().get("authenticated") is True
            except (ValueError, AttributeError):
                authenticated = False
            if not authenticated:
                raise HTTPException(401, "staff_session_required")
        upstream = await bridge.request_frontdesk(
            request.method, subpath, request.scope["query_string"], body=await request.body(),
            content_type=request.headers.get("content-type"), accept=request.headers.get("accept"),
            staff_session=staff if re.fullmatch(r"[A-Za-z0-9_-]{1,128}", staff) else None,
        )
    except httpx.HTTPError:
        if "text/html" in (request.headers.get("accept") or ""):
            offline_html = (
                "<!doctype html><html lang='zh-CN'><meta charset='utf-8'>"
                "<body style='margin:0;background:#f4f7f6;color:#1a3335;font-family:sans-serif;display:grid;place-items:center;min-height:80vh'>"
                "<div style='background:#fff;border:1px solid #e1e8e6;border-radius:16px;padding:28px 34px;text-align:center;max-width:420px'>"
                "<h2 style='margin:0 0 8px;color:#08685c'>PMS 房态系统暂未连接</h2>"
                "<p style='margin:0;font-size:13px;color:#617578'>请确认酒店业务系统服务已启动后点击刷新重试。</p>"
                "</div></body></html>"
            )
            return Response(content=offline_html, status_code=502, media_type="text/html")
        return Response(content='{"detail":"pms_offline"}', status_code=502, media_type="application/json")

    ctype = upstream.headers.get("content-type", "")
    content: bytes | str = upstream.content
    if "text/html" in ctype.lower():
        content = _rewrite_pms_html(upstream.text, prefix)

    resp_headers: dict[str, str] = {}
    if ctype:
        resp_headers["Content-Type"] = ctype
    if "cache-control" in upstream.headers:
        resp_headers["Cache-Control"] = upstream.headers["cache-control"]

    resp = Response(content=content, status_code=upstream.status_code, headers=resp_headers)
    for raw_cookie in upstream.headers.get_list("set-cookie"):
        cookie = SimpleCookie()
        try:
            cookie.load(raw_cookie)
        except CookieError:
            continue
        session = cookie.get("hotel_b_staff")
        if session is None or session["path"] != "/api" or session["domain"]:
            continue
        session["path"] = f"{prefix}/api"
        session["httponly"] = True
        session["samesite"] = "Strict"
        if public.scheme == "https" or request.url.scheme == "https":
            session["secure"] = True
        resp.headers.append("set-cookie", session.OutputString())
    return resp
