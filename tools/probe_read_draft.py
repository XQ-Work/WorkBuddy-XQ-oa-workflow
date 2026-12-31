# -*- coding: utf-8 -*-
"""一次性探针：打开一张已保存的付款申请草稿，回读「电子发票信息」明细表。

用途：确认 detail4 的行到底有没有随保存落库（填的时候读回是 ok，保存后可能被 OA 丢掉）。

用法：python tools/probe_read_draft.py --requestid 2425139
"""
import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from modules.m06_payment import payment_data as pd  # noqa: E402
from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const { task, page } = await oa.openSpace("m06-读草稿");
await oa.login(page, ACCOUNT, PASSWORD);

const url = "http://oa.tus-sound.com/workflow/request/ManageRequestNoForm.jsp"
  + "?viewdoc=&fromFlowDoc=&f_weaver_belongto_userid=1925&f_weaver_belongto_usertype=0"
  + "&fromtest=0&uselessFlag=&requestid=__RID__&isrequest=0&isovertime=0"
  + "&isaffirmance=&reEdit=1&seeflowdoc=0&isworkflowdoc=0&isfromtab=false&isSubmitDirect=";

let navErr = "";
try { await page.goto(url, { waitUntil: "domcontentloaded", timeout: 60000 }); }
catch (e) { navErr = String(e).slice(0, 150); }
await page.waitForTimeout(15000);

const where = await page.evaluate(() => ({
  href: String(location.href).slice(0, 160),
  title: document.title,
  body: (document.body ? document.body.innerText : "").replace(/\s+/g, " ").slice(0, 200),
}));

const dump = await page.evaluate(() => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);

  // 收款单位 / 金额 / 标题，先确认打开的是本张
  const peek = {};
  for (const d of docs) {
    for (const [k, fid] of [["收款单位", "field43298__"], ["金额", "field43966"], ["标题", "requestname"]]) {
      const e = d.querySelector('[name="' + fid + '"]') || d.getElementById(fid.replace("__", ""));
      if (e && !peek[k]) {
        peek[k] = (e.tagName === "SPAN" ? e.textContent : e.value || "").toString().trim().slice(0, 40);
      }
    }
  }

  // detail4：同时收 输入的 name、只读页的 id（field43293_0 / field43293span）
  const rows = {};
  for (const d of docs) {
    for (const e of d.querySelectorAll('input[name^="field4329"], [id^="field4329"]')) {
      const key = e.name || e.id || "";
      const m = /^(field\d+)_(\d+)/.exec(key) || /^(field\d+)span(\d*)/.exec(key);
      if (!m) continue;
      const fid = m[1];
      const idx = m[2] ? m[2] : "0";
      rows[idx] = rows[idx] || {};
      const val = (e.value !== undefined && e.value !== "" ? e.value : (e.textContent || "")).trim().slice(0, 40);
      rows[idx][fid] = { value: val, type: e.type || e.tagName, vis: !!(e.getClientRects && e.getClientRects().length) };
    }
  }

  // 表格行数（oTable4），以及付款信息里的发票张数
  let tableRows = -1;
  for (const d of docs) {
    if (d.getElementById("oTable4")) tableRows = d.querySelectorAll("#oTable4 tr").length;
  }
  let invCount = "";
  for (const d of docs) {
    const e = d.querySelector('[name="' + "field42925" + '_0"]');
    if (e) { invCount = (e.value || "").toString(); break; }
  }
  // 帧诊断：谁的 contentDocument 拿不到、里面有多少 input
  const frames = [];
  for (const f of document.querySelectorAll("iframe")) {
    let ok = false, n = -1, href = "";
    try { ok = !!f.contentDocument; } catch (e) { ok = false; }
    try { href = (f.contentDocument && f.contentDocument.location.href) || f.src || ""; } catch (e) { href = f.src || ""; }
    try { n = f.contentDocument ? f.contentDocument.querySelectorAll("input").length : -1; } catch (e) {}
    frames.push({ src: String(href).slice(0, 90), ok, inputs: n });
  }

  // oTable4 逐行文本（只读视图页没有 input，只能看单元格文字）
  const cells = [];
  for (const d of docs) {
    if (!d.getElementById("oTable4")) continue;
    for (const tr of d.querySelectorAll("#oTable4 tr")) {
      cells.push((tr.textContent || "").replace(/\s+/g, " ").trim().slice(0, 90));
    }
  }
  // 该帧里的 input 名字样本，看发票明细字段到底叫什么
  const names = [];
  for (const d of docs) {
    for (const e of d.querySelectorAll("input")) {
      const n = e.name || e.id || "";
      if (n) names.push(n);
    }
  }
  return { peek, rows, tableRows, invCount, frames, cells, names: Array.from(new Set(names)).slice(0, 80) };
});

return { navErr, where, dump };
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--requestid", required=True)
    ap.add_argument("--timeout", type=int, default=300)
    a = ap.parse_args()

    body = BODY.replace("__RID__", a.requestid)
    out = run_task(body, timeout=a.timeout)
    if out.get("navErr"):
        print("导航告警：", out["navErr"])
    w = out.get("where") or {}
    print("当前页：", w.get("title") or "∅", "|", w.get("href") or "∅")
    if w.get("body"):
        print("正文片段：", w["body"][:150])
    d = out.get("dump") or {}
    print("页面识别：", json.dumps(d.get("peek"), ensure_ascii=False))
    print(f"付款信息·发票张数={d.get('invCount') or '∅'}｜oTable4 行数={d.get('tableRows')}")
    for f in d.get("frames") or []:
        print(f"  帧 ok={f['ok']} inputs={f['inputs']} src={f['src']}")
    if d.get("names"):
        print("input 名样本：", ", ".join(d["names"][:40]))
    if d.get("cells"):
        print("oTable4 单元格：")
        for c in d["cells"]:
            print("   ", c)
    rows = d.get("rows") or {}
    if not rows:
        print("\n！detail4 行内一个 field4329x 都没读到 —— 保存后行丢了")
        return 2
    name = {v: k for k, v in pd.EI.items()}
    for idx in sorted(rows, key=lambda x: int(x)):
        print(f"\n第 {int(idx) + 1} 行：")
        for fid, v in sorted(rows[idx].items()):
            label = name.get(fid, fid)
            print(f"  {label:8}({fid}) = {v['value']!r}"
                  f"{'' if v['vis'] else '  [隐藏]'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
