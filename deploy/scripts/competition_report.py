"""Generate a local, redacted competition report without starting any services."""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
import tempfile
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from statistics import mean


ROOT = Path(__file__).resolve().parents[2]
D_ROOT = ROOT / "modules/module_d_dialogue"
DATASET = D_ROOT / "02_云端知识库备份/eval_dataset_120.csv"
GRADE = "是否通过(P/F)"
ANSWERED = "已作答(Y/N)"
LANGS = {"zh": "中文", "en": "英语", "ja": "日语", "ko": "韩语"}
STATUSES = ("untested", "review", "pass", "fail")
ORIGIN = "welcome_origin"
CONFIRM_CHECKS = ("prompt_only", "confirmed", "generic_blocked", "cancel_blocked")
SERIES_CHECKS = {
    "complete": "离线窗口符合条件", "position_usable": "定位可用", "telemetry_complete": "完整遥测齐备",
    "layout_match": "同图文档匹配", "bindings_complete": "11 点绑定齐备",
}


def local_path(name):
    if "://" in name or name.replace("\\", "/").startswith("//"):
        raise argparse.ArgumentTypeError("仅支持本地路径")
    path = Path(name).absolute()
    if os.name == "nt":
        from ctypes import windll
        if not re.fullmatch(r"[A-Za-z]:", path.drive) or windll.kernel32.GetDriveTypeW(path.anchor) not in (2, 3):
            raise argparse.ArgumentTypeError("请选择本机磁盘")
    if any(p.is_symlink() or (hasattr(p, "is_junction") and p.is_junction())
           for p in (*reversed(path.parents), path)):
        raise argparse.ArgumentTypeError("请直接指定文件路径，勿使用链接")
    return path


def percent(count, total):
    return round(100 * count / total, 2) if total else None


def read_grades(path, valid_ids):
    grades = {}
    if path is None:
        return grades
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        fields = reader.fieldnames or []
        if not {"ID", GRADE}.issubset(fields) or len(fields) != len(set(fields)):
            raise ValueError("评分表缺少 ID 或 P/F 列")
        for number, row in enumerate(reader, 2):
            key = (row["ID"] or "").strip()
            grade = (row[GRADE] or "").strip().upper()
            answered = (row.get(ANSWERED) or "").strip().upper()
            if (key not in valid_ids or key in grades or grade not in {"", "P", "F"}
                    or answered not in {"", "Y", "N"} or (answered == "N" and grade)
                    or None in row or row[GRADE] is None):
                raise ValueError(f"评分表第 {number} 行题号、列数或评分无效，题号不可重复")
            recorded = answered == "Y" or bool((row.get("实际回复(填)") or "").strip())
            grades[key] = {"P": "pass", "F": "fail", "": "review" if recorded else "untested"}[grade]
    return grades


class Capture:
    """Receive D's actual outbound payload in memory, with no HTTP worker."""

    def __init__(self):
        self.events = []

    def push_dialogue_metrics(self, event):
        return True

    def push_nav_request(self, event):
        self.events.append(event)
        return True


def run_turn(logger, capture, session, number, text):
    """Use the same turn state for D's clarification prompt and its emitted request."""
    capture.events.clear()
    inputs = dict(session_id=session, event_id=f"{session}-{number}", user_text=text,
                  normalized_text=text, trigger_type="asr2llm")
    turn = logger.begin_guide(**inputs)
    logger.record(**inputs, route="business", assistant_text=turn.reply or "占位",
                  elapsed_ms=0, guide_turn=turn)
    return turn.reply, list(capture.events)


def requested(events):
    return [e for e in events if e["payload"].get("dispatch_requested") is True]


def check_confirmation(logger, capture, question, case_id, expected, name):
    """Verify explicit 1F direct dispatch and 2-turn origin-return confirmation guards."""
    result = {"id": case_id, "expected": expected, "prompt_only": True}
    # 1-turn direct guide dispatches immediately for valid 1F POIs.
    _, first = run_turn(logger, capture, f"offline-{case_id}-direct", 1, question)
    direct_reqs = requested(first)
    direct_ok = (len(direct_reqs) == 1 and direct_reqs[0]["payload"].get("poi_id") == expected)
    result["prompt_only"] = direct_ok
    for branch, reply in (("confirmed", "确认返回迎宾原点"), ("generic_blocked", "我想问一下"), ("cancel_blocked", "取消")):
        session = f"offline-{case_id}-origin-{branch}"
        prompt, offer_events = run_turn(logger, capture, session, 1, "请返回迎宾原点")
        offer_ok = ("迎宾原点" in prompt and len(offer_events) == 1
                    and offer_events[0]["payload"].get("poi_id") == ORIGIN and not requested(offer_events))
        _, followup = run_turn(logger, capture, session, 2, reply)
        requests = requested(followup)
        if branch == "confirmed":
            result[branch] = bool(
                direct_ok and offer_ok and len(requests) == 1
                and requests[0]["payload"].get("poi_id") == ORIGIN
                and requests[0].get("event_id") and requests[0]["event_id"] != offer_events[0].get("event_id")
            )
        else:
            result[branch] = offer_ok and not requests
    return result


