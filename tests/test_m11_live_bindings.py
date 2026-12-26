"""M11.2 CLI tests. All HTTP traffic terminates in a fake transport."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import socket
from pathlib import Path

import pytest

from deploy.scripts import live_bindings as cli
from modules.module_a_nav.live import nav_executor


SECRET = "private-value-DO-NOT-PRINT"
BRIDGE = "http://127.0.0.1:19876"
HUB = "http://127.0.0.1:18080/hotel/"
NAMES = [row["poi_id"] for row in json.loads(cli.CATALOG.read_bytes())["pois"]]
CHECKS = ["poi_catalog_sync", "da2df29_integrity", "module_d_isolation",
          "module_a_bindings", "module_a_bridge", "hub_health"]


def write_json(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def telemetry():
    return {"ok": True, "localization_ok": True, "map_id": 17, "estop": False,
            "pose": {"floor": "1F", "x": 1.25, "y": -2.0, "yaw": 0.4}, "private": SECRET}


def calibrated():
    return {"map_id": 17, "pois": {
        name: {"target": {"id": i + 1, "source": "live_capture", "x": float(i), "y": 0.0, "yaw": 0.0}}
        for i, name in enumerate(NAMES)
    }}


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    def offline(*args, **kwargs):
        pytest.fail("Unexpected network connection")

    monkeypatch.setattr(socket, "create_connection", offline)
    monkeypatch.setattr(cli, "HOME", tmp_path)
    monkeypatch.setattr(cli, "D_ENV", tmp_path / "d.env")
    monkeypatch.delenv(cli.BRIDGE_TOKEN, raising=False)


@pytest.fixture
def run(capsys):
    def invoke(*args, rc=0):
        code = cli.main([str(arg) for arg in args])
        out, err = capsys.readouterr()
        assert SECRET not in out + err
        assert not err
        result = json.loads(out)
        assert code == rc, result
        assert result["ok"] is (rc == 0)
        if args[0] == "stack-check":
            rows = result["checks"]
            assert [row["name"] for row in rows] == CHECKS
            assert all(row["status"] in ("pass", "warn", "fail", "skip") and "detail" in row for row in rows)
            assert result["ok"] is (not any(row["status"] == "fail" for row in rows))
        return result
    return invoke


@pytest.fixture
def sample(monkeypatch):
    data = telemetry()

    class FakeBridge:
        def __init__(self, url, token):
            assert url == cli.DEFAULT_URL
            assert token == SECRET

        def telemetry(self):
            return data

    monkeypatch.setenv(cli.BRIDGE_TOKEN, SECRET)
    monkeypatch.setattr(cli, "BridgeClient", FakeBridge)
    return data


@pytest.fixture
def http_api(monkeypatch):
    calls = []
    replies = {
        "/api/v1/health": {"ok": True, "active_session_id": SECRET},
        "/api/v1/telemetry": telemetry(),
        "/api/v1/clearance?radius_m=2.0": {
            "ok": True, "clearance_ok": True, "min_obstacle_m": 2.5, "age_ms": 30,
            "sample_count": 10, "source": SECRET, "reason": None,
        },
        "/hotel/api/health": {"status": "ok", "db_ok": True, "robot": {"note": SECRET}},
    }

    class Connection:
        def __init__(self, host, port, timeout):
            assert host == "127.0.0.1" and timeout > 0
            self.port = port

        def request(self, method, path, body=None, headers=None):
            assert method == "GET" and body is None
            assert path in replies
            calls.append(path)
            if path.startswith("/api/v1/"):
                assert self.port == 19876 and headers.get("X-Bridge-Token") == SECRET
            else:
                assert self.port == 18080 and SECRET not in str(headers)
            self.reply = replies[path]

        def getresponse(self):
            if isinstance(self.reply, Exception):
                raise self.reply
            return self

        status = 200

        def read(self, size):
            return json.dumps(self.reply).encode()[:size]

        def close(self):
            pass

    monkeypatch.setattr(http.client, "HTTPConnection", Connection)
    return replies, calls


def test_template_catalog_order_pnc_lf_no_overwrite(tmp_path, run):
    path = tmp_path / "private" / "bindings.json"
    run("init-template", "--map-id", "17", "--out", path)
    raw = path.read_bytes()
    assert raw.endswith(b"\n") and b"\r" not in raw
    data = nav_executor.load_bindings(path)
    map_id, goals = nav_executor.validate_bindings(data)
    assert map_id == 17 and list(goals) == NAMES and len(goals) == 9
    for index, goal in enumerate(goals.values(), 1):
        target = goal["target"]
        assert target == {"source": "uncalibrated_template", "id": index, "x": 0.0, "y": 0.0, "yaw": 0.0}
        assert all(type(target[key]) is float for key in ("x", "y", "yaw"))
        assert goal["path"] == cli.PNC_PATH and goal["payload"]["map_id"] == 17
    run("init-template", "--map-id", "another", "--out", path, rc=1)
    assert path.read_bytes() == raw
    run("init-template", "--map-id", "another", "--out", path, "--overwrite",
        "--pnc-path", "/rpc/aimdk.protocol.PncService/PlanningNaviToGoal")
    data = nav_executor.load_bindings(path)
    assert data["map_id"] == "another"
    assert data["pois"]["front_desk"]["payload"]["target_id"] == 2


@pytest.mark.parametrize("folder", [".", "contracts", "modules", "hub", "deploy", "docs", "tests",
                                    "other", "runtime/../contracts"])
def test_both_writers_reject_repo_except_runtime(tmp_path, monkeypatch, run, folder):
    root = tmp_path / "repo"
    monkeypatch.setattr(cli, "ROOT", root)
    path = root / folder / "private.json"
    for args in (("init-template", "--map-id", 17, "--overwrite"), ("capture", "--poi", "front_desk")):
        result = run(*args, "--out", path, rc=1)
        assert "RUNTIME" in result["error"]
    assert not root.exists()


def test_output_guard_recognizes_repo_alias(tmp_path, monkeypatch, run):
    root = tmp_path / "repo"
    (root / "deploy").mkdir(parents=True)
    monkeypatch.setattr(cli, "ROOT", root)
    if os.name == "nt":
        alias = Path("\\\\?\\" + str(root))
    else:
        alias = tmp_path / "alias"
        alias.symlink_to(root, target_is_directory=True)
    path = alias / "deploy/private.json"
    result = run("init-template", "--map-id", 17, "--out", path, "--overwrite", rc=1)
    assert "RUNTIME" in result["error"] and not path.exists()


def test_runtime_allowed_and_subcommand_options_not_abbreviated(tmp_path, monkeypatch, run, capsys):
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    path = tmp_path / "runtime/site/test.json"
    run("init-template", "--map-id", 17, "--out", path)
    assert path.is_file()
    with pytest.raises(SystemExit) as exc:
        cli.main(["validate", str(path), "--allow-tem", "--bridge-url", SECRET])
    assert exc.value.code == 2 and SECRET not in capsys.readouterr().err


def test_template_blocked_until_every_point_calibrated(tmp_path, run):
    path = tmp_path / "bindings.json"
    run("init-template", "--map-id", "test", "--out", path)
    assert "uncalibrated_template" in run("validate", path, "--json", rc=1)["error"]
    assert run("validate", path, "--allow-template", "--json")["warnings"]
    data = calibrated()
    data["pois"]["charging_station"]["target"]["source"] = "uncalibrated_template"
    write_json(path, data)
    assert "charging_station" in run("validate", path, "--json", rc=1)["error"]
    assert run("stack-check", "--bindings", path, "--json", rc=1)["checks"][3]["status"] == "fail"


def test_spacing_uses_xy_and_strict_threshold(tmp_path, run):
    data = calibrated()
    target = data["pois"]["front_desk"]["target"]
    target.update(x=0.03, y=0.039, yaw=3.14)
    path = write_json(tmp_path / "bindings.json", data)
    assert "0.05" in run("validate", path, "--json", rc=1)["error"]
    assert run("validate", path, "--allow-template", "--json")["warnings"]
    target.update(x=0, y=0.05)
    write_json(path, data)
    assert not run("validate", path, "--json")["warnings"]
    target["y"] = float("nan")
    write_json(path, data)
    run("validate", path, "--allow-template", "--json", rc=1)


def test_duplicate_json_key_rejected_even_with_allow_template(tmp_path, run):
    path = tmp_path / "bad.json"
    path.write_text('{"map_id":17,' + json.dumps(calibrated())[1:], encoding="utf-8")
    run("validate", path, "--json", "--allow-template", rc=1)


@pytest.mark.parametrize(("key", "bad"), [
    ("ok", False), ("ok", 1), ("localization_ok", 1), ("localization_ok", False),
    ("map_id", True), ("map_id", None), ("map_id", ""), ("map_id", " "), ("map_id", 1.5),
    ("map_id", 0), ("map_id", "0"), ("map_id", -1),
    ("pose", None), ("floor", "2F"), ("floor", None), ("x", float("nan")),
    ("y", float("inf")), ("yaw", -float("inf")), ("x", True), ("yaw", "0.1"),
])
def test_bad_telemetry_never_changes_file(tmp_path, sample, run, key, bad):
    path = write_json(tmp_path / "bindings.json", calibrated())
    before = path.read_bytes()
    (sample["pose"] if key in ("x", "y", "yaw", "floor") else sample)[key] = bad
    run("capture", "--poi", "front_desk", "--out", path, "--reset-map", rc=1)
    assert path.read_bytes() == before


def test_capture_create_update_map_guard_and_reset(tmp_path, run, sample):
    path = tmp_path / "bindings.json"
    run("capture", "--poi", "front_desk", "--out", path)
    data = nav_executor.load_bindings(path)
    assert data["map_id"] == 17 and list(data["pois"]) == NAMES
    point = data["pois"]["front_desk"]
    assert point["floor"] == "1F" and point["map_id"] == 17
    assert point["target"] == {"id": 2, "source": "live_capture", "x": 1.25, "y": -2.0, "yaw": .4}
    assert point["payload"]["pose"] == {"position": {"x": 1.25, "y": -2.0}, "angle": .4}
    assert SECRET not in path.read_text(encoding="utf-8")
    assert b"\r" not in path.read_bytes()
    sample["pose"]["x"] += 1.0
    run("capture", "--poi", "elevator", "--out", path, "--source", "manual", "--id", 99)
    updated = nav_executor.load_bindings(path)
    assert updated["pois"]["front_desk"] == point
    target = updated["pois"]["elevator"]["target"]
    assert target["source"] == "manual" and target["id"] == 99 and target["x"] == 2.25
    before = path.read_bytes()
    sample["map_id"] = 18
    assert "MAP_MISMATCH" in run("capture", "--poi", "ballroom", "--out", path, rc=1)["error"]
    assert path.read_bytes() == before
    run("capture", "--poi", "ballroom", "--out", path, "--reset-map")
    map_id, goals = nav_executor.validate_bindings(nav_executor.load_bindings(path))
    assert map_id == 18 and goals["ballroom"]["target"]["source"] == "live_capture"
    assert all(row["target"]["source"] == cli.TEMPLATE for name, row in goals.items() if name != "ballroom")


def test_capture_rejects_unknown_poi_and_corrupt_file_before_contact(tmp_path, run):
    path = tmp_path / "bad.json"
    run("capture", "--poi", SECRET, "--out", path, rc=1)
    assert not path.exists()
    path.write_text("null", encoding="utf-8")
    run("capture", "--poi", "front_desk", "--out", path, "--reset-map", rc=1)
    assert path.read_bytes() == b"null"


def test_atomic_replace_failure_keeps_original_and_cleans_up(tmp_path, run, sample, monkeypatch):
    path = write_json(tmp_path / "bindings.json", calibrated())
    before = path.read_bytes()
    attempts = []

    def fail_replace(src, dst):
        assert Path(src).parent == tmp_path and dst == path
        assert nav_executor.load_bindings(src)["pois"]["front_desk"]["target"]["x"] == 1.25
        attempts.append(src)
        raise PermissionError(SECRET)

    monkeypatch.setattr(cli.os, "replace", fail_replace)
    run("capture", "--poi", "front_desk", "--out", path, rc=1)
    assert len(attempts) == 1 and path.read_bytes() == before and list(tmp_path.iterdir()) == [path]


def test_capture_entire_template_and_validate_with_custom_token(tmp_path, monkeypatch, http_api, run):
    replies, calls = http_api
    monkeypatch.setenv("MY_BRIDGE_TOKEN", SECRET)
    path = tmp_path / "bindings.json"
    run("init-template", "--map-id", 17, "--out", path)
    for i, poi in enumerate(NAMES):
        replies["/api/v1/telemetry"]["pose"]["x"] = float(i)
        run("capture", "--poi", poi, "--out", path, "--bridge-url", BRIDGE, "--token-env", "MY_BRIDGE_TOKEN")
    assert calls == ["/api/v1/telemetry"] * 9
    run("validate", path, "--json")


def test_colocated_capture_and_7_point_validation(tmp_path, monkeypatch, http_api, run):
    replies, calls = http_api
    monkeypatch.setenv("MY_BRIDGE_TOKEN", SECRET)
    path = tmp_path / "bindings7.json"
    run("init-template", "--map-id", 17, "--out", path)
    physical_pois = [p for p in NAMES if p not in ("luggage", "restaurant")]
    assert len(physical_pois) == 7
    for i, poi in enumerate(physical_pois):
        replies["/api/v1/telemetry"]["pose"]["x"] = float(i)
        run("capture", "--poi", poi, "--out", path, "--bridge-url", BRIDGE, "--token-env", "MY_BRIDGE_TOKEN")
    assert calls == ["/api/v1/telemetry"] * 7
    data = nav_executor.load_bindings(path)
    assert data["pois"]["luggage"]["target"]["x"] == data["pois"]["front_desk"]["target"]["x"]
    assert data["pois"]["restaurant"]["target"]["x"] == data["pois"]["elevator"]["target"]["x"]
    run("validate", path, "--json")
    data["pois"]["elevator"]["target"]["x"] = data["pois"]["front_desk"]["target"]["x"]
    write_json(path, data)
    assert "0.05" in run("validate", path, "--json", rc=1)["error"]


def test_validate_online_map_and_floor_even_with_allow_template(tmp_path, monkeypatch, http_api, run):
    replies, calls = http_api
    monkeypatch.setenv(cli.BRIDGE_TOKEN, SECRET)
    path = write_json(tmp_path / "bindings.json", calibrated())
    args = ("validate", path, "--bridge-url", BRIDGE, "--json")
    run(*args)
    live = replies["/api/v1/telemetry"]
    live["map_id"] = "17"
    assert "MAP_MISMATCH" in run(*args, "--allow-template", rc=1)["error"]
    live["map_id"] = 17
    live["pose"]["floor"] = "2F"
    run(*args, rc=1)
    assert calls == ["/api/v1/telemetry"] * 3


@pytest.fixture
def stack(tmp_path):
    bindings = write_json(tmp_path / "bindings.json", calibrated())
    write_json(tmp_path / "live-a-state.json", {
        "run_id": SECRET, "status": "running", "mode": "observe", "allow_live_motion": False,
        "bridge_url": BRIDGE, "bindings_path": str(bindings), "hub_url": "ws://127.0.0.1:18080",
    })
    (tmp_path / "live-a.env").write_text(
        f'HOTEL_HDU_BRIDGE_TOKEN="{SECRET}"\nROBOT_DEVICE_TOKEN={SECRET}\n', encoding="utf-8")
    write_json(tmp_path / "local-d-state.json", {
        "mode": "cloud_tunnel", "tunnel_state": "connected", "d_pid": 321, "status": SECRET, "log": SECRET,
    })
    cli.D_ENV.write_text(
        f"AGIBOT_APP_KEY={SECRET}\nAGIBOT_APP_SECRET={SECRET}\nVOLC_ASR_API_KEY={SECRET}\n"
        f"HUB_INGEST_TOKEN={SECRET}\nHOTEL_SKILL_ISOLATION=true\nHOTEL_KB_PROVIDER=inline_context\n"
        "OTA_SCREEN_HOST=127.0.0.1\nDIALOGUE_METRICS_PUSH_URL=http://localhost:18080/api/hub/events/dialogue\n"
        "HUB_NAV_REQUEST_URL=http://127.0.0.1:18080/api/hub/events/nav-request\n"
        "OTA_SCREEN_WEBHOOK_URL=http://127.0.0.1:18080/api/hub/events/ota-screen\n", encoding="utf-8")
    return ("stack-check", "--json", "--hub-url", HUB, "--live-a-state", tmp_path / "live-a-state.json",
            "--local-d-state", tmp_path / "local-d-state.json", "--d-env", cli.D_ENV)


def test_stack_six_pass_read_only_and_redacted(stack, run, http_api, tmp_path):
    replies, calls = http_api
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    result = run(*stack)
    assert result["summary"] == {"pass": 6, "fail": 0, "warn": 0, "skip": 0}
    assert calls == list(replies)
    detail = result["checks"][2]["detail"]
    assert detail["mode"] == "cloud_tunnel" and detail["tunnel_state"] == "connected"
    assert detail["d_pid_present"] and detail["hooks"] == 3
    assert {p: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_stack_optional_inputs_skipped_and_explicit_overrides(tmp_path, run, http_api, monkeypatch):
    _, calls = http_api
    write_json(tmp_path / "live-a-state.json", {"status": "stopped", "bridge_url": SECRET})
    result = run("stack-check")
    assert [check["status"] for check in result["checks"]] == ["pass", "pass"] + ["skip"] * 4
    assert not calls
    monkeypatch.setenv(cli.BRIDGE_TOKEN, SECRET)
    path = write_json(tmp_path / "bindings.json", calibrated())
    result = run("stack-check", "--bridge-url", BRIDGE, "--bindings", path)
    assert result["summary"]["pass"] == 4 and len(calls) == 3


@pytest.mark.parametrize(("key", "value"), [
    ("HOTEL_SKILL_ISOLATION", "false"), ("HOTEL_KB_PROVIDER", "remote"), ("OTA_SCREEN_HOST", "0.0.0.0"),
    ("HUB_NAV_REQUEST_URL", "http://localhost.invalid/"), ("DIALOGUE_METRICS_PUSH_URL", "file:///tmp/"),
    pytest.param("OTA_SCREEN_WEBHOOK_URL", f"http://{SECRET}@127.0.0.1:18080/", id="hook-userinfo"),
])
def test_d_isolation_failure_never_echoes_values(stack, run, http_api, key, value):
    with cli.D_ENV.open("a", encoding="utf-8") as stream:
        stream.write(f"{key}={value}\n")
    result = run(*stack, rc=1)
    assert result["summary"]["fail"] == 1
    assert result["checks"][2]["detail"]["invalid"] == [key]


def test_stack_reports_all_six_failures_without_leaking_errors(stack, tmp_path, monkeypatch, run, http_api):
    nav = tmp_path / "nav"
    (nav / "nanhu/navigation").mkdir(parents=True)
    (nav / "nanhu/navigation/poi_catalog.json").write_bytes(cli.CATALOG.read_bytes() + b"\n")
    shutil.copytree(cli.NAV / "hdu", nav / "hdu")
    (nav / "hdu/trial/nanhu-navigation-trial.pyz").write_bytes(b"changed")
    monkeypatch.setattr(cli, "NAV", nav)
    cli.D_ENV.write_text(f"HOTEL_SKILL_ISOLATION={SECRET}", encoding="utf-8")
    (tmp_path / "bindings.json").write_text(SECRET, encoding="utf-8")
    replies, calls = http_api
    replies["/api/v1/health"] = OSError(SECRET)
    replies["/api/v1/telemetry"] = {"ok": False, "error": SECRET}
    replies["/api/v1/clearance?radius_m=2.0"]["clearance_ok"] = False
    replies["/hotel/api/health"] = {"status": "degraded", "reason": SECRET}
    result = run(*stack, rc=1)
    assert calls == list(replies)
    assert result["summary"]["fail"] == 6
    assert result["checks"][1]["detail"] == "FILE_MISMATCH trial"
    assert result["checks"][4]["detail"] == {"health": False, "telemetry": False, "clearance": False}


def test_manifest_replacement_not_trusted(tmp_path, monkeypatch, run):
    nav = tmp_path / "nav"
    shutil.copytree(cli.NAV / "hdu", nav / "hdu")
    (nav / "nanhu/navigation").mkdir(parents=True)
    shutil.copyfile(cli.CATALOG, nav / "nanhu/navigation/poi_catalog.json")
    monkeypatch.setattr(cli, "NAV", nav)
    (nav / "hdu/mapdesk/SHA256SUMS").write_text("", encoding="ascii")
    assert run("stack-check", rc=1)["checks"][1]["detail"] == "MANIFEST_MISMATCH mapdesk"


def test_matching_catalog_bytes_still_require_standard_ids(tmp_path, monkeypatch, run):
    data = json.loads(cli.CATALOG.read_bytes())
    data["pois"][-1]["poi_id"] = SECRET
    path = tmp_path / "nanhu/navigation/poi_catalog.json"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(cli, "CATALOG", write_json(path, data))
    monkeypatch.setattr(cli, "NAV", tmp_path)
    result = run("stack-check", "--json", rc=1)
    assert result["checks"][0]["detail"] == "INVALID_POI_CATALOG"


def test_stack_map_mismatch_and_clearance_fail_independently(stack, run, http_api):
    replies, _ = http_api
    replies["/api/v1/telemetry"]["map_id"] = 18
    assert run(*stack, rc=1)["checks"][4]["detail"]["map_match"] is False
    replies["/api/v1/telemetry"]["map_id"] = 17
    replies["/api/v1/clearance?radius_m=2.0"]["min_obstacle_m"] = 1.9
    assert run(*stack, rc=1)["checks"][4]["detail"]["clearance"] is False


def test_unreadable_states_and_http_error_still_return_all_checks(tmp_path, run, http_api):
    replies, calls = http_api
    (tmp_path / "live-a-state.json").write_text(SECRET, encoding="utf-8")
    write_json(tmp_path / "local-d-state.json", [SECRET])
    replies["/hotel/api/health"] = TimeoutError(SECRET)
    result = run("stack-check", "--hub-url", HUB, "--json", rc=1)
    assert result["summary"]["fail"] == 4
    assert calls == ["/hotel/api/health"]
