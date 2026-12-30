"""End-to-end route contracts on two synthetic maps. No live bindings, devices or voice SDK."""

from __future__ import annotations

import io
import itertools
import json
import math
import shutil
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from hotel_bot.config import Settings
from hotel_bot.robot.backend import HduHttpBackend, MockRobotBackend, RobotBackendError
from hotel_bot.web.app import create_app


MID = "mock-hotel-1f"
OTHER = "training-2"
POINTS = {
    "front_desk": (1, 4, 2), "welcome_origin": (2, -3, 3), "ballroom": (3, 12, 5),
    "self_checkin": (4, -1.5, 5), "restroom": (5, 12, -1), "hecheng": (21, 8, 5),
    "charging_station": (100, -4, -2),
}


def _maps(root: Path) -> Path:
    shutil.copytree(Path(__file__).resolve().parents[1] / "config", root / "config")
    points, bindings = [], {}
    for key, (nid, x, y) in POINTS.items():
        points.append({"id": nid, "name": key, "type": 7, "extra": "keep",
                       "pose": json.dumps({"x": x, "y": y, "theta": 0.0})})
        bindings[key] = {"map_id": MID, "floor": "1F",
                         "target": {"source": "map", "id": nid, "x": x, "y": y, "yaw": 0},
                         "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
                         "payload": {"map_id": MID, "target_id": nid, "guide_line_id": 0, "ackerman_mode": False}}
    bindings["elevator"] = {
        "map_id": MID, "floor": "1F", "target": {"source": "elevator_entrance", "x": 10, "y": 2, "yaw": 0},
        "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D",
        "payload": {"map_id": MID, "pose": {"position": {"x": 10, "y": 2}, "angle": 0}, "ackerman_mode": False},
    }
    bindings["luggage"] = bindings["front_desk"]
    bindings["restaurant"] = bindings["elevator"]
    file = root / "synthetic.json"
    file.write_text(json.dumps({"map_id": MID, "pois": bindings}), encoding="utf-8")
    for mid in (MID, OTHER):
        folder = root / "runtime" / "mock_maps" / mid
        folder.mkdir(parents=True)
        img = Image.new("RGB", (600, 320), "white")
        ImageDraw.Draw(img).rectangle([60, 40, 540, 280], fill=(224, 229, 241), outline=(157, 166, 189), width=6)
        img.save(folder / "occupancy_map.png")
        (folder / "occupancy_map.yaml").write_text(
            "resolution: 0.05\norigin: [-10, 10, 0]\nfree_space: [241, 229, 224]\nobstacle: [189, 166, 157]\n",
            encoding="utf-8",
        )
        topo = [{"meta": mid, "topo_msg": {
            "navi_points": points, "cur_point_id": 100, "cur_region_id": 100,
            "regions": [{"id": 100, "name": "原厂边界", "drawing_type": 2,
                         "neighbors": [{"x": 14, "y": 2}, {"x": 14, "y": 4}]}],
            "paths": [{"id": 33}], "qr_points": [{"id": 13}], "user_sn": 12,
        }}]
        (folder / "topology_info.json").write_text(json.dumps(topo), encoding="utf-8")
    return file


class Station:
    def __init__(self, client, ctx):
        self.client, self.robot, self.backend = client, ctx.robot, ctx.backend
        self.ws = ctx.map_workspace
        self.seq = itertools.count(1)

    def state(self):
        headers = {"X-Dashboard-Page": "station", "X-Dashboard-Read": str(next(self.seq))}
        return self.client.get("/api/state", headers=headers).json()

    def command(self, route="goto", **body):
        response = self.client.post(f"/api/robot/{route}", json={
            "motion_revision": self.state()["motion_revision"], **body,
        })
        response.raise_for_status()
        return response.json()

    def selection(self, mid=MID):
        return {"map_id": mid, "map_revision": self.ws.revision(mid)}

    def send_point(self, wp, **changes):
        body = {**self.selection(wp["map_id"]), **{k: wp[k] for k in ("x", "y", "yaw")},
                "waypoint_id": wp["id"], **changes}
        return self.command("goto-pose", **body)

    def sent(self):
        return [c for c in self.backend.commands if c["cmd"] == "navigate"]

    def zone(self, x, y, mid=MID):
        return self.ws.create_zone({"name": "封闭区", "zone_type": "forbidden", "points": [
            {"x": x + dx, "y": y + dy} for dx, dy in ((-0.7, -0.7), (0.7, -0.7), (0.7, 0.7), (-0.7, 0.7))
        ]}, map_id=mid)

    def wait(self, phase):
        end = time.monotonic() + 3
        while True:
            active = self.robot.state.get_active_task() or {}
            if active.get("phase") == phase:
                return active
            assert time.monotonic() < end, active
            time.sleep(0.005)


@pytest.fixture
def station(tmp_path):
    cfg = Settings(root=tmp_path, bindings_path=str(_maps(tmp_path)), mock=True, voice_enabled=False, llm_api_key="")
    app = create_app(cfg, mock=True, enable_voice=False, mock_auto_complete_nav_sec=None)
    with TestClient(app) as client:
        assert isinstance(app.state.backend, MockRobotBackend)
        app.state.robot.nav_poll_interval_sec = 0.01
        app.state.robot.return_dwell_sec = 10
        yield Station(client, app.state)


