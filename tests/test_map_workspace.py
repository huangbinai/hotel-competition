"""Tests for 1F lobby SLAM map workspace, safety validation, overrides & goto-pose."""

from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from hotel_bot.config import Settings
from hotel_bot.db import Database
from hotel_bot.robot.map_workspace import MapWorkspaceService
from hotel_bot.web.app import create_app


def _make_workspace(tmp_path: Path) -> MapWorkspaceService:
    db = Database(tmp_path / "map_test.sqlite3")
    db.open()
    root = Path(__file__).resolve().parents[1]
    return MapWorkspaceService(db=db, bindings_path=root / "runtime" / "bindings-hotel.json", root_dir=root)


def test_real_backup_map_classification_and_waypoints(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path)
    data = ws.get_workspace()
    assert data["ok"] is True
    assert data["width"] > 0 and data["height"] > 0
    assert data["source"] in ("live_hdu", "backup_bundle", "fallback")

    png = ws.get_map_image_png()
    assert png.startswith(b"\x89PNG")

    if data["source"] == "backup_bundle":
        # Real hotel lobby backup has 8 calibrated waypoints and 6 built-in regions
        assert len(data["waypoints"]) >= 8
        assert len(data["zones"]) >= 6
        # Verified free space: welcome_origin (5.45, 2.25)
        ok_res = ws.validate_point(5.45, 2.25)
        assert ok_res["allowed"] is True
        # Verified exterior white (unknown): far outside lobby
        unk_res = ws.validate_point(-25.0, 12.0)
        assert unk_res["allowed"] is False
        assert unk_res["code"] in ("OBSTACLE_OR_UNKNOWN", "OUT_OF_BOUNDS")


def test_waypoint_zone_overrides_connectivity_and_reset(tmp_path: Path) -> None:
    # Force fallback synthetic map (600x320, origin=[-10, 10], res=0.05 -> x in [-7, 17], y in [-4, 8])
    db = Database(tmp_path / "fallback.sqlite3")
    db.open()
    ws = MapWorkspaceService(
        db=db,
        bindings_path=tmp_path / "missing_bindings.json",
        backup_root=tmp_path / "no_backups",
        live_root=tmp_path / "no_live",
        preferred_map_id="mock-hotel-1f",
    )
    info = ws.get_workspace()
    assert info["source"] == "fallback"

    # Center of synthetic lobby is walkable
    check_ok = ws.validate_point(2.0, 2.0, robot_pose={"x": 0.0, "y": 2.0})
    assert check_ok["allowed"] is True
    assert len(check_ok["preview_path"]) >= 2

    # Outside rectangle (white unknown) is blocked
    check_unk = ws.validate_point(-9.0, 9.0)
    assert check_unk["allowed"] is False
    assert check_unk["code"] == "OBSTACLE_OR_UNKNOWN"

    # Create & update custom waypoint
    wp = ws.create_waypoint({"name": "茶歇区", "x": 3.0, "y": 2.5, "yaw": 1.57})
    assert wp["id"].startswith("custom:")
    updated = ws.update_waypoint(wp["id"], {"name": "大堂茶歇区", "enabled": False})
    assert updated["name"] == "大堂茶歇区" and updated["enabled"] is False

    # Add forbidden polygon covering (4.0, 2.0)
    zone = ws.create_zone({
        "name": "临时维修区",
        "zone_type": "forbidden",
        "points": [{"x": 3.5, "y": 1.0}, {"x": 5.0, "y": 1.0}, {"x": 5.0, "y": 3.0}, {"x": 3.5, "y": 3.0}],
    })
    blocked = ws.validate_point(4.2, 2.0)
    assert blocked["allowed"] is False
    assert blocked["code"] == "IN_FORBIDDEN_ZONE"
    assert "临时维修区" in blocked["reason"]

    # Add vertical virtual wall across entire lobby at x=6.0 -> isolates x=9.0 from robot at x=0.0
    wall = ws.create_zone({
        "name": "全宽围挡",
        "zone_type": "wall",
        "points": [{"x": 6.0, "y": -5.0}, {"x": 6.0, "y": 9.0}],
    })
    on_wall = ws.validate_point(6.0, 2.0)
    assert on_wall["allowed"] is False
    assert on_wall["code"] == "ON_VIRTUAL_WALL"

    unreachable = ws.validate_point(9.0, 2.0, robot_pose={"x": 0.0, "y": 2.0})
    assert unreachable["allowed"] is False
    assert unreachable["code"] == "BLOCKED_BY_VIRTUAL_WALL"

    # Disabling wall restores reachability
    ws.update_zone(wall["id"], {"enabled": False})
    reachable_again = ws.validate_point(9.0, 2.0, robot_pose={"x": 0.0, "y": 2.0})
    assert reachable_again["allowed"] is True

    # Export A3-Ultra compatible topology JSON (excludes disabled items)
    exported = ws.export_topology_info()
    topo_msg = exported["topology_info"][0]["topo_msg"]
    assert len(topo_msg["regions"]) == 1  # only forbidden zone enabled
    assert topo_msg["regions"][0]["drawing_type"] == 1
    assert topo_msg["regions"][0]["name"] == "临时维修区"

    # Reset clears overrides cleanly
    reset_ws = ws.reset_defaults()
    assert reset_ws["has_overrides"] is False
    assert reset_ws["zones"] == []
    assert reset_ws["waypoints"] == []
    assert zone["id"] not in [z["id"] for z in reset_ws["zones"]]


