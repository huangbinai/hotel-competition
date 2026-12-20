"""Review a single declared acoustic timing window. No recording or service access."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import stat
import sys

if __package__:
    from . import competition_report as report
else:
    import competition_report as report


MAX_BYTES = 4 * 1024 * 1024
MAX_TURNS = 10_000
MAX_MS = 2**32 - 1
WAKE_KINDS = ("wake_word", "proactive_vision", "multi_turn", "audio2llm", "asr2llm")
AUDIO_KINDS = ("acoustic", "first_text", "tts_ack", "playback_started", "total_elapsed")
REASONS = {
    "missing_row": "未提供整轮记录", "conflict": "同轮记录冲突", "missing_wake": "缺唤醒时间",
    "not_wakeup": "非唤醒词触发", "missing_audio": "缺声学首音", "not_acoustic": "只有非声学记录",
    "mismatch": "窗口、轮次或时钟不匹配", "invalid_time": "时间越界或倒序",
    "reused_marker": "跨轮复用时间点", "overlap": "首音跨入下一次唤醒",
}


def template():
    return {
        "source": "blank", "window": None, "clock": None, "duration_ms": None, "declared_turns": None,
        "turns": [{"turn": None, "lang": None, "trigger_type": None, "wake_ms": None,
                   "first": {"window": None, "clock": None, "turn": None, "kind": None, "at_ms": None}}],
    }


def require(condition):
    if not condition:
        raise ValueError("invalid audio evidence")


def integer(value, low=1, high=MAX_TURNS):
    require(type(value) is int and low <= value <= high)
    return value


def unique_object(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs))
    return obj


def read_input(name):
    path = Path(name)
    require(path.suffix.lower() == ".json" and ".." not in path.parts and ":" not in name.removeprefix(path.drive))
    path = report.local_path(name)
    require(not path.is_relative_to(report.ROOT))
    info = path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= MAX_BYTES)
    with path.open("rb") as stream:
        data = stream.read(MAX_BYTES + 1)
    require(len(data) == info.st_size)
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_object)


def validate_row(row, total):
    require(type(row) is dict and row.keys() == {"turn", "lang", "trigger_type", "wake_ms", "first"})
    integer(row["turn"], 1, total)
    require(row["lang"] in report.LANGS and row["trigger_type"] in (*WAKE_KINDS, None))
    if row["wake_ms"] is not None:
        integer(row["wake_ms"], 0, MAX_MS)
    first = row["first"]
    if first is not None:
        require(type(first) is dict and first.keys() == {"window", "clock", "turn", "kind", "at_ms"})
        require(first["kind"] in (*AUDIO_KINDS, None))
        for key in ("window", "clock", "turn"):
            if first[key] is not None:
                integer(first[key])
        if first["at_ms"] is not None:
            integer(first["at_ms"], 0, MAX_MS)


def exclusion(data, row):
    first, wake = row["first"], row["wake_ms"]
    if wake is None or row["trigger_type"] is None:
        return "missing_wake"
    if row["trigger_type"] != "wake_word":
        return "not_wakeup"
    if wake > data["duration_ms"]:
        return "invalid_time"
    if first is None or first["at_ms"] is None or first["kind"] is None:
        return "missing_audio"
    if first["kind"] != "acoustic":
        return "not_acoustic"
    if first["turn"] != row["turn"] or first["clock"] != data["clock"] or first["window"] != data["window"]:
        return "mismatch"
    if not wake <= first["at_ms"] <= data["duration_ms"]:
        return "invalid_time"
    return None


def summarize(values):
    audio = report.first_audio(values)
    within = sum(value is not None and value <= 2000 for value in values)
    return {**audio, "turns": len(values), "coverage_pct": report.percent(audio["samples"], len(values)),
            "within_2s": within, "over_2s": audio["samples"] - within,
            "within_2s_all_turns_pct": report.percent(within, len(values))}


def review(data):
    require(type(data) is dict and data.keys() == template().keys() and data["source"] == "field_declaration")
    total = integer(data["declared_turns"])
    integer(data["window"])
    integer(data["clock"])
    duration = integer(data["duration_ms"], 1, MAX_MS)
    require(type(data["turns"]) is list and len(data["turns"]) <= 2 * MAX_TURNS)
    rows, conflicts, unique = {}, set(), set()
    for row in data["turns"]:
        validate_row(row, total)
        key = row["turn"]
        signature = json.dumps(row, sort_keys=True)
        if signature in unique:
            continue
        unique.add(signature)
        if key in rows:
            conflicts.add(key)
        else:
            rows[key] = row

    # A pasted marker cannot create a second sample. Retain even a missed
    # response's wake as a time boundary for the preceding turn.
    issues, wakes, sounds = {}, defaultdict(set), defaultdict(set)
    for key in range(1, total + 1):
        row = rows.get(key)
        if row is None:
            issues[key] = "missing_row"
        elif key in conflicts:
            issues[key] = "conflict"
        else:
            issue = exclusion(data, row)
            if issue:
                issues[key] = issue
    for row in data["turns"]:
        if row["trigger_type"] == "wake_word" and row["wake_ms"] is not None and row["wake_ms"] <= duration:
            wakes[row["wake_ms"]].add(row["turn"])
        if exclusion(data, row) is None:
            sounds[row["first"]["at_ms"]].add(row["turn"])
    for group in (wakes, sounds):
        for keys in group.values():
            if len(keys) > 1:
                for key in keys:
                    issues.setdefault(key, "reused_marker")
    ordered = sorted(wakes)
    for current, following in zip(ordered, ordered[1:]):
        for key in wakes[current]:
            if key not in issues and rows[key]["first"]["at_ms"] >= following:
                issues[key] = "overlap"

    values, languages = [], {lang: [] for lang in report.LANGS}
    for key in range(1, total + 1):
        row = rows.get(key)
        value = None if key in issues else row["first"]["at_ms"] - row["wake_ms"]
        values.append(value)
        if row and key not in conflicts:
            languages[row["lang"]].append(value)
    return {"source": "field_declaration", "source_verified": False, "field_accepted": False,
            "status": "incomplete" if issues else "complete", "first_audio": summarize(values),
            "languages": {lang: summarize(group) for lang, group in languages.items()},
            "unassigned_turns": total - sum(map(len, languages.values())),
            "duplicate_rows": len(data["turns"]) - len(unique),
            "excluded": dict(Counter(issues.values()))}


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效，请查看 audio --help。不要传入凭据或对话内容。\n")


def main(argv=None):
    parser = SafeParser(description="离线核对脱敏声学首音记录，不读取录音。", allow_abbrev=False)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--input", metavar="FILE", help="仓库外单个观测窗口的脱敏 JSON")
    source.add_argument("--template", action="store_true", help="仅输出空白 JSON 模板")
    parser.add_argument("--json", action="store_true", help="输出脱敏统计 JSON")
    args = parser.parse_args(argv)
    if args.template:
        print(json.dumps(template(), indent=2))
        return 0
    if args.input is None:
        result = {"source": "none", "status": "not_sampled", "source_verified": False,
                  "field_accepted": False, "first_audio": summarize([]), "template": template()}
    else:
        try:
            result = review(read_input(args.input))
        except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError, argparse.ArgumentTypeError):
            parser.exit(2, "无法核验首音记录。请核对本机仓库外 JSON 的路径、字段、类型和现场声明。\n")
    audio = result["first_audio"]
    if args.json:
        print(json.dumps(result, ensure_ascii=False, allow_nan=False))
    elif result["status"] == "not_sampled":
        print("未采样，声学首音无成绩。空白模板如下。")
        print(json.dumps(result["template"], indent=2))
    else:
        print("首音离线复核 · 来源为人工声明 · 未签收")
        print(f"有效 {audio['samples']}/{audio['turns']} 轮，覆盖率 {audio['coverage_pct']}%，"
              f"≤2 秒 {audio['within_2s']} 轮，占全部轮次 {audio['within_2s_all_turns_pct']}%。")
        print(f"均值 {report.display(audio['mean_ms'], ' ms')}，P95 {report.display(audio['p95_ms'], ' ms')}，"
              f"有效样本中 ≤2 秒占 {report.display(audio['within_2s_pct'], '%')}。")
        print(f"合并完全重复记录 {result['duplicate_rows']} 条。")
        for code, count in result["excluded"].items():
            print(f"{REASONS[code]} {count} 轮")
    return int(result["status"] != "complete" or audio["over_2s"] > 0)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