def test_map_selection_edits_exports_and_resets_only_the_selected_map(station):
    s = station
    c = s.client
    (s.ws.live_root / "cache").mkdir()
    catalog = c.get("/api/map/list").json()
    assert catalog["active_map_id"] == MID
    assert [row["map_id"] for row in catalog["maps"]] == [MID, OTHER]
    other = c.get("/api/map/workspace", params={"map_id": OTHER}).json()
    assert other["capabilities"]["editable"] and not other["capabilities"]["pose_navigation"]
    assert not other["hotel_catalog_available"] and not other["welcome_origin_available"]
    current = s.ws.get_workspace(MID)
    assert current["hotel_catalog_available"] and current["welcome_origin_available"]
    assert all(not w["poi_id"] for w in other["waypoints"])
    url = "/api/map/waypoints"
    q = {"map_id": OTHER, "revision": other["map_revision"]}
    payload = {"name": "另一张图的茶歇区", "x": 5.497, "y": 4.92, "arrival": {"speech": "欢迎享用茶点"}}
    saved = c.post(url, params=q, json=payload).json()
    point = saved["waypoint"]
    assert saved["workspace"]["map_id"] == OTHER and point["arrival"]["speech"] == "欢迎享用茶点"
    assert c.post(url, params=q, json=payload).status_code == 409
    assert not s.ws.get_workspace(MID)["has_overrides"]
    assert s.send_point(point)["error"] == "MAP_MISMATCH"
    assert not s.sent()
    q["revision"] = saved["workspace"]["map_revision"]
    export = c.get("/api/map/export-topology", params=q).json()["topology_info"][0]
    msg = export["topo_msg"]
    assert export["meta"] == OTHER and msg["paths"] == [{"id": 33}] and msg["qr_points"] == [{"id": 13}]
    assert msg["navi_points"][0]["extra"] == "keep" and msg["user_sn"] == 12
    assert len({w["id"] for w in msg["navi_points"]}) == len(POINTS) + 1 and msg["cur_point_id"] > 100
    assert not c.post("/api/map/reset", params=q).json()["has_overrides"]
    assert c.get("/api/map/workspace", params={"map_id": "../unrelated"}).status_code == 400
    assert c.get("/api/map/workspace", params={"map_id": "missing"}).status_code == 404


@pytest.mark.parametrize("error", [
    {"header": {"code": 1}}, {"header": {"code": False}}, {"success": False},
    {"state": "CommonState_FAILED"}, {"code": "ERROR"}, {"duplicate": True},
])
def test_local_map_rpc_rejects_failed_or_ambiguous_catalog(station, monkeypatch, error):
    ws = station.ws
    path = ws.live_root / MID / "topology_info.json"
    item = {"map_id": MID, "topology_info": path.read_text(encoding="utf-8")}
    path.unlink()
    ws.simulation = False
    ws._live_map_id_provider = lambda: MID
    ws._mapping_rpc_url = "http://mapping.invalid/GetResourceMaps"
    reply = {"header": {"code": "0"}, "maps": [item]}
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: io.BytesIO(json.dumps(reply).encode()))
    ws.list_maps()
    live = ws.get_workspace(MID)
    assert live["topology_confirmed"] and live["capabilities"]["pose_navigation"]
    if error.get("duplicate"):
        reply["maps"].append(dict(item, topology_info="[]"))
    else:
        reply.update(error)
    ws.list_maps()
    invalid = ws.get_workspace(MID)
    assert invalid["map_revision"] != live["map_revision"]
    assert not invalid["topology_confirmed"] and not invalid["capabilities"]["pose_navigation"]
    assert not station.sent()


@pytest.mark.parametrize("mixed", [False, True])
def test_legacy_binding_map_is_inferred_only_for_one_consistent_map(station, mixed):
    ws = station.ws
    entries = json.loads(ws.bindings_path.read_text(encoding="utf-8"))["pois"]
    if mixed:
        entries["welcome_origin"]["map_id"] = OTHER
    ws.bindings_path.write_text(json.dumps({"goals": entries}), encoding="utf-8")
    ws._load_bindings()
    ws._preferred_map_id = MID
    current = ws.get_workspace(MID)
    second = ws.get_workspace(OTHER)
    assert current["hotel_catalog_available"] is not mixed
    assert current["welcome_origin_available"] is not mixed
    assert any(p["poi_id"] == "front_desk" for p in current["waypoints"]) is not mixed
    assert not second["hotel_catalog_available"] and not second["welcome_origin_available"]
    assert not any(p["poi_id"] for p in second["waypoints"])


def test_unbound_native_point_uses_map_specific_pose_and_history(station):
    s = station
    s.backend.mock_telemetry["map_id"] = OTHER
    s.ws._preferred_map_id = OTHER
    info = s.ws.get_workspace(OTHER)
    assert info["capabilities"]["pose_navigation"] and not info["welcome_origin_available"]
    native = next(w for w in info["waypoints"] if w["native_id"] == 1)
    assert not native["poi_id"]
    assert s.send_point(native, auto_return=False)["ok"]
    task = s.wait("NAVIGATING")
    assert task["map_id"] == OTHER and task["waypoint_id"] == native["id"] and not task["auto_return"]
    recent = s.state()["recent_dispatches"][0]
    assert recent["map_id"] == OTHER and recent["destination_id"] == native["id"]
    s.backend.complete_nav(task["task_id"])
    s.wait(None)
    assert len(s.sent()) == 1