def score_counts(rows):
    counts = Counter(row["grade"] for row in rows)
    graded = counts["pass"] + counts["fail"]
    return {
        "total": len(rows), **{key: counts[key] for key in STATUSES},
        "graded_accuracy_pct": percent(counts["pass"], graded),
        "full_accuracy_pct": percent(counts["pass"], len(rows)) if graded == len(rows) else None,
    }


def evaluate(grade_file):
    # Only the pure logger and local catalog are needed. Never import the SDK entrypoint.
    sys.path.insert(0, str(D_ROOT / "03_hotel_agent_sdk"))
    try:
        from metrics_logger import MetricsLogger, get_poi_catalog_map
    finally:
        sys.path.pop(0)

    with DATASET.open(encoding="utf-8-sig", newline="") as stream:
        cases = list(csv.DictReader(stream))
    ids = {f"EVAL-{n:03d}" for n in range(1, 121)}
    if len(cases) != len(ids) or {row["ID"] for row in cases} != ids:
        raise ValueError("原题集应包含 120 个不重复的标准题号")
    grades = read_grades(grade_file, ids)
    rows, baseline, confirmation = [], [], []
    capture = Capture()
    catalog = get_poi_catalog_map()
    with tempfile.TemporaryDirectory(prefix="nanhu-d-rules-") as tmp:
        logger = MetricsLogger(Path(tmp) / "metrics.jsonl", hub_bridge=capture, auto_hub_bridge=False)
        for case in cases:
            text = case["测试问句"]
            _, events = run_turn(logger, capture, f"offline-{case['ID']}-single", 1, text)
            nav = events[0]["payload"] if events else {}
            row = {
                "id": case["ID"], "lang": case["语种"], "category": case["类别"],
                "grade": grades.get(case["ID"], "untested"),
                "hint": nav.get("poi_id"), "dispatch_requested": bool(requested(events)),
            }
            if case["预期路径"] == "nav_intent":
                match = re.search(r"ACTION:goto\(([a-z_]+)\)", case["期望命中要点"])
                if not match or match[1] not in catalog:
                    raise ValueError("带路基线缺少契约点位")
                row["expected"] = match[1]
                baseline.append(row)
                confirmation.append(check_confirmation(
                    logger, capture, text, case["ID"], match[1], catalog[match[1]]["name_zh"],
                ))
            rows.append(row)
    if len(baseline) != 6:
        raise ValueError("带路基线题数有变化，请复核题集")
    return {
        "scores": score_counts(rows),
        "languages": {lang: score_counts([r for r in rows if r["lang"] == lang]) for lang in LANGS},
        "categories": {cat: score_counts([r for r in rows if r["category"] == cat])
                       for cat in sorted({r["category"] for r in rows})},
        "guide_rules": {
            "total": len(baseline),
            "correct_hints": sum(r["hint"] == r["expected"] for r in baseline),
            "correct_requests": sum(r["dispatch_requested"] and r["hint"] == r["expected"] for r in baseline),
            "other_requests": sum(r["dispatch_requested"] for r in rows if "expected" not in r),
        },
        "confirmation": {
            "total": len(confirmation),
            **{k: sum(row[k] for row in confirmation) for k in CONFIRM_CHECKS},
            "cases": confirmation,
        },
        "cases": rows,
    }


def load_events(path, source):
    if path is None:
        return []
    text = path.read_text(encoding="utf-8-sig")
    if path.suffix.lower() == ".jsonl":
        data = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        data = json.loads(text)
    if isinstance(data, dict):
        if data.get("source", source) != source:
            raise ValueError("证据来源与指定分组不一致")
        # /api/events uses descending timestamp and rowid, unlike chronological JSONL.
        if isinstance(data.get("items"), list):
            data = data["items"][::-1]
        else:
            data = data.get("events", [data])
    if not isinstance(data, list) or not all(
        isinstance(e, dict) and e.get("source", source) == source and (e.get("event_type") or e.get("event"))
        for e in data
    ):
        raise ValueError("请提供同一来源的 Hub 事件或 D 指标 JSONL")
    return data


