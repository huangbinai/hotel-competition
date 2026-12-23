"""Offline tests for pure-cloud CAG hotel QA preparation and validation."""

import csv
import json
from pathlib import Path
import socket
import subprocess
import sys
import urllib.request

import pytest

from deploy.scripts import hotel_qa as qa


SECRET = "fixture-only-sensitive-reply"


def write_csv(path, fields, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    return str(path)


def run(out, capsys, *args):
    assert qa.main(["--json", "--out-dir", str(out), *args]) == 0
    result = capsys.readouterr()
    assert not result.err and SECRET not in result.out
    summary = json.loads(result.out)
    assert Path(summary.pop("out_dir")) == out
    saved = json.loads((out / "qa_report.json").read_text(encoding="utf-8"))
    assert summary == {k: v for k, v in saved.items() if k != "cases"}
    assert not saved["field_accepted"] and saved["first_audio_ms"] is None
    assert all(SECRET not in path.read_text(encoding="utf-8-sig") for path in out.iterdir())
    return saved


def test_inline_cag_prepare_is_offline_deterministic_and_redacted(tmp_path, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected network or subprocess")

    for obj, name in ((socket, "getaddrinfo"), (socket, "socket"), (urllib.request, "urlopen"),
                      (subprocess, "Popen")):
        monkeypatch.setattr(obj, name, forbidden)
    monkeypatch.chdir(tmp_path)
    before = qa.report.DATASET.read_bytes()
    one, two = tmp_path / "one", tmp_path / "two"
    result = run(one, capsys)
    cases = qa.load_cases()
    assert result["mode"] == "offline" and result["provider"] == "inline_context"
    assert result["knowledge"]["provider"] == "inline_context"
    assert len(result["knowledge"]["knowledge_revision_sha256"]) == 64
    assert {lang: scores["total"] for lang, scores in result["languages"].items()} == qa.LANGUAGES
    assert result["human_grades"]["untested"] == len(result["cases"]) == 120
    assert result["human_grades"]["full_accuracy_pct"] is None
    assert result["answers"]["answered"] == 0 and result["expected_routes"]["nav_intent"] == 6
    assert run(two, capsys) == result
    for path in one.iterdir():
        assert path.read_bytes() == (two / path.name).read_bytes()
        text = path.read_text(encoding="utf-8-sig")
        assert cases[0]["测试问句"] not in text and cases[0]["期望命中要点"] not in text
    assert set(qa.report.read_grades(one / "grades.csv", {r["ID"] for r in cases}).values()) == {"untested"}
    assert qa.report.DATASET.read_bytes() == before


def test_operator_answers_are_distinct_from_human_scores_and_round_trip_to_existing_report(tmp_path, capsys):
    original = run(tmp_path / "blank", capsys)
    fields, rows = qa.read_csv(tmp_path / "blank" / "answers_template.csv")
    assert len(rows) == 120 and fields == qa.TEMPLATE
    for row, grade in zip(rows, ("P", "F", "")):
        row.update({"来源": "model", qa.ANSWER: SECRET, qa.ELAPSED: "1590.4", qa.report.GRADE: grade})
    path = write_csv(tmp_path / "private.csv", fields, rows)
    out = tmp_path / "review"
    result = run(out, capsys, "--confirm-real", "--answers", path)
    assert result["knowledge"] == original["knowledge"]
    assert result["answers"] == {"source": "operator_declared_model", "answered": 3, "provenance_verified": False}
    assert result["human_grades"] == {"total": 120, "pass": 1, "fail": 1, "untested": 117, "review": 1,
                                      "graded_accuracy_pct": 50.0, "full_accuracy_pct": None}
    assert qa.report.evaluate(out / "grades.csv")["scores"] == result["human_grades"]
    assert "1590.4" not in (out / "qa_report.json").read_text(encoding="utf-8")


def test_original_copy_can_be_imported_without_exporting_content(tmp_path, capsys):
    fields, rows = qa.read_csv(qa.report.DATASET)
    for row in rows:
        row.update({qa.ANSWER: SECRET, qa.report.GRADE: "P" if row["语种"] == "zh" else "F"})
    path = write_csv(tmp_path / "original-copy.csv", fields, rows)
    result = run(tmp_path / "summary", capsys, "--confirm-real", "--answers", path)
    assert result["human_grades"]["full_accuracy_pct"] == 87.5
    assert result["answers"]["answered"] == 120


@pytest.mark.parametrize("invalid", [
    "unknown", "duplicate", "wrong_hash", "simulated", "unmarked", "no_answer", "no_answers",
    "bad_grade", "bad_time", "nan", "negative", "extra_column", "changed_question", "not_csv",
])
def test_reject_unbound_scores_bad_evidence_and_simulated_answers(tmp_path, capsys, invalid):
    run(tmp_path / "blank", capsys)
    fields, rows = qa.read_csv(tmp_path / "blank" / "answers_template.csv")
    row = rows[0]
    row.update({"来源": "model", qa.ANSWER: SECRET})
    if invalid == "unknown":
        row["ID"] = "EVAL-999"
    elif invalid == "duplicate":
        rows[1] = row
    elif invalid == "wrong_hash":
        row["题目摘要"] = "0" * 64
    elif invalid == "simulated":
        row["来源"] = "simulation"
    elif invalid == "unmarked":
        row["来源"] = ""
    elif invalid in ("no_answer", "no_answers"):
        row.update({"来源": "", qa.ANSWER: "", qa.report.GRADE: "P" if invalid == "no_answer" else ""})
    elif invalid == "bad_grade":
        row[qa.report.GRADE] = "Y"
    elif invalid in ("bad_time", "nan", "negative"):
        row[qa.ELAPSED] = {"bad_time": SECRET, "nan": "NaN", "negative": "-1"}[invalid]
    elif invalid == "extra_column":
        fields.append(SECRET)
    elif invalid == "changed_question":
        fields, rows = qa.read_csv(qa.report.DATASET)
        rows[0].update({"测试问句": "different", qa.ANSWER: SECRET})
    path = write_csv(tmp_path / ("input.json" if invalid == "not_csv" else "input.csv"), fields, rows)
    out = tmp_path / "out"
    assert qa.main(["--answers", path, "--confirm-real", "--out-dir", str(out)]) == 1
    log = capsys.readouterr()
    assert not log.out and SECRET not in log.err and not out.exists()


@pytest.mark.parametrize("args", [
    ["--confirm-real"], ["--answers", "private.csv"], ["--scope", "https://example.invalid/info.json"],
    ["--out-dir", "../escape"], ["--token", SECRET],
])
def test_cli_rejects_remote_paths_incomplete_declarations_and_secrets(args, capsys):
    with pytest.raises(SystemExit) as error:
        qa.main(args)
    assert error.value.code == 2 and SECRET not in capsys.readouterr().err


def test_no_overwrite_no_private_output_in_repo_and_detect_bad_kb(tmp_path, capsys):
    out = tmp_path / "original"
    run(out, capsys)
    before = {p: p.read_bytes() for p in out.iterdir()}
    assert qa.main(["--out-dir", str(out)]) == 1
    assert before == {p: p.read_bytes() for p in out.iterdir()}
    assert qa.main(["--out-dir", str(qa.ROOT / "runtime" / "qa-not-created")]) == 1
    crlf_kb = tmp_path / "bad_kb.md"
    crlf_kb.write_bytes(b"# title\r\nbody\n")
    with pytest.raises(qa.InvalidEvidence):
        qa.inspect_inline_kb(crlf_kb)


def test_script_is_callable_from_another_directory(tmp_path):
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", str(Path(qa.__file__).absolute()),
                           "--json", "--out-dir", str(tmp_path / "out")],
                          cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=20, check=True)
    assert not proc.stderr and json.loads(proc.stdout)["human_grades"]["untested"] == 120
