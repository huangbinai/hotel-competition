"""Offline dashboard KPI checks with no running services or persistent data."""

from datetime import timedelta
from types import SimpleNamespace

import pytest

from hub.config import now_shanghai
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


def test_audio_dialogues_do_not_create_wake_samples_or_inflate_correctness(dashboard):
    for lang in ("zh", "en", "ja", "ko"):
        dashboard.db.insert_dialogue_metric(make_event(
            "dialogue_turn_metrics", "module_d",
            {"lang": lang, "trigger_type": "asr2llm", "resolved": True, "total_elapsed_ms": 2200},
        ))
    dashboard.db.insert_dialogue_metric(make_event(
        "dialogue_turn_metrics", "module_d", {"lang": "zh", "trigger_type": "audio2llm", "resolved": False},
    ))
    summary = build_dashboard_summary(dashboard)
    stats = summary["dialogue_stats"]
    assert stats["asr2llm_by_lang"] == dict.fromkeys(("zh", "en", "ja", "ko"), 1)
    assert stats["audio2llm_by_lang"] == {"zh": 1, "en": 0, "ja": 0, "ko": 0}
    assert stats["first_audio"]["overall"]["turns"] == 0
    assert stats["first_audio"]["overall"]["within_2s_pct"] is None
    assert summary["kpis"]["avg_response_ms"] is None


def test_pms_uses_actual_denominator_and_tomorrow_forecast_only_while_fresh(dashboard, monkeypatch):
    now = now_shanghai()
    monkeypatch.setattr("modules.module_c_dashboard.backend.analytics.now_shanghai", lambda: now)
    bridge = dashboard.pms_bridge
    dashboard.config.pms_inventory_source = "sandbox"
    snapshot = dict(online=True, has_occupancy_cache=True, has_replenishment_cache=True,
                    summary_sync_ok=True, last_sync_at=now.isoformat())
    bridge.snapshot = lambda: snapshot

    def get():
        return build_dashboard_summary(dashboard)["pms_summary"]

    assert get()["occupancy_state"] == get()["replenishment_state"] == "missing"
    bridge.occupancy_cache = dict(date=now.date().isoformat(), total=30, occupied=20, occupancy_rate=2)
    row = dict(item="water", item_label="水", unit="瓶", level="watch", stock=15, suggested=0)
    bridge.replenishment_cache = dict(date=(now.date() + timedelta(days=1)).isoformat(), items=[row])
    result = get()
    assert result["inventory_source"] == "sandbox"
    assert result["occupancy"]["occupancy_rate"] == 66.7
    assert result["occupancy_state"] == result["replenishment_state"] == "current"
    assert result["replenishment_alerts"] == [row] and row["suggested"] == 0
    for change in ({"online": False}, {"summary_sync_ok": False}, {"last_sync_at": (now - timedelta(minutes=2)).isoformat()}):
        before = snapshot.copy()
        snapshot.update(change)
        assert get()["occupancy_state"] == get()["replenishment_state"] == "stale"
        snapshot.update(before)
    bridge.replenishment_cache["date"] = now.date().isoformat()
    assert get()["replenishment_state"] == "stale"
    bridge.occupancy_cache["total"] = 0
    bridge.replenishment_cache["items"] = [{}]
    assert get()["occupancy_state"] == get()["replenishment_state"] == "missing"


def test_guidance_funnel_deduplicates_by_task_and_requires_matching_destination(dashboard):
    def push(task, module, **kwargs):
        dashboard.db.insert_event(make_event("nav_task_event", module,
            {"nav_status": "STARTED", "poi_id": "front_desk", **kwargs}, task_id=task))

    push(None, "module_d", dispatch_requested=False, reason="intent_only")
    for task in ("good", "rejected", "wrong"):
        push(task, "module_d", dispatch_requested=True)
    for task in ("good", "wrong"):
        push(task, "hub", reason="guide_accepted")
    push("rejected", "hub", nav_status="FAILED")
    push("good", "hub", reason="guide_accepted")
    _nav(dashboard, "good", "ARRIVED")
    _nav(dashboard, "good", "ARRIVED")
    _nav(dashboard, "wrong", "ARRIVED", "restroom")
    _nav(dashboard, "manual", "ARRIVED")
    assert build_dashboard_summary(dashboard)["guide_stats"] == dict(requested=3, accepted=2, arrived=1, failed=1)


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