def test_refresh_retires_only_replaced_or_removed_sources(station, monkeypatch):
    s = station
    # Even if a test directory exists and an RPC URL is supplied, simulation never contacts it.
    s.ws._mapping_rpc_url = "http://invalid.example"
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **kw: pytest.fail("unexpected map RPC"))
    current = s.ws.get_workspace()
    old = s.ws.get_workspace(OTHER)
    path = s.ws.live_root / OTHER / "topology_info.json"
    source = json.loads(path.read_text(encoding="utf-8"))
    source[0]["topo_msg"]["navi_points"][0]["name"] = "新入口"
    path.write_text(json.dumps(source), encoding="utf-8")
    s.ws.list_maps()
    updated = s.ws.get_workspace(OTHER)
    assert updated["map_revision"] != old["map_revision"]
    assert updated["waypoints"][0]["name"] == "新入口"
    assert s.client.get(old["image_url"]).status_code == 409
    assert s.ws.get_workspace()["map_revision"] == current["map_revision"]
    assert s.ws.get_workspace(OTHER)["map_revision"] == updated["map_revision"]
    (path.parent / "occupancy_map.png").unlink()
    listing = s.ws.list_maps()
    assert not next(m["available"] for m in listing["maps"] if m["map_id"] == OTHER)
    assert s.client.get("/api/map/workspace", params={"map_id": OTHER}).status_code == 404
    assert not s.sent()


def test_map_resource_refresh_honours_new_topology_and_missing_localization(station, monkeypatch):
    s = station
    ws = s.ws
    path = ws.live_root / OTHER / "topology_info.json"
    source = json.loads(path.read_text(encoding="utf-8"))
    path.unlink()
    ws.simulation = False
    ws._live_map_id_provider = lambda: None
    monkeypatch.setattr(ws, "_resource_maps", lambda: {OTHER: {
        "map_id": OTHER, "map_name": "练习区", "topology_info": json.dumps(source)}})
    assert ws.list_maps()["active_map_id"] is None
    original = ws.get_workspace(OTHER)
    assert original["map_name"] == "练习区" and original["capabilities"]["editable"]
    assert not original["capabilities"]["pose_navigation"] and not original["active_map_id"]
    source[0]["topo_msg"]["navi_points"][0]["name"] = "侧门"
    ws._live_map_id_provider = lambda: OTHER
    ws.list_maps()
    updated = ws.get_workspace(OTHER)
    assert updated["waypoints"][0]["name"] == "侧门" and updated["capabilities"]["pose_navigation"]
    assert updated["map_revision"] != original["map_revision"]
    with pytest.raises(ValueError, match="地图已更新"):
        ws.reset_defaults(map_id=OTHER, expected_revision=original["map_revision"])
    monkeypatch.setattr(ws, "_resource_maps", lambda: {})
    ws.list_maps()
    assert not ws.get_workspace(OTHER)["capabilities"]["pose_navigation"]
    assert not s.sent()


def test_missing_active_map_can_recover_without_a_restart(station):
    s = station
    s.ws.simulation = False
    s.ws._live_map_id_provider = lambda: MID
    png = s.ws.live_root / MID / "occupancy_map.png"
    image = png.read_bytes()
    png.unlink()
    missing = s.ws.get_workspace()
    assert not missing["capabilities"]["editable"] and not missing["capabilities"]["pose_navigation"]
    png.write_bytes(image)
    s.ws.list_maps()
    restored = s.ws.get_workspace()
    assert restored["map_revision"] != missing["map_revision"]
    assert restored["capabilities"]["editable"] and restored["capabilities"]["pose_navigation"]
    assert not s.sent()


@pytest.mark.parametrize("invalid", [{"regions": {}}, {"navi_points": [None]}, {"regions": False},
                                     {"regions": [{"id": 2, "drawing_type": 9, "neighbors": [
                                         {"x": 1, "y": 1}, {"x": 2, "y": 2}, {"x": 3, "y": 1}]}]},
                                     {"regions": [{"id": 2, "neighbors": []}]},
                                     {"navi_points": [{"id": 7}, {"id": 7}]}])
def test_malformed_map_never_reuses_previous_topology(station, invalid):
    s = station
    s.ws.simulation = False
    s.ws._live_map_id_provider = lambda: MID
    old = s.ws.get_workspace()
    path = s.ws.live_root / MID / "topology_info.json"
    path.write_text(json.dumps([{"topo_msg": invalid}]), encoding="utf-8")
    s.ws.list_maps()
    current = s.ws.get_workspace()
    assert current["map_revision"] != old["map_revision"]
    assert not current["capabilities"]["pose_navigation"] and not current["topology_confirmed"]
    assert s.client.get(old["image_url"]).status_code == 409
    assert not s.sent()


def test_extra_topology_layers_must_not_silently_remove_a_safety_boundary(station):
    s = station
    path = s.ws.live_root / MID / "topology_info.json"
    layers = json.loads(path.read_text(encoding="utf-8"))
    layers.insert(0, {"topo_msg": {"navi_points": [], "regions": []}})
    path.write_text(json.dumps(layers), encoding="utf-8")
    s.ws.simulation = False
    s.ws._live_map_id_provider = lambda: MID
    s.ws.list_maps()
    info = s.ws.get_workspace(MID)
    assert not info["topology_confirmed"] and not info["capabilities"]["pose_navigation"]
    assert not s.sent()


def test_physical_target_and_aliases_obey_tombstones_and_zones(station):
    s = station
    s.ws.delete_waypoint("builtin:front_desk")
    for poi in ("front_desk", "luggage"):
        assert s.command(poi_id=poi)["error"] == "POI_DISABLED"
    s.zone(12, -1)
    for poi in ("restroom", "niandai"):
        assert s.robot.goto_poi(poi)["error"] == "IN_FORBIDDEN_ZONE"
    s.zone(10, 2)
    assert s.command("goto-dining", dining_id="yunhe")["error"] == "IN_FORBIDDEN_ZONE"
    assert s.robot.start_lobby_tour(["ballroom", "restaurant"])["error"] == "IN_FORBIDDEN_ZONE"
    assert not s.sent()


