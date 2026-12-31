# -*- coding: utf-8 -*-
"""合并打印件：把同一天、同一功能的交付 PDF 合成一份，只为方便打印（用户确认 2026-11-17）。

刻意与其它功能隔离：
  · 产物放 `30_打印\\合并打印\\<年>\\<日>\\`，与原目录平级，不混在单件里；
  · **不写交付台账、不进 delivery_manifest、不进归档、不参与附件匹配**；
  · 报告工具按路径含「合并打印」直接跳过。

命名：`<YYYYMMDD-HHMMSS> <功能>合并.pdf`（如 `20261117-105230 申购单合并.pdf`），
不带事项名——合并件跨多个事项，名字只表达“这是哪天哪批合起来的”。

用法：
    python tools/merge_print.py                      # 合并今天的申购单
    python tools/merge_print.py --func 申购单 --date 20261117
    python tools/merge_print.py --dry-run
"""
import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import paths  # noqa: E402

MERGED_SUB = "合并打印"


def day_dir(day):
    return Path(paths.DELIVER) / day[:4] / day


def out_dir(day):
    return Path(paths.DELIVER) / MERGED_SUB / day[:4] / day


def collect(day, func):
    d = day_dir(day)
    if not d.is_dir():
        return []
    got = []
    for f in sorted(d.iterdir()):
        if not f.is_file() or f.suffix.lower() != ".pdf":
            continue
        if not f.name.startswith(func):
            continue
        if "合并" in f.name:              # 已经是合并件，别再套娃
            continue
        got.append(f)
    return got


def merge(files, out_path):
    import pymupdf as fitz
    doc = fitz.open()
    try:
        for f in files:
            src = fitz.open(str(f))
            doc.insert_pdf(src)
            src.close()
        if doc.page_count == 0:
            raise SystemExit("没有可合并的页")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out_path))
        return doc.page_count
    finally:
        doc.close()


def main():
    ap = argparse.ArgumentParser(description="合并打印件（同日同功能 → 一份，仅供打印）")
    ap.add_argument("--func", default="申购单", help="交付功能名（默认 申购单）")
    ap.add_argument("--date", default=dt.date.today().strftime("%Y%m%d"))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    files = collect(a.date, a.func)
    if not files:
        print(f"[合并] {a.date} 没有可合并的「{a.func}」PDF。")
        return 1

    out = out_dir(a.date) / f"{dt.datetime.now():%Y%m%d-%H%M%S} {a.func}合并.pdf"
    print(f"[合并] {len(files)} 份 → {out.name}")
    for f in files:
        print(f"  - {f.name}")
    if a.dry_run:
        print("（dry-run 未写盘）")
        return 0
    # 同一天同一功能只留最新一份合并件：旧的直接删（用户确认 2026-11-17）。
    # 合并件是一次性打印包——源件都在、随时可重生成，留旧版没有追溯价值。
    for old in sorted(out.parent.glob(f"* {a.func}合并.pdf")):
        if old.name == out.name:
            continue
        try:
            old.unlink()
            print(f"     [清旧] 已删除 {old.name}")
        except OSError:
            pass
    pages = merge(files, out)
    print(f"[ok] 共 {pages} 页，{out.stat().st_size // 1024} KB")
    try:
        print(f"     位置：{out.relative_to(paths.DATA)}")
    except ValueError:
        print(f"     位置：{out}")
    print("     （仅供打印：不记账、不归档、不进附件匹配）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
