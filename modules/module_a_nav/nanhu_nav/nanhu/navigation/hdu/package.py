"""Build an explicit-source HDU zipapp with no SDK wheels, local maps or action service."""

import argparse
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


FILES = (
    "nanhu/__init__.py", "nanhu/aimdk.py", "nanhu/mapcheck.py", "nanhu/embodiment.py", "nanhu/telemetry.py",
    "nanhu/navigation/__init__.py", "nanhu/navigation/model.py",
    "nanhu/navigation/hdu/__init__.py", "nanhu/navigation/hdu/__main__.py",
    "nanhu/navigation/hdu/wire.py", "nanhu/navigation/hdu/feed.py",
    "nanhu/navigation/hdu/ros.py", "nanhu/navigation/hdu/station.py",
)
ENTRY = "from nanhu.navigation.hdu.__main__ import main\nraise SystemExit(main())\n"


def build(output, *, map_service=False):
    source = Path(__file__).resolve().parents[3]
    files = {name: (source / name).read_bytes().replace(b"\r\n", b"\n") for name in FILES}
    files["__main__.py"] = ENTRY.encode()
    if map_service:
        for name in ("field", "mapdesk", "map_service"):
            path = f"nanhu/navigation/{name}.py"
            files[path] = (source / path).read_bytes().replace(b"\r\n", b"\n")
        files["__main__.py"] = ENTRY.replace("hdu.__main__", "map_service").encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "x") as archive:
        for name, body in sorted(files.items()):
            info = ZipInfo(name)
            info.create_system = 3
            archive.writestr(info, body, compress_type=ZIP_DEFLATED)
    with ZipFile(output) as archive:
        if archive.testzip() is not None or any(archive.read(key) != value for key, value in files.items()):
            raise ValueError("压缩包校验失败")
    return sha256(output.read_bytes()).hexdigest()


def build_kit(directory):
    directory.mkdir(parents=True, exist_ok=False)
    program = directory / "nanhu-hdu-readonly.pyz"
    digest = build(program)
    script = directory / "check.sh"
    content = Path(__file__).with_name(script.name).read_bytes().replace(b"\r\n", b"\n")
    script.write_bytes(content)
    manifest = f"{digest}  {program.name}\n{sha256(content).hexdigest()}  {script.name}\n"
    (directory / "SHA256SUMS").write_bytes(manifest.encode("ascii"))
    return manifest.rstrip()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="制作独立 HDU 只读包")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--kit", action="store_true", help="新建含自检脚本和校验清单的目录")
    mode.add_argument("--map-service", action="store_true", help="单独生成地图与重定位服务包")
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    print(build_kit(args.output) if args.kit else build(args.output, map_service=args.map_service))
