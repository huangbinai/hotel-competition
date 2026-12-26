"""M13 head-screen MQTT protocol, bridge, A-Live, Hub dual-track & deploy CLI tests."""

from __future__ import annotations

import asyncio
import json
import socket
import struct
import sys
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "modules" / "module_a_nav" / "nanhu_nav"))

from deploy.scripts import live_robot  # noqa: E402
from hub.config import HubConfig  # noqa: E402
from hub.head_screen_mapper import (  # noqa: E402
    HEAD_SCREEN_CATALOG,
    HeadScreenCoordinator,
    map_screen_action_to_head_screen,
)
from modules.module_a_nav.live import (  # noqa: E402
    controller as live_controller,
    hdu_bridge,
    hfa_face,
    package_bridge,
)
from modules.module_a_nav.mock_robot import MockRobotClient  # noqa: E402
from modules.module_c_dashboard.backend.main import create_app  # noqa: E402
from nanhu.navigation.hub import protocol  # noqa: E402


def _make_config(tmp_path: Path, *, head_screen_enabled: bool = False) -> HubConfig:
    return HubConfig(
        hub_db_path=tmp_path / "hub.sqlite3",
        hotel_content_db_path=tmp_path / "content.sqlite3",
        mock_robot_enabled=False,
        robot_device_id="a3u-hotel-test",
        robot_device_token="tok_robot_test",
        admin_username="manager",
        admin_password="secret_manager_pw",
        jwt_secret="sess_secret_test_1234567890_abcdef_1234567890",
        pms_base_url="http://127.0.0.1:18999",
        head_screen_enabled=head_screen_enabled,
    )


def _encode_hb_frame(e_path: str, e_id: int, current: int, total: int, priority: int, status: int) -> bytes:
    path_bytes = e_path.encode("utf-8")
    pb = (
        b"\x12" + hfa_face._encode_varint(len(path_bytes)) + path_bytes
        + b"\x18" + hfa_face._encode_varint(e_id)
        + b"\x20" + hfa_face._encode_varint(current)
        + b"\x28" + hfa_face._encode_varint(total)
        + b"\x30" + hfa_face._encode_varint(priority)
        + b"\x38" + hfa_face._encode_varint(status)
    )
    return b"\x02pb\x00" + pb


