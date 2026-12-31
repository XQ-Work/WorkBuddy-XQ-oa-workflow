# -*- coding: utf-8 -*-
"""m02 事项审批：ego-browser 版实现（Spec 002）。

与 fill_oa.py 同参数、同字段、同文案，只把浏览器层换成 ego。
默认干跑（只填不保存），--save 才点保存，且只存草稿。

用法：
    python fill_oa_ego.py --row 4              # 干跑，填完读回比对
    python fill_oa_ego.py --row 4 --save       # 填完存草稿并取 requestid
    python fill_oa_ego.py --record '{"事由": ...}'
"""
import argparse
import json
import sys
from pathlib import Path

_here = Path(__file__).resolve()
_src = _here.parents[2]
if str(_src) not in sys.path:
    sys.path.insert(0, str(_src))

from oa_common.ego_bridge import run_task
from modules.m02_shxiang import oa_data

from oa_common import form_fields as _ff

WORKFLOW_ID = int(_ff.workflow("m02"))
_F02 = _ff.F("m02")
FIELD_AMOUNT = _F02["填报金额"]
FIELD_TYPE = _F02["采购类事项类型"]
FIELD_OVERVIEW = _F02["概述"]
FIELD_CONTENT = _F02["内容"]

JS_BODY = """
const { task, page } = await oa.openSpace("m02-事项审批");
const loginUrl = await oa.login(page, ACCOUNT, PASSWORD);
const formUrl = await oa.gotoAdd(page, __WF__);

const TITLE = __TITLE__;
const AMOUNT = __AMOUNT__;
const TYPE = __TYPE__;
const OVERVIEW = __OVERVIEW__;
const CONTENT = __CONTENT__;

const steps = [];

await oa.fill(page, 'input#requestname', TITLE);
steps.push("填标题");

if (AMOUNT) {
  await oa.fill(page, 'input[name="__FA__"]', AMOUNT);
  steps.push("填金额");
}

// 下拉选项异步加载：等到有非空项
let ready = false;
for (let i = 0; i < 15; i++) {
  const opts = (await oa.readOptions(page, 'select[name="__FT__"]')).filter((t) => t);
  if (opts.length > 0) { ready = true; break; }
  await page.waitForTimeout(1000);
}
if (!ready) throw new Error("事项类型下拉未加载出选项");

let typeErr = "";
try {
  await oa.selectText(page, 'select[name="__FT__"]', TYPE);
} catch (e) {
  typeErr = String(e).slice(0, 160);
  const opts = await oa.readOptions(page, 'select[name="__FT__"]');
  const idx = opts.findIndex((t) => t && (t.includes(TYPE) || TYPE.includes(t)));
  if (idx < 0) throw new Error("选不到事项类型「" + TYPE + "」，现有：" + opts.join("/"));
  await oa.selectIndex(page, 'select[name="__FT__"]', idx);
}
steps.push("选事项类型" + (typeErr ? "(按包含匹配)" : ""));

await oa.fill(page, 'textarea[name="__FO__"]', OVERVIEW);
steps.push("填事项概述");
await oa.fill(page, 'textarea[name="__FC__"]', CONTENT);
steps.push("填事项内容");

const back = {
  title: await oa.readValue(page, 'input#requestname'),
  amount: await oa.readValue(page, 'input[name="__FA__"]'),
  type: await oa.readValue(page, 'select[name="__FT__"]'),
  overview: await oa.readValue(page, 'textarea[name="__FO__"]'),
  content: await oa.readValue(page, 'textarea[name="__FC__"]'),
};

const base = { loginUrl, formUrl, steps, back, saved: null, uploaded: 0, uploadErr: "" };

// 附件必须在保存之前传，否则草稿里没有附件。
// 上传器会重载子 frame，这里用 Node 侧延时让它收敛（见 oa.uploadFiles）。
const FILES = __FILES__;
if (FILES.length > 0) {
  try {
    base.uploaded = await oa.uploadFiles(page, FILES, { settleMs: 6000 });
    steps.push("上传附件:" + base.uploaded);
  } catch (e) {
    base.uploadErr = String(e).slice(0, 200);
    steps.push("上传附件失败");
  }
}

// 先把阶段性结果落盘：万后面对保存崩了，字段与附件数量仍能取回
await oa.writeResult(RESULT_PATH, base);

if (__SAVE__) {
  base.saved = await oa.saveAndWait(page, task, { timeoutMs: 90000 });
  steps.push("保存:" + base.saved.signal);
  await oa.writeResult(RESULT_PATH, base);
}

return base;
"""


