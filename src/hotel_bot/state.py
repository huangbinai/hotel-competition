"""Unified in-process runtime state with thread-safe priority task mutex and live event fan-out."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from enum import IntEnum
import logging
import threading
import time
from typing import Any, Callable, Iterator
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


PRIORITY_LABELS: dict[int, str] = {
    int(TaskPriority.ESTOP): "急停(P0)",
    int(TaskPriority.MOTION_PAUSE): "暂停运动(P1)",
    int(TaskPriority.PROGRAM): "节目演出(P2)",
    int(TaskPriority.CHECKIN): "自助入住陪护(P3)",
    int(TaskPriority.NAV): "点位导览/动作(P4)",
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
        self._state_instance = uuid4().hex
        self._task_version = 0
        self._dashboard_pending = False
        self._dashboard_views: dict[str, tuple[str, str, float, int]] = {}
        self._safety_epoch = 0
        self._privacy_session_id: str | None = None
        self._unconfirmed_privacy_session: str | None = None
        self.motion_paused: bool = False
        self.motion_pause_reason: str = ""
        self.active_task: dict[str, Any] | None = None
        self._active_owner_id: str | None = None
        self._active_priority: int | None = None
        self._active_preempt_cb: Callable[[str], None] | None = None
        self._pause_observer: Callable[[], bool] | None = None
        self._pauses_pending = 0
        self._manual_proactive_muted: bool = False
        self._program_proactive_muted: bool = False
        self.last_ota_event: dict[str, Any] | None = None
        self._ota_observer: Callable[[str, str, str], None] | None = None
        self.robot_telemetry: dict[str, Any] = {}
        self._telemetry_read = 0
        self._telemetry_applied = 0
        self._recent_dispatches: list[dict[str, str]] = []
        self._last_waypoint_arrival: dict[str, Any] | None = None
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

    def set_pause_observer(self, observer: Callable[[], bool]) -> None:
        with self._lock:
            self._pause_observer = observer

    def set_motion_paused(self, paused: bool, reason: str = "", *,
                          expected_revision: str | None = None) -> dict[str, Any] | None:
        paused_bool = bool(paused)
        clean_reason = reason.strip() if paused_bool else ""
        if not paused_bool:
            with self._lock:
                if expected_revision is None:
                    expected_revision = self._motion_revision
                if self._pauses_pending or expected_revision != self._motion_revision:
                    return None
                verify_stop = self._pause_observer if self.motion_paused else None
            # Retry an unconfirmed shortcut stop by its original command ID.
            # Never hold the state lock across I/O or clear a newer pause.
            if verify_stop is not None and not verify_stop():
                return None
        with self._lock:
            if not paused_bool and (self._pauses_pending or (
                    expected_revision is not None and expected_revision != self._motion_revision)):
                return None
            self._safety_epoch += 1
            self._motion_revision = uuid4().hex
            self.motion_paused = paused_bool
            self.motion_pause_reason = clean_reason
            if paused_bool:
                self._pauses_pending += 1
                observer = self._pause_observer
        if paused_bool:
            try:
                try:
                    self.preempt_all(TaskPriority.MOTION_PAUSE, clean_reason or "motion_paused")
                finally:
                    if observer is not None:
                        observer()
            finally:
                with self._lock:
                    self._pauses_pending -= 1
        event = self.publish_event(
            "safety",
            "motion_pause_changed",
            {"paused": paused_bool, "reason": clean_reason},
        )
        return event

    def get_active_task(self) -> dict[str, Any] | None:
        with self._lock:
            return deepcopy(self.active_task) if self.active_task is not None else None

    def _task_frame_locked(self) -> dict[str, Any]:
        # Capture ordering with the task mutation, before SQLite or a socket
        # can delay this notification behind a subsequent transition.
        return {"active_task": deepcopy(self.active_task), "task_version": self._task_version,
                "state_instance": self._state_instance}

    @contextmanager
    def task_transition(self) -> Iterator[None]:
        """Serialize check-in state changes with task acquisition and preemption, in that order."""
        with self._transition_lock:
            yield

    @property
    def privacy_session_id(self) -> str | None:
        with self._lock:
            return self._privacy_session_id

    @property
    def checkin_waiting(self) -> bool:
        """The ordinary kiosk guard lasts exactly as long as its task owner."""
        with self._lock:
            return bool(self.active_task and self.active_task.get("kind") == "checkin")

    @property
    def unconfirmed_privacy_session(self) -> str | None:
        with self._lock:
            return self._unconfirmed_privacy_session

    def set_privacy_session(self, session_id: str | None, *, stop_unconfirmed: bool = False) -> None:
        """Independent of pause, task ownership and E-stop reset. Only the companion writes this."""
        with self._lock:
            unconfirmed = session_id if stop_unconfirmed else None
            if (session_id, unconfirmed) == (self._privacy_session_id, self._unconfirmed_privacy_session):
                return
            self._privacy_session_id = session_id
            self._unconfirmed_privacy_session = unconfirmed
            if unconfirmed:
                self.latch_emergency_pause("核验静候未确认停稳，请立即现场核实，必要时使用硬件急停")
            else:
                self._safety_epoch += 1
                self._motion_revision = uuid4().hex

    def accept_kiosk_arrival(
        self, nav_owner: str, stopped: threading.Event, task: dict[str, Any], on_preempt: Callable[[str], None],
    ) -> bool:
        """Replace a verified, stationary single-stop route without cancelling it or ever going idle."""
        with self._lock:
            cur = self.active_task or {}
            if (self.motion_paused or self._privacy_session_id or stopped.is_set()
                    or self._active_owner_id != nav_owner or cur.get("kind") != "nav"
                    or cur.get("phase") != "ARRIVED" or cur.get("poi_id") != "self_checkin"
                    or cur.get("mode") == "tour"):
                return False
            self._active_owner_id = task["owner_id"]
            self._active_priority = int(TaskPriority.CHECKIN)
            self._active_preempt_cb = on_preempt
            self.active_task = {**task, "priority": self._active_priority, "started_at": _now_iso()}
            self._task_version += 1
            self._safety_epoch += 1
            self._motion_revision = uuid4().hex
            return True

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
            # A brake or emergency during a stationary visit revokes its later
            # automatic return as well as any immediate departure.
            if self.active_task and self.active_task.get("kind") == "checkin":
                self.active_task["return_on_end"] = False
                self._task_version += 1
            self._motion_revision = uuid4().hex

    def veto_checkin_return(self, revision: str) -> str | None:
        """A stop may only narrow permissions on the visit that heard it."""
        with self._lock:
            if (revision != self._motion_revision or not self.active_task
                    or self.active_task.get("kind") != "checkin" or not self.active_task.get("return_on_end")):
                return None
            self.invalidate_motion_requests()
            return self._motion_revision

    def issue_dashboard_view(self, revision: str, page: str = "", read_id: int = 0) -> str:
        """A read can replace its tab's previous view, never grant motion from a stale snapshot."""
        with self._lock:
            if revision != self._motion_revision:
                return ""
            now = time.monotonic()
            # The initial state read and WebSocket snapshot can race. A slow
            # older GET must not revoke the newer view already on that tablet.
            if page and read_id and any(
                view[0] == revision and view[1] == page and view[2] > now and view[3] >= read_id
                for view in self._dashboard_views.values()
            ):
                return ""
            self._dashboard_views = {
                key: view for key, view in self._dashboard_views.items()
                if view[0] == revision and view[2] > now and (not page or view[1] != page)
            }
            if len(self._dashboard_views) >= 512:
                self._dashboard_views.pop(next(iter(self._dashboard_views)))
            token = uuid4().hex
            self._dashboard_views[token] = (revision, page, now + 20.0, read_id)
            return token

    def claim_dashboard_motion(self, revision: str, *, unlocking: bool = False) -> str | None:
        """Consume a page snapshot once, even when a write loses its HTTP response."""
        with self._lock:
            view = self._dashboard_views.pop(revision, None)
            if (self._dashboard_pending or self._pauses_pending or not view or view[0] != self._motion_revision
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
        expected_safety_epoch: int | None = None,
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
                if prio > int(TaskPriority.MOTION_PAUSE) and (
                    self.motion_paused or (expected_safety_epoch is not None and expected_safety_epoch != initial_safety)
                ):
                    return False, deepcopy(cur)
                if self._privacy_session_id and prio > int(TaskPriority.MOTION_PAUSE):
                    return False, deepcopy(cur) or {"kind": "checkin", "privacy_hold": True}
                # A manually launched P2 show (even one reusing the owner) must
                # never interrupt a stationary guest. P0/P1 still preempt.
                if cur and cur.get("kind") == "checkin" and prio > int(TaskPriority.MOTION_PAUSE):
                    return False, deepcopy(cur)
                if expected_revision is not None and self._motion_revision != expected_revision:
                    return False, deepcopy(cur)
                if only_if_idle and cur is not None:
                    return False, deepcopy(cur)
                retained_nav = bool(cur and cur.get("kind") == "nav" and self._active_preempt_cb)
                if (cur is not None and cur.get("kind") == "nav"
                        and (cur.get("phase") in ("STARTING", "GUEST_STOPPING", "WAITING_GUEST",
                                                  "GUEST_RESUMING", "STOP_UNCONFIRMED")
                             or self._active_owner_id == eff_owner)
                        and prio > int(TaskPriority.MOTION_PAUSE)):
                    # Check under the task mutex, including same-owner requests and preemption.
                    # Only the navigation service may transition a retained route.
                    return False, deepcopy(cur)
                cur_owner = self._active_owner_id
                previous_callback = self._active_preempt_cb
                cur_prio = self._active_priority if self._active_priority is not None else (
                    _infer_priority(cur) if cur is not None else None
                )
                if cur is not None and cur_owner == eff_owner:
                    installed = {**cur, **task, "priority": min(prio, cur_prio if cur_prio is not None else prio), "owner_id": eff_owner}
                    self.active_task = installed
                    self._active_priority = installed["priority"]
                    self._motion_revision = uuid4().hex
                    if on_preempt is not None:
                        self._active_preempt_cb = on_preempt
                    self._task_version += 1
                    frame = self._task_frame_locked()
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
                            self._task_version += 1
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
                    if installed.get("kind") == "checkin":
                        self._safety_epoch += 1
                    self._motion_revision = uuid4().hex
                    self._active_owner_id = eff_owner
                    self._active_priority = prio
                    self._active_preempt_cb = on_preempt
                    self._task_version += 1
                    frame = self._task_frame_locked()

        try:
            self.publish_event("robot", "active_task_changed", frame)
        except BaseException:
            # The caller has not received ownership and cannot clean up. An
            # intervening acquisition (even with the same ID) owns a new object.
            with self._lock:
                if self.active_task is installed:
                    self.active_task = cur if same_owner else None
                    self._task_version += 1
                    self._active_owner_id = cur_owner if same_owner else None
                    self._active_priority = cur_prio if same_owner else None
                    self._active_preempt_cb = previous_callback if same_owner else None
                    self._motion_revision = uuid4().hex
            raise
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
                   for k in ("phase", "hold_id", "task_id", "poi_id", "tour_index", "resume_authority", "checkin_version")):
                self._motion_revision = uuid4().hex
            self.active_task.update(patch)
            if patch:
                self._task_version += 1
            if emit_event:
                frame = self._task_frame_locked()
        if emit_event:
            try:
                self.publish_event("robot", "active_task_changed", frame)
            except Exception:
                # The transition is already visible and may reflect a physical
                # command. A notification failure must not abandon its monitor.
                logger.exception("active_task_notification_failed")
        return True

    def release_task(self, owner_id: str | None = None, *, kind: str | None = None,
                     unless_stopped: threading.Event | None = None) -> bool:
        return self._release_task(owner_id, kind, unless_stopped) is not None

    def release_for_departure(self, owner_id: str, expected_revision: str) -> str | None:
        """Return only the revision created by this release, never a later brake or other command."""
        revisions = self._release_task(owner_id, None, None)
        if revisions and revisions[0] == expected_revision:
            return revisions[1]
        return None

    def _release_task(self, owner_id: str | None, kind: str | None,
                      unless_stopped: threading.Event | None) -> tuple[str, str] | None:
        with self._lock:
            if self.active_task is None:
                return None
            if unless_stopped is not None and unless_stopped.is_set():
                return None
            if owner_id is not None and self._active_owner_id != owner_id:
                return None
            if owner_id is None and kind is not None and self.active_task.get("kind") != kind:
                return None
            self.active_task = None
            revisions = self._motion_revision, uuid4().hex
            self._motion_revision = revisions[1]
            self._active_owner_id = None
            self._active_priority = None
            self._active_preempt_cb = None
            self._task_version += 1
            frame = self._task_frame_locked()
        try:
            self.publish_event("robot", "active_task_changed", frame)
        except Exception:
            # Release already committed in memory. Do not turn a successful
            # device receipt into an apparent failure that invites a retry.
            logger.exception("task_release_notification_failed")
        return revisions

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
                if cur_prio <= prio or (cur.get("kind") == "checkin" and prio > int(TaskPriority.MOTION_PAUSE)):
                    return None
                preempt_cb = self._active_preempt_cb
                preempted = deepcopy(cur)
                self._motion_revision = uuid4().hex
                # Navigation releases its own owner only after the physical stop.
                # Keep pending and unconfirmed brakes visible even under a global lock.
                if cur.get("kind") != "nav" or preempt_cb is None:
                    self.active_task = None
                    self._task_version += 1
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
            with self._lock:
                frame = self._task_frame_locked()
            self.publish_event("robot", "active_task_changed", frame)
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
            self._task_version += 1
            frame = self._task_frame_locked()
        self.publish_event("robot", "active_task_changed", frame)

    def read_telemetry(self, fetch: Callable[[], dict[str, Any]]) -> dict[str, Any]:
        """Return this caller's sample while ordering writes to the shared display."""
        with self._lock:
            self._telemetry_read += 1
            ticket = self._telemetry_read
        sample = fetch()
        self.update_telemetry(sample, ticket=ticket)
        return sample

    def update_telemetry(self, telemetry: dict[str, Any], *, ticket: int | None = None) -> None:
        with self._lock:
            if ticket is None:
                self._telemetry_read += 1
                ticket = self._telemetry_read
            if ticket <= self._telemetry_applied:
                return
            self._telemetry_applied = ticket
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

    def record_dispatch(self, destination_id: str, *, map_id: str = "") -> None:
        """Keep accepted guest destinations for this process only, without guest or route identifiers."""
        with self._lock:
            previous = [d for d in self._recent_dispatches if
                        (d["destination_id"], d.get("map_id", "")) != (destination_id, map_id)]
            entry = {"destination_id": destination_id, "dispatched_at": _now_iso()}
            if map_id:
                entry["map_id"] = map_id
            self._recent_dispatches = [entry, *previous[:7]]

    def clear_recent_dispatches(self) -> None:
        with self._lock:
            self._recent_dispatches.clear()
            self._last_waypoint_arrival = None

    def record_waypoint_arrival(self, owner: str, stop: threading.Event, result: dict[str, Any]) -> None:
        """Only the current route can publish a receipt. Keep no script or device identifiers."""
        with self._lock:
            if self._active_owner_id == owner and self.active_task and not stop.is_set():
                self._last_waypoint_arrival = {**result, "observed_at": _now_iso()}

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            data = {
                "mock": self.mock,
                "started_at": self.started_at,
                "observed_at": _now_iso(),
                "recent_dispatches": deepcopy(self._recent_dispatches),
                "last_waypoint_arrival": deepcopy(self._last_waypoint_arrival),
                "motion_paused": self.motion_paused,
                "motion_pause_reason": self.motion_pause_reason,
                "privacy_session_id": self._privacy_session_id,
                "privacy_stop_unconfirmed": self._unconfirmed_privacy_session is not None,
                "motion_revision": self._motion_revision,
                "dashboard_motion_pending": self._dashboard_pending,
                "proactive_muted": self._manual_proactive_muted or self._program_proactive_muted,
                **self._task_frame_locked(),
                "robot_telemetry": deepcopy(self.robot_telemetry),
                "last_ota_event": deepcopy(self.last_ota_event) if self.last_ota_event is not None else None,
                "pois": [dict(p) for p in self.pois],
            }
        # Fetch SQLite events outside state lock so snapshot never deadlocks or stalls writers.
        data["recent_events"] = self.db.list_events(limit=25)
        return data
