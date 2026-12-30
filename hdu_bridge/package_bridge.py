"""Build the HDU zipapp and SHA256SUMS. LinkCraft inspection uses optional host PyYAML."""

import argparse
import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ENTRY = b"from hdu_bridge import main\nraise SystemExit(main())\n"
PACKAGE_FILES = ("hdu_bridge.py", "ros_rpc.py", "hfa_face.py", "resource_inventory.py", "linkcraft.py", "resource_map.json")


def build(directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    program = directory / "hdu-live-bridge.pyz"
    manifest = directory / "SHA256SUMS"
    if manifest.exists():
        raise FileExistsError(manifest)
    files = {"__main__.py": ENTRY}
    for name in PACKAGE_FILES:
        files[name] = Path(__file__).with_name(name).read_bytes().replace(b"\r\n", b"\n")
    with ZipFile(program, "x") as archive:
        for name, content in files.items():
            info = ZipInfo(name)
            info.create_system = 3
            archive.writestr(info, content, compress_type=ZIP_DEFLATED)
    with ZipFile(program) as archive:
        if archive.testzip() is not None or any(archive.read(k) != v for k, v in files.items()):
            raise ValueError("zipapp verification failed")
    digest = hashlib.sha256(program.read_bytes()).hexdigest()
    with manifest.open("x", encoding="ascii", newline="\n") as stream:
        stream.write(f"{digest}  {program.name}\n")
    return program


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="directory for hdu-live-bridge.pyz and SHA256SUMS")
    print(build(parser.parse_args(argv).output))


if __name__ == "__main__":
    main()
