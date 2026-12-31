# -*- coding: utf-8 -*-
r"""任务队列（独立库 `50_记录\数据库\queue.db`）· 2026-11-12

为什么独立成库（用户 2026-11-12 定）：
- 队列是**可再生产**的（最坏情况从磁盘文件重建），金额链/发票/合同额是**不可再生**的；
- 写入节奏不同：队列每次投料、每次状态翻转都写；混库会让投料高峰卡住对账查询；
- 演进方向不同：队列将来可能换消息队列，金额链永远是这个形态。

不追跨库原子：队列与金额链各自提交，用 `events` 记录意图，偏差靠对账发现。

状态机（只允许下列迁移）：
    new → parsing → parsed → queued → drafting → drafted → submitted → archived
                      ↘ failed（可重试）  ↘ needs_human（要人看）
任何状态都可 → failed / needs_human；failed → queued（重试）。

租约：`claim()` 用 BEGIN IMMEDIATE 抢一条并写 `owner` + `lease_until`，
到期可被其它进程重抢，避免多 agent 重复处理同一条。

用法：
    python -m oa_common.queue_db --selftest    # 自检（用临时库，不碰正式）
    python -m oa_common.queue_db --stats       # 看各状态条数
"""
import argparse
import datetime as dt
import json
import sqlite3
import sys
import uuid
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from oa_common import paths  # noqa: E402

