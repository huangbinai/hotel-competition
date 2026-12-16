"""Single-robot, serialized lobby rehearsal. No transport, sensors or actuators."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from itertools import count
from math import isfinite
from secrets import randbits
from types import MappingProxyType

from .aimdk import NavigationTicket, PncError, PncState, accept_goal, plan_goal, read_state
from .mapcheck import validate_config


MAP_ID = 1
TARGETS = MappingProxyType({
    "home": 0, "front": 1, "lift": 2, "wc": 3, "bags": 4,
    "food": 5, "meeting": 6, "kiosk": 7,
})
MAX_AGE_MS = 2000
RESERVE_PERCENT = 20
_TASKS = count(randbits(63) + 1)


@dataclass(frozen=True, slots=True)
class RehearsalMap:
    """Immutable identifiers only; the simulated poses are not surveyed coordinates."""

    map_id: int
    targets: Mapping[str, int]

    def __init__(self, config: object):
        normalized = validate_config(config)
        targets = {role: int(normalized["targets"][role]) for role in TARGETS}
        object.__setattr__(self, "map_id", int(normalized["map_id"]))
        object.__setattr__(self, "targets", MappingProxyType(targets))

    def __deepcopy__(self, memo):
        return self


DEFAULT_MAP = RehearsalMap({"map_id": MAP_ID, "targets": dict(TARGETS)})


@dataclass(frozen=True)
class Snapshot:
    """One coherent simulated observation, timestamped on the caller's monotonic clock."""

    at_ms: int
    map_id: int
    target_id: int | None
    localized: bool
    motion_mode: bool
    battery: int
    estop: bool
    action_active: bool
    clearance_m: float
    auto_charging: int
    plugged: bool
    bms_idle: bool
    rear_count: int | None = None
    same_track: bool = False


class Risk(str, Enum):
    ESTOP = "estop"
    STALE = "stale"
    LOCATION = "location"
    POWER = "power"
    CHARGE_LOCK = "charge_lock"
    CHARGE_FAILED = "charge_failed"
    BUSY = "busy"
    CLEARANCE = "clearance"
    LOST = "lost"
    MULTIPLE = "multiple"
    STATUS = "status"
    MANUAL = "manual"
    PAUSED = "paused"


class Outcome(str, Enum):
    RUNNING = "running"
    ARRIVED = "arrived"
    RETURNED = "returned"
    HOLD = "hold"


def safety_risk(sample: Snapshot | None, *, now_ms: int, escort: bool,
                layout: RehearsalMap = DEFAULT_MAP) -> Risk | None:
    if not isinstance(sample, Snapshot):
        return Risk.STALE
    if sample.estop is not False:
        return Risk.ESTOP
    if (type(now_ms) is not int or type(sample.at_ms) is not int or sample.at_ms < 0
            or not 0 <= now_ms - sample.at_ms <= MAX_AGE_MS):
        return Risk.STALE
    if (sample.localized is not True or type(sample.map_id) is not int or sample.map_id != layout.map_id
            or sample.target_id is not None and (
                type(sample.target_id) is not int or sample.target_id not in layout.targets.values())):
        return Risk.LOCATION
    if type(sample.auto_charging) is int and sample.auto_charging in (4, 7, 11, 13):
        return Risk.CHARGE_FAILED
    if (type(sample.auto_charging) is not int or sample.auto_charging != 1
            or sample.plugged is not False or sample.bms_idle is not True):
        return Risk.CHARGE_LOCK
    if type(sample.battery) is not int or not RESERVE_PERCENT < sample.battery <= 100:
        return Risk.POWER
    if sample.action_active is not False or sample.motion_mode is not True:
        return Risk.BUSY
    distance = sample.clearance_m
    if (type(distance) not in (int, float) or distance < 2
            or type(distance) is float and not isfinite(distance)):
        return Risk.CLEARANCE
    if escort is not False:
        if type(sample.rear_count) is int and sample.rear_count > 1:
            return Risk.MULTIPLE
        if type(sample.rear_count) is not int or sample.rear_count != 1 or sample.same_track is not True:
            return Risk.LOST
    return None


