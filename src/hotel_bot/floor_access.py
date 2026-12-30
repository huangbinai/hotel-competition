"""Offline floor decisions from fixed device replies. No robot, lift or door transport."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from .db import Database, now_iso


Scenario = Literal[
    "guest_floor", "staff_authorized", "unauthorized", "lift_timeout",
    "guest_stop", "unknown_stop", "door_denied", "door_timeout",
]


@dataclass(frozen=True)
class Zone:
    key: str
    name: str
    policy: str
    floors: tuple[str, ...] = ()

    def display(self) -> dict[str, str]:
        levels = self.floors
        label = levels[0] if levels else "待配置"
        if len(levels) > 1:
            label = f"{levels[0][:-1]}–{levels[-1]}"
        return {"key": self.key, "name": self.name, "floors": label, "policy": self.policy}


# An employee's personal whitelist never designates a robot-accessible staff zone.
STAFF = Zone("staff", "员工区域", "authorized")
UNKNOWN = Zone("unknown", "未配置区域", "deny")
ZONES = (
    Zone("lobby", "大堂公共区", "allow", ("1F",)),
    Zone("meeting", "会议区域", "guide", ("2F",)),
    Zone("dining", "餐饮区域", "guide", ("12F", "13F")),
    Zone("rooms", "客房区域", "no_stop", tuple(f"{n}F" for n in range(14, 23))),
    STAFF,
)


def _zone(floor: str | None) -> Zone:
    return next((z for z in ZONES if floor in z.floors), UNKNOWN)


@dataclass(frozen=True)
class _Replies:
    """Only a positive response at each stage lets the example advance."""

    lift_ready: bool = False
    arrival: Zone = UNKNOWN
    arrival_floor: str | None = None
    door_open: bool | None = None


# The staff area is symbolic until the hotel confirms a floor. A manual check
# or an unrecognised number can never select it, even via a person's whitelist.
_STAFF_EXAMPLES: dict[Scenario, _Replies] = {
    "staff_authorized": _Replies(True, STAFF, door_open=True),
    "unauthorized": _Replies(),
    "lift_timeout": _Replies(),
    "guest_stop": _Replies(True, _zone("18F"), "18F"),
    "unknown_stop": _Replies(True),
    "door_denied": _Replies(True, STAFF, door_open=False),
    "door_timeout": _Replies(True, STAFF),
}


def _evaluate(zone: Zone, authorized: bool, replies: _Replies | None) -> dict[str, Any]:
    steps: list[dict[str, str]] = []

    def step(stage: str, status: str, detail: str) -> None:
        steps.append({"stage": stage, "status": status, "detail": detail})

    def finish(decision: str, reason: str) -> dict[str, Any]:
        return {"decision": decision, "reason": reason, "steps": steps}

    if zone.policy in ("no_stop", "deny"):
        reason = ("客房楼层禁止机器人停留或出梯" if zone.policy == "no_stop"
                  else "楼层用途未确认，禁止机器人通行")
        detail = "未配置的区域默认拦截"
        if zone.policy == "no_stop":
            detail = "人员有权限，机器人仍禁止停靠" if authorized else "客房层禁止作为停靠目标"
        step("policy", "blocked", detail)
        step("lift", "skipped", "未发起呼梯")
        step("door", "skipped", "未请求开门")
        return finish("blocked", reason)

    if zone.policy == "guide":
        step("policy", "info", "机器人仅在 1F 指引，不随客人上楼")
    elif zone.policy == "allow" or zone == STAFF:
        step("policy", "passed", "大堂可通行" if zone.policy == "allow" else "员工区允许按规则通行")
    else:
        step("policy", "blocked", "未识别的区域策略")
        return finish("blocked", "未识别通行策略，禁止机器人通行")

    if not authorized:
        step("access", "blocked", "未取得通行许可")
        step("lift", "skipped", "未发起呼梯")
        step("door", "skipped", "未请求开门")
        return finish("blocked", "人员未获该层通行许可，不影响机器人在 1F 提供指引" if zone.policy == "guide"
                      else "未获通行许可，已在呼梯前拦截")
    if zone.policy == "guide":
        return finish("guide", "仅在 1F 提供方向指引，客人自行乘梯")
    if zone.policy == "allow":
        return finish("allowed", "可在 1F 大堂带路，实际运动仍须通过安全检查")

    step("access", "passed", "员工区通行许可有效")
    if not replies or not replies.lift_ready:
        step("lift", "timeout", "呼梯后未收到应答")
        step("door", "skipped", "未请求开门")
        return finish("handoff", "模拟梯控应答超时，已终止流程，未进入轿厢")
    step("lift", "passed", "收到电梯到达 1F 的回执")
    step("board", "passed", "进入轿厢，目标为员工区")
    if replies.arrival != zone:
        rooms = replies.arrival.policy == "no_stop"
        step("arrival", "blocked", f"{replies.arrival_floor} 客房层临停" if rooms else "到站楼层无法确认")
        step("door", "skipped", "未请求开门")
        return finish("blocked", "客房层临停，机器人不出梯、不执行楼层任务" if rooms
                      else "到站区域与目标不符或未知，禁止出梯")
    step("arrival", "passed", "到站区域与员工区目标一致")
    if replies.door_open is not True:
        if replies.door_open is False:
            step("door", "blocked", "门禁拒绝通行")
            return finish("blocked", "已到员工区，门禁拒绝，禁止通过")
        step("door", "timeout", "未收到门禁放行回执")
        return finish("handoff", "模拟门禁应答超时，已终止流程，禁止通过")
    step("door", "passed", "收到门禁放行回执")
    return finish("allowed", "已到员工区，门禁模拟放行")


def record_simulation(
    db: Database,
    *,
    scenario: Scenario | Literal["manual"],
    role: str,
    floor: str | None,
    authorized: bool,
) -> dict[str, Any]:
    replies = _STAFF_EXAMPLES.get(scenario) if floor is None and scenario != "manual" else None
    zone = STAFF if replies is not None else _zone(floor)
    payload = {
        "scenario": scenario, "role": role, "floor": floor, "authorized": authorized,
        "zone": zone.name, "policy": zone.policy, **_evaluate(zone, authorized, replies),
        "simulated": True, "hardware_commands": 0,
    }
    stamp = now_iso()
    event_id = db.record_event("floor_access", "simulation", payload, ts=stamp)
    return {"id": event_id, "ts": stamp, **payload}


def run_scenario(db: Database, scenario: Scenario) -> dict[str, Any]:
    # Fixed inputs keep the demonstration reproducible without changing saved whitelists.
    return record_simulation(
        db, scenario=scenario, role="staff", floor="18F" if scenario == "guest_floor" else None,
        authorized=scenario != "unauthorized",
    )


def recent_simulations(db: Database, limit: int) -> list[dict[str, Any]]:
    return [
        {"id": event["id"], "ts": event["ts"], **event["payload"]}
        for event in db.list_events_by_categories(("floor_access",), limit=limit)
        if event["name"] == "simulation"
    ]