@pytest.mark.parametrize("kind,name", [(2, "设备停靠位"), ("2", "设备停靠位"), (1, "回充点"), (1, "Charging Dock")])
def test_native_charging_point_is_restricted_without_any_hotel_binding(station, kind, name):
    s = station
    path = s.ws.live_root / MID / "topology_info.json"
    layers = json.loads(path.read_text(encoding="utf-8"))
    layers[0]["topo_msg"]["navi_points"].append({
        "id": 17, "name": name, "type": kind, "pose": {"x": 6.0, "y": 2.0, "theta": 0.0},
    })
    path.write_text(json.dumps(layers), encoding="utf-8")
    s.ws.list_maps()
    wp = next(w for w in s.ws.get_workspace()["waypoints"] if w["native_id"] == 17)
    assert not wp["poi_id"] and wp["category"] == "ops"
    with pytest.raises(ValueError, match="运维"):
        s.ws.update_waypoint(wp["id"], {"name": "新点位"})
    with pytest.raises(ValueError, match="运维"):
        s.ws.delete_waypoint(wp["id"])
    assert s.send_point(wp)["error"] == "OPS_ONLY_POI"
    assert s.command("goto-pose", x=6.1, y=2.0, **s.selection())["error"] == "OPS_ONLY_POI"
    assert not s.sent()


@pytest.mark.parametrize("misaligned", [False, True])
def test_elevator_pose_and_native_marker_share_one_protected_stop(station, misaligned):
    s = station
    source = s.ws.live_root / MID / "topology_info.json"
    layers = json.loads(source.read_text(encoding="utf-8"))
    msg = layers[0]["topo_msg"]
    msg["navi_points"].append({"id": "8", "name": "电梯", "pose": {
        "x": 10.0001 if misaligned else 10, "y": 2, "theta": math.tau}})
    msg["regions"][0]["id"] = "100"
    source.write_text(json.dumps(layers), encoding="utf-8")
    s.ws.list_maps()
    ws = s.ws.get_workspace()
    point = next(w for w in ws["waypoints"] if w["poi_id"] == "elevator")
    assert point["id"] == "builtin:pt_8" and point["enabled"] != misaligned
    assert ("elevator" in ws["disabled_pois"]) == misaligned
    with pytest.raises(ValueError):
        s.ws.update_waypoint(point["id"], {"x": 10.5})
    if misaligned:
        with pytest.raises(ValueError):
            s.ws.update_waypoint(point["id"], {"enabled": True})
    else:
        top = s.ws.export_topology_info()["topology_info"][0]["topo_msg"]
        assert top["regions"][0]["id"] == "100" and top["navi_points"][-1]["id"] == "8"
        sent = s.send_point(point)
        assert sent["ok"] and sent["target_poi"] == "elevator"
        assert s.sent()[-1]["goal"]["payload"]["pose"]["angle"] == 0
        s.command("cancel", owner_id=sent["owner_id"], return_origin=False)
        s.ws.delete_waypoint(point["id"])
    assert "elevator" in s.ws.get_workspace()["disabled_pois"]
    before = len(s.sent())
    assert s.command("goto-dining", dining_id="yunhe")["error"] == "POI_DISABLED"
    assert s.robot.goto_poi("restaurant")["error"] == "POI_DISABLED"
    assert len(s.sent()) == before


def test_concurrent_source_refresh_and_stale_exports(station, monkeypatch):
    s = station
    build = s.ws._try_load_live
    source = s.ws.live_root / OTHER / "topology_info.json"
    calls = []

    def refresh_during_load(mid):
        loaded = build(mid)
        if mid == OTHER:
            calls.append(mid)
            if len(calls) == 1:
                layers = json.loads(source.read_text(encoding="utf-8"))
                layers[0]["topo_msg"]["navi_points"][0]["name"] = "新标记"
                source.write_text(json.dumps(layers), encoding="utf-8")
            s.ws.list_maps()
        return loaded

    monkeypatch.setattr(s.ws, "_try_load_live", refresh_during_load)
    ws = s.ws.get_workspace(OTHER)
    assert ws["waypoints"][0]["name"] == "新标记" and len(calls) == 2
    s.ws.create_waypoint({"x": 3, "y": 3, "name": "新增服务台"}, map_id=OTHER)
    for read in (s.ws.get_map_image_png, s.ws.export_topology_info):
        with pytest.raises(ValueError, match="地图已更新"):
            read(OTHER, expected_revision=ws["map_revision"])


def test_dashboard_requires_complete_map_selection_before_dispatch(station):
    s = station
    assert s.command(poi_id="front_desk", map_id=MID)["error"] == "MAP_CHANGED"
    assert s.command("goto-dining", dining_id="yunhe", map_revision="old")["error"] == "MAP_CHANGED"
    assert s.command("goto-pose", x=2, y=2, map_id=MID)["error"] == "MAP_CHANGED"
    assert not s.sent()


def test_old_cards_forged_ids_ops_and_fixed_stations_cannot_dispatch(station):
    s = station
    custom = s.ws.create_waypoint({"name": "茶歇区", "x": 2, "y": 3})
    old = s.selection()
    s.ws.update_waypoint(custom["id"], {"x": 2.5})
    assert s.send_point(custom, **old)["error"] == "MAP_CHANGED"
    assert s.send_point(custom)["error"] == "MAP_CHANGED"
    s.ws.delete_waypoint(custom["id"])
    assert s.send_point(custom)["error"] == "POI_DISABLED"
    for payload in ({"category": "builtin"}, {"poi_id": "self_checkin"}, {"arrival": {"gesture": "/tmp/x.mcap"}},
                    {"arrival": {"expression": "hotel_banner_clearance_warn"}}, {"arrival": {"clearance_m": "0.1"}},
                    {"arrival": {"speech": "房号是1234"}}, {"note": "电话13800000000"}):
        with pytest.raises(ValueError):
            s.ws.create_waypoint({"name": "临时点", "x": 2, "y": 3, **payload})
    with pytest.raises(ValueError):
        s.ws.update_waypoint("builtin:hecheng", {"x": 3})
    with pytest.raises(ValueError):
        s.ws.update_zone("builtin:region_100", {"enabled": False})
    assert s.command("goto-pose", x=-4, y=-2)["error"] == "OPS_ONLY_POI"
    assert not s.sent()


