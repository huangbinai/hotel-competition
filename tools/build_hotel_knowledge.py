"""Build the runtime hotel corpus and a separate source discrepancy log. No Office required."""

from __future__ import annotations

import argparse
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import posixpath
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
FAQ = "嘉兴南湖雷迪森酒店 常用问答FAQ.xlsx"
OVERVIEW = "嘉兴南湖雷迪森酒店整体概况介绍.docx"
TRAVEL = "嘉兴南湖雷迪森酒店·周边景点游玩全攻略.docx"


def _rich_text(node: ET.Element) -> str:
    return "".join(t.text or "" for t in node.findall(".//{*}t")).strip()


def read_faq(data: bytes) -> dict[int, tuple[str, str]]:
    """Read only populated question/answer pairs. Column C contains a template example."""
    with ZipFile(BytesIO(data)) as book:
        sheets = ET.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")
        if len(sheets) != 1 or sheets[0].get("name") != "Sheet1":
            raise ValueError("FAQ 工作表发生变化，请复核来源")
        rel_id = next(v for k, v in sheets[0].items() if k.endswith("}id"))
        rels = ET.fromstring(book.read("xl/_rels/workbook.xml.rels"))
        target = next(r.attrib["Target"] for r in rels if r.get("Id") == rel_id)
        path = posixpath.normpath(posixpath.join("xl", target)).lstrip("/")
        sheet = ET.fromstring(book.read(path))
        strings = []
        if "xl/sharedStrings.xml" in book.namelist():
            strings = [_rich_text(si) for si in ET.fromstring(book.read("xl/sharedStrings.xml"))]
        rows: dict[int, dict[str, str]] = {}
        for cell in sheet.findall(".//{*}c"):
            address = re.fullmatch(r"([AB])(\d+)", cell.attrib["r"])
            if not address:
                continue
            if cell.find("{*}f") is not None:
                raise ValueError(f"请复核公式单元格 {cell.attrib['r']}")
            value = cell.findtext("{*}v") or ""
            if cell.get("t") == "inlineStr":
                value = _rich_text(cell)
            elif cell.get("t") == "s" and value:
                value = strings[int(value)]
            if value.strip():
                rows.setdefault(int(address[2]), {})[address[1]] = value.strip()
        if rows.pop(1, None) != {"A": "Question", "B": "Answer"} or set(rows) != set(range(3, 88)):
            raise ValueError("FAQ 表头或有效行发生变化，请复核问法映射及冲突处理")
        if any(set(row) != {"A", "B"} for row in rows.values()) or len({r["A"] for r in rows.values()}) != 85:
            raise ValueError("FAQ 存在重复问题或空白问答")
        return {i: (rows[i]["A"], rows[i]["B"]) for i in sorted(rows)}


def read_paragraphs(data: bytes) -> dict[int, str]:
    with ZipFile(BytesIO(data)) as doc:
        tree = ET.fromstring(doc.read("word/document.xml"))
    if any(tree.find(f".//{{*}}{tag}") is not None for tag in ("ins", "del", "tbl", "txbxContent")):
        raise ValueError("Word 新增修订、表格或文本框，请先复核提取规则")
    paragraphs = {}
    for i, p in enumerate(tree.findall(".//{*}p"), 1):
        text = "".join(
            (node.text or "") if node.tag.endswith("}t") else " "
            for node in p.iter() if node.tag.endswith(("}t", "}tab", "}br", "}cr"))
        ).strip()
        if text:
            paragraphs[i] = text
    return paragraphs


