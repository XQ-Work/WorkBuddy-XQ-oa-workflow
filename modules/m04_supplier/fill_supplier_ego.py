# -*- coding: utf-8 -*-
"""m04 供应商建档：ego-browser 版实现（Spec 003）。

与 fill_supplier.py 同字段、同顺序，浏览器层换成 ego。
默认干跑（只填不保存）；--save 才存草稿。
未做：附件上传、写主数据库、回写台账、重复供应商检测。

用法：
    python fill_supplier_ego.py --row 2
    python fill_supplier_ego.py --row 2 --save
"""
import argparse
import json
import sys
from pathlib import Path

_src = Path(__file__).resolve().parents[2]
if str(_src) not in sys.path:
    sys.path.insert(0, str(_src))

from oa_common.ego_bridge import run_task
from modules.m04_supplier import supplier_data

JS_BODY = """
const { task, page } = await oa.openSpace("m04-供应商建档");
const loginUrl = await oa.login(page, ACCOUNT, PASSWORD);
const formUrl = await oa.gotoAdd(page, __WF__, 'input[name="__READY__"]');

const PLAN = __PLAN__;

await oa.applyFields(page, PLAN);
await page.waitForTimeout(4000);

let res = await oa.verifyFields(page, PLAN);
for (let rnd = 0; rnd < 3; rnd++) {
  const badNames = res.filter((r) => !r.ok).map((r) => r.name);
  if (badNames.length === 0) break;
  await page.waitForTimeout(2000);
  await oa.applyFields(page, PLAN.filter((p) => badNames.includes(p.name)));
  await page.waitForTimeout(3000);
  res = await oa.verifyFields(page, PLAN);
}

const bad = res.filter((r) => !r.ok);
const base = {
  loginUrl,
  formUrl: String(formUrl).slice(0, 90),
  total: PLAN.length,
  okCount: res.length - bad.length,
  bad: bad.map((r) => r.desc + "→" + String(r.got).slice(0, 24)),
  detail: res,
  saved: null,
  uploaded: 0,
  uploadErr: "",
};

// 附件在保存之前传（一个多选上传区，6 件套一次塞进去）
const FILES = __FILES__;
if (FILES.length > 0) {
  try {
    base.uploaded = await oa.uploadFiles(page, FILES, { settleMs: 8000 });
  } catch (e) {
    base.uploadErr = String(e).slice(0, 200);
  }
}

await oa.writeResult(RESULT_PATH, base);

if (__SAVE__) {
  // 附件上传后会留下遮罩对话框（#_DialogB…），顶栏「保存」点不到。
  // 先收掉可见的对话框/遮罩再点保存（2026-11-21 实测）。
  base.dialogClosed = await page.evaluate(() => {
    let n = 0;
    document.querySelectorAll('div[id^="_Dialog"], div[class*="dialog"], div[class*="mask"]')
      .forEach((d) => {
        const st = window.getComputedStyle(d);
        if (st.display !== 'none' && st.visibility !== 'hidden' && d.offsetParent !== null) {
          d.style.display = 'none';
          n += 1;
        }
      });
    return n;
  }).catch(() => -1);
  await page.waitForTimeout(800);
  base.saved = await oa.saveAndWait(page, task, { timeoutMs: 90000 });
  await oa.writeResult(RESULT_PATH, base);
}

return base;
"""


def to_db(rec):
    """供应商画像入主数据库（与旧版同字段、同 source）。"""
    from oa_common import db
    conn = db.connect()
    db.upsert_profile(conn, rec["名称"], {
        "category": rec["分类"], "type": rec["所属类型"], "legal_person": rec["法人"],
        "reg_capital": rec["注册资本"], "scope": rec["经营范围"],
        "phone": rec["电话"], "contact": rec["联系人"], "confirm_method": rec["确定方式"],
        "situation": rec["情况说明"], "bank_name": rec["开户行"],
        "bank_addr": rec["开户行地址"], "bank_account": rec["账号"],
        "bank_code": rec["行号"]}, source="建档台账")
    conn.commit()


def rec_from_profile(name):
    """supplier_profile → 建档台账同形 rec（台账退役后的唯一来源）。"""
    from oa_common import db          # 2026-12-01 修：原来漏了这行，--name 一律 NameError
    conn = db.connect()
    p = db.get_profile(conn, name)
    conn.close()
    if not p:
        raise SystemExit(f"supplier_profile 里没有：{name}")
    d = dict(p)
    return {
        "名称": d.get("supplier_name") or name,
        "分类": d.get("category") or "", "所属类型": d.get("type") or "",
        "法人": d.get("legal_person") or "", "注册资本": d.get("reg_capital") or "",
        "经营范围": d.get("scope") or "", "电话": d.get("phone") or "",
        "联系人": d.get("contact") or "", "开户行": d.get("bank_name") or "",
        "开户行地址": d.get("bank_addr") or "", "账号": d.get("bank_account") or "",
        "行号": d.get("bank_code") or "", "确定方式": d.get("confirm_method") or "",
        "情况说明": d.get("situation") or "",
    }


