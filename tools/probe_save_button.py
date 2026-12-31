# -*- coding: utf-8 -*-
"""探针：找「保存」按钮的各个副本（含所在帧），点表单帧里那个，看明细是否随保存落库。

背景：明细表文本框真按键输入后，保存出来仍是空，怀疑点的是外层工具栏的保存
（只存主表/流程状态），而表单帧内的保存才会带明细数据。

用法：python tools/probe_save_button.py
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from modules.m06_payment import payment_data as pd  # noqa: E402
from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const { task, page } = await oa.openSpace("m06-保存按钮");
await oa.login(page, ACCOUNT, PASSWORD);
await oa.gotoAdd(page, __WF__, 'select[name="__READY__"]', { settleMs: 9000 });

// 加一行发票并只填号码，便于判断明细是否落库
await page.evaluate((bid) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) { const b = d.getElementById(bid); if (b) { b.click(); return true; } }
  return false;
}, "EI_ADDBTN");
await page.waitForTimeout(2000);

await oa.typeInto(page, 'input[name="field43293_0"]', "26422000003440605771");
await oa.typeInto(page, 'input[name="field43297_0"]', "26422000003440605771");
await page.waitForTimeout(500);
// 标题必填，否则保存会被拦
await page.evaluate((t) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) { const e = d.querySelector('input[name="requestname"]'); if (e) { e.value = t; e.dispatchEvent(new Event("change", { bubbles: true })); return true; } }
  return false;
}, "P2验证明细保存");

// 列出所有「保存」按钮
const btns = await page.evaluate(() => {
  const docs = [];
  const walk = (d, tag) => {
    docs.push({ d, tag });
    for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument, tag + ">frame"); } catch (e) {} }
  };
  walk(document, "top");
  const out = [];
  let n = 0;
  for (const { d, tag } of docs) {
    for (const b of d.querySelectorAll("input[type=button],button,a")) {
      const v = (b.value || b.textContent || "").trim();
      if (!v.startsWith("保存")) continue;
      out.push({ i: n++, frame: tag, id: b.id || "", cls: b.className || "",
                 val: b.value || "", onclick: (b.getAttribute("onclick") || "").slice(0, 80),
                 vis: !!(b.getClientRects && b.getClientRects().length) });
    }
  }
  return out;
});

// 点「表单帧里」的那个保存（frame 含 frame），没有就用第一个可见的
const target = btns.filter((b) => b.vis).sort((a, b) => (b.frame.includes("frame") ? 1 : 0) - (a.frame.includes("frame") ? 1 : 0))[0] || btns[0];
if (target) {
  await page.evaluate((idx) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    let n = 0;
    for (const d of docs) {
      for (const b of d.querySelectorAll("input[type=button],button,a")) {
        const v = (b.value || b.textContent || "").trim();
        if (!v.startsWith("保存")) continue;
        if (n++ === idx) { b.click(); return true; }
      }
    }
    return false;
  }, target.i);
}

// 等 requestid 出现
let rid = "";
for (let i = 0; i < 25; i++) {
  await page.waitForTimeout(2000);
  let tabs = [];
  try { tabs = await task.tabs(); } catch (e) { continue; }
  for (const t of tabs) {
    const m = (t.url || "").match(/requestid=(\d+)/i);
    if (m) { rid = m[1]; break; }
  }
  if (rid) break;
}

// 打开只读页核对
let snippet = "";
if (rid) {
  await page.goto("http://oa.tus-sound.com/workflow/request/ViewRequest.jsp?requestid=" + rid,
                  { waitUntil: "domcontentloaded", timeout: 45000 });
  await page.waitForTimeout(6000);
  snippet = await page.evaluate(() => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    let t = "";
    for (const d of docs) t += " " + (d.body ? d.body.innerText : "");
    t = t.replace(/\s+/g, " ");
    const i = t.indexOf("电子发票信息");
    return i >= 0 ? t.slice(i, i + 220) : "";
  });
}

return { btns, picked: target, rid, snippet };
"""


def main():
    body = (BODY
            .replace("__WF__", str(pd.WF))
            .replace("__READY__", pd.F["是否为采购类"])
            .replace("EI_ADDBTN", pd.EI_ADDBTN))
    out = run_task(body, timeout=420)

    print("保存按钮：")
    for b in out.get("btns") or []:
        print(f"  [{b['i']}] 帧={b['frame']:12} id={b['id'] or '∅':18} class={b['cls'][:28]:28} "
              f"val={b['val']!r} 可见={b['vis']} onclick={b['onclick']}")
    p = out.get("picked") or {}
    print(f"\n点击：#{p.get('i')} 帧={p.get('frame')} id={p.get('id') or '∅'}")
    print(f"requestid={out.get('rid') or '∅'}")
    if out.get("snippet"):
        print("发票段：", out["snippet"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