def test_unsafe_start_zone_geometry_and_preview_corners(station):
    s = station
    for pose in ({}, {"x": -50, "y": 2}, {"x": True, "y": 2}):
        assert not s.ws.validate_point(1, 2, robot_pose=pose)["allowed"]
    for coords in (((0, 0), (1, 1), (2, 2)), ((0, 0), (2, 2), (0, 2), (3, 0)), ((0, 0), (1, 1), (math.inf, 0))):
        with pytest.raises(ValueError):
            s.ws.create_zone({"name": "无效", "zone_type": "forbidden", "points": [{"x": x, "y": y} for x, y in coords]})
    s.ws.create_zone({"name": "围挡", "points": [{"x": 2, "y": -1}, {"x": 2, "y": 1}]})
    path = s.ws.validate_point(5, 0, robot_pose={"x": 0, "y": 0})["preview_path"]
    assert len(path) >= 3
    for a, b in zip(path, path[1:]):
        for i in range(101):
            x, y = (a[k] + (b[k] - a[k]) * i / 100 for k in ("x", "y"))
            assert math.hypot(abs(x - 2), max(0, abs(y) - 1)) >= 0.35
    s.robot.state.mock = False
    try:
        assert s.robot.goto_poi("front_desk")["error"] == "WALL_SYNC_UNCONFIRMED"
        assert not s.sent()
    finally:
        s.robot.state.mock = True


def test_in_flight_edit_stops_affected_leg_only(station):
    s = station
    original = s.command(poi_id="luggage")
    assert original["ok"]
    s.zone(4, 2, OTHER)
    assert s.wait("NAVIGATING")["task_id"] == original["task_id"]
    s.zone(4, 2)
    assert s.wait(None) == {}
    assert s.backend.nav_states[original["task_id"]] == "CANCELLED"
    assert not s.robot.goto_poi("front_desk")["ok"]
    assert len(s.sent()) == 1


@pytest.mark.parametrize("outbound", ["front_desk", "welcome_origin"])
def test_pause_resume_cancel_and_replacement_use_fresh_ownership(station, outbound):
    s = station
    original = s.command(poi_id=outbound)
    held = s.command("nav/pause", owner_id=original["owner_id"])
    resumed = s.command("nav/resume", hold_id=held["hold_id"])
    assert resumed["ok"] and resumed["task_id"] != original["task_id"]
    assert resumed["phase"] == ("NAVIGATING" if outbound == "front_desk" else "RETURNING_ORIGIN")
    held2 = s.command("nav/pause", owner_id=original["owner_id"])
    assert not s.command(poi_id="ballroom", hold_id=held["hold_id"])["ok"]
    s.zone(12, 5)
    denied = s.command(poi_id="ballroom", hold_id=held2["hold_id"])
    assert not denied["ok"] and denied["route_retained"]
    assert s.wait("WAITING_GUEST")["poi_id"] == outbound
    new = s.command(poi_id="restroom", hold_id=held2["hold_id"])
    assert new["ok"] and new["poi_id"] == "restroom"
    assert not s.command("nav/resume", hold_id=held2["hold_id"])["ok"]
    assert s.command("cancel", owner_id=new["owner_id"], return_origin=False)["ok"]
    assert not s.robot.state.get_active_task()
    another = s.command(poi_id="hecheng")
    assert another["ok"] and another["owner_id"] != new["owner_id"]
    assert not s.command("cancel", owner_id=new["owner_id"], return_origin=False)["ok"]
    assert s.wait("NAVIGATING")["task_id"] == another["task_id"]


def test_cancel_with_blocked_origin_reports_stop_but_no_return(station):
    s = station
    s.zone(-3, 3)
    started = s.command(poi_id="front_desk")
    result = s.command("cancel", owner_id=started["owner_id"], return_origin=True)
    assert result["stopped"] and not result["ok"] and not result["returning_origin"]
    assert result["return_error"] == "IN_FORBIDDEN_ZONE"
    assert not s.robot.state.get_active_task() and len(s.sent()) == 1


@pytest.mark.parametrize("target", ["custom", "builtin", "voice"])
def test_resume_replans_unrelated_edits_but_never_follows_a_moved_or_reprogrammed_target(station, target):
    s = station
    if target == "custom":
        wp = s.ws.create_waypoint({"name": "茶歇台", "x": 3, "y": 2, "arrival": {"speech": "欢迎享用茶点。"}})
        started = s.send_point(wp)
    elif target == "voice":
        started = s.robot.goto_poi("luggage", voice_session="lobby")
    else:
        started = s.command(poi_id="front_desk", **s.selection())
    assert started["ok"]
    owner = started["owner_id"]
    held = s.command("nav/pause", owner_id=owner)
    s.ws.create_waypoint({"name": "南门入口", "x": 6, "y": 4})
    assert s.command("nav/resume", hold_id=held["hold_id"])["ok"]
    held = s.command("nav/pause", owner_id=owner)
    if target == "custom":
        s.ws.update_waypoint(wp["id"], {"arrival": {"gesture": "wave_hands"}})
    else:
        s.ws.update_waypoint("builtin:front_desk", {"x": 5.0})
    rejected = s.command("nav/resume", hold_id=held["hold_id"])
    assert rejected["error"] == "MAP_CHANGED" and rejected["route_retained"]
    assert s.wait("WAITING_GUEST")["owner_id"] == owner and len(s.sent()) == 2
    assert s.command("cancel", owner_id=owner, hold_id=held["hold_id"], return_origin=False)["ok"]


