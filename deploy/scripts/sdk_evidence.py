"""Inspect local RK3588 SDK delivery evidence without loading any supplied module."""

from __future__ import annotations

import argparse
import ast
from collections import deque
from contextlib import ExitStack
import gzip
import io
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import tarfile
import tokenize
import warnings
import zipfile
import zlib


MIB = 1024 * 1024
MAX_ARCHIVE = 1024 * MIB
MAX_FILES = 40_000
MAX_SELECTED = 24 * MIB
MESSAGES = ("BmsStateChannel", "EmergencyStateChannel")
BINDING = re.compile(r"aimdk/protocol/(?:[a-zA-Z0-9_]+/)*[a-zA-Z0-9_]+_pb2\.py")
DIST = re.compile(r"(aimdk[_-]proto|protobuf)-([^/]+)\.dist-info/(METADATA|RECORD|WHEEL)", re.ASCII | re.I)
PYTHON = re.compile(r"(?:(.+)/)?bin/python(3\.[0-9]{1,2})")
SITE = re.compile(r"(?:(.+)/)?lib(?:64)?/python(3\.[0-9]{1,2})/(?:site|dist)-packages/(.+)")
VERSION = re.compile(r"[0-9]{1,4}(?:\.[0-9]{1,4}){1,3}(?:\+local)?")
ARM_TAG = re.compile(r"(py3-none|cp3[0-9]{1,2}-(?:cp3[0-9]{1,2}|abi3|none))-"
                     r"(?:many|musl)?linux[0-9_]*_aarch64(?:\.(?:many|musl)?linux[0-9_]*_aarch64)*")


def _local(name: str, wheel: bool) -> Path:
    suffixes = (".whl",) if wheel else (".tar", ".tar.gz", ".tgz", ".zip")
    if (not name.lower().endswith(suffixes) or name.replace("\\", "/").startswith("//")
            or "://" in name or ":" in name[2:] or ".." in Path(name).parts):
        raise ValueError
    path = Path(name).absolute()
    if os.name == "nt":
        from ctypes import windll
        if (not re.fullmatch(r"[A-Za-z]:", path.drive) or path.is_reserved()
                or windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3)):
            raise ValueError
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError
    if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= MAX_ARCHIVE:
        raise ValueError
    return path


class _Reader:
    """Cap library reads too, including a ZIP directory or a TAR extended header."""

    def __init__(self, stream, *, zipped):
        self.stream = stream
        self.limit = (8 if zipped else 1) * MIB
        self.size = os.fstat(stream.fileno()).st_size if zipped else MAX_ARCHIVE
        self.remaining = 64 * MIB

    def tell(self):
        return self.stream.tell()

    def seekable(self):
        return True

    def seek(self, offset, whence=0):
        position = (0, self.tell(), self.size)[whence] + offset
        if not 0 <= position <= self.size:
            raise ValueError
        return self.stream.seek(position)

    def read(self, amount=-1):
        if amount == -1:
            amount = self.size - self.tell()
        if not 0 <= amount <= min(self.limit, self.remaining) or self.tell() + amount > MAX_ARCHIVE:
            raise ValueError
        self.remaining -= amount
        return self.stream.read(amount)


