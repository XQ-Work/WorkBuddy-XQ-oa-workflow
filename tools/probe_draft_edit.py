# -*- coding: utf-8 -*-
"""探针：草稿能不能直接打开、改、保存（只读形态探测，不保存）。

2026-11-18 用户指出：打开已有待办草稿，直接在表单上改，保存就更新同一张单，
不需要 reEdit / 编辑模式。之前测 ManageRequest* 与 ViewRequest 都无权限，
怀疑入口就不对。新建页是 AddRequest.jsp，草稿编辑多半是同一个页面加 requestid。

用法：
    python tools/probe_draft_edit.py --requestid 2429323 --workflow 486901
"""
import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const { task, page } = await oa.openSpace("m06-草稿查看");
await oa.login(page, ACCOUNT, PASSWORD);
const urls = __URLS__;
const out = [];
for (const u of urls) {
  let err = "";
  try { await page.goto(u, { waitUntil: "domcontentloaded", timeout: 45000 }); }
  catch (e) { err = String(e).slice(0, 110); }
  await page.waitForTimeout(6000);
  let info = {};
  try {
    info = await page.evaluate(() => {
      const docs = [];
      const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
      walk(document);
      let txt = "";
      for (const d of docs) txt += " " + (d.body ? d.body.innerText : "");
      txt = txt.replace(/\s+/g, " ");
      const btns = [];
      for (const d of docs) {
        for (const el of d.querySelectorAll("a,input[type=button],button")) {
          const t = (el.innerText || el.value || "").trim();
          if (t && /保存|提交|暂存|删除|修改/.test(t) && t.length <= 12) btns.push(t);
        }
      }
      const fileInputs = docs.reduce((n, d) => n + d.querySelectorAll("input[type=file]").length, 0);
      // 标题输入框里有没有值：有值说明把草稿内容带出来了
      let titleVal = "";
      for (const d of docs) {
        const el = d.querySelector('input#requestname, input[name="requestname"]');
        if (el && el.value) { titleVal = el.value.slice(0, 40); break; }
      }
      const frames = [...document.querySelectorAll("iframe")].map(f => f.id || f.name || "").filter(Boolean);
      return { title: document.title || "", len: txt.length, btns: [...new Set(btns)].slice(0, 8),
               fileInputs, titleVal, frames, head: txt.slice(0, 190) };
    });
  } catch (e) { err = err || String(e).slice(0, 110); }
  out.push({ u: u.replace(/^https?:\/\/[^/]+/, ""), err, ...info });
}
return { out };
"""


def main():
    ap = argparse.ArgumentParser(description="草稿编辑入口探测（只读）")
    ap.add_argument("--requestid", required=True)
    ap.add_argument("--workflow", default="486901", help="流程号，付款申请 486901、事项审批 475401")
    ap.add_argument("--timeout", type=int, default=420)
    a = ap.parse_args()

    base = "http://oa.tus-sound.com"
    rid, wf = a.requestid, a.workflow
    urls = [
        f"{base}/workflow/request/AddRequest.jsp?workflowid={wf}&requestid={rid}&isagent=0&beagenter=0",
        f"{base}/workflow/request/AddRequest.jsp?requestid={rid}&isagent=0&beagenter=0",
        f"{base}/workflow/request/AddRequest.jsp?workflowid={wf}&requestid={rid}",
    ]
    out = run_task(BODY.replace("__URLS__", json.dumps(urls)), timeout=a.timeout)

    for r in out.get("out") or []:
        print(r["u"])
        print(f"   title={r.get('title')!r} 文本{r.get('len')}字 文件框={r.get('fileInputs')} "
              f"标题值={r.get('titleVal')!r}" + (f" 错误={r['err']}" if r.get("err") else ""))
        print(f"   按钮: {r.get('btns')}")
        print(f"   frames: {r.get('frames')}")
        print(f"   首段: {r.get('head')}")
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
