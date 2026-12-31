"""Robot safety interlocks, estop, telemetry, and floor access."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
import json
import logging
import math
from pathlib import Path
import re
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from ..db import Database
from ..config import Settings
from ..knowledge import DiningVenue, HotelKnowledge, spoken_floor
from ..state import AppState, TaskPriority, priority_label
from .backend import HduHttpBackend, MCAP_ACTION_META, RobotBackend, RobotBackendError
from .head_screen import HeadScreenCoordinator, HeadScreenPriority
from .library import ResourceLibrary
from .prompts import (
    DEFAULT_MOTION_CLEARANCE_M,
    ARRIVAL_GESTURE_CLEARANCE_M,
    LOW_BATTERY_THRESHOLD_PCT,
    GESTURE_RESOURCES,
    ARRIVAL_GESTURE_ACTION_BY_POI,
    ARRIVAL_GESTURE_BY_POI,
    ARRIVAL_GESTURE_META,
    LOBBY_BAR_ARRIVAL_PROMPTS,
    ARRIVAL_PROMPTS,
    TOUR_SAFETY_APOLOGY_PROMPTS,
    STALL_WARN_PROMPTS,
    STALL_ABORT_PROMPTS,
    TOUR_TRANSITION_PROMPTS,
    GESTURE_CATALOG,
    DANCE_CATALOG,
    HEAD_SCREEN_CATALOG,
    HEAD_SCREEN_MAP,
    PHOTO_CLIPS,
    _extract_battery_min_pct,
    localized_poi_name,
    _extract_pose_xy,
    stall_warn_prompt_text,
    stall_abort_prompt_text,
    tour_safety_apology_text,
    tour_transition_prompt_text,
    dining_route_poi,
    arrival_prompt_text,
    _playback_uncertain,
    _arrival_receipt,
    _consistent_tts_receipt,
    SafetyDenied,
    _RouteLeg,
    _RoutePlan,
    _GuestWait,
)
from .waypoint_tasks import WaypointTask, public_text

logger = logging.getLogger("hotel_bot.robot.service")


class RobotSafetyMixin:
    """Robot safety interlocks, estop, telemetry, and floor access."""

    def confirm_checkin_wait(self) -> None:
        """An idle task slot alone cannot prove a previously accepted action has stopped."""
        with self._action_dispatch:
            try:
                self._cancel_and_confirm(None)
            except Exception as exc:
                logger.exception("checkin_manual_start_unconfirmed")
                reason = "启动陪护前未确认停稳，请立即现场核实，必要时使用硬件急停"
                self.state.latch_emergency_pause(reason)
                self.db.record_alert("CRITICAL", "CHECKIN_STOP_UNCONFIRMED", reason)
                raise SafetyDenied("STOP_UNCONFIRMED", reason) from exc

    def enter_checkin_privacy(self, sid: str) -> None:
        # Close the motion gate before waiting for any pre-existing action receipt.
        self.state.set_privacy_session(sid)
        with self._action_dispatch:
            try:
                self._cancel_and_confirm(None)
            except Exception:
                logger.exception("checkin_stationary_unconfirmed")
                self.state.set_privacy_session(sid, stop_unconfirmed=True)
                self.db.record_alert("CRITICAL", "CHECKIN_STOP_UNCONFIRMED", self.state.motion_pause_reason)
                raise SafetyDenied("STOP_UNCONFIRMED", self.state.motion_pause_reason)

    def _check_restart(self, wait: _GuestWait | None = None) -> None:
        sample = self._check_motion_interlocks(fresh=True, resuming=wait)
        self._verify_stationary(sample)

    def _verify_stationary(self, sample: dict[str, Any]) -> None:
        if (sample.get("ok") is not True or sample.get("stationary") is not True or sample.get("cached")
                or sample.get("error") or sample.get("online") is False):
            raise SafetyDenied("STOP_UNCONFIRMED", "尚未确认底盘停稳")
        if sample.get("motion_free") is not True or sample.get("blockers") or sample.get("alerts"):
            raise SafetyDenied("CHANNEL_BUSY", "机器人动作尚未结束或未确认")
        battery = _extract_battery_min_pct(sample.get("battery_pct"))
        if battery is None or not math.isfinite(battery) or battery > 100:
            raise SafetyDenied("TELEMETRY_UNAVAILABLE", "电量未确认")
        health = self.backend.health()
        if not self._fresh_wheels(sample, health):
            raise SafetyDenied("STOP_UNCONFIRMED", "未取得新鲜的底盘静止数据")
        self._require_idle_controller(health)

    @staticmethod
    def _require_idle_controller(health: dict[str, Any]) -> None:
        if (health.get("ok") is not True or health.get("cached") or health.get("error")
                or health.get("active_pnc_task_id", "unknown") is not None
                or health.get("pnc_pending") is not False or health.get("active_action_cmd_id", "unknown") is not None
                or health.get("estop_latched") is not False or health.get("allow_motion") is not True):
            raise SafetyDenied("CHANNEL_BUSY", "底盘状态未确认或仍有导航任务")

    def check_kiosk_return(self, owner: str, *, map_id: str = "") -> None:
        """Read-only check before releasing the companion and again at the actual return submission."""
        if not self.state.can_run_under_owner(owner) or self.state.motion_paused or self.state.privacy_session_id:
            raise SafetyDenied("NAV_CHANGED", "陪护或安全状态已变化")
        origin = self._pois.get("welcome_origin") or {}
        if (origin.get("is_origin") is not True or origin.get("floor") != "1F"
                or self._target_poi_for_id("welcome_origin") != "welcome_origin"):
            raise SafetyDenied("INVALID_BINDING", "未确认一楼迎宾点")
        sample = self.state.read_telemetry(self.backend.fresh_telemetry)
        self._check_telemetry(sample)
        current = self.state.get_active_task() or {}
        expected_map = map_id or current.get("map_id")
        if self._map_workspace is not None:
            if not expected_map or (not map_id and not current.get("map_revision")):
                raise SafetyDenied("MAP_CHANGED", "未确认到点时的地图版本")
        elif not self.state.mock:
            # A native binding still needs to match the kiosk's floor and live map.
            kiosk, welcome = (self._bindings.get(key) or {} for key in ("self_checkin", "welcome_origin"))
            expected_map = kiosk.get("map_id")
            if (not expected_map or str(welcome.get("map_id")) != str(expected_map)
                    or any(point.get("floor") != "1F" for point in (kiosk, welcome))):
                raise SafetyDenied("INVALID_BINDING", "未确认自助机与迎宾点的地图绑定")
        if expected_map and str(sample.get("map_id") or "") != str(expected_map):
            raise SafetyDenied("MAP_CHANGED", "当前定位地图与自助机到点地图不一致")
        self._verify_stationary(sample)
        self._check_clearance(DEFAULT_MOTION_CLEARANCE_M, require_fresh=True)

    @staticmethod
    def _check_stop_state(telemetry: dict[str, Any], *, latched: bool = False) -> None:
        """A bridge lock inhibits new commands. It cannot attest to physical rest."""
        if telemetry.get("hardware_estop") is True:
            raise SafetyDenied("ESTOP_ACTIVE", "硬件急停已触发，请现场确认停稳")
        if telemetry.get("motion_stop_unconfirmed") is True:
            raise SafetyDenied("STOP_UNCONFIRMED", "尚未确认动作停止，请保持距离，必要时立即使用硬件急停")
        if latched or telemetry.get("estop_latched") is True:
            moving = any(telemetry.get(k) is True for k in ("is_dancing", "motion_running", "motion_paused"))
            if moving or telemetry.get("stationary") is False:
                raise SafetyDenied("STOP_UNCONFIRMED", "安全锁已触发，动作可能仍在继续，必要时立即使用硬件急停")
            # Legacy bridges combine hardware and software into one bit. Keep
            # the compatibility code without attributing the source to hardware.
            if telemetry.get("estop") is True and "hardware_estop" not in telemetry:
                raise SafetyDenied("ESTOP_ACTIVE", "急停锁定，请现场确认停稳")
            raise SafetyDenied("ESTOP_LATCHED", "安全锁已触发，请现场确认停稳并核查原因")
        if telemetry.get("estop") is True:
            raise SafetyDenied("ESTOP_ACTIVE", "急停锁定，请现场确认停稳")

    @staticmethod
    def _check_telemetry(telemetry: dict[str, Any]) -> None:
        """Pure checks shared by the dashboard and every physical motion preflight."""
        RobotSafetyMixin._check_stop_state(telemetry)

        if telemetry.get("online", True) is not True:
            raise SafetyDenied("ROBOT_OFFLINE", "机器人离线，请核实连接")
        if telemetry.get("ok", True) is not True or telemetry.get("error"):
            raise SafetyDenied("TELEMETRY_UNAVAILABLE", "机器人遥测不可用，禁止运动")

        if telemetry.get("estop") is not False:
            raise SafetyDenied("ESTOP_UNCONFIRMED", "硬件急停状态未确认，禁止运动")

        if telemetry.get("charging") is True:
            raise SafetyDenied("ROBOT_CHARGING", "机器人正在充电，禁止运动")

        if telemetry.get("charging") is not False:
            raise SafetyDenied("CHARGING_UNCONFIRMED", "充电状态未确认，禁止运动")

        battery = _extract_battery_min_pct(telemetry.get("battery_pct"))
        if battery is None or not math.isfinite(battery) or battery > 100:
            raise SafetyDenied("TELEMETRY_UNAVAILABLE", "电量未确认，禁止运动")
        if battery < LOW_BATTERY_THRESHOLD_PCT:
            raise SafetyDenied("LOW_BATTERY", f"机器人电量过低（{battery:g}%），禁止运动")

        pose = telemetry.get("pose")
        if telemetry.get("localization_ok") is False:
            raise SafetyDenied("LOCALIZATION_UNAVAILABLE", "机器人定位未就绪，禁止运动")

        floor = str(pose.get("floor") or "").strip().upper() if isinstance(pose, dict) else ""
        if not floor:
            raise SafetyDenied("FLOOR_UNCONFIRMED", "未确认机器人位于 1F，禁止运动")
        if floor != "1F":
            raise SafetyDenied("NON_1F_FLOOR", f"当前楼层为 {floor}，仅允许在 1F 执行运动")
        if telemetry.get("localization_ok") is not True:
            raise SafetyDenied("LOCALIZATION_UNAVAILABLE", "机器人定位状态未确认，禁止运动")

    def motion_safety(self, status: dict[str, Any], snapshot: dict[str, Any]) -> dict[str, Any]:
        """Describe this read only. Never issue a motion permit, poll extra sensors or raise alerts."""
        telemetry = status.get("telemetry") or {}
        health = status.get("health") or {}
        task = snapshot.get("active_task") or {}
        battery = _extract_battery_min_pct(telemetry.get("battery_pct"))
        result = {
            "battery_min_pct": battery if battery is not None and math.isfinite(battery) else None,
            "battery_threshold_pct": LOW_BATTERY_THRESHOLD_PCT,
        }
        try:
            if task.get("phase") in ("STOP_UNCONFIRMED", "GUEST_STOPPING"):
                raise SafetyDenied(task["phase"], "停车尚未确认，请立即现场核实")
            self._check_stop_state(telemetry, latched=health.get("estop_latched") is True)
            if status.get("online") is not True:
                raise SafetyDenied("ROBOT_OFFLINE", "机器人离线，请核实连接")
            if snapshot.get("privacy_stop_unconfirmed"):
                raise SafetyDenied("CHECKIN_STOP_UNCONFIRMED", "核验期间停车未确认，请立即现场核实")
            if snapshot.get("motion_paused"):
                raise SafetyDenied("MOTION_PAUSED", "已开启全局暂停")
            if snapshot.get("privacy_session_id"):
                raise SafetyDenied("CHECKIN_PRIVACY", "核验静候中，现场确认结束前禁止运动")
            self._check_telemetry(telemetry)
            if health.get("ok") is False or health.get("allow_motion") is False:
                raise SafetyDenied("CHANNEL_BUSY", "底盘暂未允许运动，请核实设备状态")
        except SafetyDenied as exc:
            return {**result, "ok": False, "code": exc.code, "detail": exc.message}
        return {**result, "ok": True, "code": None, "detail": ""}

    def _check_motion_interlocks(
        self, *, require_clearance_m: float | None = None, fresh: bool = False,
        resuming: _GuestWait | None = None,
    ) -> dict[str, Any]:
        """Enforce always-on fail-closed safety rules before ANY physical motion."""
        if self.state.motion_paused:
            reason = self.state.motion_pause_reason or "看板已开启暂停运动"
            raise SafetyDenied("MOTION_PAUSED", reason)
        if self.state.privacy_session_id:
            raise SafetyDenied("CHECKIN_PRIVACY", "核验静候中，现场确认结束前禁止运动")
        if self.state.checkin_waiting:
            raise SafetyDenied("TASK_BUSY", "自助入住静候中，请先结束陪护或确认电梯带路")
        with self._nav_lock:
            if self._closing:
                raise SafetyDenied("SERVICE_CLOSED", "机器人服务已关闭")
            if self._idle_braking or self._chat_braking is not None or self._nav_submitting is not None or (
                self._arrival_inflight is not None and self._arrival_inflight.is_set()
            ) or (
                self._guest_wait is not None and self._guest_wait.phase in ("GUEST_STOPPING", "STOP_UNCONFIRMED")
                and not (resuming is self._guest_wait and resuming.end_route and resuming.return_origin
                         and resuming.phase == "GUEST_STOPPING" and resuming.stop_checked.is_set())
            ):
                raise SafetyDenied("STOP_UNCONFIRMED", "上一段导航状态尚未确认，请现场核实")
            if self._guest_wait is not resuming:
                raise SafetyDenied("WAIT_RESTRICTED", "原路线正在等待，请在看板核实任务")

        telemetry = self.state.read_telemetry(self.backend.fresh_telemetry if fresh else self.backend.telemetry)

        if telemetry.get("estop") is True:
            self.db.record_alert("CRITICAL", "ESTOP_ACTIVE", "机器人急停已触发，禁止所有运动")
        self._check_telemetry(telemetry)

        if require_clearance_m is not None:
            self._check_clearance(require_clearance_m)
        return telemetry

    def _check_clearance(self, require_clearance_m: float, *, require_fresh: bool = False) -> None:
        clr = self.backend.clearance(require_clearance_m)
        min_dist = clr.get("min_obstacle_m")
        measured = (
            isinstance(min_dist, (int, float))
            and not isinstance(min_dist, bool)
            and math.isfinite(min_dist) and min_dist >= 0
        )
        age, samples = clr.get("age_ms"), clr.get("sample_count")
        if (clr.get("ok") is False or not measured or require_fresh and (
                clr.get("ok") is not True or clr.get("cached") or clr.get("error")
                or type(age) not in (int, float) or not 0 <= age <= 500
                or type(samples) is not int or samples <= 0)):
            raise SafetyDenied("CLEARANCE_UNAVAILABLE", "净空数据不可用，请核对传感器后重试")
        if clr.get("clearance_ok") is not True or min_dist < require_clearance_m:
            raise SafetyDenied(
                "CLEARANCE_BLOCKED",
                f"净空不足（当前 {min_dist} m，要求 >= {require_clearance_m:.1f} m）",
                min_obstacle_m=float(min_dist),
            )

    def check_program_motion(self) -> None:
        """Recheck the same hard interlocks while a program action is running."""
        self._check_motion_interlocks(require_clearance_m=DEFAULT_MOTION_CLEARANCE_M)

    def check_program_output(self) -> None:
        """Static output can bypass clearance, never pause or an unconfirmed E-stop."""
        if self.state.motion_paused:
            raise SafetyDenied("MOTION_PAUSED", "看板已暂停运动")
        if self.state.unconfirmed_privacy_session is not None or (self.state.get_active_task() or {}).get("phase") in (
            "STOP_UNCONFIRMED", "GUEST_STOPPING",
        ):
            raise SafetyDenied("STOP_UNCONFIRMED", "动作停止尚未确认，请保持距离，必要时立即使用硬件急停")
        telemetry = self.state.read_telemetry(self.backend.telemetry)
        if (telemetry.get("estop") is True
                or telemetry.get("hardware_estop") is True
                or telemetry.get("estop_latched") is True):
            raise SafetyDenied("ESTOP_ACTIVE", "急停已激活，演出已拦截")
        if telemetry.get("motion_stop_unconfirmed") is True:
            raise SafetyDenied("STOP_UNCONFIRMED", "动作停止尚未确认，请保持距离，必要时立即使用硬件急停")
        if telemetry.get("ok") is False or telemetry.get("estop") is not False:
            raise SafetyDenied("ESTOP_UNCONFIRMED", "急停状态未确认，请检查设备连接")

    def _check_departure(self) -> dict[str, Any]:
        # A safety read can block. A spoken "stop" during that read must also veto the pending start.
        with self._nav_lock:
            self._nav_preflights += 1
        try:
            return self._check_motion_interlocks()
        finally:
            with self._nav_lock:
                self._nav_preflights -= 1

    def _check_idle_stop(self) -> dict[str, Any]:
        # A stop during departure preflight invalidated its generation above. Never
        # reconcile against a new route that arrived while this request was waiting.
        with self._nav_lock:
            if (self._nav_owner_id or self._nav_submitting is not None or self._nav_preflights
                    or self._idle_braking or self.state.get_active_task()):
                return self._stale_request()
            self._idle_braking = True
        try:
            orphan, ok = self._reconcile_orphaned_pnc_task(reason="idle_cancel_reconcile")
            if not ok:
                self.state.latch_emergency_pause("未确认残留导航已结束，请立即现场核实")
                self.db.record_alert("CRITICAL", "NAV_CANCEL_FAILED", "残留导航停车未确认，请立即现场核实")
        finally:
            with self._nav_lock:
                self._idle_braking = False
        return {"ok": ok, "was_idle": True, "cancelled_task_id": orphan, "returning_origin": False,
                "detail": "" if ok else f"取消残留导航任务 {orphan} 失败",
                **({} if ok else {"error": "NAV_CANCEL_FAILED"})}

    def trigger_estop(self, reason: str = "dashboard_estop") -> dict[str, Any]:
        with self._estop_lock:
            self._estop_pending += 1
        try:
            return self._trigger_estop(reason)
        finally:
            with self._estop_lock:
                self._estop_pending -= 1

    def _trigger_estop(self, reason: str) -> dict[str, Any]:
        # Gate first. A blocked preemption callback, full database or failed
        # alert write must never delay or suppress the emergency bridge call.
        pause_reason = f"急停触发: {reason}"
        self.state.latch_emergency_pause(pause_reason)
        try:
            res = self.backend.trigger_estop(reason)
            if res.get("ok") is not True or res.get("estop_latched") is not True or res.get("error"):
                return {**res, "ok": False, "error": res.get("error") or "ESTOP_UNCONFIRMED",
                        "detail": "急停未获确认，请立即使用硬件急停并现场核实"}
            return {"reason": reason, **res}
        except RobotBackendError as exc:
            logger.error("estop_backend_failed detail=%s", exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}
        finally:
            try:
                self.state.preempt_all(TaskPriority.ESTOP, f"estop:{reason}")
                self.state.set_motion_paused(True, pause_reason)
            except Exception:
                logger.exception("estop_state_notification_failed")
            try:
                self.db.record_alert("CRITICAL", "ESTOP_TRIGGERED", reason)
            except Exception:
                logger.exception("estop_alert_persist_failed")
            self._safe_head_screen(
                "hotel_banner_clearance_warn",
                layer=HeadScreenPriority.SAFETY,
                source="safety_estop",
                ttl_sec=None,
            )

    def clear_estop(self, reason: str = "dashboard_unlock", *, expected_revision: str | None = None) -> dict[str, Any]:
        revision = self.motion_revision if expected_revision is None else expected_revision
        with self._estop_lock:
            if self._estop_pending or revision != self.motion_revision:
                return self._stale_request()
            screen_seq = self._head_screen.sequence
        if self.state.unconfirmed_privacy_session:
            return {"ok": False, "error": "STOP_UNCONFIRMED", "detail": "核验静候停稳未确认，请先现场核实"}
        active = self.state.get_active_task() or {}
        if active.get("kind") == "nav" and str(active.get("phase") or "").upper() in ("GUEST_STOPPING", "STOP_UNCONFIRMED"):
            return {"ok": False, "error": "STOP_UNCONFIRMED", "detail": "导航停稳尚未确认，请先现场核实"}
        with self._nav_lock:
            has_motion = bool(self._uncertain_motion_ids or self._manual_motion_id)
        if has_motion and not self._stop_manual_motion():
            return {"ok": False, "error": "STOP_UNCONFIRMED", "detail": "动作停止未确认，请先现场核实"}
        try:
            if isinstance(self.backend, HduHttpBackend):
                def authorize() -> None:
                    with self._estop_lock:
                        if self._estop_pending or revision != self.motion_revision:
                            raise RobotBackendError("NAV_CHANGED", "安全状态已变化，已取消解除急停")
                res = self.backend.clear_estop(reason, authorize=authorize)
            else:
                res = self.backend.clear_estop(reason)
        except RobotBackendError as exc:
            logger.error("clear_estop_failed detail=%s", exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}
        if res.get("ok") is not True or res.get("error") or res.get("estop") is True or res.get("estop_latched") is not False:
            return {**res, "ok": False, "detail": "机器人未确认解除急停，请现场核实"}
        if self.state.set_motion_paused(False, "", expected_revision=revision) is None:
            return {"ok": False, "error": "NAV_CHANGED", "detail": "安全状态已变化，未解除全局移动锁，请现场核实"}
        with self._estop_lock:
            if self._estop_pending or self.state.motion_paused:
                return self._stale_request()
        self._safe_clear_head_screen("safety_estop", through_seq=screen_seq)
        if self.state.motion_paused:
            return self._stale_request()
        self.state.publish_event("safety", "estop_cleared", {"reason": reason})
        return {"ok": True, "reason": reason, **res}

    def get_floor_whitelist(self) -> dict[str, list[str]]:
        with self.db.transaction():
            return {
                "guest_floors": self.db.get_floor_whitelist("guest"),
                "staff_floors": self.db.get_floor_whitelist("staff"),
            }

    def update_floor_whitelist(self, guest_floors: list[str], staff_floors: list[str]) -> dict[str, list[str]]:
        with self.db.transaction(immediate=True):
            g = self.db.set_floor_whitelist("guest", guest_floors)
            s = self.db.set_floor_whitelist("staff", staff_floors)
        self.state.publish_event("safety", "whitelist_updated", {"guest_floors": g, "staff_floors": s})
        return {"guest_floors": g, "staff_floors": s}

    def check_floor_access(self, role: str, floor: str) -> dict[str, Any]:
        target = floor.strip().upper()
        allowed = self.db.get_floor_whitelist(role)
        permitted = target in allowed
        if not permitted:
            self.state.publish_event(
                "safety",
                "floor_access_blocked",
                {"role": role, "floor": target, "allowed_floors": allowed},
            )
            return {"ok": False, "error": "WHITELIST_BLOCKED", "role": role, "floor": target, "allowed": allowed}
        return {"ok": True, "role": role, "floor": target, "allowed": allowed}
