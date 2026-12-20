"""Offline P2 regression tests using the gateway's actual wire frames and SQLite."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest
import pytest_asyncio

from hub.a_ws_gateway import RobotWSGateway
from hub.config import HubConfig
from hub.d_dialogue_client import DDialogueClient
from hub.db import HubDatabase
from hub.event_bus import EventBus
from hub.mutex_lock import RobotMutexLock, TaskPriority
from hub.program_runner import ProgramBusyError, ProgramRunner
from modules.module_a_nav.nanhu_nav.nanhu.navigation import model
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub import Controller, Simulation

pytestmark = pytest.mark.asyncio


class Wire:
    """In-process WebSocket with independent ACK and status delivery."""

    def __init__(self, gateway):
        self.gateway = gateway
        self.frames = []
        self.outbound = asyncio.Queue()
        gateway._websocket = self
        gateway.state.online = True

    async def send_text(self, raw):
        frame = json.loads(raw)
        self.frames.append(frame)
        self.outbound.put_nowait(frame)
        if frame["type"] == "cmd.estop":
            await self.ack(frame["payload"])

    async def next(self, kind):
        frame = await asyncio.wait_for(self.outbound.get(), 1)
        assert frame["type"] == kind
        return frame["payload"]

    async def receive(self, kind, **payload):
        await self.gateway._handle_incoming_frame({"type": kind, "payload": payload})

    async def ack(self, cmd, rejection=None):
        await self.receive("cmd.ack", cmd_id=cmd["cmd_id"], accepted=rejection is None,
                           reject_reason=rejection)

    async def progress(self, cmd, status="COMPLETED", error=None):
        await self.receive("action.progress", cmd_id=cmd["cmd_id"], program_id=cmd["program_id"],
                           item_index=cmd["item_index"], status=status, error=error)


class Dialogue:
    def __init__(self):
        self.history = []
        self.muting = asyncio.Event()
        self.allow_mute = asyncio.Event()
        self.allow_mute.set()

    async def set_proactive_mute(self, muted, **kwargs):
        self.history.append(muted)
        if muted:
            self.muting.set()
            await self.allow_mute.wait()
        return {"ok": True, "proactive_muted": muted, "program_id": kwargs["program_id"]}


@pytest_asyncio.fixture
async def stage():
    config = HubConfig()
    db = HubDatabase(":memory:")
    db.initialize()
    bus = EventBus(db)
    mutex = RobotMutexLock()
    gateway = RobotWSGateway(config, bus, mutex, db)
    runner = ProgramRunner(config, db, bus, mutex, gateway, Dialogue())
    wire = Wire(gateway)
    try:
        yield runner, wire
    finally:
        await runner.stop_scheduler()
        gateway._mark_disconnected("test_teardown")
        db.close()


def save(runner, *kinds):
    items = [
        {"item_id": f"item_{i}", "order": i, "offset_sec": 0, "duration_sec": 0.5,
         "type": kind, "params": {"text": "欢迎光临"} if kind == "speech" else {}}
        for i, kind in enumerate(kinds)
    ]
    runner.save_program({"program_id": "show", "name": "迎宾秀", "theme": "wedding", "description": "彩排",
                         "schedule": {"mode": "manual"}, "items": items})


async def start(runner, *kinds):
    save(runner, *kinds)
    return (await runner.start_program("show", time_scale=0.01))["run_id"]


async def test_offline_gesture_cannot_succeed(stage):
    runner, wire = stage
    wire.gateway._mark_disconnected("offline")
    run_id = await start(runner, "gesture")
    run = await runner.wait_for_run(run_id, timeout=1)
    assert run["status"] == "FAILED"
    assert "offline" in run["error"].lower()
    assert not wire.frames and runner.mutex_lock.is_idle
    assert runner.dialogue_client.history == [True, False]


async def test_atomic_start_during_slow_mute(stage):
    runner, wire = stage
    save(runner, "gesture")
    runner.dialogue_client.allow_mute.clear()
    first = asyncio.create_task(runner.start_program("show"))
    await asyncio.wait_for(runner.dialogue_client.muting.wait(), 1)
    try:
        with pytest.raises(ProgramBusyError):
            await asyncio.wait_for(runner.start_program("show"), 1)
    finally:
        runner.dialogue_client.allow_mute.set()
    run = await first
    rows = runner.list_runs()
    assert [row["status"] for row in rows] == ["RUNNING"]
    assert runner.dialogue_client.history == [True]
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)
    await wire.progress(cmd)
    assert (await runner.wait_for_run(run["run_id"]))["status"] == "COMPLETED"
    assert runner.dialogue_client.history == [True, False]


async def test_rehearsal_waits_for_real_controller_dance_tts_and_pose(stage, monkeypatch):
    runner, wire = stage
    clock = [100.0]
    backend = Simulation(model.example(), clock=lambda: clock[0], measure=lambda: 2.0)
    with Controller(runner.config.robot_device_id, ":memory:", backend, clock=lambda: clock[0]) as ctrl:
        ctrl.connected()
        rejected = []

        async def flush():
            while event := ctrl.pending():
                await wire.gateway._handle_incoming_frame(event)
                ctrl.sent(event)

        async def send(raw):
            await Wire.send_text(wire, raw)
            ack = ctrl.receive(json.loads(raw))
            if not ack["payload"]["accepted"]:
                rejected.append((json.loads(raw)["type"], ack["payload"]["reject_reason"]))
            await wire.gateway._handle_incoming_frame(ack)
            await flush()

        monkeypatch.setattr(wire, "send_text", send)
        run_id = await start(runner, "dance", "countdown_photo")
        await wire.next("cmd.check_clearance_2m")
        commands = []
        for kind in ("cmd.play_dance", "cmd.play_tts", "cmd.play_action"):
            cmd = await wire.next(kind)
            commands.append(cmd["cmd_id"])
            # The planned item duration expires while the real A controller is busy.
            await asyncio.sleep(0.1)
            assert not rejected, (rejected, runner.list_runs()[0]["status"])
            assert wire.outbound.empty() and ctrl.action["cmd_id"] == cmd["cmd_id"]
            assert not runner.mutex_lock.can_claim_pms_task()
            assert runner.dialogue_client.history == [True]
            assert runner.list_runs()[0]["status"] == "RUNNING"
            for _ in range(15):
                if ctrl.action is None:
                    break
                clock[0] += 1
                ctrl.receive({"msg_id": f"pong_{clock[0]}", "type": "hub.pong",
                              "device_id": ctrl.device, "timestamp": "2026-12-16T12:00:00+08:00",
                              "payload": {"server_time": f"2026-12-16T12:00:{int(clock[0]) - 100:02d}+08:00"}})
                ctrl.tick()
            assert ctrl.action is None
            await flush()
        assert len(set(commands)) == 3
        assert (await runner.wait_for_run(run_id, timeout=1))["status"] == "COMPLETED"
        assert runner.mutex_lock.is_idle and runner.dialogue_client.history == [True, False]
        assert backend.safe_pose


@pytest.mark.parametrize("kind,command", [
    ("gesture", "cmd.play_action"), ("speech", "cmd.play_tts"),
    ("expression", "cmd.set_expression"), ("countdown_photo", "cmd.play_tts"),
])
async def test_rejection_wins_even_after_early_progress(stage, kind, command):
    runner, wire = stage
    run_id = await start(runner, kind, "gesture")
    cmd = await wire.next(command)
    await wire.progress(cmd)
    await wire.ack(cmd, "BUSY")
    run = await runner.wait_for_run(run_id, timeout=1)
    assert run["status"] == "FAILED" and "BUSY" in run["error"]
    assert wire.outbound.empty()


async def test_only_matching_terminal_and_positive_ack_can_complete(stage):
    runner, wire = stage
    run_id = await start(runner, "gesture", "expression")
    first = await wire.next("cmd.play_action")
    await wire.progress(first)
    assert not wire.gateway._cmd_records[first["cmd_id"]].future.done()
    assert wire.outbound.empty() and runner.is_running
    await wire.ack(first)
    second = await wire.next("cmd.set_expression")
    await wire.ack(second)
    await wire.progress(second, "STARTED")
    await wire.progress(first)
    await wire.progress({**second, "cmd_id": "unrelated"})
    assert not wire.gateway._action_futures[second["cmd_id"]].done()
    assert runner.list_runs()[0]["status"] == "RUNNING"
    await wire.progress(second)
    assert (await runner.wait_for_run(run_id, timeout=1))["status"] == "COMPLETED"


@pytest.mark.parametrize("status,expected", [("FAILED", "FAILED"), ("ABORTED", "STOPPED")])
async def test_action_terminal_failure_stops_timeline(stage, status, expected):
    runner, wire = stage
    run_id = await start(runner, "gesture", "gesture")
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)
    await wire.progress(cmd, status, "LOCAL_PROTECTION")
    run = await runner.wait_for_run(run_id, timeout=1)
    assert run["status"] == expected and "LOCAL_PROTECTION" in run["error"]
    assert wire.outbound.empty()


def assert_drained(runner):
    gw = runner.robot_gateway
    assert not runner.is_running and not runner._run_tasks
    assert not gw._clearance_futures and not gw._action_futures
    assert all(rec.future is None or rec.future.done() for rec in gw._cmd_records.values())


@pytest.mark.parametrize("distance", [None, 1.999, -1, False, "2.5", "bad", float("inf"), float("nan")])
async def test_untrusted_clearance_cannot_authorize_dance(stage, distance):
    runner, wire = stage
    run_id = await start(runner, "dance")
    check = await wire.next("cmd.check_clearance_2m")
    await wire.ack(check)
    reading = {} if distance is None else {"min_obstacle_m": distance}
    await wire.receive("safety.clearance_2m_result", cmd_id=check["cmd_id"],
                       program_id="show", clearance_ok=True, **reading)
    run = await runner.wait_for_run(run_id, timeout=1)
    assert run["status"] == "CLEARANCE_BLOCKED" and run["clearance_ok"] is False
    assert wire.outbound.empty()
    assert not any(e["payload"]["phase"] == "CLEARANCE_CHECKED"
                   for e in runner.db.list_events(event_type="program_execution_event"))
    assert_drained(runner)


async def test_cannot_disable_local_recheck_and_local_rejection_wins(stage):
    runner, wire = stage
    save(runner, "dance")
    program = runner.get_program("show")
    program["items"][0]["params"]["require_clearance_2m"] = False
    program["mutex_policy"] = {"lock_robot": False}
    runner.save_program(program)
    runner.config.dance_require_clearance_2m = False
    run = await runner.start_program("show")
    check = await wire.next("cmd.check_clearance_2m")
    await wire.receive("safety.clearance_2m_result", cmd_id=check["cmd_id"],
                       program_id="show", clearance_ok=True, min_obstacle_m=2)
    await wire.ack(check)
    dance = await wire.next("cmd.play_dance")
    assert dance["require_clearance_2m"] is True
    assert not runner.mutex_lock.can_claim_pms_task()
    await wire.ack(dance, "CLEARANCE_BLOCKED")
    result = await runner.wait_for_run(run["run_id"], timeout=1)
    assert result["status"] == "CLEARANCE_BLOCKED" and result["clearance_ok"] is False
    assert_drained(runner)


@pytest.mark.parametrize("phase", ["ack", "terminal", "clearance"])
async def test_stop_drains_waits_and_joins_shutdown(stage, phase):
    runner, wire = stage
    run_id = await start(runner, "dance" if phase == "clearance" else "gesture")
    cmd = await wire.next("cmd.check_clearance_2m" if phase == "clearance" else "cmd.play_action")
    if phase != "ack":
        await wire.ack(cmd)
    await asyncio.wait_for(runner.stop_scheduler(), 1)
    await wire.next("cmd.estop")
    assert (await runner.wait_for_run(run_id))["status"] == "STOPPED"
    assert runner.mutex_lock.is_idle and runner.dialogue_client.history == [True, False]
    assert_drained(runner)


@pytest.mark.parametrize("acknowledged", [False, True])
async def test_disconnect_fails_inflight_action(stage, acknowledged):
    runner, wire = stage
    run_id = await start(runner, "gesture", "expression")
    cmd = await wire.next("cmd.play_action")
    if acknowledged:
        await wire.ack(cmd)
    wire.gateway._mark_disconnected("test_disconnect")
    assert (await runner.wait_for_run(run_id, timeout=1))["status"] == "FAILED"
    assert runner.mutex_lock.is_idle and runner.dialogue_client.history == [True, False]
    assert_drained(runner)


async def test_local_estop_preempts_without_terminal_and_keeps_p0(stage):
    runner, wire = stage
    run_id = await start(runner, "gesture", "gesture")
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)
    await wire.receive("robot.heartbeat", estop=True, active_mode="ESTOP")
    run = await runner.wait_for_run(run_id, timeout=1)
    assert run["status"] == "STOPPED"
    assert runner.mutex_lock.current_lease().priority == TaskPriority.ESTOP_FAULT
    assert [f["type"] for f in wire.frames] == ["cmd.play_action", "hub.pong"]
    assert_drained(runner)


async def test_mute_and_restore_are_guarded_until_shutdown_finishes(stage, monkeypatch):
    runner, wire = stage
    restoring = asyncio.Event()
    resume = asyncio.Event()

    async def mute(muted, **kwargs):
        if not muted:
            restoring.set()
            await resume.wait()
        return {"ok": True, "proactive_muted": muted, "program_id": kwargs["program_id"]}

    monkeypatch.setattr(runner.dialogue_client, "set_proactive_mute", mute)
    await start(runner, "gesture")
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)
    await wire.progress(cmd)
    await asyncio.wait_for(restoring.wait(), 1)
    shutdown = asyncio.create_task(runner.stop_scheduler())
    try:
        await asyncio.sleep(0)
        assert not shutdown.done() and runner.is_running
        assert not runner.mutex_lock.can_claim_pms_task()
        with pytest.raises(ProgramBusyError):
            await runner.start_program("show")
    finally:
        resume.set()
        await shutdown
    assert_drained(runner)


async def test_closed_external_dialogue_client_is_not_called(stage, monkeypatch):
    runner, wire = stage
    requests = []

    def answer(request):
        body = json.loads(request.content)
        return httpx.Response(200, json={"ok": True, "proactive_muted": body["muted"], "program_id": body["program_id"]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="http://127.0.0.1") as client:
        runner.dialogue_client = DDialogueClient(runner.config, http_client=client)
        post = client.post

        async def record(*args, **kwargs):
            requests.append(client.is_closed)
            return await post(*args, **kwargs)

        monkeypatch.setattr(client, "post", record)
        run_id = await start(runner, "gesture")
        cmd = await wire.next("cmd.play_action")
        await wire.ack(cmd)
    wire.gateway._mark_disconnected("test_shutdown")
    assert (await runner.wait_for_run(run_id, timeout=1))["status"] == "FAILED"
    assert requests == [False]
    assert_drained(runner)


@pytest.mark.parametrize("missing", ["cmd.ack", "result"])
async def test_timeout_never_assumes_success_and_late_result_is_isolated(stage, monkeypatch, missing):
    runner, wire = stage
    monkeypatch.setattr("hub.program_runner._result_timeout", lambda duration: 0.05)
    run_id = await start(runner, "gesture", "expression")
    cmd = await wire.next("cmd.play_action")
    if missing == "cmd.ack":
        await wire.progress(cmd)
    else:
        await wire.ack(cmd)
        await wire.progress(cmd, "STARTED")
    run = await runner.wait_for_run(run_id, timeout=1)
    assert run["status"] == "FAILED" and f"{missing} timeout" in run["error"]
    await wire.next("cmd.estop")
    assert wire.outbound.empty()
    assert_drained(runner)
    await wire.progress(cmd)
    await wire.ack(cmd)
    assert runner.list_runs()[0]["status"] == "FAILED"
    assert not any(e["source_module"] == "module_c" and e["payload"]["phase"] == "COMPLETED"
                   for e in runner.db.list_events(event_type="program_execution_event"))


@pytest.mark.parametrize("acknowledged", [True, False])
async def test_clearance_timeout_drains_both_waiters(stage, acknowledged):
    runner, wire = stage
    task = asyncio.create_task(wire.gateway.check_clearance_2m("show", timeout_sec=0.05))
    check = await wire.next("cmd.check_clearance_2m")
    if acknowledged:
        await wire.ack(check)
    with pytest.raises(TimeoutError):
        await task
    assert_drained(runner)


async def test_stop_while_muting_prevents_dispatch_and_restores_once(stage):
    runner, wire = stage
    runner.dialogue_client.allow_mute.clear()
    starting = asyncio.create_task(start(runner, "gesture"))
    await asyncio.wait_for(runner.dialogue_client.muting.wait(), 1)
    assert runner.is_running and not runner.mutex_lock.can_claim_pms_task()
    stopping = asyncio.gather(runner.stop_active_program(), runner.stop_active_program())
    try:
        await wire.next("cmd.estop")
        assert not stopping.done()
    finally:
        runner.dialogue_client.allow_mute.set()
    stops = await stopping
    run_id = await starting
    assert all(result["stopped"] for result in stops)
    assert (await runner.wait_for_run(run_id))["status"] == "STOPPED"
    assert [f["type"] for f in wire.frames] == ["cmd.estop"]
    assert runner.dialogue_client.history == [True, False]
    assert_drained(runner)


async def test_photo_pose_rejection_cannot_start_countdown(stage):
    runner, wire = stage
    run_id = await start(runner, "countdown_photo")
    prompt = await wire.next("cmd.play_tts")
    await wire.ack(prompt)
    await wire.progress(prompt)
    pose = await wire.next("cmd.play_action")
    await wire.progress(prompt)
    await wire.ack(pose, "BUSY")
    assert (await runner.wait_for_run(run_id, timeout=1))["status"] == "FAILED"
    assert not any(e["payload"]["action"] == "SHOW_COUNTDOWN"
                   for e in runner.db.list_events(event_type="ui_screen_action"))
    assert_drained(runner)


async def test_disconnect_during_offset_cannot_resume_on_new_connection(stage):
    runner, wire = stage
    save(runner, "gesture", "expression")
    program = runner.get_program("show")
    program["items"][1]["offset_sec"] = 30
    runner.save_program(program)
    run = await runner.start_program("show")
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)
    await wire.progress(cmd)
    async with asyncio.timeout(1):
        while wire.gateway._action_futures:
            await asyncio.sleep(0)
    wire.gateway._mark_disconnected("ws_closed")
    replacement = Wire(wire.gateway)
    result = await runner.wait_for_run(run["run_id"], timeout=0.5)
    assert result["status"] == "FAILED" and "ws_closed" in result["error"]
    assert not replacement.frames and runner.mutex_lock.is_idle
    assert_drained(runner)


async def test_failed_insert_returns_lease_without_muting(stage, monkeypatch):
    runner, wire = stage
    save(runner, "gesture")

    def fail_insert(row):
        raise RuntimeError("insert_failed")

    monkeypatch.setattr(runner.db, "insert_program_run", fail_insert)
    with pytest.raises(RuntimeError, match="insert_failed"):
        await runner.start_program("show")
    assert runner.mutex_lock.is_idle and not runner.list_runs()
    assert not wire.frames and not runner.dialogue_client.history
    assert_drained(runner)


async def test_estop_does_not_wait_for_mute_but_restore_does(stage, monkeypatch):
    runner, wire = stage
    started = asyncio.Event()
    release = asyncio.Event()
    history = []

    async def mute(muted, **kwargs):
        if muted:
            started.set()
            await release.wait()
        history.append(muted)
        return {"ok": True, "proactive_muted": muted, "program_id": kwargs["program_id"]}

    monkeypatch.setattr(runner.dialogue_client, "set_proactive_mute", mute)
    starting = asyncio.create_task(start(runner, "gesture"))
    await asyncio.wait_for(started.wait(), 1)
    stopping = asyncio.create_task(runner.stop_active_program())
    try:
        await wire.next("cmd.estop")
        assert not history and not stopping.done()
        assert not runner.mutex_lock.can_claim_pms_task()
    finally:
        release.set()
        await asyncio.gather(starting, stopping)
    assert history == [True, False]
    assert wire.outbound.empty() and runner.list_runs()[0]["status"] == "STOPPED"
    assert_drained(runner)


async def test_direct_dance_cannot_disable_local_safety(stage):
    _, wire = stage
    with pytest.raises(ValueError, match="clearance"):
        await wire.gateway.play_dance("welcome_dance_01", require_clearance_2m=False, wait_ack=False)
    assert not wire.frames


async def test_missing_estop_ack_is_recorded_and_does_not_leak(stage, monkeypatch):
    runner, wire = stage
    await start(runner, "gesture")
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)

    async def drop_ack(raw):
        wire.frames.append(json.loads(raw))

    monkeypatch.setattr(wire, "send_text", drop_ack)
    result = await asyncio.wait_for(runner.stop_active_program(), 2)
    assert wire.frames[-1]["type"] == "cmd.estop"
    assert result["run"]["status"] == "STOPPED"
    assert "estop_unconfirmed" in result["run"]["error"]
    assert_drained(runner)


@pytest.mark.parametrize("reply", [{"ok": False, "proactive_muted": False, "program_id": "show"},
                                   {"ok": True, "proactive_muted": True, "program_id": "show"}])
async def test_unconfirmed_restore_cannot_publish_success(stage, monkeypatch, reply):
    runner, wire = stage

    async def mute(muted, **kwargs):
        return {"ok": True, "proactive_muted": True, "program_id": kwargs["program_id"]} if muted else reply

    monkeypatch.setattr(runner.dialogue_client, "set_proactive_mute", mute)
    run_id = await start(runner, "gesture")
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)
    await wire.progress(cmd)
    run = await runner.wait_for_run(run_id)
    assert run["status"] == "FAILED" and "dialogue_restore_unconfirmed" in run["error"]
    assert runner.db.list_alerts()[0]["code"] == "D_RESTORE_UNCONFIRMED"
    phases = [e["payload"]["phase"] for e in runner.db.list_events(event_type="program_execution_event")]
    assert phases[0] == "FAILED" and "COMPLETED" not in phases
    assert runner.mutex_lock.is_idle
    assert_drained(runner)


async def test_wrong_item_terminal_stops_without_starting_next_action(stage):
    runner, wire = stage
    run_id = await start(runner, "gesture", "speech")
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)
    await wire.progress({**cmd, "item_index": 1})
    await wire.next("cmd.estop")
    run = await runner.wait_for_run(run_id)
    assert run["status"] == "FAILED" and "mismatched result" in run["error"]
    assert wire.outbound.empty() and runner.dialogue_client.history == [True, False]
    assert_drained(runner)


async def test_watchdog_abort_before_socket_close_is_still_a_failed_show(stage):
    runner, wire = stage
    run_id = await start(runner, "gesture", "speech")
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)
    await wire.progress(cmd, "ABORTED", "HUB_DISCONNECTED")
    run = await runner.wait_for_run(run_id)
    assert run["status"] == "FAILED" and run["error"] == "HUB_DISCONNECTED"
    wire.gateway._mark_disconnected("ws_closed")
    assert runner.list_runs() == [run] and wire.outbound.empty()
    assert runner.dialogue_client.history == [True, False]
    assert_drained(runner)


async def test_failed_mute_returns_failure_without_sending_a_command(stage, monkeypatch):
    runner, wire = stage
    save(runner, "gesture")

    async def mute(muted, **kwargs):
        return {"ok": True, "proactive_muted": False, "program_id": kwargs["program_id"]}

    monkeypatch.setattr(runner.dialogue_client, "set_proactive_mute", mute)
    run = await runner.start_program("show")
    assert run["status"] == "FAILED" and run["error"] == "dialogue_mute_failed"
    assert not wire.frames and runner.mutex_lock.is_idle
    assert_drained(runner)


async def test_missing_dialogue_client_blocks_default_mute_but_explicit_opt_out_remains(stage):
    runner, wire = stage
    runner.dialogue_client = None
    save(runner, "gesture")
    failed = await runner.start_program("show")
    assert failed["status"] == "FAILED" and failed["error"] == "dialogue_client_missing"
    assert not wire.frames and runner.mutex_lock.is_idle and not runner.db.list_alerts()
    program = runner.get_program("show")
    program["mutex_policy"] = {"pause_proactive_dialogue": False}
    runner.save_program(program)
    run = await runner.start_program("show")
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)
    await wire.progress(cmd)
    assert (await runner.wait_for_run(run["run_id"]))["status"] == "COMPLETED"
    assert_drained(runner)


@pytest.mark.parametrize(("interrupt", "expected"), [
    ("disconnect", "FAILED"), ("estop", "STOPPED"), ("clearance", "CLEARANCE_BLOCKED"), ("reject", "FAILED")
])
async def test_wrong_program_restore_keeps_original_terminal_and_safety_lock(stage, monkeypatch, interrupt, expected):
    runner, wire = stage
    calls = []

    async def reply(muted, *, program_id, **kwargs):
        calls.append((muted, program_id))
        return {"ok": True, "proactive_muted": muted, "program_id": program_id if muted else "unrelated"}

    monkeypatch.setattr(runner.dialogue_client, "set_proactive_mute", reply)
    run_id = await start(runner, "dance" if interrupt == "clearance" else "gesture")
    if interrupt == "clearance":
        cmd = await wire.next("cmd.check_clearance_2m")
        await wire.ack(cmd)
        await wire.receive("safety.clearance_2m_result", cmd_id=cmd["cmd_id"], program_id="show",
                           clearance_ok=False, min_obstacle_m=1.5)
    else:
        cmd = await wire.next("cmd.play_action")
        await wire.ack(cmd, "BUSY" if interrupt == "reject" else None)
        if interrupt == "disconnect":
            wire.gateway._mark_disconnected("ws_closed")
        elif interrupt == "estop":
            await wire.receive("robot.heartbeat", estop=True, active_mode="ESTOP")
            await wire.next("hub.pong")
    run = await runner.wait_for_run(run_id, timeout=1)
    assert run["status"] == expected
    original, extra = run["error"].rsplit(" ", 1)
    assert original and extra == "dialogue_restore_unconfirmed"
    if interrupt == "reject":
        assert original == "BUSY"
    if interrupt == "disconnect":
        assert "ws_closed" in original
    if interrupt == "estop":
        assert runner.mutex_lock.current_lease().priority == TaskPriority.ESTOP_FAULT
    else:
        assert runner.mutex_lock.is_idle
    assert calls == [(True, "show"), (False, "show")] and wire.outbound.empty()
    assert [a["code"] for a in runner.db.list_alerts()].count("D_RESTORE_UNCONFIRMED") == 1
    phases = [e["payload"]["phase"] for e in runner.db.list_events(event_type="program_execution_event")]
    assert "COMPLETED" not in phases and expected in phases
    assert_drained(runner)


async def test_manual_override_during_program_stops_action_and_preserves_new_lease(stage):
    runner, wire = stage
    run_id = await start(runner, "gesture", "speech")
    cmd = await wire.next("cmd.play_action")
    await wire.ack(cmd)
    await runner.mutex_lock.acquire("override", TaskPriority.MANUAL_OVERRIDE, "module_c", "manual_estop")
    await wire.next("cmd.estop")
    assert (await runner.wait_for_run(run_id))["status"] == "STOPPED"
    assert runner.mutex_lock.current_lease().task_id == "override" and wire.outbound.empty()
    assert runner.dialogue_client.history == [True, False]
    assert_drained(runner)
