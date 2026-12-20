"""Synthetic delivery files only. No package installation, ROS, hardware or network."""

from __future__ import annotations

import io
import json
import socket
import stat
import subprocess
import sys
import tarfile
import zipfile

import pytest

from deploy.scripts import sdk_evidence as sdk


SITE = "private-session/lib/python3.11/site-packages/"
PY = "private-session/bin/python3.11"
PB2 = "aimdk/protocol/sensors/status_pb2.py"
DIST = "aimdk_proto-0.0.0+local.dist-info/"


def _field(number, data):
    return bytes([number * 8 + 2, len(data)]) + data


def _binding(*messages, package=b"aimdk.protocol"):
    descriptor = _field(2, package) + b"".join(_field(4, _field(1, name.encode())) for name in messages)
    return (b"raise RuntimeError('never-run-secret')\n"
            b"DESCRIPTOR = _descriptor_pool.Default().AddSerializedFile(" + repr(descriptor).encode() + b")\n")


def _aimdk():
    return {DIST + "METADATA": b"Name: aimdk-proto\nVersion: 0.0.0+local\n\nsecret-note",
            DIST + "RECORD": PB2.encode() + b",,\n", DIST + "WHEEL": b"Tag: py3-none-any\n",
            PB2: _binding("BmsStateChannel", "EmergencyStateChannel")}


def _protobuf(version="6.31.1"):
    folder = f"protobuf-{version}.dist-info/"
    return {folder + "METADATA": f"Name: protobuf\nVersion: {version}\n".encode(),
            folder + "WHEEL": b"Tag: cp39-abi3-manylinux2014_aarch64.manylinux_2_17_aarch64\n",
            "google/protobuf/__init__.py": f"__version__ = '{version}'\nraise RuntimeError('never-run-secret')".encode()}


def _environment(version="6.31.1"):
    header = b"\x7fELF\x02\x01\x01" + bytes(9) + b"\x03\0\xb7\0" + bytes(44)
    return {PY: header, "private-session/.env": b"never-read-secret",
            **{SITE + name: data for name, data in {**_aimdk(), **_protobuf(version)}.items()}}


def _save(path, contents):
    if path.suffix in (".zip", ".whl"):
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            for name, data in contents.items():
                archive.writestr(name, data)
    else:
        with tarfile.open(path, "w:gz" if path.suffix == ".gz" else "w") as archive:
            for name, data in contents.items():
                member = tarfile.TarInfo(name)
                member.size = len(data)
                archive.addfile(member, io.BytesIO(data))
    return str(path)


@pytest.fixture
def inspect(tmp_path, monkeypatch, capsys):
    def forbidden(*args, **kwargs):
        pytest.fail("SDK inspection must not connect, run code or extract files")

    for owner, method in ((socket, "socket"), (subprocess, "Popen"), (tarfile.TarFile, "extract"),
                          (tarfile.TarFile, "extractall"), (zipfile.ZipFile, "extract"), (zipfile.ZipFile, "extractall")):
        monkeypatch.setattr(owner, method, forbidden)

    def run(*args, expected=1):
        before = {p: p.read_bytes() for p in tmp_path.iterdir() if p.is_file()}
        assert sdk.main([*args, "--json"]) == expected
        assert set(tmp_path.iterdir()) == set(before)
        assert all(p.read_bytes() == data for p, data in before.items())
        output = capsys.readouterr()
        for private in (str(tmp_path), "private-session", "secret", "token=", "192.0.2.1"):
            assert private not in output.out + output.err
        if expected == 2:
            assert output.err and not output.out
            return
        assert not output.err
        report = json.loads(output.out)
        assert report["schema"] == "hotel.sdk-evidence.v1" and report["source"] == "offline"
        assert report["static_complete"] is (expected == 0)
        for key in ("source_verified", "runtime_verified", "field_accepted", "motion_authorized"):
            assert report[key] is False
        return report

    return run


