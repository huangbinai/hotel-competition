"""Frozen stdlib-only contracts shared across M10 parallel sessions (Codex-2/Codex-3)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

ACTION_STATUSES = ("STARTED", "COMPLETED", "FAILED", "ABORTED")


@dataclass(frozen=True)
class ClearanceReport:
    clearance_ok: bool
    min_obstacle_m: float | None
    age_ms: int | None
    source: str | None
    reason: str | None
    sample_count: int = 0

    def to_payload(self, cmd_id: str, program_id: str) -> dict[str, Any]:
        return {
            "cmd_id": cmd_id,
            "program_id": program_id,
            "clearance_ok": self.clearance_ok,
            "min_obstacle_m": self.min_obstacle_m,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ActionState:
    cmd_id: str
    kind: str
    program_id: str
    item_index: int
    status: str
    error: str | None = None

    def __post_init__(self) -> None:
        if self.status not in ACTION_STATUSES:
            raise ValueError(f"Unsupported action status: {self.status!r}")

    def to_payload(self) -> dict[str, Any]:
        return {
            "cmd_id": self.cmd_id,
            "program_id": self.program_id,
            "item_index": self.item_index,
            "status": self.status,
            "error": self.error,
        }


@runtime_checkable
class BridgeClientProtocol(Protocol):
    def health(self) -> dict[str, Any]: ...

    def renew_lease(self, session_id: str, ttl_ms: int = 5000) -> dict[str, Any]: ...

    def telemetry(self) -> dict[str, Any]: ...

    def clearance(self, radius_m: float = 2.0) -> ClearanceReport: ...

    def pnc_navigate(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def pnc_state(self, task_id: int) -> dict[str, Any]: ...

    def pnc_control(self, task_id: int, action: str) -> dict[str, Any]: ...

    def aimdk_tts(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def aimdk_tts_status(self, trace_id: str) -> dict[str, Any]: ...

    def aimdk_tts_stop(self, trace_id: str) -> dict[str, Any]: ...

    def aimdk_expression(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def aimdk_action(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def aimdk_action_status(self, cmd_id: str) -> dict[str, Any]: ...

    def aimdk_stop(self, reason: str) -> dict[str, Any]: ...

    def estop(self, cmd_id: str, reason: str) -> dict[str, Any]: ...


@runtime_checkable
class ActionDriverProtocol(Protocol):
    def is_busy(self) -> bool: ...

    def active_action(self) -> ActionState | None: ...

    def validate_command(self, kind: str, payload: dict[str, Any]) -> str | None: ...

    def start(self, kind: str, payload: dict[str, Any]) -> ActionState: ...

    def poll(self) -> ActionState | None: ...

    def abort(self, reason: str) -> ActionState | None: ...

    def check_clearance(self, radius_m: float = 2.0) -> ClearanceReport: ...
