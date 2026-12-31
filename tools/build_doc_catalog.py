# -*- coding: utf-8 -*-
"""生成 `20_项目\\文档总目录.xlsx`，格式对齐参考区样例。

参考区 `参考区\\采购项目档案\\文档总目录.xlsx` 的形态：
  Sheet「总目录」：标题（A1:J1 合并）+ 生成时间（A2:J2 合并）+ 表头 + 每项目一行六类计数 + 合计行（SUM 公式）
  Sheet「全部文件详情」：标题（A1:H1 合并）+ 表头 + 每项目一个分组行「▸ 编号-名称（共N个文件）」+ 文件明细

六类的归类（按项目子夹）：
  事项审批   ← 01_申购单 / 02_事项审批 / 05_合同会签
  供应商报价及资质 ← 04_报价资质
  比质比价报告单   ← 03_比质比价
  采购合同   ← 06_采购合同
  付款及验收 ← 07_付款 / 08_验收资料 / 09_银行回单
  其他       ← 其他 / 根目录散件

用法：
    python tools/build_doc_catalog.py
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common import paths  # noqa: E402

from openpyxl import Workbook  # noqa: E402
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side  # noqa: E402
from openpyxl.utils import get_column_letter  # noqa: E402

# 九个子夹各占一列（2026-11-19 用户定：不压成参考区的六类）
KINDS = ["01_申购单", "02_事项审批", "03_比质比价", "04_报价资质", "05_合同会签",
         "06_采购合同", "07_付款", "08_验收资料", "09_银行回单", "其他"]
FOLDER_KIND = [(k[:3], k) for k in KINDS if k != "其他"]
THIN = Side(style="thin", color="D0D7DE")
BORDER = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def _kind_of(path):
    for pre, kind in FOLDER_KIND:
        if path.parent.name.startswith(pre):
            return kind
    return "其他"


def _size(n):
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.1f} MB"
    return f"{n / 1024:.1f} KB"


SHELF_NAMES = ("采购合同", "日常采购")


def _project_dirs(root):
    """root 下的项目夹。

    兼容两种结构：直接放项目（20_项目 根、旧版 已完成\\<年>），
    以及先分架再放项目（已完成\\<年>\\<采购合同|日常采购>\\<项目>，用户确认 2026-11-25）。
    """
    out = []
    for d in sorted(Path(root).iterdir()):
        if not d.is_dir():
            continue
        if d.name in SHELF_NAMES:
            out.extend(x for x in sorted(d.iterdir()) if x.is_dir() and "-" in x.name)
        elif "-" in d.name:
            out.append(d)
    return out


def collect(root=None):
    root = Path(root or paths.ARCHIVE)
    projects = []
    for d in _project_dirs(root):
        code, name = d.name.split("-", 1)
        files = []
        for f in sorted(d.rglob("*")):
            if not f.is_file() or f.name.startswith("~$"):
                continue
            if f.name in ("_项目卡.md", "项目文件目录.xlsx"):
                continue
            if f.suffix.lower() in (".md",):
                continue
            st = f.stat()
            files.append({
                "kind": _kind_of(f),
                "rel": str(f.relative_to(d)),
                "name": f.name,
                "ext": f.suffix.lower(),
                "size": _size(st.st_size),
                "mtime": dt.datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M"),
            })
        # 付款及验收排在审批后面，其余按 KINDS 顺序
        files.sort(key=lambda x: (KINDS.index(x["kind"]), x["rel"]))
        projects.append({"code": code, "name": name, "files": files})
    return projects


def build(root=None, out=None, title=None):
    root = Path(root or paths.ARCHIVE)
    projects = collect(root)
    wb = Workbook()
    ws = wb.active
    ws.title = "总目录"

    # 标题 + 生成时间
    ws["A1"] = title or "采购项目档案总目录"
    ws["A1"].font = Font(size=14, bold=True)
    ws["A1"].alignment = Alignment(horizontal="center", vertical="center")
    ws.merge_cells("A1:N1")
    ws.row_dimensions[1].height = 26

    ws["A2"] = (f"生成时间：{dt.datetime.now():%Y-%m-%d %H:%M}    "
                f"根目录：{root}")
    ws["A2"].font = Font(size=9, color="666666")
    ws.merge_cells("A2:N2")

    head = ["序号", "项目编号", "项目名称"] + KINDS + ["文件总数"]
    for c, h in enumerate(head, 1):
        cell = ws.cell(3, c, h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="4472C4")
        cell.alignment = Alignment(horizontal="center", vertical="center")
        cell.border = BORDER

    r = 4
    for i, p in enumerate(projects, 1):
        cnt = {k: 0 for k in KINDS}
        for f in p["files"]:
            cnt[f["kind"]] += 1
        vals = [i, p["code"], p["name"]] + [cnt[k] for k in KINDS] + [len(p["files"])]
        for c, v in enumerate(vals, 1):
            cell = ws.cell(r, c, v)
            cell.border = BORDER
            cell.alignment = Alignment(horizontal="center" if c != 3 else "left",
                                       vertical="center")
        r += 1

    # 合计行（公式，和参考一致）
    ws.cell(r, 1, "合计")
    ws.cell(r, 1).font = Font(bold=True)
    ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=3)
    for c in range(4, 15):
        col = get_column_letter(c)
        cell = ws.cell(r, c, f"=SUM({col}4:{col}{r - 1})")
        cell.font = Font(bold=True)
        cell.alignment = Alignment(horizontal="center")
        cell.border = BORDER

    for i, w in enumerate([6, 12, 24] + [10] * 10 + [10], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A4"

    # ── 全部文件详情 ──
    ws2 = wb.create_sheet("全部文件详情")
    ws2["A1"] = "全部文件详情（按项目分组）"
    ws2["A1"].font = Font(size=13, bold=True)
    ws2.merge_cells("A1:H1")
    ws2.row_dimensions[1].height = 24

    h2 = ["序号", "项目编号", "项目名称", "文档类别", "文件名", "文件类型", "文件大小", "修改日期"]
    for c, h in enumerate(h2, 1):
        cell = ws2.cell(2, c, h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="4472C4")
        cell.alignment = Alignment(horizontal="center")
        cell.border = BORDER

    r = 3
    for p in projects:
        ws2.cell(r, 1, f"▸ {p['code']}-{p['name']}（共{len(p['files'])}个文件）")
        ws2.cell(r, 1).font = Font(bold=True, color="1F4E79")
        ws2.cell(r, 1).fill = PatternFill("solid", fgColor="EAF1FB")
        ws2.merge_cells(start_row=r, start_column=1, end_row=r, end_column=8)
        r += 1
        for i, f in enumerate(p["files"], 1):
            vals = [i, p["code"], p["name"], f["kind"], f["name"], f["ext"], f["size"], f["mtime"]]
            for c, v in enumerate(vals, 1):
                cell = ws2.cell(r, c, v)
                cell.border = BORDER
                cell.alignment = Alignment(horizontal="center" if c in (1, 2, 6, 7, 8) else "left",
                                           vertical="center")
            r += 1

    for i, w in enumerate([6, 12, 24, 18, 46, 8, 11, 17], start=1):
        ws2.column_dimensions[get_column_letter(i)].width = w
    ws2.freeze_panes = "A3"

    out = Path(out or (root / "文档总目录.xlsx"))
    wb.save(out)
    return out, len(projects), sum(len(p["files"]) for p in projects)


def main():
    out, n_proj, n_file = build()
    print(f"[ok] {out}")
    print(f"  项目 {n_proj} 个，文件 {n_file} 件")
    return 0


if __name__ == "__main__":
    # 2026-12-02：原来传 --help 会直接执行并重写产出文件（没有 argparse），先短路
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        print(__doc__ or "用法：python %s" % __file__)
        sys.exit(0)
    sys.exit(main())
