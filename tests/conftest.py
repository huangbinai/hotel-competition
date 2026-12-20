"""Shared pytest fixtures: Fake Module B app and live local Hub+C server."""

from __future__ import annotations

import asyncio
import socket
import sys
import time
from contextlib import suppress
from pathlib import Path
from typing import Any, AsyncIterator
from uuid import uuid4

import pytest
import pytest_asyncio
import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from hub.config import HubConfig
from modules.module_c_dashboard.backend.main import create_app


class _ClaimBody(BaseModel):
    target: str | None = None


class _AckBody(BaseModel):
    claim_token: str
    success: bool


class FakeBState:
    """In-memory state simulating Module B PMS endpoints without touching real B."""

    def __init__(self, lease_seconds: float = 15.0) -> None:
        self.lease_seconds = lease_seconds
        self.tasks: list[dict[str, Any]] = []
        self.orders: dict[str, dict[str, Any]] = {}
        self.claim_calls: int = 0
        self.ack_calls: int = 0
        self.occupancy: dict[str, Any] = {
            "date": "2026-12-16",
            "total": 20,
            "occupied": 12,
            "occupancy_rate": 60.0,
            "stayovers": 8,
            "checked_out": 2,
            "bookings": {"2026-12-17": 5, "2026-12-18": 4, "2026-12-19": 3},
        }
        self.replenishment: dict[str, Any] = {
            "date": "2026-12-16",
            "items": [
                {
                    "item": "water",
                    "item_label": "矿泉水",
                    "unit": "瓶",
                    "stock": 10,
                    "safety": 24,
                    "needed": 30,
                    "suggested": 44,
                    "level": "urgent",
                    "level_label": "紧急补货",
                    "shortage_date": "2026-12-17",
                }
            ],
        }

    def add_task(
        self,
        *,
        task_id: str | None = None,
        kind: str = "guide_check_in",
        target: str = "reception",
        order_id: str | None = None,
        guest_name: str = "张**",
        is_vip: bool = False,
    ) -> dict[str, Any]:
        tid = task_id or uuid4().hex
        if order_id:
            self.orders[order_id] = {
                "order_id": order_id,
                "guest_name": guest_name,
                "room_type": "deluxe_king",
                "status": "R",
                "is_vip": is_vip,
            }
        task = {
            "task_id": tid,
            "event_id": uuid4().hex,
            "kind": kind,
            "target": target,
            "room_no": None,
            "status": "pending",
            "created_at": "2026-12-16T12:00:00+08:00",
            "claimed_at": None,
            "expires_at": None,
            "expires_mono": None,
            "received_at": None,
            "claim_token": None,
            "order_id": order_id,
        }
        self.tasks.append(task)
        return task


def create_fake_b_app(state: FakeBState | None = None) -> tuple[FastAPI, FakeBState]:
    """Create an offline FastAPI app mimicking Module B's HTTP contract."""
    b_state = state or FakeBState()
    app = FastAPI(title="Fake Module B PMS")

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/occupancy")
    def occupancy() -> dict[str, Any]:
        return b_state.occupancy

    @app.get("/api/replenishment")
    def replenishment() -> dict[str, Any]:
        return b_state.replenishment

    @app.get("/api/orders/{order_id}")
    def order(order_id: str) -> dict[str, Any]:
        found = b_state.orders.get(order_id)
        if not found:
            raise HTTPException(404, "order_not_found")
        return found

    @app.post("/api/tasks/claim")
    def claim(body: _ClaimBody) -> dict[str, Any]:
        b_state.claim_calls += 1
        now_m = time.monotonic()
        for task in b_state.tasks:
            is_claimable = task["status"] == "pending" or (
                task["status"] == "claimed"
                and task["expires_mono"] is not None
                and task["expires_mono"] <= now_m
            )
            if not is_claimable:
                continue
            if body.target is not None and task["target"] != body.target:
                continue
            task["status"] = "claimed"
            task["claim_token"] = uuid4().hex
            task["claimed_at"] = "2026-12-16T12:00:01+08:00"
            task["expires_mono"] = now_m + b_state.lease_seconds
            public = {k: v for k, v in task.items() if k != "expires_mono"}
            return {"task": public}
        return {"task": None}

    @app.post("/api/tasks/{task_id}/ack")
    def ack(task_id: str, body: _AckBody) -> dict[str, Any]:
        b_state.ack_calls += 1
        now_m = time.monotonic()
        task = next((t for t in b_state.tasks if t["task_id"] == task_id), None)
        if task is None:
            raise HTTPException(404, "task_not_found")
        if task["claim_token"] != body.claim_token:
            raise HTTPException(409, "invalid_claim")
        result = "acknowledged" if body.success else "failed"
        if task["status"] != result:
            if task["status"] != "claimed" or (task["expires_mono"] or 0.0) <= now_m:
                raise HTTPException(409, "invalid_claim")
            task["status"] = result
            task["expires_mono"] = None
            task["received_at"] = "2026-12-16T12:00:02+08:00"
        return {"task_id": task_id, "status": result}

    return app, b_state


