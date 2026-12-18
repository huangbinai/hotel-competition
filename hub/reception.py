"""Run one acknowledged PMS reception under its existing P5 lease."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from .a_ws_gateway import RobotOfflineError, RobotWSGateway
from .event_bus import EventBus
from .mutex_lock import LockLease, RobotMutexLock, TaskPriority


@dataclass
class _Navigation:
    task_id: str
    destination: str
    result: asyncio.Future[str]
    visited: bool = False


class ReceptionDispatcher:
    """Deliver the greeting, then guide and return. Never restart on reconnect."""

    def __init__(
        self, gateway: RobotWSGateway, bus: EventBus, mutex: RobotMutexLock,
        *, navigation_timeout_sec: float = 180.0,
    ) -> None:
        self.gateway = gateway
        self.mutex = mutex
        self.navigation_timeout_sec = navigation_timeout_sec
        self._navigation: _Navigation | None = None
        self._worker: asyncio.Task[str] | None = None
        self._interrupted: str | None = None
        gateway.on_reception_interrupt = self._interrupt
        bus.register_handler("nav_task_event", self._on_navigation)

    def can_receive(self) -> bool:
        # Arrival can precede the next IDLE heartbeat. Leave pending work in B
        # while A is busy. Offline receipts still trigger a front-desk handoff.
        return not self.gateway.is_online or (
            self.gateway.state.active_mode == "IDLE" and self.gateway.state.estop is False
        )

    def _interrupt(self, reason: str | RobotOfflineError) -> None:
        if self._worker and not self._worker.done() and not self._interrupted:
            self._interrupted = "failed" if isinstance(reason, RobotOfflineError) else "cancelled"
            self._worker.cancel()

    def _on_navigation(self, event: dict[str, Any]) -> None:
        nav = self._navigation
        if (nav is None or nav.result.done() or event["source_module"] != "module_a"
                or event.get("task_id") != nav.task_id):
            return
        payload = event["payload"]
        status = payload.get("nav_status")
        if status == "FAILED" or payload.get("reason") == "HUB_DISCONNECTED":
            nav.result.set_result("failed")
        elif status == "CANCELLED":
            nav.result.set_result("cancelled")
        elif status == "ARRIVED":
            if payload.get("poi_id") == nav.destination:
                nav.visited = True
            elif payload.get("poi_id") == "welcome_origin":
                nav.result.set_result("completed" if nav.visited else "failed")

    async def execute(self, task: dict[str, Any], salutation: str | None) -> str:
        lease = self.mutex.current_lease()
        if (lease is None or lease.priority != TaskPriority.PMS_RECEPTION
                or lease.task_id != f"pms_{task['task_id']}" or self._worker is not None):
            return "cancelled"
        self._interrupted = None
        # Interrupt only this worker. The bridge must keep polling after preemption.
        self._worker = asyncio.create_task(
            self._run(lease, salutation), name="hub-pms-reception",
        )
        try:
            return await self._worker
        except asyncio.CancelledError:
            if self._interrupted and not asyncio.current_task().cancelling():
                return self._interrupted
            raise
        finally:
            self._worker = None

    async def _run(self, lease: LockLease, salutation: str | None) -> str:
        if self.mutex.current_lease() is not lease:
            return "cancelled"
        if not self.gateway.is_online or not self.can_receive():
            return "failed"
        if lease.task_kind == "vip_welcome":
            destination = "front_desk"
            greeting = f"尊敬的{salutation or '贵宾'}，欢迎光临，请随我前往前台。"
        elif lease.task_kind == "guide_check_in":
            destination = "self_checkin"
            greeting = "您好，欢迎光临，请随我前往自助入住机。"
        else:
            return "failed"

        result = await self.gateway.play_tts(
            greeting, program_id=lease.task_id, item_index=0, wait_ack=True, result_timeout_sec=30.0,
        )
        if result.get("accepted") is not True or result.get("error") == "HUB_DISCONNECTED":
            return "failed"
        if result.get("status") != "COMPLETED":
            return "cancelled" if result.get("status") == "ABORTED" else "failed"
        if self.mutex.current_lease() is not lease:
            return "cancelled"
        if self.mutex.low_battery_blocked or not self.gateway.is_online:
            return "failed"

        # Register before sending. An immediate nav.status may precede cmd.ack.
        nav = _Navigation(lease.task_id, destination, asyncio.get_running_loop().create_future())
        self._navigation = nav
        try:
            async with asyncio.timeout(self.navigation_timeout_sec):
                ack = await self.gateway.goto_poi(
                    destination, task_id=lease.task_id, auto_return_origin=True, wait_ack=True,
                )
                if ack.get("accepted") is not True:
                    return "failed"
                return await nav.result
        except (TimeoutError, asyncio.CancelledError):
            # On takeover the gateway owns cancellation. Do not issue a second
            # stop or send an old cancellation down a replacement connection.
            if (not self._interrupted and self.gateway.is_online
                    and self.mutex.current_lease() is lease):
                with suppress(TimeoutError, OSError, RuntimeError):
                    async with asyncio.timeout(3.0):
                        await self.gateway.cancel_task(lease.task_id, reason="reception_incomplete")
            raise
        finally:
            self._navigation = None
            nav.result.cancel()
