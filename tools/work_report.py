# -*- coding: utf-8 -*-
"""工作流报告：每次「工作流任务有结果产出」时，出一份「文件去哪了」的速览。

触发原则（用户确认 2026-11-17）：
  · 只认工作流动作：intake / sg / flush / archive（日常对话、改代码调试不算）；
  · 本次实际产出 > 0 才写报告；0 产出不生成（避免空报告）；
  · `--dry-run`、`--selftest`、`OA_NO_REPORT=1` 不生成；
  · 由 `oa.py` 传 `--since <运行开始时间> --trigger <命令>`，只统计本次触碰的文件。

产物：`50_记录\\视图\\工作报告_YYYYMMDD-HHMMSS.md`，四张表：
  一、输入件（谁放进来、处理结果、去了哪）
  二、生成件（申购单 / 交付 PDF / 项目卡 / 旧版留存，逐个带位置）
  三、项目一览（编号、事项、预估金额、归档架）
  四、异常与待办（未识别 / 内容幂等 / 收件异常 / 退回清单）

用法：
    python tools/work_report.py                                  # 当日全量（手动补出）
    python tools/work_report.py --since 2026-11-17T10:56:00 --trigger sg
    python tools/work_report.py --force                          # 0 产出也写
"""
import argparse
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import paths, queue_db as qdb  # noqa: E402

OUT_DIR = Path(paths.DATA) / "50_记录" / "视图"
SKIP_PARTS = {"合并打印"}          # 仅供打印的合并件，不进报告


def _recent(root, day, pattern="*", since=None):
    if not Path(root).is_dir():
        return []
    out = []
    for f in Path(root).rglob(pattern):
        if not f.is_file() or (SKIP_PARTS & set(f.parts)):
            continue
        try:
            mt = dt.datetime.fromtimestamp(f.stat().st_mtime)
        except OSError:
            continue
        if since and mt < since:
            continue
        if not since and mt.strftime("%Y%m%d") != day:
            continue
        out.append(f)
    return sorted(out)


def _rel(p):
    try:
        return str(Path(p).relative_to(paths.DATA))
    except ValueError:
        return str(p)


def _card_field(proj, key):
    f = Path(proj) / "_项目卡.md"
    if not f.exists():
        return ""
    try:
        for line in f.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith(f"| {key} |"):
                return s.split("|")[2].strip()
    except OSError:
        pass
    return ""


def _demand_time(d):
    try:
        return dt.datetime.fromisoformat(str(d.get("created_at", "")))
    except ValueError:
        return None


def collect(day, since=None):
    demands = []
    for d in qdb.list_demands():
        t = _demand_time(d)
        if t is None:
            continue
        if since:
            if t >= since:
                demands.append(d)
        elif t.strftime("%Y%m%d") == day:
            demands.append(d)

    used = _recent(Path(paths.USED_DEMAND), day, since=since)
    # 申购单按「文件 mtime」筛，不按项目夹 mtime —— 覆盖写不会改夹子的修改时间
    # 2026-12-02 起生成件落 `50_记录\生成版\<编号>-<事项>\01_申购单\`，项目夹 01 只收签字件，
    # 两处都要扫，否则 sg 出的单在报告里记成 0 张（2026-12-02 实测）。
    roots = [Path(paths.ARCHIVE)]
    gen_root = Path(paths.DATA) / "50_记录" / "生成版"
    if gen_root.is_dir():
        roots.append(gen_root)
    sheets, proj_set = [], set()
    for root in roots:
        if not root.is_dir():
            continue
        for f in sorted(root.glob("*/01_申购单/*")):
            if not f.is_file():
                continue
            try:
                mt = dt.datetime.fromtimestamp(f.stat().st_mtime)
            except OSError:
                continue
            if (since and mt >= since) or (not since and mt.strftime("%Y%m%d") == day):
                sheets.append(f)
                pj = Path(paths.ARCHIVE) / f.parent.parent.name     # 生成版路径映射回项目夹取项目卡
                proj_set.add(pj if pj.is_dir() else f.parent.parent)
    projects = sorted(proj_set)
    deliver = _recent(Path(paths.DELIVER), day, "*.pdf", since=since)
    review = {}
    for name in ("未识别", "内容幂等", "收件异常"):
        review[name] = _recent(Path(paths.ENTRY) / name, day, since=since)
    rejects = _recent(Path(paths.DEMAND_IN), day, "导入退回_*.csv", since=since)
    old_ver = _recent(Path(paths.DATA) / "50_记录" / "生成暂存" / "旧版申购单", day, since=since) + \
              _recent(Path(paths.DATA) / "50_记录" / "生成暂存" / "旧版交付", day, since=since)
    return demands, used, projects, deliver, review, rejects, old_ver, sheets


