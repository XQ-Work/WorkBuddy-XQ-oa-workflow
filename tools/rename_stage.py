# -*- coding: utf-8 -*-
"""项目夹内的件按九类件规范改名（用户 2026-11-25 定）。

OA 表单里下载下来的附件是原名（如「申购单（7.5kw变频器采购）.pdf」），
进项目夹后要按规范改成「01 申购单（7.5kw变频器）金额：1820.pdf」。
金额一律取**项目卡**（用户确认 2026-11-25：九类件金额只认项目卡）。

用法：
    python tools/rename_stage.py --codes 20261125001,20261125002 --dry
    python tools/rename_stage.py --codes ...      # 真改，出对照清单
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from oa_common import naming_std, paths, projcard   # noqa: E402

OUTROOT = paths.DATA / "50_记录" / "回单解析"

# 附件原名 → 材料类型（按关键词，长词优先）
KIND_HINTS = [
    ("供应商报价", "供应商报价及资质"), ("报价单", "报价单及资质"), ("资质", "供应商报价及资质"),
    ("比质比价", "比质比价报告单"), ("比价", "比质比价报告单"),
    ("合同会签", "流程会签"), ("会签", "流程会签"),
    ("采购合同", "采购合同"), ("合同", "采购合同"),
    ("事项审批", "事项审批"), ("申购单", "申购单"), ("申购", "申购单"),
    ("付款单", "付款单"), ("付款申请", "付款申请"), ("付款流程", "付款流程"),
    ("验收", "验收资料"), ("入库单", "入库单"), ("发票", "发票"),
    ("回单", "银行回单"),
]


def kind_of(name: str):
    stem = Path(name).stem
    for kw, kind in KIND_HINTS:
        if kw in stem:
            return kind
    return ""


def amount_of(proj: Path):
    card = projcard._parse(projcard.card_path(proj))
    for k in ("预估金额", "合同额", "付款额", "发票额", "事项审批额"):
        v = str(card.get(k) or "").replace(",", "").strip()
        if v:
            try:
                return float(v)
            except ValueError:
                pass
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--codes", required=True, help="项目编号，逗号分隔")
    ap.add_argument("--dry", action="store_true")
    args = ap.parse_args()

    codes = [c.strip() for c in args.codes.split(",") if c.strip()]
    log, renamed, skipped = [], 0, 0
    for code in codes:
        hits = [d for d in Path(paths.ARCHIVE).rglob(f"{code}-*") if d.is_dir()]
        if not hits:
            print(f"! 找不到项目 {code}")
            continue
        proj = sorted(hits, key=lambda p: len(str(p)))[0]
        short = proj.name.split("-", 1)[-1]
        amt = amount_of(proj)
        # 拉下来的附件常被 classify 判成「其他」，这里按文件名重新归位 + 改名
        for f in sorted(proj.rglob("*.pdf")):
            rel = f.relative_to(proj)
            if rel.parts and ("生成物料" in rel.parts[0] or "待确认" in rel.parts[0]):
                continue
            kind = kind_of(f.name)
            if not kind:
                skipped += 1
                log.append({"项目": proj.name, "原文件": str(rel), "新文件名": "",
                            "结果": "跳过（认不出类型）"})
                continue
            stage = naming_std.STAGE_DIR.get(kind)
            d = proj / stage if stage else f.parent
            if amt:
                new = naming_std.archive_name(kind, short, f"{amt:.0f}", "pdf")
            else:
                new = f"{stage[:2] if stage else ''} {kind}（{short}）.pdf".strip()
            dst = d / new
            if f == dst:
                skipped += 1
                continue
            if dst.exists():
                skipped += 1
                log.append({"项目": proj.name, "原文件": str(rel), "新文件名": str(dst.relative_to(proj)),
                            "结果": "跳过（目标已存在）"})
                continue
            print(f"  {proj.name}: {rel} → {dst.relative_to(proj)}")
            if not args.dry:
                d.mkdir(parents=True, exist_ok=True)
                f.rename(dst)
                # 搬空了的旧夹（如「其他」）留空不删，避免误伤
            renamed += 1
            log.append({"项目": proj.name, "原文件": str(rel), "新文件名": str(dst.relative_to(proj)),
                        "结果": "改名+归位" if not args.dry else "将改名+归位"})

    if log and not args.dry:
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "改名对照"
        cols = ["项目", "原文件", "新文件名", "结果"]
        ws.append(cols)
        for x in log:
            ws.append([x.get(c, "") for c in cols])
        ws.freeze_panes = "A2"
        for c, w in zip("ABCD", (38, 52, 52, 20)):
            ws.column_dimensions[c].width = w
        out = OUTROOT / dt.date.today().strftime("%Y%m%d") / "改名对照.xlsx"
        wb.save(out)
        print(f"\n对照清单 → {out}")
    print(f"改名 {renamed}｜跳过 {skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
