# -*- coding: utf-8 -*-
"""命名规范体检：扫 20_项目 与 40_归档，按 2026-11-21 定稿逐件比对。

定稿格式（docs\\facts\\08_命名规范总表.md）：
    类型（项目简称-金额：X）.pdf
    类型（项目简称-金额：X 已签字）.pdf
    归档架再加两位编号：`NN 类型（…）.pdf`

只读，不改名。产出 `50_记录\\命名体检\\命名差异_<日期>.xlsx`。

用法：
    python tools/name_audit.py
    python tools/name_audit.py --limit 200     # 只看前 200 条
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from oa_common import paths, projcard   # noqa: E402

# 阶段夹 → 标准类型名
STAGE_KIND = {
    "01_申购单": "申购单", "02_事项审批": "事项审批", "03_比质比价": "比质比价报告",
    "04_报价资质": "供应商报价单及资质", "05_合同会签": "合同会签",
    "06_采购合同": "采购合同", "07_付款": "付款申请", "08_验收资料": "验收资料",
    "09_银行回单": "银行回单",
}
# 旧叫法 / 非标准写法 → 标准类型名
# 08 是一组凭证，这些子类型都合法（归档册实测就这么用）
KIND_OK = {
    "08_验收资料": {"验收资料", "验收单", "入库单", "发票", "现场照片"},
    # 03 在归档册里实际写「比质比价」，与规范表的「比质比价报告」并存，不当错误报
    "03_比质比价": {"比质比价", "比质比价报告", "比质比价报告单"},
}
KIND_ALIAS = {
    "比质比价报告单": "比质比价报告", "比价单": "比质比价报告", "比价报告": "比质比价报告",
    "流程会签": "合同会签",
    "付款单": "付款申请", "付款流程": "付款申请",
    "报价单": "供应商报价单及资质", "报价": "供应商报价单及资质",
    "用印合同": "采购合同",
}
MARKS = ("已签字", "已用印", "已签章")

RE_CANON = re.compile(
    r"^(?:(?P<no>\d{2}) )?(?P<kind>[^（]+)（(?P<proj>.+?)"
    r"(?:-金额：(?P<amt>\d+))?"
    r"(?: (?P<mark>已签字|已用印|已签章))?）\.(?P<ext>[A-Za-z0-9]+)$")
RE_AMT_OUT = re.compile(r"^(\d{2} )?([^（]+)（(.+?)）\s*金额：(\d+(?:\.\d+)?)")
RE_AMT_TAIL = re.compile(r"金额[：:]\s*(\d+(?:\.\d+)?)")


def card_amt(proj: Path):
    k = projcard._parse(projcard.card_path(proj))
    for key in ("预估金额", "合同额", "事项审批额", "发票额", "付款额"):
        v = str(k.get(key) or "").replace(",", "").strip()
        if v:
            try:
                return float(v)
            except ValueError:
                pass
    return None


def image_only(p: Path) -> bool:
    """无文字层（或只有 SIGN 水印）= 扫描/拍照件。"""
    try:
        import pymupdf
        d = pymupdf.open(str(p))
        t = "".join(pg.get_text() for pg in d).strip()
        d.close()
        return len(t) < 20
    except Exception:
        return False


def judge(p: Path, stage: str, proj: Path):
    """返回 (问题列表, 建议名)。"""
    name = p.name
    stem = p.stem
    issues = []
    kind_std = STAGE_KIND.get(stage, "")
    # 签字标记与金额先独立抽出来，避免被不同格式分支漏掉
    mark = next((x for x in MARKS if x in stem), None)
    m = RE_CANON.match(name)
    m2 = None if m else RE_AMT_OUT.match(name)

    if m:
        no, kind, pname, amt = m.group("no"), m.group("kind"), m.group("proj"), m.group("amt")
    elif m2:
        no, kind, pname, amt = m2.group(1), m2.group(2), m2.group(3), m2.group(4)
        issues.append("金额写在括号外（定稿要求括号内 `-金额：X`）")
    else:
        mm = re.match(r"^(?:(\d{2})\s+)?([^（]+)", stem)
        no = mm.group(1) if mm else None
        kind = (mm.group(2) if mm else stem).strip()
        pname = ""
        am = RE_AMT_TAIL.search(stem)
        amt = am.group(1) if am else None
        issues.append("不符合 `类型（简称-金额：N）` 格式")
        if not amt:
            issues.append("缺金额")

    if no:
        no = no.strip()
    kind_base = (kind or "").strip()
    kind_std_name = KIND_ALIAS.get(kind_base, kind_base)
    ok_or_alias = KIND_OK.get(stage, set())
    if kind_std and kind_std_name != kind_std and kind_base not in ok_or_alias:
        issues.append(f"类型词「{kind_base}」应为「{kind_std}」")
    if not no:
        issues.append("缺两位编号")

    # 签字/用印标记：只有扫描/拍照件才要求
    if not mark and stage in ("01_申购单", "06_采购合同") and image_only(p):
        want = "已用印" if stage == "06_采购合同" else "已签字"
        issues.append(f"扫描件未标「{want}」")

    if amt is None and "缺金额" not in issues:
        issues.append("缺金额")

    # 建议名
    ext = p.suffix.lstrip(".").lower()
    proj_short = proj.name.split("-", 1)[-1].split("〔")[0]
    amt_i = int(float(amt)) if amt else None
    inner = proj_short + (f"-金额：{amt_i}" if amt_i else "")
    if mark:
        inner += f" {mark}"
    elif any("扫描件未标" in i for i in issues):
        inner += " " + ("已用印" if stage == "06_采购合同" else "已签字")
    prefix = (no + " ") if no else ""
    suggest = f"{prefix}{kind_std or kind_base}（{inner}）.{ext}"
    return issues, suggest


def iter_files(root: Path, base: Path):
    for f in sorted(root.rglob("*")):
        if not f.is_file() or f.suffix.lower() not in (".pdf", ".png", ".jpg", ".jpeg", ".xlsx", ".docx"):
            continue
        if f.name.startswith(("_", "~$")) or f.name in ("项目文件目录.xlsx", "文档总目录.xlsx"):
            continue
        # 「其他」「生成物料」放的是原件与系统生成件，不参与 A 套命名考核
        if any(x in f.parts for x in ("其他", "生成物料（非真实凭证）", "待确认")):
            continue
        yield f


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()

    rows = []
    for label, root in (("项目夹", Path(paths.ARCHIVE)), ("归档架", Path(paths.DATA) / "40_归档")):
        if not root.is_dir():
            continue
        for proj in sorted([d for d in root.rglob("*") if d.is_dir() and re.match(r"^\d{11}-", d.name)]):
            for f in iter_files(proj, root):
                # 判断所在阶段夹
                stage = next((s for s in STAGE_KIND if s in f.parts), "")
                issues, suggest = judge(f, stage, proj)
                if f.suffix.lower() != ".pdf":
                    issues.append(f"非 PDF（{f.suffix}），项目夹只收 PDF")
                if not issues:
                    continue
                rows.append({
                    "位置": label, "阶段": stage or f.parent.name,
                    "项目": proj.name, "文件": f.name,
                    "问题": "；".join(dict.fromkeys(issues)),
                    "建议名": suggest,
                })

    out = Path(paths.DATA) / "50_记录" / "命名体检" / f"命名差异_{dt.date.today():%Y%m%d}.xlsx"
    from openpyxl import Workbook
    from collections import Counter
    wb = Workbook()
    ws = wb.active
    ws.title = "差异清单"
    cols = ["位置", "阶段", "项目", "文件", "问题", "建议名"]
    ws.append(cols)
    for r in rows:
        ws.append([r[c] for c in cols])
    ws.freeze_panes = "A2"
    for c, w in zip("ABCDEF", (10, 14, 34, 46, 44, 52)):
        ws.column_dimensions[c].width = w

    ws2 = wb.create_sheet("按问题统计")
    ws2.append(["问题", "件数"])
    for k, v in Counter(r["问题"] for r in rows).most_common():
        ws2.append([k, v])
    ws2.column_dimensions["A"].width = 60

    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)

    print(f"共扫出 {len(rows)} 件有问题 → {out}")
    print("\n按问题类型：")
    for k, v in Counter(r["问题"] for r in rows).most_common(12):
        print(f"  {v:4}  {k[:70]}")
    print("\n按阶段：")
    for k, v in Counter(r["阶段"] for r in rows).most_common():
        print(f"  {v:4}  {k}")
    if args.limit:
        print("\n样例：")
        for r in rows[:args.limit]:
            print(f"  [{r['阶段']}] {r['文件'][:44]}")
            print(f"       → {r['建议名'][:60]}  |  {r['问题'][:50]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
