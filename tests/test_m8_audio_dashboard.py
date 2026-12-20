"""M8.29 dashboard snapshots over an in-process ASGI app and a temporary database."""

import sys

import pytest
from fastapi.testclient import TestClient

from hub.config import HubConfig
from hub.event_bus import make_event
from modules.module_c_dashboard.backend.main import create_app


@pytest.fixture
def client(tmp_path):
    config = HubConfig(hub_db_path=tmp_path / "audio.sqlite", hub_ingest_token="local-audio-test")
    with TestClient(create_app(config, start_background_tasks=False)) as test_client:
        yield test_client


def report(client, event_id, lang="zh", **fields):
    response = client.post(
        "/api/hub/events/dialogue",
        headers={"X-Hub-Token": "local-audio-test"},
        json={
            "event_id": event_id,
            "payload": {"lang": lang, "trigger_type": "wake_word", "total_elapsed_ms": 9000, **fields},
        },
    )
    assert response.status_code == 200
    return response.json()


def summary(client):
    response = client.get("/api/dashboard/summary")
    assert response.status_code == 200
    return response.json()


EMPTY = {
    "turns": 0, "samples": 0, "missing_or_invalid": 0, "coverage_pct": None,
    "mean_ms": None, "p95_ms": None, "within_2s": 0,
    "within_2s_pct": None, "within_2s_all_turns_pct": None,
}


def test_empty_and_non_wake_events_leave_all_five_groups_unmeasured(client):
    expected = {"overall": EMPTY, "by_lang": {lang: EMPTY for lang in ("zh", "en", "ja", "ko")}}
    assert summary(client)["dialogue_stats"]["first_audio"] == expected
    for index, trigger in enumerate(("multi_turn", "proactive_vision", "asr2llm", "audio2llm", None)):
        report(client, f"non-wake-{index}", trigger_type=trigger, wakeup_to_first_audio_ms=index)
    result = summary(client)
    assert result["dialogue_stats"]["first_audio"] == expected
    assert result["dialogue_stats"]["by_lang"]["zh"] == 5
    assert result["kpis"]["avg_response_ms"] == 2


def test_missing_first_audio_keeps_turns_without_falling_back_to_duration_or_text(client):
    report(client, "missing", first_text_ms=100, playback_started_ms=400)
    report(client, "null", wakeup_to_first_audio_ms=None)
    result = summary(client)
    audio = result["dialogue_stats"]["first_audio"]
    assert audio["overall"] == audio["by_lang"]["zh"] == {
        **EMPTY, "turns": 2, "missing_or_invalid": 2, "coverage_pct": 0, "within_2s_all_turns_pct": 0,
    }
    assert audio["by_lang"]["en"] == EMPTY
    assert result["kpis"]["avg_response_ms"] is None


def test_four_languages_and_both_denominators_match_http_and_socket(client):
    report(client, "zh-0", wakeup_to_first_audio_ms=0)
    assert report(client, "zh-0", wakeup_to_first_audio_ms=0)["deduplicated"] is True
    report(client, "zh-edge", wakeup_to_first_audio_ms=2000)
    report(client, "zh-missing")
    report(client, "en-late", "en", wakeup_to_first_audio_ms=2000.76)
    report(client, "ja-missing", "ja", wakeup_to_first_audio_ms=None)
    report(client, "ko", "ko", wakeup_to_first_audio_ms=1000)
    report(client, "other", "ja", trigger_type="asr2llm", wakeup_to_first_audio_ms=300)
    result = summary(client)
    audio = result["dialogue_stats"]["first_audio"]
    assert result["kpis"]["avg_response_ms"] == 1060.2
    assert result["kpis"]["total_dialogue_turns"] == 7
    assert audio["overall"] == {
        "turns": 6, "samples": 4, "missing_or_invalid": 2, "coverage_pct": 66.67,
        "mean_ms": 1250.19, "p95_ms": 2000.76, "within_2s": 3,
        "within_2s_pct": 75, "within_2s_all_turns_pct": 50,
    }
    assert audio["by_lang"]["zh"] == {
        "turns": 3, "samples": 2, "missing_or_invalid": 1, "coverage_pct": 66.67,
        "mean_ms": 1000, "p95_ms": 2000, "within_2s": 2,
        "within_2s_pct": 100, "within_2s_all_turns_pct": 66.67,
    }
    assert audio["by_lang"]["en"]["within_2s_pct"] == 0
    assert audio["by_lang"]["ja"]["within_2s_pct"] is None
    assert audio["by_lang"]["ko"]["p95_ms"] == 1000
    with client.websocket_connect("/ws/dashboard") as socket:
        initial = socket.receive_json()
        assert initial["type"] == "dashboard.snapshot"
        assert initial["data"]["dialogue_stats"]["first_audio"] == audio
        socket.send_text("refresh")
        assert socket.receive_json()["data"]["dialogue_stats"]["first_audio"] == audio


def test_p95_uses_nearest_rank_of_valid_values_even_with_invalid_legacy_rows(client):
    for value in [*range(20, 0, -1), "invalid", -2, float("inf"), float("-inf")]:
        client.app.state.db.insert_dialogue_metric(make_event(
            "dialogue_turn_metrics", "module_d",
            {"lang": "ko", "trigger_type": "wake_word", "wakeup_to_first_audio_ms": value},
        ))
    result = summary(client)
    assert result["kpis"]["avg_response_ms"] == 10.5
    audio = result["dialogue_stats"]["first_audio"]
    assert audio["overall"] == audio["by_lang"]["ko"] == {
        "turns": 24, "samples": 20, "missing_or_invalid": 4, "coverage_pct": 83.33,
        "mean_ms": 10.5, "p95_ms": 19, "within_2s": 20,
        "within_2s_pct": 100, "within_2s_all_turns_pct": 83.33,
    }


def test_finite_latencies_stay_json_serializable_when_sqlite_sum_overflows(client):
    largest = sys.float_info.max
    report(client, "large-first", wakeup_to_first_audio_ms=largest)
    report(client, "large-second", wakeup_to_first_audio_ms=largest)
    result = summary(client)
    audio = result["dialogue_stats"]["first_audio"]["overall"]
    assert result["kpis"]["avg_response_ms"] == audio["mean_ms"] == audio["p95_ms"] == largest
    assert audio["samples"] == 2
    assert audio["within_2s"] == 0
