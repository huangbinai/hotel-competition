"""Offline M7 loss-of-link tests against the actual simulation runner and journal."""

import json
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest

from modules.module_a_nav.nanhu_nav.nanhu.navigation import model
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub import Controller, Simulation, client
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub.protocol import envelope


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


def simulation(tmp_path):
    clock = Clock()
    doc = model.example()
    doc["poi"] = {
        "map_key": model.fingerprint(doc),
        "bindings": {"welcome_origin": doc["home"], "self_checkin": "r:3", "charging_station": doc["dock"]},
    }
    backend = Simulation(doc, clock=clock, measure=lambda: 2.5)
    return Controller("sim-a", tmp_path / "watchdog.sqlite", backend, clock=clock)


@pytest.fixture
def ctrl(tmp_path):
    with simulation(tmp_path) as controller:
        controller.connected()
        yield controller


def command(ctrl, kind, **payload):
    frame = envelope(ctrl.device, "cmd." + kind, dict(cmd_id=kind, **payload))
    ack = ctrl.receive(frame)
    assert ack["payload"] == {"cmd_id": kind, "accepted": True, "reject_reason": None}
    return frame


def drain(ctrl):
    events = []
    while (event := ctrl.pending()) is not None:
        events.append(event)
        ctrl.sent(event)
    return events


def navigate(ctrl, poi="self_checkin"):
    frame = command(ctrl, "goto_poi", task_id="guide", poi_id=poi, auto_return_origin=True, spoken_intro="")
    assert [e["payload"]["status"] for e in drain(ctrl)] == ["STARTED"]
    return frame


def check_cancelled(ctrl, poi):
    event, = drain(ctrl)
    assert event["type"] == "nav.status"
    payload = event["payload"]
    assert payload["task_id"] == "guide" and payload["poi_id"] == poi
    assert (payload["status"], payload["reason"]) == ("CANCELLED", "HUB_DISCONNECTED")
    assert ctrl.heartbeat()["payload"]["current_task_id"] is None
    return event


@pytest.mark.parametrize("loss", ["disconnect", "watchdog", "tick", "reconnect"])
def test_lost_link_stops_runner_before_arrival_and_never_replays_motion(ctrl, loss):
    frame = navigate(ctrl)
    agent = ctrl.backend.agent
    ctrl.clock.now = 0.5
    ctrl.tick()
    position = agent.position.copy()
    assert position != agent.origin and agent.phase == "moving"
    if loss == "disconnect":
        ctrl.disconnected()
    elif loss == "watchdog":
        ctrl.clock.now = 5.1
        assert ctrl.watchdog() is False
    elif loss == "reconnect":
        ctrl.clock.now = 5.1
        ctrl.connected()  # A new session must not refresh an expired route's deadline.
    else:
        ctrl.clock.now = 5.0
        ctrl.tick()
    assert agent.phase == "idle" and not agent.steps
    assert ctrl.nav is None and not ctrl.journal.stopped()
    ctrl.disconnected()
    assert ctrl.receive(frame) is None
    for _ in range(4):
        ctrl.clock.now += 10
        ctrl.tick()
        assert agent.position == position

    ctrl.connected()
    assert ctrl.receive(frame)["payload"]["accepted"] is True
    terminal = check_cancelled(ctrl, "self_checkin")
    ctrl.disconnected()
    ctrl.connected()
    ctrl.tick()
    assert ctrl.pending() is None
    assert agent.phase == "idle" and agent.position == position
    # An explicit command retry reuses the same event identity even after outbox delivery.
    assert ctrl.receive(frame)["payload"]["accepted"] is True
    assert drain(ctrl) == [terminal]
    assert ctrl.nav is None and agent.phase == "idle"


