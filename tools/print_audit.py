# -*- coding: utf-8 -*-
"""打印体检：把「OA 已办结、挂了项目、项目夹里却没有打印件」的单补上，并列出兜不住的情况。

为什么需要（2026-12-01）：自动打印挂在每小时巡检的「归档检测」上，只有捕捉到
「在途 → 已办结」那一跳才入队。连续停机、列表被新动态挤走、项目关联失败，都会让
这一跳漏掉；漏了就再没有第二次机会（打印任务表里根本没有这一行）。
这里不看事件、直接按「已办结 + 有编号 + 缺件」倒推，是事件链路之外的兜底。

用法：
    python tools/print_audit.py            # 只体检，列清单，不打印
    python tools/print_audit.py --fix      # 缺的直接补打
    python tools/print_audit.py --days 60  # 体检窗口（默认 45 天）
"""
from __future__ import annotations

import argparse
import datetime as dt
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
ROOT = BASE.parent
sys.path.insert(0, str(BASE))

from oa_common import ledger_db, paths  # noqa: E402

# 流程类型 -> (阶段夹, 文件名关键词)。05 历史件可能叫「流程会签」，关键词用「会签」两者都认
# 07 关键词必须是「付款流程」：同夹的「付款单」是申请书，不是 OA 表单（2026-12-07 修，
# 原来用「付款」，付款单签字件一在，体检就报「不缺件」，漏打的单永远浮不上来）
STAGE = {
    "事项审批": ("02_事项审批", "事项审批"),
    "合同会签": ("05_合同会签", "会签"),
    "付款申请": ("07_付款", "付款流程"),
}


def _projs(code):
    out = []
    for root in (Path(paths.ARCHIVE), Path(paths.ARCHIVE_ROOT)):
        if not root.is_dir():
            continue
        for p in root.rglob(f"{code}-*"):
            if p.is_dir() and p not in out:
                out.append(p)
    return out


def _has_print(code, kind):
    stage, kw = STAGE[kind]
    for p in _projs(code):
        d = p / stage
        if d.is_dir() and any(kw in f.name for f in d.glob("*.pdf")):
            return True
    return False


def main():
    ap = argparse.ArgumentParser(description="打印体检/补打")
    ap.add_argument("--fix", action="store_true", help="缺的直接补打")
    ap.add_argument("--days", type=int, default=45, help="体检窗口（天）")
    a = ap.parse_args()

    cut = (dt.date.today() - dt.timedelta(days=a.days)).isoformat()
    rows = [r for r in ledger_db.load_flows() if (r.get("time") or "")[:10] >= cut]
    done = [r for r in rows if r.get("state") == "已办结" and r.get("kind") in STAGE]

    # 同一 (项目, 类型) 可能有多张历史单，只认最新一张（同 print_form --from-cache）
    latest = {}
    for r in done:
        k = (r.get("code") or "", r["kind"])
        if k not in latest or (r.get("time") or "") > (latest[k].get("time") or ""):
            latest[k] = r

    missing, nocode = [], []
    for (code, kind), r in sorted(latest.items()):
        if not code:
            nocode.append(r)
            continue
        if not _has_print(code, kind):
            missing.append(r)

    stuck = []
    try:
        import sqlite3
        c = sqlite3.connect(str(ledger_db.DB))
        c.row_factory = sqlite3.Row
        stuck = [dict(x) for x in c.execute(
            "SELECT rid, code, tries, err, 更新于 FROM 打印任务 "
            "WHERE state='待打' ORDER BY 更新于")]
        c.close()
    except Exception as e:
        print(f"  [警告] 读打印任务表失败：{str(e)[:60]}")

    print(f"[{dt.datetime.now():%m-%d %H:%M}] 打印体检（近 {a.days} 天）")
    print(f"  已办结 {len(latest)} 组（项目+类型）")

    fixed = 0
    if missing:
        print(f"  ✗ 缺打印件 {len(missing)} 件：")
        for r in missing:
            print(f"     {r['rid']} {r.get('code')} {r['kind']} {(r.get('title') or '')[:34]}")
        if a.fix:
            for r in missing:
                print(f"     补打 {r['rid']} …", end=" ", flush=True)
                p = subprocess.run([sys.executable, str(BASE / "tools" / "print_form.py"),
                                    "--requestid", str(r["rid"])],
                                   capture_output=True, timeout=300)
                out = (p.stdout or b"").decode("utf-8", "ignore").strip()
                ok = p.returncode == 0
                print("ok" if ok else "失败")
                if not ok:
                    for ln in [x for x in out.splitlines() if x.strip()][-2:]:
                        print("       " + ln)
                else:
                    fixed += 1
    else:
        print("  ✓ 没有缺打印件的已办结单")

    if nocode:
        print(f"  ! 已办结但没挂项目编号 {len(nocode)} 件（不会自动打印）：")
        for r in nocode[:10]:
            print(f"     {r['rid']} {r['kind']} {(r.get('title') or '')[:40]}")
    if stuck:
        print(f"  ! 打印任务待处理 {len(stuck)} 件：")
        for x in stuck[:10]:
            print(f"     {x['rid']} {x['code']} tries={x['tries']} {(x['err'] or '')[:40]}")

    rep = ROOT / "50_记录" / "视图" / f"打印体检_{dt.date.today():%Y%m%d}.md"
    try:
        rep.parent.mkdir(parents=True, exist_ok=True)
        lines = [f"# 打印体检 {dt.datetime.now():%Y-%m-%d %H:%M}", "",
                 f"- 窗口：近 {a.days} 天｜已办结 {len(latest)} 组｜缺件 {len(missing)} 件"
                 f"｜补打成功 {fixed}｜无编号 {len(nocode)}｜待处理任务 {len(stuck)}", ""]
        if missing:
            lines += ["## 缺打印件", ""] + \
                     [f"- `{r['rid']}` {r.get('code')} {r['kind']} {(r.get('title') or '')[:50]}"
                      for r in missing] + [""]
        if nocode:
            lines += ["## 已办结但没挂项目编号", ""] + \
                     [f"- `{r['rid']}` {r['kind']} {(r.get('title') or '')[:60]}" for r in nocode] + [""]
        if stuck:
            lines += ["## 打印任务待处理", ""] + \
                     [f"- `{x['rid']}` {x['code']} tries={x['tries']} {x['err'] or ''}"
                      for x in stuck] + [""]
        rep.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"  报告：{rep.relative_to(ROOT)}")
    except Exception as e:
        print(f"  [警告] 报告写入失败：{str(e)[:60]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
