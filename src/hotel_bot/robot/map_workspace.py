"""1F Lobby SLAM map workspace, safety validator, override layer & topology exporter.

Read-only map discovery order:
  1. Live HDU map dir, locally or via the read-only bridge map endpoint
  2. Local backup bundle: runtime/hotel_map_backups/<match>/map_files.tar.gz
  3. Clean synthetic fallback grid (isolated CI / unit test environments)

Agibot occupancy_map.png color convention (verified against nanhu_hotel 1798522500001):
  - YAML `free_space` and `obstacle` are stored as BGR; PIL reads RGB.
  - White (255, 255, 255) is UNKNOWN (unmapped exterior), NOT free space!
  - World-to-pixel: u = (x - origin_x) / resolution, v = (origin_y - y) / resolution
"""

from __future__ import annotations

import base64
import io
import inspect
import json
import logging
import math
import re
import tarfile
import threading
import time
import urllib.request
from collections import deque
from dataclasses import dataclass
from functools import wraps
from pathlib import Path
from typing import Any, Callable
from uuid import uuid4

import yaml
from PIL import Image, ImageDraw

from hotel_bot.db import Database
from .waypoint_tasks import WaypointTask, public_text

logger = logging.getLogger("hotel_bot.map_workspace")

LIVE_MAP_ROOT = Path("/agibot/data/var/MapManagerModule")
DEFAULT_MAPPING_RPC_URL = "http://10.42.10.11:50807/rpc/aimdk.protocol.MappingService/GetResourceMaps"
SAFETY_MARGIN_OBSTACLE_M = 0.35
SAFETY_MARGIN_WALL_M = 0.35
SAFETY_MARGIN_FORBIDDEN_M = 0.25
DOWNSAMPLE_FACTOR = 4
_MAP_ID = re.compile(r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,95}")
_MAP_LIST_LIMIT = 2 * 1024 * 1024  # Same limit as GetResourceMaps in the HDU bridge.
MAX_MAP_PNG_BYTES = 8 * 1024 * 1024
MAX_MAP_YAML_BYTES = 64 * 1024
MAX_TOPOLOGY_BYTES = 2 * 1024 * 1024
MAX_MAP_PIXELS = 16_000_000
MIN_MAP_RESOLUTION = 0.005
MAX_INFLATE_CELLS = 200
_DISCOVERY_RETRY_COOLDOWN_SEC = 2.0


def _read_bounded_stream(stream: Any, limit: int, label: str) -> bytes:
    data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError(f"{label}超过读取上限")
    return data


def _read_bounded_file(path: Path, limit: int, label: str) -> bytes:
    if path.stat().st_size > limit:
        raise ValueError(f"{label}超过读取上限")
    with path.open("rb") as fh:
        return _read_bounded_stream(fh, limit, label)
_FIXED_STOPS = frozenset(("hecheng", "restroom", "elevator"))
_DOCK_NAME = re.compile(r"充电(?:桩|点|座|站)|回充|充电$|(?:^|\b)(?:recharge|charger|charging[ _-]*(?:dock|station)|dock)(?:\b|$)", re.I)


def _native_id(value: Any) -> int:
    """Map protobuf JSON may encode numeric identifiers as decimal strings."""
    if type(value) is int and value >= 0:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value):
        return int(value)
    raise ValueError("原图点位或边界编号无效")


def _edit(method: Callable[..., Any]) -> Callable[..., Any]:
    """Compare and write under one lock. Never call the brake handler with the map locked."""
    signature = inspect.signature(method)

    @wraps(method)
    def apply(self: MapWorkspaceService, *args: Any, expected_revision: str | None = None, **kwargs: Any) -> Any:
        call = signature.bind(self, *args, **kwargs)
        loaded = self._ensure_map(call.arguments.get("map_id"))
        call.arguments["map_id"] = loaded.map_id
        if loaded.source == "fallback" and (not self.simulation or loaded.map_id != self.active_map_id):
            raise ValueError("所选地图没有可用底图，请重新读取机器人地图")
        with self._lock:
            self._check_source(loaded, expected_revision)
            result = method(*call.args, **call.kwargs)
            self._revisions[loaded.map_id] = uuid4().hex
        if self.on_change:
            self.on_change(loaded.map_id, method.__name__, result.get("id", ""))
        return self.get_workspace(loaded.map_id) if method.__name__ == "reset_defaults" else result
    return apply


def _bgr_to_rgb(val: Any) -> tuple[int, int, int] | None:
    if isinstance(val, (list, tuple)) and len(val) == 3:
        try:
            b, g, r = int(val[0]), int(val[1]), int(val[2])
            return (r, g, b)
        except (TypeError, ValueError):
            return None
    return None


def _point_to_segment_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    len_sq = dx * dx + dy * dy
    if len_sq <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / len_sq))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def _point_in_polygon(px: float, py: float, pts: list[dict[str, float]]) -> bool:
    if len(pts) < 3:
        return False
    inside = False
    n = len(pts)
    j = n - 1
    for i in range(n):
        xi, yi = pts[i]["x"], pts[i]["y"]
        xj, yj = pts[j]["x"], pts[j]["y"]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _polygon_edge_dist(px: float, py: float, pts: list[dict[str, float]]) -> float:
    if not pts:
        return float("inf")
    if len(pts) == 1:
        return math.hypot(px - pts[0]["x"], py - pts[0]["y"])
    min_d = float("inf")
    n = len(pts)
    for i in range(n):
        p1, p2 = pts[i], pts[(i + 1) % n]
        d = _point_to_segment_dist(px, py, p1["x"], p1["y"], p2["x"], p2["y"])
        if d < min_d:
            min_d = d
    return min_d


def _polyline_dist(px: float, py: float, pts: list[dict[str, float]]) -> float:
    if not pts:
        return float("inf")
    if len(pts) == 1:
        return math.hypot(px - pts[0]["x"], py - pts[0]["y"])
    min_d = float("inf")
    for i in range(len(pts) - 1):
        p1, p2 = pts[i], pts[i + 1]
        d = _point_to_segment_dist(px, py, p1["x"], p1["y"], p2["x"], p2["y"])
        if d < min_d:
            min_d = d
    return min_d


def _simplify_path(pts: list[dict[str, float]]) -> list[dict[str, float]]:
    if len(pts) <= 2:
        return pts
    out = [pts[0]]
    for i in range(1, len(pts) - 1):
        prev = out[-1]
        curr = pts[i]
        nxt = pts[i + 1]
        d = _point_to_segment_dist(curr["x"], curr["y"], prev["x"], prev["y"], nxt["x"], nxt["y"])
        # Only coalesce collinear steps. Accumulated local tolerances can cut across a wall.
        if d > 1e-9:
            out.append(curr)
    out.append(pts[-1])
    return out


def _validate_shape(kind: str, pts: list[dict[str, float]]) -> None:
    xy = [(p["x"], p["y"]) for p in pts]
    if (len(xy) < (2 if kind == "wall" else 3) or len(xy) > 200 or len(set(xy)) != len(xy)
            or not all(math.isfinite(v) and abs(v) <= 100000 for pair in xy for v in pair)):
        raise ValueError("请在地图上选择足够且不重复的有效顶点")
    if kind == "wall":
        return
    edges = list(zip(xy, xy[1:] + xy[:1]))
    if abs(sum(x * v - y * u for (x, y), (u, v) in edges)) < 1e-6:
        raise ValueError("禁行区需要围成有效面积")

    def cross(a, b, c):
        return (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])

    for i, (a, b) in enumerate(edges):
        for c, d in edges[i + 2:]:
            if a == d or any(max(a[k], b[k]) < min(c[k], d[k]) or max(c[k], d[k]) < min(a[k], b[k])
                             for k in (0, 1)):
                continue
            if cross(a, b, c) * cross(a, b, d) <= 0 and cross(c, d, a) * cross(c, d, b) <= 0:
                raise ValueError("禁行区边线不能交叉")


def _color_match(rgb: tuple[int, int, int], target: tuple[int, int, int], tol: int = 12) -> bool:
    return abs(rgb[0] - target[0]) <= tol and abs(rgb[1] - target[1]) <= tol and abs(rgb[2] - target[2]) <= tol


