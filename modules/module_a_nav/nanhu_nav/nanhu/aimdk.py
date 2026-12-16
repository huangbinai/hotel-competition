"""Offline codec for A3 Ultra 3.3.x PncService (§7.9). No transport or motion."""

import re
from dataclasses import dataclass
from enum import Enum


_PNC = "/rpc/aimdk.protocol.PncService/"
_REPLY_FIELDS = {"task_id", "state", "map_id", "target_id"}


class PncError(ValueError):
    pass


class PncState(Enum):
    UNDEFINED = "PncServiceState_UNDEFINED"
    IDLE = "PncServiceState_IDLE"
    RUNNING = "PncServiceState_RUNNING"
    PAUSED = "PncServiceState_PAUSED"
    SUCCESS = "PncServiceState_SUCCESS"
    FAILED = "PncServiceState_FAILED"


def _identifier(value: object, *, allow_zero: bool = False) -> int:
    if isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]{0,19}", value):
        value = int(value)
    if type(value) is not int or not (0 <= value < 2**64) or (not value and not allow_zero):
        raise PncError("Invalid PNC identifier")
    return value


@dataclass(frozen=True)
class _Goal:
    map_id: int
    target_id: int
    task_id: int
    path = _PNC + "PlanningNaviToGoal"

    @property
    def payload(self) -> dict:
        return {
            "map_id": self.map_id,
            "target_id": self.target_id,
            "task_id": self.task_id,
            "guide_line_id": 0,
            "ackerman_mode": False,
        }


def plan_goal(map_id: int | str, target_id: int | str, task_id: int | str = 0) -> _Goal:
    return _Goal(
        _identifier(map_id),
        _identifier(target_id, allow_zero=True),
        _identifier(task_id, allow_zero=True),
    )


@dataclass(frozen=True)
class _StateQuery:
    task_id: int
    path = _PNC + "ActionGetState"

    @property
    def payload(self) -> dict:
        return {"task_id": self.task_id}


@dataclass(frozen=True)
class _Ticket:
    goal: _Goal
    task_id: int

    def query(self) -> _StateQuery:
        if (not isinstance(self.goal, _Goal) or type(self.task_id) is not int
                or self.goal.task_id not in (0, self.task_id)):
            raise PncError("Inconsistent PNC ticket")
        return _StateQuery(_identifier(self.task_id))


NavigationTicket = _Ticket


def _reply(response: object, goal: _Goal) -> tuple[int, str]:
    if (not isinstance(response, dict) or not response.keys() <= _REPLY_FIELDS
            or not isinstance(response.get("state"), str)):
        raise PncError("Malformed PNC reply")
    if "map_id" in response and _identifier(response["map_id"]) != goal.map_id:
        raise PncError("Mismatched PNC map")
    if "target_id" in response and _identifier(response["target_id"], allow_zero=True) != goal.target_id:
        raise PncError("Mismatched PNC target")
    return _identifier(response.get("task_id")), response["state"]


def accept_goal(request: _Goal, response: object) -> _Ticket:
    if not isinstance(request, _Goal):
        raise PncError("Invalid PNC goal")
    task_id, state = _reply(response, request)
    if request.task_id not in (0, task_id):
        raise PncError("Mismatched PNC acknowledgement")
    if state != "CommonState_SUCCESS":
        raise PncError("Goal acceptance not confirmed")
    return _Ticket(request, task_id)


def read_state(ticket: _Ticket, response: object) -> PncState:
    if not isinstance(ticket, _Ticket):
        raise PncError("Invalid PNC ticket")
    query = ticket.query()
    task_id, state = _reply(response, ticket.goal)
    if query.task_id != task_id:
        raise PncError("Unrelated PNC status")
    try:
        return PncState(state)
    except ValueError:
        raise PncError("Unknown PNC state") from None
