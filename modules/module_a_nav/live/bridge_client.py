"""HDU Bridge v1.0 over a local SSH forward. No proxy, DNS or redirects."""

from __future__ import annotations

import http.client
import json
import re
from typing import Any
from urllib.parse import urlencode

from .interfaces import ClearanceReport

DEFAULT_URL = "http://127.0.0.1:18739"
MAX_BODY = 1024 * 1024


class BridgeError(RuntimeError):
    """Expose a bounded error code, never the token, body or upstream exception."""

    def __init__(self, code: str, endpoint: str = "", status: int | None = None):
        self.code = code
        self.endpoint = endpoint
        self.status = status
        super().__init__(code)


def error_code(reply: dict, fallback: str) -> str:
    value = reply.get("error")
    return value if isinstance(value, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", value) else fallback


def finite(value: Any) -> bool:
    return type(value) in (int, float) and -1e308 <= value <= 1e308


def unavailable() -> ClearanceReport:
    return ClearanceReport(False, None, None, None, "CLEARANCE_UNAVAILABLE")


def checked_clearance(report: ClearanceReport, radius_m: float) -> ClearanceReport:
    distance = report.min_obstacle_m
    reason = report.reason
    if reason is not None and (not isinstance(reason, str) or not reason.strip()
                               or reason == "CLEARANCE_UNAVAILABLE"):
        return unavailable()
    if (type(report.clearance_ok) is not bool or not finite(distance) or distance < 0
            or type(report.age_ms) is not int or not 0 <= report.age_ms <= 500
            or type(report.sample_count) is not int or report.sample_count <= 0
            or not isinstance(report.source, str) or not report.source.strip()):
        return unavailable()
    clear = report.clearance_ok and distance >= max(2.0, radius_m) and reason is None
    return ClearanceReport(clear, distance, report.age_ms, report.source,
                           None if clear else "CLEARANCE_BLOCKED", report.sample_count)


class BridgeClient:
    def __init__(self, base_url: str = DEFAULT_URL, token: str | None = None, *, timeout: float = 2.0):
        match = re.fullmatch(r"http://(?:127\.0\.0\.1|localhost):([0-9]{1,5})/?", base_url)
        if not match or not 1 <= int(match[1]) <= 65535:
            raise ValueError("Bridge 仅允许 http://127.0.0.1:端口 或 http://localhost:端口")
        if not finite(timeout) or timeout <= 0:
            raise ValueError("Bridge 超时必须为正数")
        self.port = int(match[1])
        self.timeout = timeout
        self._headers = {"Accept": "application/json", "Content-Type": "application/json"}
        if token:
            if not re.fullmatch(r"[!-~]{1,2048}", token):
                raise ValueError("Bridge 令牌格式无效")
            self._headers["X-Bridge-Token"] = token

    def _request(self, endpoint: str, payload: dict | None = None, *, timeout: float | None = None, **query) -> dict[str, Any]:
        path = "/api/v1/" + endpoint
        if query:
            path += "?" + urlencode(query)
        try:
            body = None if payload is None else json.dumps(payload, allow_nan=False).encode("utf-8")
        except (ValueError, TypeError, RecursionError):
            raise BridgeError("INVALID_PAYLOAD", endpoint) from None
        effective_timeout = self.timeout if timeout is None else timeout
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=effective_timeout)
        try:
            connection.request("GET" if body is None else "POST", path, body, self._headers)
            response = connection.getresponse()
            status = response.status
            raw = response.read(MAX_BODY + 1)
        except TimeoutError:
            raise BridgeError("BRIDGE_TIMEOUT", endpoint) from None
        except (OSError, http.client.HTTPException):
            raise BridgeError("BRIDGE_UNAVAILABLE", endpoint) from None
        finally:
            connection.close()
        if len(raw) > MAX_BODY:
            raise BridgeError("BRIDGE_RESPONSE_TOO_LARGE", endpoint, status)
        try:
            reply = json.loads(raw.decode("utf-8"))
        except (ValueError, RecursionError):
            reply = None
        if not isinstance(reply, dict):
            raise BridgeError("BRIDGE_INVALID_RESPONSE", endpoint, status)
        if not 200 <= status < 300 or reply.get("ok") is not True:
            raise BridgeError(error_code(reply, "BRIDGE_REQUEST_FAILED"), endpoint, status)
        return reply

    def health(self) -> dict:
        return self._request("health")

    def renew_lease(self, session_id: str, ttl_ms: int = 5000) -> dict:
        if type(ttl_ms) is not int or not 1000 <= ttl_ms <= 5000:
            raise ValueError("Invalid lease TTL")
        return self._request("lease", {"session_id": session_id, "ttl_ms": ttl_ms})

    def telemetry(self) -> dict:
        return self._request("telemetry", timeout=min(self.timeout, 0.6))

    def clearance(self, radius_m: float = 2.0) -> ClearanceReport:
        if not finite(radius_m) or radius_m <= 0:
            raise ValueError("Invalid clearance radius")
        data = self._request("clearance", radius_m=radius_m)
        return checked_clearance(ClearanceReport(
            data.get("clearance_ok"), data.get("min_obstacle_m"), data.get("age_ms"),
            data.get("source"), data.get("reason"), data.get("sample_count"),
        ), radius_m)

    def pnc_navigate(self, payload: dict) -> dict:
        return self._request("pnc/navigate", payload)

    def pnc_state(self, task_id: int) -> dict:
        return self._request("pnc/state", {"task_id": task_id}, timeout=min(self.timeout, 1.0))

    def pnc_control(self, task_id: int, action: str) -> dict:
        return self._request("pnc/control", {"task_id": task_id, "action": action})

    def aimdk_tts(self, payload: dict) -> dict:
        return self._request("aimdk/tts", payload)

    def aimdk_tts_status(self, trace_id: str) -> dict:
        return self._request("aimdk/tts/status", trace_id=trace_id)

    def aimdk_tts_stop(self, trace_id: str) -> dict:
        return self._request("aimdk/tts/stop", {"trace_id": trace_id})

    def aimdk_expression(self, payload: dict) -> dict:
        return self._request("aimdk/expression", payload)

    def aimdk_action(self, payload: dict) -> dict:
        return self._request("aimdk/action", payload)

    def aimdk_action_status(self, cmd_id: str) -> dict:
        return self._request("aimdk/action/status", cmd_id=cmd_id)

    def aimdk_stop(self, reason: str, *, include_tts: bool = True) -> dict:
        payload: dict[str, Any] = {"reason": reason}
        if not include_tts:
            payload["include_tts"] = False
        return self._request("aimdk/stop", payload)

    def estop(self, cmd_id: str, reason: str) -> dict:
        return self._request("estop", {"cmd_id": cmd_id, "reason": reason})

    def clear_estop(self, cmd_id: str, reason: str = "operator_unlock") -> dict:
        return self._request("estop/clear", {"cmd_id": cmd_id, "reason": reason})

    def head_screen_status(self) -> dict:
        return self._request("head_screen/status")

    def head_screen_play(self, payload: dict) -> dict:
        return self._request("head_screen/play", payload)
