"""Read-only, bounded AimDK inventory. Never export paths, media or account identifiers."""

import hashlib
import json
import math
from pathlib import Path
import re

if __package__:
    from . import linkcraft
else:
    import linkcraft


KINDS = {6: "skill", 8: "offring_work", 1: "motion", 2: "emoticon", 3: "audio"}
NAMED = {"dance": "GetDanceTypeList", "action": "GetMotionList"}
READS = {*NAMED.values(), "GetResourceList"}
SOURCES = {
    "default": "default", "custom": "custom", "RESOURCE_SOURCE_DEFAULT": "default",
    "RESOURCE_SOURCE_CUSTOM": "custom", "RESOURCE_SOURCE_LINKCRAFT": "linkcraft",
    "RESOURCE_SOURCE_LINKSOUL": "linksoul",
}
TRACKS = ("motions", "emoticons", "audios", "walkers", "actions")


def _digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()[:24]


def _label(value):
    if (isinstance(value, str) and value == value.strip() and 0 < len(value) <= 64
            and not re.search(r"[\x00-\x1f/\\:@]|\d(?:[ -]?\d){6}|[A-Za-z0-9]{24,}|姓名|身份证|手机号", value)):
        return value
    return ""


def _seconds(value, scale=1):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 < value <= 86400 * scale:
        return None
    return round(value / scale, 6) or None


def _rows(call, method, payload, field):
    reply = call(method, payload)
    header = reply.get("header")
    rows = reply.get(field)
    if (not isinstance(header, dict) or type(header.get("code")) not in (int, str)
            or header["code"] not in (0, "0") or reply.get("error") or reply.get("ok", True) is not True
            or reply.get("success", True) is not True or reply.get("has_more") or reply.get("next_page_token")
            or not isinstance(rows, list) or len(rows) > 1000 or not all(isinstance(r, dict) for r in rows)):
        raise ValueError("invalid or incomplete inventory")
    return rows


def named(call, kind, bindings):
    """Only unambiguous native names can ever reach the two existing monitored players."""
    key = "dance" if kind == "dance" else "motion"
    rows = _rows(call, NAMED[kind], {}, key + "_list")
    seen = set()
    for row in rows:
        name = row.get(key + "_name")
        if not _label(name) or name in seen:
            raise ValueError("invalid or ambiguous native name")
        seen.add(name)
        seconds = _seconds(row.get(key + "_duration"))
        target = row.get(key + "_data_path", "")
        refs = [target, row.get("dance_model_path", "")] if kind == "dance" else [target]
        fingerprint = _digest([kind, name, seconds, refs])
        aliases = sorted(k for k, v in bindings.get(kind, {}).items() if v == name)
        eligible = bool(seconds and seconds <= 65 and all(isinstance(ref, str) and ref for ref in refs)
                        and re.fullmatch(r"[\w\u4e00-\u9fff ()（）\-·]{1,64}", name)
                        and name not in ("161", "162") and not aliases)
        yield dict(key=f"sync_{kind}_{fingerprint}", kind=kind, name=name, seconds=seconds,
                   source="firmware" if all(isinstance(ref, str) and ref.startswith("/agibot/software/")
                                            for ref in refs) else "native",
                   aliases=aliases, eligible=eligible)


def _resource(row, code, kind, bindings):
    rid = row.get("resource_id")
    if (row.get("resource_type") not in ("RESOURCE_TYPE_" + kind.upper(), code)
            or type(rid) is not int or not 0 < rid < 2**32):
        raise ValueError("unexpected resource type or id")
    extra = row.get(kind + "_extra_info") or {}
    display = extra.get("display_name") or {}
    name = (_label(display.get("zh_CN")) or _label(display.get("display_name_zh"))
            or _label(row.get("resource_name")) or f"资源 #{rid}")
    style = _label(row.get("style"))
    source = SOURCES.get(row.get("source"), SOURCES.get(row.get("source_type"), "unknown"))
    if (kind == "offring_work" and source == "linkcraft" and isinstance(display.get("zh_CN"), str)
            and linkcraft.UNTITLED.fullmatch(display["zh_CN"])):
        name = f"灵创未命名作品 #{rid}"
    item = dict(key=f"res_{code}_{rid}_" + _digest([source, style]), kind=kind, name=name,
                seconds=_seconds(row.get("duration"), 1000), source=source, resource_id=rid,
                style=style, aliases=[], eligible=False,
                revision=_digest([row.get(k) for k in ("resource_version", "md5", "update_time_stamp")]))
    if kind == "motion":
        # V3.3 lists the actual file in resource_path, not in record_file_path.
        path = row.get("resource_path")
        item["aliases"] = sorted(k for k, v in bindings.get("action", {}).items()
                                 if v == path and isinstance(v, str) and v.startswith("/agibot/data/resources/")
                                 and v.endswith(".mcap") and Path(v).is_file())
        item["interruptible"] = extra.get("allow_interrupt") is True
    if kind in ("offring_work", "skill"):
        tracks = {}
        for channel in TRACKS:
            parts = extra.get(channel, [])
            if not isinstance(parts, list) or not all(isinstance(p, dict) for p in parts):
                raise ValueError("malformed timeline")
            if parts:
                tracks[channel] = len(parts)
        item.update(tracks=tracks, interruptible=extra.get("allow_interrupt") is True,
                    whole_body=kind == "skill" or any(
                        m.get("type") == "WholeBodyDance" for m in extra.get("motions", [])))
        if kind == "offring_work" and source == "linkcraft":
            item["package"] = linkcraft.inspect(row)
    return item


def resolve_work(call, key):
    """Re-read the device catalogue and the package immediately before dispatch."""
    rows = _rows(call, "GetResourceList", {"resource_type": 8}, "resources")
    matches = []
    for row in rows:
        item = _resource(row, 8, "offring_work", {})
        package = item.get("package", {})
        if (package.get("check") == "verified" and package.get("work_key") == key
                and item["interruptible"] and item["seconds"] and item["seconds"] <= 65):
            matches.append(row["resource_path"])
    if len(matches) != 1:
        raise ValueError("package changed or unavailable")
    return matches[0]


def collect(call, bindings):
    items = [item for kind in NAMED for item in named(call, kind, bindings)]
    for code, kind in KINDS.items():
        rows = _rows(call, "GetResourceList", {"resource_type": code}, "resources")
        items.extend(_resource(row, code, kind, bindings) for row in rows)
    if len({r["key"] for r in items}) != len(items):
        raise ValueError("ambiguous resource identity")
    missing = [k for kind in NAMED for k, v in bindings.get(kind, {}).items()
               if isinstance(v, str) and v and not v.startswith("mc:")
               and (not Path(v).is_file() if v.startswith("/agibot/data/resources/") else
                    not any(r["kind"] == kind and k in r["aliases"] for r in items))]
    return {"items": items, "missing": sorted(missing)}
