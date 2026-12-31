"""Local LinkCraft fixtures. No vendor network access, model or media contents."""

import json
import shutil
from types import SimpleNamespace

from fastapi.testclient import TestClient
import pytest
import yaml

from hdu_bridge import hdu_bridge, linkcraft, resource_inventory, ros_rpc
from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.programs.plan import compile_plan, compile_record
from hotel_bot.robot.backend import HduHttpBackend
from hotel_bot.robot.library import ResourceLibrary
from hotel_bot.robot.service import GESTURE_RESOURCES, RobotService
from hotel_bot.state import AppState
from hotel_bot.web.app import create_app
from hotel_bot.workflows import WorkflowManager
from test_hdu_bridge_and_deploy import _FakeClock, _FakeHeadScreen, _FakeRpc, _start_real_bridge_http
from test_p2_bridge import LOBBY, wait_for
from test_robot_resource_library import Lists


SID = "00000000-0000-4000-8000-000000000001"
OTHER = "00000000-0000-4000-8000-000000000002"


class PackageRpc(Lists):
    def __init__(self, directory):
        super().__init__()
        for name in ("Telemetry", "PlayTTS", "StopTTSTraceId", "GetAudioStatus"):
            self.routes[name] = ("none", 0, "/" + name)
        self.vendor = _FakeRpc()
        self.folder = directory
        directory.mkdir()
        self.writes = []
        self.now = _FakeClock()
        self.on_start = None
        self.on_stop = None
        self.start_reply = dict(header={"code": "0"}, available_time="0", session_id=SID)
        self.stop_reply = dict(header={"code": 0}, session_id=SID)
        self.row = self.resources[8][0]
        self.row.update(resource_path=str(directory), resource_version="123", md5="fixture")
        self.info = self.row["offring_work_extra_info"]
        self.info["allow_interrupt"] = True
        self.doc = dict(version=123, duration=34.86, resource_sequences={})
        for kind, name, duration, refs in (
            ("motion", "WholeBodyDance", 34860, ["m.onnx", "m.csv"]), ("audio", "audio", 32982, ["a.wav"])
        ):
            self.info[kind + "s"] = [dict(type=name, begin_time="0", duration=duration,
                                         resources=[dict(path=p) for p in refs])]
            part = dict(type=name, begin_time=0, duration=duration / 1000, resources=refs)
            if kind == "motion":
                part.update(format="path", dof=29, reset=False)
            self.doc["resource_sequences"][kind + "_sequences"] = [part]
            for ref in refs:
                (directory / ref).write_bytes(b"x")
        self.save()

    def save(self):
        (self.folder / "skill.yaml").write_text(yaml.safe_dump(self.doc), encoding="utf-8")

    def call(self, method, payload):
        if method in resource_inventory.READS:
            return super().call(method, payload)
        if method != linkcraft.METHOD:
            return self.vendor.call(method, payload)
        self.writes.append(dict(payload))
        if payload["command"] == "Start":
            if self.on_start:
                self.on_start()
            return self.start_reply
        assert payload["command"] == "Stop" and payload["session_id"] == SID
        if self.on_stop:
            self.on_stop()
        else:
            self.status(6)
            self.frame()
        return self.stop_reply

    def frame(self, dancing=False, paused=False, distance=3.0):
        self.now.advance(1)
        self.bridge.sensor.update("scan", SimpleNamespace(ranges=[distance]), source="/scan")
        sample = (self.now(), dict(motion_running=False, motion_paused=paused, is_dancing=dancing,
                                   dance_name="internal" if dancing else "", dance_progress=0))
        self.bridge.ros._samples[hdu_bridge.MOTION_TOPIC] = sample
        self.bridge._motion_frame(sample)

    def status(self, code, sid=SID, kind=6):
        raw = bytes([8, kind]) + ros_rpc.encode_string(2, sid) + bytes([24, code])
        self.bridge.ros.receive(linkcraft.TOPIC, SimpleNamespace(serialization_type="pb", data=raw), 0)

    def work(self):
        return next(i for i in self.bridge._inventory()["items"] if "package" in i)

    def data(self):
        key = self.work()["package"]["work_key"]
        return dict(cmd_id="work1", kind="dance", dance_id=key, resource_id=self.bridge.inventory_instance + ":" + key,
                    require_clearance_2m=True, clearance_tier="standard")

    def start(self):
        self.bridge._lease(dict(session_id="local", ttl_ms=5000))
        return self.bridge._action(self.data(), False)


