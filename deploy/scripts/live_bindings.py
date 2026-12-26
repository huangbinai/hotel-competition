"""Calibrate first-floor POIs and inspect the M11 stack without issuing commands."""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import math
import os
import sys
import tempfile
from itertools import combinations
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))

from modules.module_a_nav.live import nav_executor
from modules.module_a_nav.live.bridge_client import DEFAULT_URL, BridgeClient, finite

CATALOG = ROOT / "contracts/poi_catalog.json"
NAV = ROOT / "modules/module_a_nav/nanhu_nav"
HOME = ROOT / "runtime/hotelctl"
D_ENV = ROOT / "modules/module_d_dialogue/03_hotel_agent_sdk/.env"
BRIDGE_TOKEN = "HOTEL_HDU_BRIDGE_TOKEN"
PNC_PATH = "/rpc/aimdk.protocol.PncService/PlanningNaviToPose2D"
TEMPLATE = "uncalibrated_template"
HOOKS = ("DIALOGUE_METRICS_PUSH_URL", "HUB_NAV_REQUEST_URL", "OTA_SCREEN_WEBHOOK_URL")
# Pin the da2df29 manifests before trusting their filenames or expected digests.
MANIFESTS = {
    "readonly": "f69baeb4f3ffeaf4ccbcdbb91d3ae3a07ff2ab64814db50c769a341b4ee756ab",
    "mapdesk": "eb0e91615139af62b23be13e4c6b43bb120d35ee6a6cf29dc34906fe77c5a817",
    "trial": "85991fb6798dd1aaacaadb667f35437878e8a465ad5e0b4680b4c2c0aab62974",
}


class Problem(Exception):
    """Only fixed diagnostics and verified catalog names may reach the CLI."""


READ_ERRORS = (OSError, ValueError, TypeError, KeyError, RuntimeError, OverflowError,
               http.client.HTTPException)


ALLOWED_COLOCATED_PAIRS = frozenset((
    frozenset(("luggage", "front_desk")),
    frozenset(("restaurant", "elevator")),
))
COLOCATED_FOLLOWERS = {
    "front_desk": "luggage",
    "elevator": "restaurant",
}


def _poi_ids() -> list[str]:
    rows = json.loads(CATALOG.read_text(encoding="utf-8"))["pois"]
    names = [row["poi_id"] for row in rows]
    if (len(names) != 9 or set(names) != nav_executor.POI_IDS
            or any(row["is_origin"] is not (row["poi_id"] == nav_executor.ORIGIN) for row in rows)):
        raise Problem("INVALID_POI_CATALOG")
    return names


def _output(path: Path) -> Path:
    # resolve() follows junctions, but preserves Windows extended-length prefixes.
    # samefile() also recognizes the repo through another spelling of its root.
    path = path.expanduser().resolve()
    if path.is_dir():
        raise Problem("OUTPUT_IS_DIRECTORY")
    for parent in path.parents:
        if parent == ROOT or (parent.exists() and parent.samefile(ROOT)):
            if not path.parent.is_relative_to(parent / "runtime"):
                raise Problem("OUTPUT_MUST_BE_UNDER_RUNTIME_OR_OUTSIDE_REPO")
            break
    return path


def _write(path: Path, data: dict, *, replace: bool) -> None:
    nav_executor.validate_bindings(data, CATALOG)
    raw = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + "\n").encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(raw)
            tmp.flush()
            os.fsync(tmp.fileno())
        if replace:
            os.replace(tmp.name, path)
        elif os.name == "nt":
            # Windows rename, unlike POSIX rename, never clobbers a concurrent creator.
            os.rename(tmp.name, path)
        else:
            os.link(tmp.name, path)
    except FileExistsError:
        raise Problem("OUTPUT_EXISTS") from None
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def _identifier(value: str) -> int | str:
    return int(value) if value.isascii() and value.isdecimal() else value


def _check_map(value) -> None:
    if isinstance(value, str):
        value = _identifier(value.strip())
    if not ((type(value) is int and 0 < value < 2**64) or (isinstance(value, str) and value)):
        raise Problem("INVALID_MAP_ID")


