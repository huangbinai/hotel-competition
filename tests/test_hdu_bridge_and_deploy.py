"""Tests for HDU bridge v1.0 CLI/runtime parity, packaging, map_manager, and ARM64 HDU deployer."""

from __future__ import annotations

import hashlib
from http.server import HTTPServer
import http.client
import io
import json
from pathlib import Path
import runpy
from socketserver import TCPServer
import subprocess
import sys
import tarfile
import threading
import time
from types import SimpleNamespace
import zipfile

import pytest

from hotel_bot.config import ROOT
from hotel_bot.robot.backend import HduHttpBackend

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hdu_bridge import deploy_hdu, hdu_bridge, hfa_face, map_manager, package_bridge


class _FakeClock:
    def __init__(self, start_ms: int = 10_000) -> None:
        self.now = start_ms

    def __call__(self) -> int:
        return self.now

    def advance(self, delta_ms: int) -> None:
        self.now += delta_ms


class _FakeRpc:
    """In-memory AimDK/PNC/TTS RPC stub for real hdu_bridge.Bridge wire tests."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.estop = False
        self.charging = False
        self.motion_free = True
        self.stationary = True

    def call(self, method: str, payload: dict) -> dict:
        self.calls.append((method, dict(payload)))
        if method == "Telemetry":
            return {
                "ok": True,
                "timestamp_ms": time.time_ns() // 1_000_000,
                "map_id": "1798259668456",
                "pose": {"x": 5.45, "y": 2.25, "yaw": 1.72, "floor": "1F"},
                "localization_ok": True,
                "stationary": self.stationary,
                "motion_free": self.motion_free,
                "motion_action": "MotionControlAction_MOTION",
                "battery_pct": [91, 89],
                "charging": self.charging,
                "estop": self.estop,
                "alerts": [],
                "blockers": [],
            }
        if method in ("PlanningNaviToGoal", "PlanningNaviToPose2D"):
            return {"header": {"code": 0}, "state": "CommonState_SUCCESS", "task_id": payload["task_id"]}
        if method == "ActionGetState":
            return {"header": {"code": 0}, "task_id": payload["task_id"], "state": "PncServiceState_RUNNING"}
        if method == "ActionCancel":
            return {"header": {"code": 0}, "state": "CommonState_SUCCESS", "task_id": payload["task_id"]}
        if method == "PlayTTS":
            return {"header": {"code": 0}, "is_success": True, "trace_id": payload["trace_id"], "text": payload["text"]}
        if method == "GetAudioStatus":
            return {"header": {"code": 0}, "trace_id": payload["trace_id"], "tts_status": "TTSStatusType_Playing"}
        if method == "StopTTSTraceId":
            return {"header": {"code": 0}, "is_success": True, "trace_id": payload["trace_id"]}
        if method in ("Dance", "Action", "Expression", "CheckinGesture"):
            return {"header": {"code": 0}, "ok": True, "cmd_id": payload["cmd_id"], "status": "STARTED"}
        if method == "ActionStatus":
            return {"header": {"code": 0}, "ok": True, "cmd_id": payload["cmd_id"], "status": "COMPLETED"}
        if method == "ActionStop":
            return {"header": {"code": 0}, "ok": True, "stopped": True, "cmd_id": payload["cmd_id"]}
        if method == hdu_bridge.SKILLPILOT_MOTION_METHOD:
            return {"header": {"code": 0}, "state": "CommonState_SUCCESS", "error_message": ""}
        raise AssertionError(f"Unexpected RPC method: {method}")


class _FakeHeadScreen:
    def __init__(self) -> None:
        self.played: list[dict] = []

    def status(self) -> dict:
        return {
            "connected": True,
            "mqtt_host": "10.42.10.12",
            "mqtt_port": 1883,
            "asset_dirs": ["/home/agi/Desktop/hotel-head-screen"],
            "available_assets": ["hotel_expr_welcome", "hotel_expr_neutral"],
            "current": {"e_path": "/home/agi/Desktop/hotel-head-screen/hotel_expr_welcome/emoticon.mp4"},
        }

    def play(self, asset_id: str, *, repeat: int = -1, priority: int = 100) -> dict:
        entry = {"asset_id": asset_id, "e_id": 12345, "e_path": f"/assets/{asset_id}/emoticon.mp4",
                 "repeat": repeat, "priority": priority}
        self.played.append(entry)
        return entry

    def close(self) -> None:
        return


def _start_real_bridge_http(bridge: hdu_bridge.Bridge, token: str = "tok-bridge-123"):
    """Serve a real hdu_bridge.Bridge using the exact hdu_bridge.Handler on an ephemeral loopback port."""

    class _TestBridgeHTTPServer(HTTPServer):
        def server_bind(self) -> None:
            TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    server = _TestBridgeHTTPServer(("127.0.0.1", 0), hdu_bridge.Handler)
    server.bridge = bridge
    server.token = token.encode("utf-8")
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    return server, thread


def test_hdu_http_backend_end_to_end_against_real_hdu_bridge() -> None:
    clock = _FakeClock()
    rpc = _FakeRpc()
    head_screen = _FakeHeadScreen()
    bridge = hdu_bridge.Bridge(
        rpc,
        allow_motion=True,
        resources=hdu_bridge.load_default_resources(),
        clock=clock,
        head_screen=head_screen,
    )
    bridge.sensor.update("scan", SimpleNamespace(ranges=[2.8, 3.1]), source="/scan")
    server, _ = _start_real_bridge_http(bridge, token="tok-e2e-xyz")
    port = server.server_address[1]
    try:
        backend = HduHttpBackend(f"http://127.0.0.1:{port}", token="tok-e2e-xyz")

        # 1. Health & Telemetry & Clearance
        h = backend.health()
        assert h["ok"] is True and h["allow_motion"] is True
        tel = backend.telemetry()
        assert tel["ok"] is True and tel["battery_pct"] == [91, 89] and tel["estop"] is False
        clr = backend.clearance(2.0)
        assert clr["clearance_ok"] is True and clr["min_obstacle_m"] == pytest.approx(2.8)

        # 2. Navigate + PNC state + Cancel (matching bindings-hotel.json POI schema)
        goal = {
            "map_id": "1798259668456",
            "floor": "1F",
            "target": {"source": "map", "id": 15, "x": 22.7, "y": 6.25, "yaw": -1.51},
            "path": "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal",
            "payload": {"map_id": "1798259668456", "target_id": 15, "guide_line_id": 0, "ackerman_mode": False},
        }
        nav = backend.navigate("front_desk", goal)
        assert nav["ok"] is True and isinstance(nav["task_id"], int) and nav["task_id"] > 0
        st = backend.pnc_state(nav["task_id"])
        assert st["ok"] is True and st["state"] == "RUNNING"
        cancel = backend.cancel_nav(nav["task_id"])
        assert cancel["ok"] is True and cancel["action"] == "cancel"

        # 3. Dance (2.0m clearance) + Action status
        dance = backend.play_action("dance", "welcome_dance_01", clearance_m=2.0)
        assert dance["ok"] is True and dance["status"] == "STARTED"
        act_st = backend.action_status(dance["cmd_id"])
        assert act_st["ok"] is True and act_st["status"] == "COMPLETED"

        # 4. Tiered clearance: 0.9m blocks dance (2.0m) but allows arrival .mcap (0.5m)
        bridge.sensor.update("scan", SimpleNamespace(ranges=[0.9]), source="/scan")
        with pytest.raises(Exception) as dance_err:
            backend.play_action("dance", "welcome_dance_01", clearance_m=2.0)
        assert "CLEARANCE_BLOCKED" in str(dance_err.value)

        mcap_path = "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap"
        mcap = backend.play_mcap(mcap_path, clearance_m=0.5)
        assert mcap["ok"] is True and mcap["status"] == "STARTED"
        stopped = backend.stop_aimdk("done", include_tts=False)
        assert stopped["ok"] is True and stopped["stopped_action"] is True

        mcap_right_path = "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap"
        mcap_r = backend.play_mcap(mcap_right_path, clearance_m=0.5)
        assert mcap_r["ok"] is True and mcap_r["status"] == "STARTED"
        stopped_r = backend.stop_aimdk("done_right", include_tts=False)
        assert stopped_r["ok"] is True and stopped_r["stopped_action"] is True

        # 5. TTS play + status + stop
        tts = backend.play_tts("您好，欢迎光临嘉兴南湖雷迪森酒店")
        assert tts["ok"] is True and tts["trace_id"]
        tts_st = backend.tts_status(tts["trace_id"])
        assert tts_st["ok"] is True and tts_st["tts_status"] == "PLAYING"
        tts_stop = backend.stop_tts(tts["trace_id"])
        assert tts_stop["ok"] is True and tts_stop["stopped"] is True

        # 6. Head screen play + status
        hs = backend.play_head_screen("hotel_expr_welcome", repeat=-1, priority=100)
        assert hs["ok"] is True and hs["asset_id"] == "hotel_expr_welcome"
        hs_st = backend.head_screen_status()
        assert hs_st["ok"] is True and hs_st["connected"] is True

        # 7. Lease expiry recovery after >5s idle (both bridge clock & client monotonic window elapsed)
        clock.advance(6000)
        bridge.expire()
        backend._last_lease_at = 0.0
        bridge.sensor.update("scan", SimpleNamespace(ranges=[3.0]), source="/scan")
        tts_after_idle = backend.play_tts("重新续租测试")
        assert tts_after_idle["ok"] is True
        backend.stop_tts(tts_after_idle["trace_id"])

        # 8. E-Stop + Clear E-Stop
        estop_res = backend.trigger_estop("unit_test")
        assert estop_res["ok"] is True and estop_res["estop_latched"] is True
        clear_res = backend.clear_estop("unit_unlock")
        assert clear_res["ok"] is True and clear_res["estop_latched"] is False
    finally:
        server.shutdown()
        server.server_close()
        bridge.close()


def test_hdu_bridge_resource_map_parity_and_strict_head_screen_repeat() -> None:
    loaded = hdu_bridge.load_default_resources()
    assert loaded == hdu_bridge.DEFAULT_HOTEL_RESOURCES
    assert len(loaded["action"]) == 11
    assert len(loaded["dance"]) == 5
    assert loaded["action"]["point_left"] == "/agibot/data/resources/custom/motion/youqing_Skeleton0/youqing_Skeleton0.mcap"
    assert loaded["action"]["point_right"] == "/agibot/data/resources/custom/motion/zuoqing_Skeleton0/zuoqing_Skeleton0.mcap"
    assert loaded["action"]["point_front"] == "/agibot/data/resources/default/motion/guide_towards/wbc.mcap"
    assert loaded["checkin_gesture"]["step_back_privacy"] is None

    # Boolean repeat=True must be rejected (in Python True == 1, so strict type check is required).
    bridge = hdu_bridge.Bridge(_FakeRpc(), allow_motion=True, head_screen=_FakeHeadScreen())
    try:
        status, body = bridge.dispatch(
            "POST",
            "/api/v1/head_screen/play",
            {"cmd_id": "c1", "asset_id": "hotel_expr_welcome", "repeat": True, "priority": 100},
        )
        assert status == 400 and body["error"] == "INVALID_REQUEST"
        status_missing, body_missing = bridge.dispatch(
            "POST",
            "/api/v1/head_screen/play",
            {"asset_id": "hotel_expr_welcome", "repeat": -1, "priority": 100},
        )
        assert status_missing == 400 and body_missing["error"] == "INVALID_REQUEST"
    finally:
        bridge.close()

    client = hfa_face.HfaFaceClient(asset_dirs=[])
    with pytest.raises(ValueError, match="INVALID_REPEAT"):
        client.play("hotel_expr_welcome", repeat=True)  # type: ignore[arg-type]


def test_hdu_bridge_token_file_validation_and_cli_rejection(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    good = tmp_path / ".bridge-token"
    good.write_bytes(b"\xef\xbb\xbftok-valid-789\r\n")
    assert hdu_bridge.read_token_file(good) == b"tok-valid-789"

    # Missing file fails closed
    with pytest.raises(ValueError, match="token file"):
        hdu_bridge.read_token_file(tmp_path / "missing-token")

    # Empty file fails closed
    empty = tmp_path / "empty.tok"
    empty.write_text("   \n", encoding="utf-8")
    with pytest.raises(ValueError, match="token file"):
        hdu_bridge.read_token_file(empty)

    # Whitespace inside token fails closed WITHOUT echoing the secret value
    bad_secret = "SECRET_SHOULD_NOT_LEAK bad_part"
    bad = tmp_path / "bad.tok"
    bad.write_text(bad_secret, encoding="utf-8")
    with pytest.raises(ValueError) as exc_info:
        hdu_bridge.read_token_file(bad)
    assert "SECRET_SHOULD_NOT_LEAK" not in str(exc_info.value)

    # CLI rejects invalid flags / missing token file before binding
    for bad_argv in (
        ["--bind", "0.0.0.0"],
        ["--port", "2000"],
        ["--token-file", str(tmp_path / "nope.tok")],
        ["--sensor-source", "scan"],
        ["--scan-topic", "/scan", "--pointcloud-topic", "/pc"],
    ):
        with pytest.raises(SystemExit) as exited:
            hdu_bridge.main(bad_argv)
        assert exited.value.code != 0
    _ = capsys.readouterr()


def test_hdu_bridge_rpc_routes_without_resources_preserves_default_resources(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes_file = tmp_path / "rpc_routes.json"
    routes_file.write_text(
        json.dumps({"routes": {"GetAction": "http://10.42.10.12:56322/rpc/aimdk.protocol.MotionControlActionService/GetAction"}}),
        encoding="utf-8",
    )
    tok_file = tmp_path / ".bridge-token"
    tok_file.write_text("cli-tok-01\n", encoding="utf-8")

    captured: dict = {}

    class _DummyServer:
        def __init__(self, bridge, address, *, token=None):
            captured["bridge"] = bridge
            captured["address"] = address
            captured["token"] = token
            self.timeout = 0.1

        def __enter__(self):
            return self

        def __exit__(self, *args):
            captured["bridge"].close()

        def handle_request(self):
            raise KeyboardInterrupt

    monkeypatch.setattr(hdu_bridge, "BridgeServer", _DummyServer)
    monkeypatch.setattr(hdu_bridge, "run_ros", lambda *a, **kw: None)

    rc = hdu_bridge.main(
        [
            "--allow-motion",
            "--port",
            "18739",
            "--token-file",
            str(tok_file),
            "--rpc-routes",
            str(routes_file),
            "--pointcloud-topic",
            "/perception/pcl_filtered_body",
            "--robot-frame",
            "pelvis_link",
            "--disable-head-screen",
        ]
    )
    assert rc == 0
    assert captured["address"] == ("127.0.0.1", 18739)
    assert captured["token"] == b"cli-tok-01"
    assert captured["bridge"].allow_motion is True
    assert captured["bridge"].resources == hdu_bridge.DEFAULT_HOTEL_RESOURCES


def test_package_bridge_builds_reproducible_pyz_with_resource_map_and_runs_offline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    out1 = tmp_path / "build1"
    out2 = tmp_path / "build2"
    pyz1 = package_bridge.build(out1)
    pyz2 = package_bridge.build(out2)

    assert pyz1.name == "hdu-live-bridge.pyz"
    raw1 = pyz1.read_bytes()
    assert raw1 == pyz2.read_bytes()

    digest = hashlib.sha256(raw1).hexdigest()
    sums_bytes = (out1 / "SHA256SUMS").read_bytes()
    assert b"\r\n" not in sums_bytes
    assert sums_bytes.decode("ascii") == f"{digest}  hdu-live-bridge.pyz\n"

    with zipfile.ZipFile(pyz1) as zf:
        names = set(zf.namelist())
        assert names == {"__main__.py", "hdu_bridge.py", "ros_rpc.py", "hfa_face.py", "resource_inventory.py", "linkcraft.py", "resource_map.json"}
        for name in names:
            assert b"\r\n" not in zf.read(name)

    # Verify resource_map.json is actually read from inside the zipapp via zipimporter.
    mutated = tmp_path / "mutated.pyz"
    with zipfile.ZipFile(pyz1) as zin, zipfile.ZipFile(mutated, "w") as zout:
        for info in zin.infolist():
            content = zin.read(info.filename)
            if info.filename == "resource_map.json":
                obj = json.loads(content)
                obj["actions"]["zipapp_probe_action"] = "v99_probe"
                content = json.dumps(obj).encode("utf-8")
            zout.writestr(info, content)
    import importlib.util
    import zipimport

    importer = zipimport.zipimporter(str(mutated))
    spec = importer.find_spec("hdu_bridge")
    assert spec is not None and spec.loader is not None
    zip_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(zip_mod)
    assert zip_mod.load_default_resources()["action"].get("zipapp_probe_action") == "v99_probe"

    # Verify real zipapp __main__.py entrypoint executes cleanly and exposes all deploy_hdu CLI flags.
    with monkeypatch.context() as mp:
        for mod_name in ("hdu_bridge", "ros_rpc", "hfa_face"):
            mp.delitem(sys.modules, mod_name, raising=False)
        mp.setattr(sys, "argv", [str(pyz1), "--help"])
        with pytest.raises(SystemExit) as help_exit:
            runpy.run_path(str(pyz1), run_name="__main__")
        assert help_exit.value.code == 0
    help_out = capsys.readouterr().out
    for flag in ("--allow-motion", "--port", "--token-file", "--rpc-routes", "--pointcloud-topic", "--robot-frame"):
        assert flag in help_out

    # Verify zipapp Bridge + Handler + read_token_file() over real HTTP on an ephemeral loopback port (race-free).
    tok_file = tmp_path / ".bridge-token"
    tok_file.write_text("pyz-runtime-tok\n", encoding="utf-8")
    zip_token = zip_mod.read_token_file(tok_file)
    assert zip_token == b"pyz-runtime-tok"

    zip_bridge = zip_mod.Bridge(
        zip_mod.HttpRpc(),
        allow_motion=True,
        resources=zip_mod.load_default_resources(),
    )

    class _ZipTestServer(HTTPServer):
        def server_bind(self) -> None:
            TCPServer.server_bind(self)
            self.server_name, self.server_port = self.server_address[:2]

    srv = _ZipTestServer(("127.0.0.1", 0), zip_mod.Handler)
    srv.bridge = zip_bridge
    srv.token = zip_token
    srv_thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    srv_thread.start()
    port = srv.server_address[1]
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
        conn.request("GET", "/api/v1/health")
        r_health = conn.getresponse()
        health_body = json.loads(r_health.read())
        conn.close()
        assert r_health.status == 200 and health_body["ok"] is True and health_body["allow_motion"] is True

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
        conn.request("GET", "/api/v1/clearance")
        r_unauth = conn.getresponse()
        r_unauth.read()
        conn.close()
        assert r_unauth.status == 401

        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.0)
        conn.request("GET", "/api/v1/clearance", headers={"X-Bridge-Token": "pyz-runtime-tok"})
        r_auth = conn.getresponse()
        b_auth = json.loads(r_auth.read())
        conn.close()
        assert r_auth.status == 200 and b_auth["reason"] == "CLEARANCE_UNAVAILABLE"
    finally:
        srv.shutdown()
        srv.server_close()
        zip_bridge.close()


def test_deploy_hdu_dry_run_units_systemd_bus_and_arm64_hardening() -> None:
    plan = deploy_hdu.deploy("a3u-hotel", port=8080, bridge_port=18739, dry_run=True)
    assert plan["dry_run"] is True
    assert plan["auto_start_on_boot"] is True
    assert plan["health_endpoints"] == {
        "bridge": "http://127.0.0.1:18739/api/v1/health",
        "app": "http://127.0.0.1:8080/api/health",
    }

    bridge_unit = plan["units"]["hotel-hdu-bridge.service"]
    app_unit = plan["units"]["hotel-bot.service"]

    # Bridge unit: AimRT/ROS2 Jazzy env, sensor flags, --token-file, --rpc-routes, systemd $$ escaping
    assert "Restart=always" in bridge_unit
    assert "WantedBy=default.target" in bridge_unit
    assert "Environment=ROS_SUPER_CLIENT=1" in bridge_unit
    assert "Environment=ROS_DOMAIN_ID=232" in bridge_unit
    assert "/opt/ros/jazzy/setup.bash" in bridge_unit
    assert "/agibot/software/v0/entry/env/env.sh" in bridge_unit
    assert "ros2_plugin_proto/local_setup.bash" in bridge_unit
    assert "hdu-live-bridge.pyz --allow-motion --port 18739" in bridge_unit
    assert "--pointcloud-topic /perception/pcl_filtered_body" in bridge_unit
    assert "--robot-frame pelvis_link" in bridge_unit
    assert "--token-file" in bridge_unit
    assert "--rpc-routes" in bridge_unit
    assert '"$$f"' in bridge_unit and '"$$@"' in bridge_unit
    assert '"$f"' not in bridge_unit
    assert "a3u-linksoul" not in bridge_unit and "a3u-rag" not in bridge_unit

    # App unit: isolated .venv + dependency on bridge unit
    assert "Restart=always" in app_unit
    assert "WantedBy=default.target" in app_unit
    assert "After=network-online.target hotel-hdu-bridge.service" in app_unit
    assert "Wants=hotel-hdu-bridge.service" in app_unit
    assert "%h/hotel-bot-v2/.venv/bin/python -B -m hotel_bot --host 0.0.0.0 --port 8080" in app_unit

    # Non-interactive SSH systemd commands always export XDG_RUNTIME_DIR and DBUS_SESSION_BUS_ADDRESS
    for act in ("status", "restart", "stop", "logs", "enable_and_restart"):
        cmd = deploy_hdu.build_systemd_command(act)
        assert 'XDG_RUNTIME_DIR="/run/user/${UID_NUM}"' in cmd
        assert 'DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${UID_NUM}/bus"' in cmd
    enable_cmd = plan["commands"]["systemd_enable_and_restart"]
    assert "systemctl --user enable hotel-hdu-bridge.service hotel-bot.service" in enable_cmd
    assert "systemctl --user restart hotel-hdu-bridge.service hotel-bot.service" in enable_cmd
    assert not enable_cmd.rstrip().endswith("|| true")

    # Isolated ARM64 venv uses --no-cache-dir and installs linksoul_agentsdk + .dist-info
    venv_cmd = plan["commands"]["venv_setup"]
    assert "--no-cache-dir" in venv_cmd
    assert "vendor/linksoul_agentsdk-*.dist-info" in venv_cmd

    # Post-deploy health check polls both bridge and app
    health_cmd = plan["commands"]["health_check"]
    assert "http://127.0.0.1:18739/api/v1/health" in health_cmd
    assert "http://127.0.0.1:8080/api/health" in health_cmd

    # Env rewriting & quoted token extraction
    rewritten = deploy_hdu.build_remote_env_text(
        'HOTEL_MOCK=true\nROBOT_SSH_HOST=a3u-hotel\nROBOT_BRIDGE_URL=http://10.0.0.2:18739\nROBOT_BRIDGE_TOKEN="quoted-tok-42"\n',
        has_bindings=True,
    )
    assert "HOTEL_MOCK=false" in rewritten
    assert "ROBOT_BRIDGE_URL=http://127.0.0.1:18739" in rewritten
    assert "ROBOT_SSH_HOST=\n" in rewritten
    assert "ROBOT_BINDINGS_PATH=runtime/bindings-hotel.json" in rewritten
    assert deploy_hdu.extract_bridge_token(rewritten) == "quoted-tok-42"
    assert deploy_hdu.extract_bridge_token("HOTEL_HDU_BRIDGE_TOKEN='legacy-tok'\n") == "legacy-tok"

    # Reject invalid ports & SSH option injection
    with pytest.raises(ValueError):
        deploy_hdu.deploy("a3u-hotel", port=8080, bridge_port=19999, dry_run=True)
    with pytest.raises(ValueError):
        deploy_hdu.deploy("-oProxyCommand=evil", dry_run=True)


def test_deploy_hdu_bundle_includes_vendor_linksoul_and_dist_info(tmp_path: Path) -> None:
    # Test against a synthetic repo layout to verify both Windows/POSIX site-packages + .dist-info bundling.
    fake_root = tmp_path / "repo"
    (fake_root / "src" / "hotel_bot").mkdir(parents=True)
    (fake_root / "src" / "hotel_bot" / "__init__.py").write_text("", encoding="utf-8")
    (fake_root / "config").mkdir()
    (fake_root / "config" / "pois.json").write_text("{}", encoding="utf-8")
    (fake_root / "frontend" / "dist").mkdir(parents=True)
    (fake_root / "frontend" / "dist" / "index.html").write_text("<html></html>", encoding="utf-8")
    (fake_root / "hdu_bridge").mkdir()
    (fake_root / "hdu_bridge" / "hdu_bridge.py").write_text("", encoding="utf-8")
    (fake_root / "pyproject.toml").write_text("[project]\nname='hotel-bot'\n", encoding="utf-8")
    sp = fake_root / ".venv" / "Lib" / "site-packages"
    (sp / "linksoul_agentsdk").mkdir(parents=True)
    (sp / "linksoul_agentsdk" / "__init__.py").write_text("", encoding="utf-8")
    (sp / "linksoul_agentsdk-1.5.0a1.dist-info").mkdir(parents=True)
    (sp / "linksoul_agentsdk-1.5.0a1.dist-info" / "METADATA").write_text("Name: linksoul-agentsdk\n", encoding="utf-8")

    bundle = deploy_hdu.build_bundle_bytes(fake_root)
    with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as tf:
        names = set(tf.getnames())
    assert "vendor/linksoul_agentsdk/__init__.py" in names
    assert "vendor/linksoul_agentsdk-1.5.0a1.dist-info/METADATA" in names
    assert not any(n.endswith((".pyc", ".pyo", ".pyz")) for n in names)


def test_deploy_hdu_live_flow_verifies_sha256_health_and_zero_cli_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_root = tmp_path / "repo"
    (fake_root / "frontend" / "dist").mkdir(parents=True)
    (fake_root / "frontend" / "dist" / "index.html").write_text("<html>ok</html>", encoding="utf-8")
    (fake_root / "runtime").mkdir(parents=True)
    (fake_root / "runtime" / "bindings-hotel.json").write_text('{"map_id":"1","pois":{}}', encoding="utf-8")
    secret_token = "SUPER_SECRET_BRIDGE_TOK_98765"
    secret_api_key = "SUPER_SECRET_ARK_KEY_54321"
    (fake_root / ".env").write_text(
        f"HOTEL_MOCK=true\nROBOT_BRIDGE_TOKEN={secret_token}\nHOTEL_LLM_API_KEY={secret_api_key}\n",
        encoding="utf-8",
    )
    routes_file = tmp_path / "custom_routes.json"
    routes_file.write_text('{"routes": {}}', encoding="utf-8")

    monkeypatch.setattr(deploy_hdu, "ROOT", fake_root)
    recorded: list[tuple[str, bytes | None]] = []

    def _fake_ssh(host: str, script: str, *, stdin_bytes: bytes | None = None, check: bool = True, secrets=()):
        # Hard redline: zero secrets may EVER appear on SSH command line!
        assert secret_token not in script
        assert secret_api_key not in script
        recorded.append((script, stdin_bytes))
        stdout = b"BRIDGE_HEALTH=1\nAPP_HEALTH=1\n" if "BRIDGE_HEALTH=" in script else b""
        return subprocess.CompletedProcess(["ssh", host], 0, stdout=stdout, stderr=b"")

    monkeypatch.setattr(deploy_hdu, "_ssh", _fake_ssh)
    res = deploy_hdu.deploy("a3u-hotel", port=8080, bridge_port=18739, rpc_routes=routes_file, dry_run=False)

    assert res["ok"] is True
    assert res["bridge_healthy"] is True
    assert res["app_healthy"] is True
    assert len(res["bridge_sha256"]) == 64

    scripts = [s for s, _ in recorded]
    assert any("sha256sum -c -" in s and res["bridge_sha256"] in s for s in scripts)
    assert any("chmod 600" in s and ".bridge-token" in s for s in scripts)
    assert any("chmod 600" in s and ".env" in s for s in scripts)
    assert any("chmod 600" in s and "rpc_routes.json" in s for s in scripts)
    assert any('XDG_RUNTIME_DIR="/run/user/${UID_NUM}"' in s and "systemctl --user restart" in s for s in scripts)
    assert any("http://127.0.0.1:8080/api/health" in s for s in scripts)


def test_map_manager_clean_imports_paths_and_protections() -> None:
    src = (ROOT / "hdu_bridge" / "map_manager.py").read_text(encoding="utf-8")
    assert "deploy/" not in src
    assert "modules/" not in src
    assert map_manager.ROOT == ROOT
    assert map_manager.DEFAULT_BACKUP_ROOT == ROOT / "runtime" / "hotel_map_backups"
    assert map_manager.DEFAULT_BINDINGS_PATH == ROOT / "runtime" / "bindings-hotel.json"

    # Baseline protection blocks official hotel maps
    ids, uuids = map_manager.PROTECTED_BASELINE_MAP_IDS, map_manager.PROTECTED_BASELINE_MAP_UUIDS
    assert map_manager.is_protected_map(map_manager.OFFICIAL_MAP_ID, "", ids, uuids) is True
    assert map_manager.is_protected_map("", map_manager.OFFICIAL_MAP_UUID, ids, uuids) is True
    assert map_manager.is_protected_map("9999999999999", "00000000-0000-0000-0000-000000000000", ids, uuids) is False

    # RemoteClient blocks SSH option injection
    assert map_manager.RemoteClient("a3u-hotel").ssh_host == "a3u-hotel"
    with pytest.raises(map_manager.MapManagerError):
        map_manager.RemoteClient("-oProxyCommand=evil")
