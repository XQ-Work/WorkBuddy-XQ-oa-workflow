# -*- coding: utf-8 -*-
"""全量扫「我经手的」流程（mine 视图），支持分批与断点续跑。

为什么要分批：一次 run_task 翻 1600 页要 5+ 小时，超过单次调用的超时上限。
这里每批 120 页（约 25 分钟），进度写 `mine_progress.json`，中断后重跑会接着来。

用法：
    python tools/scan_all_flows.py                # 续跑直到扫完
    python tools/scan_all_flows.py --batches 3    # 只跑 3 批（调试）
    python tools/scan_all_flows.py --reset        # 清进度重来
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]      # src（oa_common 在这）
ROOT = SRC.parent                              # 项目根
sys.path.insert(0, str(SRC))

from oa_common import oaflow  # noqa: E402

CACHE = ROOT / "50_记录" / "缓存"
DATA = CACHE / "mine_all.json"
PROG = CACHE / "mine_progress.json"
BATCH_PAGES = 40      # 40 页约 8 分钟，太长 ego 的 Node 会断开
MAX_PAGES = 1800          # 上限，扫到空页会自动停


def load_progress():
    if PROG.exists():
        try:
            return json.loads(PROG.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"pages_done": 0, "rows": 0}


def save_progress(p):
    PROG.write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")   # 进度小，留文件


def load_rows():
    if DATA.exists():
        try:
            return json.loads(DATA.read_text(encoding="utf-8"))
        except Exception:
            pass
    return []


def save_rows(rows):
    by_rid = {}
    for r in rows:
        by_rid[r["rid"]] = r
    vals = list(by_rid.values())
    DATA.write_text(json.dumps(vals, ensure_ascii=False), encoding="utf-8")   # 留底
    try:                                   # 库为主
        from oa_common import ledger_db
        ledger_db.save_flows(vals)
        print(f"  [库] 流程表已更新：{len(vals)} 条")
    except Exception as e:
        print(f"  [库] 写入失败：{str(e)[:60]}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--batches", type=int, default=999)
    ap.add_argument("--reset", action="store_true")
    a = ap.parse_args()

    CACHE.mkdir(parents=True, exist_ok=True)
    if a.reset:
        for f in (DATA, PROG):
            f.unlink(missing_ok=True)
        print("已清空进度")

    prog = load_progress()
    rows = load_rows()
    print(f"续跑：已扫 {prog['pages_done']} 页，已有 {len(rows)} 件")

    for i in range(a.batches):
        start = prog["pages_done"] + 1
        if start > MAX_PAGES:
            print("已达页数上限")
            break
        t0 = time.time()
        try:
            batch = oaflow.monitor(max_pages=BATCH_PAGES, start_page=start)
        except Exception as e:
            print(f"[批 {i + 1}] 失败：{str(e)[:120]}")
            break
        if not batch:
            print(f"[批 {i + 1}] 从第 {start} 页起没有数据，判定已到底")
            prog["pages_done"] = MAX_PAGES
            save_progress(prog)
            break

        rows.extend(batch)
        save_rows(rows)
        prog["pages_done"] = min(start + BATCH_PAGES - 1, MAX_PAGES)
        prog["rows"] = len(rows)
        save_progress(prog)
        print(f"[批 {i + 1}] {start}–{prog['pages_done']} 页：+{len(batch)} 件，"
              f"累计 {len(rows)} 件，{time.time() - t0:.0f} 秒")

        # 本批件数明显少于页数×10，说明到底了
        if len(batch) < BATCH_PAGES * 10 * 0.3:
            print("  件数偏少，可能已到底，下一批确认")

    print(f"当前：{prog['pages_done']} 页 / {len(rows)} 件 → {DATA}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
