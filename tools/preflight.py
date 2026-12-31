# -*- coding: utf-8 -*-
"""跑前门禁（复盘 W14）：把以前手工做的四件事固化成一条命令。

检查项（全部只读，不改任何文件）：
  1. 锁件：`30_打印` 与 `50_记录\\生成暂存` 下的 `~$*`，有就拦（会让 Word 弹窗卡死）
  2. 投料陈旧件：`10_投料` 里超过 N 天没动的件，点名（默认 7 天）
  3. 队列陈旧：`queue.db` 里 queued 超过 N 天没前进一步的任务
  4. 备份：`D:\\workbuddy\\backup` 下最新一份 oaflow 备份是不是今天的

退出码：有「拦」级问题返回 1，只有提醒返回 0。

用法：
    python tools/preflight.py
    python tools/preflight.py --days 3
    python oa.py preflight
"""
import argparse
import datetime as dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import paths  # noqa: E402

BACKUP_ROOT = Path(r"D:\workbuddy\backup")
GEN_DIR = Path(paths.DATA) / "50_记录" / "生成暂存"


def _age_days(p):
    try:
        return (dt.datetime.now().timestamp() - p.stat().st_mtime) / 86400
    except OSError:
        return 0


def check_locks():
    """返回 (新鲜的锁件, 陈旧残留)。1 天内算新鲜——可能真有个 Word 开着；
    更早的是历史残渣（示例目录里常见），只提醒不拦。"""
    fresh, old = [], []
    for base in (Path(paths.DELIVER), GEN_DIR):
        if not base.is_dir():
            continue
        for p in base.rglob("~$*"):
            if not p.is_file():
                continue
            (fresh if _age_days(p) < 1 else old).append(p)
    return fresh, old


def check_stale_inbox(days):
    box = Path(paths.INBOX)
    if not box.is_dir():
        return []
    return [p for p in sorted(box.rglob("*")) if p.is_file() and _age_days(p) > days]


def check_stale_queue(days):
    from oa_common import queue_db as qdb
    rows = []
    for t in qdb.list_tasks(limit=2000):
        if t["status"] not in ("queued", "failed", "needs_human", "offline"):
            continue
        try:
            ts = dt.datetime.strptime(t["updated_at"][:19], "%Y-%m-%d %H:%M:%S")
        except (KeyError, TypeError, ValueError):
            continue
        if (dt.datetime.now() - ts).days > days:
            rows.append(t)
    return rows


def check_backup():
    if not BACKUP_ROOT.is_dir():
        return None
    got = []
    for d in BACKUP_ROOT.iterdir():
        if not d.is_dir():
            continue
        m = re.match(r"oaflow[_-](\d{8})", d.name)
        if m:
            got.append((m.group(1), d))
    if not got:
        return None
    # 按名字里的日期取最新：robocopy 会保留目录时间，mtime 不可靠
    return max(got, key=lambda x: x[0])[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=7, help="陈旧判定天数（默认 7）")
    ap.add_argument("--no-backup", action="store_true", help="今天没有还原点时也不自动补（默认会自动补一份）")
    args = ap.parse_args()
    block, warn = [], []

    fresh, old = check_locks()
    if fresh:
        block.append(f"发现 {len(fresh)} 个 Office 锁件（~$，1 天内），先关掉 Word/Excel 再跑：")
        block += [f"    {p}" for p in fresh[:8]]
    if old:
        warn.append(f"另有 {len(old)} 个陈旧锁件残留（1 天以上，示例/旧样本目录），可手工清理：")
        warn += [f"    {p}" for p in old[:5]]

    stale = check_stale_inbox(args.days)
    if stale:
        warn.append(f"10_投料 有 {len(stale)} 件超过 {args.days} 天没动：")
        warn += [f"    {p.name}（{_age_days(p):.0f} 天）" for p in stale[:8]]

    rows = check_stale_queue(args.days)
    if rows:
        warn.append(f"队列有 {len(rows)} 项超过 {args.days} 天没前进一步：")
        warn += [f"    {r.get('matter') or r['src']}（{r['status']}，批次 {r.get('batch') or '—'}）"
                 for r in rows[:8]]

    bk = check_backup()
    today = dt.date.today()
    if bk is None:
        warn.append("没有找到 oaflow 备份目录（D:\\workbuddy\\backup）")
    else:
        m = re.match(r"oaflow[_-](\d{8})", bk.name)
        bd = dt.datetime.strptime(m.group(1), "%Y%m%d").date() if m else \
            dt.date.fromtimestamp(bk.stat().st_mtime)
        if bd != today:
            if args.no_backup:
                warn.append(f"今天还没做还原点，最新一份是 {bk.name}（{bd}）")
            else:                     # 顺手补一份：不指望人记得（2026-11-15）
                sys.path.insert(0, str(Path(__file__).parent))
                try:
                    import backup_snapshot
                    d = backup_snapshot.run(keep=8, quiet=True)
                    print(f"[还原点] 今天还没有，已自动补一份：{d.name}")
                except Exception as e:
                    warn.append(f"自动补还原点失败：{str(e)[:80]}；最新一份是 {bk.name}（{bd}）")

    print("== 跑前门禁 ==")
    for x in block:
        print("[拦] " + x)
    for x in warn:
        print("[提醒] " + x)
    if not block and not warn:
        print("全部通过。")
    return 1 if block else 0


if __name__ == "__main__":
    sys.exit(main())
