# -*- coding: utf-8 -*-
"""探针：读一张流程的「当前节点 / 待处理人 / 审批历史」。

背景：`sync_oa_status.classify` 原来靠「顶栏是否含出口」判归档，而每个查看页顶栏都有
「出口1」这样的节点名，导致刚提交的单子也被判成已归档（2026-11-17 发现）。
正确判据应看审批历史与待处理人（口径来自参考区 m08 工作台 README 的监控口径）。

用法：
    python tools/probe_flow_state.py --requestid 2429192
"""
import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const { task, page } = await oa.openSpace("m02-查看请求");
await oa.login(page, ACCOUNT, PASSWORD);
await page.goto("http://oa.tus-sound.com/workflow/request/ViewRequest.jsp?requestid=" + String(__RID__),
                { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(5000);

const info = await page.evaluate(() => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);

  // 1) 顶部流程条：找「流程:xxx - 流程名 - 节点名」
  let bar = "";
  for (const d of docs) {
    for (const el of d.querySelectorAll("td,div,span")) {
      const t = (el.innerText || "").trim();
      if (t.startsWith("流程:") && t.length < 200) { bar = t; break; }
    }
    if (bar) break;
  }

  // 2) 「流程状态 / 审批历史」入口
  const tabs = [];
  for (const d of docs) {
    for (const el of d.querySelectorAll("a,span,li,td,button")) {
      const t = (el.innerText || "").trim();
      if (!t || t.length > 14) continue;
      if (/流程状态|审批历史|流程日志|流程监控/.test(t)) {
        tabs.push({
          tag: el.tagName, text: t,
          href: String(el.getAttribute("href") || "").slice(0, 140),
          onclick: String(el.getAttribute("onclick") || "").slice(0, 160),
        });
      }
    }
  }

  // 3) iframe 清单
  const frames = [];
  for (const f of document.querySelectorAll("iframe")) {
    frames.push({ id: f.id, name: f.name, src: String(f.getAttribute("src") || "").slice(0, 120) });
  }
  return {
    url: String(location.href).slice(0, 120),
    bar,
    tabs: tabs.slice(0, 8),
    frames,
    head: document.body ? document.body.innerText.replace(/\s+/g, " ").slice(0, 260) : "",
  };
});

// 4) 点「流程状态」→ 切到 WfLog tab（onclick = changeTabToWf('WfLog',this)），读 statiframe
let hist = { clicked: false, rows: [], text: "" };
try {
  hist.clicked = await page.evaluate(() => {
    const a = [...document.querySelectorAll("a")].find(
      x => (x.getAttribute("onclick") || "").includes("changeTabToWf('WfLog'"));
    if (a) { a.click(); return true; }
    return false;
  });
  await page.waitForTimeout(6000);
  Object.assign(hist, await page.evaluate(() => {
    const f = document.getElementById("statiframe");
    let txt = "", rows = [];
    try {
      const d = f && f.contentDocument;
      if (d) {
        txt = d.body ? d.body.innerText : "";
        for (const tr of d.querySelectorAll("tr")) {
          const cells = [...tr.querySelectorAll("td,th")]
            .map(x => (x.innerText || "").replace(/\s+/g, " ").trim()).filter(Boolean);
          if (cells.length) rows.push(cells.slice(0, 6));
        }
      }
    } catch (e) { txt = "ERR " + String(e).slice(0, 80); }
    return { rows: rows.slice(0, 40), text: txt.replace(/\s+/g, " ").slice(0, 900) };
  }));
} catch (e) {
  hist.err = String(e).slice(0, 120);
}
return { info, hist };
"""


def main():
    ap = argparse.ArgumentParser(description="读一张流程的节点/待处理人/审批历史")
    ap.add_argument("--requestid", required=True)
    ap.add_argument("--timeout", type=int, default=420)
    a = ap.parse_args()

    out = run_task(BODY.replace("__RID__", json.dumps(a.requestid)), timeout=a.timeout)
    info = out.get("info") or {}
    hist = out.get("hist") or {}

    print(f"URL：{info.get('url')}")
    print(f"流程条：{info.get('bar')!r}")
    print(f"页首：{info.get('head')}")
    print(f"入口：{info.get('tabs')}")
    print(f"iframe：{info.get('frames')}")
    print("-" * 60)
    print(f"点击历史：{hist.get('clicked')}  {('err=' + hist['err']) if hist.get('err') else ''}")
    for r in (hist.get("rows") or []):
        print("  " + " | ".join(r))
    if hist.get("text"):
        print("-" * 60)
        print("历史文本：" + hist["text"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
