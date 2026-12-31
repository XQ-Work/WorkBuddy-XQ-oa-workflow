# -*- coding: utf-8 -*-
"""删除指定的测试草稿（按 requestid）。

做法：逐个打开只读页，点页面上的「删除」，把 confirm 临时改成恒真避免 ego 崩。
用法：python tools/delete_test_drafts.py --ids 2425139,2425140
"""
import argparse
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const { task, page } = await oa.openSpace("m06-删草稿");
await oa.login(page, ACCOUNT, PASSWORD);
const ids = __IDS__;
const res = [];

for (const rid of ids) {
  let status = "";
  try {
    await page.goto("http://oa.tus-sound.com/workflow/request/ViewRequest.jsp?requestid=" + rid,
                    { waitUntil: "domcontentloaded", timeout: 45000 });
    await page.waitForTimeout(2500);

    const state = await page.evaluate(() => {
      const t = (document.body ? document.body.innerText : "").replace(/\s+/g, "");
      return t.includes("已经被删除") || t.includes("请求的网页不存在") || t.includes("无此请求");
    });
    if (state) { res.push({ rid, status: "本来就是已删除" }); continue; }

    // 调用菜单里的删除（等价于 菜单-删除）
    let callErr = "";
    try {
      await page.evaluate(() => {
        const docs = [];
        const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
        walk(document);
        for (const d of docs) {
          const w = d.defaultView;
          if (w && typeof w.doDelete === "function") { w.doDelete(); return true; }
        }
        return false;
      });
    } catch (e) { callErr = String(e).slice(0, 40); }

    // 弹框就接掉，然后重试一次（第一次被弹框打断时删除未必发出）
    if (callErr) {
      try { await page.acceptDialog(); } catch (e) {}
      await page.waitForTimeout(1500);
      try {
        await page.evaluate(() => {
          const docs = [];
          const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
          walk(document);
          for (const d of docs) {
            const w = d.defaultView;
            if (w && typeof w.doDelete === "function") { w.doDelete(); return true; }
          }
          return false;
        });
      } catch (e) { try { await page.acceptDialog(); } catch (e2) {} }
    }
    await page.waitForTimeout(2500);

    let done = false;
    try {
      done = await page.evaluate(() => {
        const t = (document.body ? document.body.innerText : "").replace(/\s+/g, "");
        return t.includes("已经被删除") || t.includes("请求的网页不存在");
      });
    } catch (e) { try { await page.acceptDialog(); } catch (e2) {} }
    status = done ? "已删除" : "未确认(复查)";
  } catch (e) { status = "ERR " + String(e).slice(0, 60); }
  res.push({ rid, status });
}
return { res };
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ids", required=True)
    ap.add_argument("--timeout", type=int, default=600)
    a = ap.parse_args()
    ids = [x.strip() for x in a.ids.replace("，", ",").split(",") if x.strip()]
    out = run_task(BODY.replace("__IDS__", "[" + ",".join('"%s"' % i for i in ids) + "]"),
                   timeout=a.timeout)
    for r in out.get("res") or []:
        print(f"  {r['rid']}  {r['status']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
