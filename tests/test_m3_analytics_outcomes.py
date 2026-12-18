"""Offline dashboard KPI checks with no running services or persistent data."""

from types import SimpleNamespace

import pytest

from hub.db import HubDatabase
from hub.event_bus import make_event
from modules.module_c_dashboard.backend.analytics import build_dashboard_summary


@pytest.fixture
def dashboard():
    db = HubDatabase(":memory:")
    db.initialize()
    try:
        yield SimpleNamespace(
            db=db,
            robot_gateway=SimpleNamespace(snapshot=dict),
            mutex_lock=SimpleNamespace(snapshot=dict),
            config=SimpleNamespace(pms_public_view_url="/pms/"),
            pms_bridge=SimpleNamespace(snapshot=dict, occupancy_cache=None, replenishment_cache=None),
        )
    finally:
        db.close()


def _nav(state, task_id, status, poi_id="front_desk", **metadata):
    state.db.insert_event(make_event(
        "nav_task_event", "module_a",
        {"nav_status": status, "poi_id": poi_id, **metadata},
        task_id=task_id,
    ))


def _pms(state, task_id, status, kind="vip_welcome"):
    state.db.insert_event(make_event(
        "pms_task_event", "module_b",
        {"pms_task_id": task_id, "kind": kind, "pms_status": status},
        task_id=f"pms_{task_id}",
    ))


def test_average_uses_only_measured_first_audio(dashboard):
    def add_turn(**metadata):
        dashboard.db.insert_dialogue_metric(make_event(
            "dialogue_turn_metrics", "module_d",
            {"total_elapsed_ms": 2500, "resolved": True, **metadata},
        ))

    assert build_dashboard_summary(dashboard)["kpis"]["avg_response_ms"] is None
    add_turn(wakeup_to_first_audio_ms=None)
    add_turn()
    assert build_dashboard_summary(dashboard)["kpis"]["avg_response_ms"] is None
    add_turn(wakeup_to_first_audio_ms=0)
    assert build_dashboard_summary(dashboard)["kpis"]["avg_response_ms"] == 0
    add_turn(wakeup_to_first_audio_ms=350.6)
    kpis = build_dashboard_summary(dashboard)["kpis"]
    assert kpis["avg_response_ms"] == 175.3
    assert kpis["total_dialogue_turns"] == 4


def test_return_leg_and_duplicate_receipts_count_as_one_task(dashboard):
    _nav(dashboard, "nav1", "STARTED", auto_return_origin=True)
    _nav(dashboard, "nav1", "ARRIVED")
    _nav(dashboard, "nav1", "ARRIVED")
    assert build_dashboard_summary(dashboard)["kpis"]["nav_total_terminal"] == 0
    _nav(dashboard, "nav1", "ARRIVED", "welcome_origin")
    _nav(dashboard, "nav1", "ARRIVED", "welcome_origin")
    _nav(dashboard, "nav2", "ARRIVED", auto_return_origin=True)
    _nav(dashboard, "nav2", "FAILED")
    _nav(dashboard, "nav2", "ARRIVED", "welcome_origin")
    _nav(dashboard, "nav3", "CANCELLED")
    _nav(dashboard, "nav3", "CANCELLED")
    _nav(dashboard, "nav4", "ARRIVED", auto_return_origin=False)
    _nav(dashboard, "nav4", "ARRIVED", auto_return_origin=False)
    kpis = build_dashboard_summary(dashboard)["kpis"]
    assert (kpis["nav_arrived_count"], kpis["nav_total_terminal"]) == (2, 4)
    assert kpis["nav_success_rate"] == kpis["task_completion_rate"] == 50.0


def test_legacy_return_signal_and_missing_task_ids(dashboard):
    _nav(dashboard, "legacy", "ARRIVED")
    _nav(dashboard, "legacy", "RETURNING_ORIGIN")
    _nav(dashboard, None, "ARRIVED")
    _nav(dashboard, None, "FAILED")
    kpis = build_dashboard_summary(dashboard)["kpis"]
    assert (kpis["nav_arrived_count"], kpis["nav_total_terminal"]) == (1, 2)
    _nav(dashboard, "legacy", "ARRIVED", "welcome_origin")
    assert build_dashboard_summary(dashboard)["kpis"]["nav_success_rate"] == 66.7


def test_return_cannot_replace_missing_or_mismatched_destination(dashboard):
    for task in ("missing", "wrong"):
        _nav(dashboard, task, "STARTED", auto_return_origin=True)
        if task == "wrong":
            _nav(dashboard, task, "ARRIVED", "restroom")
        _nav(dashboard, task, "ARRIVED", "welcome_origin")
    _nav(dashboard, "home", "STARTED", "welcome_origin")
    _nav(dashboard, "home", "ARRIVED", "welcome_origin")
    kpis = build_dashboard_summary(dashboard)["kpis"]
    assert (kpis["nav_arrived_count"], kpis["nav_total_terminal"]) == (1, 3)


def test_pms_ack_does_not_complete_task_or_double_count_navigation(dashboard):
    _nav(dashboard, "standalone", "FAILED")
    _pms(dashboard, "vip1", "acknowledged")
    _pms(dashboard, "vip1", "acknowledged")
    _nav(dashboard, "pms_vip1", "ARRIVED")
    summary = build_dashboard_summary(dashboard)
    assert summary["pms_summary"]["vip_welcome_count"] == 1
    assert summary["kpis"]["nav_success_rate"] == 50.0
    assert summary["kpis"]["task_completion_rate"] == 0.0

    _pms(dashboard, "vip1", "completed")
    # Legacy PMS envelopes may provide only the business ID inside payload.
    dashboard.db.insert_event(make_event(
        "pms_task_event", "module_b",
        {"pms_task_id": "vip1", "kind": "vip_welcome", "pms_status": "completed"},
    ))
    _pms(dashboard, "vip1", "acknowledged")
    _pms(dashboard, "pending", "acknowledged", kind="guide_check_in")
    summary = build_dashboard_summary(dashboard)
    assert summary["pms_summary"]["vip_welcome_count"] == 1
    assert summary["kpis"]["task_completion_rate"] == 50.0

    _pms(dashboard, "vip2", "acknowledged")
    _pms(dashboard, "vip2", "failed")
    _pms(dashboard, "vip2", "failed")
    _pms(dashboard, "pending", "cancelled", kind="guide_check_in")
    summary = build_dashboard_summary(dashboard)
    assert summary["pms_summary"]["vip_welcome_count"] == 2
    assert summary["kpis"]["task_completion_rate"] == 25.0
