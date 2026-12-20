"""Offline-only hotel QA preparation. Use D's retriever with an in-memory transport."""

from __future__ import annotations

import argparse
import csv
from collections import Counter
import hashlib
from importlib import import_module
import json
import math
from pathlib import Path
import re
import stat
import sys
import tempfile
from types import SimpleNamespace


ROOT = Path(__file__).resolve().parents[2]
if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(ROOT))

from deploy.scripts import competition_report as report

retrieval = import_module("modules.module_d_dialogue.03_hotel_agent_sdk.knowledge_retriever")
FAQ = "RAGFLOW_FAQ_DATASET_IDS"
DOC = "RAGFLOW_DOC_DATASET_IDS"
ANSWER = "实际回复(填)"
ELAPSED = "响应耗时ms(填)"
ORIGINAL = ["ID", "类别", "语种", "测试问句", "期望命中要点", "预期路径", ANSWER, ELAPSED, report.GRADE]
TEMPLATE = ["ID", "语种", "类别", "预期路径", "题目摘要", "来源", ANSWER, ELAPSED, report.GRADE]
FIXTURES = ("faq_first", "document_first", "below_threshold", "empty")
LANGUAGES = {"zh": 105, "en": 5, "ja": 5, "ko": 5}


class InvalidEvidence(ValueError):
    """Only static diagnostics may be shown to the operator."""


def check(condition, message="专库清单不符合要求，请核对字段、提供方、授权范围和库摘要。"):
    if not condition:
        raise InvalidEvidence(message)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def unique_object(pairs):
    obj = dict(pairs)
    check(len(obj) == len(pairs))
    return obj


def example_scope():
    faq, doc, other = [digest(f"synthetic-{key}") for key in ("faq", "doc", "excluded")]
    return {
        "project": "hotel-competition", "source": "synthetic", "provider": "ragflow_local",
        "approved": {"faq": [faq], "doc": [doc]}, "excluded": [other],
        "selected": {FAQ: [faq], DOC: [doc]},
    }


def hashes(values):
    check(isinstance(values, list) and 0 < len(values) <= 100
          and all(isinstance(x, str) and re.fullmatch("[0-9a-f]{64}", x) for x in values)
          and len(set(values)) == len(values))
    return set(values)


def verify_scope(scope):
    """Validate only declared membership. Never accept keys, endpoint URLs or raw library IDs."""
    check(isinstance(scope, dict) and scope.keys() == example_scope().keys())
    check(scope["project"] == "hotel-competition" and scope["provider"] == "ragflow_local"
          and scope["source"] in ("synthetic", "declaration"))
    approved, selected = scope["approved"], scope["selected"]
    check(isinstance(approved, dict) and set(approved) == {"faq", "doc"}
          and isinstance(selected, dict) and set(selected) == {FAQ, DOC})
    faq, doc, excluded = hashes(approved["faq"]), hashes(approved["doc"]), hashes(scope["excluded"])
    check(faq.isdisjoint(doc) and (faq | doc).isdisjoint(excluded))
    chosen_faq, chosen_doc = hashes(selected[FAQ]), hashes(selected[DOC])
    check(chosen_faq <= faq and chosen_doc <= doc)
    if scope["source"] == "declaration":
        example = example_scope()
        check((faq | doc | excluded).isdisjoint(
            example["approved"]["faq"] + example["approved"]["doc"] + example["excluded"]))
    return {
        "source": scope["source"], "provider": "ragflow_local",
        "faq_count": len(chosen_faq), "document_count": len(chosen_doc),
        "excluded_count": len(excluded), "declaration_consistent": True, "permissions_verified": False,
        "manifest_sha256": digest(json.dumps(scope, sort_keys=True, separators=(",", ":"))),
    }


def read_csv(path):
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