def _selected(path: Path, wheel: bool) -> dict:
    """Keep only regular files on the allowlist, partitioned by environment prefix and ABI."""
    entries = {}
    total = selected = 0
    zipped = path.suffix.lower() in (".zip", ".whl")
    with ExitStack() as stack:
        raw = stack.enter_context(path.open("rb"))
        if path.suffix.lower() in (".gz", ".tgz"):
            raw = stack.enter_context(gzip.GzipFile(fileobj=raw))
        reader = _Reader(raw, zipped=zipped)
        archive = stack.enter_context(zipfile.ZipFile(reader) if zipped else tarfile.open(fileobj=reader, mode="r:"))
        for n, member in enumerate(archive.infolist() if zipped else archive, 1):
            name = member.orig_filename if zipped else member.name
            size = member.file_size if zipped else member.size
            total += size
            if (n > MAX_FILES or size < 0 or total > MAX_ARCHIVE or len(name) > 1024 or "\0" in name
                    or name.startswith("/") or "\\" in name or ":" in name or ".." in name.split("/")):
                raise ValueError
            if zipped:
                if member.is_dir() or stat.S_IFMT(member.external_attr >> 16) not in (0, stat.S_IFREG):
                    continue
            elif not member.isfile() or member.sparse is not None:
                continue
            name = name.removeprefix("./")
            env = (None, None)
            interpreter = False
            if not wheel:
                if match := PYTHON.fullmatch(name):
                    env, name = match.groups(), "interpreter"
                    interpreter = True
                elif match := SITE.fullmatch(name):
                    env, name = match.groups()[:2], match[3]
                else:
                    continue
            if interpreter:
                amount = min(size, 64)
            elif BINDING.fullmatch(name) or name == "google/protobuf/__init__.py":
                amount = size
            elif meta := DIST.fullmatch(name):
                if (meta[3] == "WHEEL" and not wheel) or (meta[3] == "RECORD" and meta[1].lower() == "protobuf"):
                    continue
                amount = size
            else:
                continue
            files = entries.setdefault(env, {})
            selected += amount
            if name in files or amount > MIB or selected > MAX_SELECTED:
                raise ValueError
            if zipped:
                if member.flag_bits & 1 or member.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    raise ValueError
                with archive.open(member) as stream:
                    data = stream.read(amount)
            else:
                reader.seek(member.offset_data)
                data = reader.read(amount)
            if len(data) != amount:
                raise ValueError
            files[name] = data
    return entries


def _fields(data):
    """Read only the wire fields needed for FileDescriptorProto and DescriptorProto."""
    pos = 0

    def varint():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            if pos >= len(data):
                break
            b = data[pos]
            pos += 1
            value |= (b & 127) << shift
            if b < 128:
                return value
        raise ValueError

    while pos < len(data):
        field, wire = divmod(varint(), 8)
        if not field or wire not in (0, 1, 2, 5):
            raise ValueError
        if wire == 0:
            varint()
            continue
        length = varint() if wire == 2 else (8 if wire == 1 else 4)
        pos += length
        if pos > len(data):
            raise ValueError
        if wire == 2:
            yield field, data[pos - length:pos]


def _bindings(source: bytes) -> set[str]:
    # Never evaluate a module or call its functions. Only parse one literal bytes token
    # from the generated descriptor assignment. Comments and quoted examples don't count.
    prefix = ("DESCRIPTOR", "=", "_descriptor_pool", ".", "Default", "(", ")", ".", "AddSerializedFile", "(")
    recent = deque(maxlen=len(prefix))
    try:
        tokens = tokenize.generate_tokens(io.StringIO(source.decode("utf-8")).readline)
        for token in tokens:
            if token.type == tokenize.NL:
                continue
            if (token.type == tokenize.STRING and token.string.startswith(("b'", 'b"'))
                    and tuple(recent) == prefix and next(tokens).string == ")"):
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    descriptor = ast.literal_eval(token.string)
                packages = []
                names = set()
                for key, value in _fields(descriptor):
                    if key == 2:
                        packages.append(value)
                    elif key == 4:
                        names.update(v for k, v in _fields(value) if k == 1)
                if packages == [b"aimdk.protocol"]:
                    return {name for name in MESSAGES if name.encode() in names}
                break
            recent.append(token.string)
    except (ValueError, SyntaxError, tokenize.TokenError, StopIteration):
        pass
    return set()


def _headers(data: bytes, key: str) -> list[str]:
    head = data.replace(b"\r\n", b"\n").split(b"\n\n", 1)[0].decode("utf-8")
    return [line.partition(":")[2].strip() for line in head.splitlines() if line.lower().startswith(key + ":")]


