"""Exercise the single-operator entry point on loopback with temporary state."""

import json
from pathlib import Path
import socket
import time

import httpx
import pytest

from deploy.scripts import hotelctl as ctl
from deploy.scripts.offline_pms import loopback_only
from hub.config import HubConfig
from modules.module_c_dashboard.backend.main import create_app


def test_preflight_is_pinned_to_readonly_action(tmp_path, capfd, monkeypatch):
    empty = tmp_path / "empty snapshot"
    assert ctl.main(["preflight", "--root", str(empty), "--json"]) == 1
    data = json.loads(capfd.readouterr().out)
    assert data["status"] == "blocked" and data["scope"] == "offline"
    assert not empty.exists()
    calls = []
    monkeypatch.setattr(ctl.subprocess, "call", lambda argv, **kwargs: calls.append(argv) or 2)
    for command in ("start", "stop", "switch"):
        assert ctl.main(["preflight", command]) == 2
        assert calls[-1][2:] == [str(ctl.HERE / "linux_services.py"), "preflight", command]


@pytest.fixture
def home(tmp_path, monkeypatch):
    path = tmp_path / "private simulation"
    path.mkdir()
    monkeypatch.setattr(ctl, "HOME", path)
    return path


def test_operator_lifecycle_uses_only_private_pms_and_mock_robot(home, monkeypatch, capsys):
    monkeypatch.setenv("AGIBOT_APP_ID", "not-for-simulation")
    monkeypatch.setenv("HUB_DB_PATH", str(home / "production.sqlite3"))
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    assert not {"AGIBOT_APP_ID", "HUB_DB_PATH", "HTTP_PROXY"} & ctl.isolated_env().keys()
    try:
        assert ctl.main(["start", "--profile", "simulation", "--api-only"]) == 0
        state = ctl.read_state(home)
        assert state and state["ui"] is False
        login = Path(state["login_file"])
        password = login.read_text("utf-8").strip()
        assert password and ctl.ready(ctl.health(state["port"]))
        assert ctl.main(["status"]) == ctl.main(["start", "--api-only"]) == 0
        assert ctl.read_state(home) == state
        with httpx.Client(base_url=f"http://127.0.0.1:{state['port']}", trust_env=False) as client:
            data = client.get("/api/health").raise_for_status().json()
            assert data["mock_robot_enabled"] and data["robot"]["device_id"] == "nanhu-simulation"
            assert client.get("/").status_code == 404
            token = client.post("/api/auth/login", json={
                "username": "manager", "password": password,
            }).raise_for_status().json()["access_token"]
            summary = client.get("/api/dashboard/summary", headers={"Authorization": f"Bearer {token}"})
            assert summary.raise_for_status().json()["pms_summary"]["bridge"]["online"]
            # Exercise the operator's own simulated D and Mock A, not the pytest callback fixture.
            auth = {"Authorization": f"Bearer {token}"}
            show = {"program_id": "operator-demo", "name": "试播", "theme": "custom", "schedule": {"mode": "manual"},
                    "items": [{"item_id": "welcome", "order": 0, "offset_sec": 0, "duration_sec": 1,
                               "type": "speech", "params": {"text": "欢迎光临"}}]}
            assert client.post("/api/programs", headers=auth, json=show).raise_for_status().json()["ok"]
            run = client.post("/api/programs/operator-demo/start", headers=auth).raise_for_status().json()["run"]
            deadline = time.monotonic() + 8
            while run["status"] == "RUNNING":
                assert time.monotonic() < deadline, "Simulation program did not terminate"
                rows = client.get("/api/programs/operator-demo/runs", headers=auth).raise_for_status().json()["items"]
                assert len(rows) == 1 and rows[0]["run_id"] == run["run_id"]
                run = rows[0]
                if run["status"] == "RUNNING":
                    time.sleep(0.05)
            assert run["status"] == "COMPLETED" and not run["error"]
            assert client.get("/pms/health").json()["status"] == "ok"
            assert 'src="/pms/static/js/' in client.get("/pms/").raise_for_status().text
            assert not client.get("/pms/api/staff/session").json()["authenticated"]
            response = client.post("/pms/api/staff/login", json={"password": password},
                                   headers={"Origin": str(client.base_url).rstrip("/")}).raise_for_status()
            assert "Path=/pms/api" in response.headers["set-cookie"]
            assert client.get("/pms/api/staff/session").json()["authenticated"]
            calendar = client.get("/pms/api/staff/activities").raise_for_status().json()
            assert calendar["settings"]["auto_query"] is False
            refreshed = client.post("/pms/api/staff/activities/refresh").raise_for_status().json()
            assert refreshed["sources"] and all(s["status"] == "failed" for s in refreshed["sources"])
    finally:
        assert ctl.main(["stop"]) == 0
    assert ctl.main(["stop"]) == ctl.main(["logs"]) == 0
    assert not login.exists() and not (home / "instance.json").exists()
    assert not (home / "production.sqlite3").exists() and not ctl.running(home)
    output = capsys.readouterr().out
    assert password not in output and token not in output and "异常" not in output
    assert "仿真已停止" in output


