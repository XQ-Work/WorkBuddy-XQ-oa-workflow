# -*- coding: utf-8 -*-
"""探针：用几种只读入口打开同一张请求，找出能把表单内容渲染出来的那个 URL。

用途：直接 goto 编辑页时表单帧是空的（缺 referer/上下文），
换个只读入口就能看到「电子发票信息」里到底存了什么。

用法：python tools/probe_view_request.py --requestid 2425139
"""
import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common.ego_bridge import run_task  # noqa: E402

CANDIDATES = [
    "/workflow/request/ViewRequest.jsp?requestid={rid}",
    "/workflow/request/RequestViewPrint.jsp?requestid={rid}",
    "/workflow/request/RequestPrint.jsp?requestid={rid}",
    "/workflow/request/ManageRequest.jsp?requestid={rid}&isovertime=0&isaffirmance=&reEdit=1",
    "/workflow/request/ViewRequestForward.jsp?requestid={rid}",
    "/workflow/request/ManageRequestNoForm.jsp?requestid={rid}&viewdoc=1&isrequest=0",
]

BODY = r"""
const { task, page } = await oa.openSpace("m06-查看请求");
await oa.login(page, ACCOUNT, PASSWORD);

const urls = __URLS__;
const out = [];
for (const u of urls) {
  let err = "";
  try { await page.goto(u, { waitUntil: "domcontentloaded", timeout: 45000 }); }
  catch (e) { err = String(e).slice(0, 100); }
  await page.waitForTimeout(5000);

  const info = await page.evaluate(() => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    let txt = "";
    for (const d of docs) txt += " " + (d.body ? d.body.innerText : "");
    txt = txt.replace(/\s+/g, " ");
    const i = txt.indexOf("发票号码");
    // 顺带找「编辑 / 修改 / 重编辑」入口：直接 goto 编辑页无权限，但页面里可能有按钮
    const edits = [];
    for (const d of docs) {
      for (const el of d.querySelectorAll("a,input[type=button],button,[onclick]")) {
        const t = (el.innerText || el.value || el.title || "").trim();
        if (!t) continue;
        if (!/编辑|修改|重编|reEdit/i.test(t)) continue;
        edits.push({
          tag: el.tagName,
          text: t.slice(0, 24),
          href: String(el.getAttribute("href") || "").slice(0, 180),
          onclick: String(el.getAttribute("onclick") || "").slice(0, 180),
        });
      }
    }
    return {
      href: String(location.href).slice(0, 110),
      title: document.title || "",
      len: txt.length,
      hasInv: txt.includes("电子发票"),
      hasNo: txt.includes("发票号码"),
      hasPayee: txt.includes("收款单位"),
      invSnippet: i >= 0 ? txt.slice(Math.max(0, i - 60), i + 160) : "",
      head: txt.slice(0, 120),
      edits: edits.slice(0, 8),
    };
  });
  out.push({ url: u.replace(/^https?:\/\/[^/]+/, ""), err, ...info });
}
return { out };
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--requestid", required=True)
    ap.add_argument("--timeout", type=int, default=420)
    a = ap.parse_args()

    urls = [("http://oa.tus-sound.com" + c.format(rid=a.requestid)) for c in CANDIDATES]
    out = run_task(BODY.replace("__URLS__", json.dumps(urls)), timeout=a.timeout)

    for r in out.get("out") or []:
        flag = "✅" if (r.get("hasInv") and r.get("len", 0) > 300) else "  "
        print(f"{flag} {r['url']}")
        print(f"     title={r['title']!r} 文本{r['len']}字 发票={'有' if r['hasInv'] else '无'}"
              f" 收款单位={'有' if r['hasPayee'] else '无'}"
              + (f" 错误={r['err']}" if r["err"] else ""))
        if r.get("head"):
            print(f"     首段：{r['head']}")
        if r.get("invSnippet"):
            print(f"     发票段：{r['invSnippet']}")
        for e in (r.get("edits") or []):
            print(f"     编辑入口：<{e['tag']}> {e['text']!r}"
                  + (f" href={e['href']}" if e.get("href") else "")
                  + (f" onclick={e['onclick']}" if e.get("onclick") else ""))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
