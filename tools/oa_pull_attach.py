# -*- coding: utf-8 -*-
"""按 OA 流程号拉附件到项目夹（半路接手补件用，用户 2026-11-23 定）。

中途接手的项目本地缺历史件，但 OA 流程的上传区里往往挂全了
（申购单挂在「事项审批」流程里）。手工一个个下太慢。

用法：
    python tools/oa_pull_attach.py 2415627                     # 事项名从附件名取
    python tools/oa_pull_attach.py 2415627 --matter 厌氧区推流器桨叶
    python tools/oa_pull_attach.py 2415627 --dry               # 只列附件，不下
    python tools/oa_pull_attach.py 2415627 --stage 01_申购单    # 强制落到某阶段

落位：附件名能认出材料类型 → 对应阶段夹；认不出 → 其他\\。文件名保持原样，重名加 _2。

实现要点：列表与下载放在**同一个浏览器会话**里做——单独起会话只 login 不 goto 时，
页面停在 about:blank，`fetch("/weaver/...")` 会报 Failed to parse URL（2026-11-23 实测）。
"""
from __future__ import annotations

import argparse
import base64
import re
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from oa_common import archive                       # noqa: E402
from oa_common.ego_bridge import run_task           # noqa: E402

PULL_JS = r"""
const { task, page } = await oa.openSpace("拉附件");
await oa.login(page, ACCOUNT, PASSWORD);
await page.goto("http://oa.tus-sound.com/workflow/request/ViewRequest.jsp?requestid=__RID__",
                { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(5000);
await page.evaluate(() => {
  const el = [...document.querySelectorAll("a,span,td,li")]
             .find(e => (e.innerText || "").trim() === "流程表单");
  if (el) el.click();
});
await page.waitForTimeout(5000);

const atts = await page.evaluate(() => {
  const seen = new Set(), rows = [];
  const walk = (d) => {
    for (const a of d.querySelectorAll("a")) {
      const t = (a.innerText || "").trim();
      const oc = a.getAttribute("onclick") || "";
      if (oc.indexOf("openDocExt") < 0) continue;
      const seg = oc.substring(oc.indexOf("openDocExt"));
      const nums = seg.match(/\d+/g) || [];
      const key = nums.length >= 3 ? nums[2] : "";
      if (!key || seen.has(key)) continue;
      seen.add(key);
      rows.push({ name: t, fileid: key });
    }
    for (const f of d.querySelectorAll("iframe")) {
      try { walk(f.contentDocument); } catch (e) {}
    }
  };
  walk(document);
  return rows;
});

// 下载必须在页面上下文里做（脚本层没有文档 base）；
// 且一次 evaluate 只下一个——单个 evaluate 有 15 秒上限，6 个附件一起下会超时（2026-11-23 实测）
const got = [];
for (const a of atts) {
  const one = await page.evaluate(async (info) => {
    try {
      const r = await fetch("/weaver/weaver.file.FileDownload?fileid=" + info.fileid + "&download=1",
                            { credentials: "include" });
      if (!r.ok) return { name: info.name, error: "http-" + r.status };
      const buf = new Uint8Array(await r.arrayBuffer());
      let bin = "";
      const CH = 0x8000;
      for (let i = 0; i < buf.length; i += CH) {
        bin += String.fromCharCode.apply(null, buf.subarray(i, i + CH));
      }
      return { name: info.name, fileid: info.fileid, size: buf.length, b64: btoa(bin) };
    } catch (e) {
      return { name: info.name, error: String(e).slice(0, 80) };
    }
  }, { fileid: a.fileid, name: a.name });
  got.push(one);
}
return { rid: "__RID__", atts: got };
"""


def _stage_of(name, forced=""):
    if forced:
        return forced
    try:
        from intake_all import classify
        from oa_common import naming_std as ns
        plan, _err = classify(Path(name).stem)
        if plan:
            return ns.stage_dir(plan[0], Path(name).suffix) or "其他"
    except Exception:
        pass
    return "其他"


def main():
    ap = argparse.ArgumentParser(description="按流程号拉附件到项目夹")
    ap.add_argument("rid")
    ap.add_argument("--matter", default="", help="事项名（默认从附件名里的括号猜）")
    ap.add_argument("--stage", default="", help="强制落到某个阶段夹")
    ap.add_argument("--proj", default="", help="直接指定项目夹绝对路径（已完成/归档子目录用）")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()

    out = run_task(PULL_JS.replace("__RID__", str(a.rid)), timeout=600)
    atts = out.get("atts") or []
    if not atts:
        print("该流程没有可下载的附件")
        return 1

    print(f"流程 {a.rid} 附件 {len(atts)} 个：")
    for x in atts:
        tail = f"{x['size']:,} B" if x.get("size") else f"失败：{x.get('error')}"
        print(f"  {x['name']}  {tail}")

    matter = a.matter
    if not matter:
        t = " ".join(x["name"] for x in atts)
        m = re.search(r"[（(]([^（）()]{2,24})[）)]", t)
        matter = m.group(1) if m else ""
    proj = Path(a.proj) if a.proj else (archive.project_dir(matter, create=False) if matter else None)
    if proj is None or not Path(proj).is_dir():
        print(f"定位不到项目夹（事项={matter!r}），请用 --matter 或 --proj 指定")
        return 2
    print(f"目标项目：{proj.name}")
    if a.dry:
        for x in atts:
            print(f"  [干跑] {x['name']} -> {_stage_of(x['name'], a.stage)}")
        return 0

    ok = 0
    for x in atts:
        if not x.get("size"):
            continue
        stage = _stage_of(x["name"], a.stage)
        d = proj / stage
        d.mkdir(parents=True, exist_ok=True)
        dst = d / x["name"]
        if dst.exists():
            print(f"  - 跳过 {x['name']}（项目里已有）")
            continue
        # 同名但带阶段序号的也算已有（项目夹里的规范名不带原名）
        _short = proj.name.split("-", 1)[-1]
        if any(p.name.endswith(".pdf") and _short in p.name and Path(x["name"]).stem.split("（")[0] in p.name
               for p in d.glob("*.pdf")):
            print(f"  - 跳过 {x['name']}（已有同类件）")
            continue
        dst.write_bytes(base64.b64decode(x["b64"]))
        print(f"  ✓ {x['name']} -> {stage}")
        ok += 1
    print(f"完成：落位 {ok} 个")
    return 0


if __name__ == "__main__":
    sys.exit(main())
