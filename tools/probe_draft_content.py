# -*- coding: utf-8 -*-
"""探针：读草稿编辑页（AddRequest + requestid）里带出的字段与附件。只读。

用法：
    python tools/probe_draft_content.py --requestid 2429323 --workflow 486901
"""
import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const { task, page } = await oa.openSpace("m06-草稿查看");
await oa.login(page, ACCOUNT, PASSWORD);
const url = "http://oa.tus-sound.com/workflow/request/AddRequest.jsp?workflowid="
          + String(__WF__) + "&requestid=" + String(__RID__) + "&isagent=0&beagenter=0";
await page.goto(url, { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(7000);

const info = await page.evaluate(() => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);

  let txt = "";
  for (const d of docs) txt += " " + (d.body ? d.body.innerText : "");
  txt = txt.replace(/\s+/g, " ");

  // 附件区：找「附件」后的一段文本
  const i = txt.indexOf("附件");
  const attachSeg = i >= 0 ? txt.slice(i, i + 320) : "";

  // 附件条数：统计附件区里的删除按钮 / 文件行
  let attachRows = 0;
  for (const d of docs) {
    attachRows += d.querySelectorAll("a[onclick*='deleteDoc'], a[onclick*='DeleteDoc'], .e8_attach_item, tr[id*='doc']").length;
  }

  // 关键字段
  const fields = {};
  const want = { "requestname": "流程标题", "field42894": "币种", "field43293_0": "填报金额" };
  for (const d of docs) {
    for (const k of Object.keys(want)) {
      const el = d.querySelector(`[name="${k}"]`);
      if (el && !(k in fields)) fields[want[k]] = el.value;
    }
    // 金额/收款单位这类没有固定 name 的，抓所有可见 input 的前若干
  }
  const inputs = [];
  for (const d of docs) {
    for (const el of d.querySelectorAll("input[type=text][name]")) {
      if (inputs.length >= 14) break;
      if (el.value && el.value.trim()) inputs.push(el.name + "=" + String(el.value).slice(0, 24));
    }
  }
  return { url: String(location.href).slice(0, 140), len: txt.length,
           attachSeg, attachRows, fields, inputs };
});
return { info };
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--requestid", required=True)
    ap.add_argument("--workflow", default="486901")
    ap.add_argument("--timeout", type=int, default=420)
    a = ap.parse_args()

    body = BODY.replace("__WF__", json.dumps(a.workflow)).replace("__RID__", json.dumps(a.requestid))
    out = run_task(body, timeout=a.timeout)
    info = out.get("info") or {}
    print(f"URL: {info.get('url')}  文本{info.get('len')}字")
    print(f"附件行数(估算): {info.get('attachRows')}")
    print(f"字段: {json.dumps(info.get('fields'), ensure_ascii=False)}")
    print(f"有值输入框: {info.get('inputs')}")
    print("附件区文本:")
    print(" ", info.get("attachSeg"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
