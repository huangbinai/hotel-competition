"""No robot, external service, credentials or genuine telemetry."""

import asyncio
import json
import re
import secrets
from types import SimpleNamespace

import httpx
import pytest

from deploy.scripts import hdu_window as hdu, observation_dashboard as dashboard, robot_observe as cli
from hub.observation import Observation
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hdu.feed import projection
from modules.module_c_dashboard.backend.observation import create_viewer, render_page


def sample(n):
    slot = dict(connected=True, pct=72, ma=-3200, plug=True, charging=None, fault=None)
    second = dict(slot, pct=38, ma=9110, charging=True)
    return {"seq": n, "tick": 5000 + n * 500, "before": {"passive_running": True, "alerts": 0},
            "ages": [5, 10], "counts": [100 + n, 200 + n], "tf": {"base_link": None, "pelvis_link": n},
            "frame": {"slots": [slot, second], "alarm": None, "stop": None}}


def final():
    return {"before": sample(1)["before"], "after": sample(1)["before"], "counts": sample(20)["counts"]}


def test_incremental_data_requires_final_receipt_and_retains_earliest_issue():
    window = Observation(lambda: t)
    t = 0
    assert window.snapshot()["phase"] == "waiting"
    for n in range(1, 21):
        t = n / 2
        event = sample(n)
        if n == 1:
            event["frame"].update(stop=True, alarm=True, raw="private")
            event["frame"]["slots"][1].update(pct=19, fault=True, serial="private")
        window.accept(event)
        snap = window.snapshot()
        assert snap["phase"] == "collecting" and snap["source"] == "hdu_readonly"
        report = snap["report"]
        assert report["samples"] == n and not report["capture_complete"]
        assert all(pack["direction"] == "unknown" for pack in report["slots"])
        assert "private" not in json.dumps(snap)
    receipt = final()
    receipt["after"]["alerts"] = 2
    window.accept(receipt, final=True)
    snap = window.snapshot()
    assert snap["phase"] == "ended"
    report = snap["report"]
    assert report["capture_complete"] and report["after"]["alerts"] == 2
    assert set(report["issues"]) == {"bms.1.low", "bms.1.abnormal", "emergency.observed",
                                     "alarm_or_reason.observed", "after.unconfirmed"}
    assert [pack["direction"] for pack in report["slots"]] == ["discharging", "charging"]
    assert report["tf"] == {"base_link": {"valid": 0, "age_ms": None},
                            "pelvis_link": {"valid": 20, "age_ms": [1, 20]}}
    assert not any(report[k] for k in ("motion_authorized", "field_accepted", "estop_clear_confirmed"))
    with pytest.raises(ValueError):
        window.accept(sample(1))
    window.fail("transport")
    assert window.snapshot() == snap


@pytest.mark.parametrize("change", [
    {"seq": 1}, {"seq": 3}, {"tick": 5500}, {"counts": [101, 202]}, {"ages": [505, 5]},
    {"before": {"passive_running": True, "alerts": None}}, {"tf": {"base_link": 501, "pelvis_link": 1}},
    {"tf": {"base_link": True, "pelvis_link": 1}}, {"frame": {"stop": False}},
])
def test_bad_frame_closes_window_and_keeps_last_valid_time(change):
    window = Observation(lambda: 0)
    window.accept(sample(1))
    saved = window.snapshot()
    with pytest.raises(ValueError):
        window.accept({**sample(2), **change})
    with pytest.raises(ValueError):
        window.accept(sample(2))
    snap = window.snapshot()
    assert snap["phase"] == "failed" and snap["updated_at"] == saved["updated_at"]
    assert snap["report"]["samples"] == 1 and snap["report"]["error"] == "invalid"