def _entry(map_id, source, number, path, x=0.0, y=0.0, yaw=0.0) -> dict:
    target = dict(source=source, id=number, x=x, y=y, yaw=yaw)
    payload = dict(map_id=map_id, ackerman_mode=False)
    if path.rsplit("/", 1)[-1] == "PlanningNaviToGoal":
        payload.update(target_id=number, guide_line_id=0)
    else:
        # Bridge telemetry already uses radians. NavExecutor assigns the task ID.
        payload["pose"] = {"position": {"x": x, "y": y}, "angle": yaw}
    return dict(map_id=map_id, floor="1F", target=target, path=path, payload=payload)


def _template(map_id, path: str) -> dict:
    _check_map(map_id)
    return {"map_id": map_id, "pois": {
        name: _entry(map_id, TEMPLATE, number, path)
        for number, name in enumerate(_poi_ids(), 1)
    }}


def _env(path: Path) -> dict[str, str]:
    values = {}
    try:
        lines = path.read_text(encoding="utf-8-sig").splitlines()
    except FileNotFoundError:
        return values
    for line in lines:
        key, sep, value = line.strip().partition("=")
        if sep and not key.startswith("#"):
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key.strip()] = value
    return values


def _client(url: str, token_env: str = BRIDGE_TOKEN, home: Path | None = None) -> BridgeClient:
    token = os.environ.get(token_env)
    if token is None and token_env == BRIDGE_TOKEN:
        token = _env((home or HOME) / "live-a.env").get(BRIDGE_TOKEN)
    return BridgeClient(url, token=token)


def _live_pose(sample: dict, *, capture: bool = False) -> tuple:
    if not isinstance(sample, dict) or sample.get("ok") is not True:
        raise Problem("TELEMETRY_UNAVAILABLE")
    map_id, pose = sample.get("map_id"), sample.get("pose")
    _check_map(map_id)
    if not isinstance(pose, dict) or pose.get("floor") != "1F":
        raise Problem("FIRST_FLOOR_REQUIRED")
    if capture and (sample.get("localization_ok") is not True
                    or not all(finite(pose.get(k)) for k in ("x", "y", "yaw"))):
        raise Problem("INVALID_LOCALIZATION")
    return map_id, pose


def capture(args) -> None:
    path = _output(args.out)
    if args.poi not in nav_executor.POI_IDS:
        raise Problem("UNKNOWN_POI")
    existing = None
    if path.exists():
        existing = nav_executor.load_bindings(path)
        if not isinstance(existing, dict):
            raise Problem("INVALID_BINDINGS")
    map_id, pose = _live_pose(_client(args.bridge_url, args.token_env).telemetry(), capture=True)
    if existing is None or (existing.get("map_id") != map_id and args.reset_map):
        # A new map invalidates every previously captured pose.
        data = _template(map_id, args.pnc_path)
    else:
        old_map, _ = nav_executor.validate_bindings(existing, CATALOG)
        if old_map != map_id:
            raise Problem("MAP_MISMATCH")
        data = existing
    old = data["pois"][args.poi]
    number = args.id if args.id is not None else old.get("target", old)["id"]
    data["pois"][args.poi] = _entry(map_id, args.source, number, args.pnc_path,
                                    pose["x"], pose["y"], pose["yaw"])
    follower = COLOCATED_FOLLOWERS.get(args.poi)
    if follower and data["pois"][follower].get("target", {}).get("source", "").strip() == TEMPLATE:
        f_old = data["pois"][follower]
        f_num = f_old.get("target", f_old)["id"]
        data["pois"][follower] = _entry(map_id, f"colocated:{args.poi}", f_num, args.pnc_path,
                                        pose["x"], pose["y"], pose["yaw"])
    _write(path, data, replace=existing is not None)


def validate_live_bindings(path: Path, *, allow_template=False, bridge_url=None) -> tuple:
    data = nav_executor.load_bindings(path)
    map_id, goals = nav_executor.validate_bindings(data, CATALOG)
    _check_map(map_id)
    targets = {name: goal["target"] for name, goal in goals.items()}
    problems = []
    pending = [name for name, target in targets.items() if target["source"].strip() == TEMPLATE]
    if pending:
        problems.append("uncalibrated_template " + ", ".join(pending))
    for (a, first), (b, second) in combinations(targets.items(), 2):
        if frozenset((a, b)) in ALLOWED_COLOCATED_PAIRS:
            continue
        if math.hypot(first["x"] - second["x"], first["y"] - second["y"]) < 0.05:
            problems.append(f"POI_DISTANCE_BELOW_0.05M {a}, {b}")
            break
    if problems and not allow_template:
        raise Problem(" / ".join(problems))
    if bridge_url is not None:
        live_map, _ = _live_pose(_client(bridge_url).telemetry())
        if live_map != map_id:
            raise Problem("MAP_MISMATCH")
    return map_id, problems