def build(reference: Path) -> dict[str, str]:
    # Explicit allowlist. Ignore Office lock files and never read historical copies.
    sources = {name: (reference / name).read_bytes() for name in (FAQ, OVERVIEW, TRAVEL)}
    faq = read_faq(sources[FAQ])
    # Aliases and safety overrides reference source rows. Reordering must not swap answers silently.
    questions = "\n".join(question for question, _ in faq.values())
    if sha256(questions.encode()).hexdigest() != "15841d47cdb1e46f407a839c937eaa0a22ca0c983ed9b90e5486f909e0dc5429":
        raise ValueError("FAQ 问题或顺序有变，请复核行号对应的同义问法、隐私与应急规则")
    overview = read_paragraphs(sources[OVERVIEW])
    travel = read_paragraphs(sources[TRAVEL])
    if not overview or not travel or any("\n" in s or "\r" in s for pair in faq.values() for s in pair):
        raise ValueError("请复核空文档或多行问答的提取格式")
    if (any(i not in overview for i in (3, 19, 22, 24, 28, *range(30, 42)))
            or "会议室" not in overview[28] or "包厢" not in overview[22]
            or "茗茶" not in overview[24] or "坐落于" not in overview[3]
            or any(not re.match(r"\d+\. ", travel.get(i, "")) for i in (4, 15, 34))
            or "可打卡" not in travel.get(37, "")):
        raise ValueError("Word 段落布局已变化，请复核冲突记录和快捷摘录的段落号")

    # Only suppress the conflicting timetable. Retain the food description verbatim.
    original = overview[19]
    suppressed, sep, rest = original.partition("，餐品")
    if not (sep and suppressed.startswith("自助早餐") and "周五、周六" in suppressed
            and "周一至周五" in faq[55][1] and "周末及节假日" in faq[55][1]):
        raise ValueError("早餐原文已变更，请复核 Sheet1 B55 与整体概况 P19 的冲突")
    overview[19] = "自助早餐（时段见 FAQ 055），餐品" + rest
    log = [
        "# 比赛资料冲突与复核记录", "",
        "由 `tools/build_hotel_knowledge.py` 生成。此文件仅供复核，不载入对话。", "",
        "## 早餐时段", "",
        f"- 采用 `{FAQ}` Sheet1 B55 原文「{faq[55][1]}」",
        f"- `{OVERVIEW}` P19 原文「{original}」",
        "- 两者在周五、周日的截止时间上有差异。问答采用 FAQ，概况段落仅保留餐品说明。", "",
        "## 统计口径待确认", "",
        f"- 整体概况 P28 原文「{overview[28]}」",
        "- 同文 P30–P41 列有可分拆、可连通的场所。保留原文，按名称和楼层答复，不用名称数推断可独立使用的会议室总数。", "",
        "## 不能据此推断的事项", "",
        "- 整体概况 P22 提到中餐包厢总数。FAQ 054、075–087 分楼层列出名称，编号不连续。"
        "不要补齐缺号，或把不同楼层的包厢都归为同一餐厅。",
        "- 整体概况 P24 的“全天”描述不用于推算大堂吧营业时间或下午茶时段。分别采用 FAQ 057 和 060。",
        "- FAQ 009 的退房表述有凌晨到店前提。普通入住、多晚订单和延迟退房需要另行核实。", "",
        "## 原始文件 SHA-256", "",
        *(f"- `{sha256(data).hexdigest()}`  `{name}`" for name, data in sources.items()), "",
    ]
    lines = [
        "# 比赛方酒店资料", "",
        "由 `tools/build_hotel_knowledge.py` 从 `reference/` 生成，请勿手工修改。"
        "FAQ 优先。编号对应原始工作表行号和 Word 段落号，空段计入编号。", "",
        f"## {FAQ} · Sheet1 A/B", "",
    ]
    for row, (question, answer) in faq.items():
        lines.extend([f"### FAQ {row:03}", f"问：{question}", f"答：{answer}", ""])
    for name, label, paragraphs in ((OVERVIEW, "概况", overview), (TRAVEL, "攻略", travel)):
        lines.extend([f"## {name}", ""])
        for i, text in paragraphs.items():
            lines.extend([f"【{label} P{i:02}】{text}", ""])
    return {"config/hotel_knowledge.md": "\n".join(lines), "docs/KNOWLEDGE-CONFLICTS.md": "\n".join(log)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="check for drift without writing files")
    args = parser.parse_args()
    stale = False
    for name, text in build(ROOT / "reference").items():
        path = ROOT / name
        data = text.encode("utf-8")
        if path.exists() and path.read_bytes() == data:
            print(f"OK {name}")
        elif args.check:
            print(f"STALE {name}")
            stale = True
        else:
            path.write_bytes(data)
            print(f"Generated {name}")
    return int(stale)


if __name__ == "__main__":
    raise SystemExit(main())
