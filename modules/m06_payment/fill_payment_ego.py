# -*- coding: utf-8 -*-
"""m06 付款申请 · ego 版（workflowid=486901）。

对应旧实现 `fill_payment.py`（Playwright，保留为退路）。
字段编号、明细表结构、文案规则由 `payment_data.py` 提供。

用法：
  python modules/m06_payment/fill_payment_ego.py --row 12              # 干跑
  python modules/m06_payment/fill_payment_ego.py --row 12 --save       # 存草稿
  python modules/m06_payment/fill_payment_ego.py --row 12 --attach-root <项目夹> --attach
"""
import argparse
import json
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from modules.m06_payment import payment_data as pd  # noqa: E402
from oa_common.ego_bridge import run_task  # noqa: E402

JS_BODY = r"""
const { task, page } = await oa.openSpace("m06-付款申请");
const steps = [];
const loginUrl = await oa.login(page, ACCOUNT, PASSWORD);
steps.push("登录");

const formUrl = await oa.gotoAdd(page, __WF__, 'select[name="__READY__"]', { settleMs: 9000 });
steps.push("进表单");

const PLAN = __PLAN__;
const FIELD = __FIELD__;
const PI = __PI__;
const EI = __EI__;
const BANK = __BANK__;
const out = [];
const rec = (name, ok, got) => { out.push({ name, ok: !!ok, got: String(got ?? "").slice(0, 80) }); };

// 标题必须早填：OA 的 changeKeyword 在标题赋值时会重算表单，
// 把明细表（付款信息/电子发票）里已填的文本框冲回默认值（2026-11-08 实测）。
await oa.fillByName(page, "requestname", PLAN.title);
rec("标题(先填)", true, PLAN.title);

async function sel(fid, label) {
  try {
    if (!label) { rec(fid, true, "空值跳过"); return; }
    await oa.selectByLabel(page, fid, label, { settleMs: 400 });
    rec(fid, true, label);
  } catch (e) { rec(fid, false, String(e).slice(0, 100)); }
}

// ── 1. 必填下拉（先「是否为采购类=是」，后「采购类事项类型」有级联）
await oa.selectByLabel(page, FIELD["是否为采购类"], "是", { settleMs: 1500 });
rec("是否为采购类", true, "是");
await sel(FIELD["项目公司类型"], PLAN.company_type);
await sel(FIELD["是否启迪环境相关付款"], PLAN.qidi);
await sel(FIELD["采购类事项类型"], PLAN.item_type);
await sel(FIELD["填报币种"], PLAN.currency);

// ── 2. 金额：真值框不可见，JS 写值 + 派发 input/change/blur 触发 OA 的 checkFloat 与大写
const amtHit = await page.evaluate(([fid, v]) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) {
    const e = d.querySelector('input[name="' + fid + '"]');
    if (!e) continue;
    e.value = v;
    e.dispatchEvent(new Event("input", { bubbles: true }));
    e.dispatchEvent(new Event("change", { bubbles: true }));
    e.dispatchEvent(new Event("blur", { bubbles: true }));
    return e.value;
  }
  return null;
}, [FIELD["填报金额"], PLAN.amount]);
await page.waitForTimeout(1200);
const amtBack = await oa.readRaw(page, 'input[name="' + FIELD["填报金额"] + '"]');
rec("填报金额", String(amtBack || amtHit || "").trim() !== "", "写入=" + PLAN.amount + " 回读=" + (amtBack ?? ""));

// ── 3. 付款单位（放大镜）→ 裁剪银行账号明细，只留序号 2
// 必须走放大镜弹窗：行内联想只写名称、不回填记录 ID
let payer = await oa.pickByBrowser(page, FIELD["付款单位名称"], PLAN.payer).catch((e) => ({ ok: false, err: String(e) }));
// 弹窗一个都没写进去时才退联想法：联想只往显示框写名称、不回填 ID，等于没关联
if (!payer.ok && !payer.name) payer = await oa.pickSuggest(page, FIELD["付款单位名称"], PLAN.payer, { waitMs: 6000 });
rec("放大镜付款单位", !!(payer && payer.id),
    (payer.name || PLAN.payer) + "｜ID=" + (payer.id || "∅") + (payer.id ? "" : "｜未关联：" + (payer.err || "需人工点选")));
if (payer.ok) {
  await page.waitForTimeout(2000);
  const marked = await page.evaluate((keep) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      let tbl = null;
      for (const td of d.querySelectorAll("td")) {
        if ((td.textContent || "").trim() === "银行账号") { tbl = td.closest("table"); break; }
      }
      if (!tbl) continue;
      let n = 0;
      for (const tr of tbl.querySelectorAll("tr")) {
        const cb = tr.querySelector("input[name=check_node_5]");
        if (!cb) continue;
        let seq = "";
        for (const c of tr.querySelectorAll("td")) {
          const t = (c.textContent || "").trim();
          if (/^[0-9]+$/.test(t) && !seq) seq = t;
        }
        if (seq && seq !== keep) { cb.checked = true; n++; }
      }
      return n;
    }
    return -1;
  }, "2");
  if (marked > 0) {
    // 删除会弹 confirm("确定要删除吗?")，而 ego 在 evaluate 期间遇到 dialog 直接报错。
    // 做法：临时把该窗口的 confirm 换成恒真，点完立刻恢复。
    await page.evaluate(() => {
      const docs = [];
      const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
      walk(document);
      for (const d of docs) {
        const w = d.defaultView || window;
        const b = d.querySelector("button[onclick*='deleteRow5']");
        const orig = w.confirm;
        try {
          w.confirm = () => true;
          if (b) { b.click(); return true; }
          if (w.deleteRow5) { w.deleteRow5(5); return true; }
        } finally {
          w.confirm = orig;
        }
      }
      return false;
    });
    await page.waitForTimeout(1500);
  }
  rec("银行明细裁剪", marked >= 0, "勾选 " + marked + " 行，保留序号2");
}

// ── 4. 收款单位（放大镜）
let payee = await oa.pickByBrowser(page, FIELD["收款单位信息"], PLAN.payee).catch((e) => ({ ok: false, err: String(e) }));
if (!payee.ok && !payee.name) payee = await oa.pickSuggest(page, FIELD["收款单位信息"], PLAN.payee, { waitMs: 6000 });
rec("放大镜收款单位", !!(payee && payee.id),
    (payee.name || PLAN.payee) + "｜ID=" + (payee.id || "∅") + (payee.id ? "" : "｜未关联：" + (payee.err || "需人工点选")));

// ── 4b. 银行明细规整（用户 2026-11-08 口径）
//   ① 银行账号/联行号/供应商电话/备注 无数据 → 填一个空格（不留空）
//   ② 银行账号 与 联行号 重复时 → 联行号填空格
// OA 带出的联行号常是 "/" 占位，按空处理。
const bankFix = await page.evaluate((ids) => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  const EMPTY = ["", "/", "-", "无", "／"];
  const read = (id) => {
    for (const d of docs) {
      const e = d.querySelector('input[name="' + id + '_0"]');
      if (e) return (e.value || "").toString();
    }
    return null;
  };
  const acct = read(ids["银行账号"]);
  const bank = read(ids["联行号"]);
  const clean = (k, v) => {
    const s = (v || "").trim();
    if (EMPTY.includes(s)) return "";
    // 账号/联行号少于 9 位视为脏数据（用户 2026-11-08 口径）
    if ((k === "银行账号" || k === "联行号") && s.replace(/\D/g, "").length < 9) return "";
    return s;
  };
  const todo = [];
  for (const k of ["银行账号", "联行号", "供应商电话", "备注"]) {
    const v = clean(k, read(ids[k]));
    let target = v;
    if (k === "联行号" && acct && v && v === clean("银行账号", acct)) target = " ";   // 重复 → 空格
    if (!v) target = " ";                                                // 无数据 → 空格
    if ((read(ids[k]) || "") !== target) todo.push({ k, id: ids[k], v: target });
  }
  return { acct, bank, todo };
}, BANK);

for (const item of bankFix.todo) {
  const r = await oa.typeInto(page, 'input[name="' + item.id + '_0"]', item.v === " " ? " " : item.v);
  bankFix[item.k] = r.ok ? "改" : "改×";
}
rec("银行明细规整", (bankFix.todo || []).length === 0 || !(bankFix.todo || []).some((x) => bankFix[x.k] === "改×"),
    "账号=" + (bankFix.acct || "空") + " 联行号=" + (bankFix.bank || "空") +
    " 改动=" + ((bankFix.todo || []).map((x) => x.k).join(",") || "无"));

// ── 5. 付款信息明细（detail0）：加行 → 费用说明/张数/金额 → 附件
async function jsAddRow(btnId) {
  return page.evaluate((bid) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      const b = d.getElementById(bid) || d.querySelector("button[id='" + bid + "']");
      if (b) { b.click(); return true; }
    }
    return false;
  }, btnId);
}

const added = await jsAddRow("__PI_ADDBTN__");
await page.waitForTimeout(1500);
rec("付款信息加行", added, added ? "已加" : "未找到加行按钮");

const piModes = {};
for (const [k, v] of [["费用说明", PLAN.desc], ["发票张数", String(PLAN.invoices)], ["费用金额", PLAN.amount]]) {
  const r = await oa.typeInto(page, (k === "费用说明" ? 'textarea[name="' : 'input[name="') + PI[k] + '_0"]', String(v));
  piModes[k] = r.mode + (r.ok ? "" : "×");
}
rec("付款信息明细", Object.values(piModes).every((m) => !m.endsWith("×")),
    "说明/张数/金额 写法=" + Object.entries(piModes).map(([k, v]) => k + ":" + v).join(","));
await page.waitForTimeout(800);

// ── 6. 付款信息行附件
if (PLAN.files && PLAN.files.length > 0) {
  try {
    const n = await page.evaluate(() => {
      const docs = [];
      const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
      walk(document);
      for (const d of docs) {
        for (const el of d.querySelectorAll("input[data-ego-upl]")) el.removeAttribute("data-ego-upl");
      }
      for (const d of docs) {
        const h = d.querySelector('input[name="field43272_0"]');
        if (!h) continue;
        const tr = h.closest("tr");
        if (!tr) continue;
        const fis = tr.querySelectorAll('input[type="file"]');
        for (const fi of fis) fi.setAttribute("data-ego-upl", "1");
        return fis.length;
      }
      return 0;
    });
    if (n > 0) {
      await page.setInputFiles('[data-ego-upl="1"]', PLAN.files);
      await page.evaluate(() => {
        const docs = [];
        const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
        walk(document);
        for (const d of docs) {
          try {
            const w = d.defaultView || window;
            if (w.SWFUpload && w.SWFUpload.instances) {
              for (const k in w.SWFUpload.instances) {
                try { const u = w.SWFUpload.instances[k]; if (u.getStats().files_queued > 0) u.startUpload(); } catch (e) {}
              }
            }
          } catch (e) {}
        }
      });
      let docid = "";
      for (let i = 0; i < 60; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        const st = await page.evaluate(() => {
          const docs = [];
          const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
          walk(document);
          for (const d of docs) {
            const h = d.querySelector('input[name="field43272_0"]');
            if (!h) continue;
            const tr = h.closest("tr");
            const t = tr ? (tr.textContent || "").replace(/\s+/g, " ") : "";
            return { docid: h.value || "", busy: /Uploading|Pending/.test(t) };
          }
          return { docid: "", busy: true };
        });
        if (st.docid && st.docid !== "NULL" && !st.busy) { docid = st.docid; break; }
      }
      rec("付款信息附件", !!docid, docid ? "docid=" + docid + " 共" + PLAN.files.length + "件" : "上传未落定");
    } else {
      rec("付款信息附件", false, "该行无 file input");
    }
  } catch (e) {
    rec("付款信息附件", false, String(e).slice(0, 120));
  }
}

// ── 7. 电子发票明细（detail4）：一张发票一行
// 报销人(field43291) 是人员选择器，隐藏框存用户 ID，进表单时 OA 已预填当前经办人，不主动改写
const sameNum = (a, b) => {
  const n = (x) => String(x ?? "").replace(/[,，\s]/g, "").replace(/\.0+$/, "");
  return n(a) === n(b);
};
const sameDate = (a, b) => String(a ?? "").replace(/\D/g, "") === String(b ?? "").replace(/\D/g, "");

// 开票日期是隐藏框（旁边一个日历按钮），只能 JS 写值再派发事件，fill 填不进去
async function setHiddenValue(fid, v) {
  const back = await page.evaluate(([f, val]) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const x of d.querySelectorAll("iframe")) { try { walk(x.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      const e = d.querySelector('input[name="' + f + '"]');
      if (!e) continue;
      e.value = val;
      e.dispatchEvent(new Event("input", { bubbles: true }));
      e.dispatchEvent(new Event("change", { bubbles: true }));
      e.dispatchEvent(new Event("blur", { bubbles: true }));
      return e.value;
    }
    return null;
  }, [fid, v]);
  await page.waitForTimeout(400);
  return back;
}

const INVS = PLAN.inv_list || [];
if (INVS.length) {
  for (let i = 0; i < INVS.length; i++) {
    const it = INVS[i];
    const btnOk = await jsAddRow("__EI_ADDBTN__");
    if (!btnOk) { rec("电子发票加行", false, "未找到加行按钮 __EI_ADDBTN__"); break; }
    await page.waitForTimeout(1200);

    const idx = "_" + i;
    const pairs = [
      ["发票内容", it.content],
      ["发票号码", it.no],
      ["发票号码对比", it.no],
      ["发票金额", it.amount],
    ];
    const modes = {};
    for (const [k, v] of pairs) {
      if (!v) continue;
      // 明细行文本框必须真按键（typeInto）：fill/JS 赋值保存后会被清空
      const r = await oa.typeInto(page, 'input[name="' + EI[k] + idx + '"]', String(v));
      modes[k] = r.mode + (r.ok ? "" : "×");
    }
    if (it.date) await setHiddenValue(EI["开票日期"] + idx, it.date);

    // 读回逐项比对（发票金额 OA 会补零/加千分位，按数值比）
    const gotNo = (await oa.readRaw(page, 'input[name="' + EI["发票号码"] + idx + '"]').catch(() => "")) || "";
    const gotCon = (await oa.readRaw(page, 'input[name="' + EI["发票内容"] + idx + '"]').catch(() => "")) || "";
    const gotAmt = (await oa.readRaw(page, 'input[name="' + EI["发票金额"] + idx + '"]').catch(() => "")) || "";
    const gotDate = (await oa.readRaw(page, 'input[name="' + EI["开票日期"] + idx + '"]').catch(() => "")) || "";
    // 报销人不写，只校验 OA 是否已预填（隐藏框里是用户 ID）
    const gotWho = (await oa.readRaw(page, 'input[name="' + EI["报销人"] + idx + '"]').catch(() => "")) || "";
    const miss = [];
    if (!String(gotWho).trim()) miss.push("报销人");
    // 2026-12-02（P1-09）：号码/日期为空同样算未就位——原来只在"有值且不一致"时才报，
    // 结果"压根没填上"在报告里看起来像正常通过。
    if (!String(it.no || "").trim()) miss.push("号码缺失");
    else if (String(gotNo).trim() !== String(it.no).trim()) miss.push("号码");
    if (!String(it.date || "").trim()) miss.push("日期缺失");
    else if (!sameDate(gotDate, it.date)) miss.push("日期");
    if (it.content && String(gotCon).trim() !== it.content) miss.push("内容");
    if (it.amount && !sameNum(gotAmt, it.amount)) miss.push("金额");
    rec("电子发票" + (i + 1), miss.length === 0,
        "号=" + (String(gotNo).trim() || "-") + " 内容=" + (String(gotCon).trim() || "-") +
        " 额=" + (String(gotAmt).trim() || "-") + " 日期=" + (String(gotDate).trim() || "-") +
        " 报销人=" + (String(gotWho).trim() || "空") +
        " 写法=" + Object.entries(modes).map(([k, v]) => k + ":" + v).join(",") +
        (miss.length ? " 未就位:" + miss.join("/") : ""));
  }
} else {
  rec("电子发票明细", true, "本笔无发票信息，整步跳过");
}

// ── 8. 标题收尾只校验，不再重写（重写会触发 changeKeyword 把明细冲掉）
const titleBack = await oa.readValue(page, 'input#requestname').catch(() => null);
if ((titleBack || "").trim() !== PLAN.title) {
  rec("标题被改", false, "回读=" + String(titleBack || "").trim().slice(0, 40));
} else {
  rec("标题", true, PLAN.title);
}

const base = {
  loginUrl,
  formUrl: String(formUrl).slice(0, 90),
  total: out.length,
  okCount: out.filter((r) => r.ok).length,
  bad: out.filter((r) => !r.ok).map((r) => r.name + "→" + r.got),
  detail: out,
  saved: null,
};
await oa.writeResult(RESULT_PATH, base);

if (__SAVE__) {
  base.saved = await oa.saveAndWait(page, task, { timeoutMs: 120000 });
  await oa.writeResult(RESULT_PATH, base);
}

return base;
"""