def test_unapproved_arrival_resource_cannot_use_the_lower_clearance_tier(station):
    s = station
    s.backend.mock_telemetry["min_obstacle_m"] = 1.0
    result = s.robot.play_arrival_mcap("unregistered.mcap")
    assert not result["ok"] and result["error"] == "UNKNOWN_GESTURE"
    assert not any(c["cmd"] == "play_mcap" for c in s.backend.commands)


@pytest.mark.parametrize("gesture,distance,expected,channel", [
    ("point_left", 0.49, "clearance_blocked", None), ("point_front", 0.5, "completed", "play_mcap"),
    ("bow_welcome", 1.99, "clearance_blocked", None), ("wave_hands", 2, "completed", "play_action"),
    ("", 0.1, "disabled", None),
])
def test_waypoint_tasks_use_approved_resources_and_real_receipts(station, gesture, distance, expected, channel):
    s = station
    data = {"name": "茶歇处", "x": 5.497, "y": 4.92, "yaw": 0.3721,
            "arrival": {"speech": "Tea is ready.", "lang": "en", "expression": "hotel_expr_smile", "gesture": gesture}}
    wp = s.client.post("/api/map/waypoints", json=data).json()["waypoint"]
    assert s.ws.db.get_map_waypoint(MID, wp["id"])["arrival"] == data["arrival"]
    s.backend.mock_min_obstacle_m = distance
    sent = s.send_point(wp, label="self_checkin")
    assert sent["ok"] and sent["custom_label"] == data["name"]
    s.backend.complete_nav(sent["task_id"])
    s.wait(None)
    receipt = s.robot.state.snapshot()["last_waypoint_arrival"]
    safety_warning = gesture == "bow_welcome" and expected == "clearance_blocked"
    assert receipt["speech"] == "completed"
    assert receipt["expression"] in (("shown", "deferred") if safety_warning else ("shown",))
    assert receipt["gesture"] == expected
    recent = s.robot.state.snapshot()["recent_dispatches"][0]
    assert recent["destination_id"] == wp["id"] and recent["map_id"] == MID
    tts = [c for c in s.backend.commands if c["cmd"] == "play_tts"]
    assert [(c["text"], c["lang"]) for c in tts] == [("Tea is ready.", "en")]
    actions = [c for c in s.backend.commands if c["cmd"] in ("play_action", "play_mcap")]
    assert [c["cmd"] for c in actions] == ([channel] if channel else [])
    if channel:
        assert actions[0]["clearance_m"] == (0.5 if channel == "play_mcap" else 2)
    assert s.backend.last_head_screen == ("hotel_banner_clearance_warn" if safety_warning else "hotel_expr_smile")


def test_silent_waypoint_and_reset_to_default_survive_pause(station):
    s = station
    wp = s.ws.create_waypoint({"name": "等候区", "x": 3, "y": 1, "arrival": {}})
    sent = s.send_point(wp)
    held = s.command("nav/pause", owner_id=sent["owner_id"])
    resumed = s.command("nav/resume", hold_id=held["hold_id"])
    s.backend.complete_nav(resumed["task_id"])
    s.wait(None)
    assert not [c for c in s.backend.commands if c["cmd"] in ("play_tts", "play_mcap", "play_action")]
    wp = s.client.put(f"/api/map/waypoints/{wp['id']}", json={"arrival": None}).json()["waypoint"]
    sent = s.send_point(wp)
    s.backend.complete_nav(sent["task_id"])
    s.wait(None)
    assert [c["text"] for c in s.backend.commands if c["cmd"] == "play_tts"] == ["已到达等候区。"]


def test_slow_screen_and_voice_yield_do_not_block_gesture_or_allow_late_speech(station, monkeypatch):
    s = station
    entered, finish, moved = threading.Event(), threading.Event(), threading.Event()
    display, point = s.backend.play_head_screen, s.backend.play_mcap

    def delayed(asset, *args, **kwargs):
        if asset == "hotel_expr_welcome":
            entered.set()
            assert finish.wait(3)
        return display(asset, *args, **kwargs)

    def mark_move(*args, **kwargs):
        moved.set()
        return point(*args, **kwargs)

    monkeypatch.setattr(s.backend, "play_head_screen", delayed)
    monkeypatch.setattr(s.backend, "play_mcap", mark_move)
    s.robot.set_voice_busy_checker(lambda: True)
    original = s.command(poi_id="front_desk")
    s.backend.complete_nav(original["task_id"])
    try:
        assert entered.wait(1) and moved.wait(0.5)
        reply = s.robot.cancel_nav(owner_id=original["owner_id"], return_origin=True)
        assert reply["phase"] == "GUEST_STOPPING" and not reply["returning_origin"]
    finally:
        finish.set()
    s.wait(None)
    assert not [c for c in s.backend.commands if c["cmd"] == "play_tts"]
    assert len(s.sent()) == 1


def test_unconfirmed_custom_action_cancels_return(station, monkeypatch):
    s = station
    wp = s.ws.create_waypoint({"name": "茶歇", "x": 5, "y": 4, "arrival": {"gesture": "point_right"}})
    monkeypatch.setattr(s.backend, "action_status", lambda cmd: {"ok": True, "cmd_id": "unrelated", "status": "COMPLETED"})
    s.robot.return_dwell_sec = 0
    started = s.send_point(wp, auto_return=True)
    s.backend.complete_nav(started["task_id"])
    s.wait(None)
    assert s.robot.state.snapshot()["last_waypoint_arrival"]["gesture"] == "unconfirmed"
    assert len(s.sent()) == 1 and any(c["cmd"] == "stop_aimdk" for c in s.backend.commands)


