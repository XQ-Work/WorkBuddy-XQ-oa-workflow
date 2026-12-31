# -*- coding: utf-8 -*-
"""08 验收件按内容判定件型并重命名（用户 2026-11-25）。

背景：固定资产验收单、服务验收单、入库单在投料时都只叫「验收单」，
人工不会细分。这里 OCR 首页文字，按关键词把件型认出来再改名。

用法：
    python tools/classify_08.py 20261124001 --dry
    python tools/classify_08.py 20261124001 --apply

判定：固定资产 > 入库 > 竣工 > 验收单（都不命中保持原名，不猜）。
得分相同或都为 0 时不动，打印「待确认」，交人工。
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common import naming_std as ns, paths  # noqa: E402

KW = [
    ("08 固定资产验收单", ("固定资产", "资产编号", "使用年限", "折旧", "原值")),
    ("08 入库单", ("入库单", "仓库", "保管员", "材料会计", "验收入库")),
    ("08 竣工验收", ("竣工", "结算", "验收范围", "工程量")),
    ("08 服务验收", ("服务验收", "服务内容", "服务期", "履约")),
]


def _ocr_text(pdf: Path) -> str:
    try:
        import pymupdf
        d = pymupdf.open(str(pdf))
        t = " ".join("".join(pg.get_text() for pg in d).split())
        d.close()
        if len(t) >= 20:
            return t
    except Exception:
        pass
    # 无文字层 → 走本地 OCR（与单据线同一个引擎）
    try:
        import pymupdf
        from danju import paths as dp
        from modules.m07_receipt import scan_receipts as sr
        d = pymupdf.open(str(pdf))
        pix = d[0].get_pixmap(dpi=180)
        d.close()
        tmp = paths.STATE / "ocr_tmp_docindex" / f"c08_{pdf.stem[:20]}.png"
        tmp.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(tmp))
        lines = sr.ocr_one(str(tmp), 1, str(dp.OCR_SCRIPT), str(tmp.parent))
        return " ".join(lines)
    except Exception:
        return ""


def pick(text: str):
    best, score = "", 0
    for name, words in KW:
        n = sum(1 for w in words if w in text)
        if n > score:
            best, score = name, n
    return (best, score) if score else ("", 0)


def classify_file(pdf: Path, proj: Path, dry=False):
    """单件判定+改名；返回新名或 None（不动）。供 intake 自动调用。"""
    if any(k in pdf.name for k in ("固定资产", "入库单", "竣工", "服务验收", "发票")):
        return None
    if "验收" not in pdf.name:
        return None
    kind, score = pick(_ocr_text(pdf))
    if not kind:
        return None
    m = re.search(r"金额：([\d.]+)", pdf.name)
    amt = m.group(1) if m else None
    mark = "已签字" if "已签字" in pdf.name else ""
    short = proj.name.split("-", 1)[-1].split("〔")[0]
    new = ns.archive_name(kind.replace("08 ", ""), short, amt, "pdf", signed=bool(mark))
    new = new if new.startswith("08 ") else f"08 {new}"
    if new == pdf.name:
        return None
    if not dry:
        pdf.rename(pdf.parent / new)
    return new


def auto_classify(root=None, since_min=180):
    """投料后自动跑：只处理最近改动的 08 件，避免全库 OCR。返回改名件数。"""
    import time
    base = Path(root or paths.ARCHIVE)
    cut = time.time() - since_min * 60
    n = 0
    for proj in base.rglob("*"):
        if not (proj.is_dir() and proj.name[:3].isdigit() and "-" in proj.name):
            continue
        d = proj / "08_验收资料"
        if not d.is_dir():
            continue
        for f in d.glob("*.pdf"):
            try:
                if f.stat().st_mtime < cut:
                    continue
            except OSError:
                continue
            if classify_file(f, proj):
                n += 1
    return n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("code")
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    dry = not a.apply

    proj = next((d for d in Path(paths.ARCHIVE).rglob(f"{a.code}-*") if d.is_dir()), None)
    if not proj:
        raise SystemExit(f"找不到项目 {a.code}")
    d = proj / "08_验收资料"
    if not d.is_dir():
        raise SystemExit("没有 08_验收资料")

    moved = 0
    for f in sorted(d.glob("*.pdf")):
        if any(k in f.name for k in ("固定资产", "入库单", "竣工", "服务验收", "发票")):
            continue
        if not f.name.endswith(".pdf") or "验收" not in f.name:
            continue
        kind, score = pick(_ocr_text(f))
        if not kind:
            print(f"  [待确认] {f.name}：关键词都没命中，保持原名")
            continue
        m = re.search(r"金额：([\d.]+)", f.name)
        amt = m.group(1) if m else None
        mark = "已签字" if "已签字" in f.name else ""
        new = ns.archive_name(kind.replace("08 ", ""), proj.name.split("-", 1)[-1].split("〔")[0],
                              amt, "pdf", signed=bool(mark))
        new = f"08 {new}" if not new.startswith("08 ") else new
        if new == f.name:
            continue
        print(f"  {'[dry] ' if dry else ''}{f.name} → {new}（命中 {score} 词）")
        if not dry:
            f.rename(f.parent / new)
            moved += 1
    print(f"{'干跑' if dry else '完成'}：{moved} 件改名")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
