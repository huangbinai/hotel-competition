"""No credentials, customer knowledge, LinkSoul, sockets or model processes."""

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


def test_replay_uses_real_d_methods_without_network_credentials_or_original_answers(tmp_path, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected network, process, SDK or live transport")

    for obj, name in ((socket, "getaddrinfo"), (socket, "socket"), (urllib.request, "urlopen"),
                      (subprocess, "Popen"), (qa.retrieval.KnowledgeRetriever, "_post_json")):
        monkeypatch.setattr(obj, name, forbidden)
    for name in ("RAGFLOW_API_KEY", "RAGFLOW_BASE_URL", qa.FAQ, qa.DOC, "AGIBOT_APP_ID", "HOTEL_KB_PROVIDER"):
        monkeypatch.setenv(name, SECRET)
    monkeypatch.chdir(tmp_path)
    before = qa.report.DATASET.read_bytes()
    original = qa.retrieval.KnowledgeRetriever._retrieve_ragflow_local
    observed = []

    def capture(self, query):
        observed.append(query)
        return original(self, query)

    monkeypatch.setattr(qa.retrieval.KnowledgeRetriever, "_retrieve_ragflow_local", capture)
    one, two = tmp_path / "one", tmp_path / "two"
    result = run(one, capsys)
    cases = qa.load_cases()
    assert observed == [r["测试问句"].strip() for r in cases]
    assert result["mode"] == "offline" and result["simulation"] == {
        "source": "simulation", "cases": 120, "model_answers": 0, "grades": 0,
        "calls": {"faq": 120, "doc": 120, "rerank": 90}, "fixtures": dict.fromkeys(qa.FIXTURES, 30),
    }
    assert {lang: scores["total"] for lang, scores in result["languages"].items()} == qa.LANGUAGES
    assert result["human_grades"]["untested"] == len(result["cases"]) == 120
    assert result["human_grades"]["full_accuracy_pct"] is None
    assert result["answers"]["answered"] == 0 and result["expected_routes"]["nav_intent"] == 6
    assert result["scope"]["source"] == "synthetic" and not result["scope"]["permissions_verified"]
    assert run(two, capsys) == result
    for path in one.iterdir():
        assert path.read_bytes() == (two / path.name).read_bytes()
        text = path.read_text(encoding="utf-8-sig")
        assert cases[0]["测试问句"] not in text and cases[0]["期望命中要点"] not in text
        assert "in-memory-only" not in text and "synthetic paragraph" not in text
    assert set(qa.report.read_grades(one / "grades.csv", {r["ID"] for r in cases}).values()) == {"untested"}
    assert qa.report.DATASET.read_bytes() == before


def declaration():
    faq, doc, excluded = [qa.digest(f"private-scope-{key}") for key in ("faq", "doc", "other")]
    return {"project": "hotel-competition", "provider": "ragflow_local", "source": "declaration",
            "approved": {"faq": [faq], "doc": [doc]}, "excluded": [excluded],
            "selected": {qa.FAQ: [faq], qa.DOC: [doc]}}


def test_private_membership_is_checked_but_no_identifiers_or_credentials_are_exported(tmp_path, capsys):
    scope = declaration()
    scope["selected"][qa.DOC].append(qa.digest("second-document"))
    scope["approved"]["doc"].append(qa.digest("second-document"))
    path, out = tmp_path / "reviewed.json", tmp_path / "result"
    path.write_text(json.dumps(scope))
    result = run(out, capsys, "--scope", str(path))
    assert result["scope"]["source"] == "declaration"
    assert result["scope"]["document_count"] == 2 and not result["scope"]["permissions_verified"]
    assert all(scope["selected"][qa.FAQ][0] not in f.read_text(encoding="utf-8-sig") for f in out.iterdir())


@pytest.mark.parametrize("invalid", [
    "foreign", "mixed", "wrong_role", "overlap", "empty", "raw", "duplicate", "bridge", "secret",
    "agibot", "shared_chat", "false_declaration", "duplicate_key", "not_json",
])
def test_foreign_or_malformed_scope_fails_closed_without_echo(tmp_path, capsys, invalid):
    scope = declaration()
    if invalid == "foreign":
        scope["selected"][qa.FAQ] = [qa.digest("foreign")]
    elif invalid == "mixed":
        scope["approved"]["doc"] += scope["excluded"]
    elif invalid == "wrong_role":
        scope["selected"][qa.FAQ] = scope["approved"]["doc"]
    elif invalid == "overlap":
        scope["approved"]["doc"] += scope["approved"]["faq"]
    elif invalid == "empty":
        scope["selected"][qa.DOC] = []
    elif invalid == "raw":
        scope["approved"]["doc"] = [SECRET]
    elif invalid == "duplicate":
        scope["selected"][qa.FAQ] *= 2
    elif invalid == "bridge":
        scope["selected"]["RAGFLOW_PDF_DATASET_IDS"] = scope["selected"].pop(qa.DOC)
    elif invalid == "secret":
        scope["RAGFLOW_API_KEY"] = SECRET
    elif invalid == "agibot":
        scope["provider"] = "agibot"
    elif invalid == "shared_chat":
        scope["endpoint"] = "http://127.0.0.1:8090/chat"
    elif invalid == "false_declaration":
        scope = {**qa.example_scope(), "source": "declaration"}
    encoded = json.dumps(scope)
    if invalid == "duplicate_key":
        encoded = '{"project":"' + SECRET + '",' + encoded[1:]
    elif invalid == "not_json":
        encoded = "{invalid" + SECRET
    path, out = tmp_path / "scope.json", tmp_path / "out"
    path.write_text(encoded)
    assert qa.main(["--scope", str(path), "--out-dir", str(out)]) == 1
    logs = capsys.readouterr()
    assert not out.exists() and not logs.out and SECRET not in logs.err


def test_operator_answers_are_distinct_from_human_scores_and_round_trip_to_existing_report(tmp_path, capsys):
    original = run(tmp_path / "blank", capsys)
    fields, rows = qa.read_csv(tmp_path / "blank" / "answers_template.csv")
    assert len(rows) == 120 and fields == qa.TEMPLATE
    for row, grade in zip(rows, ("P", "F", "")):
        row.update({"来源": "model", qa.ANSWER: SECRET, qa.ELAPSED: "1590.4", qa.report.GRADE: grade})
    path = write_csv(tmp_path / "private.csv", fields, rows)
    out = tmp_path / "review"
    result = run(out, capsys, "--confirm-real", "--answers", path)
    assert result["simulation"] == original["simulation"]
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
    assert result["answers"]["answered"] == 120 and result["simulation"]["model_answers"] == 0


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
    ["--scope", "//other-host/data.json"], ["--out-dir", "../escape"], ["--token", SECRET],
])
def test_cli_rejects_remote_paths_incomplete_declarations_and_secrets(args, capsys):
    with pytest.raises(SystemExit) as error:
        qa.main(args)
    assert error.value.code == 2 and SECRET not in capsys.readouterr().err


def test_no_overwrite_no_private_output_in_repo_and_detect_protocol_drift(tmp_path, monkeypatch, capsys):
    out = tmp_path / "original"
    run(out, capsys)
    before = {p: p.read_bytes() for p in out.iterdir()}
    assert qa.main(["--out-dir", str(out)]) == 1
    assert before == {p: p.read_bytes() for p in out.iterdir()}
    assert qa.main(["--out-dir", str(qa.ROOT / "runtime" / "qa-not-created")]) == 1
    monkeypatch.setattr(qa.retrieval.KnowledgeRetriever, "_rerank_chunks", lambda self, *args: [])
    broken = tmp_path / "broken"
    assert qa.main(["--out-dir", str(broken)]) == 1 and not broken.exists()


def test_script_is_callable_from_another_directory(tmp_path):
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", str(Path(qa.__file__).absolute()),
                           "--json", "--out-dir", str(tmp_path / "out")],
                          cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", timeout=20, check=True)
    assert not proc.stderr and json.loads(proc.stdout)["human_grades"]["untested"] == 120