@dataclass
class _LoadedMap:
    map_id: str
    map_name: str
    source: str  # "live_hdu" | "backup_bundle" | "fallback"
    width: int
    height: int
    resolution: float
    origin_x: float
    origin_y: float
    png_bytes: bytes
    content_bounds: dict[str, int]
    # Full-resolution pixel classification: 0=unknown, 1=free, 2=obstacle
    cell_class: bytearray
    # Downsampled base walkability (respects static obstacle/unknown margin)
    grid_w: int
    grid_h: int
    grid_step: int
    base_walkable: list[bytearray]
    builtin_waypoints: list[dict[str, Any]]
    builtin_zones: list[dict[str, Any]]
    rotate_angle: float
    raw_topo_meta: dict[str, Any]

    def world_to_pixel(self, x: float, y: float) -> tuple[float, float]:
        u = (x - self.origin_x) / self.resolution
        v = (self.origin_y - y) / self.resolution
        return u, v

    def pixel_to_world(self, u: float, v: float) -> tuple[float, float]:
        x = self.origin_x + u * self.resolution
        y = self.origin_y - v * self.resolution
        return x, y

    def pixel_class(self, u: int, v: int) -> int:
        if u < 0 or v < 0 or u >= self.width or v >= self.height:
            return 0
        return self.cell_class[v * self.width + u]


