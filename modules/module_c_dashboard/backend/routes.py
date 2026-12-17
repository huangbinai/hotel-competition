"""Module C REST, WebSocket (/ws/dashboard), and SSE (/api/screen/stream) routes."""

from __future__ import annotations

import asyncio
import json
from contextlib import suppress
from typing import Any
from uuid import uuid4

import jsonschema
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from hub.a_ws_gateway import RobotOfflineError
from hub.checkin_fsm import CheckinConflictError, CheckinFsmError
from hub.config import get_poi_map, now_iso
from hub.event_bus import make_event
from hub.mutex_lock import TaskPriority
from hub.program_runner import ProgramBusyError

from .analytics import build_dashboard_summary
from .auth import (
    create_access_token,
    require_hub_ingest_token,
    require_manager,
    verify_manager_credentials,
)

router = APIRouter()


class LoginBody(BaseModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=1)


class AlertAckBody(BaseModel):
    note: str | None = None


class CheckinStartBody(BaseModel):
    session_id: str | None = None
    task_id: str | None = None
    lang: str = "zh"
    guest_salutation: str | None = None
    detail: str | None = None


class CheckinTransitionBody(BaseModel):
    target_state: str = Field(min_length=1)
    detail: str | None = None
    reason: str | None = None
    lang: str | None = None


class WhitelistUpdateBody(BaseModel):
    guest_floors: list[int] = Field(min_length=1)
    staff_floors: list[int] = Field(min_length=1)
    auto_sync: bool = True


class ProgramStartBody(BaseModel):
    trigger_source: str = "manual"
    time_scale: float = Field(default=1.0, gt=0.0, le=10.0)


class ProgramStopBody(BaseModel):
    reason: str = "manager_estop"


