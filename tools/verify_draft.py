# -*- coding: utf-8 -*-
"""草稿落库核对：打开只读页，读 input/textarea 的 value，和期望值逐项比。

为什么要有它：m06 那次“以为存住了/以为没存住”都出在核对方法上——
只读页的 innerText 不含输入框内容，只有 value 才是真的。

用法：
    python tools/verify_draft.py --requestid 2425149 --names field43293_0,field43295_0
    python tools/verify_draft.py --requestid 2425149 --expect '{"field43293_0":"2642...","field42909_0":"1726..."}'

退出码：0 全部一致；2 有差异或读不到。
"""
import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const { task, page } = await oa.openSpace("OA-核验草稿");
await oa.login(page, ACCOUNT, PASSWORD);
await page.goto(oa.viewRequestUrl(__RID__), { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(7000);
const vals = await oa.readSaved(page, __NAMES__);
const alive = await page.evaluate(() => {
  const t = (document.body ? document.body.innerText : "").replace(/\s+/g, "");
  return !(t.includes("已经被删除") || t.includes("请求的网页不存在") || t.includes("无此请求"));
});
return { vals, alive };
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--requestid", required=True)
    ap.add_argument("--names", help="只打印这些字段（逗号分隔）")
    ap.add_argument("--expect", help='期望值 JSON：{"字段名": "期望值"}')
    ap.add_argument("--timeout", type=int, default=240)
    a = ap.parse_args()

    expect = json.loads(a.expect) if a.expect else {}
    names = list(expect) or [x.strip() for x in (a.names or "").replace("，", ",").split(",") if x.strip()]
    if not names:
        raise SystemExit("要么给 --expect，要么给 --names")

    body = (BODY.replace("__RID__", json.dumps(a.requestid))
                .replace("__NAMES__", json.dumps(names, ensure_ascii=False)))
    out = run_task(body, timeout=a.timeout)
    if not out.get("alive"):
        print(f"草稿 {a.requestid} 已被删除或不存在")
        return 2

    vals = out.get("vals") or {}
    bad = 0
    for n in names:
        got = vals.get(n)
        if expect:
            want = expect[n]
            ok = (got or "").strip() == str(want).strip()
            bad += 0 if ok else 1
            print(f"[{'ok ' if ok else 'ERR'}] {n:22} 期望={want!r} 实际={got!r}")
        else:
            print(f"      {n:22} {got!r}")
    if expect:
        print(f"\n一致 {len(names) - bad}/{len(names)}")
    return 0 if bad == 0 else 2


if __name__ == "__main__":
    sys.exit(main())