@pytest.fixture
def package(tmp_path, monkeypatch):
    monkeypatch.setattr(linkcraft, "ROOT", tmp_path.resolve())
    rpc = PackageRpc(tmp_path.resolve() / "package")
    rpc.bridge = hdu_bridge.Bridge(rpc, allow_motion=True, resources=hdu_bridge.load_default_resources(),
                                   clock=rpc.now, floor_bindings=LOBBY, head_screen=_FakeHeadScreen())
    rpc.bridge.ros.skill_publishers(1)
    rpc.frame()
    try:
        yield rpc
    finally:
        rpc.bridge.close()


def test_projected_package_and_required_interruption_feedback_and_player(package):
    rpc = package
    work = rpc.work()
    assert work["eligible"] and work["package"]["check"] == "verified"
    assert work["package"]["audio_ms"] == 32982 and work["package"]["motion_ms"] == 34860
    assert not any(s in json.dumps(work) for s in ("private", "fixture", "m.onnx", "a.wav", "skill.yaml"))
    rpc.info["audios"][0]["duration"] += 0.000000000004
    assert rpc.work()["eligible"]
    for count in (0, 2):
        rpc.bridge.ros.skill_publishers(count)
        assert not rpc.work()["eligible"]
        with pytest.raises(hdu_bridge.BridgeError, match="SKILL_STATUS_UNAVAILABLE"):
            rpc.start()
    rpc.bridge.ros.skill_publishers(1)
    rpc.info["allow_interrupt"] = False
    assert not rpc.work()["eligible"]
    with pytest.raises(hdu_bridge.BridgeError, match="RESOURCE_CHANGED"):
        rpc.start()
    rpc.info["allow_interrupt"] = True
    rpc.routes.pop(linkcraft.METHOD)
    assert not rpc.work()["eligible"] and not rpc.writes


def test_plaza_copy_timestamp_name_and_linux_track_paths(package):
    title = "Untitled2026/12/30 15:32:_copy"
    package.info["display_name"]["zh_CN"] = title
    assert package.work()["name"] == "灵创未命名作品 #10029"
    for ext in (".onnx", ".csv"):
        path = "motion/" + title + "_1799000000000" + ext
        assert len(linkcraft._relative(path, ext).parts) == 4
        for invalid in ("../" + path, "/" + path, "C:/" + path, "http://" + path, "x:" + path,
                        "motion/file:stream" + ext, path + ":alt", path.replace("_copy", "_copy/..")):
            with pytest.raises(ValueError):
                linkcraft._relative(invalid, ext)


@pytest.mark.parametrize("phase", ["Start", "Stop"])
def test_explicit_failure_cannot_be_overruled_by_code_zero(package, phase):
    if phase == "Start":
        package.start_reply["is_success"] = False
        with pytest.raises(hdu_bridge.BridgeError, match="SKILL_START_UNCONFIRMED"):
            package.start()
    else:
        package.start()
        package.stop_reply["is_success"] = False
        assert package.bridge._abort("manual")["error"] == "STOP_UNCONFIRMED"
    assert [p["command"] for p in package.writes] == ["Start", "Stop"]