def render(day, data, trigger="", scope="day"):
    demands, used, projects, deliver, review, rejects, old_ver, sheets = data
    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    scope_txt = f"本次运行（{trigger}）" if scope == "run" else "当日全量"
    n_new = len(sheets)
    L = [f"# 工作流报告 · {day[:4]}-{day[4:6]}-{day[6:]}", "",
         f"生成时间：{ts}　｜　范围：{scope_txt}　｜　本次产出：{n_new} 张申购单、{len(deliver)} 份交付 PDF",
         ""]

    L += ["## 一、输入件", "",
          "| 文件 | 位置 | 处理结果 | 条数 | 去向 |", "|---|---|---|---|---|"]
    if used:
        for f in used:
            n = sum(1 for d in demands if Path(str(d.get("source_file", ""))).name == f.name)
            L.append(f"| {f.name} | {_rel(f.parent)} | 已导入需求 | {n} 事项 | `{_rel(f.parent)}` |")
    else:
        L.append("| — | — | 本次无需求表导入 | 0 | — |")
    L.append("")

    L += ["## 二、生成件", "",
          "| 类型 | 文件 | 位置 |", "|---|---|---|"]
    for f in sheets:
        L.append(f"| 申购单 | {f.name} | `{_rel(f)}` |")
    for proj in projects:
        card = proj / "_项目卡.md"
        if card.exists():
            L.append(f"| 项目卡 | {card.name} | `{_rel(card)}` |")
    for f in deliver:
        L.append(f"| 交付 PDF | {f.name} | `{_rel(f.parent)}` |")
    for f in old_ver:
        L.append(f"| 旧版留存 | {f.name} | `{_rel(f.parent)}` |")
    if not (n_new or deliver):
        L.append("| — | — | 本次无生成件 |")
    L.append("")

    L += ["## 三、项目一览", "",
          "| 编号 | 事项 | 预估金额 | 归档架 |", "|---|---|---|---|"]
    if projects:
        for p in projects:
            code = p.name.split("-")[0]
            matter = _card_field(p, "事项") or p.name.split("-", 1)[-1]
            L.append(f"| {code} | {matter} | {_card_field(p, '预估金额') or '—'} "
                     f"| {_card_field(p, '归档架') or '—'} |")
    else:
        L.append("| — | — | — | — |")
    L.append("")

    L += ["## 四、异常与待办", "",
          "| 类别 | 数量 | 位置 |", "|---|---|---|"]
    for name, files in review.items():
        L.append(f"| {name} | {len(files)} | `{_rel(Path(paths.ENTRY) / name)}` |")
    L.append(f"| 导入退回清单 | {len(rejects)} 份 | `{_rel(paths.DEMAND_IN)}` |")
    pend = [d for d in demands if d.get("status") in ("imported", "needs_human")]
    L.append(f"| 待出单需求 | {len(pend)} | `50_记录\\数据库\\queue.db` |")
    L.append("")
    return "\n".join(L) + "\n", n_new


def main():
    ap = argparse.ArgumentParser(description="生成工作流报告（Markdown）")
    ap.add_argument("--date", default=dt.date.today().strftime("%Y%m%d"))
    ap.add_argument("--since", default="", help="本次运行开始时间（ISO），只统计此后的文件")
    ap.add_argument("--trigger", default="", help="触发命令（intake/sg/flush/archive）")
    ap.add_argument("--force", action="store_true", help="0 产出也写报告")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()

    since = None
    if a.since:
        try:
            since = dt.datetime.fromisoformat(a.since)
        except ValueError:
            since = None
    data = collect(a.date, since)
    text, n_new = render(a.date, data, trigger=a.trigger, scope="run" if since else "day")
    produced = n_new + len(data[3]) + len(data[1])
    if since and produced == 0 and not a.force:
        if not a.quiet:
            print("[报告] 本次无产出，未生成报告。")
        return 0

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    out = OUT_DIR / f"工作报告_{dt.datetime.now():%Y%m%d-%H%M%S}.md"
    out.write_text(text, encoding="utf-8")
    if not a.quiet:
        print(text)
    print(f"[报告] {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
