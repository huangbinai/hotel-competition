"""Build or reproduce a local Hub+C review candidate. Never install it or unpack an input ZIP."""

from __future__ import annotations

import argparse
import ast
from collections import Counter
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import re
import shutil
import site
import subprocess
import sys
import tempfile
import zipfile

if __package__:
    from .competition_report import local_path
    from .deploy_preflight import check_hotel_build, regular_file
    from .hotelctl import FRONTEND, HERE, ROOT, isolated_env
else:
    from competition_report import local_path
    from deploy_preflight import check_hotel_build, regular_file
    from hotelctl import FRONTEND, HERE, ROOT, isolated_env


BASE = "43d105087a6fb3e69919308f74373b34f627efcc"
SCHEMA_SHA = "5f57d7a0e36cafe2c9751a3d773131549490848a3ef35c8f3d40610177049b63"
LEGACY_HASHES = {
    "hub/db.py": "bcbb7eb01676d17694b695790831586f927febd99737bbad06132950a9a3fac8",
    "hub/config.py": "c65932a4d003de6e62240635ecf1f4418619b886aa3e91c57bb4e291495e35f5",
}
FRONT = "modules/module_c_dashboard/frontend/"
DIST = FRONT + "dist/"
ARCHIVE = "hotel-hub-c.zip"
SOURCES = {
    *(f"contracts/{n}.json" for n in ("events.schema", "checkin_fsm.schema", "poi_catalog", "program_timeline.schema")),
    *(f"hub/{n}.py" for n in ("__init__", "a_ws_gateway", "b_pms_bridge", "checkin_fsm", "config",
                              "d_dialogue_client", "db", "event_bus", "head_screen_mapper", "mutex_lock", "navigation",
                              "program_runner", "reception", "whitelist_sync")),
    *(f"modules/module_c_dashboard/backend/{n}.py" for n in ("__init__", "analytics", "auth", "hotel_content", "main", "routes")),
    # main.py imports this class even with the simulator disabled. No robot driver is included.
    "modules/module_a_nav/__init__.py", "modules/module_a_nav/mock_robot.py",
}
ASSET = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_-]*-[a-zA-Z0-9_-]{8}\.(?:js|css|ttf|png)")


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def git(*args, payload=None):
    env = dict(isolated_env(), GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
    return subprocess.run(["git", *args], cwd=ROOT, env=env, input=payload, check=True,
                          capture_output=True, timeout=30).stdout


def reference(commit, paths):
    """Read only the requested local blobs. Missing paths are additions, missing commits are errors."""
    names = sorted(paths)
    spec = "".join(f"{commit}:{name}\n" for name in names).encode()
    stream = io.BytesIO(git("cat-file", "--batch", payload=spec))
    files = {}
    for name in names:
        header = stream.readline().rstrip(b"\n")
        if header == f"{commit}:{name} missing".encode():
            continue
        require(re.fullmatch(rb"[0-9a-f]{40} blob [0-9]+", header), "Git 对照对象异常")
        files[name] = stream.read(int(header.split()[2]))
        require(stream.read(1) == b"\n", "Git 对照内容不完整")
    return files


def read_file(path, limit=8_000_000):
    info = regular_file(path)
    require(info.st_nlink == 1 and 0 < info.st_size <= limit, "文件为空、过大或有额外硬链接")
    data = path.read_bytes()
    require(len(data) == info.st_size, "读取期间文件发生变化")
    return data


def frontend_inputs():
    # The current Vite entry uses import.meta.glob on a private QR folder, even for tiny inlined files.
    require(not any(FRONTEND.glob(".env*")) and not os.path.lexists(FRONTEND / "public"),
            "前端有本地环境文件或 public 目录，停止构建")
    qr = FRONTEND / "src/assets/qr"
    regular_file(qr / ".gitignore")
    require(all(p.name == ".gitignore" for p in qr.iterdir()), "私有二维码不得进入候选包")
    names = {"package.json", "package-lock.json", "tsconfig.json", "vite.config.ts", "index.html",
             "tailwind.config.cjs", "postcss.config.cjs"}
    for entry in (FRONTEND / "src").rglob("*"):
        if entry.is_dir():
            require(not entry.is_symlink() and not getattr(entry, "is_junction", lambda: False)(), "前端目录是链接")
        elif entry != qr / ".gitignore":
            name = entry.relative_to(FRONTEND).as_posix()
            require(re.fullmatch(r"src/[a-zA-Z0-9_/-]+(?:\.d)?\.(ts|vue|css)", name)
                    or name in {"src/assets/" + asset for asset in ("ctrip-hotel.png", "nanhu-brush.ttf",
                                                                     "nanhu-landscape.svg", "nanhu-pagoda.svg")},
                    "前端源目录存在未经审查的文件")
            names.add(name)
    return {FRONT + name: read_file(FRONTEND / name) for name in names}


def collect_dist(dist):
    check_hotel_build(dist)
    require({p.name for p in dist.iterdir()} == {"index.html", "assets"}, "前端输出含额外路径")
    files = {DIST + "index.html": read_file(dist / "index.html")}
    total = len(files[DIST + "index.html"])
    for path in (dist / "assets").iterdir():
        require(ASSET.fullmatch(path.name) and len(files) <= 128, "前端资源不在允许范围")
        data = read_file(path)
        total += len(data)
        require(total <= 32_000_000, "前端产物超过限制")
        files[DIST + "assets/" + path.name] = data
    return files


def build_dist(dist):
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    require(npm, "未找到 npm")
    subprocess.run([npm, "run", "build", "--", "--outDir", str(dist)], cwd=FRONTEND,
                   env=dict(isolated_env(), VITE_BASE_PATH="/hotel/"), check=True, timeout=240)
    return collect_dist(dist)


def legacy_schema(source):
    sql, = [ast.literal_eval(n.value) for n in ast.parse(source).body if isinstance(n, ast.Assign)
            and isinstance(n.targets[0], ast.Name) and n.targets[0].id == "_SCHEMA_SQL"]
    require(isinstance(sql, str) and sha256(sql.encode()).hexdigest() == SCHEMA_SHA, "旧库结构摘要异常")
    return sql


def rollback_sources():
    files = reference(BASE, LEGACY_HASHES)
    require({key: sha256(data).hexdigest() for key, data in files.items()} == LEGACY_HASHES,
            "旧版本数据库或时钟模块缺失或与已审阅摘要不符")
    legacy_schema(files["hub/db.py"])
    return files


def smoke(work, files, schema):
    # Only materialize the trusted local inputs. The verifier never extracts or runs the supplied ZIP.
    work.mkdir()
    for name, data in files.items():
        file = work / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(data)
    flags = ["--user-dependencies"] if site.ENABLE_USER_SITE else []
    subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", str(HERE / "hotel_release_smoke.py"), *flags],
                   input=schema.encode(), cwd=work, check=True, env=isolated_env(), timeout=45)