def test_offline_guard_rejects_external_dns_and_connections_before_io():
    loopback_only("socket.connect", (None, ("127.0.0.1", 8080)))
    loopback_only("socket.getaddrinfo", ("::1", 8080))
    for event, args in [("socket.connect", (None, ("192.0.2.1", 443))),
                        ("socket.getaddrinfo", ("external.invalid", 443)),
                        ("socket.bind", (None, ("0.0.0.0", 8080)))]:
        with pytest.raises(PermissionError):
            loopback_only(event, args)


def test_stale_or_invalid_record_never_controls_another_process(home):
    stale = home / "instance.json"
    stale.write_text(json.dumps({"run": "../other", "pid": 1}), encoding="utf-8")
    assert ctl.main(["stop"]) == 0
    with ctl.exclusive(home / "simulation.lock"):
        assert ctl.main(["stop"]) == 1
    assert stale.exists() and not list(home.glob("stop-*"))
    with ctl.exclusive(home / "control.lock"):
        assert ctl.main(["start", "--api-only"]) == 1


def test_port_in_use_does_not_take_over_a_server(home):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        port = listener.getsockname()[1]
        assert ctl.main(["start", "--api-only", "--port", str(port)]) == 1
        assert not ctl.running(home)
        with socket.create_connection(("127.0.0.1", port), timeout=2):
            pass


@pytest.mark.parametrize("options", [
    ["start", "--profile", "live"], ["start", "--host", "0.0.0.0"],
    ["start", "--port", "65536"], ["rehearse", "--with-d"], ["test", "--with-d"],
])
def test_unsupported_options_fail_closed(home, options):
    with pytest.raises(SystemExit):
        ctl.main(options)
    assert not ctl.running(home)


@pytest.mark.parametrize("mode,mock", [("cloud_nginx", False), ("lan_fallback", True)])
@pytest.mark.asyncio
async def test_health_marks_configuration_and_cors_requires_explicit_origin(tmp_path, mode, mock):
    origin = "https://dashboard.example.test"
    cfg = HubConfig(deploy_mode=mode, hub_cors_origins=[origin, "*", "null"],
                    hub_db_path=tmp_path / "hub.sqlite3", mock_robot_enabled=mock)
    app = create_app(cfg, start_background_tasks=False)
    async with app.router.lifespan_context(app), httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1", trust_env=False,
    ) as client:
        health = (await client.get("/api/health")).json()
        assert health["mock_robot_enabled"] is mock and health["robot"]["online"] is False
        for source in (origin, "https://untrusted.example.test", "null"):
            response = await client.options("/api/health", headers={
                "Origin": source, "Access-Control-Request-Method": "GET",
            })
            assert response.status_code == (200 if source == origin else 400)
            assert response.headers.get("access-control-allow-origin") == (origin if source == origin else None)