class InMemoryRag:
    """Check D's outbound schema, then return synthetic chunks independent of the reference answer."""

    def __init__(self, scope):
        self.faq = [f"synthetic-faq-{n}" for n in range(scope["faq_count"])]
        self.doc = [f"synthetic-doc-{n}" for n in range(scope["document_count"])]
        self.counts = Counter()

    def post(self, url, body, headers, service_name):
        if service_name == "RAGFlow":
            wanted = [self.faq, self.doc][self.step]
            check(url == "memory://hotel/api/v1/retrieval" and headers == {"Authorization": "Bearer in-memory-only"}
                  and body == {"question": self.question, "dataset_ids": wanted, "page": 1, "page_size": 8,
                               "similarity_threshold": 0.0, "vector_similarity_weight": 0.6},
                  "检索请求与酒店专库约定不符。")
            self.counts["faq" if self.step == 0 else "doc"] += 1
            self.step += 1
            chunk = {"content": "Question: synthetic\nAnswer: fixture" if self.step == 1 else "synthetic paragraph",
                     "document_name": "faq" if self.step == 1 else "doc", "similarity": 0.9}
            return {"code": 0, "data": {"chunks": [] if self.fixture == "empty" else [chunk]}}
        check(service_name == "Rerank" and url == "memory://hotel/v1/rerank" and headers is None and self.step == 2
              and body == {"query": self.question, "top_n": 2, "model": "BAAI/bge-reranker-v2-m3",
                           "documents": ["Question: synthetic\nAnswer: fixture", "synthetic paragraph"]},
              "重排请求或凭据隔离不符合预期。")
        self.counts["rerank"] += 1
        self.step += 1
        scores = {"faq_first": (0.95, 0.7), "document_first": (0.6, 0.99), "below_threshold": (0.3, 0.2)}
        return {"results": [{"index": idx, "relevance_score": value}
                            for idx, value in enumerate(scores[self.fixture])]}

    def replay(self, cases):
        transport = self

        class OfflineRetriever(retrieval.KnowledgeRetriever):
            def _post_json(self, url, body, *, headers=None, service_name="Knowledge-base"):
                return transport.post(url, body, headers, service_name)

            def _post(self, body):
                raise InvalidEvidence("演练禁止切换到其他知识库。")

        cfg = SimpleNamespace(provider="ragflow_local", ragflow_base_url="memory://hotel",
                              ragflow_api_key="in-memory-only", context_prompt="fixture",
                              ragflow_faq_dataset_ids=self.faq, ragflow_doc_dataset_ids=self.doc,
                              top_k=2, rerank=True, rerank_score_threshold=0.5,
                              rerank_base_url="memory://hotel/v1/rerank")
        agent = SimpleNamespace(app_id="", app_key="", app_secret="", agent_code="offline")
        retriever = OfflineRetriever.from_config(cfg, agent, {}, {})
        fixtures = Counter()
        for index, row in enumerate(cases):
            self.step = 0
            self.fixture = FIXTURES[index % len(FIXTURES)]
            self.question = row["测试问句"].strip()
            # Synchronous D path, without worker threads, SDK callbacks, user configuration or logs.
            chunks = retriever._retrieve_once(self.question)
            expected = {"faq_first": ["faq", "doc"], "document_first": ["doc", "faq"]}.get(self.fixture, [])
            check(self.step == (2 if self.fixture == "empty" else 3)
                  and [chunk.filename for chunk in chunks] == expected
                  and all(chunk.is_qa == (chunk.filename == "faq") for chunk in chunks),
                  "合成检索、重排或空结果断言失败。")
            fixtures[self.fixture] += 1
        self.question = ""
        return {"source": "simulation", "cases": len(cases), "fixtures": dict(fixtures),
                "calls": dict(self.counts), "model_answers": 0, "grades": 0}


def import_answers(path, cases):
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


