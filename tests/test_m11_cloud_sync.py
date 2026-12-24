"""Offline release evidence and fail-closed review of template mismatches."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

from deploy.scripts import cloud_sync_check as sync


ROOT = sync.ROOT
D_ENV = sync.preflight.D_DIR + "/.env.example"
NGINX = "deploy/nginx/" + sync.routes.PROJECT
B_UNIT = "deploy/systemd/hotel-pms-server.service.example"
C_UNIT = "deploy/systemd/hotel-hub-c.service.example"


def test_cloud_candidate_and_rollback_json(tmp_path):
    dest = tmp_path / "candidate"
    result = subprocess.run([sys.executable, "-B", "deploy/scripts/cloud_sync_check.py", "--json", "--out-dir", str(dest)],
                            cwd=ROOT, capture_output=True, timeout=720)
    report = json.loads(result.stdout)
    assert result.returncode == 0 and report["ok"] is True, report
    assert report["production_deployed"] is report["production_ready"] is report["live_wss_verified"] is False
    assert report["head"] == sync.release.git("rev-parse", "HEAD").decode().strip()
    assert report["baseline"] == sync.release.BASE and report["base_path"] == "/hotel/"
    assert report["offline_smoke"]["asgi"] and report["offline_smoke"]["synthetic_legacy_db"]
    assert report["deterministic"] and report["sources_lf"]
    assert {f.name for f in dest.iterdir()} == {"manifest.json", "SHA256SUMS", sync.release.ARCHIVE}
    archive = dest / sync.release.ARCHIVE
    manifest = json.loads((dest / "manifest.json").read_bytes())
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == manifest["sha256"] == report["zip_sha256"]
    baseline = sync.release.reference(sync.release.BASE, sync.release.SOURCES)
    expected = {"added": [], "modified": [], "unchanged": []}
    with zipfile.ZipFile(archive) as bundle:
        for name in sorted(sync.release.SOURCES):
            data = bundle.read(name)
            assert b"\r" not in data
            change = "added" if name not in baseline else "unchanged" if data == baseline[name] else "modified"
            expected[change].append(name)
    assert report["changes"] == expected and report["counts"] == {k: len(v) for k, v in expected.items()}
    assert report["rollback_exit_code"] == 1 and report["rollback_status"] == "blocked"
    assert report["rollback"]["production_rollback_verified"] is False
    assert set(report["rollback_blockers"]) == {"previous_ack_retained", "policy_time_regressed",
                                                "late_ack_confirmed_wrong_policy", "elapsed_substituted_for_first_audio"}
    assert report["rollback"]["blockers"] == report["rollback_blockers"]
    checks = {row["name"]: row["status"] for row in report["checks"]}
    assert {"hub_loopback", "d_forward", "d_reverse", "a_live_wss", *sync.preflight.UNITS} <= checks.keys()
    assert set(checks.values()) == {"pass"}
    assert report["required_cloud_overrides"]["DIALOGUE_BASE_URL"] == "http://127.0.0.1:18765"
    assert report["required_d_hooks"]["HUB_NAV_REQUEST_URL"] == "http://127.0.0.1:18080/api/hub/events/nav-request"


@pytest.mark.parametrize("file,old,new,check", [
    (D_ENV, "FORWARD_PORT=18080", "FORWARD_PORT=18081", "d_forward"),
    (D_ENV, "REVERSE_PORT=18765", "REVERSE_PORT=8765", "d_reverse"),
    (D_ENV, "OTA_SCREEN_PORT=8765", "OTA_SCREEN_PORT=8766", "d_reverse"),
    (D_ENV, "HUB_NAV_REQUEST_URL=\n", "HUB_NAV_REQUEST_URL=http://127.0.0.1:8080/api/hub/events/nav-request\n", "d_forward"),
    (D_ENV, "HOTEL_SKILL_ISOLATION=true", "HOTEL_SKILL_ISOLATION=false", "d_reverse"),
    (".env.example", "HUB_PORT=8080", "HUB_PORT=8081", "hub_loopback"),
    (".env.example", "8080/api/hub/events/nav-request", "8080/api/hub/events/nav", "d_forward"),
    (".env.example", "PUBLIC_WS_URL=wss:", "PUBLIC_WS_URL=ws:", "a_live_wss"),
    (NGINX, "location = /hotel/ws/robot", "location = /ws/robot", "a_live_wss"),
    (NGINX, ":8080/ws/robot", ":8081/ws/robot", "a_live_wss"),
    (B_UNIT, "-m hotel_b", "-m hotel_b.receiver", "hotel-pms-server"),
    (C_UNIT, "--port ${HUB_PORT}", "--port 8081", "hotel-hub-c"),
])
def test_template_mismatch(tmp_path, file, old, new, check):
    for relative in (".env.example", D_ENV, NGINX, "deploy/nginx/" + sync.routes.EDGE, B_UNIT, C_UNIT):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        text = (ROOT / relative).read_text(encoding="utf-8")
        if file == relative:
            assert old in text
            text = text.replace(old, new)
        target.write_text(text, encoding="utf-8", newline="\n")
    checks = {row["name"]: row["status"] for row in sync.contract_checks(tmp_path)}
    assert checks[check] == "fail"
    assert checks["hub_template"] == checks["dialogue_template"] == "pass"