def test_expiry_does_not_depend_on_polling_and_never_reopens():
    for poll in (True, False):
        t = 0
        window = Observation(lambda: t)
        window.accept(sample(1))
        t = 1
        if poll:
            assert window.snapshot()["age_ms"] == 1000
        t = 1.5
        with pytest.raises(ValueError):
            window.accept(sample(2))
        assert window.snapshot()["phase"] == "failed" and window.snapshot()["report"]["error"] == "transport"


def test_near_zero_values_do_not_prove_charge_or_discharge():
    window = Observation(lambda: t)
    for n in range(1, 21):
        t = n / 2
        data = sample(n)
        data["frame"]["slots"][0]["ma"] = None if n > 11 else (-28 if n % 2 else 60)
        window.accept(data)
    window.accept(final(), final=True)
    report = window.snapshot()["report"]
    slot = report["slots"][0]
    assert slot["current_samples"] == 11 and slot["current_ma"] == [-28, 60]
    assert slot["plug_samples"] == 20 and slot["direction"] == "unknown"
    assert report["issues"] == ["bms.0.charging_unconfirmed"]


def test_cli_dashboard_uses_explicit_stream_once_and_never_retries(tmp_path, monkeypatch, capsys):
    calls = []

    def run(request, reserve):
        command, source = request
        assert b"stream=True" in source and command[-2] == "approved-hdu"
        calls.append(True)
        reserve()
        return {"error": "transport", "capture_complete": False}

    monkeypatch.setattr(cli, "HOME", tmp_path)
    monkeypatch.setattr(dashboard, "run", run)
    options = ["--dashboard", "--ssh-alias", "approved-hdu", "--json"]
    assert cli.main(options) == 1 and json.loads(capsys.readouterr().out)["error"] == "transport"
    assert cli.main(options) == 1 and json.loads(capsys.readouterr().out)["error"] == "busy"
    assert calls == [True]


@pytest.mark.parametrize("change", [{"after": {}}, {"counts": [1, 2]}, {"before": {}}, {"error": ["private"]}])
def test_invalid_terminal_cannot_mark_complete(change):
    window = Observation(lambda: t)
    for n in range(1, 21):
        t = n / 2
        window.accept(sample(n))
    with pytest.raises(ValueError):
        window.accept({**final(), **change}, final=True)
    report = window.snapshot()["report"]
    assert report["error"] == "invalid" and not report["capture_complete"]


def test_tf_age_only_credits_a_new_correctly_framed_fresh_pose():
    name, latest = "base_link", {}
    stamp = SimpleNamespace(sec=3, nanosec=0)
    q = SimpleNamespace(x=0., y=0., z=0., w=1.)
    tf = SimpleNamespace(header=SimpleNamespace(stamp=stamp, frame_id="map"), child_frame_id=name,
                         transform=SimpleNamespace(translation=SimpleNamespace(x=11., y=12.), rotation=q))
    age = lambda now: hdu.transform_age(tf, name, now, latest, projection)
    assert age(3500) == 500 and age(3500) is None
    stamp.sec = 4
    tf.header.frame_id = "other"
    assert age(4200) is None
    tf.header.frame_id = "map"
    for now in (3999, 4501):
        with pytest.raises(ValueError):
            age(now)
    q.w = .9
    with pytest.raises(ValueError):
        age(4010)
    assert latest == {name: 3000}


