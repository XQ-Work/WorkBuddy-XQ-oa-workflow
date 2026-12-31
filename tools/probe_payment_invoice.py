# -*- coding: utf-8 -*-
"""一次性探针：把 m06「电子发票信息」明细表的列 → 字段名 全部打出来。

为什么要它：`报销人`、`发票内容` 两列一直没有字段编号（旧实现只填了
发票号码/号码对比/开票日期/发票金额 4 个），靠猜号不可接受，只能在真表单上加一行再把 DOM 读回来。

用法：
    python tools/probe_payment_invoice.py            # 打表头 + 每个控件
    python tools/probe_payment_invoice.py --json     # 只出 JSON，便于粘进代码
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
const { task, page } = await oa.openSpace("m06-探针");
await oa.login(page, ACCOUNT, PASSWORD);
await oa.gotoAdd(page, __WF__, 'select[name="__READY__"]', { settleMs: 9000 });

function clickBtn(bid) {
  return page.evaluate((b) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      const el = d.getElementById(b) || d.querySelector("button[id='" + b + "']");
      if (el) { el.click(); return true; }
    }
    return false;
  }, bid);
}

const clicked = await clickBtn("__EI_ADDBTN__");
await page.waitForTimeout(2500);

const dump = await page.evaluate(() => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);

  for (const d of docs) {
    const probe = d.querySelector('input[name^="field43293"]');
    if (!probe) continue;
    const tbl = probe.closest("table");
    if (!tbl) continue;

    const trs = Array.from(tbl.querySelectorAll("tr"));

    // 表头：找到含「报销人/发票内容」那一行
    let headers = [];
    for (const tr of trs) {
      const cells = Array.from(tr.children).filter((c) => c.tagName === "TH" || c.tagName === "TD");
      if (cells.some((c) => /报销人|发票内容|发票号码/.test(c.textContent || ""))) {
        headers = cells.map((c, i) => ({
          i, tag: c.tagName,
          text: (c.textContent || "").replace(/\s+/g, "").slice(0, 16),
          span: c.colSpan || 1,
        }));
        break;
      }
    }

    // 数据行：以「含 field43293」那一行做列映射
    const row = probe.closest("tr");
    const rowCells = row ? Array.from(row.children).map((c, i) => ({
      i,
      text: (c.textContent || "").replace(/\s+/g, "").slice(0, 20),
      fields: Array.from(c.querySelectorAll("input,textarea,select")).map((e) => ({
        name: e.name || e.id || "",
        tag: e.tagName,
        type: e.type || "",
        visible: !!(e.getClientRects && e.getClientRects().length),
      })),
    })) : [];

    const all = Array.from(tbl.querySelectorAll("input,textarea,select")).map((e) => ({
      name: e.name || e.id || "",
      tag: e.tagName,
      type: e.type || "",
      value: (e.value || "").slice(0, 24),
      visible: !!(e.getClientRects && e.getClientRects().length),
    }));

    // 加行按钮/删除按钮 id，便于后续脚本复用
    const btns = Array.from(tbl.querySelectorAll("button,input[type=button]"))
      .map((b) => ({ id: b.id || "", onclick: (b.getAttribute("onclick") || "").slice(0, 60), val: b.value || "" }))
      .slice(0, 12);

    return { tableId: tbl.id || "", rows: trs.length, headers, rowCells, all, btns };
  }
  return { err: "整页找不到 name 以 field43293 开头的控件" };
});

return { clicked, dump };
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true", help="只输出 JSON")
    ap.add_argument("--timeout", type=int, default=300)
    a = ap.parse_args()

    body = (BODY
            .replace("__WF__", str(pd.WF))
            .replace("__READY__", pd.F["是否为采购类"])
            .replace("__EI_ADDBTN__", pd.EI_ADDBTN))
    out = run_task(body, timeout=a.timeout)

    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0

    print(f"加行按钮 {pd.EI_ADDBTN} 点击：{'成功' if out.get('clicked') else '未找到'}")
    d = out.get("dump") or {}
    if d.get("err"):
        print("！" + d["err"])
        return 2
    print(f"表 id={d.get('tableId') or '∅'}，共 {d.get('rows')} 行")
    print("\n表头：")
    for h in d["headers"]:
        print(f"  列{h['i']:>2} [{h['tag']}] {h['text']}（跨{h['span']}列）")
    print("\n数据行逐列：")
    for c in d["rowCells"]:
        fs = "，".join(f"{f['name']}({f['tag']}{'/' + f['type'] if f['type'] else ''}"
                       f"{'' if f['visible'] else ',隐藏'})" for f in c["fields"]) or "—"
        print(f"  列{c['i']:>2} 「{c['text']}」 → {fs}")
    print("\n整表控件：")
    for f in d["all"]:
        print(f"  {f['name']:24} {f['tag']:8} {f['type']:8} "
              f"{'' if f['visible'] else '隐藏'} 值={f['value']}")
    print("\n按钮：")
    for b in d["btns"]:
        print(f"  id={b['id'] or '∅'}  value={b['val'] or '∅'}  onclick={b['onclick'] or '∅'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