class MapWorkspaceService:
    """Thread-safe service providing map assets, point safety checks, overrides & topology export."""

    def __init__(
        self,
        *,
        db: Database,
        bindings_path: str | Path = "",
        root_dir: str | Path | None = None,
        backup_root: str | Path | None = None,
        live_root: str | Path = LIVE_MAP_ROOT,
        preferred_map_id: str = "",
        live_map_id_provider: Callable[[], str | None] | None = None,
        bridge_reader: Callable[[str], dict[str, Any]] | None = None,
        mapping_rpc_url: str = DEFAULT_MAPPING_RPC_URL,
        simulation: bool = True,
    ) -> None:
        self.db = db
        self.root_dir = Path(root_dir) if root_dir else Path(__file__).resolve().parents[3]
        self.bindings_path = Path(bindings_path) if bindings_path else (self.root_dir / "runtime" / "bindings-hotel.json")
        self.backup_root = Path(backup_root) if backup_root else (self.root_dir / "runtime" / "hotel_map_backups")
        self.live_root = Path(live_root)
        self._preferred_map_id = str(preferred_map_id or "").strip()
        self._live_map_id_provider = live_map_id_provider
        self._mapping_rpc_url = str(mapping_rpc_url or "").strip()
        self.simulation = simulation
        self._bridge_reader = bridge_reader if not simulation and not self.live_root.is_dir() else None
        self.on_change: Callable[[str, str, str], None] | None = None
        self._revisions: dict[str, str] = {}
        self._lock = threading.RLock()
        self._cache: dict[str, _LoadedMap] = {}
        self._source_stamps: dict[str, tuple[Any, ...]] = {}
        self._source_epoch = 0
        self._discovered = False
        self._discovery_failed_at = -float("inf")
        self._discovery_lock = threading.Lock()
        self._map_resources: dict[str, dict[str, Any]] = {}
        self._bindings_cache: dict[str, Any] = {}
        self._load_bindings()

    def _load_bindings(self) -> None:
        if not self.bindings_path.is_file():
            self._bindings_cache = {}
            return
        try:
            raw = json.loads(self.bindings_path.read_text(encoding="utf-8"))
            raw = raw if isinstance(raw, dict) else {}
            # Keep the V1 `goals` form supported by RobotService. Point numbers
            # are local to one map, so never infer a map from a single sample.
            entries = raw.get("pois") if isinstance(raw.get("pois"), dict) else raw.get("goals")
            entries = entries if isinstance(entries, dict) else {}
            mid = str(raw.get("map_id") or "").strip()
            if not mid and entries:
                ids = {str(goal.get("map_id") or "").strip() if isinstance(goal, dict) else ""
                       for goal in entries.values()}
                if len(ids) == 1:
                    mid = ids.pop()
            pois = {}
            for key, goal in entries.items():
                if not mid or not isinstance(goal, dict) or str(goal.get("map_id", mid)) != mid:
                    continue
                payload = goal.get("payload")
                if isinstance(payload, dict) and str(payload.get("map_id", mid)) != mid:
                    continue
                pois[key] = {**goal, "map_id": mid}
            self._bindings_cache = {"map_id": mid, "pois": pois, "configured": bool(entries)}
        except (OSError, ValueError):
            logger.exception("map_bindings_read_failed")
            self._bindings_cache = {}

    def _resolve_live_map_id(self) -> str:
        if self._live_map_id_provider is None:
            return ""
        try:
            raw = self._live_map_id_provider()
            return str(raw or "").strip()
        except Exception:
            logger.exception("live_map_id_provider_failed")
            return ""

    @property
    def active_map_id(self) -> str:
        if self._preferred_map_id:
            return self._preferred_map_id
        live_id = self._resolve_live_map_id()
        if live_id:
            return live_id
        bid = str(self._bindings_cache.get("map_id") or "").strip()
        if bid:
            return bid
        loaded = self._ensure_map()
        return loaded.map_id

    def _binding_poi_by_point_id(self) -> dict[int, str]:
        mapping: dict[int, str] = {}
        pois = self._bindings_cache.get("pois") if isinstance(self._bindings_cache.get("pois"), dict) else {}
        # Prefer primary POI ids over colocated aliases (luggage -> front_desk, restaurant -> elevator)
        aliases = {"luggage", "restaurant", "niandai"}
        ordered = sorted(pois.items(), key=lambda kv: (kv[0] in aliases, kv[0]))
        for poi_id, entry in ordered:
            if not isinstance(entry, dict):
                continue
            target = entry.get("target") if isinstance(entry.get("target"), dict) else {}
            pid = target.get("id")
            if pid is not None:
                mapping.setdefault(_native_id(pid), str(poi_id))
        return mapping

    def _parse_topology(
        self,
        map_id: str,
        topology_info: str,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float, dict[str, Any]]:
        waypoints: list[dict[str, Any]] = []
        zones: list[dict[str, Any]] = []
        rotate_angle = 0.0
        raw_meta: dict[str, Any] = {}
        if not topology_info:
            return waypoints, zones, rotate_angle, raw_meta
        parsed = json.loads(topology_info)
        if not isinstance(parsed, list) or not parsed or not isinstance(parsed[0], dict):
            return waypoints, zones, rotate_angle, raw_meta
        if len(parsed) != 1:
            raise ValueError("原图包含多个拓扑图层，无法核实全部安全边界")
        topo_msg = parsed[0].get("topo_msg")
        if not isinstance(topo_msg, dict):
            return waypoints, zones, rotate_angle, raw_meta
        rotate_angle = float(topo_msg.get("rotate_angle") or 0.0)
        if not math.isfinite(rotate_angle):
            raise ValueError("原图旋转角度无效")
        for field in ("navi_points", "regions"):
            entries = topo_msg.get(field, [])
            # MappingService serializes an empty repeated field as null on
            # A3 Ultra. Do not coerce other falsey values into empty lists.
            if entries is None:
                entries = []
            if not isinstance(entries, list):
                raise ValueError("原图点位或边界列表格式无效")
            ids = [_native_id(entry.get("id") if isinstance(entry, dict) else None) for entry in entries]
            if len(set(ids)) != len(ids):
                raise ValueError("原图点位或边界编号缺失或重复")
        raw_meta = {"topology": parsed}
        # Native point numbers are local to a map. An identically numbered point
        # on another floor plan must never inherit the hotel's arrival workflow.
        hotel_map = str(self._bindings_cache.get("map_id") or "") == map_id
        pid_to_poi = self._binding_poi_by_point_id() if hotel_map else {}
        # The surveyed entrance is a pose goal, not a target_id. Keep its old
        # pt_N key so that existing edits and deletion tombstones still apply.
        elevator = (self._bindings_cache.get("pois") or {}).get("elevator") if hotel_map else None
        entrance = (elevator or {}).get("target") or {}
        match_entrance = (entrance.get("source") == "elevator_entrance"
                          and str(elevator.get("map_id")) == map_id)
        if match_entrance and sum(p.get("name") == "电梯" for p in (topo_msg.get("navi_points") or [])) > 1:
            raise ValueError("原图电梯站位不唯一，无法核实指引位置")
        for pt in topo_msg.get("navi_points") or []:
            if not isinstance(pt, dict):
                raise ValueError("原图导航点格式无效")
            pt_id = _native_id(pt.get("id"))
            pose_raw = pt.get("pose")
            try:
                pose = json.loads(pose_raw) if isinstance(pose_raw, str) else (pose_raw or {})
                x = float(pose["x"])
                y = float(pose["y"])
                yaw = float(pose.get("theta", pose.get("yaw", 0.0)))
            except (TypeError, ValueError, KeyError) as exc:
                raise ValueError("原图导航点缺少有效坐标") from exc
            if not all(math.isfinite(v) for v in (x, y, yaw)):
                raise ValueError("原图导航点坐标或朝向无效")
            poi_id = pid_to_poi.get(pt_id, "")
            wid = f"builtin:{poi_id}" if poi_id else f"builtin:pt_{pt_id}"
            aligned = True
            if match_entrance and pt.get("name") == "电梯":
                if poi_id and poi_id != "elevator":
                    raise ValueError("电梯标记与其他酒店点位编号冲突")
                poi_id = "elevator"
                aligned = (all(type(entrance.get(k)) in (float, int) and math.isfinite(entrance[k])
                               for k in ("x", "y", "yaw"))
                           and math.hypot(x - entrance["x"], y - entrance["y"]) <= 1e-6
                           and abs(math.remainder(yaw - entrance["yaw"], math.tau)) <= 1e-6)
            # A second map need not have hotel bindings. Keep the native dock
            # (type 2 on A3 Ultra) restricted even if it was renamed or moved
            # by a legacy override. Never infer a guest POI from the point name.
            dock = (poi_id == "charging_station" or str(pt.get("type")) == "2"
                    or _DOCK_NAME.search(str(pt.get("name") or "").strip()))
            category = "ops" if dock else "builtin"
            waypoints.append({
                "id": wid,
                "map_id": map_id,
                "source": "builtin",
                "poi_id": poi_id,
                "native_id": pt_id,
                "name": str(pt.get("name") or poi_id or f"点位 {pt_id}"),
                "x": round(x, 3),
                "y": round(y, 3),
                "yaw": round(yaw, 4),
                "category": category,
                "note": "原图自带导航点" if aligned else "原图电梯位置与标定站位不符，请现场核实",
                "enabled": aligned,
                "overridden": False,
            })

        for reg in topo_msg.get("regions") or []:
            if not isinstance(reg, dict):
                raise ValueError("原图安全边界格式无效")
            rid = _native_id(reg.get("id"))
            drawing_type = int(reg.get("drawing_type", 1))
            if drawing_type not in (1, 2):
                raise ValueError("原图包含无法识别的安全边界类型")
            # drawing_type == 1: closed forbidden polygon; drawing_type == 2: polyline virtual wall
            zone_type = "wall" if drawing_type == 2 else "forbidden"
            pts: list[dict[str, float]] = []
            for nb in reg.get("neighbors") or []:
                try:
                    coord = json.loads(nb) if isinstance(nb, str) else nb
                    pts.append({"x": round(float(coord["x"]), 3), "y": round(float(coord["y"]), 3)})
                except (TypeError, ValueError, KeyError) as exc:
                    raise ValueError("原图安全边界顶点无效") from exc
            if (len(pts) < (2 if zone_type == "wall" else 3)
                    or not all(math.isfinite(p[k]) for p in pts for k in ("x", "y"))):
                raise ValueError("原图安全边界不完整")
            zones.append({
                "id": f"builtin:region_{rid}",
                "map_id": map_id,
                "source": "builtin",
                "native_id": rid,
                "name": str(reg.get("name") or (f"虚拟墙 {rid}" if zone_type == "wall" else f"禁行区 {rid}")),
                "zone_type": zone_type,
                "points": pts,
                "enabled": True,
                "overridden": False,
            })
        return waypoints, zones, rotate_angle, raw_meta

    def _build_loaded_map(
        self,
        *,
        map_id: str,
        map_name: str,
        source: str,
        png_bytes: bytes,
        yaml_text: str,
        topology_info: str,
    ) -> _LoadedMap:
        if len(png_bytes) > MAX_MAP_PNG_BYTES:
            raise ValueError("地图底图超过读取上限")
        if len(yaml_text.encode("utf-8")) > MAX_MAP_YAML_BYTES:
            raise ValueError("地图配置超过读取上限")
        if len(topology_info.encode("utf-8")) > MAX_TOPOLOGY_BYTES:
            raise ValueError("地图拓扑超过读取上限")
        meta = yaml.safe_load(yaml_text) or {}
        with Image.open(io.BytesIO(png_bytes)) as opened:
            width, height = opened.size
            if width <= 0 or height <= 0 or width * height > MAX_MAP_PIXELS:
                raise ValueError("地图尺寸无效或超过限制")
            img = opened.convert("RGB")
        resolution = float(meta["resolution"])
        origin = meta["origin"]
        origin_x, origin_y = float(origin[0]), float(origin[1])
        if not (math.isfinite(resolution) and resolution >= MIN_MAP_RESOLUTION
                and math.isfinite(origin_x) and math.isfinite(origin_y)):
            raise ValueError("地图比例或原点无效")

        free_rgb = _bgr_to_rgb(meta.get("free_space"))
        obs_rgb = _bgr_to_rgb(meta.get("obstacle"))

        raw_pixels = img.tobytes()
        total = width * height
        cell_class = bytearray(total)
        min_u, min_v = width, height
        max_u, max_v = -1, -1

        for idx in range(total):
            off = idx * 3
            rgb = (raw_pixels[off], raw_pixels[off + 1], raw_pixels[off + 2])
            if free_rgb and obs_rgb:
                if _color_match(rgb, free_rgb):
                    cls = 1
                elif _color_match(rgb, obs_rgb):
                    cls = 2
                else:
                    cls = 0
            else:
                gray = (rgb[0] + rgb[1] + rgb[2]) / 3.0
                if gray >= 245:
                    cls = 0  # Treat pure white exterior conservatively as unknown
                elif gray >= 200:
                    cls = 1
                elif gray <= 180:
                    cls = 2
                else:
                    cls = 0
            cell_class[idx] = cls
            if cls != 0:
                u = idx % width
                v = idx // width
                if u < min_u:
                    min_u = u
                if u > max_u:
                    max_u = u
                if v < min_v:
                    min_v = v
                if v > max_v:
                    max_v = v

        if max_u < min_u or max_v < min_v:
            content_bounds = {"min_u": 0, "min_v": 0, "max_u": width, "max_v": height}
        else:
            pad_u = max(24, int((max_u - min_u) * 0.05))
            pad_v = max(24, int((max_v - min_v) * 0.05))
            content_bounds = {
                "min_u": max(0, min_u - pad_u),
                "min_v": max(0, min_v - pad_v),
                "max_u": min(width, max_u + pad_u),
                "max_v": min(height, max_v + pad_v),
            }

        step = DOWNSAMPLE_FACTOR
        grid_w = max(1, (width + step - 1) // step)
        grid_h = max(1, (height + step - 1) // step)
        # First pass: a coarse cell is free only if all sampled pixels inside it are free.
        raw_grid = [bytearray(grid_w) for _ in range(grid_h)]
        for gy in range(grid_h):
            v0 = gy * step
            v1 = min(height, v0 + step)
            for gx in range(grid_w):
                u0 = gx * step
                u1 = min(width, u0 + step)
                ok = True
                for v in range(v0, v1):
                    row_off = v * width
                    for u in range(u0, u1):
                        if cell_class[row_off + u] != 1:
                            ok = False
                            break
                    if not ok:
                        break
                raw_grid[gy][gx] = 1 if ok else 0

        # Inflate obstacle/unknown cells by ~0.35 m for BFS planning grid.
        inflate_cells = max(1, int(math.ceil(SAFETY_MARGIN_OBSTACLE_M / (resolution * step))))
        if inflate_cells > MAX_INFLATE_CELLS:
            raise ValueError("地图膨胀半径超过限制")
        base_walkable = [bytearray(grid_w) for _ in range(grid_h)]
        for gy in range(grid_h):
            for gx in range(grid_w):
                if raw_grid[gy][gx] == 0:
                    continue
                clear = True
                for dy in range(-inflate_cells, inflate_cells + 1):
                    ny = gy + dy
                    if ny < 0 or ny >= grid_h:
                        clear = False
                        break
                    for dx in range(-inflate_cells, inflate_cells + 1):
                        nx = gx + dx
                        if nx < 0 or nx >= grid_w or raw_grid[ny][nx] == 0:
                            clear = False
                            break
                    if not clear:
                        break
                base_walkable[gy][gx] = 1 if clear else 0

        waypoints, zones, rotate_angle, raw_meta = self._parse_topology(map_id, topology_info)
        return _LoadedMap(
            map_id=map_id,
            map_name=map_name,
            source=source,
            width=width,
            height=height,
            resolution=resolution,
            origin_x=origin_x,
            origin_y=origin_y,
            png_bytes=png_bytes,
            content_bounds=content_bounds,
            cell_class=cell_class,
            grid_w=grid_w,
            grid_h=grid_h,
            grid_step=step,
            base_walkable=base_walkable,
            builtin_waypoints=waypoints,
            builtin_zones=zones,
            rotate_angle=rotate_angle,
            raw_topo_meta=raw_meta,
        )

    def _resource_maps(self) -> dict[str, dict[str, Any]]:
        """Only issue the existing read-only map RPC on a host with a map directory."""
        if self.simulation or not self._mapping_rpc_url or not self.live_root.is_dir():
            return {}
        try:
            req = urllib.request.Request(
                self._mapping_rpc_url,
                data=b"{}",
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                body = resp.read(_MAP_LIST_LIMIT + 1)
            if len(body) > _MAP_LIST_LIMIT:
                raise ValueError("机器人地图目录超过读取上限")
            data = json.loads(body.decode("utf-8"))
            if not isinstance(data, dict) or not isinstance(data.get("maps"), list):
                raise ValueError("未收到机器人地图列表")
            header = data.get("header", {"code": 0})
            state = data.get("state")
            if (not isinstance(header, dict) or type(header.get("code")) not in (int, str)
                    or header["code"] not in (0, "0")
                    or type(data.get("code", 0)) not in (int, str) or data.get("code", 0) not in (0, "0", "OK")
                    or any(data.get(k, True) is not True for k in ("ok", "accepted", "success")) or data.get("error")
                    or isinstance(state, str) and state.startswith("CommonState_") and state != "CommonState_SUCCESS"):
                raise ValueError("机器人未确认地图列表读取成功")
            resources = {}
            for item in data["maps"]:
                mid = str(item.get("map_id") or "") if isinstance(item, dict) else ""
                if not _MAP_ID.fullmatch(mid):
                    continue
                if mid in resources:
                    raise ValueError("机器人地图编号重复，无法核实安全边界")
                resources[mid] = item
            return resources
        except Exception:
            logger.exception("live_map_topology_rpc_failed")
            return {}

    def _bridge_catalog(self) -> dict[str, dict[str, Any]]:
        reply = self._bridge_reader("")
        if reply.get("ok") is not True or not isinstance(reply.get("maps"), list):
            raise ValueError("未收到机器人地图列表")
        resources = {}
        for item in reply["maps"]:
            mid = item.get("map_id") if isinstance(item, dict) else None
            if (not isinstance(mid, str) or not re.fullmatch(r"[1-9][0-9]{0,19}", mid)
                    or mid in resources or type(item.get("available")) is not bool
                    or not isinstance(item.get("source_revision"), str) or not item["source_revision"]):
                raise ValueError("机器人地图列表不完整或编号重复")
            resources[mid] = item
        return resources

    def _load_bridge_map(self, mid: str) -> _LoadedMap | None:
        with self._lock:
            row = self._map_resources.get(mid)
        if not row or not row["available"]:
            return None
        try:
            data = self._bridge_reader(mid)
            if (data.get("ok") is not True or data.get("available") is not True or data.get("map_id") != mid
                    or data.get("source_revision") != row["source_revision"]):
                raise ValueError("机器人地图已更新，请刷新地图列表")
            return self._build_loaded_map(
                map_id=mid, map_name=str(row.get("map_name") or mid), source="live_hdu",
                png_bytes=base64.b64decode(data["png_base64"], validate=True),
                yaml_text=data["yaml_text"], topology_info=data["topology_info"],
            )
        except Exception as exc:
            logger.exception("bridge_map_read_failed map_id=%s", mid)
            # Do not silently substitute an old backup for a listed HDU map.
            raise ValueError("未能核实机器人底图或版本，请刷新地图列表") from exc

    def _fetch_live_map_metadata(self, target_id: str) -> tuple[str, str]:
        with self._lock:
            item = self._map_resources.get(target_id)
            epoch = self._source_epoch
            discovered = self._discovered
        if not item and not discovered:
            item = self._resource_maps().get(target_id, {})
            if item:
                with self._lock:
                    if epoch == self._source_epoch and not self._discovered:
                        item = self._map_resources.setdefault(target_id, item)
        item = item or {}
        return str(item.get("map_name") or "").strip(), str(item.get("topology_info") or "")

    def _source_stamp(self, mid: str, backup: tuple[Path, Path] | None) -> tuple[Any, ...]:
        """Identify the actual files behind a cached map, including replaced files of the same size."""
        folder = self.live_root / mid
        paths = [folder / name for name in ("occupancy_map.yaml", "occupancy_map.png", "topology_info.json")]
        if backup and (not paths[0].is_file() or not paths[1].is_file()
                       or self.simulation and not paths[2].is_file()
                       and not self._map_resources.get(mid, {}).get("topology_info")):
            paths.extend(backup)
        stamp = []
        for path in paths:
            try:
                stat = path.stat()
                stamp.append((path, stat.st_ino, stat.st_size, stat.st_mtime_ns))
            except FileNotFoundError:
                stamp.append((path, None))
        return tuple(stamp)

    def list_maps(self) -> dict[str, Any]:
        """Enumerate readable robot maps and matching backups without changing the working map."""
        # Serialise discovery only. HTTP reads and motion checks of already
        # loaded maps do not wait for the mapping service or a slow archive.
        with self._discovery_lock:
            result, changed = self._discover_maps()
        if self.on_change:
            for mid in changed:
                self.on_change(mid, "source_updated", "")
        return result

    def _discover_maps(self) -> tuple[dict[str, Any], set[str]]:
        live = self._resolve_live_map_id() if not self.simulation else self.active_map_id
        maps: dict[str, dict[str, Any]] = {}
        backups: dict[str, tuple[Path, Path]] = {}
        for path, archive, manifest in self._backup_bundles():
            mid = str(manifest["map_id"])
            backups.setdefault(mid, (path, archive))
            maps.setdefault(mid, {"map_name": manifest.get("map_name") or mid,
                                  "source": "backup_bundle", "available": True})
        notice = ""
        bridge_ok = True
        if self._bridge_reader:
            try:
                resources = self._bridge_catalog()
            except Exception:
                logger.exception("bridge_map_catalog_failed")
                resources = {}
                bridge_ok = False
                notice = "无法读取机器人地图列表，请确认桥接连接与版本。备份地图仅可编辑。"
            for mid, item in resources.items():
                if item["available"] or mid not in maps:
                    maps[mid] = {"map_name": item.get("map_name") or mid, "source": "live_hdu",
                                 "available": item["available"]}
        else:
            resources = self._resource_maps()
        if self.live_root.is_dir():
            ids = set(resources) | {
                p.name for p in self.live_root.iterdir()
                if p.is_dir() and not p.is_symlink() and _MAP_ID.fullmatch(p.name)
                and any((p / f"occupancy_map.{ext}").is_file() for ext in ("png", "yaml"))
            }
            for mid in sorted(ids):
                folder = self.live_root / mid
                available = not folder.is_symlink() and all(
                    (folder / f"occupancy_map.{ext}").is_file() and not (folder / f"occupancy_map.{ext}").is_symlink()
                    for ext in ("yaml", "png"))
                if available or mid not in maps:
                    maps[mid] = {"map_name": resources.get(mid, {}).get("map_name") or mid,
                                 "source": "live_hdu", "available": available}
        if live and live not in maps:
            maps[live] = {"map_name": "1F 大堂示意底图" if self.simulation else "当前地图 · 底图缺失",
                          "source": "fallback", "available": self.simulation}
        with self._lock:
            old_resources, self._map_resources = self._map_resources, resources
            self._discovered = bridge_ok
            self._discovery_failed_at = -float("inf") if bridge_ok else time.monotonic()
            changed = set()
            for mid, old_stamp in self._source_stamps.items():
                if (old_stamp != self._source_stamp(mid, backups.get(mid))
                        or any(old_resources.get(mid, {}).get(key) != resources.get(mid, {}).get(key)
                               for key in ("map_uuid", "map_version", "map_name", "topology_info",
                                           "available", "source_revision"))):
                    changed.add(mid)
            if changed or old_resources != resources:
                self._source_epoch += 1
            for mid in changed:
                self._source_stamps.pop(mid)
                self._cache.pop(mid, None)
                self._revisions[mid] = uuid4().hex
            default = self._cache.get("__default__")
            if default and (default.map_id in changed or (backups and default.source == "fallback")):
                self._cache.pop("__default__", None)
        return ({"ok": True, "active_map_id": live or None, "notice": notice,
                 "maps": [dict(maps[mid], map_id=mid, active=mid == live)
                          for mid in sorted(maps, key=lambda m: (m != live, m))]}, changed)

    def _try_load_live(self, target_id: str) -> _LoadedMap | None:
        if not target_id or not self.live_root.is_dir():
            return None
        mdir = self.live_root / target_id
        png_path = mdir / "occupancy_map.png"
        yaml_path = mdir / "occupancy_map.yaml"
        if (mdir.is_symlink() or png_path.is_symlink() or yaml_path.is_symlink()
                or not (png_path.is_file() and yaml_path.is_file())):
            return None
        try:
            png_bytes = _read_bounded_file(png_path, MAX_MAP_PNG_BYTES, "地图底图")
            yaml_text = _read_bounded_file(yaml_path, MAX_MAP_YAML_BYTES, "地图配置").decode("utf-8", errors="replace")
            map_name = str(self._map_resources.get(target_id, {}).get("map_name") or "")
            topo_path = mdir / "topology_info.json"
            if topo_path.is_symlink():
                raise ValueError("不能从链接读取地图安全边界")
            topo_text = (
                _read_bounded_file(topo_path, MAX_TOPOLOGY_BYTES, "地图拓扑").decode("utf-8", errors="replace")
                if topo_path.is_file() else ""
            )
            if not topo_text:
                rpc_name, rpc_topo = self._fetch_live_map_metadata(target_id)
                map_name = rpc_name
                topo_text = rpc_topo
            if not topo_text and self.simulation:
                backup = self._find_backup(target_id)
                if backup:
                    manifest = json.loads(backup[0].read_text(encoding="utf-8"))
                    topo_text = str((manifest.get("resource_map_info") or {}).get("topology_info") or "")
            return self._build_loaded_map(
                map_id=target_id,
                map_name=map_name or target_id,
                source="live_hdu",
                png_bytes=png_bytes,
                yaml_text=yaml_text,
                topology_info=topo_text,
            )
        except Exception:
            logger.exception("live_map_load_failed map_id=%s", target_id)
            return None

    def _backup_bundles(self, target_id: str = "") -> list[tuple[Path, Path, dict[str, Any]]]:
        """Use one selection order for the menu, cache and actual archive reads."""
        candidates = []
        for manifest_path in sorted(self.backup_root.glob("*/map_backup_manifest.json"), reverse=True):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    raise ValueError("地图备份清单格式无效")
            except (OSError, ValueError):
                logger.exception("map_manifest_read_failed")
                continue
            mid = str(manifest.get("map_id") or "")
            if not _MAP_ID.fullmatch(mid) or (target_id and mid != target_id):
                continue
            archive = manifest_path.parent / str(manifest.get("archive_filename") or "map_files.tar.gz")
            if not archive.is_file() or archive.resolve().parent != manifest_path.parent.resolve():
                continue
            candidates.append((manifest_path, archive, manifest))
        return candidates

    def _find_backup(self, target_id: str) -> tuple[Path, Path] | None:
        bundles = self._backup_bundles(target_id)
        return bundles[0][:2] if bundles else None

    def _try_load_backup(self, target_id: str) -> _LoadedMap | None:
        candidates = self._backup_bundles(target_id)
        if not candidates:
            return None
        if not target_id:
            candidates.sort(key=lambda item: "nanhu" not in item[0].parent.name.lower())
        _, archive, manifest = candidates[0]
        try:
            with tarfile.open(archive, "r:gz") as tf:
                names = {m.name.removeprefix("./"): m for m in tf.getmembers() if m.isfile()}
                png_member = tf.extractfile(names["occupancy_map.png"])
                yaml_member = tf.extractfile(names["occupancy_map.yaml"])
                if png_member is None or yaml_member is None:
                    return None
                png_bytes = _read_bounded_stream(png_member, MAX_MAP_PNG_BYTES, "地图底图")
                yaml_text = _read_bounded_stream(yaml_member, MAX_MAP_YAML_BYTES, "地图配置").decode("utf-8", errors="replace")
            rmi = manifest.get("resource_map_info") or {}
            map_id = str(manifest.get("map_id") or target_id or "backup")
            map_name = str(manifest.get("map_name") or "1F 大堂扫描图")
            return self._build_loaded_map(
                map_id=map_id,
                map_name=map_name,
                source="backup_bundle",
                png_bytes=png_bytes,
                yaml_text=yaml_text,
                topology_info=str(rmi.get("topology_info") or ""),
            )
        except Exception:
            logger.exception("backup_map_load_failed archive=%s", archive)
            return None

    def _build_fallback_map(self, target_id: str) -> _LoadedMap:
        width, height = 600, 320
        img = Image.new("RGB", (width, height), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        # Clean synthetic lobby rectangle for isolated tests
        draw.rectangle([60, 40, 540, 280], fill=(224, 229, 241), outline=(157, 166, 189), width=6)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        yaml_text = (
            "resolution: 0.05\n"
            "origin: [-10.0, 10.0, 0.0]\n"
            "free_space: [241, 229, 224]\n"
            "obstacle: [189, 166, 157]\n"
        )
        return self._build_loaded_map(
            map_id=target_id or "mock-hotel-1f",
            map_name="1F 大堂示意底图",
            source="fallback",
            png_bytes=buf.getvalue(),
            yaml_text=yaml_text,
            topology_info="",
        )

    def _ensure_map(self, map_id: str | None = None, *, retry: bool = True) -> _LoadedMap:
        target = str(
            map_id
            or self._preferred_map_id
            or self._resolve_live_map_id()
            or self._bindings_cache.get("map_id")
            or ""
        ).strip()
        if target and not _MAP_ID.fullmatch(target):
            raise ValueError("地图编号无效")
        if self._bridge_reader and not self._discovered:
            if time.monotonic() - self._discovery_failed_at >= _DISCOVERY_RETRY_COOLDOWN_SEC:
                self.list_maps()
        cache_key = target or "__default__"
        with self._lock:
            cached = self._cache.get(cache_key)
            epoch = self._source_epoch
        if cached is not None:
            degraded_live = (
                not self.simulation
                and (
                    (self._bridge_reader is not None and not self._discovered and cached.source != "live_hdu")
                    or (self._bridge_reader is None and self.live_root.is_dir()
                        and cached.source == "live_hdu" and not cached.raw_topo_meta.get("topology"))
                )
            )
            if not degraded_live:
                return cached
        before = self._source_stamp(target, self._find_backup(target)) if target else None
        # Opening a second map must not hold the shared edit lock while its
        # archive is unpacked, its grid is built or the read-only RPC runs.
        loaded = self._load_bridge_map(target) if self._bridge_reader else self._try_load_live(target)
        if loaded is None:
            loaded = self._try_load_backup(target)
        if loaded is None:
            default = (self._preferred_map_id or self._resolve_live_map_id()
                       or self._bindings_cache.get("map_id") or "mock-hotel-1f")
            if target and target != str(default):
                raise FileNotFoundError("未找到所选地图的有效底图")
            loaded = self._build_fallback_map(target)
        stamp = self._source_stamp(loaded.map_id, self._find_backup(loaded.map_id))
        cached_degraded = cached is not None and degraded_live
        with self._lock:
            if epoch == self._source_epoch and (before is None or before == stamp):
                existing = self._cache.get(loaded.map_id)
                upgrades = (
                    existing is None
                    or (
                        cached_degraded
                        and (
                            (loaded.raw_topo_meta.get("topology") and not existing.raw_topo_meta.get("topology"))
                            or (loaded.source == "live_hdu" and existing.source != "live_hdu")
                        )
                    )
                )
                if upgrades:
                    self._cache[loaded.map_id] = loaded
                    self._source_stamps[loaded.map_id] = stamp
                    if existing is not None:
                        self._revisions[loaded.map_id] = uuid4().hex
                else:
                    loaded = existing
                self._cache[cache_key] = loaded
                return loaded
        # A directory refresh may have finished during the first grid build.
        # Never publish a mixed version, and never retry while holding the lock.
        if retry:
            return self._ensure_map(map_id, retry=False)
        raise ValueError("地图已更新，请刷新后重试")

    def get_map_image_png(self, map_id: str | None = None, *, expected_revision: str | None = None) -> bytes:
        loaded = self._ensure_map(map_id)
        with self._lock:
            self._check_source(loaded, expected_revision)
            return loaded.png_bytes

    def _check_source(self, loaded: _LoadedMap, expected_revision: str | None = None) -> None:
        if (self._cache.get(loaded.map_id) is not loaded
                or expected_revision is not None and self.revision(loaded.map_id) != expected_revision):
            raise ValueError("地图已更新，请刷新后重试")

    def _merged_waypoints(self, loaded: _LoadedMap) -> list[dict[str, Any]]:
        overrides = {row["id"]: row for row in self.db.list_map_waypoints(loaded.map_id)}
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for bw in loaded.builtin_waypoints:
            wid = bw["id"]
            seen.add(wid)
            ov = overrides.get(wid) if bw["category"] != "ops" else None
            if ov is not None:
                if ov["deleted"]:
                    continue
                moved_fixed = (bw["poi_id"] in _FIXED_STOPS
                               and any(ov[k] != bw[k] for k in ("x", "y", "yaw")))
                out.append({
                    "id": wid,
                    "map_id": loaded.map_id,
                    "source": "builtin",
                    "poi_id": bw["poi_id"],
                    "native_id": bw.get("native_id"),
                    "name": ov["name"],
                    "x": round(ov["x"], 3),
                    "y": round(ov["y"], 3),
                    "yaw": round(ov["yaw"], 4),
                    "category": bw["category"],
                    "note": (bw["note"] if not bw["enabled"] else
                             "旧编辑与标定站位不一致，请恢复原图" if moved_fixed else ov["note"]),
                    "enabled": bw["enabled"] and ov["enabled"] and not moved_fixed,
                    "overridden": True,
                })
            else:
                out.append(dict(bw))
        for wid, ov in overrides.items():
            if wid in seen or ov["deleted"] or ov["source"] != "custom" or not wid.startswith("custom:"):
                continue
            out.append({
                "id": wid,
                "map_id": loaded.map_id,
                "source": "custom",
                "poi_id": "",
                "native_id": None,
                "name": ov["name"],
                "x": round(ov["x"], 3),
                "y": round(ov["y"], 3),
                "yaw": round(ov["yaw"], 4),
                "category": "custom",
                "arrival": ov["arrival"],
                "note": ov["note"],
                "enabled": ov["enabled"],
                "overridden": False,
            })
        return out

    def _merged_zones(self, loaded: _LoadedMap) -> list[dict[str, Any]]:
        overrides = {row["id"]: row for row in self.db.list_map_zones(loaded.map_id)}
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for bz in loaded.builtin_zones:
            zid = bz["id"]
            seen.add(zid)
            # Original safety boundaries cannot be relaxed by legacy dashboard edits.
            out.append(dict(bz))
        for zid, ov in overrides.items():
            if zid in seen or ov["deleted"]:
                continue
            out.append({
                "id": zid,
                "map_id": loaded.map_id,
                "source": "custom",
                "native_id": None,
                "name": ov["name"],
                "zone_type": ov["zone_type"],
                "points": ov["points"],
                "enabled": ov["enabled"],
                "overridden": False,
            })
        return out

    def revision(self, map_id: str) -> str:
        with self._lock:
            if map_id not in self._revisions:
                self._revisions[map_id] = uuid4().hex
            return self._revisions[map_id]

    def _snapshot_locked(self, loaded: _LoadedMap) -> dict[str, Any]:
        revision = self.revision(loaded.map_id)
        waypoints = self._merged_waypoints(loaded)
        zones = self._merged_zones(loaded)
        overrides = self.db.list_map_waypoints(loaded.map_id)
        enabled = {w["id"] for w in waypoints if w["enabled"] and w["category"] != "ops"}
        disabled = {w["poi_id"] for w in loaded.builtin_waypoints if w["poi_id"] and w["id"] not in enabled}
        disabled.update(row["poi_id"] for row in overrides if row["source"] == "builtin" and row["poi_id"]
                        and (row["deleted"] or not row["enabled"]))
        has_overrides = bool(overrides or self.db.list_map_zones(loaded.map_id))
        return {
            "ok": True, "map_id": loaded.map_id, "map_revision": revision,
            "map_name": loaded.map_name, "source": loaded.source,
            "image_url": f"/api/map/image?map_id={loaded.map_id}&v={revision}",
            "width": loaded.width, "height": loaded.height, "resolution": loaded.resolution,
            "origin": [loaded.origin_x, loaded.origin_y, 0.0], "content_bounds": loaded.content_bounds,
            "safety_margin_m": SAFETY_MARGIN_OBSTACLE_M, "waypoints": waypoints, "zones": zones,
            "has_overrides": has_overrides, "disabled_pois": sorted(disabled),
            "topology_confirmed": bool(loaded.raw_topo_meta.get("topology"))
                                  and (self.simulation or loaded.source == "live_hdu"),
            "controller_unconfirmed": any(z["enabled"] and z["source"] == "custom" for z in zones),
        }

    def snapshot(self, map_id: str) -> dict[str, Any]:
        """One coherent read of this map only. No robot I/O under the edit lock."""
        loaded = self._ensure_map(map_id)
        with self._lock:
            self._check_source(loaded)
            return self._snapshot_locked(loaded)

    def get_workspace(self, map_id: str | None = None) -> dict[str, Any]:
        active = self.active_map_id if self.simulation else self._resolve_live_map_id()
        data = self.snapshot(map_id or active or self.active_map_id)
        current = bool(active and active == data["map_id"])
        editable = data["source"] != "fallback" or (self.simulation and current)
        can_navigate = editable and current and (
            self.simulation or (data["topology_confirmed"] and not data["controller_unconfirmed"]))
        bound = self._bindings_cache.get("pois") or {}
        bound_map = str(self._bindings_cache.get("map_id") or "")
        catalog = bool(isinstance(bound, dict) and bound and bound_map == data["map_id"])
        isolated_demo = self.simulation and not self._bindings_cache.get("configured") and current
        data["hotel_catalog_available"] = catalog or isolated_demo
        data["welcome_origin_available"] = isolated_demo or (catalog and "welcome_origin" in bound
                                                             and "welcome_origin" not in data["disabled_pois"])
        data.update(active_map_id=active or None, capabilities={
            "pose_navigation": can_navigate, "editable": editable,
            "waypoint_live_effect": can_navigate, "virtual_wall_v2_intercept": True,
            "controller_wall_sync": False, "topology_export": editable,
        })
        return data

    def _original_waypoint_locked(self, loaded: _LoadedMap, waypoint_id: str) -> dict[str, Any]:
        return next(dict(w) for w in loaded.builtin_waypoints if w["id"] == waypoint_id)

    def original_waypoint(self, map_id: str, waypoint_id: str) -> dict[str, Any]:
        return self._original_waypoint_locked(self._ensure_map(map_id), waypoint_id)

    def get_poi_override(self, poi_id: str, map_id: str | None = None) -> dict[str, Any] | None:
        loaded = self._ensure_map(map_id)
        with self._lock:
            for wp in self._merged_waypoints(loaded):
                if wp.get("poi_id") == poi_id and wp["source"] == "builtin":
                    return {**wp, "disabled": not wp["enabled"]}
            # Deletion is a tombstone, not permission to fall back to an old binding.
            wid = next((w["id"] for w in loaded.builtin_waypoints if w["poi_id"] == poi_id), f"builtin:{poi_id}")
            row = self.db.get_map_waypoint(loaded.map_id, wid)
            if row and row["source"] == "builtin":
                return {**row, "disabled": True, "overridden": True}
        return None

    def _obstacle_clearance_ok(self, loaded: _LoadedMap, u: int, v: int, margin_m: float) -> bool:
        radius_px = max(1, int(math.ceil(margin_m / loaded.resolution)))
        r_sq = radius_px * radius_px
        width, height = loaded.width, loaded.height
        cls = loaded.cell_class
        for dv in range(-radius_px, radius_px + 1):
            nv = v + dv
            if nv < 0 or nv >= height:
                return False
            row_off = nv * width
            dv_sq = dv * dv
            for du in range(-radius_px, radius_px + 1):
                if du * du + dv_sq > r_sq:
                    continue
                nu = u + du
                if nu < 0 or nu >= width or cls[row_off + nu] != 1:
                    return False
        return True

    def _build_planning_grid(self, loaded: _LoadedMap, zones: list[dict[str, Any]]) -> list[bytearray]:
        grid = [bytearray(row) for row in loaded.base_walkable]
        gw, gh, step = loaded.grid_w, loaded.grid_h, loaded.grid_step
        active_zones = [z for z in zones if z.get("enabled")]
        if not active_zones:
            return grid

        for z in active_zones:
            pts = z.get("points") or []
            if not pts:
                continue
            xs = [p["x"] for p in pts]
            ys = [p["y"] for p in pts]
            pad = SAFETY_MARGIN_WALL_M if z["zone_type"] == "wall" else SAFETY_MARGIN_FORBIDDEN_M
            # Every point inside a retained cell must respect the zone margin,
            # including the true start/end and the corners of a diagonal step.
            pad += step * loaded.resolution / math.sqrt(2)
            u_min, v_max = loaded.world_to_pixel(min(xs) - pad, min(ys) - pad)
            u_max, v_min = loaded.world_to_pixel(max(xs) + pad, max(ys) + pad)
            gx0 = max(0, int(math.floor(u_min / step)))
            gx1 = min(gw - 1, int(math.ceil(u_max / step)))
            gy0 = max(0, int(math.floor(v_min / step)))
            gy1 = min(gh - 1, int(math.ceil(v_max / step)))
            for gy in range(gy0, gy1 + 1):
                wy_px = gy * step + step * 0.5
                for gx in range(gx0, gx1 + 1):
                    if grid[gy][gx] == 0:
                        continue
                    wx_px = gx * step + step * 0.5
                    wx, wy = loaded.pixel_to_world(wx_px, wy_px)
                    if z["zone_type"] == "forbidden":
                        if _point_in_polygon(wx, wy, pts) or _polygon_edge_dist(wx, wy, pts) < pad:
                            grid[gy][gx] = 0
                    else:
                        if _polyline_dist(wx, wy, pts) < pad:
                            grid[gy][gx] = 0
        return grid

    def _bfs_path(
        self,
        loaded: _LoadedMap,
        grid: list[bytearray],
        start_xy: tuple[float, float],
        goal_xy: tuple[float, float],
    ) -> tuple[bool, list[dict[str, float]]]:
        gw, gh, step = loaded.grid_w, loaded.grid_h, loaded.grid_step
        su, sv = loaded.world_to_pixel(*start_xy)
        gu, gv = loaded.world_to_pixel(*goal_xy)
        sg = (int(su // step), int(sv // step))
        gg = (int(gu // step), int(gv // step))
        if any(not (0 <= x < gw and 0 <= y < gh and grid[y][x]) for x, y in (sg, gg)):
            return False, []
        if sg == gg:
            return True, [
                {"x": round(start_xy[0], 3), "y": round(start_xy[1], 3)},
                {"x": round(goal_xy[0], 3), "y": round(goal_xy[1], 3)},
            ]

        visited = bytearray(gw * gh)
        parent = [-1] * (gw * gh)
        q: deque[tuple[int, int]] = deque([sg])
        visited[sg[1] * gw + sg[0]] = 1
        found = False
        dirs = ((1, 0), (-1, 0), (0, 1), (0, -1), (1, 1), (1, -1), (-1, 1), (-1, -1))
        while q:
            cx, cy = q.popleft()
            if (cx, cy) == gg:
                found = True
                break
            cidx = cy * gw + cx
            for dx, dy in dirs:
                nx, ny = cx + dx, cy + dy
                if 0 <= nx < gw and 0 <= ny < gh and grid[ny][nx]:
                    if dx and dy and (not grid[cy][nx] or not grid[ny][cx]):
                        continue
                    nidx = ny * gw + nx
                    if not visited[nidx]:
                        visited[nidx] = 1
                        parent[nidx] = cidx
                        q.append((nx, ny))
        if not found:
            return False, []

        raw_path: list[dict[str, float]] = []
        idx = gg[1] * gw + gg[0]
        while idx != -1:
            px, py = idx % gw, idx // gw
            wx, wy = loaded.pixel_to_world(px * step + step * 0.5, py * step + step * 0.5)
            raw_path.append({"x": round(wx, 3), "y": round(wy, 3)})
            idx = parent[idx]
        raw_path.reverse()
        raw_path.insert(0, {"x": round(start_xy[0], 3), "y": round(start_xy[1], 3)})
        raw_path.append({"x": round(goal_xy[0], 3), "y": round(goal_xy[1], 3)})
        return True, _simplify_path(raw_path)

    def validate_point(
        self,
        x: float,
        y: float,
        *,
        yaw: float | None = None,
        robot_pose: dict[str, Any] | None = None,
        map_id: str | None = None,
    ) -> dict[str, Any]:
        return self._validate_point_locked(
            self._ensure_map(map_id), x, y, yaw=yaw, robot_pose=robot_pose,
        )

    def _validate_point_locked(
        self,
        loaded: _LoadedMap,
        x: float,
        y: float,
        *,
        yaw: float | None = None,
        robot_pose: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not (math.isfinite(x) and math.isfinite(y) and (yaw is None or math.isfinite(yaw))):
            return {"allowed": False, "code": "INVALID_COORD", "reason": "目标坐标或朝向无效"}
        if loaded.source == "fallback" and not self.simulation:
            return {"allowed": False, "code": "MAP_UNAVAILABLE", "reason": "缺少匹配的机器人底图"}
        if any(wp["category"] == "ops" and math.hypot(wp["x"] - x, wp["y"] - y) <= SAFETY_MARGIN_OBSTACLE_M
               for wp in loaded.builtin_waypoints):
            return {"allowed": False, "code": "OPS_ONLY_POI", "reason": "充电桩仅限运维使用"}

        u_f, v_f = loaded.world_to_pixel(x, y)
        u, v = int(round(u_f)), int(round(v_f))
        if u < 0 or v < 0 or u >= loaded.width or v >= loaded.height:
            return {"allowed": False, "code": "OUT_OF_BOUNDS", "reason": "目标位置超出地图范围", "x": round(x, 3), "y": round(y, 3)}

        cls = loaded.pixel_class(u, v)
        if cls != 1:
            label = "墙体或障碍物" if cls == 2 else "未建图区域"
            return {
                "allowed": False,
                "code": "OBSTACLE_OR_UNKNOWN",
                "reason": f"该位置属于{label}，禁止派发",
                "x": round(x, 3),
                "y": round(y, 3),
            }

        if not self._obstacle_clearance_ok(loaded, u, v, SAFETY_MARGIN_OBSTACLE_M):
            return {
                "allowed": False,
                "code": "TOO_CLOSE_TO_OBSTACLE",
                "reason": f"距离墙体或障碍物过近（需保留 ≥ {SAFETY_MARGIN_OBSTACLE_M:.2f}m 安全边距）",
                "x": round(x, 3),
                "y": round(y, 3),
            }

        zones = self._merged_zones(loaded)
        for z in zones:
            if not z.get("enabled"):
                continue
            pts = z.get("points") or []
            if z["zone_type"] == "forbidden":
                if _point_in_polygon(x, y, pts) or _polygon_edge_dist(x, y, pts) < SAFETY_MARGIN_FORBIDDEN_M:
                    return {
                        "allowed": False,
                        "code": "IN_FORBIDDEN_ZONE",
                        "reason": f"命中禁行区「{z['name']}」，禁止前往",
                        "zone_id": z["id"],
                        "x": round(x, 3),
                        "y": round(y, 3),
                    }
            else:
                if _polyline_dist(x, y, pts) < SAFETY_MARGIN_WALL_M:
                    return {
                        "allowed": False,
                        "code": "ON_VIRTUAL_WALL",
                        "reason": f"命中虚拟墙「{z['name']}」，禁止前往",
                        "zone_id": z["id"],
                        "x": round(x, 3),
                        "y": round(y, 3),
                    }

        preview_path: list[dict[str, float]] = []
        distance_m: float | None = None
        suggested_yaw = float(yaw) if (yaw is not None and math.isfinite(yaw)) else 0.0

        if isinstance(robot_pose, dict):
            rx, ry = robot_pose.get("x"), robot_pose.get("y")
            if not all(type(v) in (int, float) and math.isfinite(v) for v in (rx, ry)):
                return {"allowed": False, "code": "START_UNCONFIRMED", "reason": "机器人起点未确认，请核实定位"}
            start = self.validate_point(rx, ry, map_id=loaded.map_id)
            if not start["allowed"] and start["code"] != "OPS_ONLY_POI":
                return {"allowed": False, "code": "START_UNSAFE", "reason": "机器人起点不在可通行区域，请核实定位"}
            grid = self._build_planning_grid(loaded, zones)
            reachable, path = self._bfs_path(loaded, grid, (float(rx), float(ry)), (float(x), float(y)))
            if not reachable:
                return {
                    "allowed": False,
                    "code": "BLOCKED_BY_VIRTUAL_WALL",
                    "reason": "目标被虚拟墙或障碍物隔断，机器人无法安全通行",
                    "x": round(x, 3),
                    "y": round(y, 3),
                }
            preview_path = path
            if len(path) >= 2:
                dist = sum(
                    math.hypot(path[i]["x"] - path[i - 1]["x"], path[i]["y"] - path[i - 1]["y"])
                    for i in range(1, len(path))
                )
                distance_m = round(dist, 2)
                if yaw is None:
                    dx = path[-1]["x"] - path[-2]["x"]
                    dy = path[-1]["y"] - path[-2]["y"]
                    if math.hypot(dx, dy) > 0.05:
                        suggested_yaw = round(math.atan2(dy, dx), 4)

        return {
            "allowed": True,
            "code": "OK",
            "reason": "地图预检通过，实际路线由底盘规划",
            "x": round(x, 3),
            "y": round(y, 3),
            "yaw": round(suggested_yaw, 4),
            "distance_m": distance_m,
            "preview_path": preview_path,
        }

    # --- CRUD for waypoints & zones ---

    def _save_waypoint(self, loaded: _LoadedMap, payload: dict[str, Any],
                       existing: dict[str, Any] | None = None) -> dict[str, Any]:
        base = existing or {"id": f"custom:{uuid4().hex[:10]}", "source": "custom", "poi_id": "",
                            "category": "custom", "yaw": 0.0, "note": "", "enabled": True}
        if any(k in payload and payload[k] != base[k] for k in ("category", "poi_id")):
            raise ValueError("业务标识和类别由原图绑定决定，不能手动指定")
        values = {**base, **payload}
        name = public_text(str(values.get("name") or ""), limit=48)
        if not name:
            raise ValueError("导航点名称不能为空")
        note = public_text(str(values.get("note") or ""), limit=120)
        x, y, yaw = (round(float(values[k]), 4 if k == "yaw" else 3) for k in ("x", "y", "yaw"))
        if not all(math.isfinite(v) for v in (x, y, yaw)):
            raise ValueError("坐标或朝向无效")
        if base["category"] == "ops":
            raise ValueError("运维点位不允许由带路面板修改")
        if base["source"] == "builtin":
            if values.get("arrival") is not None:
                raise ValueError("原图点位沿用酒店业务到点流程")
            if base["poi_id"] in _FIXED_STOPS:
                original = self._original_waypoint_locked(loaded, base["id"])
                if not original["enabled"] and values["enabled"]:
                    raise ValueError("原图与现场标定站位不符，禁止启用")
                if (x, y, yaw) != (original["x"], original["y"], original["yaw"]):
                    raise ValueError("该指引站位已经现场标定，不能更改坐标或朝向")
        if values["enabled"]:
            check = self._validate_point_locked(loaded, x, y, yaw=yaw)
            if not check["allowed"]:
                raise ValueError(check["reason"])
        return self.db.upsert_map_waypoint(loaded.map_id, {
            **base, "name": name, "note": note, "x": x, "y": y, "yaw": yaw,
            "arrival": WaypointTask.normalized(values.get("arrival")),
            "enabled": bool(values["enabled"]), "deleted": False,
        })

    @_edit
    def create_waypoint(self, payload: dict[str, Any], map_id: str | None = None) -> dict[str, Any]:
        return self._save_waypoint(self._cache[str(map_id)], payload)

    @_edit
    def update_waypoint(self, waypoint_id: str, payload: dict[str, Any], map_id: str | None = None) -> dict[str, Any]:
        loaded = self._cache[str(map_id)]
        existing = next((w for w in self._merged_waypoints(loaded) if w["id"] == waypoint_id), None)
        if existing is None:
            raise KeyError("导航点不存在或已删除")
        return self._save_waypoint(loaded, payload, existing)

    @_edit
    def delete_waypoint(self, waypoint_id: str, map_id: str | None = None) -> dict[str, Any]:
        loaded = self._cache[str(map_id)]
        merged = {w["id"]: w for w in self._merged_waypoints(loaded)}
        existing = merged.get(waypoint_id)
        if existing is None:
            raise KeyError(f"导航点不存在：{waypoint_id}")
        if existing["category"] == "ops":
            raise ValueError("不能删除运维点位")
        return self.db.upsert_map_waypoint(loaded.map_id, {
            **existing,
            "enabled": False,
            "deleted": True,
        })

    @_edit
    def create_zone(self, payload: dict[str, Any], map_id: str | None = None) -> dict[str, Any]:
        loaded = self._cache[str(map_id)]
        name = public_text(str(payload.get("name") or ""), limit=48)
        if not name:
            raise ValueError("区域名称不能为空")
        zone_type = str(payload.get("zone_type") or "wall")
        if zone_type not in ("wall", "forbidden"):
            raise ValueError("区域类型仅支持 wall 或 forbidden")
        pts = [{"x": round(float(p["x"]), 3), "y": round(float(p["y"]), 3)} for p in (payload.get("points") or [])]
        _validate_shape(zone_type, pts)
        zid = f"custom:{uuid4().hex[:10]}"
        return self.db.upsert_map_zone(loaded.map_id, {
            "id": zid,
            "source": "custom",
            "name": name[:48],
            "zone_type": zone_type,
            "points": pts,
            "enabled": bool(payload.get("enabled", True)),
            "deleted": False,
        })

    @_edit
    def update_zone(self, zone_id: str, payload: dict[str, Any], map_id: str | None = None) -> dict[str, Any]:
        loaded = self._cache[str(map_id)]
        merged = {z["id"]: z for z in self._merged_zones(loaded)}
        existing = merged.get(zone_id)
        if existing is None:
            raise KeyError("区域不存在")
        if existing["source"] == "builtin":
            raise ValueError("原图安全边界只读，可另加临时围挡")
        name = public_text(str(payload.get("name", existing["name"])), limit=48)
        if not name:
            raise ValueError("区域名称不能为空")
        zone_type = str(payload.get("zone_type", existing["zone_type"]))
        if zone_type not in ("wall", "forbidden"):
            raise ValueError("区域类型仅支持 wall 或 forbidden")
        raw_pts = payload.get("points", existing["points"])
        pts = [{"x": round(float(p["x"]), 3), "y": round(float(p["y"]), 3)} for p in raw_pts]
        _validate_shape(zone_type, pts)
        return self.db.upsert_map_zone(loaded.map_id, {
            "id": zone_id,
            "source": existing["source"],
            "name": name[:48],
            "zone_type": zone_type,
            "points": pts,
            "enabled": bool(payload.get("enabled", existing.get("enabled", True))),
            "deleted": False,
        })

    @_edit
    def delete_zone(self, zone_id: str, map_id: str | None = None) -> dict[str, Any]:
        loaded = self._cache[str(map_id)]
        merged = {z["id"]: z for z in self._merged_zones(loaded)}
        existing = merged.get(zone_id)
        if existing is None:
            raise KeyError("区域不存在")
        if existing["source"] == "builtin":
            raise ValueError("原图安全边界只读，可另加临时围挡")
        return self.db.upsert_map_zone(loaded.map_id, {
            **existing,
            "enabled": False,
            "deleted": True,
        })

    @_edit
    def reset_defaults(self, map_id: str | None = None) -> dict[str, Any]:
        loaded = self._cache[str(map_id)]
        self.db.reset_map_overrides(loaded.map_id)
        return {}

    def export_topology_info(self, map_id: str | None = None, *,
                             expected_revision: str | None = None) -> dict[str, Any]:
        loaded = self._ensure_map(map_id)
        with self._lock:
            self._check_source(loaded, expected_revision)
            data = self._snapshot_locked(loaded)
        topo = loaded.raw_topo_meta.get("topology") or [{"topo_msg": {}}]
        header = topo[0]
        msg = dict(header["topo_msg"])
        for field, collection, cursor in (("navi_points", "waypoints", "cur_point_id"),
                                          ("regions", "zones", "cur_region_id")):
            originals = {_native_id(row["id"]): row for row in msg.get(field) or []}
            next_id = max(99, int(msg.get(cursor) or 0), *originals) + 1
            exported = []
            for item in data[collection]:
                if not item["enabled"]:
                    continue
                nid = item.get("native_id")
                if type(nid) is not int:
                    nid = next_id
                    next_id += 1
                row = dict(originals.get(nid, {}))
                if row and not item.get("overridden"):
                    exported.append(row)
                    continue
                row.update(id=row.get("id", nid), name=item["name"])
                if collection == "waypoints":
                    original_pose = row.get("pose") or {}
                    pose = json.loads(original_pose) if isinstance(original_pose, str) else dict(original_pose)
                    pose.update(x=item["x"], y=item["y"], theta=item["yaw"])
                    if "yaw" in pose:
                        pose["yaw"] = item["yaw"]
                    row["pose"] = pose if isinstance(row.get("pose"), dict) else json.dumps(pose, ensure_ascii=False)
                    row.setdefault("pose3d", json.dumps({"x": 0.0, "y": 0.0, "z": 0.0, "q_x": 0.0,
                                                         "q_y": 0.0, "q_z": 0.0, "q_w": 1.0}))
                    row.setdefault("type", 1)
                else:
                    row.update(color="", drawing_type=2 if item["zone_type"] == "wall" else 1, region_type=2,
                               neighbors=[json.dumps(point) for point in item["points"]])
                exported.append(row)
            ids = [_native_id(row["id"]) for row in exported]
            if len(set(ids)) != len(ids):
                raise ValueError("原图包含重复编号，无法安全导出")
            msg[field] = exported
            msg[cursor] = max([int(msg.get(cursor) or 0), *ids])
        return {"map_id": loaded.map_id, "map_name": loaded.map_name, "source": loaded.source,
                "topology_info": [{**header, "topo_msg": msg}, *topo[1:]]}
