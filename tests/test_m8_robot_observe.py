"""Synthetic windows and transport stubs only. Never access the device."""

import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from deploy.scripts import hdu_aimrt as codec, hdu_window as hdu, hotelctl, robot_observe as cli


@pytest.fixture(autouse=True)
def forbid_external_io(monkeypatch, tmp_path):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected external I/O")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(hdu, "HTTPConnection", forbidden)
    monkeypatch.setattr(cli, "HOME", tmp_path)


def frame():
    pack = {"bms_state": "BatteryStatus_Connected", "abnormal_state": "PowerAbnormalStatus_NORMAL",
            "charger_state": "ChargerConnected"}
    bms = {"bms_datas": [
        dict(pack, charge=73, current=-3000, power_supply_status="PowerSupplyStatus_IDEL"),
        dict(pack, charge=30, current=8200, power_supply_status="PowerSupplyStatus_CHARGING"),
    ]}
    emergency = {"data": {"reason": "Reason_UNDEFINED", "active": False, "stop": False, "alarm": False}}
    return codec.minimize(bms, emergency, ("stop",), ("alarm",))


def window():
    return {"before": {"passive_running": True, "alerts": 0}, "after": {"passive_running": True, "alerts": 0},
            "frames": [frame() for _ in range(20)], "ticks": list(range(4000, 14000, 500)),
            "counts": [1200, 1100], "ages": [[2] * 20, [10] * 20]}


def test_plug_does_not_imply_both_charging_and_false_cannot_clear(capsys):
    report = cli.summarize(window())
    assert report["capture_complete"] and report["issues"] == []
    a, b = report["slots"]
    assert a["plug_samples"] == b["plug_samples"] == 20
    assert a["direction"] == "discharging" and a["charging_samples"] == 0
    assert b["direction"] == "charging" and b["charging_samples"] == 20
    assert a["abnormal_observed"] is b["abnormal_observed"] is None
    assert report["estop_observed"] is report["alarm_or_reason_observed"] is None
    assert all(report[name] is False for name in ("estop_clear_confirmed", "motion_authorized", "field_accepted"))
    cli.display(report)
    text = capsys.readouterr().out
    assert all(part in text for part in ("73%", "放电", "30%", "充电状态 20/20", "解除未确认"))


