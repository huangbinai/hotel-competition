"""Local review candidates and their isolation from the existing checkout and production."""

import argparse
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import zipfile

import pytest

from deploy.scripts import hotel_release as release
from deploy.scripts import hotelctl


def fake_dist(dist):
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_bytes(b'<script src="/hotel/assets/main-00000001.js"></script>'
                                      b'<link rel="stylesheet" href="/hotel/assets/main-00000002.css">')
    (assets / "main-00000001.js").write_bytes(b"void 0")
    (assets / "main-00000002.css").write_bytes(b"main{}")
    return release.collect_dist(dist)


def test_candidate_uses_only_current_sources_and_reopens_synthetic_legacy_db(monkeypatch):
    # The pinned old schema and the current one are identical. The smoke subprocess also verifies its hash.
    monkeypatch.setattr(release, "build_dist", fake_dist)
    monkeypatch.setattr(release, "git", lambda *a, **k: b"a" * 40)
    monkeypatch.setattr(release, "reference", lambda commit, paths: {"hub/db.py": (release.ROOT / "hub/db.py").read_bytes()})
    monkeypatch.setenv("MOCK_ROBOT_ENABLED", "true")
    monkeypatch.setenv("HUB_DB_PATH", "do-not-use.sqlite3")
    monkeypatch.setenv("VITE_API_SECRET", "must-not-leak")
    result = release.candidate()
    manifest = json.loads(result["manifest.json"])
    assert manifest["production_ready"] is manifest["rollback_verified"] is False
    assert manifest["baseline_verified_on_server"] is False and manifest["offline_smoke"]["synthetic_legacy_db"]
    assert manifest["counts"] == {"added": len(release.SOURCES) - 1, "unchanged": 1, "build_uncompared": 3}
    assert manifest["sha256"] == sha256(result[release.ARCHIVE]).hexdigest()
    with zipfile.ZipFile(io.BytesIO(result[release.ARCHIVE])) as archive:
        paths = archive.namelist()
        assert len(set(paths)) == len(paths) == len(manifest["files"])
        assert set(p for p in paths if not p.startswith(release.DIST)) == release.SOURCES
        assert {p for p in paths if "module_a_nav" in p} == {
            "modules/module_a_nav/__init__.py", "modules/module_a_nav/mock_robot.py"}
        for row in manifest["files"]:
            name = row["path"]
            assert not any(x in name for x in ("module_b_pms", "module_d_dialogue", "deploy/", ".env", ".sqlite", "runtime/"))
            assert row["sha256"] == sha256(archive.read(name)).hexdigest()
            assert b"must-not-leak" not in archive.read(name)
        assert not set(paths) & {row["path"] for row in manifest["build_inputs_not_shipped"]}


def test_reproducible_order_and_file_mode():
    files = {"hub/z.py": b"z", "hub/a.py": b"a"}
    data = release.bundle(files)
    assert data == release.bundle(dict(reversed(files.items())))
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert archive.namelist() == sorted(files)
        assert all(info.external_attr >> 16 == 0o100644 for info in archive.infolist())


@pytest.mark.parametrize("change", ["extra", "removed", "wrong_digest", "archive", "manifest", "checksums", "hardlink"])
def test_never_extracts_or_trusts_a_modified_candidate(tmp_path, monkeypatch, change):
    folder = tmp_path / "candidate"
    expected = {release.ARCHIVE: release.bundle({"hub/a.py": b"local"}), "manifest.json": b"{}", "SHA256SUMS": b"ok"}
    monkeypatch.setattr(release, "candidate", lambda: expected)
    build = ["build", "--out-dir", str(folder)]
    verify = ["verify", str(folder)]
    assert release.main(build) == 0
    assert release.main(build) == 1
    assert release.main(verify + ["--sha256", sha256(expected[release.ARCHIVE]).hexdigest()]) == 0
    if change == "extra":
        (folder / ".env").write_bytes(b"local")
    elif change == "removed":
        (folder / "SHA256SUMS").unlink()
    elif change == "wrong_digest":
        verify.extend(["--sha256", "0" * 64])
    elif change == "archive":
        (folder / release.ARCHIVE).write_bytes(release.bundle({"../escaped.py": b"never"}))
    elif change == "manifest":
        (folder / "manifest.json").write_bytes(b"[]")
    elif change == "hardlink":
        os.link(folder / "SHA256SUMS", tmp_path / "alias")
    else:
        (folder / "SHA256SUMS").write_bytes(b"no")
    assert release.main(verify) == 1
    assert not (tmp_path / "escaped.py").exists()


