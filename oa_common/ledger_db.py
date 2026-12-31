# -*- coding: utf-8 -*-
"""`台账.db` 的读写封装。巡检、台账、nextstep 统一走这里，不再直接碰 JSON。

为什么集中在一处（见通用规范 60_数据存放规范.md）：
  · 库路径只写一遍，换位置不用满项目找
  · 表结构变更只改这里
  · 业务代码只关心「取什么」，不关心 SQL
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from oa_common import paths

DB = Path(paths.DATA) / "50_记录" / "数据库" / "台账.db"


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def conn():
    DB.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(DB)
    c.row_factory = sqlite3.Row
    return c


# ── 流程（原 mine_all.json）────────────────────────────────
def save_flows(rows):
    """整批覆盖写入。rows 是 monitor() 的返回。"""
    with conn() as c:
        c.execute("DELETE FROM 流程")
        c.executemany(
            "INSERT OR REPLACE INTO 流程 VALUES (?,?,?,?,?,?,?,?)",
            [(r.get("rid"), r.get("code"), r.get("kind"), r.get("state"),
              r.get("node"), r.get("title"), (r.get("time") or "")[:19], _now())
             for r in rows])


def load_flows():
    """返回和 mine_all.json 同形状的 list[dict]。"""
    with conn() as c:
        return [dict(r) for r in c.execute(
            "SELECT rid, code, kind, state, node, title, 时间 AS time FROM 流程")]


def count_flows():
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM 流程").fetchone()[0]


# ── 详情（原 详情/<rid>.json）──────────────────────────────
def save_detail(rid, d):
    with conn() as c:
        c.execute("INSERT OR REPLACE INTO 详情 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (str(rid), d.get("node"), d.get("node_note"), d.get("who"),
                   d.get("recv"), d.get("created"), d.get("last_time"),
                   d.get("submit_time"), d.get("total_days"), d.get("pending_days"),
                   1 if d.get("archived") else 0, d.get("pending_total"),
                   json.dumps(d.get("history") or [], ensure_ascii=False), _now()))


def load_detail(rid, max_age_hours=None):
    """取一条详情；给了 max_age_hours 且过期则返回 None。"""
    with conn() as c:
        row = c.execute("SELECT * FROM 详情 WHERE rid=?", (str(rid),)).fetchone()
    if not row:
        return None
    if max_age_hours is not None:
        try:
            age = (datetime.now() - datetime.strptime(row["更新于"], "%Y-%m-%d %H:%M:%S")).total_seconds() / 3600
            if age > max_age_hours:
                return None
        except Exception:
            pass
    d = dict(row)
    try:
        d["history"] = json.loads(d.get("history") or "[]")
    except Exception:
        d["history"] = []
    d["archived"] = bool(d.get("archived"))
    return d


def count_details():
    with conn() as c:
        return c.execute("SELECT COUNT(*) FROM 详情").fetchone()[0]


# ── 快照（原 流程快照.json）────────────────────────────────
def save_snapshot(rows, list_nodes=None):
    list_nodes = list_nodes or {}
    with conn() as c:
        c.execute("DELETE FROM 快照")
        c.executemany("INSERT OR REPLACE INTO 快照 VALUES (?,?,?,?)",
                      [(r["rid"], r.get("state"),
                        list_nodes.get(r["rid"], r.get("node")), _now()) for r in rows])


def load_snapshot():
    """返回 {rid: {state, node}}，与旧 JSON 的 rows 同形。"""
    with conn() as c:
        return {r["rid"]: {"state": r["state"], "node": r["node"]}
                for r in c.execute("SELECT rid, state, node FROM 快照")}


# ── 要求（九类验收标准）────────────────────────────────────
def requirements():
    with conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM 要求 ORDER BY 类别")]


def requirement(cat):
    with conn() as c:
        r = c.execute("SELECT * FROM 要求 WHERE 类别=?", (cat,)).fetchone()
    return dict(r) if r else None

# ── 齐套（每项目每类几件）────────────────────────────────
KIT_DDL = """CREATE TABLE IF NOT EXISTS 齐套 (
  code TEXT, stage TEXT, files INTEGER DEFAULT 0, 签字件 INTEGER DEFAULT 0,
  更新于 TEXT, PRIMARY KEY (code, stage))"""


def _is_signed(f):
    """签字件：文件名带签字标记，或无文字层的 PDF（扫描件）。"""
    n = f.name
    if any(k in n for k in ("签字", "签章", "扫描", "已签")):
        return True
    if f.suffix.lower() != ".pdf":
        return False
    try:
        import pymupdf
        doc = pymupdf.open(str(f))
        txt = "".join(pg.get_text() for pg in doc)
        doc.close()
        return len(txt.strip()) < 20
    except Exception:
        return False


def refresh_kit(stages=None):
    """扫 20_项目 下每个项目夹，把每类件数写进库。返回写入行数。"""
    from oa_common import kit as _kit
    root = Path(paths.ARCHIVE)
    if not root.is_dir():
        return 0
    stages = stages or _kit.STAGES_9
    rows = []
    for d in sorted(root.iterdir()):
        if not (d.is_dir() and "-" in d.name):
            continue
        code = d.name.split("-", 1)[0]
        for st in stages:
            sd = d / st
            if not sd.is_dir():
                rows.append((code, st, 0, 0, _now()))
                continue
            files = [f for f in sd.iterdir() if f.is_file() and not f.name.startswith("~$")]
            signed = sum(1 for f in files if _is_signed(f))
            rows.append((code, st, len(files), signed, _now()))
    with conn() as c:
        c.execute(KIT_DDL)
        c.execute("DELETE FROM 齐套")
        c.executemany("INSERT OR REPLACE INTO 齐套 VALUES (?,?,?,?,?)", rows)
    return len(rows)


def kit_of(code):
    """某项目的齐套：{stage: {files, signed}}"""
    with conn() as c:
        return {r["stage"]: {"files": r["files"], "signed": r["签字件"]}
                for r in c.execute("SELECT * FROM 齐套 WHERE code=?", (str(code),))}

# ── 报价（手动录入/OCR 提取）──────────────────────────────
QUOTE_DDL = """CREATE TABLE IF NOT EXISTS 报价 (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  code TEXT, supplier TEXT, amount REAL, 报价日 TEXT, 文件 TEXT, 更新于 TEXT)"""


def save_quote(code, supplier, amount, day="", file=""):
    with conn() as c:
        c.execute(QUOTE_DDL)
        c.execute("INSERT INTO 报价 (code, supplier, amount, 报价日, 文件, 更新于) "
                  "VALUES (?,?,?,?,?,?)", (str(code), supplier, amount, day, file, _now()))


def quotes_of(code):
    with conn() as c:
        try:
            return [dict(r) for r in c.execute(
                "SELECT * FROM 报价 WHERE code=?", (str(code),))]
        except Exception:
            return []

# ── 打印任务（归档后自动打表单）──────────────────────────
PRINT_DDL = """CREATE TABLE IF NOT EXISTS 打印任务 (
  rid TEXT PRIMARY KEY, code TEXT, state TEXT DEFAULT '待打',
  tries INTEGER DEFAULT 0, err TEXT, 更新于 TEXT)"""


def queue_print(rid, code):
    """归档检测到就把单子排进打印队列（已有则不动）。"""
    with conn() as c:
        c.execute(PRINT_DDL)
        c.execute("INSERT OR IGNORE INTO 打印任务 (rid, code, state, tries, 更新于) "
                  "VALUES (?,?,'待打',0,?)", (str(rid), str(code), _now()))


def print_queue(limit=9):
    """待打的单：tries<3 的每轮都试；满 3 次的改成每天再试一次（2026-12-01）。

    原来只取 `tries < 3`，第三次失败后这单永远不再进队列——只留一行
    `打印失败.md`，没人翻就等于永久漏打。改成满 3 次后按「距上次失败满一天」
    放行：偶发故障（ego 抖动、OA 登录超时）能自愈，真打不出来的也不会每小时刷一遍。
    """
    from datetime import timedelta
    cut = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
    with conn() as c:
        try:
            return [dict(r) for r in c.execute(
                "SELECT * FROM 打印任务 WHERE state='待打' AND (tries < 3 OR 更新于 < ?) "
                "ORDER BY 更新于 LIMIT ?", (cut, limit))]
        except Exception:
            return []


def mark_printed(rid):
    with conn() as c:
        c.execute("UPDATE 打印任务 SET state='已打', 更新于=? WHERE rid=?", (_now(), str(rid)))


def mark_print_fail(rid, err):
    with conn() as c:
        c.execute("UPDATE 打印任务 SET tries=tries+1, err=?, 更新于=? WHERE rid=?",
                  (str(err)[:200], _now(), str(rid)))

# ── 入库单（仓库系统导出，单号是关联主键）─────────────────
RECEIPT_DDL = """CREATE TABLE IF NOT EXISTS 入库单 (
  单号 TEXT PRIMARY KEY, 项目编号 TEXT, 项目名称 TEXT, 金额 REAL,
  入库日 TEXT, 供应商 TEXT, 制单人 TEXT, 明细 TEXT, 源文件 TEXT, 更新于 TEXT)"""


def save_receipt(r):
    """写入库单；明细转成「编号|名称」多行文本。"""
    def _line(i):
        # 兼容两种明细结构：{编号,名称}（早期）与 {code,name,spec,unit,qty,price,amount}
        code = i.get("编号") or i.get("code") or ""
        name = i.get("名称") or i.get("name") or ""
        spec = i.get("规格") or i.get("spec") or ""
        unit = i.get("单位") or i.get("unit") or ""
        qty = i.get("数量", i.get("qty", ""))
        price = i.get("单价", i.get("price", ""))
        amt = i.get("金额", i.get("amount", ""))
        return f"{code}|{name}|{spec}|{unit}|{qty}|{price}|{amt}"

    detail = "\n".join(_line(i) for i in (r.get("明细") or []))
    with conn() as c:
        c.execute(RECEIPT_DDL)
        c.execute("INSERT OR REPLACE INTO 入库单 VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (r.get("单号"), r.get("项目编号"), r.get("项目名称"), r.get("金额"),
                   r.get("入库日"), r.get("供应商"), r.get("制单人", ""),
                   detail, r.get("源文件", ""), _now()))


def receipt(rid):
    with conn() as c:
        try:
            row = c.execute("SELECT * FROM 入库单 WHERE 单号=?", (str(rid),)).fetchone()
        except Exception:
            return None
    return dict(row) if row else None


def receipts_by_amount(amount, tol=0.01):
    """按金额反查入库单（容差默认 1%）。"""
    if not amount:
        return []
    lo, hi = amount * (1 - tol), amount * (1 + tol)
    with conn() as c:
        try:
            return [dict(r) for r in c.execute(
                "SELECT * FROM 入库单 WHERE 金额 BETWEEN ? AND ?", (lo, hi))]
        except Exception:
            return []


def receipt_projects(no):
    """单号 → 项目编号列表（0 个=查不到，1 个=唯一命中，多个=有歧义）。

    调用方自己判「唯一」——归位这类动作宁可留人工，也不猜。
    """
    no = (no or "").strip()
    if not no:
        return []
    with conn() as c:
        try:
            return [r["项目编号"] for r in c.execute(
                'SELECT "项目编号" FROM 入库单 WHERE "单号"=?', (no,))
                if (r["项目编号"] or "").strip()]
        except Exception:
            return []


def receipt_ids(code):
    """该项目对应的入库单号（按入库日排序，去空）。

    只作展示用（写进项目卡「入库单号」一行，方便脱离数据库也能追溯是哪几张单），
    **匹配/归位一律以 `入库单` 表的「单号→项目编号」为准**，不要拿项目卡当判据。
    """
    if not code:
        return []
    with conn() as c:
        try:
            return [r["单号"] for r in c.execute(
                'SELECT "单号" FROM 入库单 WHERE "项目编号"=? '
                'AND IFNULL("单号",\'\')<>\'\' ORDER BY "入库日", "单号"', (str(code),))]
        except Exception:
            return []


def bind_receipt(rid, code, name=""):
    """把入库单挂到项目上。"""
    with conn() as c:
        c.execute("UPDATE 入库单 SET 项目编号=?, 项目名称=?, 更新于=? WHERE 单号=?",
                  (str(code), name, _now(), str(rid)))

# ── 发票 ──────────────────────────────────────────────────
INV_DDL = """CREATE TABLE IF NOT EXISTS 发票 (
  号码 TEXT PRIMARY KEY, 项目编号 TEXT, 日期 TEXT, 销售方 TEXT, 购买方 TEXT,
  金额 REAL, 税额 REAL, 价税合计 REAL, 开户行 TEXT, 账号 TEXT,
  入库单号 TEXT, 源文件 TEXT, 更新于 TEXT)"""


def save_invoice(r):
    with conn() as c:
        c.execute(INV_DDL)
        c.execute("INSERT OR REPLACE INTO 发票 VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                  (r.get("号码"), r.get("项目编号"), r.get("日期"), r.get("销售方"),
                   r.get("购买方"), r.get("金额"), r.get("税额"), r.get("价税合计"),
                   r.get("开户行"), r.get("账号"), r.get("入库单号"),
                   r.get("源文件", ""), _now()))


def invoices(code=None):
    with conn() as c:
        try:
            if code:
                return [dict(r) for r in c.execute("SELECT * FROM 发票 WHERE 项目编号=?", (str(code),))]
            return [dict(r) for r in c.execute("SELECT * FROM 发票")]
        except Exception:
            return []


def bind_invoice(no, code, receipt_no=""):
    with conn() as c:
        c.execute("UPDATE 发票 SET 项目编号=?, 入库单号=?, 更新于=? WHERE 号码=?",
                  (str(code), receipt_no, _now(), str(no)))

# ── 供应商（建档状态跟踪）──────────────────────────────────
SUP_DDL = """CREATE TABLE IF NOT EXISTS 供应商 (
  名称 TEXT PRIMARY KEY, 分类 TEXT, 所属类型 TEXT, 法人 TEXT, 注册资本 TEXT,
  经营范围 TEXT, 电话 TEXT, 联系人 TEXT, 开户行 TEXT, 账号 TEXT,
  状态 TEXT, OA编号 TEXT, 建档时间 TEXT, 首次出现 TEXT, 更新于 TEXT)"""


def save_supplier(name, **kw):
    """登记供应商；已存在则只更新传入的字段。

    状态字段保留兼容，但**不驱动流程**（用户 2026-11-21：供应商信息属辅助信息，
    有则存、无则不存）。新登记默认「未建档」，读它做判断的地方已全部移除。
    """
    if not name:
        return
    with conn() as c:
        c.execute(SUP_DDL)
        row = c.execute("SELECT 名称 FROM 供应商 WHERE 名称=?", (name,)).fetchone()
        if row:
            sets = "、".join([])  # 占位，下面用显式语句
            cols = [k for k in kw if kw[k]]
            if cols:
                sql = "UPDATE 供应商 SET " + ",".join(f"{k}=?" for k in cols) + ",更新于=? WHERE 名称=?"
                c.execute(sql, [kw[k] for k in cols] + [_now(), name])
        else:
            c.execute("INSERT INTO 供应商 (名称,状态,首次出现,更新于) VALUES (?,?,?,?)",
                      (name, kw.get("状态", "未建档"), _now(), _now()))
            cols = [k for k in kw if kw[k] and k != "状态"]
            if cols:
                sql = "UPDATE 供应商 SET " + ",".join(f"{k}=?" for k in cols) + ",更新于=? WHERE 名称=?"
                c.execute(sql, [kw[k] for k in cols] + [_now(), name])


def suppliers(status=None):
    with conn() as c:
        try:
            if status:
                return [dict(r) for r in c.execute("SELECT * FROM 供应商 WHERE 状态=?", (status,))]
            return [dict(r) for r in c.execute("SELECT * FROM 供应商 ORDER BY 状态,名称")]
        except Exception:
            return []


def sync_suppliers_from_docs():
    """把发票、入库单里出现过的销售方都登记进 供应商 表（不覆盖已有状态）。"""
    names = set()
    try:
        for r in invoices():
            if r.get("销售方"):
                names.add(r["销售方"].strip())
    except Exception:
        pass
    try:
        for r in (dict(x) for x in conn().execute("SELECT 供应商 FROM 入库单")):
            if r.get("供应商"):
                names.add(r["供应商"].strip())
    except Exception:
        pass
    for n in sorted(names):
        save_supplier(n)
    return sorted(names)

# ── 文件索引：任何文件都要能追到项目编号（用户 2026-11-21）──
DOC_DDL = """CREATE TABLE IF NOT EXISTS 文件 (
  路径 TEXT PRIMARY KEY, 项目编号 TEXT, 项目名称 TEXT, 类型 TEXT,
  生成版 INTEGER, 关联方式 TEXT, 更新于 TEXT)"""


def save_file(path, code="", name="", kind="", is_gen=False, how=""):
    with conn() as c:
        c.execute(DOC_DDL)
        c.execute("INSERT OR REPLACE INTO 文件 VALUES (?,?,?,?,?,?,?)",
                  (str(path), str(code), name, kind, 1 if is_gen else 0, how, _now()))


def files(code=None, kind=None):
    with conn() as c:
        try:
            q, args = "SELECT * FROM 文件", []
            cond = []
            if code:
                cond.append("项目编号=?")
                args.append(str(code))
            if kind:
                cond.append("类型=?")
                args.append(kind)
            if cond:
                q += " WHERE " + " AND ".join(cond)
            return [dict(r) for r in c.execute(q, args)]
        except Exception:
            return []


def unlinked_files():
    """没挂上项目编号的文件——链条断在哪就看这里。"""
    return [r for r in files() if not r.get("项目编号")]