@pytest.mark.parametrize("problem", [
    "motion_type", "unlisted_track", "extra", "reset", "dof", "duration", "version", "references",
    "escape", "external", "missing", "empty", "unsupported_file", "large", "sub_ms", "invalid_yaml",
])
def test_invalid_package_stays_visible_without_breaking_other_resources(package, problem):
    rpc = package
    part = rpc.doc["resource_sequences"]["motion_sequences"][0]
    descriptor = rpc.folder / "skill.yaml"
    if problem == "motion_type":
        part["type"] = "Walk"
    elif problem == "unlisted_track":
        rpc.doc["resource_sequences"]["walker_sequences"] = [{"type": "Walk"}]
    elif problem == "extra":
        part["loop"] = True
    elif problem == "reset":
        part["reset"] = True
    elif problem == "dof":
        part["dof"] = 28
    elif problem == "duration":
        rpc.info["audios"][0]["duration"] += 1
    elif problem == "version":
        rpc.doc["version"] += 1
    elif problem == "references":
        rpc.info["motions"][0]["resources"].reverse()
    elif problem == "external":
        rpc.row["resource_path"] = str(rpc.folder.parent.parent)
    elif problem in ("escape", "unsupported_file"):
        ref = "../m.onnx" if problem == "escape" else "model.exe"
        part["resources"][0] = rpc.info["motions"][0]["resources"][0]["path"] = ref
        (rpc.folder / ref).write_bytes(b"x")
    elif problem == "missing":
        (rpc.folder / "m.csv").unlink()
    elif problem == "empty":
        (rpc.folder / "a.wav").write_bytes(b"")
    elif problem == "sub_ms":
        rpc.info["audios"][0]["duration"] += .5
    rpc.save()
    if problem == "large":
        descriptor.write_bytes(b"x" * (linkcraft.MAX_MANIFEST + 1))
    elif problem == "invalid_yaml":
        descriptor.write_bytes(b"{invalid")
    work = rpc.work()
    assert work["package"]["check"] != "verified" and not work["eligible"]
    assert len(rpc.bridge._inventory()["items"]) == 9 and not rpc.writes


def test_version_recheck_and_operator_inputs_cannot_select_any_other_path(package):
    rpc, bridge = package, package.bridge
    data = rpc.data()
    with pytest.raises(hdu_bridge.BridgeError, match="LEASE_REQUIRED"):
        bridge._action(data, False)
    bridge._lease(dict(session_id="local", ttl_ms=5000))
    for patch in (dict(resource_id="other"), dict(require_clearance_2m=False), dict(clearance_tier="arrival_gesture"),
                  dict(path="/outside"), dict(session_id=OTHER), dict(duration_ms=1)):
        with pytest.raises(hdu_bridge.BridgeError, match="RESOURCE_UNMAPPED"):
            bridge._action({**data, **patch}, False)
    (rpc.folder / "a.wav").write_bytes(b"xx")
    assert rpc.data()["dance_id"] != data["dance_id"]
    with pytest.raises(hdu_bridge.BridgeError, match="RESOURCE_CHANGED"):
        bridge._action(data, False)
    assert not rpc.writes


@pytest.mark.parametrize("hazard", ["stationary", "motion_free", "estop", "charging", "paused", "clearance", "busy"])
def test_fresh_hard_interlocks_before_skill_start(package, hazard):
    rpc = package
    if hazard == "busy":
        rpc.bridge._pnc_checks.add(1)
    elif hazard in ("paused", "clearance"):
        rpc.frame(paused=hazard == "paused", distance=1.99 if hazard == "clearance" else 3.)
    else:
        setattr(rpc.vendor, hazard, hazard in ("estop", "charging"))
    with pytest.raises(hdu_bridge.BridgeError, match="MOTION_UNSAFE|CLEARANCE_BLOCKED|CHANNEL_BUSY"):
        rpc.start()
    assert not rpc.writes


