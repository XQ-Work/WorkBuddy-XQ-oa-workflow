# -*- coding: utf-8 -*-
"""列出发 m04（供应商新增）草稿的候选，按需使用。

供应商资料是**辅助信息**（用户 2026-11-21）：有则存、没有则不存，不跟踪建档状态。
m04 只在确实要给某家供货商在 OA 建档时手动跑，不由状态驱动。

判据（不依赖「状态」字段）：
  · 供应商表里 `OA编号` 为空 → 还没在 OA 建过档
  · `supplier_profile` 有记录 → 有信息可填

用法：
    python tools/queue_supplier_drafts.py           # 只列清单（不入队）
    python tools/queue_supplier_drafts.py --apply   # 入队，随后 flush --only m04
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common import db, ledger_db, paths  # noqa: E402
from oa_common import queue_db as qdb  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description="m04 供应商建档候选（按需，不按状态）")
    ap.add_argument("--apply", action="store_true", help="真入队（默认只列清单）")
    a = ap.parse_args()

    rows = [r for r in ledger_db.suppliers() if (r.get("名称") or "").strip()]
    if not rows:
        print("供应商表是空的（发票/入库单还没登记过销售方）")
        return 0

    conn = db.connect()
    ready, lack, done = [], [], []
    try:
        for r in rows:
            name = r["名称"].strip()
            if (r.get("OA编号") or "").strip():
                done.append(name)
                continue
            try:
                ok = bool(db.get_profile(conn, name))
            except Exception:
                ok = False
            (ready if ok else lack).append(name)
    finally:
        conn.close()

    print(f"供应商 {len(rows)} 家：可发 {len(ready)}、缺资料 {len(lack)}、已建档 {len(done)}")

    for n in ready:
        if a.apply:
            _qid, created = qdb.enqueue(
                "m04", "", matter=n, origin="queue_supplier_drafts",
                dedupe_key=f"m04|{n}", status="queued", path=paths.QUEUE_DB)
            print(f"  {'+ ' if created else '= '}{n}")
        else:
            print(f"  · {n}（可发）")

    if lack:
        print("缺资料（要发就得先有营业执照等基本信息，不入库也行）：")
        for n in lack:
            print(f"  ! {n}")

    if a.apply and ready:
        print("下一步：python oa.py flush --only m04")
    return 0


if __name__ == "__main__":
    sys.exit(main())
