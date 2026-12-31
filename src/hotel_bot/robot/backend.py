"""Thin HTTP backend for HDU bridge v1.0 plus deterministic in-memory --mock backend."""

from __future__ import annotations

import http.client
import ipaddress
import json
import logging
import re
import secrets as _secrets
import threading
import time
from typing import Any, Callable, Protocol
from urllib.parse import urlencode, urlsplit
from uuid import uuid4

from ..config import redact_text


logger = logging.getLogger(__name__)
MAX_BODY = 1024 * 1024
MAX_RESOURCE_RESPONSE = 4 * 1024 * 1024
MAX_MAP_RESPONSE = 16 * 1024 * 1024
LEASE_RENEW_INTERVAL_SEC = 2.5

# Verified A3-Ultra arrival pointing .mcap metadata matching hdu_bridge DEFAULT_HOTEL_RESOURCES.
# Note: durations remain bound to their physical .mcap files after the global L/R gesture swap.
MCAP_ACTION_META: dict[str, tuple[str, int]] = {
    "/agibot/data/resources/default/motion/guide_towards/wbc.mcap": ("point_front", 7480),
    "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap": ("point_left", 6770),
    "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap": ("point_right", 7090),
}


class RobotBackendError(RuntimeError):
    """Structured backend error preserving redacted diagnostic details."""

    def __init__(self, code: str, detail: str = "", status: int | None = None, *,
                 attempted_id: str | None = None) -> None:
        self.code = code
        self.detail = detail
        self.status = status
        # Only a locally generated wire ID can be used to cancel a lost reply.
        self.attempted_id = attempted_id
        msg = f"{code}: {detail}" if detail else code
        super().__init__(msg)


class RobotBackend(Protocol):
    """Hardware-facing contract implemented by HduHttpBackend and MockRobotBackend."""

    def health(self) -> dict[str, Any]: ...
    def resource_inventory(self) -> dict[str, Any]: ...
    def telemetry(self) -> dict[str, Any]: ...
    def fresh_telemetry(self) -> dict[str, Any]: ...
    def clearance(self, radius_m: float = 2.0) -> dict[str, Any]: ...
    def navigate(self, poi_id: str, goal: dict[str, Any] | None = None) -> dict[str, Any]: ...
    def pnc_state(self, task_id: int) -> dict[str, Any]: ...
    def pnc_control(self, task_id: int, action: str) -> dict[str, Any]: ...
    def cancel_nav(self, task_id: Any) -> dict[str, Any]: ...
    def play_action(
        self,
        kind: str,
        action_id: str,
        clearance_m: float = 2.0,
        *,
        resource_id: Any | None = None,
        clearance_tier: str | None = None,
        duration_ms: int | None = None,
    ) -> dict[str, Any]: ...
    def action_status(self, cmd_id: str) -> dict[str, Any]: ...
    def stop_action(self, cmd_id: str) -> dict[str, Any]: ...
    def play_mcap(
        self,
        path: str,
        clearance_m: float = 0.5,
        *,
        action_id: str | None = None,
        duration_ms: int | None = None,
    ) -> dict[str, Any]: ...
    def play_tts(self, text: str, lang: str = "zh", *, is_interrupted: bool = False) -> dict[str, Any]: ...
    def tts_status(self, trace_id: str) -> dict[str, Any]: ...
    def aimdk_tts_status(self, trace_id: str) -> dict[str, Any]: ...
    def stop_tts(self, trace_id: str) -> dict[str, Any]: ...
    def stop_aimdk(self, reason: str = "STOP", *, include_tts: bool = True) -> dict[str, Any]: ...
    def play_head_screen(self, asset_id: str, repeat: int = -1, priority: int = 100) -> dict[str, Any]: ...
    def head_screen_status(self) -> dict[str, Any]: ...
    def trigger_estop(self, reason: str = "dashboard_estop") -> dict[str, Any]: ...
    def clear_estop(self, reason: str = "operator_unlock") -> dict[str, Any]: ...
    def close(self) -> None: ...


def _is_allowed_bridge_host(hostname: str) -> bool:
    if hostname in ("127.0.0.1", "localhost"):
        return True
    try:
        addr = ipaddress.ip_address(hostname)
        return addr.is_loopback or addr.is_private
    except ValueError:
        return False


def _resolve_mcap_meta(path: str, action_id: str | None, duration_ms: int | None) -> tuple[str, int]:
    default_id, default_dur = MCAP_ACTION_META.get(path, ("point_front", 8000))
    resolved_id = action_id or default_id
    resolved_dur = int(duration_ms) if duration_ms is not None else default_dur
    return resolved_id, max(1000, min(30_000, resolved_dur))


