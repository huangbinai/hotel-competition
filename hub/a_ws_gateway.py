"""Outbound WSS gateway for Module A (A3-Ultra) with auth, watchdog, and idempotency."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import math
import time
from collections import OrderedDict
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable
from uuid import uuid4

from fastapi import WebSocket, WebSocketDisconnect

from .config import HubConfig, get_poi_map, now_iso, now_shanghai
from .db import HubDatabase
from .event_bus import EventBus, make_event
from .mutex_lock import LockLease, RobotMutexLock, TaskPriority

logger = logging.getLogger(__name__)

_NAV_TERMINAL_STATUSES = frozenset({"ARRIVED", "CANCELLED", "FAILED"})
_ELEVATOR_TERMINAL_PHASES = frozenset({"WHITELIST_BLOCKED", "EXITING_RETURNING", "FAILED"})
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


def clearance_distance(value: Any) -> float | None:
    """Only finite, non-negative JSON numbers represent a sensor reading."""
    if type(value) not in (int, float) or not 0 <= value < math.inf:
        return None
    try:
        return float(value)
    except OverflowError:
        return None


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
        self._startup_hold = False
        self._last_alert_signature: str | None = None
        self._last_pong_dt: datetime | None = None

        self._cmd_records: OrderedDict[str, _CommandRecord] = OrderedDict()
        self._seen_msg_ids: OrderedDict[str, None] = OrderedDict()
        self._max_seen_msg_ids: int = 1024
        self._clearance_futures: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._action_futures: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._elevator_check_waiters: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.on_program_interrupt: Callable[[str | RobotOfflineError], None] | None = None
        self.on_checkin_interrupt: Callable[[LockLease], Awaitable[None]] | None = None
        self.on_nav_arrived: Callable[[dict[str, Any]], Awaitable[None]] | None = None
        self._interrupts: set[asyncio.Task] = set()
        self._checkin_waiters: dict[str, str] = {}
        self._business_hold = True
        self.pending_reception_stop: str | None = None
        self._stop_unconfirmed = False
        self.on_reception_interrupt: Callable[[str | RobotOfflineError], None] | None = None
        self.on_first_heartbeat: Callable[[Callable[[], bool]], Awaitable[None]] | None = None
        self._watchdog_task: asyncio.Task[None] | None = None
        self.wire_commands_sent: int = 0

        self.mutex_lock.set_preemption_callback(self._on_mutex_preempt)

    @property
    def is_online(self) -> bool:
        return self._websocket is not None and self.state.online

    def _clear_alerts(self, alerts: Any) -> bool:
        # A marks every frame of the local simulator, even when healthy.
        return alerts == [] or (self.config.deploy_mode == "lan_fallback"
            and self.config.pms_inventory_source == "sandbox" and isinstance(alerts, list) and len(alerts) == 1
            and isinstance(alerts[0], dict) and alerts[0].get("code") == "SIMULATION"
            and alerts[0].get("severity") == "warn")

    def require_safe_heartbeat(self) -> None:
        self._business_hold = self._stop_unconfirmed = True

    def business_ready(self, task_id: str | None = None) -> bool:
        state = self.state
        if (not self.is_online or self._business_hold or self._estop_active or self._startup_hold
                or self.pending_reception_stop or self.mutex_lock.low_battery_blocked
                or state.estop is not False or state.charging is not False or not state.localization_ok
                or not self._clear_alerts(state.alerts) or state.battery_pct is None
                or not self.mutex_lock.low_battery_threshold_pct <= state.battery_pct <= 100
                or self._last_heartbeat_mono is None
                or time.monotonic() - self._last_heartbeat_mono >= self.config.robot_heartbeat_timeout_sec):
            return False
        if state.active_mode == "IDLE":
            return state.current_task_id is None
        # The A adapter reports action mode without a navigation task ID.
        if task_id and state.active_mode in ("PROGRAM_PERFORMING", "CHECKIN_GUIDE"):
            return state.current_task_id in (None, task_id, task_id.removeprefix("task_"))
        return bool(task_id and task_id.startswith("pms_") and state.active_mode == "NAVIGATING"
                    and state.current_task_id == task_id)

    def abandon_checkin(self, sid: str) -> None:
        """Resolve only this guidance's waiters. No network or database access on the stop path."""
        cid = self._checkin_waiters.pop(sid, None)
        if not cid:
            return
        rec = self._cmd_records.get(cid)
        for future in (rec.future if rec else None, self._action_futures.get(cid)):
            if future and not future.done():
                future.set_exception(RobotOfflineError("checkin_interrupted"))
                future.exception()

    def _invalidate_checkin(self, lease: LockLease | None) -> None:
        if (lease is None or lease.priority != TaskPriority.CHECKIN_OR_ELEVATOR
                or lease.metadata.get("invalidated") or not lease.metadata.get("session_id")):
            return
        lease.metadata["invalidated"] = True
        self.abandon_checkin(lease.metadata["session_id"])
        if self.on_checkin_interrupt:
            worker = asyncio.create_task(self.on_checkin_interrupt(lease), name="hub-checkin-interrupt")
            self._interrupts.add(worker)
            worker.add_done_callback(self._interrupt_finished)

    def _interrupt_finished(self, worker: asyncio.Task) -> None:
        self._interrupts.discard(worker)
        if not worker.cancelled() and worker.exception():
            logger.error("Check-in interruption requires reconciliation")

    async def hold_until_safe_heartbeat(self) -> None:
        """Preserve the shared site's read-only state before any workers start."""
        self.mutex_lock.set_battery_state(None, None)
        result = await self.mutex_lock.acquire(
            f"estop_{self.state.device_id}", TaskPriority.ESTOP_FAULT, "module_a", "observe_only",
            atomic=True, metadata={"observe_only": True, "awaiting_safe_heartbeat": True},
        )
        if not result.acquired:
            raise RuntimeError("Startup safety hold unavailable")
        self._startup_hold = True

    def _safe_after_startup(self, payload: dict[str, Any]) -> bool:
        battery = payload.get("battery_pct")
        return (
            payload.get("active_mode") == "IDLE" and payload.get("estop") is False
            and payload.get("charging") is False and payload.get("localization_ok") is True
            and "current_task_id" in payload and payload["current_task_id"] is None
            and self._clear_alerts(payload.get("alerts")) and type(battery) in (int, float)
            and self.mutex_lock.low_battery_threshold_pct <= battery <= 100
        )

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
        if self._interrupts:
            await asyncio.gather(*self._interrupts, return_exceptions=True)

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
        self._business_hold = True
        self._websocket = websocket
        self._conn_id = conn_id
        self._last_heartbeat_mono = time.monotonic()
        self._timeout_alerted = False
        self.state.device_id = device_id
        self.state.online = True
        # A socket handshake does not establish that the robot is idle.
        self.state.active_mode = "OFFLINE"
        self.state.last_heartbeat_at = None
        self.state.current_task_id = None
        self.state.connected_at = now_iso()

        if previous_ws is not None and previous_ws is not websocket:
            self._cancel_pending_futures(RobotOfflineError("Robot connection replaced"))
            with suppress(Exception):
                await previous_ws.close(code=4000, reason="replaced")

        await self._publish_health_event(online=True, alerts=[])

        sync_task: asyncio.Task[None] | None = None
        try:
            while self._conn_id == conn_id:
                raw_text = await websocket.receive_text()
                if self._conn_id != conn_id or self._timeout_alerted:
                    break
                try:
                    frame = json.loads(raw_text)
                except json.JSONDecodeError:
                    logger.warning("Ignoring invalid JSON frame from %s", device_id)
                    continue
                if not isinstance(frame, dict) or frame.get("device_id") != device_id:
                    continue
                if not isinstance(frame.get("payload"), dict):
                    continue
                if frame.get("type") == "robot.heartbeat" and not frame["payload"].get("active_mode"):
                    continue
                await self._handle_incoming_frame(frame)
                if (sync_task is None and self.on_first_heartbeat is not None
                        and frame.get("type") == "robot.heartbeat" and self._conn_id == conn_id):
                    # This receive loop must stay free to deliver the policy ACK.
                    sync_task = asyncio.create_task(self._sync_on_connect(conn_id), name="hub-a-whitelist")
        except WebSocketDisconnect:
            logger.info("Robot %s disconnected", device_id)
        except Exception:
            logger.exception("Unexpected error on /ws/robot for %s", device_id)
        finally:
            if self._conn_id == conn_id:
                self._mark_disconnected("ws_closed")
                await self._publish_health_event(online=False, alerts=self.state.alerts)
            if sync_task is not None:
                sync_task.cancel()
                with suppress(asyncio.CancelledError):
                    await sync_task

    async def _sync_on_connect(self, conn_id: str) -> None:
        if self._conn_id != conn_id or self.on_first_heartbeat is None:
            return
        try:
            await self.on_first_heartbeat(lambda: self._conn_id == conn_id and self.is_online)
        except Exception:
            logger.exception("Floor whitelist synchronization failed on connect")

    def _mark_disconnected(self, reason: str) -> None:
        self._websocket = None
        self._conn_id = None
        self._last_heartbeat_mono = None
        self.state.online = False
        self.state.active_mode = "OFFLINE"
        self._cancel_pending_futures(RobotOfflineError(f"Robot disconnected: {reason}"))

    def _cancel_pending_futures(self, exc: RobotOfflineError) -> None:
        self._business_hold = True
        self._invalidate_checkin(self.mutex_lock.current_lease())
        # A disconnect also invalidates a show between commands or during mute.
        if self.on_program_interrupt is not None:
            self.on_program_interrupt(exc)
        if self.on_reception_interrupt is not None:
            self.on_reception_interrupt(exc)
        pending = []
        for rec in self._cmd_records.values():
            if rec.future is not None:
                pending.append(rec.future)
                rec.future = None
        for waiters in (self._clearance_futures, self._action_futures, self._elevator_check_waiters):
            pending.extend(waiters.values())
            waiters.clear()
        for fut in pending:
            if not fut.done():
                fut.set_exception(exc)
                # Fire-and-forget ACKs and results still waiting for their ACK may
                # have no consumer. Awaiters still receive the original exception.
                fut.exception()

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
        battery_pct = float(raw_battery) if type(raw_battery) in (int, float) and 0 <= raw_battery <= 100 else None
        raw_charging = payload.get("charging")
        charging = None if raw_charging is None else bool(raw_charging)
        raw_estop = payload.get("estop")
        estop = raw_estop if isinstance(raw_estop, bool) else None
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

        lease = self.mutex_lock.current_lease()
        if self._safe_after_startup(payload):
            self._business_hold = self._stop_unconfirmed = False
        elif (estop is not False or raw_charging is not False or battery_pct is None
              or self.mutex_lock.low_battery_blocked or payload.get("localization_ok") is not True
              or "current_task_id" not in payload or not payload.get("active_mode")
              or not self._clear_alerts(payload.get("alerts")) or active_mode in {"ESTOP", "FAULT", "RECHARGING"}):
            self._business_hold = True
        if lease and not self.business_ready(lease.task_id):
            self._invalidate_checkin(lease)
            if (lease.priority == TaskPriority.PMS_RECEPTION and self.on_reception_interrupt
                    and (self._business_hold or not self.pending_reception_stop)):
                self.on_reception_interrupt("protected")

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
        elif (estop is False and not in_estop and not observe_only
              and (self._estop_active or self._startup_hold)
              and self._safe_after_startup(payload)):
            self._startup_hold = False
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
            "accepted": payload.get("accepted") is True,
            "reject_reason": payload.get("reject_reason"),
        }
        rec = self._cmd_records.get(cmd_id)
        if rec is not None and rec.future is not None and rec.ack is None:
            rec.ack = ack
            if not rec.future.done():
                rec.future.set_result(ack)
            rec.future = None

    async def _handle_nav_status(self, payload: dict[str, Any]) -> None:
        poi_id = str(payload.get("poi_id") or "")
        nav_status = str(payload.get("status") or "STARTED")
        task_id = payload.get("task_id")
        if self.db and isinstance(task_id, str) and task_id.startswith("pms_"):
            run = self.db.get_reception_run(task_id[4:])
            if run and (run["phase"] not in ("running", "cancel_requested") or run["nav_status"] != "sent"
                        or (run["phase"] == "cancel_requested" or self.pending_reception_stop == task_id)
                        and nav_status not in ("FAILED", "CANCELLED")):
                return
        elapsed_ms = payload.get("elapsed_ms")
        poi_meta = get_poi_map().get(poi_id, {})
        lease = self.mutex_lock.current_lease()
        if lease is not None and lease.task_id != task_id:
            lease = None
        auto_return = bool(lease and lease.metadata.get("auto_return_origin"))
        intermediate = nav_status == "ARRIVED" and poi_id != "welcome_origin" and auto_return
        terminal = nav_status in _NAV_TERMINAL_STATUSES and not intermediate
        if terminal and lease is not None:
            lease.metadata["nav_pending"] = False

        event = make_event(
            "nav_task_event",
            "module_a",
            {
                "poi_id": poi_id,
                "poi_name": poi_meta.get("name_zh", poi_id),
                "nav_status": nav_status,
                "auto_return_origin": auto_return,
                "reason": payload.get("reason"),
            },
            task_id=task_id,
            status="in_progress" if intermediate else _NAV_STATUS_TO_EVENT_STATUS.get(nav_status, "in_progress"),
            elapsed_ms=elapsed_ms,
        )
        await self.event_bus.publish(event)

        if nav_status == "ARRIVED" and poi_id != "welcome_origin" and self.on_nav_arrived is not None:
            raw_lang = str((lease.metadata.get("lang") if lease else None) or "zh")
            norm_lang = raw_lang if raw_lang in {"zh", "en", "ja", "ko"} else "zh"
            info = {
                "task_id": task_id,
                "poi_id": poi_id,
                "poi_name": poi_meta.get("name_zh", poi_id),
                "lang": norm_lang,
            }
            async def _notify() -> None:
                try:
                    await self.on_nav_arrived(info)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("on_nav_arrived callback failed: %s", type(exc).__name__)
            task = asyncio.create_task(_notify())
            self._interrupts.add(task)
            task.add_done_callback(self._interrupts.discard)

        # A PMS reception retains P5 until both the ACK and the terminal are verified.
        if terminal and lease is not None and lease.priority == TaskPriority.NAV_GOTO:
            await self.mutex_lock.release(str(task_id), reason=f"nav_{nav_status.lower()}")

    async def _handle_clearance_result(self, payload: dict[str, Any]) -> None:
        cmd_id = str(payload.get("cmd_id") or "")
        min_obstacle_m = clearance_distance(payload.get("min_obstacle_m"))
        clearance_ok = (
            payload.get("clearance_ok") is True and min_obstacle_m is not None and min_obstacle_m >= 2.0
        )
        program_id = str(payload.get("program_id") or "")
        result = {
            "cmd_id": cmd_id,
            "program_id": program_id,
            "clearance_ok": clearance_ok,
            "min_obstacle_m": min_obstacle_m,
            "reason": payload.get("reason"),
        }

        fut = self._clearance_futures.get(cmd_id)
        if fut is not None and not fut.done():
            fut.set_result(result)

        event = make_event(
            "program_execution_event",
            "module_a",
            {
                "program_id": program_id,
                "program_name": program_id,
                "phase": "CLEARANCE_RESULT",
                "cmd_id": cmd_id,
                "item_index": None,
                "item_type": "clearance_2m",
                "clearance_ok": clearance_ok,
                "min_obstacle_m": min_obstacle_m,
            },
            status="succeeded" if clearance_ok else "failed",
        )
        await self.event_bus.publish(event)

    async def _handle_action_progress(self, payload: dict[str, Any]) -> None:
        raw_status = str(payload.get("status") or "")
        cmd_id = str(payload.get("cmd_id") or "")
        if not cmd_id or raw_status not in {"STARTED", "COMPLETED", "FAILED", "ABORTED"}:
            return
        ref = str(payload.get("program_id") or "")
        if ref.startswith(("chk_", "pms_")):
            if ref.startswith("chk_") and self._checkin_waiters.get(ref) != cmd_id:
                return
            tid = f"task_{ref}" if ref.startswith("chk_") else ref
            lease = self.mutex_lock.current_lease()
            if (cmd_id not in self._action_futures or not lease or lease.task_id != tid
                    or lease.metadata.get("invalidated") or not self.business_ready(tid)):
                return
        if raw_status != "STARTED":
            fut = self._action_futures.get(cmd_id)
            if fut is not None and not fut.done():
                fut.set_result(dict(payload))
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
                "phase": "ACTION_PROGRESS",
                "cmd_id": cmd_id,
                "action_status": raw_status,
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

        if task_id:
            waiter = self._elevator_check_waiters.pop(str(task_id), None)
            if waiter is not None and not waiter.done():
                waiter.set_result({
                    "task_id": str(task_id),
                    "target_floor": target_floor,
                    "role": role,
                    "phase": phase,
                    "detail": detail,
                    "allowed": phase != "WHITELIST_BLOCKED" and phase != "FAILED",
                })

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
        self._invalidate_checkin(preempted)
        if preempted.priority == TaskPriority.PROGRAM_PERFORMING and self.on_program_interrupt:
            self.on_program_interrupt("preempted")
        if preempted.priority == TaskPriority.PMS_RECEPTION and self.on_reception_interrupt:
            self.on_reception_interrupt("protected" if new_lease.priority == TaskPriority.ESTOP_FAULT
                                         or new_lease.metadata.get("explicit_estop") else "preempted")
        if not self.is_online or new_lease.metadata.get("explicit_estop"):
            return
        if new_lease.priority == TaskPriority.ESTOP_FAULT and new_lease.owner_module != "module_a":
            await self.send_estop(reason=f"preempted_by_{new_lease.task_id}", wait_ack=False)
        elif preempted.priority == TaskPriority.PMS_RECEPTION and self.on_reception_interrupt:
            return  # Dispatcher owns the one cancel and waits for the matching terminal.
        elif new_lease.priority == TaskPriority.MANUAL_OVERRIDE:
            if preempted.priority in (TaskPriority.PROGRAM_PERFORMING, TaskPriority.CHECKIN_OR_ELEVATOR):
                # A's cancel_task only addresses navigation and escort task IDs.
                await self.send_estop(reason="manual_override", wait_ack=False)
            else:
                await self.cancel_task(preempted.task_id, reason="manual_override", wait_ack=False)
        elif (new_lease.priority != TaskPriority.ESTOP_FAULT
              and preempted.metadata.get("nav_pending")):
            await self.cancel_task(preempted.task_id, reason="preempted", wait_ack=False)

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
        lease = self.mutex_lock.current_lease()
        async with self._send_lock:
            if self._websocket is not ws or not self.state.online:
                raise RobotOfflineError("Robot WebSocket closed or replaced during send")
            # The send lock may have queued this behind another frame. Revalidate here.
            if msg_type in {"cmd.goto_poi", "cmd.play_tts", "cmd.checkin_gesture", "cmd.play_action", "cmd.play_dance"}:
                current = self.mutex_lock.current_lease()
                if (self.pending_reception_stop or self._stop_unconfirmed or self._startup_hold or self._estop_active
                        or self.state.estop is True or self.mutex_lock.low_battery_blocked
                        or current and current.priority in (TaskPriority.ESTOP_FAULT, TaskPriority.MANUAL_OVERRIDE)):
                    raise RobotOfflineError("robot_protected")
                ref = str(payload.get("session_id") or payload.get("program_id") or payload.get("task_id") or "")
                if ref.startswith(("chk_", "pms_")):
                    tid = f"task_{ref}" if ref.startswith("chk_") else ref
                    if (not lease or not self.mutex_lock.owns_lease(tid, lease.generation)
                            or not self.business_ready(tid)):
                        raise RobotOfflineError("business_lease_invalid")
                    if self.db and ref.startswith("pms_"):
                        run = self.db.get_reception_run(ref[4:])
                        if not run or run["phase"] != "running":
                            raise RobotOfflineError("reception_inactive")
                    elif self.db:
                        session = self.db.get_checkin_session(ref)
                        if (not session or session["lifecycle"] != "active"
                                or self._checkin_waiters.get(ref) != payload.get("cmd_id")
                                or session["lease_generation"] != lease.generation
                                or not session["deadline_at"] or now_shanghai() >= datetime.fromisoformat(session["deadline_at"])):
                            raise RobotOfflineError("checkin_inactive")
            await ws.send_text(encoded)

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
        except (Exception, asyncio.CancelledError):
            self._cmd_records.pop(cid, None)
            if not ack_future.done():
                ack_future.cancel()
            raise

        self.wire_commands_sent += 1

        if not wait_ack:
            return {"cmd_id": cid, "accepted": True, "dispatched": True, "deduplicated": False}

        try:
            ack = await asyncio.wait_for(asyncio.shield(ack_future), timeout=ack_timeout_sec)
        finally:
            if cmd_id is None and cmd_type in {"cmd.goto_poi", "cmd.cancel_task"}:
                self._discard_pending_ack(cid)
        return {**ack, "deduplicated": False}

    async def goto_poi(
        self,
        poi_id: str,
        *,
        task_id: str | None = None,
        auto_return_origin: bool = True,
        spoken_intro: str | None = None,
        lang: str = "zh",
        arrival_spoken: str | None = None,
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        """Dispatch cmd.goto_poi after verifying poi_id exists in contracts/poi_catalog.json."""
        if poi_id not in get_poi_map():
            raise ValueError(f"Unknown poi_id {poi_id!r}; must match contracts/poi_catalog.json")
        norm_lang = lang if lang in {"zh", "en", "ja", "ko"} else "zh"
        lease = self.mutex_lock.current_lease()
        if lease is not None and lease.task_id == task_id:
            lease.metadata.update(
                poi_id=poi_id,
                auto_return_origin=bool(auto_return_origin),
                nav_pending=True,
                lang=norm_lang,
            )
        payload: dict[str, Any] = {
            "task_id": task_id or f"nav_{uuid4().hex[:10]}",
            "poi_id": poi_id,
            "auto_return_origin": bool(auto_return_origin),
            "spoken_intro": "" if spoken_intro is None else str(spoken_intro),
            "lang": norm_lang,
        }
        if arrival_spoken:
            payload["arrival_spoken"] = str(arrival_spoken)
        return await self.send_command(
            "cmd.goto_poi",
            payload,
            cmd_id=cmd_id,
            wait_ack=wait_ack,
        )

    async def cancel_task(
        self,
        task_id: str,
        *,
        reason: str = "cancelled_by_hub",
        return_origin: bool = False,
        lang: str | None = None,
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        if return_origin:
            lease = self.mutex_lock.current_lease()
            if lease is not None and lease.task_id == task_id:
                lease.metadata["auto_return_origin"] = True
                if lang in {"zh", "en", "ja", "ko"}:
                    lease.metadata["lang"] = lang
        payload: dict[str, Any] = {
            "task_id": task_id,
            "reason": reason,
            "return_origin": bool(return_origin),
        }
        if lang in {"zh", "en", "ja", "ko"}:
            payload["lang"] = lang
        return await self.send_command(
            "cmd.cancel_task",
            payload,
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
        cid = cmd_id or f"cmd_{uuid4().hex[:12]}"
        try:
            return await self.send_command(
                "cmd.estop", {"reason": reason}, cmd_id=cid, wait_ack=wait_ack,
            )
        finally:
            if wait_ack:
                self._discard_pending_ack(cid)

    async def send_clear_estop(
        self,
        *,
        reason: str = "manager_unlock",
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        cid = cmd_id or f"cmd_{uuid4().hex[:12]}"
        try:
            return await self.send_command(
                "cmd.clear_estop", {"reason": reason}, cmd_id=cid, wait_ack=wait_ack,
            )
        finally:
            if wait_ack:
                self._discard_pending_ack(cid)

    async def clear_safety_lock(
        self,
        *,
        manager: str,
        reason: str = "manager_unlock",
    ) -> dict[str, Any]:
        """Unlock software estop/fault lock after operator safety confirmation."""
        if not self.is_online:
            lease = self.mutex_lock.current_lease()
            if lease is not None and lease.task_kind == "manual_estop":
                await self.mutex_lock.release(lease.task_id, generation=lease.generation)
                return {
                    "ok": True,
                    "unlocked": True,
                    "robot_notified": False,
                    "reason": "cloud_lock_cleared_robot_offline",
                }
            return {
                "ok": False,
                "unlocked": False,
                "robot_notified": False,
                "reason": "robot_offline",
            }
        ack: dict[str, Any] | None = None
        try:
            ack = await asyncio.wait_for(self.send_clear_estop(reason=reason), timeout=3.0)
        except (TimeoutError, RobotOfflineError, RuntimeError, OSError):
            return {
                "ok": False,
                "unlocked": False,
                "robot_notified": False,
                "reason": "robot_unlock_timeout",
            }
        if not isinstance(ack, dict) or ack.get("accepted") is not True:
            reject = (ack.get("reject_reason") if isinstance(ack, dict) else None) or "robot_unlock_rejected"
            return {
                "ok": False,
                "unlocked": False,
                "robot_notified": False,
                "reason": str(reject),
            }
        lease = self.mutex_lock.current_lease()
        if lease is not None and lease.task_kind in ("manual_estop", "estop_fault"):
            await self.mutex_lock.release(lease.task_id, generation=lease.generation)
        self._estop_active = False
        self._business_hold = False
        self._stop_unconfirmed = False
        self._startup_hold = False
        self.state.estop = False
        self.state.active_mode = "IDLE"
        self.state.alerts = []
        logger.info("Safety lock cleared by %s (reason=%s)", manager, reason)
        return {
            "ok": True,
            "unlocked": True,
            "robot_notified": True,
            "reason": None,
        }

    def _discard_pending_ack(self, cmd_id: str) -> None:
        record = self._cmd_records.get(cmd_id)
        if record is not None and record.future is not None and not record.future.done():
            record.future.cancel()
            self._cmd_records.pop(cmd_id, None)

    async def _send_with_result(
        self,
        cmd_type: str,
        payload: dict[str, Any],
        *,
        cmd_id: str | None,
        wait_ack: bool,
        result_timeout_sec: float | None,
        ack_timeout_sec: float = 3.0,
    ) -> dict[str, Any]:
        """Register before sending so a terminal frame can precede its ACK."""
        if result_timeout_sec is None:
            return await self.send_command(
                cmd_type, payload, cmd_id=cmd_id, wait_ack=wait_ack, ack_timeout_sec=ack_timeout_sec,
            )

        cid = cmd_id or f"cmd_{uuid4().hex[:12]}"
        clearance = cmd_type == "cmd.check_clearance_2m"
        waiters = self._clearance_futures if clearance else self._action_futures
        if cid in waiters:
            raise ValueError(f"Already waiting for {cid}")
        result = asyncio.get_running_loop().create_future()
        waiters[cid] = result
        try:
            try:
                async with asyncio.timeout(min(ack_timeout_sec, result_timeout_sec)):
                    ack = await self.send_command(
                        cmd_type, payload, cmd_id=cid, wait_ack=True, ack_timeout_sec=ack_timeout_sec,
                    )
            except TimeoutError as exc:
                raise TimeoutError(f"{cmd_type} cmd.ack timeout ({cid})") from exc
            if not ack["accepted"]:
                if not clearance:
                    return ack
                return {
                    "cmd_id": cid,
                    "program_id": payload["program_id"],
                    "clearance_ok": False,
                    "min_obstacle_m": None,
                    "reason": ack.get("reject_reason") or "command_rejected",
                }
            try:
                terminal = await asyncio.wait_for(result, timeout=result_timeout_sec)
            except TimeoutError as exc:
                raise TimeoutError(f"{cmd_type} result timeout ({cid})") from exc
            if terminal.get("program_id") != payload.get("program_id", payload.get("session_id")) or (
                not clearance and (type(terminal.get("item_index")) is not int
                                   or terminal["item_index"] != payload.get("item_index", 0))
            ):
                raise ValueError(f"{cmd_type} mismatched result ({cid})")
            if clearance:
                return terminal
            return {**ack, "status": terminal["status"], "error": terminal.get("error")}
        finally:
            waiters.pop(cid, None)
            if not result.done():
                result.cancel()
            self._discard_pending_ack(cid)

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
        return await self._send_with_result(
            "cmd.check_clearance_2m",
            {"program_id": program_id, "radius_m": float(radius_m)},
            cmd_id=cmd_id or f"cmd_clr_{uuid4().hex[:10]}",
            wait_ack=True,
            ack_timeout_sec=timeout_sec,
            result_timeout_sec=timeout_sec if wait_result else None,
        )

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
        result_timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        return await self._send_with_result(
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
            result_timeout_sec=result_timeout_sec,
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
        result_timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        return await self._send_with_result(
            "cmd.set_expression",
            {
                "program_id": program_id or "adhoc",
                "item_index": item_index,
                "expression_id": expression_id,
                "duration_sec": float(duration_sec),
            },
            cmd_id=cmd_id,
            wait_ack=wait_ack,
            result_timeout_sec=result_timeout_sec,
        )

    async def play_action(
        self,
        action_id: str,
        *,
        program_id: str | None = None,
        item_index: int = 0,
        cmd_id: str | None = None,
        wait_ack: bool = True,
        result_timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        return await self._send_with_result(
            "cmd.play_action",
            {
                "program_id": program_id or "adhoc",
                "item_index": item_index,
                "action_id": action_id,
            },
            cmd_id=cmd_id,
            wait_ack=wait_ack,
            result_timeout_sec=result_timeout_sec,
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
        result_timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        if require_clearance_2m is not True:
            raise ValueError("Dance requires A's local 2m clearance check")
        return await self._send_with_result(
            "cmd.play_dance",
            {
                "program_id": program_id or "adhoc",
                "item_index": item_index,
                "dance_id": dance_id,
                "require_clearance_2m": True,
            },
            cmd_id=cmd_id,
            wait_ack=wait_ack,
            result_timeout_sec=result_timeout_sec,
        )

    async def send_checkin_gesture(
        self,
        session_id: str,
        state: str,
        gesture_target: str,
        *,
        cmd_id: str | None = None,
        wait_ack: bool = True,
        result_timeout_sec: float | None = None,
    ) -> dict[str, Any]:
        cid = cmd_id or f"cmd_{uuid4().hex[:12]}"
        if session_id in self._checkin_waiters:
            raise ValueError("gesture_pending")
        self._checkin_waiters[session_id] = cid
        try:
            return await self._send_with_result(
                "cmd.checkin_gesture",
                {"session_id": session_id, "state": state, "gesture_target": gesture_target},
                cmd_id=cid, wait_ack=wait_ack, result_timeout_sec=result_timeout_sec,
            )
        finally:
            if self._checkin_waiters.get(session_id) == cid:
                self._checkin_waiters.pop(session_id, None)

    async def sync_floor_whitelist(
        self,
        guest_floors: list[int],
        staff_floors: list[int],
        *,
        updated_at: str | None = None,
        cmd_id: str | None = None,
        wait_ack: bool = True,
    ) -> dict[str, Any]:
        cid = cmd_id or f"cmd_{uuid4().hex[:12]}"
        try:
            return await self.send_command(
                "cmd.sync_floor_whitelist",
                {
                    "guest_floors": [int(f) for f in guest_floors],
                    "staff_floors": [int(f) for f in staff_floors],
                    "updated_at": updated_at or now_shanghai().isoformat(timespec="microseconds"),
                },
                cmd_id=cid,
                wait_ack=wait_ack,
            )
        finally:
            if wait_ack:
                self._discard_pending_ack(cid)

    async def display_head_screen(
        self,
        asset_id: str,
        *,
        repeat: int = -1,
        duration_sec: float = 0.0,
        priority: int = 100,
        cmd_id: str | None = None,
        wait_ack: bool = True,
        timeout_sec: float = 3.0,
    ) -> dict[str, Any]:
        """Play a pre-rendered MP4 asset on the A3-Ultra curved head screen (zero motion)."""
        cid = cmd_id or f"cmd_hs_{uuid4().hex[:10]}"
        try:
            return await self.send_command(
                "cmd.display_head_screen",
                {
                    "asset_id": str(asset_id),
                    "repeat": int(repeat),
                    "duration_sec": float(duration_sec),
                    "priority": int(priority),
                },
                cmd_id=cid,
                wait_ack=wait_ack,
                ack_timeout_sec=timeout_sec,
            )
        finally:
            if wait_ack:
                self._discard_pending_ack(cid)

    async def check_floor_access(
        self,
        role: str,
        target_floor: int,
        *,
        task_id: str | None = None,
        cmd_id: str | None = None,
        timeout_sec: float = 5.0,
    ) -> dict[str, Any]:
        """Request Module A local floor allowlist check (no physical elevator motion)."""
        if role not in {"guest", "staff"} or type(target_floor) is not int or not (-5 <= target_floor <= 100):
            raise ValueError("invalid_floor_access_request")
        tid = task_id or f"elv_chk_{uuid4().hex[:10]}"
        cid = cmd_id or f"cmd_elv_{uuid4().hex[:10]}"
        loop = asyncio.get_running_loop()
        waiter: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._elevator_check_waiters[tid] = waiter
        try:
            ack = await self.send_command(
                "cmd.check_floor_access",
                {
                    "task_id": tid,
                    "role": role,
                    "target_floor": target_floor,
                },
                cmd_id=cid,
                wait_ack=True,
                ack_timeout_sec=timeout_sec,
            )
            if ack.get("accepted") is not True:
                return {
                    "ok": False,
                    "cmd_id": cid,
                    "task_id": tid,
                    "role": role,
                    "target_floor": target_floor,
                    "reason": ack.get("reject_reason") or "command_rejected",
                }
            status = await asyncio.wait_for(waiter, timeout=timeout_sec)
            return {"ok": True, "cmd_id": cid, **status}
        except asyncio.TimeoutError:
            return {
                "ok": False,
                "cmd_id": cid,
                "task_id": tid,
                "role": role,
                "target_floor": target_floor,
                "reason": "check_timeout",
            }
        except (RobotOfflineError, WebSocketDisconnect, OSError):
            return {
                "ok": False,
                "cmd_id": cid,
                "task_id": tid,
                "role": role,
                "target_floor": target_floor,
                "reason": "robot_offline",
            }
        finally:
            if self._elevator_check_waiters.get(tid) is waiter:
                self._elevator_check_waiters.pop(tid, None)
            self._discard_pending_ack(cid)

    def snapshot(self) -> dict[str, Any]:
        """Return current gateway and robot telemetry summary."""
        return {
            **self.state.to_dict(),
            "heartbeat_timeout_sec": self.config.robot_heartbeat_timeout_sec,
            "wire_commands_sent": self.wire_commands_sent,
        }
