"""Synthetic clock offsets only. No acoustic capture, model, network or robot."""

import json
from pathlib import Path
import socket

import pytest

from deploy.scripts import audio_evidence as audio, competition_report as report


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected network access")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


def row(turn, delay=1500, *, lang="zh", wake=None):
    start = turn * 5000 if wake is None else wake
    return {"turn": turn, "lang": lang, "trigger_type": "wake_word", "wake_ms": start,
            "first": {"turn": turn, "window": 12, "clock": 7, "kind": "acoustic", "at_ms": start + delay}}


def window(*rows, total=None):
    return {"source": "field_declaration", "window": 12, "clock": 7, "duration_ms": 500000,
            "declared_turns": len(rows) if total is None else total, "turns": list(rows)}


def store(tmp_path, data):
    path = tmp_path / "private-source.json"
    path.write_text(json.dumps(data), encoding="utf-8-sig")
    return str(path)


def test_default_is_blank_and_reusing_template_cannot_pass(capsys, tmp_path):
    assert audio.main(["--json"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "not_sampled" and result["source"] == "none"
    assert result["first_audio"]["samples"] == 0
    assert all(result["first_audio"][k] is None for k in
               ("coverage_pct", "mean_ms", "p95_ms", "within_2s_pct", "within_2s_all_turns_pct"))
    assert audio.main(["--template"]) == 0
    blank = json.loads(capsys.readouterr().out)
    assert blank == result["template"] and blank["source"] == "blank"
    assert blank["turns"][0]["first"]["at_ms"] is None
    with pytest.raises(SystemExit) as exc:
        audio.main(["--input", store(tmp_path, blank)])
    assert exc.value.code == 2 and not list(tmp_path.glob("*.wav"))


def test_cli_two_second_boundary_is_inclusive_and_never_signs_off(capsys, tmp_path):
    original = window(row(1, 0), row(2, 2000, lang="en"), row(3, 1999, lang="ja"), row(4, 500, lang="ko"))
    path = store(tmp_path, original)
    assert audio.main(["--input", path, "--json"]) == 0
    text = capsys.readouterr().out
    assert "private-source" not in text and "at_ms" not in text and "wake_ms" not in text
    result = json.loads(text)
    assert result["status"] == "complete" and result["source"] == "field_declaration"
    assert result["source_verified"] is result["field_accepted"] is False
    assert result["first_audio"]["within_2s"] == 4 and result["first_audio"]["coverage_pct"] == 100
    assert all(group["samples"] == 1 for group in result["languages"].values())
    assert len(result["languages"]) == 4
    assert json.loads(Path(path).read_text("utf-8-sig")) == original
    assert len(list(tmp_path.iterdir())) == 1
    original["turns"][1]["first"]["at_ms"] += 1
    assert audio.main(["--input", store(tmp_path, original)]) == 1
    assert "有效样本中 ≤2 秒占 75.0%" in capsys.readouterr().out


def test_valid_subset_statistics_match_competition_report_and_keep_full_denominator():
    rows = [row(index + 1, index * 110) for index in range(20)]
    rows[1]["first"] = None
    rows[2]["first"]["kind"] = "first_text"
    result = audio.review(window(*rows, total=21))
    values = [None if index in (1, 2, 20) else index * 110 for index in range(21)]
    summary = result["first_audio"]
    assert all(summary[k] == value for k, value in report.first_audio(values).items())
    assert summary["samples"] == 18 and summary["missing_or_invalid"] == 3 and summary["turns"] == 21
    assert summary["coverage_pct"] == 85.71 and summary["within_2s_pct"] == 94.44
    assert summary["within_2s_all_turns_pct"] == 80.95 and summary["over_2s"] == 1
    assert result["excluded"] == {"missing_audio": 1, "not_acoustic": 1, "missing_row": 1}
    assert result["unassigned_turns"] == 1 and result["languages"]["zh"]["turns"] == 20


@pytest.mark.parametrize("field,value,issue", [
    ("window", 13, "mismatch"), ("turn", 2, "mismatch"), ("clock", 8, "mismatch"),
    ("clock", None, "mismatch"), ("kind", "first_text", "not_acoustic"),
    ("kind", "tts_ack", "not_acoustic"), ("kind", "playback_started", "not_acoustic"),
    ("kind", "total_elapsed", "not_acoustic"), ("at_ms", 4999, "invalid_time"),
    ("at_ms", 500001, "invalid_time"), ("at_ms", None, "missing_audio"),
    ("wake_ms", None, "missing_wake"), ("trigger_type", "multi_turn", "not_wakeup"),
])
def test_unrelated_or_missing_records_never_enter_the_mean(field, value, issue):
    data = row(1)
    target = data if field in ("wake_ms", "trigger_type") else data["first"]
    target[field] = value
    result = audio.review(window(data))
    assert result["excluded"] == {issue: 1} and result["status"] == "incomplete"
    summary = result["first_audio"]
    assert summary["samples"] == 0 and summary["missing_or_invalid"] == 1 and summary["coverage_pct"] == 0
    assert summary["within_2s_pct"] is summary["p95_ms"] is summary["mean_ms"] is None
    assert summary["within_2s_all_turns_pct"] == 0


def test_conflicting_evidence_cannot_be_fixed_by_reordering_or_cherry_picking_a_fast_result():
    fast, slow, other = row(1, 600), row(1, 2001), row(2, 1700)
    result = audio.review(window(fast, slow, slow, other, other, total=2))
    assert result == audio.review(window(other, other, slow, fast, slow, total=2))
    assert result["duplicate_rows"] == 2 and result["excluded"] == {"conflict": 1}
    assert result["first_audio"]["turns"] == 2 and result["first_audio"]["mean_ms"] == 1700
    assert result["first_audio"]["coverage_pct"] == result["first_audio"]["within_2s_all_turns_pct"] == 50
    assert result["first_audio"]["within_2s_pct"] == 100


@pytest.mark.parametrize("duplicate", ["wake", "first", "both"])
def test_reused_timestamps_do_not_inflate_coverage(duplicate):
    a, b = row(1, 7000), row(2)
    if duplicate in ("wake", "both"):
        b["wake_ms"] = a["wake_ms"]
    if duplicate in ("first", "both"):
        b["first"]["at_ms"] = a["first"]["at_ms"]
    result = audio.review(window(a, b))
    assert result["excluded"] == {"reused_marker": 2} and result["first_audio"]["samples"] == 0


def test_next_wake_bounds_previous_turn_even_when_next_response_was_not_measured():
    missing = row(2)
    missing["first"] = None
    result = audio.review(window(missing, row(1, 5000)))
    assert result["excluded"] == {"overlap": 1, "missing_audio": 1}
    assert result["first_audio"]["samples"] == 0


@pytest.mark.parametrize("change", [
    lambda d: d.update(source="simulation"),
    lambda d: d.update(declared_turns=True),
    lambda d: d.update(clock=0),
    lambda d: d.update(duration_ms=1_800_000_000_000),
    lambda d: d.update(raw="private-source"),
    lambda d: d["turns"][0].update(lang="private-source"),
    lambda d: d["turns"][0].update(wake_ms=-1),
    lambda d: d["turns"][0].update(turn=2),
    lambda d: d["turns"][0]["first"].update(at_ms=True),
    lambda d: d["turns"][0]["first"].update(at_ms=float("nan")),
    lambda d: d["turns"][0]["first"].update(at_ms=float("inf")),
    lambda d: d["turns"][0]["first"].update(text="private-source"),
    lambda d: d["turns"][0]["first"].update(kind="private-source"),
])
def test_bad_input_is_rejected_without_echoing_paths_or_content(change, tmp_path, capsys):
    data = window(row(1))
    change(data)
    with pytest.raises(SystemExit) as exc:
        audio.main(["--input", store(tmp_path, data), "--json"])
    assert exc.value.code == 2
    out = capsys.readouterr()
    assert not out.out and "private-source" not in out.err and str(tmp_path) not in out.err


def test_rejects_duplicates_and_local_path_misuse_without_reading_non_json(tmp_path, monkeypatch, capsys):
    file = tmp_path / "private-source.json"
    file.write_text(json.dumps(window(row(1))).replace('"clock": 7', '"clock": 9, "clock": 7'), encoding="utf-8")
    with pytest.raises(SystemExit):
        audio.main(["--input", str(file)])
    monkeypatch.setattr(Path, "open", lambda *a, **kw: pytest.fail("unexpected read"))
    for path in ("https://example.invalid/private-source.json", r"\\remote\private-source.json",
                 str(file.with_suffix(".wav")), str(report.ROOT / "contracts/events.schema.json")):
        with pytest.raises(SystemExit) as exc:
            audio.main(["--input", path])
        assert exc.value.code == 2
    assert "private-source" not in capsys.readouterr().err


def test_language_and_trigger_enums_match_current_contract():
    schema = json.loads((report.ROOT / "contracts/events.schema.json").read_text(encoding="utf-8"))
    fields = schema["$defs"]["dialogue_turn_metrics"]["properties"]
    assert set(audio.WAKE_KINDS) == set(fields["trigger_type"]["enum"])
    assert set(report.LANGS) == set(fields["lang"]["enum"])
