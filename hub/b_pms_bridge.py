"""Non-invasive HTTP polling bridge for Module B (Hotel-PMS)."""

from __future__ import annotations

import asyncio
import inspect
import logging
from contextlib import suppress
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import httpx

from .config import HubConfig, now_iso
from .event_bus import EventBus, make_event
from .mutex_lock import RobotMutexLock, TaskPriority

logger = logging.getLogger(__name__)

TaskClaimedCallback = Callable[[dict[str, Any], str | None], Awaitable[None] | None]


def sanitize_guest_salutation(
    guest_name: str | None = None,
    *,
    is_vip: bool = False,
) -> str | None:
    """Ensure only masked surnames/titles leave Hub; never pass full guest names."""
    raw = (guest_name or "").strip()
    if not raw:
        return "贵宾" if is_vip else None
    if raw == "***":
        return "贵宾" if is_vip else "客人"
    if raw.endswith("**"):
        family = raw[:-2].strip()
        if not family:
            return "贵宾" if is_vip else "客人"
        return f"{family}贵宾" if is_vip else f"{family}**"
    # Defensive fallback if an upstream payload ever contained an unmasked name.
    first_token = raw.split()[0]
    surname = first_token[0] if ord(first_token[0]) > 127 else first_token
    return f"{surname}贵宾" if is_vip else f"{surname}**"


class BPmsBridge:
    """Zero-intrusion HTTP client polling Module B claim/ack and read-only summaries."""

    def __init__(
        self,
        config: HubConfig,
        event_bus: EventBus,
        mutex_lock: RobotMutexLock,
        *,
        http_client: httpx.AsyncClient | None = None,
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
        )
        self._on_task_claimed = on_task_claimed
        self.auto_release_lock = auto_release_lock

        self.b_online: bool = False
        self.last_sync_at: str | None = None
        self.last_error: str | None = None
        self.occupancy_cache: dict[str, Any] | None = None
        self.replenishment_cache: dict[str, Any] | None = None
        self.claimed_count: int = 0

        self._poll_task: asyncio.Task[None] | None = None
        self._summary_task: asyncio.Task[None] | None = None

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
                self.last_error = str(exc)
                logger.warning("PMS claim poll error: %s", exc)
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
                self.last_error = str(exc)
                logger.warning("PMS summary sync error: %s", exc)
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
            self.last_error = str(exc)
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
            logger.warning("Failed to fetch masked order %s: %s", order_id, exc)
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
        if not self.mutex_lock.can_claim_pms_task():
            return None

        try:
            claim_resp = await self._client.post("/api/tasks/claim", json={"target": "reception"})
            if claim_resp.status_code != 200:
                self.b_online = False
                self.last_error = f"claim_http_{claim_resp.status_code}"
                return None
            self.b_online = True
            self.last_error = None
            task = claim_resp.json().get("task")
        except (httpx.HTTPError, ValueError) as exc:
            self.b_online = False
            self.last_error = str(exc)
            return None

        if not task:
            return None

        task_id = str(task["task_id"])
        claim_token = str(task["claim_token"])
        kind = str(task.get("kind") or "guide_check_in")
        lock_task_id = f"pms_{task_id}"

        acq = await self.mutex_lock.acquire(
            lock_task_id,
            TaskPriority.PMS_RECEPTION,
            "module_b",
            kind,
            atomic=False,
            metadata={"pms_task_id": task_id},
        )
        if not acq.acquired:
            # Do not send success=False; let B's 15s claim lease expire and requeue naturally.
            logger.info("Skipping ack for PMS task %s because lock failed (%s)", task_id, acq.reason)
            return None

        try:
            ack_resp = await self._post_ack_with_retry(task_id, claim_token)
        except (httpx.HTTPError, ValueError) as exc:
            self.b_online = False
            self.last_error = str(exc)
            await self.mutex_lock.release(lock_task_id, reason="ack_transport_error")
            return None

        if ack_resp.status_code in {404, 409}:
            await self.mutex_lock.release(lock_task_id, reason="ack_rejected")
            await self.event_bus.publish(
                make_event(
                    "pms_task_event",
                    "module_b",
                    {
                        "pms_task_id": task_id,
                        "kind": kind,
                        "guest_salutation": None,
                        "pms_status": "cancelled",
                    },
                    task_id=lock_task_id,
                    status="cancelled",
                )
            )
            return None

        ack_resp.raise_for_status()
        ack_data = ack_resp.json()
        self.claimed_count += 1

        guest_salutation: str | None = None
        if task.get("order_id"):
            masked = await self.fetch_masked_order(str(task["order_id"]))
            if masked is not None:
                guest_salutation = masked["guest_salutation"]
        if guest_salutation is None:
            guest_salutation = sanitize_guest_salutation(
                task.get("guest_name"),
                is_vip=(kind == "vip_welcome"),
            )

        await self.event_bus.publish(
            make_event(
                "pms_task_event",
                "module_b",
                {
                    "pms_task_id": task_id,
                    "kind": kind,
                    "guest_salutation": guest_salutation,
                    "pms_status": "acknowledged",
                },
                task_id=lock_task_id,
                status="in_progress",
            )
        )

        if self._on_task_claimed is not None:
            try:
                res = self._on_task_claimed(task, guest_salutation)
                if inspect.isawaitable(res):
                    await res
            except Exception:
                logger.exception("on_task_claimed callback failed for PMS task %s", task_id)

        if self.auto_release_lock:
            await self.mutex_lock.release(lock_task_id, reason="acknowledged")

        return ack_data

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
