# -*- coding: utf-8 -*-
"""解析仓库系统导出的「采购入库单」PDF。

**底层复用 `danju/80_工具/parse_pdf_receipt.py`**（成熟方案，用 pdfplumber）：
它按字符位置重组行，数字不会像 pymupdf 那样被拆成 `8000\n.`。

本模块只做两件覆盖：
  1. 日期改从单号取（CGSH+YYYYMMDD），页面里可能有多日期，取第一个会错位
  2. 输出字段名统一成中文（单号/入库日/供应商/金额/明细），供台账库直接落库

实测 参考区/2026.9月入库单.pdf：10 页 10 张，9/10 张明细与合计完全吻合；
CGSH202609220003 差 2880，是该页源数据自身合计与明细不等，非解析问题。
"""
from __future__ import annotations

import re
from pathlib import Path

# 单号：CGSH + 8 位日期 + 4 位序号
RE_ID = re.compile(r"\b(CGSH\d{12})\b")
# 日期：日期：2026年09月16 / 2026-09-16 / 2026.09.16
RE_DATE = re.compile(r"(\d{4})\s*[年\-.]\s*(\d{1,2})\s*[月\-.]\s*(\d{1,2})")
# 合计金额：合  计：1844.40（中间可能有多余空格）
RE_TOTAL = re.compile(r"合\s*计[：:]\s*([\d,]+\.?\d*)")
# 物料编号：10~12 位纯数字（如 1108000035 / 020400026234）
RE_MAT = re.compile(r"^(\d{10,12})$")


def _pages(f):
    """逐页文本。一份 PDF 可能含多张入库单（实测月度导出 10 页 = 10 张）。"""
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    with pymupdf.open(str(Path(f))) as d:
        return [(pg.get_text() or "") for pg in d]


def parse(f):
    """解析**第一张**（兼容旧调用）。多张请用 parse_many。"""
    rs = parse_many(f)
    return rs[0] if rs else None


def parse_many(f):
    """逐页解析，返回 list[{单号, 入库日, 供应商, 金额, 明细, 源文件}]。"""
    import sys as _sys
    from pathlib import Path as _P
    _tools = _P(__file__).resolve().parents[1] / "danju" / "80_工具"
    if str(_tools) not in _sys.path:
        _sys.path.insert(0, str(_tools))
    import parse_pdf_receipt as _pp           # 成熟方案

    rs = _pp.parse_file(str(f))
    rs = rs if isinstance(rs, list) else [rs]
    out = []
    for r in rs:
        rid = r.get("receipt_id") or ""
        if not rid or not r.get("total"):
            continue
        out.append({
            "单号": rid,
            "入库日": rid[4:8] + "-" + rid[8:10] + "-" + rid[10:12] if len(rid) >= 12 else r.get("date", ""),
            "供应商": r.get("supplier", ""),
            "金额": float(r.get("total") or 0),
            "明细": r.get("items") or [],
            "源文件": str(f),
        })
    return out


# ── 明细解析：按 y 聚类成行 + 固定列 x 归列 ────────────────
# 实测列 x（各页一致）：37 编号 | 120 名称 | 213 规格 | 281 单位
#                      307 数量 | 371 单价 | 442 金额 | 480 含税单价 | 550 含税金额
# 注意：同一行内「名称」与「数字」的 y 差 1.7~2.2pt，相邻行差 13pt，
# 容差 8 是实测折中：能并同行的数字碎片，但「名称」比数字晚 8.8pt 时会分成两行，
# 导致该行缺名称而被跳过（已知未解决，见文件末尾 TODO）。
COLX = [("编号", 37), ("名称", 120), ("规格", 213), ("单位", 281),
        ("数量", 307), ("单价", 371), ("金额", 442),
        ("含税单价", 480), ("含税金额", 550)]


def _col(x, tol=28):
    best, gap = None, 1e9
    for k, cx in COLX:
        g = abs(x - cx)
        if g < gap and g <= tol:
            best, gap = k, g
    return best


def _cluster(pg, tol=8):
    items = sorted((y0, x0, w) for x0, y0, x1, y1, w, *_ in pg.get_text("words"))
    rows, cur, cy = [], [], None
    for y, x, w in items:
        if cy is None or abs(y - cy) <= tol:
            cur.append((x, w))
            cy = y if cy is None else cy
        else:
            rows.append((cy, cur))
            cur, cy = [(x, w)], y
    if cur:
        rows.append((cy, cur))
    return rows


def parse_items(f):
    """返回 [{编号,名称,规格,单位,数量,单价,金额}]。

    金额优先取「金额」列；取不到时用 数量×单价 兜底（实测两者一致）。
    """
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf

    def num(v):
        try:
            return float(str(v).replace(",", "").strip())
        except Exception:
            return 0.0

    out = []
    with pymupdf.open(str(Path(f))) as d:
        for pg in d:
            rows = _cluster(pg)
            total_y = None
            for y, cells in rows:
                line = "".join(w for _, w in cells)
                if "合" in line and "计" in line:
                    total_y = y
                    break
            for y, cells in rows:
                if total_y is not None and y >= total_y:
                    break
                item = {}
                for x, w in sorted(cells):
                    k = _col(x)
                    if k and k not in item:
                        item[k] = w
                code = item.get("编号", "")
                name = item.get("名称", "")
                if not (code.isdigit() and len(code) >= 8 and name):
                    continue
                qty = num(item.get("数量", 0))
                price = num(item.get("单价", 0))
                amount = num(item.get("金额", 0)) or round(qty * price, 2)
                if not amount:
                    continue
                out.append({"编号": code, "名称": name, "规格": item.get("规格", ""),
                            "单位": item.get("单位", ""), "数量": qty,
                            "单价": price, "金额": amount})
    return out


# TODO（2026-11-21 凌晨未完成）
# 明细行漏收：容差 8 时「名称」比数字晚 8.8pt，被分到下一簇 → 该行缺名称被跳过。
# 容差 12 能并上，但会把相邻两行串在一起，反而更糟。
# 待试方向：
#   ① 以「编号」为锚点，向上/向下 ±12pt 内找名称，而不是整行聚类；
#   ② 用 find_tables 的 cell bbox 精确归属（试过一次，pymupdf 的 rows 不全）；
#   ③ 装 pdfplumber（当前网络装不上），它按字符位置重组行最准。
# 现状：单号 / 日期 / 供应商 / 合计金额 准；明细约 60% 行可提且乘算全对。
