"""Tests for HduHttpBackend exact hdu_bridge v1.0 parity and deploy_hdu.py --dry-run."""

from __future__ import annotations

import importlib.util
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading

from hotel_bot.config import ROOT
from hotel_bot.robot.backend import HduHttpBackend


def test_hdu_http_backend_lease_action_and_head_screen_contract() -> None:
    seen: list[tuple[str, str, dict]] = []

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8"))
            seen.append(("POST", self.path, body))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"ok": True, "path": self.path}).encode("utf-8"))

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    try:
        backend = HduHttpBackend(f"http://127.0.0.1:{port}", token="tok-123")
        backend.play_action("dance", "welcome_dance_01", clearance_m=2.0)
        backend.play_head_screen("hotel_expr_welcome", repeat=-1, priority=100)
        backend.trigger_estop("unit_test")
        backend.clear_estop()
    finally:
        server.shutdown()
        server.server_close()

    paths = [p for _, p, _ in seen]
    assert paths[0] == "/api/v1/lease"
    assert paths[1] == "/api/v1/aimdk/action"
    assert seen[1][2]["kind"] == "dance"
    assert seen[1][2]["dance_id"] == "welcome_dance_01"
    assert "cmd_id" in seen[1][2]
    assert paths[2] == "/api/v1/head_screen/play"
    assert seen[2][2]["asset_id"] == "hotel_expr_welcome"
    assert paths[3] == "/api/v1/estop"
    assert paths[4] == "/api/v1/estop/clear"


def test_deploy_hdu_dry_run_generates_autostart_units() -> None:
    mod_path = ROOT / "hdu_bridge" / "deploy_hdu.py"
    spec = importlib.util.spec_from_file_location("deploy_hdu", mod_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    plan = mod.deploy("a3u-hotel", port=8080, bridge_port=18739, dry_run=True)
    assert plan["dry_run"] is True
    assert plan["auto_start_on_boot"] is True
    bridge_unit = plan["units"]["hotel-hdu-bridge.service"]
    app_unit = plan["units"]["hotel-bot.service"]
    assert "Restart=always" in bridge_unit
    assert "hdu-live-bridge.pyz --allow-motion --port 18739" in bridge_unit
    assert "Restart=always" in app_unit
    assert "WantedBy=default.target" in app_unit
    assert "After=network-online.target hotel-hdu-bridge.service" in app_unit

    rewritten = mod.build_remote_env_text("HOTEL_MOCK=true\nROBOT_SSH_HOST=a3u-hotel\nROBOT_BRIDGE_URL=http://10.0.0.2:18739\n")
    assert "HOTEL_MOCK=false" in rewritten
    assert "ROBOT_BRIDGE_URL=http://127.0.0.1:18739" in rewritten
    assert "ROBOT_SSH_HOST=\n" in rewritten
