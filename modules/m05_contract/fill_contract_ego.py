# -*- coding: utf-8 -*-
"""m05 合同会签 · ego 版（workflowid=476402）。

对应旧实现 `fill_contract.py`（Playwright，保留为退路）。
字段编号、级联顺序、文案规则全部由 `contract_data.py` 提供，本文件只负责「怎么点」。

用法：
  python modules/m05_contract/fill_contract_ego.py --row 6             # 干跑（只填不保存）
  python modules/m05_contract/fill_contract_ego.py --row 6 --save      # 存草稿
  python modules/m05_contract/fill_contract_ego.py --row 6 --attach    # 连附件一起传
"""
import argparse
import json
import os
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from modules.m05_contract import contract_data as cd  # noqa: E402
from oa_common.ego_bridge import run_task  # noqa: E402

JS_BODY = r"""
const { task, page } = await oa.openSpace("m05-合同会签");
const steps = [];
const loginUrl = await oa.login(page, ACCOUNT, PASSWORD);
steps.push("登录");

const formUrl = await oa.gotoAdd(page, __WF__, 'select[name="__READY__"]', { settleMs: 9000 });
steps.push("进表单");

const STEPS = __STEPS__;
const POST_STEPS = __POST__;
const out = [];
async function runSteps(list) {
for (const [kind, fid, val] of list) {
  let rec = { kind, fid, ok: false, got: "" };
  try {
    if (kind === "wait") {
      await new Promise((r) => setTimeout(r, Number(fid) * 1000));
      rec.ok = true;
    } else if (kind === "sel") {
      if (!val) { rec.ok = true; rec.got = "空值跳过"; }
      else {
        // 级联子项要先等选项加载完（options>1），否则 selectOption 打在占位项上、
        // 看起来"选了"其实值是空——A 车道排障时踩到（2026-11-13）
        await page.waitForFunction((nm) => {
          const docs = []; const walk = (d) => { docs.push(d); for (const fr of d.querySelectorAll("iframe")) { try { walk(fr.contentDocument); } catch (e) {} } }; walk(document);
          for (const d of docs) { const e = d.querySelector('select[name="' + nm + '"]'); if (e) return e.options.length > 1; }
          return false;
        }, fid, { timeout: 8000 }).catch(() => {});
        await oa.selectByLabel(page, fid, val, { settleMs: 300 });
        // 回读实际值：OA 在后续步骤里会把上游级联重建为空，只有读回来才知道
        const _got = await oa.readValue(page, '[name="' + fid + '"]').catch(() => "");
        rec.got = String(_got ?? "") + (String(_got ?? "") === val ? "" : "  ← 期望 " + val);
        rec.ok = String(_got ?? "") === val;
      }
    } else if (kind === "auto_invest") {
      // 投资类型：只读一次选项，若只有一个非空项就选它
      const picked = await page.evaluate((nm) => {
        const docs = [];
        const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
        walk(document);
        for (const d of docs) {
          const s = d.querySelector('select[name="' + nm + '"]');
          if (!s || s.getClientRects().length === 0) continue;
          const real = Array.from(s.options).filter((o) => o.text.trim() && o.text.trim() !== "投资类型");
          if (real.length === 1) { s.value = real[0].value; s.dispatchEvent(new Event("change", { bubbles: true })); return real[0].text.trim(); }
          return "__multi__:" + real.map((o) => o.text.trim()).join("/");
        }
        return "";
      }, fid);
      rec.ok = !!picked && !String(picked).startsWith("__multi__");
      rec.got = picked;
      // 这一项会触发 OA 重建后续字段区，等一拍再继续，否则下一个 evaluate 撞 stale context
      await page.waitForTimeout(1500);
    } else if (kind === "jsid") {
      const [idv, nm] = val;
      const hit = await page.evaluate(([f, i, n]) => {
        const docs = [];
        const walk = (d) => { docs.push(d); for (const fr of d.querySelectorAll("iframe")) { try { walk(fr.contentDocument); } catch (e) {} } };
        walk(document);
        // 浏览器类字段的 value 框本身是 hidden（可见的是旁边的名称 span），
        // 所以这里不能按可见性筛，取第一个同名即可。
        for (const d of docs) {
          const h = d.querySelector('input[name="' + f + '"]');
          if (!h) continue;
          h.value = i;
          const disp = d.querySelector('input[name="' + f + '__"]');
          if (disp) disp.value = n;
          const sp = d.getElementById(f + "span");
          if (sp) sp.innerHTML = '<span class="e8_showNameClass">' + n + "</span>";
          return h.value;
        }
        return null;
      }, [fid, String(idv), String(nm)]);
      rec.ok = String(hit) === String(idv);
      rec.got = "id=" + hit;
    } else if (kind === "browser") {
      // 必须走放大镜弹窗：行内联想只写名称、不回填记录 ID，保存后字段等于未关联。
      let r = await oa.pickByBrowser(page, fid, val).catch((e) => ({ ok: false, err: String(e) }));
      if (!r.ok) r = await oa.pickSuggest(page, fid, val, { waitMs: 6000 });
      rec.ok = r.ok;
      rec.got = r.ok
        ? (r.name || r.val || "") + "｜ID=" + (r.id || "∅")
        : "失败 cand=" + (r.cand ?? "-") + " typedBy=" + (r.typedBy || "-") + " " + (r.err || "");
    } else if (kind === "txt" || kind === "area") {
      await oa.fillByName(page, fid, val);
      rec.ok = true; rec.got = String(val).slice(0, 60);
    } else {
      rec.got = "未知类型";
    }
  } catch (e) {
    rec.got = String(e).slice(0, 160);
  }
  out.push(rec);
}
}
await runSteps(STEPS);

const base = {
  loginUrl,
  formUrl: String(formUrl).slice(0, 90),
  total: out.length,
  okCount: out.filter((r) => r.ok).length,
  bad: out.filter((r) => !r.ok).map((r) => r.kind + ":" + r.fid + "→" + String(r.got).slice(0, 60)),
  detail: out,
  saved: null,
  uploaded: 0,
  uploadErr: "",
};
await oa.writeResult(RESULT_PATH, base);

__ANNEX_BLOCK__

// 附件上传会让 OA 重建字段区，级联值被清空；存草稿前按依赖顺序再落定一遍。
if (POST_STEPS.length) {
  out.push({ kind: "post", fid: "cascade", ok: true, got: "附件后二次落定" });
  await runSteps(POST_STEPS);
}

__SAVE_BLOCK__

return base;
"""

