"""A3 Ultra LinkCraft package checks and SkillPilot session receipts.

Only the bridge sees paths and vendor session IDs. No media or model is read.
"""

from dataclasses import dataclass, field
import hashlib
import json
import logging
import math
from pathlib import Path, PurePosixPath
import re


ROOT = Path("/agibot/data/resources/rota/rm_offring_work")
TOPIC = "/skill/pilot/skill_status/pb_3Aaimdk_2Eprotocol_2ESkillStatus"
METHOD = "SkillPackage"
WORK_KEY = re.compile(r"sync_work_[0-9a-f]{24}")
SESSION_ID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.I)
MAX_MANIFEST = 128 * 1024
# LinkCraft copies of untitled plaza works use a date with slashes and a
# clock with colons. These are actual nested files on the Linux HDU.
UNTITLED = re.compile(r"Untitled[0-9]{4}/[0-9]{2}/[0-9]{2} [0-9]{2}:[0-9]{2}:_copy", re.I)
COPIED_TRACK = re.compile(r"[a-z]+/" + UNTITLED.pattern + r"_[0-9]{13}\.(?:onnx|csv)", re.I)


def _ms(value, scale=1):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,9}", value):
        value = int(value)
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value * scale <= 86_400_000:
        raise ValueError("invalid time")
    result = value * scale
    if abs(result - round(result)) > 0.001:
        raise ValueError("sub-millisecond timeline")
    return round(result)


def _relative(ref, ext):
    if (not isinstance(ref, str) or not ref or re.search(r"[\x00-\x1f\\]", ref)
            or ":" in ref and not COPIED_TRACK.fullmatch(ref)):
        raise ValueError("invalid file reference")
    relative = PurePosixPath(ref)
    if (relative.is_absolute() or ".." in relative.parts or relative.suffix.lower() != ext
            or str(relative) != ref):
        raise ValueError("unexpected package resource")
    return relative


def _file(root, ref, ext):
    relative = _relative(ref, ext)
    if ":" in ref and root.drive:
        raise ValueError("not a Linux package path")
    path = root.joinpath(*relative.parts)
    if path.resolve() != path or not path.is_file() or not path.is_relative_to(root):
        raise ValueError("missing or redirected package resource")
    stat = path.stat()
    if not stat.st_size:
        raise ValueError("empty package resource")
    return stat.st_size, stat.st_mtime_ns


def inspect(row):
    """Restrict the player to the observed v3.3 two-track, 29-DoF package format."""
    try:
        import yaml
    except ImportError:
        logging.exception("LinkCraft manifest reader unavailable")
        return {"check": "reader_unavailable"}
    try:
        directory = Path(row["resource_path"])
        if (not directory.is_absolute() or not directory.is_relative_to(ROOT)
                or directory == ROOT or directory.resolve() != directory
                or not directory.is_dir() or ".." in directory.parts):
            return {"check": "missing"}
        size, _ = _file(directory, "skill.yaml", ".yaml")
        if size > MAX_MANIFEST:
            return {"check": "invalid"}
        with (directory / "skill.yaml").open("rb") as stream:
            raw = stream.read(MAX_MANIFEST + 1)
        if len(raw) != size:
            return {"check": "mismatch"}
        doc = yaml.safe_load(raw)
        if not isinstance(doc, dict) or set(doc) - {
            "name", "version", "duration", "display_name", "description", "resource_sequences"
        }:
            return {"check": "unsupported"}
        info = row["offring_work_extra_info"]
        sequences = doc["resource_sequences"]
        total = _ms(row["duration"])
        if (not total or total != _ms(doc["duration"], 1000) or not row.get("resource_version")
                or str(doc["version"]) != str(row["resource_version"]) or not row.get("resource_uuid")
                or not row.get("md5")):
            return {"check": "mismatch"}
        if (set(sequences) - {"motion_sequences", "audio_sequences", "emoticon_sequences"}
                or sequences.get("emoticon_sequences", []) != []
                or set(info) - {"display_name", "cover_file_url", "preview_video_url", "motions",
                                "emoticons", "audios", "walkers", "actions", "allow_interrupt"}
                or any(info.get(k) for k in ("emoticons", "walkers", "actions"))):
            return {"check": "unsupported"}
        files = []
        result = {}
        for kind, expected, extensions in (
            ("motion", "WholeBodyDance", (".onnx", ".csv")), ("audio", "audio", (".wav",))
        ):
            parts, tracks = sequences[kind + "_sequences"], info[kind + "s"]
            if not isinstance(parts, list) or not isinstance(tracks, list) or len(parts) != 1 or len(tracks) != 1:
                return {"check": "unsupported"}
            part, track = parts[0], tracks[0]
            known = {"type", "begin_time", "duration", "resources"}
            if kind == "motion":
                known.update(("format", "dof", "reset"))
            if set(part) != known or part["type"] != expected or track["type"] != expected:
                return {"check": "unsupported"}
            start, duration = _ms(part["begin_time"], 1000), _ms(part["duration"], 1000)
            if (not duration or start + duration > total or start != _ms(track["begin_time"])
                    or duration != _ms(track["duration"])):
                return {"check": "mismatch"}
            if kind == "motion" and (start or duration != total or part.get("dof") != 29
                                     or part.get("format") != "path" or part.get("reset") is not False):
                return {"check": "unsupported"}
            refs, advertised = part["resources"], track["resources"]
            if (not isinstance(refs, list) or not isinstance(advertised, list)
                    or len(refs) != len(extensions) or [a["path"] for a in advertised] != refs):
                return {"check": "mismatch"}
            for ref, ext in zip(refs, extensions):
                files.append(_file(directory, ref, ext))
            result[kind + "_ms"] = duration
            result[kind + "_start_ms"] = start
        identity = [row["resource_id"], row["resource_uuid"], row["resource_version"], row["md5"],
                    row.get("update_time_stamp"), str(directory), hashlib.sha256(raw).hexdigest(), files]
        key = hashlib.sha256(json.dumps(identity, allow_nan=False).encode()).hexdigest()[:24]
        return dict(check="verified", work_key="sync_work_" + key, dof=29, **result)
    except KeyError:
        return {"check": "missing"}
    except (TypeError, ValueError, OverflowError, AttributeError, RecursionError, RuntimeError, yaml.YAMLError):
        return {"check": "invalid"}
    except OSError:
        logging.exception("LinkCraft package metadata unavailable")
        return {"check": "missing"}


