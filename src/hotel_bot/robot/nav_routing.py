"""Map binding, route planning, goto_pose/goto_poi, and lobby tour."""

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


class RobotNavRoutingMixin:
    """Map binding, route planning, goto_pose/goto_poi, and lobby tour."""

    def _load_bindings(self, raw_path: str) -> dict[str, dict[str, Any]]:
        if not raw_path:
            return {}
        path = Path(raw_path)
        if not path.is_file():
            logger.warning("bindings_file_missing path=%s", path)
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            logger.warning("bindings_file_unreadable path=%s err=%s", path, exc)
            return {}
        if not isinstance(data, dict):
            return {}
        top_map_id = data.get("map_id")
        if isinstance(top_map_id, str) and top_map_id.strip():
            self._binding_map_id = top_map_id
        # Support official V1/M13.5 {"map_id", "pois": {...}} AND legacy {"goals": {...}}.
        raw_map = data.get("pois") if isinstance(data.get("pois"), dict) else data.get("goals")
        if not isinstance(raw_map, dict):
            return {}
        bindings: dict[str, dict[str, Any]] = {}
        for key, entry in raw_map.items():
            if not isinstance(entry, dict):
                continue
            item = dict(entry)
            if "map_id" not in item and top_map_id is not None:
                item["map_id"] = top_map_id
            bindings[str(key)] = item
        return bindings

    def _navigation_goal(self, poi_id: str, target_poi: str) -> dict[str, Any] | None:
        """Keep the arrival directions paired with the intended physical stop."""
        if poi_id == "hecheng":
            # The left-hand directions are valid only at the surveyed corridor entrance.
            # PNC executes payload.target_id, not the descriptive target metadata.
            poi = self._pois[poi_id]
            point_id = poi.get("required_map_point_id")
            if (target_poi != poi_id or poi.get("floor") != "1F"
                    or type(point_id) is not int or point_id <= 0
                    or (self._knowledge is not None and self._knowledge.floor(66) != 1)):
                raise RobotBackendError("INVALID_BINDING", "禾城会客厅走廊入口与一楼现场站位不符")
            goal = self._bindings.get(poi_id)
            if goal is None:
                if not self._bindings and self.state.mock:
                    return None
                raise RobotBackendError("POI_UNBOUND", "缺少禾城会客厅走廊入口的独立绑定")
            target, payload = goal.get("target"), goal.get("payload")
            if (not self._binding_map_id or goal.get("map_id") != self._binding_map_id
                    or goal.get("floor") != "1F"
                    or goal.get("path") != "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal"
                    or not isinstance(target, dict) or target.get("source") != "map"
                    or type(target.get("id")) is not int or target["id"] != point_id
                    or not isinstance(payload, dict) or payload.get("map_id") != self._binding_map_id
                    or type(payload.get("target_id")) is not int or payload["target_id"] != point_id
                    or "pose" in payload or payload.get("guide_line_id") != 0
                    or payload.get("ackerman_mode") is not False):
                raise RobotBackendError("INVALID_BINDING", "禾城会客厅的原厂地图点与下发目标不一致")
            return goal
        if poi_id == "niandai":
            # The walking directions are valid only from the existing restroom stop.
            if (target_poi != "restroom" or self._pois[poi_id].get("floor") != "1F"
                    or self._pois.get(target_poi, {}).get("floor") != "1F"
                    or (self._knowledge is not None and self._knowledge.floor(65) != 1)):
                raise RobotBackendError("INVALID_BINDING", "年代厅指引点与一楼现场站位不符")
            goal = self._bindings.get(target_poi)
            if not goal and (self._bindings or not self.state.mock):
                raise RobotBackendError("POI_UNBOUND", "缺少年代厅所需的洗手间停靠点绑定")
            if goal and goal.get("floor") != "1F":
                raise RobotBackendError("INVALID_BINDING", "年代厅指引点绑定楼层未经确认")
        else:
            goal = self._bindings.get(target_poi) or self._bindings.get(poi_id)
        source = self._pois.get(target_poi, {}).get("required_pose_source")
        if not source or goal is None:
            return goal

        # A restored map-point binding would still send guests down the corridor
        # even after editing its display coordinates. The bridge sends payload.pose.
        target = goal.get("target")
        payload = goal.get("payload")
        if (
            goal.get("path") != "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D"
            or not isinstance(target, dict)
            or target.get("source") != source
            or not all(type(target.get(k)) in (float, int) and math.isfinite(target[k]) for k in ("x", "y", "yaw"))
            or not isinstance(payload, dict)
            or "target_id" in payload
            or payload.get("pose") != {
                "position": {"x": target["x"], "y": target["y"]},
                "angle": target["yaw"],
            }
        ):
            raise RobotBackendError("INVALID_BINDING", f"点位 {target_poi} 的导航绑定与指引站位 {source} 不符")
        return goal

    def _guest_leg(self, poi_id: str, lang: str, dining_id: str | None,
                   auto_return: bool | None, *, escort_to_origin: bool = False) -> _RouteLeg | dict[str, Any]:
        """Share the logical destination and dining checks for dispatch and redirection."""
        if poi_id not in self._pois:
            return {"ok": False, "error": "UNKNOWN_POI", "detail": f"未知点位: {poi_id}"}
        if poi_id == "charging_station":
            return {"ok": False, "error": "OPS_ONLY_POI", "detail": "充电桩仅限运维控制，不对客导览"}
        poi = self._pois[poi_id]
        dining = None
        if dining_id is not None:
            if self._knowledge is None:
                self._knowledge = HotelKnowledge(Settings().load_knowledge_text(), {})
            dining = self._knowledge.dining.get(dining_id) if isinstance(dining_id, str) else None
            if (poi_id != "elevator" or (poi.get("colocated_with") or poi_id) != "elevator" or poi.get("floor") != "1F"
                    or not dining or dining_route_poi(dining) != poi_id):
                return {"ok": False, "error": "INVALID_DINING_ROUTE", "detail": "无法确认餐饮指引目的地"}
        if poi_id == "welcome_origin":
            # A dashboard home command and a kiosk return remain silent by default.
            return _RouteLeg(poi_id, lang, False, returning=not escort_to_origin)
        return _RouteLeg(poi_id, lang, self.auto_return_origin if auto_return is None else bool(auto_return), dining)

    def _target_poi_for_id(self, poi_id: str) -> str:
        poi = self._pois.get(poi_id)
        return str(poi.get("colocated_with") or poi_id) if poi else str(poi_id)

    def _map_changed(self, map_id: str, operation: str, item_id: str) -> None:
        """An edited goal or boundary invalidates the in-flight plan, never the next owner."""
        with self._nav_lock:
            route = self._nav_stop_event
            if (not route or route.is_set() or self._nav_map_id != map_id
                    or (operation.endswith("waypoint") and item_id != self._nav_waypoint_id)):
                return
            owner = self._nav_owner_id
        self._request_stop(session_id=None, reason="map_changed", owner_id=owner, end=True,
                           expected_leg=route, terminal_reason="MAP_CHANGED")

    def _route_map(self, sample: dict[str, Any], map_id: str = "", revision: str = "") -> dict[str, Any]:
        live = str(sample.get("map_id") or "").strip()
        if not live or (map_id and map_id != live):
            raise RobotBackendError("MAP_MISMATCH", "机器人当前定位地图与所选地图不一致，请刷新定位")
        if _extract_pose_xy(sample) is None:
            raise RobotBackendError("START_UNCONFIRMED", "未确认机器人当前位置，禁止派发")
        try:
            data = self._map_workspace.snapshot(live)
        except (ValueError, FileNotFoundError) as exc:
            raise RobotBackendError("MAP_UNAVAILABLE", "地图编号或数据无效") from exc
        if data["map_id"] != live or (data["source"] == "fallback" and not self.state.mock):
            raise RobotBackendError("MAP_UNAVAILABLE", "未找到与机器人定位匹配的底图，不能派发")
        if not self.state.mock and not data["topology_confirmed"]:
            raise RobotBackendError("MAP_UNAVAILABLE", "原图安全边界未确认，禁止派发")
        if revision and data["map_revision"] != revision:
            raise RobotBackendError("MAP_CHANGED", "地图已变更，请刷新后重新选择目标")
        if data["controller_unconfirmed"] and not self.state.mock:
            raise RobotBackendError("WALL_SYNC_UNCONFIRMED", "临时围挡尚未在底盘确认生效，已拦截派发")
        return data

    @staticmethod
    def _selected_point(data: dict[str, Any], waypoint_id: str) -> dict[str, Any]:
        point = next((w for w in data["waypoints"] if w["id"] == waypoint_id), None)
        if not point or not point["enabled"]:
            raise RobotBackendError("POI_DISABLED", "该点位已停用或删除，请重新选择")
        if point["category"] == "ops" or point["poi_id"] == "charging_station":
            raise RobotBackendError("OPS_ONLY_POI", "充电桩仅限运维使用")
        return point

    def check_map_point(self, x: float, y: float, *, yaw: float | None = None,
                        map_id: str = "", map_revision: str = "") -> dict[str, Any]:
        try:
            sample = self.backend.telemetry()
            self._check_telemetry(sample)
            data = self._route_map(sample, map_id, map_revision)
            result = self._map_workspace.validate_point(x, y, yaw=yaw, robot_pose=sample["pose"], map_id=data["map_id"])
            if self._map_workspace.revision(data["map_id"]) != data["map_revision"]:
                raise RobotBackendError("MAP_CHANGED", "地图已更新，请重新选点")
            return {**result, "map_id": data["map_id"], "map_revision": data["map_revision"]}
        except (RobotBackendError, SafetyDenied) as exc:
            return {"allowed": False, "code": exc.code, "reason": str(exc)}
        except Exception:
            logger.exception("map_check_failed")
            return {"allowed": False, "code": "MAP_UNAVAILABLE", "reason": "未能核实底图和机器人定位"}

    def _route_plan(self, leg: _RouteLeg, sample: dict[str, Any] | None = None) -> _RoutePlan:
        """Resolve the actual controller goal for every leg, including resumes, tours and returns."""
        target = self._target_poi_for_id(leg.poi_id)
        goal = leg.custom_goal if leg.custom_goal is not None else self._navigation_goal(leg.poi_id, target)
        if self._map_workspace is None:
            if leg.custom_goal is not None and not self.state.mock:
                raise RobotBackendError("MAP_UNAVAILABLE", "地图预检不可用")
            return _RoutePlan(goal)
        sample = sample if sample is not None else self.backend.fresh_telemetry()
        try:
            self._check_telemetry(sample)
        except SafetyDenied as exc:
            raise RobotBackendError(exc.code, exc.message) from exc
        data = self._route_map(sample, leg.map_id, leg.map_revision)
        mid, revision = data["map_id"], data["map_revision"]
        wid = leg.waypoint_id
        if goal is not None:
            payload = goal.get("payload") or {}
            if (not isinstance(payload, dict) or str(goal.get("map_id")) != mid or goal.get("floor") != "1F"
                    or str(payload.get("map_id") or "") != mid):
                raise RobotBackendError("MAP_MISMATCH", "酒店点位与当前地图或楼层不一致")
            expected_rpc = "PlanningNaviToGoal" if "target_id" in payload else "PlanningNaviToPose2D"
            if goal.get("path") != "/rpc/aimdk.protocol.PncService/" + expected_rpc:
                raise RobotBackendError("INVALID_BINDING", "导航接口与停靠点类型不符")
        if leg.custom_goal is not None:
            point = goal["target"]
            if wid:
                selected = self._selected_point(data, wid)
                if (selected["poi_id"] or any(selected[k] != point[k] for k in ("x", "y", "yaw"))
                        or selected["name"] != leg.custom_label or WaypointTask.parse(selected.get("arrival")) != leg.arrival):
                    raise RobotBackendError("MAP_CHANGED", "停靠点或到点任务已变更，请重新选择")
        else:
            if target == "charging_station":
                raise RobotBackendError("OPS_ONLY_POI", "充电桩仅限运维使用")
            native = self._map_workspace.get_poi_override(target, mid)
            if native and native.get("category") == "ops":
                raise RobotBackendError("OPS_ONLY_POI", "运维点位不能用于宾客带路")
            if target in data["disabled_pois"] or native and native["disabled"]:
                raise RobotBackendError("POI_DISABLED", "实际停靠点已停用或删除")
            if wid and (not native or native["id"] != wid):
                raise RobotBackendError("MAP_CHANGED", "点位绑定已变化，请重新选择")
            if native:
                wid = native["id"]
            if goal is None:
                # Coordinate-free unit simulations have no physical hotel bindings.
                if not self.state.mock or self._bindings or data["controller_unconfirmed"]:
                    raise RobotBackendError("POI_UNBOUND", "未绑定可核实的实际停靠点")
                return _RoutePlan(goal, mid, revision, wid)
            point = goal.get("target") or {}
            if "target_id" in payload:
                if (not native or type(payload["target_id"]) is not int or payload["target_id"] != native["native_id"]
                        or payload["target_id"] != point.get("id") or "pose" in payload):
                    raise RobotBackendError("INVALID_BINDING", "原图站位与导航指令不符")
                original = self._map_workspace.original_waypoint(mid, wid)
                if native["overridden"] and any(original[k] != native[k] for k in ("x", "y", "yaw")):
                    if target in ("hecheng", "restroom", "elevator"):
                        raise RobotBackendError("INVALID_BINDING", "现场标定站位已变更，禁止派发")
                    goal = self._build_pose_goal(native["x"], native["y"], native["yaw"], map_id=mid, source="map_override")
                point = native
            elif not (isinstance(payload.get("pose"), dict) and payload["pose"].get("position") == {
                    "x": point.get("x"), "y": point.get("y")} and payload["pose"].get("angle") == point.get("yaw")):
                raise RobotBackendError("INVALID_BINDING", "无法核实实际导航坐标")
            elif native and (any(type(point.get(k)) not in (float, int) or not math.isfinite(point[k])
                                 for k in ("x", "y", "yaw"))
                             or any(abs(point[k] - native[k]) > 0.000501 for k in ("x", "y"))
                             or abs(math.remainder(point["yaw"] - native["yaw"], math.tau)) > 0.000051):
                raise RobotBackendError("INVALID_BINDING", "原图站位与标定导航坐标不符")
        if not all(type(point.get(k)) in (int, float) and math.isfinite(point[k]) for k in ("x", "y", "yaw")):
            raise RobotBackendError("INVALID_BINDING", "实际停靠点缺少有效坐标或朝向")
        if leg.confirmed_target is not None and leg.confirmed_target != (point["x"], point["y"], point["yaw"]):
            raise RobotBackendError("MAP_CHANGED", "暂停期间停靠点已移动，请重新选择")
        check = self._map_workspace.validate_point(point["x"], point["y"], yaw=point["yaw"],
                                                   robot_pose=sample["pose"], map_id=mid)
        if not check["allowed"]:
            raise RobotBackendError(check["code"], check["reason"])
        if self._map_workspace.revision(mid) != revision:
            raise RobotBackendError("MAP_CHANGED", "发车前地图已更新，请重新确认")
        return _RoutePlan(goal, mid, revision, wid, (point["x"], point["y"], point["yaw"]))

    def _build_pose_goal(self, x: float, y: float, yaw: float, *, map_id: str | None = None, source: str = "map_pose") -> dict[str, Any]:
        mid = str(map_id or self._binding_map_id or "mock-hotel-1f")
        return {
            "map_id": mid,
            "floor": "1F",
            "target": {"source": source, "x": round(float(x), 3), "y": round(float(y), 3), "yaw": round(float(yaw), 4)},
            "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D",
            "payload": {
                "map_id": mid,
                "pose": {"position": {"x": round(float(x), 3), "y": round(float(y), 3)}, "angle": round(float(yaw), 4)},
                "ackerman_mode": False,
            },
        }

    def _destination_patch(self, leg: _RouteLeg) -> dict[str, Any]:
        """Replace all fields that describe a route, including co-located and multi-stop destinations."""
        patch: dict[str, Any] = {
            "poi_id": leg.poi_id, "target_poi": self._target_poi_for_id(leg.poi_id),
            "lang": leg.lang, "paused_returning": leg.returning, "auto_return": leg.auto_return,
            "mode": "tour" if leg.stops else None, "tour_stops": list(leg.stops) if leg.stops else None,
            "tour_index": leg.index if leg.stops else None, "total_stops": len(leg.stops) if leg.stops else None,
            "dining_id": leg.dining.key if leg.dining else None,
            "dining_name": leg.dining.name if leg.dining else None,
            "dining_floor": leg.dining.floor if leg.dining else None,
            "custom_label": leg.custom_label, "waypoint_id": leg.waypoint_id or None,
            "target_x": leg.custom_goal["target"]["x"] if leg.custom_goal else None,
            "target_y": leg.custom_goal["target"]["y"] if leg.custom_goal else None,
            "target_yaw": leg.custom_goal["target"]["yaw"] if leg.custom_goal else None,
            "arrival_task": None, "lift_guidance": None,
        }
        return patch

    def _lift_guidance(self, leg: _RouteLeg) -> dict[str, Any] | None:
        """Describe the confirmed corridor route without inferring a floor from the physical POI."""
        if (leg.stops or leg.custom_label or leg.poi_id not in ("elevator", "restaurant")
                or self._target_poi_for_id(leg.poi_id) != "elevator"
                or (leg.dining and leg.dining.floor <= 1)):
            return None
        return {
            "destination": leg.dining.key if leg.dining else leg.poi_id,
            "lang": leg.lang if leg.lang in ("zh", "en", "ja", "ko") else "zh",
            "auto_return": leg.auto_return, "arrived": False,
            "speech": "pending", "gesture": "pending" if self.arrival_gesture_enabled else "disabled",
        }

    def _coordinate_leg(self, x: float, y: float, yaw: float, *, label: str, waypoint_id: str,
                        lang: str, auto_return: bool, map_id: str, map_revision: str,
                        sample: dict[str, Any]) -> _RouteLeg:
        if not all(math.isfinite(v) for v in (x, y, yaw)):
            raise RobotBackendError("INVALID_COORD", "坐标或朝向无效")
        arrival = None
        if self._map_workspace is not None:
            if (waypoint_id or not self.state.mock) and (not map_id or not map_revision):
                raise RobotBackendError("MAP_CHANGED", "缺少地图编号或版本，请刷新后重新选点")
            data = self._route_map(sample, map_id, map_revision)
            map_id, map_revision = data["map_id"], data["map_revision"]
            if waypoint_id:
                point = self._selected_point(data, waypoint_id)
                if (round(x, 3), round(y, 3), round(yaw, 4)) != (point["x"], point["y"], point["yaw"]):
                    raise RobotBackendError("MAP_CHANGED", "目标坐标或朝向已更新，请重新选择")
                if point["source"] == "builtin" and point["poi_id"]:
                    leg = self._guest_leg(point["poi_id"], lang, None, None)
                    if isinstance(leg, dict):
                        raise RobotBackendError(leg["error"], leg["detail"])
                    return replace(leg, waypoint_id=waypoint_id, map_id=map_id, map_revision=map_revision)
                label = point["name"]
                arrival = WaypointTask.parse(point.get("arrival"))
        clean_label = public_text(label, limit=48) or "地图选点"
        goal = self._build_pose_goal(x, y, yaw, map_id=map_id)
        return _RouteLeg(f"pose:{waypoint_id}" if waypoint_id else "pose:free", lang, auto_return,
                         custom_goal=goal, custom_label=clean_label, waypoint_id=waypoint_id,
                         map_id=map_id, map_revision=map_revision, arrival=arrival)

    def goto_pose(
        self, x: float, y: float, yaw: float = 0.0, *, label: str = "", waypoint_id: str = "",
        lang: str = "zh", priority: TaskPriority | int = TaskPriority.NAV, auto_return: bool = False,
        expected_revision: str | None = None, map_id: str = "", map_revision: str = "",
        hold_id: str = "",
    ) -> dict[str, Any]:
        """Only a server-resolved, bound map point can start a hotel workflow."""
        with self._nav_lock:
            generation = self._stop_generation
            safety_epoch = self.state.safety_epoch
            if expected_revision is not None and expected_revision != self.motion_revision:
                return self._stale_request()
            if self._guest_wait is not None and not hold_id:
                return self._wait_denied_locked(self._guest_wait)
        try:
            sample = self.backend.telemetry() if hold_id else self._check_departure()
            leg = self._coordinate_leg(x, y, yaw, label=label, waypoint_id=waypoint_id, lang=lang,
                                       auto_return=auto_return, map_id=map_id, map_revision=map_revision, sample=sample)
            self._route_plan(leg, sample)
        except (SafetyDenied, RobotBackendError) as exc:
            return {"ok": False, "error": exc.code, "detail": str(exc)}
        except ValueError as exc:
            return {"ok": False, "error": "INVALID_WAYPOINT", "detail": str(exc)}
        except Exception:
            logger.exception("map_pose_preflight_failed")
            return {"ok": False, "error": "MAP_UNAVAILABLE", "detail": "无法核实当前地图和机器人定位"}
        if hold_id:
            return self._resume_wait(hold_id, session_id=None, expected_revision=expected_revision, destination=leg)
        if leg.custom_goal is None:
            return self.goto_poi(leg.poi_id, lang=lang, priority=priority, expected_revision=expected_revision,
                                 map_id=leg.map_id, map_revision=leg.map_revision, waypoint_id=leg.waypoint_id)
        clean_label, poi_token = leg.custom_label, leg.poi_id
        nav_owner = f"nav:pose:{uuid4().hex[:8]}"
        if (self.state.safety_epoch != safety_epoch or generation != self._stop_generation
                or (expected_revision is not None and expected_revision != self.motion_revision)):
            return self._stale_request()

        pending_task = {
            "kind": "nav",
            "owner_id": nav_owner,
            "poi_id": poi_token,
            "target_poi": poi_token,
            "custom_label": clean_label,
            "target_x": round(float(x), 3),
            "target_y": round(float(y), 3),
            "target_yaw": round(float(yaw), 4),
            "waypoint_id": waypoint_id or None,
            "lang": lang,
            "phase": "STARTING",
        }
        acquired, blocking = self.state.acquire_task(
            pending_task,
            priority,
            owner_id=nav_owner,
            on_preempt=lambda reason: self._preempt_nav(nav_owner, reason),
            reason="preempted_by_goto_pose",
            allow_same_priority_if=self._is_yieldable_nav_task,
            expected_revision=expected_revision,
            expected_safety_epoch=safety_epoch,
        )
        if not acquired:
            return self._busy_response(blocking)

        result = self._start_route(nav_owner, leg, generation=generation, safety_epoch=safety_epoch)
        if result.get("ok"):
            if waypoint_id:
                self.state.record_dispatch(waypoint_id, map_id=leg.map_id)
            result["custom_label"] = clean_label
            result["target_x"] = round(float(x), 3)
            result["target_y"] = round(float(y), 3)
        return result

    def goto_poi(
        self,
        poi_id: str,
        *,
        lang: str = "zh",
        priority: TaskPriority | int = TaskPriority.NAV,
        owner_id: str | None = None,
        auto_return: bool | None = None,
        dining_id: str | None = None,
        expected_revision: str | None = None,
        voice_session: str | None = None,
        escort_to_origin: bool = False,
        map_id: str = "", map_revision: str = "", waypoint_id: str = "", hold_id: str = "",
        kiosk_return: Callable[[], bool] | None = None,
    ) -> dict[str, Any]:
        with self._nav_lock:
            generation = self._stop_generation
            safety_epoch = self.state.safety_epoch
            if expected_revision is not None and expected_revision != self.motion_revision:
                return self._stale_request()
            if self._guest_wait is not None and not hold_id:
                return self._wait_denied_locked(self._guest_wait)
        leg = self._guest_leg(poi_id, lang, dining_id, auto_return, escort_to_origin=escort_to_origin)
        if isinstance(leg, dict):
            return leg
        if poi_id == "self_checkin":
            leg = replace(leg, voice_session=voice_session)
        if kiosk_return is not None:
            if not leg.returning or hold_id or not expected_revision or not callable(kiosk_return) or not kiosk_return():
                return self._stale_request()
            leg = replace(leg, kiosk_return=kiosk_return)
        poi = self._pois[poi_id]
        target_poi = str(poi.get("colocated_with") or poi_id)
        leg = replace(leg, map_id=map_id, map_revision=map_revision, waypoint_id=waypoint_id)
        if hold_id:
            return self._resume_wait(hold_id, session_id=None, expected_revision=expected_revision, destination=leg)
        if self._map_workspace is not None:
            try:
                self._route_plan(leg, self.backend.telemetry())
            except RobotBackendError as exc:
                return {"ok": False, "error": exc.code, "detail": exc.detail}
            except Exception:
                logger.exception("map_route_preflight_failed")
                return {"ok": False, "error": "MAP_UNAVAILABLE", "detail": "无法核实实际停靠点"}
        dining = leg.dining
        directions = {}
        if dining:
            directions = {"dining_id": dining.key, "dining_name": dining.name, "dining_floor": dining.floor}

        # Short-circuit: already arrived at the same (or colocated) POI during DWELLING / WAITING_CONVERSATION,
        # or already actively returning to welcome_origin.
        active_now = self.state.get_active_task()
        if kiosk_return and active_now:
            return self._stale_request()
        if isinstance(active_now, dict) and active_now.get("kind") == "nav":
            active_phase = str(active_now.get("phase") or "").upper()
            active_target = str(active_now.get("target_poi") or active_now.get("poi_id") or "")
            is_short_circuit = (
                (active_phase in ("DWELLING", "WAITING_CONVERSATION") and active_target == target_poi)
                or (leg.returning and (active_phase == "RETURNING_ORIGIN" or self.navigation_mode() == "returning"))
            )
            if is_short_circuit:
                if self.state.motion_paused:
                    return {"ok": False, "error": "MOTION_PAUSED", "detail": self.state.motion_pause_reason or "移动已暂停"}
                if self.state.privacy_session_id:
                    return {"ok": False, "error": "CHECKIN_PRIVACY", "detail": "核验静候中，暂不响应移动指令"}
                if self.state.checkin_waiting and not kiosk_return:
                    return {"ok": False, "error": "TASK_BUSY", "detail": "自助入住静候中，请先结束陪护"}
                if self._map_workspace is None:
                    try:
                        self._check_telemetry(self.backend.telemetry())
                    except (SafetyDenied, RobotBackendError) as exc:
                        return {"ok": False, "error": exc.code, "detail": exc.detail}
            if active_phase in ("DWELLING", "WAITING_CONVERSATION") and active_target == target_poi:
                self.note_chat_activity(is_farewell=False)
                mcap_path = ARRIVAL_GESTURE_BY_POI.get(poi_id) if self.arrival_gesture_enabled else None
                with self._nav_lock:
                    route = self._nav_stop_event
                    replay = (mcap_path and not self._arrival_gesture_active and self._arrival_inflight is None
                              and route is not None and not route.is_set() and self._nav_submitting is None
                              and self._nav_owner_id == active_now.get("owner_id") and not self._nav_in_motion)
                    if replay:
                        self._arrival_inflight = route
                if replay:
                    def _replay_pointing(path: str = mcap_path) -> None:
                        try:
                            res_g = self.play_arrival_mcap(path, stop_event=route)
                            if res_g.get("ok") or _playback_uncertain(res_g):
                                with self._nav_lock:
                                    if self._nav_stop_event is route:
                                        self._arrival_gesture_active = True
                        except Exception:
                            logger.exception("arrival_replay_failed poi=%s", poi_id)
                            with self._nav_lock:
                                if self._nav_stop_event is route:
                                    self._arrival_gesture_active = True
                        finally:
                            self._retire_arrival(route)

                    try:
                        threading.Thread(
                            target=_replay_pointing,
                            name=f"hotel-already-here-mcap-{poi_id}",
                            daemon=True,
                        ).start()
                    except RuntimeError:
                        logger.exception("arrival_replay_start_failed")
                        self._retire_arrival(route)
                return {
                    "ok": True,
                    "already_here": True,
                    "poi_id": poi_id,
                    "target_poi": target_poi,
                    **directions,
                    "lang": lang,
                    "phase": active_phase,
                }
            if leg.returning and (
                active_phase == "RETURNING_ORIGIN" or self.navigation_mode() == "returning"
            ):
                return {
                    "ok": True,
                    "already_returning": True,
                    "poi_id": "welcome_origin",
                    "target_poi": "welcome_origin",
                    "task_id": active_now.get("task_id"),
                    "lang": lang,
                    "phase": "RETURNING_ORIGIN",
                }

        try:
            self._check_departure()
        except SafetyDenied as exc:
            logger.warning("goto_denied poi=%s code=%s msg=%s", poi_id, exc.code, exc.message)
            if exc.code == "CLEARANCE_BLOCKED":
                self._safe_head_screen(
                    "hotel_banner_clearance_warn",
                    layer=HeadScreenPriority.SAFETY,
                    source="safety_clearance",
                    ttl_sec=6.0,
                )
            self.state.publish_event("safety", "goto_denied", {"poi_id": poi_id, "code": exc.code, "message": exc.message})
            return {"ok": False, "error": exc.code, "detail": exc.message}
        except RobotBackendError as exc:
            logger.error("goto_telemetry_failed poi=%s code=%s detail=%s", poi_id, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        nav_owner = owner_id or f"nav:{poi_id}:{uuid4().hex[:8]}"
        if (self.state.safety_epoch != safety_epoch or generation != self._stop_generation
                or (expected_revision is not None and expected_revision != self.motion_revision)):
            return self._stale_request()
        pending_task = {
            "kind": "nav",
            "owner_id": nav_owner,
            "poi_id": poi_id,
            "target_poi": target_poi,
            "lang": lang,
            "phase": "STARTING",
            **directions,
        }
        acquired, blocking = self.state.acquire_task(
            pending_task,
            priority,
            owner_id=nav_owner,
            on_preempt=lambda reason: self._preempt_nav(nav_owner, reason),
            reason=f"preempted_by_goto_{poi_id}",
            allow_same_priority_if=self._is_yieldable_nav_task,
            only_if_idle=kiosk_return is not None,
            expected_revision=expected_revision,
            expected_safety_epoch=safety_epoch,
        )
        if not acquired:
            return self._busy_response(blocking)

        result = self._start_route(nav_owner, leg, generation=generation, safety_epoch=safety_epoch)
        if result.get("ok"):
            self.state.record_dispatch(leg.dining.key if leg.dining else leg.poi_id)
        return result

    def start_lobby_tour(
        self,
        poi_ids: list[str] | tuple[str, ...],
        *,
        lang: str = "zh",
        priority: TaskPriority | int = TaskPriority.NAV,
        owner_id: str | None = None,
        auto_return: bool | None = None,
        expected_revision: str | None = None,
    ) -> dict[str, Any]:
        """Execute a sequential multi-point 1F lobby tour with per-stop arrival & safety gates."""
        with self._nav_lock:
            generation = self._stop_generation
            safety_epoch = self.state.safety_epoch
            if expected_revision is not None and expected_revision != self.motion_revision:
                return self._stale_request()
        if not isinstance(poi_ids, (list, tuple)) or not poi_ids:
            return {"ok": False, "error": "INVALID_TOUR", "detail": "导览点位列表不能为空"}

        raw_ids = [p.strip() for p in poi_ids if isinstance(p, str) and p.strip()]
        if len(raw_ids) != len(poi_ids):
            return {"ok": False, "error": "INVALID_TOUR", "detail": "导览点位列表包含无效点位"}

        for pid in raw_ids:
            if pid not in self._pois:
                return {"ok": False, "error": "UNKNOWN_POI", "detail": f"未知点位: {pid}"}
            if pid == "charging_station":
                return {"ok": False, "error": "OPS_ONLY_POI", "detail": "充电桩仅限运维控制，不对客导览"}

        # Collapse consecutive colocated stops with identical physical target_poi.
        stops: list[str] = []
        last_target: str | None = None
        for pid in raw_ids:
            target = str(self._pois[pid].get("colocated_with") or pid)
            if target == last_target:
                # Keep the onward directions when two requests share a stop.
                if pid in ("restaurant", "niandai"):
                    stops[-1] = pid
                continue
            stops.append(pid)
            last_target = target

        if len(stops) == 1:
            return self.goto_poi(
                stops[0],
                lang=lang,
                priority=priority,
                owner_id=owner_id,
                auto_return=auto_return,
                expected_revision=expected_revision,
            )

        try:
            sample = self._check_departure()
            if self._map_workspace is not None:
                for pid in stops:
                    self._route_plan(_RouteLeg(pid, lang, False), sample)
        except SafetyDenied as exc:
            logger.warning("tour_denied pois=%s code=%s msg=%s", stops, exc.code, exc.message)
            if exc.code == "CLEARANCE_BLOCKED":
                self._safe_head_screen(
                    "hotel_banner_clearance_warn",
                    layer=HeadScreenPriority.SAFETY,
                    source="safety_clearance",
                    ttl_sec=6.0,
                )
            self.state.publish_event("safety", "goto_denied", {"poi_id": stops[0], "code": exc.code, "message": exc.message})
            return {"ok": False, "error": exc.code, "detail": exc.message}
        except RobotBackendError as exc:
            logger.error("tour_telemetry_failed pois=%s code=%s detail=%s", stops, exc.code, exc.detail)
            return {"ok": False, "error": exc.code, "detail": exc.detail}

        first_poi = stops[0]
        if (self.state.safety_epoch != safety_epoch or generation != self._stop_generation
                or (expected_revision is not None and expected_revision != self.motion_revision)):
            return self._stale_request()
        first_target = str(self._pois[first_poi].get("colocated_with") or first_poi)
        tour_owner = owner_id or f"tour:{first_poi}:{uuid4().hex[:8]}"
        pending_task = {
            "kind": "nav",
            "mode": "tour",
            "owner_id": tour_owner,
            "poi_id": first_poi,
            "target_poi": first_target,
            "tour_stops": list(stops),
            "tour_index": 0,
            "total_stops": len(stops),
            "lang": lang,
            "phase": "STARTING",
        }
        acquired, blocking = self.state.acquire_task(
            pending_task,
            priority,
            owner_id=tour_owner,
            on_preempt=lambda reason: self._preempt_nav(tour_owner, reason),
            reason=f"preempted_by_tour_{first_poi}",
            allow_same_priority_if=self._is_yieldable_nav_task,
            expected_revision=expected_revision,
            expected_safety_epoch=safety_epoch,
        )
        if not acquired:
            return self._busy_response(blocking)

        leg = _RouteLeg(first_poi, lang, self.auto_return_origin if auto_return is None else bool(auto_return),
                        stops=tuple(stops))
        return self._start_route(tour_owner, leg, generation=generation, safety_epoch=safety_epoch)

    def _start_route(
        self, owner: str, leg: _RouteLeg, *, resume: _GuestWait | None = None, generation: int | None = None,
        safety_epoch: int | None = None,
    ) -> dict[str, Any]:
        stop = threading.Event()
        try:
            tid = self._send_leg(owner, leg, stop, first=True, resume=resume, generation=generation,
                                 safety_epoch=safety_epoch)
        except RobotBackendError as exc:
            logger.warning("nav_start_failed poi=%s code=%s detail=%s", leg.poi_id, exc.code, exc.detail)
            result = {"ok": False, "error": exc.code, "detail": exc.detail}
            if resume:
                with self._nav_lock:
                    wait = self._guest_wait
                    if wait is not None and wait.owner == owner:
                        result.update(route_retained=True, phase=wait.phase, **self._authority_locked(wait))
                        if wait.phase == "STOP_UNCONFIRMED":
                            result.update(resume_stage="unconfirmed", stop_unconfirmed=True)
                        elif wait is resume:
                            result.update(resume_stage="rejected")
                        else:
                            result.update(resume_stage="taken_over" if wait.takeover else "changed")
                    else:
                        result.update(route_retained=False, resume_stage="ended")
            elif not stop.is_set():
                self.state.release_task(owner, unless_stopped=stop)
            return result
        active = self.state.get_active_task() or {}
        if active.get("owner_id") != owner or stop.is_set():
            return {"ok": False, "error": "NAV_CHANGED", "detail": "带路已中断",
                    **({"resume_stage": "changed" if active.get("owner_id") == owner else "ended"} if resume else {})}
        if self.auto_monitor:
            if leg.stops:
                target = self._monitor_tour_worker
                args = (owner, tid, leg.stops, leg.lang, leg.auto_return, stop, leg.index)
            else:
                target = self._monitor_nav_worker
                args = (owner, tid, leg, stop)
            try:
                monitor = threading.Thread(target=target, args=args, name=f"hotel-nav-{tid}", daemon=True)
                with self._nav_lock:
                    if self._closing or self._nav_stop_event is not stop or stop.is_set():
                        return self._stale_request()
                    monitor.start()
                    self._nav_monitor_thread = monitor
            except Exception:
                logger.exception("nav_monitor_start_failed task_id=%s", tid)
                brake = self._request_stop(session_id=None, reason="monitor_failed", owner_id=owner,
                                           end=True, emergency=True, expected_leg=stop)
                if not brake.get("ok"):
                    return brake
                return {"ok": False, "error": "MONITOR_FAILED", "stopped": True,
                        "detail": "导航监控未能启动，已确认停车"}
        if resume:
            event = "guest_redirected" if leg is not resume.leg else "guest_resumed"
            try:
                self.state.publish_event("nav", event, {"task_id": tid, "poi_id": leg.poi_id,
                                                        "dining_name": leg.dining.name if leg.dining else None})
            except Exception:
                logger.exception("nav_resume_notification_failed task_id=%s", tid)
        # The active task uses nulls to clear the previous venue on redirects.
        # A plain POI receipt must omit them so callers can fall back to poi_id.
        fields = ("owner_id", "kind", "priority", "mode", "poi_id", "target_poi", "lang", "phase")
        if active.get("dining_id"):
            fields += ("dining_id", "dining_name", "dining_floor")
        result = {k: active[k] for k in fields if k in active}
        if leg.stops:
            result["poi_ids"] = list(leg.stops)
        return {"ok": True, "task_id": tid, **result}