class RobotEstopBody(BaseModel):
    reason: str = "manager_estop"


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

    if body.get("event_type") == "dialogue_turn_metrics" and isinstance(body.get("payload"), dict):
        event = body
    else:
        event = make_event(
            "dialogue_turn_metrics",
            "module_d",
            {
                "trigger_type": body.get("trigger_type", "asr2llm"),
                "lang": body.get("lang", "zh"),
                "wakeup_to_first_audio_ms": body.get(
                    "wakeup_to_first_audio_ms",
                    body.get("total_elapsed_ms", 0.0),
                ),
                "total_elapsed_ms": body.get("total_elapsed_ms", 0.0),
                "route": body.get("route", "unknown"),
                "demand_category": body.get("demand_category", "其他"),
                "nav_poi_hint": body.get("nav_poi_hint"),
                "ota_triggered": bool(body.get("ota_triggered", False)),
                "resolved": bool(body.get("resolved", True)),
                "escalated_to_human": bool(body.get("escalated_to_human", False)),
            },
            event_id=body.get("event_id"),
            session_id=body.get("session_id"),
            timestamp=body.get("timestamp"),
            elapsed_ms=body.get("total_elapsed_ms"),
            status="succeeded" if body.get("resolved", True) else "failed",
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

    if body.get("event_type") == "ui_screen_action" and isinstance(body.get("payload"), dict):
        event = body
    else:
        event = make_event(
            "ui_screen_action",
            "module_d",
            {
                "action": body.get("action", "SHOW_OTA_QR"),
                "lang": body.get("lang", "zh"),
                "duration_sec": int(body.get("duration_sec", 30)),
                "title": body.get("title"),
                "subtitle": body.get("subtitle"),
                "countdown_sec": body.get("countdown_sec"),
                "trigger_source": body.get("trigger_source", "ota_webhook"),
                "spoken_text": body.get("spoken_text", ""),
            },
            event_id=body.get("event_id"),
            session_id=body.get("session_id"),
            timestamp=body.get("timestamp"),
            status="in_progress",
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

    if body.get("event_type") == "nav_task_event" and isinstance(body.get("payload"), dict):
        event = body
    else:
        poi_id = str(body.get("poi_id") or "")
        poi_meta = get_poi_map().get(poi_id, {})
        event = make_event(
            "nav_task_event",
            "module_d",
            {
                "poi_id": poi_id,
                "poi_name": poi_meta.get("name_zh", poi_id),
                "nav_status": "STARTED",
                "reason": body.get("reason", "dialogue_nav_intent"),
            },
            event_id=body.get("event_id"),
            session_id=body.get("session_id"),
            task_id=body.get("task_id"),
            status="started",
        )

    try:
        normalized, is_new = await request.app.state.event_bus.publish(event)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from None
    return {"ok": True, "event_id": normalized["event_id"], "deduplicated": not is_new}


# --- Challenge 4 Dashboard & Alerts ---


@router.get("/api/dashboard/summary")
async def dashboard_summary(request: Request) -> dict[str, Any]:
    return build_dashboard_summary(request.app.state)


@router.get("/api/events")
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


@router.get("/api/alerts")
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


@router.post("/api/alerts/{alert_id}/ack")
async def acknowledge_alert(
    alert_id: str,
    request: Request,
    body: AlertAckBody | None = None,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    updated = request.app.state.db.acknowledge_alert(alert_id, manager)
    if updated is None:
        raise HTTPException(status_code=404, detail="alert_not_found")
    await request.app.state.event_bus.publish(
        make_event(
            "front_desk_assist",
            "module_c",
            {
                "alert_id": updated["alert_id"],
                "reason": updated["code"]
                if updated["code"]
                in {
                    "checkin_retry_exceeded",
                    "card_empty",
                    "foreign_passport_assist",
                    "elevator_failed",
                    "robot_fault",
                    "policy_block",
                }
                else "robot_fault",
                "severity": "urgent" if updated["severity"] in {"urgent", "critical"} else "warn",
                "location_poi": updated.get("location_poi"),
                "message": updated["message"],
                "acknowledged": True,
            },
            status="succeeded",
        ),
        persist=False,
    )
    return {"ok": True, "alert": updated}


# --- Challenge 2 Self Check-in FSM ---


@router.get("/api/checkin/sessions")
async def list_checkin_sessions(
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    items = request.app.state.checkin_fsm.list_sessions(limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/api/checkin/sessions/{session_id}")
async def get_checkin_session(session_id: str, request: Request) -> dict[str, Any]:
    sess = request.app.state.checkin_fsm.get_session(session_id)
    if sess is None:
        raise HTTPException(status_code=404, detail="checkin_session_not_found")
    return sess


@router.post("/api/checkin/sessions")
async def start_checkin_session(
    body: CheckinStartBody,
    request: Request,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    try:
        sess = await request.app.state.checkin_fsm.start_session(
            session_id=body.session_id,
            task_id=body.task_id,
            lang=body.lang,
            guest_salutation=body.guest_salutation,
            detail=body.detail,
        )
    except CheckinConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None
    return {"ok": True, "session": sess}


@router.post("/api/checkin/sessions/{session_id}/transition")
async def transition_checkin_session(
    session_id: str,
    body: CheckinTransitionBody,
    request: Request,
    manager: str = Depends(require_manager),
) -> dict[str, Any]:
    try:
        sess = await request.app.state.checkin_fsm.transition(
            session_id,
            body.target_state,
            detail=body.detail,
            reason=body.reason,
            lang=body.lang,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="checkin_session_not_found") from None
    except CheckinFsmError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    return {"ok": True, "session": sess}


# --- Challenge 3 Floor Whitelist ---


@router.get("/api/whitelist/floors")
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


# --- Bonus P2 Program Timeline & Runner ---


@router.get("/api/programs")
async def list_programs(request: Request) -> dict[str, Any]:
    items = request.app.state.program_runner.list_programs()
    return {"items": items, "count": len(items)}


@router.get("/api/programs/{program_id}")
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


@router.get("/api/programs/{program_id}/runs")
async def list_program_runs_for_program(
    program_id: str,
    request: Request,
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    items = request.app.state.program_runner.list_runs(program_id=program_id, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/api/program-runs")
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
    program_stopped = False
    if request.app.state.program_runner.is_running:
        stop_res = await request.app.state.program_runner.stop_active_program(reason=reason)
        program_stopped = bool(stop_res.get("stopped"))

    await request.app.state.mutex_lock.acquire(
        f"manual_estop_{uuid4().hex[:8]}",
        TaskPriority.MANUAL_OVERRIDE,
        "module_c",
        "manual_estop",
        atomic=False,
        force=True,
        metadata={"manager": manager, "reason": reason},
    )

    robot_notified = False
    gw = request.app.state.robot_gateway
    if gw.is_online:
        with suppress(RobotOfflineError):
            await gw.send_estop(reason=reason, wait_ack=False)
            robot_notified = True

    alert_id = f"alt_{uuid4().hex[:12]}"
    message = f"店长 {manager} 触发云端软急停（{reason}）"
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
                "estop": True,
                "localization_ok": gw.state.localization_ok,
                "active_mode": "ESTOP",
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
    await websocket.accept()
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
