# -*- coding: utf-8 -*-
"""从 OA 回读流程状态，写回 queue.db（2026-11-12 · P2.4-2）。

为什么要有它：本系统只负责"存草稿"，提交是人点的。所以 OA 里批到哪一步，
本地根本不知道——只能开浏览器去看一眼。做法是**批量刷新**（用户 2026-11-12 定）：
平时跑一次，把在办单号的状态读回来；归档时直接用本地缓存，不怕 OA 连不上。

用法：
    python oa.py sync                 # 刷新所有在办（drafted/submitted）的 m02/m05/m06
    python oa.py sync --kind m06      # 只刷付款
    python oa.py sync --dry           # 只读不写
    python oa.py sync --requestid 2427399   # 单号体检（不依赖队列）

写回的字段：payload.oa_status（中文）、payload.oa_status_at（日期）。
读不到就**不写**，保持空，由归档卡片标注"未回读"，绝不猜。
"""
import argparse
import datetime
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from oa_common import queue_db as qdb  # noqa: E402
from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const { task, page } = await oa.openSpace("OA-状态回读");
await oa.login(page, ACCOUNT, PASSWORD);
const out = [];
for (const rid of __RIDS__) {
  try {
    await page.goto(oa.viewRequestUrl(rid), { waitUntil: "domcontentloaded", timeout: 45000 });
    await page.waitForTimeout(4200);
    const base = await page.evaluate(() => {
      const bar = (document.body.innerText || "").split("\n").slice(0, 2).join(" ").replace(/\s+/g, " ");
      const hasSave = !!Array.from(document.querySelectorAll("a,input,button"))
        .find(x => (x.innerText || x.value || "").trim() === "保存");
      return { bar: bar.slice(0, 140), hasSave };
    });
    // 切「流程状态」tab 读审批统计 —— 判态只认这里，不看顶栏有没有「出口」
    // （2026-11-17：顶栏的「出口1」是节点名，每张查看页都有，据此判归档会全部误判）
    let stat = {};
    const clicked = await page.evaluate(() => {
      const a = [...document.querySelectorAll("a")].find(
        x => (x.getAttribute("onclick") || "").includes("changeTabToWf('WfLog'"));
      if (a) { a.click(); return true; }
      return false;
    });
    if (clicked) {
      await page.waitForTimeout(5000);
      stat = await page.evaluate(() => {
        const f = document.getElementById("statiframe");
        let txt = "";
        try { txt = f && f.contentDocument && f.contentDocument.body ? f.contentDocument.body.innerText : ""; } catch (e) {}
        txt = (txt || "").replace(/\s+/g, " ");
        const num = (label) => {
          const m = txt.match(new RegExp("(\\d+)\\s*" + label));
          return m ? parseInt(m[1], 10) : null;
        };
        const nm = txt.match(/按节点过滤\s*([^按]{0,80})/);
        return {
          wf_total: num("总人次"), wf_submitted: num("已提交"),
          wf_unsubmitted: num("未提交"), wf_viewed: num("已查看"), wf_unviewed: num("未查看"),
          wf_nodes: nm ? nm[1].trim().slice(0, 80) : "",
          wf_ok: !!txt.trim(),
        };
      });
    }
    out.push({ rid, url: await page.url(), ...base, ...stat });
  } catch (e) {
    out.push({ rid, err: String(e).slice(0, 120) });
  }
}
return { out };
"""

STALE_DAYS = 3          # 超过这么多天没回读，就提醒/自动刷


# 判定优先级：退回 > 归档 > 审批中 > 已提交 > 草稿
RULES = [
    ("已退回", ("已退回", "退回", "被退回", "驳回")),
    ("已归档", ("已归档", "已办结", "归档")),
    ("审批中", ("审批中", "办理中", "流转中", "待办")),
    ("已提交", ("已提交", "提交")),
    ("草稿", ("暂存", "草稿", "未提交")),
]


def stale_tasks(days=STALE_DAYS, kinds=("m02", "m05", "m06")):
    """在办、记了 OA 单号、但状态从没回读或已过期的任务（供归档前自动刷新/状态提醒）。"""
    import datetime as _dt

    cut = (_dt.date.today() - _dt.timedelta(days=days)).isoformat()
    out = []
    for t in qdb.list_tasks(limit=2000):
        if t["kind"] not in kinds or t["status"] not in ("drafted", "submitted"):
            continue
        p = t.get("payload") if isinstance(t.get("payload"), dict) else {}
        if not p.get("requestid"):
            continue
        at = str(p.get("oa_status_at") or "")
        if not at or at < cut:
            out.append(t)
    return out


def sync(kinds=None, rids=None, tasks=None, dry=False, timeout=600, quiet=False):
    """回读 OA 状态并写回队列。返回 [(rid, 状态)]，供其它命令内嵌调用。

    kinds: 只刷这些类型；rids: 直接给单号（忽略 kinds，不写库）。
    """
    qdb.init()
    if tasks is not None:
        targets = list(tasks)
    elif rids:
        targets = [{"id": None, "kind": "-", "matter": "",
                    "payload": {"requestid": str(r).strip()}}
                   for r in rids if str(r).strip()]
    else:
        ks = list(kinds or ("m02", "m05", "m06"))
        targets = [t for t in qdb.list_tasks(limit=2000)
                   if t["kind"] in ks and t["status"] in ("drafted", "submitted")
                   and (t.get("payload") or {}).get("requestid")]
    if not targets:
        return []

    rids_ = [str((t.get("payload") or {}).get("requestid")) for t in targets
             if (t.get("payload") or {}).get("requestid")]
    if not rids_:
        return []
    if not quiet:
        print(f"回读 {len(rids_)} 个单号：" + "、".join(rids_))
    out = run_task(BODY.replace("__RIDS__", json.dumps(rids_)), timeout=timeout)

    results = []
    for item, t in zip(out.get("out") or [], targets):
        rid = item.get("rid")
        st = classify(item)
        if st == "未知":
            if not quiet:
                print(f"  [未识别] {rid}  页面打不开或不认识，保持原样")
            results.append((rid, ""))
            continue
        if not quiet:
            print(f"  [ok ] {rid}  {st}  ← {t.get('matter') or ''}")
        results.append((rid, st))
        if dry or not t.get("id"):
            continue
        p = dict(t.get("payload") or {})
        p["oa_status"] = st
        p["oa_status_at"] = datetime.date.today().isoformat()
        node = (item.get("wf_nodes") or "").strip()
        if not node:
            # 审批历史里没抓到节点时，退而取流程条第三段（`流程:处理 - 流程名 - 节点名`）
            parts = [x.strip() for x in str(item.get("bar") or "").split(" - ")]
            if len(parts) >= 3:
                node = parts[-1].split("流程表单")[0].strip()
        if node:
            p["oa_node"] = node
        if isinstance(item.get("wf_unsubmitted"), int):
            p["oa_pending"] = item["wf_unsubmitted"]   # 待处理人次
        if isinstance(item.get("wf_total"), int):
            p["oa_total"] = item["wf_total"]
        qdb.touch(t["id"], payload=p, actor="sync", note=f"OA 状态回读：{st}")
        # 队列状态跟着 OA 走（2026-11-17）：只写 oa_status 会让看板一直显示「已存草稿」，
        # 而 OA 里其实已经提交、甚至归档了。已归档 → archived，审批中/已提交 → submitted。
        want = {"已归档": "archived", "审批中": "submitted", "已提交": "submitted"}.get(st)
        cur = t.get("status")
        if want and cur in ("drafted", "submitted") and want != cur:
            try:
                qdb.transition(t["id"], want, actor="sync", note=f"OA 回读：{st}", payload=p)
                if not quiet:
                    print(f"       队列 {cur} → {want}")
            except Exception as e:
                if not quiet:
                    print(f"       [队列] 推进失败（状态仍为 {cur}）：{str(e)[:60]}")
    return results


def classify(item):
    """判态（2026-11-17 改）：以审批历史为准，不再看「顶栏有没有出口」。

    口径来自参考区 m08 工作台 README 的监控口径：
      · 有未提交人次（待处理人非空）→ 审批中
      · 未提交为 0，且节点到出口/归档 → 已归档
      · 读不到审批历史 → **未知**（不猜、不写缓存）
    「已查看」不算待处理（看了没动≠挂了待办）。

    旧判据是 `"出口" in bar`，而每张查看页顶栏都写着「流程:处理 - 流程名 - 出口1」，
    等于任何单子一打开就判“已归档”——刚提交的三份 m02 就是这么被误推进 archived 的。
    """
    if item.get("err"):
        return "未知"
    url = str(item.get("url") or "")
    bar = str(item.get("bar") or "")
    if "ManageRequestNoForm" in url or "reEdit=1" in url or item.get("hasSave"):
        return "草稿"
    unsub = item.get("wf_unsubmitted")
    if isinstance(unsub, int):
        if unsub > 0:
            return "审批中"
        if any(k in bar for k in ("出口", "归档", "办结")):
            return "已归档"
        return "审批中"
    return "未知"


def main():
    ap = argparse.ArgumentParser(description="从 OA 回读流程状态并写回队列")
    ap.add_argument("--kind", default="m02,m05,m06", help="只刷这些类型，逗号分隔")
    ap.add_argument("--dry", action="store_true", help="只读不写")
    ap.add_argument("--requestid", help="单号体检（逗号分隔），不依赖队列、不写库")
    ap.add_argument("--only-stale", action="store_true",
                    help="只刷超过 %d 天没回读的" % STALE_DAYS)
    ap.add_argument("--timeout", type=int, default=600)
    a = ap.parse_args()

    if a.requestid:
        rids = [x.strip() for x in a.requestid.split(",") if x.strip()]
        sync(rids=rids, dry=True, timeout=a.timeout)
        print("（单号体检，未写库）")
        return 0

    kinds = [x.strip() for x in a.kind.split(",") if x.strip()]
    if a.only_stale:
        todo = stale_tasks(kinds=tuple(kinds))
        if not todo:
            print(f"没有超过 {STALE_DAYS} 天未回读的任务")
            return 0
        res = sync(rids=[str((t.get("payload") or {})["requestid"]) for t in todo],
                   dry=True, timeout=a.timeout)
        if not a.dry:                      # 体检结果写回对应任务
            for t, (rid, st) in zip(todo, res):
                if not st:
                    continue
                p = dict(t.get("payload") or {})
                p["oa_status"] = st
                p["oa_status_at"] = datetime.date.today().isoformat()
                qdb.touch(t["id"], payload=p, actor="sync", note=f"OA 状态回读：{st}")
        ok = sum(1 for _, st in res if st)
        print(("（--dry 未写库）" if a.dry else "") + f"完成：识别 {ok}/{len(res)} 条")
        return 0

    res = sync(kinds=kinds, dry=a.dry, timeout=a.timeout)
    if not res:
        print("没有需要回读的任务（只处理 drafted/submitted 且记了 OA 单号的）")
        return 0
    ok = sum(1 for _, st in res if st)
    print(f"完成：识别 {ok}/{len(res)} 条" + ("（--dry 未写库）" if a.dry else ""))


if __name__ == "__main__":
    sys.exit(main())