def _compatible(tag: str, python: str) -> bool:
    interpreter, abi = tag.split("-")
    if interpreter == "py3":
        return True
    minor = int(python.split(".")[1])
    if abi == "abi3":
        return minor >= int(interpreter[3:])
    return minor == int(interpreter[3:]) and abi in (interpreter, "none")


def _package(files: dict, package: str, problems: list, wheel: bool) -> dict:
    result = {"version": None}
    dirs = {name.rsplit("/", 1)[0] for name in files if (m := DIST.fullmatch(name))
            and m[1].lower().replace("_", "-") == package}
    if len(dirs) != 1:
        problems.append(package + (".ambiguous" if dirs else ".missing"))
        return result
    folder = dirs.pop()
    meta = files.get(folder + "/METADATA", b"")
    versions = _headers(meta, "version")
    names = [name.lower().replace("_", "-") for name in _headers(meta, "name")]
    if (names != [package] or len(versions) != 1 or not VERSION.fullmatch(versions[0])
            or not folder.endswith("-" + versions[0] + ".dist-info")):
        problems.append(package + ".metadata")
    else:
        result["version"] = versions[0]
    if wheel:
        tags = _headers(files.get(folder + "/WHEEL", b""), "tag")
        if tags == ["py3-none-any"]:
            result.update(platform="portable", python_tags=["py3-none"])
        elif 0 < len(tags) <= 16 and all(ARM_TAG.fullmatch(tag) for tag in tags):
            result.update(platform="linux_arm64", python_tags=sorted({tag.rsplit("-", 1)[0] for tag in tags}))
        else:
            result["platform"] = None
            problems.append("wheel.platform_unknown_or_incompatible")
    if package == "protobuf":
        version = result["version"] or ""
        result["in_range"] = bool(re.fullmatch(r"6\.[0-9]{1,4}\.[0-9]{1,4}", version)
                                  and int(version.split(".")[1]) >= 31)
        if not result["in_range"]:
            problems.append("protobuf.range")
        source = files.get("google/protobuf/__init__.py", b"")
        declared = re.findall(rb'''(?m)^__version__[ \t]*=[ \t]*["']([0-9.]+)["'][ \t]*\r?$''', source)
        result["source_matches"] = bool(version and declared == [version.encode()])
        if not result["source_matches"]:
            problems.append("protobuf.source_missing_or_mismatch")
    else:
        record = files.get(folder + "/RECORD", b"")
        listed = {line.split(b",", 1)[0] for line in record.splitlines()}
        found = set()
        for name, data in files.items():
            if BINDING.fullmatch(name) and name.encode() in listed:
                found.update(_bindings(data))
        result["bindings"] = {name: name in found for name in MESSAGES}
        if not record:
            problems.append("aimdk-proto.record_missing")
        problems.extend("binding." + name for name in MESSAGES if name not in found)
    return result


def _environment(entries: dict) -> dict:
    problems = []
    if len(entries) > 1:
        problems.append("archive.multiple_environments")
    (_, python), files = next(iter(entries.items())) if len(entries) == 1 else ((None, None), {})
    header = files.get("interpreter", b"")
    if not python or int(python.split(".")[1]) < 10 or not header:
        problems.append("python.versioned_interpreter_missing_or_old")
    arm64 = (len(header) == 64 and header[:7] == b"\x7fELF\x02\x01\x01" and header[7] in (0, 3)
             and header[16:18] in (b"\x02\0", b"\x03\0") and header[18:20] == b"\xb7\0")
    if not arm64:
        problems.append("python.arm64_elf_missing_or_incompatible")
    return {"python_path_version": python, "arm64_elf": arm64,
            "protobuf": _package(files, "protobuf", problems, False),
            "aimdk-proto": _package(files, "aimdk-proto", problems, False), "blockers": problems}


def _wheel(entries: dict) -> dict:
    files = entries.get((None, None), {})
    names = {m[1].lower().replace("_", "-") for key in files if (m := DIST.fullmatch(key))}
    if len(names) != 1:
        return {"package": None, "blockers": ["wheel.package_missing_or_ambiguous"]}
    package = names.pop()
    problems = []
    return {"package": package, **_package(files, package, problems, True), "blockers": problems}


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效，请运行 sdk --help 查看本机离线用法。\n")


