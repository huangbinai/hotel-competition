"""Local HTTP loopback only. The fake mapping service rejects any command."""

from __future__ import annotations

import json
import shutil

import pytest
from PIL import Image

from hdu_bridge import hdu_bridge
from hotel_bot.db import Database
from hotel_bot.robot.backend import HduHttpBackend, RobotBackendError
from hotel_bot.robot.map_workspace import MapWorkspaceService
from test_hdu_bridge_and_deploy import _start_real_bridge_http


class MapReads:
    def __init__(self):
        self.calls = []
        self.maps = [
            {"map_id": 301, "map_name": "模拟大堂", "map_version": "4",
             "topology_info": json.dumps([{"topo_msg": {"regions": [], "navi_points": []}}])},
            {"map_id": "302", "map_name": "模拟宴会区", "map_uuid": "map-b", "topology_info": ""},
            {"map_id": "304", "map_name": "无底图"},
        ]

    def call(self, method, payload):
        self.calls.append((method, payload))
        assert method == "GetResourceMaps" and payload == {}
        return {"header": {"code": 0}, "maps": self.maps}


@pytest.fixture
def remote(tmp_path, monkeypatch):
    root = tmp_path / "mock-hdu"
    for mid in ("301", "302", "303"):
        folder = root / mid
        folder.mkdir(parents=True)
        Image.new("RGB", (128, 128), (224, 229, 241)).save(folder / "occupancy_map.png")
        (folder / "occupancy_map.yaml").write_text(
            "resolution: 0.05\norigin: [-3, 3, 0]\nfree_space: [241, 229, 224]\nobstacle: [189, 166, 157]\n",
            encoding="utf-8")
    (root / "302" / "topology_info.json").write_text(
        json.dumps([{"topo_msg": {"navi_points": [{"id": 2, "name": "宴会区入口",
                                                   "pose": {"x": 1, "y": 1, "theta": 0}}]}}]), encoding="utf-8")
    monkeypatch.setattr(hdu_bridge, "MAP_ROOT", root)
    rpc = MapReads()
    bridge = hdu_bridge.Bridge(rpc, allow_motion=False)
    server, thread = _start_real_bridge_http(bridge, token="map-local-test")
    client = HduHttpBackend(f"http://127.0.0.1:{server.server_port}", token="map-local-test")
    db = Database(":memory:")
    db.open()
    ws = MapWorkspaceService(db=db, root_dir=tmp_path, live_root=tmp_path / "no-hdu-on-pc",
                             live_map_id_provider=lambda: "301", simulation=False, bridge_reader=client.read_maps)
    try:
        yield ws, root, rpc, client, bridge
    finally:
        assert all(call == ("GetResourceMaps", {}) for call in rpc.calls)
        assert bridge.health()["active_session_id"] is None and not bridge.allow_motion
        client.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        bridge.close()
        db.close()


def test_pc_reads_only_selected_map_and_never_activates_it(remote):
    ws, root, rpc, client, _ = remote
    listing = ws.list_maps()
    assert listing["active_map_id"] == "301"
    assert [row["map_id"] for row in listing["maps"]] == ["301", "302", "303", "304"]
    assert not listing["maps"][-1]["available"]
    assert len(rpc.calls) == 1
    original = (root / "302" / "topology_info.json").read_bytes()
    second = ws.get_workspace("302")
    assert len(rpc.calls) == 2
    assert second["waypoints"][0]["name"] == "宴会区入口"
    assert second["capabilities"]["editable"] and not second["capabilities"]["pose_navigation"]
    assert ws.get_map_image_png("302") == (root / "302" / "occupancy_map.png").read_bytes()
    wp = ws.create_waypoint({"name": "茶歇区", "x": 0, "y": 0, "arrival": {"speech": "欢迎。"}},
                            map_id="302", expected_revision=second["map_revision"])
    assert len(rpc.calls) == 2 and wp["map_id"] == "302"
    assert (root / "302" / "topology_info.json").read_bytes() == original
    current = ws.get_workspace()
    assert current["map_id"] == "301" and current["capabilities"]["pose_navigation"]
    assert current["waypoints"] == [] and not current["has_overrides"]
    assert not ws.get_workspace("303")["topology_confirmed"]
    assert all("png_base64" not in row and "topology_info" not in row for row in client.read_maps()["maps"])