def build_body(title, amount, typ, overview, content, save, files):
    return (
        JS_BODY
        .replace("__WF__", str(WORKFLOW_ID))
        .replace("__FA__", FIELD_AMOUNT)
        .replace("__FT__", FIELD_TYPE)
        .replace("__FO__", FIELD_OVERVIEW)
        .replace("__FC__", FIELD_CONTENT)
        .replace("__TITLE__", json.dumps(title, ensure_ascii=False))
        .replace("__AMOUNT__", json.dumps(amount, ensure_ascii=False))
        .replace("__TYPE__", json.dumps(typ, ensure_ascii=False))
        .replace("__OVERVIEW__", json.dumps(overview, ensure_ascii=False))
        .replace("__CONTENT__", json.dumps(content, ensure_ascii=False))
        .replace("__SAVE__", "true" if save else "false")
        .replace("__FILES__", json.dumps(files, ensure_ascii=False))
    )


def _queue_stale_draft(rid, matter=""):
    """登记「重发后遗留的旧草稿」（2026-12-02，P3-02）。按 rid 去重，落 jsonl。"""
    import datetime as _dt
    try:
        from oa_common import paths
        f = Path(paths.DATA) / "50_记录" / "视图" / "待删草稿.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        seen = set()
        if f.exists():
            for line in f.read_text(encoding="utf-8").splitlines():
                try:
                    seen.add(str(json.loads(line).get("rid")))
                except Exception:
                    pass
        if str(rid) in seen:
            return
        with f.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"rid": str(rid), "matter": matter,
                                 "ts": _dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                                 "why": "重发后旧草稿"}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser(description="m02 事项审批（ego 版）")
    ap.add_argument("--record", help="直接给一条 JSON 记录，覆盖读台账")
    ap.add_argument("--save", action="store_true", help="填完存草稿（默认只填不保存）")
    ap.add_argument("--no-annex", action="store_true", help="跳过附件上传")
    ap.add_argument("--annex-files", help="显式指定附件，分号分隔；不给则自动匹配")
    ap.add_argument("--qid", help="队列任务 id（queue.db）；给了就不读台账")
    ap.add_argument("--qdb", help="队列库路径（测试用）")
    ap.add_argument("--timeout", type=int, default=300, help="单次调用超时秒数")
    args = ap.parse_args()

    task = None
    if args.qid:
        from oa_common import queue_db as qdb
        task = qdb.get(args.qid, path=args.qdb)
        if not task:
            raise SystemExit(f"队列里没有任务：{args.qid}")
        # 台账退役后 payload 往往只有 type/row，没有文案要素：
        # 先按 demand + 主档构造，再用 payload 里的人工覆盖值盖回去（2026-11-17）
        rec = oa_data.rec_from_task(task)
        rec.update({k: v for k, v in (task.get("payload") or {}).items()
                    if k in rec and v not in (None, "")})
    elif args.record:
        rec = json.loads(args.record)
        for k in ("事由", "事项类型", "金额", "标的", "规格", "数量",
                  "现状原因", "费用依据", "概述覆盖", "内容覆盖"):
            rec.setdefault(k, "")
    else:
        ap.error("需要 --qid 或 --record")

    title, overview, content = oa_data.gen_texts(rec)
    amount = f"{float(rec['金额']):.2f}" if rec["金额"] else ""

    print(f"事由：{rec['事由']}｜类型：{rec['事项类型']}｜金额：{amount}")
    print(f"标题：{title}")
    print(f"概述：{overview}")
    print(f"内容：{content}")

    files, src = [], "跳过"
    missing_attach = ""
    if not args.no_annex:
        if args.annex_files:
            raw = oa_data.prepare_annexes(args.annex_files)
            src = "显式指定"
        else:
            raw, src = oa_data.resolve_annexes(rec)
        # 统一闸门（用户确认 2026-11-17）：只传 PDF；图片转 PDF；Excel/Office 不上传
        from oa_common import upload_doc
        files, skipped = upload_doc.to_pdf(raw, tag="m02")
        if files:
            # 上传副本按「步骤名（项目名）」改名——此前 sanitize 写好了却从没被调用（2026-11-24）
            from modules.m02_shxiang.oa_data import sanitize_upload_names
            files = sanitize_upload_names(files, project=(rec.get("事由") or None))
        if skipped:
            print(f"[跳过] {upload_doc.describe_skipped(skipped)}")
        if not files:
            # 签字版申购单硬约束（用户确认 2026-12-01，取代 2026-11-17 的
            # 「缺件先建草稿拿单号」）：没签字件就不建草稿，直接退出 3。
            print("[缺附件] 申购单（未收到签字件）")
            return 3
    print(f"附件：{src}｜{len(files)} 个")
    for f in files:
        print(f"  - {Path(f).name}")
    print("-" * 60)

    out = run_task(
        build_body(title, amount, rec["事项类型"], overview, content, args.save, files),
        timeout=args.timeout,
    )

    for s in out.get("steps", []):
        print(f"[ok ] {s}")

    back = out.get("back", {})
    expect = {"title": title, "amount": amount,
              "type": rec["事项类型"], "overview": overview, "content": content}
    bad = []
    for k, v in expect.items():
        got = back.get(k)
        flag = "ok " if got == v else "ERR"
        if got != v:
            bad.append(k)
        shown = (got or "")[:40].replace("\n", " ")
        print(f"[{flag}] 读回{k}: {shown}")

    if out.get("uploadErr"):
        print(f"[ERR] 附件上传：{out['uploadErr']}")
    elif out.get("uploaded"):
        print(f"[ok ] 附件上传：{out['uploaded']} 个")

    if args.save:
        saved = out.get("saved") or {}
        print(f"\n保存：{saved}")
        if not saved.get("saved"):
            print("未确认保存成功")
            return 2
        reqid = saved.get("requestid") or ""
        if args.qid:
            from oa_common import queue_db as qdb
            p2 = dict(task.get("payload") or {})
            old_rid = p2.get("requestid")
            if old_rid and old_rid != reqid:
                # 用户确认 2026-11-17：OA 第二次保存就是新建一单，不需要编辑键；
                # 旧单留着不删，口径以最新单为准，历史记下来备查
                p2["requestid_history"] = (list(p2.get("requestid_history") or []) + [old_rid])[-5:]
                print(f"[重发] 新单 {reqid}，旧单 {old_rid} 转入待删清单（收尾统一删除）")
                # 2026-12-02（用户确认改口径，取代 2026-11-17 的「旧单留着不删」）：
                # 重发不清理会让 OA 里废草稿越积越多（v1 报告「滤布/硫酸草稿长期挂着」）。
                # 这里只登记，真正删除交给 flush 收尾统一调 oa_delete_draft（避免嵌套 ego）。
                _queue_stale_draft(old_rid, task.get("matter", ""))
            p2["requestid"] = reqid
            if missing_attach:
                p2["missing_attach"] = missing_attach
            else:
                p2.pop("missing_attach", None)
            # 缺附件也算建成（单号已出），但状态记 needs_human：等补件后只补附件，不重填
            st = "needs_human" if missing_attach else "drafted"
            note = (f"requestid={reqid}，缺附件：{missing_attach}" if missing_attach
                    else f"requestid={reqid}")
            qdb.transition(args.qid, st, actor="m02", note=note, payload=p2, path=args.qdb)
            print(f"[队列] {args.qid} → {st}（草稿 {reqid or '∅'}）")
        else:
            print(f"[队列] --record 模式，不写队列；requestid={reqid or '∅'}")

    if bad:
        print(f"\n不一致字段：{', '.join(bad)}")
        return 2
    if missing_attach:
        print(f"\n草稿已生成，缺附件：{missing_attach}")
        return 4

    print("\n干跑通过，字段全部一致" if not args.save else "\n保存完成，草稿已生成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