class FakeDState:
    """In-memory state simulating Module D's M2 HTTP control hooks."""

    def __init__(self) -> None:
        self.proactive_muted: bool = False
        self.mute_history: list[dict[str, Any]] = []
        self.checkin_calls: list[dict[str, Any]] = []
        self.service_completed_calls: list[dict[str, Any]] = []


def create_fake_d_app(state: FakeDState | None = None) -> tuple[FastAPI, FakeDState]:
    d_state = state or FakeDState()
    app = FastAPI(title="Fake Module D SDK")

    @app.post("/api/control/proactive-mute")
    def proactive_mute(body: dict[str, Any]) -> dict[str, Any]:
        d_state.proactive_muted = bool(body.get("muted", False))
        d_state.mute_history.append(dict(body))
        return {"ok": True, "proactive_muted": d_state.proactive_muted, "program_id": body["program_id"]}

    @app.post("/api/event/checkin_fsm")
    def checkin_fsm(body: dict[str, Any]) -> dict[str, Any]:
        d_state.checkin_calls.append(dict(body))
        return {"ok": True, "state": body.get("state")}

    @app.post("/api/event/service_completed")
    def service_completed(body: dict[str, Any]) -> dict[str, Any]:
        d_state.service_completed_calls.append(dict(body))
        return {"ok": True, "event": body.get("event")}

    return app, d_state


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def fake_b() -> tuple[FastAPI, FakeBState]:
    return create_fake_b_app()


@pytest.fixture
def fake_d() -> tuple[FastAPI, FakeDState]:
    return create_fake_d_app()


@pytest_asyncio.fixture
async def live_hub_factory(tmp_path: Path):
    """Factory starting a real local uvicorn Hub+C instance on an ephemeral port."""
    servers: list[tuple[uvicorn.Server, asyncio.Task[None]]] = []

    async def _start(
        *,
        heartbeat_timeout_sec: float = 5.0,
        heartbeat_interval_sec: float = 0.2,
        token: str = "test-robot-secret-token",
        device_id: str = "a3u-nanhu-01",
        pms_http_client=None,
        dialogue_http_client=None,
        scheduler_poll_sec: float = 1.0,
        extra_overrides: dict[str, Any] | None = None,
    ) -> tuple[FastAPI, str, str, HubConfig]:
        port = _get_free_port()
        overrides: dict[str, Any] = {
            "HUB_HOST": "127.0.0.1",
            "HUB_PORT": str(port),
            "HUB_DB_PATH": str(tmp_path / f"hub_{port}.sqlite3"),
            "ROBOT_DEVICE_ID": device_id,
            "ROBOT_DEVICE_TOKEN": token,
            "ROBOT_HEARTBEAT_INTERVAL_SEC": str(heartbeat_interval_sec),
            "ROBOT_HEARTBEAT_TIMEOUT_SEC": str(heartbeat_timeout_sec),
            "PMS_POLL_INTERVAL_SEC": "60.0",
            "PMS_SUMMARY_SYNC_SEC": "60.0",
            "MOCK_ROBOT_ENABLED": "false",
            "ADMIN_USERNAME": "manager",
            "ADMIN_PASSWORD": "test-manager-password",
            "JWT_SECRET": "test-jwt-secret-0123456789abcdef",
        }
        if extra_overrides:
            overrides.update(extra_overrides)
        cfg = HubConfig.from_env(
            env_file=tmp_path / "nonexistent.env",
            overrides=overrides,
        )
        app = create_app(
            cfg,
            start_background_tasks=True,
            pms_http_client=pms_http_client,
            dialogue_http_client=dialogue_http_client,
            scheduler_poll_sec=scheduler_poll_sec,
        )
        uv_cfg = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(uv_cfg)
        task = asyncio.create_task(server.serve())
        while not server.started:
            if task.done():
                exc = task.exception()
                raise RuntimeError(f"uvicorn failed to start: {exc}")
            await asyncio.sleep(0.02)
        servers.append((server, task))
        return app, f"http://127.0.0.1:{port}", f"ws://127.0.0.1:{port}/ws/robot", cfg

    yield _start

    for server, task in reversed(servers):
        server.should_exit = True
        with suppress(asyncio.CancelledError):
            await asyncio.wait_for(task, timeout=5.0)
