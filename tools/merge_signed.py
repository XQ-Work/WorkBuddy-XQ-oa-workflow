# -*- coding: utf-8 -*-
"""把签字扫描件合并成一份「签字件（事项）.pdf」。

背景（用户确认 2026-11-13）：入库单/验收单/付款单的签字扫描件不是硬性要求，
生成件保底、签字件加成。签字件按项目合并成一份，分张不再保留，避免 PDF 堆积。

用法：
    python tools/merge_signed.py --project 20261113001          # 按项目编号
    python tools/merge_signed.py --dir "…\\07_付款"             # 指定目录
    python tools/merge_signed.py --project 20261113001 --delete # 合并后删分张
    python tools/merge_signed.py --project 20261113001 --dry-run

只合并带「签字 / 签章 / 扫描」标记的件；生成件（付款单.xlsx、验收单.docx）不参与。
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import paths  # noqa: E402

MARK = re.compile(r"签字|签章|扫描|已签")
IMG = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
PDF = {".pdf"}

# 2026-11-17（用户确认）：四类归档件**不合并**，各存一份。
# 它们有天然唯一键（单号/发票号/金额/日期），合并反而看不出单张。
# 这里直接跳过，避免「签字版付款单」被并进签字件包。
NO_MERGE = re.compile(r"^(?:\d{2}\s*)?(签字件|付款申请|付款单|发票|验收资料|验收单|入库单)")


def find_dir(arg):
    """--project 支持编号或夹名，返回项目夹 Path。"""
    root = Path(paths.ARCHIVE)
    if not root.is_dir():
        raise SystemExit(f"归档根不存在：{root}")
    for d in sorted(root.rglob(f"*{arg}*")):
        if d.is_dir() and (d / "07_付款").is_dir():
            return d
    for d in sorted(root.rglob(f"*{arg}*")):
        if d.is_dir():
            return d
    raise SystemExit(f"找不到项目夹：{arg}")


def matter_of(proj):
    """夹名 20261113001-机械油及电气配件 → 机械油及电气配件。"""
    return re.sub(r"^\d{8}\d{3}-", "", proj.name).strip()


def collect(dir_, out_name):
    got = []
    for f in sorted(dir_.iterdir()):
        if not f.is_file() or f.name == out_name:
            continue
        if f.suffix.lower() not in PDF | IMG:
            continue
        if NO_MERGE.search(f.name):       # 四类不合并
            continue
        if not MARK.search(f.name):
            continue
        got.append(f)
    return got


def merge(files, out_path):
    """PDF 直接拼页；图片各占一页。返回写出的页数。"""
    import pymupdf as fitz
    doc = fitz.open()
    try:
        for f in files:
            if f.suffix.lower() in PDF:
                src = fitz.open(str(f))
                doc.insert_pdf(src)
                src.close()
            else:
                img = fitz.open(str(f))
                rect = img[0].rect
                page = doc.new_page(width=rect.width, height=rect.height)
                page.insert_image(page.rect, filename=str(f))
                img.close()
        if doc.page_count == 0:
            raise SystemExit("没有可合并的页")
        out_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out_path))
        return doc.page_count
    finally:
        doc.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--project", help="项目编号或夹名（在 40_归档 下找）")
    ap.add_argument("--dir", help="直接指定目录（优先于 --project）")
    ap.add_argument("--out", help="输出文件（默认 同目录\\签字件（事项）.pdf）")
    ap.add_argument("--delete", action="store_true", help="合并成功后删除分张原件")
    ap.add_argument("--dry-run", action="store_true", help="只列将合并的件")
    args = ap.parse_args()
    if not (args.project or args.dir):
        ap.error("给 --project 或 --dir")

    proj = find_dir(args.project) if args.project else None
    dir_ = Path(args.dir) if args.dir else (proj / "07_付款" if "07_付款" in
                                            [p.name for p in proj.iterdir()] else proj)
    if not dir_.is_dir():
        raise SystemExit(f"目录不存在：{dir_}")

    matter = matter_of(proj) if proj else dir_.parent.name
    out = Path(args.out) if args.out else dir_ / f"签字件（{matter}）.pdf"
    if out.exists() and not args.out:            # 已有合并件：加序号，不覆盖
        i = 2
        while (dir_ / f"签字件（{matter}）_{i}.pdf").exists():
            i += 1
        out = dir_ / f"签字件（{matter}）_{i}.pdf"

    files = collect(dir_, out.name)
    if not files:
        print("没有带「签字/签章/扫描」标记的件，跳过。")
        return 0
    print(f"将合并 {len(files)} 件 → {out.name}")
    for f in files:
        print(f"  - {f.name}")
    if args.dry_run:
        print("（dry-run 未写盘）")
        return 0

    pages = merge(files, out)
    size_kb = out.stat().st_size // 1024
    print(f"[ok] {out.name} 共 {pages} 页，{size_kb} KB")
    if args.delete:
        for f in files:
            try:
                f.unlink()
            except OSError as e:
                print(f"  [warn] 删不掉 {f.name}：{e}")
        print(f"[ok] 已删除分张 {len(files)} 件")
    else:
        print("（未删分张，确认无误后加 --delete 重跑或手工删除）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
