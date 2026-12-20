"""Review one redacted hotel QA declaration, without running a retriever or model."""

import argparse
import csv
import hashlib
import json
from pathlib import Path
import re
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from deploy.scripts import competition_report as report, hotel_ai_check as ai, hotel_qa as qa


TARGET_PCT = 90
SOURCE = "field_declaration"
GAPS = {"missing": "缺记录", "untested": "未测", "no_response": "无有效回复", "review": "待评分", "fail": "错答"}


def selection(scope_path, bridge_path):
    if not scope_path:
        return None
    scope = ai.load(scope_path)
    qa.check(isinstance(scope, dict) and scope.get("source") == "declaration", "须提供酒店专库声明，不能用合成清单。")
    ai.check_selection(scope, ai.load(bridge_path))
    return qa.verify_scope(scope)


def template(scope=None):
    cases = qa.load_cases()
    return {
        "source": "blank", "window_id": None,
        "dataset_sha256": hashlib.sha256(report.DATASET.read_bytes()).hexdigest(),
        "scope_manifest_sha256": scope["manifest_sha256"] if scope else None,
        "model_revision_sha256": None, "knowledge_revision_sha256": None,
        "records": [{"id": case["ID"], "lang": case["语种"], "question_sha256": case["题目摘要"],
                     "window_id": None, "answer_sha256": None, "grade": "untested"} for case in cases],
    }


def valid_digest(value):
    return (isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value)
            and len(set(value)) > 1 and value != qa.digest(""))


def validate(data, blank):
    qa.check(isinstance(data, dict) and data.keys() == blank.keys() and data["source"] == SOURCE,
             "请按模板提供单次实际模型评测声明。")
    qa.check(type(data["window_id"]) is int and 1 <= data["window_id"] <= 100000
             and all(valid_digest(data[k]) for k in ("model_revision_sha256", "knowledge_revision_sha256")),
             "请核对窗口编号、模型版本和知识批次摘要。")
    qa.check(data["dataset_sha256"] == blank["dataset_sha256"], "评测题集版本与当前仓库不一致。")
    qa.check(blank["scope_manifest_sha256"] and data["scope_manifest_sha256"] == blank["scope_manifest_sha256"],
             "评测窗口与本次酒店专库声明不一致。")
    cases = {case["id"]: case for case in blank["records"]}
    qa.check(isinstance(data["records"], list) and len(data["records"]) <= len(cases), "题目记录格式或数量有误。")
    states = {}
    for row in data["records"]:
        qa.check(isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"] in cases
                 and row["id"] not in states, "存在未知或重复题号。")
        case = cases[row["id"]]
        qa.check(row.keys() == case.keys() and row["lang"] == case["lang"]
                 and row["question_sha256"] == case["question_sha256"], "记录字段、语种或题目摘要不匹配。")
        grade = row["grade"]
        qa.check(grade in (*report.STATUSES, "no_response"), "请检查逐题评分状态。")
        if grade == "untested":
            qa.check(row["window_id"] is None, "未测题不能提供窗口编号。")
        else:
            qa.check(type(row["window_id"]) is int and row["window_id"] == data["window_id"], "存在跨窗口记录。")
        if grade in ("untested", "no_response"):
            qa.check(row["answer_sha256"] is None, "无有效回复不能提供答案摘要。")
        else:
            qa.check(valid_digest(row["answer_sha256"]), "已有评分或待评分的题目须有有效答复摘要。")
        states[case["id"]] = grade
    return states


