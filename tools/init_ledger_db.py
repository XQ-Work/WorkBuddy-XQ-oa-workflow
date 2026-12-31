# -*- coding: utf-8 -*-
"""建 `台账.db` 并录入九类验收要求。幂等：可反复跑。

用法：
    python tools/init_ledger_db.py            # 建表 + 补数据（不动已有）
    python tools/init_ledger_db.py --reset    # 删表重建（慎用）

为什么进库不用 JSON（见通用规范 60_数据存放规范.md）：
  · 一份九条的标准，要 join 齐套、要按前置查顺序，JSON 做不到
  · 手改 JSON 少个逗号整份读不出
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from oa_common import paths  # noqa: E402

DB = Path(paths.DATA) / "50_记录" / "数据库" / "台账.db"

DDL = """
CREATE TABLE IF NOT EXISTS 要求 (
  类别     TEXT PRIMARY KEY,     -- 03_比质比价
  名称     TEXT,                 -- 比质比价
  要什么   TEXT,                 -- 用 | 分隔
  最少件数 INTEGER DEFAULT 0,    -- 少于这个数算"没齐"（如报价要 3 家）
  谁生成   TEXT,                 -- 系统 / 人工 / 系统+人工
  前置     TEXT,                 -- 必须先有哪一类；空=无前置
  可并行   INTEGER DEFAULT 0,    -- 1=不必等前一步做完
  说明     TEXT
);
"""

ROWS = [
    ("01_申购单", "申购单", "Excel底稿|打印件PDF|签字扫描件", 1, "系统+人工", "", 0,
     "系统生成 PDF，打印签字后扫描回来"),
    ("02_事项审批", "事项审批", "OA打印件|归档", 1, "人工", "01_申购单", 0,
     "OA 流程走完打一份存进来"),
    ("03_比质比价", "比质比价", "比价报告单PDF|签字扫描件|供应商报价", 3, "系统+人工",
     "04_报价资质", 1, "≥3 家报价齐了才能生成；审批没完也能先做"),
    ("04_报价资质", "报价资质", "至少3家报价|资质文件", 3, "人工", "", 1,
     "先攒够 3 家，报价不够比价走不动"),
    ("05_合同会签", "合同会签", "OA打印件|归档", 1, "人工", "06_采购合同", 0,
     "会签审的是合同文本，必须先有未用印版"),
    ("06_采购合同", "采购合同", "未用印文字版|已用印扫描件", 1, "人工", "", 0,
     "只有已用印版说明会签已过"),
    ("07_付款", "付款", "付款单|审批归档", 1, "系统+人工", "05_合同会签", 0,
     "≥2000 走 OA，<2000 走线下纸质"),
    ("08_验收资料", "验收资料", "验收单签字|入库单", 1, "人工", "07_付款", 1,
     "验收单可以提前准备"),
    ("09_银行回单", "银行回单", "回单扫描件", 1, "人工", "07_付款", 1,
     "银行侧，等"),
]


OTHER_DDL = [
    """CREATE TABLE IF NOT EXISTS 流程 (
        rid TEXT PRIMARY KEY, code TEXT, kind TEXT, state TEXT,
        node TEXT, title TEXT, 时间 TEXT, 更新于 TEXT)""",
    """CREATE TABLE IF NOT EXISTS 详情 (
        rid TEXT PRIMARY KEY, node TEXT, node_note TEXT, who TEXT, recv TEXT,
        created TEXT, last_time TEXT, submit_time TEXT,
        total_days INTEGER, pending_days INTEGER,
        archived INTEGER, pending_total INTEGER, history TEXT, 更新于 TEXT)""",
    """CREATE TABLE IF NOT EXISTS 快照 (
        rid TEXT PRIMARY KEY, state TEXT, node TEXT, 更新于 TEXT)""",
    """CREATE TABLE IF NOT EXISTS 齐套 (
        code TEXT, stage TEXT, files INTEGER DEFAULT 0, 签字件 INTEGER DEFAULT 0,
        更新于 TEXT, PRIMARY KEY (code, stage))""",
    """CREATE TABLE IF NOT EXISTS 报价 (
        id INTEGER PRIMARY KEY AUTOINCREMENT, code TEXT, supplier TEXT,
        amount REAL, 报价日 TEXT, 文件 TEXT, 更新于 TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_流程_state ON 流程(state)",
    "CREATE INDEX IF NOT EXISTS idx_流程_kind ON 流程(kind)",
    "CREATE INDEX IF NOT EXISTS idx_齐套_code ON 齐套(code)",
    """CREATE TABLE IF NOT EXISTS 入库单 (
       单号 TEXT PRIMARY KEY, 项目编号 TEXT, 项目名称 TEXT, 金额 REAL,
       入库日 TEXT, 供应商 TEXT, 制单人 TEXT, 明细 TEXT, 源文件 TEXT, 更新于 TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_入库单_项目 ON 入库单(项目编号)",
    """CREATE TABLE IF NOT EXISTS 发票 (
       号码 TEXT PRIMARY KEY, 项目编号 TEXT, 日期 TEXT, 销售方 TEXT, 购买方 TEXT,
       金额 REAL, 税额 REAL, 价税合计 REAL, 开户行 TEXT, 账号 TEXT,
       入库单号 TEXT, 源文件 TEXT, 更新于 TEXT)""",
    "CREATE INDEX IF NOT EXISTS idx_发票_项目 ON 发票(项目编号)",
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reset", action="store_true", help="删表重建（慎用）")
    a = ap.parse_args()

    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB)
    if a.reset:
        con.execute("DROP TABLE IF EXISTS 要求")
        print("已删表")
    con.execute(DDL)
    for d in OTHER_DDL:            # 其余五张表（空表，由巡检/齐套刷新填）
        con.execute(d)
    con.executemany("INSERT OR REPLACE INTO 要求 VALUES (?,?,?,?,?,?,?,?)", ROWS)
    con.commit()

    n = con.execute("SELECT COUNT(*) FROM 要求").fetchone()[0]
    print(f"[ok] {DB}  共 {n} 条")
    for r in con.execute("SELECT 类别, 名称, 最少件数, 谁生成, 前置, 可并行 FROM 要求 ORDER BY 类别"):
        print("  ", " | ".join("" if x is None else str(x) for x in r))
    con.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
