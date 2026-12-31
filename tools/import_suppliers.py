# -*- coding: utf-8 -*-
"""供应商建档：CSV 导入（替代 03_供应商建档台账.xlsx 的存储角色，2026-11-12）

为什么：03 台账只是 m04 的"数据来源"，本身没有额外价值；
切到 DB 后它降级为"录入模板"，填完用本脚本导入 `supplier_profile`。

CSV 表头（中文，顺序不限，缺列按空处理）：
    名称,分类,所属类型,法人,注册资本,经营范围,电话,联系人,开户行,开户行地址,账号,行号,确定方式,情况说明,状态

用法：
    python tools/import_suppliers.py --csv 供应商.csv --dry
    python tools/import_suppliers.py --csv 供应商.csv
    python tools/import_suppliers.py --list
"""
import argparse
import csv
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from oa_common import db  # noqa: E402

# 中文表头 → supplier_profile 列
MAP = {
    "名称": "supplier_name", "分类": "category", "所属类型": "type",
    "法人": "legal_person", "注册资本": "reg_capital", "经营范围": "scope",
    "电话": "phone", "联系人": "contact", "开户行": "bank_name",
    "开户行地址": "bank_addr", "账号": "bank_account", "行号": "bank_code",
    "确定方式": "confirm_method", "情况说明": "situation", "状态": "status",
    "统一社会信用代码": "credit_code", "注册日期": "reg_date", "地址": "address",
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    conn = db.connect()

    if a.list:
        rows = conn.execute("SELECT supplier_name,type,category,bank_name,bank_account,status"
                            " FROM supplier_profile ORDER BY supplier_name").fetchall()
        print(f"共 {len(rows)} 家")
        for r in rows:
            print(f"  {r['supplier_name']:28s} {r['type'] or '-':8s} {r['category'] or '-':6s}"
                  f" {r['bank_name'] or '-':16s} {r['bank_account'] or '-'}")
        return

    if not a.csv:
        ap.error("需要 --csv 或 --list")
    p = Path(a.csv)
    if not p.exists():
        raise SystemExit(f"CSV 不存在：{p}")
    with p.open(encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))

    n_new = n_upd = 0
    for i, raw in enumerate(rows, 2):
        data = {}
        for k, v in raw.items():
            col = MAP.get((k or "").strip().lstrip("*"))
            if col and (v or "").strip():
                data[col] = v.strip()
        name = data.pop("supplier_name", "")
        if not name:
            print(f"  第{i}行跳过：名称为空")
            continue
        if a.dry:
            print(f"  [dry] {name}  {len(data)} 个字段")
            continue
        exists = db.get_profile(conn, name)
        db.upsert_profile(conn, name, data, source=f"csv:{p.name}")
        if exists:
            n_upd += 1
        else:
            n_new += 1
    conn.commit()
    conn.close()
    if not a.dry:
        print(f"[ok] 新增 {n_new} 家，更新 {n_upd} 家 → supplier_profile")


if __name__ == "__main__":
    main()