@pytest.mark.parametrize("points,zones", [
    (None, None),
    ([{"id": 1, "pose": '{"x": 1.0, "y": 1.0, "theta": 0.0}'}], None),
    (None, [{"id": 1, "drawing_type": 2, "neighbors": [{"x": 1, "y": 1}, {"x": 1, "y": 2}]}]),
])
def test_mapping_service_null_repeated_fields_are_empty_and_keep_the_other_layer(remote, points, zones):
    ws, _, rpc, _, _ = remote
    rpc.maps[0]["topology_info"] = json.dumps([{"topo_msg": {
        "rotate_angle": 40.086, "navi_points": points, "regions": zones,
    }}])
    data = ws.get_workspace()
    assert data["topology_confirmed"] and data["capabilities"]["editable"]
    assert len(data["waypoints"]) == len(points or []) and len(data["zones"]) == len(zones or [])
    out = ws.export_topology_info("301")["topology_info"][0]["topo_msg"]
    assert out["navi_points"] == (points or []) and out["regions"] == (zones or [])
    assert out["rotate_angle"] == 40.086


def test_remote_revision_change_and_disappearance_are_not_silent(remote):
    ws, root, rpc, _, _ = remote
    ws.list_maps()
    rpc.maps[0]["map_version"] = "5"
    with pytest.raises(ValueError, match="版本"):
        ws.get_workspace("301")
    ws.list_maps()
    first = ws.get_workspace("301")
    ws.list_maps()
    assert first["map_revision"] == ws.revision("301")
    notifications = []
    ws.on_change = lambda *args: notifications.append(args)
    rpc.maps[0]["topology_info"] = ""
    ws.list_maps()
    current = ws.get_workspace("301")
    assert notifications == [("301", "source_updated", "")]
    assert current["map_revision"] != first["map_revision"]
    assert not current["topology_confirmed"] and not current["capabilities"]["pose_navigation"]
    (root / "301" / "occupancy_map.png").unlink()
    assert not ws.list_maps()["maps"][0]["available"]
    assert not ws.get_workspace("301")["capabilities"]["editable"]


def test_read_only_map_route_is_strict_and_uses_existing_authentication(remote):
    _, root, rpc, client, bridge = remote
    url = "/api/v1/maps"
    for query in ("?map_id=../301", "?map_id=301&map_id=302", "?map_id=", "?path=x", "?map_id=0"):
        assert bridge.dispatch("GET", url + query)[0] == 400
    assert bridge.dispatch("POST", url, {"map_id": "301"})[0] == 404
    unauthenticated = HduHttpBackend(f"http://127.0.0.1:{client.port}")
    try:
        with pytest.raises(RobotBackendError, match="UNAUTHORIZED"):
            unauthenticated.read_maps()
    finally:
        unauthenticated.close()
    assert not rpc.calls
    with pytest.raises(RobotBackendError, match="MAP_NOT_FOUND"):
        client.read_maps("304")
    (root / "301" / "occupancy_map.png").write_bytes(b"invalid")
    with pytest.raises(RobotBackendError, match="MAP_FILE_INVALID"):
        client.read_maps("301")
    rpc.maps.append(dict(rpc.maps[0]))
    with pytest.raises(RobotBackendError, match="MAP_ID_AMBIGUOUS"):
        client.read_maps()


def test_unavailable_bridge_retires_the_cached_map_and_mock_never_calls_it(remote, tmp_path):
    ws, root, rpc, _, _ = remote
    current = ws.get_workspace()
    assert current["capabilities"]["pose_navigation"]
    rpc.maps = None
    assert "桥接" in ws.list_maps()["notice"]
    assert not ws.get_workspace()["capabilities"]["pose_navigation"]
    mock_root = tmp_path / "mock-only"
    shutil.copytree(root, mock_root)
    isolated = MapWorkspaceService(db=ws.db, root_dir=tmp_path, live_root=mock_root,
                                   preferred_map_id="301", simulation=True,
                                   bridge_reader=lambda _: pytest.fail("simulation contacted the bridge"))
    assert isolated.list_maps()["active_map_id"] == "301"
    assert isolated.get_workspace("302")["capabilities"]["editable"]
