"""Offline tests for pure-cloud CAG 120-question evaluation window verification."""

import csv
import json
from pathlib import Path
import socket
import subprocess
import sys

import pytest

from deploy.scripts import hotel_qa as qa, qa_window as window


PRIVATE = "private-fixture-only"


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected network call")

    monkeypatch.setattr(socket, "getaddrinfo", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)


def store(path, value):
    path.write_text(json.dumps(value), encoding="utf-8-sig")
    return str(path)


def invoke(capsys, args, code=0):
    assert window.main(args) == code
    output = capsys.readouterr()
    assert not output.err and PRIVATE not in output.out
    return json.loads(output.out)


@pytest.fixture
def batch(capsys):
    data = invoke(capsys, ["--template"])
    data.update(source="field_declaration", window_id=4, model_revision_sha256=qa.digest(PRIVATE + "model"))
    for i, row in enumerate(data["records"]):
        row.update(window_id=4, answer_sha256=qa.digest(PRIVATE + row["id"]), grade="pass" if i < 108 else "fail")
    return data


def test_default_unmeasured_and_template_has_no_question_text(capsys, tmp_path):
    result = invoke(capsys, ["--json"], 1)
    assert result["status"] == "not_sampled" and result["provider"] == "inline_context"
    assert result["callback"] == "audio2llm"
    assert result["answered"] == 0 and result["scores"]["untested"] == 120
    assert result["scores"]["full_accuracy_pct"] is result["project_target_met"] is None
    assert {lang: group["total"] for lang, group in result["languages"].items()} == qa.LANGUAGES
    assert not any(result[k] for k in ("provenance_verified", "field_accepted"))
    blank = invoke(capsys, ["--template"])
    assert blank["source"] == "blank" and blank["provider"] == "inline_context"
    assert blank["callback"] == "audio2llm" and len(blank["records"]) == 120
    assert blank["dataset_sha256"] == result["dataset_sha256"]
    assert blank["knowledge_revision_sha256"] == result["knowledge_revision_sha256"]
    case = qa.load_cases()[0]
    assert case["测试问句"] not in json.dumps(blank, ensure_ascii=False)
    assert case["期望命中要点"] not in json.dumps(blank, ensure_ascii=False)
    assert blank["records"][0]["question_sha256"] == case["题目摘要"]
    assert window.main(["--input", store(tmp_path / "blank.json", blank)]) == 2
    assert not capsys.readouterr().out


def test_partial_keeps_denominator_lists_gaps_and_does_not_export(tmp_path, capsys, batch):
    rows = batch["records"][:6]
    rows[0].update(grade="untested", window_id=None, answer_sha256=None)
    rows[1].update(grade="no_response", answer_sha256=None)
    rows[2]["grade"] = "review"
    rows[3]["grade"] = "fail"
    batch["records"] = list(reversed(rows))
    args = ["--input", store(tmp_path / "window.json", batch)]
    result = invoke(capsys, [*args, "--json"], 1)
    assert result["scores"] == {"total": 120, "untested": 116, "review": 1, "pass": 2, "fail": 1,
                                "graded_accuracy_pct": 66.67, "full_accuracy_pct": None}
    assert result["answered"] == 4 and result["project_target_met"] is None
    assert result["gap_ids"] == {"missing": [f"EVAL-{i:03d}" for i in range(7, 121)], "untested": ["EVAL-001"],
                                  "no_response": ["EVAL-002"], "review": ["EVAL-003"], "fail": ["EVAL-004"]}
    assert not result["report_exportable"] and result["status"] == "incomplete"
    assert window.main([*args, "--grades"]) == 2
    assert not capsys.readouterr().out