ANNEX_BLOCK = r"""
// ── 附件：文档上传明细表，3 行（事项审批 / 比价+资质 / 采购合同）
const ANNEX = __ANNEX__;
if (ANNEX.length > 0) {
  // 1) 找「文档上传」表的加行按钮
  const addBtn = await page.evaluate(() => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    for (const d of docs) {
      for (const b of d.querySelectorAll("button[id^='$addbutton']")) {
        const t = b.closest("table");
        if (t && /文档上传/.test(t.textContent || "")) { b.setAttribute("data-ego-add", "1"); return b.id; }
      }
    }
    return "";
  });

  if (!addBtn) {
    base.uploadErr = "未找到文档上传表的加行按钮";
  } else {
    for (let i = 0; i < ANNEX.length; i++) {
      const row = ANNEX[i];
      if (!row.files || row.files.length === 0) continue;
      try {
        // 加行按钮在附件专用 iframe 里，且被多层容器包着，
        // page.click 会判「不可点」超时；直接触发 DOM click（OA 绑的是 onclick，JS 有效）。
        const hit = await page.evaluate(() => {
          const docs = [];
          const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
          walk(document);
          for (const d of docs) {
            for (const b of d.querySelectorAll("button[id^='$addbutton']")) {
              const t = b.closest("table");
              if (t && /文档上传/.test(t.textContent || "")) { b.click(); return b.id; }
            }
          }
          return "";
        });
        if (!hit) throw new Error("找不到文档上传的加行按钮");
        await new Promise((r) => setTimeout(r, 1500));
        // 给该行的 file input 打标记
        const n = await page.evaluate((idx) => {
          const docs = [];
          const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
          walk(document);
          for (const d of docs) {
            for (const el of d.querySelectorAll("input[data-ego-upl]")) el.removeAttribute("data-ego-upl");
          }
          for (const d of docs) {
            const h = d.querySelector('input[name="field54276_' + idx + '"]');
            if (!h) continue;
            const tr = h.closest("tr");
            if (!tr) continue;
            const fis = tr.querySelectorAll('input[type="file"]');
            for (const fi of fis) fi.setAttribute("data-ego-upl", "1");
            return fis.length;
          }
          return 0;
        }, i);
        if (!n) { base.uploadErr += "行" + (i + 1) + "无file input;"; continue; }

        await page.setInputFiles('[data-ego-upl="1"]', row.files);
        // 推 SWFUpload 队列（多文件时首件完成后需再 startUpload）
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
        base.uploaded++;
        steps.push("附件行" + (i + 1) + "已塞" + row.files.length + "件");
      } catch (e) {
        base.uploadErr += "行" + (i + 1) + ":" + String(e).slice(0, 80) + ";";
      }
    }

    // 2) 等全部 docid 落定（最多 90 秒），再填文档名称
    for (let t = 0; t < 90; t++) {
      const st = await page.evaluate((cnt) => {
        const docs = [];
        const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
        walk(document);
        let done = 0, busy = 0, total = 0;
        for (let i = 0; i < cnt; i++) {
          let idv = "", trText = "";
          for (const d of docs) {
            const h = d.querySelector('input[name="field54276_' + i + '"]');
            if (!h) continue;
            idv = h.value || "";
            const tr = h.closest("tr");
            trText = tr ? (tr.textContent || "").replace(/\s+/g, " ") : "";
            break;
          }
          if (!idv && !trText) continue;
          total++;
          if (idv && idv !== "NULL" && !/Uploading|Pending/.test(trText)) done++;
          if (/Uploading|Pending/.test(trText)) busy++;
        }
        return { done, busy, total };
      }, ANNEX.length);
      if (st.total > 0 && st.done >= st.total && st.busy === 0) break;
      await new Promise((r) => setTimeout(r, 1000));
    }

    // 3) 填文档名称
    for (let i = 0; i < ANNEX.length; i++) {
      const nm = ANNEX[i].name;
      if (!nm) continue;
      try {
        await page.evaluate(([idx, name]) => {
          const docs = [];
          const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
          walk(document);
          for (const d of docs) {
            const h = d.querySelector('input[name="field54275_' + idx + '"]');
            if (!h || h.getClientRects().length === 0) continue;
            h.value = name;
            h.dispatchEvent(new Event("input", { bubbles: true }));
            h.dispatchEvent(new Event("change", { bubbles: true }));
            return true;
          }
          return false;
        }, [i, nm]);
      } catch (e) {}
    }
  }
  // 4) 回读每行 docid + 文档名，确认上传真的落定（不是只塞了文件）
  base.annexState = await page.evaluate((cnt) => {
    const docs = [];
    const walk = (d) => { docs.push(d); for (const f of d.querySelectorAll("iframe")) { try { walk(f.contentDocument); } catch (e) {} } };
    walk(document);
    const out = [];
    for (let i = 0; i < cnt; i++) {
      let docid = "", dname = "", busy = false;
      for (const d of docs) {
        const h = d.querySelector('input[name="field54276_' + i + '"]');
        if (!h) continue;
        docid = h.value || "";
        const tr = h.closest("tr");
        busy = tr ? /Uploading|Pending/.test(tr.textContent || "") : false;
        const nm = d.querySelector('input[name="field54275_' + i + '"]');
        if (nm) dname = nm.value || "";
        break;
      }
      out.push({ idx: i + 1, docid, dname, busy });
    }
    return out;
  }, ANNEX.length);

  await oa.writeResult(RESULT_PATH, base);
}
"""

