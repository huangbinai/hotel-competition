"""Local inventory snapshots. A snapshot is never a robot motion permit."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import logging
import math
import re
import threading
from typing import Any
from uuid import uuid4

from ..db import Database
from .backend import RobotBackend, RobotBackendError


logger = logging.getLogger(__name__)
NATIVE_KEY = re.compile(r"sync_(dance|action)_[0-9a-f]{24}")
WORK_KEY = re.compile(r"sync_work_[0-9a-f]{24}")
KINDS = {"dance", "action", "skill", "motion", "offring_work", "emoticon", "audio"}
SOURCES = {"native", "default", "firmware", "custom", "linkcraft", "linksoul", "unknown"}


def _changed(previous: dict, current: dict) -> bool:
    """A new bridge capability is not evidence that the user updated a work."""
    def content(item):
        return {k: v for k, v in item.items() if k not in ("eligible", "package")}

    if content(previous) != content(current):
        return True
    old = previous.get("package", {}).get("work_key")
    new = current.get("package", {}).get("work_key")
    return bool(old and new and old != new)


def _package(row: dict, item: dict) -> dict:
    raw = row["package"]
    if not isinstance(raw, dict) or raw.get("check") not in (
        "verified", "missing", "invalid", "mismatch", "unsupported", "reader_unavailable"
    ):
        raise ValueError("invalid package metadata")
    result = dict(check=raw["check"], player=raw.get("player") is True, feedback=raw.get("feedback") is True)
    if result["check"] != "verified":
        return result
    key = raw.get("work_key")
    timing = {k: raw.get(k) for k in ("motion_ms", "motion_start_ms", "audio_ms", "audio_start_ms")}
    if (not isinstance(key, str) or not WORK_KEY.fullmatch(key) or raw.get("dof") != 29
            or not item["whole_body"] or item["tracks"] != {"motions": 1, "audios": 1}
            or any(type(v) is not int or v < 0 for v in timing.values())
            or timing["motion_start_ms"] != 0 or not timing["motion_ms"] or not timing["audio_ms"]
            or timing["motion_ms"] / 1000 != item["seconds"]
            or timing["audio_ms"] + timing["audio_start_ms"] > timing["motion_ms"]):
        raise ValueError("inconsistent package timeline")
    return dict(result, work_key=key, dof=29, **timing)


def _normalize(raw: dict[str, Any], bindings: dict) -> tuple[list[dict], list[str]]:
    """Accept only the bridge's projected fields. No arbitrary playback parameters."""
    rows = raw.get("items")
    missing = raw.get("missing")
    if (raw.get("ok") is not True or not isinstance(rows, list) or len(rows) > 7000
            or not isinstance(missing, list) or not all(isinstance(k, str) for k in missing)
            or not isinstance(raw.get("instance"), str) or not re.fullmatch(r"[0-9a-f]{24}", raw["instance"])):
        raise ValueError("invalid inventory envelope")
    items, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid inventory item")
        key, name, kind = row.get("key"), row.get("name"), row.get("kind")
        seconds = row.get("seconds")
        source = row.get("source")
        if (kind not in KINDS or source not in SOURCES or not isinstance(name, str)
                or not 0 < len(name) <= 64 or re.search(r"[\x00-\x1f/\\:@]|\d(?:[ -]?\d){6}", name)
                or not isinstance(key, str) or key in seen
                or seconds is not None and (type(seconds) not in (float, int)
                                            or not math.isfinite(seconds) or not 0 < seconds <= 86400)):
            raise ValueError("invalid inventory item fields")
        name = " ".join(name.split())
        if not name:
            raise ValueError("invalid inventory item fields")
        seen.add(key)
        native = NATIVE_KEY.fullmatch(key)
        if kind in ("dance", "action"):
            if not native or native[1] != kind or source not in ("firmware", "native"):
                raise ValueError("invalid native identity")
        elif not re.fullmatch(r"res_(1|2|3|6|8)_[0-9]{1,10}_[0-9a-f]{24}", key):
            raise ValueError("invalid resource identity")
        aliases = [k for k, (t, v, _) in bindings.items() if t == kind and v == name]
        if kind == "motion":
            aliases = [k for k, (t, v, _) in bindings.items() if t == "action" and v.endswith(".mcap")]
        bound = [k for k in aliases if k in row.get("aliases", [])]
        eligible = bool(native and not aliases and row.get("eligible") is True and seconds
                        and seconds <= 65 and not row.get("aliases")
                        and re.fullmatch(r"[\w ()（）\-·]+", name) and name not in ("161", "162"))
        item = dict(key=key, kind=kind, name=name, seconds=seconds, source=source,
                    aliases=bound, eligible=eligible)
        if not native:
            expected = {"skill": 6, "offring_work": 8, "motion": 1, "emoticon": 2, "audio": 3}
            rid = row.get("resource_id")
            if (type(rid) is not int or not 0 < rid < 2**32
                    or not key.startswith(f"res_{expected[kind]}_{rid}_")):
                raise ValueError("invalid resource id")
            item["resource_id"] = rid
            if re.fullmatch(r"[0-9a-f]{24}", row.get("revision", "")):
                item["revision"] = row["revision"]
            if kind == "motion":
                item["interruptible"] = row.get("interruptible") is True
            if kind == "emoticon" and row.get("style") in ("style_anthropomorphic", "style_tech", "style_technology"):
                item["style"] = row["style"]
        if kind in ("offring_work", "skill"):
            tracks = row.get("tracks", {})
            if not isinstance(tracks, dict) or any(
                k not in ("motions", "emoticons", "audios", "walkers", "actions") or type(v) is not int or v < 0
                for k, v in tracks.items()
            ):
                raise ValueError("invalid resource tracks")
            item.update(tracks=tracks, whole_body=row.get("whole_body") is True,
                        interruptible=row.get("interruptible") is True)
            if kind == "offring_work" and source == "linkcraft" and "package" in row:
                package = item["package"] = _package(row, item)
                if package["check"] == "verified":
                    if package["work_key"] in seen:
                        raise ValueError("ambiguous package identity")
                    seen.add(package["work_key"])
                    item["eligible"] = (row.get("eligible") is True and item["interruptible"]
                                        and package["player"] and package["feedback"] and seconds <= 65)
        items.append(item)
    unavailable = {k for k in missing if k in bindings}
    for k, (kind, value, _) in bindings.items():
        if kind in ("dance", "action") and not value.startswith(("mc:", "/")):
            if not any(k in item["aliases"] for item in items):
                unavailable.add(k)
    return items, sorted(unavailable)


