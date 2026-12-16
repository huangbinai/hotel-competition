"""Outbound WSS gateway for Module A (A3-Ultra) with auth, watchdog, and idempotency."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import time
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect

from .config import HubConfig, get_poi_map, now_iso, now_shanghai
from .db import HubDatabase
from .event_bus import EventBus, make_event
from .mutex_lock import LockLease, RobotMutexLock, TaskPriority

logger = logging.getLogger(__name__)

_NAV_TERMINAL_STATUSES = frozenset({"ARRIVED", "CANCELLED", "FAILED"})
_ELEVATOR_TERMINAL_PHASES = frozenset({"WHITELIST_BLOCKED", "EXITING_RETURNING", "FAILED"})
_ACTION_STATUS_TO_PHASE = {
    "STARTED": "ITEM_STARTED",
    "COMPLETED": "COMPLETED",
    "ABORTED": "STOPPED",
    "FAILED": "FAILED",
}
_NAV_STATUS_TO_EVENT_STATUS = {
    "STARTED": "started",
    "AVOIDING_OBSTACLE": "in_progress",
    "RETURNING_ORIGIN": "in_progress",
    "ARRIVED": "succeeded",
    "CANCELLED": "cancelled",
    "FAILED": "failed",
}


class RobotOfflineError(RuntimeError):
    """Raised when dispatching a command while Module A is disconnected."""


@dataclass(slots=True)
class RobotRuntimeState:
    """Latest telemetry snapshot reported by Module A."""

    device_id: str
    online: bool = False
    battery_pct: float | None = 100.0
    charging: bool | None = False
    estop: bool | None = False
    localization_ok: bool = False
    pose: dict[str, Any] | None = field(default_factory=lambda: {"x": 0.0, "y": 0.0, "yaw": 0.0, "floor": "1F"})
    active_mode: str = "OFFLINE"
    current_task_id: str | None = None
    alerts: list[dict[str, Any]] = field(default_factory=list)
    connected_at: str | None = None
    last_heartbeat_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "online": self.online,
            "battery_pct": self.battery_pct,
            "charging": self.charging,
            "estop": self.estop,
            "localization_ok": self.localization_ok,
            "pose": dict(self.pose) if isinstance(self.pose, dict) else None,
            "active_mode": self.active_mode,
            "current_task_id": self.current_task_id,
            "alerts": list(self.alerts),
            "connected_at": self.connected_at,
            "last_heartbeat_at": self.last_heartbeat_at,
        }


@dataclass(slots=True)
class _CommandRecord:
    cmd_id: str
    cmd_type: str
    future: asyncio.Future[dict[str, Any]] | None = None
    ack: dict[str, Any] | None = None


class RobotWSGateway:
    """Hub-side WebSocket gateway managing Module A connection and commands."""

    def __init__(
        self,
        config: HubConfig,
        event_bus: EventBus,
        mutex_lock: RobotMutexLock,
        db: HubDatabase | None = None,
        *,
        max_cmd_cache: int = 512,
    ) -> None:
        self.config = config
        self.event_bus = event_bus
        self.mutex_lock = mutex_lock
        self.db = db
        self.max_cmd_cache = max(16, int(max_cmd_cache))

        self.state = RobotRuntimeState(device_id=config.robot_device_id)
        self._websocket: WebSocket | None = None
        self._conn_id: str | None = None
        self._send_lock = asyncio.Lock()
        self._last_heartbeat_mono: float | None = None
        self._timeout_alerted: bool = False
        self._estop_active: bool = False
        self._last_alert_signature: str | None = None
        self._last_pong_dt: datetime | None = None

        self._cmd_records: OrderedDict[str, _CommandRecord] = OrderedDict()
        self._seen_msg_ids: OrderedDict[str, None] = OrderedDict()
        self._max_seen_msg_ids: int = 1024
        self._clearance_futures: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._watchdog_task: asyncio.Task[None] | None = None
        self.wire_commands_sent: int = 0

        self.mutex_lock.set_preemption_callback(self._on_mutex_preempt)

    @property
    def is_online(self) -> bool:
        return self._websocket is not None and self.state.online

    async def start(self) -> None:
        """Start the 5-second heartbeat timeout watchdog loop."""
        if self._watchdog_task is None or self._watchdog_task.done():
            self._watchdog_task = asyncio.create_task(self._watchdog_loop(), name="hub-a-watchdog")

    async def stop(self) -> None:
        """Stop the watchdog loop and close any active WebSocket session."""
        if self._watchdog_task is not None:
            self._watchdog_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._watchdog_task
            self._watchdog_task = None

        ws = self._websocket
        if ws is not None:
            with suppress(Exception):
                await ws.close(code=1001, reason="server_shutdown")
        self._mark_disconnected("server_shutdown")

    def _extract_token(self, websocket: WebSocket) -> str | None:
        auth_header = websocket.headers.get("authorization")
        if auth_header:
            parts = auth_header.strip().split(None, 1)
            if len(parts) == 2 and parts[0].lower() == "bearer":
                return parts[1].strip()
        query_token = websocket.query_params.get("token")
        if query_token:
            return query_token.strip()
        return None

    def _authenticate(self, websocket: WebSocket) -> tuple[bool, str]:
        device_id = (websocket.query_params.get("device_id") or "").strip()
        if not device_id:
            return False, "missing_device_id"
        expected_id = self.config.robot_device_id.strip()
        if expected_id != "*" and device_id != expected_id:
            return False, "invalid_device_id"

        token = self._extract_token(websocket)
        if not token:
            return False, "missing_token"
        if not hmac.compare_digest(token, self.config.robot_device_token):
            return False, "invalid_token"
        return True, device_id

    async def handle_websocket(self, websocket: WebSocket) -> None:
        """Authenticate and serve a Module A WebSocket connection."""
        ok, detail = self._authenticate(websocket)
        if not ok:
            logger.warning("Rejected /ws/robot handshake: %s", detail)
            await websocket.close(code=1008, reason=detail)
            return

        device_id = detail
        await websocket.accept()

        previous_ws = self._websocket
        conn_id = uuid4().hex
        self._websocket = websocket
        self._conn_id = conn_id
        self._last_heartbeat_mono = time.monotonic()
        self._timeout_alerted = False
        self.state.device_id = device_id
        self.state.online = True
        self.state.active_mode = "IDLE"
        self.state.connected_at = now_iso()

        if previous_ws is not None and previous_ws is not websocket:
            with suppress(Exception):
                await previous_ws.close(code=4000, reason="replaced")

        await self._publish_health_event(online=True, alerts=[])

        try:
            while True:
                raw_text = await websocket.receive_text()
                try:
                    frame = json.loads(raw_text)
                except json.JSONDecodeError:
                    logger.warning("Ignoring invalid JSON frame from %s", device_id)
                    continue
                if isinstance(frame, dict):
                    await self._handle_incoming_frame(frame)
        except WebSocketDisconnect:
            logger.info("Robot %s disconnected", device_id)
        except Exception:
            logger.exception("Unexpected error on /ws/robot for %s", device_id)
        finally:
            if self._conn_id == conn_id:
                self._mark_disconnected("ws_closed")
                await self._publish_health_event(online=False, alerts=self.state.alerts)

    def _mark_disconnected(self, reason: str) -> None:
        self._websocket = None
        self._conn_id = None
        self._last_heartbeat_mono = None
        self.state.online = False
        self.state.active_mode = "OFFLINE"
        self._cancel_pending_futures(RobotOfflineError(f"Robot disconnected: {reason}"))

    def _cancel_pending_futures(self, exc: Exception) -> None:
        for rec in self._cmd_records.values():
            if rec.future is not None and not rec.future.done():
                rec.future.set_exception(exc)
        for fut in list(self._clearance_futures.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._clearance_futures.clear()

    async def _watchdog_loop(self) -> None:
        timeout = max(0.2, float(self.config.robot_heartbeat_timeout_sec))
        interval = min(0.5, max(0.05, timeout / 4.0))
        while True:
            await asyncio.sleep(interval)
            ws = self._websocket
            last_hb = self._last_heartbeat_mono
            if ws is None or last_hb is None:
                continue
            elapsed = time.monotonic() - last_hb
            if elapsed > timeout and not self._timeout_alerted:
                self._timeout_alerted = True
                self.state.online = False
                self.state.active_mode = "OFFLINE"
                self._cancel_pending_futures(RobotOfflineError("heartbeat_timeout"))
                alert_item = {
                    "code": "HEARTBEAT_TIMEOUT",
                    "severity": "critical",
                    "message": f"Module A heartbeat timed out after {elapsed:.2f}s (limit {timeout:.2f}s)",
                }
                if self.db is not None:
                    self.db.insert_alert(
                        {
                            "source_module": "module_a",
                            "category": "robot_health",
                            "code": "HEARTBEAT_TIMEOUT",
                            "severity": "critical",
                            "location_poi": None,
                            "message": alert_item["message"],
                        }
                    )
                await self._publish_health_event(online=False, alerts=[alert_item])
                with suppress(Exception):
                    await ws.close(code=4008, reason="heartbeat_timeout")

    def _next_pong_server_time(self) -> str:
        """Return a strictly monotonically increasing ISO-8601 server_time for hub.pong."""
        current = now_shanghai()
        if self._last_pong_dt is not None and current <= self._last_pong_dt:
            current = self._last_pong_dt + timedelta(milliseconds=1)
        self._last_pong_dt = current
        return current.isoformat(timespec="milliseconds")

    async def _handle_incoming_frame(self, frame: dict[str, Any]) -> None:
        msg_type = frame.get("type")
        msg_id = frame.get("msg_id")
        payload = frame.get("payload")
        if not isinstance(payload, dict):
            payload = {}

        if msg_type != "robot.heartbeat" and isinstance(msg_id, str) and msg_id:
            if msg_id in self._seen_msg_ids:
                logger.debug("Ignoring duplicate msg_id=%s type=%s from robot", msg_id, msg_type)
                return
            self._seen_msg_ids[msg_id] = None
            if len(self._seen_msg_ids) > self._max_seen_msg_ids:
                self._seen_msg_ids.popitem(last=False)

        if msg_type == "robot.heartbeat":
            await self._handle_heartbeat(frame, payload)
        elif msg_type == "cmd.ack":
            self._handle_cmd_ack(payload)
        elif msg_type == "nav.status":
            await self._handle_nav_status(payload)
        elif msg_type == "safety.clearance_2m_result":
            await self._handle_clearance_result(payload)
        elif msg_type == "action.progress":
            await self._handle_action_progress(payload)
        elif msg_type == "elevator.status":
            await self._handle_elevator_status(payload)
        else:
            logger.debug("Unhandled robot message type: %s", msg_type)

    async def _handle_heartbeat(self, frame: dict[str, Any], payload: dict[str, Any]) -> None:
        self._last_heartbeat_mono = time.monotonic()
        self._timeout_alerted = False

        device_id = str(frame.get("device_id") or self.state.device_id)
        raw_battery = payload.get("battery_pct")
        battery_pct = float(raw_battery) if raw_battery is not None else None
        raw_charging = payload.get("charging")
        charging = None if raw_charging is None else bool(raw_charging)
        raw_estop = payload.get("estop")
        estop = None if raw_estop is None else bool(raw_estop)
        if "pose" in payload:
            raw_pose = payload.get("pose")
            pose = dict(raw_pose) if isinstance(raw_pose, dict) else None
        else:
            pose = self.state.pose
        localization_ok = bool(payload.get("localization_ok", pose is not None))
        active_mode = str(payload.get("active_mode") or "IDLE")
        current_task_id = payload.get("current_task_id")
        alerts = payload.get("alerts") if isinstance(payload.get("alerts"), list) else []

        self.state.device_id = device_id
        self.state.online = True
        self.state.battery_pct = battery_pct
        self.state.charging = charging
        self.state.estop = estop
        self.state.localization_ok = localization_ok
        self.state.pose = dict(pose) if isinstance(pose, dict) else None
        self.state.active_mode = active_mode
        self.state.current_task_id = current_task_id
        self.state.alerts = list(alerts)
        self.state.last_heartbeat_at = now_iso()

        self.mutex_lock.set_battery_state(battery_pct, charging)

        # Reply hub.pong within < 0.5s with strictly increasing timestamp
        await self._send_frame(
            "hub.pong",
            {"server_time": self._next_pong_server_time()},
            device_id=device_id,
        )

        observe_only = any(isinstance(a, dict) and a.get("code") == "OBSERVE_ONLY" for a in alerts)
        in_estop = (estop is True) or active_mode in {"ESTOP", "FAULT"}
        estop_task_id = f"estop_{device_id}"
        if in_estop and not self._estop_active:
            self._estop_active = True
            await self.mutex_lock.acquire(
                estop_task_id,
                TaskPriority.ESTOP_FAULT,
                "module_a",
                "observe_only" if (observe_only and estop is not True) else "estop_fault",
                atomic=True,
                force=True,
                metadata={"active_mode": active_mode, "observe_only": observe_only},
            )
            if self.db is not None:
                if observe_only and estop is not True:
                    self.db.insert_alert(
                        {
                            "source_module": "module_a",
                            "category": "robot_health",
                            "code": "ROBOT_OBSERVE_ONLY",
                            "severity": "warn",
                            "location_poi": None,
                            "message": "Robot connected in read-only observe mode (motion unauthorized)",
                        }
                    )
                else:
                    self.db.insert_alert(
                        {
                            "source_module": "module_a",
                            "category": "robot_health",
                            "code": "ROBOT_ESTOP" if estop else "ROBOT_FAULT",
                            "severity": "critical",
                            "location_poi": None,
                            "message": f"Robot entered {active_mode} (estop={estop})",
                        }
                    )
            await self._publish_health_event(online=True, alerts=alerts)
        elif not in_estop and self._estop_active:
            self._estop_active = False
            await self.mutex_lock.release(estop_task_id, reason="estop_cleared")
            await self._publish_health_event(online=True, alerts=alerts)

        alert_sig = json.dumps(alerts, sort_keys=True, ensure_ascii=False) if alerts else ""
        if alert_sig and alert_sig != self._last_alert_signature:
            self._last_alert_signature = alert_sig
            await self._publish_health_event(online=True, alerts=alerts)
        elif not alert_sig:
            self._last_alert_signature = None

    def _handle_cmd_ack(self, payload: dict[str, Any]) -> None:
        cmd_id = str(payload.get("cmd_id") or "")
        if not cmd_id:
            return
        ack = {
            "cmd_id": cmd_id,
            "accepted": bool(payload.get("accepted", False)),
            "reject_reason": payload.get("reject_reason"),
        }
        rec = self._cmd_records.get(cmd_id)
        if rec is not None:
            rec.ack = ack
            if rec.future is not None and not rec.future.done():
                rec.future.set_result(ack)

    async def _handle_nav_status(self, payload: dict[str, Any]) -> None:
        poi_id = str(payload.get("poi_id") or "")
        nav_status = str(payload.get("status") or "STARTED")
        task_id = payload.get("task_id")
        elapsed_ms = payload.get("elapsed_ms")
        poi_meta = get_poi_map().get(poi_id, {})

        event = make_event(
            "nav_task_event",
            "module_a",
            {
                "poi_id": poi_id,
                "poi_name": poi_meta.get("name_zh", poi_id),
                "nav_status": nav_status,
                "reason": payload.get("reason"),
            },
            task_id=task_id,
            status=_NAV_STATUS_TO_EVENT_STATUS.get(nav_status, "in_progress"),
            elapsed_ms=elapsed_ms,
        )
        await self.event_bus.publish(event)

        if task_id and nav_status in _NAV_TERMINAL_STATUSES:
            await self.mutex_lock.release(str(task_id), reason=f"nav_{nav_status.lower()}")

    async def _handle_clearance_result(self, payload: dict[str, Any]) -> None:
        cmd_id = str(payload.get("cmd_id") or "")
        clearance_ok = bool(payload.get("clearance_ok", False))
        min_obstacle_m = payload.get("min_obstacle_m")
        program_id = str(payload.get("program_id") or "")
        result = {
            "cmd_id": cmd_id,
            "program_id": program_id,
            "clearance_ok": clearance_ok,
            "min_obstacle_m": min_obstacle_m,
            "reason": payload.get("reason"),
        }

        fut = self._clearance_futures.pop(cmd_id, None)
        if fut is not None and not fut.done():
            fut.set_result(result)

        phase = "CLEARANCE_CHECKED" if clearance_ok else "CLEARANCE_BLOCKED"
        event = make_event(
            "program_execution_event",
            "module_a",
            {
                "program_id": program_id,
                "program_name": program_id,
                "phase": phase,
                "item_index": None,
                "item_type": "clearance_2m",
                "clearance_ok": clearance_ok,
                "min_obstacle_m": min_obstacle_m,
            },
            status="succeeded" if clearance_ok else "failed",
        )
        await self.event_bus.publish(event)

    async def _handle_action_progress(self, payload: dict[str, Any]) -> None:
        raw_status = str(payload.get("status") or "STARTED")
        phase = _ACTION_STATUS_TO_PHASE.get(raw_status, "ITEM_STARTED")
        program_id = str(payload.get("program_id") or "")
        event_status = (
            "succeeded"
            if raw_status == "COMPLETED"
            else "failed"
            if raw_status == "FAILED"
            else "cancelled"
            if raw_status == "ABORTED"
            else "in_progress"
        )
        event = make_event(
            "program_execution_event",
            "module_a",
            {
                "program_id": program_id,
                "program_name": program_id,
                "phase": phase,
                "item_index": payload.get("item_index"),
                "item_type": payload.get("item_type"),
                "clearance_ok": None,
                "min_obstacle_m": None,
                "error": payload.get("error"),
            },
            status=event_status,
        )
        await self.event_bus.publish(event)

    async def _handle_elevator_status(self, payload: dict[str, Any]) -> None:
        task_id = payload.get("task_id")
        phase = str(payload.get("phase") or "CALLING_ELEVATOR")
        raw_floor = payload.get("target_floor")
        target_floor = int(raw_floor) if raw_floor is not None else 0
        role = str(payload.get("role") or "unknown")
        detail = payload.get("detail")

        event_status = (
            "failed"
            if phase in {"FAILED", "WHITELIST_BLOCKED"}
            else "succeeded"
            if phase in {"ARRIVED_FLOOR", "EXITING_RETURNING"}
            else "in_progress"
        )
        event = make_event(
            "elevator_task_event",
            "module_a",
            {
                "target_floor": target_floor,
                "role": role,
                "phase": phase,
                "detail": detail,
            },
            task_id=task_id,
            status=event_status,
        )
        await self.event_bus.publish(event)

        if phase == "FAILED" and self.db is not None:
            self.db.insert_alert(
                {
                    "source_module": "module_a",
                    "category": "elevator",
                    "code": "elevator_failed",
                    "severity": "urgent",
                    "location_poi": "elevator",
                    "message": detail or f"Elevator task failed for {target_floor}F",
                }
            )

        if task_id and phase in _ELEVATOR_TERMINAL_PHASES:
            await self.mutex_lock.release(str(task_id), reason=f"elevator_{phase.lower()}")

    async def _publish_health_event(self, *, online: bool, alerts: list[dict[str, Any]]) -> None:
        event = make_event(
            "robot_health_alert",
            "module_a",
            {
                "device_id": self.state.device_id,
                "online": online,
                "battery_pct": self.state.battery_pct,
                "charging": self.state.charging,
                "estop": self.state.estop,
                "localization_ok": self.state.localization_ok,
                "active_mode": self.state.active_mode,
                "alerts": list(alerts),
            },
            status="failed" if (not online or self.state.estop) else "in_progress",
        )
        await self.event_bus.publish(event)

    async def _on_mutex_preempt(self, preempted: LockLease, new_lease: LockLease) -> None:
        if not self.is_online:
            return
        if new_lease.priority == TaskPriority.ESTOP_FAULT and new_lease.owner_module != "module_a":
            await self.send_estop(reason=f"preempted_by_{new_lease.task_id}", wait_ack=False)
        elif new_lease.priority == TaskPriority.MANUAL_OVERRIDE:
            await self.cancel_task(preempted.task_id, reason="manual_override", wait_ack=False)

    async def _send_frame(
        self,
        msg_type: str,
        payload: dict[str, Any],
        *,
        device_id: str | None = None,
    ) -> None:
        ws = self._websocket
        if ws is None:
            raise RobotOfflineError("Robot WebSocket is not connected")
        frame = {
            "msg_id": f"hub_{uuid4().hex[:12]}",
            "type": msg_type,
            "device_id": device_id or self.state.device_id,
            "timestamp": now_iso(),
            "payload": payload,
        }
        encoded = json.dumps(frame, ensure_ascii=False)
        async with self._send_lock:
            current_ws = self._websocket
            if current_ws is None:
                raise RobotOfflineError("Robot WebSocket closed during send")
            await current_ws.send_text(encoded)

    async def send_command(
        self,
        cmd_type: str,
        payload: dict[str, Any],
        *,
        cmd_id: str | None = None,
        wait_ack: bool = True,
        ack_timeout_sec: float = 3.0,
    ) -> dict[str, Any]:
        """Send an idempotent cmd.* command to Module A and optionally await cmd.ack."""
        cid = str(cmd_id or payload.get("cmd_id") or f"cmd_{uuid4().hex[:12]}")

        existing = self._cmd_records.get(cid)
        if existing is not None:
            self._cmd_records.move_to_end(cid)
            if existing.ack is not None:
                return {**existing.ack, "deduplicated": True}
            if existing.future is not None and not existing.future.done():
                if wait_ack:
                    ack = await asyncio.wait_for(asyncio.shield(existing.future), timeout=ack_timeout_sec)
                    return {**ack, "deduplicated": True}
                return {"cmd_id": cid, "accepted": True, "in_flight": True, "deduplicated": True}

        if not self.is_online:
            raise RobotOfflineError(f"Cannot send {cmd_type}: robot is offline")

        loop = asyncio.get_running_loop()
        ack_future: asyncio.Future[dict[str, Any]] = loop.create_future()
        record = _CommandRecord(cmd_id=cid, cmd_type=cmd_type, future=ack_future)
        self._cmd_records[cid] = record
        while len(self._cmd_records) > self.max_cmd_cache:
            self._cmd_records.popitem(last=False)

        wire_payload = dict(payload)
        wire_payload["cmd_id"] = cid
        try:
            await self._send_frame(cmd_type, wire_payload)
        except Exception:
            self._cmd_records.pop(cid, None)
            if not ack_future.done():
                ack_future.cancel()
            raise

        self.wire_commands_sent += 1

        if not wait_ack:
            return {"cmd_id": cid, "accepted": True, "dispatched": True, "deduplicated": False}

        ack = await asyncio.wait_for(asyncio.shield(ack_future), timeout=ack_timeout_sec)
        return {**ack, "deduplicated": False}

    async def goto_poi(
        self,
        poi_id: str,
        *,
        task_id: str | None = None,
        auto_return_origin: bool = True,
        spoken_intro: str | None = None,
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        """Dispatch cmd.goto_poi after verifying poi_id exists in contracts/poi_catalog.json."""
        if poi_id not in get_poi_map():
            raise ValueError(f"Unknown poi_id {poi_id!r}; must match contracts/poi_catalog.json")
        return await self.send_command(
            "cmd.goto_poi",
            {
                "task_id": task_id or f"nav_{uuid4().hex[:10]}",
                "poi_id": poi_id,
                "auto_return_origin": bool(auto_return_origin),
                "spoken_intro": "" if spoken_intro is None else str(spoken_intro),
            },
            cmd_id=cmd_id,
            wait_ack=wait_ack,
        )

    async def cancel_task(
        self,
        task_id: str,
        *,
        reason: str = "cancelled_by_hub",
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        return await self.send_command(
            "cmd.cancel_task",
            {"task_id": task_id, "reason": reason},
            cmd_id=cmd_id,
            wait_ack=wait_ack,
        )

    async def send_estop(
        self,
        *,
        reason: str = "cloud_estop",
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        return await self.send_command(
            "cmd.estop",
            {"reason": reason},
            cmd_id=cmd_id,
            wait_ack=wait_ack,
        )

    async def check_clearance_2m(
        self,
        program_id: str,
        *,
        radius_m: float = 2.0,
        cmd_id: str | None = None,
        wait_result: bool = True,
        timeout_sec: float = 5.0,
    ) -> dict[str, Any]:
        """Trigger cmd.check_clearance_2m and optionally await safety.clearance_2m_result."""
        cid = cmd_id or f"cmd_clr_{uuid4().hex[:10]}"
        result_future: asyncio.Future[dict[str, Any]] | None = None
        if wait_result:
            loop = asyncio.get_running_loop()
            result_future = loop.create_future()
            self._clearance_futures[cid] = result_future

        try:
            ack = await self.send_command(
                "cmd.check_clearance_2m",
                {"program_id": program_id, "radius_m": float(radius_m)},
                cmd_id=cid,
                wait_ack=True,
                ack_timeout_sec=timeout_sec,
            )
        except Exception:
            self._clearance_futures.pop(cid, None)
            raise

        if not wait_result or result_future is None:
            return ack
        if not ack.get("accepted", False):
            self._clearance_futures.pop(cid, None)
            return {
                "cmd_id": cid,
                "program_id": program_id,
                "clearance_ok": False,
                "min_obstacle_m": None,
                "reason": ack.get("reject_reason") or "command_rejected",
            }
        return await asyncio.wait_for(result_future, timeout=timeout_sec)

    async def play_tts(
        self,
        text: str,
        *,
        program_id: str | None = None,
        item_index: int = 0,
        lang: str = "zh",
        speed: float = 1.0,
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        return await self.send_command(
            "cmd.play_tts",
            {
                "program_id": program_id or "adhoc",
                "item_index": item_index,
                "text": text,
                "lang": lang,
                "speed": float(speed),
            },
            cmd_id=cmd_id,
            wait_ack=wait_ack,
        )

    async def set_expression(
        self,
        expression_id: str,
        *,
        program_id: str | None = None,
        item_index: int = 0,
        duration_sec: float = 3.0,
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        return await self.send_command(
            "cmd.set_expression",
            {
                "program_id": program_id or "adhoc",
                "item_index": item_index,
                "expression_id": expression_id,
                "duration_sec": float(duration_sec),
            },
            cmd_id=cmd_id,
            wait_ack=wait_ack,
        )

    async def play_action(
        self,
        action_id: str,
        *,
        program_id: str | None = None,
        item_index: int = 0,
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        return await self.send_command(
            "cmd.play_action",
            {
                "program_id": program_id or "adhoc",
                "item_index": item_index,
                "action_id": action_id,
            },
            cmd_id=cmd_id,
            wait_ack=wait_ack,
        )

    async def play_dance(
        self,
        dance_id: str,
        *,
        program_id: str | None = None,
        item_index: int = 0,
        require_clearance_2m: bool = True,
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        return await self.send_command(
            "cmd.play_dance",
            {
                "program_id": program_id or "adhoc",
                "item_index": item_index,
                "dance_id": dance_id,
                "require_clearance_2m": bool(require_clearance_2m),
            },
            cmd_id=cmd_id,
            wait_ack=wait_ack,
        )

    async def send_checkin_gesture(
        self,
        session_id: str,
        state: str,
        gesture_target: str,
        *,
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        return await self.send_command(
            "cmd.checkin_gesture",
            {
                "session_id": session_id,
                "state": state,
                "gesture_target": gesture_target,
            },
            cmd_id=cmd_id,
            wait_ack=wait_ack,
        )

    async def sync_floor_whitelist(
        self,
        guest_floors: list[int],
        staff_floors: list[int],
        *,
        updated_at: str | None = None,
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        return await self.send_command(
            "cmd.sync_floor_whitelist",
            {
                "guest_floors": [int(f) for f in guest_floors],
                "staff_floors": [int(f) for f in staff_floors],
                "updated_at": updated_at or now_iso(),
            },
            cmd_id=cmd_id,
            wait_ack=wait_ack,
        )

    def snapshot(self) -> dict[str, Any]:
        """Return current gateway and robot telemetry summary."""
        return {
            **self.state.to_dict(),
            "heartbeat_timeout_sec": self.config.robot_heartbeat_timeout_sec,
            "wire_commands_sent": self.wire_commands_sent,
        }
