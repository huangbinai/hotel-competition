#!/usr/bin/env python3
"""Factory MapManagerModule (50807) & ResourceManager (51049) safe map lifecycle manager.

Zero-crash design (never calls ResourceService/ExportResource or ResourceMigrationOut on
RESOURCE_TYPE_MAP=7, because ExportResource rejects map UUIDs and ResourceMigrationOut
crashes resource_manager on this firmware):
  - status:       read-only merge of GetCurrentWorkingMap, GetResourceList(7), GetResourceMaps
  - export:       read-only tar.gz stream of /agibot/data/var/MapManagerModule/<map_id> over SSH,
                  validated locally with tarfile + MD5/SHA-256, plus ResourceMapInfo metadata
                  and matching runtime/bindings-hotel.json
  - exit-restore: export all custom maps (abort on any failure) -> switch active map back to
                  official hotel map -> delete custom maps (hard-refuses protected baseline maps)
                  -> final read-only audit
  - import:       verify local tar.gz hashes -> stage extracted map under HDU/MDU shared NFS
                  /agibot/data/resources/tmp/hotel_map_import_<id> -> MappingService/ImportResourceMap
                  -> always clean staging dir -> optional --activate & --restore-bindings
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import tarfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SSH_HOST = "a3u-hotel"
DEFAULT_BACKUP_ROOT = ROOT / "runtime" / "hotel_map_backups"
DEFAULT_BASELINE_MANIFEST = ROOT / "runtime" / "hotel_robot_backup" / "20261226-initial" / "baseline_manifest.json"
DEFAULT_BINDINGS_PATH = ROOT / "runtime" / "bindings-hotel.json"

OFFICIAL_MAP_ID = "1793365835773"
OFFICIAL_MAP_UUID = "995c04fd-a3a1-4141-ac1b-12cc52113bf5"
PROTECTED_BASELINE_MAP_IDS = frozenset({OFFICIAL_MAP_ID, "1793948502881"})
PROTECTED_BASELINE_MAP_UUIDS = frozenset({
    OFFICIAL_MAP_UUID,
    "8517e60d-c12e-4e9d-afbd-762d3c0dd3b5",
})

MAP_MANAGER_ROOT = "/agibot/data/var/MapManagerModule"
REMOTE_TMP_DIR = "/agibot/data/resources/tmp"
STAGE_PREFIX = "hotel_map_import_"
RESOURCE_TYPE_MAP = 7
ARCHIVE_FILENAME = "map_files.tar.gz"
MANIFEST_NAME = "map_backup_manifest.json"
MANIFEST_SCHEMA = "hotel.map-backup.v2"
EXPECTED_MAP_MARKERS = ("occupancy_map.yaml", "map.pcd", "occupancy_map.png")

# Remote stdlib-only helper executed on the robot HDU over SSH stdin.
_REMOTE_RPC_HELPER = r"""
import json, sys, urllib.error, urllib.request

RESOURCE_BASE = "http://127.0.0.1:51049/rpc/aimdk.protocol.ResourceService"
MAPPING_BASE = "http://10.42.10.11:50807/rpc/aimdk.protocol.MappingService"

def post_json(url, body, timeout=60):
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        return exc.code, {"_http_error": exc.read().decode("utf-8", "replace")[:400]}
    except Exception as exc:
        return -1, {"_error": f"{type(exc).__name__}: {exc}"}

def rpc_ok(code, payload):
    if code != 200 or not isinstance(payload, dict):
        return False
    hdr = payload.get("header")
    return isinstance(hdr, dict) and str(hdr.get("code", "")) == "0"

op = json.loads(sys.stdin.read())
if op.get("action") == "rpc":
    base = RESOURCE_BASE if op["service"] == "resource" else MAPPING_BASE
    code, payload = post_json(f"{base}/{op['method']}", op.get("body", {}), timeout=op.get("timeout", 60))
    print(json.dumps({"http_status": code, "ok": rpc_ok(code, payload), "payload": payload}, ensure_ascii=False))
else:
    print(json.dumps({"ok": False, "error": f"unknown action: {op.get('action')}"}))
    sys.exit(2)
