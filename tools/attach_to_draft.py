# -*- coding: utf-8 -*-
"""给已有草稿补附件（2026-11-18 实测：保存后单号不变）。

前提（踩过一次）：**附件是明细表每行的「附件上传」列**，不是表单底部的独立字段。
付款申请这类草稿如果一行明细都没有，附件区根本不存在，传什么都不会进列表。
遇到“传了没反应”，先看那一行明细有没有建。

用法：
    python tools/attach_to_draft.py --requestid 2429323 --files "a.pdf;b.pdf"
    python tools/attach_to_draft.py --requestid 2429323 --files "a.pdf" --no-save   # 只传不保存
    python tools/attach_to_draft.py --requestid 2429323 --user-id 1925 --qid <队列id>

给 --qid 时，成功后把队列任务的 missing_attach 清掉（补件闭环）。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common.ego_bridge import run_task  # noqa: E402

BODY = r"""
const { task, page } = await oa.openSpace("草稿补附件");
await oa.login(page, ACCOUNT, PASSWORD);

// 读附件区文本：优先按附件表前缀，取不到就退化为整页文本
const readAnnex = async () => page.evaluate(() => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) {
    const t = d.querySelector('table[id*="_tab"][id*="field"]');
    if (t) { const td = t.closest("td"); return (td ? td.innerText : t.innerText).replace(/\s+/g, " ").slice(0, 240); }
  }
  return "";
});

await oa.openDraft(page, __RID__, { userId: __UID__ });
const before = await readAnnex();

let upErr = "";
try {
  await oa.uploadFiles(page, __FILES__, { settleMs: __SETTLE__ });
} catch (e) { upErr = String(e).slice(0, 160); }
const afterUp = await readAnnex();

let saved = { saved: false, requestid: "", signal: "skipped" };
if (__SAVE__) {
  saved = await oa.saveAndWait(page, task, { timeoutMs: 60000 });
  await oa.openDraft(page, __RID__, { userId: __UID__ });
}
const after = await readAnnex();
return { before, upErr, afterUp, saved, after };
"""


def main():
    ap = argparse.ArgumentParser(description="给已有草稿补附件（不重填表单）")
    ap.add_argument("--requestid", required=True, help="草稿单号")
    ap.add_argument("--files", required=True, help="附件路径，分号分隔")
    ap.add_argument("--user-id", default="1925", help="f_weaver_belongto_userid（默认 1925=肖桥）")
    ap.add_argument("--qid", help="队列任务 id；成功后清 missing_attach")
    ap.add_argument("--qdb", help="队列库路径（测试用）")
    ap.add_argument("--no-save", action="store_true", help="只上传不保存（预览用）")
    ap.add_argument("--settle", type=int, default=8000, help="上传后等待毫秒")
    ap.add_argument("--timeout", type=int, default=420)
    a = ap.parse_args()

    raw = [f.strip() for f in a.files.replace("；", ";").split(";") if f.strip()]
    missing = [f for f in raw if not Path(f).exists()]
    if missing:
        raise SystemExit("文件不存在：" + "、".join(missing))
    # 必须转绝对路径：浏览器 setInputFiles 不认相对路径（2026-11-25 实测报
    # "requires absolute file paths"，且失败后仍保存、仍清了 missing_attach）
    files = [str(Path(f).resolve()) for f in raw]

    body = (BODY.replace("__RID__", json.dumps(a.requestid))
                .replace("__UID__", json.dumps(a.user_id))
                .replace("__FILES__", json.dumps(files, ensure_ascii=False))
                .replace("__SETTLE__", str(a.settle))
                .replace("__SAVE__", "false" if a.no_save else "true"))
    out = run_task(body, timeout=a.timeout)

    print("附件区（传前）:", out.get("before"))
    if out.get("upErr"):
        print("[ERR] 上传:", out["upErr"])
    print("附件区（传后）:", out.get("afterUp"))
    saved = out.get("saved") or {}
    if not a.no_save:
        rid = saved.get("requestid") or ""
        print(f"保存：{'成功' if saved.get('saved') else '失败'}  单号={rid or '∅'}")
        if rid and str(rid) != str(a.requestid):
            print(f"[注意] 单号变了：{a.requestid} → {rid}（预期应不变）")
        print("附件区（重开后）:", out.get("after"))

    # 成功判据要三重：没报错 + 保存成功 + **重开草稿后附件区还能看到文件**
    # 实测过「传后可见、保存后重开为空」——附件没落进明细行，等于没补（2026-11-25）
    names = [Path(f).name for f in files]
    showed_after = all(n in (out.get("after") or "") for n in names)
    ok = (not out.get("upErr")) and (bool(saved.get("saved")) or a.no_save)
    if not a.no_save and not showed_after:
        ok = False
        print("[警告] 保存后重开附件区看不到文件：附件未真正落到草稿，missing_attach 不清")
    if ok and a.qid:
        from oa_common import queue_db as qdb
        p = dict((qdb.get(a.qid, path=a.qdb) or {}).get("payload") or {})
        p.pop("missing_attach", None)
        qdb.touch(a.qid, payload=p, actor="attach", note="附件已补齐", path=a.qdb)
        print(f"[队列] {a.qid} 已清 missing_attach")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