def test_any_low_slot_or_asserted_flag_survives_later_good_readings(monkeypatch, capsys):
    data = window()
    first = data["frames"][0]
    first.update(stop=True, alarm=True)
    first["slots"][1].update(pct=20, fault=True)
    data["after"]["alerts"] = 1
    monkeypatch.setattr(cli, "capture", lambda alias: data)
    assert cli.main(["--ssh-alias", "example", "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["slots"][1]["charge_pct"] == [20, 30]
    assert report["estop_observed"] and report["alarm_or_reason_observed"]
    assert set(report["issues"]) == {"bms.1.low", "bms.1.abnormal", "emergency.observed",
                                     "alarm_or_reason.observed", "after.unconfirmed"}


@pytest.mark.parametrize("change", [{"ma": -20}, {"ma": None}, {"charging": None}, {"plug": None}])
def test_one_contradictory_record_prevents_charging_claim(change):
    data = window()
    data["frames"][4]["slots"][1].update(change)
    report = cli.summarize(data)
    assert report["slots"][1]["direction"] == "unknown"
    assert "bms.1.charging_unconfirmed" in report["issues"]


def test_default_pack_is_unknown_and_nondefault_alarm_is_retained():
    pack = dict(charge=0, current=0, bms_state="BatteryStatus_NotPulgin", charger_state="ChargerNotPulgin",
                abnormal_state="PowerAbnormalStatus_NORMAL")
    assert set(codec.slot_reading(pack).values()) == {None}
    emergency = dict(active=False, reason="Reason_SOFTWARE_ESTOP", alarm=True)
    reading = codec.minimize({"bms_datas": [pack, pack]}, {"data": emergency}, (), ("alarm",))
    assert reading["stop"] is reading["alarm"] is True
    emergency["alarm"] = 0
    with pytest.raises(ValueError):
        codec.minimize({"bms_datas": [pack, pack]}, {"data": emergency}, (), ("alarm",))


@pytest.mark.parametrize("corrupt", [
    lambda d: d["frames"].pop(),
    lambda d: d["frames"][0]["slots"].pop(),
    lambda d: d["frames"][1]["slots"][1].update(pct=True),
    lambda d: d["frames"][0].update(stop=False),
    lambda d: d["ages"][0].__setitem__(1, 502),  # repeated callback time
    lambda d: d["ages"][1].__setitem__(0, 1001),
    lambda d: d["ticks"].__setitem__(2, 4501),
    lambda d: d["before"].update(alerts=False),
    lambda d: d["before"].update(passive_running=False),
    lambda d: d["counts"].__setitem__(0, 19),
])
def test_invalid_evidence_cannot_pass_or_leak(corrupt, monkeypatch, capsys):
    data = window()
    data["raw"] = "private-device"
    corrupt(data)
    monkeypatch.setattr(cli, "capture", lambda alias: data)
    assert cli.main(["--ssh-alias", "private-device", "--json"]) == 1
    text = capsys.readouterr().out
    assert "private-device" not in text
    assert json.loads(text)["error"] == "invalid" and not json.loads(text)["capture_complete"]


def test_no_implicit_connection_or_shell_arguments(monkeypatch, capsys):
    for args in ([], ["--json"], ["--ssh-alias", "example", "--motion"]):
        with pytest.raises(SystemExit) as exc:
            cli.main(args)
        assert exc.value.code == 2
    for alias in ("-o", "user@example", "host other", "host\nextra", "192.0.2.1"):
        with pytest.raises(ValueError):
            cli.capture(alias)
    calls = []
    monkeypatch.setenv("PROGRAMDATA", "system-path")
    monkeypatch.setenv("AGIBOT_APP_ID", "private-device")
    monkeypatch.setattr(subprocess, "call", lambda cmd, **kwargs: calls.append((cmd, kwargs["env"])) or 0)
    assert hotelctl.main(["observe", "--help"]) == 0
    assert hotelctl.main(["robot"]) == 0
    assert Path(calls[0][0][-2]).name == "robot_observe.py"
    assert calls[0][1]["PROGRAMDATA"] == "system-path" and "AGIBOT_APP_ID" not in calls[0][1]
    assert "PROGRAMDATA" not in calls[1][1] and Path(calls[1][0][-1]).name == "robot_readiness.py"


@pytest.mark.parametrize("failure", ["transport", "timeout", "multiple", "none", "ok"])
def test_ssh_uses_only_reviewed_source_and_filters_output(failure, monkeypatch, capsys):
    def fake(command, *, input, capture_output, timeout):
        assert timeout == 45 and capture_output and command[-2] == "approved-hdu"
        assert {"BatchMode=yes", "StrictHostKeyChecking=yes", "ClearAllForwardings=yes"} <= set(command)
        assert "timeout -k 3s 30s" in command[-1]
        assert b"GetAction" in input and b"GetAlertList" in input and b"SetEmergency" not in input
        assert b"create_publisher" not in input and b"approved-hdu" not in input
        compile(input, "<hdu>", "exec")
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, timeout)
        count = {"multiple": 2, "none": 0}.get(failure, 1)
        line = b"NANHU_WINDOW " + json.dumps(dict(window(), raw="private-device")).encode() + b"\n"
        return subprocess.CompletedProcess(command, int(failure == "transport"), b"private-device\n" + line * count,
                                           b"private-device")

    monkeypatch.setattr(subprocess, "run", fake)
    assert cli.main(["--ssh-alias", "approved-hdu", "--json"]) == (0 if failure == "ok" else 1)
    streams = capsys.readouterr()
    assert not streams.err and "private-device" not in streams.out and "approved-hdu" not in streams.out
    assert json.loads(streams.out)["capture_complete"] is (failure == "ok")


def test_window_never_reuses_a_callback_or_credits_invalid_bytes(monkeypatch):
    buf = hdu.Window()
    monkeypatch.setattr(hdu, "millis", lambda: 100)
    for i, data in enumerate(([b"a"], [98])):
        buf.receive(i, SimpleNamespace(serialization_type="pb", data=data))
    buf.take(110)
    assert buf.frames == [["61", "62"]]
    with pytest.raises(ValueError):
        buf.take(610)
    for kind, data in (("json", b"x"), ("pb", b""), ("pb", b"x" * 65537)):
        with pytest.raises(ValueError):
            buf.receive(0, SimpleNamespace(serialization_type=kind, data=data))


@pytest.mark.parametrize("state", ["motion", "alerts", "unknown", "kit", "decoder", "window"])
def test_hdu_stops_on_preconditions_and_checks_again_after_long_window(monkeypatch, state):
    kit = cli.HERE.parents[1] / "modules/module_a_nav/nanhu_nav/hdu/readonly/nanhu-hdu-readonly.pyz"
    monkeypatch.setattr(sys, "path", sys.path.copy())
    topics = SimpleNamespace(BMS_TOPIC="synthetic_bms", EMERGENCY_TOPIC="synthetic_emergency")
    monkeypatch.setitem(sys.modules, "nanhu", SimpleNamespace(telemetry=topics))
    monkeypatch.setattr(Path, "home", lambda: Path("/nonexistent"))
    payload = kit.read_bytes()
    monkeypatch.setattr(Path, "read_bytes", lambda _: b"unknown" if state == "kit" else payload)
    calls = []

    def query(kind):
        calls.append(kind)
        if kind == "motion":
            return {"header": {"code": "0"}, "info": {"status": "MotionControlActionStatus_RUNNING",
                    "current_action": "MotionControlAction_" + ("MOTION" if state == "motion" else "PASSIVE")}}
        return {} if state == "unknown" else {"data": {"alerts": [{}] if state == "alerts" else []}}

    def collect(topics):
        assert topics == ("synthetic_bms", "synthetic_emergency")
        assert state in ("decoder", "window")
        if state == "window":
            raise ValueError
        return hdu.Window()

    monkeypatch.setattr(hdu, "query", query)
    monkeypatch.setattr(hdu, "collect", collect)
    monkeypatch.setattr(hdu, "millis", iter([0, 12000]).__next__)
    def fail_decode(*args):
        assert state == "decoder"
        raise ValueError("synthetic decoder failure")

    monkeypatch.setattr(hdu, "decode_window", fail_decode)
    report = hdu.observe("")
    assert report["error"] == (state if state in ("kit", "window", "decoder") else "before")
    assert calls == ["motion", "alerts"] * (0 if state == "kit" else 2 if state in ("window", "decoder") else 1)
