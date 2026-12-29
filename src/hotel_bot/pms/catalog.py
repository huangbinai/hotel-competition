"""Validate and preview an inventory count before applying the whole CSV in one transaction."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3

from ..db import now_iso
from .bom import SCENARIOS
from .errors import PmsValidationError, conflict


COLUMNS = ("耗材编码", "名称", "单位", "实盘库存", "安全库存", "基准库存", "补货触发点", "续住用量", "翻房用量", "预抵用量")
FIELDS = ("item", "label_zh", "unit", "stock", "safety", "par_level", "reorder_point", *SCENARIOS)
ORIGINS = {
    **dict.fromkeys(("dental", "slippers", "comb", "shower_cap", "shaving_kit"), "酒店 FAQ 第 13 行"),
    **dict.fromkeys(("child_dental", "child_slippers"), "酒店 FAQ 第 23 行"),
    "water": "参考 FAQ 第 61 行",
    "paper": "参考 FAQ 第 10 行",
    "coffee": "参考酒店概况第 12 段",
    "tea": "参考酒店概况第 12 段",
    "shampoo": "演示假设",
    "wash": "演示假设",
}


def describe_items(inventory: list[dict]) -> list[dict]:
    return [{**{key: row[key] for key in FIELDS}, "active": bool(row["active"]),
             "revision": row["revision"], "origin": ORIGINS.get(row["item"], "自定义")}
            for row in inventory]


def _invalid(line: int, message: str) -> PmsValidationError:
    return PmsValidationError("INVALID_CATALOG_CSV", f"第 {line} 行，{message}")


def _number(value: str, line: int, column: str, limit: int = 1_000_000) -> int:
    if not re.fullmatch(r"[0-9]{1,7}", value) or int(value) > limit:
        raise _invalid(line, f"{column}须为 0 到 {limit} 的整数")
    return int(value)


def _validate(cells: list[str], line: int, existing: dict[str, dict]) -> dict:
    if len(cells) != len(COLUMNS):
        raise _invalid(line, f"需要 {len(COLUMNS)} 列，请对照模板检查分隔符和空列")
    values = [s.strip() for s in cells]
    item, label, unit = values[:3]
    if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", item) or re.search(r"\d{11}", item):
        raise _invalid(line, "编码须以小写字母开头，仅限小写字母、数字和下划线，最多 32 位")
    if (not re.fullmatch(r"[\u3400-\u9fffA-Za-z0-9][\u3400-\u9fffA-Za-z0-9 ()（）,，·/_-]{0,39}", label)
            or re.search(r"\d{11}", label) or not re.fullmatch(r"[\u3400-\u9fffA-Za-z]{1,8}", unit)):
        raise _invalid(line, "请核对名称（1–40 字）和单位（1–8 个汉字或字母），勿填个人信息或公式")
    old = existing.get(item)
    if old:
        if not old["active"]:
            raise _invalid(line, "耗材已停用，请先在目录恢复")
        if label != old["label_zh"] or unit != old["unit"]:
            raise _invalid(line, "已有编码的名称和单位必须与目录一致")
    data = dict(zip(FIELDS[:3], values[:3], strict=True))
    for i in range(3, 7):
        data[FIELDS[i]] = _number(values[i], line, COLUMNS[i])
    if data["par_level"] and data["reorder_point"] > data["par_level"]:
        raise _invalid(line, "补货触发点不能超过基准库存")
    for i in range(7, 10):
        if item in ORIGINS:
            if values[i]:
                raise _invalid(line, "内置耗材按房型配置，请留空最后三列")
            data[FIELDS[i]] = None
        else:
            data[FIELDS[i]] = _number(values[i], line, COLUMNS[i], 1000)
    return data


def preview_import(content: str, inventory: list[dict], *, create_only: bool = False) -> dict:
    if len(content.encode("utf-8")) > 256 * 1024:
        raise _invalid(1, "文件不能超过 256 KB")
    reader = csv.reader(io.StringIO(content.removeprefix("\ufeff"), newline=""), strict=True)
    existing = {r["item"]: r for r in inventory}
    seen: set[str] = set()
    changes = []
    try:
        if tuple(next(reader, [])) != COLUMNS:
            raise _invalid(1, "表头或列顺序不符，请使用 UTF-8 标准模板")
        for cells in reader:
            if not cells:
                continue
            line = reader.line_num
            if len(changes) >= 500:
                raise _invalid(line, "一次最多导入 500 项")
            data = _validate(cells, line, existing)
            item = data["item"]
            if item in seen:
                raise _invalid(line, "同一文件中耗材编码重复")
            seen.add(item)
            old = existing.get(item)
            if old and create_only:
                raise _invalid(line, "编码已存在，请使用其他编码")
            before = {key: old[key] for key in (*FIELDS, "revision")} if old else None
            action = "create" if not old else "update" if any(old[k] != v for k, v in data.items()) else "skip"
            changes.append({"action": action, "before": before, "after": data})
    except csv.Error as exc:
        raise _invalid(reader.line_num or 1, "CSV 格式错误，请检查引号和分隔符") from exc
    if not changes or (create_only and len(changes) != 1):
        raise _invalid(2, "请填写一条耗材记录" if create_only else "没有可导入的耗材")
    # Bind the confirmation to the normalized file and the revisions actually previewed.
    token = hashlib.sha256(json.dumps(changes, sort_keys=True).encode()).hexdigest()
    return {"token": token, "changes": changes}


def record_move(conn: sqlite3.Connection, operation: str, old: dict | None, row: dict) -> None:
    before = old or {"stock": 0, "safety": 0, "daily_bias": 0}
    conn.execute(
        "INSERT INTO pms_inventory_moves(ts,item,operation,stock_before,stock_after,safety_before,"
        "safety_after,bias_before,bias_after) VALUES (?,?,?,?,?,?,?,?,?)",
        (now_iso(), row["item"], operation, before["stock"], row["stock"], before["safety"],
         row["safety"], before["daily_bias"], before["daily_bias"]),
    )


def apply_import(conn: sqlite3.Connection, preview: dict, token: str) -> int:
    if token != preview["token"]:
        raise conflict("STALE_CATALOG", "文件或库存已变化，请重新预览后确认")
    count = 0
    for change in preview["changes"]:
        if change["action"] == "skip":
            continue
        row = change["after"]
        old = conn.execute("SELECT * FROM pms_inventory WHERE item=?", (row["item"],)).fetchone()
        conn.execute(
            "INSERT INTO pms_inventory(item,label_zh,unit,stock,safety,par_level,reorder_point,"
            "stayover,checkout_turnover,pre_arrival) VALUES (:item,:label_zh,:unit,:stock,:safety,:par_level,"
            ":reorder_point,:stayover,:checkout_turnover,:pre_arrival) ON CONFLICT(item) DO UPDATE SET "
            "stock=:stock,safety=:safety,par_level=:par_level,reorder_point=:reorder_point,stayover=:stayover,"
            "checkout_turnover=:checkout_turnover,pre_arrival=:pre_arrival,revision=revision+1", row,
        )
        record_move(conn, "catalog_create" if old is None else "catalog_update", dict(old) if old else None, row)
        count += 1
    return count
