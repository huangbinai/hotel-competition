"""Offline unit tests for deploy/scripts/hotel_map_manager.py (zero-crash NFS design)."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from deploy.scripts import hotel_daily_cleanup as cleanup
from deploy.scripts import hotel_map_manager as mm


OFFICIAL_ID = mm.OFFICIAL_MAP_ID
OFFICIAL_UUID = mm.OFFICIAL_MAP_UUID
PREEXIST_ID = "1793948502881"
PREEXIST_UUID = "8517e60d-c12e-4e9d-afbd-762d3c0dd3b5"
CUSTOM_ID = "1799000000001"
CUSTOM_UUID = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _make_map_tar_gz() -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content in (("occupancy_map.yaml", b"resolution: 0.05\n"), ("map.pcd", b"PCD")):
            info = tarfile.TarInfo(name=f"./{name}")
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))
    return buf.getvalue()


class FakeClient:
    def __init__(self, *, maps=None, current_id=OFFICIAL_ID, current_uuid=OFFICIAL_UUID,
                 tar_bytes=None, fail_stream=False, keep_in_mm_after_delete_res=False):
        self.maps = list(maps or [
            {"map_id": OFFICIAL_ID, "map_uuid": OFFICIAL_UUID, "map_name": "雷迪森一层(10)",
             "resource_version": "v1", "resource_path": f"{mm.MAP_MANAGER_ROOT}/{OFFICIAL_ID}/",
             "in_resource_manager": True, "in_map_manager": True},
            {"map_id": PREEXIST_ID, "map_uuid": PREEXIST_UUID, "map_name": "111",
             "resource_version": "v1", "resource_path": f"{mm.MAP_MANAGER_ROOT}/{PREEXIST_ID}/",
             "in_resource_manager": True, "in_map_manager": True},
            {"map_id": CUSTOM_ID, "map_uuid": CUSTOM_UUID, "map_name": "酒店自扫新图",
             "resource_version": "v2", "resource_path": f"{mm.MAP_MANAGER_ROOT}/{CUSTOM_ID}/",
             "in_resource_manager": True, "in_map_manager": True},
        ])
        self.current_id = current_id
        self.current_uuid = current_uuid
        self.tar_bytes = tar_bytes if tar_bytes is not None else _make_map_tar_gz()
        self.fail_stream = fail_stream
        self.keep_in_mm_after_delete_res = keep_in_mm_after_delete_res
        self.calls: list[tuple[str, str, dict]] = []
        self.staged: list[tuple[str, int, str]] = []
        self.removed_dirs: list[str] = []
        self.imported_meta: dict | None = None

    def _ok(self, payload: dict) -> dict:
        return {"http_status": 200, "ok": True, "payload": {"header": {"code": "0"}, **payload}}

    def rpc(self, service: str, method: str, body: dict | None = None, *, timeout: int = 60) -> dict:
        body = body or {}
        assert method not in ("ExportResource", "ResourceMigrationOut"), "Must never call unsafe map RPC!"
        self.calls.append((service, method, body))
        if service == "mapping" and method == "GetCurrentWorkingMap":
            return self._ok({"data": {"map_id": self.current_id, "map_uuid": self.current_uuid}})
        if service == "resource" and method == "GetResourceList":
            return self._ok({"resources": [
                {
                    "resource_uuid": m["map_uuid"],
                    "resource_name": m["map_name"],
                    "resource_version": m["resource_version"],
                    "resource_path": m["resource_path"],
                    "map_extra_info": {"topology_info": json.dumps([{"topo_msg": {"navi_points": [{"id": 1}]}}])},
                }
                for m in self.maps if m.get("in_resource_manager", True)
            ]})
        if service == "mapping" and method == "GetResourceMaps":
            return self._ok({"maps": [
                {
                    "map_id": m["map_id"],
                    "map_uuid": m["map_uuid"],
                    "map_name": m["map_name"],
                    "map_version": m["resource_version"],
                    "map_path": m["resource_path"],
                    "map_info": "{}",
                    "topology_info": "[]",
                }
                for m in self.maps if m.get("in_map_manager", True)
            ]})
        if service == "mapping" and method == "SetCurrentWorkingMap":
            self.current_id = str(body["map_id"])
            self.current_uuid = str(body["map_uuid"])
            return self._ok({"data": {}})
        if service == "resource" and method == "DeleteResource":
            target_uuid = body["resource_uuid"]
            if self.keep_in_mm_after_delete_res:
                for m in self.maps:
                    if m["map_uuid"] == target_uuid:
                        m["in_resource_manager"] = False
            else:
                self.maps = [m for m in self.maps if m["map_uuid"] != target_uuid]
            return self._ok({})
        if service == "mapping" and method == "DeleteMap":
            target_id = str(body["map_id"])
            self.maps = [m for m in self.maps if m["map_id"] != target_id]
            return self._ok({"data": {}})
        if service == "mapping" and method == "ImportResourceMap":
            assert body["src_map_path"].startswith(f"{mm.REMOTE_TMP_DIR}/{mm.STAGE_PREFIX}")
            if self.imported_meta:
                self.maps.append(dict(self.imported_meta))
            return self._ok({})
        raise AssertionError(f"Unexpected RPC {service}.{method}({body})")

    def stream_map_tar_gz(self, map_id: str, *, timeout: int = 240) -> bytes:
        if self.fail_stream:
            raise mm.MapManagerError("stream failed")
        return self.tar_bytes

    def stage_map_dir(self, stage_name: str, tar_bytes: bytes, expected_md5: str, *, timeout: int = 240) -> str:
        self.staged.append((stage_name, len(tar_bytes), expected_md5))
        return f"{mm.REMOTE_TMP_DIR}/{stage_name}"

    def remove_tmp_dir(self, stage_name: str) -> None:
        self.removed_dirs.append(stage_name)


def test_status_merges_and_marks_protected_baseline():
    client = FakeClient(current_id=CUSTOM_ID, current_uuid=CUSTOM_UUID)
    st = mm.query_status(client, protected_ids=mm.PROTECTED_BASELINE_MAP_IDS, protected_uuids=mm.PROTECTED_BASELINE_MAP_UUIDS)
    by_id = {m["map_id"]: m for m in st["maps"]}
    assert set(by_id) == {OFFICIAL_ID, PREEXIST_ID, CUSTOM_ID}
    assert by_id[OFFICIAL_ID]["is_protected_baseline"] is True
    assert by_id[PREEXIST_ID]["is_protected_baseline"] is True
    assert by_id[CUSTOM_ID]["is_protected_baseline"] is False
    assert by_id[CUSTOM_ID]["is_current"] is True
    assert by_id[OFFICIAL_ID]["is_current"] is False
    assert by_id[OFFICIAL_ID]["points_count"] == 1
    assert by_id[OFFICIAL_ID]["resource_map_info"]["map_id"] == OFFICIAL_ID


def test_delete_refuses_protected_baseline_maps():
    client = FakeClient()
    for mid, muuid, name in (
        (OFFICIAL_ID, OFFICIAL_UUID, "雷迪森一层(10)"),
        (PREEXIST_ID, PREEXIST_UUID, "111"),
    ):
        with pytest.raises(mm.MapManagerError, match="REFUSED_PROTECTED_BASELINE_MAP"):
            mm._delete_custom_map(
                client,
                {"map_id": mid, "map_uuid": muuid, "map_name": name, "in_resource_manager": True},
                protected_ids=mm.PROTECTED_BASELINE_MAP_IDS,
                protected_uuids=mm.PROTECTED_BASELINE_MAP_UUIDS,
                official_map_id=OFFICIAL_ID,
            )
    assert not client.calls


def test_export_validates_tar_copies_bindings_and_saves_metadata(tmp_path: Path):
    client = FakeClient()
    bindings = tmp_path / "bindings-hotel.json"
    bindings.write_text(json.dumps({"map_id": CUSTOM_ID, "pois": {}}), encoding="utf-8")
    out_dir = tmp_path / "backup"
    entry = {
        "map_id": CUSTOM_ID, "map_uuid": CUSTOM_UUID, "map_name": "酒店自扫新图",
        "resource_version": "v2", "resource_map_info": {"map_id": CUSTOM_ID, "map_name": "酒店自扫新图"},
    }
    manifest = mm.export_single_map(client, entry, out_dir, bindings_path=bindings)
    assert manifest["schema"] == "hotel.map-backup.v2"
    assert manifest["member_count"] == 2
    assert manifest["md5"] == hashlib.md5(client.tar_bytes).hexdigest()
    assert manifest["bindings_copied"] is True
    assert (out_dir / mm.ARCHIVE_FILENAME).is_file()
    assert (out_dir / "bindings-hotel.json").is_file()
    assert (out_dir / mm.MANIFEST_NAME).is_file()

    # Corrupt tar archive is rejected
    bad_client = FakeClient(tar_bytes=b"not-a-gzip")
    with pytest.raises(mm.MapManagerError, match="tar.gz"):
        mm.export_single_map(bad_client, entry, tmp_path / "bad", bindings_path=bindings)


def test_exit_restore_aborts_before_delete_if_export_fails(tmp_path: Path):
    client = FakeClient(current_id=CUSTOM_ID, current_uuid=CUSTOM_UUID, fail_stream=True)
    with pytest.raises(mm.MapManagerError, match="stream failed"):
        mm.run_exit_restore(
            client,
            backup_root=tmp_path,
            protected_ids=mm.PROTECTED_BASELINE_MAP_IDS,
            protected_uuids=mm.PROTECTED_BASELINE_MAP_UUIDS,
        )
    methods = [m for _, m, _ in client.calls]
    assert "SetCurrentWorkingMap" not in methods
    assert "DeleteResource" not in methods
    assert "DeleteMap" not in methods


def test_exit_restore_exports_switches_then_deletes_custom_only(tmp_path: Path):
    client = FakeClient(current_id=CUSTOM_ID, current_uuid=CUSTOM_UUID, keep_in_mm_after_delete_res=True)
    report = mm.run_exit_restore(
        client,
        backup_root=tmp_path,
        protected_ids=mm.PROTECTED_BASELINE_MAP_IDS,
        protected_uuids=mm.PROTECTED_BASELINE_MAP_UUIDS,
    )
    assert report["ok"] is True
    assert len(report["exported"]) == 1
    assert report["switched_to_official"] is True
    assert report["after_current_map_id"] == OFFICIAL_ID
    assert report["remaining_custom_maps"] == []
    assert report["deleted"][0]["methods"] == ["ResourceService/DeleteResource", "MappingService/DeleteMap"]

    order = [m for _, m, _ in client.calls]
    assert order.index("SetCurrentWorkingMap") < order.index("DeleteResource")
    assert order.index("DeleteResource") < order.index("DeleteMap")


def test_import_stages_calls_import_resource_map_cleans_up_and_is_idempotent(tmp_path: Path):
    client = FakeClient()
    bindings = tmp_path / "bindings-hotel.json"
    bindings.write_text(json.dumps({"map_id": CUSTOM_ID, "pois": {"front_desk": {}}}), encoding="utf-8")
    bdir = tmp_path / "backups" / "custom"
    entry = {
        "map_id": CUSTOM_ID, "map_uuid": CUSTOM_UUID, "map_name": "酒店自扫新图",
        "resource_version": "v2", "resource_map_info": {"map_id": CUSTOM_ID, "map_uuid": CUSTOM_UUID, "map_name": "酒店自扫新图"},
    }
    mm.export_single_map(client, entry, bdir, bindings_path=bindings)

    fresh = FakeClient(maps=[
        {"map_id": OFFICIAL_ID, "map_uuid": OFFICIAL_UUID, "map_name": "雷迪森一层(10)",
         "resource_version": "v1", "resource_path": f"{mm.MAP_MANAGER_ROOT}/{OFFICIAL_ID}/",
         "in_resource_manager": True, "in_map_manager": True},
    ])
    fresh.imported_meta = {
        "map_id": CUSTOM_ID, "map_uuid": CUSTOM_UUID, "map_name": "酒店自扫新图",
        "resource_version": "v2", "resource_path": f"{mm.MAP_MANAGER_ROOT}/{CUSTOM_ID}/",
        "in_resource_manager": True, "in_map_manager": True,
    }
    restored_bindings = tmp_path / "restored-bindings.json"
    res = mm.run_import(
        fresh, bdir, activate=True, restore_bindings=True, bindings_path=restored_bindings,
        protected_ids=mm.PROTECTED_BASELINE_MAP_IDS, protected_uuids=mm.PROTECTED_BASELINE_MAP_UUIDS,
    )
    assert res["imported"] is True and res["already_present"] is False
    assert res["activated"] is True and res["bindings_restored"] is True
    assert fresh.current_id == CUSTOM_ID
    assert restored_bindings.is_file()
    assert len(fresh.staged) == 1 and len(fresh.removed_dirs) == 1

    # Second run is idempotent
    res2 = mm.run_import(
        fresh, bdir, activate=True,
        protected_ids=mm.PROTECTED_BASELINE_MAP_IDS, protected_uuids=mm.PROTECTED_BASELINE_MAP_UUIDS,
    )
    assert res2["already_present"] is True and res2["imported"] is False and res2["activated"] is True


def test_daily_cleanup_dry_run_includes_map_restore(capsys):
    rc = cleanup.main(["--dry-run"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "hotel_map_manager.py" in out
    assert "exit-restore" in out
    assert "雷迪森一层(10)" in out


def test_clone_generates_fresh_ids_filters_points_preserves_regions_and_rewrites_paths(tmp_path: Path):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, content in (
            ("occupancy_map.yaml", b"image: /agibot/data/var/MapManagerModule/1788185476170//occupancy_map.png\n"),
            ("index.txt", b"0 0 0 /agibot/data/var/MapManagerModule/1793365835773//0.pcd\n"),
            ("map.pcd", b"PCD"),
        ):
            info = tarfile.TarInfo(name=f"./{name}")
            info.size = len(content)
            tf.addfile(info, io.BytesIO(content))
    src_bytes = buf.getvalue()
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / mm.ARCHIVE_FILENAME).write_bytes(src_bytes)
    topo = [{
        "topo_msg": {
            "cur_point_id": 10,
            "cur_region_id": 6,
            "navi_points": [
                {"id": 1, "name": "CS"},
                {"id": 4, "name": "QT"},
                {"id": 7, "name": "迎宾点2"},
                {"id": 10, "name": "充电点位"},
            ],
            "regions": [
                {"id": 2, "name": "虚拟墙1"},
                {"id": 3, "name": "沙发"},
                {"id": 4, "name": "虚拟墙2"},
                {"id": 5, "name": "虚拟墙3"},
                {"id": 6, "name": "虚拟墙4"},
            ],
        }
    }]
    src_manifest = {
        "schema": mm.MANIFEST_SCHEMA,
        "exported_at": "2026-12-26T00:00:00+00:00",
        "map_id": OFFICIAL_ID,
        "map_uuid": OFFICIAL_UUID,
        "map_name": "雷迪森一层(10)",
        "resource_version": "1798089933116",
        "archive_filename": mm.ARCHIVE_FILENAME,
        "md5": hashlib.md5(src_bytes).hexdigest(),
        "sha256": hashlib.sha256(src_bytes).hexdigest(),
        "resource_map_info": {
            "map_id": OFFICIAL_ID,
            "map_uuid": OFFICIAL_UUID,
            "map_name": "雷迪森一层(10)",
            "map_info": json.dumps({"index": 2, "map_path": f"{mm.MAP_MANAGER_ROOT}/{OFFICIAL_ID}/"}),
            "topology_info": json.dumps(topo, ensure_ascii=False),
            "source_type": "RESOURCE_SOURCE_LINKSOUL",
        },
    }
    (src_dir / mm.MANIFEST_NAME).write_text(json.dumps(src_manifest, ensure_ascii=False), encoding="utf-8")

    dst_dir = tmp_path / "dst"
    cloned = mm.clone_backup(
        src_dir, dst_dir, new_name="nanhu_hotel",
        keep_points=["充电点位", "迎宾点2"],
        new_map_id="1799999000123",
        new_map_uuid="11111111-2222-3333-4444-555555555555",
        protected_ids=mm.PROTECTED_BASELINE_MAP_IDS,
        protected_uuids=mm.PROTECTED_BASELINE_MAP_UUIDS,
    )
    assert cloned["map_id"] == "1799999000123"
    assert cloned["map_uuid"] == "11111111-2222-3333-4444-555555555555"
    assert cloned["map_name"] == "nanhu_hotel"
    assert cloned["points_count"] == 2
    assert cloned["regions_count"] == 5
    rmi = cloned["resource_map_info"]
    assert rmi["source_type"] == "RESOURCE_SOURCE_CUSTOM"
    assert rmi["map_path"] == f"{mm.MAP_MANAGER_ROOT}/1799999000123/"
    topo_out = json.loads(rmi["topology_info"])[0]["topo_msg"]
    assert [p["name"] for p in topo_out["navi_points"]] == ["迎宾点2", "充电点位"]
    assert [r["name"] for r in topo_out["regions"]] == ["虚拟墙1", "沙发", "虚拟墙2", "虚拟墙3", "虚拟墙4"]

    with tarfile.open(dst_dir / mm.ARCHIVE_FILENAME, "r:gz") as tf:
        yaml_txt = tf.extractfile("./occupancy_map.yaml").read().decode("utf-8")
        idx_txt = tf.extractfile("./index.txt").read().decode("utf-8")
    assert "/1799999000123/" in yaml_txt and "1788185476170" not in yaml_txt
    assert "/1799999000123/" in idx_txt and OFFICIAL_ID not in idx_txt
