"""Global robot task mutex lock with P0..P6 priority preemption."""

from __future__ import annotations

import asyncio
import inspect
import logging
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Awaitable, Callable

from .config import now_iso

logger = logging.getLogger(__name__)


class TaskPriority(IntEnum):
    """Priority tiers aligned with docs/01-ARCHITECTURE.md (lower value = higher priority)."""

    ESTOP_FAULT = 0
    MANUAL_OVERRIDE = 1
    PROGRAM_PERFORMING = 2
    CHECKIN_OR_ELEVATOR = 3
    NAV_GOTO = 4
    PMS_RECEPTION = 5
    RECHARGING = 6


@dataclass(slots=True)
class LockLease:
    """Active ownership lease held on the robot mutex."""

    task_id: str
    priority: TaskPriority
    owner_module: str
    task_kind: str
    generation: int = 0
    atomic: bool = False
    acquired_at: str = field(default_factory=now_iso)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "priority": int(self.priority),
            "priority_name": self.priority.name,
            "owner_module": self.owner_module,
            "task_kind": self.task_kind,
            "atomic": self.atomic,
            "generation": self.generation,
            "acquired_at": self.acquired_at,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class AcquireResult:
    """Outcome of a mutex acquisition request."""

    acquired: bool
    reason: str
    lease: LockLease | None
    preempted: LockLease | None = None


PreemptionCallback = Callable[[LockLease, LockLease], Awaitable[None] | None]

_LOW_BATTERY_BLOCKED_PRIORITIES = frozenset(
    {
        TaskPriority.PROGRAM_PERFORMING,
        TaskPriority.CHECKIN_OR_ELEVATOR,
        TaskPriority.NAV_GOTO,
        TaskPriority.PMS_RECEPTION,
    }
)


