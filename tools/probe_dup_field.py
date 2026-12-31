# -*- coding: utf-8 -*-
"""探针：同一明细字段在页面里到底有几份（含各帧 src / 可见性 / 尺寸）。

背景：付款申请 detail4 的文本框填完 DOM 有值、保存后为空，怀疑 markVisible 命中的
是隐藏模板副本而不是真正提交的那一份。

用法：python tools/probe_dup_field.py --field field43293_0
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
const { task, page } = await oa.openSpace("m06-重复字段");
await oa.login(page, ACCOUNT, PASSWORD);
await oa.gotoAdd(page, __WF__, 'select[name="__READY__"]', { settleMs: 9000 });

// 先加一行电子发票，才有 field43293_0 这类控件
await page.evaluate((bid) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) { const b = d.getElementById(bid); if (b) { b.click(); return true; } }
  return false;
}, "EI_ADDBTN");
await page.waitForTimeout(2500);

const info = await page.evaluate((sel) => {
  const docs = [];
  const walk = (d, tag) => {
    docs.push({ d, tag });
    for (const f of d.querySelectorAll("iframe")) {
      let cd = null;
      try { cd = f.contentDocument; } catch (e) {}
      if (cd) walk(cd, tag + ">" + (f.src || "about:blank").slice(-40));
    }
  };
  walk(document, "top");

  const hits = [];
  for (const { d, tag } of docs) {
    let els = [];
    try { els = Array.from(d.querySelectorAll(sel)); } catch (e) {}
    for (const el of els) {
      const r = el.getBoundingClientRect();
      hits.push({
        frame: tag,
        name: el.name || "", id: el.id || "",
        type: el.type || el.tagName,
        readOnly: !!el.readOnly, disabled: !!el.disabled,
        rect: [Math.round(r.width), Math.round(r.height)],
        vis: el.getClientRects().length > 0,
        value: (el.value || "").slice(0, 30),
        onchange: (el.getAttribute("onchange") || "").slice(0, 60),
      });
    }
  }
  return { hits, frames: docs.length };
}, __SEL__);

return { info };
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--field", default="field43293_0")
    ap.add_argument("--timeout", type=int, default=330)
    a = ap.parse_args()

    body = (BODY
            .replace("__WF__", str(pd.WF))
            .replace("__READY__", pd.F["是否为采购类"])
            .replace("EI_ADDBTN", pd.EI_ADDBTN)
            .replace("__SEL__", json.dumps('input[name="' + a.field + '"]')))
    out = run_task(body, timeout=a.timeout)
    info = out.get("info") or {}
    hits = info.get("hits") or []
    print(f"遍历帧 {info.get('frames')} 个，命中 {len(hits)} 处")
    for h in hits:
        print(f"  帧[{h['frame']}] {h['type']:8} 尺寸={h['rect']} 可见={h['vis']} "
              f"只读={h['readOnly']} 禁用={h['disabled']} 值={h['value']!r}")
        if h["onchange"]:
            print(f"      onchange={h['onchange']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
