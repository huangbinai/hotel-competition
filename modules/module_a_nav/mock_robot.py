"""Interactive Mock A simulator compliant with contracts/robot_ws_protocol.md."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import logging
import os
import sys
import time
from collections import OrderedDict
from contextlib import suppress
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse
from uuid import uuid4

import websockets
from websockets.exceptions import ConnectionClosed

logger = logging.getLogger(__name__)

_SHANGHAI_TZ = timezone(timedelta(hours=8))
_REPO_ROOT = Path(__file__).resolve().parents[2]
_POI_CATALOG_PATH = _REPO_ROOT / "contracts" / "poi_catalog.json"

_DEFAULT_POI_COORDS: dict[str, tuple[float, float, float]] = {
    "welcome_origin": (0.0, 0.0, 0.0),
    "front_desk": (4.5, 1.8, 0.52),
    "self_checkin": (3.2, -1.6, -0.35),
    "elevator": (9.8, 2.4, 1.57),
    "restroom": (11.5, -3.1, -1.57),
    "luggage": (4.5, 1.8, 0.52),
    "restaurant": (9.8, 2.4, 1.57),
    "ballroom": (18.0, 5.5, 0.25),
    "charging_station": (-1.5, -2.2, 3.14),
}


def _now_iso() -> str:
    return datetime.now(_SHANGHAI_TZ).isoformat(timespec="seconds")


def _load_poi_coords() -> dict[str, dict[str, Any]]:
    data = json.loads(_POI_CATALOG_PATH.read_text(encoding="utf-8"))
    coords: dict[str, dict[str, Any]] = {}
    for idx, poi in enumerate(data["pois"]):
        poi_id = poi["poi_id"]
        x, y, yaw = _DEFAULT_POI_COORDS.get(poi_id, (float(idx) * 2.0, 0.0, 0.0))
        coords[poi_id] = {
            "x": x,
            "y": y,
            "yaw": yaw,
            "floor": poi.get("floor", "1F"),
            "name_zh": poi.get("name_zh", poi_id),
        }
    return coords


def _build_ws_connect_kwargs(headers: dict[str, str] | None) -> dict[str, Any]:
    if not headers:
        return {}
    params = inspect.signature(websockets.connect).parameters
    if "additional_headers" in params:
        return {"additional_headers": headers}
    return {"extra_headers": headers}


def _build_ws_url(base_url: str, device_id: str, token: str | None = None) -> str:
    parsed = urlparse(base_url)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.setdefault("device_id", device_id)
    if token is not None:
        query["token"] = token
    return urlunparse(parsed._replace(query=urlencode(query)))


class MockRobotClient:
    """Simulated A3-Ultra outbound WebSocket client for offline testing and demos."""

    def __init__(
        self,
        ws_url: str = "ws://127.0.0.1:8080/ws/robot",
        device_id: str = "a3u-nanhu-01",
        token: str = "CHANGE_ME_ROBOT_BEARER_TOKEN",
        *,
        auth_mode: str = "header",
        heartbeat_interval_sec: float = 1.0,
        heartbeat_timeout_sec: float = 5.0,
        step_delay_sec: float = 0.05,
        reconnect_base_sec: float = 1.0,
        reconnect_max_sec: float = 10.0,
        auto_reconnect: bool = True,
    ) -> None:
        if auth_mode not in {"header", "query"}:
            raise ValueError(f"Unsupported auth_mode: {auth_mode!r}")

        self.ws_url = ws_url
        self.device_id = device_id
        self.token = token
        self.auth_mode = auth_mode
        self.heartbeat_interval_sec = max(0.02, float(heartbeat_interval_sec))
        self.heartbeat_timeout_sec = max(0.05, float(heartbeat_timeout_sec))
        self.step_delay_sec = max(0.005, float(step_delay_sec))
        self.reconnect_base_sec = max(0.05, float(reconnect_base_sec))
        self.reconnect_max_sec = max(self.reconnect_base_sec, float(reconnect_max_sec))
        self.auto_reconnect = auto_reconnect

        self.poi_coords = _load_poi_coords()
        self.pose: dict[str, Any] = dict(self.poi_coords["welcome_origin"])
        self.pose.pop("name_zh", None)

        self.battery_pct: float = 88.0
        self.charging: bool = False
        self.estop: bool = False
        self.localization_ok: bool = True
        self.active_mode: str = "IDLE"
        self.current_task_id: str | None = None
        self.alerts: list[dict[str, Any]] = []

        self.min_obstacle_m: float = 3.0
        self.simulate_obstacle_during_nav: bool = False
        self.guest_floors: list[int] = [1, 2, 12, 13]
        self.staff_floors: list[int] = [1, 2, 12, 13, 18]
        self.whitelist_updated_at: str | None = None
        self.head_screen_asset: str | None = None
        self.head_screen_history: list[dict[str, Any]] = []

        # Test instrumentation flags and counters
        self.send_heartbeats: bool = True
        self.accept_pongs: bool = True
        self.connected: bool = False
        self.connect_count: int = 0
        self.pongs_received: int = 0
        self.watchdog_aborts: int = 0
        self.last_pong_mono: float | None = None
        self.executed_commands: list[dict[str, Any]] = []
        self.sent_frames: list[dict[str, Any]] = []

        self._ws: Any = None
        self._send_lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._connected_event = asyncio.Event()
        self._runner_task: asyncio.Task[None] | None = None
        self._active_motion_task: asyncio.Task[None] | None = None
        self._action_ref: dict[str, Any] | None = None
        self._nav_ref: dict[str, Any] | None = None
        self._pending_terminal: tuple[str, dict[str, Any]] | None = None
        self._seen_cmd_ids: OrderedDict[str, dict[str, Any]] = OrderedDict()

    async def start(self) -> None:
        """Start the outbound WebSocket client loop in the background."""
        self._stop_event.clear()
        if self._runner_task is None or self._runner_task.done():
            self._runner_task = asyncio.create_task(self._run_forever(), name=f"mock-a-{self.device_id}")

    async def stop(self) -> None:
        """Stop all background tasks and close the WebSocket cleanly."""
        self._stop_event.set()
        await self._handle_disconnect_safety()
        if self._ws is not None:
            with suppress(Exception):
                await self._ws.close()
        if self._runner_task is not None:
            self._runner_task.cancel()
            with suppress(asyncio.CancelledError):
                await self._runner_task
            self._runner_task = None
        self.connected = False
        self._connected_event.clear()

    async def wait_until_connected(self, timeout: float = 5.0) -> None:
        await asyncio.wait_for(self._connected_event.wait(), timeout=timeout)

    def _cancel_active_motion(self) -> None:
        if self._active_motion_task is not None and not self._active_motion_task.done():
            self._active_motion_task.cancel()
        self._active_motion_task = None

    async def _run_forever(self) -> None:
        backoff = self.reconnect_base_sec
        while not self._stop_event.is_set():
            url = _build_ws_url(
                self.ws_url,
                self.device_id,
                self.token if self.auth_mode == "query" else None,
            )
            headers = {"Authorization": f"Bearer {self.token}"} if self.auth_mode == "header" else None
            kwargs = _build_ws_connect_kwargs(headers)

            try:
                async with websockets.connect(url, **kwargs) as ws:
                    self._ws = ws
                    self.connected = True
                    self.connect_count += 1
                    self.last_pong_mono = time.monotonic()
                    self._connected_event.set()
                    backoff = self.reconnect_base_sec

                    # Protocol requires immediate full heartbeat on connect/reconnect
                    await self.send_heartbeat()
                    if self._pending_terminal is not None:
                        await self._send_frame(*self._pending_terminal)
                        self._pending_terminal = None

                    hb_task = asyncio.create_task(self._heartbeat_loop(), name="mock-a-hb")
                    wd_task = asyncio.create_task(self._watchdog_loop(), name="mock-a-wd")
                    recv_task = asyncio.create_task(self._receive_loop(ws), name="mock-a-recv")

                    workers = (hb_task, wd_task, recv_task)
                    try:
                        done, _ = await asyncio.wait(workers, return_when=asyncio.FIRST_COMPLETED)
                        for task in done:
                            task.result()
                    finally:
                        for task in workers:
                            task.cancel()
                        await asyncio.gather(*workers, return_exceptions=True)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("MockRobot connection ended: %s", exc)
            finally:
                self._ws = None
                self.connected = False
                self._connected_event.clear()
                await self._handle_disconnect_safety()

            if not self.auto_reconnect or self._stop_event.is_set():
                break
            await asyncio.sleep(backoff)
            backoff = min(self.reconnect_max_sec, backoff * 2.0)

    async def _handle_disconnect_safety(self) -> None:
        """Stop the remote task locally and report its terminal on reconnect."""
        if self._action_ref or self._nav_ref:
            self.watchdog_aborts += 1
            await self._interrupt_motion("HUB_DISCONNECTED", defer=True)

    async def _interrupt_motion(
        self, reason: str, *, defer: bool = False, emit_nav_terminal: bool = True
    ) -> None:
        if self._action_ref:
            terminal = ("action.progress", {**self._action_ref, "status": "ABORTED", "error": reason})
        elif self._nav_ref:
            terminal = (
                ("nav.status", {**self._nav_ref, "elapsed_ms": 0, "reason": reason,
                                "status": "FAILED" if reason == "ESTOP" else "CANCELLED"})
                if emit_nav_terminal
                else None
            )
        else:
            return
        self._action_ref = self._nav_ref = None
        self._cancel_active_motion()
        self.active_mode = "ESTOP" if self.estop else "IDLE"
        self.current_task_id = None
        if terminal is not None:
            self._pending_terminal = terminal
            if not defer:
                await self._send_frame(*terminal)
                self._pending_terminal = None

    async def _heartbeat_loop(self) -> None:
        while not self._stop_event.is_set() and self.connected:
            await asyncio.sleep(self.heartbeat_interval_sec)
            if self.send_heartbeats and self.connected:
                await self.send_heartbeat()

    async def _watchdog_loop(self) -> None:
        interval = min(0.2, max(0.02, self.heartbeat_timeout_sec / 4.0))
        while not self._stop_event.is_set() and self.connected:
            await asyncio.sleep(interval)
            if self.last_pong_mono is None:
                continue
            if time.monotonic() - self.last_pong_mono > self.heartbeat_timeout_sec:
                if self._action_ref or self._nav_ref:
                    self.watchdog_aborts += 1
                    await self._interrupt_motion("HUB_DISCONNECTED")

    async def _receive_loop(self, ws: Any) -> None:
        try:
            async for raw in ws:
                if isinstance(raw, bytes):
                    raw = raw.decode("utf-8")
                frame = json.loads(raw)
                if isinstance(frame, dict):
                    await self._handle_hub_frame(frame)
        except ConnectionClosed:
            return

    async def _send_frame(self, msg_type: str, payload: dict[str, Any]) -> None:
        ws = self._ws
        if ws is None:
            return
        frame = {
            "msg_id": f"a_{uuid4().hex[:12]}",
            "type": msg_type,
            "device_id": self.device_id,
            "timestamp": _now_iso(),
            "payload": payload,
        }
        self.sent_frames.append(frame)
        encoded = json.dumps(frame, ensure_ascii=False)
        async with self._send_lock:
            current = self._ws
            if current is not None:
                await current.send(encoded)

    async def send_heartbeat(self) -> None:
        """Send one full robot.heartbeat frame to Hub."""
        await self._send_frame(
            "robot.heartbeat",
            {
                "battery_pct": self.battery_pct,
                "charging": self.charging,
                "estop": self.estop,
                "localization_ok": self.localization_ok,
                "pose": dict(self.pose),
                "active_mode": self.active_mode,
                "current_task_id": self.current_task_id,
                "alerts": list(self.alerts),
            },
        )

    async def set_battery(self, battery_pct: float, *, charging: bool | None = None) -> None:
        """Update simulated BMS battery level and auto-trigger low-battery alert < 20%."""
        self.battery_pct = max(0.0, min(100.0, float(battery_pct)))
        if charging is not None:
            self.charging = bool(charging)
        if self.battery_pct < 20.0:
            self.alerts = [
                {
                    "code": "LOW_BATTERY",
                    "severity": "warn",
                    "message": "电量低于20%，准备自主回充",
                }
            ]
            if not self.estop and self.active_mode == "IDLE":
                self.active_mode = "RECHARGING"
        else:
            self.alerts = [a for a in self.alerts if a.get("code") != "LOW_BATTERY"]
            if self.active_mode == "RECHARGING" and not self.charging:
                self.active_mode = "IDLE"
        if self.connected:
            await self.send_heartbeat()

    async def set_estop(self, active: bool) -> None:
        """Engage or release local E-Stop and report immediately."""
        self.estop = bool(active)
        if self.estop:
            await self._interrupt_motion("ESTOP")
            self.active_mode = "ESTOP"
            self.current_task_id = None
            self.alerts = [
                {
                    "code": "ESTOP_ACTIVE",
                    "severity": "critical",
                    "message": "急停已触发",
                }
            ]
        else:
            self.alerts = [a for a in self.alerts if a.get("code") != "ESTOP_ACTIVE"]
            if self.active_mode == "ESTOP":
                self.active_mode = "IDLE"
        if self.connected:
            await self.send_heartbeat()

    def set_obstacle_distance(self, min_obstacle_m: float) -> None:
        """Set simulated lidar minimum obstacle distance in meters."""
        self.min_obstacle_m = max(0.0, float(min_obstacle_m))

    async def _send_ack(self, cmd_id: str, accepted: bool, reject_reason: str | None = None) -> None:
        ack_payload = {
            "cmd_id": cmd_id,
            "accepted": accepted,
            "reject_reason": reject_reason,
        }
        if cmd_id:
            self._seen_cmd_ids[cmd_id] = ack_payload
            while len(self._seen_cmd_ids) > 512:
                self._seen_cmd_ids.popitem(last=False)
        await self._send_frame("cmd.ack", ack_payload)

    async def _handle_hub_frame(self, frame: dict[str, Any]) -> None:
        msg_type = frame.get("type")
        payload = frame.get("payload")
        if not isinstance(payload, dict):
            payload = {}

        if msg_type == "hub.pong":
            if self.accept_pongs:
                self.last_pong_mono = time.monotonic()
                self.pongs_received += 1
            return

        if not str(msg_type).startswith("cmd."):
            return

        cmd_id = str(payload.get("cmd_id") or "")
        if cmd_id and cmd_id in self._seen_cmd_ids:
            cached = self._seen_cmd_ids[cmd_id]
            await self._send_frame("cmd.ack", cached)
            return

        self.executed_commands.append({"type": msg_type, "payload": dict(payload)})

        if msg_type == "cmd.estop":
            await self._send_ack(cmd_id, True, None)
            await self.set_estop(True)
            return

        if msg_type == "cmd.cancel_task":
            return_origin = payload.get("return_origin") is True
            nav_ref = dict(self._nav_ref) if self._nav_ref else None
            if return_origin and nav_ref and nav_ref.get("poi_id") != "welcome_origin":
                await self._interrupt_motion(payload.get("reason") or "HUB_CANCELLED", emit_nav_terminal=False)
                await self._send_ack(cmd_id, True, None)
                self._nav_ref = {"task_id": nav_ref["task_id"], "poi_id": "welcome_origin"}
                self._active_motion_task = asyncio.create_task(
                    self._run_goto_poi(nav_ref["task_id"], "welcome_origin", False),
                    name=f"mock-return-{nav_ref['task_id']}",
                )
            else:
                await self._interrupt_motion(payload.get("reason") or "HUB_CANCELLED")
                await self._send_ack(cmd_id, True, None)
            return

        if msg_type == "cmd.sync_floor_whitelist":
            self.guest_floors = [int(f) for f in payload.get("guest_floors", [])]
            self.staff_floors = [int(f) for f in payload.get("staff_floors", [])]
            self.whitelist_updated_at = payload.get("updated_at")
            await self._send_ack(cmd_id, True, None)
            return

        if msg_type == "cmd.display_head_screen":
            asset_id = str(payload.get("asset_id") or "")
            repeat = payload.get("repeat", -1)
            priority = payload.get("priority", 100)
            if not asset_id or repeat not in (-1, 1) or type(priority) is not int or not (1 <= priority <= 1000):
                await self._send_ack(cmd_id, False, "INVALID_PAYLOAD")
                return
            self.head_screen_asset = asset_id
            self.head_screen_history.append(dict(payload))
            await self._send_ack(cmd_id, True, None)
            return

        if msg_type == "cmd.check_floor_access":
            role = str(payload.get("role") or "")
            raw_floor = payload.get("target_floor")
            task_id = str(payload.get("task_id") or "")
            if role not in {"guest", "staff"} or type(raw_floor) is not int or not task_id:
                await self._send_ack(cmd_id, False, "INVALID_PAYLOAD")
                return
            allowed_list = self.staff_floors if role == "staff" else self.guest_floors
            allowed = raw_floor in allowed_list
            role_label = "员工" if role == "staff" else "宾客"
            await self._send_ack(cmd_id, True, None)
            await self._send_frame(
                "elevator.status",
                {
                    "task_id": task_id,
                    "target_floor": raw_floor,
                    "role": role,
                    "phase": "ARRIVED_FLOOR" if allowed else "WHITELIST_BLOCKED",
                    "detail": (
                        f"{raw_floor}F 在{role_label}白名单内，本机权限核验放行（未启用物理梯控）"
                        if allowed
                        else "该楼层未授权，请联系前台。"
                    ),
                },
            )
            return

        if msg_type == "cmd.check_clearance_2m":
            radius_m = float(payload.get("radius_m", 2.0))
            program_id = payload.get("program_id")
            clearance_ok = self.min_obstacle_m >= radius_m
            await self._send_ack(cmd_id, True, None)
            await self._send_frame(
                "safety.clearance_2m_result",
                {
                    "cmd_id": cmd_id,
                    "program_id": program_id,
                    "clearance_ok": clearance_ok,
                    "min_obstacle_m": self.min_obstacle_m,
                    "reason": None if clearance_ok else "CLEARANCE_BLOCKED",
                },
            )
            return

        if msg_type in {"cmd.goto_poi", "cmd.play_dance", "cmd.play_tts", "cmd.set_expression",
                        "cmd.play_action", "cmd.checkin_gesture"}:
            if self.estop or self._action_ref or self._nav_ref:
                await self._send_ack(cmd_id, False, "estop_active" if self.estop else "BUSY")
                return

        if msg_type == "cmd.goto_poi":
            poi_id = str(payload.get("poi_id") or "")
            if poi_id not in self.poi_coords:
                await self._send_ack(cmd_id, False, f"unknown_poi:{poi_id}")
                return
            if self.battery_pct < 20.0 and poi_id != "charging_station":
                await self._send_ack(cmd_id, False, "low_battery")
                return
            task_id = str(payload.get("task_id") or f"nav_{uuid4().hex[:8]}")
            auto_return = bool(payload.get("auto_return_origin", True))
            await self._send_ack(cmd_id, True, None)
            self._nav_ref = {"task_id": task_id, "poi_id": poi_id}
            self._active_motion_task = asyncio.create_task(
                self._run_goto_poi(task_id, poi_id, auto_return),
                name=f"mock-a-goto-{poi_id}",
            )
            return

        if msg_type == "cmd.play_dance":
            if self.battery_pct < 20.0:
                await self._send_ack(cmd_id, False, "low_battery")
                return
            program_id = payload.get("program_id")
            item_index = int(payload.get("item_index", 0))
            if payload.get("require_clearance_2m") is not True or not 2.0 <= self.min_obstacle_m < float("inf"):
                await self._send_ack(cmd_id, False, "CLEARANCE_BLOCKED")
                await self._send_frame(
                    "safety.clearance_2m_result",
                    {
                        "cmd_id": cmd_id,
                        "program_id": program_id,
                        "clearance_ok": False,
                        "min_obstacle_m": self.min_obstacle_m,
                        "reason": "CLEARANCE_BLOCKED",
                    },
                )
                await self._send_frame(
                    "action.progress",
                    {
                        "cmd_id": cmd_id,
                        "program_id": program_id,
                        "item_index": item_index,
                        "status": "FAILED",
                        "error": "CLEARANCE_BLOCKED",
                    },
                )
                return

        if msg_type in {"cmd.play_dance", "cmd.play_tts", "cmd.set_expression", "cmd.play_action", "cmd.checkin_gesture"}:
            await self._send_ack(cmd_id, True, None)
            program_id = payload.get("program_id") or payload.get("session_id")
            item_index = int(payload.get("item_index", 0))
            delay = self.step_delay_sec
            if msg_type == "cmd.play_dance":
                delay = float(payload.get("duration_sec", delay * 4))
            self._action_ref = {"cmd_id": cmd_id, "program_id": program_id, "item_index": item_index}
            self._active_motion_task = asyncio.create_task(
                self._run_action(cmd_id, program_id, item_index, delay), name=f"mock-a-{msg_type}",
            )
            return

        await self._send_ack(cmd_id, False, f"unsupported_cmd:{msg_type}")

    async def _run_goto_poi(self, task_id: str, poi_id: str, auto_return_origin: bool) -> None:
        started = time.monotonic()
        self.active_mode = "NAVIGATING"
        self.current_task_id = task_id
        try:
            await self._send_frame(
                "nav.status",
                {
                    "task_id": task_id,
                    "poi_id": poi_id,
                    "status": "STARTED",
                    "elapsed_ms": 0,
                    "reason": None,
                },
            )
            await asyncio.sleep(self.step_delay_sec)

            if self.simulate_obstacle_during_nav:
                await self._send_frame(
                    "nav.status",
                    {
                        "task_id": task_id,
                        "poi_id": poi_id,
                        "status": "AVOIDING_OBSTACLE",
                        "elapsed_ms": int((time.monotonic() - started) * 1000),
                        "reason": "dynamic_pedestrian",
                    },
                )
                await asyncio.sleep(self.step_delay_sec)

            target = self.poi_coords[poi_id]
            self.pose = {
                "x": target["x"],
                "y": target["y"],
                "yaw": target["yaw"],
                "floor": target["floor"],
            }
            await self._send_frame(
                "nav.status",
                {
                    "task_id": task_id,
                    "poi_id": poi_id,
                    "status": "ARRIVED",
                    "elapsed_ms": int((time.monotonic() - started) * 1000),
                    "reason": None,
                },
            )

            if auto_return_origin and poi_id != "welcome_origin":
                await asyncio.sleep(self.step_delay_sec)
                self._nav_ref = {"task_id": task_id, "poi_id": "welcome_origin"}
                await self._send_frame(
                    "nav.status",
                    {
                        "task_id": task_id,
                        "poi_id": "welcome_origin",
                        "status": "RETURNING_ORIGIN",
                        "elapsed_ms": int((time.monotonic() - started) * 1000),
                        "reason": None,
                    },
                )
                origin = self.poi_coords["welcome_origin"]
                self.pose = {
                    "x": origin["x"],
                    "y": origin["y"],
                    "yaw": origin["yaw"],
                    "floor": origin["floor"],
                }
                await self._send_frame("nav.status", {
                    "task_id": task_id, "poi_id": "welcome_origin", "status": "ARRIVED",
                    "elapsed_ms": int((time.monotonic() - started) * 1000), "reason": None,
                })
        except asyncio.CancelledError:
            raise
        finally:
            if self._nav_ref and self._nav_ref["task_id"] == task_id:
                self._nav_ref = None
            if self.current_task_id == task_id:
                self.current_task_id = None
            if self.active_mode == "NAVIGATING":
                self.active_mode = "IDLE"

    async def _run_action(
        self,
        cmd_id: str,
        program_id: str | None,
        item_index: int,
        duration_sec: float,
    ) -> None:
        task_ref = str(program_id or cmd_id)
        self.active_mode = "PROGRAM_PERFORMING"
        self.current_task_id = task_ref
        try:
            await self._send_frame(
                "action.progress",
                {
                    "cmd_id": cmd_id,
                    "program_id": program_id,
                    "item_index": item_index,
                    "status": "STARTED",
                    "error": None,
                },
            )
            await asyncio.sleep(max(self.step_delay_sec, duration_sec))
            await self._send_frame(
                "action.progress",
                {
                    "cmd_id": cmd_id,
                    "program_id": program_id,
                    "item_index": item_index,
                    "status": "COMPLETED",
                    "error": None,
                },
            )
        except asyncio.CancelledError:
            raise
        finally:
            if self._action_ref and self._action_ref["cmd_id"] == cmd_id:
                self._action_ref = None
            if self.current_task_id == task_ref:
                self.current_task_id = None
            if self.active_mode == "PROGRAM_PERFORMING":
                self.active_mode = "IDLE"

    async def simulate_elevator_escort(
        self,
        target_floor: int,
        *,
        role: str = "guest",
        task_id: str | None = None,
    ) -> list[str]:
        """Simulate Challenge 3 elevator escort with strict local floor whitelist enforcement."""
        tid = task_id or f"elv_{uuid4().hex[:8]}"
        allowed = self.staff_floors if role == "staff" else self.guest_floors
        if target_floor not in allowed:
            await self._send_frame(
                "elevator.status",
                {
                    "task_id": tid,
                    "target_floor": target_floor,
                    "role": role,
                    "phase": "WHITELIST_BLOCKED",
                    "detail": f"{target_floor}F 不在 {role} 白名单内，已在本机拦截",
                },
            )
            return ["WHITELIST_BLOCKED"]

        phases = [
            ("CALLING_ELEVATOR", f"正在呼叫电梯前往 {target_floor}F"),
            ("ENTERING_CAR", "已安全进入轿厢"),
            ("PRESSING_FLOOR", f"{target_floor}F 在白名单内，执行按梯"),
            ("ARRIVED_FLOOR", f"已抵达 {target_floor}F"),
            ("EXITING_RETURNING", "引导客人出梯并返回 1F 迎宾原点"),
        ]
        prev_mode = self.active_mode
        self.active_mode = "ELEVATOR_ESCORT"
        self.current_task_id = tid
        emitted: list[str] = []
        try:
            for phase, detail in phases:
                await self._send_frame(
                    "elevator.status",
                    {
                        "task_id": tid,
                        "target_floor": target_floor,
                        "role": role,
                        "phase": phase,
                        "detail": detail,
                    },
                )
                emitted.append(phase)
                await asyncio.sleep(self.step_delay_sec)
        finally:
            self.current_task_id = None
            if self.active_mode == "ELEVATOR_ESCORT":
                self.active_mode = prev_mode if prev_mode != "ELEVATOR_ESCORT" else "IDLE"
        return emitted


async def _interactive_cli(client: MockRobotClient) -> None:
    await client.start()
    print(f"[MockA] Connecting to {client.ws_url} as {client.device_id}...", flush=True)
    print(
        "Commands: status | battery <pct> | estop <on|off> | obstacle <meters> | "
        "elevator <floor> <guest|staff> | quit",
        flush=True,
    )
    loop = asyncio.get_running_loop()
    try:
        while True:
            line = await loop.run_in_executor(None, sys.stdin.readline)
            if not line:
                break
            parts = line.strip().split()
            if not parts:
                continue
            cmd = parts[0].lower()
            if cmd in {"quit", "exit", "q"}:
                break
            if cmd == "status":
                print(
                    json.dumps(
                        {
                            "connected": client.connected,
                            "active_mode": client.active_mode,
                            "battery_pct": client.battery_pct,
                            "estop": client.estop,
                            "min_obstacle_m": client.min_obstacle_m,
                            "guest_floors": client.guest_floors,
                            "staff_floors": client.staff_floors,
                        },
                        ensure_ascii=False,
                    ),
                    flush=True,
                )
            elif cmd == "battery" and len(parts) >= 2:
                await client.set_battery(float(parts[1]))
            elif cmd == "estop" and len(parts) >= 2:
                await client.set_estop(parts[1].lower() in {"on", "true", "1"})
            elif cmd == "obstacle" and len(parts) >= 2:
                client.set_obstacle_distance(float(parts[1]))
            elif cmd == "elevator" and len(parts) >= 2:
                floor = int(parts[1])
                role = parts[2] if len(parts) >= 3 else "guest"
                phases = await client.simulate_elevator_escort(floor, role=role)
                print(f"Elevator phases: {phases}", flush=True)
            else:
                print(f"Unknown command: {line.strip()}", flush=True)
    finally:
        await client.stop()


def main() -> None:
    parser = argparse.ArgumentParser(description="Mock A3-Ultra outbound WebSocket simulator")
    parser.add_argument("--url", default=os.getenv("MOCK_WS_URL", "ws://127.0.0.1:8080/ws/robot"))
    parser.add_argument("--device-id", default=os.getenv("ROBOT_DEVICE_ID", "a3u-nanhu-01"))
    parser.add_argument("--token", default=os.getenv("ROBOT_DEVICE_TOKEN", "CHANGE_ME_ROBOT_BEARER_TOKEN"))
    parser.add_argument("--auth-mode", choices=["header", "query"], default="header")
    parser.add_argument("--step-delay", type=float, default=0.2)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    client = MockRobotClient(
        ws_url=args.url,
        device_id=args.device_id,
        token=args.token,
        auth_mode=args.auth_mode,
        step_delay_sec=args.step_delay,
    )
    with suppress(KeyboardInterrupt):
        asyncio.run(_interactive_cli(client))


if __name__ == "__main__":
    main()