class LobbyPilot:
    """One instance per rehearsal. A hold retires the ticket, never resumes it."""

    def __init__(self, *, layout: RehearsalMap = DEFAULT_MAP) -> None:
        if not isinstance(layout, RehearsalMap):
            raise ValueError("需要已校验的演练地图")
        self.layout = layout
        self._ticket: NavigationTicket | None = None
        self._retired: NavigationTicket | None = None
        self._risk: Risk | None = None
        self._position = layout.targets["home"]
        self._last_ms = -1
        self._last_now = -1
        self.last_check: tuple[int, Snapshot | None, bool] | None = None

    @property
    def ticket(self) -> NavigationTicket | None:
        return self._ticket

    @property
    def replan_ticket(self) -> NavigationTicket | None:
        return self._retired

    @property
    def risk(self) -> Risk | None:
        return self._risk

    @property
    def _idle_home(self) -> bool:
        return self._ticket is None and self._risk is None and self._position == self.layout.targets["home"]

    def should_greet(self, front_count: int, *, night: bool) -> bool:
        return self._idle_home and night is False and type(front_count) is int and front_count > 0

    def action_allowed(self, sample: Snapshot, *, now_ms: int) -> bool:
        return (self._idle_home and safety_risk(sample, now_ms=now_ms, escort=False, layout=self.layout) is None
                and sample.target_id == self._position and now_ms >= self._last_now
                and sample.at_ms >= self._last_ms)

    def _check(self, sample: Snapshot | None, now_ms: int, escort: bool) -> tuple[Risk | None, bool]:
        self.last_check = now_ms, sample, escort
        risk = safety_risk(sample, now_ms=now_ms, escort=escort, layout=self.layout)
        if type(now_ms) is not int or now_ms < self._last_now:
            return risk or Risk.STALE, False
        self._last_now = now_ms
        if risk not in (None, Risk.LOST, Risk.MULTIPLE) or sample is None or sample.at_ms <= self._last_ms:
            return risk or Risk.STALE, False
        self._last_ms = sample.at_ms
        return risk, True

    def hold(self, reason: Risk = Risk.MANUAL, *, allow_replan: bool = True) -> Outcome:
        self._risk = self._risk or (reason if isinstance(reason, Risk) else Risk.MANUAL)
        recoverable = self._risk in (Risk.LOST, Risk.MULTIPLE, Risk.PAUSED)
        self._retired = self._ticket if allow_replan is True and recoverable else None
        self._ticket = None
        self._last_ms = self._last_now
        return Outcome.HOLD

    def staff_home(self, sample: Snapshot, *, now_ms: int) -> bool:
        if self._risk is None:
            return False
        risk, _ = self._check(sample, now_ms, False)
        if risk is not None or sample.target_id != self.layout.targets["home"]:
            self.hold()
            return False
        self._position = self.layout.targets["home"]
        self._risk = None
        self._retired = None
        return True

    def start(self, place: str, sample: Snapshot, *, now_ms: int) -> NavigationTicket:
        if self._ticket is not None or self._risk is not None:
            raise PncError("Busy or awaiting staff review")
        at_home = self._position == self.layout.targets["home"]
        if not isinstance(place, str) or place not in self.layout.targets or (place == "home") == at_home:
            raise PncError("Invalid lobby leg")
        risk, _ = self._check(sample, now_ms, place != "home")
        if risk is not None or sample.target_id != self._position:
            self.hold(risk or Risk.LOCATION)
            raise PncError("Unsafe departure")
        return self._issue(place, now_ms)

    def replan_position_conflicts(self, point: int | None) -> bool:
        return point is not None and (type(point) is not int or point != self._position)

    def replan(self, retired: NavigationTicket, sample: Snapshot, *, now_ms: int,
               reviewed_stopped: bool) -> NavigationTicket:
        if (reviewed_stopped is not True or self._retired is None
                or self._retired is not retired or self._ticket is not None):
            raise PncError("Review and original retired ticket required")
        place = next(name for name, target in self.layout.targets.items() if target == retired.goal.target_id)
        risk, _ = self._check(sample, now_ms, place != "home")
        if risk is not None or self.replan_position_conflicts(sample.target_id):
            self.hold(risk or Risk.LOCATION)
            raise PncError("Unsafe replan")
        self._risk = None
        return self._issue(place, now_ms)

    def _issue(self, place: str, now_ms: int) -> NavigationTicket:
        self._retired = None
        goal = plan_goal(self.layout.map_id, self.layout.targets[place], next(_TASKS))
        self._ticket = accept_goal(goal, {"task_id": goal.task_id, "state": "CommonState_SUCCESS"})
        self._last_ms = now_ms
        return self._ticket

    def observe(self, status: object, sample: Snapshot | None, *, now_ms: int) -> Outcome:
        ticket = self._ticket
        if ticket is None:
            raise PncError("No active navigation ticket")
        returning = ticket.goal.target_id == self.layout.targets["home"]
        risk, valid_frame = self._check(sample, now_ms, not returning)
        if not valid_frame or sample is None:
            return self.hold(risk or Risk.STALE, allow_replan=False)
        if sample.map_id != ticket.goal.map_id:
            return self.hold(risk or Risk.LOCATION, allow_replan=False)
        try:
            state = read_state(ticket, status)
        except PncError:
            state = PncState.UNDEFINED
        if risk is not None:
            return self.hold(risk, allow_replan=state is PncState.RUNNING)
        if state is PncState.RUNNING:
            return Outcome.RUNNING
        if state is not PncState.SUCCESS:
            return self.hold(Risk.STATUS)
        if sample.target_id != ticket.goal.target_id:
            return self.hold(Risk.LOCATION)
        self._position = ticket.goal.target_id
        self._ticket = None
        return Outcome.RETURNED if returning else Outcome.ARRIVED
