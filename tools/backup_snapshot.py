# -*- coding: utf-8 -*-
"""每日还原点（2026-11-15）：把业务区整份快照到备份盘，只保留最近 N 份。

为什么不用手工 robocopy：忘了就是裸奔。这里固定排除参考区（2.4G、只读样本）、
.git、node_modules、edge_profile，其余全要——数据库、台账、项目夹、投料全在里面。

用法：
    python tools/backup_snapshot.py            # 备份一次
    python tools/backup_snapshot.py --keep 8   # 只留最近 8 份（默认 8）
    python tools/backup_snapshot.py --list     # 看现有还原点
"""
import argparse
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import paths  # noqa: E402

BACKUP_ROOT = Path(r"D:\workbuddy\backup")
EXCLUDE_DIRS = ["参考区", ".git", "node_modules", "edge_profile", "50_记录\\生成暂存"]


def snapshots():
    if not BACKUP_ROOT.is_dir():
        return []
    got = []
    for d in BACKUP_ROOT.iterdir():
        m = re.match(r"oaflow[_-](\d{8})(?:[_-](\d{4}))?", d.name)
        if d.is_dir() and m:
            got.append((m.group(1) + (m.group(2) or ""), d))
    return sorted(got)


def run(keep=8, quiet=False):
    ts = datetime.now().strftime("%Y%m%d-%H%M")
    dest = BACKUP_ROOT / f"oaflow_{ts}"
    if dest.exists():
        if not quiet:
            print(f"[skip] 已有同名还原点：{dest.name}")
        return dest
    BACKUP_ROOT.mkdir(parents=True, exist_ok=True)
    cmd = ["robocopy", str(paths.DATA), str(dest), "/E", "/XJ", "/NFL", "/NDL", "/NJH", "/NJS", "/NP"]
    for x in EXCLUDE_DIRS:
        cmd += ["/XD", str(Path(paths.DATA) / x)]
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if p.returncode > 7:                    # robocopy 0-7 都算成功
        raise SystemExit(f"备份失败（robocopy {p.returncode}）：{(p.stdout or '')[-300:]}")
    if not quiet:
        size = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file()) / 1e6
        print(f"[ok] 还原点 {dest.name}，{size:.0f} MB")
    olds = snapshots()[:-keep] if keep > 0 else []
    for _, d in olds:
        # 只删自己生成的 oaflow_<日期> 目录，别碰手工备份
        if re.match(r"^oaflow_\d{8}-\d{4}$", d.name):
            subprocess.run(["rmdir", "/S", "/Q", str(d)], capture_output=True)
            if not quiet:
                print(f"[trim] 删除旧还原点 {d.name}")
    return dest


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--keep", type=int, default=8)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--quiet", action="store_true")
    a = ap.parse_args()
    if a.list:
        for _, d in snapshots():
            n = sum(1 for f in d.rglob("*") if f.is_file())
            print(f"{d.name}  {n} 个文件")
        return 0
    run(a.keep, a.quiet)
    return 0


if __name__ == "__main__":
    sys.exit(main())