def main():
    ap = argparse.ArgumentParser(description="m04 供应商建档（ego 版）")
    ap.add_argument("--record", help="直接给一条 JSON 记录")
    ap.add_argument("--name", help="供应商全称：从 supplier_profile 读（推荐，2026-11-12）")
    ap.add_argument("--save", action="store_true")
    ap.add_argument("--no-db", action="store_true",
                    help="不写供应商画像到主数据库（默认写）")
    ap.add_argument("--no-annex", action="store_true", help="跳过 6 件套上传")
    ap.add_argument("--annex-dir", help="额外附件目录（默认走 config 的收件箱）")
    ap.add_argument("--annex-dirs", help="附加搜索目录，分号分隔（项目夹/供应商档案自动包含）")
    ap.add_argument("--annex-files", help="显式指定附件，分号分隔，覆盖 6 件套匹配")
    ap.add_argument("--timeout", type=int, default=300)
    args = ap.parse_args()

    if args.name:
        rec = rec_from_profile(args.name)
    elif args.record:
        rec = json.loads(args.record)
        for k in ("名称", "分类", "所属类型", "法人", "注册资本", "经营范围", "电话",
                  "联系人", "开户行", "开户行地址", "账号", "行号", "确定方式", "情况说明"):
            rec.setdefault(k, "")
    else:
        ap.error("需要 --name 或 --record")

    # 2026-12-02（用户定）：必填只有 名称/分类/开户行/账号（分类是 OA 下拉必选、
    # 银行信息是付款要用的），其余有则填、没有不填。
    # 注意：不能靠 JS 的 verifyFields 判——空值也会被当成"写入成功"（实测 18/18 全绿），
    # 必须在 Python 侧按值判，且放在开浏览器之前，省得白跑一趟。
    REQUIRED = ("名称", "分类", "开户行", "账号")
    _lack = [k for k in REQUIRED if not str(rec.get(k) or "").strip()]
    if _lack:
        print(f"[失败] 必填项为空：{'、'.join(_lack)}")
        return 2

    files, missing, where, found = [], [], {}, {}
    if args.annex_files:
        files = [f.strip() for f in args.annex_files.replace("；", ";").split(";") if f.strip()]
        src = "显式指定"
    elif args.no_annex:
        src = "跳过"
    else:
        extra = [x.strip() for x in (args.annex_dirs or "").replace("；", ";").split(";") if x.strip()]
        found, missing, where = supplier_data.match_annex_files(
            rec["名称"], args.annex_dir, extra)
        files = list(found.values())
        src = "6 件套匹配"

    plan = supplier_data.build_plan(rec)
    items = supplier_data.as_js_items(plan)

    # 统一闸门（用户确认 2026-11-17）：只传 PDF；图片转 PDF；Office 不上传。
    # 六件套强制齐（用户确认 2026-12-01，取代 2026-11-21 的「按需收」）：
    # 缺一件就不发草稿，直接退出 3（不建半成品）。flush 已按同一判据预检，
    # 这里是直接跑脚本时的兜底——两处口径必须一致，改一处要同步另一处。
    if missing:
        print(f"[缺附件] 六件套缺 {len(missing)} 件：{'、'.join(missing)}")
        return 3
    if files:
        from oa_common import upload_doc
        up, skipped = upload_doc.to_pdf(files, tag="m04")
        if skipped:
            print("[跳过] " + upload_doc.describe_skipped(skipped))
        files = up

    if not args.no_db:
        try:
            to_db(rec)
            print("[db] 供应商画像已写入主数据库")
        except Exception as e:
            print(f"[db] 画像入库失败（不影响填报）：{e}")

    print(f"供应商：{rec['名称']}｜分类：{rec['分类']}｜填报项：{len(items)}")
    print(f"附件：{src}｜{len(files)} 件" + (f"｜缺：{'、'.join(missing)}" if missing else ""))
    for f in files:
        tag = where.get(next((k for k, v in found.items() if v == f), ""), "") if where else ""
        print(f"  - {Path(f).name}" + (f"　［{tag}］" if tag else ""))
    for k, n, v, d in plan:
        print(f"  {d:8} {str(v)[:40]}")

    body = (
        JS_BODY
        .replace("__WF__", str(supplier_data.WORKFLOW_ID))
        .replace("__READY__", supplier_data.READY_FIELD)
        .replace("__PLAN__", json.dumps(items, ensure_ascii=False))
        .replace("__SAVE__", "true" if args.save else "false")
        .replace("__FILES__", json.dumps(files, ensure_ascii=False))
    )
    out = run_task(body, timeout=args.timeout)

    print("-" * 60)
    print(f"就位 {out['okCount']}/{out['total']}")
    if out["bad"]:
        print("未就位：" + "；".join(out["bad"]))
    # 2026-12-02（用户定）：供应商信息不是必须项，有则填、没有不填。
    # 只有「名称/分类/开户行/账号」是必填（分类是 OA 下拉必选；银行信息是付款要用的），
    # 其余（所属类型、法人、注册资本、经营范围、电话、联系人、开户行地址、行号、
    # 确定方式、情况说明）缺了只提示，不再让整单失败。
    REQUIRED = ("名称", "分类", "开户行", "账号")
    _bad_names = [str(b).split("→")[0].split("：")[0].strip() for b in (out.get("bad") or [])]
    _hard = [b for b in _bad_names if b in REQUIRED]
    _soft = [b for b in _bad_names if b not in REQUIRED]
    if _soft:
        print(f"[提示] 选填项未填（不影响建档）：{'、'.join(_soft)}")
    if out.get("uploadErr"):
        print(f"[ERR] 附件上传：{out['uploadErr']}")
    elif out.get("uploaded"):
        print(f"[ok ] 附件上传：{out['uploaded']} 件")
    if args.save:
        saved = out["saved"] or {}
        print(f"保存：{saved}")
        reqid = (saved.get("requestid") if isinstance(saved, dict) else "") or ""
        if not isinstance(saved, dict) or not saved.get("saved"):
            print("[队列] 未确认保存，跳过；requestid=∅")
        else:
            print(f"[队列] 供应商建档不建任务；requestid={reqid or '∅'}")

    if _hard:
        print(f"[失败] 必填项未填：{'、'.join(_hard)}")
        return 2
    print("\n干跑通过（必填项全就位）" if not args.save else "\n保存完成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
