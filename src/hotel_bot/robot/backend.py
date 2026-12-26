"""Thin HTTP backend for HDU bridge v1.0 plus minimal in-memory --mock backend."""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import re
import threading
import time
from typing import Any, Protocol
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from ..config import redact_text


logger = logging.getLogger(__name__)
MAX_BODY = 1024 * 1024
LEASE_RENEW_INTERVAL_SEC = 2.5


class RobotBackendError(RuntimeError):
    """Structured backend error preserving redacted diagnostic details."""

    def __init__(self, code: str, detail: str = "", status: int | None = None) -> None:
        self.code = code
        self.detail = detail
        self.status = status
        msg = f"{code}: {detail}" if detail else code
        super().__init__(msg)


class RobotBackend(Protocol):
    """Hardware-facing contract implemented by HduHttpBackend and MockRobotBackend."""

    def health(self) -> dict[str, Any]: ...
    def telemetry(self) -> dict[str, Any]: ...
    def clearance(self, radius_m: float = 2.0) -> dict[str, Any]: ...
    def navigate(self, poi_id: str, goal: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def cancel_nav(self, task_id: Any) -> dict[str, Any]: ...
    def play_action(self, kind: str, resource_id: str, clearance_m: float = 2.0) -> dict[str, Any]: ...
    def play_mcap(self, path: str, clearance_m: float = 0.5) -> dict[str, Any]: ...
    def play_tts(self, text: str, lang: str = "zh") -> dict[str, Any]: ...
    def play_head_screen(self, asset_id: str, repeat: int = -1, priority: int = 100) -> dict[str, Any]: ...
    def trigger_estop(self, reason: str = "dashboard_estop") -> dict[str, Any]: ...
    def clear_estop(self) -> dict[str, Any]: ...


def _is_allowed_bridge_host(hostname: str) -> bool:
    if hostname in ("127.0.0.1", "localhost"):
        return True
    try:
        addr = ipaddress.ip_address(hostname)
        return addr.is_loopback or addr.is_private
    except ValueError:
        return False


class HduHttpBackend:
    """HTTP client matching hdu_bridge /api/v1/* contract (with automatic lease renewal)."""

    def __init__(
        self,
        base_url: str,
        token: str = "",
        *,
        timeout: float = 2.5,
        secrets: list[str] | tuple[str, ...] = (),
    ) -> None:
        parsed = urlsplit(base_url.strip())
        if parsed.scheme != "http" or not parsed.hostname or not _is_allowed_bridge_host(parsed.hostname):
            raise ValueError(
                f"Bridge URL must be http:// on loopback or private LAN, got: {base_url!r}"
            )
        self.host = parsed.hostname
        self.port = parsed.port or 18739
        self.timeout = float(timeout)
        self._secrets = tuple(s for s in (token, *secrets) if s)
        self._session_id = uuid4().hex[:16]
        self._last_lease_at = 0.0
        self._lease_lock = threading.Lock()
        self._headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if token:
            if not re.fullmatch(r"[!-~]{1,2048}", token):
                raise ValueError("ROBOT_BRIDGE_TOKEN contains invalid characters")
            self._headers["X-Bridge-Token"] = token

    def _request(
        self,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
        **query: Any,
    ) -> dict[str, Any]:
        path = "/api/v1/" + endpoint.lstrip("/")
        if query:
            path += "?" + urlencode(query)
        body = None if payload is None else json.dumps(payload, allow_nan=False).encode("utf-8")
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)
        try:
            conn.request("GET" if body is None else "POST", path, body, self._headers)
            resp = conn.getresponse()
            status = resp.status
            raw = resp.read(MAX_BODY + 1)
        except TimeoutError as exc:
            raise RobotBackendError("BRIDGE_TIMEOUT", f"{endpoint} timed out after {timeout or self.timeout}s") from exc
        except (OSError, http.client.HTTPException) as exc:
            detail = redact_text(f"{endpoint}: {type(exc).__name__}: {exc}", self._secrets)
            raise RobotBackendError("BRIDGE_UNAVAILABLE", detail) from exc
        finally:
            conn.close()

        if len(raw) > MAX_BODY:
            raise RobotBackendError("BRIDGE_RESPONSE_TOO_LARGE", f"{endpoint} exceeded {MAX_BODY} bytes", status)
        text = raw.decode("utf-8", errors="replace")
        try:
            data = json.loads(text)
        except ValueError as exc:
            snippet = redact_text(text[:240], self._secrets)
            raise RobotBackendError("BRIDGE_INVALID_JSON", f"{endpoint} status={status} body={snippet}", status) from exc
        if not isinstance(data, dict):
            raise RobotBackendError("BRIDGE_INVALID_BODY", f"{endpoint} returned non-object JSON", status)
        if not (200 <= status < 300) or data.get("ok") is False:
            code = str(data.get("error") or f"HTTP_{status}")
            detail = redact_text(str(data.get("detail") or data.get("message") or f"{endpoint} status={status}"), self._secrets)
            raise RobotBackendError(code, detail, status)
        return data

    def ensure_lease(self, *, ttl_ms: int = 5000) -> None:
        with self._lease_lock:
            now = time.monotonic()
            if now - self._last_lease_at < LEASE_RENEW_INTERVAL_SEC:
                return
            self._request("lease", {"session_id": self._session_id, "ttl_ms": ttl_ms})
            self._last_lease_at = time.monotonic()

    def health(self) -> dict[str, Any]:
        return self._request("health")

    def telemetry(self) -> dict[str, Any]:
        return self._request("telemetry", timeout=min(self.timeout, 1.0))

    def clearance(self, radius_m: float = 2.0) -> dict[str, Any]:
        return self._request("clearance", radius_m=radius_m)

    def navigate(self, poi_id: str, goal: dict[str, Any] | None = None) -> dict[str, Any]:
        self.ensure_lease()
        payload: dict[str, Any] = {"poi_id": poi_id}
        if goal:
            payload.update(goal)
        return self._request("pnc/navigate", payload, timeout=max(self.timeout, 5.0))

    def cancel_nav(self, task_id: Any) -> dict[str, Any]:
        return self._request("pnc/control", {"task_id": task_id, "action": "cancel"})

    def play_action(self, kind: str, resource_id: str, clearance_m: float = 2.0) -> dict[str, Any]:
        self.ensure_lease()
        id_field = "dance_id" if kind == "dance" else "action_id"
        payload: dict[str, Any] = {
            "cmd_id": uuid4().hex[:16],
            "kind": kind,
            id_field: resource_id,
            "clearance_m": clearance_m,
        }
        return self._request("aimdk/action", payload, timeout=max(self.timeout, 5.0))

    def play_mcap(self, path: str, clearance_m: float = 0.5) -> dict[str, Any]:
        self.ensure_lease()
        payload = {
            "cmd_id": uuid4().hex[:16],
            "kind": "action",
            "action_id": path,
            "clearance_m": clearance_m,
            "clearance_tier": "arrival_gesture",
        }
        return self._request("aimdk/action", payload, timeout=max(self.timeout, 5.0))

    def play_tts(self, text: str, lang: str = "zh") -> dict[str, Any]:
        self.ensure_lease()
        return self._request("aimdk/tts", {"text": text, "trace_id": uuid4().hex[:16]})

    def play_head_screen(self, asset_id: str, repeat: int = -1, priority: int = 100) -> dict[str, Any]:
        return self._request(
            "head_screen/play",
            {"asset_id": asset_id, "repeat": repeat, "priority": priority},
        )

    def trigger_estop(self, reason: str = "dashboard_estop") -> dict[str, Any]:
        return self._request("estop", {"cmd_id": uuid4().hex[:16], "reason": reason})

    def clear_estop(self) -> dict[str, Any]:
        return self._request("estop/clear", {"cmd_id": uuid4().hex[:16]})


