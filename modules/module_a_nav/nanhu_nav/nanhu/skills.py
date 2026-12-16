"""Offline AIMDK §7.10 request previews and charge monitoring, not actuator commands."""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum
from pathlib import PurePosixPath
from re import fullmatch
from uuid import UUID

from .embodiment import MAX_AGE_MS, LobbyPilot, Snapshot


_RESOURCES = {
    "welcome": ("motion", ".mcap"), "point": ("motion", ".mcap"),
    "smile": ("emoticon", ".mp4"), "dance": ("skill", ""),
}


@dataclass(frozen=True)
class Preview:
    path: str
    payload: dict


def preview(pilot: LobbyPilot, sample: Snapshot, *, now_ms: int, kind: str,
            approved: Mapping[str, str]) -> Preview:
    if not pilot.action_allowed(sample, now_ms=now_ms):
        raise ValueError("动作需原点空闲、安全状态与两米净空")
    if type(kind) is not str or kind not in _RESOURCES or not isinstance(approved, Mapping):
        raise ValueError("未知技能或资源清单")
    category, suffix = _RESOURCES[kind]
    root = f"/agibot/data/resources/default/{category}/"
    resource = approved.get(kind)
    if (type(resource) is not str or not resource.startswith(root)
            or PurePosixPath(resource).suffix != suffix
            or not all(fullmatch(r"[\w-]+(?:[ .][\w-]+)*", part) for part in resource[len(root):].split("/"))):
        raise ValueError("未通过资源目录核对")
    if category == "motion":
        return Preview("/rpc/aimdk.protocol.MotionCommandService/SendMotionCommand", {
            "motion_id": resource, "duration_ms": 10000, "cmd_end": True,
            "cmd_pause": False, "cmd_reset": False, "cmd_repeat": False,
        })
    if category == "emoticon":
        return Preview("/rpc/aimdk.protocol.SkillPilotService/PlayEmoticon", {
            "e_path": resource, "repeat": 1, "priority": 440,
        })
    return Preview("/rpc/aimdk.protocol.SkillPilotService/SkillPackage", {
        "source": "custom", "command": "Start", "path": resource, "session_id": "",
    })


class Charge(IntEnum):
    IDLE = 1
    NAVIGATING = 2
    DOCK = 3
    NAV_FAILED = 4
    PLUGGING = 5
    PLUGGED = 6
    PLUG_FAILED = 7
    CHARGING = 8
    UNPLUGGING = 9
    UNPLUGGED = 10
    UNPLUG_FAILED = 11
    FINISHED = 12
    FAILED = 13


_PATH = (Charge.NAVIGATING, Charge.DOCK, Charge.PLUGGING, Charge.PLUGGED, Charge.CHARGING,
         Charge.UNPLUGGING, Charge.UNPLUGGED, Charge.FINISHED, Charge.IDLE)


class ChargeMonitor:
    """Local correlation requires an exclusive session; the status topic alone has no session ID."""

    def __init__(self, receipt: dict, *, scheduled_ms: int):
        session = receipt.get("session_id") if isinstance(receipt, dict) else None
        if (type(scheduled_ms) is not int or scheduled_ms < 0 or not isinstance(session, str)
                or not UUID(session).int or str(UUID(session)) != session):
            raise ValueError("未收到有效的充电安排回执")
        self.session = session
        self._last_ms = self._last_now = scheduled_ms
        self._index = -1
        self.hold = False

    @property
    def finished(self) -> bool:
        return not self.hold and self._index == len(_PATH) - 1

    def watchdog(self, *, now_ms: int) -> bool:
        """Call even during silence. Healthy timing is not proof of charging or completion."""
        if (self.hold or type(now_ms) is not int or now_ms < self._last_now
                or now_ms - self._last_ms > MAX_AGE_MS):
            self.hold = True
            return False
        self._last_now = now_ms
        return True

    def observe(self, *, session: str, status: int, at_ms: int, now_ms: int,
                bms_charging: bool, plugged: bool) -> bool:
        if (not self.watchdog(now_ms=now_ms) or session != self.session
                or type(status) is not int or status not in _PATH
                or type(at_ms) is not int or not self._last_ms < at_ms <= now_ms
                or type(plugged) is not bool or type(bms_charging) is not bool):
            self.hold = True
            return False
        index = _PATH.index(status)
        if (index not in (self._index, self._index + 1)
                or bms_charging and not plugged
                or status == Charge.CHARGING and not bms_charging
                or status == Charge.PLUGGED and not plugged
                or status in (Charge.IDLE, Charge.UNPLUGGED, Charge.FINISHED, Charge.NAVIGATING, Charge.DOCK)
                and (plugged or bms_charging)):
            self.hold = True
            return False
        self._index = index
        self._last_ms = at_ms
        return self.finished
