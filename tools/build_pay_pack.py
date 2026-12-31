# -*- coding: utf-8 -*-
"""付款上传合并包：付款侧五类按固定顺序合成一份（用户确认 2026-11-17）。

为什么要它：归档侧已改为「四类不合并」（入库单/验收单/付款单/发票各存一份），
但 OA 付款申请的附件习惯是「一份合并件翻到底」。两者不冲突：
**归档存分件，上传时临时合一次。**

页序固定（审核人先看结论、再核依据、最后看货）：
    付款单 → 发票 → 入库单 → 验收单 → 现场照片

产物：`50_记录\\生成暂存\\付款附件\\<编号>\\付款单及验收资料（<事项>）.pdf`
**不随项目留档**、不进 40_归档、不进 30_打印；源件变了重跑覆盖即可。

用法：
    python tools/build_pay_pack.py --project 20261117001
    python tools/build_pay_pack.py --dir "…\\07_付款" --matter 维修用品
    python tools/build_pay_pack.py --project 20261117001 --dry-run
"""
import argparse
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import paths  # noqa: E402

IMG = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
DOC = {".pdf"}
OUT_DIR = Path(paths.DATA) / "50_记录" / "生成暂存" / "付款附件"

# 顺序即页序；同组内按文件名排序（下游命名已含日期/金额，天然有序）
ORDER = [
    ("付款单", re.compile(r"付款单|付款申请"), DOC),
    ("发票", re.compile(r"发票"), DOC),
    ("入库单", re.compile(r"入库单"), DOC | IMG),
    ("验收单", re.compile(r"验收单|验收资料"), DOC | IMG),
    ("现场照片", re.compile(r"现场|照片"), DOC | IMG),
]
# 排除产物自身：合并件叫「08 验收资料（…）」，正好含「验收资料」会被当成验收单合进来，
# 结果是自我嵌套、页数翻倍（用户 2026-11-21 发现的重复页）
SKIP = re.compile(r"^(?:\d{2}\s*)?(签字件|付款单及验收资料|验收资料（)")   # 汇总件不进合并，避免自我复制


def matter_of(proj):
    return re.sub(r"^\d{8}\d{3}-", "", proj.name).strip()


def find_project(arg):
    root = Path(paths.ARCHIVE)
    hits = [d for d in sorted(root.rglob(f"*{arg}*")) if d.is_dir() and d.name.startswith(tuple("0123456789"))]
    hits.sort(key=lambda d: (not (d / "07_付款").is_dir(), d.name))
    if not hits:
        raise SystemExit(f"找不到项目夹：{arg}")
    return hits[0]


def scan_dirs(proj):
    out = []
    for name in ("07_付款", "08_验收资料"):
        d = proj / name
        if d.is_dir():
            out.append(d)
    return out


def collect(proj):
    """按页序返回 [(类别, [文件…])]，收本项目 07/08 两夹 + 单据线里本项目的入库单。

    入库单走单据线（落在 `10_投料\\单据扫描`），不复制进项目夹；
    付款合并包又必须含它，所以按事项名从单据线补一份（2026-11-17）。
    """
    groups = []
    files = []
    for d in scan_dirs(proj):
        # 递归扫：入库单/验收单/照片 现在归在 08_验收资料\其他\ 下（用户 2026-11-21）
        files += [f for f in sorted(d.rglob("*")) if f.is_file()]
    matter = matter_of(proj)
    danju = Path(paths.DANJU_SCAN)
    if matter and danju.is_dir():
        files += [f for f in sorted(danju.iterdir())
                  if f.is_file() and matter in f.name]
    for label, pat, exts in ORDER:
        got = [f for f in files
               if f.suffix.lower() in exts and pat.search(f.name) and not SKIP.search(f.name)]
        # 去重：项目夹 08_验收资料\其他\ 与 10_投料\单据扫描 可能各有一份同一文件
        # （用户 2026-11-21 发现发票在合并件里重复了两遍）
        uniq, seen = [], set()
        for f in got:
            key = f.name
            try:
                import hashlib
                key = hashlib.sha256(f.read_bytes()).hexdigest()[:16]
            except Exception:
                pass
            if key in seen:
                continue
            seen.add(key)
            uniq.append(f)
        groups.append((label, uniq))
    return groups


def merge(files, out_path):
    import pymupdf as fitz
    doc = fitz.open()
    try:
        for f in files:
            if f.suffix.lower() in DOC:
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


def build(proj, out=None):
    """按页序合成合并包并返回产物 Path；没有可合并的件时返回 None。

    供 m06 装配附件时调用（不打印清单，失败不抛 SystemExit）。
    """
    proj = Path(proj)
    groups = collect(proj)
    if not sum(len(g) for _, g in groups):
        return None
    matter = matter_of(proj)
    code = proj.name.split("-")[0]
    dst = Path(out) if out else (OUT_DIR / code / f"付款单及验收资料（{matter}）.pdf")
    merge([f for _, got in groups for f in got], dst)
    return dst


def main():
    ap = argparse.ArgumentParser(description="付款上传合并包（五类定序合成一份）")
    ap.add_argument("--project", help="项目编号或夹名")
    ap.add_argument("--dir", help="直接指定目录（找其父夹作为项目）")
    ap.add_argument("--matter", default="", help="--dir 时指定事项名（用于命名）")
    ap.add_argument("--out", help="输出路径（默认 50_记录\\生成暂存\\付款附件）")
    ap.add_argument("--dry-run", action="store_true", help="只列清单不写盘")
    a = ap.parse_args()
    if not (a.project or a.dir):
        ap.error("给 --project 或 --dir")

    if a.project:
        proj = find_project(a.project)
        matter = matter_of(proj)
        code = proj.name.split("-")[0]
    else:
        proj = Path(a.dir).parent
        matter = a.matter or proj.name
        code = proj.name.split("-")[0]

    groups = collect(proj)
    total = sum(len(g) for _, g in groups)
    if not total:
        print("07_付款 / 08_验收资料 里没有可合并的件。")
        return 1

    print(f"[{matter}] 将合并 {total} 件 → 付款单及验收资料（{matter}）.pdf")
    for label, got in groups:
        print(f"  {label}：{len(got)} 件" + ("" if got else "  ← 缺"))
        for f in got:
            print(f"    - {f.name}")

    out = Path(a.out) if a.out else (OUT_DIR / code / f"付款单及验收资料（{matter}）.pdf")
    if a.dry_run:
        print(f"（dry-run 未写盘，预计输出 {out}）")
        return 0
    pages = merge([f for _, got in groups for f in got], out)
    print(f"[ok] {out.name} 共 {pages} 页，{out.stat().st_size // 1024} KB")
    print(f"     位置：{out}")
    print("     （不随项目留档；归档仍存分件）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