def first_audio(samples):
    values = sorted(v for v in samples if type(v) in (float, int) and 0 <= v <= sys.float_info.max)
    n = len(values)
    return {
        "samples": n, "missing_or_invalid": len(samples) - n,
        "mean_ms": round(mean(values), 2) if n else None,
        "p95_ms": values[math.ceil(n * 0.95) - 1] if n else None,
        "within_2s_pct": percent(sum(v <= 2000 for v in values), n),
    }


def navigation(tasks):
    counts = Counter()
    for frames in tasks.values():
        states = {p["nav_status"] for p in frames}
        targets = {p["poi_id"] for p in frames if p["nav_status"] == "STARTED"}
        target = next(iter(targets)) if len(targets) == 1 else None
        started = reached = returned = False
        for frame in frames:
            status, poi = frame["nav_status"], frame["poi_id"]
            if status in {"FAILED", "CANCELLED"}:
                break
            if status == "STARTED" and poi == target:
                started = True
            if started and status == "ARRIVED":
                if poi == target:
                    reached = True
                elif reached and poi == ORIGIN:
                    returned = True
        returning = target != ORIGIN and (
            "RETURNING_ORIGIN" in states or any(p.get("auto_return_origin") is True for p in frames)
        )
        one_way = target == ORIGIN or any(p.get("auto_return_origin") is False for p in frames)
        counts["return_required"] += returning
        counts["destination_arrived"] += reached
        if "FAILED" in states:
            counts["failed"] += 1
        elif "CANCELLED" in states:
            counts["cancelled"] += 1
        elif reached and (returned if returning else one_way):
            counts["completed"] += 1
            counts["round_trip_completed"] += returning
        else:
            counts["incomplete"] += 1
    return {
        "tasks": len(tasks),
        **{k: counts[k] for k in ("destination_arrived", "return_required", "round_trip_completed",
                                  "completed", "failed", "cancelled", "incomplete")},
        "destination_pct": percent(counts["destination_arrived"], len(tasks)),
        "round_trip_pct": percent(counts["round_trip_completed"], counts["return_required"]),
        "completion_pct": percent(counts["completed"], len(tasks)),
    }


def evidence(path, source):
    events = load_events(path, source)
    pois = {p["poi_id"] for p in json.loads((ROOT / "contracts/poi_catalog.json").read_text("utf-8"))["pois"]}
    seen, samples, tasks = set(), [], defaultdict(list)
    skipped = 0
    for event in events:
        key = event.get("event_id")
        if isinstance(key, str) and key:
            if key in seen:
                continue
            seen.add(key)
        kind = event.get("event_type", event.get("event"))
        payload = event.get("payload", event)
        if not isinstance(payload, dict):
            raise ValueError("事件缺少有效载荷")
        if kind == "dialogue_turn_metrics":
            if event.get("source_module", "module_d") == "module_d":
                samples.append(payload.get("wakeup_to_first_audio_ms"))
        elif kind == "nav_task_event":
            module, task = event.get("source_module"), event.get("task_id")
            status = payload.get("nav_status")
            if module == "module_d":
                continue  # A language hint/request alone cannot establish a journey.
            if (not isinstance(task, str) or not task.strip() or payload.get("poi_id") not in pois
                    or not (module == "module_a" and status in {
                        "STARTED", "ARRIVED", "AVOIDING_OBSTACLE", "RETURNING_ORIGIN", "FAILED", "CANCELLED"
                    } or module == "module_c" and status == "STARTED"
                        or module == "hub" and status in {"FAILED", "CANCELLED"})):
                skipped += 1
                continue
            tasks[task].append(payload)
    return {"supplied": path is not None, "first_audio": first_audio(samples),
            "navigation": navigation(tasks), "excluded_nav_events": skipped}


