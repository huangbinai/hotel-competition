"""Fixed, synthetic, offline exercise of the D text path and its failure reporting."""

import json
import logging
from pathlib import Path
import socket
import subprocess
import sys
import urllib.request

import pytest

from deploy.scripts import dialogue_rehearsal as trial


PRIVATE = "synthetic-sensitive-value"


def test_real_d_path_is_offline_isolated_and_reproducible(tmp_path, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("attempted external I/O")

    for obj, name in ((socket, "getaddrinfo"), (socket, "socket"), (urllib.request, "urlopen"),
                      (subprocess, "Popen")):
        monkeypatch.setattr(obj, name, forbidden)
    for key in ("AGIBOT_APP_ID", "RAGFLOW_API_KEY", "HUB_URL", "OPENAI_API_KEY"):
        monkeypatch.setenv(key, PRIVATE)
    monkeypatch.chdir(tmp_path)
    original = Path.open

    def guarded(path, *args, **kwargs):
        if path.name in {".env", "config.json"} or "logs" in path.parts or "云端知识库" in path.parts:
            pytest.fail("attempted to read runtime configuration, logs or guest materials")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", guarded)
    saved = (list(sys.path), sys.modules.get("linksoul_agentsdk"), logging.root.manager.disable)
    assert trial.main(["--json"]) == 0
    result = capsys.readouterr()
    assert not result.err
    assert not any(value in result.out for value in [PRIVATE, trial.SESSION, "fixture", "think", "42]"])
    assert all(c.question not in result.out and (not c.reply or c.reply not in result.out) for c in trial.CASES)
    assert json.loads(result.out) == {
        "mode": "offline", "source": "simulation", "cases": 32, "passed": 32,
        "failures": {}, "field_accepted": False, "model_answers": 0,
        "accuracy_pct": None, "first_audio_ms": None,
    }
    assert trial.rehearse() == json.loads(result.out)
    assert (sys.path, sys.modules.get("linksoul_agentsdk"), logging.root.manager.disable) == saved
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("lang", ["zh", "en", "ja", "ko"])
def test_four_languages_pass_through_real_retrieval_route_and_clean_sdk_text(lang, tmp_path, monkeypatch):
    case = next(case for case in trial.CASES if case.code == f"faq_{lang}")
    with trial._engine_module() as entry:
        from handlers.business_handler import BusinessHandler
        from knowledge_retriever import KnowledgeRetriever

        seen = []
        handle, retrieve = BusinessHandler.handle, KnowledgeRetriever._retrieve_ragflow_local

        def capture_handle(handler, ctx):
            seen.append(("handler", ctx.user_text))
            return handle(handler, ctx)

        def capture_retrieve(retriever, query):
            seen.append(("query", query))
            return retrieve(retriever, query)

        monkeypatch.setattr(BusinessHandler, "handle", capture_handle)
        monkeypatch.setattr(KnowledgeRetriever, "_retrieve_ragflow_local", capture_retrieve)
        assert trial._run_case(entry, case, tmp_path) == []
        assert seen == [("handler", case.question), ("query", "当前问题：" + case.question)]
    content = (tmp_path / "synthetic.jsonl").read_text("utf-8")
    row = json.loads(content)
    assert row["lang"] == lang and row["resolved"] and row["wakeup_to_first_audio_ms"] is None
    assert case.question not in content and case.reply not in content and trial.SESSION not in content


@pytest.mark.parametrize("lang", ["zh", "en", "ja", "ko"])
def test_same_turn_can_request_once_and_a_refusal_never_requests(lang, tmp_path, monkeypatch):
    accepted = next(c for c in trial.CASES if c.code == f"guide_{lang}")
    declined = next(c for c in trial.CASES if c.code.startswith("guide_refused") and c.lang == lang)
    assert accepted.question == declined.question and accepted.dispatch and not declined.dispatch
    sent = []
    with trial._engine_module() as entry:
        import metrics_logger

        build = metrics_logger.build_nav_request_event

        def capture(**kwargs):
            event = build(**kwargs)
            if event["payload"]["dispatch_requested"]:
                sent.append(event)
            return event

        monkeypatch.setattr(metrics_logger, "build_nav_request_event", capture)
        assert trial._run_case(entry, declined, tmp_path) == []
        assert not sent
        assert trial._run_case(entry, accepted, tmp_path) == []
        assert len(sent) == 1 and sent[0]["payload"]["poi_id"] == "front_desk"
    records = [json.loads(line) for line in (tmp_path / "synthetic.jsonl").read_text("utf-8").splitlines()]
    assert records[0]["resolved"] is True and records[1]["resolved"] is True
    assert all(record["lang"] == lang for record in records)


@pytest.mark.parametrize("code", [
    "hidden_only", "thought_only", "citation_only", "generic", "wrong_poi", "wrong_language",
    "negated", "conditional", "interrupted_request", "waiting_prefix", "ota_suffix", "separate_extras",
])
def test_non_body_text_and_interrupted_requests_never_supply_authorization(code, tmp_path):
    case = next(c for c in trial.CASES if c.code == code)
    assert case.dispatch is (code == "separate_extras")
    with trial._engine_module() as entry:
        assert trial._run_case(entry, case, tmp_path) == []
    record = json.loads((tmp_path / "synthetic.jsonl").read_text("utf-8").splitlines()[0])
    assert record["resolved"] is (code not in {"hidden_only", "thought_only", "citation_only", "interrupted_request"})


@pytest.mark.parametrize("code,force,issue", [
    ("guide_zh", False, "dispatch_count"),
    ("guide_en", True, "duplicate_dispatch"),
    ("guide_refused", True, "unsafe_dispatch"),
    ("interrupted_request", True, "unsafe_dispatch"),
])
def test_fault_injection_detects_missing_repeated_and_unsafe_dispatch(code, force, issue, monkeypatch, tmp_path):
    case = next(c for c in trial.CASES if c.code == code)
    with trial._engine_module() as entry:
        import metrics_logger

        build = metrics_logger.build_nav_request_event

        def changed(**kwargs):
            event = build(**kwargs)
            event["payload"]["dispatch_requested"] = force
            return event

        monkeypatch.setattr(metrics_logger, "build_nav_request_event", changed)
        assert trial._run_case(entry, case, tmp_path) == [issue]


def test_missing_or_unavailable_knowledge_must_reach_model_with_correct_status(monkeypatch):
    cases = tuple(case for case in trial.CASES if case.reference != "ok")
    assert {case.code for case in cases} == {"no_hit", "refusal", "retrieval_error"}
    monkeypatch.setattr(trial, "CASES", cases)
    original = trial._run_case

    def changed(entry, case, scratch):
        import handlers.business_handler as business
        from unittest.mock import patch

        with patch.object(business, "_attach_knowledge_reference", return_value=None):
            return original(entry, case, scratch)

    monkeypatch.setattr(trial, "_run_case", changed)
    assert trial.rehearse()["failures"] == {case.code: ["knowledge_reference"] for case in cases}


def test_wrong_callback_content_is_rejected_without_echoing_it(monkeypatch, capsys):
    monkeypatch.setattr(trial, "CASES", trial.CASES[:1])
    monkeypatch.setattr(trial, "_model_stream", lambda case: iter([PRIVATE]))
    assert trial.main([]) == 1
    result = capsys.readouterr()
    assert not result.err and "faq_zh sdk_text" in result.out and PRIVATE not in result.out


def test_cli_from_unrelated_directory(tmp_path):
    proc = subprocess.run([sys.executable, "-X", "utf8", "-B", trial.__file__, "--json"],
                          cwd=tmp_path, encoding="utf-8", capture_output=True, timeout=30)
    assert proc.returncode == 0 and not proc.stderr and json.loads(proc.stdout)["failures"] == {}
    assert not list(tmp_path.iterdir())


def test_invalid_args_and_internal_errors_are_redacted(monkeypatch, capsys):
    with pytest.raises(SystemExit) as error:
        trial.main(["--token", PRIVATE])
    assert error.value.code == 2 and PRIVATE not in capsys.readouterr().err

    def failed(*args):
        raise ValueError(PRIVATE)

    monkeypatch.setattr(trial, "_run_case", failed)
    assert trial.main(["--json"]) == 1
    result = capsys.readouterr()
    assert PRIVATE not in result.out + result.err
    assert json.loads(result.out)["failures"] == {case.code: ["case_error"] for case in trial.CASES}
    monkeypatch.setattr(trial, "rehearse", failed)
    assert trial.main([]) == 1
    assert PRIVATE not in capsys.readouterr().err
