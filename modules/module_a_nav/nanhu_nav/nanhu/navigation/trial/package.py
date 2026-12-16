"""Reproducible execution kit. Built separately from the read-only observer."""

import argparse
from hashlib import sha256
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from ..hdu.package import FILES as OBSERVER


FILES = tuple(name for name in OBSERVER if not name.endswith("hdu/__main__.py")) + (
    "nanhu/skills.py", "nanhu/pnc_control.py", "nanhu/observation.py",
    "nanhu/navigation/bridge.py", "nanhu/navigation/agent.py",
    "nanhu/navigation/trial/__init__.py", "nanhu/navigation/trial/__main__.py",
    "nanhu/navigation/trial/plan.py", "nanhu/navigation/trial/executor.py",
    "nanhu/navigation/trial/replay.py", "nanhu/navigation/trial/terminal.py",
    "nanhu/navigation/trial/transport.py", "nanhu/navigation/trial/supervision.py",
)


def build(output):
    source = Path(__file__).resolve().parents[3]
    files = {name: (source / name).read_bytes().replace(b"\r\n", b"\n") for name in FILES}
    files["__main__.py"] = b"from nanhu.navigation.trial.__main__ import main\nraise SystemExit(main())\n"
    output.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(output, "x") as archive:
        for name, body in sorted(files.items()):
            info = ZipInfo(name)
            info.create_system = 3
            archive.writestr(info, body, compress_type=ZIP_DEFLATED)
    with ZipFile(output) as archive:
        if archive.testzip() or any(archive.read(name) != body for name, body in files.items()):
            raise ValueError("试行包校验失败")
    return sha256(output.read_bytes()).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="制作独立 HDU 导航试行包")
    parser.add_argument("output", type=Path)
    print(build(parser.parse_args().output))
