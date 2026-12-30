"""Offline release check. Run `python -m tools.verify_program_release` after the Vue build.

PyAV is only used on the authoring machine. This does not contact an HDU,
inspect a production database or load deployment credentials.
"""

from __future__ import annotations

from fractions import Fraction
import io
import json
from pathlib import Path, PurePosixPath
import struct
import tarfile
import tempfile
from zipfile import ZipFile

import av

from hdu_bridge import deploy_hdu, package_bridge
from src.hotel_bot.programs.plan import SCREENS


ROOT = Path(__file__).resolve().parents[1]
COVER_NAMES = ("wedding", "gala", "festival", "welcome")


def verify_clip(media: bytes, seconds: int) -> int:
    with av.open(io.BytesIO(media)) as clip:
        if len(clip.streams.video) != 1 or clip.streams.audio:
            raise ValueError(f"Countdown {seconds} must contain one silent video stream")
        stream = clip.streams.video[0]
        if (stream.name, stream.width, stream.height, stream.average_rate) != ("h264", 960, 320, 24):
            raise ValueError(f"Countdown {seconds} has unexpected video parameters")
        count = 0
        for frame in clip.decode(video=0):
            if frame.pts is None or frame.pts * frame.time_base != Fraction(count, 24):
                raise ValueError(f"Countdown {seconds} has invalid timestamps at frame {count}")
            count += 1
        if count != seconds * 24:
            raise ValueError(f"Countdown {seconds} has {count} frames")
        return count


def verify_preview(tar: tarfile.TarFile) -> int:
    def read(rel: str) -> bytes:
        source = (ROOT / "frontend/public" / rel).read_bytes()
        packed = tar.extractfile("frontend/dist/" + rel).read()
        if not packed or source != packed:
            raise ValueError(f"Rebuild preview resource {rel}")
        return packed

    for name in ("MulanPSL-2.0.txt", "three-LICENSE.txt", "NOTICE.txt"):
        read("robot-preview/" + name)
    for name in COVER_NAMES:
        cover = read(f"program-covers/hotel_banner_{name}.webp")
        if cover[:4] != b"RIFF" or cover[8:12] != b"WEBP" or int.from_bytes(cover[4:8], "little") + 8 != len(cover):
            raise ValueError(f"Invalid program cover: {name}")
    glb = read("robot-preview/a3-ultra.glb")
    magic, version, size, chunk_size, chunk_type = struct.unpack_from("<4sIII4s", glb)
    if (magic, version, size, chunk_type) != (b"glTF", 2, len(glb), b"JSON"):
        raise ValueError("Invalid A3 Ultra GLB")
    model = json.loads(glb[20:20 + chunk_size])
    joints = {n["name"] for n in model["nodes"] if n.get("extras", {}).get("axis")}
    required = {"waist_yaw", "waist_pitch", "waist_roll", "head_yaw", "ultra_head_pitch"}
    for side in ("left", "right"):
        required.update(f"{side}_{key}" for key in (
            "shoulder_pitch", "shoulder_roll", "shoulder_yaw", "elbow", "wrist_pitch", "wrist_yaw",
            "wrist_roll", "hip_pitch", "knee", "ankle_pitch"))
    if required - joints or any("uri" in obj for obj in model["buffers"] + model.get("images", [])):
        raise ValueError("Incomplete or externally linked robot model")
    for asset in sorted(SCREENS):
        with av.open(io.BytesIO(read(f"preview-media/{asset}.mp4"))) as clip:
            if len(clip.streams.video) != 1 or clip.streams.audio or clip.streams.video[0].name != "h264":
                raise ValueError(f"Expected a single silent H.264 preview for {asset}")
            if not sum(1 for _ in clip.decode(video=0)):
                raise ValueError(f"No frames for {asset}")
    return len(SCREENS)


def verify_release() -> None:
    unit = deploy_hdu.render_bridge_unit()
    for flag in ("--floor-bindings", "--head-screen-dir", "/frontend/dist/program-media"):
        if flag not in unit:
            raise ValueError(f"Bridge unit is missing {flag}")
    with tempfile.TemporaryDirectory(prefix="hotel-p2-") as temp:
        with ZipFile(package_bridge.build(temp)) as archive:
            if archive.testzip() or not set(package_bridge.PACKAGE_FILES) <= set(archive.namelist()):
                raise ValueError("Invalid bridge zipapp")

    bundle = deploy_hdu.build_bundle_bytes(ROOT)
    with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:gz") as tar:
        members = tar.getmembers()
        for member in members:
            path = PurePosixPath(member.name)
            if (path.is_absolute() or member.issym() or member.islnk() or
                    {".env", ".venv", "runtime", "..", ".bridge-token"} & set(path.parts) or
                    path.name.startswith(("bindings-", ".env.")) or
                    path.suffix in {".sqlite", ".sqlite3", ".db", ".log", ".onnx"}):
                raise ValueError(f"Unexpected deployment file: {path}")
        modules = sorted((ROOT / "src/hotel_bot/programs").glob("*.py"))
        if not modules or not tar.getmember("frontend/dist/index.html").isfile():
            raise ValueError("Build the frontend and check the program package first")
        for module in modules:
            if tar.extractfile(module.relative_to(ROOT).as_posix()).read() != module.read_bytes():
                raise ValueError(f"Program module mismatch: {module.name}")
        previews = verify_preview(tar)
        frames = 0
        for seconds in range(1, 11):
            rel = f"program-media/hotel_p2_countdown_{seconds}/emoticon.mp4"
            source = (ROOT / "frontend/public" / rel).read_bytes()
            built = (ROOT / "frontend/dist" / rel).read_bytes()
            packed = tar.extractfile(f"frontend/dist/{rel}").read()
            if not source == built == packed:
                raise ValueError(f"Rebuild frontend before packaging {rel}")
            frames += verify_clip(packed, seconds)
    print(f"Verified bridge, {len(members)} bundle entries, {len(modules)} program modules, A3 Ultra GLB, "
          f"{len(COVER_NAMES)} program covers, {previews} screen videos and 10 countdown clips ({frames} frames).")


if __name__ == "__main__":
    verify_release()
