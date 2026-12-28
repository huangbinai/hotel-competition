"""Synthetic maps only. The actual site map and bindings stay in runtime/."""

from copy import deepcopy
import json
import math

import pytest

from tools.verify_elevator_point import check_live, verify


@pytest.fixture
def site():
    goal = {
        "floor": "1F",
        "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D",
        "target": {"source": "elevator_entrance", "x": 1.25, "y": -0.5, "yaw": 0.75},
        "payload": {"map_id": "123", "pose": {"position": {"x": 1.25, "y": -0.5}, "angle": 0.75}},
    }
    bindings = {"map_id": "123", "pois": {"elevator": goal, "restaurant": deepcopy(goal)}}
    native = {"name": "电梯", "id": 8, "pose": json.dumps({"x": 1.25, "y": -0.5, "theta": 0.75})}
    current = {
        "map_id": "123", "map_uuid": "abc", "map_name": "example", "is_current": True,
        "in_map_manager": True,
        "resource_map_info": {
            "topology_info": json.dumps([{"topo_msg": {"navi_points": [native]}}]),
            "map_info": json.dumps({"origin": {"u": 10, "v": 30}, "resolution": 20}),
        },
    }
    status = {"current_map_id": "123", "current_map_uuid": "abc", "maps": [current]}
    marker = {
        "name": "电梯", "point_id": 8,
        "pose": {"position": {"x": 1.25, "y": -0.5}},
        "pixel_pose": {"position": {"u": 35, "v": 40}, "angle": 0.75},
    }
    return bindings, status, [{"map_id": "123", "map_uuid": "abc", "points": [marker]}]


def test_matching_marker_and_wrapped_heading_are_read_only(site):
    site[2][0]["points"][0]["pixel_pose"]["angle"] -= math.tau
    before = deepcopy(site)
    assert verify(*site) == {"map_name": "example", "point_id": 8, "aligned": True}
    assert site == before


@pytest.mark.parametrize("case", [
    "wrong_map", "other_floor", "stale_restaurant", "old_goal", "payload_changed", "duplicate",
    "missing", "other_id", "old_world", "old_pixel", "old_heading", "old_topology", "nonfinite",
])
def test_inconsistent_elevator_is_rejected(site, case):
    bindings, status, maps = site
    points = maps[0]["points"]
    marker = points[0]
    if case == "wrong_map":
        status["current_map_uuid"] = "different"
    elif case == "other_floor":
        bindings["pois"]["elevator"]["floor"] = "2F"
    elif case == "stale_restaurant":
        bindings["pois"]["restaurant"]["target"]["yaw"] = -1.0
    elif case == "old_goal":
        for entry in bindings["pois"].values():
            entry["payload"]["target_id"] = 8
    elif case == "payload_changed":
        for entry in bindings["pois"].values():
            entry["payload"]["pose"]["position"]["x"] = 2.0
    elif case == "duplicate":
        points.append(deepcopy(marker))
    elif case == "missing":
        points.clear()
    elif case == "other_id":
        marker["point_id"] = 9
    elif case == "old_world":
        marker["pose"]["position"]["x"] += 3
    elif case == "old_pixel":
        marker["pixel_pose"]["position"]["v"] -= 1
    elif case == "old_heading":
        marker["pixel_pose"]["angle"] += math.pi
    elif case == "old_topology":
        info = status["maps"][0]["resource_map_info"]
        layers = json.loads(info["topology_info"])
        layers[0]["topo_msg"]["navi_points"][0]["pose"] = json.dumps({"x": 9, "y": 3, "theta": 0.75})
        info["topology_info"] = json.dumps(layers)
    elif case == "nonfinite":
        marker["pixel_pose"]["angle"] = math.nan
    with pytest.raises(ValueError):
        verify(*site)


def test_check_compares_hdu_binding_before_querying_map(site, monkeypatch, tmp_path):
    from tools import verify_elevator_point as tool

    bindings, status, maps = site
    path = tmp_path / "bindings.json"
    path.write_text(json.dumps(bindings), encoding="utf-8")
    monkeypatch.setattr(tool.map_manager, "DEFAULT_BINDINGS_PATH", path)
    monkeypatch.setattr(tool.subprocess, "check_output", lambda *a, **kw: json.dumps(bindings).encode())
    monkeypatch.setattr(tool.map_manager, "query_status", lambda client: status)
    client = tool.map_manager.RemoteClient("example")
    calls = []

    def read(service, method, body):
        calls.append((service, method, body))
        return {"ok": True, "payload": {"data": {"map_lists": maps}}}

    monkeypatch.setattr(client, "rpc", read)
    assert check_live(client)["aligned"]
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="HDU"):
        check_live(client)
    assert calls == [("mapping", "GetStoredMapNames", {})]
