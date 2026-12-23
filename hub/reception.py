"""Single-use PMS dispatch. Stop requests are not evidence of a stopped robot."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from fastapi import WebSocketDisconnect

from .a_ws_gateway import RobotOfflineError, RobotWSGateway
from .b_pms_bridge import BPmsBridge
from .config import now_iso
from .db import RUN_TERMINALS
from .event_bus import EventBus
from .mutex_lock import LockLease, RobotMutexLock, TaskPriority


@dataclass
class _Navigation:
    task_id: str
    destination: str
    visited: bool = False
    terminal: str | None = None
    stop_reason: str | None = None
    inspection: asyncio.Task | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)


class ReceptionDispatcher:
    def __init__(self, gateway: RobotWSGateway, bus: EventBus, mutex: RobotMutexLock,
                 *, navigation_timeout_sec: float = 180.0) -> None:
        self.gateway, self.mutex, self.db = gateway, mutex, bus.db
        self.bridge: BPmsBridge
        self.navigation_timeout_sec = navigation_timeout_sec
        self._navigation: _Navigation | None = None
        self._worker: asyncio.Task | None = None
        self._worker_task_id: str | None = None
        self._interrupted: str | None = None
        gateway.on_reception_interrupt = self._interrupt
        bus.register_handler("nav_task_event", self._on_navigation)

    def can_receive(self) -> bool:
        return not self.gateway.is_online or self.gateway.business_ready()

    def _interrupt(self, reason: str | RobotOfflineError) -> None:
        if not self._worker or self._worker.done():
            return
        nav = self._navigation
        if nav and reason == "preempted":
            self._request_stop(nav, "interrupted")
        elif not self._interrupted:
            self._interrupted = "needs_review"
            self._worker.cancel()

    def _request_stop(self, nav: _Navigation, reason: str) -> None:
        if not nav.stop_reason:
            nav.stop_reason = reason
            self.gateway.pending_reception_stop = nav.task_id
            nav.changed.set()
            if nav.inspection:
                nav.inspection.cancel()

    async def cancel(self, task_id: str) -> dict | None:
        run = self.db.get_reception_run(task_id)
        if not run or run["phase"] in RUN_TERMINALS or run["phase"] == "cancel_requested":
            return run
        nav = self._navigation
        if nav and nav.task_id == f"pms_{task_id}":
            self._request_stop(nav, "task_cancelled")
            self._reserve_stop(nav, run["kind"])
        else:
            worker = self._worker if self._worker_task_id == task_id else None
            if worker and not worker.done() and run["tts_status"] == "sent":
                # Cancelling the local waiter cannot establish that A stopped speaking.
                self.gateway.require_safe_heartbeat()
            await self.bridge.record(task_id, run["kind"], "cancelled", "task_cancelled",
                                     **({"tts_status": "unknown"} if run["tts_status"] == "sent" else {}))
            # Broadcasting the cancellation can yield to a different worker.
            if worker and self._worker is worker and not worker.done():
                self._interrupt("preempted")
        return self.db.get_reception_run(task_id)

    def _reserve_stop(self, nav: _Navigation, kind: str) -> None:
        run = self.db.get_reception_run(nav.task_id[4:])
        if run["phase"] != "cancel_requested":
            self.db.write_reception_run(nav.task_id[4:], kind, "cancel_requested", reason_code=nav.stop_reason,
                                        cancel_requested_at=now_iso(), cancel_status="pending")

    def _on_navigation(self, event: dict[str, Any]) -> None:
        nav = self._navigation
        if not nav or event["source_module"] != "module_a" or event.get("task_id") != nav.task_id:
            return
        payload = event["payload"]
        status = payload.get("nav_status")
        if nav.terminal in ("cancelled", "failed"):
            return
        if status == "FAILED" or payload.get("reason") == "HUB_DISCONNECTED":
            nav.terminal = "failed"
        elif status == "CANCELLED":
            nav.terminal = "cancelled"
        elif status == "ARRIVED" and not nav.stop_reason:
            if payload.get("poi_id") == nav.destination:
                nav.visited = True
            elif payload.get("poi_id") == "welcome_origin":
                nav.terminal = "completed" if nav.visited else "failed"
        nav.changed.set()

    async def execute(self, task: dict[str, Any], salutation: str | None) -> None:
        tid, kind = task["task_id"], task["kind"]
        lease = self.mutex.current_lease()
        if (not lease or lease.priority != TaskPriority.PMS_RECEPTION or lease.task_id != f"pms_{tid}"
                or self._worker or self.db.get_reception_run(tid)["phase"] != "acknowledged"):
            await self.bridge.record(tid, kind, "needs_review", "interrupted")
            return
        self._interrupted = None
        self._worker_task_id = tid
        try:
            self._worker = asyncio.create_task(self._run(lease, salutation), name="hub-pms-reception")
            await self._worker
        except asyncio.CancelledError:
            run = self.db.get_reception_run(tid)
            effects = {k: "unknown" for k in ("tts_status", "nav_status", "cancel_status") if run[k] == "sent"}
            await self.bridge.record(tid, kind, self._interrupted or "needs_review", "interrupted", **effects)
            if not self._interrupted or asyncio.current_task().cancelling():
                raise
        finally:
            self._worker = None
            self._worker_task_id = None

    def _ready(self, lease: LockLease) -> bool:
        return (self.mutex.owns_lease(lease.task_id, lease.generation)
                and self.gateway.business_ready(lease.task_id))

    async def _run(self, lease: LockLease, salutation: str | None) -> None:
        tid, kind = lease.task_id[4:], lease.task_kind
        if not self._ready(lease):
            await self.bridge.record(tid, kind, "failed", "robot_fault")
            return
        if kind == "vip_welcome":
            destination = "front_desk"
            greeting = f"尊敬的{salutation or '贵宾'}，欢迎光临，请随我前往前台。"
        else:
            destination = "self_checkin"
            greeting = "您好，欢迎光临，请随我前往自助入住机。"
        if not self.db.write_reception_run(tid, kind, "running", tts_status="sent"):
            return
        try:
            result = await self.gateway.play_tts(greeting, program_id=lease.task_id, wait_ack=True,
                                                 result_timeout_sec=30.0)
        except (OSError, RuntimeError, ValueError, WebSocketDisconnect):
            await self.bridge.record(tid, kind, "needs_review", "action_unconfirmed", tts_status="unknown")
            return
        if result.get("accepted") is not True or result.get("status") != "COMPLETED" or result.get("error"):
            await self.bridge.record(tid, kind, "failed", "robot_fault", tts_status="failed")
            return
        if not self.db.write_reception_run(tid, kind, "running", tts_status="confirmed"):
            return
        reason = await self.bridge.check_reception(tid, kind)
        if reason or not self._ready(lease):
            await self.bridge.record(tid, kind, "cancelled" if reason == "task_cancelled" else "needs_review",
                                     reason or "interrupted")
            return
        if not self.db.write_reception_run(tid, kind, "running", nav_status="sent"):
            return
        nav = self._navigation = _Navigation(lease.task_id, destination)
        try:
            await self._navigate(nav, lease)
        finally:
            self._navigation = None
            if self.gateway.pending_reception_stop == nav.task_id:
                self.gateway.pending_reception_stop = None

    async def _navigate(self, nav: _Navigation, lease: LockLease) -> None:
        tid, kind = nav.task_id[4:], lease.task_kind
        # Listen before sending. Terminal frames can precede the command ACK.
        ack = asyncio.create_task(self.gateway.goto_poi(nav.destination, task_id=nav.task_id,
                                                       auto_return_origin=True, wait_ack=True))
        ack.add_done_callback(lambda _: nav.changed.set())
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.navigation_timeout_sec
        interval = self.gateway.config.pms_reconcile_interval_sec
        next_check = loop.time() + interval
        try:
            while not nav.stop_reason:
                nav.changed.clear()
                if ack.done():
                    try:
                        accepted = ack.result().get("accepted") is True
                    except (OSError, RuntimeError, ValueError, WebSocketDisconnect):
                        self._request_stop(nav, "action_unconfirmed")
                        break
                    if not accepted or nav.terminal in ("failed", "cancelled"):
                        phase = nav.terminal if accepted else "failed"
                        await self.bridge.record(tid, kind, phase, "robot_fault" if phase == "failed" else
                                                 "task_cancelled", nav_status="failed")
                        return
                if loop.time() >= deadline:
                    self._request_stop(nav, "timeout")
                    break
                finishing = ack.done() and nav.terminal == "completed"
                if finishing or loop.time() >= next_check:
                    # A slow PMS read must not hold up a local cancel or takeover.
                    nav.inspection = asyncio.create_task(self.bridge.check_reception(tid, kind))
                    try:
                        reason = await nav.inspection
                    except asyncio.CancelledError:
                        if nav.stop_reason and not asyncio.current_task().cancelling():
                            break
                        raise
                    finally:
                        nav.inspection = None
                    next_check = loop.time() + interval
                    if reason or not self._ready(lease):
                        self._request_stop(nav, reason or "interrupted")
                        break
                    if finishing and not nav.stop_reason and nav.terminal == "completed":
                        await self.bridge.record(tid, kind, "completed", nav_status="confirmed")
                        return
                try:
                    await asyncio.wait_for(nav.changed.wait(), max(0, min(deadline, next_check) - loop.time()))
                except TimeoutError:
                    pass
            await self._stop_navigation(nav, kind)
        finally:
            ack.cancel()
            await asyncio.gather(ack, return_exceptions=True)

    async def _stop_navigation(self, nav: _Navigation, kind: str) -> None:
        tid = nav.task_id[4:]
        self._reserve_stop(nav, kind)
        try:
            async with asyncio.timeout(self.gateway.config.reception_cancel_wait_timeout_sec):
                if nav.terminal not in ("failed", "cancelled"):
                    self.db.write_reception_run(tid, kind, "cancel_requested", cancel_status="sent")
                    await self.gateway.cancel_task(nav.task_id, reason="reception_incomplete", wait_ack=False)
                while nav.terminal not in ("failed", "cancelled"):
                    nav.changed.clear()
                    await nav.changed.wait()
        except (OSError, RuntimeError, ValueError, WebSocketDisconnect):
            self.gateway.require_safe_heartbeat()
            await self.bridge.record(tid, kind, "needs_review", "cancel_unconfirmed",
                                     cancel_status="unknown", nav_status="unknown")
            return
        await self.bridge.record(tid, kind, nav.terminal, nav.stop_reason, cancel_status="confirmed", nav_status="failed")