def test_missing_archive_does_not_scan_the_working_directory(tmp_path):
    _save(tmp_path / "private-session.tar", _environment())
    proc = subprocess.run([sys.executable, "-I", "-B", "-S", sdk.__file__, "--json"], cwd=tmp_path,
                          stdin=subprocess.DEVNULL, capture_output=True, timeout=10)
    assert proc.returncode == 1 and not proc.stderr
    assert json.loads(proc.stdout)["blockers"] == ["archive.missing"]


@pytest.mark.parametrize("suffix", [".tar", ".tar.gz", ".zip"])
def test_static_evidence_is_not_runtime_verification(tmp_path, inspect, suffix):
    path = _save(tmp_path / ("secret" + suffix), _environment())
    report = inspect("--archive", path, expected=0)
    archive = report["archive"]
    assert archive["python_path_version"] == "3.11" and archive["arm64_elf"] is True
    assert archive["protobuf"] == {"version": "6.31.1", "source_matches": True, "in_range": True}
    assert archive["aimdk-proto"] == {"version": "0.0.0+local", "bindings": dict.fromkeys(sdk.MESSAGES, True)}


def test_wheels_separate_from_environment_and_no_cross_fill(tmp_path, inspect):
    protocol = _save(tmp_path / "aimdk_proto-0.0.0+local-py3-none-any.whl", _aimdk())
    protobuf = _save(tmp_path / "secret.whl", _protobuf())
    report = inspect("--wheel", protocol, "--wheel", protobuf)
    assert report["blockers"] == ["archive.missing"]
    assert [w["platform"] for w in report["wheels"]] == ["portable", "linux_arm64"]
    assert report["wheels"][0]["version"] == "0.0.0+local"
    data = _environment()
    del data[SITE + PB2]
    report = inspect("--archive", _save(tmp_path / "secret.tar", data), "--wheel", protocol)
    assert "binding.BmsStateChannel" in report["blockers"]
    assert "binding.EmergencyStateChannel" in report["blockers"]


def test_mismatched_archive_wheel_and_incompatible_platform(tmp_path, inspect):
    wheel = _protobuf("6.32.0")
    wheel["protobuf-6.32.0.dist-info/WHEEL"] = b"Tag: cp311-cp311-manylinux_2_17_x86_64"
    report = inspect("--archive", _save(tmp_path / "secret.tar", _environment()),
                     "--wheel", _save(tmp_path / "secret.whl", wheel))
    assert any(code.endswith("platform_unknown_or_incompatible") for code in report["blockers"])
    assert "wheel.1.archive_version_mismatch" in report["blockers"]


@pytest.mark.parametrize(("abi", "accepted"), [("cp312-cp312", False), ("cp311-cp310", False),
                                                ("cp39-abi3", True), ("cp311-cp311", True)])
def test_wheel_python_abi_compared_to_same_environment(tmp_path, inspect, abi, accepted):
    wheel = _protobuf()
    wheel["protobuf-6.31.1.dist-info/WHEEL"] = f"Tag: {abi}-linux_aarch64".encode()
    report = inspect("--archive", _save(tmp_path / "secret.tar", _environment()),
                     "--wheel", _save(tmp_path / "secret.whl", wheel), expected=0 if accepted else 1)
    assert ("wheel.1.python_abi_mismatch" in report["blockers"]) is not accepted


def test_duplicate_selected_file_and_oversized_total_are_invalid(tmp_path, inspect, monkeypatch):
    data = _environment()
    data["./" + PY] = data[PY]
    inspect("--archive", _save(tmp_path / "secret.tar", data), expected=2)
    monkeypatch.setattr(sdk, "MAX_SELECTED", 128)
    inspect("--archive", _save(tmp_path / "secret.zip", _environment()), expected=2)


def test_multiple_aimdk_versions_are_not_merged(tmp_path, inspect):
    data = _environment()
    data[SITE + "aimdk_proto-2.0.0.dist-info/METADATA"] = b"Name: aimdk-proto\nVersion: 2.0.0\n"
    report = inspect("--archive", _save(tmp_path / "secret.tar", data))
    assert "aimdk-proto.ambiguous" in report["blockers"]


