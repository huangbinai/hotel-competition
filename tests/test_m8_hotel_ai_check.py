"""Redacted declarations, synthetic retrieval and the locally bound hotel hooks."""

import json
import subprocess
import sys

import pytest

from deploy.scripts import hotel_ai_check as ai
from deploy.scripts import hotel_qa as qa


def declaration():
    faq, doc, other = [qa.digest("test-" + name) for name in ("faq", "doc", "excluded")]
    scope = {"source": "declaration", "project": "hotel-competition", "provider": "ragflow_local",
             "approved": {"faq": [faq], "doc": [doc]}, "selected": {qa.FAQ: [faq], qa.DOC: [doc]},
             "excluded": [other]}
    return scope, {qa.FAQ: [faq], ai.PDF: [doc]}


def test_mapping_keeps_knowledge_bases_separate_and_does_not_attest_permissions():
    scope, selection = declaration()
    assert ai.check_selection(scope, selection) == {
        "source": "declaration", "faq_count": 1, "document_count": 1, "permissions_verified": False}
    for wrong in ({qa.FAQ: selection[ai.PDF], ai.PDF: selection[qa.FAQ]},
                  {**selection, ai.PDF: scope["excluded"]}, {**selection, qa.DOC: selection[ai.PDF]},
                  {**selection, qa.FAQ: selection[qa.FAQ] * 2}, {**selection, ai.PDF: ["raw"]}):
        with pytest.raises(qa.InvalidEvidence):
            ai.check_selection(scope, wrong)
    scope["approved"]["doc"].append(qa.digest("unused"))
    with pytest.raises(qa.InvalidEvidence):
        ai.check_selection(scope, {**selection, ai.PDF: scope["approved"]["doc"]})


@pytest.mark.parametrize("routes", [
    {"http": 500, "published_post": {}}, {"http": 200, "published_post": {ai.MUTE: 1}},
    {"http": 200, "published_post": {"private": True}}, {"http": 200, "published_post": []},
])
def test_only_strict_redacted_route_summary_is_accepted(routes):
    with pytest.raises(qa.InvalidEvidence):
        ai.missing_routes(routes)


def test_chat_only_manifest_and_partial_callback_declarations():
    record = {"http": 200, "published_post": {"/chat": True, "/chat/stream": True}}
    assert ai.missing_routes(record) == list(ai.HOOKS)
    for i, path in enumerate(ai.HOOKS):
        record["published_post"][path] = True
        assert ai.missing_routes(record) == list(ai.HOOKS[i + 1:])


def test_invalid_selection_stops_before_starting_http_and_does_not_echo_input(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ai, "local_hooks", lambda: pytest.fail("unexpected HTTP"))
    path = tmp_path / "sensitive.json"
    path.write_text('{"sensitive":1,"sensitive":2}', encoding="utf-8")
    assert ai.main(["--routes", str(path), "--json"]) == 1
    with pytest.raises(SystemExit) as error:
        ai.main(["--scope", str(path)])
    assert error.value.code == 2
    with pytest.raises(SystemExit):
        ai.main(["--routes", "https://sensitive.invalid"])
    streams = capsys.readouterr()
    assert not streams.out and "sensitive" not in streams.err


def test_command_checks_all_four_languages_without_confusing_a_local_success_with_bridge_support(tmp_path):
    scope, selection = declaration()
    args = [sys.executable, "-B", str(ai.ROOT / "deploy/scripts/hotelctl.py"), "ai", "--json"]
    for flag, record in (("scope", scope), ("bridge-selection", selection),
                         ("routes", {"http": 200, "published_post": {"/chat": True}})):
        path = tmp_path / f"{flag}.json"
        path.write_bytes(json.dumps(record).encode())
        args.extend(["--" + flag, str(path)])
    proc = subprocess.run(args, cwd=tmp_path, capture_output=True, timeout=35)
    assert proc.returncode == 1 and not proc.stderr
    data = json.loads(proc.stdout)
    assert data["loopback"] == {"mute_roundtrips": 4, "languages": 4, "checkin": 40,
                                "service_completed": 8, "ota_triggers": 12}
    assert data["scope"]["source"] == "declaration" and not data["scope"]["permissions_verified"]
    assert data["missing_post"] == list(ai.HOOKS) and data["simulation"]["model_answers"] == 0
    assert data["simulation"]["cases"] == 120
    assert not any(data[key] for key in ("remote_callbacks_verified", "production_ready", "voice_ownership_verified"))
    assert all(value.encode() not in proc.stdout for values in selection.values() for value in values)
