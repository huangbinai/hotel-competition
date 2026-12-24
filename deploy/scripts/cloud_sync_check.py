"""Offline review of a reproducible Hub+C candidate and shared-site templates."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile

if __package__:
    from . import deploy_preflight as preflight, hotel_release as release, shared_route_check as routes
else:
    import deploy_preflight as preflight
    import hotel_release as release
    import shared_route_check as routes


ROOT = release.ROOT


def contract_checks(root: Path = ROOT) -> list[dict]:
    """Inspect templates only. Never load a private .env, service, or host name."""
    checks = []

    def check(name, detail, operation):
        try:
            result = operation()
        except (KeyError, IndexError, OSError, ValueError, TypeError):
            checks.append(dict(name=name, status="fail", detail=detail))
            return {}
        checks.append(dict(name=name, status="pass", detail=detail))
        return result

    hub = check("hub_template", ".env.example", lambda: preflight.env(root / ".env.example"))
    dialogue = check("dialogue_template", f"{preflight.D_DIR}/.env.example",
                     lambda: preflight.env(root / preflight.D_DIR / ".env.example"))

    def hub_defaults():
        preflight.hub(hub)
        preflight.require(hub["HUB_PORT"] == "8080" and hub["DEPLOY_MODE"] == "cloud_nginx")

    def forward():
        preflight.require(dialogue["HOTEL_CLOUD_FORWARD_PORT"] == "18080" and hub["HUB_PORT"] == "8080")
        preflight.callbacks(hub, 8080)
        # The D template leaves all hooks empty in standalone mode. Verify the
        # corresponding forwarded paths and reject partial or mixed overrides.
        hooks = {key: dialogue[key] for key in preflight.HOOKS}
        if not any(hooks.values()):
            hooks = {key: hub[key].replace(":8080/", ":18080/") for key in hooks}
        preflight.callbacks(hooks, 18080)

    def reverse():
        preflight.require(dialogue["OTA_SCREEN_HOST"] == hub["HUB_HOST"] == preflight.LOOPBACK)
        preflight.require(dialogue["OTA_SCREEN_ENABLED"] == dialogue["HOTEL_SKILL_ISOLATION"] == "true")
        preflight.require(dialogue["HOTEL_CLOUD_REVERSE_PORT"] == "18765" and dialogue["OTA_SCREEN_PORT"] == "8765")
        preflight.require(hub["DIALOGUE_BASE_URL"] == "http://127.0.0.1:8765")

    def shared_wss():
        # The example is a standalone placeholder. Apply only its documented
        # /hotel suffix for shared-site review, without resolving the domain.
        origin = hub["PUBLIC_BASE_URL"]
        preflight.require(origin == "https://hotel.example.com" and hub["HUB_CORS_ORIGINS"] == origin)
        preflight.require(hub["PMS_PUBLIC_VIEW_URL"] == origin + "/pms/")
        preflight.require(hub["PUBLIC_WS_URL"] == "wss://" + origin[8:])
        nginx = root / "deploy/nginx"
        routes.review(*(preflight.local_file(nginx / path).decode("utf-8") for path in (routes.EDGE, routes.PROJECT)))
        preflight.require(hub["HUB_PORT"] == "8080")

    def unit(name):
        # preflight.unit prefers an installed copy when present. Give it an
        # isolated snapshot of just the requested example instead.
        relative = Path("deploy/systemd") / f"{name}.service.example"
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / relative
            target.parent.mkdir(parents=True)
            target.write_bytes(preflight.local_file(root / relative))
            preflight.require(preflight.unit(Path(tmp), name, hub) == "unit template only")

    check("hub_loopback", "Hub 127.0.0.1:8080, PMS :8082, mock off, 2m protection", hub_defaults)
    check("d_forward", "127.0.0.1:18080 -> 127.0.0.1:8080 (blank standalone hooks or all three forwarded)", forward)
    check("d_reverse", "127.0.0.1:18765 -> 127.0.0.1:8765, skill isolation on", reverse)
    check("a_live_wss", "wss://<domain>/hotel/ws/robot -> http://127.0.0.1:8080/ws/robot (locked review)", shared_wss)
    for name in preflight.UNITS:
        check(name, f"deploy/systemd/{name}.service.example", lambda: unit(name))
    return checks


def _release(*args):
    # Capture npm, Vite and probe output as well as Python stdout. The caller
    # gets one JSON document even on a failed build or a blocked rollback.
    return subprocess.run([sys.executable, "-B", str(Path(release.__file__)), *map(str, args)],
                          cwd=ROOT, env=release.isolated_env(), stdin=subprocess.DEVNULL,
                          capture_output=True, timeout=360)


def _candidate(folder: Path) -> dict:
    _release("build", "--out-dir", folder).check_returncode()
    manifest = json.loads(release.read_file(folder / "manifest.json"))
    digest = hashlib.sha256(release.read_file(folder / release.ARCHIVE, 64_000_000)).hexdigest()
    smoke = manifest["offline_smoke"]
    preflight.require(manifest["sha256"] == digest and manifest["base_path"] == "/hotel/"
                      and manifest["inferred_source_baseline"] == release.BASE
                      and smoke["asgi"] is True and smoke["synthetic_legacy_db"] is True)
    # verify rebuilds the frontend and candidate independently and compares
    # all three outputs byte-for-byte, including the original manifest.
    _release("verify", folder, "--sha256", digest).check_returncode()
    rows = [row for row in manifest["files"] if not row["path"].startswith(release.DIST)]
    inputs = manifest["build_inputs_not_shipped"]
    preflight.require({row["path"] for row in rows} == release.SOURCES)
    head = manifest["workspace_head"]
    preflight.require(head == release.git("rev-parse", "HEAD").decode().strip())
    preflight.require(all(row["differs_from_head"] is False for row in rows + inputs))
    text = release.SOURCES | {r["path"] for r in inputs if not r["path"].endswith((".ttf", ".png"))}
    sources = release.reference(head, text)
    preflight.require(set(sources) == text and all(b"\r" not in data for data in sources.values()))
    changes = {kind: [r["path"] for r in rows if r["change"] == kind]
               for kind in ("added", "modified", "unchanged")}
    counts = {kind: len(paths) for kind, paths in changes.items()}
    preflight.require(sum(counts.values()) == len(rows))
    return dict(head=head, zip_sha256=digest, base_path=manifest["base_path"], offline_smoke=smoke,
                deterministic=True, sources_lf=True, changes=changes, counts=counts,
                build_uncompared=manifest["counts"].get("build_uncompared", 0))


def run_check(out_dir: Path | None = None) -> dict:
    checks = contract_checks()
    report = dict(ok=False, production_deployed=False, production_ready=False, baseline=release.BASE,
                  zip_sha256=None, rollback_blockers=None, checks=checks, errors=[],
                  scope="offline_candidate", live_wss_verified=False,
                  required_cloud_overrides={"DIALOGUE_BASE_URL": "http://127.0.0.1:18765",
                                            "PUBLIC_WS_URL": "wss://<domain>/hotel"},
                  required_d_hooks={k: f"http://127.0.0.1:18080/api/hub/events/{path}"
                                    for k, path in preflight.HOOKS.items()})
    try:
        probe = _release("rollback-check")
        rollback = json.loads(probe.stdout)
        blockers = rollback["blockers"]
        preflight.require(isinstance(blockers, list) and probe.returncode == int(bool(blockers))
                          and rollback["scope"] == "synthetic_sqlite" and rollback["inferred_baseline"] == release.BASE
                          and rollback["schema_read_write"] is True and rollback["synthetic_snapshot_restored"] is True)
        report.update(rollback=rollback, rollback_blockers=blockers, rollback_exit_code=probe.returncode,
                      rollback_status="blocked" if blockers else "synthetic_pass")
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        report["errors"].append("rollback_probe_failed")
    try:
        with tempfile.TemporaryDirectory(prefix="m11-sync-") as tmp:
            folder = Path(tmp) / "candidate"
            report.update(_candidate(folder))
            if out_dir is not None:
                dest = release.destination(str(out_dir))
                dest.mkdir(mode=0o700, parents=True, exist_ok=True)
                preflight.require(not any(dest.iterdir()))
                files = {name: release.read_file(folder / name, 64_000_000)
                         for name in (release.ARCHIVE, "manifest.json", "SHA256SUMS")}
                for name, data in files.items():
                    with (dest / name).open("xb") as stream:
                        stream.write(data)
                release.compare(dest, files, report["zip_sha256"])
    except (OSError, ValueError, KeyError, TypeError, argparse.ArgumentTypeError, subprocess.SubprocessError) as exc:
        report["errors"].append("candidate_or_output_failed:" + type(exc).__name__)
    # Known legacy write hazards block rollback, not this offline review.
    report["ok"] = not report["errors"] and all(c["status"] == "pass" for c in checks)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--out-dir", type=release.destination, help="New or empty local candidate directory")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = run_check(args.out_dir)
    print(json.dumps(report, indent=None if args.json else 2))
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