class MockRobotBackend:
    """Minimal deterministic in-memory robot backend enabled via --mock."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.commands: list[dict[str, Any]] = []
        self._task_seq = 100
        self.mock_telemetry: dict[str, Any] = {
            "ok": True,
            "timestamp_ms": int(time.time() * 1000),
            "map_id": "mock-hotel-1f",
            "localization_ok": True,
            "stationary": True,
            "motion_free": True,
            "battery_pct": 92,
            "charging": False,
            "estop": False,
            "pose": {"x": 0.0, "y": 0.0, "yaw": 0.0, "floor": "1F"},
        }
        self.mock_min_obstacle_m: float = 3.2
        self.last_head_screen: str = "hotel_expr_neutral"

    def _record(self, cmd: str, **payload: Any) -> dict[str, Any]:
        entry = {"cmd": cmd, "ts": time.time(), **payload}
        with self._lock:
            self.commands.append(entry)
        logger.debug("mock_robot_command %s", entry)
        return entry

    def health(self) -> dict[str, Any]:
        return {
            "ok": True,
            "version": "mock-2.0",
            "allow_motion": True,
            "estop_latched": bool(self.mock_telemetry.get("estop")),
            "ros_available": False,
            "sensor_source": "mock",
        }

    def telemetry(self) -> dict[str, Any]:
        with self._lock:
            return {
                **self.mock_telemetry,
                "timestamp_ms": int(time.time() * 1000),
                "pose": dict(self.mock_telemetry.get("pose") or {}),
            }

    def clearance(self, radius_m: float = 2.0) -> dict[str, Any]:
        with self._lock:
            dist = self.mock_min_obstacle_m
        ok = dist >= radius_m
        return {
            "ok": True,
            "clearance_ok": ok,
            "min_obstacle_m": dist,
            "age_ms": 20,
            "sample_count": 64,
            "source": "mock",
            "reason": None if ok else "CLEARANCE_BLOCKED",
        }

    def navigate(self, poi_id: str, goal: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            self._task_seq += 1
            task_id = self._task_seq
        self._record("navigate", task_id=task_id, poi_id=poi_id, goal=goal or {})
        return {"ok": True, "task_id": task_id, "poi_id": poi_id, "status": "STARTED"}

    def cancel_nav(self, task_id: Any) -> dict[str, Any]:
        self._record("cancel_nav", task_id=task_id)
        return {"ok": True, "task_id": task_id, "status": "CANCELLED"}

    def play_action(self, kind: str, resource_id: str, clearance_m: float = 2.0) -> dict[str, Any]:
        self._record("play_action", kind=kind, resource_id=resource_id, clearance_m=clearance_m)
        return {"ok": True, "cmd_id": uuid4().hex[:12], "kind": kind, "resource_id": resource_id}

    def play_mcap(self, path: str, clearance_m: float = 0.5) -> dict[str, Any]:
        self._record("play_mcap", path=path, clearance_m=clearance_m)
        return {"ok": True, "cmd_id": uuid4().hex[:12], "path": path}

    def play_tts(self, text: str, lang: str = "zh") -> dict[str, Any]:
        self._record("play_tts", text=text, lang=lang)
        return {"ok": True, "trace_id": uuid4().hex[:12], "status": "FINISHED"}

    def play_head_screen(self, asset_id: str, repeat: int = -1, priority: int = 100) -> dict[str, Any]:
        with self._lock:
            self.last_head_screen = asset_id
        self._record("play_head_screen", asset_id=asset_id, repeat=repeat, priority=priority)
        return {"ok": True, "asset_id": asset_id, "repeat": repeat, "priority": priority}

    def trigger_estop(self, reason: str = "dashboard_estop") -> dict[str, Any]:
        with self._lock:
            self.mock_telemetry["estop"] = True
        self._record("estop", reason=reason)
        return {"ok": True, "estop_latched": True, "reason": reason}

    def clear_estop(self) -> dict[str, Any]:
        with self._lock:
            self.mock_telemetry["estop"] = False
        self._record("clear_estop")
        return {"ok": True, "estop_latched": False}