def build_body(plan, files, save):
    return (
        JS_BODY.replace("__WF__", pd.WF)
        .replace("__READY__", pd.F["是否为采购类"])
        .replace("__PLAN__", json.dumps({**plan, "files": files}, ensure_ascii=False))
        .replace("__FIELD__", json.dumps(pd.F, ensure_ascii=False))
        .replace("__PI__", json.dumps(pd.PI, ensure_ascii=False))
        .replace("__EI__", json.dumps(pd.EI, ensure_ascii=False))
        .replace("__BANK__", json.dumps(pd.BANK, ensure_ascii=False))
        .replace("__PI_ADDBTN__", pd.PI_ADDBTN)
        .replace("__EI_ADDBTN__", pd.EI_ADDBTN)
        .replace("__SAVE__", "true" if save else "false")
    )


def rec_from_queue(task):
    """队列任务 → 与台账行同形的 rec（供 build_plan 复用）。"""
    p = task.get("payload") or {}
    matter = task.get("matter") or ""
    return {
        "合同名称": f"{matter}合同",
        "收款单位": p.get("seller", ""),
        "付款金额": p.get("amount", ""),
        "采购类事项类型": "货物类采购事项",
        "发票号码": p.get("inv_no", ""),
        "开票日期": p.get("inv_date", ""),
        "费用说明": p.get("desc", ""),
        "发票路径": p.get("invoice_pdf") or task.get("src", ""),
    }


