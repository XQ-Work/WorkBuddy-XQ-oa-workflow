# -*- coding: utf-8 -*-
"""一次性命名规范排查：按定稿把所有不合规文件改成 `NN 类型（简称-金额：X 已签字）.pdf`。

⚠ 这是**非正常情况下的批量修正**（用户 2026-11-25 批准）。正常情况下新文件由
`naming_std.archive_name` 直接生成合规名，不需要跑这个工具；归档件也遵循
「入架后永不改名」，本次是唯一例外。

用法：
    python tools/name_fix.py --dry          # 只出对照表，不动文件
    python tools/name_fix.py --apply        # 真改
    python tools/name_fix.py --apply --only 项目夹
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import shutil
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from oa_common import naming_std as ns, paths, projcard   # noqa: E402

STAGE_KIND = {
    "01_申购单": "申购单", "02_事项审批": "事项审批", "03_比质比价": "比质比价报告单",
    "04_报价资质": "供应商报价单及资质", "05_合同会签": "合同会签",
    "06_采购合同": "采购合同", "07_付款": "付款申请", "08_验收资料": "验收资料",
    "09_银行回单": "银行回单",
}
NN_KIND = {"01": "申购单", "02": "事项审批", "03": "比质比价报告单", "04": "供应商报价单及资质",
           "05": "合同会签", "06": "采购合同", "07": "付款申请", "08": "验收资料", "09": "银行回单"}
SUB08 = {"发票", "验收单", "入库单", "现场照片", "验收资料", "付款单"}
MARKS = ("已签字", "已用印", "已签章")
SKIP_DIRS = ("其他", "生成物料（非真实凭证）", "待确认")


def image_only(p: Path) -> bool:
    try:
        import pymupdf
        d = pymupdf.open(str(p))
        t = "".join(pg.get_text() for pg in d).strip()
        d.close()
        return len(t) < 20
    except Exception:
        return False


def parse(name: str):
    """从现有文件名里抽 (编号, 类型词, 金额, 标记)。"""
    stem = Path(name).stem
    mark = next((m for m in MARKS if m in stem), None)
    no = None
    m = re.match(r"^(\d{2})\s*", stem)   # 旧件有「11银行回单」这种编号粘着写法
    if m:
        no = m.group(1)
        stem = stem[m.end():]
    kind = stem.split("（")[0].strip().lstrip("0123456789").strip() or stem.split("（")[0].strip()
    amt = None
    ma = re.search(r"金额[：:]\s*(\d+(?:\.\d+)?)", stem)
    if ma:
        amt = float(ma.group(1))
    else:
        ma2 = re.search(r"）\s*(\d+(?:\.\d+)?)\s*$", name)   # 老写法：括号后跟数字
        if ma2:
            amt = float(ma2.group(1))
    return no, kind, amt, mark


def card_amt(proj: Path):
    k = projcard._parse(projcard.card_path(proj))
    for key in ("合同额", "预估金额", "事项审批额", "发票额", "付款额"):
        v = str(k.get(key) or "").replace(",", "").strip()
        if v:
            try:
                return float(v)
            except ValueError:
                pass
    return None


def target_for(f: Path, proj: Path, stage: str):
    no, kind, amt, mark = parse(f.name)
    short = proj.name.split("-", 1)[-1].split("〔")[0]
    kind_std = STAGE_KIND.get(stage) or NN_KIND.get(no or "", "")
    if stage == "08_验收资料" and kind in SUB08:
        kind_std = kind
    # 07 里「付款单」和「付款流程」是两件不同凭证（齐套都要求），别互相归并
    if stage == "07_付款" and kind in ("付款单", "付款流程"):
        kind_std = kind
    if not kind_std:
        kind_std = kind
    # 归档架是平铺的，文件名可能没带编号：按类型补回两位号
    if kind_std == "比质比价报告":
        kind_std = "比质比价报告单"
    if kind_std == "银行回单":
        no = "09"                                  # 回单恒为 09（旧件有写成 10/11 的）
    elif not no and kind_std:
        no = ns.STAGE_NO.get(kind_std, "") or no
    if amt is None:
        amt = card_amt(proj)
    if amt is not None:
        amt = int(round(float(amt)))      # 定稿：金额取整，不写小数
    # 手签类：扫描件（无文字层）默认是签字回传件，补标记（用户确认 2026-11-25：
    # 比质比价也是签字版，之前只对 01/06 补，漏了 03）
    SIGN_KINDS = {"申购单", "比质比价报告单", "比质比价报告", "验收单", "入库单", "付款单"}
    if not mark and f.suffix.lower() == ".pdf" and image_only(f):
        if kind_std == "采购合同":
            mark = "已用印"
        elif kind_std in SIGN_KINDS:
            mark = "已签字"
    signed = mark == "已签字"
    stamped = mark in ("已用印", "已签章")
    ext = f.suffix.lstrip(".").lower()
    new = ns.archive_name(kind_std, short, amt, ext, signed=signed, stamped=stamped)
    if no and not new.startswith(no + " ") and ns.STAGE_NO.get(kind_std):
        new = f"{no} {new}"
    return new, (no, kind, amt, mark)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--only", default="", choices=["", "项目夹", "归档架"])
    args = ap.parse_args()
    dry = not args.apply

    rows, skipped = [], []
    for label, root in (("项目夹", Path(paths.ARCHIVE)), ("归档架", Path(paths.DATA) / "40_归档")):
        if args.only and label != args.only:
            continue
        if not root.is_dir():
            continue
        for proj in sorted(d for d in root.rglob("*") if d.is_dir() and re.match(r"^\d{11}-", d.name)):
            for f in sorted(proj.rglob("*")):
                if not f.is_file() or f.suffix.lower() not in (".pdf", ".png", ".jpg", ".jpeg", ".docx", ".xlsx"):
                    continue
                if f.name.startswith(("_", "~$")) or f.name in ("项目文件目录.xlsx",):
                    continue
                if any(s in f.parts for s in SKIP_DIRS):
                    continue
                stage = next((s for s in STAGE_KIND if s in f.parts), "")
                new, before = target_for(f, proj, stage)
                if new == f.name:
                    continue
                # 非 PDF：挪进「其他」，不带编号
                tgt_dir = f.parent
                if f.suffix.lower() != ".pdf" and label == "项目夹":
                    tgt_dir = proj / "其他"
                    new = re.sub(r"^\d{2} ", "", new)
                dst = tgt_dir / new
                if dst.exists():
                    skipped.append({"项目": proj.name, "原文件": f.name, "目标": str(dst.name),
                                    "原因": "目标已存在"})
                    continue
                rows.append({"位置": label, "项目": proj.name, "阶段": stage or "归档架",
                             "原文件": f.name, "新文件": new,
                             "原金额": before[2], "原标记": before[3] or "",
                             "迁移": "" if tgt_dir == f.parent else "→其他/"})
                if not dry:
                    tgt_dir.mkdir(parents=True, exist_ok=True)
                    f.rename(dst)

    stamp = dt.date.today().strftime("%Y%m%d")
    out = Path(paths.DATA) / "50_记录" / "命名体检" / f"批量改名对照_{stamp}.xlsx"
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "改名对照"
    cols = ["位置", "项目", "阶段", "原文件", "新文件", "原金额", "原标记", "迁移"]
    ws.append(cols)
    for r in rows:
        ws.append([r[c] for c in cols])
    ws.freeze_panes = "A2"
    for c, w in zip("ABCDEFGH", (10, 34, 14, 48, 48, 10, 10, 10)):
        ws.column_dimensions[c].width = w
    if skipped:
        ws2 = wb.create_sheet("跳过")
        ws2.append(["项目", "原文件", "目标", "原因"])
        for r in skipped:
            ws2.append([r["项目"], r["原文件"], r["目标"], r["原因"]])
    out.parent.mkdir(parents=True, exist_ok=True)
    # 追加写：同一天多次执行不要把上一批的对照冲掉（2026-11-25 踩过）
    if out.is_file():
        try:
            from openpyxl import load_workbook
            _old = load_workbook(out)
            if "改名对照" in _old.sheetnames:
                _ws = _old["改名对照"]
                _seen = {tuple(str(c) for c in r[:5]) for r in _ws.iter_rows(min_row=2, values_only=True)}
                for r in rows:
                    key = tuple(str(r[c]) for c in cols[:5])
                    if key not in _seen:
                        _ws.append([r[c] for c in cols])
            for _n in ("跳过",):
                if _n in _old.sheetnames:
                    _src = _old[_n]
                    if _n not in wb.sheetnames:
                        _t = wb.create_sheet(_n)
                        for row in _src.iter_rows(values_only=True):
                            _t.append(list(row))
            if "说明" in _old.sheetnames and "说明" not in wb.sheetnames:
                _t = wb.create_sheet("说明", 0)
                for row in _old["说明"].iter_rows(values_only=True):
                    _t.append(list(row))
            wb.save(out)
            print(f"（已追加到既有对照表：{out.name}）")
        except Exception as e:
            print(f"  [追加失败，改为覆盖] {str(e)[:60]}")
    wb.save(out)

    print(f"{'[干跑] ' if dry else ''}改名 {len(rows)} 件，跳过 {len(skipped)} 件")
    print(f"对照表 → {out}")
    for r in rows[:5]:
        print(f"  {r['原文件'][:44]}\n    → {r['新文件'][:60]}")
    if skipped[:3]:
        print("跳过样例：")
        for s in skipped[:3]:
            print(f"  {s['原文件'][:44]} ← {s['原因']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