def status(fields):
    """Decode SkillStatus fields from the v3.3.23 AimDK protocol descriptor."""
    if set(fields) - {1, 2, 3, 4} or any(len(values) != 1 for values in fields.values()):
        raise ValueError("ambiguous skill receipt")
    kind, sid, state = fields.get(1, [0])[0], fields.get(2, [b""])[0], fields.get(3, [0])[0]
    if type(kind) is not int or type(sid) is not bytes or type(state) is not int or state not in range(8):
        raise ValueError("invalid skill receipt")
    if kind != 6:  # Talent
        return None
    sid = sid.decode("ascii")
    if not SESSION_ID.fullmatch(sid):
        raise ValueError("invalid talent session")
    return sid, state


@dataclass
class Session:
    """Guarded by Bridge._lock. A success receipt still needs a fresh idle motion frame."""

    sid: str = ""
    early: list = field(default_factory=list)
    running: bool = False
    failed: bool = False
    success_ms: int | None = None
    stop_sent: bool = False
    stopped_ms: int | None = None
    idle: bool = False
    stop_conflict: bool = False

    def bind(self, sid):
        if self.sid or not isinstance(sid, str) or not SESSION_ID.fullmatch(sid):
            raise ValueError("invalid skill session")
        self.sid = sid
        for event in self.early:
            self.receive(*event)
        self.early.clear()

    def receive(self, sid, state, now):
        if not self.sid:
            if len(self.early) < 32:
                self.early.append((sid, state, now))
            else:
                self.failed = True
            return
        if sid != self.sid:
            return
        if self.stopped_ms is not None and state != 6:
            self.stop_conflict = True
            self.idle = False
            return
        if state == 6 and self.stop_sent:  # Stopped
            if self.stopped_ms is None:
                self.stopped_ms = now
                self.idle = False
        elif state == 1 and self.success_ms is None and self.stopped_ms is None:  # Running
            self.running = True
        elif state == 2 and self.running and not self.stop_sent:  # RunningSuccess
            if self.success_ms is None:
                self.success_ms = now
                self.idle = False
        elif state != 0 or self.running:
            # Failure, unexpected pause, out-of-order success or an unverified state.
            self.failed = True
            self.idle = False

    def motion(self, stamp, info):
        end = self.stopped_ms if self.stop_sent else self.success_ms
        self.idle = (end is not None and not self.stop_conflict and stamp > end and not info["is_dancing"]
                     and not info["motion_running"] and not info["motion_paused"])
