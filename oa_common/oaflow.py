# -*- coding: utf-8 -*-
"""OA 流程列表读取（m08 移植的 P0，只读）。

与原 m08 的差别：原版走 bsk（Edge 扩展），这套走 ego（自成空间）。
接口按本项目的习惯重写，逻辑照搬参考区 `m08_flowtender/track.py`。

已确认的页面事实（2026-11-19 实测）：
  · `WFSearchTemp.jsp?…` 会重定向到 `WFSearchResult.jsp`；
  · 结果表在主文档里（不在 iframe），表头是「请求标题 / 当前状况 / 未操作者」；
  · 行里**没有 href**，rid 藏在 `onclick=…openFullWindowHaveBarForWFList('/workflow/request/ViewRequest.jsp?requestid=2429444…')`
    —— 只能正则从 onclick 取；
  · 一个流程会占多行（每个办理动作一行），按 rid 去重后才是件数。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common import paths  # noqa: E402
from oa_common.ego_bridge import run_task  # noqa: E402

# 视图名 -> 查询串（resourceid 占位）
VIEWS = {
    "doing": ("待办", "officalType=-1&viewScope=doing&offical=&method=all&wftypes=&complete=0&resourceid={uid}"),
    "create": ("我创建的", "officalType=-1&viewScope=doing&offical=&method=create&wftypes=&complete=0&resourceid={uid}"),
    "over": ("已办", "officalType=-1&viewScope=over&offical=&method=all&wftypes=&complete=1&resourceid={uid}"),
    # mine = 我经手的全集（办结 + 在途）：over 去掉 complete=1
    "mine": ("我经手的", "officalType=-1&viewScope=over&offical=&method=all&wftypes=&resourceid={uid}"),
}

BODY = r"""
const { task, page } = await oa.openSpace("m08列表");
await oa.login(page, ACCOUNT, PASSWORD);
await page.goto(__URL__, { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(__WAIT__);

const out = await page.evaluate(() => {
  const docs = [document];
  for (const f of document.querySelectorAll("iframe")) {
    try { docs.push(f.contentDocument); } catch (e) {}
  }
  const rows = [];
  for (const d of docs) {
    for (const t of d.querySelectorAll("table")) {
      if (!/请求标题/.test((t.querySelector("tr") || {}).innerText || "")) continue;
      for (const tr of t.querySelectorAll("tr")) {
        if (tr.querySelector("table")) continue;      // 容器行（里面还套着明细表）
        const nodes = [...tr.querySelectorAll("[onclick]")];
        let rid = "", wf = "";
        for (const n of nodes) {
          const oc = n.getAttribute("onclick") || "";
          const m = oc.match(/requestid=(\d+)/);
          if (m) {
            rid = m[1];
            const w = oc.match(/_workflowid=(\d+)/);
            if (w) wf = w[1];
            break;
          }
        }
        if (!rid) continue;
        const raw = [...tr.querySelectorAll("td")]
          .map(td => (td.innerText || "").replace(/\s+/g, " ").trim());
        const tds = raw.filter(Boolean);
        rows.push({ rid, wf, cells: raw, text: tds.join(" ｜ ").slice(0, 300) });
      }
      if (rows.length) return { rows, total: 0 };
    }
  }
  return { rows, total: 0 };
});
return out;
"""


def scan(view="doing", uid="1925", wait_ms=15000, timeout=300):
    """扫一个视图，返回 [{rid, wf, text}]（已按 rid 去重）。"""
    if view not in VIEWS:
        raise SystemExit(f"未知视图 {view!r}，可选：{'、'.join(VIEWS)}")
    qs = VIEWS[view][1].format(uid=uid)
    url = "http://oa.tus-sound.com/workflow/search/WFSearchTemp.jsp?" + qs
    body = (BODY.replace("__URL__", json.dumps(url))
                .replace("__WAIT__", str(int(wait_ms))))
    res = run_task(body, timeout=timeout)
    seen, out = set(), []
    for r in res.get("rows") or []:
        if r["rid"] in seen:
            continue
        seen.add(r["rid"])
        out.append(r)
    return out


DETAIL_BODY = r"""
const { task, page } = await oa.openSpace("m08详情");
await oa.login(page, ACCOUNT, PASSWORD);
const rid = String(__RID__);
// 打印页含完整表单 + 审批历史；它自己会调 window.print，先在新文档里换掉
await page.cdp("Page.addScriptToEvaluateOnNewDocument", { source: "window.print=function(){};" });
const url = "http://oa.tus-sound.com/workflow/request/PrintRequest.jsp?"
          + "f_weaver_belongto_userid=" + String(__UID__) + "&f_weaver_belongto_usertype=0"
          + "&requestid=" + rid + "&isprint=1&fromFlowDoc=1";
await page.goto(url, { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(__WAIT__);
const txt = await page.evaluate(() => (document.body ? document.body.innerText : "").replace(/\s+/g, " "));

// 打印页只有「已发生的动作」，当前节点在「流程状态」里（2026-11-20 补）：
// 每个节点一块「N 节点名 操作者总计:X 已提交:Y 已查看:Z 未查看:W」，提交数 < 总数的就是当前节点
await page.goto("http://oa.tus-sound.com/workflow/request/ViewRequest.jsp?requestid=" + rid,
                { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(3500);
await page.evaluate(() => {
  const el = [...document.querySelectorAll("a,span,td,li")]
             .find(e => (e.innerText || "").trim() === "流程状态");
  if (el) el.click();
});
await page.waitForTimeout(5000);
const stat = await page.evaluate(() => {
  let best = "";
  const walk = (d) => {
    let t = "";
    try { t = (d.body ? d.body.innerText : "") || ""; } catch (e) {}
    if (t.includes("操作者总计") && t.length > best.length) best = t;
    for (const f of d.querySelectorAll("iframe")) {
      try { walk(f.contentDocument); } catch (e) {}
    }
  };
  walk(document);
  return best.replace(/\s+/g, " ");
});
return { text: txt, stat: stat };
"""

MANY_BODY = r"""
const { task, page } = await oa.openSpace("m08详情批");
await oa.login(page, ACCOUNT, PASSWORD);
const RIDS = __RIDS__;
const UID = String(__UID__);
const out = {};
await page.cdp("Page.addScriptToEvaluateOnNewDocument", { source: "window.print=function(){};" });
for (const rid of RIDS) {
  try {
    const url = "http://oa.tus-sound.com/workflow/request/PrintRequest.jsp?"
              + "f_weaver_belongto_userid=" + UID + "&f_weaver_belongto_usertype=0"
              + "&requestid=" + rid + "&isprint=1&fromFlowDoc=1";
    await page.goto(url, { waitUntil: "domcontentloaded", timeout: 45000 });
    await page.waitForTimeout(__WAIT__);
    const txt = await page.evaluate(() => (document.body ? document.body.innerText : "").replace(/\s+/g, " "));
    await page.goto("http://oa.tus-sound.com/workflow/request/ViewRequest.jsp?requestid=" + rid,
                    { waitUntil: "domcontentloaded", timeout: 45000 });
    await page.waitForTimeout(3500);
    // 流程状态页偶发不渲染（iframe 慢），点一次读不到就再点一次、多等一会儿
    // （2026-12-01：读不到时接收时间会退化成「最后一次动作时刻」）
    let stat = "";
    for (let attempt = 0; attempt < 2 && !stat; attempt++) {
      await page.evaluate(() => {
        const el = [...document.querySelectorAll("a,span,td,li")]
                   .find(e => (e.innerText || "").trim() === "流程状态");
        if (el) el.click();
      });
      await page.waitForTimeout(attempt ? 6000 : 5000);
      stat = await page.evaluate(() => {
        let best = "";
        const walk = (d) => {
          let t = "";
          try { t = (d.body ? d.body.innerText : "") || ""; } catch (e) {}
          if (t.includes("操作者总计") && t.length > best.length) best = t;
          for (const f of d.querySelectorAll("iframe")) {
            try { walk(f.contentDocument); } catch (e) {}
          }
        };
        walk(document);
        return best.replace(/\s+/g, " ");
      });
    }
    out[rid] = { text: txt, stat: stat };
  } catch (e) {
    out[rid] = { text: "", stat: "", err: String(e).slice(0, 120) };
  }
}
return { texts: out };
"""

_HIST = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})\s*\[\s*([^\]]+?)\s*\]")
# 打印页每条动作形如："... 接收人： 武兴博（水务） 2026-11-30 18:07:59 [4.风控审计中心/采购部审核 / 批准]"
# 「接收人」就是该动作的下一处理人 -> 最新一条的接收人 = 当前待处理人。
# 2026-12-01 修：原正则把姓名限成 2–6 字，带部门后缀的「武兴博（水务）」（7 字）匹配不上，
# 而且匹配不到还会往后找，于是 2432049 取到「退回」那条的接收人（肖桥），把申请人显示成
# 当前待处理人。改成不限字数、只认最新一条；没有姓名就留空，不再翻旧账。
_RECV = re.compile(r"接收人：\s*(.*?)\s*(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})")


# 序号与节点名之间有空格；节点名可能带「9.」也可能纯中文（如「板块财务领导审批」）
_STAT = re.compile(r"(\d+)\s+([^\s]{2,30}?)\s+操作者总计:\s*(\d+)\s+"
                   r"已提交:\s*(\d+)\s+已查看:\s*(\d+)\s+未查看:\s*(\d+)")


def _parse_stat(txt):
    """从流程状态页找当前节点：第一个「提交数 < 总数」的节点。

    返回 (节点名, 说明)；找不到返回 ("", "")。
    """
    if not txt:
        return "", ""
    for m in _STAT.finditer(txt):
        seq, name, total, ok, seen, unseen = m.groups()
        if int(ok) < int(total):
            left = int(total) - int(ok)
            if int(seen) and not int(unseen):
                note = f"{left} 人已查看未处理"
            else:
                note = f"{left} 人待处理"
            return name.strip(), note
    return "", ""


def _parse_stat_pending(txt):
    """从流程状态页取「当前节点 + 待处理人 + 节点接收时间」。

    节点表每块形如：

        10 4.风控审计中心/采购部审核 操作者总计:2 已提交: 1 已查看: 0 未查看: 1
        操作人 操作状态 接收时间 操作时间 操作耗时
        武兴博（水务） 未查看 2026-11-30 15:33:20
        高永芳 已提交 2026-11-30 15:33:20 2026-11-30 18:07:59 2小时34分39秒

    第一个「已提交 < 总计」的块就是当前节点；块内状态为「未查看/未提交」的人即待处理人，
    其接收时间就是节点停留的起点。比打印页的「接收人」更准：同一节点多人会签时，
    打印页只会给「最后一条动作之后还剩谁」。
    """
    if not txt:
        return "", "", "", ""
    hits = list(_STAT.finditer(txt))
    for i, m in enumerate(hits):
        seq, name, total, ok, seen, unseen = m.groups()
        if int(ok) >= int(total):
            continue
        end = hits[i + 1].start() if i + 1 < len(hits) else len(txt)
        block = txt[m.end():end]
        left = int(total) - int(ok)
        note = (f"{left} 人已查看未处理" if (int(seen) and not int(unseen))
                else f"{left} 人待处理")
        pend = re.findall(
            r"([^\s]{1,20}?)\s+(?:未提交|未查看)\s+(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}:\d{2})",
            block)
        who = "、".join(x[0] for x in pend)
        recv = f"{pend[0][1]} {pend[0][2]}" if pend else ""
        return name.strip(), note, who, recv
    return "", "", "", ""


def _parse_text(txt, stat=""):
    """从打印页文本解析：最新动作、节点、提交时间、待处理人、接收时间、滞留天数。"""
    import datetime as dt
    hist = [(f"{d} {t}", n) for d, t, n in _HIST.findall(txt)]
    out = {"last_time": "", "node": "", "submit_time": "", "pending_days": None,
           "who": "", "recv": "", "history": hist}
    recv_hits = _RECV.findall(txt)
    if recv_hits:
        _who, _d, _t = recv_hits[0]          # 页面最新在前：只认第一条，不往后找
        _who = (_who or "").strip(" ，,")
        if _who and not re.fullmatch(r"[\d\-:\s]+", _who):
            out["who"] = _who
            out["recv"] = f"{_d} {_t}"
    if not hist:
        return out
    out["last_time"], out["node"] = hist[0]
    for ts, node in hist:
        if "提交" in node:
            out["submit_time"] = ts
            break
    out.setdefault("recv", out["last_time"])
    # 创建时间 = 历史最后一条（页面最新在前）。总用时从创建算起，
    # 「中途退回又提交」不会丢掉前面那段（2026-11-20 用户指出）
    # 当前节点以流程状态页为准：打印页只有「已发生动作」，
    # 比如草市那条最后动作是「8.板块负责人批准」，实际当前节点是「9.用印文整」
    _sn, _snote, _swho, _srecv = _parse_stat_pending(stat)
    # node_from_stat：当前节点是否来自「流程状态」页（可靠）。False 时 node 只是
    # 打印页最后一条已发生动作，可能远滞后于真实节点（如电磁流量计 2420568：
    # 列表页 2.1发起部门负责人，状态页没抓到、回退成发起动作 1.申请人发起人）。
    # 展示侧只在 True 时才用详情 node 覆盖列表 node。
    out["node_from_stat"] = bool(_sn)
    if _sn:
        out["node"] = _sn
        out["node_note"] = _snote
    # 状态页的待处理人优先（2026-12-01）：它按节点列操作人，多人会签时不会把
    # 「最后一个批准人之后才轮到的人」错记成上一个动作的接收人。
    if _swho:
        out["who"] = _swho
        out["recv"] = _srecv

    out["created"] = hist[-1][0]
    try:
        now = dt.datetime.now()
        t = dt.datetime.strptime(out["last_time"], "%Y-%m-%d %H:%M:%S")
        # 当前节点停留：从「节点接收时间」算，取不到才退到最后动作时间
        # （2026-12-01：同一节点多人会签时，最后动作会把时钟重置，看着像刚进来）
        _r = out.get("recv") or ""
        try:
            t_recv = dt.datetime.strptime(_r, "%Y-%m-%d %H:%M:%S") if _r else t
        except ValueError:
            t_recv = t
        out["pending_days"] = (now - t_recv).days
        c = dt.datetime.strptime(out["created"], "%Y-%m-%d %H:%M:%S")
        # 总用时 = 创建 → 最后动作（2026-11-26 修）。原来一律算到 today，
        # 注释假设「已办结的归档时刻距现在差不了几小时」，对刚办结的单成立，
        # 但老单会算出天文数字：2021-05-27 建、2021-06-22 办结的单显示 2006 天。
        # 在途单的「用时」另用 pending_days（当前节点停留），不依赖 total_days，
        # 所以这里统一改成真实流程耗时，对在途展示无影响。
        out["total_days"] = (t - c).days     # 创建→最后动作
        out["span_days"] = out["total_days"]  # 兼容旧字段名
        out["age_days"] = (now - c).days     # 单子年龄（建单到今天），备查、不用于展示
    except Exception:
        pass
    return out


CACHE_DIR = None


def _cache_dir():
    """详情缓存的旧文件目录（库为主，这里只作回退）。"""
    global CACHE_DIR
    if CACHE_DIR is None:
        CACHE_DIR = Path(paths.DATA) / "50_记录" / "缓存" / "详情"
    return CACHE_DIR


def detail_many(rids, uid="1925", wait_ms=5000, batch=15, ttl_hours=24, timeout=1200):
    """批量读详情：开一次空间循环 goto（比逐件 openSpace 省一半时间），带本地缓存。

    缓存按 rid 存 JSON，TTL 默认 24 小时；`ttl_hours=0` 强制重读。
    """
    import json as _j
    import time as _t

    cd = _cache_dir()
    out, todo = {}, []
    try:
        from oa_common import ledger_db as _ldb
    except Exception:
        _ldb = None
    for rid in rids:
        if _ldb is not None and ttl_hours:
            d0 = _ldb.load_detail(rid, max_age_hours=ttl_hours)
            if d0:
                out[rid] = d0
                continue
        f = cd / f"{rid}.json"
        if ttl_hours and f.exists() and (_t.time() - f.stat().st_mtime) < ttl_hours * 3600:
            try:
                out[rid] = _j.loads(f.read_text(encoding="utf-8"))
                continue
            except Exception:
                pass
        todo.append(str(rid))

    for i in range(0, len(todo), batch):
        chunk = todo[i:i + batch]
        body = (MANY_BODY.replace("__RIDS__", _j.dumps(chunk))
                          .replace("__UID__", _j.dumps(str(uid)))
                          .replace("__WAIT__", str(int(wait_ms))))
        res = run_task(body, timeout=timeout)
        texts = res.get("texts") or {}
        for rid in chunk:
            item = texts.get(rid) or {}
            if isinstance(item, str):
                item = {"text": item, "sum": ""}
            d = _parse_text(item.get("text") or "", item.get("stat") or "")
            m = re.search(r"(\d+)\s*未提交", str(item.get("sum") or ""))
            if m:
                d["pending_total"] = int(m.group(1))
                d["archived"] = int(m.group(1)) == 0
                if d["archived"]:                 # 归档到创建人 = 办结，不显示待办人
                    d["node"] = "归档"
                    d["who"] = ""
            out[rid] = d
            if _ldb is not None:
                try:
                    # 流程状态页没渲染出来时，打印页给的「接收时间」是最后一次动作的时刻，
                    # 不是这个人接手节点的时刻（2432049：高永芳 18:07 批准后，打印页把
                    # 18:07 记成武兴博的接收时间，状态页其实是 15:33）。同一个人就别覆盖，
                    # 保住上一轮的准确值；换人了就照新的用（2026-12-01）。
                    if not d.get("node_from_stat") and d.get("who") and d.get("recv"):
                        prev = _ldb.load_detail(rid, max_age_hours=24 * 30)
                        if prev and prev.get("recv") and prev.get("who") == d.get("who") \
                                and prev["recv"] < d["recv"]:
                            d["recv"] = prev["recv"]
                            try:
                                import datetime as _dt
                                d["pending_days"] = (_dt.datetime.now() - _dt.datetime.strptime(
                                    prev["recv"], "%Y-%m-%d %H:%M:%S")).days
                            except Exception:
                                pass
                    _ldb.save_detail(rid, d)
                except Exception:
                    pass
            try:
                (cd / f"{rid}.json").write_text(_j.dumps(d, ensure_ascii=False), encoding="utf-8")
            except Exception:
                pass
    return out


def detail(rid, uid="1925", wait_ms=8000, timeout=300):
    """单件详情（保留旧接口；内部走 detail_many 的解析）。"""
    import json as _j
    body = (DETAIL_BODY.replace("__RID__", _j.dumps(str(rid)))
                       .replace("__UID__", _j.dumps(str(uid)))
                       .replace("__WAIT__", str(int(wait_ms))))
    res = run_task(body, timeout=timeout)
    return _parse_text(res.get("text") or "", res.get("stat") or "")


def monitor(max_pages=2000, uid="1925", wait_ms=12000, timeout=7200, start_page=1):
    """扫「我经手的」全部流程（应收尽收），列表级判状态。

    **OA 是唯一真相**：不读本地队列决定状态（2026-11-19 用户纠正）。
    列表第 6 列就是当前节点——
      「归档」     → OA 流程办结，不用开详情
      含「发起人」 → 从未真正提交出去（草稿）
      其他        → 在途，需要开详情拿待处理人/滞留

    返回 [{rid, title, wf, who, time, node, state, kind}]
    """
    rows = scan_pages("mine", pages=max_pages, uid=uid, wait_ms=wait_ms,
                      timeout=timeout, start_page=start_page)
    # 待办事宜（OA「待办」视图）里的都不算在途——那些是等人工处理的，不进监控
    doing_rids = set()
    try:
        for r in scan_pages("doing", pages=6, uid=uid, wait_ms=wait_ms, timeout=300):
            doing_rids.add(r["rid"])
    except Exception:
        pass
    out, seen = [], set()
    for r in rows:
        if r["rid"] in seen:
            continue
        seen.add(r["rid"])
        c = r.get("cells") or []
        title = c[1] if len(c) > 1 else ""
        wf = c[2] if len(c) > 2 else ""
        who = c[3] if len(c) > 3 else ""
        ts = c[4] if len(c) > 4 else ""
        node = c[5] if len(c) > 5 else ""
        if node == "归档" or "归档" in node:
            st = "已办结"
        elif ("发起人" in node) or ("1.发起" in node):
            continue          # 停在发起人 = 待办/草稿，不监控（用户 2026-11-19 定）
        else:
            st = "在途"        # 含已退回的，反正都没办结
        out.append({"rid": r["rid"], "title": title, "wf": wf, "who": who,
                    "time": ts, "node": node, "state": st,
                    "kind": _kind_of(title)})
    if doing_rids:
        before = len(out)
        out = [r for r in out if r["rid"] not in doing_rids]
        print(f"  排除待办事宜 {before - len(out)} 件")
    # 只监控三类采购流程（用户 2026-11-19 定）：事项审批 / 合同会签 / 付款申请
    before = len(out)
    out = [r for r in out if r["kind"] in KINDS_MONITORED]
    if before != len(out):
        print(f"  排除非监控类型 {before - len(out)} 件")
    return link_projects(out)


def link_projects(rows):
    """给每条流程挂本地项目编号。OA 为主，本地只作注解。

    匹配要过两道验证（用户 2026-11-20 定）：
      ① **金额**：申购单与事项审批同金额，全链路金额不在这个环节变 → 不等就不是同一个项目
      ② **时间**：正常不超过 30 天；超过的由用户另行说明
    """
    from oa_common import queue_db as qdb
    import datetime as _d
    import re as _re

    by_rid = {}
    try:
        for t in qdb.list_tasks(limit=5000):
            rid = str((t.get("payload") or {}).get("requestid") or "")
            if rid:
                by_rid[rid] = t.get("code") or ""
    except Exception:
        pass

    # 项目：简称 -> (编号, 预估金额)
    # 2026-11-27 修「关联不到」：原来只扫 paths.ARCHIVE 根层（20_项目），
    # 归档后的项目在 20_项目\已完成\YYYY\架\ 与 40_归档\ 下，一律扫不到——
    # 加药间管材/运行记录本/洗眼器/7.5kw变频器等已办结流程因此永远关联不上项目。
    # 扩展为递归扫这两处，同名多候选交给下面的 _match（时间+金额）消歧。
    projs = []
    seen = set()
    roots = [Path(paths.ARCHIVE),
             Path(paths.ARCHIVE) / "已完成",
             Path(paths.DATA) / "40_归档"]
    for root in roots:
        if not root.is_dir():
            continue
        for d in root.rglob("*") if root.name in ("已完成", "40_归档") else root.iterdir():
            if not d.is_dir() or "-" not in d.name:
                continue
            if d.name in seen:
                continue
            seen.add(d.name)
            code, matter = d.name.split("-", 1)
            if not code.isdigit():
                continue
            projs.append((matter, code, _amounts_of(d)))
    projs.sort(key=lambda x: -len(x[0]))

    AMT_PATS = [_re.compile(r"金额[）)]?[:：]\s*([\d,]+(?:\.\d+)?)"),
                _re.compile(r"审核金额[:：]\s*([\d,]+(?:\.\d+)?)"),
                _re.compile(r"合同总金额[（(]小写[）)][:：]\s*([\d,]+(?:\.\d+)?)")]

    def _oa_amount(title):
        for pat in AMT_PATS:
            m = pat.search(title or "")
            if m:
                try:
                    return float(m.group(1).replace(",", ""))
                except Exception:
                    pass
        return None

    def _days_apart(r, code):
        day = (r.get("time") or "")[:10].replace("-", "")
        c = str(code or "")
        if not (len(day) == 8 and len(c) >= 8 and c[:8].isdigit()):
            return 0
        try:
            d_row = _d.date(int(day[:4]), int(day[4:6]), int(day[6:8]))
            d_code = _d.date(int(c[:4]), int(c[4:6]), int(c[6:8]))
            return abs((d_code - d_row).days)
        except Exception:
            return 0

    KEY_OF_KIND = {"事项审批": "事项审批额", "合同会签": "合同额", "付款申请": "付款额"}

    def _match(r, code, amts):
        # 中途接手（2026-11-23 用户定）：只按事项名认，不卡时间也不卡金额——
        # 这类项目流程日期远早于建档日，且分期付款时金额必然对不上（22000 合同 / 4400 首付）。
        if (amts or {}).get("_handover"):
            return True
        # ① 时间：正常 30 天内
        if _days_apart(r, code) > 30:
            return False
        # ② 金额：按流程环节取对应口径比对（±1 元），取不到的用其它口径兜底
        oa = _oa_amount(r.get("title") or "")
        if not oa:
            return True
        k = KEY_OF_KIND.get(_kind_of(r.get("title") or ""))
        cands = []
        if k and (amts or {}).get(k):
            cands.append(amts[k])
        for key in ("预估金额", "合同额", "事项审批额", "付款额"):
            v = (amts or {}).get(key)
            if v and v not in cands:
                cands.append(v)
        if not cands:
            return True
        return any(abs(v - oa) <= 1 for v in cands)

    def _strength(r, code, amts):
        """候选强弱：2=金额精确相符 / 1=项目没有金额可比 / 0=金额不符。

        2026-12-01 用户定：挂项目只看「项目名精确 + 金额精确」，**日期不再当门槛**——
        同名项目常常同一天建档（两个「轴承」都是 11-25），日期筛不掉；金额对不上则一定
        不是同一个项目。日期只在同样精确的候选之间排先后。
        金额口径按环节取：事项审批→事项审批额、合同会签→合同额、付款申请→付款额；
        该环节栏为空（项目卡常只填预估）时退到其它口径，取整误差容 1 元。
        """
        oa = _oa_amount(r.get("title") or "")
        k = KEY_OF_KIND.get(_kind_of(r.get("title") or ""))
        cands = []
        if k and (amts or {}).get(k):
            cands.append(amts[k])
        for key in ("预估金额", "合同额", "事项审批额", "付款额"):
            v = (amts or {}).get(key)
            if v and v not in cands:
                cands.append(v)
        if not oa or not cands:
            return 1
        return 2 if any(abs(v - oa) <= 1 for v in cands) else 0

    def _norm(s):
        x = _re.sub(r"[（）()\s\-—_、,，。.:：]", "", s or "")
        for suf in ("采购合同", "服务合同", "合同", "采购", "服务", "申购", "付款"):
            if x.endswith(suf) and len(x) > len(suf) + 1:
                x = x[:-len(suf)]
        return x

    def _common(a, b):
        """最长公共子串长度（事项名相关性用）。"""
        if not a or not b:
            return 0
        best = 0
        for i in range(len(a)):
            for j in range(i + best + 1, len(a) + 1):
                if a[i:j] not in b:
                    break
                best = max(best, j - i)
        return best

    def _matter_of(t):
        """从 OA 标题取事项名段：`…-肖桥-维修用品采购合同付款（…）` → 维修用品。

        2026-11-26 修：原正则 `-[^-]{2,6}-([^（(]+)` 会贪婪把「肖桥-轴承」整段
        当成事项名（归一后变「肖桥轴承」），导致短事项名（轴承 2 字）精确匹配失败、
        包含匹配又被「≥4 字」门槛挡掉，流程挂不上项目、归档后无法自动打印。
        标题里事项名固定是括号前按 `-` 切的最后一段，直接取它再剥尾缀。
        """
        head = _re.split(r"[（(]", t or "", 1)[0]
        parts = [p for p in head.split("-") if p.strip()]
        return _norm(parts[-1]) if parts else ""

    for r in rows:
        code = by_rid.get(r["rid"]) or ""
        title = r.get("title") or ""
        if not code:
            mt = _matter_of(title)
            # ① 精确：项目简称（归一剥尾缀）== OA 标题里的事项名段
            # 2026-11-26 修：同名项目（如两个「维修配件」11-03/11-25）不能取列表第一个，
            # 否则 11-25 的审批会挂到 11-03 项目、归档打印放错夹。先按时间+金额(_match)
            # 筛，再按项目编号日期与流程日期最接近者定夺。
            hits = [(matter, c, amts) for matter, c, amts in projs
                    if matter and mt and _norm(matter) == mt]
            if len(hits) == 1:
                code = hits[0][1]
            elif len(hits) > 1:
                # 同名多个：只认金额精确相符的；都对不上就留空（宁可不打，不挂错项目）
                pool = [(c, _strength(r, c, amts)) for _m, c, amts in hits]
                exact = [x for x in pool if x[1] == 2]
                if exact:
                    exact.sort(key=lambda x: (_days_apart(r, x[0]), str(x[0])))
                    code = exact[0][0]
            # ② 金额：按流程类型取口径（事项审批比审批额、会签比合同额、付款比付款额）
            if not code:
                oa = _oa_amount(title)
                if oa:
                    k = KEY_OF_KIND.get(_kind_of(title))
                    cands = []
                    for matter, c, amts in projs:
                        if not (amts or {}).get("_handover"):
                            continue
                        # 2026-11-27 修误关联：原「只看金额、不看事项名」把
                        # 「流量计检定校准 8000」挂到「厌氧区推流器桨叶（中途接手 8000）」。
                        # 金额相同只是必要非充分条件——还要求事项名有实质重叠
                        # （≥2 字共同子串），否则不同采购撞金额就会挂错项目。
                        nm = _norm(matter)
                        if mt and nm and not (mt in nm or nm in mt or _common(mt, nm) >= 2):
                            continue
                        vals = []
                        if k and isinstance((amts or {}).get(k), (int, float)):
                            vals.append(amts[k])
                        for kk in ("合同额", "付款额"):
                            v = (amts or {}).get(kk)
                            if isinstance(v, (int, float)) and v not in vals:
                                vals.append(v)
                        if any(abs(v - oa) <= 1 for v in vals):
                            cands.append(c)
                    if len(cands) == 1:
                        code = cands[0]
            # ③ 包含：简称至少 4 字才参与，且要过 _match（时间/金额）
            if not code:
                for matter, c, amts in projs:
                    if len(_norm(matter)) >= 4 and _norm(matter) in _norm(title) and _match(r, c, amts):
                        code = c
                        break
        r["code"] = code
    return rows


def duration_days(d, state=None):
    """总用时（天）：创建 → 最后动作（已办结）或今天（在途）。

    2026-11-26：统一两处展示口径。之前 gen_flow_html 用 pending_days（当前节点
    停留）、watch_flows 用 total_days，且库里 total_days 是老算法（now-created），
    老单显示 2006 天。这里现算，不信任库里存的派生值。

    d: 详情 dict（created / last_time 必备）；state: '已办结' 则算到最后动作。
    返回 int 或 None（时间缺失时）。
    """
    import datetime as dt
    if not d:
        return None
    c = d.get("created") or ""
    end = d.get("last_time") or ""
    if state == "已办结" and not end:
        end = d.get("submit_time") or ""
    if not end:
        end = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    try:
        a = dt.datetime.strptime(c, "%Y-%m-%d %H:%M:%S")
        b = dt.datetime.strptime(end, "%Y-%m-%d %H:%M:%S")
        return max(0, (b - a).days)
    except (ValueError, TypeError):
        return None


def link_and_persist(rows):
    """关联项目 + 落库，供「生产者」路径（巡检）调用。

    2026-11-26：流程监控有两个生成入口——巡检 watch_flows（扫 OA 增量、生产数据）
    与 gen_flow_html（读库、纯消费展示）。两者都必须做项目关联，但只有生产者需要
    把关联结果写回库，否则下一轮巡检又从库读到空 code、把关联冲掉。
    这里把「关联 + 入库」收成一个函数，巡检只调它，不再自己拼两步——避免漏掉
    link_projects 或漏掉 save_flows。消费者（gen_flow_html）只调 link_projects。
    """
    rows = link_projects(rows)
    from oa_common import ledger_db
    ledger_db.save_flows(rows)
    return rows


def _amounts_of(proj_dir):
    """项目卡各口径金额（元）：预估 / 事项审批 / 合同 / 发票 / 付款。

    为什么要分口径（2026-11-23）：原来只比「预估金额」，合同会签标题里的
    合同额天然比审批额低（8000 → 5800），一比就不等，项目永远关联不上，
    连带归档时不入打印队列。
    """
    card = Path(proj_dir) / "_项目卡.md"
    if not card.exists():
        return {}
    import re as _re
    txt = card.read_text(encoding="utf-8")
    out = {}
    # 中途接手的项目，流程日期天然远早于建档日期，时间验证要放宽（2026-11-23）
    out["_handover"] = ("中途接手" in txt) or ("半路接手" in txt)
    for key in ("预估金额", "事项审批额", "合同额", "发票额", "付款额"):
        m = _re.search(r"\|\s*" + key + r"\s*\|\s*([\d,.]+)", txt)
        if m:
            try:
                out[key] = float(m.group(1).replace(",", ""))
            except Exception:
                pass
    # 项目夹文件名补金额（2026-11-27 用户建议「用项目名+金额全面对比」）：
    # 项目卡金额常空（中途接手/发票金额未回填），但 08 夹的发票/回单/入库单
    # 文件名里带「金额：X」。这些也是该项目的真实金额口径，纳入比对。
    # 归入「发票额」键——_match 会把它与 OA 流程金额比对。
    if not out.get("发票额"):
        pat = _re.compile(r"金额[：:]\s*([\d,]+(?:\.\d+)?)")
        for f in Path(proj_dir).rglob("*"):
            if not f.is_file():
                continue
            m = pat.search(f.name)
            if m:
                try:
                    v = float(m.group(1).replace(",", ""))
                    if v > 0:
                        out["发票额"] = v
                        break
                except ValueError:
                    pass
    return out


def _est_of(proj_dir):
    """项目卡里的预估金额；没填就取合同额。"""
    card = Path(proj_dir) / "_项目卡.md"
    if not card.exists():
        return None
    import re as _re
    lines = card.read_text(encoding="utf-8").splitlines()
    for key in ("预估金额", "合同额"):
        for line in lines:
            if key in line:
                m = _re.search(r"\|\s*([\d,.]+)\s*\|?\s*$", line)
                if m:
                    try:
                        return float(m.group(1).replace(",", ""))
                    except Exception:
                        pass
                break
    return None


def _kind_of(title):
    for pre, lab in (("070801", "事项审批"), ("070302", "合同会签"),
                     ("071501", "付款申请"), ("070507", "印章证照使用"),
                     ("071511", "资金日报"), ("011030", "员工交接")):
        if pre in title:
            return lab
    return "其他"


def watch(view="mine", limit=20, wait_ms=8000):
    """在途监控：列表 + 逐件详情（节点/待处理/滞留天数）。"""
    rows = scan(view)
    rows = rows[:limit]
    out = []
    for r in rows:
        d = detail(r["rid"], wait_ms=wait_ms)
        out.append({**r, **d})
    return out


PAGED_BODY = r"""
const { task, page } = await oa.openSpace("m08列表分页");
await oa.login(page, ACCOUNT, PASSWORD);
await page.goto(__URL__, { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(__WAIT__);

const grab = () => {
  const docs = [document];
  for (const f of document.querySelectorAll("iframe")) {
    try { docs.push(f.contentDocument); } catch (e) {}
  }
  const rows = [];
  for (const d of docs) {
    for (const t of d.querySelectorAll("table")) {
      if (!/请求标题/.test((t.querySelector("tr") || {}).innerText || "")) continue;
      for (const tr of t.querySelectorAll("tr")) {
        if (tr.querySelector("table")) continue;
        const nodes = [...tr.querySelectorAll("[onclick]")];
        let rid = "", wf = "";
        for (const n of nodes) {
          const oc = n.getAttribute("onclick") || "";
          const m = oc.match(/requestid=(\d+)/);
          if (m) {
            rid = m[1];
            const w = oc.match(/_workflowid=(\d+)/);
            if (w) wf = w[1];
            break;
          }
        }
        if (!rid) continue;
        const raw = [...tr.querySelectorAll("td")]
          .map(td => (td.innerText || "").replace(/\s+/g, " ").trim());
        const tds = raw.filter(Boolean);
        rows.push({ rid, wf, cells: raw, text: tds.join(" ｜ ").slice(0, 300) });
      }
      if (rows.length) return rows;
    }
  }
  return rows;
};

const all = [];
let prevSig = "";
if (__START__ > 1) {                       // 从中间页开始时，先跳过去
  await page.evaluate((n) => {
    try { const k = Object.keys(XTableHandler.all)[0]; XTableHandler.all[k].goPage(n); } catch (e) {}
  }, __START__);
  await page.waitForTimeout(4500);
}
for (let p = __START__; p < __START__ + __PAGES__; p++) {
  if (p > __START__) {
    const ok = await page.evaluate((n) => {
      try {
        const k = Object.keys(XTableHandler.all)[0];
        XTableHandler.all[k].goPage(n);
        return true;
      } catch (e) { return false; }
    }, p);
    if (!ok) break;
    await page.waitForTimeout(4000);
  }
  const rows = await page.evaluate(grab);
  const sig = rows.map(r => r.rid).join(",");
  if (sig === prevSig) break;          // 翻页没动（到末页或控件失灵）
  prevSig = sig;
  all.push(...rows);
}
return { rows: all, pages: Math.ceil(__PAGES__) };
"""


def scan_pages(view="over", pages=3, uid="1925", wait_ms=15000, timeout=600, start_page=1):
    """扫多页列表（分页用 XTableHandler.all[nid].goPage），返回去重后的行。"""
    if view not in VIEWS:
        raise SystemExit(f"未知视图 {view!r}，可选：{'、'.join(VIEWS)}")
    qs = VIEWS[view][1].format(uid=uid)
    url = "http://oa.tus-sound.com/workflow/search/WFSearchTemp.jsp?" + qs
    body = (PAGED_BODY.replace("__URL__", json.dumps(url))
                      .replace("__WAIT__", str(int(wait_ms)))
                      .replace("__PAGES__", str(int(pages)))
                      .replace("__START__", str(int(start_page))))
    res = run_task(body, timeout=timeout)
    seen, out = set(), []
    for r in res.get("rows") or []:
        if r["rid"] in seen:
            continue
        seen.add(r["rid"])
        out.append(r)
    return out


RANGE_BODY = r"""
const { task, page } = await oa.openSpace("m08日期筛选");
await oa.login(page, ACCOUNT, PASSWORD);
await page.goto(__URL__, { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(__WAIT__);

// 按「办理日期」筛（已办列表的日期口径）：select=6 表示指定范围
const set = await page.evaluate(([f, t]) => {
  try {
    const d = document;
    const sel = d.querySelector("[name=operatedateselect]");
    if (!sel) return "no-field";
    sel.value = "6";
    d.querySelector("[name=operatedatefrom]").value = f;
    d.querySelector("[name=operatedateto]").value = t;
    OnSearch();
    return "ok";
  } catch (e) { return String(e).slice(0, 80); }
});
await page.waitForTimeout(13000);

const grab = () => {
  const docs = [document];
  for (const f of document.querySelectorAll("iframe")) {
    try { docs.push(f.contentDocument); } catch (e) {}
  }
  const rows = [];
  let total = "";
  for (const d of docs) {
    const txt = (d.body ? d.body.innerText : "").replace(/\s+/g, " ");
    const m = txt.match(/共\s*(\d+)\s*[条个]/);
    if (m && !total) total = m[1];
    for (const t of d.querySelectorAll("table")) {
      if (!/请求标题/.test((t.querySelector("tr") || {}).innerText || "")) continue;
      for (const tr of t.querySelectorAll("tr")) {
        if (tr.querySelector("table")) continue;
        const nodes = [...tr.querySelectorAll("[onclick]")];
        let rid = "";
        for (const n of nodes) {
          const oc = n.getAttribute("onclick") || "";
          const mm = oc.match(/requestid=(\d+)/);
          if (mm) { rid = mm[1]; break; }
        }
        if (!rid) continue;
        const tds = [...tr.querySelectorAll("td")]
          .map(td => (td.innerText || "").replace(/\s+/g, " ").trim())
          .filter(Boolean);
        rows.push({ rid, text: tds.join(" ｜ ").slice(0, 300) });
      }
      if (rows.length) return { rows, total };
    }
  }
  return { rows, total };
};

const all = [];
let pagetotal = "";
let prev = "";
for (let p = 1; p <= __PAGES__; p++) {
  if (p > 1) {
    const ok = await page.evaluate((n) => {
      try { const k = Object.keys(XTableHandler.all)[0]; XTableHandler.all[k].goPage(n); return true; }
      catch (e) { return false; }
    }, p);
    if (!ok) break;
    await page.waitForTimeout(4000);
  }
  const r = await page.evaluate(grab);
  if (!pagetotal) pagetotal = r.total || "";
  const sig = r.rows.map(x => x.rid).join(",");
  if (sig === prev || !r.rows.length) break;
  prev = sig;
  all.push(...r.rows);
}
return { rows: all, total: pagetotal };
"""


def scan_range(view="over", date_from="2026-01-01", date_to="2026-12-31",
               pages=60, uid="1925", wait_ms=12000, timeout=900):
    """按办理日期区间扫列表（服务端筛，不靠翻到某页才停）。"""
    if view not in VIEWS:
        raise SystemExit(f"未知视图 {view!r}")
    qs = VIEWS[view][1].format(uid=uid)
    url = "http://oa.tus-sound.com/workflow/search/WFSearchTemp.jsp?" + qs
    body = (RANGE_BODY.replace("__URL__", json.dumps(url))
                      .replace("__WAIT__", str(int(wait_ms)))
                      .replace("__PAGES__", str(int(pages)))
                      .replace("([f, t]) =>", "() =>"))
    body = body.replace('value = f;', 'value = ' + json.dumps(date_from) + ';')
    body = body.replace('value = t;', 'value = ' + json.dumps(date_to) + ';')
    res = run_task(body, timeout=timeout)
    seen, out = set(), []
    for r in res.get("rows") or []:
        if r["rid"] in seen:
            continue
        seen.add(r["rid"])
        out.append(r)
    return out, res.get("total") or ""


# 标题前缀 -> 业务类型
KIND_BY_PREFIX = [
    ("070801", "事项审批"), ("070302", "合同会签"), ("071501", "付款申请"),
    ("070507", "印章使用"), ("070801", "事项审批"),
]


def summarize(rows):
    """按类型 / 月份归纳一批流程行（不需要开详情，纯列表统计）。"""
    import re
    from collections import Counter

    kind, month = Counter(), Counter()
    for r in rows:
        t = r.get("text") or ""
        name = "其他"
        for prefix, label in KIND_BY_PREFIX:
            if prefix in t or label in t:
                name = label
                break
        kind[name] += 1
        m = re.search(r"(20\d{2})-(\d{2})-\d{2}", t)
        month[f"{m.group(1)}-{m.group(2)}" if m else "未知"] += 1
    return {"total": len(rows), "kind": dict(kind), "month": dict(sorted(month.items(), reverse=True))}


# 标题前缀 -> 业务类型
KINDS_MONITORED = ("事项审批", "合同会签", "付款申请")   # 只监控这三类
KIND_BY_PREFIX = [("070801", "事项审批"), ("070302", "合同会签"),
                  ("071501", "付款申请"), ("070507", "印章使用")]


def summarize(rows):
    """按类型 / 月份归纳一批流程行（纯列表统计，不开详情）。"""
    import re
    from collections import Counter

    kind, month = Counter(), Counter()
    for r in rows:
        t = r.get("text") or ""
        name = "其他"
        for prefix, label in KIND_BY_PREFIX:
            if prefix in t or label in t:
                name = label
                break
        kind[name] += 1
        m = re.search(r"(20\d{2})-(\d{2})-\d{2}", t)
        month[f"{m.group(1)}-{m.group(2)}" if m else "未知"] += 1
    return {"total": len(rows), "kind": dict(kind),
            "month": dict(sorted(month.items(), reverse=True))}


def track_mine():
    """跟踪我们自己发起、已进 OA 的单（队列里 submitted / drafted）。

    与 `watch()` 的区别：那个跟的是 OA 里的待办/已办列表，这个跟的是**我们建的**单，
    用于回答「我发起的事项审批/合同/付款走到哪了」。
    """
    from oa_common import queue_db as qdb

    tasks = [t for t in qdb.list_tasks(limit=5000)
             if t.get("status") in ("submitted", "drafted")
             and (t.get("payload") or {}).get("requestid")]
    out = []
    for t in tasks:
        rid = str((t.get("payload") or {})["requestid"])
        d = detail(rid)
        out.append({"code": t.get("code"), "matter": t.get("matter"), "kind": t.get("kind"),
                    "rid": rid, "queue_status": t.get("status"), **d})
    return out


if __name__ == "__main__":
    args = [x for x in sys.argv[1:] if not x.startswith("-")]
    v = args[0] if args else "doing"
    if "--range" in sys.argv:
        year = "2026"
        for i, a in enumerate(sys.argv):
            if a == "--range" and i + 1 < len(sys.argv):
                year = sys.argv[i + 1]
        pages = 40
        for i, a in enumerate(sys.argv):
            if a == "--pages" and i + 1 < len(sys.argv):
                pages = int(sys.argv[i + 1])
        rows, total = scan_range(v, f"{year}-01-01", f"{year}-12-31", pages=pages)
        s = summarize(rows)
        print(f"{VIEWS[v][0]} {year} 年：扫到 {len(rows)} 件（服务端报共 {total}）")
        print("  按类型：" + "、".join(f"{k} {n}" for k, n in s["kind"].items()))
        print("  按月份：" + "、".join(f"{k} {n}" for k, n in s["month"].items()))
        import json as _j
        out = __import__("pathlib").Path(__file__).resolve().parents[2] / "50_记录" / "缓存" / f"已办{year}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(_j.dumps(rows, ensure_ascii=False), encoding="utf-8")
        print(f"  明细缓存：{out}")
        sys.exit(0)
    if "--summary" in sys.argv:
        pages = 3
        for i, a in enumerate(sys.argv):
            if a == "--pages" and i + 1 < len(sys.argv):
                pages = int(sys.argv[i + 1])
        rows = scan_pages(v, pages=pages)
        s = summarize(rows)
        print(f"{VIEWS[v][0]} 归纳：共 {s['total']} 件（扫 {pages} 页）")
        print("  按类型：" + "、".join(f"{k} {n}" for k, n in s["kind"].items()))
        print("  按月份：" + "、".join(f"{k} {n}" for k, n in s["month"].items()))
        sys.exit(0)
    if "--track-mine" in sys.argv:
        rows = track_mine()
        print(f"我发起的流程：{len(rows)} 件")
        for r in rows:
            pd = r.get("pending_days")
            print(f"  {r['rid']:9} {str(pd) if pd is not None else '?':>4}天  "
                  f"{(r.get('node') or '—')[:22]:24} {r.get('code') or ''} {r.get('matter') or ''}")
        sys.exit(0)
    if "--watch" in sys.argv:
        limit = 20
        for i, a in enumerate(sys.argv):
            if a == "--limit" and i + 1 < len(sys.argv):
                limit = int(sys.argv[i + 1])
        rows = watch(v, limit=limit)
        print(f"{VIEWS[v][0]} 在途：{len(rows)} 件")
        for r in rows:
            pd = r.get("pending_days")
            print(f"  {r['rid']:9} {str(pd) if pd is not None else '?':>4}天  "
                  f"{(r.get('node') or '—')[:20]:22} {(r.get('text') or '')[:40]}")
    else:
        rows = scan(v)
        print(f"{VIEWS[v][0]}：{len(rows)} 件")
        for r in rows[:8]:
            print(f"  {r['rid']:10} {r['text'][:110]}")