def _valid_dispatch_permits(permits: Any, session: str) -> bool:
    if not isinstance(permits, dict):
        return False
    revisions = set()
    for channel in ("pnc", "action", "tts"):
        grant = permits.get(channel)
        if not isinstance(grant, list) or len(grant) != 4:
            return False
        instance, holder, stop_epoch, estop_revision = grant
        if (not isinstance(instance, str) or not instance or holder != session
                or type(stop_epoch) is not int or stop_epoch < 0
                or type(estop_revision) is not int or estop_revision < 0):
            return False
        revisions.add((instance, estop_revision))
    return len(revisions) == 1


class HduHttpBackend:
    """HTTP client matching hdu_bridge /api/v1/* wire contract verbatim."""

    def __init__(
        self,
        base_url: str,
        token: str = "",
        *,
        timeout: float = 2.5,
        secrets: list[str] | tuple[str, ...] = (),
        lease_keepalive_sec: float | None = None,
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
        # Serialize HTTP renewals separately. Emergency invalidation must never
        # wait for a network read, including the lease-expiry recovery request.
        self._renew_lock = threading.Lock()
        self._lease_generation = 0
        self._action_generation = 0
        self._speech_generation = 0
        self._stops_pending = {"aimdk/action": 0, "aimdk/tts": 0}
        self._dispatch_permits: dict[str, list[Any]] = {}
        self._permits_supported = False
        self._lease_keepalive_sec: float | None = (
            max(0.02, float(lease_keepalive_sec)) if lease_keepalive_sec is not None else None
        )
        self._lease_active: bool = False
        self._keepalive_stop = threading.Event()
        self._keepalive_thread: threading.Thread | None = None
        self._keepalive_lock = threading.Lock()
        self._task_seq_lock = threading.Lock()
        self._task_seq = _secrets.randbelow(2**30) + 1
        self._headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        if token:
            if not re.fullmatch(r"[!-~]{1,2048}", token):
                raise ValueError("ROBOT_BRIDGE_TOKEN contains invalid characters")
            self._headers["X-Bridge-Token"] = token

    def _next_task_id(self) -> int:
        with self._task_seq_lock:
            self._task_seq = (self._task_seq % (2**31 - 2)) + 1
            return self._task_seq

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
        if endpoint == "maps" and body is None and "map_id" in query:
            limit = MAX_MAP_RESPONSE
        elif endpoint == "resources" and body is None:
            limit = MAX_RESOURCE_RESPONSE
        else:
            limit = MAX_BODY
        conn = http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)
        try:
            conn.request("GET" if body is None else "POST", path, body, self._headers)
            resp = conn.getresponse()
            status = resp.status
            raw = resp.read(limit + 1)
        except TimeoutError as exc:
            raise RobotBackendError("BRIDGE_TIMEOUT", f"{endpoint} timed out after {timeout or self.timeout}s") from exc
        except (OSError, http.client.HTTPException) as exc:
            detail = redact_text(f"{endpoint}: {type(exc).__name__}: {exc}", self._secrets)
            raise RobotBackendError("BRIDGE_UNAVAILABLE", detail) from exc
        finally:
            conn.close()

        if len(raw) > limit:
            raise RobotBackendError("BRIDGE_RESPONSE_TOO_LARGE", f"{endpoint} exceeded {limit} bytes", status)
        text = raw.decode("utf-8", errors="replace")
        try:
            data = json.loads(text)
        except ValueError as exc:
            snippet = redact_text(text[:240], self._secrets)
            raise RobotBackendError("BRIDGE_INVALID_JSON", f"{endpoint} status={status} body={snippet}", status) from exc
        if not isinstance(data, dict):
            raise RobotBackendError("BRIDGE_INVALID_BODY", f"{endpoint} returned non-object JSON", status)
        if not (200 <= status < 300) or data.get("ok") is False:
            code = str(data.get("error") or data.get("code") or f"HTTP_{status}")
            raw_detail = data.get("detail") or data.get("message")
            parts = [str(raw_detail)] if raw_detail else [f"{endpoint} status={status}"]
            if not raw_detail and data.get("code") and str(data["code"]) != code:
                parts.append(f"code={data['code']}")
            if isinstance(data.get("reply"), dict) and data["reply"] and "reply=" not in parts[0]:
                parts.append(f"reply={json.dumps(data['reply'], ensure_ascii=False)}")
            detail = redact_text(" ".join(parts), self._secrets)
            raise RobotBackendError(code, detail, status)
        return data

    def _start_keepalive_if_configured(self) -> None:
        if self._lease_keepalive_sec is None or self._keepalive_stop.is_set():
            return
        with self._keepalive_lock:
            if self._keepalive_stop.is_set():
                return
            if self._keepalive_thread is not None and self._keepalive_thread.is_alive():
                return
            t = threading.Thread(
                target=self._keepalive_loop,
                name="hdu-lease-keepalive",
                daemon=True,
            )
            self._keepalive_thread = t
            t.start()

    def _keepalive_loop(self) -> None:
        interval = self._lease_keepalive_sec
        if interval is None:
            return
        stop_codes = ("ESTOP_LATCHED", "MOTION_NOT_AUTHORIZED", "BRIDGE_CLOSED", "LEASE_EXPIRED")
        while not self._keepalive_stop.wait(interval):
            with self._lease_lock:
                active = self._lease_active
                generation = self._lease_generation
            if not active:
                continue
            try:
                self._renew_lease(generation, ttl_ms=5000, force=True, allow_reset_expired=False)
            except RobotBackendError as exc:
                if exc.code in stop_codes:
                    with self._lease_lock:
                        if generation == self._lease_generation:
                            self._lease_active = False
                            self._last_lease_at = 0.0
                    logger.warning("hdu_lease_keepalive_stopped code=%s", exc.code)
                else:
                    logger.debug("hdu_lease_keepalive_transient_err code=%s detail=%s", exc.code, exc.detail)
            except Exception:
                logger.exception("hdu_lease_keepalive_unexpected_error")

    def invalidate_lease(self, *, rotate_session: bool = False) -> None:
        with self._lease_lock:
            self._lease_generation += 1
            self._lease_active = False
            self._last_lease_at = 0.0
            self._dispatch_permits = {}
            if rotate_session:
                self._session_id = uuid4().hex[:16]

    def ensure_lease(self, *, ttl_ms: int = 5000, force: bool = False) -> None:
        with self._lease_lock:
            generation = self._lease_generation
        self._renew_lease(generation, ttl_ms=ttl_ms, force=force)

    def _check_generation_locked(self, generation: int) -> None:
        if self._keepalive_stop.is_set():
            raise RobotBackendError("BRIDGE_CLOSED", "设备连接已关闭")
        if generation != self._lease_generation:
            raise RobotBackendError("INTERRUPTED", "安全状态已变化，原指令已作废")

    def _renew_lease(self, generation: int, *, ttl_ms: int, force: bool,
                     allow_reset_expired: bool = True) -> None:
        ttl = max(1000, min(5000, int(ttl_ms)))
        with self._renew_lock:
            with self._lease_lock:
                self._check_generation_locked(generation)
                if (self._lease_active and not force
                        and time.monotonic() - self._last_lease_at < LEASE_RENEW_INTERVAL_SEC):
                    return
                session = self._session_id
                action_generation = self._action_generation
                stopping = self._stops_pending["aimdk/action"]
            try:
                receipt = self._request("lease", {"session_id": session, "ttl_ms": ttl})
            except RobotBackendError as exc:
                if exc.code != "LEASE_EXPIRED" or not allow_reset_expired:
                    raise
                # Bridge latched expired session after >5s idle: rotate session_id and reset_expired once.
                with self._lease_lock:
                    self._check_generation_locked(generation)
                    session = self._session_id = uuid4().hex[:16]
                    self._lease_active = False
                    self._last_lease_at = 0.0
                receipt = self._request("lease", {"session_id": session, "ttl_ms": ttl, "reset_expired": True})
            with self._lease_lock:
                self._check_generation_locked(generation)
                permits = receipt.get("dispatch_permits")
                if "dispatch_permits" in receipt or self._permits_supported:
                    # Older bridges omit the extension. Once negotiated, a
                    # partial or stale lease reply must never disable fencing.
                    if not _valid_dispatch_permits(permits, session):
                        self._lease_active = False
                        self._last_lease_at = 0.0
                        raise RobotBackendError("BRIDGE_INVALID_BODY", "续租回执不完整或与当前会话不符")
                    self._permits_supported = True
                # A renewal that overlapped a stop may carry an obsolete grant.
                fresh = not stopping and action_generation == self._action_generation
                self._last_lease_at = time.monotonic() if fresh else 0.0
                self._dispatch_permits = permits or {}
                self._lease_active = True
        self._start_keepalive_if_configured()

    def close(self) -> None:
        self._keepalive_stop.set()
        self.invalidate_lease()
        with self._keepalive_lock:
            thread = self._keepalive_thread
            self._keepalive_thread = None
        if thread is not None and thread is not threading.current_thread() and thread.is_alive():
            thread.join(timeout=1.0)

    def _leased_request(
        self,
        endpoint: str,
        payload: dict[str, Any],
        *,
        timeout: float | None = None,
        stop: threading.Event | None = None,
        authorize: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        """Run a leased write request, transparently recovering once if bridge lease expired."""
        with self._lease_lock:
            generation = self._lease_generation
            action, speech = self._action_generation, self._speech_generation
            if self._stops_pending.get(endpoint):
                raise RobotBackendError("INTERRUPTED", "正在停止上一条指令")
        previous_permit = None
        for retry in (False, True):
            self._renew_lease(generation, ttl_ms=5000, force=retry)
            if stop is not None and stop.is_set():
                raise RobotBackendError("NAV_CHANGED", "导航已中断")
            if authorize:
                authorize()
            with self._lease_lock:
                self._check_generation_locked(generation)
                if ((endpoint == "aimdk/action" and action != self._action_generation)
                        or (endpoint == "aimdk/tts" and speech != self._speech_generation)):
                    raise RobotBackendError("INTERRUPTED", "等待续租期间已收到停止指令")
                channel = "pnc" if endpoint.startswith("pnc/") else endpoint.rsplit("/", 1)[-1]
                permit = self._dispatch_permits.get(channel)
                # An idle renewal may rotate the lease ID only. An intervening
                # stop, restart or unlock must also veto a pre-dispatch retry.
                if retry and previous_permit is not None and (
                    not permit or permit[:1] + permit[2:] != previous_permit[:1] + previous_permit[2:]
                ):
                    raise RobotBackendError("INTERRUPTED", "续租期间设备或安全状态已变化")
                previous_permit = permit
                body = {**payload, "_dispatch_permit": permit} if permit is not None else payload
            try:
                return self._request(endpoint, body, timeout=timeout)
            except RobotBackendError as exc:
                if endpoint in ("aimdk/action", "aimdk/tts"):
                    exc.attempted_id = payload.get("cmd_id") or payload.get("trace_id")
                if exc.code == "INTERRUPTED":
                    # Refresh the grant on a future explicit command only.
                    with self._lease_lock:
                        if self._dispatch_permits.get(channel) is permit:
                            self._last_lease_at = 0.0
                # Only a pre-dispatch lease refusal permits a single retry.
                if retry or exc.code not in ("LEASE_EXPIRED", "LEASE_REQUIRED"):
                    raise

    def health(self, *, timeout: float | None = None) -> dict[str, Any]:
        return self._request("health", timeout=timeout)

    def resource_inventory(self) -> dict[str, Any]:
        return self._request("resources", timeout=max(self.timeout, 12.0))

    def read_maps(self, map_id: str = "") -> dict[str, Any]:
        """Authenticated read only. Never take a motion lease for map management."""
        return self._request("maps", timeout=max(self.timeout, 7.0), **({"map_id": map_id} if map_id else {}))

    def telemetry(self) -> dict[str, Any]:
        return self._request("telemetry", timeout=min(self.timeout, 1.0))

    def fresh_telemetry(self, *, timeout: float | None = None) -> dict[str, Any]:
        return self._request("telemetry", fresh=1, timeout=timeout or max(self.timeout, 1.0))

    def clearance(self, radius_m: float = 2.0) -> dict[str, Any]:
        return self._request("clearance", radius_m=radius_m)

    def navigate(self, poi_id: str, goal: dict[str, Any] | None = None) -> dict[str, Any]:
        return self.navigate_interruptible(poi_id, goal)

    def navigate_interruptible(
        self, poi_id: str, goal: dict[str, Any] | None, *,
        stop: threading.Event | None = None, reserved: Callable[[int], None] | None = None,
        authorize: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(goal, dict):
            raise RobotBackendError("POI_UNBOUND", f"点位 {poi_id} 未绑定导航坐标，请检查 ROBOT_BINDINGS_PATH")
        path = goal.get("path")
        map_id = goal.get("map_id")
        target = goal.get("target")
        raw_payload = goal.get("payload")
        if (
            not isinstance(path, str)
            or not path.strip()
            or map_id in (None, "")
            or not isinstance(target, dict)
            or not target
            or not isinstance(raw_payload, dict)
        ):
            raise RobotBackendError("INVALID_BINDING", f"点位 {poi_id} 导航绑定缺少 path/map_id/target/payload")

        tid = self._next_task_id()
        body = dict(raw_payload)
        if "task_id" in body:
            body["task_id"] = tid
        if "map_id" in body:
            body["map_id"] = map_id
        payload: dict[str, Any] = {
            "task_id": tid,
            "path": path,
            "map_id": map_id,
            "target": target,
            "payload": body,
        }
        if reserved is not None:
            reserved(tid)
        result = self._leased_request("pnc/navigate", payload, timeout=max(self.timeout, 5.0), stop=stop,
                                      authorize=authorize)
        if result.get("task_id") != tid:
            raise RobotBackendError("NAV_UNCONFIRMED", "导航回执与本次请求不匹配")
        return result

    def pnc_state(self, task_id: int) -> dict[str, Any]:
        return self._request("pnc/state", {"task_id": int(task_id)}, timeout=min(self.timeout, 1.5))

    def pnc_control(self, task_id: int, action: str) -> dict[str, Any]:
        payload = {"task_id": int(task_id), "action": action}
        if action != "cancel":
            return self._leased_request("pnc/control", payload)
        return self._request("pnc/control", payload, timeout=max(self.timeout, 2.5))

    def cancel_nav(self, task_id: Any, *, timeout: float | None = None) -> dict[str, Any]:
        return self._request("pnc/control", {"task_id": int(task_id), "action": "cancel"},
                             timeout=timeout or max(self.timeout, 2.5))

    def play_action(
        self,
        kind: str,
        action_id: str,
        clearance_m: float = 2.0,
        *,
        resource_id: Any | None = None,
        clearance_tier: str | None = None,
        duration_ms: int | None = None,
        authorize: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        id_field = (
            "dance_id"
            if kind == "dance"
            else ("gesture_target" if kind == "checkin_gesture" else "action_id")
        )
        eff_tier = clearance_tier
        if eff_tier is None and kind == "action" and clearance_m < 2.0:
            eff_tier = "arrival_gesture"
        payload: dict[str, Any] = {
            "cmd_id": uuid4().hex[:16],
            "kind": kind,
            id_field: action_id,
            "require_clearance_2m": bool(clearance_m >= 2.0),
        }
        if resource_id is not None:
            payload["resource_id"] = resource_id
        if eff_tier is not None:
            payload["clearance_tier"] = eff_tier
        if duration_ms is not None:
            payload["duration_ms"] = max(1000, min(30_000, int(duration_ms)))
        result = self._leased_request("aimdk/action", payload, timeout=max(self.timeout, 5.0), authorize=authorize)
        if result.get("cmd_id") != payload["cmd_id"] or result.get("cached") or "ok" not in result:
            raise RobotBackendError("ACTION_UNCONFIRMED", "动作回执与本次指令不符", attempted_id=payload["cmd_id"])
        return result

    def action_status(self, cmd_id: str) -> dict[str, Any]:
        return self._request("aimdk/action/status", cmd_id=cmd_id)

    def stop_action(self, cmd_id: str) -> dict[str, Any]:
        return self._request("aimdk/action/stop", {"cmd_id": cmd_id})

    def play_mcap(
        self,
        path: str,
        clearance_m: float = 0.5,
        *,
        action_id: str | None = None,
        duration_ms: int | None = None,
        authorize: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        logical_id, dur_ms = _resolve_mcap_meta(path, action_id, duration_ms)
        return self.play_action(
            "action",
            logical_id,
            clearance_m=clearance_m,
            resource_id=path,
            clearance_tier="arrival_gesture",
            duration_ms=dur_ms,
            authorize=authorize,
        )

    def play_tts(self, text: str, lang: str = "zh", *, is_interrupted: bool = False,
                 authorize: Callable[[], None] | None = None) -> dict[str, Any]:
        payload = {
            "trace_id": uuid4().hex[:16],
            "text": text,
            "domain": "nanhu",
            "priority_level": "INTERACTION_L6",
            "is_interrupted": bool(is_interrupted),
        }
        result = self._leased_request("aimdk/tts", payload, authorize=authorize)
        if result.get("trace_id") != payload["trace_id"] or result.get("cached") or "ok" not in result:
            raise RobotBackendError("TTS_UNCONFIRMED", "语音回执与本次指令不符", attempted_id=payload["trace_id"])
        return result

    def tts_status(self, trace_id: str) -> dict[str, Any]:
        return self._request("aimdk/tts/status", trace_id=trace_id)

    def aimdk_tts_status(self, trace_id: str) -> dict[str, Any]:
        """Alias matching bridge /api/v1/aimdk/tts/status endpoint contract."""
        return self.tts_status(trace_id)

    def stop_tts(self, trace_id: str) -> dict[str, Any]:
        return self._request("aimdk/tts/stop", {"trace_id": trace_id})

    def stop_aimdk(self, reason: str = "STOP", *, include_tts: bool = True) -> dict[str, Any]:
        with self._lease_lock:
            self._action_generation += 1
            self._stops_pending["aimdk/action"] += 1
            if include_tts:
                self._speech_generation += 1
                self._stops_pending["aimdk/tts"] += 1
        try:
            return self._request("aimdk/stop", {"reason": reason, "include_tts": bool(include_tts)})
        finally:
            with self._lease_lock:
                self._last_lease_at = 0.0
                self._stops_pending["aimdk/action"] -= 1
                if include_tts:
                    self._stops_pending["aimdk/tts"] -= 1

    def play_head_screen(self, asset_id: str, repeat: int = -1, priority: int = 100) -> dict[str, Any]:
        if isinstance(repeat, bool) or int(repeat) not in (-1, 1):
            raise RobotBackendError("INVALID_REQUEST", f"head_screen repeat must be -1 or 1, got {repeat!r}")
        return self._request(
            "head_screen/play",
            {
                "cmd_id": uuid4().hex[:16],
                "asset_id": asset_id,
                "repeat": int(repeat),
                "priority": max(1, min(1000, int(priority))),
            },
        )

    def head_screen_status(self) -> dict[str, Any]:
        return self._request("head_screen/status")

    def trigger_estop(self, reason: str = "dashboard_estop") -> dict[str, Any]:
        self.invalidate_lease(rotate_session=True)
        return self._request("estop", {"cmd_id": uuid4().hex[:16], "reason": reason})

    def clear_estop(self, reason: str = "operator_unlock", *,
                    authorize: Callable[[], None] | None = None) -> dict[str, Any]:
        with self._lease_lock:
            generation = self._lease_generation
        health = self.health()
        if authorize is not None:
            authorize()
        with self._lease_lock:
            self._check_generation_locked(generation)
        body = {"cmd_id": uuid4().hex[:16], "reason": reason}
        if "estop_revision" in health:
            body["estop_revision"] = health["estop_revision"]
        res = self._request("estop/clear", body)
        self.invalidate_lease(rotate_session=True)
        return res


class MockRobotBackend:
    """Minimal deterministic in-memory robot backend enabled via --mock."""

    @staticmethod
    def _velocity_clock_ms() -> float:
        # A fresh wheel sample must be newer than the cancellation receipt.
        # On Windows monotonic_ns() can advance in 15.6 ms increments.
        return time.perf_counter_ns() / 1_000_000

    def __init__(self, *, auto_complete_nav_sec: float | None = None) -> None:
        self._lock = threading.Lock()
        self.inventory_instance = uuid4().hex[:24]
        self.commands: list[dict[str, Any]] = []
        self._task_seq = 100
        self.nav_states: dict[int, str] = {}
        self._nav_goals: dict[int, dict[str, Any]] = {}
        self._nav_started_at: dict[int, float] = {}
        self.auto_complete_nav_sec: float | None = (
            max(0.0, float(auto_complete_nav_sec)) if auto_complete_nav_sec is not None else None
        )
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

    def _apply_goal_pose_locked(self, task_id: int) -> None:
        goal = self._nav_goals.get(task_id)
        if not isinstance(goal, dict):
            return
        target = goal.get("target")
        if not isinstance(target, dict):
            return
        x, y = target.get("x"), target.get("y")
        yaw = target.get("yaw", 0.0)
        if isinstance(x, (int, float)) and isinstance(y, (int, float)):
            pose = dict(self.mock_telemetry.get("pose") or {})
            pose.update(x=round(float(x), 3), y=round(float(y), 3), yaw=round(float(yaw or 0.0), 4), floor="1F")
            self.mock_telemetry["pose"] = pose

    def complete_nav(self, task_id: int | None = None, state: str = "SUCCEEDED") -> int | None:
        """Deterministically transition an active mock nav task (for tests/demos)."""
        with self._lock:
            target = task_id if task_id is not None else self._task_seq
            if target in self.nav_states:
                self.nav_states[target] = state
                if state == "SUCCEEDED":
                    self._apply_goal_pose_locked(target)
                return target
        return None

    def resource_inventory(self) -> dict[str, Any]:
        from .service import DANCE_CATALOG, GESTURE_RESOURCES

        times = {r["id"]: r["duration_sec"] for r in DANCE_CATALOG}
        aliases: dict[tuple[str, str], list[str]] = {}
        for alias, (kind, name, _) in GESTURE_RESOURCES.items():
            if not name.startswith(("mc:", "/")):
                aliases.setdefault((kind, name), []).append(alias)
        items = [dict(key=f"sync_{kind}_{i:024x}", name=name, kind=kind, seconds=times.get(ids[0], 5),
                      source="native", aliases=ids, eligible=False)
                 for i, ((kind, name), ids) in enumerate(aliases.items())]
        items.append(dict(key="sync_dance_" + "f" * 24, name="模拟舞蹈", kind="dance", seconds=18.5,
                          source="native", aliases=[], eligible=True))
        for code, kind, name in [(1, "motion", "模拟挥手"), (2, "emoticon", "模拟微笑"), (3, "audio", "模拟音频"),
                                 (6, "skill", "模拟才艺"), (8, "offring_work", "模拟创作")]:
            items.append(dict(key=f"res_{code}_1_" + "a" * 24, kind=kind, resource_id=1, name=name, seconds=10,
                              source="linkcraft" if code == 8 else "default", aliases=[], eligible=False))
            if code == 8:
                items[-1].update(whole_body=True, interruptible=False, tracks={"motions": 1, "audios": 1},
                                 package=dict(check="verified", work_key="sync_work_" + "b" * 24, dof=29,
                                              motion_ms=10000, motion_start_ms=0, audio_ms=9000, audio_start_ms=0,
                                              feedback=False, player=False))
        return dict(ok=True, instance=self.inventory_instance, items=items, missing=[])

    def health(self) -> dict[str, Any]:
        with self._lock:
            active = next((tid for tid, status in self.nav_states.items() if status in ("RUNNING", "PAUSED")), None)
        return {
            "ok": True,
            "version": "mock-2.0",
            "inventory_instance": self.inventory_instance,
            "active_pnc_task_id": active,
            "active_action_cmd_id": None,
            "pnc_pending": False,
            "velocity_clock_ms": self._velocity_clock_ms(),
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

    def fresh_telemetry(self) -> dict[str, Any]:
        frame = self.telemetry()
        frame.setdefault("velocity_sample_ms", self._velocity_clock_ms())
        return frame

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
            self.nav_states[task_id] = "RUNNING"
            self._nav_goals[task_id] = dict(goal or {})
            self._nav_started_at[task_id] = time.monotonic()
        self._record("navigate", task_id=task_id, poi_id=poi_id, goal=goal or {})
        return {"ok": True, "accepted": True, "task_id": task_id, "poi_id": poi_id, "status": "STARTED"}

    def pnc_state(self, task_id: int) -> dict[str, Any]:
        tid = int(task_id)
        with self._lock:
            state = self.nav_states.get(tid, "IDLE")
            if state == "RUNNING" and self.auto_complete_nav_sec is not None:
                started = self._nav_started_at.get(tid)
                if started is not None and (time.monotonic() - started) >= self.auto_complete_nav_sec:
                    state = "SUCCEEDED"
                    self.nav_states[tid] = state
                    self._apply_goal_pose_locked(tid)
        return {"ok": True, "task_id": tid, "state": state, "cached": False, "error": None}

    def pnc_control(self, task_id: int, action: str) -> dict[str, Any]:
        tid = int(task_id)
        with self._lock:
            if action == "cancel":
                self.nav_states[tid] = "CANCELLED"
            elif action == "pause":
                self.nav_states[tid] = "PAUSED"
            elif action == "resume":
                self.nav_states[tid] = "RUNNING"
        cmd_name = "cancel_nav" if action == "cancel" else f"pnc_{action}"
        self._record(cmd_name, task_id=tid, action=action)
        return {"ok": True, "accepted": True, "task_id": tid, "action": action, "status": "CANCELLED" if action == "cancel" else "OK"}

    def cancel_nav(self, task_id: Any) -> dict[str, Any]:
        return {**self.pnc_control(int(task_id), "cancel"), "velocity_clock_ms": self._velocity_clock_ms(),
                "pnc_pending": False}

    def play_action(
        self,
        kind: str,
        action_id: str,
        clearance_m: float = 2.0,
        *,
        resource_id: Any | None = None,
        clearance_tier: str | None = None,
        duration_ms: int | None = None,
    ) -> dict[str, Any]:
        cmd_id = uuid4().hex[:12]
        self._record(
            "play_action",
            cmd_id=cmd_id,
            kind=kind,
            action_id=action_id,
            resource_id=resource_id if resource_id is not None else action_id,
            clearance_m=clearance_m,
            clearance_tier=clearance_tier,
            duration_ms=duration_ms,
        )
        return {
            "ok": True,
            "accepted": True,
            "cmd_id": cmd_id,
            "kind": kind,
            "action_id": action_id,
            "resource_id": resource_id if resource_id is not None else action_id,
            "status": "COMPLETED",
        }

    def action_status(self, cmd_id: str) -> dict[str, Any]:
        return {"ok": True, "cmd_id": cmd_id, "status": "COMPLETED", "error": None}

    def stop_action(self, cmd_id: str) -> dict[str, Any]:
        self._record("stop_action", cmd_id=cmd_id)
        return {"ok": True, "cmd_id": cmd_id, "stopped": True}

    def play_mcap(
        self,
        path: str,
        clearance_m: float = 0.5,
        *,
        action_id: str | None = None,
        duration_ms: int | None = None,
    ) -> dict[str, Any]:
        logical_id, dur_ms = _resolve_mcap_meta(path, action_id, duration_ms)
        cmd_id = uuid4().hex[:12]
        self._record(
            "play_mcap",
            cmd_id=cmd_id,
            action_id=logical_id,
            path=path,
            clearance_m=clearance_m,
            duration_ms=dur_ms,
        )
        return {"ok": True, "accepted": True, "cmd_id": cmd_id, "action_id": logical_id, "path": path, "status": "STARTED"}

    def play_tts(self, text: str, lang: str = "zh", *, is_interrupted: bool = False) -> dict[str, Any]:
        trace_id = uuid4().hex[:12]
        self._record("play_tts", trace_id=trace_id, text=text, lang=lang, is_interrupted=is_interrupted)
        return {"ok": True, "accepted": True, "trace_id": trace_id, "status": "FINISHED"}

    def tts_status(self, trace_id: str) -> dict[str, Any]:
        return {"ok": True, "trace_id": trace_id, "status": "FINISHED", "tts_status": "FINISHED", "error": None}

    def aimdk_tts_status(self, trace_id: str) -> dict[str, Any]:
        return {"ok": True, "trace_id": trace_id, "status": "FINISHED", "tts_status": "FINISHED", "error": None}

    def stop_tts(self, trace_id: str) -> dict[str, Any]:
        self._record("stop_tts", trace_id=trace_id)
        return {"ok": True, "trace_id": trace_id, "stopped": True}

    def stop_aimdk(self, reason: str = "STOP", *, include_tts: bool = True) -> dict[str, Any]:
        self._record("stop_aimdk", reason=reason, include_tts=include_tts)
        return {"ok": True, "stopped_tts": include_tts, "stopped_action": True, "error": None}

    def play_head_screen(self, asset_id: str, repeat: int = -1, priority: int = 100) -> dict[str, Any]:
        cmd_id = uuid4().hex[:12]
        with self._lock:
            self.last_head_screen = asset_id
        self._record("play_head_screen", cmd_id=cmd_id, asset_id=asset_id, repeat=repeat, priority=priority)
        return {"ok": True, "accepted": True, "cmd_id": cmd_id, "asset_id": asset_id, "repeat": repeat, "priority": priority}

    def head_screen_status(self) -> dict[str, Any]:
        with self._lock:
            current = self.last_head_screen
        return {"ok": True, "connected": True, "current": current}

    def trigger_estop(self, reason: str = "dashboard_estop") -> dict[str, Any]:
        with self._lock:
            self.mock_telemetry["estop"] = True
            for tid, st in list(self.nav_states.items()):
                if st in ("RUNNING", "PAUSED", "STARTED"):
                    self.nav_states[tid] = "CANCELLED"
        self._record("estop", reason=reason)
        return {"ok": True, "estop_latched": True, "reason": reason}

    def clear_estop(self, reason: str = "operator_unlock") -> dict[str, Any]:
        with self._lock:
            self.mock_telemetry["estop"] = False
        self._record("clear_estop", reason=reason)
        return {"ok": True, "estop_latched": False, "reason": reason}

    def close(self) -> None:
        return None