class _FakeMqttBroker:
    """Minimal loopback MQTT 3.1.1 broker capturing PUBLISH packets and sending one heartbeat."""

    def __init__(self) -> None:
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self.port = self._srv.getsockname()[1]
        self._srv.listen(4)
        self._srv.settimeout(0.2)
        self._stop = threading.Event()
        self.published: list[tuple[str, bytes]] = []
        self._pub_evt = threading.Event()
        self._thread = threading.Thread(target=self._serve, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self._srv.close()

    def wait_publish(self, timeout: float = 2.0) -> tuple[str, bytes]:
        assert self._pub_evt.wait(timeout), "timed out waiting for MQTT PUBLISH"
        return self.published[-1]

    @staticmethod
    def _read_packet(conn: socket.socket) -> tuple[int, bytes] | None:
        hdr = conn.recv(1)
        if not hdr:
            return None
        ptype = hdr[0] >> 4
        mult = 1
        rem = 0
        while True:
            b = conn.recv(1)
            if not b:
                return None
            rem += (b[0] & 0x7F) * mult
            if not (b[0] & 0x80):
                break
            mult *= 128
        buf = bytearray()
        while len(buf) < rem:
            chunk = conn.recv(rem - len(buf))
            if not chunk:
                return None
            buf.extend(chunk)
        return ptype, bytes(buf)

    def _serve(self) -> None:
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            with conn:
                conn.settimeout(0.3)
                while not self._stop.is_set():
                    try:
                        pkt = self._read_packet(conn)
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    if pkt is None:
                        break
                    ptype, body = pkt
                    if ptype == 1:  # CONNECT
                        conn.sendall(b"\x20\x02\x00\x00")
                    elif ptype == 8:  # SUBSCRIBE
                        pkt_id = body[:2]
                        conn.sendall(b"\x90\x03" + pkt_id + b"\x00")
                        hb = _encode_hb_frame("/home/agi/Desktop/hotel-head-screen/hotel_expr_welcome/emoticon.mp4", 12345, 1, -1, 100, 1)
                        pub = hfa_face._mqtt_packet(0x30, hfa_face._mqtt_str(hfa_face.HEARTBEAT_TOPIC) + hb)
                        conn.sendall(pub)
                    elif ptype == 3:  # PUBLISH
                        tlen = struct.unpack("!H", body[:2])[0]
                        topic = body[2:2 + tlen].decode("utf-8", errors="replace")
                        payload = body[2 + tlen:]
                        self.published.append((topic, payload))
                        self._pub_evt.set()
                    elif ptype == 12:  # PINGREQ
                        conn.sendall(b"\xD0\x00")


def test_hfa_face_wire_encoding_and_fake_mqtt_roundtrip(tmp_path: Path) -> None:
    raw = hfa_face.encode_hfa_emoticon("/demo/a/emoticon.mp4", 10001, -1, 100)
    assert raw.startswith(b"\x02pb\x00")
    assert b"/demo/a/emoticon.mp4" in raw

    hb_raw = _encode_hb_frame("/demo/a/emoticon.mp4", 10001, 2, -1, 100, 1)
    decoded = hfa_face.decode_hfa_heartbeat(hb_raw)
    assert decoded is not None
    assert decoded["e_path"] == "/demo/a/emoticon.mp4"
    assert decoded["e_id"] == 10001
    assert decoded["total"] == -1
    assert decoded["priority"] == 100

    asset_dir = tmp_path / "hotel_expr_welcome"
    asset_dir.mkdir()
    (asset_dir / "emoticon.mp4").write_bytes(b"fake-mp4")

    broker = _FakeMqttBroker()
    broker.start()
    client = hfa_face.HfaFaceClient(
        mqtt_host="127.0.0.1",
        mqtt_port=broker.port,
        asset_dirs=(str(tmp_path),),
        connect_timeout=1.0,
        reconnect_delay=0.2,
    )
    try:
        assert client.start(wait_timeout=2.0) is True
        time.sleep(0.15)
        st = client.status()
        assert st["connected"] is True
        assert st["available_assets"] == ["hotel_expr_welcome"]
        assert st["current"] is not None

        with pytest.raises(hfa_face.AssetNotFoundError):
            client.play("hotel_expr_smile")

        played = client.play("hotel_expr_welcome", repeat=-1, priority=100)
        assert played["asset_id"] == "hotel_expr_welcome"
        topic, payload = broker.wait_publish(2.0)
        assert topic == hfa_face.PLAY_TOPIC
        assert payload.startswith(b"\x02pb\x00")
        assert b"hotel_expr_welcome/emoticon.mp4" in payload
    finally:
        client.close()
        broker.stop()


def test_hdu_bridge_head_screen_endpoints_and_pyz_includes_hfa_face(tmp_path: Path) -> None:
    # 1. Verify pyz packaging includes hfa_face.py
    pyz_dir = tmp_path / "pyz"
    pyz_path = package_bridge.build(pyz_dir)
    with zipfile.ZipFile(pyz_path) as zf:
        assert "hfa_face.py" in zf.namelist()
        assert "hdu_bridge.py" in zf.namelist()
        assert "ros_rpc.py" in zf.namelist()

    # 2. Verify bridge endpoints work WITHOUT motion lease (zero motion)
    class _FakeFace:
        def __init__(self) -> None:
            self.calls: list[tuple[str, int, int]] = []

        def status(self):
            return {
                "connected": True,
                "mqtt_host": "127.0.0.1",
                "mqtt_port": 1883,
                "asset_dirs": ["/demo"],
                "available_assets": ["hotel_expr_welcome"],
                "current": None,
            }

        def play(self, asset_id: str, *, repeat: int = -1, priority: int | None = None):
            if asset_id == "hotel_expr_missing":
                raise hfa_face.AssetNotFoundError(asset_id)
            if asset_id == "hotel_expr_down":
                raise hfa_face.HeadScreenUnavailableError("down")
            self.calls.append((asset_id, repeat, priority or 100))
            return {"asset_id": asset_id, "e_id": 10001, "e_path": f"/demo/{asset_id}/emoticon.mp4",
                    "repeat": repeat, "priority": priority or 100}

        def close(self) -> None:
            pass

    face = _FakeFace()
    bridge = hdu_bridge.Bridge(allow_motion=False, head_screen=face)
    try:
        st_code, st_body = bridge.dispatch("GET", "/api/v1/head_screen/status", {})
        assert st_code == 200 and st_body["ok"] is True and st_body["connected"] is True

        ok_code, ok_body = bridge.dispatch("POST", "/api/v1/head_screen/play", {
            "cmd_id": "hs1", "asset_id": "hotel_expr_welcome", "repeat": -1, "priority": 100,
        })
        assert ok_code == 200 and ok_body["ok"] is True and ok_body["accepted"] is True
        assert face.calls == [("hotel_expr_welcome", -1, 100)]

        nf_code, nf_body = bridge.dispatch("POST", "/api/v1/head_screen/play", {
            "cmd_id": "hs2", "asset_id": "hotel_expr_missing", "repeat": -1,
        })
        assert nf_code == 409 and nf_body["error"] == "ASSET_NOT_FOUND"

        dn_code, dn_body = bridge.dispatch("POST", "/api/v1/head_screen/play", {
            "cmd_id": "hs3", "asset_id": "hotel_expr_down", "repeat": -1,
        })
        assert dn_code == 503 and dn_body["error"] == "HEAD_SCREEN_UNAVAILABLE"
    finally:
        bridge.close()


def test_protocol_and_live_controller_display_head_screen() -> None:
    assert protocol.validate("display_head_screen", {
        "cmd_id": "hs1", "asset_id": "hotel_expr_welcome", "repeat": -1, "duration_sec": 0, "priority": 100,
    }) is None
    assert protocol.validate("display_head_screen", {
        "cmd_id": "hs2", "asset_id": "unknown_asset", "repeat": -1, "duration_sec": 0,
    }) == "INVALID_PAYLOAD"
    assert protocol.validate("display_head_screen", {
        "cmd_id": "hs3", "asset_id": "hotel_expr_welcome", "repeat": 2, "duration_sec": 0,
    }) == "INVALID_PAYLOAD"

    calls: list[dict] = []

    class _NoopCtx:
        def __enter__(self): return self
        def __exit__(self, *args): return False

    class _FakeJournal:
        db = _NoopCtx()
        def __init__(self) -> None: self.records: dict = {}
        def lookup(self, cmd): return self.records.get(cmd)
        def record(self, cmd, sig, reason, task): self.records[cmd] = (sig, reason, None, False)
        def queue(self, last): pass

    class _FakeBridge:
        def head_screen_play(self, payload: dict):
            calls.append(payload)
            return {"ok": True, "accepted": True, **payload}

    ctrl = live_controller.LiveController.__new__(live_controller.LiveController)
    ctrl.device = "a3u-hotel"
    ctrl.journal = _FakeJournal()
    ctrl.bridge = _FakeBridge()
    ctrl.nav = None  # observe mode must still allow zero-motion head screen
    ctrl.driver = None
    ctrl.watchdog = lambda: True  # type: ignore[assignment]

    ack = ctrl.receive({
        "msg_id": "m1",
        "type": "cmd.display_head_screen",
        "device_id": "a3u-hotel",
        "timestamp": "2026-12-25T12:00:00+08:00",
        "payload": {"cmd_id": "c1", "asset_id": "hotel_ota_qr_zh", "repeat": -1, "duration_sec": 30, "priority": 100},
    })
    assert ack["payload"]["accepted"] is True
    assert calls == [{"cmd_id": "c1", "asset_id": "hotel_ota_qr_zh", "repeat": -1, "priority": 100}]


def test_mapper_covers_all_screen_events_and_dedups_countdown() -> None:
    assert len(HEAD_SCREEN_CATALOG) == 21
    assert map_screen_action_to_head_screen({"action": "IDLE"})["asset_id"] == "hotel_expr_neutral"
    for lang in ("zh", "en", "ja", "ko"):
        assert map_screen_action_to_head_screen({"action": "SHOW_OTA_QR", "lang": lang, "duration_sec": 30})["asset_id"] == f"hotel_ota_qr_{lang}"
    assert map_screen_action_to_head_screen({"action": "SHOW_EVENT_BANNER", "expression_id": "love", "duration_sec": 4})["asset_id"] == "hotel_expr_love"
    assert map_screen_action_to_head_screen({"action": "SHOW_EVENT_BANNER", "title": "净空不足 2m", "duration_sec": 4})["asset_id"] == "hotel_banner_clearance_warn"
    assert map_screen_action_to_head_screen({"action": "SHOW_EVENT_BANNER", "title": "张陈婚宴", "duration_sec": 4})["asset_id"] == "hotel_banner_wedding"
    assert map_screen_action_to_head_screen({"action": "SHOW_EVENT_BANNER", "title": "年终盛典", "duration_sec": 4})["asset_id"] == "hotel_banner_gala"
    assert map_screen_action_to_head_screen({"action": "SHOW_EVENT_BANNER", "title": "新春佳节", "duration_sec": 4})["asset_id"] == "hotel_banner_festival"
    assert map_screen_action_to_head_screen({"action": "SHOW_EVENT_BANNER", "title": "欢迎", "duration_sec": 4})["asset_id"] == "hotel_banner_welcome"

    # Countdown 3 -> 2 -> 1 triggers only once
    first = map_screen_action_to_head_screen({"action": "SHOW_COUNTDOWN", "countdown_sec": 3}, last_asset_id=None)
    assert first is not None and first["asset_id"] == "hotel_photo_countdown_321" and first["repeat"] == 1
    assert map_screen_action_to_head_screen({"action": "SHOW_COUNTDOWN", "countdown_sec": 2}, last_asset_id="hotel_photo_countdown_321") is None
    assert map_screen_action_to_head_screen({"action": "SHOW_COUNTDOWN", "countdown_sec": 1}, last_asset_id="hotel_photo_countdown_321") is None


def test_hub_head_screen_dual_track_and_audition_api(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path, head_screen_enabled=False)
    app = create_app(cfg)
    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"username": "manager", "password": "secret_manager_pw"})
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

        listing = client.get("/api/head-screen/assets", headers=headers)
        assert listing.status_code == 200
        assert listing.json()["enabled"] is False
        assert len(listing.json()["items"]) == 21

        # Offline play returns ok=False robot_offline
        off = client.post("/api/head-screen/play", headers=headers, json={"asset_id": "hotel_expr_welcome"})
        assert off.status_code == 200 and off.json()["ok"] is False and off.json()["reason"] == "robot_offline"

        bad = client.post("/api/head-screen/play", headers=headers, json={"asset_id": "not_exist"})
        assert bad.status_code == 422

        async def _verify_enabled_and_disabled() -> None:
            gw = app.state.robot_gateway
            mock = MockRobotClient(
                ws_url="ws://127.0.0.1:8080/ws/robot",
                device_id=cfg.robot_device_id,
                token=cfg.robot_device_token,
            )

            async def _capture(msg_type: str, payload: dict) -> None:
                await gw._handle_incoming_frame({
                    "msg_id": f"m_{len(mock.head_screen_history)}_{msg_type}",
                    "type": msg_type,
                    "device_id": cfg.robot_device_id,
                    "timestamp": "2026-12-25T12:00:00+08:00",
                    "payload": payload,
                })

            async def _route(msg_type: str, payload: dict) -> bool:
                asyncio.get_running_loop().create_task(mock._handle_hub_frame({"type": msg_type, "payload": payload}))
                return True

            mock._send_frame = _capture  # type: ignore[method-assign]
            orig_send = gw._send_frame
            gw._send_frame = _route  # type: ignore[method-assign]
            gw._websocket = object()
            gw.state.online = True
            try:
                coord_off = HeadScreenCoordinator(gw, enabled=False)
                coord_off.handle_screen_action({"action": "SHOW_OTA_QR", "lang": "zh", "duration_sec": 30})
                await asyncio.sleep(0.05)
                assert mock.head_screen_history == []

                # Audition works even when global switch is False
                res = await coord_off.play_asset("hotel_expr_welcome")
                assert res["ok"] is True
                assert mock.head_screen_asset == "hotel_expr_welcome"

                coord_on = HeadScreenCoordinator(gw, enabled=True)
                coord_on.handle_screen_action({"action": "SHOW_EVENT_BANNER", "title": "婚宴典礼", "duration_sec": 10})
                await asyncio.sleep(0.05)
                assert mock.head_screen_asset == "hotel_banner_wedding"
                await coord_on.close()
                await coord_off.close()
            finally:
                gw._send_frame = orig_send  # type: ignore[method-assign]
                gw._websocket = None
                gw.state.online = False

        asyncio.run(_verify_enabled_and_disabled())