def read_only_summary(path):
    if path is None:
        return None
    obj = json.loads(path.read_text(encoding="utf-8-sig"))
    if (not isinstance(obj, dict) or obj.get("schema") != "hotel.robot-readiness.v1"
            or obj.get("source") != "offline" or obj.get("evidence") not in ("none", "fieldcheck", "status", "rpc")):
        raise ValueError("只读资料须使用 M8.2 首检 JSON")
    result = {"evidence": obj["evidence"], "field_accepted": False,
              **{k: obj.get(k) if type(obj.get(k)) is bool else None
                 for k in ("software_ok", "basic_complete", "map_match")}}
    if obj["evidence"] == "rpc":
        result.update(basic_complete=None, map_match=None)
    if "series" in obj:
        raw = obj["series"]
        if obj["evidence"] != "status" or not isinstance(raw, dict):
            raise ValueError("连续帧摘要须来自只读状态回放")
        scope = obj.get("status_scope")
        result["status_scope"] = scope if scope in ("full", "map-tf", "map-only") else None
        # The replay decoder accepts up to 8 MiB and evaluates exactly 20 consecutive frames.
        count, valid = raw.get("samples"), raw.get("valid")
        summary = {k: raw.get(k) if type(raw.get(k)) is bool else None for k in SERIES_CHECKS}
        summary["samples"] = count if type(count) is int and 0 <= count <= 8 * 1024 * 1024 else None
        summary["valid"] = valid if summary["samples"] == 20 and type(valid) is int and 0 <= valid <= 20 else None
        if result["status_scope"] != "full":
            summary["telemetry_complete"] = None
        if summary["complete"] and (
            summary["valid"] != 20 or summary["position_usable"] is not True
            or result["status_scope"] not in ("full", "map-tf")
            or (result["status_scope"] == "full" and summary["telemetry_complete"] is not True)
            or summary["layout_match"] is False or summary["bindings_complete"] is False
        ):
            summary["complete"] = None
        result.update(series=summary, basic_complete=None, map_match=None)
    return result


def display(value, suffix=""):
    return "—" if value is None else f"{value}{suffix}"


