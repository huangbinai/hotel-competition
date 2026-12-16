"""A3 Ultra §7.9.4 contracts for an injected synchronous simulator, without I/O."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from fractions import Fraction
from sys import float_info
from threading import Lock
from time import monotonic

from .aimdk import (
    _PNC, _Goal, _Ticket, _reply, PncError, PncState, accept_goal, plan_goal, read_state,
)


class ControlAck(Enum):
    ACCEPTED = "CommonState_SUCCESS"
    REJECTED = "CommonState_FAILURE"
    UNKNOWN = "unknown"


_ACTIONS = {"pause": "ActionPause", "resume": "ActionResume", "cancel": "ActionCancel"}


def _deadline(started: Fraction, seconds: float) -> Fraction:
    deadline = started + Fraction(str(seconds))
    if deadline > float_info.max or float(deadline) <= float(started):
        raise PncError("Unrepresentable PNC deadline")
    return deadline


@dataclass(frozen=True)
class _Control:
    path: str
    ticket: _Ticket

    @property
    def payload(self) -> dict:
        return self.ticket.query().payload


def control_request(ticket: _Ticket, action: str) -> _Control:
    if not isinstance(ticket, _Ticket) or not isinstance(action, str) or action not in _ACTIONS:
        raise PncError("Expected an accepted task and pause, resume or cancel")
    ticket.query()
    return _Control(_PNC + _ACTIONS[action], ticket)


def read_control_ack(ticket: _Ticket, response: object) -> ControlAck:
    if not isinstance(ticket, _Ticket):
        raise PncError("Invalid PNC ticket")
    query = ticket.query()
    task_id, state = _reply(response, ticket.goal)
    if query.task_id != task_id:
        raise PncError("Unrelated PNC control reply")
    if state == ControlAck.ACCEPTED.value:
        return ControlAck.ACCEPTED
    if state == ControlAck.REJECTED.value:
        return ControlAck.REJECTED
    raise PncError("Unknown PNC control acknowledgement")


class RobotPort:
    """One owner per simulated robot. No scheduler, retries, network or physical-stop claims."""

    def __init__(
        self, transport: Callable[[str, dict, float], object], *,
        clock: Callable[[], float] = monotonic, timeout_s: float = 2.0,
    ):
        if type(timeout_s) not in (int, float) or not 0 < timeout_s <= float_info.max:
            raise ValueError("Expected a positive finite timeout")
        self._transport = transport
        self._clock = clock
        self._timeout = float(timeout_s)
        self._lock = Lock()
        self._ticket: _Ticket | None = None
        self._issued: set[int] = set()
        self._phase = "ready"
        self._terminal = False
        self._cancel_sent = False
        self._last_time = self._next_poll = float("-inf")

    @property
    def manual_review(self) -> bool:
        return self._phase not in {"ready", "active", "completed"}

    def _now(self) -> Fraction:
        sample = self._clock()
        if type(sample) not in (int, float) or not -float_info.max <= sample <= float_info.max:
            raise PncError("Invalid monotonic clock")
        now = Fraction(str(sample))
        if now < self._last_time:
            raise PncError("Invalid monotonic clock")
        self._last_time = now
        return now

    def _call(self, request, *, polling: bool = False) -> object:
        started = self._now()
        deadline = _deadline(started, self._timeout)
        if polling:
            self._next_poll = _deadline(started, 5.0)
        response = self._transport(request.path, request.payload, self._timeout)
        if self._now() >= deadline:
            raise TimeoutError("Late simulated PNC reply")
        return response

    def _require_owner(self, ticket: _Ticket) -> None:
        if ticket is None or ticket is not self._ticket:
            raise PncError("Not the current PNC ticket")

    def start(self, goal: _Goal) -> _Ticket | None:
        with self._lock:
            if self._phase != "ready" or not isinstance(goal, _Goal):
                raise PncError("Expected a new planned goal on an available port")
            goal = plan_goal(goal.map_id, goal.target_id, goal.task_id)
            if goal.task_id in self._issued:
                raise PncError("Task ID already issued by this port")
            self._phase = "hold"
            try:
                ticket = accept_goal(goal, self._call(goal))
            except (PncError, OSError):
                return None
            if ticket.task_id in self._issued:
                return None
            self._issued.add(ticket.task_id)
            self._ticket = ticket
            self._phase = "active"
            return ticket

    def poll(self, ticket: _Ticket) -> PncState:
        with self._lock:
            self._require_owner(ticket)
            if self._terminal:
                return PncState.UNDEFINED
            try:
                now = self._now()
                if now < self._next_poll:
                    return PncState.UNDEFINED
                state = read_state(ticket, self._call(ticket.query(), polling=True))
            except (PncError, OSError):
                state = PncState.UNDEFINED
            except BaseException:
                self._phase = "hold"
                raise
            self._terminal = state in {PncState.SUCCESS, PncState.FAILED}
            if state is PncState.SUCCESS:
                self._phase = "completed" if self._phase == "active" else "hold"
            elif state in {PncState.FAILED, PncState.IDLE, PncState.UNDEFINED}:
                self._phase = "hold"
            elif state is PncState.PAUSED and self._phase in {"active", "pausing"}:
                self._phase = "paused"
            elif state is PncState.RUNNING and self._phase == "resuming":
                self._phase = "active"
            elif state is PncState.RUNNING and self._phase == "paused":
                self._phase = "hold"
            return state

    def _control(self, ticket: _Ticket, action: str) -> ControlAck:
        with self._lock:
            self._require_owner(ticket)
            if self._terminal or self._cancel_sent:
                raise PncError("Task is terminal or cancellation already attempted")
            if action == "pause" and self._phase != "active":
                raise PncError("Pause requires an active task")
            if action == "resume" and self._phase != "paused":
                raise PncError("Resume requires a matching PAUSED observation")
            self._cancel_sent = action == "cancel"
            self._phase = "hold"
            try:
                reply = self._call(control_request(ticket, action))
                ack = read_control_ack(ticket, reply)
            except (PncError, OSError):
                return ControlAck.UNKNOWN
            if ack is ControlAck.ACCEPTED and action != "cancel":
                self._phase = "pausing" if action == "pause" else "resuming"
            return ack

    def pause(self, ticket: _Ticket) -> ControlAck:
        return self._control(ticket, "pause")

    def resume(self, ticket: _Ticket, *, reviewed: bool = False) -> ControlAck:
        if reviewed is not True:
            raise PncError("Operator review required before resume")
        return self._control(ticket, "resume")

    def cancel(self, ticket: _Ticket) -> ControlAck:
        return self._control(ticket, "cancel")

    def release_completed(self, ticket: _Ticket, *, location_verified: bool | None = None) -> None:
        with self._lock:
            self._require_owner(ticket)
            if self._phase == "completed" and location_verified is False:
                self._phase = "hold"
            if self._phase != "completed" or location_verified is not True:
                raise PncError("Require clean PNC completion and independent position verification")
            self._ticket = None
            self._terminal = False
            self._phase = "ready"