def test_live_robot_deploy_head_screen_dry_run(tmp_path: Path, capsys) -> None:
    import hashlib
    items = []
    for meta in HEAD_SCREEN_CATALOG:
        name = meta["asset_id"]
        d = tmp_path / name
        d.mkdir()
        mp4 = d / "emoticon.mp4"
        mp4.write_bytes(b"mp4-" + name.encode("utf-8"))
        (d / "cover.png").write_bytes(b"png")
        (d / "description.yaml").write_text(f"name: {name}\n", encoding="utf-8")
        items.append({"name": name, "md5": hashlib.md5(mp4.read_bytes()).hexdigest()})
    (tmp_path / "manifest.json").write_text(json.dumps({"items": items}), encoding="utf-8")

    args = SimpleNamespace(
        ssh_host="a3u-hotel",
        src=tmp_path,
        remote_dir="/home/agi/Desktop/hotel-head-screen",
        dry_run=True,
    )
    live_robot.deploy_head_screen(args, {"HOTEL_HDU_SSH_HOST": "a3u-hotel", "HOTEL_HDU_BRIDGE_TOKEN": "secret"})
    out = capsys.readouterr().out
    assert "tar -czf -" in out
    assert "a3u-hotel" in out
    assert "md5sum -c (21 items)" in out
