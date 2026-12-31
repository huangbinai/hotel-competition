"""Shared test pyramid stratification and fast isolated fixtures."""

from __future__ import annotations

from functools import lru_cache
import sqlite3
import threading
from typing import Any

import pytest

from hotel_bot.config import ROOT, Settings
from hotel_bot.db import Database
from hotel_bot.dialogue.asr_corrector import AsrCorrector
from hotel_bot.dialogue.fast_channel import FastChannel
from hotel_bot.knowledge import HotelKnowledge


PYRAMID_LAYERS: dict[str, str] = {
    # Fast isolated unit tests (regex, pure state machines, catalogs, safety gates, forecast math)
    "test_arrival_feedback.py": "unit",
    "test_config_and_logging.py": "unit",
    "test_dance_guard.py": "unit",
    "test_dialogue_engine.py": "unit",
    "test_dispatch_bridge_maps.py": "unit",
    "test_elevator_map.py": "unit",
    "test_fast_channel.py": "unit",
    "test_hotel_knowledge.py": "unit",
    "test_navigation_hardening.py": "unit",
    "test_pms_consistency.py": "unit",
    "test_pms_forecast_validation.py": "unit",
    "test_review_regressions.py": "unit",
    "test_robot_service_safety.py": "unit",
    "test_voice_route_changes.py": "unit",
    # Multi-component integration tests (FastAPI TestClient, SQLite, bridge RPC, workflows, programs)
    "test_checkin_companion.py": "integration",
    "test_commercial_upgrades.py": "integration",
    "test_concurrent_controls.py": "integration",
    "test_concurrent_lifecycle.py": "integration",
    "test_concurrent_storage.py": "integration",
    "test_concurrent_voice.py": "integration",
    "test_dispatch_routes.py": "integration",
    "test_elevator_guidance.py": "integration",
    "test_hdu_bridge_and_deploy.py": "integration",
    "test_lift_guidance.py": "integration",
    "test_linkcraft_packages.py": "integration",
    "test_map_workspace.py": "integration",
    "test_p2_bridge.py": "integration",
    "test_p2_composer.py": "integration",
    "test_p2_execution.py": "integration",
    "test_pms_and_workflows.py": "integration",
    "test_pms_catalog.py": "integration",
    "test_pms_daily_simulation.py": "integration",
    "test_pms_r2_r3_upgrade.py": "integration",
    "test_pms_sources_inventory.py": "integration",
    "test_pms_supply.py": "integration",
    "test_robot_resource_library.py": "integration",
    "test_voice_nav_regressions.py": "integration",
    "test_web_app_mock.py": "integration",
    "test_wave2_executive_apis.py": "integration",
    "test_wave4_nav_deadlock.py": "integration",
    "test_wave4_voice_kb.py": "integration",
    "test_wave5_concurrency_and_gestures.py": "integration",
    "test_wave5_screen_and_voice_sync.py": "integration",
    "test_wave6_dialogue_return_intercept.py": "integration",
    "test_wave6_handoff_and_return_chat.py": "integration",
    "test_wave7_dialogue_tour_and_recs.py": "integration",
    "test_wave7_lobby_tour.py": "integration",
    "test_wave7_voice_asr_and_greet.py": "integration",
    "test_audit_fixes.py": "integration",
    # End-to-end acceptance and live incident replay scenarios
    "acceptance_p2_wedding.py": "e2e",
    "test_live_incident_fixes.py": "e2e",
    "test_wave7_acceptance.py": "e2e",
    "test_wave7_challenger.py": "e2e",
}

_TEMPLATE_LOCK = threading.Lock()
_TEMPLATE_DB: Database | None = None


def _template_db() -> Database:
    global _TEMPLATE_DB
    if _TEMPLATE_DB is None:
        with _TEMPLATE_LOCK:
            if _TEMPLATE_DB is None:
                tpl = Database(":memory:")
                tpl.open()
                _TEMPLATE_DB = tpl
    return _TEMPLATE_DB


def open_fast_memory_db() -> Database:
    """Create a fully isolated :memory: Database cloned via SQLite backup API."""
    tpl = _template_db()
    db = Database(":memory:")
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    with tpl._lock:
        assert tpl._conn is not None
        tpl._conn.backup(conn)
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.execute("PRAGMA busy_timeout=5000;")
    db._conn = conn
    return db


@lru_cache(maxsize=1)
def shared_settings() -> Settings:
    return Settings(root=ROOT, mock=True, voice_enabled=False, llm_api_key="")


@lru_cache(maxsize=1)
def shared_pois() -> list[dict[str, Any]]:
    return shared_settings().load_pois()["pois"]


@lru_cache(maxsize=1)
def shared_asr_corrector() -> AsrCorrector:
    return AsrCorrector.from_file(shared_settings().asr_corrections_path)


@lru_cache(maxsize=1)
def shared_hotel_knowledge() -> HotelKnowledge:
    return HotelKnowledge(shared_settings().load_knowledge_text(), {})


@pytest.fixture()
def fast_channel() -> FastChannel:
    cfg = shared_settings()
    return FastChannel.from_files(cfg.fast_intents_path, cfg.pois_path)


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    valid = {"unit", "integration", "e2e"}
    for item in items:
        if any(mark.name in valid for mark in item.iter_markers()):
            continue
        layer = PYRAMID_LAYERS.get(item.path.name)
        if layer is not None:
            item.add_marker(getattr(pytest.mark, layer))