@pytest.mark.parametrize("version", ["6.30.9", "7.0.0", "6.31.1rc1", "6.31.1+token=secret"])
def test_reject_unsupported_protobuf_even_if_source_matches(tmp_path, inspect, version):
    report = inspect("--archive", _save(tmp_path / "secret.tar", _environment(version)))
    assert "protobuf.range" in report["blockers"]


def test_wrong_machine_and_inconsistent_protobuf(tmp_path, inspect):
    data = _environment()
    data[PY] = data[PY][:18] + b"\x3e\0" + data[PY][20:]
    data[SITE + "google/protobuf/__init__.py"] = b"__version__ = '6.31.2'"
    report = inspect("--archive", _save(tmp_path / "rk3588.tar", data))
    assert not report["archive"]["arm64_elf"]
    assert "protobuf.source_missing_or_mismatch" in report["blockers"]


@pytest.mark.parametrize("binding", [b"# BmsStateChannel EmergencyStateChannel", b"DESCRIPTOR = evil()",
    _binding(*sdk.MESSAGES, package=b"wrong.package"), _binding("BmsStateChannel"),
    b"DESCRIPTOR = _descriptor_pool.Default().AddSerializedFile(b'\\x12\\xff')"])
def test_messages_need_real_top_level_descriptors_in_the_expected_namespace(tmp_path, inspect, binding):
    data = _environment()
    data[SITE + PB2] = binding
    report = inspect("--archive", _save(tmp_path / "secret.tar", data))
    assert "binding.EmergencyStateChannel" in report["blockers"]


def test_no_merging_unrelated_sites_and_record_required(tmp_path, inspect):
    data = _environment()
    data[SITE + DIST + "RECORD"] = b"not_the_binding.py,,\n"
    report = inspect("--archive", _save(tmp_path / "secret.tar", data))
    assert "binding.BmsStateChannel" in report["blockers"]
    data["elsewhere/bin/python3.11"] = data.pop(PY)
    report = inspect("--archive", _save(tmp_path / "secret.tar", data))
    assert "archive.multiple_environments" in report["blockers"]


def test_skip_symlinked_interpreter_and_do_not_read_unrelated_payload(tmp_path, inspect, monkeypatch):
    data = _environment()
    link = zipfile.ZipInfo(PY)
    link.external_attr = (stat.S_IFLNK | 0o777) << 16
    data[link] = data.pop(PY)
    path = _save(tmp_path / "secret.zip", data)
    original = zipfile.ZipFile.open

    def checked_open(self, member, *args, **kwargs):
        assert member.filename not in {PY, "private-session/.env"}
        return original(self, member, *args, **kwargs)

    monkeypatch.setattr(zipfile.ZipFile, "open", checked_open)
    report = inspect("--archive", path)
    assert not report["archive"]["arm64_elf"]


@pytest.mark.parametrize("name", ["https://192.0.2.1/secret.tar", r"\\192.0.2.1\secret.tar", "missing-secret.tar", "secret.exe"])
def test_invalid_input_is_sanitized(inspect, name):
    inspect("--archive", name, expected=2)


def test_invalid_members_limits_and_corrupt_input_fail_closed(tmp_path, inspect, monkeypatch):
    path = tmp_path / "secret.tar"
    path.write_bytes(b"invalid-secret")
    inspect("--archive", str(path), expected=2)
    inspect("--archive", _save(path, {"../secret": b"ignored"}), expected=2)
    inspect("--archive", _save(path, {SITE + PB2: bytes(sdk.MIB + 1)}), expected=2)
    monkeypatch.setattr(sdk, "MAX_FILES", 2)
    inspect("--archive", _save(path, _environment()), expected=2)


def test_invalid_arguments_do_not_echo_values(capsys):
    with pytest.raises(SystemExit) as exc:
        sdk.main(["--token=secret"])
    assert exc.value.code == 2 and "secret" not in capsys.readouterr().err
