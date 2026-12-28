"""Read-only check of the native elevator marker and V2's private corridor binding.

Run from the repository root with ``python -m tools.verify_elevator_point``.
No robot application, navigation command or map write is started.
"""

from __future__ import annotations

import argparse
import json
import math
import subprocess
from typing import Any

from hdu_bridge import map_manager
from hdu_bridge.hdu_bridge import verified_lobby_map


def _one(items: list[dict[str, Any]], label: str) -> dict[str, Any]:
    if len(items) != 1:
        raise ValueError(f"{label}应唯一，实际找到 {len(items)} 项")
    return items[0]


def _pose(x: float, y: float, yaw: float) -> tuple[float, float, float]:
    if not all(type(v) in (int, float) and math.isfinite(v) for v in (x, y, yaw)):
        raise ValueError("站位或朝向不是有效数值")
    return x, y, yaw


def verify(bindings: dict, status: dict, stored_maps: list[dict]) -> dict:
    """Compare the dispatched pose with both native map views, without printing coordinates."""
    mid = verified_lobby_map(bindings)
    uuid = status["current_map_uuid"]
    if not mid or mid != status["current_map_id"] or not uuid:
        raise ValueError("当前地图与一楼绑定不一致")
    current = _one([m for m in status["maps"] if m["is_current"]], "工作地图")
    if current["map_id"] != mid or current["map_uuid"] != uuid or not current["in_map_manager"]:
        raise ValueError("工作图标识与地图管理服务不一致")
    stored = _one([m for m in stored_maps if str(m["map_id"]) == mid and m["map_uuid"] == uuid], "已保存地图")
    entry = bindings["pois"]["elevator"]
    target = entry["target"]
    if entry != bindings["pois"]["restaurant"]:
        raise ValueError("电梯与餐厅没有共用同一站位")
    if (entry["path"] != "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D"
            or target["source"] != "elevator_entrance" or "target_id" in entry["payload"]):
        raise ValueError("带路请求未绑定电梯通道入口")
    x, y, yaw = _pose(target["x"], target["y"], target["yaw"])
    sent = entry["payload"]["pose"]
    if _pose(sent["position"]["x"], sent["position"]["y"], sent["angle"]) != (x, y, yaw):
        raise ValueError("实际发送的目标与绑定站位不一致")

    point = _one([p for p in stored["points"] if p["name"] == "电梯"], "地图电梯点")
    topology = json.loads(current["resource_map_info"]["topology_info"])
    native = _one([p for layer in topology for p in layer["topo_msg"]["navi_points"]
                   if p["name"] == "电梯"], "地图拓扑中的电梯点")
    if native["id"] != point["point_id"]:
        raise ValueError("地图拓扑与点位列表的电梯编号不一致")
    grid = json.loads(current["resource_map_info"]["map_info"])
    scale = grid["resolution"]
    if type(scale) not in (float, int) or not math.isfinite(scale) or scale <= 0:
        raise ValueError("地图分辨率无效")
    pixel = point["pixel_pose"]["position"]
    if (pixel["u"] != round(grid["origin"]["u"] + x * scale)
            or pixel["v"] != round(grid["origin"]["v"] - y * scale)):
        raise ValueError("地图上显示的电梯标记与通道口绑定不一致")
    pos = point["pose"]["position"]
    pose = json.loads(native["pose"])
    for source, (px, py, theta) in (
        ("点位列表", _pose(pos["x"], pos["y"], point["pixel_pose"]["angle"])),
        ("地图拓扑", _pose(pose["x"], pose["y"], pose["theta"])),
    ):
        distance = math.hypot(px - x, py - y)
        angle = abs(math.remainder(theta - yaw, math.tau))
        if distance > 1e-6 or angle > 1e-6:
            raise ValueError(f"{source}与通道口绑定不一致，位置相差 {distance:.4f} 米，朝向相差 {math.degrees(angle):.4f}°")
    return {"map_name": current["map_name"], "point_id": native["id"], "aligned": True}


def check_live(client: map_manager.RemoteClient) -> dict:
    remote = subprocess.check_output(
        ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", client.ssh_host,
         "cat ~/hotel-bot-v2/runtime/bindings-hotel.json"], timeout=20,
    )
    bindings = json.loads(remote)
    if bindings != json.loads(map_manager.DEFAULT_BINDINGS_PATH.read_bytes()):
        raise ValueError("本机与 HDU 的点位绑定文件不同，请先核对版本")
    status = map_manager.query_status(client)
    stored = client.rpc("mapping", "GetStoredMapNames", {})
    if not stored.get("ok"):
        raise map_manager.MapManagerError("无法读取已保存地图列表")
    return verify(bindings, status, stored["payload"]["data"]["map_lists"])


def main() -> int:
    parser = argparse.ArgumentParser(description="只读核对电梯通道口的实机绑定、地图点位和朝向")
    parser.add_argument("--ssh-host", default=map_manager.DEFAULT_SSH_HOST)
    args = parser.parse_args()
    try:
        result = check_live(map_manager.RemoteClient(args.ssh_host))
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError, map_manager.MapManagerError) as exc:
        parser.exit(1, f"电梯点核对失败，{exc}\n")
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
