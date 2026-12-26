"""M13 Challenge 3 verification: read-only local floor access check over WSS/Hub/API."""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "modules" / "module_a_nav" / "nanhu_nav"))

from nanhu.navigation.hub import protocol  # noqa: E402
from modules.module_a_nav.live import controller as live_controller  # noqa: E402
from modules.module_a_nav.mock_robot import MockRobotClient  # noqa: E402
from modules.module_c_dashboard.backend.main import create_app  # noqa: E402
from hub.config import HubConfig  # noqa: E402


def _make_config(tmp_path: Path) -> HubConfig:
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
    )


def test_protocol_validates_check_floor_access() -> None:
    assert protocol.validate("check_floor_access", {
        "cmd_id": "cmd_1",
        "task_id": "elv_chk_1",
        "role": "guest",
        "target_floor": 18,
    }) is None
    assert protocol.validate("check_floor_access", {
        "cmd_id": "cmd_1",
        "task_id": "elv_chk_2",
        "role": "staff",
        "target_floor": -2,
    }) is None
    assert protocol.validate("check_floor_access", {
        "cmd_id": "cmd_1",
        "task_id": "elv_chk_3",
        "role": "vip",
        "target_floor": 18,
    }) == "INVALID_PAYLOAD"
    assert protocol.validate("check_floor_access", {
        "cmd_id": "cmd_1",
        "task_id": "elv_chk_4",
        "role": "guest",
        "target_floor": 101,
    }) == "INVALID_PAYLOAD"
    assert protocol.validate("check_floor_access", {
        "cmd_id": "cmd_1",
        "task_id": "elv_chk_5",
        "role": "guest",
        "target_floor": True,
    }) == "INVALID_PAYLOAD"


def test_api_check_floor_access_offline_returns_robot_offline(tmp_path: Path) -> None:
    app = create_app(_make_config(tmp_path))
    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"username": "manager", "password": "secret_manager_pw"})
        assert login.status_code == 200
        headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
        resp = client.post("/api/whitelist/floors/check", headers=headers, json={"role": "guest", "target_floor": 18})
        assert resp.status_code == 200
        body = resp.json()
        assert body["ok"] is False
        assert body["reason"] == "robot_offline"
        assert body["target_floor"] == 18

        bad = client.post("/api/whitelist/floors/check", headers=headers, json={"role": "unknown", "target_floor": 18})
        assert bad.status_code == 422


def test_mock_robot_and_hub_gateway_floor_access_allow_and_block(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    app = create_app(cfg)

    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"username": "manager", "password": "secret_manager_pw"})
        assert login.status_code == 200

        async def _drive_mock() -> None:
            gw = app.state.robot_gateway
            ws = None
            wl_mgr = app.state.whitelist_sync
            # Directly verify gateway ↔ mock handler semantics over an in-memory pair
            sent: list[dict] = []

            class _FakeWS:
                async def send_json(self, frame: dict) -> None:
                    sent.append(frame)

            ws = _FakeWS()
            mock = MockRobotClient(
                ws_url="ws://127.0.0.1:8080/ws/robot",
                device_id=cfg.robot_device_id,
                token=cfg.robot_device_token,
            )
            mock.guest_floors = [1, 2, 12, 13]
            mock.staff_floors = [1, 2, 12, 13, 18]

            async def _capture_send(msg_type: str, payload: dict) -> None:
                sent.append({"type": msg_type, "payload": payload})
                await gw._handle_incoming_frame({
                    "msg_id": f"m_{len(sent)}_{msg_type}",
                    "type": msg_type,
                    "device_id": cfg.robot_device_id,
                    "timestamp": "2026-12-25T12:00:00+08:00",
                    "payload": payload,
                })

            mock._send_frame = _capture_send  # type: ignore[method-assign]
            gw._websocket = ws
            gw.state.online = True

            orig_send_frame = gw._send_frame

            async def _route_to_mock(msg_type: str, payload: dict) -> bool:
                asyncio.get_running_loop().create_task(mock._handle_hub_frame({
                    "type": msg_type,
                    "payload": payload,
                }))
                return True

            gw._send_frame = _route_to_mock  # type: ignore[method-assign]
            try:
                blocked = await wl_mgr.check_floor_access("guest", 18)
                assert blocked["ok"] is True
                assert blocked["allowed"] is False
                assert blocked["phase"] == "WHITELIST_BLOCKED"
                assert "未授权" in blocked["detail"]

                allowed_staff = await wl_mgr.check_floor_access("staff", 18)
                assert allowed_staff["ok"] is True
                assert allowed_staff["allowed"] is True
                assert allowed_staff["phase"] == "ARRIVED_FLOOR"

                allowed_guest = await wl_mgr.check_floor_access("guest", 13)
                assert allowed_guest["ok"] is True
                assert allowed_guest["allowed"] is True
                assert allowed_guest["phase"] == "ARRIVED_FLOOR"

                events = wl_mgr.list_elevator_events(limit=10)
                phases = [e["payload"]["phase"] for e in events]
                assert "WHITELIST_BLOCKED" in phases
                assert "ARRIVED_FLOOR" in phases
            finally:
                gw._send_frame = orig_send_frame  # type: ignore[method-assign]
                gw._websocket = None
                gw.state.online = False

        asyncio.run(_drive_mock())


