"""Non-invasive HTTP polling bridge for Module B (Hotel-PMS)."""

from __future__ import annotations

import asyncio
import inspect
import logging
import re
import time
from datetime import datetime
from contextlib import suppress
from http.cookiejar import DefaultCookiePolicy
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import httpx

from .config import HubConfig, now_iso, now_shanghai
from .db import RUN_TERMINALS
from .event_bus import EventBus, make_event
from .mutex_lock import RobotMutexLock, TaskPriority

logger = logging.getLogger(__name__)

TaskClaimedCallback = Callable[[dict[str, Any], str | None], Awaitable[str | None] | None]


class _StatelessPmsPolicy(DefaultCookiePolicy):
    """A pooled bridge must never store a browser's staff session, even during concurrent polls."""

    def set_ok(self, cookie, request):
        return False

    def return_ok(self, cookie, request):
        return False


def sanitize_guest_salutation(
    guest_name: str | None = None,
    *,
    is_vip: bool = False,
) -> str | None:
    """Ensure only masked surnames/titles leave Hub; never pass full guest names."""
    raw = guest_name.strip() if isinstance(guest_name, str) else ""
    if not raw:
        return "贵宾" if is_vip else None
    # Even a supposedly masked upstream field may contain a full name or phone.
    if not "\u4e00" <= raw[0] <= "\u9fff" or len(raw) == 1:
        return "贵宾" if is_vip else "客人"
    return f"{raw[0]}贵宾" if is_vip else f"{raw[0]}**"


