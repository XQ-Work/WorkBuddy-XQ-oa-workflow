# -*- coding: utf-8 -*-
"""试验：电子发票明细只填 发票号码 / 开票日期 / 发票金额（不填发票内容、不填号码对比）。

目的：验证「存不住」是否由 发票内容 或 号码对比 的校验引起。
保存后自动打开只读页回读，直接看结果。

用法：python tools/probe_inv_minimal.py
"""
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from modules.m06_payment import payment_data as pd  # noqa: E402
from oa_common.ego_bridge import run_task  # noqa: E402

NO = "26422000003440605771"
DATE = "2026-09-28"
AMOUNT = "1920.00"

BODY = r"""
const { task, page } = await oa.openSpace("m06-只填三项");
await oa.login(page, ACCOUNT, PASSWORD);
await oa.gotoAdd(page, __WF__, 'select[name="__READY__"]', { settleMs: 9000 });

// 标题先填（避免 changeKeyword 重算）
await oa.fillByName(page, "requestname", "P2试验-发票只填三项");

// 加到电子发票明细一行
await page.evaluate((bid) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) { const b = d.getElementById(bid); if (b) { b.click(); return true; } }
  return false;
}, "__ADDBTN__");
await page.waitForTimeout(1800);

const r1 = await oa.typeInto(page, 'input[name="field43293_0"]', __NO__);
// 真 Tab 键：让浏览器自己触发 blur/change，OA 的 onchange 才会把值写进模型
await page.keyboard.press("Tab");
await page.waitForTimeout(400);
const r3 = await oa.typeInto(page, 'input[name="field43295_0"]', __AMT__);
await page.keyboard.press("Tab");
await page.waitForTimeout(400);

// 开票日期是隐藏框，JS 写值 + 事件（此前实测它能存住）
const dset = await page.evaluate((v) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) {
    const e = d.querySelector('input[name="field43294_0"]');
    if (!e) continue;
    e.value = v;
    for (const t of ["input", "change", "blur"]) e.dispatchEvent(new Event(t, { bubbles: true }));
    return e.value;
  }
  return null;
}, __DATE__);
await page.waitForTimeout(600);

const before = await page.evaluate(() => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  const get = (n) => { for (const d of docs) { const e = d.querySelector('input[name="' + n + '"]'); if (e) return e.value; } return null; };
  return { no: get("field43293_0"), cmp: get("field43297_0"), date: get("field43294_0"),
           amt: get("field43295_0"), con: get("field43292_0") };
});

const saved = await oa.saveAndWait(page, task, { timeoutMs: 120000 });
const rid = saved.requestid || "";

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
    return i >= 0 ? t.slice(i, i + 170) : "";
  });
}

return { typed: { no: r1, amt: r3, date: dset }, before, saved, snippet };
"""


def main():
    body = (BODY
            .replace("__WF__", str(pd.WF))
            .replace("__READY__", pd.F["是否为采购类"])
            .replace("__ADDBTN__", pd.EI_ADDBTN)
            .replace("__NO__", '"%s"' % NO)
            .replace("__DATE__", '"%s"' % DATE)
            .replace("__AMT__", '"%s"' % AMOUNT))
    out = run_task(body, timeout=420)

    print("填写结果：", out.get("typed"))
    print("保存前 DOM：", out.get("before"))
    print("保存：", out.get("saved"))
    print("只读页回读：", out.get("snippet") or "（没取到）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
