"""Local-only inventory and replay, with synthetic data kept separate from sign-off."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys

import pytest

from deploy.scripts import robot_readiness as robot
from nanhu import telemetry
from nanhu.fieldcheck import _template


def _field():
    data = _template()
    data["device"] = {"devkit": True, "model": "A3 Ultra", "software": "3.3.12", "checked_on_site": True}
    frames = data["telemetry"]
    for frame in frames.values():
        frame["received_ms"] = 1100
    for battery in frames[telemetry.BMS_TOPIC]["payload"]["bms_datas"]:
        battery.update(bms_state="BatteryStatus_Connected", charge=86, abnormal_state="PowerAbnormalStatus_NORMAL")
    flags = frames[telemetry.EMERGENCY_TOPIC]["payload"]["data"]
    flags.update(dict.fromkeys(flags, False), reason="Reason_UNDEFINED")
    frames[telemetry.ACTION_RPC]["payload"] = {
        "header": {"code": "0"},
        "info": {"current_action": "MotionControlAction_PASSIVE", "status": "MotionControlActionStatus_RUNNING"},
    }
    return data


def _status():
    return {
        "version": 1, "demo": False, "motion_authorized": False, "can_record": True,
        "map_id": "1000099999999", "map_key": "a" * 64, "generation": 7,
        "position": {"x": 321.156, "y": -475.351, "yaw": 105.0},
        "action": "MotionControlAction_PASSIVE", "batteries": [77, 81], "estop": False,
        "ages": dict.fromkeys(["position", "bms", "action", "emergency", "map"], 10),
        "missing": [], "blockers": [],
    }


def _safe(report):
    assert report["schema"] == "hotel.robot-readiness.v1" and report["source"] == "offline"
    for name in ("source_verified", "field_accepted", "motion_authorized", "localization_verified"):
        assert report[name] is False
    text = json.dumps(report, ensure_ascii=False)
    assert not any(token in text for token in (
        "1000099999999", "a" * 64, "321.156", "-475.351", "192.0.2.1", "private-session", "secret.json",
    ))


def test_single_rpc_observations_are_not_a_safety_snapshot(tmp_path, monkeypatch, capsys):
    from deploy.scripts.competition_report import read_only_summary

    path = tmp_path / "secret.json"
    data = {
        "motion": {"http": 200, "rpc_ok": True, "mode": "PASSIVE", "running": True},
        "hds": {"http": 200, "explicit_list": True, "total": 0, "alerts": []},
        "working_map": {"http": 200, "rpc_ok": True, "map_id_present": True, "map_id": "1000099999999"},
        "status": {"error": "private-session"}, "checked_at": "192.0.2.1",
    }
    path.write_bytes(json.dumps(data).encode())
    monkeypatch.setattr(robot, "_kit_checks", lambda: (True, True))
    monkeypatch.setattr(socket, "socket", lambda *_: pytest.fail("unexpected network"))
    assert robot.main(["--rpc", str(path), "--json"]) == 1
    report = json.loads(capsys.readouterr().out)
    _safe(report)
    assert report["rpc"] == {"mode": "PASSIVE", "alert_count": 0, "working_map_present": True}
    assert report["basic_complete"] is report["snapshot_complete"] is report["map_match"] is None
    assert set(report["blockers"]) == {"device.unverified", "bms.unverified", "emergency.unverified", "position.unverified"}
    path.write_bytes(json.dumps(dict(report, basic_complete=True, map_match=True, field_accepted=True)).encode())
    assert read_only_summary(path) == dict(evidence="rpc", basic_complete=None, map_match=None,
                                           field_accepted=False, software_ok=True)


@pytest.mark.parametrize("hds", [
    {}, {"http": 500}, {"explicit_list": False}, {"total": False}, {"total": -1}, {"rpc_ok": False},
    {"alerts": [{"fault": "private-session"}]},
])
def test_rpc_missing_or_conflicting_alerts_never_imply_zero(hds):
    report = {"blockers": [], "capabilities": {}}
    robot._review_rpc(report, {
        "hds": dict({"http": 200, "explicit_list": True, "total": 0}, **hds) if hds else {},
        "working_map": {"http": 200, "map_id_present": True, "rpc_ok": False},
        "motion": {"http": 200, "mode": "private-session", "running": True, "rpc_ok": True},
    })
    assert set(report["rpc"].values()) == {None}
    assert {"action.unverified", "map.unverified", "hds.unverified"} <= set(report["blockers"])
    assert "private-session" not in json.dumps(report)


def test_rpc_nonempty_alerts_are_counted_but_not_copied():
    report = {"blockers": [], "capabilities": {}}
    robot._review_rpc(report, {"hds": {"http": 200, "explicit_list": True, "total": 1,
                                       "alerts": [{"details": "private-session"}]}})
    assert "hds.alerts_present" in report["blockers"] and report["rpc"]["alert_count"] == 1
    assert "private-session" not in json.dumps(report)


@pytest.fixture
def replay(tmp_path, monkeypatch, capsys):
    def no_network(*args, **kwargs):
        pytest.fail("a replay must not create a socket")

    monkeypatch.setattr(socket, "socket", no_network)
    monkeypatch.setattr(robot, "_kit_checks", lambda: (True, True))

    def run(data, *, status=False, expected=1, now=1150, aimrt_json=False):
        path = tmp_path / "secret.json"
        original = json.dumps(data).encode()
        path.write_bytes(original)
        args = ["--status", str(path)] if status else ["--field", str(path), "--now-ms", str(now)]
        if aimrt_json:
            args.append("--aimrt-json")
        assert robot.main([*args, "--json"]) == expected
        assert path.read_bytes() == original
        streams = capsys.readouterr()
        assert not streams.err
        report = json.loads(streams.out)
        _safe(report)
        return report

    return run


def test_default_cli_only_checks_the_reviewed_offline_kit(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-B", "-S", robot.__file__, "--json"],
        cwd=tmp_path, stdin=subprocess.DEVNULL, capture_output=True, timeout=20,
    )
    assert proc.returncode == 0 and not proc.stderr
    report = json.loads(proc.stdout)
    _safe(report)
    assert report["software_ok"] and len(set(report["poi_names"])) == 11
    assert report["evidence"] == "none" and report["blockers"] == ["field.not_sampled"]
    assert report["basic_complete"] is report["snapshot_complete"] is report["map_match"] is None
    assert not list(tmp_path.iterdir())


def test_stdin_template_is_an_offline_report_only(tmp_path):
    proc = subprocess.run(
        [sys.executable, "-B", "-S", robot.__file__, "--field", "-", "--now-ms", "0", "--json"],
        cwd=tmp_path, input=json.dumps(_template()).encode(), capture_output=True, timeout=20,
    )
    assert proc.returncode == 1 and not proc.stderr
    report = json.loads(proc.stdout)
    _safe(report)
    assert report["evidence"] == "fieldcheck" and report["basic_complete"] is False
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("file", ["check.sh", "nanhu-hdu-readonly.pyz", "SHA256SUMS"])
def test_invalid_kit_never_executes(tmp_path, monkeypatch, file):
    copy = shutil.copytree(robot.KIT, tmp_path / "readonly")
    (copy / file).write_bytes(b"untrusted")
    monkeypatch.setattr(robot, "KIT", copy)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unverified kit executed"))
    report = robot.inventory()
    assert report["software_ok"] is False and report["checks"]["readonly_selftest"] is None


def test_malformed_selftest_cannot_pass_or_expose_output(monkeypatch):
    def run(cmd, **kwargs):
        assert cmd[-1] == "selftest" and Path(cmd[-2]) == robot.KIT / robot.ARCHIVE
        return subprocess.CompletedProcess(cmd, 0, stdout=b'{"passed":true,"token":"private-session"}', stderr=b"")

    monkeypatch.setattr(subprocess, "run", run)
    report = robot.inventory()
    _safe(report)
    assert not report["software_ok"] and report["blockers"] == ["readonly_selftest"]


def test_field_template_stays_blocked_and_full_replay_cannot_sign_off(replay):
    empty = replay(_template(), now=0)
    assert empty["basic_complete"] is False and len(empty["blockers"]) == 9
    full = replay(_field(), expected=0)
    assert full["software_version"] == "3.3.12" and full["basic_complete"] is True
    assert full["map_match"] is None and "MOTION" in full["capabilities"]["运控状态"]
    stale = replay(_field(), now=2101)
    assert "emergency.stale" in stale["blockers"]


def test_field_template_reuses_blank_a_export_without_running_inventory(monkeypatch, capsys):
    monkeypatch.setattr(robot, "inventory", lambda: pytest.fail("template ran checks"))
    assert robot.main(["--field-template"]) == 0
    assert json.loads(capsys.readouterr().out) == _template()


def test_disconnected_slot_and_omitted_active_never_become_zero_and_clear(replay):
    data = _field()
    frames = data["telemetry"]
    frames[telemetry.BMS_TOPIC]["payload"]["bms_datas"][0].update(bms_state="BatteryStatus_NotPulgin", charge=0)
    flags = frames[telemetry.EMERGENCY_TOPIC]["payload"]["data"]
    del flags["active"]
    report = replay(data)
    assert report["field_readings"] == {
        "slots": [{"connected": False, "charge_pct": None, "normal": None},
                  {"connected": True, "charge_pct": 86, "normal": True}],
        "estop_active": None, "stop_flags_asserted": 0, "alarms_asserted": 0,
    }
    assert "emergency.missing.active" in report["diagnostics"] and "emergency.clear_state" in report["blockers"]
    stale = replay(data, now=2101)["field_readings"]
    assert all(value is None for slot in stale["slots"] for value in slot.values())
    assert stale["estop_active"] is stale["stop_flags_asserted"] is stale["alarms_asserted"] is None


@pytest.mark.parametrize("flag", telemetry.STOP_FLAGS + telemetry.ALARM_FLAGS)
def test_individual_flags_are_counted_only_when_group_is_explicit(replay, flag):
    data = _field()
    flags = data["telemetry"][telemetry.EMERGENCY_TOPIC]["payload"]["data"]
    group = "stop_flags_asserted" if flag in telemetry.STOP_FLAGS else "alarms_asserted"
    flags[flag] = True
    report = replay(data)
    assert report["field_readings"][group] == 1 and f"emergency.asserted.{flag}" in report["diagnostics"]
    assert report["field_readings"]["estop_active"] is not False
    flags[flag] = 0
    report = replay(data)
    assert report["field_readings"][group] is None and f"emergency.invalid.{flag}" in report["diagnostics"]


def test_field_alarm_missing_flag_low_charge_and_bad_version(replay):
    data = _field()
    data["device"]["software"] = "private-session"
    frames = data["telemetry"]
    flags = frames[telemetry.EMERGENCY_TOPIC]["payload"]["data"]
    del flags["wired_emergency_stop"]
    frames[telemetry.BMS_TOPIC]["payload"]["bms_datas"][1]["charge"] = 20
    report = replay(data)
    assert report["software_version"] is None and report["basic_complete"] is False
    assert set(report["blockers"]) >= {"device.software", "emergency.clear_state", "bms.1.low"}
    flags["active"] = True
    assert "emergency.active" in replay(data)["blockers"]


def test_aimrt_rendering_cannot_confirm_clear_or_normal_even_with_high_charges(replay):
    data = _field()
    report = replay(data, aimrt_json=True)
    assert report["basic_complete"] is False
    assert {"bms.0.normal", "bms.1.normal", "emergency.clear_state"} <= set(report["blockers"])
    assert "aimrt.defaults_unverified" in report["diagnostics"]
    assert report["field_readings"] == {
        "slots": [{"connected": True, "charge_pct": 86, "normal": None}] * 2,
        "estop_active": None, "stop_flags_asserted": None, "alarms_asserted": None,
    }
    assert replay(data, expected=0)["basic_complete"] is True


def test_aimrt_default_slot_and_zero_cannot_confirm_disconnection_or_charge(replay):
    data = _field()
    packs = data["telemetry"][telemetry.BMS_TOPIC]["payload"]["bms_datas"]
    packs[0].update(bms_state="BatteryStatus_NotPulgin", charge=0)
    packs[1]["charge"] = 0
    report = replay(data, aimrt_json=True)
    assert report["field_readings"]["slots"] == [
        {"connected": None, "charge_pct": None, "normal": None},
        {"connected": True, "charge_pct": None, "normal": None},
    ]
    assert {"bms.0.connection", "bms.1.charge"} <= set(report["blockers"])
    assert "bms.0.disconnected" not in report["diagnostics"]


@pytest.mark.parametrize("trigger", ["active", "wired_emergency_stop", "back_tof_alarm", "reason"])
def test_aimrt_preserves_nondefault_faults_and_low_slot_without_averaging(replay, trigger):
    data = _field()
    frames = data["telemetry"]
    packs = frames[telemetry.BMS_TOPIC]["payload"]["bms_datas"]
    packs[0]["charge"], packs[1]["charge"] = 80, 15
    flags = frames[telemetry.EMERGENCY_TOPIC]["payload"]["data"]
    flags[trigger] = "Reason_ESTOP" if trigger == "reason" else True
    report = replay(data, aimrt_json=True)
    assert "bms.1.low" in report["blockers"] and "bms.0.low" not in report["blockers"]
    assert [slot["charge_pct"] for slot in report["field_readings"]["slots"]] == [80, 15]
    if trigger in ("active", "wired_emergency_stop", "reason"):
        assert report["field_readings"]["estop_active"] is True
    if trigger in ("wired_emergency_stop", "back_tof_alarm"):
        assert f"emergency.asserted.{trigger}" in report["diagnostics"]
    stale = replay(data, aimrt_json=True, now=2101)
    assert stale["field_readings"]["estop_active"] is None
    assert "bms.1.low" not in stale["blockers"]


def test_aimrt_does_not_relax_input_allowlist_or_accept_a_different_source(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(robot, "_kit_checks", lambda: (True, True))
    data = _field()
    data["telemetry"][telemetry.EMERGENCY_TOPIC]["payload"]["data"]["raw"] = "private-session"
    path = tmp_path / "secret.json"
    path.write_bytes(json.dumps(data).encode())
    assert robot.main(["--field", str(path), "--now-ms", "1150", "--aimrt-json"]) == 2
    with pytest.raises(SystemExit) as exc:
        robot.main(["--status", str(path), "--aimrt-json"])
    assert exc.value.code == 2
    streams = capsys.readouterr()
    assert not streams.out and "secret.json" not in streams.err and "private-session" not in streams.err


def test_topology_export_stays_separate_from_competition_pois(replay):
    data = _field()
    ident = 1000099999999
    data["telemetry"][telemetry.MAP_RPC] = {"received_ms": 1100, "payload": {"data": {"map_id": ident}}}
    targets = dict(zip("home front lift wc bags food meeting kiosk".split(), range(8)))
    data["topology"] = {
        "config": {"map_id": ident, "targets": targets},
        "snapshot": {
            "current": {"data": {"map_id": ident}},
            "topology_request": {"command": "TopoCommand_GET_TOPO_MSG", "map_id": ident},
            "topology": {"data": {"points": [
                {"point_id": key, "point_type": "NaviPointType_NAVI_POINT"} for key in targets.values()
            ]}},
        },
    }
    report = replay(data, expected=0)
    assert report["map_match"] is True and report["capabilities"]["点位标定及往返"] == "待逐点签收"
    data["telemetry"][telemetry.MAP_RPC]["payload"]["data"]["map_id"] += 1
    assert "topology.wrong_map" in replay(data)["blockers"]


def test_status_single_frame_is_not_a_complete_field_check(replay):
    data = _status()
    report = replay(data, status=True, expected=0)
    assert report["snapshot_complete"] is True and report["basic_complete"] is report["map_match"] is None
    data["ages"]["position"] = 501
    data["blockers"] = ["private-session", "192.0.2.1"]
    report = replay(data, status=True)
    assert "status.position_unavailable" in report["blockers"]
    assert report["snapshot_complete"] is False


def test_demo_redacted_and_map_only_status_cannot_clear_missing_readings(replay):
    data = _status()
    assert replay({**data, "demo": True}, status=True)["blockers"] == ["status.demo"]
    data.update(version=2, scope="map-tf", can_record=False, action=None, estop=None,
                blockers=["scope.map_edit"], batteries=[None, None])
    data["ages"].update(action=None, emergency=None, bms=None)
    report = replay(data, status=True)
    assert report["blockers"] == ["status.map_edit_only"] and report["capabilities"]["双槽电池"] == "未测"
    for key in ("map_key", "map_id", "position"):
        del data[key]
    assert "status.map_unavailable" in replay(data, status=True)["blockers"]


def test_status_cannot_grant_motion_or_supply_unknown_fields(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(robot, "_kit_checks", lambda: (True, True))
    path = tmp_path / "secret.json"
    for override in ({"motion_authorized": True}, {"trajectory": ["private-session"]}, {"demo": None}):
        path.write_text(json.dumps({**_status(), **override}), encoding="utf-8")
        assert robot.main(["--status", str(path), "--json"]) == 2
        streams = capsys.readouterr()
        assert not streams.out and "secret.json" not in streams.err and "private-session" not in streams.err


@pytest.mark.parametrize("content", [
    '{"device": {}, "device": {}}', '{"raw":"private-session"}', '{"device": NaN}', '[]', 'not json',
])
def test_invalid_files_do_not_echo_paths_or_inputs(tmp_path, monkeypatch, capsys, content):
    monkeypatch.setattr(robot, "_kit_checks", lambda: (True, True))
    path = tmp_path / "secret.json"
    path.write_text(content, encoding="utf-8")
    assert robot.main(["--field", str(path), "--now-ms", "0"]) == 2
    streams = capsys.readouterr()
    assert not streams.out and "secret.json" not in streams.err and "private-session" not in streams.err


@pytest.mark.parametrize("arg", ["https://192.0.2.1/private-session", r"\\192.0.2.1\private-session"])
def test_remote_inputs_and_unexpected_flags_are_rejected(arg, monkeypatch, capsys):
    monkeypatch.setattr(robot, "_kit_checks", lambda: (True, True))
    assert robot.main(["--status", arg]) == 2
    with pytest.raises(SystemExit) as exc:
        robot.main(["--read-adu", arg])
    assert exc.value.code == 2
    assert "private-session" not in capsys.readouterr().err


def _series(*, scope="full", key="a" * 64):
    samples = []
    for i in range(20):
        status = _status()
        status.update(map_key=key, position={"x": .5, "y": -.5, "yaw": 179 if i % 2 else -179})
        # The map RPC can be cached. A still, stationary pose is valid. Old fix
        # timestamps or exact copies of a whole payload are not.
        status["ages"]["map"] = 10 + 500 * (i % 11) + 20 * (i // 11)
        if scope != "full":
            status.update(version=2, scope=scope, can_record=False, action=None, estop=None,
                          blockers=["scope.map_edit"], batteries=[None, None])
            status["ages"].update(action=None, emergency=None, bms=None)
            if scope == "map-only":
                status["position"] = status["ages"]["position"] = None
        samples.append({"at_ms": 10000 + 500 * i, "status": status})
    return {"tf_frame": "pelvis_link" if scope == "map-tf" else "base_link", "samples": samples}


def _layout():
    # One synthetic PNG pixel. Never open any existing map or layout.
    layout = {
        "id": "1000099999999", "name": "private-session", "width": 1, "height": 1,
        "origin_x": 0, "origin_y": 0, "resolution": 1, "rotation": 0,
        "image": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=",
    }
    points, bindings = [], {}
    for i, key in enumerate(sorted(robot.POIS)):
        ident = "r:1" if i == 0 else f"l:{i}"
        points.append({"id": ident, "name": f"private-session-{i}", "x": .05 * i, "y": -.5, "yaw": 0,
                       "source": "map" if i == 0 else "pin"})
        bindings[key] = ident
    doc = robot.model.document(layout, points, bindings["welcome_origin"], bindings["charging_station"])
    doc["poi"] = {"map_key": robot.model.fingerprint(doc), "bindings": bindings}
    return doc


@pytest.fixture
def series_replay(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("network in offline replay"))
    monkeypatch.setattr(robot, "_kit_checks", lambda: (True, True))

    def run(data, *, layout=None, expected=1):
        path = tmp_path / "secret.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        args = ["--series", str(path), "--json"]
        if layout is not None:
            doc_path = tmp_path / "private-session.json"
            doc_path.write_text(json.dumps(layout), encoding="utf-8")
            args += ["--layout", str(doc_path)]
        before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
        assert robot.main(args) == expected
        streams = capsys.readouterr()
        assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
        assert "private-session" not in streams.err and "secret.json" not in streams.err
        if expected == 2:
            assert streams.err and not streams.out
            return
        assert not streams.err and "iVBORw" not in streams.out and "at_ms" not in streams.out
        report = json.loads(streams.out)
        _safe(report)
        assert report["evidence"] == "status" and report["software_version"] is None
        assert report["basic_complete"] is report["map_match"] is report["snapshot_complete"] is None
        assert report["series"]["complete"] is (expected == 0)
        return report
    return run


@pytest.mark.parametrize("scope", ["full", "map-tf"])
def test_twenty_frames_reuse_a_decode_and_keep_scope_and_attestation_separate(series_replay, scope):
    report = series_replay(_series(scope=scope), expected=0)
    assert report["status_scope"] == scope and not report["blockers"] and not report["diagnostics"]
    assert report["series"] == {
        "samples": 20, "valid": 20, "complete": True, "position_usable": True,
        "telemetry_complete": True if scope == "full" else None, "layout_match": None, "bindings_complete": None,
    }
    if scope == "map-tf":
        assert report["capabilities"]["双槽电池"] == report["capabilities"]["急停与报警位"] == "未测"


def test_map_only_and_probe_counts_do_not_prove_localization(series_replay):
    report = series_replay(_series(scope="map-only"))
    assert "series.position_unavailable" in report["blockers"] and report["series"]["telemetry_complete"] is None
    assert report["series"]["valid"] == 0
    series_replay({"samples": 20, "passed": True, "valid": 20}, expected=2)


@pytest.mark.parametrize(("change", "code"), [
    (lambda d: d["samples"].pop(), "series.sample_count"),
    (lambda d: d["samples"].append(d["samples"][0]), "series.sample_count"),
    (lambda d: d.update(tf_frame="private-session"), "series.tf_frame"),
    (lambda d: d["samples"][2].update(at_ms=10500), "series.clock_order"),
    (lambda d: d["samples"][-1].update(at_ms=20500), "series.sample_interval"),
    (lambda d: d["samples"][2].update(status=d["samples"][0]["status"]), "series.repeated_frame"),
    (lambda d: d["samples"][2].update(status=_series(scope="map-tf")["samples"][2]["status"]),
     "series.scope_changed"),
    (lambda d: d["samples"][2]["status"].update(demo=True), "status.demo"),
    (lambda d: d["samples"][2]["status"].update(map_key=robot.model.fingerprint(robot.model.example())),
     "status.demo"),
    (lambda d: d["samples"][2]["status"].update(motion_authorized=True), "series.invalid_status"),
    (lambda d: d["samples"][2]["status"].update(generation=9), "series.map_changed"),
    (lambda d: d["samples"][2]["status"]["ages"].update(map=1200), "series.source_clock_order"),
    (lambda d: d["samples"][2]["status"].update(map_id="12"), "series.map_changed"),
    (lambda d: d["samples"][2]["status"].update(map_key="b" * 64), "series.map_changed"),
    (lambda d: d["samples"][2]["status"].pop("map_id"), "series.map_unavailable"),
    (lambda d: d["samples"][2]["status"].pop("position"), "series.position_unavailable"),
    (lambda d: d["samples"][2]["status"]["position"].update(yaw=181), "series.invalid_status"),
    (lambda d: d["samples"][2]["status"]["position"].update(x=.56), "series.position_unstable"),
    (lambda d: d["samples"][2]["status"]["position"].update(yaw=160), "series.position_unstable"),
    (lambda d: d["samples"][2]["status"].update(batteries=[None, 91]), "series.telemetry_incomplete"),
    (lambda d: d["samples"][2]["status"].update(estop=True), "series.telemetry_incomplete"),
    (lambda d: d["samples"][2]["status"].update(blockers=["private-session"]), "series.blocked"),
])
def test_a_bad_frame_or_mismatched_window_cannot_pass(series_replay, change, code):
    data = _series()
    change(data)
    assert code in series_replay(data)["blockers"]


def test_repeated_position_timestamp_and_future_sources_do_not_count(series_replay):
    data = _series()
    data["samples"][-1].update(at_ms=19400)
    data["samples"][-1]["status"]["ages"]["position"] = 410
    assert "series.repeated_fix" in series_replay(data)["blockers"]
    for frame in data["samples"]:
        frame["at_ms"] -= 10000
    assert "series.clock_invalid" in series_replay(data)["blockers"]


def test_cached_source_counts_and_conflicting_values_at_one_time(series_replay):
    data = _series()
    status = data["samples"][1]["status"]
    status["ages"].update(bms=510, emergency=510, action=510)
    report = series_replay(data, expected=0)
    assert report["distinct_readings"] == {"bms": 19, "emergency": 19, "action": 19, "map": 2, "position": 20}
    status.update(batteries=[77, 73], action="MotionControlAction_MOTION")
    report = series_replay(data)
    assert "series.source_conflict" in report["blockers"]
    assert set(report["diagnostics"]) == {"bms.same_time_conflict", "action.same_time_conflict"}
    assert not report["series"]["telemetry_complete"]


@pytest.mark.parametrize(("name", "age"), [
    ("position", 501), ("bms", 1001), ("emergency", 1001), ("map", 6501), ("action", 6501),
])
def test_stale_frame_has_a_bounded_diagnostic_code(series_replay, name, age):
    data = _series()
    data["samples"][5]["status"]["ages"][name] = age
    report = series_replay(data)
    assert f"{name}.stale" in report["diagnostics"] and report["series"]["valid"] < 20


def test_diagnostics_do_not_copy_device_supplied_keys(replay, series_replay):
    data = _field()
    del data["telemetry"][telemetry.EMERGENCY_TOPIC]["payload"]["data"]["wired_emergency_stop"]
    assert replay(data)["diagnostics"] == ["emergency.missing.wired_emergency_stop"]
    status = _status()
    status.update(missing=["private-session", "wired_emergency_stop"], batteries=[20, None])
    assert set(replay(status, status=True)["diagnostics"]) == {
        "emergency.missing.wired_emergency_stop", "bms.0.low", "bms.1.unavailable",
    }
    data = _series()
    data["samples"][1]["status"].update(missing=["private-session", "reason"])
    assert series_replay(data)["diagnostics"] == ["emergency.missing.reason"]


def test_single_frame_rejects_relabelled_demo_and_never_exposes_replay_data(replay):
    status = _status()
    status["map_key"] = robot.model.fingerprint(robot.model.example())
    report = replay(status, status=True)
    assert report["blockers"] == ["status.demo"] and not report["snapshot_complete"]


def test_layout_arguments_must_be_explicit_and_local(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("network in offline replay"))
    monkeypatch.setattr(robot, "_kit_checks", lambda: (True, True))
    path = tmp_path / "secret.json"
    path.write_text(json.dumps(_series()), encoding="utf-8")
    for args in (["--layout", "private-session"], ["--series", "-", "--layout", "-"],
                 ["--series", str(path), "--now-ms", "1"]):
        with pytest.raises(SystemExit) as exc:
            robot.main(args)
        assert exc.value.code == 2
    assert robot.main(["--series", str(path), "--layout", r"\\192.0.2.1\private-session"]) == 2
    streams = capsys.readouterr()
    assert not streams.out and "192.0.2.1" not in streams.err and "private-session" not in streams.err


def test_layout_checks_identity_pose_bounds_and_all_eleven_bindings(series_replay):
    doc = _layout()
    data = _series(key=doc["poi"]["map_key"])
    summary = series_replay(data, layout=doc, expected=0)["series"]
    assert summary["layout_match"] and summary["bindings_complete"]
    for frame in data["samples"]:
        frame["status"]["position"]["x"] = 1.01
    report = series_replay(data, layout=doc)
    assert "layout.position_outside" in report["blockers"] and not report["series"]["position_usable"]
    assert "layout.wrong_map" in series_replay(_series(), layout=doc)["blockers"]
    assert "layout.demo" in series_replay(_series(), layout=robot.model.example())["blockers"]


@pytest.mark.parametrize(("change", "code"), [
    (lambda d: d["poi"]["bindings"].pop("elevator"), "layout.bindings_incomplete"),
    (lambda d: d["poi"]["bindings"].update(elevator=d["poi"]["bindings"]["lobby_bar"]), "layout.invalid"),
    (lambda d: d["poi"]["bindings"].update(front_desk="l:void"), "layout.invalid"),
    (lambda d: d.update(home=d["poi"]["bindings"]["front_desk"]), "layout.invalid"),
    (lambda d: d.update(dock=d["poi"]["bindings"]["restaurant"]), "layout.invalid"),
    (lambda d: d["points"][0].update(x=.12), "layout.invalid"),
])
def test_binding_drafts_and_stale_fingerprints_do_not_pass(series_replay, change, code):
    doc = _layout()
    data = _series(key=doc["poi"]["map_key"])
    change(doc)
    report = series_replay(data, layout=doc)
    assert code in report["blockers"] and not report["series"]["bindings_complete"]


def test_hotelctl_series_stdin_stays_compatible_with_report_reader(tmp_path):
    from deploy.scripts.competition_report import read_only_summary
    proc = subprocess.run(
        [sys.executable, "-B", str(Path(robot.__file__).with_name("hotelctl.py")), "robot", "--series", "-", "--json"],
        cwd=tmp_path, input=json.dumps(_series()).encode(), capture_output=True, timeout=20,
    )
    assert proc.returncode == 0 and not proc.stderr
    report = json.loads(proc.stdout)
    _safe(report)
    assert report["series"]["complete"] and not list(tmp_path.iterdir())
    path = tmp_path / "summary.json"
    path.write_bytes(proc.stdout)
    assert read_only_summary(path) == {"evidence": "status", "software_ok": True, "field_accepted": False,
                                       "basic_complete": None, "map_match": None,
                                       "series": report["series"], "status_scope": "full"}
