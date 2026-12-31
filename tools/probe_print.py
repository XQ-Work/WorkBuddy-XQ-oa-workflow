# -*- coding: utf-8 -*-
"""探针：OA 表单打 PDF（P0，只读）。

结论（2026-11-19 第一轮）：
  · ego 的 page 没有 `pdf()` / `addInitScript()`；
  · 但有 `page.cdp(method, params)`，可直调 CDP `Page.printToPDF`；
  · `PrintRequest.jsp?isprint=1` 会自己调 `window.print()`，页面 JS 卡住（evaluate 15s 超时），
    所以**不要在这个页面 evaluate**，跳转后直接走 CDP 出 PDF。

用法：
    python tools/probe_print.py --requestid 2429323
"""
import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const fs = await import("node:fs/promises");
const { task, page } = await oa.openSpace("表单打印探路");
await oa.login(page, ACCOUNT, PASSWORD);

const rid = String(__RID__);
// 先落查看页（referer 要求，编辑页那边踩过）
await page.goto("http://oa.tus-sound.com/workflow/request/ViewRequest.jsp?requestid=" + rid,
                { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(6000);
const viewInfo = await page.evaluate(() => ({
  len: (document.body ? document.body.innerText : "").replace(/\s+/g, " ").length,
  head: (document.body ? document.body.innerText : "").replace(/\s+/g, " ").slice(0, 160),
}));

// 跳打印页：用 evaluate 设 location（保留 referer）；之后不再 evaluate
const url = "http://oa.tus-sound.com/workflow/request/PrintRequest.jsp?"
          + "f_weaver_belongto_userid=" + String(__UID__) + "&f_weaver_belongto_usertype=0"
          + "&requestid=" + rid + "&isprint=1&fromFlowDoc=1";
await page.evaluate((u) => { window.location.href = u; }, url).catch(() => {});
await page.waitForTimeout(9000);

let pdfErr = "", bytes = 0;
try {
  const res = await page.cdp("Page.printToPDF", {
    printBackground: true,
    paperWidth: 8.27, paperHeight: 11.69,      // A4，英寸
    marginTop: 0.39, marginBottom: 0.39, marginLeft: 0.39, marginRight: 0.39,
    preferCSSPageSize: false,
  });
  const b64 = res && (res.data || res);
  const buf = Buffer.from(b64, "base64");
  await fs.writeFile(__OUT__, buf);
  bytes = buf.length;
} catch (e) { pdfErr = String(e).slice(0, 200); }

return { viewInfo, pdfErr, bytes };
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--requestid", required=True)
    ap.add_argument("--user-id", default="1925")
    ap.add_argument("--timeout", type=int, default=360)
    a = ap.parse_args()

    out = Path(BASE) / "50_记录" / "生成暂存" / "_print_test.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)

    body = (BODY.replace("__RID__", json.dumps(a.requestid))
                .replace("__UID__", json.dumps(a.user_id))
                .replace("__OUT__", json.dumps(str(out).replace("\\", "/"))))
    res = run_task(body, timeout=a.timeout)

    print("查看页:", json.dumps(res.get("viewInfo"), ensure_ascii=False)[:200])
    print("PDF 错误:", res.get("pdfErr") or "无")
    print("字节数:", res.get("bytes"), "| 文件存在:", out.exists(),
          f"{out.stat().st_size // 1024} KB" if out.exists() else "")
    if out.exists():
        try:
            import pymupdf
            d = pymupdf.open(str(out))
            print("页数:", d.page_count)
            print("首页文字:", (d[0].get_text() or "")[:120].replace("\n", " | "))
            d.close()
        except Exception as e:
            print("读页数失败:", e)
    return 0


if __name__ == "__main__":
    sys.exit(main())