"""


def _safe_slug(name: str) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fff.-]+", "_", (name or "map").strip()).strip("._")
    return (cleaned or "map")[:48]


def _safe_stage_name(identifier: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", (identifier or "map").strip()).strip("_")[:64] or "map"
    return f"{STAGE_PREFIX}{slug}"


def _count_navi_points(topology_info: str | None) -> int | None:
    if not topology_info:
        return None
    try:
        parsed = json.loads(topology_info)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, list) or not parsed:
        return None
    topo_msg = parsed[0].get("topo_msg") if isinstance(parsed[0], dict) else None
    pts = topo_msg.get("navi_points") if isinstance(topo_msg, dict) else None
    return len(pts) if isinstance(pts, list) else None


def _extract_map_id_from_path(resource_path: str) -> str:
    parts = [p for p in str(resource_path or "").replace("\\", "/").split("/") if p]
    if parts and re.fullmatch(r"\d+", parts[-1]):
        return parts[-1]
    return ""


def _utc_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_protected_baseline(manifest_path: Path | None = None) -> tuple[frozenset[str], frozenset[str]]:
    ids = set(PROTECTED_BASELINE_MAP_IDS)
    uuids = set(PROTECTED_BASELINE_MAP_UUIDS)
    path = manifest_path if manifest_path is not None else DEFAULT_BASELINE_MANIFEST
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise MapManagerError(f"无法读取或解析基准地图清单 {path}：{exc}") from exc
        if not isinstance(data, dict):
            raise MapManagerError(f"基准地图清单格式无效：{path}")
        official_id = str(data.get("official_map_id") or "").strip()
        if official_id:
            ids.add(official_id)
        for item in data.get("baseline_maps") or []:
            if not isinstance(item, dict):
                continue
            mid = str(item.get("map_id") or "").strip()
            muuid = str(item.get("map_uuid") or "").strip()
            if mid:
                ids.add(mid)
            if muuid:
                uuids.add(muuid)
    return frozenset(ids), frozenset(uuids)


def is_protected_map(
    map_id: str,
    map_uuid: str,
    protected_ids: frozenset[str],
    protected_uuids: frozenset[str],
) -> bool:
    return (bool(map_id) and str(map_id) in protected_ids) or (bool(map_uuid) and str(map_uuid) in protected_uuids)


_SSH_HOST_RE = re.compile(r"^(?:[a-zA-Z0-9_][\w.-]*@)?[a-zA-Z0-9_][\w.-]*$")


class MapManagerError(RuntimeError):
    """Structured error raised by map_manager."""


class RemoteClient:
    """Thin SSH wrapper executing stdlib-only helpers & safe read/stage commands on HDU."""

    def __init__(self, ssh_host: str, *, runner: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> None:
        cleaned = (ssh_host or "").strip()
        if not _SSH_HOST_RE.fullmatch(cleaned):
            raise MapManagerError(f"非法 SSH 主机别名：{ssh_host!r}")
        self.ssh_host = cleaned
        self._runner = runner

    def _exec_json(self, op: dict[str, Any], *, timeout: int = 90) -> dict[str, Any]:
        helper_b64 = base64.b64encode(_REMOTE_RPC_HELPER.encode("utf-8")).decode("ascii")
        remote_cmd = f"python3 -c 'import base64;exec(base64.b64decode(\"{helper_b64}\"))'"
        cmd = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", self.ssh_host, remote_cmd]
        res = self._runner(
            cmd,
            input=json.dumps(op, ensure_ascii=False).encode("utf-8"),
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode != 0:
            err = (res.stderr or b"").decode("utf-8", "replace").strip()
            raise MapManagerError(f"SSH 执行失败（rc={res.returncode}）：{err or 'no stderr'}")
        lines = [ln for ln in (res.stdout or b"").decode("utf-8", "replace").splitlines() if ln.strip()]
        if not lines:
            raise MapManagerError("远端返回为空。")
        try:
            return json.loads(lines[-1])
        except ValueError as exc:
            raise MapManagerError(f"远端 JSON 解析失败：{lines[-1][:200]}") from exc

    def rpc(self, service: str, method: str, body: dict[str, Any] | None = None, *, timeout: int = 60) -> dict[str, Any]:
        return self._exec_json(
            {"action": "rpc", "service": service, "method": method, "body": body or {}, "timeout": timeout},
            timeout=timeout + 15,
        )

    def stream_map_tar_gz(self, map_id: str, *, timeout: int = 240) -> bytes:
        if not re.fullmatch(r"\d+", str(map_id)):
            raise MapManagerError(f"非法 map_id：{map_id!r}")
        src_dir = f"{MAP_MANAGER_ROOT}/{map_id}"
        remote_cmd = f"set -eu; test -d {src_dir}; tar -czf - -C {src_dir} ."
        res = self._runner(
            ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", self.ssh_host, remote_cmd],
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode != 0:
            err = (res.stderr or b"").decode("utf-8", "replace").strip()
            raise MapManagerError(f"读取地图目录打包失败（map_id={map_id}, rc={res.returncode}）：{err}")
        if not res.stdout:
            raise MapManagerError(f"读取地图归档为空（map_id={map_id}）。")
        return res.stdout

    def stage_map_dir(self, stage_name: str, tar_bytes: bytes, expected_md5: str, *, timeout: int = 240) -> str:
        if not stage_name.startswith(STAGE_PREFIX) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", stage_name):
            raise MapManagerError(f"非法暂存目录名：{stage_name!r}")
        if not re.fullmatch(r"[0-9a-f]{32}", expected_md5.lower()):
            raise MapManagerError(f"非法 MD5：{expected_md5!r}")
        stage_dir = f"{REMOTE_TMP_DIR}/{stage_name}"
        tar_path = f"{stage_dir}.tar.gz"
        shell = (
            "set -eu; umask 022; "
            f"rm -rf -- {stage_dir} {tar_path}; "
            f"mkdir -p -- {stage_dir}; "
            f"cat > {tar_path}; "
            f"echo '{expected_md5.lower()}  {tar_path}' | md5sum -c - >/dev/null; "
            f"tar -xzf {tar_path} -C {stage_dir}; "
            f"rm -f -- {tar_path}; "
            f"chmod -R a+rX -- {stage_dir}"
        )
        res = self._runner(
            ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", self.ssh_host, shell],
            input=tar_bytes,
            capture_output=True,
            timeout=timeout,
            check=False,
        )
        if res.returncode != 0:
            err = (res.stderr or b"").decode("utf-8", "replace").strip()
            raise MapManagerError(f"上传并解压临时地图目录失败（rc={res.returncode}）：{err}")
        return stage_dir

    def remove_tmp_dir(self, stage_name: str) -> None:
        if not stage_name.startswith(STAGE_PREFIX) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", stage_name):
            return
        stage_dir = f"{REMOTE_TMP_DIR}/{stage_name}"
        tar_path = f"{stage_dir}.tar.gz"
        res = self._runner(
            ["ssh", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=6", self.ssh_host, f"rm -rf -- {stage_dir} {tar_path}"],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if res.returncode != 0:
            err = (res.stderr or b"").decode("utf-8", "replace").strip()
            print(f"[warn] 清理临时地图目录失败 {stage_dir} (rc={res.returncode}): {err}", file=sys.stderr)


def _require_rpc_ok(label: str, resp: dict[str, Any]) -> dict[str, Any]:
    if not resp.get("ok"):
        raise MapManagerError(
            f"{label} 失败：HTTP {resp.get('http_status')} {json.dumps(resp.get('payload'), ensure_ascii=False)[:300]}"
        )
    return resp.get("payload") or {}


def query_status(
    client: RemoteClient,
    *,
    protected_ids: frozenset[str] | None = None,
    protected_uuids: frozenset[str] | None = None,
) -> dict[str, Any]:
    if protected_ids is None or protected_uuids is None:
        protected_ids, protected_uuids = load_protected_baseline()
    cur_payload = _require_rpc_ok(
        "GetCurrentWorkingMap",
        client.rpc("mapping", "GetCurrentWorkingMap", {"command": "MappingCommand_GET_CURRENT_WORKING_MAP"}),
    )
    res_payload = _require_rpc_ok(
        "GetResourceList(MAP)",
        client.rpc("resource", "GetResourceList", {"resource_type": RESOURCE_TYPE_MAP}),
    )
    mm_payload = _require_rpc_ok(
        "GetResourceMaps",
        client.rpc("mapping", "GetResourceMaps", {}),
    )
    cur_data = cur_payload.get("data") or {}
    current_id = str(cur_data.get("map_id") or "")
    current_uuid = str(cur_data.get("map_uuid") or "")

    merged: dict[str, dict[str, Any]] = {}

    for item in res_payload.get("resources") or []:
        muuid = str(item.get("resource_uuid") or "")
        rpath = str(item.get("resource_path") or "")
        mid = _extract_map_id_from_path(rpath)
        key = muuid or mid
        extra = item.get("map_extra_info") or {}
        merged[key] = {
            "map_id": mid,
            "map_uuid": muuid,
            "map_name": str(item.get("resource_name") or ""),
            "resource_version": str(item.get("resource_version") or ""),
            "resource_path": rpath,
            "points_count": _count_navi_points(extra.get("topology_info")),
            "in_resource_manager": True,
            "in_map_manager": False,
            "resource_map_info": {
                "map_id": int(mid) if re.fullmatch(r"\d+", mid) else mid,
                "map_name": str(item.get("resource_name") or ""),
                "map_version": str(item.get("resource_version") or ""),
                "map_path": rpath,
                "map_info": str(extra.get("map_info") or ""),
                "topology_info": str(extra.get("topology_info") or ""),
                "map_uuid": muuid,
            },
        }

    for item in mm_payload.get("maps") or []:
        muuid = str(item.get("map_uuid") or "")
        mid = str(item.get("map_id") or "")
        matched_key = next(
            (
                k for k, v in merged.items()
                if (muuid and v.get("map_uuid") == muuid) or (mid and v.get("map_id") == mid)
            ),
            None,
        )
        key = matched_key or muuid or mid
        entry = merged.setdefault(
            key,
            {
                "map_id": mid,
                "map_uuid": muuid,
                "map_name": str(item.get("map_name") or ""),
                "resource_version": str(item.get("map_version") or ""),
                "resource_path": str(item.get("map_path") or ""),
                "points_count": _count_navi_points(item.get("topology_info")),
                "in_resource_manager": False,
                "in_map_manager": True,
                "resource_map_info": dict(item),
            },
        )
        entry["map_id"] = mid or entry["map_id"]
        entry["map_uuid"] = muuid or entry["map_uuid"]
        entry["map_name"] = str(item.get("map_name") or "") or entry["map_name"]
        entry["resource_version"] = str(item.get("map_version") or "") or entry["resource_version"]
        entry["resource_path"] = str(item.get("map_path") or "") or entry["resource_path"]
        entry["in_map_manager"] = True
        entry["resource_map_info"] = dict(item)
        if entry["points_count"] is None:
            entry["points_count"] = _count_navi_points(item.get("topology_info"))

    maps = []
    for entry in sorted(merged.values(), key=lambda x: (x["map_id"], x["map_uuid"])):
        entry["is_current"] = (
            (bool(current_id) and entry["map_id"] == current_id)
            or (bool(current_uuid) and entry["map_uuid"] == current_uuid)
        )
        entry["is_protected_baseline"] = is_protected_map(
            entry["map_id"], entry["map_uuid"], protected_ids, protected_uuids
        )
        maps.append(entry)

    return {
        "ok": True,
        "current_map_id": current_id,
        "current_map_uuid": current_uuid,
        "official_map_id": OFFICIAL_MAP_ID,
        "official_map_uuid": OFFICIAL_MAP_UUID,
        "maps": maps,
    }


def _file_hashes(data: bytes) -> tuple[str, str]:
    return hashlib.md5(data).hexdigest(), hashlib.sha256(data).hexdigest()


def _write_json_lf(path: Path, obj: dict[str, Any]) -> None:
    text = json.dumps(obj, ensure_ascii=False, indent=2) + "\n"
    path.write_bytes(text.encode("utf-8"))


def _validate_map_tar_gz(data: bytes) -> int:
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tf:
            names = tf.getnames()
    except (tarfile.TarError, OSError) as exc:
        raise MapManagerError(f"地图归档 tar.gz 校验失败：{exc}") from exc
    if not names:
        raise MapManagerError("地图归档内无任何文件。")
    normalized = {n.lstrip("./") for n in names}
    if not any(marker in normalized for marker in EXPECTED_MAP_MARKERS):
        raise MapManagerError(f"地图归档缺少核心地图文件（期望至少含其一：{', '.join(EXPECTED_MAP_MARKERS)}）。")
    return len(names)


def export_single_map(
    client: RemoteClient,
    entry: dict[str, Any],
    out_dir: Path,
    *,
    bindings_path: Path | None = None,
) -> dict[str, Any]:
    mid = str(entry.get("map_id") or "")
    muuid = str(entry.get("map_uuid") or "")
    if not re.fullmatch(r"\d+", mid):
        raise MapManagerError(f"地图缺少有效数字 map_id，无法导出：{entry}")

    data = client.stream_map_tar_gz(mid)
    member_count = _validate_map_tar_gz(data)
    local_md5, local_sha256 = _file_hashes(data)

    out_dir.mkdir(parents=True, exist_ok=True)
    archive_path = out_dir / ARCHIVE_FILENAME
    archive_path.write_bytes(data)

    bpath = bindings_path if bindings_path is not None else DEFAULT_BINDINGS_PATH
    bindings_copied = False
    if bpath.is_file():
        try:
            bdata = json.loads(bpath.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            bdata = {}
        if mid and str(bdata.get("map_id") or "") == mid:
            dst_b = out_dir / "bindings-hotel.json"
            dst_b.write_bytes(bpath.read_bytes().replace(b"\r\n", b"\n"))
            bindings_copied = True

    resource_map_info = dict(entry.get("resource_map_info") or {})
    if not resource_map_info:
        resource_map_info = {
            "map_id": int(mid),
            "map_name": str(entry.get("map_name") or ""),
            "map_version": str(entry.get("resource_version") or ""),
            "map_path": str(entry.get("resource_path") or f"{MAP_MANAGER_ROOT}/{mid}/"),
            "map_uuid": muuid,
        }

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "exported_at": _iso_now(),
        "export_method": "readonly_tar_gz_stream",
        "map_id": mid,
        "map_uuid": muuid,
        "map_name": entry.get("map_name") or "",
        "resource_version": entry.get("resource_version") or "",
        "points_count": entry.get("points_count"),
        "archive_filename": ARCHIVE_FILENAME,
        "archive_size_bytes": len(data),
        "member_count": member_count,
        "md5": local_md5,
        "sha256": local_sha256,
        "bindings_copied": bindings_copied,
        "resource_map_info": resource_map_info,
        "backup_dir": str(out_dir),
    }
    _write_json_lf(out_dir / MANIFEST_NAME, manifest)
    return manifest


def _set_working_map(client: RemoteClient, map_id: str, map_uuid: str) -> None:
    if not re.fullmatch(r"\d+", str(map_id)):
        raise MapManagerError(f"非法 map_id：{map_id!r}")
    _require_rpc_ok(
        f"SetCurrentWorkingMap({map_id})",
        client.rpc(
            "mapping",
            "SetCurrentWorkingMap",
            {
                "command": "MappingCommand_SET_CURRENT_WORKING_MAP",
                "map_id": int(map_id),
                "map_uuid": str(map_uuid),
            },
        ),
    )
    after = _require_rpc_ok(
        "GetCurrentWorkingMap(verify)",
        client.rpc("mapping", "GetCurrentWorkingMap", {"command": "MappingCommand_GET_CURRENT_WORKING_MAP"}),
    )
    actual_id = str((after.get("data") or {}).get("map_id") or "")
    if actual_id != str(map_id):
        raise MapManagerError(f"切换工作图后校验失败：期望 {map_id}，实际 {actual_id}")


def _delete_custom_map(
    client: RemoteClient,
    entry: dict[str, Any],
    *,
    protected_ids: frozenset[str],
    protected_uuids: frozenset[str],
    official_map_id: str,
) -> dict[str, Any]:
    mid = str(entry.get("map_id") or "")
    muuid = str(entry.get("map_uuid") or "")
    name = str(entry.get("map_name") or "")
    if mid == str(official_map_id) or is_protected_map(mid, muuid, protected_ids, protected_uuids):
        raise MapManagerError(f"REFUSED_PROTECTED_BASELINE_MAP: 禁止删除基线保护地图 {name!r} (map_id={mid}, uuid={muuid})")

    used: list[str] = []
    if entry.get("in_resource_manager") and muuid:
        _require_rpc_ok(
            f"DeleteResource({name or mid})",
            client.rpc(
                "resource",
                "DeleteResource",
                {
                    "resource_type": RESOURCE_TYPE_MAP,
                    "resource_id": 0,
                    "resource_uuid": muuid,
                    "resource_name": name,
                    "is_force": True,
                },
            ),
        )
        used.append("ResourceService/DeleteResource")

    mm_after = _require_rpc_ok("GetResourceMaps(verify)", client.rpc("mapping", "GetResourceMaps", {}))
    still_there = any(
        (mid and str(m.get("map_id") or "") == mid) or (muuid and str(m.get("map_uuid") or "") == muuid)
        for m in (mm_after.get("maps") or [])
    )
    if still_there and re.fullmatch(r"\d+", mid):
        _require_rpc_ok(
            f"DeleteMap({mid})",
            client.rpc(
                "mapping",
                "DeleteMap",
                {
                    "command": "MappingCommand_DELETE_MAP",
                    "map_id": int(mid),
                    "map_uuid": muuid,
                },
            ),
        )
        used.append("MappingService/DeleteMap")

    return {"map_id": mid, "map_uuid": muuid, "map_name": name, "methods": used}


def run_exit_restore(
    client: RemoteClient,
    *,
    official_map_id: str = OFFICIAL_MAP_ID,
    official_map_uuid: str = OFFICIAL_MAP_UUID,
    backup_root: Path = DEFAULT_BACKUP_ROOT,
    skip_export: bool = False,
    dry_run: bool = False,
    protected_ids: frozenset[str] | None = None,
    protected_uuids: frozenset[str] | None = None,
    bindings_path: Path | None = None,
) -> dict[str, Any]:
    if protected_ids is None or protected_uuids is None:
        protected_ids, protected_uuids = load_protected_baseline()
    before = query_status(client, protected_ids=protected_ids, protected_uuids=protected_uuids)
    custom_maps = [m for m in before["maps"] if not m["is_protected_baseline"]]

    for m in before["maps"]:
        if m["map_id"] == str(official_map_id) and m["map_uuid"]:
            official_map_uuid = m["map_uuid"]
            break

    report: dict[str, Any] = {
        "ok": True,
        "dry_run": dry_run,
        "official_map_id": str(official_map_id),
        "official_map_uuid": official_map_uuid,
        "before_current_map_id": before["current_map_id"],
        "custom_maps_found": [
            {"map_id": m["map_id"], "map_uuid": m["map_uuid"], "map_name": m["map_name"]}
            for m in custom_maps
        ],
        "exported": [],
        "switched_to_official": False,
        "deleted": [],
    }

    if dry_run:
        report["would_switch"] = before["current_map_id"] != str(official_map_id)
        report["would_export"] = (not skip_export) and bool(custom_maps)
        report["would_delete"] = bool(custom_maps)
        return report

    # Step A: Export ALL custom maps before any switch or delete.
    if not skip_export:
        stamp = _utc_stamp()
        for entry in custom_maps:
            folder = backup_root / f"{_safe_slug(entry['map_name'])}-{entry['map_id'] or 'nouuid'}-{stamp}"
            manifest = export_single_map(client, entry, folder, bindings_path=bindings_path)
            report["exported"].append(manifest)

    # Step B: Switch active map back to official map and verify.
    if before["current_map_id"] != str(official_map_id):
        _set_working_map(client, str(official_map_id), official_map_uuid)
        report["switched_to_official"] = True

    # Step C: Delete every custom (non-protected) map.
    for entry in custom_maps:
        deleted = _delete_custom_map(
            client,
            entry,
            protected_ids=protected_ids,
            protected_uuids=protected_uuids,
            official_map_id=str(official_map_id),
        )
        report["deleted"].append(deleted)

    # Step D: Final read-only audit.
    after = query_status(client, protected_ids=protected_ids, protected_uuids=protected_uuids)
    remaining_custom = [m for m in after["maps"] if not m["is_protected_baseline"]]
    report["after_current_map_id"] = after["current_map_id"]
    report["remaining_custom_maps"] = [
        {"map_id": m["map_id"], "map_uuid": m["map_uuid"], "map_name": m["map_name"]}
        for m in remaining_custom
    ]
    report["ok"] = (after["current_map_id"] == str(official_map_id)) and (not remaining_custom)
    if not report["ok"]:
        raise MapManagerError(
            f"离场地图恢复复核未通过：active={after['current_map_id']}, remaining_custom={len(remaining_custom)}"
        )
    return report


def _resolve_latest_backup_dir(backup_root: Path, protected_ids: frozenset[str]) -> Path:
    if not backup_root.is_dir():
        raise MapManagerError(f"未找到地图备份目录：{backup_root}")
    candidates: list[tuple[str, bool, Path]] = []
    for manifest_path in backup_root.rglob(MANIFEST_NAME):
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        mid = str(data.get("map_id") or "")
        is_custom = bool(mid) and mid not in protected_ids
        exported_at = str(data.get("exported_at") or "")
        candidates.append((exported_at, is_custom, manifest_path.parent))
    if not candidates:
        raise MapManagerError(f"备份目录下未找到 {MANIFEST_NAME}：{backup_root}")
    custom_only = [c for c in candidates if c[1]]
    pool = custom_only or candidates
    pool.sort(key=lambda item: (item[0], str(item[2])), reverse=True)
    return pool[0][2]


def _normalize_resource_map_info(raw_info: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    info = dict(raw_info or {})
    mid = str(info.get("map_id") or manifest.get("map_id") or "")
    if re.fullmatch(r"\d+", mid):
        info["map_id"] = int(mid)
    info.setdefault("map_name", str(manifest.get("map_name") or ""))
    info.setdefault("map_version", str(manifest.get("resource_version") or ""))
    info.setdefault("map_uuid", str(manifest.get("map_uuid") or ""))
    return info


_MAP_PATH_RE = re.compile(r"/agibot/data/var/MapManagerModule/\d+")


def clone_backup(
    src_backup_dir: Path,
    dst_backup_dir: Path,
    *,
    new_name: str,
    keep_points: list[str] | None = None,
    clear_points: bool = False,
    clear_regions: bool = False,
    new_map_id: str | None = None,
    new_map_uuid: str | None = None,
    protected_ids: frozenset[str] | None = None,
    protected_uuids: frozenset[str] | None = None,
) -> dict[str, Any]:
    """Clone a verified local map backup into an independent custom map backup."""
    if protected_ids is None or protected_uuids is None:
        protected_ids, protected_uuids = load_protected_baseline()
    if not (new_name or "").strip():
        raise MapManagerError("克隆地图名称不能为空。")

    src_manifest_path = src_backup_dir / MANIFEST_NAME
    if not src_manifest_path.is_file():
        raise MapManagerError(f"缺少源备份清单：{src_manifest_path}")
    src_manifest = json.loads(src_manifest_path.read_text(encoding="utf-8"))
    src_archive = src_backup_dir / str(src_manifest.get("archive_filename") or ARCHIVE_FILENAME)
    if not src_archive.is_file():
        raise MapManagerError(f"缺少源备份归档：{src_archive}")
    raw = src_archive.read_bytes()
    src_md5, src_sha256 = _file_hashes(raw)
    if src_md5 != str(src_manifest.get("md5") or "").lower():
        raise MapManagerError("源备份 MD5 校验失败。")
    if src_sha256 != str(src_manifest.get("sha256") or "").lower():
        raise MapManagerError("源备份 SHA-256 校验失败。")

    src_id = str(src_manifest.get("map_id") or "")
    src_uuid = str(src_manifest.get("map_uuid") or "")
    mid = str(new_map_id or int(time.time() * 1000))
    muuid = str(new_map_uuid or uuid.uuid4())
    if not re.fullmatch(r"\d+", mid):
        raise MapManagerError(f"非法新 map_id：{mid!r}")
    if mid == src_id or muuid == src_uuid or is_protected_map(mid, muuid, protected_ids, protected_uuids):
        raise MapManagerError("克隆生成的新 map_id/map_uuid 与源图或基线保护图冲突。")

    new_map_dir = f"{MAP_MANAGER_ROOT}/{mid}"
    new_map_path = f"{new_map_dir}/"

    # Rewrite internal map path references in occupancy_map.yaml and index.txt.
    out_buf = io.BytesIO()
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf_in, \
            tarfile.open(fileobj=out_buf, mode="w:gz") as tf_out:
        for member in tf_in.getmembers():
            if member.isfile():
                data = tf_in.extractfile(member).read()
                base_name = member.name.lstrip("./")
                if base_name in ("occupancy_map.yaml", "index.txt"):
                    text = data.decode("utf-8", "replace")
                    text = _MAP_PATH_RE.sub(new_map_dir, text)
                    data = text.encode("utf-8")
                info = tarfile.TarInfo(name=member.name)
                info.size = len(data)
                info.mode = member.mode
                info.mtime = member.mtime
                tf_out.addfile(info, io.BytesIO(data))
            else:
                tf_out.addfile(member)
    cloned_bytes = out_buf.getvalue()
    member_count = _validate_map_tar_gz(cloned_bytes)
    new_md5, new_sha256 = _file_hashes(cloned_bytes)

    # Rebuild ResourceMapInfo with fresh identity & filtered topology.
    rmi = dict(src_manifest.get("resource_map_info") or {})
    rmi["map_id"] = int(mid)
    rmi["map_uuid"] = muuid
    rmi["map_name"] = new_name.strip()
    rmi["map_version"] = mid
    rmi["map_path"] = new_map_path
    rmi["source_type"] = "RESOURCE_SOURCE_CUSTOM"
    rmi["map_package_md5"] = ""
    rmi["map_files_fingerprint"] = ""
    rmi["map_files_revision"] = 1
    rmi["map_package_revision"] = 0

    try:
        map_info_obj = json.loads(rmi.get("map_info") or "{}")
    except ValueError:
        map_info_obj = {}
    if isinstance(map_info_obj, dict):
        map_info_obj["map_path"] = new_map_path
        if isinstance(map_info_obj.get("index"), (int, float)):
            map_info_obj["index"] = int(map_info_obj["index"]) + 2
        rmi["map_info"] = json.dumps(map_info_obj, ensure_ascii=False, separators=(",", ":"))

    points_count = None
    regions_count = None
    try:
        topo_obj = json.loads(rmi.get("topology_info") or "[]")
    except ValueError:
        topo_obj = []
    if isinstance(topo_obj, list) and topo_obj and isinstance(topo_obj[0], dict):
        tmsg = topo_obj[0].get("topo_msg")
        if isinstance(tmsg, dict):
            if clear_points:
                tmsg["navi_points"] = []
                tmsg["cur_point_id"] = 0
            elif keep_points is not None:
                allow = set(keep_points)
                kept = [p for p in (tmsg.get("navi_points") or []) if isinstance(p, dict) and p.get("name") in allow]
                tmsg["navi_points"] = kept
                tmsg["cur_point_id"] = max((int(p.get("id") or 0) for p in kept), default=0)
            if clear_regions:
                tmsg["regions"] = []
                tmsg["cur_region_id"] = 0
            points_count = len(tmsg.get("navi_points") or [])
            regions_count = len(tmsg.get("regions") or [])
        rmi["topology_info"] = json.dumps(topo_obj, ensure_ascii=False, indent=2)

    dst_backup_dir.mkdir(parents=True, exist_ok=True)
    (dst_backup_dir / ARCHIVE_FILENAME).write_bytes(cloned_bytes)
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "exported_at": _iso_now(),
        "export_method": "cloned_from_local_backup",
        "cloned_from_map_id": src_id,
        "cloned_from_map_uuid": src_uuid,
        "map_id": mid,
        "map_uuid": muuid,
        "map_name": new_name.strip(),
        "resource_version": mid,
        "points_count": points_count,
        "regions_count": regions_count,
        "archive_filename": ARCHIVE_FILENAME,
        "archive_size_bytes": len(cloned_bytes),
        "member_count": member_count,
        "md5": new_md5,
        "sha256": new_sha256,
        "bindings_copied": False,
        "resource_map_info": rmi,
        "backup_dir": str(dst_backup_dir),
    }
    _write_json_lf(dst_backup_dir / MANIFEST_NAME, manifest)
    return manifest


def run_import(
    client: RemoteClient,
    backup_dir: Path,
    *,
    activate: bool = False,
    restore_bindings: bool = False,
    dry_run: bool = False,
    bindings_path: Path | None = None,
    protected_ids: frozenset[str] | None = None,
    protected_uuids: frozenset[str] | None = None,
) -> dict[str, Any]:
    if protected_ids is None or protected_uuids is None:
        protected_ids, protected_uuids = load_protected_baseline()
    manifest_path = backup_dir / MANIFEST_NAME
    if not manifest_path.is_file():
        raise MapManagerError(f"缺少备份清单：{manifest_path}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    archive_path = backup_dir / str(manifest.get("archive_filename") or ARCHIVE_FILENAME)
    if not archive_path.is_file():
        raise MapManagerError(f"缺少备份归档文件：{archive_path}")
    raw = archive_path.read_bytes()
    local_md5, local_sha256 = _file_hashes(raw)
    if local_md5 != str(manifest.get("md5") or "").lower():
        raise MapManagerError(f"本地备份 MD5 校验失败：{local_md5} != {manifest.get('md5')}")
    if local_sha256 != str(manifest.get("sha256") or "").lower():
        raise MapManagerError(f"本地备份 SHA-256 校验失败：{local_sha256} != {manifest.get('sha256')}")

    target_id = str(manifest.get("map_id") or "")
    target_uuid = str(manifest.get("map_uuid") or "")
    before = query_status(client, protected_ids=protected_ids, protected_uuids=protected_uuids)
    already_present = any(
        (target_uuid and m["map_uuid"] == target_uuid) or (target_id and m["map_id"] == target_id)
        for m in before["maps"]
    )
    report: dict[str, Any] = {
        "ok": True,
        "dry_run": dry_run,
        "backup_dir": str(backup_dir),
        "map_id": target_id,
        "map_uuid": target_uuid,
        "map_name": manifest.get("map_name") or "",
        "already_present": already_present,
        "imported": False,
        "activated": False,
        "bindings_restored": False,
    }
    if dry_run:
        return report

    if not already_present:
        stage_name = _safe_stage_name(target_uuid or target_id)
        stage_dir = client.stage_map_dir(stage_name, raw, local_md5)
        try:
            map_info_payload = _normalize_resource_map_info(manifest.get("resource_map_info") or {}, manifest)
            _require_rpc_ok(
                f"ImportResourceMap({report['map_name'] or target_id})",
                client.rpc(
                    "mapping",
                    "ImportResourceMap",
                    {"map": map_info_payload, "src_map_path": stage_dir},
                    timeout=180,
                ),
            )
            report["imported"] = True
        finally:
            try:
                client.remove_tmp_dir(stage_name)
            except Exception as exc:
                print(f"[warn] 清理临时地图目录异常 {stage_name}: {exc}", file=sys.stderr)

        after = query_status(client, protected_ids=protected_ids, protected_uuids=protected_uuids)
        present_after = [
            m for m in after["maps"]
            if (target_uuid and m["map_uuid"] == target_uuid) or (target_id and m["map_id"] == target_id)
        ]
        if not present_after:
            raise MapManagerError(f"导入后未在机器人地图列表检测到：{report['map_name']} ({target_uuid})")
        target_id = present_after[0]["map_id"] or target_id
        target_uuid = present_after[0]["map_uuid"] or target_uuid
        report["map_id"] = target_id
        report["map_uuid"] = target_uuid

    if activate:
        _set_working_map(client, target_id, target_uuid)
        report["activated"] = True

    if restore_bindings:
        src_b = backup_dir / "bindings-hotel.json"
        if src_b.is_file():
            dst_b = bindings_path if bindings_path is not None else DEFAULT_BINDINGS_PATH
            dst_b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_b, dst_b)
            report["bindings_restored"] = True

    return report


def _status_for_output(data: dict[str, Any]) -> dict[str, Any]:
    slim_maps = [{k: v for k, v in m.items() if k != "resource_map_info"} for m in data["maps"]]
    return {**data, "maps": slim_maps}


def _manifest_for_output(manifest: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in manifest.items() if k != "resource_map_info"}


def _print_status(data: dict[str, Any]) -> None:
    print(f"当前工作图：map_id={data['current_map_id']} uuid={data['current_map_uuid']}")
    for m in data["maps"]:
        flags = []
        if m["is_current"]:
            flags.append("当前")
        if m["is_protected_baseline"]:
            flags.append("基线保护")
        else:
            flags.append("自定义")
        pts = "?" if m["points_count"] is None else str(m["points_count"])
        print(
            f"  - [{','.join(flags)}] {m['map_name']} | map_id={m['map_id']} "
            f"| uuid={m['map_uuid']} | points={pts}"
        )


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="机器人原厂地图安全备份/切回/删除/恢复工具（零崩溃 NFS 方案）")
    sub = p.add_subparsers(dest="cmd", required=True)

    p_st = sub.add_parser("status", help="只读查看机器人地图列表与当前工作图")
    p_st.add_argument("--ssh-host", default=DEFAULT_SSH_HOST)
    p_st.add_argument("--json", action="store_true")

    p_ex = sub.add_parser("export", help="通过只读 tar.gz 流导出地图并校验 MD5/SHA-256")
    p_ex.add_argument("--ssh-host", default=DEFAULT_SSH_HOST)
    sel = p_ex.add_mutually_exclusive_group(required=True)
    sel.add_argument("--map-id")
    sel.add_argument("--map-uuid")
    sel.add_argument("--map-name")
    sel.add_argument("--all-custom", action="store_true")
    p_ex.add_argument("--out-dir", type=Path, default=None)
    p_ex.add_argument("--json", action="store_true")

    p_exit = sub.add_parser("exit-restore", help="离场：先备份自定义地图 -> 切回官方图 -> 删除自定义地图 -> 审计")
    p_exit.add_argument("--ssh-host", default=DEFAULT_SSH_HOST)
    p_exit.add_argument("--official-map-id", default=OFFICIAL_MAP_ID)
    p_exit.add_argument("--official-map-uuid", default=OFFICIAL_MAP_UUID)
    p_exit.add_argument("--backup-root", type=Path, default=DEFAULT_BACKUP_ROOT)
    p_exit.add_argument("--skip-export", action="store_true")
    p_exit.add_argument("--dry-run", action="store_true")
    p_exit.add_argument("--json", action="store_true")

    p_im = sub.add_parser("import", help="次日进场：从本机备份经共享 NFS + ImportResourceMap 导入自定义地图")
    p_im.add_argument("--ssh-host", default=DEFAULT_SSH_HOST)
    src = p_im.add_mutually_exclusive_group(required=True)
    src.add_argument("--backup-dir", type=Path)
    src.add_argument("--latest", action="store_true")
    p_im.add_argument("--backup-root", type=Path, default=DEFAULT_BACKUP_ROOT)
    p_im.add_argument("--activate", action="store_true")
    p_im.add_argument("--restore-bindings", action="store_true")
    p_im.add_argument("--dry-run", action="store_true")
    p_im.add_argument("--json", action="store_true")

    p_cl = sub.add_parser("clone", help="从本地备份克隆为独立自定义地图（可筛选点位/保留虚拟墙，可选直接导入并激活）")
    p_cl.add_argument("--src-backup-dir", type=Path, required=True)
    p_cl.add_argument("--new-name", required=True)
    p_cl.add_argument("--out-dir", type=Path, default=None)
    p_cl.add_argument("--keep-point", action="append", default=None, help="保留的旧点位名称（可多次传入）")
    p_cl.add_argument("--clear-points", action="store_true")
    p_cl.add_argument("--clear-regions", action="store_true")
    p_cl.add_argument("--import", dest="do_import", action="store_true")
    p_cl.add_argument("--activate", action="store_true")
    p_cl.add_argument("--ssh-host", default=DEFAULT_SSH_HOST)
    p_cl.add_argument("--json", action="store_true")

    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    client = RemoteClient(args.ssh_host)
    protected_ids, protected_uuids = load_protected_baseline()
    try:
        if args.cmd == "status":
            data = query_status(client, protected_ids=protected_ids, protected_uuids=protected_uuids)
            if args.json:
                print(json.dumps(_status_for_output(data), ensure_ascii=False))
            else:
                _print_status(data)
            return 0

        if args.cmd == "export":
            st = query_status(client, protected_ids=protected_ids, protected_uuids=protected_uuids)
            if args.all_custom:
                targets = [m for m in st["maps"] if not m["is_protected_baseline"]]
            elif args.map_id:
                targets = [m for m in st["maps"] if m["map_id"] == str(args.map_id)]
            elif args.map_uuid:
                targets = [m for m in st["maps"] if m["map_uuid"] == str(args.map_uuid)]
            else:
                targets = [m for m in st["maps"] if m["map_name"] == str(args.map_name)]
            if not targets:
                if args.all_custom:
                    out = {"ok": True, "exported": [], "note": "no custom maps found"}
                    print(json.dumps(out, ensure_ascii=False) if args.json else "未发现需要导出的自定义地图。")
                    return 0
                raise MapManagerError("未匹配到指定地图。")

            exported = []
            stamp = _utc_stamp()
            for entry in targets:
                if args.out_dir is not None and len(targets) == 1:
                    dest = args.out_dir.resolve()
                elif args.out_dir is not None:
                    dest = args.out_dir.resolve() / f"{_safe_slug(entry['map_name'])}-{entry['map_id']}-{stamp}"
                else:
                    dest = DEFAULT_BACKUP_ROOT / f"{_safe_slug(entry['map_name'])}-{entry['map_id']}-{stamp}"
                exported.append(export_single_map(client, entry, dest))

            if args.json:
                print(json.dumps({"ok": True, "exported": [_manifest_for_output(m) for m in exported]}, ensure_ascii=False))
            else:
                for m in exported:
                    print(
                        f"[ok] 已导出：{m['map_name']} (map_id={m['map_id']}) -> {m['backup_dir']} "
                        f"({m['archive_size_bytes']} bytes, {m['member_count']} files, md5={m['md5']})"
                    )
            return 0

        if args.cmd == "exit-restore":
            out = run_exit_restore(
                client,
                official_map_id=args.official_map_id,
                official_map_uuid=args.official_map_uuid,
                backup_root=args.backup_root.resolve(),
                skip_export=args.skip_export,
                dry_run=args.dry_run,
                protected_ids=protected_ids,
                protected_uuids=protected_uuids,
            )
            out["exported"] = [_manifest_for_output(m) for m in out["exported"]]
            if args.json:
                print(json.dumps(out, ensure_ascii=False))
            else:
                if args.dry_run:
                    print(f"[dry-run] 当前工作图={out['before_current_map_id']}，待处理自定义地图={len(out['custom_maps_found'])}")
                    for m in out["custom_maps_found"]:
                        print(f"  - {m['map_name']} (map_id={m['map_id']}, uuid={m['map_uuid']})")
                else:
                    print(
                        f"[ok] 已导出 {len(out['exported'])} 张，切回官方图={out['switched_to_official']}，"
                        f"删除自定义图={len(out['deleted'])}，当前={out['after_current_map_id']}"
                    )
            return 0

        if args.cmd == "import":
            bdir = (
                args.backup_dir.resolve()
                if args.backup_dir is not None
                else _resolve_latest_backup_dir(args.backup_root.resolve(), protected_ids)
            )
            out = run_import(
                client,
                bdir,
                activate=args.activate,
                restore_bindings=args.restore_bindings,
                dry_run=args.dry_run,
                protected_ids=protected_ids,
                protected_uuids=protected_uuids,
            )
            if args.json:
                print(json.dumps(out, ensure_ascii=False))
            else:
                print(
                    f"[ok] 地图 {out['map_name']} (map_id={out['map_id']}): "
                    f"already_present={out['already_present']}, imported={out['imported']}, "
                    f"activated={out['activated']}, bindings_restored={out['bindings_restored']}"
                )
            return 0

        if args.cmd == "clone":
            dest = (
                args.out_dir.resolve()
                if args.out_dir is not None
                else DEFAULT_BACKUP_ROOT / f"{_safe_slug(args.new_name)}-clone-{_utc_stamp()}"
            )
            cloned = clone_backup(
                args.src_backup_dir.resolve(),
                dest,
                new_name=args.new_name,
                keep_points=args.keep_point,
                clear_points=args.clear_points,
                clear_regions=args.clear_regions,
                protected_ids=protected_ids,
                protected_uuids=protected_uuids,
            )
            result: dict[str, Any] = {"ok": True, "cloned": _manifest_for_output(cloned)}
            if args.do_import:
                imported = run_import(
                    client,
                    dest,
                    activate=args.activate,
                    restore_bindings=False,
                    protected_ids=protected_ids,
                    protected_uuids=protected_uuids,
                )
                result["import"] = imported
            if args.json:
                print(json.dumps(result, ensure_ascii=False))
            else:
                print(
                    f"[ok] 已克隆 {cloned['map_name']} (map_id={cloned['map_id']}, uuid={cloned['map_uuid']}, "
                    f"points={cloned['points_count']}, regions={cloned['regions_count']}) -> {dest}"
                )
                if args.do_import:
                    imp = result["import"]
                    print(f"[ok] 已导入机器人：imported={imp['imported']}, activated={imp['activated']}")
            return 0
    except MapManagerError as exc:
        if getattr(args, "json", False):
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"[fail] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