class BPmsBridge:
    """Zero-intrusion HTTP client polling Module B claim/ack and read-only summaries."""

    def __init__(
        self,
        config: HubConfig,
        event_bus: EventBus,
        mutex_lock: RobotMutexLock,
        *,
        http_client: httpx.AsyncClient | None = None,
        can_receive: Callable[[], bool] | None = None,
        on_task_claimed: TaskClaimedCallback | None = None,
        auto_release_lock: bool = True,
    ) -> None:
        self.config = config
        self.event_bus = event_bus
        self.mutex_lock = mutex_lock
        self._external_client = http_client is not None
        self._client = http_client or httpx.AsyncClient(
            base_url=config.pms_base_url,
            timeout=httpx.Timeout(3.0),
            trust_env=False,
        )
        # Injected clients are dedicated to the bridge too. Clearing a shared jar
        # after a response would leave a window for another request to inherit it.
        self._client.cookies.jar.set_policy(_StatelessPmsPolicy())
        self._can_receive = can_receive
        self._on_task_claimed = on_task_claimed
        self.auto_release_lock = auto_release_lock
        self._claim_lock = asyncio.Lock()
        self.db = event_bus.db
        self._task_cache: dict[str, dict] = {}
        self._inspected_at = float("-inf")
        self._legacy_terminal: set[str] = set()
        self._restore_pending = False
        self._next_restore = 0.0
        self.occupancy_consistent: bool | None = None

        self.b_online: bool = False
        self.last_sync_at: str | None = None
        self.summary_sync_ok = False
        self.last_error: str | None = None
        self.occupancy_cache: dict[str, Any] | None = None
        self.replenishment_cache: dict[str, Any] | None = None
        self.claimed_count: int = 0

        self._poll_task: asyncio.Task[None] | None = None
        self._summary_task: asyncio.Task[None] | None = None

    async def request_frontdesk(
        self, method: str, subpath: str, query: bytes, *, body: bytes,
        content_type: str | None, accept: str | None, staff_session: str | None,
    ) -> httpx.Response:
        """Relay only this browser's session, keeping the destination fixed to B."""
        base = self._client.base_url
        path = "/" + quote(subpath.lstrip("/"), safe="/")
        url = base.copy_with(raw_path=path.encode("ascii") + (b"?" + query if query else b""))
        headers = {"Origin": str(base.copy_with(path="", query=None, fragment=None)).rstrip("/")}
        if content_type:
            headers["Content-Type"] = content_type
        if accept:
            headers["Accept"] = accept
        if staff_session and path.startswith("/api/"):
            headers["Cookie"] = f"hotel_b_staff={staff_session}"
        return await self._client.request(
            method, url, content=body, headers=headers, follow_redirects=False,
        )

    async def start(self) -> None:
        """Start background claim polling and summary sync loops."""
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = asyncio.create_task(self._poll_tasks_loop(), name="hub-b-claim-poll")
        if self._summary_task is None or self._summary_task.done():
            self._summary_task = asyncio.create_task(self._sync_summary_loop(), name="hub-b-summary-sync")

    async def stop(self) -> None:
        """Cancel background loops and close managed HTTP client."""
        for task in (self._poll_task, self._summary_task):
            if task is not None:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task
        self._poll_task = None
        self._summary_task = None
        if not self._external_client:
            await self._client.aclose()

    async def _poll_tasks_loop(self) -> None:
        interval = max(0.05, float(self.config.pms_poll_interval_sec))
        while True:
            try:
                if self._restore_pending and time.monotonic() >= self._next_restore:
                    await self._recover_remote()
                if not self._restore_pending:
                    await self.claim_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.last_error = type(exc).__name__
                logger.warning("PMS claim poll error: %s", self.last_error)
            await asyncio.sleep(interval)

    async def _sync_summary_loop(self) -> None:
        interval = max(0.1, float(self.config.pms_summary_sync_sec))
        while True:
            try:
                await self.sync_summary_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.b_online = False
                self.last_error = type(exc).__name__
                logger.warning("PMS summary sync error: %s", self.last_error)
            await asyncio.sleep(interval)

    async def sync_summary_once(self) -> dict[str, Any]:
        """Read-only sync of /health, /api/occupancy, and /api/replenishment."""
        try:
            health_resp, occ_resp, rep_resp, rooms_resp = await asyncio.gather(
                self._client.get("/health"),
                self._client.get("/api/occupancy"),
                self._client.get("/api/replenishment"),
                self._client.get("/api/rooms"),
            )
            health_resp.raise_for_status()
            occ_resp.raise_for_status()
            rep_resp.raise_for_status()
            occupancy, replenishment = occ_resp.json(), rep_resp.json()
            if not isinstance(occupancy, dict) or not isinstance(replenishment, dict):
                raise ValueError("invalid PMS summary")
            rooms = rooms_resp.json() if rooms_resp.is_success else None
            self.occupancy_consistent = (isinstance(rooms, list) and len(rooms) == occupancy.get("total")
                and all(isinstance(room, dict) and room.get("state") in ("occupied", "reserved", "available") for room in rooms)
                and len({room.get("room_no") for room in rooms}) == len(rooms)
                and sum(room["state"] == "occupied" for room in rooms) == occupancy.get("occupied"))
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            self.b_online = False
            self.summary_sync_ok = False
            self.last_error = type(exc).__name__
            return {
                "online": False,
                "error": self.last_error,
                "occupancy": self.occupancy_cache,
                "replenishment": self.replenishment_cache,
            }

        self.b_online = True
        self.last_error = None
        self.last_sync_at = now_iso()
        self.summary_sync_ok = True
        self.occupancy_cache = occupancy
        self.replenishment_cache = replenishment
        return {
            "online": True,
            "last_sync_at": self.last_sync_at,
            "occupancy": self.occupancy_cache,
            "replenishment": self.replenishment_cache,
        }

    async def fetch_masked_order(self, order_id: str) -> dict[str, Any] | None:
        """Query /api/orders/{order_id} and return only masked salutation & VIP flag."""
        try:
            resp = await self._client.get(f"/api/orders/{quote(order_id, safe='')}")
            if resp.status_code == 404:
                return None
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Failed to fetch masked order (%s)", type(exc).__name__)
            return None

        if not isinstance(data, dict):
            return None
        is_vip = bool(data.get("is_vip", False))
        return {
            "order_id": data.get("order_id", order_id),
            "guest_salutation": sanitize_guest_salutation(data.get("guest_name"), is_vip=is_vip),
            "is_vip": is_vip,
            "status": data.get("status"),
        }

    async def _post_ack_with_retry(
        self,
        task_id: str,
        claim_token: str,
    ) -> httpx.Response:
        path = f"/api/tasks/{quote(task_id, safe='')}/ack"
        body = {"claim_token": claim_token, "success": True}
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                return await self._client.post(path, json=body)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt == 0:
                    await asyncio.sleep(0.05)
        assert last_exc is not None
        raise last_exc

    @staticmethod
    def _anonymous_id(value: Any) -> bool:
        return bool(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,80}", value)
                    and (re.fullmatch(r"[a-f0-9]{32}", value) or not re.search(r"[0-9]{11}", value)))

    async def _read_receptions(self, *, force: bool) -> dict[str, dict] | None:
        if not force and time.monotonic() - self._inspected_at < self.config.pms_reconcile_interval_sec:
            return self._task_cache
        try:
            response = await self._client.get("/api/tasks")
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, list):
                raise ValueError("invalid_tasks")
            projection = {}
            for item in data:
                if not isinstance(item, dict) or item.get("target") != "reception":
                    continue
                tid = item.get("task_id")
                if not self._anonymous_id(tid) or item.get("kind") not in ("vip_welcome", "guide_check_in"):
                    continue
                if tid in projection:
                    raise ValueError("duplicate_task")
                if (item.get("status") not in ("claimed", "pending", "acknowledged", "cancelled", "failed")
                        or not isinstance(item.get("created_at"), str)):
                    continue
                projection[tid] = {k: item[k] for k in ("task_id", "kind", "status", "created_at")}
            self._task_cache = projection
            self._inspected_at = time.monotonic()
            return projection
        except (httpx.HTTPError, ValueError, TypeError):
            self._task_cache.clear()
            self.last_error = "task_reconciliation_unavailable"
            return None

    async def inspect_reception_task(self, task_id: str, *, force: bool = False) -> dict | None:
        item = (await self._read_receptions(force=force) or {}).get(task_id)
        return dict(item) if item else None

    def _age(self, task: dict) -> float | None:
        try:
            now = now_shanghai()
            stamp = datetime.fromisoformat(task["created_at"])
            if stamp.tzinfo and stamp.astimezone(now.tzinfo).date() == now.date():
                return (now - stamp).total_seconds()
        except (KeyError, TypeError, ValueError, OverflowError):
            pass
        return None

    async def check_reception(self, task_id: str, kind: str, *, force: bool = True) -> str | None:
        task = await self.inspect_reception_task(task_id, force=force)
        if not task or task["kind"] != kind:
            return "pms_unavailable"
        if task["status"] == "cancelled":
            return "task_cancelled"
        age = self._age(task)
        if age is None or not -1 <= age <= self.config.pms_task_max_age_sec:
            return "task_expired"
        return None if task["status"] == "acknowledged" else "ack_unknown"

    async def record(self, tid: str, kind: str, phase: str, reason: str | None = None,
                     *, salutation: str | None = None, **fields) -> bool:
        """Persist a phase, its public event and any handoff as one unit."""
        events = []
        task_id = f"pms_{tid}"
        with self.db.transaction(write=True):
            if not self.db.write_reception_run(tid, kind, phase, reason_code=reason, **fields):
                return False
            if phase == "acknowledged" or phase in RUN_TERMINALS:
                payload = {"pms_task_id": tid, "kind": kind, "pms_status": phase, "guest_salutation": salutation}
                if reason:
                    payload["reason_code"] = reason
                status = {"completed": "succeeded", "acknowledged": "in_progress",
                          "needs_review": "escalated"}.get(phase, phase)
                suffix = "ack" if phase == "acknowledged" else "terminal"
                self.event_bus.stage(make_event("pms_task_event", "module_b" if suffix == "ack" else "hub",
                    payload, event_id=f"{task_id}:{suffix}", task_id=task_id, status=status), events)
            # A guest may already have heard the invitation when B withdraws it.
            run = self.db.get_reception_run(tid)
            interrupted_greeting = (phase == "cancelled" and reason == "task_cancelled"
                                    and run["tts_status"] in ("confirmed", "unknown") and run["nav_status"] == "pending")
            if phase in ("failed", "needs_review") or interrupted_greeting:
                self.event_bus.stage_assist(events, task_id=task_id, reason=reason or "robot_fault")
        await self.event_bus.broadcast_committed(events)
        return True

    async def recover(self, *, inspect_b: bool = True) -> None:
        # Recover local evidence even when B is unreachable. Never resume an effect.
        with self.db.transaction() as conn:
            rows = conn.execute("""SELECT * FROM reception_runs WHERE phase IN
                ('claimed','ack_pending','acknowledged','running','cancel_requested')""").fetchall()
            legacy = conn.execute("""SELECT * FROM events WHERE event_type='pms_task_event'
                AND NOT EXISTS (SELECT 1 FROM reception_runs WHERE pms_task_id=substr(events.task_id,5))
                ORDER BY rowid""").fetchall()
        for row in rows:
            fields = {k: "unknown" for k in ("tts_status", "nav_status", "cancel_status") if row[k] == "sent"}
            await self.record(row["pms_task_id"], row["kind"], "needs_review", "restart_review",
                              ack_state="confirmed" if row["ack_state"] == "confirmed" else "unknown", **fields)
        self._legacy_terminal = set()
        accepted = {}
        for row in legacy:
            try:
                event = self.db._row_to_event(row)["payload"]
            except (ValueError, TypeError, RecursionError):
                continue
            tid, kind = event.get("pms_task_id"), event.get("kind")
            if not self._anonymous_id(tid) or kind not in ("vip_welcome", "guide_check_in"):
                continue
            if not isinstance(event.get("pms_status"), str):
                continue
            if event.get("pms_status") in RUN_TERMINALS:
                self._legacy_terminal.add(tid)
            elif event.get("pms_status") == "acknowledged":
                accepted[tid] = kind
        for tid in accepted.keys() - self._legacy_terminal:
            await self.record(tid, accepted[tid], "needs_review", "restart_review", ack_state="confirmed")
        if inspect_b:
            await self._recover_remote()

    async def _recover_remote(self) -> None:
        tasks = await self._read_receptions(force=True)
        self._restore_pending = tasks is None
        self._next_restore = time.monotonic() + self.config.pms_reconcile_interval_sec
        for tid, task in (tasks or {}).items():
            if (task["status"] == "acknowledged" and self._age(task) is not None
                    and tid not in self._legacy_terminal and not self.db.get_reception_run(tid)):
                await self.record(tid, task["kind"], "needs_review", "restart_review", ack_state="confirmed")

    async def claim_once(self) -> dict[str, Any] | None:
        """Poll POST /api/tasks/claim for reception tasks and ack within 15s lease."""
        if self._restore_pending or self._claim_lock.locked() or not self.mutex_lock.can_claim_pms_task():
            return None
        if self._can_receive is not None and not self._can_receive():
            return None
        async with self._claim_lock:
            return await self._claim_reception()

    async def _claim_reception(self) -> dict[str, Any] | None:
        try:
            claim_resp = await self._client.post("/api/tasks/claim", json={"target": "reception"})
            if claim_resp.status_code != 200:
                self.b_online = False
                self.last_error = f"claim_http_{claim_resp.status_code}"
                return None
            self.b_online = True
            self.last_error = None
            body = claim_resp.json()
            if not isinstance(body, dict):
                self.last_error = "invalid_reception_claim"
                return None
            task = body.get("task")
        except (httpx.HTTPError, ValueError) as exc:
            self.b_online = False
            self.last_error = type(exc).__name__
            return None

        if not task:
            return None

        if (not isinstance(task, dict) or task.get("target") != "reception"
                or task.get("status") != "claimed"
                or task.get("kind") not in ("vip_welcome", "guide_check_in")
                or not self._anonymous_id(task.get("task_id")) or not task.get("claim_token")):
            self.last_error = "invalid_reception_claim"
            return None
        task_id = str(task["task_id"])
        kind = task["kind"]
        lock_task_id = f"pms_{task_id}"
        if not self.db:
            raise RuntimeError("reception_requires_persistence")
        previous = self.db.get_reception_run(task_id)
        if previous or task_id in self._legacy_terminal:
            return {"task_id": task_id, "status": previous["phase"] if previous else "needs_review"}

        acq = await self.mutex_lock.acquire(
            lock_task_id,
            TaskPriority.PMS_RECEPTION,
            "module_b",
            kind,
            atomic=False,
            metadata={"pms_task_id": task_id},
        )
        if not acq.acquired or acq.reason == "renewed":
            # Do not send success=False; let B's 15s claim lease expire and requeue naturally.
            logger.info("Skipping PMS ack because lock failed (%s)", acq.reason)
            return None

        handoff = False
        try:
            result = await self._ack_and_execute(task, task_id, kind)
            handoff = (not self.auto_release_lock and self.db.get_reception_run(task_id)["phase"] == "acknowledged")
            return result
        except asyncio.CancelledError:
            run = self.db.get_reception_run(task_id)
            if run and run["phase"] not in RUN_TERMINALS:
                await self.record(task_id, kind, "needs_review", "interrupted",
                                  ack_state="confirmed" if run["ack_state"] == "confirmed" else "unknown")
            raise
        finally:
            if not handoff and self.mutex_lock.current_lease() is acq.lease:
                await self.mutex_lock.release(lock_task_id, reason="pms_finished")

    async def _ack_and_execute(self, task: dict, task_id: str, kind: str) -> dict:
        destination = "front_desk" if kind == "vip_welcome" else "self_checkin"
        await self.record(task_id, kind, "ack_pending", ack_state="pending", destination=destination,
                          action_ref=f"pms_{task_id}", tts_status="pending", nav_status="pending")
        try:
            response = await self._post_ack_with_retry(task_id, str(task["claim_token"]))
            response.raise_for_status()
            data = response.json()
            if not isinstance(data, dict) or data.get("task_id") != task_id or data.get("status") != "acknowledged":
                raise ValueError("invalid_ack")
        except (httpx.HTTPError, ValueError):
            self.last_error = "ack_unconfirmed"
            remote = await self.inspect_reception_task(task_id, force=True)
            status = remote.get("status") if remote else None
            phase = "cancelled" if status == "cancelled" else "needs_review"
            await self.record(task_id, kind, phase, "task_cancelled" if phase == "cancelled" else "ack_unknown",
                              ack_state={"acknowledged": "confirmed", "cancelled": "rejected"}.get(status, "unknown"))
            return {"task_id": task_id, "status": phase}

        salutation = sanitize_guest_salutation(task.get("guest_name"), is_vip=kind == "vip_welcome")
        if task.get("order_id"):
            masked = await self.fetch_masked_order(str(task["order_id"]))
            if masked and masked["guest_salutation"] and masked["is_vip"] == (kind == "vip_welcome"):
                salutation = masked["guest_salutation"]
        receipt = {"task_id": task_id, "status": "acknowledged"}
        if not await self.record(task_id, kind, "acknowledged", ack_state="confirmed", salutation=salutation):
            return receipt
        self.claimed_count += 1
        try:
            reason = await self.check_reception(task_id, kind)
            if reason:
                await self.record(task_id, kind, "cancelled" if reason == "task_cancelled" else "needs_review", reason)
            elif self._on_task_claimed is not None:
                res = self._on_task_claimed({"task_id": task_id, "kind": kind}, salutation)
                outcome = await res if inspect.isawaitable(res) else res
                if outcome:
                    await self.record(task_id, kind, outcome, "robot_fault" if outcome == "failed" else None)
        except (OSError, RuntimeError, ValueError):
            await self.record(task_id, kind, "needs_review", "action_unconfirmed")
        return receipt

    def snapshot(self) -> dict[str, Any]:
        """Return PMS bridge health and cached read-only summary status."""
        return {
            "online": self.b_online,
            "base_url": self.config.pms_base_url,
            "last_sync_at": self.last_sync_at,
            "last_error": self.last_error,
            "claimed_count": self.claimed_count,
            "summary_sync_ok": self.summary_sync_ok,
            "occupancy_consistent": self.occupancy_consistent,
            "has_occupancy_cache": self.occupancy_cache is not None,
            "has_replenishment_cache": self.replenishment_cache is not None,
        }