@pytest.mark.parametrize("extra", [".env", "assets/debug.js.map", "assets/.hidden", "assets/export.sqlite3",
                                  "assets/sub/extra-00000000.js", "frontdesk-password.txt", "assets/qr.png"])
def test_build_rejects_extra_output(tmp_path, extra):
    fake_dist(tmp_path)
    unexpected = tmp_path / extra
    unexpected.parent.mkdir(exist_ok=True)
    unexpected.write_bytes(b"not shipped")
    with pytest.raises(ValueError):
        release.collect_dist(tmp_path)


@pytest.mark.parametrize("private", [".env.production.local", "public/index.html", "src/assets/qr/a.png"])
def test_local_vite_overrides_and_private_assets_are_blocked(tmp_path, monkeypatch, private):
    monkeypatch.setattr(release, "FRONTEND", tmp_path)
    qr = tmp_path / "src/assets/qr"
    qr.mkdir(parents=True)
    (qr / ".gitignore").write_bytes(b"*.png")
    path = tmp_path / private
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b"private")
    with pytest.raises(ValueError):
        release.frontend_inputs()


@pytest.mark.parametrize("bad", ["../out", "https://example.invalid/file", "//invalid/share", "docs/out", "runtime/other"])
def test_destination_rejects_external_or_source_directory(monkeypatch, bad):
    monkeypatch.chdir(release.ROOT)
    with pytest.raises(argparse.ArgumentTypeError):
        release.destination(bad)


def test_baseline_is_read_as_a_pinned_literal(tmp_path):
    marker = tmp_path / "not-run"
    with pytest.raises(ValueError):
        release.legacy_schema(f"_SCHEMA_SQL = open({str(marker)!r}, 'w')".encode())
    assert not marker.exists()
    with pytest.raises(ValueError):
        release.legacy_schema(b"_SCHEMA_SQL = 'different'")


@pytest.mark.parametrize("changed", ["hub/db.py", "hub/config.py"])
def test_rollback_probe_refuses_unreviewed_history(changed, monkeypatch):
    files = {name: b"unreviewed" for name in release.LEGACY_HASHES}
    monkeypatch.setattr(release, "reference", lambda *args: files)
    hashes = {name: sha256(data).hexdigest() for name, data in files.items()}
    monkeypatch.setattr(release, "LEGACY_HASHES", {**hashes, changed: "0" * 64})
    monkeypatch.setattr(release, "legacy_schema", lambda *_: pytest.fail("should reject before reading schema"))
    with pytest.raises(ValueError, match="摘要"):
        release.rollback_sources()


def test_synthetic_rollback_does_not_open_a_caller_database(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HUB_DB_PATH", str(tmp_path / "do-not-use.db"))
    with pytest.raises(SystemExit):
        release.main(["rollback-check", "--db", "anything.db"])
    capsys.readouterr()
    assert release.main(["rollback-check"]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["scope"] == "synthetic_sqlite" and report["inferred_baseline"] == release.BASE
    assert report["a_simulated_reply"] == report["restore_with_newer_a_policy"] == "STALE_WHITELIST"
    assert report["blockers"] == ["previous_ack_retained", "policy_time_regressed",
                                  "late_ack_confirmed_wrong_policy", "elapsed_substituted_for_first_audio"]
    assert report["schema_read_write"] and report["synthetic_snapshot_restored"] and report["fresh_ack_after_restore"]
    assert report["post_snapshot_metrics_excluded"] == 1 and not report["production_rollback_verified"]
    assert not list(tmp_path.iterdir())


def test_release_uses_offline_environment_and_keeps_sdk_isolated(monkeypatch):
    calls = []
    monkeypatch.setenv("AGIBOT_APP_ID", "sensitive")
    monkeypatch.setattr(hotelctl.subprocess, "call", lambda cmd, **kwargs: calls.append((cmd, kwargs["env"])) or 0)
    for action in ("release", "qa", "sdk"):
        assert hotelctl.main([action, "--help"]) == 0
        command, env = calls[-1]
        assert Path(command[-2]).name == hotelctl.TOOLS[action] and command[-1] == "--help"
        assert ("-S" in command) == (action == "sdk")
        assert "AGIBOT_APP_ID" not in env and env["NPM_CONFIG_OFFLINE"] == "true"