def test_early_and_unrelated_receipts_require_running_success_and_new_idle_frame(package):
    rpc, bridge = package, package.bridge
    rpc.on_start = lambda: (rpc.status(2, OTHER), rpc.status(1))
    assert rpc.start()["accepted"]
    assert rpc.writes == [dict(source="custom", command="Start", path=str(rpc.folder), session_id="")]
    with pytest.raises(hdu_bridge.BridgeError, match="CHANNEL_BUSY"):
        bridge._submit("tts", "tts", "PlayTTS", {})
    with pytest.raises(hdu_bridge.BridgeError, match="CHANNEL_BUSY"):
        rpc.start()
    rpc.frame(dancing=True)
    rpc.status(2, OTHER)
    rpc.status(2, kind=1)
    rpc.frame()
    bridge.expire()
    assert bridge._action_status("work1")["status"] == "STARTED"
    rpc.status(2)
    bridge.expire()
    assert bridge._action_status("work1")["status"] == "STARTED"
    rpc.frame()
    bridge.expire()
    assert bridge._action_status("work1")["status"] == "COMPLETED"
    with pytest.raises(hdu_bridge.BridgeError, match="DUPLICATE_COMMAND"):
        rpc.start()
    assert len(rpc.writes) == 1


@pytest.mark.parametrize("fault", ["failed", "early_success", "no_motion", "paused", "malformed", "disconnect",
                                  "no_running", "clearance", "expired"])
def test_bad_or_missing_feedback_never_completes_or_uses_a_global_stop(package, fault):
    rpc, bridge = package, package.bridge
    rpc.start()
    if fault == "failed":
        rpc.status(3)
    elif fault == "early_success":
        rpc.status(2)
    elif fault == "no_motion":
        rpc.status(1)
        rpc.status(2)
        rpc.frame()
    elif fault == "paused":
        rpc.status(5)
    elif fault == "malformed":
        rpc.status(1, sid="invalid")
    elif fault == "disconnect":
        bridge.ros.skill_publishers(0)
    elif fault in ("expired", "no_running"):
        for _ in range(13 if fault == "expired" else 8):
            rpc.now.advance(399)
            rpc.frame()
            bridge.ros.skill_publishers(1)
    else:
        rpc.frame(distance=1.75)
    bridge.expire()
    assert rpc.writes[1:] == [dict(source="custom", command="Stop", path="", session_id=SID)]
    assert not bridge._last_action or bridge._last_action[1] != "COMPLETED"
    assert bridge.health()["estop_latched"] or bridge.health()["lease_expired"]
    bridge._abort("again")
    assert len(rpc.writes) == 2


@pytest.mark.parametrize("case", ["ok", "wrong_session", "no_idle", "missing_status", "contradiction", "error"])
def test_directed_stop_needs_all_three_signals_and_does_not_expose_session(package, case):
    rpc, bridge = package, package.bridge
    rpc.start()
    rpc.status(1)
    rpc.frame(dancing=True)
    if case == "wrong_session":
        rpc.stop_reply["session_id"] = OTHER
    elif case == "no_idle":
        rpc.on_stop = lambda: rpc.status(6)
    elif case == "missing_status":
        rpc.on_stop = lambda: rpc.frame()
    elif case == "contradiction":
        rpc.on_stop = lambda: (rpc.status(6), rpc.status(1), rpc.frame())
    elif case == "error":
        rpc.stop_reply["header"]["code"] = 5
    stopped = bridge._abort("manual")
    assert SID not in str(stopped) and OTHER not in str(stopped)
    assert stopped["action"] == (case == "ok")
    if case == "ok":
        assert bridge._action_status("work1")["status"] == "ABORTED" and not bridge._active
    else:
        assert stopped["error"] == "STOP_UNCONFIRMED" and bridge.health()["estop_latched"]
        assert bridge._active["action"].interrupted
    assert len(rpc.writes) == 2


def test_unusable_start_reply_latches_without_guessing_a_stop_target(package):
    rpc = package
    rpc.start_reply.pop("session_id")
    with pytest.raises(hdu_bridge.BridgeError, match="SKILL_START_UNCONFIRMED"):
        rpc.start()
    assert rpc.bridge.health()["estop_latched"]
    assert rpc.bridge._abort("stop")["error"] == "STOP_UNCONFIRMED" and len(rpc.writes) == 1


def test_abort_while_rechecking_never_sends_start(package, monkeypatch):
    rpc = package
    original = resource_inventory.resolve_work

    def interrupted(*args):
        path = original(*args)
        rpc.bridge._abort("cancelled")
        return path

    monkeypatch.setattr(resource_inventory, "resolve_work", interrupted)
    with pytest.raises(hdu_bridge.BridgeError, match="INTERRUPTED"):
        rpc.start()
    assert not rpc.writes