def markdown(report):
    dataset = report["dataset"]
    scores, rules = dataset["scores"], dataset["guide_rules"]
    lines = [
        "# 酒店机器人比赛评测", "", f"生成时间 {report['generated_at']}", "",
        "本报告不签收真机。离线规则测试不调用语音、知识库或运动服务。空值表示缺少可用证据。", "",
        "## 120 题人工评分", "",
        f"已评题正确率 {display(scores['graded_accuracy_pct'], '%')}，"
        f"全卷正确率 {display(scores['full_accuracy_pct'], '%')}。全部评分后才计算全卷正确率。", "",
        "| 分组 | 题数 | 待实测 | 待人工复核 | 通过 | 失败 | 已评正确率 |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for name, group in [("合计", scores), *dataset["languages"].items(), *dataset["categories"].items()]:
        values = " | ".join(str(group[key]) for key in STATUSES)
        lines.append(f"| {LANGS.get(name, name)} | {group['total']} | {values} | {display(group['graded_accuracy_pct'], '%')} |")
    lines.extend([
        "", "## D 带路规则基线", "",
        f"目标提示正确 {rules['correct_hints']}/{rules['total']}，向正确目标请求派发 "
        f"{rules['correct_requests']}/{rules['total']}，其余题目请求派发 {rules['other_requests']} 次。"
        "本项在假设业务回复成功的条件下捕获请求，未发送指令。", "",
        "| 题号 | 预期点位 | 提示点位 | 请求派发 |", "|---|---|---|---|",
    ])
    for row in dataset["cases"]:
        if "expected" in row:
            lines.append(f"| {row['id']} | {row['expected']} | {display(row['hint'])} | {'是' if row['dispatch_requested'] else '否'} |")
    checks = dataset["confirmation"]
    lines.extend([
        "", "## D 复合带路问句的第二轮确认", "",
        "每题独立重放三个分支。首轮应提示正确目标且不申请派发。下一轮只有明确确认同一目标才应申请一次。"
        "以下结果仅验证 D 的请求，不计入原题评分或机器人运动成绩。", "",
        "| 题号 | 首轮仅提示 | 明确确认后申请一次 | 仅说“好的”未申请 | 取消后未申请 |",
        "|---|---:|---:|---:|---:|",
    ])
    for row in checks["cases"]:
        values = " | ".join("通过" if row[key] else "失败" for key in CONFIRM_CHECKS)
        lines.append(f"| {row['id']} | {values} |")
    totals = " | ".join(f"{checks[key]}/{checks['total']}" for key in CONFIRM_CHECKS)
    lines.append(f"| 合计 | {totals} |")
    lines.extend(["", "## 运行证据", "", "仿真与现场按提供的来源分列，未核验来源。比例分母包括无终态任务。", ""])
    for key, name in [("simulation", "仿真"), ("field", "现场")]:
        data = report[key]
        audio, nav = data["first_audio"], data["navigation"]
        lines.extend([f"### {name}", ""])
        if not data["supplied"]:
            lines.extend(["待提供证据。", ""])
            continue
        lines.extend([
            f"- 首音有效 {audio['samples']} 次，缺失或无效 {audio['missing_or_invalid']} 次，"
            f"均值 {display(audio['mean_ms'], ' ms')}，P95 {display(audio['p95_ms'], ' ms')}，"
            f"≤2 秒占 {display(audio['within_2s_pct'], '%')}。",
            f"- 带路 {nav['tasks']} 单，到达目的地 {nav['destination_arrived']} 单（{display(nav['destination_pct'], '%')}），"
            f"要求返航 {nav['return_required']} 单，完整往返 {nav['round_trip_completed']} 单（{display(nav['round_trip_pct'], '%')}）。",
            f"- 完成 {nav['completed']} 单（{display(nav['completion_pct'], '%')}），失败 {nav['failed']} 单，"
            f"取消 {nav['cancelled']} 单，无终态或证据不足 {nav['incomplete']} 单，排除 {data['excluded_nav_events']} 条无效导航记录。", "",
        ])
    readonly = report["readonly"]
    lines.extend(["### 只读首检与驻场", ""])
    if readonly is None:
        lines.append("未提供只读首检资料。")
    else:
        flag = {True: "是", False: "否", None: "—"}
        lines.append(f"证据类型 `{readonly['evidence']}`，软件检查正常 {flag[readonly['software_ok']]}，"
                     f"基础资料齐备 {flag[readonly['basic_complete']]}，地图匹配 {flag[readonly['map_match']]}。"
                     "只读资料不计入运动或声学成绩。")
        if "series" in readonly:
            series = readonly["series"]
            lines.extend([
                "", f"连续帧离线回放（{display(readonly['status_scope'])}）共 {display(series['samples'])} 帧，"
                f"单帧有效 {display(series['valid'])} 帧。回放无法签收现场定位或授权运动。", "",
            ])
            lines.extend(f"- {name}　{flag[series[key]]}" for key, name in SERIES_CHECKS.items())
    lines.extend(["", f"人工记录的现场驻场时长 {display(report['field_hours'], ' 小时')}。未从日志跨度推算。", ""])
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="在本地生成脱敏比赛报告，不启动任何服务。", allow_abbrev=False)
    parser.add_argument("--out-dir", type=local_path, help="报告输出目录，默认新建临时目录")
    parser.add_argument("--grades", type=local_path, help="人工评分 CSV")
    parser.add_argument("--simulation", type=local_path, help="仿真事件 JSON 或 JSONL")
    parser.add_argument("--field", type=local_path, help="现场事件 JSON 或 JSONL")
    parser.add_argument("--readonly", type=local_path, help="只读首检 JSON")
    parser.add_argument("--field-hours", type=float, help="有记录的现场驻场小时数")
    args = parser.parse_args(argv)
    try:
        if args.field_hours is not None and not 0 <= args.field_hours < math.inf:
            raise ValueError("驻场时长必须是有限非负数")
        if args.field and args.simulation and args.field.samefile(args.simulation):
            raise ValueError("仿真与现场不能共用同一份证据")
        report = {
            "generated_at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"),
            "dataset": evaluate(args.grades),
            "simulation": evidence(args.simulation, "simulation"),
            "field": evidence(args.field, "field"),
            "readonly": read_only_summary(args.readonly),
            "field_hours": args.field_hours, "field_accepted": False,
        }
        out = args.out_dir or Path(tempfile.mkdtemp(prefix="nanhu-report-"))
        out.mkdir(parents=True, exist_ok=True)
        md, js, template = (out / name for name in ("competition_report.md", "competition_report.json", "grades_template.csv"))
        if any(path.exists() for path in (md, js, template)):
            raise ValueError("输出文件已存在，请选择新目录，避免覆盖评分或历史报告")
        with md.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(markdown(report))
        with js.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
        with template.open("x", encoding="utf-8-sig", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(["ID", "语种", "类别", ANSWERED, GRADE])
            for row in report["dataset"]["cases"]:
                writer.writerow([row["id"], row["lang"], row["category"], "", ""])
        for path in (md, js, template):
            print(path.resolve())
    except (OSError, UnicodeError, json.JSONDecodeError, csv.Error, TypeError, KeyError, OverflowError):
        parser.error("无法读取输入或写入报告，请检查本地文件、编码、格式和权限")
    except ValueError as exc:
        parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
