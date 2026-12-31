# -*- coding: utf-8 -*-
"""生成「采购物资台账」——按月分 sheet 的物料明细表。

模板：`60_系统/模板/03_单据类/采购物资台帐.xls`
  · sheet `1月`~`12月` 是主表（14 列）
  · 另有 药剂合计 / 供应商合计 / 类别合计 / 类别11 / 信息 几张统计表，本模块不动

列（用户 2026-11-21 定）：
  物料编号 | 物料名称 | 规格型号 | 计量单位 | 数量 | 实际单价 | 实际金额
  | 采购日期 | 事由 | 供应商 | 进度 | 其他 | 单号 | 汇总

只填有数据的列，其余留空。数据源是 `台账.db` 的 `入库单` 表（明细已含单价金额）。

做法照搬参考区 `rebuild_outputs.py`：**复制模板工作簿**（保留格式），
按月份往对应 sheet 从第 2 行开始写，末尾写合计。
"""
from __future__ import annotations

import sys
from pathlib import Path

import xlrd
import xlwt
from xlutils.copy import copy

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import ledger_db, paths  # noqa: E402

HEADERS = ["物料编号", "物料名称", "规格型号", "计量单位", "数量", "实际单价",
           "实际金额", "采购日期", "事由", "供应商", "进度", "其他", "单号", "汇总"]
TPL = Path(paths.DATA) / "60_系统" / "模板" / "03_单据类" / "采购物资台帐.xls"
OUT_DIR = Path(paths.DATA) / "40_归档" / "台账快照（随档留一份）"  # 用户 2026-11-21：放归档根目录


def _items_of(receipt_row):
    """把 入库单.明细（编号|名称|规格|单位|数量|单价|金额 多行）拆成 list。"""
    out = []
    for line in (receipt_row.get("明细") or "").split("\n"):
        p = line.split("|")
        if len(p) < 7:
            continue
        out.append({"编号": p[0], "名称": p[1], "规格": p[2], "单位": p[3],
                    "数量": p[4], "单价": p[5], "金额": p[6]})
    return out


def build(year=None, out=None):
    """生成台账。year 只保留该年（默认取数据里最新年份）。返回输出路径。"""
    rows = [dict(r) for r in ledger_db.conn().execute("SELECT * FROM 入库单")]
    if not rows:
        raise RuntimeError("入库单表为空，先投一份入库单 PDF")

    if year is None:
        ys = [r["入库日"][:4] for r in rows if r.get("入库日")]
        year = max(ys) if ys else ""

    by_month = {}
    for r in rows:
        if not r.get("入库日") or (year and not r["入库日"].startswith(str(year))):
            continue
        m = int(r["入库日"][5:7])
        for it in _items_of(r):
            by_month.setdefault(m, []).append({
                "物料编号": it["编号"], "物料名称": it["名称"], "规格型号": it["规格"],
                "计量单位": it["单位"], "数量": it["数量"], "实际单价": it["单价"],
                "实际金额": it["金额"], "采购日期": r["入库日"], "事由": "",
                "供应商": r.get("供应商", ""), "进度": "", "其他": "",
                "单号": r["单号"], "汇总": "",
            })

    rb = xlrd.open_workbook(str(TPL), formatting_info=True)
    wb = copy(rb)
    names = rb.sheet_names()
    style = xlwt.easyxf("font: name SimSun, height 200")
    bold = xlwt.easyxf("font: name SimSun, height 200, bold on")
    num = xlwt.easyxf("font: name SimSun, height 200", num_format_str="0.00")

    total_all = 0.0
    for m in sorted(by_month):
        nm = "%d月" % m
        if nm not in names:
            print(f"[跳过] 模板无 {nm}，{len(by_month[m])} 条未写")
            continue
        ws = wb.get_sheet(names.index(nm))
        recs = by_month[m]
        for i, rec in enumerate(recs):
            for c, h in enumerate(HEADERS):
                v = rec.get(h, "")
                if h in ("数量", "实际单价", "实际金额") and v not in ("", None):
                    try:
                        ws.write(1 + i, c, float(v), num)
                        continue
                    except Exception:
                        pass
                ws.write(1 + i, c, v, style)
        total = sum(float(x["实际金额"] or 0) for x in recs)
        total_all += total
        # 合计写到模板原有的「合计：」行——各月行数不一致（1月63行、9月62行），
        # 不能按 nrows-1 算，直接找列0含「合计」的那行
        src_sh = rb.sheet_by_index(names.index(nm))
        last = None
        for rr in range(src_sh.nrows - 1, 0, -1):
            if "合计" in str(src_sh.cell_value(rr, 0)):
                last = rr
                break
        ws.write(last if last is not None else 1 + len(recs), 6, total, bold)
        print(f"  {nm}: {len(recs)} 条，合计 {total:,.2f}")

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = Path(out) if out else OUT_DIR / f"采购台账_{year}.xls"
    wb.save(str(out))
    print(f"[ok] {out}  共 {sum(len(v) for v in by_month.values())} 条，合计 {total_all:,.2f}")
    return out


if __name__ == "__main__":
    y = sys.argv[1] if len(sys.argv) > 1 else None
    build(y)