def test_abort_during_start_reconciles_once_with_returned_session(package):
    package.on_start = lambda: package.bridge._abort("cancelled")
    with pytest.raises(hdu_bridge.BridgeError, match="SKILL_START_UNCONFIRMED"):
        package.start()
    assert [p["command"] for p in package.writes] == ["Start", "Stop"]
    assert package.bridge.health()["estop_latched"] and not package.bridge._active


def test_delivery_delta_and_connection_do_not_masquerade_as_an_update(package):
    rpc = package
    db = Database(":memory:")
    db.open()
    try:
        library = ResourceLibrary(SimpleNamespace(resource_inventory=rpc.bridge._inventory), db, False, GESTURE_RESOURCES)
        rpc.resources[8] = []
        library.sync()
        rpc.resources[8] = [rpc.row]
        snap = library.sync()
        assert snap["added"] == 1 and not snap["changed"]
        work, = [i for i in snap["items"] if i["change"] == "added"]
        assert work["status"] == "pending" and not work["simulation"]
        with pytest.raises(ValueError, match="试演"):
            library.review(work["key"], snap["revision"], approve=True, compatible=True, supervised_test=False)
        library.review(work["key"], snap["revision"], approve=True, compatible=True, supervised_test=True)
        assert library.available()
        rpc.bridge.ros.skill_publishers(0)
        disconnected = library.sync()
        assert not disconnected["changes"] and not library.available()
        rpc.bridge.ros.skill_publishers(1)
        rpc.row["md5"] = "new"
        update = library.sync()
        assert update["changed"] == 1 and update["changes"] == {work["key"]: "updated"}
        assert not library.available()
        rpc.info["allow_interrupt"] = False
        blocked = library.sync()
        with pytest.raises(ValueError, match="播放接口"):
            library.review(work["key"], blocked["revision"], approve=True, compatible=True, supervised_test=True)
        assert not rpc.writes
    finally:
        db.close()


def test_skill_status_loss_withdraws_packages_only_until_resync_and_new_review(package):
    db = Database(":memory:")
    db.open()
    try:
        source = SimpleNamespace(resource_inventory=package.bridge._inventory)
        library = ResourceLibrary(source, db, False, GESTURE_RESOURCES)
        snap = library.sync()
        work, = [r for r in snap["items"] if "package" in r]
        native = next(r for r in snap["items"] if r["kind"] == "dance" and r["eligible"])
        for item in (work, native):
            snap = library.review(item["key"], snap["revision"], approve=True, compatible=True, supervised_test=True)
        assert len(library.available()) == 2
        library.observe_skill_status(False)
        library.observe_skill_status(True)
        assert set(library.available()) == {native["key"]}
        with pytest.raises(ValueError, match="播放接口"):
            library.review(work["key"], library.view()["revision"], approve=True, compatible=True, supervised_test=True)
        assert not library.sync()["changes"] and set(library.available()) == {native["key"]}
    finally:
        db.close()


def test_skill_status_disconnect_during_inventory_read_cannot_rearm_package(package):
    db = Database(":memory:")
    db.open()
    try:
        source = SimpleNamespace(resource_inventory=package.bridge._inventory)
        library = ResourceLibrary(source, db, False, GESTURE_RESOURCES)
        snap = library.sync()
        work, = [r for r in snap["items"] if "package" in r]
        library.review(work["key"], snap["revision"], approve=True, compatible=True, supervised_test=True)
        assert library.available()

        def delayed_inventory():
            catalog = package.bridge._inventory()
            library.observe_skill_status(False)
            library.observe_skill_status(True)
            return catalog

        source.resource_inventory = delayed_inventory
        snapshot = library.sync()
        assert not library.available()
        work, = [r for r in snapshot["items"] if "package" in r]
        assert not work["eligible"] and not work["package"]["feedback"]
        with pytest.raises(ValueError, match="播放接口"):
            library.review(work["key"], snapshot["revision"], approve=True, compatible=True, supervised_test=True)
    finally:
        db.close()


