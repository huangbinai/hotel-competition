"""Verify the offline reporting CLI using synthetic local evidence only."""

import csv
import json
import socket
from pathlib import Path

import pytest

from deploy.scripts import competition_report as report


def _write_json(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    return str(path)


def _nav(task, status, poi="front_desk", source="module_a", **extra):
    return {"event_type": "nav_task_event", "source_module": source, "task_id": task,
            "payload": {"nav_status": status, "poi_id": poi, **extra}}


def test_default_runs_real_d_rules_with_no_network_or_dataset_changes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(socket.socket, "connect", lambda *_: pytest.fail("network access"))
    monkeypatch.setattr(report.tempfile, "tempdir", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    before = report.DATASET.read_bytes()
    assert report.main([]) == 0
    md, js, template = map(Path, capsys.readouterr().out.splitlines())
    assert all(p.is_absolute() and p.is_relative_to(tmp_path) for p in (md, js, template))
    assert report.DATASET.read_bytes() == before
    doc = json.loads(js.read_text("utf-8"))
    dataset = doc["dataset"]
    assert dataset["scores"]["untested"] == 120
    assert dataset["scores"]["graded_accuracy_pct"] is None
    assert {k: group["total"] for k, group in dataset["languages"].items()} == {
        "zh": 105, "en": 5, "ja": 5, "ko": 5,
    }
    assert sum(group["total"] for group in dataset["categories"].values()) == 120
    # All 6 nav_intent baseline cases + 3 multilingual ACTION:goto cases (EVAL-118..120) dispatch in 1 turn.
    assert dataset["guide_rules"] == {"total": 6, "correct_hints": 6, "correct_requests": 6, "other_requests": 3}
    assert [r["id"] for r in dataset["cases"] if "expected" in r] == [
        "EVAL-096", "EVAL-097", "EVAL-111", "EVAL-112", "EVAL-113", "EVAL-114",
    ]
    confirmation = dataset["confirmation"]
    assert confirmation["total"] == 6
    assert all(confirmation[k] == 6 for k in report.CONFIRM_CHECKS)
    assert [(r["id"], r["expected"]) for r in confirmation["cases"]] == [
        (r["id"], r["expected"]) for r in dataset["cases"] if "expected" in r
    ]
    assert all(r[k] is True for r in confirmation["cases"] for k in report.CONFIRM_CHECKS)
    assert "| 合计 | 6/6 | 6/6 | 6/6 | 6/6 |" in md.read_text("utf-8")
    assert doc["field_hours"] is None and not doc["field_accepted"]
    for key in ("simulation", "field"):
        assert doc[key]["first_audio"]["mean_ms"] is None
        assert doc[key]["navigation"]["completion_pct"] is None
    assert "6/6" in md.read_text("utf-8")
    with template.open(encoding="utf-8-sig") as stream:
        assert len(list(csv.DictReader(stream))) == 120
    assert report.evaluate(template)["scores"] == dataset["scores"]


def test_confirmation_rejects_duplicate_or_misdirected_requests(monkeypatch):
    original = report.Capture.push_nav_request

    def faulty_request(self, event):
        if event["payload"].get("dispatch_requested"):
            if event["payload"]["poi_id"] == "welcome_origin":
                original(self, event)
            if event["payload"]["poi_id"] == "restroom":
                event["payload"]["poi_id"] = "front_desk"
        return original(self, event)

    monkeypatch.setattr(report.Capture, "push_nav_request", faulty_request)
    dataset = report.evaluate(None)
    assert dataset["confirmation"]["confirmed"] == 0
    assert dataset["confirmation"]["prompt_only"] == 5
    assert {r["id"] for r in dataset["confirmation"]["cases"] if not r["prompt_only"]} == {"EVAL-097"}
    assert dataset["guide_rules"]["correct_requests"] == 5
    assert dataset["scores"]["untested"] == 120


def test_confirmation_needs_a_real_prompt_and_distinct_turns(monkeypatch):
    sessions = set()

    def simulated_turn(logger, capture, session, number, text):
        event = {"event_id": "first", "payload": {"poi_id": "front_desk", "dispatch_requested": False}}
        if number == 1:
            assert session not in sessions
            sessions.add(session)
            return ("" if session.endswith("cancel_blocked") else "请确认去前台"), [event]
        assert session in sessions and number == 2
        if text in {"确认去前台", "我想问一下"}:
            event["payload"]["dispatch_requested"] = True
            return "", [event]
        return "", []

    monkeypatch.setattr(report, "run_turn", simulated_turn)
    result = report.check_confirmation(None, None, "原题", "EVAL-096", "front_desk", "前台")
    assert len(sessions) == 4
    # Reusing the first event ID, moving on "好的", and a missing prompt must all fail.
    assert all(result[key] is False for key in report.CONFIRM_CHECKS)


def test_series_only_emits_counts_and_checked_flags(tmp_path):
    secret = "private-raw-map-identifier"
    obj = {
        "schema": "hotel.robot-readiness.v1", "source": "offline", "evidence": "status",
        "software_ok": True, "field_accepted": True, "status_scope": "map-tf", "diagnostics": [secret],
        "series": {
            "samples": 20, "valid": 20, "complete": True, "position_usable": True,
            "telemetry_complete": True, "layout_match": True, "bindings_complete": None,
            "map_id": secret, "position": {"label": secret},
        },
    }
    path = tmp_path / "readonly.json"
    out = tmp_path / "out"
    assert report.main(["--readonly", _write_json(path, obj), "--out-dir", str(out)]) == 0
    assert all(secret not in p.read_text("utf-8") for p in out.iterdir())
    doc = json.loads((out / "competition_report.json").read_text("utf-8"))
    readonly = doc["readonly"]
    assert not readonly["field_accepted"] and not doc["field_accepted"]
    assert readonly["series"] == {
        "samples": 20, "valid": 20, "complete": True, "position_usable": True,
        "telemetry_complete": None, "layout_match": True, "bindings_complete": None,
    }
    assert doc["field_hours"] is None and doc["field"]["navigation"]["tasks"] == 0
    md = (out / "competition_report.md").read_text("utf-8")
    assert "连续帧离线回放（map-tf）共 20 帧，单帧有效 20 帧" in md
    assert "完整遥测齐备　—" in md and "11 点绑定齐备　—" in md
    obj["status_scope"] = secret
    obj["series"].update(valid=True, samples=13812345678, layout_match=secret, position_usable=1)
    _write_json(path, obj)
    invalid = report.read_only_summary(path)
    assert invalid["status_scope"] is None
    assert all(value is None for value in invalid["series"].values())


@pytest.mark.parametrize(("scope", "extra"), [
    ("full", {"telemetry_complete": False}),
    ("map-only", {}),
    ("map-tf", {"bindings_complete": False}),
    ("map-tf", {"layout_match": False}),
    ("full", {"samples": 19, "valid": 19}),
])
def test_inconsistent_series_cannot_claim_complete_window(tmp_path, scope, extra):
    path = tmp_path / "readonly.json"
    _write_json(path, {
        "schema": "hotel.robot-readiness.v1", "source": "offline", "evidence": "status",
        "status_scope": scope, "series": {"samples": 20, "valid": 20, "complete": True,
                                          "position_usable": True, "telemetry_complete": True, **extra},
    })
    assert report.read_only_summary(path)["series"]["complete"] is None


def test_grades_are_separate_from_latency_and_reports_omit_free_text(tmp_path, capsys):
    secret = "禁止输出13812345678"
    grades = tmp_path / "scored.csv"
    grades.write_text(
        f"ID,已作答(Y/N),实际回复(填),响应耗时ms(填),是否通过(P/F)\n"
        f"EVAL-001,Y,{secret},1500,P\nEVAL-002,,{secret},3100,\n"
        "EVAL-003,Y,,,\nEVAL-004,,,,F\n", encoding="utf-8-sig",
    )
    sim = _write_json(tmp_path / "sim.json", {"source": "simulation", "items": [
        {"event_type": "dialogue_turn_metrics", "payload": {"wakeup_to_first_audio_ms": 120, "text": secret}},
        _nav(secret, "STARTED", auto_return_origin=False), _nav(secret, "ARRIVED"),
    ]})
    field = tmp_path / "field.jsonl"
    records = [
        {"event": "dialogue_turn_metrics", "event_id": str(i), "wakeup_to_first_audio_ms": ms}
        for i, ms in enumerate([None, -1, False, "123", 0, 2000, 2500])
    ]
    records.extend([records[-1], {"event": "dialogue_turn_metrics", "total_elapsed_ms": 200}])
    field.write_text("\n".join(map(json.dumps, records)), encoding="utf-8")
    inventory = _write_json(tmp_path / "inventory.json", {
        "schema": "hotel.robot-readiness.v1", "source": "offline", "evidence": "fieldcheck",
        "software_ok": True, "map_match": True, "basic_complete": False, "blockers": [secret],
    })
    out = tmp_path / "reports"
    assert report.main(["--grades", str(grades), "--simulation", sim, "--field", str(field),
                        "--readonly", inventory, "--field-hours", "1.5", "--out-dir", str(out)]) == 0
    assert secret not in capsys.readouterr().out
    assert all(secret not in p.read_text("utf-8") for p in out.iterdir())
    data = json.loads((out / "competition_report.json").read_text("utf-8"))
    assert data["dataset"]["scores"] == {
        "total": 120, "pass": 1, "fail": 1, "untested": 116, "review": 2,
        "graded_accuracy_pct": 50, "full_accuracy_pct": None,
    }
    assert data["simulation"]["first_audio"]["mean_ms"] == 120
    assert data["field"]["first_audio"] == {
        "samples": 3, "missing_or_invalid": 5, "mean_ms": 1500, "p95_ms": 2500, "within_2s_pct": 66.67,
    }
    assert data["field_hours"] == 1.5
    assert data["readonly"]["software_ok"] and not data["readonly"]["field_accepted"]
    assert data["field"]["navigation"]["tasks"] == 0
    assert report.first_audio([float("nan"), float("inf"), True, -1])["p95_ms"] is None
    assert report.first_audio(list(range(1, 21)))["p95_ms"] == 19


def test_task_outcomes_require_destination_and_return_receipts(tmp_path):
    events = [
        _nav("hint", "STARTED", source="module_d", dispatch_requested=True),
        _nav(None, "ARRIVED"),
        _nav("return", "STARTED", auto_return_origin=True),
        _nav("return", "ARRIVED"), _nav("return", "ARRIVED"), _nav("return", "ARRIVED", "welcome_origin"),
        _nav("stop", "STARTED", auto_return_origin=True),
        _nav("stop", "ARRIVED"), _nav("stop", "CANCELLED"), _nav("stop", "ARRIVED", "welcome_origin"),
        _nav("fail", "FAILED", source="hub"),
        _nav("partial", "STARTED", auto_return_origin=True), _nav("partial", "ARRIVED"),
        _nav("mismatch", "STARTED", auto_return_origin=True),
        _nav("mismatch", "ARRIVED", "restroom"), _nav("mismatch", "ARRIVED", "welcome_origin"),
        _nav("single", "STARTED", auto_return_origin=False), _nav("single", "ARRIVED"),
        _nav("orphan", "ARRIVED", "welcome_origin"),
    ]
    path = tmp_path / "events.json"
    _write_json(path, {"items": events[::-1]})  # Hub's event endpoint returns newest first.
    result = report.evidence(path, "field")
    assert result["excluded_nav_events"] == 1
    assert result["navigation"] == {
        "tasks": 7, "destination_arrived": 4, "return_required": 4, "round_trip_completed": 1,
        "completed": 2, "cancelled": 1, "failed": 1, "incomplete": 3, "destination_pct": 57.14,
        "completion_pct": 28.57, "round_trip_pct": 25.0,
    }


def test_late_and_reversed_arrivals_cannot_prove_a_return(tmp_path):
    path = tmp_path / "journeys.json"
    _write_json(path, [
        _nav("out-of-order", "STARTED", auto_return_origin=True),
        _nav("out-of-order", "ARRIVED", "welcome_origin"), _nav("out-of-order", "ARRIVED"),
        _nav("aborted", "STARTED", auto_return_origin=False),
        _nav("aborted", "CANCELLED"), _nav("aborted", "ARRIVED"),
    ])
    nav = report.evidence(path, "field")["navigation"]
    assert nav["destination_arrived"] == 1
    assert nav["round_trip_completed"] == nav["completed"] == 0
    assert nav["incomplete"] == nav["cancelled"] == 1


@pytest.mark.parametrize("body", ["EVAL-001,P\nEVAL-001,F", "EVAL-000,P", "EVAL-001,OK"])
def test_reject_duplicate_unknown_and_invalid_grades(tmp_path, body):
    path = tmp_path / "grades.csv"
    path.write_text(f"ID,{report.GRADE}\n{body}\n", encoding="utf-8")
    with pytest.raises(ValueError):
        report.read_grades(path, {"EVAL-001"})


def test_reject_mixed_sources_and_preserve_existing_outputs(tmp_path):
    path = _write_json(tmp_path / "sim.json", {"source": "simulation", "events": []})
    previous = tmp_path / "competition_report.md"
    previous.write_text("previous", encoding="utf-8")
    for args in (["--field", path], ["--field", path, "--simulation", path], ["--out-dir", str(tmp_path)],
                 ["--field-hours", "nan"], ["--field", "https://example.invalid/events"]):
        with pytest.raises(SystemExit, match="2"):
            report.main(args)
    assert previous.read_text("utf-8") == "previous"
