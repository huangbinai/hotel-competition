"""Local action guards exercised through the A controller and its in-memory journal."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from modules.module_a_nav.nanhu_nav.nanhu.navigation import model
from modules.module_a_nav.nanhu_nav.nanhu.navigation.hub import Controller, Observer, Simulation, protocol


CONTRACT = Path(__file__).resolve().parents[1] / "contracts" / "checkin_fsm.schema.json"
STATES = json.loads(CONTRACT.read_text(encoding="utf-8"))["states"]
TARGETS = sorted({spec["a_gesture"] for spec in STATES.values()})
DANCE = dict(program_id="show", item_index=3, dance_id="welcome_dance_01", require_clearance_2m=True)
WAVE = dict(program_id="show", item_index=3, action_id="wave_hands")
BAD_READINGS = [None, -0.1, True, "2.4", float("nan"), float("inf"), OSError(), TypeError(), RuntimeError()]


@pytest.fixture
def ctrl():
    clock = Mock(return_value=0)
    sim = Simulation(model.example(), clock=clock, measure=Mock(return_value=2.4))
    sim.play = Mock(wraps=sim.play)
    sim.stop_performance = Mock(wraps=sim.stop_performance)
    with Controller("local", ":memory:", sim, clock=clock) as controller:
        controller.connected()
        yield controller


def send(ctrl, kind, **payload):
    frame = protocol.envelope(ctrl.device, "cmd." + kind, dict(cmd_id=kind, **payload))
    ack = ctrl.receive(frame)
    assert ack["type"] == "cmd.ack" and ack["payload"]["cmd_id"] == kind
    return ack["payload"]


def drain(ctrl):
    events = []
    while (event := ctrl.pending()) is not None:
        events.append(event)
        ctrl.sent(event)
    return events


def tick(ctrl, second):
    ctrl.clock.return_value = second
    pong = {"server_time": f"2026-12-22T00:00:{second:02d}Z"}
    ctrl.receive(protocol.envelope(ctrl.device, "hub.pong", pong))
    ctrl.tick()


def assert_rejected(ctrl, ack, reason):
    assert ack["accepted"] is False and ack["reject_reason"] == reason
    ctrl.backend.play.assert_not_called()
    assert ctrl.pending() is None and ctrl.action is None
    assert ctrl.backend.ends_at is None and ctrl.backend.safe_pose


def start_dance(ctrl):
    assert send(ctrl, "play_dance", **DANCE)["accepted"]
    clearance, started = drain(ctrl)
    assert clearance["type"] == "safety.clearance_2m_result" and clearance["payload"]["clearance_ok"]
    assert started["type"] == "action.progress" and started["payload"]["status"] == "STARTED"
    assert not ctrl.backend.safe_pose
    ctrl.backend.measure.assert_called_once_with()


def assert_dance_terminal(ctrl, status, error):
    event, = drain(ctrl)
    assert event["type"] == "action.progress"
    assert event["payload"] == dict(cmd_id="play_dance", program_id="show", item_index=3,
                                    status=status, error=error)
    assert ctrl.action is None and ctrl.backend.ends_at is None and ctrl.backend.safe_pose
    ctrl.backend.play.assert_called_once()
    ctrl.backend.stop_performance.assert_called_once_with()
    return event


@pytest.mark.parametrize("second", [1, 6, 12])
def test_intrusion_aborts_once_even_on_completion_tick_and_retry(ctrl, second):
    start_dance(ctrl)
    for now in range(1, second):
        tick(ctrl, now)
        assert ctrl.action and ctrl.pending() is None
    ctrl.backend.measure.return_value = 1.1
    tick(ctrl, second)
    terminal = assert_dance_terminal(ctrl, "ABORTED", "CLEARANCE_BLOCKED")
    ctrl.backend.measure.return_value = 2.4
    for now in range(second + 1, 15):
        tick(ctrl, now)
    assert not drain(ctrl)
    # A retry may redeliver the original terminal event, never another physical command.
    assert send(ctrl, "play_dance", **DANCE)["accepted"]
    assert drain(ctrl) == [terminal]
    assert ctrl.backend.measure.call_count == second + 1
    ctrl.backend.play.assert_called_once()
    ctrl.backend.stop_performance.assert_called_once_with()
    assert ctrl.action is None and ctrl.backend.safe_pose


@pytest.mark.parametrize("reading", BAD_READINGS)
def test_missing_or_failed_measurement_aborts_active_dance(ctrl, reading):
    start_dance(ctrl)
    ctrl.backend.measure.side_effect = [reading]
    tick(ctrl, 1)
    assert_dance_terminal(ctrl, "ABORTED", "CLEARANCE_UNAVAILABLE")
    tick(ctrl, 2)
    assert ctrl.pending() is None and ctrl.backend.measure.call_count == 2
    ctrl.backend.stop_performance.assert_called_once_with()


@pytest.mark.parametrize("distance", [2.0, 2.4])
def test_dance_measures_on_every_tick_until_normal_completion(ctrl, distance):
    ctrl.backend.measure.return_value = distance
    start_dance(ctrl)
    for now in range(1, 13):
        tick(ctrl, now)
        assert ctrl.backend.measure.call_count == now + 1
        if now < 12:
            assert ctrl.action and ctrl.pending() is None
    assert_dance_terminal(ctrl, "COMPLETED", None)


@pytest.mark.parametrize("error", ["HUB_DISCONNECTED", "ESTOP"])
def test_dance_watchdog_or_estop_still_stops_once(ctrl, error):
    start_dance(ctrl)
    ctrl.backend.measure.return_value = 0.5
    if error == "ESTOP":
        assert send(ctrl, "estop", reason="test")["accepted"]
        assert ctrl.journal.stopped() and ctrl.backend.estop
    else:
        ctrl.clock.return_value = 5
    ctrl.tick()
    assert_dance_terminal(ctrl, "ABORTED", error)
    ctrl.backend.measure.assert_called_once_with()


@pytest.mark.parametrize("action_id", protocol.ACTIONS)
@pytest.mark.parametrize("distance", [1.1, 1.999, 2.0, 2.4])
def test_all_program_gestures_have_local_admission_guard(ctrl, action_id, distance):
    ctrl.backend.measure.return_value = distance
    payload = dict(WAVE, action_id=action_id)
    ack = send(ctrl, "play_action", **payload)
    ctrl.backend.measure.assert_called_once_with()
    if distance < 2:
        assert_rejected(ctrl, ack, "CLEARANCE_BLOCKED")
        ctrl.backend.measure.return_value = 2.4
        assert send(ctrl, "play_action", **payload) == ack
        ctrl.backend.measure.assert_called_once_with()
        assert_rejected(ctrl, ack, "CLEARANCE_BLOCKED")
    else:
        assert ack["accepted"] and ctrl.action
        tick(ctrl, 2)
        events = drain(ctrl)
        assert [e["payload"]["status"] for e in events] == ["STARTED", "COMPLETED"]
        assert ctrl.action is None and ctrl.backend.safe_pose
        ctrl.backend.play.assert_called_once()


@pytest.mark.parametrize("reading", BAD_READINGS)
def test_wave_fails_closed_when_measurement_is_unavailable(ctrl, reading):
    ctrl.backend.measure.side_effect = [reading]
    assert_rejected(ctrl, send(ctrl, "play_action", **WAVE), "CLEARANCE_UNAVAILABLE")
    ctrl.backend.measure.assert_called_once_with()


def test_observer_stays_read_only_for_gestures():
    with Controller("local", ":memory:", Observer(model.example(), lambda: {})) as ctrl:
        ctrl.connected()
        assert send(ctrl, "play_action", **WAVE)["reject_reason"] == "OBSERVE_ONLY"
        assert ctrl.action is None and ctrl.pending() is None


def test_contract_vocabulary():
    assert len(STATES) == 10 and len(TARGETS) == 8
    assert sorted(protocol.TARGETS) == TARGETS
    assert dict(protocol.CHECKIN_GESTURES) == {state: spec["a_gesture"] for state, spec in STATES.items()}


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("target", TARGETS)
def test_checkin_only_accepts_contract_pairs(ctrl, state, target):
    ack = send(ctrl, "checkin_gesture", session_id="visit", state=state, gesture_target=target)
    if STATES[state]["a_gesture"] != target:
        assert_rejected(ctrl, ack, "INVALID_PAYLOAD")
        return
    assert ack["accepted"] and ctrl.heartbeat()["payload"]["active_mode"] == "CHECKIN_GUIDE"
    tick(ctrl, 2)
    assert [e["payload"] for e in drain(ctrl)] == [
        dict(cmd_id="checkin_gesture", program_id="visit", item_index=0, status=status, error=None)
        for status in ("STARTED", "COMPLETED")
    ]
    assert ctrl.action is None and ctrl.backend.safe_pose


@pytest.mark.parametrize("state,target", [
    ("UNKNOWN", "wave_hands"), ("DONE ", "wave_hands"), (None, None), ([], "camera"),
    ("WAIT_ID", None), ("PAY_NOTICE", "unknown"), ("DONE", ["wave_hands"]),
])
def test_malformed_or_unknown_checkin_state_and_target(ctrl, state, target):
    ack = send(ctrl, "checkin_gesture", session_id="visit", state=state, gesture_target=target)
    assert_rejected(ctrl, ack, "INVALID_PAYLOAD")


def test_payment_privacy_stays_stationary_throughout(ctrl):
    agent = ctrl.backend.agent
    position = agent.position.copy()
    agent.command = Mock(wraps=agent.command)
    ctrl.backend.navigate = Mock(wraps=ctrl.backend.navigate)
    ack = send(ctrl, "checkin_gesture", session_id="visit", state="PAY_NOTICE",
               gesture_target="step_back_privacy")
    assert ack["accepted"]
    for second in range(4):
        if second:
            tick(ctrl, second)
        assert ctrl.backend.safe_pose and ctrl.nav is None
        assert agent.position == position and agent.phase == "idle" and not agent.steps
    agent.command.assert_not_called()
    ctrl.backend.navigate.assert_not_called()
    assert ctrl.action is None