def moneyline_record_queue(task, reqid):
    """金额链登记（队列模式，不需要台账行号）。"""
    from oa_common import moneyline
    p = task.get("payload") or {}
    code, matter = moneyline.resolve_code(task.get("matter", ""), p.get("invoice_pdf", ""))
    if not code:
        print("[金额链] 未能定位项目编号，跳过主档登记")
        return
    moneyline.add_payment(code, matter, p.get("amount") or 0, payee=p.get("seller", ""),
                          nature_src=(p.get("desc", ""), task.get("matter", ""),
                                      Path(p.get("invoice_pdf", "")).name),
                          ledger="queue", row=0, requestid=reqid)
    print(f"[金额链] {code} 付款行已登记（队列任务 {task['id']}）")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--qid", help="队列任务 id（queue.db）；给了就不读台账")
    ap.add_argument("--qdb", help="队列库路径（测试用，默认 config 的 queue.db）")
    ap.add_argument("--attach", action="store_true", help="按 5 必传解析并上传附件")
    ap.add_argument("--attach-files", help="显式指定附件，分号分隔（覆盖 5 必传）")
    ap.add_argument("--attach-root", help="附件搜索根（测试用，默认 config 的归档根）")
    ap.add_argument("--no-attach", action="store_true", help="跳过附件")
    ap.add_argument("--save", action="store_true", help="存草稿（默认只填不保存）")
    ap.add_argument("--invoice", help="发票 PDF，多张用分号分隔；不给则按台账「发票路径」→ 项目夹 发票（简称）.pdf 自动找")
    ap.add_argument("--no-invoice", action="store_true", help="跳过电子发票明细（detail4）")
    ap.add_argument("--inv-no", help="覆盖发票号码")
    ap.add_argument("--inv-date", help="覆盖开票日期（YYYY-MM-DD）")
    ap.add_argument("--inv-amount", help="覆盖发票金额（默认取发票价税合计）")
    ap.add_argument("--inv-content", help="覆盖发票内容（默认合同名去后缀）")
    ap.add_argument("--timeout", type=int, default=420)
    args = ap.parse_args()

    task = None
    if args.qid:
        from oa_common import queue_db as qdb
        task = qdb.get(args.qid, path=args.qdb)
        if not task:
            raise SystemExit(f"队列里没有任务：{args.qid}")
        rec = rec_from_queue(task)
        if not rec["收款单位"] or not rec["付款金额"]:
            raise SystemExit("队列任务缺收款单位或金额（payload 不完整，需先跑 intake 解析）")
    else:
        raise SystemExit("需要 --qid <队列任务>（台账已于 2026-11-12 退役）")
    # 收款单位硬校对（2026-11-26 用户定；2026-12-02 补三个洞）：
    # 洞① 项目夹只在 20_项目 里找，归档项目永远定位不到 → 改用项目编号直查台账
    # 洞② `if _truth and ...` 在供应商为空时整段短路＝不校验 → 空值也拦
    # 洞③ 校验自身异常被吞掉后照发草稿 → 异常按拒绝处理（OA_ALLOW_GATE_ERROR=1 可放行）
    # 不符或无法核对都退出码 5，由 flush 转 needs_human，不建草稿。
    try:
        from oa_common import moneyline as _ml
        from oa_common import supplier_gate as _gate
        _payload = task.get("payload") or {}
        _code, _ = _ml.resolve_code(task.get("matter", ""), _payload.get("invoice_pdf", ""))
        _ok, _truth, _why = _gate.check("付款申请", _code, task.get("matter", ""),
                                        rec.get("收款单位"))
        if not _ok:
            if _truth:
                print(f"[收款单位不符] 队列填「{rec.get('收款单位')}」，项目 [{_code}] "
                      f"供应商为「{_truth}」——中止发草稿，转人工核对"
                      f"（清单：50_记录\\视图\\缺供应商清单.md）")
            else:
                print(f"[收款单位无法核对] 项目 [{_code}] {_why}；"
                      f"队列填「{rec.get('收款单位')}」——中止发草稿"
                      f"（清单：50_记录\\视图\\缺供应商清单.md）")
            raise SystemExit(5)
        print(f"[收款校对] 「{_truth}」✓")
    except SystemExit:
        raise
    except Exception as e:
        if os.environ.get("OA_ALLOW_GATE_ERROR") == "1":
            print(f"[收款校对] 校验异常，已放行（OA_ALLOW_GATE_ERROR=1）：{str(e)[:80]}")
        else:
            print(f"[收款校对] 校验异常，拒绝发草稿：{type(e).__name__}: {str(e)[:80]}")
            raise SystemExit(5)

    plan = pd.build_plan(rec)
    if not plan["payee"] or not plan["amount"]:
        raise SystemExit("台账/队列缺收款单位或付款金额")

    files = []
    missing_attach = ""
    if args.attach_files:
        files = [f.strip() for f in args.attach_files.replace("；", ";").split(";") if f.strip()]
    elif args.attach:
        # 2026-11-25 用户定：项目夹只收签字件，不再把交付区成品回补进来。
        # 附件只从项目夹取（02/05/06 本就该是签字件），缺就按缺件走，不复制生成件。
        _prepay = any(w in (rec.get("费用说明") or "") for w in ("预付", "首付", "定金"))
        if _prepay:
            print("[预付] 预付阶段无验收资料：传 02/05/06 + 付款单 + 发票，不出合并包")
        files, missing = pd.resolve_pay_attachments(plan["项目名"], args.attach_root,
                                                    prepay=_prepay)
        if missing:
            # 用户确认 2026-11-17：缺件不中止——先建草稿拿单号，补齐后只补附件
            missing_attach = "、".join(missing)
            print(f"[缺附件] {missing_attach} —— 先保存草稿，补齐后只补附件")
        files = [str(f) for f in files]      # rglob 返回 Path，进 json 前统一转字符串
        # 统一闸门（用户确认 2026-11-17）：只传 PDF；图片转 PDF；Office 不上传
        from oa_common import upload_doc
        up, skipped = upload_doc.to_pdf(files, tag="m06")
        if skipped:
            print("[跳过] " + upload_doc.describe_skipped(skipped))
        if not up:
            extra = "付款附件（无可上传 PDF）"
            missing_attach = "、".join(x for x in (missing_attach, extra) if x)
            print(f"[缺附件] {extra} —— 先保存草稿")
        files = up
        # 上传名去内部标记（序号/金额/已签字），OA 审核人只看材料名（用户 2026-11-26）
        from oa_common import naming_std as _ns, paths as _pa
        files = [str(_ns.upload_copy(f, _pa.STATE / "upload_tmp" / "m06")) for f in files]

    print(f"合同：{rec['合同名称']}｜收款：{plan['payee']}｜金额：{plan['amount']}")
    print(f"事项类型：{plan['item_type']}｜项目名：{plan['项目名']}")
    print(f"标题：{plan['title']}")

    # 电子发票明细：显式 --invoice > 台账「发票路径」> 项目夹里的 发票（简称）.pdf
    if args.no_invoice:
        pdfs = []
    elif args.invoice:
        pdfs = [Path(x.strip()) for x in args.invoice.replace("；", ";").split(";") if x.strip()]
    else:
        pdfs = pd.resolve_invoice_files(rec, args.attach_root)
        if not pdfs and not (rec.get("发票号码") or rec.get("开票日期")):
            print("[发票] 台账第7/8/10列全空，项目夹里也没找到 发票（简称）.pdf"
                  "—— 要填明细请补台账或加 --invoice <PDF>")
    inv_list = pd.build_invoices(
        rec, pdfs,
        no=args.inv_no or "", date=args.inv_date or "",
        amount=args.inv_amount or "", content=args.inv_content or "",
    )
    plan["inv_list"] = inv_list
    plan["invoices"] = len(inv_list) or 1

    def _num(x):
        try:
            return float(str(x).replace(",", ""))
        except Exception:
            return None

    pay = _num(plan["amount"])
    if inv_list:
        print(f"电子发票：{len(inv_list)} 张")
        for i, it in enumerate(inv_list, 1):
            src = Path(it["file"]).name if it.get("file") else "来自台账/命令行"
            print(f"  {i}. {it['no'] or '∅'}｜{it['date'] or '∅'}｜额 {it['amount'] or '∅'}"
                  f"｜内容 {it['content'] or '∅'}｜{src}")
            inv = _num(it["amount"])
            if pay is not None and inv is not None and abs(inv - pay) > 0.005:
                print(f"     ⚠ 发票金额 ≠ 本次付款金额（分期/尾款时正常，明细仍按发票额填）")
    else:
        print("电子发票：无（detail4 跳过）")

    print(f"附件：{len(files)} 件" + ("（跳过）" if args.no_attach else ""))
    for f in files:
        print(f"  - {Path(f).name}")
    print("-" * 60)

    out = run_task(build_body(plan, files, args.save), timeout=args.timeout)

    for r in out.get("detail", []):
        print(f"[{'ok ' if r.get('ok') else 'ERR'}] {r['name']:12} {r.get('got')}")
    print("-" * 60)
    print(f"填报：{out.get('okCount')}/{out.get('total')}")
    if args.save:
        saved = out.get("saved") or {}
        print("保存：", saved)
        reqid = (saved.get("requestid") if isinstance(saved, dict) else "") or ""
        if isinstance(saved, dict) and saved.get("saved"):
            from oa_common import queue_db as qdb
            p = dict(task.get("payload") or {})
            old_rid = p.get("requestid")
            if old_rid and old_rid != reqid:
                p["requestid_history"] = (list(p.get("requestid_history") or []) + [old_rid])[-5:]
                print(f"[重发] 新单 {reqid}，旧单 {old_rid} 留在 OA（以新单为准）")
            p["requestid"] = reqid
            if missing_attach:
                p["missing_attach"] = missing_attach
            else:
                p.pop("missing_attach", None)
            for f in files:
                qdb.attach(args.qid, "attach", f, path=args.qdb)
            st = "needs_human" if missing_attach else "drafted"
            qdb.transition(args.qid, st, actor="m06",
                           note=(f"requestid={reqid}，缺附件：{missing_attach}" if missing_attach
                                 else f"requestid={reqid}"), payload=p,
                           path=args.qdb)
            print(f"[队列] {args.qid} → {st}（草稿 {reqid or '∅'}）")
            try:
                moneyline_record_queue(task, reqid)
            except Exception as e:
                print(f"[金额链] 登记失败（不影响草稿）：{e}")
        else:
            print("[队列] 未确认保存，跳过回写")
    if missing_attach:
        print(f"[缺附件] 草稿已建，待补：{missing_attach}")
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