@pytest.mark.parametrize("method,gesture,error", [
    ("play_mcap", "point_left", "BRIDGE_TIMEOUT"),
    ("play_action", "wave_hands", "BRIDGE_UNAVAILABLE"),
    ("play_action", "wave_hands", "UPSTREAM_UNCONFIRMED"),
])
def test_lost_action_ack_after_submission_brakes_and_never_returns(station, monkeypatch, method, gesture, error):
    s = station
    wp = s.ws.create_waypoint({"name": "阅读区", "x": 5, "y": 4, "arrival": {"gesture": gesture}})
    original = getattr(s.backend, method)

    def lose_ack(*args, **kwargs):
        original(*args, **kwargs)
        raise RobotBackendError(error, "mock lost response")

    monkeypatch.setattr(s.backend, method, lose_ack)
    s.robot.return_dwell_sec = 0
    sent = s.send_point(wp, auto_return=True)
    s.backend.complete_nav(sent["task_id"])
    s.wait(None)
    assert s.robot.state.snapshot()["last_waypoint_arrival"]["gesture"] == "unconfirmed"
    assert len(s.sent()) == 1
    assert [c["cmd"] for c in s.backend.commands if c["cmd"] in (method, "stop_aimdk")] == [method, "stop_aimdk"]


@pytest.mark.parametrize("bad_stop", [{"ok": True, "accepted": False}, {"ok": True, "cached": True}])
def test_invalid_action_stop_ack_holds_route_until_staff_rechecks(station, monkeypatch, bad_stop):
    s = station
    point = s.ws.create_waypoint({"name": "阅读区", "x": 5, "y": 4, "arrival": {"gesture": "point_left"}})
    monkeypatch.setattr(s.backend, "action_status", lambda cmd: {"ok": True, "cmd_id": "other", "status": "COMPLETED"})
    with monkeypatch.context() as m:
        m.setattr(s.backend, "stop_aimdk", lambda *args, **kwargs: bad_stop)
        first = s.send_point(point, auto_return=True)
        s.backend.complete_nav(first["task_id"])
        held = s.wait("STOP_UNCONFIRMED")
        assert s.robot.state.motion_paused and held["owner_id"] == first["owner_id"]
        assert not s.command(poi_id="front_desk", **s.selection())["ok"]
    result = s.command("nav/pause", owner_id=held["owner_id"], hold_id=held["hold_id"])
    assert result["ok"] and result["phase"] == "ENDED"
    assert s.robot.state.motion_paused and len(s.sent()) == 1


@pytest.mark.parametrize("channel,key", [("action", "cmd_id"), ("tts", "trace_id")])
@pytest.mark.parametrize("echo", [None, "other"])
def test_bridge_playback_receipt_belongs_to_the_sent_command(monkeypatch, channel, key, echo):
    backend = HduHttpBackend("http://127.0.0.1")

    def mismatched(endpoint, payload, **kwargs):
        assert endpoint == f"aimdk/{channel}" and payload[key] != echo
        return {"ok": True, "accepted": True, "status": "COMPLETED", **({key: echo} if echo else {})}

    monkeypatch.setattr(backend, "_leased_request", mismatched)
    try:
        with pytest.raises(RobotBackendError, match="UNCONFIRMED"):
            if channel == "action":
                backend.play_action("action", "wave_hands")
            else:
                backend.play_tts("欢迎光临。")
    finally:
        backend.close()


@pytest.mark.parametrize("speech,gesture,method", [
    ({"trace_id": "a", "status": "FINISHED"}, {"ok": True, "cached": True}, "play_mcap"),
    ({"ok": True, "trace_id": "a", "status": "FAILED", "tts_status": "FINISHED"}, {}, "play_action"),
    ({"ok": True, "cmd_id": "not-a-trace", "status": "FINISHED"}, {"ok": True, "cached": True}, "play_action"),
])
def test_immediate_ambiguous_channel_replies_cannot_authorize_a_return(station, monkeypatch, speech, gesture, method):
    s = station
    wp = s.ws.create_waypoint({"name": "阅读区", "x": 5, "y": 4, "arrival": {
        "speech": "请在此阅读。", "gesture": "point_left" if method == "play_mcap" else "wave_hands"}})
    monkeypatch.setattr(s.backend, "play_tts", lambda *a, **kw: speech)
    monkeypatch.setattr(s.backend, method, lambda *a, **kw: {**gesture, "cmd_id": "b", "status": "COMPLETED"})
    s.robot.return_dwell_sec = 0
    started = s.send_point(wp, auto_return=True)
    s.backend.complete_nav(started["task_id"])
    s.wait(None)
    receipt = s.robot.state.snapshot()["last_waypoint_arrival"]
    assert receipt["gesture"] == "unconfirmed" and receipt["speech"] != "completed"
    assert len(s.sent()) == 1 and any(c["cmd"] == "stop_aimdk" for c in s.backend.commands)


@pytest.mark.parametrize("case", ["mismatched", "cached", "moving", "stale"])
def test_no_arrival_on_stale_success_or_unconfirmed_wheels(station, monkeypatch, case):
    s = station
    s.robot.nav_stop_timeout_sec = 0.08
    if case in ("mismatched", "cached"):
        monkeypatch.setattr(s.backend, "pnc_state", lambda tid: {
            "ok": True, "state": "SUCCEEDED", "task_id": tid if case == "cached" else tid + 1,
            "cached": case == "cached",
        })
    sent = s.command(poi_id="front_desk")
    if case == "moving":
        s.backend.mock_telemetry["stationary"] = False
    if case == "stale":
        s.backend.mock_telemetry["velocity_sample_ms"] = 100
    s.backend.complete_nav(sent["task_id"])
    if case == "cached":
        time.sleep(0.08)
        assert s.robot.state.get_active_task()["phase"] == "NAVIGATING"
    else:
        s.wait(None if case == "mismatched" else "STOP_UNCONFIRMED")
    assert not any(c["cmd"] in ("play_tts", "play_mcap", "play_action") for c in s.backend.commands)
    assert len(s.sent()) == 1