def test_map_api_and_goto_pose_safety_gates(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[1]
    # Copy config pointer via symlink/junction-free Settings using repo root only for read-only config,
    # while overriding map_workspace db to isolated tmp_path via monkeypatch or fresh Database.
    from shutil import copytree
    copytree(repo_root / "config", tmp_path / "config")
    cfg = Settings(root=tmp_path, mock=True, voice_enabled=False)
    app = create_app(cfg, mock=True, enable_voice=False)
    with TestClient(app) as client:
        # Use fallback map cleanly if backup absent; check workspace endpoint
        ws_resp = client.get("/api/map/workspace")
        assert ws_resp.status_code == 200
        ws_data = ws_resp.json()
        assert ws_data["ok"] is True

        # Fetch fresh motion revision
        st = client.get("/api/state", headers={"X-Dashboard-Page": "p1", "X-Dashboard-Read": "1"}).json()
        rev = st["motion_revision"]

        # Choose a valid free point depending on active map
        target = (5.45, 2.25) if ws_data["source"] == "backup_bundle" else (2.0, 2.0)

        # Reject invalid point (exterior unknown)
        bad_chk = client.post("/api/map/check-point", json={"x": -25.0, "y": 12.0}).json()
        assert bad_chk["allowed"] is False

        # Valid point check
        ok_chk = client.post("/api/map/check-point", json={"x": target[0], "y": target[1]}).json()
        assert ok_chk["allowed"] is True

        # Dispatch goto-pose succeeds in mock mode and records PlanningNaviToPose2D
        goto_res = client.post("/api/robot/goto-pose", json={
            "x": target[0],
            "y": target[1],
            "yaw": 0.5,
            "label": "大堂测试点",
            "motion_revision": rev,
        }).json()
        assert goto_res["ok"] is True
        assert goto_res["custom_label"] == "大堂测试点"
        nav_cmds = [c for c in app.state.backend.commands if c["cmd"] == "navigate"]
        assert nav_cmds[-1]["goal"]["path"] == "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D"

        # Cancel & pause motion -> goto-pose must be hard-blocked
        owner = goto_res["owner_id"]
        client.post("/api/robot/cancel", json={"return_origin": False, "owner_id": owner})
        st2 = client.get("/api/state", headers={"X-Dashboard-Page": "p1", "X-Dashboard-Read": "2"}).json()
        client.post("/api/robot/motion-pause", json={"paused": True, "motion_revision": st2["motion_revision"]})
        st3 = client.get("/api/state", headers={"X-Dashboard-Page": "p1", "X-Dashboard-Read": "3"}).json()
        blocked = client.post("/api/robot/goto-pose", json={
            "x": target[0],
            "y": target[1],
            "yaw": 0.0,
            "motion_revision": st3["motion_revision"],
        }).json()
        assert blocked["ok"] is False
        assert blocked["error"] == "MOTION_PAUSED"

        # Export topology endpoint returns valid JSON structure
        exp = client.get("/api/map/export-topology")
        assert exp.status_code == 200
        assert isinstance(exp.json()["topology_info"], list)
        assert json.dumps(exp.json()["topology_info"])


def test_live_map_id_provider_and_mapping_rpc_topology(tmp_path: Path, monkeypatch) -> None:
    import io
    from PIL import Image

    # Create a fake live HDU map directory without topology_info.json
    live_root = tmp_path / "live_maps"
    map_id = "1798096422152"
    mdir = live_root / map_id
    mdir.mkdir(parents=True)
    img = Image.new("RGB", (200, 160), (255, 255, 255))
    for v in range(30, 130):
        for u in range(30, 170):
            img.putpixel((u, v), (224, 229, 241))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    (mdir / "occupancy_map.png").write_bytes(buf.getvalue())
    (mdir / "occupancy_map.yaml").write_text(
        "resolution: 0.05\norigin: [-5.0, 4.0, 0.0]\nfree_space: [241, 229, 224]\nobstacle: [189, 166, 157]\n",
        encoding="utf-8",
    )

    fake_topo = [
        {
            "topo_msg": {
                "navi_points": [
                    {"id": 1, "name": "导航点1", "pose": json.dumps({"x": 0.0, "y": 0.0, "theta": 0.5})},
                    {"id": 2, "name": "导航点2", "pose": json.dumps({"x": 1.0, "y": 0.5, "theta": 0.0})},
                ],
                "regions": [],
                "rotate_angle": 12.5,
            }
        }
    ]

    class _FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, limit: int) -> bytes:
            return json.dumps({
                "header": {"code": 0},
                "maps": [
                    {"map_id": map_id, "map_name": "1224", "topology_info": json.dumps(fake_topo, ensure_ascii=False)}
                ]
            }).encode("utf-8")[:limit]

    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=2.0: _FakeResp())

    bindings = tmp_path / "bindings.json"
    bindings.write_text(json.dumps({"map_id": "1798522500001", "pois": {}}), encoding="utf-8")

    db = Database(tmp_path / "live.sqlite3")
    db.open()
    ws = MapWorkspaceService(
        db=db,
        bindings_path=bindings,
        backup_root=tmp_path / "no_backups",
        live_root=live_root,
        live_map_id_provider=lambda: map_id,
        simulation=False,  # Exercise the read-only RPC through the fake urlopen above.
    )

    info = ws.get_workspace()
    assert info["source"] == "live_hdu"
    assert info["map_id"] == map_id
    assert info["map_name"] == "1224"
    assert [w["name"] for w in info["waypoints"]] == ["导航点1", "导航点2"]