def bundle(files):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in sorted(files.items()):
            info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100644 << 16
            archive.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)
    return buffer.getvalue()


def describe(name, data, baseline, head):
    built = name.startswith(DIST)
    return {"path": name, "size": len(data), "sha256": sha256(data).hexdigest(),
            "baseline_sha256": sha256(baseline[name]).hexdigest() if name in baseline else None,
            "head_sha256": sha256(head[name]).hexdigest() if name in head else None,
            "differs_from_head": None if built else data != head.get(name),
            "change": ("build_uncompared" if built else "added" if name not in baseline else
                       "unchanged" if data == baseline[name] else "modified")}


def candidate():
    head_id = git("rev-parse", "HEAD").decode().strip()
    git("cat-file", "-e", BASE + "^{commit}")
    sources = {name: read_file(ROOT / name) for name in SOURCES}
    require(all(b"\r" not in data for data in sources.values()), "运行源码须为 LF")
    inputs = frontend_inputs()
    paths = sources.keys() | inputs.keys()
    baseline, head = reference(BASE, paths), reference(head_id, paths)
    with tempfile.TemporaryDirectory(prefix="nanhu-candidate-") as folder:
        tmp = Path(folder)
        files = {**sources, **build_dist(tmp / "hotel")}
        smoke(tmp / "app", files, legacy_schema(baseline["hub/db.py"]))
    require(inputs == frontend_inputs() and all(read_file(ROOT / k) == v for k, v in sources.items())
            and git("rev-parse", "HEAD").decode().strip() == head_id, "构建期间输入已变化，请重新生成")
    archive = bundle(files)
    rows = [describe(k, v, baseline, head) for k, v in sorted(files.items())]
    manifest = {"scope": "local_hub_c_candidate", "production_ready": False, "rollback_verified": False,
                "baseline_verified_on_server": False, "inferred_source_baseline": BASE, "workspace_head": head_id,
                "base_path": "/hotel/", "archive": ARCHIVE, "sha256": sha256(archive).hexdigest(),
                "offline_smoke": {"asgi": True, "synthetic_legacy_db": True, "schema_sha256": SCHEMA_SHA},
                "counts": dict(Counter(row["change"] for row in rows)), "files": rows,
                "build_inputs_not_shipped": [describe(k, v, baseline, head) for k, v in sorted(inputs.items())]}
    payload = (json.dumps(manifest, indent=2, sort_keys=True, ensure_ascii=False) + "\n").encode()
    checks = f"{manifest['sha256']}  {ARCHIVE}\n{sha256(payload).hexdigest()}  manifest.json\n".encode()
    return {ARCHIVE: archive, "manifest.json": payload, "SHA256SUMS": checks}


