# -*- coding: utf-8 -*-
"""把「付款单、发票及验收资料」这类合并扫描件按页类型拆开并归位。

用法：
    python tools/split_merged.py <pdf路径> --short 机械油及电气配件 [--dry]

分类规则（2026-11-23 用户确认）：
    发票   → 关键词 发票代码/发票号码/价税合计/销售方/购买方
    验收   → 验收/入库/固定资产/调试验收/到货
    付款单 → 付款单/付款申请/收款单位/付款金额
    判不出来 → 不拆，原样留着让人看
同类型多页合成一份；发票按页单独成份（一张发票一页最常见）。
"""
import argparse
import re
import sys
from pathlib import Path

import pymupdf

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))
from oa_common import naming_std as ns  # noqa: E402
from modules.m07_receipt import scan_receipts as sr  # noqa: E402
from danju import paths as dp  # noqa: E402

KW = [("发票", ("发票代码", "发票号码", "价税合计", "销售方", "购买方", "开票日期")),
      ("验收资料", ("验收", "入库", "固定资产", "到货", "调试",
                    "采购部门经理", "仓库保管员", "材料会计")),
      ("付款单", ("付款单", "付款申请", "收款单位", "付款金额"))]


def kind_of(lines):
    t = "".join(lines)
    if len(t.strip()) < 8:          # 几乎没有文字层的纯图 → 现场照片
        return "现场照片"
    best, hit = "其他", 0
    for k, words in KW:
        n = sum(1 for w in words if w in t)
        if n > hit:
            best, hit = k, n
    return best


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf")
    ap.add_argument("--short", required=True, help="项目简称（用于命名）")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    src_path = Path(a.pdf)
    proj = src_path.parents[1] if src_path.parent.name == "其他" else src_path.parent
    tmp = Path(r"D:\workbuddy\tmp\splitpg")
    tmp.mkdir(parents=True, exist_ok=True)

    doc = pymupdf.open(str(src_path))
    kinds = []
    for i, pg in enumerate(doc):
        img = tmp / f"m{i+1}.png"
        pg.get_pixmap(dpi=150).save(str(img))
        lines = sr.ocr_one(str(img), i, dp.OCR_SCRIPT, str(tmp / "ocr"))
        k = kind_of(lines)
        kinds.append(k)
        print(f"  p{i+1}: {k:5s}  {' / '.join([x for x in lines[:2] if x])[:56]}")
    doc.close()

    print("分页：", " ".join(f"{i+1}:{k}" for i, k in enumerate(kinds)))
    if any(k == "其他" for k in kinds):
        print("⚠ 有页判不出来，不拆（请人工看）")
        return 1
    if a.dry:
        return 0

    groups = {}
    for i, k in enumerate(kinds):
        groups.setdefault(k, []).append(i)

    src = pymupdf.open(str(src_path))
    for k, pages in groups.items():
        if k == "发票":                      # 一张发票一份，避免两张合成一个文件
            splits = [[p] for p in pages]
        else:
            splits = [pages]
        for ps in splits:
            out = pymupdf.open()
            for p in ps:
                out.insert_pdf(src, from_page=p, to_page=p)
            d = proj / ns.stage_dir(k, ".pdf")
            d.mkdir(parents=True, exist_ok=True)
            name = ns.archive_name(k, a.short, None, "pdf")
            dst = d / name
            n = 2
            while dst.exists():
                dst = d / f"{Path(name).stem}_{n}.pdf"
                n += 1
            out.save(str(dst))
            out.close()
            print(f"  ✓ {k}（{len(ps)} 页）→ {dst.relative_to(proj)}")
    src.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
