"""Offline tests for hub/config.py, hub/db.py, and hub/event_bus.py."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from hub.config import HubConfig, get_poi_map, load_poi_catalog
from hub.db import HubDatabase
from hub.event_bus import EventBus, make_event


def test_config_loads_env_and_11_pois(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "\n".join(
            [
                "DEPLOY_MODE=lan_fallback",
                "HUB_PORT=9090",
                "HUB_DB_PATH=./runtime/custom.sqlite3",
                "DEFAULT_FLOOR_WHITELIST=1,2,10,12",
                "MOCK_ROBOT_ENABLED=true",
            ]
        ),
        encoding="utf-8",
    )
    cfg = HubConfig.from_env(env_file=env_file, overrides={"ROBOT_DEVICE_TOKEN": "tok_override"})
    assert cfg.deploy_mode == "lan_fallback"
    assert cfg.hub_port == 9090
    assert cfg.hub_db_path.name == "custom.sqlite3"
    assert cfg.default_floor_whitelist == [1, 2, 10, 12]
    assert cfg.mock_robot_enabled is True
    assert cfg.robot_device_token == "tok_override"

    pois = load_poi_catalog()
    poi_map = get_poi_map()
    assert len(pois) == 11
    assert {
        "welcome_origin",
        "front_desk",
        "self_checkin",
        "elevator",
        "restroom",
        "luggage",
        "lobby_bar",
        "restaurant",
        "ballroom",
        "meeting_stairs",
        "charging_station",
    } == set(poi_map.keys())


def test_db_initializes_all_7_tables_and_whitelist_seed(tmp_path: Path) -> None:
    db_path = tmp_path / "hub_c.sqlite3"
    db = HubDatabase(db_path)
    db.initialize(default_guest_floors=[1, 2, 12, 13])
    try:
        assert db.check_health() is True
        with sqlite3.connect(db_path) as conn:
            tables = {
                row[0]
                for row in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
        expected = {
            "events",
            "dialogue_metrics",
            "alerts",
            "floor_whitelist",
            "programs",
            "program_runs",
            "checkin_sessions",
        }
        assert expected.issubset(tables)

        wl = db.get_floor_whitelist()
        assert wl["version"] == 1
        assert wl["guest_floors"] == [1, 2, 12, 13]
        assert 18 in wl["staff_floors"]
        assert wl["synced_to_robot"] is False
    finally:
        db.close()


@pytest.mark.asyncio
async def test_event_bus_persists_deduplicates_and_broadcasts(tmp_path: Path) -> None:
    db = HubDatabase(tmp_path / "events.sqlite3")
    db.initialize()
    bus = EventBus(db=db)
    all_q = bus.subscribe()
    nav_q = bus.subscribe(event_type="nav_task_event")
    handled: list[str] = []

    async def _on_nav(evt: dict) -> None:
        handled.append(evt["event_id"])

    bus.register_handler("nav_task_event", _on_nav)

    try:
        evt = make_event(
            "nav_task_event",
            "module_a",
            {"poi_id": "front_desk", "nav_status": "ARRIVED"},
            event_id="evt_fixed_001",
            task_id="nav_1",
            status="succeeded",
        )
        normalized, is_new = await bus.publish(evt)
        assert is_new is True
        assert normalized["event_id"] == "evt_fixed_001"
        assert "+08:00" in normalized["timestamp"]

        # Duplicate event_id must be ignored idempotently without re-broadcasting
        _, is_new_dup = await bus.publish(evt)
        assert is_new_dup is False

        assert all_q.qsize() == 1
        assert nav_q.qsize() == 1
        assert handled == ["evt_fixed_001"]
        assert len(db.list_events(event_type="nav_task_event")) == 1

        with pytest.raises(ValueError):
            await bus.publish(
                {
                    "event_type": "unknown_type",
                    "source_module": "hub",
                    "payload": {},
                }
            )
    finally:
        bus.unsubscribe(all_q)
        bus.unsubscribe(nav_q)
        db.close()
