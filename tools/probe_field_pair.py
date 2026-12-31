# -*- coding: utf-8 -*-
"""一次性探针：诊断放大镜字段「只回填名称、ID 为空」的原因。

做法：走正常 pickByBrowser 选完，再把该字段周边所有 input 的 name/value 打出来，
并附带结果显示行是否带单选/是否只写文本。

用法：python tools/probe_field_pair.py --field field43298 --keyword 楚盛印刷厂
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
const { task, page } = await oa.openSpace("m06-字段探针");
await oa.login(page, ACCOUNT, PASSWORD);
await oa.gotoAdd(page, __WF__, 'select[name="__READY__"]', { settleMs: 9000 });

const picked = await oa.pickByBrowser(page, __FIELD__, __KW__).catch((e) => ({ ok: false, err: String(e) }));
await page.waitForTimeout(1500);

const dump = await page.evaluate((fid) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) {
    const hit = d.querySelector('input[name^="' + fid + '"]');
    if (!hit) continue;

    // 该字段所在单元格的前后 3 个兄弟单元格 + 单元格内全部控件
    const cell = hit.closest("td");
    const row = hit.closest("tr");
    const cells = row ? Array.from(row.children).map((c, i) => ({
      i,
      text: (c.textContent || "").replace(/\s+/g, "").slice(0, 24),
      fields: Array.from(c.querySelectorAll("input,textarea,select,span")).slice(0, 8).map((e) => ({
        tag: e.tagName, name: e.name || e.id || "", type: e.type || "",
        value: (e.value || "").slice(0, 24), text: (e.textContent || "").trim().slice(0, 24),
        visible: !!(e.getClientRects && e.getClientRects().length),
      })),
    })) : [];

    // 全页所有以该字段号开头的控件（含隐藏）
    const all = [];
    for (const dd of docs) {
      for (const e of dd.querySelectorAll('[name^="' + fid + '"], [id^="' + fid + '"]')) {
        all.push({
          name: e.name || "", id: e.id || "", tag: e.tagName, type: e.type || "",
          value: (e.value || "").slice(0, 40), text: (e.textContent || "").trim().slice(0, 30),
          visible: !!(e.getClientRects && e.getClientRects().length),
        });
      }
    }
    return { cellText: (cell && cell.textContent || "").replace(/\s+/g, "").slice(0, 40), cells, all };
  }
  return { err: "页面上找不到以 " + fid + " 开头的控件" };
}, __FIELD__);

return { picked, dump };
"""


POPUP_BODY = r"""
const { task, page } = await oa.openSpace("m06-弹窗探针");
await oa.login(page, ACCOUNT, PASSWORD);
await oa.gotoAdd(page, __WF__, 'select[name="__READY__"]', { settleMs: 9000 });

const clicked = await page.evaluate((bid) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) { const b = d.getElementById(bid); if (b) { b.click(); return true; } }
  return false;
}, __FIELD__ + "_browserbtn");

let ready = false;
for (let i = 0; i < 20 && !ready; i++) {
  await page.waitForTimeout(700);
  ready = await page.evaluate(() => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) { const b = d.getElementById("btncancel"); if (b && b.getClientRects().length > 0) return true; }
    return false;
  }).catch(() => false);
}

const KW = __KW__;

// 1) 看查询条件：运算符下拉有哪些选项（决定是「等于」还是「包含」）
const cond = await page.evaluate((kw) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) {
    if (!d.getElementById("btncancel")) continue;
    const inp = Array.from(d.querySelectorAll('input[name^="con"][name$="_value"]'))
      .find((e) => e.getClientRects().length > 0);
    if (!inp) return { err: "没有可见的 con*_value" };
    const row = inp.closest("tr");
    const sel = row && row.querySelector("select");
    const opts = sel ? Array.from(sel.options).map((o) => ({ v: o.value, t: (o.textContent || "").trim(), cur: o.selected })) : [];
    let opSet = "";
    if (kw && sel) {
      const hit = Array.from(sel.options).find((o) => (o.textContent || "").includes("包含"));
      if (hit) { sel.value = hit.value; sel.dispatchEvent(new Event("change", { bubbles: true })); opSet = hit.textContent.trim(); }
    }
    if (kw) {
      inp.value = kw;
      inp.dispatchEvent(new Event("input", { bubbles: true }));
      inp.dispatchEvent(new Event("change", { bubbles: true }));
    }
    return { name: inp.name, opts, opSet };
  }
  return { err: "弹窗帧没找到" };
}, KW);

if (KW) {
  await page.waitForTimeout(400);
  await page.evaluate(() => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      const b = d.getElementById("btnsearch");
      if (b && b.getClientRects().length > 0) { b.click(); return true; }
    }
    return false;
  }).catch(() => false);
  await page.waitForTimeout(3000);
}

// 2) 结果区：列出所有带链接/单选的行，看怎么选中
const dump = await page.evaluate(() => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) {
    if (!d.getElementById("btncancel")) continue;
    const rows = [];
    for (const tr of d.querySelectorAll("tr")) {
      const links = Array.from(tr.querySelectorAll("a"));
      const boxes = Array.from(tr.querySelectorAll("input[type=radio],input[type=checkbox]"));
      if (!links.length && !boxes.length) continue;
      rows.push({
        text: (tr.textContent || "").replace(/\s+/g, " ").trim().slice(0, 90),
        links: links.map((a) => ({ t: (a.textContent || "").trim().slice(0, 24), oc: (a.getAttribute("onclick") || "").slice(0, 60) })),
        boxes: boxes.map((b) => ({ name: b.name || b.id || "", type: b.type, checked: b.checked })),
      });
      if (rows.length >= 8) break;
    }
    const btns = Array.from(d.querySelectorAll("button,input[type=button]"))
      .filter((b) => b.getClientRects().length > 0)
      .map((b) => ({ id: b.id || "", val: b.value || "", text: (b.textContent || "").trim().slice(0, 10) }));
    return { rows, btns };
  }
  return { err: "弹窗帧没找到" };
});

return { clicked, ready, cond, dump };
"""


