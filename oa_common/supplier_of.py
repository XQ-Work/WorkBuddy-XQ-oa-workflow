# -*- coding: utf-8 -*-
"""项目供应商真相源：按项目编号取「收款单位/供应商」。

2026-11-26 用户定：项目卡加「供应商」栏，付款申请发草稿前必须拿队列 seller
与本项目供应商核对——之前两个不同项目（草市/厌氧）的 seller 都被填成同一家
「南京诺然」，根因就是队列 seller 没跟项目真实供应商核对（草市实际是南京飞力）。

真相源优先级（都按项目编号索引，来自 台账.db）：
  1. 发票.销售方 —— 最可靠：发票是付款依据，销售方就是收款单位（已验证两项目销售方不同）
  2. 入库单.供应商 —— 发票未录入时兜底
  只读，不写库。
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from oa_common import paths


def code_of(proj):
    """项目夹路径 → 项目编号；非项目夹返回空。"""
    return Path(proj).name.split("-", 1)[0]


def of_code(code):
    """按项目编号取供应商全称，取不到返回空串。"""
    if not code:
        return ""
    db = Path(paths.DATA) / "50_记录" / "数据库" / "台账.db"
    if not db.exists():
        return ""
    try:
        c = sqlite3.connect(str(db))
        for sql, arg in (("select 销售方 from 发票 where 项目编号=? and 销售方!='' limit 1", code),
                         ("select 供应商 from 入库单 where 项目编号=? and 供应商!='' limit 1", code)):
            r = c.execute(sql, (str(code),)).fetchone()
            if r and r[0]:
                c.close()
                return str(r[0]).strip()
        c.close()
    except Exception:
        pass
    return ""


def of_project(proj):
    """按项目夹路径取供应商全称。"""
    return of_code(code_of(proj))


def match(a, b):
    """两个供应商名是否一致。去括号别名、空白后比对，允许互相包含。"""
    import re
    def norm(s):
        s = re.sub(r"[（(].*?[)）]", "", str(s or ""))
        return re.sub(r"\s+", "", s).strip()
    x, y = norm(a), norm(b)
    if not x or not y:
        return False
    return x in y or y in x
