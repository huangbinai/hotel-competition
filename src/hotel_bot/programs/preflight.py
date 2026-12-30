"""Read-only readiness report. No task acquisition, leases, outputs or motion permits."""

from __future__ import annotations

import logging
import math
from typing import Any

from ..robot.backend import RobotBackendError
from ..robot.service import DEFAULT_MOTION_CLEARANCE_M, RobotService
from .composer import Resources


logger = logging.getLogger(__name__)


def inspect_program(robot: RobotService, plan: dict[str, Any], static_mode: bool) -> dict[str, Any]:
    motion = plan["has_motion"] and not static_mode
    checks = []

    def add(key: str, title: str, ok: bool, detail: str, *, required: bool = True) -> None:
        checks.append(dict(key=key, title=title, ok=ok, detail=detail, required=required))

    status = robot.get_status()
    health = status.get("health") or {}
    tel = status.get("telemetry") or {}
    state = robot.state
    snapshot = state.snapshot()
    online = status.get("online") is True and health.get("ok") is not False
    add("connection", "设备连接", online, "在线" if online else "请检查机器人与桥接连接")
    active_phase = (snapshot.get("active_task") or {}).get("phase")
    output = (
        online
        and tel.get("ok", True) is True
        and not tel.get("error")
        and tel.get("estop") is False
        and tel.get("hardware_estop") is not True
        and tel.get("estop_latched") is not True
        and tel.get("motion_stop_unconfirmed") is not True
        and health.get("estop_latched") is not True
        and not snapshot["motion_paused"]
        and not snapshot["privacy_stop_unconfirmed"]
        and active_phase not in ("STOP_UNCONFIRMED", "GUEST_STOPPING")
    )
    add("output", "急停与暂停", output, "已解除" if output else "急停、暂停或停车状态未确认")
    safety = robot.motion_safety(status, snapshot)
    pose = tel.get("pose")
    located = (isinstance(pose, dict) and str(pose.get("floor", "")).strip().upper() == "1F"
               and tel.get("localization_ok") is True)
    add("floor", "一楼定位", located, "已定位至 1F" if located else "未确认位于 1F", required=motion)
    power = safety["battery_min_pct"]
    charged = tel.get("charging") is False and power is not None and safety["battery_threshold_pct"] <= power <= 100
    power_text = "充电中" if tel.get("charging") is True else "充电状态未知" if tel.get("charging") is not False else "未充电"
    add("power", "充电与电量", charged, f"{power_text} · " + (f"{power:g}%" if power is not None else "电量未知"),
        required=motion)
    if motion:
        add("motion", "运动条件", safety["ok"], safety["detail"] or "当前遥测允许检查动作")
        radius = DEFAULT_MOTION_CLEARANCE_M
        try:
            scan = robot.backend.clearance(radius) if online else {}
        except RobotBackendError:
            logger.exception("program_clearance_read_failed")
            scan = {}
        distance = scan.get("min_obstacle_m")
        measured = (scan.get("ok") is not False and type(distance) in (float, int)
                    and math.isfinite(distance) and distance >= 0)
        clear = measured and scan.get("clearance_ok") is True and distance >= radius
        add("clearance", f"{radius:g} 米净空", clear,
            f"最近障碍物 {distance:g} 米" if measured else "无有效测距，请核对现场")
    if online or state.mock:
        try:
            resources = Resources.for_robot(robot)
            items = plan["static_items"] if static_mode and plan["static_items"] else plan["items"]
            resources.check({"items": items})
            add("inventory", "动作与头屏素材", True, "当前版本所需素材已登记")
        except RobotBackendError:
            logger.exception("program_preflight_inventory_failed")
            add("inventory", "动作与头屏素材", False, "无法读取设备素材目录")
        except ValueError as exc:
            add("inventory", "动作与头屏素材", False, str(exc))
    else:
        add("inventory", "动作与头屏素材", False, "设备离线，无法核对机器人资源")
    idle = not (state.get_active_task() or state.privacy_session_id or state.checkin_waiting
                or health.get("active_pnc_task_id") is not None or health.get("active_action_cmd_id") is not None
                or health.get("active_tts_trace_id") is not None
                or health.get("pnc_pending") or snapshot.get("dashboard_motion_pending"))
    add("idle", "任务占用", idle, "空闲" if idle else "请先结束当前服务或等待设备空闲")
    return {"ok": True, "ready": all(c["ok"] or not c["required"] for c in checks), "checks": checks,
            "mock": state.mock, "static_mode": static_mode, "needs_supervision": motion and not state.mock,
            "revision": plan["revision"]}