def _summary(report: dict) -> None:
    print("SDK 本机静态核对 · 未验证来源和运行时 · 未现场签收 · 禁止运动")
    archive = report["archive"]
    if archive:
        print("Python 目录版本", archive["python_path_version"] or "待核",
              " · ARM64 ELF 文件头", "符合" if archive["arm64_elf"] else "缺失或不符")
        print("protobuf", archive["protobuf"]["version"] or "待核", " · aimdk-proto",
              archive["aimdk-proto"]["version"] or "待核")
        for name in MESSAGES:
            seen = archive["aimdk-proto"].get("bindings", {}).get(name)
            print("  " + name, "发现描述符" if seen else "待补充")
    else:
        print("请用 --archive 提供同一 RK3588 环境包，含 Python 3.10+ 解释器、protobuf 6.31 至 7 之前的正式版、")
        print("aimdk-proto 的 BmsStateChannel 和 EmergencyStateChannel。独立 wheel 不能补齐环境。")
    for index, item in enumerate(report["wheels"], 1):
        print("独立 wheel", index, item["package"] or "未知包", item.get("version") or "版本待核",
              item.get("platform") or "平台待核", " ".join(item.get("python_tags", [])))
    blockers = report["blockers"]
    print("缺项或冲突  " + "、".join(blockers) if blockers else "本次静态证据齐备，仍需设备方核实。")


def main(argv=None) -> int:
    parser = _Parser(description="只读核对 RK3588 Python 环境和协议 wheel，不安装、不执行、不连接设备。", allow_abbrev=False)
    parser.add_argument("--archive", metavar="FILE", action="append", default=[], help="一个本机 .tar、.tar.gz、.tgz 或 .zip 环境包")
    parser.add_argument("--wheel", metavar="FILE", action="append", default=[], help="单独核对 .whl，可重复，最多两个")
    parser.add_argument("--json", action="store_true", help="仅输出脱敏 JSON")
    args = parser.parse_args(argv)
    if len(args.archive) > 1 or len(args.wheel) > 2:
        parser.error("count")
    try:
        archive = _environment(_selected(_local(args.archive[0], False), False)) if args.archive else None
        wheels = [_wheel(_selected(_local(name, True), True)) for name in args.wheel]
    except (OSError, ValueError, EOFError, OverflowError, RecursionError, NotImplementedError,
            KeyError, IndexError, struct.error, tarfile.TarError, zipfile.BadZipFile, zlib.error):
        print("本机输入路径、归档格式或读取限额不符合要求。未运行包内代码。", file=sys.stderr)
        return 2
    blockers = list(archive["blockers"]) if archive else ["archive.missing"]
    for index, item in enumerate(wheels, 1):
        blockers.extend(f"wheel.{index}.{code}" for code in item["blockers"])
        if archive and item["package"] and item.get("version"):
            version = archive[item["package"]]["version"]
            if version and version != item["version"]:
                blockers.append(f"wheel.{index}.archive_version_mismatch")
            python = archive["python_path_version"]
            if python and item.get("python_tags") and not any(_compatible(t, python) for t in item["python_tags"]):
                blockers.append(f"wheel.{index}.python_abi_mismatch")
    report = {"schema": "hotel.sdk-evidence.v1", "source": "offline", "archive": archive, "wheels": wheels,
              "blockers": blockers, "static_complete": not blockers, "source_verified": False,
              "runtime_verified": False, "field_accepted": False, "motion_authorized": False,
              "requirements": {"python": ">=3.10", "platform": "linux_arm64", "protobuf": ">=6.31,<7",
                               "aimdk-proto": list(MESSAGES)}}
    if args.json:
        print(json.dumps(report, ensure_ascii=False))
    else:
        _summary(report)
    return int(bool(blockers))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