def evaluate(scope, answers):
    cases = load_cases()
    states = import_answers(answers, cases)
    replay = InMemoryRag(scope).replay(cases)
    rows = [{"id": row["ID"], "lang": row["语种"], "category": row["类别"], "expected_route": row["预期路径"],
             "question_sha256": row["题目摘要"], "fixture": FIXTURES[i % len(FIXTURES)],
             "grade": states.get(row["ID"], "untested")} for i, row in enumerate(cases)]
    scores = report.score_counts(rows)
    return {
        "mode": "offline", "scope": scope, "simulation": replay,
        "dataset_sha256": hashlib.sha256(report.DATASET.read_bytes()).hexdigest(),
        "retriever_sha256": hashlib.sha256(Path(retrieval.__file__).read_bytes()).hexdigest(),
        "collector_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "answers": {"source": "operator_declared_model" if answers else "none",
                    "answered": len(rows) - scores["untested"], "provenance_verified": False},
        "human_grades": scores,
        "languages": {lang: report.score_counts([r for r in rows if r["lang"] == lang]) for lang in LANGUAGES},
        "expected_routes": dict(sorted(Counter(r["expected_route"] for r in rows).items())),
        "field_accepted": False, "first_audio_ms": None, "cases": rows,
    }


def export(result, destination):
    if destination is None:
        out = Path(tempfile.mkdtemp(prefix="nanhu-qa-"))
    else:
        out = destination
        check(not out.is_relative_to(ROOT), "请使用仓库外的新目录保存评测材料。")
        out.mkdir(mode=0o700, parents=True, exist_ok=False)
    for name, value in (("qa_report.json", result), ("scope.example.json", example_scope())):
        with (out / name).open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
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


def input_file(path, extension):
    check(path.suffix.lower() == extension and not path.is_relative_to(ROOT),
          "请按参数提供仓库外的脱敏 JSON 清单或 CSV 作答表。")
    info = path.lstat()
    check(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and 0 < info.st_size <= 4_000_000,
          "请提供容量合理、非空且未链接的普通文件。")
    return path


def local_path(name):
    if ".." in Path(name).parts or ":" in name.removeprefix(Path(name).drive):
        raise argparse.ArgumentTypeError("无效的本地路径")
    return report.local_path(name)


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse normally echoes arbitrary values, including accidentally supplied credentials.
        self.exit(2, "参数或本地路径无效。请查阅 qa --help，禁止传入凭据。\n")


def main(argv=None):
    parser = SafeParser(description="酒店专库清单和 120 题离线演练，不访问网络或模型。", allow_abbrev=False)
    parser.add_argument("--scope", type=local_path, help="脱敏的专库摘要清单 JSON，默认使用合成清单")
    parser.add_argument("--answers", type=local_path, help="已脱敏的模型作答 CSV，必须同时传 --confirm-real")
    parser.add_argument("--confirm-real", action="store_true", help="声明作答来自实际模型，未混入模拟结果")
    parser.add_argument("--out-dir", type=local_path, help="仓库外的新目录，默认新建临时目录")
    parser.add_argument("--json", action="store_true", help="向终端输出精简 JSON 摘要")
    args = parser.parse_args(argv)
    if bool(args.answers) != args.confirm_real:
        parser.error("作答来源未确认")
    try:
        manifest = example_scope()
        if args.scope:
            manifest = json.loads(input_file(args.scope, ".json").read_text(encoding="utf-8-sig"),
                                  object_pairs_hook=unique_object)
        scope = verify_scope(manifest)
        result = evaluate(scope, input_file(args.answers, ".csv") if args.answers else None)
        out = export(result, args.out_dir)
    except InvalidEvidence as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError, RuntimeError, csv.Error):
        print("评测准备失败。请核对输入格式、检索协议、目录权限和输出目录是否已存在。", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps({**{k: v for k, v in result.items() if k != "cases"}, "out_dir": str(out)},
                         ensure_ascii=False, allow_nan=False))
    else:
        grades = result["human_grades"]
        print(f"离线模拟 {result['simulation']['cases']} 题，未调用模型或核实实际专库权限。")
        print(f"声明的模型作答 {result['answers']['answered']} 题，待复核 {grades['review']} 题，"
              f"人工通过 {grades['pass']} 题，未通过 {grades['fail']} 题，待测 {grades['untested']} 题。")
        print(out)
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
