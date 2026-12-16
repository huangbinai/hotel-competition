"""Local observations only: no image, identity, network or motion transport."""

from dataclasses import dataclass
from math import hypot, isfinite, pi, remainder


def _number(value: object) -> bool:
    return type(value) in (int, float) and -1e6 <= value <= 1e6 and isfinite(value)


@dataclass(frozen=True)
class Pose:
    east: float
    north: float
    yaw: float = 0.0

    def valid(self) -> bool:
        return all(_number(value) for value in (self.east, self.north, self.yaw))

    def distance(self, other: "Pose") -> float:
        return hypot(self.east - other.east, self.north - other.north)

    def angle(self, other: "Pose") -> float:
        return abs(remainder(self.yaw - other.yaw, 2 * pi))


@dataclass(frozen=True)
class Fix:
    map_id: int
    at_ms: int
    pose: Pose
    localized: bool
    stationary: bool


def at_point(points: dict[int, Pose], before: Fix, after: Fix, *, map_id: int, now_ms: int,
             issued_ms: int) -> int | None:
    """Both fresh, stopped map-frame fixes must uniquely identify the same point."""
    if (not isinstance(points, dict) or type(map_id) is not int or not 0 < map_id < 2**64
            or any(type(stamp) is not int or stamp < 0 for stamp in (issued_ms, now_ms))):
        return None
    for fix in (before, after):
        if (not isinstance(fix, Fix) or type(fix.map_id) is not int or fix.map_id != map_id
                or type(fix.at_ms) is not int or not issued_ms < fix.at_ms <= now_ms
                or fix.localized is not True or fix.stationary is not True
                or not isinstance(fix.pose, Pose) or not fix.pose.valid()):
            return None
    if (not 500 <= after.at_ms - before.at_ms <= 1500 or now_ms - after.at_ms > 500
            or before.pose.distance(after.pose) > 0.05 or before.pose.angle(after.pose) > 0.05):
        return None
    match = None
    for number, pose in points.items():
        if type(number) is not int or not 0 <= number < 2**64 or not isinstance(pose, Pose) or not pose.valid():
            return None
        earlier, later = (fix.pose.distance(pose) <= 0.4 and fix.pose.angle(pose) <= pi / 12
                          for fix in (before, after))
        if earlier != later or (later and match is not None):
            return None
        if later:
            match = number
    return match


@dataclass(frozen=True)
class Detection:
    """A person detector's normalized body box center and relative height, never a face."""

    center: float
    height: float
    confidence: float

    def usable(self) -> bool:
        return (all(_number(value) for value in (self.center, self.height, self.confidence))
                and 0.1 <= self.center <= 0.9 and 0.2 <= self.height <= 1 and 0.7 <= self.confidence <= 1)


class Presence:
    """One short-lived track per camera. Ambiguity invalidates the previous association."""

    def __init__(self):
        self._last = None
        self._since = 0
        self._time = -1
        self._last_now = 0
        self._next_greeting = 0
        self._greeted = False
        self._bound = False

    def _reset(self):
        self._last = None
        self._bound = self._greeted = False

    def _fresh(self, at_ms: int, now_ms: int) -> bool:
        if type(now_ms) is not int or now_ms < self._last_now:
            return False
        self._last_now = now_ms
        return type(at_ms) is int and 0 <= at_ms <= now_ms <= at_ms + 400

    def observe(self, bodies: list[Detection], *, at_ms: int, now_ms: int) -> bool:
        if not self._fresh(at_ms, now_ms) or at_ms <= self._time:
            self._reset()
            return False
        gap = at_ms - self._time
        self._time = at_ms
        if (not isinstance(bodies, list) or len(bodies) != 1
                or not isinstance(bodies[0], Detection) or not bodies[0].usable()):
            self._reset()
            return False
        body = bodies[0]
        if (self._last is None or gap > 500 or abs(self._last.center - body.center) > 0.12
                or abs(self._last.height - body.height) > 0.15):
            self._reset()
            self._since = at_ms
        self._last = body
        return self._bound

    def _present(self, now_ms: int) -> bool:
        if not self._fresh(self._time, now_ms):
            self._reset()
        return self._last is not None

    def greet(self, *, now_ms: int, idle: bool, night: bool) -> bool:
        if (not self._present(now_ms) or idle is not True or night is not False or self._greeted
                or self._time - self._since < 1500 or now_ms < self._next_greeting):
            return False
        self._greeted = True
        self._next_greeting = now_ms + 30000
        return True

    def confirm(self, *, now_ms: int, consent: bool) -> bool:
        self._bound = self._present(now_ms) and consent is True and self._time - self._since >= 500
        return self._bound

    def following(self, *, now_ms: int) -> bool:
        return self._present(now_ms) and self._bound