class _DummyJournal:
    def __init__(self, guest_floors: list[int], staff_floors: list[int]) -> None:
        self._policy = {"guest_floors": guest_floors, "staff_floors": staff_floors}
        self.db = _NoopCtx()
        self.emitted: list[tuple[str, dict]] = []
        self.records: dict[str, tuple] = {}

    def policy(self) -> dict:
        return self._policy

    def sync(self, data: dict) -> None:
        self._policy = {"guest_floors": data["guest_floors"], "staff_floors": data["staff_floors"]}
        return None

    def lookup(self, cmd: str):
        return self.records.get(cmd)

    def record(self, cmd: str, sig: str, reason, task) -> None:
        self.records[cmd] = (sig, reason, None, False)

    def queue(self, last) -> None:
        pass

    def escort_status(self, data: dict) -> None:
        self.emitted.append(("elevator.status", data))


class _NoopCtx:
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class _FakeDriver:
    def __init__(self) -> None:
        self.started: list[tuple[str, dict]] = []

    def is_busy(self) -> bool:
        return False

    def start(self, kind: str, data: dict):
        self.started.append((kind, data))
        return SimpleNamespace(status="STARTED", kind=kind, data=data)


def test_live_controller_check_floor_access_observe_and_live_tts() -> None:
    # Observe mode (nav=None): still evaluates floor access cleanly with zero TTS/motion.
    obs = live_controller.LiveController.__new__(live_controller.LiveController)
    obs.device = "a3u-hotel"
    obs.journal = _DummyJournal([1, 2, 12, 13], [1, 2, 12, 13, 18])
    obs.nav = None
    obs.driver = _FakeDriver()
    obs.watchdog = lambda: True  # type: ignore[assignment]
    obs._progress = lambda state: None  # type: ignore[assignment]

    ack_block = obs.receive({
        "msg_id": "m1",
        "type": "cmd.check_floor_access",
        "device_id": "a3u-hotel",
        "timestamp": "2026-12-25T12:00:00+08:00",
        "payload": {"cmd_id": "c1", "task_id": "t1", "role": "guest", "target_floor": 18},
    })
    assert ack_block["payload"]["accepted"] is True
    assert obs.journal.emitted[-1][1]["phase"] == "WHITELIST_BLOCKED"
    assert obs.driver.started == []  # observe mode must never start TTS or motion

    # Live mode: blocked floor triggers TTS refusal prompt; allowed floor does not.
    live = live_controller.LiveController.__new__(live_controller.LiveController)
    live.device = "a3u-hotel"
    live.journal = _DummyJournal([1, 2, 12, 13], [1, 2, 12, 13, 18])
    live.nav = SimpleNamespace(active=None)
    live.driver = _FakeDriver()
    live.watchdog = lambda: True  # type: ignore[assignment]
    live._fresh = lambda: {}  # type: ignore[assignment]
    live._inhibit = lambda sample, starting=False: None  # type: ignore[assignment]
    live._progress = lambda state: None  # type: ignore[assignment]

    ack_allow = live.receive({
        "msg_id": "m2",
        "type": "cmd.check_floor_access",
        "device_id": "a3u-hotel",
        "timestamp": "2026-12-25T12:00:01+08:00",
        "payload": {"cmd_id": "c2", "task_id": "t2", "role": "staff", "target_floor": 18},
    })
    assert ack_allow["payload"]["accepted"] is True
    assert live.journal.emitted[-1][1]["phase"] == "ARRIVED_FLOOR"
    assert live.driver.started == []

    ack_block_live = live.receive({
        "msg_id": "m3",
        "type": "cmd.check_floor_access",
        "device_id": "a3u-hotel",
        "timestamp": "2026-12-25T12:00:02+08:00",
        "payload": {"cmd_id": "c3", "task_id": "t3", "role": "guest", "target_floor": 18},
    })
    assert ack_block_live["payload"]["accepted"] is True
    assert live.journal.emitted[-1][1]["phase"] == "WHITELIST_BLOCKED"
    assert len(live.driver.started) == 1
    assert live.driver.started[0][0] == "play_tts"
    assert "未授权" in live.driver.started[0][1]["text"]