def run_popup(a):
    body = (POPUP_BODY
            .replace("__WF__", str(pd.WF))
            .replace("__READY__", pd.F["是否为采购类"])
            .replace("__FIELD__", json.dumps(a.field))
            .replace("__KW__", json.dumps(a.keyword or "", ensure_ascii=False)))
    out = run_task(body, timeout=a.timeout)
    print(f"点放大镜：{'成功' if out.get('clicked') else '未找到'}｜弹窗就绪：{out.get('ready')}")
    c = out.get("cond") or {}
    print("条件框：", c.get("name") or c.get("err") or "∅", "｜改成：", c.get("opSet") or "未改")
    for o in c.get("opts") or []:
        print(f"   运算符 {o['v']!r} {o['t']}{' ←当前' if o['cur'] else ''}")
    d = out.get("dump") or {}
    if d.get("err"):
        print("！" + d["err"])
        return 2
    print("\n结果行：")
    for r in d.get("rows") or []:
        print(f"  「{r['text']}」")
        for l in r["links"]:
            print(f"      链接 {l['t']!r} onclick={l['oc']}")
        if r["boxes"]:
            print(f"      勾选 {r['boxes']}")
    print("\n按钮：", [(b["id"], b["val"], b["text"]) for b in d.get("btns") or []])
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--field", required=True, help="放大镜字段号，如 field43298")
    ap.add_argument("--keyword", default="", help="要查的名称（--popup 时可省）")
    ap.add_argument("--popup", action="store_true", help="只打开弹窗并打印其结构，不做检索")
    ap.add_argument("--timeout", type=int, default=300)
    a = ap.parse_args()

    if a.popup:
        return run_popup(a)

    body = (BODY
            .replace("__WF__", str(pd.WF))
            .replace("__READY__", pd.F["是否为采购类"])
            .replace("__FIELD__", json.dumps(a.field))
            .replace("__KW__", json.dumps(a.keyword, ensure_ascii=False)))
    out = run_task(body, timeout=a.timeout)

    print("pickByBrowser 返回：", json.dumps(out.get("picked"), ensure_ascii=False))
    d = out.get("dump") or {}
    if d.get("err"):
        print("！" + d["err"])
        return 2
    print("单元格文本：", d.get("cellText") or "∅")
    print("\n该行各单元格：")
    for c in d["cells"]:
        fs = "；".join(f"{x['tag']}[{x['name']}]({x['type']}) 值={x['value']!r} 文={x['text']!r}"
                       f"{'' if x['visible'] else ' 隐藏'}" for x in c["fields"]) or "—"
        print(f"  列{c['i']:>2} 「{c['text']}」 → {fs}")
    print(f"\n全页 {a.field}* 控件：")
    for x in d["all"]:
        print(f"  {x['tag']:8} name={x['name'] or '∅':22} id={x['id'] or '∅':22} "
              f"type={x['type'] or '∅':8} 值={x['value']!r} 文={x['text']!r} "
              f"{'' if x['visible'] else '隐藏'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())