def _catalog_check() -> dict:
    if CATALOG.read_bytes() != (NAV / "nanhu/navigation/poi_catalog.json").read_bytes():
        raise Problem("CATALOG_MISMATCH")
    return {"poi_count": len(_poi_ids())}


def _integrity_check() -> dict:
    verified = 0
    for folder, digest in MANIFESTS.items():
        base = NAV / "hdu" / folder
        raw = (base / "SHA256SUMS").read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise Problem(f"MANIFEST_MISMATCH {folder}")
        for line in raw.decode("ascii").splitlines():
            expected, name = line.split("  ")
            with (base / name).open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
                    raise Problem(f"FILE_MISMATCH {folder}")
            verified += 1
    return {"manifests": len(MANIFESTS), "files": verified}


def _state(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise Problem("INVALID_STATE")
    return data


def _loopback(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return (parts.scheme in ("http", "https") and parts.username is None
                and parts.hostname in ("127.0.0.1", "localhost", "::1") and parts.port != 0)
    except ValueError:
        return False


def _d_check(env_path: Path, state_path: Path) -> tuple[str, dict]:
    state = _state(state_path)
    detail = {"state_present": state is not None}
    if state is not None:
        for key, choices in (
            ("mode", ("cloud_tunnel", "standalone")),
            ("status", ("running", "stopped", "degraded")),
            ("tunnel_state", ("disabled", "starting", "connecting", "connected", "reconnecting")),
        ):
            detail[key] = state.get(key) if state.get(key) in choices else "unknown"
        detail["d_pid_present"] = type(state.get("d_pid")) is int and state["d_pid"] > 0
    if not env_path.exists():
        return "skip", dict(detail, env_present=False)
    values = _env(env_path)
    required = {"HOTEL_SKILL_ISOLATION": "true", "HOTEL_KB_PROVIDER": "inline_context",
                "OTA_SCREEN_HOST": "127.0.0.1"}
    invalid = [key for key, expected in required.items() if values.get(key) != expected]
    hooks = [key for key in HOOKS if values.get(key)]
    invalid.extend(key for key in hooks if not _loopback(values[key]))
    return ("fail" if invalid else "pass"), dict(detail, env_present=True, hooks=len(hooks), invalid=invalid)


def _bridge_check(url: str, home: Path, map_id) -> tuple[str, dict]:
    client = _client(url, home=home)
    detail = {}
    # Keep probing the other read-only endpoints if a single request fails.
    try:
        health = client.health()
        detail["health"] = (isinstance(health, dict) and health.get("ok") is True
                            and not health.get("estop_latched") and not health.get("lease_expired"))
    except READ_ERRORS:
        detail["health"] = False
    try:
        sample = client.telemetry()
        live_map, _ = _live_pose(sample, capture=True)
        detail["telemetry"] = sample.get("estop") is not True
        if map_id is not None:
            detail["map_match"] = live_map == map_id
    except (Problem, *READ_ERRORS):
        detail["telemetry"] = False
    try:
        detail["clearance"] = client.clearance().clearance_ok is True
    except READ_ERRORS:
        detail["clearance"] = False
    return ("pass" if all(detail.values()) else "fail"), detail


def _hub_check(url: str) -> dict:
    parts = urlsplit(url)
    if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
            or parts.query or parts.fragment):
        raise Problem("INVALID_HUB_URL")
    connection = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    conn = connection(parts.hostname, parts.port, timeout=3)
    try:
        conn.request("GET", parts.path.rstrip("/") + "/api/health", headers={"Accept": "application/json"})
        response = conn.getresponse()
        raw = response.read(1024 * 1024 + 1)
        if response.status != 200 or len(raw) > 1024 * 1024:
            raise Problem("HUB_UNAVAILABLE")
        data = json.loads(raw)
    finally:
        conn.close()
    if (not isinstance(data, dict) or data.get("status") != "ok" or data.get("db_ok", True) is not True):
        raise Problem("HUB_UNHEALTHY")
    return {"healthy": True}


def stack_check(args) -> dict:
    checks = []

    def check(name, probe):
        try:
            status, detail = probe()
        except Problem as exc:
            status, detail = "fail", str(exc)
        except READ_ERRORS:
            status, detail = "fail", "READ_OR_VALIDATION_FAILED"
        checks.append(dict(name=name, status=status, detail=detail))

    check("poi_catalog_sync", lambda: ("pass", _catalog_check()))
    check("da2df29_integrity", lambda: ("pass", _integrity_check()))
    check("module_d_isolation", lambda: _d_check(args.d_env, args.local_d_state))
    try:
        state = _state(args.live_a_state) or {}
    except (Problem, *READ_ERRORS):
        state = None
    map_id = None

    def bindings():
        nonlocal map_id
        if state is None and args.bindings is None:
            raise Problem("INVALID_LIVE_A_STATE")
        path = args.bindings or state.get("bindings_path")
        if not path:
            return "skip", "NO_BINDINGS"
        map_id, _ = validate_live_bindings(Path(path))
        return "pass", {"poi_count": 9}

    def bridge():
        url = args.bridge_url
        if url is None:
            if state is None:
                raise Problem("INVALID_LIVE_A_STATE")
            if state.get("status") != "running":
                return "skip", "BRIDGE_NOT_REQUESTED"
            url = state.get("bridge_url", DEFAULT_URL)
        return _bridge_check(url, args.live_a_state.parent, map_id)

    check("module_a_bindings", bindings)
    check("module_a_bridge", bridge)
    check("hub_health", lambda: ("pass", _hub_check(args.hub_url)) if args.hub_url is not None
          else ("skip", "HUB_NOT_REQUESTED"))
    summary = {key: sum(row["status"] == key for row in checks) for key in ("pass", "warn", "fail", "skip")}
    return {"ok": summary["fail"] == 0, "summary": summary, "checks": checks}


class Parser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes arbitrary command-line values, including URLs.
        super().error("invalid arguments (see --help)")


def parser() -> argparse.ArgumentParser:
    root = Parser(description=__doc__, allow_abbrev=False)
    sub = root.add_subparsers(dest="command", required=True)
    init = sub.add_parser("init-template", allow_abbrev=False)
    init.add_argument("--map-id", required=True, type=_identifier)
    init.add_argument("--overwrite", action="store_true")
    grab = sub.add_parser("capture", allow_abbrev=False)
    for cmd in (init, grab):
        cmd.add_argument("--out", required=True, type=Path)
        cmd.add_argument("--pnc-path", default=PNC_PATH)
    grab.add_argument("--poi", required=True)
    grab.add_argument("--bridge-url", default=DEFAULT_URL)
    grab.add_argument("--source", default="live_capture")
    grab.add_argument("--id", type=_identifier)
    grab.add_argument("--token-env", default=BRIDGE_TOKEN)
    grab.add_argument("--reset-map", action="store_true", help="Discard old POIs on a map change")
    validate = sub.add_parser("validate", allow_abbrev=False)
    validate.add_argument("path", type=Path)
    validate.add_argument("--allow-template", action="store_true")
    stack = sub.add_parser("stack-check", allow_abbrev=False)
    for cmd in (validate, stack):
        cmd.add_argument("--bridge-url")
        cmd.add_argument("--json", action="store_true")
    stack.add_argument("--hub-url")
    stack.add_argument("--bindings", type=Path)
    stack.add_argument("--live-a-state", type=Path, default=HOME / "live-a-state.json")
    stack.add_argument("--local-d-state", type=Path, default=HOME / "local-d-state.json")
    stack.add_argument("--d-env", type=Path, default=D_ENV)
    return root


def main(argv=None) -> int:
    args = parser().parse_args(argv)
    result = {"ok": True}
    try:
        if args.command == "init-template":
            _write(_output(args.out), _template(args.map_id, args.pnc_path), replace=args.overwrite)
            result["uncalibrated"] = 9
        elif args.command == "capture":
            capture(args)
            result["poi"] = args.poi
        elif args.command == "validate":
            _, warnings = validate_live_bindings(args.path, allow_template=args.allow_template,
                                                 bridge_url=args.bridge_url)
            result.update(poi_count=9, warnings=warnings)
        else:
            result = stack_check(args)
    except Problem as exc:
        result = {"ok": False, "error": str(exc)}
    except READ_ERRORS:
        result = {"ok": False, "error": "IO_OR_VALIDATION_FAILED"}
    if args.command == "validate" and not args.json:
        print("PASS" if result["ok"] else "FAIL", result.get("error", ""), *result.get("warnings", []))
    else:
        print(json.dumps(result, indent=2 if args.command == "stack-check" and not args.json else None))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