@pytest.mark.asyncio
async def test_viewer_requires_one_time_ticket_and_bearer_no_command_or_control_gateway():
    win, ticket = Observation(), secrets.token_urlsafe(32)
    app = create_viewer(win, 8123, ("void 0", "body{}"), ticket)
    assert {route.path for route in app.routes} == {"/view", "/api/observation"}
    assert not hasattr(app.state, "robot_gateway") and not hasattr(app.state, "db")
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8123") as client:
        assert (await client.post("/view", data={"ticket": "x" * 43})).status_code == 403
        response = await client.post("/view", data={"ticket": ticket})
        assert response.status_code == 200 and ticket not in response.text
        assert (await client.post("/view", data={"ticket": ticket})).status_code == 403
        token = json.loads(re.search(r'id="initial">(.*?)</script>', response.text)[1])["token"]
        auth = {"Authorization": f"Bearer {token}"}
        assert (await client.get("/api/observation")).status_code == 403
        assert (await client.get("/api/observation", headers={**auth, "Host": "unknown"})).status_code == 403
        result = await client.get("/api/observation", headers=auth)
        assert result.json() == win.snapshot() and result.headers["cache-control"] == "no-store"
        assert not result.cookies and "access-control-allow-origin" not in result.headers
        assert (await client.post("/api/observation", headers=auth)).status_code == 405
        for path in ("/ws/robot", "/api/health", "/api/robot/estop", "/api/hub/events/nav-request",
                     "/api/programs", "/api/dispatch", "/docs"):
            assert (await client.post(path, headers=auth)).status_code == 404
        assert win.snapshot()["phase"] == "waiting" and not app.state.delivered.is_set()
        with pytest.raises(ValueError):
            render_page(("js", "css"), history=win.snapshot())
        win.accept({"error": "before", "before": {"alerts": 1, "passive_running": False}}, final=True)
        failed = (await client.get("/api/observation", headers=auth)).json()
        assert app.state.delivered.is_set() and failed["phase"] == "failed" and failed["report"]["samples"] == 0
        offline = render_page(("js", "css"), history=failed)
        assert token not in offline and ticket not in offline and "connect-src 'none'" in offline


@pytest.mark.parametrize("failure", ["duplicate", "exit", "timeout", "missing", "truncated", "before"])
@pytest.mark.asyncio
async def test_transport_requires_clean_eof_and_single_final_record(monkeypatch, failure):
    lines = [b"private\n", b'NANHU_WINDOW {"error":"before","before":{"passive_running":false,"alerts":1}}\n']
    if failure == "duplicate":
        lines += lines
    if failure == "missing":
        lines.pop()
    if failure == "truncated":
        lines[-1] = b"NANHU_WINDOW " + json.dumps(final()).encode() + b"\n"

    class Child:
        returncode = None

        def __init__(self):
            self.stdout = self.stdin = self

        def write(self, source):
            assert b"stream=True" in source and b"create_publisher" not in source and b"SetEmergency" not in source
            compile(source, "<hdu>", "exec")

        async def drain(self):
            pass

        def close(self):
            pass

        async def readline(self):
            if failure == "timeout":
                raise asyncio.TimeoutError
            return lines.pop(0) if lines else b""

        async def wait(self):
            if self.returncode is None:
                self.returncode = int(failure == "exit")
            return self.returncode

        def kill(self):
            self.returncode = -1

    child = Child()

    async def spawn(*args, **kwargs):
        assert args[0] == "ssh" and "ClearAllForwardings=yes" in args
        return child

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawn)
    window = Observation()
    await dashboard.capture_stream(cli.ssh_request("local-fake", stream=True), window)
    snap = window.snapshot()
    assert snap["phase"] == "failed" and not snap["report"]["capture_complete"]
    assert snap["report"]["error"] == {"exit": "transport", "timeout": "transport", "missing": "transport",
                                       "before": "before"}.get(failure, "invalid")
    assert "private" not in json.dumps(snap) and child.returncode is not None


def test_interlock_prevents_overlap_and_rate_limit_bypass(tmp_path, monkeypatch):
    monkeypatch.setattr(cli.time, "time", lambda: t)
    t = 100
    with cli.observation_slot(tmp_path) as reserve:
        with pytest.raises(cli.WindowBusy):
            with cli.observation_slot(tmp_path):
                pytest.fail("concurrent access")
        reserve(5.1)
    t += 5
    with pytest.raises(cli.WindowBusy):
        with cli.observation_slot(tmp_path):
            pytest.fail("too early")
    t += 1
    with cli.observation_slot(tmp_path):
        pass
