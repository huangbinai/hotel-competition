"""Non-invasive HTTP polling bridge for Module B (Hotel-PMS)."""

from __future__ import annotations

import asyncio
import inspect
import logging
from contextlib import suppress
from http.cookiejar import DefaultCookiePolicy
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import httpx

from .config import HubConfig, now_iso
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

        self.b_online: bool = False
        self.last_sync_at: str | None = None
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
            health_resp, occ_resp, rep_resp = await asyncio.gather(
                self._client.get("/health"),
                self._client.get("/api/occupancy"),
                self._client.get("/api/replenishment"),
            )
            health_resp.raise_for_status()
            occ_resp.raise_for_status()
            rep_resp.raise_for_status()
        except (httpx.HTTPError, ValueError) as exc:
            self.b_online = False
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
        self.occupancy_cache = occ_resp.json()
        self.replenishment_cache = rep_resp.json()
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

    async def claim_once(self) -> dict[str, Any] | None:
        """Poll POST /api/tasks/claim for reception tasks and ack within 15s lease."""
        if self._claim_lock.locked() or not self.mutex_lock.can_claim_pms_task():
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
                or not task.get("task_id") or not task.get("claim_token")):
            self.last_error = "invalid_reception_claim"
            return None
        task_id = str(task["task_id"])
        kind = task["kind"]
        lock_task_id = f"pms_{task_id}"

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
            result = await self._ack_and_execute(task, task_id, kind, lock_task_id)
            handoff = result is not None and not self.auto_release_lock
            return result
        finally:
            if not handoff and self.mutex_lock.current_lease() is acq.lease:
                await self.mutex_lock.release(lock_task_id, reason="pms_finished")

    async def _ack_and_execute(
        self, task: dict[str, Any], task_id: str, kind: str, lock_task_id: str,
    ) -> dict[str, Any] | None:
        try:
            ack_resp = await self._post_ack_with_retry(task_id, str(task["claim_token"]))
            if ack_resp.status_code in {404, 409}:
                await self.event_bus.publish(make_event(
                    "pms_task_event", "module_b",
                    {"pms_task_id": task_id, "kind": kind, "guest_salutation": None,
                     "pms_status": "cancelled"},
                    task_id=lock_task_id, status="cancelled",
                ))
                return None
            ack_resp.raise_for_status()
            ack_data = ack_resp.json()
            if (not isinstance(ack_data, dict) or ack_data.get("task_id") != task_id
                    or ack_data.get("status") != "acknowledged"):
                self.last_error = "invalid_reception_ack"
                return None
        except (httpx.HTTPError, ValueError) as exc:
            self.b_online = False
            self.last_error = type(exc).__name__
            return None

        # The token and order never cross the bridge. A repeated receipt must
        # not trigger a second physical action, even after a Hub restart.
        salutation = sanitize_guest_salutation(task.get("guest_name"), is_vip=kind == "vip_welcome")
        payload = {"pms_task_id": task_id, "kind": kind, "guest_salutation": salutation}
        outcome = None
        try:
            if task.get("order_id"):
                masked = await self.fetch_masked_order(str(task["order_id"]))
                if (masked is not None and masked["guest_salutation"]
                        and masked["is_vip"] == (kind == "vip_welcome")):
                    salutation = masked["guest_salutation"]
                    payload["guest_salutation"] = salutation
            _, is_new = await self.event_bus.publish(make_event(
                "pms_task_event", "module_b", {**payload, "pms_status": "acknowledged"},
                event_id=f"{lock_task_id}:ack", task_id=lock_task_id, status="in_progress",
            ))
            if not is_new:
                return ack_data
            self.claimed_count += 1
            if self._on_task_claimed is not None:
                res = self._on_task_claimed({"task_id": task_id, "kind": kind}, salutation)
                outcome = await res if inspect.isawaitable(res) else res
        except asyncio.CancelledError:
            outcome = "cancelled"
            raise
        except Exception as exc:
            outcome = "failed"
            logger.warning("PMS reception failed (%s)", type(exc).__name__)
        finally:
            if outcome is not None:
                if outcome not in ("completed", "cancelled"):
                    outcome = "failed"
                _, inserted = await self.event_bus.publish(make_event(
                    "pms_task_event", "hub", {**payload, "pms_status": outcome},
                    event_id=f"{lock_task_id}:terminal", task_id=lock_task_id,
                    status="succeeded" if outcome == "completed" else outcome,
                ))
                if inserted and outcome == "failed":
                    await self._request_assistance(lock_task_id)
        return ack_data

    async def _request_assistance(self, task_id: str) -> None:
        """B has acknowledged the order and will not automatically reassign it."""
        alert_id = f"{task_id}:assist"
        message = "机器人未完成接待，请前台接手并确认机器人状态。"
        if self.event_bus.db is not None:
            self.event_bus.db.insert_alert({
                "alert_id": alert_id, "source_module": "hub", "category": "front_desk_assist",
                "code": "robot_fault", "severity": "warn", "message": message,
            })
        await self.event_bus.publish(make_event(
            "front_desk_assist", "hub",
            {"alert_id": alert_id, "reason": "robot_fault", "severity": "warn",
             "message": message, "acknowledged": False},
            event_id=alert_id, task_id=task_id, status="escalated",
        ))

    def snapshot(self) -> dict[str, Any]:
        """Return PMS bridge health and cached read-only summary status."""
        return {
            "online": self.b_online,
            "base_url": self.config.pms_base_url,
            "last_sync_at": self.last_sync_at,
            "last_error": self.last_error,
            "claimed_count": self.claimed_count,
            "has_occupancy_cache": self.occupancy_cache is not None,
            "has_replenishment_cache": self.replenishment_cache is not None,
        }
