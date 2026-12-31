# -*- coding: utf-8 -*-
"""按试跑/全量的判定结果执行落库（用户 2026-11-25 定）。

读 `50_记录\\回单解析\\<日期>\\index.xlsx`，按「结论 + 动作」执行：

    可入库 + 新建项目夹 → archive.project_dir 建夹 + 项目卡（预估金额取回单额）
    可入库 + 补进已有   → 回单落该项目 09_银行回单
    重复件              → 原件移到 10_投料\\待确认\\<日期>\\重复件\\（不删）
    待确认 / 无匹配      → 一律不动，只进清单

回单图片一律转 PDF 再入项目夹（2026-11-24 规），原图移走后不留。

用法：
    python tools/receipt_exec.py --dry        # 只打印要做什么
    python tools/receipt_exec.py              # 真跑
    python tools/receipt_exec.py --only-dup   # 只搬重复件
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from oa_common import archive, naming_std, paths, projcard   # noqa: E402

OUTROOT = paths.DATA / "50_记录" / "回单解析"
INBOX = paths.DATA / "10_投料" / "回单"
CONFIRM = paths.DATA / "10_投料" / "待确认"


def load_rows(day: str):
    from openpyxl import load_workbook
    f = OUTROOT / day / "index.xlsx"
    if not f.is_file():
        raise SystemExit(f"找不到 {f}，先跑 receipt_scan.py")
    wb = load_workbook(f)
    ws = wb.active
    head = [c.value for c in ws[1]]
    return [dict(zip(head, [c.value for c in r])) for r in ws.iter_rows(min_row=2)]


def create_strict(matter: str):
    """按简称精确建夹，不做「包含匹配」。

    `archive.project_dir` 兜底有「唯一包含匹配」：建「电气配件」时会把已有的
    「机械油及电气配件」当成同一个项目并复用，回单就会落进错的项目。
    新建路径只认简称完全相等，不等就用 projcode.alloc 分配新号。
    """
    from oa_common import projcode
    from oa_common.projcode import parse as _parse
    want = _norm_name(matter)
    root = Path(paths.ARCHIVE)
    if root.is_dir():
        for d in root.iterdir():
            p = _parse(d.name) if d.is_dir() else None
            if p and _norm_name(p.get("short", "")) == want:
                return d
    d = projcode.alloc(root, matter)
    try:
        from oa_common import moneyline
        p = _parse(d.name) or {}
        if p.get("code"):
            moneyline.upsert_project(p["code"], matter)
    except Exception as e:
        print(f"    [主档] 登记失败（不影响建夹）：{str(e)[:80]}")
    return d


def _norm_name(s: str) -> str:
    return str(s or "").replace("（", "").replace("）", "").strip()


def _short_of(matter: str) -> str:
    """OA 事项名 → 项目简称：剥掉「申购单/申购/采购/预付款」这类流程尾巴。

    OA 事项名是流程标题的一部分（如「电动呼吸机申购单」），直接拿来建夹会变成
    `20261125003-电动呼吸机申购单`，与「年份-序号-简称」的命名规范不符。
    """
    import re
    t = str(matter or "").strip()
    t = re.sub(r"(采购合同预付款|采购合同付款|申购单|申购|采购合同|预付款|尾款|采购)$", "", t)
    return t.strip(" ，,、-") or str(matter or "").strip()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default=dt.date.today().strftime("%Y%m%d"))
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--only-dup", action="store_true")
    args = ap.parse_args()

    rows = load_rows(args.day)
    print(f"读入判定 {len(rows)} 行（{args.day}）")
    from collections import Counter
    print("结论分布:", dict(Counter(r["结论"] for r in rows)))

    log = []
    moved_dup = built = filed = 0
    for r in rows:
        name, verdict = r["文件"], r["结论"]
        src = next((p for p in INBOX.rglob(name) if p.is_file()), None)
        if src is None:
            print(f"  ! 原件找不到了：{name}")
            continue

        # 重复件：搬到待确认，不删
        if verdict == "重复件":
            dst_dir = CONFIRM / args.day / "重复件"
            dst = dst_dir / name
            print(f"  [重复] {name} → {dst_dir.relative_to(paths.DATA)}")
            if not args.dry:
                dst_dir.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    dst = dst_dir / f"{src.stem}_2{src.suffix}"
                shutil.move(str(src), str(dst))
                moved_dup += 1
            log.append({"文件": name, "动作": "搬待确认", "源": str(src), "目标": str(dst),
                        "金额": r.get("金额"), "理由": r.get("理由")})
            continue

        if args.only_dup or verdict != "可入库":
            continue

        amt = float(r["金额"])
        matter = _short_of(r.get("OA事项"))
        act = str(r.get("动作") or "")
        code = str(r.get("项目") or "")

        # 定位项目夹
        proj = None
        if "新建" in act:
            if args.dry:
                print(f"  [新建] 「{matter}」金额 {amt:g}（干跑不建）")
                log.append({"文件": name, "动作": "新建项目夹(干跑)", "源": str(src),
                            "目标": f"（将新建）{matter}", "金额": amt, "理由": r.get("理由")})
                continue
            try:
                proj = create_strict(matter)
            except Exception as e:
                print(f"  ! 建夹失败「{matter}」：{e}")
                log.append({"文件": name, "动作": "建夹失败", "源": str(src), "目标": "",
                            "金额": amt, "理由": str(e)})
                continue
            projcard.upsert(proj,
                            事项=matter,
                            来源=f"银行回单：{name}",
                            预估金额=f"{amt:.2f}",
                            接手类型="中途接手（补历史件）",
                            业务月份=dt.date.today().strftime("%Y-%m"))
            built += 1
            print(f"  [新建] {proj.name}（预估金额 {amt:.2f}）")
        else:
            # 补进已有：用编号找在办/已完成副本（优先 20_项目，其次归档）
            cands = [p for p in [Path(paths.ARCHIVE).rglob(f"{code}-*"),
                                 (paths.DATA / "40_归档").rglob(f"{code}-*")] for p in p]
            cands = [p for p in cands if p.is_dir()]
            if not cands:
                print(f"  ! 找不到项目 {code}，跳过 {name}")
                continue
            proj = sorted(cands, key=lambda p: len(str(p)))[0]
            print(f"  [补件] {proj.name} ← {name}")

        # 回单转 PDF 落 09_银行回单
        from oa_common import upload_doc
        pdfs, _ = upload_doc.to_pdf([str(src)], tag="receipt")
        if not pdfs:
            print(f"  ! 转 PDF 失败：{name}")
            continue
        short = proj.name.split("-", 1)[-1] if "-" in proj.name else proj.name
        dst_dir = proj / "09_银行回单"
        dst = dst_dir / naming_std.archive_name("银行回单", short, f"{amt:.0f}", "pdf")
        if args.dry:
            print(f"  [落位] {dst_dir.relative_to(paths.DATA)} / {dst.name}（干跑）")
            continue
        dst_dir.mkdir(parents=True, exist_ok=True)
        if dst.exists():
            print(f"  - 已存在，跳过：{dst.name}")
            continue
        shutil.move(pdfs[0], str(dst))
        src.unlink(missing_ok=True)
        filed += 1
        print(f"  ✓ {dst.relative_to(paths.DATA)}")
        # 回单落位后两件收尾（2026-11-26）：
        # ① 回填金额链——此前只 move 文件、不写主档，paid_total 仍 0，金额链断裂；
        # ② 刷新项目卡——齐套仍报「缺回单」、状态仍「等银行回单」（显示慢一步）。
        # 新建分支有 upsert 会刷新卡，但两个分支都需要回填金额，故统一放这里。
        try:
            from oa_common import moneyline as _ml, kit
            _code = proj.name.split("-", 1)[0]
            _ml.mark_paid(_code, amt, payee=str(r.get("收款人") or ""),
                          receipt_note=str(r.get("理由") or name),
                          receipt_src=(name, str(r.get("项目名") or "")))
            kit.refresh(proj)
        except Exception as e:
            print(f"  ! 金额链/项目卡刷新失败：{str(e)[:60]}")
        log.append({"文件": name, "动作": "回单入库", "源": str(src), "目标": str(dst),
                    "金额": amt, "理由": r.get("理由")})

    if log and not args.dry:
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "执行记录"
        cols = ["文件", "动作", "源", "目标", "金额", "理由"]
        ws.append(cols)
        for x in log:
            ws.append([x.get(c, "") for c in cols])
        ws.freeze_panes = "A2"
        for c, w in zip("ABCDEF", (36, 18, 70, 70, 10, 50)):
            ws.column_dimensions[c].width = w
        out = OUTROOT / args.day / "执行记录.xlsx"
        wb.save(out)
        print(f"\n执行记录 → {out}")
    print(f"合计：重复件搬移 {moved_dup}｜新建项目 {built}｜回单入库 {filed}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
