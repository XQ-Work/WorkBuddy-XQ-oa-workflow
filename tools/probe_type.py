# -*- coding: utf-8 -*-
"""探针：确认 ego 的 page 有没有「真敲键」能力，并看文本框的 span 是否随输入更新。

背景：detail4/detail0 的文本框填完 DOM 有值、保存后全空；隐藏字段却存住了。
怀疑 ego 的 page.fill 也是 JS 赋值，OA 的模型没跟着走，需要真按键事件。

用法：python tools/probe_type.py
"""
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from modules.m06_payment import payment_data as pd  # noqa: E402
from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const { task, page } = await oa.openSpace("m06-敲键");
await oa.login(page, ACCOUNT, PASSWORD);
await oa.gotoAdd(page, __WF__, 'select[name="__READY__"]', { settleMs: 9000 });

await page.evaluate((bid) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) { const b = d.getElementById(bid); if (b) { b.click(); return true; } }
  return false;
}, "EI_ADDBTN");
await page.waitForTimeout(2000);

const SEL = 'input[name="field43293_0"]';
const VAL = "26422000003440605771";

// 1) 有哪些可用的 page 方法
const methods = [];
for (const k of ["fill", "type", "press", "keyboard", "click", "evaluate", "goto", "focus", "dispatchEvent", "insertText", "setInputFiles", "waitForTimeout", "locator"]) {
  methods.push(k + ":" + (typeof page[k]));
}

const read = async () => page.evaluate((sel) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) {
    const e = d.querySelector(sel);
    if (!e) continue;
    const sp = d.querySelector("[id$='field43293_0span'], [id='field43293_0span']");
    return { val: e.value, span: sp ? (sp.textContent || "").trim() : "(无span)" };
  }
  return null;
}, SEL);

// 2) 先看 fill 之后 span 是否更新
let afterFill = null;
try { await page.fill(SEL, VAL); afterFill = await read(); } catch (e) { afterFill = { err: String(e).slice(0, 80) }; }

// 3) 清空，再试 type（真按键）
let afterType = null;
try {
  await page.fill(SEL, "");
  if (typeof page.type === "function") {
    await page.click(SEL);
    await page.type(SEL, VAL, { delay: 12 });
    afterType = await read();
  } else {
    afterType = { skip: "page.type 不存在" };
  }
} catch (e) { afterType = { err: String(e).slice(0, 100) }; }

return { methods, afterFill, afterType };
"""


def main():
    body = (BODY
            .replace("__WF__", str(pd.WF))
            .replace("__READY__", pd.F["是否为采购类"])
            .replace("EI_ADDBTN", pd.EI_ADDBTN))
    out = run_task(body, timeout=330)
    print("page 方法：", json.dumps(out.get("methods"), ensure_ascii=False))
    print("fill 后：", json.dumps(out.get("afterFill"), ensure_ascii=False))
    print("type 后：", json.dumps(out.get("afterType"), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
