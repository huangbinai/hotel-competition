"""Offline-only pure-cloud CAG hotel QA preparation and validation."""

from __future__ import annotations

import argparse
from collections import Counter
import csv
import hashlib
import json
import math
from pathlib import Path
import re
import stat
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[2]
SDK = ROOT / "modules/module_d_dialogue/03_hotel_agent_sdk"
DEFAULT_KB_FILE = SDK / "config/hotel_knowledge_full.md"
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))

from deploy.scripts import competition_report as report


ANSWER = "实际回复(填)"
ELAPSED = "响应耗时ms(填)"
ORIGINAL = ["ID", "类别", "语种", "测试问句", "期望命中要点", "预期路径", ANSWER, ELAPSED, report.GRADE]
TEMPLATE = ["ID", "语种", "类别", "预期路径", "题目摘要", "来源", ANSWER, ELAPSED, report.GRADE]
LANGUAGES = {"zh": 105, "en": 5, "ja": 5, "ko": 5}


class InvalidEvidence(ValueError):
    """Only static diagnostics may be shown to the operator."""


def check(condition, message="知识文件或评测材料不符合要求。"):
    if not condition:
        raise InvalidEvidence(message)


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def unique_object(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs))
    return obj


def inspect_inline_kb(kb_path: Path = DEFAULT_KB_FILE) -> dict[str, object]:
    """Verify the pure-cloud CAG inline knowledge file (UTF-8, LF, non-empty)."""
    check(kb_path.is_file() and not kb_path.is_symlink(), "酒店全量知识文件缺失或为链接。")
    raw = kb_path.read_bytes()
    check(len(raw) > 0 and b"\r" not in raw, "酒店全量知识文件为空或包含 CRLF。")
    text = raw.decode("utf-8")
    check(bool(text.strip()), "酒店全量知识文件正文为空。")
    return {
        "provider": "inline_context",
        "path": str(kb_path.relative_to(ROOT)).replace("\\", "/") if kb_path.is_relative_to(ROOT) else str(kb_path),
        "bytes": len(raw),
        "chars": len(text),
        "knowledge_revision_sha256": hashlib.sha256(raw).hexdigest(),
    }


def read_csv(path: Path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        fields = reader.fieldnames
        check(fields in (ORIGINAL, TEMPLATE), "作答表须使用原题副本或本工具生成的模板。")
        rows = []
        for row in reader:
            check(len(rows) < 120 and None not in row and None not in row.values(), "题表行数或列数有误。")
            rows.append(row)
        return fields, rows


def load_cases():
    fields, cases = read_csv(report.DATASET)
    ids = [f"EVAL-{n:03d}" for n in range(1, 121)]
    check(fields == ORIGINAL and [row["ID"] for row in cases] == ids
          and Counter(row["语种"] for row in cases) == LANGUAGES
          and all(all(row[k].strip() for k in ORIGINAL[:6]) and not any(row[k] for k in ORIGINAL[6:])
                  for row in cases), "原题集的题号、题目、语种或空白评分列异常。")
    for row in cases:
        row["题目摘要"] = digest(json.dumps([row[k] for k in ORIGINAL[:6]], ensure_ascii=False))
    return cases


def import_answers(path: Path | None, cases):
    if not path:
        return {}
    fields, rows = read_csv(path)
    by_id = {row["ID"]: row for row in cases}
    states = {}
    for row in rows:
        key = row["ID"]
        original = by_id.get(key)
        check(original and key not in states, "作答表题号未知或重复。")
        match = ORIGINAL[:6] if fields == ORIGINAL else TEMPLATE[:5]
        check(all(original[k] == row[k] for k in match), "作答表与原题版本或题号不匹配。")
        answer, elapsed, grade = (row[k].strip() for k in (ANSWER, ELAPSED, report.GRADE))
        check(grade in ("", "P", "F") and (answer or not (grade or elapsed)), "评分或耗时必须对应已作答的题目。")
        if fields == TEMPLATE:
            check(row["来源"] == ("model" if answer else ""), "有回复的题目来源须为 model，未答题留空。")
        if elapsed:
            check(re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", elapsed) and math.isfinite(float(elapsed)),
                  "作答耗时须为有限非负毫秒数。")
        states[key] = {"P": "pass", "F": "fail", "": "review" if answer else "untested"}[grade]
    check(any(v != "untested" for v in states.values()), "作答表还没有模型回复。")
    return states


def evaluate(answers: Path | None = None, kb_path: Path = DEFAULT_KB_FILE):
    kb = inspect_inline_kb(kb_path)
    cases = load_cases()
    states = import_answers(answers, cases)
    rows = [{"id": row["ID"], "lang": row["语种"], "category": row["类别"], "expected_route": row["预期路径"],
             "question_sha256": row["题目摘要"], "grade": states.get(row["ID"], "untested")}
            for row in cases]
    scores = report.score_counts(rows)
    return {
        "mode": "offline",
        "provider": "inline_context",
        "knowledge": kb,
        "dataset_sha256": hashlib.sha256(report.DATASET.read_bytes()).hexdigest(),
        "collector_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "answers": {"source": "operator_declared_model" if answers else "none",
                    "answered": len(rows) - scores["untested"], "provenance_verified": False},
        "human_grades": scores,
        "languages": {lang: report.score_counts([r for r in rows if r["lang"] == lang]) for lang in LANGUAGES},
        "expected_routes": dict(sorted(Counter(r["expected_route"] for r in rows).items())),
        "field_accepted": False,
        "first_audio_ms": None,
        "cases": rows,
    }