def test_dashboard_work_mock_key_isolated_and_independent_only(tmp_path):
    shutil.copytree(ROOT / "config", tmp_path / "config")
    app = create_app(Settings(root=tmp_path, mock=True, voice_enabled=False, llm_warmup=False), enable_voice=False)
    url = "/api/programs/resources"
    with TestClient(app) as client:
        snap = client.post(url + "/sync").json()
        row, = [i for i in snap["items"] if i["simulation"]]
        review = dict(key=row["key"], revision=snap["revision"], approve=True, compatible=True, supervised_test=False)
        approved = client.post(url + "/review", json=review)
        assert approved.status_code == 200, approved.text
        work, = client.get("/api/catalog").json()["program_only"]
        assert work["package"] and work["id"] != row["package"]["work_key"]
        step = dict(type="dance", gesture_id=work["id"])
        native = app.state.robot.library.available()
        for bad in [dict(step, type="scene"), dict(step, type="gesture"), dict(step, type="countdown_photo"),
                    dict(step, text="冲突"), dict(step, audio_id="other"),
                    dict(type="parallel", layers=[step, dict(type="speech", text="冲突")])]:
            with pytest.raises(ValueError, match="灵创"):
                compile_plan("整包", [bad], native=native)
        saved = client.post("/api/programs", json={"name": "模拟整包", "items": [step]}).json()["program"]
        assert compile_record(saved) == saved and saved["duration_sec"] == 10
        assert work["id"] not in str(saved["static_items"]) and not app.state.backend.commands
        withdrawn = dict(review, revision=approved.json()["revision"], approve=False)
        assert client.post(url + "/review", json=withdrawn).status_code == 200
        endpoint = f"/api/programs/{saved['program_id']}/preflight?revision=1"
        assert not client.get(endpoint).json()["ready"] and client.get(endpoint + "&static_mode=true").json()["ready"]


def test_local_http_workflow_waits_for_the_package_before_the_next_cue(package):
    rpc, bridge = package, package.bridge
    server, thread = _start_real_bridge_http(bridge, token="work-fixture")
    backend = HduHttpBackend(f"http://127.0.0.1:{server.server_address[1]}", token="work-fixture")
    db = Database(":memory:")
    db.open()
    state = AppState(db, mock=False)
    bot = RobotService(backend, state, db, pois=[], auto_monitor=False)
    wf = WorkflowManager(db, bot, state)
    try:
        snapshot = bot.library.sync()
        work, = [i for i in snapshot["items"] if "package" in i]
        bot.library.review(work["key"], snapshot["revision"], approve=True, compatible=True, supervised_test=True)
        key = work["package"]["work_key"]
        program = wf.create_program(name="整包接头屏", items=[
            dict(type="dance", gesture_id=key), dict(type="expression", expression_id="welcome", duration_sec=.2)])
        assert wf.start_program(program["program_id"])["error"] == "SUPERVISION_REQUIRED"
        assert wf.start_program(program["program_id"], revision=1, supervised=True)["ok"]
        wait_for(lambda: bool(rpc.writes))
        rpc.status(1)
        rpc.frame(dancing=True)
        rpc.status(2, OTHER)
        assert not bridge._head_screen.played
        rpc.status(2)
        bridge.expire()
        assert bridge.health()["active_action_cmd_id"] and not bridge._head_screen.played
        rpc.frame()
        wait_for(lambda: wf.program_status() is None)
        run = wf.list_runs()[0]
        assert run["status"] == "completed", run
        assert run["steps"][0]["channels"]["motion"] == "completed"
        assert bridge._head_screen.played[0]["asset_id"] == "hotel_expr_welcome"
        assert len(rpc.writes) == 1 and SID not in str(run) and str(rpc.folder) not in str(run)
        assert not any(m in {"PlayTTS", "Action", "Dance"} for m, _ in rpc.vendor.calls)
    finally:
        wf.shutdown()
        bot.shutdown()
        db.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