SAVE_BLOCK = r"""
if (__SAVE__) {
  base.saved = await oa.saveAndWait(page, task, { timeoutMs: 90000 });
  await oa.writeResult(RESULT_PATH, base);
}
"""


def build_body(steps, save, annex, post=None):
    body = (
        JS_BODY.replace("__WF__", cd.WF)
        .replace("__READY__", cd.F["所属板块"])
        .replace("__STEPS__", json.dumps(steps, ensure_ascii=False))
        .replace("__POST__", json.dumps(post or [], ensure_ascii=False))
        .replace("__ANNEX_BLOCK__", ANNEX_BLOCK.replace("__ANNEX__", json.dumps(annex, ensure_ascii=False)) if annex else "")
        .replace("__SAVE_BLOCK__", SAVE_BLOCK.replace("__SAVE__", "true" if save else "false"))
    )
    return body


def rec_from_queue(task):
    """队列任务 → 台账行同形 rec（2026-11-12）。"""
    p = task.get("payload") or {}
    return {
        "场景": p.get("scene", ""),
        "合同名称": p.get("name", f"{task.get('matter', '')}合同"),
        "金额": p.get("amount", ""),
        "甲方": p.get("party_a", ""),
        "乙方": p.get("party_b", ""),
        "关联关键词": p.get("keyword", task.get("matter", "")),
        "摘要": p.get("summary", ""),
        "合同路径": p.get("contract_pdf") or task.get("src", ""),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--qid", help="队列任务 id（queue.db）；给了就不读台账")
    ap.add_argument("--qdb", help="队列库路径（测试用）")
    ap.add_argument("--branch", help="分支映射表路径（测试用）")
    ap.add_argument("--save", action="store_true", help="存草稿（默认只填不保存）")
    ap.add_argument("--attach", action="store_true", help="上传 4 件套附件")
    ap.add_argument("--attach-root", help="附件搜索根（测试用；默认按台账合同路径向上找项目夹）")
    ap.add_argument("--no-browser", action="store_true", help="跳过放大镜字段（留人工）")
    ap.add_argument("--scene", help="强制指定合同场景（覆盖 payload 推断值；缺场景时用）")
    ap.add_argument("--timeout", type=int, default=420, help="单次调用超时秒数")
    args = ap.parse_args()

    task = None
    if args.qid:
        from oa_common import queue_db as qdb
        task = qdb.get(args.qid, path=args.qdb)
        if not task:
            raise SystemExit(f"队列里没有任务：{args.qid}")
        rec = rec_from_queue(task)
        if getattr(args, "scene", ""):
            rec["场景"] = args.scene
    else:
        raise SystemExit("需要 --qid <队列任务>（台账已于 2026-11-12 退役）")
    # 乙方硬校对（2026-12-02 全流程验证后新增）：合同会签的「乙方」必须等于本项目真实供应商。
    # 与 m06 收款单位共用 supplier_gate（项目卡供应商为空也拦，不只拦"不一致"）。
    # 合同签错公司比付款填错更严重，所以这一处不能只靠人工复核。
    try:
        from oa_common import moneyline as _ml
        from oa_common import supplier_gate as _gate
        _code = task.get("code") or (_ml.resolve_code(task.get("matter", ""), "") or ("", ""))[0]
        _ok, _truth, _why = _gate.check("合同会签", _code, task.get("matter", ""),
                                        rec.get("乙方"))
        if not _ok:
            if _truth:
                print(f"[乙方不符] 队列填「{rec.get('乙方')}」，项目 [{_code}] "
                      f"供应商为「{_truth}」——中止发草稿"
                      f"（清单：50_记录\\视图\\缺供应商清单.md）")
            else:
                print(f"[乙方无法核对] 项目 [{_code}] {_why}；队列填「{rec.get('乙方')}」"
                      f"——中止发草稿（清单：50_记录\\视图\\缺供应商清单.md）")
            raise SystemExit(5)
        print(f"[乙方校对] 「{_truth}」✓")
    except SystemExit:
        raise
    except Exception as e:
        if os.environ.get("OA_ALLOW_GATE_ERROR") == "1":
            print(f"[乙方校对] 校验异常，已放行（OA_ALLOW_GATE_ERROR=1）：{str(e)[:80]}")
        else:
            print(f"[乙方校对] 校验异常，拒绝发草稿：{type(e).__name__}: {str(e)[:80]}")
            raise SystemExit(5)

    br = cd.read_branch(rec["场景"], args.branch)
    steps = cd.build_steps(rec, br)
    if args.no_browser:
        steps = [s for s in steps if s[0] != "browser"]

    annex = []
    missing_attach = ""
    if args.attach:
        got, missing = cd.resolve_attachments(
            rec.get("关联关键词") or "",
            root=args.attach_root,
            contract_path=rec.get("合同路径") if not args.attach_root else None,
        )
        if missing:
            # 用户确认 2026-11-17：缺件不再中止——先建草稿拿单号，补齐后只补附件
            missing_attach = "、".join(missing)
            print(f"[缺附件] {missing_attach} —— 先保存草稿，补齐后只补附件")
        annex = cd.attach_plan(rec, got)
        # 统一闸门（用户确认 2026-11-17）：只传 PDF；图片转 PDF；Office 不上传
        from oa_common import upload_doc
        for a in annex:
            up, skipped = upload_doc.to_pdf(a["files"], tag="m05")
            if skipped:
                print(f"[跳过] 附件[{a['name']}]：" + upload_doc.describe_skipped(skipped))
            a["files"] = up
        empty = [a["name"] for a in annex if not a["files"]]
        if empty:
            extra = "、".join(empty)
            missing_attach = "、".join(x for x in (missing_attach, extra) if x)
            print(f"[缺附件] {extra} 没有可上传的 PDF（Office 需先转 PDF）—— 先保存草稿")

    print(f"场景：{rec['场景']}｜合同：{rec['合同名称']}｜金额：{rec['金额']}")
    print(f"标题：{cd.title_of(rec)}")
    print(f"填报项：{len(steps)}" + (f"｜附件行：{len(annex)}" if annex else "｜附件：跳过"))
    for a in annex:
        print(f"  附件[{a['name']}]：{len(a['files'])} 件")
    print("-" * 60)

    post = cd.cascade_steps(rec, br) if args.save else []   # 只有存草稿才需要二次落定
    out = run_task(build_body(steps, args.save, annex, post), timeout=args.timeout)

    for r in out.get("detail", []):
        flag = "ok " if r.get("ok") else "ERR"
        print(f"[{flag}] {r['kind']:12} {r['fid']:14} {str(r.get('got'))[:70]}")

    print("-" * 60)
    print(f"填报：{out.get('okCount')}/{out.get('total')}")
    if out.get("bad"):
        print("失败项：")
        for b in out["bad"]:
            print("  -", b)
    if out.get("uploadErr"):
        print("附件错误：", out["uploadErr"])
    elif annex:
        print(f"附件行：{out.get('uploaded')} 已塞入")
    for a in out.get("annexState") or []:
        flag = "ok " if a.get("docid") and not a.get("busy") else "ERR"
        print(f"[{flag}] 附件{a['idx']}  docid={a.get('docid') or '∅'}  名称={a.get('dname') or '∅'}")
    if args.save:
        saved = out.get("saved") or {}
        print("保存：", saved)
        reqid = (saved.get("requestid") if isinstance(saved, dict) else "") or ""
        if isinstance(saved, dict) and saved.get("saved") and args.qid:
            from oa_common import queue_db as qdb
            p2 = dict(task.get("payload") or {})
            p2["requestid"] = reqid
            old_rid = p2.get("requestid")
            if old_rid and old_rid != reqid:
                p2["requestid_history"] = (list(p2.get("requestid_history") or []) + [old_rid])[-5:]
                print(f"[重发] 新单 {reqid}，旧单 {old_rid} 留在 OA（以新单为准）")
            p2["requestid"] = reqid
            if missing_attach:
                p2["missing_attach"] = missing_attach
            else:
                p2.pop("missing_attach", None)
            st = "needs_human" if missing_attach else "drafted"
            qdb.transition(args.qid, st, actor="m05",
                           note=(f"requestid={reqid}，缺附件：{missing_attach}" if missing_attach
                                 else f"requestid={reqid}"),
                           payload=p2, path=args.qdb)
            for a in annex:
                if a.get("path"):
                    qdb.attach(args.qid, "attach", a["path"], path=args.qdb)
            print(f"[队列] {args.qid} → {st}（草稿 {reqid or '∅'}）")
        else:
            print("[队列] 未确认保存或非队列任务，跳过回写")
    if missing_attach:
        print(f"[缺附件] 草稿已建，待补：{missing_attach}")
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(main())
