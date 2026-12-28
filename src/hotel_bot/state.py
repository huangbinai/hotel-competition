"""Unified in-process runtime state with thread-safe priority task mutex and live event fan-out."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from enum import IntEnum
import logging
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from .db import Database


logger = logging.getLogger(__name__)
CN_TZ = timezone(timedelta(hours=8))


def _now_iso() -> str:
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


class TaskPriority(IntEnum):
    """Strict preemption order: lower numeric value = higher priority."""

    ESTOP = 0
    MOTION_PAUSE = 1
    PROGRAM = 2
    CHECKIN = 3
    NAV = 4
    PMS_VIP = 5


PRIORITY_LABELS: dict[int, str] = {
    int(TaskPriority.ESTOP): "急停(P0)",
    int(TaskPriority.MOTION_PAUSE): "暂停运动(P1)",
    int(TaskPriority.PROGRAM): "节目演出(P2)",
    int(TaskPriority.CHECKIN): "自助入住陪护(P3)",
    int(TaskPriority.NAV): "点位导览/动作(P4)",
    int(TaskPriority.PMS_VIP): "入住迎宾联动(P5)",
}


def priority_label(priority: int) -> str:
    return PRIORITY_LABELS.get(int(priority), f"P{int(priority)}")


def _infer_priority(task: dict[str, Any]) -> int:
    raw = task.get("priority")
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw
    kind = str(task.get("kind") or "")
    return {
        "estop": int(TaskPriority.ESTOP),
        "motion_pause": int(TaskPriority.MOTION_PAUSE),
        "program": int(TaskPriority.PROGRAM),
        "checkin": int(TaskPriority.CHECKIN),
        "nav": int(TaskPriority.NAV),
        "action": int(TaskPriority.NAV),
        "gesture": int(TaskPriority.NAV),
        "vip_welcome": int(TaskPriority.PMS_VIP),
    }.get(kind, int(TaskPriority.NAV))


class AppState:
    """Single shared state object owned by the V2 process."""

    def __init__(self, db: Database, *, pois: list[dict[str, Any]] | None = None, mock: bool = False) -> None:
        self.db = db
        self.pois = [dict(p) for p in (pois or [])]
        self.mock = mock
        self._lock = threading.RLock()
        self._transition_lock = threading.RLock()
        self._motion_revision = uuid4().hex
        self._dashboard_pending = False
        self._dashboard_views: dict[str, tuple[str, str, float]] = {}
        self._safety_epoch = 0
        self.motion_paused: bool = False
        self.motion_pause_reason: str = ""
        self.active_task: dict[str, Any] | None = None
        self._active_owner_id: str | None = None
        self._active_priority: int | None = None
        self._active_preempt_cb: Callable[[str], None] | None = None
        self._manual_proactive_muted: bool = False
        self._program_proactive_muted: bool = False
        self.last_ota_event: dict[str, Any] | None = None
        self._ota_observer: Callable[[str, str, str], None] | None = None
        self.robot_telemetry: dict[str, Any] = {}
        self.started_at: str = _now_iso()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._listeners: set[asyncio.Queue[dict[str, Any]]] = set()

    @property
    def proactive_muted(self) -> bool:
        with self._lock:
            return self._manual_proactive_muted or self._program_proactive_muted

    @proactive_muted.setter
    def proactive_muted(self, muted: bool) -> None:
        with self._lock:
            self._manual_proactive_muted = bool(muted)

    def set_program_muted(self, muted: bool) -> bool:
        with self._lock:
            self._program_proactive_muted = bool(muted)
            return self._manual_proactive_muted or self._program_proactive_muted

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        with self._lock:
            self._loop = loop

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        with self._lock:
            self._listeners.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        with self._lock:
            self._listeners.discard(q)

    def latch_emergency_pause(self, reason: str) -> None:
        """Close the local motion gate without waiting for storage, callbacks or I/O."""
        with self._lock:
            self._safety_epoch += 1
            self._motion_revision = uuid4().hex
            self.motion_paused = True
            self.motion_pause_reason = reason

    def set_motion_paused(self, paused: bool, reason: str = "", *,
                          expected_revision: str | None = None) -> dict[str, Any] | None:
        paused_bool = bool(paused)
        clean_reason = reason.strip() if paused_bool else ""
        with self._lock:
            if not paused_bool and expected_revision is not None and expected_revision != self._motion_revision:
                return None
            self._safety_epoch += 1
            self._motion_revision = uuid4().hex
            self.motion_paused = paused_bool
            self.motion_pause_reason = clean_reason
        if paused_bool:
            self.preempt_all(TaskPriority.MOTION_PAUSE, clean_reason or "motion_paused")
        event = self.publish_event(
            "safety",
            "motion_pause_changed",
            {"paused": self.motion_paused, "reason": self.motion_pause_reason},
        )
        return event

    def get_active_task(self) -> dict[str, Any] | None:
        with self._lock:
            return deepcopy(self.active_task) if self.active_task is not None else None

    @property
    def motion_revision(self) -> str:
        with self._lock:
            return self._motion_revision

    @property
    def safety_epoch(self) -> int:
        with self._lock:
            return self._safety_epoch

    def invalidate_motion_requests(self) -> None:
        with self._lock:
            self._motion_revision = uuid4().hex

    def issue_dashboard_view(self, revision: str, page: str = "") -> str:
        """A read can replace its tab's previous view, never grant motion from a stale snapshot."""
        with self._lock:
            if revision != self._motion_revision:
                return ""
            now = time.monotonic()
            self._dashboard_views = {
                key: view for key, view in self._dashboard_views.items()
                if view[0] == revision and view[2] > now and (not page or view[1] != page)
            }
            if len(self._dashboard_views) >= 512:
                self._dashboard_views.pop(next(iter(self._dashboard_views)))
            token = uuid4().hex
            self._dashboard_views[token] = (revision, page, now + 20.0)
            return token

    def claim_dashboard_motion(self, revision: str, *, unlocking: bool = False) -> str | None:
        """Consume a page snapshot once, even when a write loses its HTTP response."""
        with self._lock:
            view = self._dashboard_views.pop(revision, None)
            if (self._dashboard_pending or not view or view[0] != self._motion_revision
                    or view[2] <= time.monotonic() or (self.motion_paused and not unlocking)
                    or (unlocking and (self.active_task or {}).get("phase") in ("GUEST_STOPPING", "STOP_UNCONFIRMED"))):
                return None
            self._dashboard_pending = True
            self._motion_revision = uuid4().hex
            return self._motion_revision

    def finish_dashboard_motion(self) -> None:
        with self._lock:
            self._dashboard_pending = False
            self._motion_revision = uuid4().hex

    def acquire_task(
        self,
        task: dict[str, Any],
        priority: TaskPriority | int,
        *,
        owner_id: str | None = None,
        on_preempt: Callable[[str], None] | None = None,
        reason: str = "",
        allow_same_priority_if: Callable[[dict[str, Any]], bool] | None = None,
        only_if_idle: bool = False,
        expected_revision: str | None = None,
    ) -> tuple[bool, dict[str, Any] | None]:
        """Atomically acquire active_task with strict priority preemption.

        Returns (True, None) on success or (False, blocking_task_copy) when a
        same-or-higher-priority task already owns the robot (unless `prio == cur_prio`
        and `allow_same_priority_if(cur)` returns True).
        """
        prio = int(priority)
        eff_owner = owner_id or str(task.get("owner_id") or task.get("task_id") or task.get("kind") or "task")
        preempt_cb: Callable[[str], None] | None = None
        preempted_task: dict[str, Any] | None = None

        with self._transition_lock:
            with self._lock:
                cur = self.active_task
                initial_safety = self._safety_epoch
                if expected_revision is not None and self._motion_revision != expected_revision:
                    return False, deepcopy(cur)
                if only_if_idle and cur is not None:
                    return False, deepcopy(cur)
                retained_nav = bool(cur and cur.get("kind") in ("nav", "vip_welcome") and self._active_preempt_cb)
                if (cur is not None and cur.get("kind") in ("nav", "vip_welcome")
                        and (cur.get("phase") in ("STARTING", "GUEST_STOPPING", "WAITING_GUEST",
                                                  "GUEST_RESUMING", "STOP_UNCONFIRMED")
                             or self._active_owner_id == eff_owner)
                        and prio > int(TaskPriority.MOTION_PAUSE)):
                    # Check under the task mutex, including same-owner and VIP preemption.
                    # Only the navigation service may transition a retained route.
                    return False, deepcopy(cur)
                cur_owner = self._active_owner_id
                cur_prio = self._active_priority if self._active_priority is not None else (
                    _infer_priority(cur) if cur is not None else None
                )
                if cur is not None and cur_owner == eff_owner:
                    merged = {**cur, **task, "priority": min(prio, cur_prio if cur_prio is not None else prio), "owner_id": eff_owner}
                    self.active_task = merged
                    self._motion_revision = uuid4().hex
                    if on_preempt is not None:
                        self._active_preempt_cb = on_preempt
                    task_snapshot = deepcopy(merged)
                    same_owner = True
                else:
                    same_owner = False
                    if cur is not None and cur_prio is not None:
                        can_preempt_same = (
                            prio == cur_prio
                            and callable(allow_same_priority_if)
                            and bool(allow_same_priority_if(cur))
                        )
                        if prio >= cur_prio and not can_preempt_same:
                            return False, deepcopy(cur)
                    if cur is not None:
                        preempt_cb = self._active_preempt_cb
                        preempted_task = deepcopy(cur)
                        if not retained_nav:
                            self.active_task = None
                            self._active_owner_id = None
                            self._active_priority = None
                            self._active_preempt_cb = None

            if not same_owner:
                if preempt_cb is not None:
                    preempt_reason = reason or f"preempted_by_{task.get('kind', 'higher_priority')}"
                    try:
                        preempt_cb(preempt_reason)
                    except Exception:
                        logger.exception("task_preempt_callback_failed reason=%s", preempt_reason)
                    with self._lock:
                        if retained_nav and self.active_task is not None:
                            return False, deepcopy(self.active_task)
                if preempted_task is not None:
                    self.publish_event(
                        "robot",
                        "task_preempted",
                        {
                            "preempted_kind": preempted_task.get("kind"),
                            "preempted_priority": preempted_task.get("priority"),
                            "by_kind": task.get("kind"),
                            "by_priority": prio,
                        },
                    )
                installed = {
                    **task,
                    "priority": prio,
                    "owner_id": eff_owner,
                    "started_at": task.get("started_at") or _now_iso(),
                }
                with self._lock:
                    if initial_safety != self._safety_epoch and prio > int(TaskPriority.MOTION_PAUSE):
                        return False, deepcopy(self.active_task)
                    self.active_task = installed
                    self._motion_revision = uuid4().hex
                    self._active_owner_id = eff_owner
                    self._active_priority = prio
                    self._active_preempt_cb = on_preempt
                    task_snapshot = deepcopy(installed)

        self.publish_event("robot", "active_task_changed", {"active_task": task_snapshot})
        return True, None

    def can_run_under_owner(self, owner_id: str | None) -> bool:
        if not owner_id:
            return False
        with self._lock:
            return self.active_task is not None and self._active_owner_id == owner_id

    def update_active_task(
        self, owner_id: str, patch: dict[str, Any], *, emit_event: bool = False,
        unless_stopped: threading.Event | None = None,
    ) -> bool:
        with self._lock:
            if self.active_task is None or self._active_owner_id != owner_id:
                return False
            if unless_stopped is not None and unless_stopped.is_set():
                return False
            if any(k in patch and patch[k] != self.active_task.get(k)
                   for k in ("phase", "hold_id", "task_id", "poi_id", "tour_index", "resume_authority")):
                self._motion_revision = uuid4().hex
            self.active_task.update(patch)
            snap = deepcopy(self.active_task)
        if emit_event:
            self.publish_event("robot", "active_task_changed", {"active_task": snap})
        return True

    def release_task(self, owner_id: str | None = None, *, kind: str | None = None,
                     unless_stopped: threading.Event | None = None) -> bool:
        released = False
        with self._lock:
            if self.active_task is None:
                return False
            if unless_stopped is not None and unless_stopped.is_set():
                return False
            if owner_id is not None and self._active_owner_id != owner_id:
                return False
            if owner_id is None and kind is not None and self.active_task.get("kind") != kind:
                return False
            self.active_task = None
            self._motion_revision = uuid4().hex
            self._active_owner_id = None
            self._active_priority = None
            self._active_preempt_cb = None
            released = True
        if released:
            self.publish_event("robot", "active_task_changed", {"active_task": None})
        return released

    def preempt_all(self, priority: TaskPriority | int, reason: str) -> dict[str, Any] | None:
        """Preempt any active task strictly lower priority than `priority`."""
        prio = int(priority)
        preempt_cb: Callable[[str], None] | None = None
        preempted: dict[str, Any] | None = None
        with self._transition_lock:
            with self._lock:
                cur = self.active_task
                if cur is None:
                    return None
                cur_prio = self._active_priority if self._active_priority is not None else _infer_priority(cur)
                if cur_prio <= prio:
                    return None
                preempt_cb = self._active_preempt_cb
                preempted = deepcopy(cur)
                self._motion_revision = uuid4().hex
                # Navigation releases its own owner only after the physical stop.
                # Keep pending and unconfirmed brakes visible even under a global lock.
                if cur.get("kind") not in ("nav", "vip_welcome") or preempt_cb is None:
                    self.active_task = None
                    self._active_owner_id = None
                    self._active_priority = None
                    self._active_preempt_cb = None
            if preempt_cb is not None:
                try:
                    preempt_cb(reason)
                except Exception:
                    logger.exception("preempt_all_callback_failed reason=%s", reason)
        if preempted is not None:
            self.publish_event(
                "robot",
                "task_preempted",
                {
                    "preempted_kind": preempted.get("kind"),
                    "preempted_priority": preempted.get("priority"),
                    "by_priority": prio,
                    "reason": reason,
                },
            )
            self.publish_event("robot", "active_task_changed", {"active_task": self.get_active_task()})
        return preempted

    def set_active_task(self, task: dict[str, Any] | None) -> None:
        """Backward-compatible direct setter."""
        with self._lock:
            self._motion_revision = uuid4().hex
            if task is None:
                self.active_task = None
                self._active_owner_id = None
                self._active_priority = None
                self._active_preempt_cb = None
                snap = None
            else:
                installed = dict(task)
                prio = _infer_priority(installed)
                installed.setdefault("priority", prio)
                owner = str(installed.get("owner_id") or installed.get("task_id") or installed.get("kind") or "task")
                installed.setdefault("owner_id", owner)
                self.active_task = installed
                self._active_owner_id = owner
                self._active_priority = prio
                self._active_preempt_cb = None
                snap = deepcopy(installed)
        self.publish_event("robot", "active_task_changed", {"active_task": snap})

    def update_telemetry(self, telemetry: dict[str, Any]) -> None:
        with self._lock:
            self.robot_telemetry = deepcopy(telemetry)

    def set_ota_observer(self, cb: Callable[[str, str, str], None] | None) -> None:
        with self._lock:
            self._ota_observer = cb

    def trigger_ota(self, reason: str, *, lang: str = "zh", session_id: str = "") -> dict[str, Any]:
        payload = {
            "reason": reason,
            "lang": lang,
            "session_id": session_id,
            "ts": _now_iso(),
        }
        with self._lock:
            self.last_ota_event = dict(payload)
            observer = self._ota_observer
        event = self.publish_event("ota", "ota_triggered", payload)
        if callable(observer):
            try:
                observer(reason, lang, session_id)
            except Exception:
                logger.exception("ota_observer_failed")
        return event

    def publish_event(self, category: str, name: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        body = deepcopy(payload) if payload else {}
        event_id = self.db.record_event(category, name, body)
        event = {
            "id": event_id,
            "ts": _now_iso(),
            "category": category,
            "name": name,
            "payload": body,
        }
        with self._lock:
            listeners = list(self._listeners)
            loop = self._loop
        if loop is not None and not loop.is_closed():
            for q in listeners:
                def _put(queue: asyncio.Queue[dict[str, Any]] = q, item: dict[str, Any] = event) -> None:
                    if queue.full():
                        try:
                            queue.get_nowait()
                        except asyncio.QueueEmpty:
                            pass
                    try:
                        queue.put_nowait(item)
                    except asyncio.QueueFull:
                        pass
                try:
                    loop.call_soon_threadsafe(_put)
                except RuntimeError:
                    # Event loop closed concurrently during shutdown.
                    break
        return event

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            data = {
                "mock": self.mock,
                "started_at": self.started_at,
                "motion_paused": self.motion_paused,
                "motion_pause_reason": self.motion_pause_reason,
                "motion_revision": self._motion_revision,
                "dashboard_motion_pending": self._dashboard_pending,
                "proactive_muted": self._manual_proactive_muted or self._program_proactive_muted,
                "active_task": deepcopy(self.active_task) if self.active_task is not None else None,
                "robot_telemetry": deepcopy(self.robot_telemetry),
                "last_ota_event": deepcopy(self.last_ota_event) if self.last_ota_event is not None else None,
                "pois": [dict(p) for p in self.pois],
            }
        # Fetch SQLite events outside state lock so snapshot never deadlocks or stalls writers.
        data["recent_events"] = self.db.list_events(limit=25)
        return data
