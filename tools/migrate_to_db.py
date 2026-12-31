# -*- coding: utf-8 -*-
"""把巡检用的三个 JSON 迁进 `台账.db`：流程 / 详情 / 快照。

用法：
    python tools/migrate_to_db.py            # 建表 + 迁移（幂等）
    python tools/migrate_to_db.py --check    # 只对比行数，不写

迁移后原 JSON 文件**不删**（保留一轮做对照），下一轮巡检跑通再手工清。
`history` 用 JSON 列存（变长列表，单独建表反而多一次 join；先例见 queue_db.payload）。
"""
from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from oa_common import paths  # noqa: E402

DB = Path(paths.DATA) / "50_记录" / "数据库" / "台账.db"
CACHE = Path(paths.DATA) / "50_记录" / "缓存"
MINE = CACHE / "mine_all.json"
SNAP = CACHE / "流程快照.json"
DET_DIR = CACHE / "详情"

DDL = [
    """CREATE TABLE IF NOT EXISTS 流程 (
        rid TEXT PRIMARY KEY, code TEXT, kind TEXT, state TEXT,
        node TEXT, title TEXT, 时间 TEXT, 更新于 TEXT)""",
    """CREATE TABLE IF NOT EXISTS 详情 (
        rid TEXT PRIMARY KEY, node TEXT, node_note TEXT, who TEXT, recv TEXT,
        created TEXT, last_time TEXT, submit_time TEXT,
        total_days INTEGER, pending_days INTEGER,
        archived INTEGER, pending_total INTEGER,
        history TEXT, 更新于 TEXT)""",
    """CREATE TABLE IF NOT EXISTS 快照 (
        rid TEXT PRIMARY KEY, state TEXT, node TEXT, 更新于 TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_流程_state ON 流程(state)",
    "CREATE INDEX IF NOT EXISTS idx_流程_kind ON 流程(kind)",
]


def now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()

    con = sqlite3.connect(DB)
    for d in DDL:
        con.execute(d)

    # ① 流程
    n_mine = 0
    if MINE.exists():
        rows = json.loads(MINE.read_text(encoding="utf-8"))
        data = [(r.get("rid"), r.get("code"), r.get("kind"), r.get("state"),
                 r.get("node"), r.get("title"), (r.get("time") or "")[:19], now())
                for r in rows]
        n_mine = len(data)
        if not a.check:
            con.executemany("INSERT OR REPLACE INTO 流程 VALUES (?,?,?,?,?,?,?,?)", data)

    # ② 详情
    n_det = 0
    if DET_DIR.is_dir():
        data = []
        for f in sorted(DET_DIR.glob("*.json")):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except Exception:
                continue
            data.append((f.stem, d.get("node"), d.get("node_note"), d.get("who"),
                         d.get("recv"), d.get("created"), d.get("last_time"),
                         d.get("submit_time"), d.get("total_days"), d.get("pending_days"),
                         1 if d.get("archived") else 0, d.get("pending_total"),
                         json.dumps(d.get("history") or [], ensure_ascii=False), now()))
        n_det = len(data)
        if not a.check:
            con.executemany("INSERT OR REPLACE INTO 详情 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", data)

    # ③ 快照
    n_snap = 0
    if SNAP.exists():
        s = json.loads(SNAP.read_text(encoding="utf-8"))
        data = [(rid, v.get("state"), v.get("node"), now())
                for rid, v in (s.get("rows") or {}).items()]
        n_snap = len(data)
        if not a.check:
            con.executemany("INSERT OR REPLACE INTO 快照 VALUES (?,?,?,?)", data)

    con.commit()

    print(("[检查] " if a.check else "[ok] ") + str(DB))
    print(f"  流程：JSON {n_mine} 条 → 库 {con.execute('SELECT COUNT(*) FROM 流程').fetchone()[0]} 条")
    print(f"  详情：文件 {n_det} 个 → 库 {con.execute('SELECT COUNT(*) FROM 详情').fetchone()[0]} 条")
    print(f"  快照：JSON {n_snap} 条 → 库 {con.execute('SELECT COUNT(*) FROM 快照').fetchone()[0]} 条")
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