DB_PATH = paths.QUEUE_DB

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS queue(
  id          TEXT PRIMARY KEY,
  kind        TEXT NOT NULL,
  matter      TEXT NOT NULL DEFAULT '',
  code        TEXT NOT NULL DEFAULT '',
  src         TEXT NOT NULL DEFAULT '',
  origin      TEXT,
  amount      REAL,
  status      TEXT NOT NULL DEFAULT 'new',
  owner       TEXT,
  lease_until TEXT,
  attempts    INTEGER NOT NULL DEFAULT 0,
  last_err    TEXT,
  payload     TEXT,
  dedupe_key  TEXT,
  batch       TEXT NOT NULL DEFAULT '',
  created_at  TEXT NOT NULL,
  updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_q_status ON queue(status, kind);
CREATE INDEX IF NOT EXISTS ix_q_code   ON queue(code);
CREATE UNIQUE INDEX IF NOT EXISTS ux_q_src ON queue(src);
CREATE UNIQUE INDEX IF NOT EXISTS ux_q_dedupe ON queue(dedupe_key) WHERE dedupe_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS events(
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  qid         TEXT NOT NULL,
  ts          TEXT NOT NULL,
  actor       TEXT,
  action      TEXT,
  from_status TEXT,
  to_status   TEXT,
  note        TEXT
);
CREATE INDEX IF NOT EXISTS ix_ev_qid ON events(qid);

CREATE TABLE IF NOT EXISTS artifacts(
  qid   TEXT NOT NULL,
  role  TEXT NOT NULL,
  path  TEXT NOT NULL,
  sha   TEXT,
  bytes INTEGER,
  ts    TEXT,
  PRIMARY KEY(qid, role, path)
);

-- 需求录入：人填 CSV / xlsx 经 agent 解析后落这两张表
CREATE TABLE IF NOT EXISTS demands(
  id          TEXT PRIMARY KEY,
  matter      TEXT NOT NULL,
  category    TEXT,
  est_amount  REAL,
  dept        TEXT,
  apply_date  TEXT,
  use_date    TEXT,
  note        TEXT,
  status      TEXT NOT NULL DEFAULT 'draft',
  source_file TEXT,
  warnings    TEXT,
  dedupe_key  TEXT,
  created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS demand_items(
  id        INTEGER PRIMARY KEY AUTOINCREMENT,
  demand_id TEXT NOT NULL,
  line_no   INTEGER NOT NULL,
  name      TEXT,
  spec      TEXT,
  unit      TEXT,
  qty       REAL,
  note      TEXT
);
CREATE INDEX IF NOT EXISTS ix_di_demand ON demand_items(demand_id);
"""

FLOW = {
    "new":       {"parsing", "queued", "failed", "needs_human"},
    "parsing":   {"parsed", "failed", "needs_human"},
    "parsed":    {"queued", "failed", "needs_human", "offline"},
    # drafted 允许直达：保存草稿是一次性动作，drafting 仅用于"已领任务正在填"
    # archived 允许直达：m01in 这类"投料任务"被 oa.py demand 导入后直接结案，不发 OA 草稿
    "queued":    {"drafting", "drafted", "failed", "needs_human", "parsed", "archived", "offline"},
    "offline":   {"archived", "needs_human", "failed", "queued"},   # 线下付款：<2000 免 OA，回单到即 archived
    "drafting":  {"drafted", "failed", "needs_human"},
    # archived 允许直达：回单到即"付款办结"，人提交那一步我们看不到（m07）
    "drafted":   {"submitted", "failed", "needs_human", "drafting", "archived"},
    "submitted": {"archived", "failed"},
    "archived":  set(),
    # drafted 允许直达：填单脚本崩在回写那一步时，草稿其实已建成（2026-11-26 实测）
    "failed":    {"queued", "needs_human", "parsed", "drafted"},
    # drafted 允许直达：收料时标 needs_human（等提取要素），补齐后草稿建成要能记进来
    "needs_human": {"parsed", "queued", "failed", "archived", "drafted"},
}


def now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _conn(path=None):
    p = Path(path or DB_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(str(p), timeout=10, isolation_level=None)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=5000")
    c.executescript(SCHEMA)
    _migrate(c)
    return c


def _migrate(c):
    """老库补列（幂等）。2026-11-12：demands 增加 warnings / dedupe_key。"""
    cols = {r["name"] for r in c.execute("PRAGMA table_info(demands)")}
    for name, ddl in (("warnings", "TEXT"), ("dedupe_key", "TEXT")):
        if name not in cols:
            c.execute(f"ALTER TABLE demands ADD COLUMN {name} {ddl}")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS ux_dm_dedupe ON demands(dedupe_key)"
              " WHERE dedupe_key IS NOT NULL")


def init(path=None):
    c = _conn(path)
    # 2026-11-13（复盘 W10）：队列加批次号，flush 默认只发本批
    cols = {r[1] for r in c.execute("PRAGMA table_info(queue)")}
    if "batch" not in cols:
        c.execute("ALTER TABLE queue ADD COLUMN batch TEXT NOT NULL DEFAULT ''")
    c.execute("INSERT OR IGNORE INTO meta(key,value) VALUES('schema_version','1')")
    c.close()


def _demand_row(r):
    d = dict(r)
    if d.get("warnings"):
        try:
            d["warnings"] = json.loads(d["warnings"])
        except (ValueError, TypeError):
            pass
    return d


def _row(r):
    if r is None:
        return None
    d = dict(r)
    if d.get("payload"):
        try:
            d["payload"] = json.loads(d["payload"])
        except (ValueError, TypeError):
            pass
    return d


def add_demand(matter, items, category="", est_amount=None, dept="", apply_date="",
               use_date="", note="", source_file="", status="imported",
               warnings=None, dedupe_key=None, path=None):
    """写入一条需求（含明细），返回 (id, 是否新建)。

    items: [{"名称","规格","单位","数量","备注"}...]，line_no 按顺序自动编号。
    去重键相同的不会重复写入（返回已存在的 id）。
    """
    c = _conn(path)
    did = uuid.uuid4().hex[:16]
    ts = now()
    try:
        c.execute("BEGIN")
        c.execute(
            "INSERT INTO demands(id,matter,category,est_amount,dept,apply_date,use_date,"
            "note,status,source_file,warnings,dedupe_key,created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (did, matter, category, est_amount, dept, apply_date, use_date, note,
             status, source_file,
             json.dumps(warnings, ensure_ascii=False) if warnings else None,
             dedupe_key, ts))
        for i, it in enumerate(items, 1):
            c.execute("INSERT INTO demand_items(demand_id,line_no,name,spec,unit,qty,note)"
                      " VALUES(?,?,?,?,?,?,?)",
                      (did, i, it.get("名称", ""), it.get("规格", ""), it.get("单位", ""),
                       it.get("数量"), it.get("备注", "")))
        c.execute("COMMIT")
        return did, True
    except sqlite3.IntegrityError:
        c.execute("ROLLBACK")
        r = c.execute("SELECT id FROM demands WHERE dedupe_key=?", (dedupe_key,)).fetchone() \
            if dedupe_key else None
        return (r["id"] if r else None), False
    except Exception:
        c.execute("ROLLBACK")
        raise
    finally:
        c.close()


def list_demands(status=None, path=None):
    """列需求；status 可以是单个或列表。"""
    c = _conn(path)
    if status:
        sts = [status] if isinstance(status, str) else list(status)
        q = ",".join("?" * len(sts))
        rows = c.execute(f"SELECT rowid AS _rid, * FROM demands WHERE status IN ({q}) ORDER BY created_at, rowid",
                         sts).fetchall()
    else:
        rows = c.execute("SELECT rowid AS _rid, * FROM demands ORDER BY created_at, rowid").fetchall()
    c.close()
    return [_demand_row(r) for r in rows]


def demand_items(demand_id, path=None):
    c = _conn(path)
    rows = c.execute("SELECT * FROM demand_items WHERE demand_id=? ORDER BY line_no",
                     (demand_id,)).fetchall()
    c.close()
    return [dict(r) for r in rows]


def set_demand_status(demand_id, status, path=None):
    c = _conn(path)
    c.execute("UPDATE demands SET status=? WHERE id=?", (status, demand_id))
    c.close()


def enqueue(kind, src, matter="", code="", origin=None, amount=None,
            payload=None, qid=None, status="new", dedupe_key=None, path=None,
            batch=""):
    """入队。去重键 = dedupe_key（原名+内容 hash）；同键或同 src 不会产生第二条。

    返回 (id, 是否新建)。
    """
    c = _conn(path)
    qid = qid or uuid.uuid4().hex[:16]
    ts = now()
    try:
        c.execute(
            "INSERT INTO queue(id,kind,matter,code,src,origin,amount,status,payload,dedupe_key,"
            "batch,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (qid, kind, matter, code, str(src), origin, amount, status,
             json.dumps(payload, ensure_ascii=False) if payload else None, dedupe_key,
             batch, ts, ts))
        c.execute("INSERT INTO events(qid,ts,actor,action,from_status,to_status,note)"
                  " VALUES(?,?,?,?,?,?,?)", (qid, ts, "system", "enqueue", None, status, kind))
        return qid, True
    except sqlite3.IntegrityError:
        r = None
        if dedupe_key:
            r = c.execute("SELECT id FROM queue WHERE dedupe_key=?", (dedupe_key,)).fetchone()
        if not r:
            r = c.execute("SELECT id FROM queue WHERE src=?", (str(src),)).fetchone()
        return (r["id"] if r else None), False
    finally:
        c.close()


def by_dedupe(dedupe_key, path=None):
    """按去重键查已入队记录（用于投料口判重）。"""
    c = _conn(path)
    r = c.execute("SELECT * FROM queue WHERE dedupe_key=?", (dedupe_key,)).fetchone()
    c.close()
    return _row(r)


def get(qid, path=None):
    c = _conn(path)
    r = c.execute("SELECT * FROM queue WHERE id=?", (qid,)).fetchone()
    c.close()
    return _row(r)


def list_tasks(status=None, kind=None, limit=100, path=None):
    sql, args = "SELECT * FROM queue WHERE 1=1", []
    if status:
        sql += " AND status=?"
        args.append(status)
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    sql += " ORDER BY created_at LIMIT ?"
    args.append(limit)
    c = _conn(path)
    rows = c.execute(sql, args).fetchall()
    c.close()
    return [_row(r) for r in rows]


def claim(kind=None, owner="agent", ttl=900, path=None):
    """抢一条待处理任务（queued 优先，其次 new）。租约到期可被重抢。"""
    c = _conn(path)
    ts = now()
    until = (dt.datetime.now() + dt.timedelta(seconds=ttl)).strftime("%Y-%m-%d %H:%M:%S")
    try:
        c.execute("BEGIN IMMEDIATE")
        sql = ("SELECT * FROM queue WHERE status IN ('queued','new')"
               " AND (lease_until IS NULL OR lease_until < ?)")
        args = [ts]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        sql += " ORDER BY CASE status WHEN 'queued' THEN 0 ELSE 1 END, created_at LIMIT 1"
        r = c.execute(sql, args).fetchone()
        if not r:
            c.execute("COMMIT")
            return None
        c.execute("UPDATE queue SET owner=?, lease_until=?, updated_at=? WHERE id=?",
                  (owner, until, ts, r["id"]))
        c.execute("INSERT INTO events(qid,ts,actor,action,from_status,to_status,note)"
                  " VALUES(?,?,?,?,?,?,?)",
                  (r["id"], ts, owner, "claim", r["status"], r["status"], f"租约至 {until}"))
        c.execute("COMMIT")
        return _row(r)
    except Exception:
        c.execute("ROLLBACK")
        raise
    finally:
        c.close()


def touch(qid, payload=None, note="", actor="system", path=None):
    """只更新 payload 并留一条事件，不改变状态（如回读 OA 状态）。"""
    c = _conn(path)
    cur = c.execute("SELECT payload, status FROM queue WHERE id=?", (qid,)).fetchone()
    if cur is None:
        c.close()
        return False
    data = {}
    if cur["payload"]:
        try:
            data = json.loads(cur["payload"])
        except (ValueError, TypeError):
            data = {}
    data.update(payload or {})
    ts = now()
    c.execute("UPDATE queue SET payload=?, updated_at=? WHERE id=?",
              (json.dumps(data, ensure_ascii=False), ts, qid))
    c.execute("INSERT INTO events(qid,ts,actor,action,from_status,to_status,note)"
              " VALUES(?,?,?,?,?,?,?)", (qid, ts, actor, "touch", cur["status"], cur["status"], note))
    c.close()
    return True


def transition(qid, to_status, actor="system", note="", path=None, **fields):
    """改状态（校验状态机），可顺带更新 matter/code/amount/payload 等列。"""
    c = _conn(path)
    ts = now()
    r = c.execute("SELECT status FROM queue WHERE id=?", (qid,)).fetchone()
    if not r:
        c.close()
        raise KeyError(f"任务不存在：{qid}")
    frm = r["status"]
    if to_status != frm and to_status not in FLOW.get(frm, set()):
        c.close()
        raise ValueError(f"非法状态迁移：{frm} → {to_status}")
    sets, args = ["status=?", "updated_at=?", "lease_until=NULL"], [to_status, ts]
    for k in ("matter", "code", "amount", "owner", "last_err"):
        if k in fields:
            sets.append(f"{k}=?")
            args.append(fields[k])
    if "payload" in fields:
        sets.append("payload=?")
        args.append(json.dumps(fields["payload"], ensure_ascii=False))
    args.append(qid)
    c.execute(f"UPDATE queue SET {','.join(sets)} WHERE id=?", args)
    c.execute("INSERT INTO events(qid,ts,actor,action,from_status,to_status,note)"
              " VALUES(?,?,?,?,?,?,?)", (qid, ts, actor, "transition", frm, to_status, note))
    c.close()


def cancel(qid, note="", actor="admin", path=None):
    """作废一条任务：任何未归档状态都可取消，写事件留痕（2026-12-03）。

    为什么单独一个函数：状态机 FLOW 里没有 cancelled 这条边，但库里有 11 条
    cancelled 记录（历史手工改的）。这批「扫描件申购单」任务（kind=copy）既不会
    被 flush 捡起，OA 里的草稿也已不存在，只能作废——**不删记录**，留事件可追溯。
    """
    c = _conn(path)
    ts = now()
    r = c.execute("SELECT status FROM queue WHERE id=?", (qid,)).fetchone()
    if not r:
        c.close()
        raise KeyError(f"任务不存在：{qid}")
    frm = r["status"]
    if frm == "archived":
        c.close()
        raise ValueError("已归档的任务不能作废")
    c.execute("UPDATE queue SET status=?, updated_at=?, lease_until=NULL WHERE id=?",
              ("cancelled", ts, qid))
    c.execute("INSERT INTO events(qid,ts,actor,action,from_status,to_status,note)"
              " VALUES(?,?,?,?,?,?,?)", (qid, ts, actor, "cancel", frm, "cancelled", note))
    c.close()


def fail(qid, err, retry=True, actor="system", path=None):
    """标记失败：attempts+1；retry=True 直接回到 queued 等下次重试。"""
    c = _conn(path)
    ts = now()
    r = c.execute("SELECT status,attempts FROM queue WHERE id=?", (qid,)).fetchone()
    if not r:
        c.close()
        raise KeyError(qid)
    nxt = "queued" if retry else "failed"
    c.execute("UPDATE queue SET status=?, attempts=attempts+1, last_err=?, updated_at=?,"
              " lease_until=NULL WHERE id=?", (nxt, str(err)[:500], ts, qid))
    c.execute("INSERT INTO events(qid,ts,actor,action,from_status,to_status,note)"
              " VALUES(?,?,?,?,?,?,?)", (qid, ts, actor, "fail", r["status"], nxt, str(err)[:500]))
    c.close()
    return nxt


def attach(qid, role, path_, sha=None, bytes_=None, path=None):
    c = _conn(path)
    c.execute("INSERT OR REPLACE INTO artifacts(qid,role,path,sha,bytes,ts) VALUES(?,?,?,?,?,?)",
              (qid, role, str(path_), sha, bytes_, now()))
    c.close()


def artifacts(qid, path=None):
    c = _conn(path)
    rows = c.execute("SELECT * FROM artifacts WHERE qid=? ORDER BY role", (qid,)).fetchall()
    c.close()
    return [dict(r) for r in rows]


def events(qid, path=None):
    c = _conn(path)
    rows = c.execute("SELECT * FROM events WHERE qid=? ORDER BY id", (qid,)).fetchall()
    c.close()
    return [dict(r) for r in rows]


def stats(path=None):
    c = _conn(path)
    rows = c.execute("SELECT status, COUNT(*) n FROM queue GROUP BY status").fetchall()
    kinds = c.execute("SELECT kind, COUNT(*) n FROM queue GROUP BY kind").fetchall()
    c.close()
    return {"status": {r["status"]: r["n"] for r in rows},
            "kind": {r["kind"]: r["n"] for r in kinds}}


def _selftest():
    tmp = Path(paths.STATE) / "queue_selftest.db"
    if tmp.exists():
        tmp.unlink()
    init(tmp)
    a, na = enqueue("m06", "D:/x/a.pdf", matter="空压机", amount=8100.0,
                    payload={"inv": "2642"}, path=tmp)
    b, nb = enqueue("m06", "D:/x/a.pdf", matter="空压机", path=tmp)   # 同 path 应去重
    assert na and not nb and a == b, "去重失败"
    t = claim(owner="tester", path=tmp)
    assert t and t["id"] == a, "抢占失败"
    assert claim(owner="other", path=tmp) is None, "应无第二条可抢"
    transition(a, "parsing", path=tmp)
    transition(a, "parsed", path=tmp)
    transition(a, "queued", path=tmp)
    transition(a, "drafting", path=tmp)
    attach(a, "invoice", "D:/x/inv.pdf", path=tmp)
    transition(a, "drafted", note="reqid=123", path=tmp)
    fail(a, "模拟错误", retry=False, path=tmp)
    transition(a, "queued", path=tmp)
    transition(a, "drafting", path=tmp)
    transition(a, "drafted", path=tmp)
    transition(a, "submitted", path=tmp)
    transition(a, "archived", path=tmp)
    try:
        transition(a, "drafting", path=tmp)
        raise AssertionError("非法迁移竟然通过")
    except ValueError:
        pass
    ev = events(a, path=tmp)
    print(f"[ok] 自检通过：事件 {len(ev)} 条，产物 {len(artifacts(a, path=tmp))} 件")
    for e in ev:
        print(f"   {e['ts']} {e['action']:10s} {e['from_status'] or '-':>11s} → {e['to_status']:11s} {e['note'] or ''}")
    print("[库]", tmp)
    tmp.unlink()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--stats", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        _selftest()
    elif a.stats:
        init()
        s = stats()
        print("库:", DB_PATH)
        from oa_common import labels
        print("状态:", {labels.status(k): v for k, v in s["status"].items()} or "（空）")
        print("类型:", {labels.kind(k): v for k, v in s["kind"].items()} or "（空）")
    else:
        ap.print_help()


if __name__ == "__main__":
    main()