class ResourceLibrary:
    """A live bridge generation and local staff confirmation are both required for new cues."""

    def __init__(self, backend: RobotBackend, db: Database, mock: bool, bindings: dict):
        self.backend, self.db, self.mock, self.bindings = backend, db, mock, bindings
        self._mode = "mock" if mock else "live"
        self._lock = threading.RLock()
        self._sync = threading.Lock()
        self._cache: dict | None = None
        self._approved: set[str] = set()
        self._instance = ""
        self._observation_seq = 0
        self._last_observation = 0
        self._connection_losses = 0
        self._observed_instance = ""
        self._skill_disconnects = 0
        self._error = ""
        self._revision = uuid4().hex

    def _snapshot(self) -> dict:
        if self._cache is None:
            with self.db.transaction() as conn:
                row = conn.execute("SELECT snapshot FROM robot_catalog_snapshot WHERE mode=?", (self._mode,)).fetchone()
            self._cache = json.loads(row[0]) if row else {"items": [], "missing": [], "synced_at": None}
        return self._cache

    def _invalidate(self, error: str):
        self._instance = ""
        self._approved.clear()
        self._error = error
        self._revision = uuid4().hex

    def view(self) -> dict:
        with self._lock:
            data = self._snapshot()
            items = []
            for item in data["items"]:
                status = ("mapped" if item["aliases"] else "approved" if item["key"] in self._approved
                          else "pending" if item["eligible"] else "listed")
                items.append({**item, "status": status, "change": data.get("changes", {}).get(item["key"]),
                              "simulation": self._simulation(item)})
            return {**data, "items": items, "mock": self.mock, "revision": self._revision,
                    "current": bool(self._instance), "error": self._error}

    def _simulation(self, item: dict) -> bool:
        return bool(self.mock and item.get("package", {}).get("check") == "verified" and item["seconds"] <= 65)

    def sync(self) -> dict:
        if not self._sync.acquire(blocking=False):
            raise ValueError("资源目录正在同步，请稍后再试")
        try:
            with self._lock:
                observation = self.begin_observation()
                losses = self._connection_losses
                disconnects = self._skill_disconnects
            raw = self.backend.resource_inventory()
            items, missing = _normalize(raw, self.bindings)
            with self._lock:
                if (losses != self._connection_losses or
                        observation < self._last_observation and self._observed_instance != raw["instance"]):
                    self._invalidate("同步期间设备离线或桥接已更换，请重新同步并核验")
                    return self.view()
                old = {i["key"]: i for i in self._snapshot()["items"]}
                new = {i["key"]: i for i in items}
                changes = {k: "added" if k not in old else "updated" for k, v in new.items()
                           if k not in old or _changed(old[k], v)}
                data = dict(items=items, missing=missing, synced_at=datetime.now(timezone.utc).isoformat(),
                            changes=changes,
                            added=len(new.keys() - old.keys()), removed=len(old.keys() - new.keys()),
                            changed=sum(value == "updated" for value in changes.values()))
                with self.db.transaction() as conn:
                    conn.execute("INSERT OR REPLACE INTO robot_catalog_snapshot(mode,snapshot) VALUES (?,?)",
                                 (self._mode, json.dumps(data, ensure_ascii=False, allow_nan=False)))
                if self._instance != raw["instance"]:
                    self._approved.clear()
                self._approved.intersection_update(k for k, v in new.items()
                                                   if (v["eligible"] or self._simulation(v)) and v == old.get(k))
                self._cache, self._instance, self._error = data, raw["instance"], ""
                self._observed_instance = self._instance
                self._last_observation = max(observation, self._last_observation)
                self._revision = uuid4().hex
                if disconnects != self._skill_disconnects:
                    self._revoke_unmonitored_works()
                return self.view()
        except Exception as exc:
            logger.exception("robot_resource_sync_failed")
            with self._lock:
                self._invalidate("桥接版本暂不支持资源同步" if isinstance(exc, RobotBackendError)
                                 and exc.status == 404 else "未取得完整目录，请检查桥接和机器人连接后重试")
                return self.view()
        finally:
            self._sync.release()

    def review(self, key: str, revision: str, *, approve: bool, compatible: bool, supervised_test: bool) -> dict:
        with self._lock:
            if self._sync.locked() or not self._instance or revision != self._revision:
                raise ValueError("资源目录已变化，请刷新后重新核对")
            item = next((i for i in self._snapshot()["items"] if i["key"] == key), None)
            if not item or not (item["eligible"] or self._simulation(item)):
                raise ValueError("该资源尚无兼容且可监控的播放接口")
            if approve:
                if compatible is not True or (supervised_test is not True and not self._simulation(item)):
                    raise ValueError("须确认机型兼容、现场监护试演和中止验证均已完成")
                self._approved.add(key)
            else:
                self._approved.discard(key)
            self._revision = uuid4().hex
            return self.view()

    def available(self, instance: str | None = None, *, observation: int | None = None,
                  skill_connected: bool | None = None) -> dict[str, dict]:
        with self._lock:
            if instance is not None and not self.observe_connection(
                instance, observation=observation, skill_connected=skill_connected,
            ):
                return {}
            if not self._approved:
                return {}
            result = {}
            for item in self._snapshot()["items"]:
                if item["key"] not in self._approved:
                    continue
                if "package" in item:
                    key = item["package"]["work_key"]
                    if self.mock:
                        key = "sync_work_" + hashlib.sha256(("mock:" + key).encode()).hexdigest()[:24]
                    result[key] = {**item, "kind": "dance", "key": key}
                else:
                    result[item["key"]] = item
            return result

    def observe_skill_status(self, connected: bool) -> None:
        with self._lock:
            if self.mock or connected:
                return
            self._skill_disconnects += 1
            if self._instance:
                self._revoke_unmonitored_works()

    def _revoke_unmonitored_works(self) -> None:
        # Independent native players do not use SkillStatus. Leave their
        # approvals intact. A recovered publisher alone cannot rearm a work.
        data = self._snapshot()
        affected = {r["key"] for r in data["items"] if r.get("package", {}).get("feedback")}
        if affected:
            self._approved.difference_update(affected)
            self._cache = {**data, "items": [
                {**r, "eligible": False, "package": {**r["package"], "feedback": False}}
                if r["key"] in affected else r for r in data["items"]
            ]}
            self._revision = uuid4().hex

    def begin_observation(self) -> int:
        """Order health/inventory reads by initiation, not network completion."""
        with self._lock:
            self._observation_seq += 1
            return self._observation_seq

    def observe_connection(self, instance: str, *, observation: int | None = None,
                           skill_connected: bool | None = None) -> bool:
        with self._lock:
            if observation is None:
                observation = self.begin_observation()
            if observation < self._last_observation:
                return False
            self._last_observation = observation
            if not instance or (self._observed_instance and self._observed_instance != instance):
                # A disconnect followed by the same bridge instance still
                # invalidates a catalog fetch spanning the interruption.
                self._connection_losses += 1
            self._observed_instance = instance
            if self._instance and instance != self._instance:
                self._invalidate("设备离线或桥接已重启，请重新同步并核验")
            if skill_connected is not None:
                self.observe_skill_status(skill_connected)
            return True

    def blocked(self) -> set[str]:
        with self._lock:
            return set(self._snapshot()["missing"])

    def resolve(self, key: str) -> tuple[str, str, float] | None:
        with self._lock:
            item = self.available().get(key)
            if not item:
                return None
            return item["kind"], self._instance + ":" + key, 2.0