def test_return_can_be_interrupted_without_reusing_the_old_arrival_task(station):
    s = station
    s.robot.return_dwell_sec = 0
    point = s.ws.create_waypoint({"name": "等候区", "x": 3, "y": 1, "arrival": {"speech": "请在这里稍候。"}})
    original = s.send_point(point, auto_return=True)
    s.backend.complete_nav(original["task_id"])
    ret = s.wait("RETURNING_ORIGIN")
    assert not ret["custom_label"] and not ret["waypoint_id"] and ret["target_x"] is None
    paused = s.robot.pause_nav(owner_id=ret["owner_id"])
    assert ret["arrival_task"]["speech"] == "completed"
    s.zone(12, 5)
    denied = s.command(poi_id="ballroom", hold_id=paused["hold_id"])
    assert denied["route_retained"] and not denied["ok"]
    held = s.wait("WAITING_GUEST")
    assert held["paused_returning"] and held["hold_id"] == paused["hold_id"]
    assert held["arrival_task"] == ret["arrival_task"]
    assert (held["map_id"], held["map_revision"]) == (ret["map_id"], ret["map_revision"])
    assert held["target_poi"] == "welcome_origin" and not held["custom_label"]
    assert len(s.sent()) == 2
    new = s.command("goto-dining", dining_id="yunhe", hold_id=paused["hold_id"])
    assert new["ok"] and new["target_poi"] == "elevator"
    assert s.wait("NAVIGATING")["arrival_task"] is None
    s.backend.complete_nav(ret["task_id"])
    time.sleep(0.04)
    assert s.wait("NAVIGATING")["task_id"] == new["task_id"]
    assert len([c for c in s.backend.commands if c["cmd"] == "play_tts"]) == 1


def test_cancel_running_return_then_start_new_route_ignores_late_success(station):
    s = station
    s.robot.return_dwell_sec = 0
    wp = s.ws.create_waypoint({"name": "等候区", "x": 3, "y": 1, "arrival": {}})
    original = s.send_point(wp, auto_return=True)
    s.backend.complete_nav(original["task_id"])
    returning = s.wait("RETURNING_ORIGIN")
    stopped = s.robot.cancel_nav(owner_id=returning["owner_id"], return_origin=False)
    assert stopped["ok"] and not stopped["returning_origin"]
    s.wait(None)
    assert len(s.sent()) == 2
    fresh = s.command(poi_id="front_desk", **s.selection())
    assert fresh["ok"] and fresh["owner_id"] != returning["owner_id"]
    s.backend.complete_nav(returning["task_id"])
    time.sleep(0.05)
    assert s.wait("NAVIGATING")["task_id"] == fresh["task_id"]
    assert not s.robot.cancel_nav(owner_id=returning["owner_id"], return_origin=False)["ok"]
    assert s.wait("NAVIGATING")["target_poi"] == "front_desk"
    assert len(s.sent()) == 3


def test_new_destination_replaces_the_old_return_preference_and_receipt(station):
    s = station
    s.robot.auto_return_origin = True
    s.robot.return_dwell_sec = 0
    point = s.ws.create_waypoint({"name": "阅读角", "x": 3, "y": 1, "arrival": {}})
    first = s.send_point(point, auto_return=False)
    assert s.wait("NAVIGATING")["auto_return"] is False
    hold = s.command("nav/pause", owner_id=first["owner_id"])
    redirected = s.command(poi_id="front_desk", hold_id=hold["hold_id"], **s.selection())
    active = s.wait("NAVIGATING")
    assert active["auto_return"] and active["map_revision"] == s.ws.revision(MID)
    assert not active["custom_label"] and not active["arrival_task"]
    s.backend.complete_nav(redirected["task_id"])
    returning = s.wait("RETURNING_ORIGIN")
    held = s.command("nav/pause", owner_id=returning["owner_id"])
    redirected = s.send_point(point, hold_id=held["hold_id"], auto_return=False)
    assert s.wait("NAVIGATING")["auto_return"] is False
    s.backend.complete_nav(redirected["task_id"])
    s.wait(None)
    assert len(s.sent()) == 4


def test_free_coordinates_never_become_the_spoken_destination(station):
    s = station
    sent = s.command("goto-pose", x=5, y=0, label="地图坐标 (5.00, 0.00)", **s.selection())
    assert s.wait("NAVIGATING")["custom_label"] == "地图坐标 (5.00, 0.00)"
    s.backend.complete_nav(sent["task_id"])
    s.wait(None)
    assert [c["text"] for c in s.backend.commands if c["cmd"] == "play_tts"] == ["已到达目的地。"]


@pytest.mark.parametrize("target", ["front_desk", "welcome_origin"])
def test_location_map_change_stops_even_with_stall_detection_disabled(station, target):
    s = station
    s.robot.nav_stall_enabled = False
    sent = s.command(poi_id=target, **s.selection())
    assert sent["ok"]
    s.backend.mock_telemetry["map_id"] = OTHER
    s.wait(None)
    assert len(s.sent()) == 1 and any(c["cmd"] == "cancel_nav" for c in s.backend.commands)
    assert not [c for c in s.backend.commands if c["cmd"] in ("play_tts", "play_mcap", "play_action")]