@pytest.mark.parametrize("returning", [False, True])
def test_disconnect_while_at_destination_or_returning(ctrl, returning):
    navigate(ctrl)
    agent = ctrl.backend.agent
    ctrl.clock.now = agent.duration + 0.01
    ctrl.tick()
    assert [e["payload"]["status"] for e in drain(ctrl)] == ["ARRIVED"]
    if returning:
        ctrl.tick()
        assert [e["payload"]["status"] for e in drain(ctrl)] == ["RETURNING_ORIGIN"]
    position = agent.position.copy()
    ctrl.disconnected()
    ctrl.clock.now += 10
    ctrl.tick()
    assert agent.phase == "idle" and agent.position == position
    check_cancelled(ctrl, "welcome_origin" if returning else "self_checkin")


def test_only_fresh_pong_extends_deadline_and_obstacle_clear_cannot_resume(ctrl):
    navigate(ctrl)
    agent = ctrl.backend.agent
    run = agent.run_id
    assert ctrl.obstacle(run, True)
    assert [e["payload"]["status"] for e in drain(ctrl)] == ["AVOIDING_OBSTACLE"]
    pong = envelope(ctrl.device, "hub.pong", {"server_time": "2026-12-16T12:00:00Z"})
    ctrl.clock.now = 4.0
    ctrl.receive(pong)
    ctrl.clock.now = 8.999
    ctrl.receive(pong)
    ctrl.receive(dict(pong, msg_id="same-time"))
    assert ctrl.watchdog() and agent.phase == "paused"
    ctrl.clock.now = 9.0
    assert not ctrl.obstacle(run, False)
    assert not ctrl.watchdog()
    ctrl.connected()
    assert not ctrl.obstacle(run, False)
    ctrl.tick()
    assert agent.phase == "hold" and agent.position == agent.origin
    check_cancelled(ctrl, "self_checkin")


def test_disconnect_preserves_local_hold(ctrl):
    navigate(ctrl)
    agent = ctrl.backend.agent
    agent.command("lost")
    fault = agent.fault
    ctrl.disconnected()
    ctrl.tick()
    assert agent.phase == "hold" and agent.fault == fault
    assert ctrl.heartbeat()["payload"]["active_mode"] == "FAULT"
    check_cancelled(ctrl, "self_checkin")


def test_disconnect_preserves_latched_estop(ctrl):
    navigate(ctrl)
    command(ctrl, "estop", reason="simulation")
    ctrl.disconnected()
    ctrl.connected()
    ctrl.tick()
    assert ctrl.journal.stopped() and ctrl.backend.ready() == "SAFETY_LOCKED"
    assert ctrl.heartbeat()["payload"]["active_mode"] == "ESTOP"
    terminal, = drain(ctrl)
    assert terminal["payload"]["reason"] == "ESTOP"


def test_autonomous_recharge_continues_without_remote_events(ctrl):
    agent = ctrl.backend.agent
    agent.command("warning")
    assert agent.phase == "charging"
    ctrl.clock.now = 5.0
    ctrl.tick()
    ctrl.disconnected()
    assert agent.phase == "charging" and agent.charge_index == 1
    assert ctrl.backend.charge_policy is None and ctrl.pending() is None


@pytest.mark.parametrize("trigger", ["warning", "night"])
def test_pending_local_recharge_survives_remote_cancellation(ctrl, trigger):
    navigate(ctrl)
    agent = ctrl.backend.agent
    agent.command(trigger)
    assert agent.pending
    ctrl.disconnected()
    ctrl.tick()
    assert agent.phase == "charging"
    assert ctrl.heartbeat()["payload"]["active_mode"] == "RECHARGING"
    check_cancelled(ctrl, "self_checkin")


def test_remote_charge_keeps_docking_but_drops_remote_return(ctrl):
    navigate(ctrl, "charging_station")
    agent = ctrl.backend.agent
    ctrl.disconnected()
    assert agent.phase == "charging"
    ctrl.disconnected()
    ctrl.connected()
    for _ in range(6):
        ctrl.clock.now += 2
        ctrl.tick()
    assert agent.batteries == [100, 100] and agent.phase == "idle"
    assert agent.position["x"] == agent.point(ctrl.backend.doc["dock"])["x"]
    assert ctrl.backend.doc["energy"]["autoReturn"] is True
    check_cancelled(ctrl, "charging_station")