class RobotMutexLock:
    """Single-robot exclusive task lock enforcing preemption and safety rules."""

    def __init__(self, low_battery_threshold_pct: float = 20.0) -> None:
        self.low_battery_threshold_pct = float(low_battery_threshold_pct)
        self._lock = asyncio.Lock()
        self._current: LockLease | None = None
        self._generation = 0
        self._battery_pct: float | None = 100.0
        self._charging: bool | None = False
        self._low_battery_blocked: bool = False
        self._preemption_callback: PreemptionCallback | None = None

    def set_preemption_callback(self, callback: PreemptionCallback | None) -> None:
        """Register an optional callback invoked when a higher-priority task preempts."""
        self._preemption_callback = callback

    def set_battery_state(
        self,
        battery_pct: float | None,
        charging: bool | None = False,
    ) -> None:
        """Update BMS battery state; low battery blocks new cloud dispatch tasks."""
        if battery_pct is None:
            self._battery_pct = None
            self._low_battery_blocked = False
        else:
            self._battery_pct = float(battery_pct)
            self._low_battery_blocked = self._battery_pct < self.low_battery_threshold_pct
        self._charging = None if charging is None else bool(charging)

    @property
    def is_idle(self) -> bool:
        return self._current is None

    @property
    def low_battery_blocked(self) -> bool:
        return self._low_battery_blocked

    def current_lease(self) -> LockLease | None:
        return self._current

    def owns_lease(self, task_id: str, generation: int) -> bool:
        lease = self._current
        return bool(lease and lease.task_id == task_id and lease.generation == generation
                    and not lease.metadata.get("invalidated"))

    def can_claim_pms_task(self) -> bool:
        """P5 PMS reception tasks may only be claimed when idle and battery allows."""
        return self._current is None and not self._low_battery_blocked

    def is_proactive_dialogue_paused(self) -> bool:
        """Pause Module D proactive greeting during P2 performance or P0/P1 emergency."""
        if self._current is None:
            return False
        return self._current.priority in {
            TaskPriority.ESTOP_FAULT,
            TaskPriority.MANUAL_OVERRIDE,
            TaskPriority.PROGRAM_PERFORMING,
        }

    async def acquire(
        self,
        task_id: str,
        priority: TaskPriority,
        owner_module: str,
        task_kind: str,
        *,
        atomic: bool | None = None,
        force: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> AcquireResult:
        """Attempt to acquire or preempt the global robot task lock."""
        prio = TaskPriority(priority)
        is_atomic = (prio == TaskPriority.CHECKIN_OR_ELEVATOR) if atomic is None else bool(atomic)
        preempted_lease: LockLease | None = None
        new_lease: LockLease | None = None
        callback = self._preemption_callback

        async with self._lock:
            if self._current is not None and self._current.task_id == task_id:
                if self._current.metadata.get("invalidated") or self._current.priority != prio:
                    return AcquireResult(False, "invalid_lease", self._current)
                if metadata:
                    self._current.metadata.update(metadata)
                return AcquireResult(acquired=True, reason="renewed", lease=self._current)

            if self._low_battery_blocked and prio in _LOW_BATTERY_BLOCKED_PRIORITIES:
                return AcquireResult(
                    acquired=False,
                    reason="low_battery_recharging",
                    lease=self._current,
                )

            if prio == TaskPriority.PMS_RECEPTION and self._current is not None:
                return AcquireResult(
                    acquired=False,
                    reason="robot_busy",
                    lease=self._current,
                )

            candidate = LockLease(
                generation=self._generation + 1,
                task_id=task_id,
                priority=prio,
                owner_module=owner_module,
                task_kind=task_kind,
                atomic=is_atomic,
                metadata=dict(metadata or {}),
            )

            if self._current is None:
                self._generation = candidate.generation
                self._current = candidate
                return AcquireResult(acquired=True, reason="acquired", lease=candidate)

            if (
                self._current.atomic
                and prio not in {TaskPriority.ESTOP_FAULT, TaskPriority.MANUAL_OVERRIDE}
                and not force
            ):
                return AcquireResult(
                    acquired=False,
                    reason="atomic_task_in_progress",
                    lease=self._current,
                )

            if prio < self._current.priority:
                preempted_lease = self._current
                self._generation = candidate.generation
                self._current = candidate
                new_lease = candidate
            else:
                return AcquireResult(
                    acquired=False,
                    reason="lower_or_equal_priority",
                    lease=self._current,
                )

        if preempted_lease is not None and new_lease is not None and callback is not None:
            try:
                res = callback(preempted_lease, new_lease)
                if inspect.isawaitable(res):
                    await res
            except Exception:
                logger.exception(
                    "Preemption callback failed (%s -> %s)",
                    preempted_lease.task_id,
                    new_lease.task_id,
                )

        return AcquireResult(
            acquired=True,
            reason="preempted",
            lease=new_lease,
            preempted=preempted_lease,
        )

    async def release(self, task_id: str, *, reason: str = "completed", generation: int | None = None) -> bool:
        """Release the lock only if currently held by task_id."""
        async with self._lock:
            if (self._current is None or self._current.task_id != task_id
                    or generation is not None and self._current.generation != generation):
                return False
            logger.debug("Released mutex lock %s (reason=%s)", task_id, reason)
            self._current = None
            return True

    async def force_release_all(self, *, reason: str = "reset") -> LockLease | None:
        """Clear any active lock unconditionally and return the prior lease."""
        async with self._lock:
            previous = self._current
            if previous is not None:
                logger.info("Force-released mutex lock %s (reason=%s)", previous.task_id, reason)
            self._current = None
            return previous

    def snapshot(self) -> dict[str, Any]:
        """Return a serializable snapshot for /api/health and diagnostics."""
        return {
            "generation": self._generation,
            "idle": self.is_idle,
            "current": self._current.to_dict() if self._current is not None else None,
            "battery_pct": self._battery_pct,
            "charging": self._charging,
            "low_battery_blocked": self._low_battery_blocked,
            "can_claim_pms_task": self.can_claim_pms_task(),
            "proactive_dialogue_paused": self.is_proactive_dialogue_paused(),
        }