def compare(folder, expected, digest=None):
    require({p.name for p in folder.iterdir()} == expected.keys(), "候选目录缺项或含额外文件")
    for name, data in expected.items():
        require(read_file(folder / name, len(data)) == data, "候选文件和本次重建结果不一致")
    require(digest is None or digest == sha256(expected[ARCHIVE]).hexdigest(), "独立 SHA-256 不一致")


def destination(name):
    if ".." in Path(name).parts or ":" in name.removeprefix(Path(name).drive):
        raise argparse.ArgumentTypeError("目标路径无效")
    path = local_path(name)
    if path.is_relative_to(ROOT) and not path.is_relative_to(ROOT / "runtime/reports"):
        raise argparse.ArgumentTypeError("仓库内只允许使用 runtime/reports 下的新目录")
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description="仅本机重建 Hub+C 评审包，禁止自动部署。", allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    build = commands.add_parser("build", help="离线构建到全新目录", allow_abbrev=False)
    build.add_argument("--out-dir", type=destination, required=True, dest="folder")
    verify = commands.add_parser("verify", help="从当前工作区重新构建并逐字节比较", allow_abbrev=False)
    verify.add_argument("folder", type=destination)
    verify.add_argument("--sha256", help="独立留存的 ZIP 摘要")
    commands.add_parser("rollback-check", help="仅以临时合成库检查推测旧版回写及恢复风险", allow_abbrev=False)
    args = parser.parse_args(argv)
    try:
        if args.action == "rollback-check":
            flags = ["--user-dependencies"] if site.ENABLE_USER_SITE else []
            result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8",
                                     str(HERE / "hotel_rollback_probe.py"), *flags],
                                    stdin=subprocess.DEVNULL, env=isolated_env(), timeout=45, check=True,
                                    capture_output=True)
            report = json.loads(result.stdout)
            print(json.dumps(report, ensure_ascii=False))
            return int(bool(report["blockers"]))
        writing = args.action == "build"
        require(not os.path.lexists(args.folder) if writing else args.folder.is_dir(), "请选择新建目录或已有待核目录")
        expected = candidate()
        if writing:
            args.folder.mkdir(mode=0o700, parents=True, exist_ok=False)
            for name, data in expected.items():
                with (args.folder / name).open("xb") as out:
                    out.write(data)
        compare(args.folder, expected, getattr(args, "sha256", None))
        print("本机候选核对通过，尚未发布或签收回退。", args.folder)
        print("ZIP SHA-256", sha256(expected[ARCHIVE]).hexdigest())
        return 0
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        print("候选检查失败。", str(exc) if type(exc) is ValueError else type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
