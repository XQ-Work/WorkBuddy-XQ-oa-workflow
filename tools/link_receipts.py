# -*- coding: utf-8 -*-
"""把单据库里的入库单按「金额法」关联到项目，回写 project / project_code。

只做金额唯一匹配；同额多项目或找不到的留空（落待确认，不猜）。
用法：python tools/link_receipts.py --dry
      python tools/link_receipts.py
"""
import argparse
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "danju"))

from oa_common import paths  # noqa: E402
import link_project as lp  # noqa: E402

DB = paths.DATA / "50_记录/数据库/单据.db"


def candidates_from_demands():
    """从 demands 表取候选（2026-12-02，修 P1-07）。

    原来只认 `50_记录\\台账\\01_申购单需求台账.xlsx`，而该台账早已退役、文件不存在，
    脚本第一行就 SystemExit（全流程验证 C03 实测 rc=1）。
    需求数据的现行真相源是 queue.db 的 demands 表，与 make_sg --ledger 同源。
    """
    import sqlite3
    dbp = Path(paths.DATA) / "50_记录" / "数据库" / "queue.db"
    if not dbp.exists():
        return []
    c = sqlite3.connect(str(dbp))
    c.row_factory = sqlite3.Row
    rows = c.execute("select matter, est_amount from demands "
                     "where status!='superseded'").fetchall()
    c.close()
    out = []
    for r in rows:
        amt = r["est_amount"]
        out.append({"code": "", "name": r["matter"] or "",
                    "amount": f"{amt:.2f}" if amt else "", "items": []})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=str(DB))
    ap.add_argument("--ledger", default=str(paths.LEDGER_SG))
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    # 2026-12-02（P1-07）：申购单台账已退役，默认改读 demands 表；
    # 只有显式 --ledger 且文件存在时，才走旧的 xlsx 通道（兼容历史）。
    if a.ledger and Path(a.ledger).exists():
        cands = lp.candidates_from_ledger(a.ledger)
        src = a.ledger
    else:
        cands = candidates_from_demands()
        src = "demands 表（queue.db）"

    print(f"候选 {len(cands)} 条｜来源 {src}")

    conn = sqlite3.connect(a.db)
    conn.row_factory = sqlite3.Row
    # 老库（参考区/历史副本）没有 project 列 → 就地补齐，幂等
    cols = [r[1] for r in conn.execute("pragma table_info('receipts')")]
    for col in ("project", "project_code"):
        if col not in cols:
            conn.execute(f"ALTER TABLE receipts ADD COLUMN {col} TEXT")
            print(f"（补列 receipts.{col}）")
    rows = conn.execute(
        "SELECT receipt_id, total FROM receipts "
        "WHERE project IS NULL OR project=''").fetchall()
    print(f"待关联入库单 {len(rows)} 条")

    ok = none = 0
    for r in rows:
        cand, why = lp.link({"total": r["total"], "items": []}, cands, by_items=False)
        if cand:
            ok += 1
            print(f"  [ok ] {r['receipt_id']} 总额={r['total']} → {cand['name']}（{why}）")
            if not a.dry:
                conn.execute("UPDATE receipts SET project=?, project_code=? WHERE receipt_id=?",
                             (cand["name"], cand["code"], r["receipt_id"]))
        else:
            none += 1
            print(f"  [--] {r['receipt_id']} 总额={r['total']} 未关联：{why}")
    if not a.dry:
        conn.commit()
    conn.close()
    print(f"\n{'[dry] ' if a.dry else ''}已关联 {ok}｜未关联 {none}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
