# -*- coding: utf-8 -*-
"""入库单生成验收单后的收尾动作（用户确认 2026-12-29）。

规则：
  1) 入库单 → 验收单 生成后，立即重建 `40_归档\\台账快照（随档留一份）\\采购台账_YYYY.xls`
     把入库单明细写进采购台账；
  2) 验收单已出、且项目已有发票（台账.发票 有记录，或项目夹 07/08 有发票 PDF）→
     自动生成付款单（payment_pipeline.build，同时把 事项审批/合同会签/采购合同(已用印)
     复制一份到付款单所在打印日期目录）；
     已有付款单（项目夹 07 或 生成版 07 有「付款单*」）则跳过，不重复出单。
"""
from __future__ import annotations

import datetime
import sys
from pathlib import Path

from oa_common import ledger_db, paths


def refresh_purchase_ledger(year=None):
    """重建采购台账（数据源=台账.db 入库单表，含明细）。失败只提示，不拦主流程。"""
    try:
        base = Path(paths.DATA) / "src"
        if str(base) not in sys.path:
            sys.path.insert(0, str(base))
        from tools import gen_purchase_ledger as gpl
        out = gpl.build(year=year)
        return out
    except Exception as e:
        print(f"  [采购台账] 刷新失败（不影响主流程）：{type(e).__name__}: {str(e)[:90]}")
        return None


def _proj_of(code):
    root = Path(paths.ARCHIVE)
    if not root.is_dir():
        return None
    hits = [d for d in root.iterdir() if d.is_dir() and d.name.startswith(f"{code}-")]
    return hits[0] if len(hits) == 1 else None


def has_invoice(code):
    try:
        if ledger_db.invoices(code):
            return True
    except Exception:
        pass
    p = _proj_of(code)
    if p:
        for sub in ("07_付款", "08_验收资料"):
            d = p / sub
            if d.is_dir() and any("发票" in f.name and f.suffix.lower() == ".pdf"
                                  for f in d.rglob("*.pdf")):
                return True
    return False


def _has_payment(proj, code):
    cands = [proj / "07_付款",
             Path(paths.DATA) / "50_记录" / "生成版" / proj.name / "07_付款"]
    for d in cands:
        if d.is_dir() and any(f.is_file() and "付款单" in f.name for f in d.glob("*")):
            return True
    return False


def ensure_payment(code, date=None):
    """有发票且尚无付款单 → 生成付款单（payment_pipeline.build 会顺带备好打印附件）。"""
    proj = _proj_of(code)
    if not proj:
        return None
    if not has_invoice(code):
        return None
    if _has_payment(proj, code):
        return None
    from oa_common import payment_pipeline as pp
    try:
        xlsx, pdf, lp = pp.build(code, date=date or datetime.date.today().isoformat())
        return xlsx
    except Exception as e:
        print(f"  [付款单] {proj.name} 自动生成跳过：{str(e)[:120]}")
        return None


def after_acceptance(projects=None, date=None):
    """验收单生成后的统一收尾。projects 可为空（只刷采购台账）。"""
    refresh_purchase_ledger()
    codes = []
    for x in (projects or []):
        s = str(x)
        code = s.split("-", 1)[0] if "-" in s else s
        if code not in codes:
            codes.append(code)
    out = []
    for code in codes:
        try:
            hit = ensure_payment(code, date=date)
            if hit:
                out.append(hit)
        except Exception as e:
            print(f"  [收尾] {code} 付款单处理失败：{str(e)[:90]}")
    return out
