# -*- coding: utf-8 -*-
"""流程监控自净：核验库里「草稿未提交」单在 OA 是否仍存在，已删的清出库。

背景（2026-11-26 用户提）：OA 表单里删掉的草稿，流程监控仍继续显示
（2432696 潜污泵叶轮等）。根因：库「流程」表的草稿态是早期从 create 视图
混进来的，`monitor()` 跳过发起人节点、全量扫不会清它们，于是删除后残留。

原理：复用 `oa_delete_draft.ALIVE` 判据——打开 viewRequestUrl，删除后页面
显示「该流程已经被删除」、没有 requestname 输入框 → alive=False。
每次生成流程监控前跑一遍，库就跟着 OA 自净，不再靠人工记着清。

用法：
    python tools/verify_drafts.py            # 核验全部草稿，已删的清库
    python tools/verify_drafts.py --dry-run  # 只报不改（先看会清哪些）
    python tools/verify_drafts.py --days 7   # 只核验最近 7 天的草稿
"""
from __future__ import annotations

import argparse
import datetime as dt
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common import paths  # noqa: E402
from oa_common.ego_bridge import run_task  # noqa: E402

ALIVE = """
const { task, page } = await oa.openSpace("核验草稿 __RID__");
await oa.login(page, ACCOUNT, PASSWORD);
await page.goto(oa.viewRequestUrl("__RID__"));
await page.waitForTimeout(6000);
return await page.evaluate(() => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const fr of d.querySelectorAll("iframe")) { try { walk(fr.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) {
    const e = d.querySelector('input[name="requestname"]');
    if (e && e.value) return true;
  }
  return false;
});
"""


def db_path():
    return Path(paths.DATA) / "50_记录" / "数据库" / "台账.db"


def list_drafts(days=None):
    c = sqlite3.connect(str(db_path()))
    c.row_factory = sqlite3.Row
    rows = c.execute("select rid, 时间, title from 流程 where state='草稿未提交' order by 时间 desc").fetchall()
    c.close()
    out = []
    for r in rows:
        if days is not None:
            try:
                d = dt.datetime.strptime((r["时间"] or "")[:10], "%Y-%m-%d").date()
                if (dt.date.today() - d).days > days:
                    continue
            except ValueError:
                continue
        out.append(dict(r))
    return out


def alive(rid):
    """OA 里该单是否仍存在。网络/渲染异常返回 None（不据此删库）。"""
    try:
        return bool(run_task(ALIVE.replace("__RID__", str(rid)), timeout=240))
    except Exception:
        return None


def purge(rids):
    """从流程/快照/详情三表删掉这些 rid。"""
    c = sqlite3.connect(str(db_path()))
    for rid in rids:
        for t in ("流程", "快照", "详情"):
            c.execute(f"delete from {t} where rid=?", (str(rid),))
    c.commit()
    c.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, help="只核验最近 N 天的草稿")
    a = ap.parse_args()

    drafts = list_drafts(a.days)
    if not drafts:
        print("库里没有待核验的草稿")
        return 0
    print(f"核验 {len(drafts)} 个草稿在 OA 的真实状态…")
    dead, kept, err = [], [], []
    for d in drafts:
        st = alive(d["rid"])
        tag = str(d["title"] or "")[:40]
        if st is False:
            dead.append(d["rid"])
            print(f"  [已删] {d['rid']} {tag}")
        elif st is True:
            kept.append(d["rid"])
            print(f"  [仍在] {d['rid']} {tag}")
        else:
            err.append(d["rid"])
            print(f"  [跳过] {d['rid']} 核验失败（网络/渲染），保留")
    if dead and not a.dry_run:
        purge(dead)
        print(f"[自净] 已从库清除 {len(dead)} 个已删除草稿：{', '.join(dead)}")
    elif dead:
        print(f"[dry-run] 将清除 {len(dead)} 个：{', '.join(dead)}")
    print(f"结果：清除 {len(dead)}｜保留 {len(kept)}｜跳过 {len(err)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