def review(blank, data=None):
    states = validate(data, blank) if data is not None else {}
    gaps = {name: [] for name in GAPS}
    rows = []
    for case in blank["records"]:
        key = case["id"]
        state = states.get(key, "missing" if data is not None else "untested")
        if state in gaps:
            gaps[state].append(key)
        rows.append({"id": key, "lang": case["lang"], "grade": state if state in report.STATUSES else "untested"})
    scores = report.score_counts(rows)
    accuracy = scores["full_accuracy_pct"]
    complete = accuracy is not None
    selection_matched = blank["scope_manifest_sha256"] is not None
    result = {
        "source": SOURCE if data is not None else "none",
        "status": "not_sampled" if data is None else ("complete" if complete else "incomplete"),
        "selection_matched": selection_matched, "dataset_sha256": blank["dataset_sha256"],
        "answered": scores["total"] - scores["untested"], "scores": scores,
        "languages": {lang: report.score_counts([r for r in rows if r["lang"] == lang]) for lang in qa.LANGUAGES},
        "gap_ids": gaps, "report_exportable": complete, "project_target_pct": TARGET_PCT,
        "project_target_met": accuracy >= TARGET_PCT if complete else None,
        "permissions_verified": False, "provenance_verified": False, "field_accepted": False,
    }
    return result, rows


def write_grades(rows):
    # Export only canonical question IDs, fixed language codes and controlled enums.
    writer = csv.writer(sys.stdout, lineterminator="\n")
    writer.writerow(["ID", "语种", report.ANSWERED, report.GRADE])
    for row in rows:
        writer.writerow([row["id"], row["lang"], "Y", {"pass": "P", "fail": "F"}[row["grade"]]])


def display(result):
    scores = result["scores"]
    print(f"酒店问答 · 已答 {result['answered']}/{scores['total']}，正确 {scores['pass']}，"
          f"全卷正确率 {report.display(scores['full_accuracy_pct'], '%')}，项目目标 ≥{TARGET_PCT}%。")
    if not result["selection_matched"]:
        print("待提供酒店专库声明与独立 Bridge 选库摘要。")
    if result["status"] == "not_sampled":
        print("未提供实测窗口，可用 --template 生成空表。")
    for lang, group in result["languages"].items():
        print(f"{report.LANGS[lang]}已评分 {group['pass'] + group['fail']}/{group['total']}")
    for name, ids in result["gap_ids"].items():
        if ids:
            print(GAPS[name], len(ids), "题", "、".join(ids[:5]), "…" if len(ids) > 5 else "")
    print("仅核对本地声明，未核实专库权限、模型来源或现场成绩。")


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效，请查看 qa-window --help。实测需同时提供两份选库声明，禁止传入凭据。\n")


def main(argv=None):
    parser = SafeParser(description="核验脱敏的酒店 120 题实测窗口，不访问模型或业务服务。", allow_abbrev=False)
    parser.add_argument("--scope", type=qa.local_path, help="仓库外的酒店专库声明 JSON")
    parser.add_argument("--bridge-selection", type=qa.local_path, help="仓库外的 Bridge 选库摘要 JSON")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--template", action="store_true", help="输出绑定当前题集的空白窗口模板")
    source.add_argument("--input", type=qa.local_path, metavar="FILE", help="仓库外的脱敏实测窗口 JSON")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--json", action="store_true", help="输出脱敏 JSON 摘要和全部缺项题号")
    output.add_argument("--grades", action="store_true", help="完整评分时输出 report 可读 CSV")
    args = parser.parse_args(argv)
    if (bool(args.scope) != bool(args.bridge_selection) or (args.input and not args.scope)
            or (args.grades and not args.input)):
        parser.error("invalid combination")
    try:
        blank = template(selection(args.scope, args.bridge_selection))
        if args.template:
            print(json.dumps(blank, indent=2))
            return 0
        data = ai.load(args.input) if args.input else None
        qa.check(not args.input or data is not None, "实测声明不能为空。")
        result, rows = review(blank, data)
        if args.grades:
            qa.check(result["report_exportable"], "未完成 120 题评分，不能导出比赛成绩。")
            write_grades(rows)
            return 0
    except qa.InvalidEvidence as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError, csv.Error):
        print("核验失败，请检查仓库外脱敏 JSON 文件、选库和版本声明。", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(result, allow_nan=False))
    else:
        display(result)
    return int(result["project_target_met"] is not True)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
