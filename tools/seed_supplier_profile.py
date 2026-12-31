# -*- coding: utf-8 -*-
"""生成供应商画像骨架（2026-12-02，用户定：工商信息不填，银行信息最要紧）。

数据源（都是现成的，不需要人工录入）：
  1. 60_系统\\模板\\03_单据类\\付款单数据库.xlsx —— 供应商名称/账号/开户行/联系人/电话
  2. 台账.db 的「发票」表 —— 销售方全称 + 票面开户行/账号（有则补）

落库规则：只补空，不覆盖已有非空字段（upsert_profile 会全字段覆盖，这里先合并）。
工商字段（统一社会信用代码/法人/注册资本/经营范围）一律留空——用户 2026-12-02 定。

用法：
    python tools/seed_supplier_profile.py --dry     # 只打印将写入什么
    python tools/seed_supplier_profile.py           # 真写入
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common import db, paths  # noqa: E402

PAY_DB = Path(paths.DATA) / "60_系统" / "模板" / "03_单据类" / "付款单数据库.xlsx"
LEDGER = Path(paths.DATA) / "50_记录" / "数据库" / "台账.db"


def from_pay_db():
    """付款单数据库：第 3 行表头，第 2 行是「模板行」，数据从第 4 行起。

    列位（实测，2026-12-02）：B=品名/采购内容 **C=收款方户名（=供应商）**
    D=账号 E=开户行 F=电话 H=开户行地址。B 列是物品名，不能当供应商用。
    """
    from openpyxl import load_workbook
    if not PAY_DB.exists():
        print(f"[跳过] 付款单数据库不存在：{PAY_DB}")
        return {}
    wb = load_workbook(PAY_DB, data_only=True)
    ws = wb.active
    out = {}
    for r in ws.iter_rows(min_row=4, values_only=True):
        def cell(i):
            return str(r[i] or "").strip() if i < len(r) else ""
        name = cell(2)
        if not name or name == "模板行":
            continue
        out[name] = {"bank_account": cell(3), "bank_name": cell(4),
                     "phone": cell(5), "bank_addr": cell(7)}
    wb.close()
    return out


def from_invoices():
    """台账.db 发票表：销售方 + 票面开户行/账号。"""
    if not LEDGER.exists():
        return {}
    try:
        c = sqlite3.connect(str(LEDGER))
        rows = c.execute("select 销售方, 开户行, 账号 from 发票 "
                         "where 销售方 is not null and 销售方!=''").fetchall()
        c.close()
    except Exception as e:
        print(f"[跳过] 发票表读取失败：{e}")
        return {}
    out = {}
    for seller, bank_name, acct in rows:
        name = str(seller or "").strip()
        if not name:
            continue
        d = out.setdefault(name, {})
        if bank_name and not d.get("bank_name"):
            d["bank_name"] = str(bank_name).strip()
        if acct and not d.get("bank_account"):
            d["bank_account"] = str(acct).strip()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    pay = from_pay_db()
    inv = from_invoices()
    print(f"付款单数据库 {len(pay)} 家｜发票表 {len(inv)} 家")

    merged = {}
    for name in list(pay) + [n for n in inv if n not in pay]:
        d = dict(inv.get(name) or {})
        d.update({k: v for k, v in (pay.get(name) or {}).items() if v})
        merged[name] = d

    conn = db.connect()
    new_n = upd_n = skip_n = 0
    rows = []
    for name, d in sorted(merged.items()):
        cur = db.get_profile(conn, name) or {}
        # 只补空：已有非空值优先
        vals = {}
        for k in ("bank_account", "bank_name", "contact", "phone", "bank_addr"):
            v = d.get(k) or ""
            if v and not str(cur.get(k) or "").strip():
                vals[k] = v
        if not cur:
            new_n += 1
            tag = "新增"
        elif vals:
            upd_n += 1
            tag = "补空" + "(" + ",".join(vals) + ")"
        else:
            skip_n += 1
            tag = "已齐全/无新信息"
        rows.append((name, d.get("bank_name") or "", d.get("bank_account") or "", tag))
        if not a.dry and (not cur or vals):
            db.upsert_profile(conn, name, {**{k: cur.get(k) or "" for k in db.PROFILE_FIELDS}, **vals},
                              source=(cur.get("source") or "付款单数据库/发票导出"))
    if not a.dry:
        conn.commit()
    conn.close()

    for name, bank, acct, tag in rows:
        print(f"  [{tag}] {name}｜{bank}｜{acct}")
    print(f"\n合计 {len(merged)} 家：新增 {new_n}｜补空 {upd_n}｜无需变动 {skip_n}"
          + ("（干跑，未写库）" if a.dry else ""))
    return 0


if __name__ == "__main__":
    if any(x in ("-h", "--help") for x in sys.argv[1:]):
        print(__doc__)
        sys.exit(0)
    sys.exit(main())