@pytest.mark.parametrize("timeout", [False, True])
def test_escort_fails_once_and_rejects_late_floor_callbacks(ctrl, timeout):
    command(ctrl, "sync_floor_whitelist", guest_floors=[12], staff_floors=[18],
            updated_at="2026-12-16T12:00:00Z")
    assert ctrl.elevator("lift", "guest", 12, "CALLING_ELEVATOR")
    assert ctrl.elevator("lift", "guest", 12, "ENTERING_CAR")
    drain(ctrl)
    if timeout:
        ctrl.clock.now = 5.0
    else:
        ctrl.disconnected()
    assert not ctrl.elevator("lift", "guest", 12, "ARRIVED_FLOOR")
    ctrl.disconnected()
    assert ctrl.escort is None
    assert not ctrl.elevator("offline", "guest", 12, "CALLING_ELEVATOR")
    ctrl.connected()
    assert not ctrl.elevator("lift", "guest", 12, "EXITING_RETURNING")
    terminal, = drain(ctrl)
    assert terminal["type"] == "elevator.status"
    assert terminal["payload"] == dict(task_id="lift", role="guest", target_floor=12,
                                       phase="FAILED", detail="HUB_DISCONNECTED")
    assert not ctrl.elevator("denied", "guest", 18, "CALLING_ELEVATOR")
    assert ctrl.pending()["payload"]["phase"] == "WHITELIST_BLOCKED"


@pytest.mark.parametrize("timeout", [False, True])
@pytest.mark.parametrize(("kind", "params"), [
    ("play_dance", dict(dance_id="welcome_dance_01", require_clearance_2m=True)),
    ("play_tts", dict(text="欢迎光临", lang="zh", speed=1)),
    ("set_expression", dict(expression_id="smile", duration_sec=10)),
    ("play_action", dict(action_id="wave_hands")),
    ("checkin_gesture", dict(session_id="checkin", state="ARRIVED", gesture_target="kiosk_screen")),
])
def test_performance_returns_to_safe_pose_once(ctrl, kind, params, timeout):
    if kind != "checkin_gesture":
        params = dict(params, program_id="show", item_index=1)
    command(ctrl, kind, **params)
    assert not ctrl.backend.safe_pose
    assert drain(ctrl)[-1]["payload"]["status"] == "STARTED"
    if timeout:
        ctrl.clock.now = 5.0
        ctrl.tick()
    else:
        ctrl.disconnected()
    ctrl.disconnected()
    assert ctrl.action is None and ctrl.backend.ends_at is None and ctrl.backend.safe_pose
    ctrl.connected()
    ctrl.tick()
    event, = drain(ctrl)
    assert event["type"] == "action.progress"
    assert event["payload"]["cmd_id"] == kind
    assert (event["payload"]["status"], event["payload"]["error"]) == ("ABORTED", "HUB_DISCONNECTED")


def test_restart_does_not_generate_second_terminal(tmp_path):
    with simulation(tmp_path) as ctrl:
        ctrl.connected()
        navigate(ctrl)
        ctrl.disconnected()
        pending = ctrl.pending()
    with simulation(tmp_path) as ctrl:
        ctrl.connected()
        assert check_cancelled(ctrl, "self_checkin") == pending
        assert ctrl.backend.agent.phase == "idle"


@pytest.mark.asyncio
async def test_timeout_during_heartbeat_defers_terminal_to_next_session(ctrl, monkeypatch):
    socket = AsyncMock()

    @asynccontextmanager
    async def connection(*args, **kwargs):
        yield socket

    monkeypatch.setattr(client, "DirectConnection", connection)

    async def send(raw):
        if json.loads(raw)["type"] == "robot.heartbeat":
            ctrl.clock.now += 5
            ctrl.tick()  # The independent tick worker can expire the link during send.

    socket.send.side_effect = send
    await client.session(ctrl, "ws://127.0.0.1", "test-token", on_open=lambda: navigate(ctrl))
    assert socket.send.await_count == 1
    assert ctrl.backend.agent.phase == "idle"
    ctrl.connected()
    check_cancelled(ctrl, "self_checkin")