@pytest.mark.parametrize("correct,code", [(108, 0), (107, 1)])
def test_full_report_matches_competition_and_does_not_claim_acceptance(tmp_path, capsys, batch, correct, code):
    if correct == 107:
        batch["records"][107]["grade"] = "fail"
    args = ["--input", store(tmp_path / "window.json", batch)]
    result = invoke(capsys, [*args, "--json"], code)
    assert result["status"] == "complete" and result["project_target_met"] is (correct == 108)
    assert result["scores"]["full_accuracy_pct"] == round(100 * correct / 120, 2)
    assert not any(result[k] for k in ("provenance_verified", "field_accepted"))
    assert all(group["full_accuracy_pct"] is not None for group in result["languages"].values())
    assert all(value not in json.dumps(result) for value in (batch["model_revision_sha256"],
               batch["records"][0]["answer_sha256"]))
    assert window.main([*args, "--grades"]) == 0
    text = capsys.readouterr().out
    rows = list(csv.DictReader(text.splitlines()))
    assert len(rows) == 120 and rows[0]["ID"] == "EVAL-001"
    assert set(rows[0]) == {"ID", "语种", qa.report.ANSWERED, qa.report.GRADE}
    path = tmp_path / "grades.csv"
    path.write_text(text, encoding="utf-8")
    grades = qa.report.read_grades(path, {r["id"] for r in batch["records"]})
    assert qa.report.score_counts([{"grade": grade} for grade in grades.values()]) == result["scores"]


@pytest.mark.parametrize("field,value", [
    ("source", "simulation"), ("window_id", True), ("window_id", 0), ("dataset_sha256", qa.digest("old")),
    ("provider", "ragflow_local"), ("callback", "legacy"), ("model_revision_sha256", None),
    ("knowledge_revision_sha256", "0" * 64), ("extra", PRIVATE), ("records", [None]),
    ("row.id", "EVAL-002"), ("row.id", "=1+1"), ("row.lang", "ko"), ("row.window_id", 8),
    ("row.window_id", 4.0), ("row.question_sha256", qa.digest("old")), ("row.grade", "untested"),
    ("row.grade", "no_response"), ("row.grade", True), ("row.answer_sha256", None),
    ("row.answer_sha256", qa.digest("")), ("row.answer", PRIVATE), ("row.answer_sha256", PRIVATE),
])
def test_invalid_record_cannot_export_or_echo(tmp_path, capsys, batch, field, value):
    target = batch["records"][0] if field.startswith("row.") else batch
    target[field.removeprefix("row.")] = value
    assert window.main(["--input", store(tmp_path / f"{PRIVATE}.json", batch), "--grades"]) == 2
    log = capsys.readouterr()
    assert not log.out and PRIVATE not in log.err


def test_asr_scores_are_tracked_separately_from_answer_grades(tmp_path, capsys, batch):
    batch["records"] = batch["records"][:4]
    for row, status in zip(batch["records"], ["correct", "corrected", "wrong", "no_result"]):
        row["asr_grade"] = status
    batch["records"][-1].update(answer_sha256=None, grade="no_response")
    path = store(tmp_path / "window.json", batch)
    result = invoke(capsys, ["--input", path, "--json"], 1)
    asr = result["asr"]
    assert asr["overall"]["platform_correct_pct"] == 25 and asr["overall"]["after_correction_pct"] == 50
    assert asr["overall"]["untested"] == 116 and result["scores"]["pass"] == 3
    assert asr["by_lang"]["zh"]["measured"] == 4 and asr["by_lang"]["ja"]["platform_correct_pct"] is None
    assert result["scores"]["full_accuracy_pct"] is None and result["field_accepted"] is False
    for bad in ("no_result", "unrecognized", None):
        batch["records"][0]["asr_grade"] = bad
        assert window.main(["--input", store(tmp_path / "bad.json", batch)]) == 2


@pytest.mark.parametrize("args", [["--scope", "x"], ["--callback", "invalid"], ["--grades"], ["--knowledge-sha256", "bad"],
                                  ["--template", "--input", "x"], ["--json", "--grades"], ["--unknown", PRIVATE]])
def test_bad_cli_never_echoes_values(args, capsys):
    with pytest.raises(SystemExit) as error:
        window.main(args)
    log = capsys.readouterr()
    assert error.value.code == 2 and not log.out and PRIVATE not in log.err


def test_missing_input_file_returns_2_without_echoing_path(capsys):
    assert window.main(["--input", "x"]) == 2
    log = capsys.readouterr()
    assert not log.out and PRIVATE not in log.err


def test_script_from_an_unrelated_directory_is_local_only(tmp_path):
    cmd = [sys.executable, "-B", str(Path(window.__file__).resolve()), "--json"]
    outcome = subprocess.run(cmd, cwd=tmp_path, capture_output=True, encoding="utf-8", timeout=15)
    assert outcome.returncode == 1 and not outcome.stderr
    assert json.loads(outcome.stdout)["answered"] == 0 and not list(tmp_path.iterdir())
