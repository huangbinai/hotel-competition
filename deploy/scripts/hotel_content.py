"""Offline importer and publisher for the hotel's private, versioned reference material."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import runpy
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from modules.module_c_dashboard.backend.hotel_content import (  # noqa: E402
    Entry, activate, current_content, read_db, stage,
)

GENERATOR = ROOT / "modules/module_d_dialogue/02_云端知识库备份/build_kb_assets.py"
LANGUAGES = ("zh", "en", "ja", "ko")


def one(folder, pattern):
    matches = [p for p in folder.glob(pattern) if not p.name.startswith("~$")]
    if len(matches) != 1:
        raise ValueError(f"需且仅需一份 {pattern}")
    return matches[0]


def paragraphs(path):
    from docx import Document
    return {i: p.text.strip() for i, p in enumerate(Document(path).paragraphs, 1)}


def import_faq(path, breakfast):
    from openpyxl import load_workbook
    book = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = book["Sheet1"].iter_rows(min_row=3, max_col=2, values_only=True)
        for n, (question, answer) in enumerate(rows, 3):
            if question is None and answer is None:
                continue
            if not question or not answer:
                raise ValueError(f"问答第 {n} 行不完整")
            source, note = f"FAQ · Sheet1 A{n}:B{n}", ""
            floor = None
            if "早餐餐厅具体营业时间" in question:
                answer, floor = breakfast, 13
                note = "延长日期请向餐厅确认"
                source += " / 概况 ¶19"
            elif "外地车牌" in question:
                answer = "外地车牌可以正常停放。住店期间请到前台领停车券，可多次进出，退房当日有效。"
                source += " / B31"
            elif "禾小馆" in question:
                note = "营业时间请咨询前台"
            location = re.fullmatch(r"酒店(\d+)楼[。]?", answer.strip())
            if location:
                floor = int(location[1])
            kind = "营业时间" if 55 <= n <= 62 else "常用问答"
            if floor and location:
                kind = "酒店设施"
            yield Entry(f"faq-{n}", kind, question.strip(), answer.strip(), source, floor, note)
    finally:
        book.close()


def import_overview(p):
    for n, title, anchor in [(7, "交通与车站", "嘉兴南站"), (9, "客房规模与房型", "客房"),
                             (40, "南湖厅", "南湖厅"), (42, "户外草坪", "草坪"),
                             (46, "户外儿童嬉水池", "嬉水池"), (48, "儿童乐园", "儿童乐园"),
                             (50, "健身房", "健身房"), (52, "自助洗衣房", "洗衣房")]:
        if anchor not in p[n]:
            raise ValueError(f"概况 ¶{n} 排版变化，请复核")
        floor = re.search(r"(\d+)楼", p[n])
        end = n + 1 if n >= 40 else n
        body = " ".join(p[i] for i in range(n, end + 1))
        if n >= 46:
            body = p[n] + " · 开放时间 " + re.split("开放时间[:：]", p[end])[-1]
        yield Entry(f"overview-{n}", "酒店设施", title, body, f"概况 ¶{n}–{end}",
                    int(floor[1]) if floor else None,
                    "住店期间请到前台领停车券，退房当日有效。" if n == 7 else "")


def import_travel(p):
    starts = [i for i, text in p.items() if re.match(r"^\d+\.\s*", text)]
    routes = [(i, re.fullmatch(r"【(.+?)】[：:](.+)", text)) for i, text in p.items()]
    if len(starts) != 12 or sum(bool(m) for _, m in routes) != 6:
        raise ValueError("攻略结构有变化，请复核景点与路线")
    places = {}
    for n in starts:
        title = re.sub(r"^\d+\.\s*", "", p[n])
        end = n + 2
        while p.get(end + 1) and not re.match(r"^(?:\d+\.|[一二三四五]、)", p[end + 1]):
            end += 1
        if "车程" not in p[n + 1] or "游玩时长" not in p[n + 2]:
            raise ValueError(f"攻略 ¶{n} 缺少车程或游玩时长")
        details = " ".join(p[i] for i in range(n + 1, end + 1))
        if title[:2] in places:
            raise ValueError(f"景点简称不唯一，请核对攻略 ¶{n}")
        places[title[:2]] = (title, p[n + 1], p[n + 2], n)
        yield Entry(f"place-{n}", "周边景点", title, details, f"攻略 ¶{n}–{end}", conditions="从酒店出发，车程仅供参考")
    for n, match in routes:
        if not match:
            continue
        title, itinerary = match.groups()
        first = itinerary.split("→")[1].strip()
        stops = ["西塘", "乌镇"] if "西塘/乌镇" in first else [first[:2]]
        info = [places[s] for s in stops]
        detail = "；".join(f"{name} · {distance} · {duration}" for name, distance, duration, _ in info)
        if "梅花洲" in itinerary:
            detail += " · 需购票"
        if "嘉兴博物馆" in itinerary:
            detail += " · 周一闭馆（法定节假日除外）"
        source = "攻略 ¶" + "、".join(map(str, [n, *(r[3] for r in info)]))
        yield Entry(f"route-{n}", "推荐路线", title, f"{itinerary}。首站参考 · {detail}", source,
                    conditions="首站游玩时长不含往返车程")


def collect(folder):
    faq = one(folder, "*FAQ*.xlsx")
    overview = one(folder, "*概况*.docx")
    travel = one(folder, "*攻略*.docx")
    files = [faq, overview, travel, GENERATOR]
    template = runpy.run_path(str(GENERATOR))
    breakfast, = [a for q, a in template["FAQ_ZH"] if "自助早餐在哪里吃" in q]
    entries = list(import_faq(faq, breakfast))
    if len(entries) != 85 or not any("延长日期" in row.conditions for row in entries):
        raise ValueError("FAQ 版式或条数变化，请核对导入规则")
    entries.extend(import_overview(paragraphs(overview)))
    entries.extend(import_travel(paragraphs(travel)))
    # Exact FAQ questions use the official answer. Keep additional phrasings for voice retrieval.
    titles = {row.title for row in entries}
    for lang in LANGUAGES:
        for n, (q, a) in enumerate(template[f"FAQ_{lang.upper()}"], 2):
            if lang == "zh" and q in titles:
                continue
            entries.append(Entry(f"voice-{lang}-{n}", "语音问答", q, a, f"D · {lang} 第{n}行",
                                 lang=lang, audience="voice"))
    overrides = folder / "overrides.json"
    if overrides.is_file():
        files.append(overrides)
        changes = json.loads(overrides.read_text("utf-8"))
        if not isinstance(changes, dict) or changes.keys() - {r.key for r in entries}:
            raise ValueError("修订文件含未知条目")
        for i, row in enumerate(entries):
            if row.key in changes:
                patch = changes[row.key]
                if (not isinstance(patch, dict) or not patch.get("source")
                        or patch.keys() - {"body", "floor", "conditions", "expires", "source"}):
                    raise ValueError("修订需注明来源且仅允许修改正文、楼层、条件及期限")
                entries[i] = replace(row, **patch)
    for row in entries:
        if not all(isinstance(x, str) for x in (row.body, row.conditions, row.source)):
            raise ValueError(f"正文、适用条件和来源应为文本 {row.key}")
        if re.search(r"五星好评|5-star review|请跟我来|好评截图|thank-you gift|高評価レビュー|별점 5점|(?<!\d)1[3-9]\d{9}(?!\d)",
                     " ".join((row.title, row.body, row.conditions, row.source)), re.I):
            raise ValueError(f"需复核话术或隐私 {row.key}")
    return entries, {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}


def export_voice(path, output):
    data = current_content(path, voice=True)
    if not data["version"]:
        raise ValueError("没有已发布版本")
    folder = output / data["version"]
    folder.mkdir(parents=True, exist_ok=True)
    template = runpy.run_path(str(GENERATOR))
    for lang in LANGUAGES:
        items = [r for r in data["items"] if r["lang"] == lang]
        if not items or len({r["title"] for r in items}) != len(items):
            raise ValueError(f"{lang} 问答为空或问题重复")
        rows = [(r["title"], r["body"] + (" " + r["conditions"] if r["conditions"] else "")) for r in items]
        target = folder / f"FAQ_{lang}.xlsx"
        template["write_xlsx"](target, [("Question", "Answer"), *rows])
        template["validate_xlsx"](target, len(rows))
        print(lang, len(rows))
    (folder / "hotel.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8", newline="\n")
    print(folder)


def main():
    parser = argparse.ArgumentParser(description="离线酒店资料库，不访问网络和设备")
    parser.add_argument("--db", type=Path, default=ROOT / "runtime/hotel_content.sqlite3")
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("stage").add_argument("--source", type=Path, default=ROOT / "knowledge")
    sub.add_parser("list")
    sub.add_parser("inspect").add_argument("version")
    for name in ("publish", "rollback"):
        cmd = sub.add_parser(name)
        cmd.add_argument("version")
        cmd.add_argument("--reviewer", required=True)
    sub.add_parser("export").add_argument("--output", type=Path, default=ROOT / "runtime/hotel-exports")
    args = parser.parse_args()
    if args.action == "stage":
        entries, sources = collect(args.source)
        print(stage(args.db, entries, sources), dict(Counter(r.kind for r in entries)))
    elif args.action in ("publish", "rollback"):
        activate(args.db, args.version, args.reviewer, rollback=args.action == "rollback")
        print("当前版本", args.version)
    elif args.action == "export":
        export_voice(args.db, args.output)
    else:
        if args.action == "list" and not args.db.is_file():
            print("尚无资料版本，请先运行 content stage")
            return
        with closing(read_db(args.db)) as db:
            if args.action == "list":
                print("当前版本", current_content(args.db)["version"])
                rows = db.execute("SELECT version, created_at, reviewer, reviewed_at FROM releases ORDER BY rowid DESC")
            else:
                rows = db.execute("SELECT * FROM entries WHERE version=? ORDER BY rowid", (args.version,))
            for row in rows:
                print(json.dumps(dict(row), ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, OSError, sqlite3.Error, KeyError, ImportError) as exc:
        sys.exit(f"酒店资料操作未完成 · {exc}")