def export(result, destination: Path | None):
    if destination is None:
        out = Path(tempfile.mkdtemp(prefix="nanhu-qa-"))
    else:
        out = destination
        check(not out.is_relative_to(ROOT), "请使用仓库外的新目录保存评测材料。")
        out.mkdir(mode=0o700, parents=True, exist_ok=False)
    with (out / "qa_report.json").open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    with (out / "answers_template.csv").open("x", encoding="utf-8-sig", newline="") as template, \
            (out / "grades.csv").open("x", encoding="utf-8-sig", newline="") as grades:
        blank, scored = (csv.writer(f, lineterminator="\n") for f in (template, grades))
        blank.writerow(TEMPLATE)
        scored.writerow(["ID", "语种", "类别", report.ANSWERED, report.GRADE])
        for row in result["cases"]:
            meta = [row["id"], row["lang"], row["category"]]
            blank.writerow([*meta, row["expected_route"], row["question_sha256"], "", "", "", ""])
            scored.writerow([*meta, "N" if row["grade"] == "untested" else "Y",
                             {"pass": "P", "fail": "F"}.get(row["grade"], "")])
    return out


def input_file(path: Path, extension: str) -> Path:
    check(path.suffix.lower() == extension and not path.is_relative_to(ROOT),
          "请按参数提供仓库外的脱敏 JSON 清单或 CSV 作答表。")
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 4_000_000,
          "请提供容量合理、非空且未链接的普通文件。")
    return path


def local_path(name: str) -> Path:
    if ".." in Path(name).parts or ":" in name.removeprefix(Path(name).drive):
        raise argparse.ArgumentTypeError("无效的本地路径")
    return report.local_path(name)


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数或本地路径无效。请查阅 qa --help，禁止传入凭据。\n")


def main(argv=None):
    parser = SafeParser(description="纯云端 CAG 全量知识核对与 120 题离线评测准备，不访问网络或模型。", allow_abbrev=False)
    parser.add_argument("--answers", type=local_path, help="已脱敏的模型作答 CSV，必须同时传 --confirm-real")
    parser.add_argument("--confirm-real", action="store_true", help="声明作答来自实际模型，未混入模拟结果")
    parser.add_argument("--out-dir", type=local_path, help="仓库外的新目录，默认新建临时目录")
    parser.add_argument("--json", action="store_true", help="向终端输出精简 JSON 摘要")
    args = parser.parse_args(argv)
    if bool(args.answers) != args.confirm_real:
        parser.error("作答来源未确认")
    try:
        result = evaluate(input_file(args.answers, ".csv") if args.answers else None)
        out = export(result, args.out_dir)
    except InvalidEvidence as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError, RuntimeError, csv.Error):
        print("评测准备失败。请核对知识文件、输入格式、目录权限和输出目录是否已存在。", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({**{k: v for k, v in result.items() if k != "cases"}, "out_dir": str(out)},
                         ensure_ascii=False, allow_nan=False))
    else:
        grades = result["human_grades"]
        kb = result["knowledge"]
        print(f"纯云端 CAG 知识校验通过（{kb['path']}，SHA-256 前 12 位 {str(kb['knowledge_revision_sha256'])[:12]}）。")
        print(f"声明的模型作答 {result['answers']['answered']} 题，待复核 {grades['review']} 题，"
              f"人工通过 {grades['pass']} 题，未通过 {grades['fail']} 题，待测 {grades['untested']} 题。")
        print(out)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
