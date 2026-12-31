# -*- coding: utf-8 -*-
"""把 OA 表单打成 PDF，落到项目夹对应阶段夹（P1，只读 OA）。

为什么不用 `PrintRequest.jsp`：那个页会自己调 `window.print()`，headless 下直接
进入打印态，CDP 再调 `Page.printToPDF` 报「Page is already being printed」。
改用 `ViewRequest.jsp`（查看页不会自动打印）+ 注入 CSS 隐藏页头按钮，效果一样干净。

ego 的页面对象没有 `pdf()`，但暴露了 `page.cdp(method, params)`，直调
`Page.printToPDF` 即可（A4、可传 scale）。

用法：
    python tools/print_form.py --requestid 2429323
    python tools/print_form.py --requestid 2429323 --scale 0.85 --force
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common import moneyline, paths  # noqa: E402
from oa_common.ego_bridge import run_task  # noqa: E402

# kind -> (阶段夹, 落盘名主干)。m04 供应商建档不打印（用户 2026-11-21：不需要）
KIND_LAND = {
    "m02": ("02_事项审批", "事项审批"),
    "m05": ("05_合同会签", "合同会签"),
    "m06": ("07_付款", "付款申请"),
}

# 每个阶段取项目卡里对应的那一栏（用户 2026-11-21：金额按项目卡，跨阶段变化正常）
AMT_KEY = {
    "m02": ("事项审批额", "预估金额"),
    "m05": ("合同额", "事项审批额", "预估金额"),
    "m06": ("付款额", "发票额", "合同额"),
}

BODY = r"""
const fs = await import("node:fs/promises");
const { task, page } = await oa.openSpace("表单打印");
await oa.login(page, ACCOUNT, PASSWORD);
const rid = String(__RID__);

// 关键（2026-11-19）：PrintRequest.jsp 会自己调 window.print()，headless 下直接卡在
// 打印态，CDP 报「Page is already being printed」。ego 没有 addInitScript，改用 CDP 的
// Page.addScriptToEvaluateOnNewDocument 在**新文档加载前**把 print 换掉。
await page.cdp("Page.addScriptToEvaluateOnNewDocument", {
  source: "window.print=function(){};"
});

// 打印页 = 表单正文 + 审批历史，不含导航栏；比查看页完整（查看页 iframe 有固定高度，底部审批栏会被裁掉）
const url = "http://oa.tus-sound.com/workflow/request/PrintRequest.jsp?"
          + "f_weaver_belongto_userid=" + String(__UID__) + "&f_weaver_belongto_usertype=0"
          + "&requestid=" + rid + "&isprint=1&fromFlowDoc=1";
await page.goto(url, { waitUntil: "domcontentloaded", timeout: 45000 });
await page.waitForTimeout(__WAIT__);

let err = "", bytes = 0;
try {
  const res = await page.cdp("Page.printToPDF", {
    printBackground: true,
    paperWidth: 8.27, paperHeight: 11.69,
    marginTop: 0.39, marginBottom: 0.39, marginLeft: 0.39, marginRight: 0.39,
    scale: __SCALE__,
  });
  const buf = Buffer.from(res.data || res, "base64");
  await fs.writeFile(__OUT__, buf);
  bytes = buf.length;
} catch (e) { err = String(e).slice(0, 200); }
return { err, bytes };
"""


def _task_of(requestid):
    from oa_common import queue_db as qdb
    for t in qdb.list_tasks(limit=5000):
        p = t.get("payload") or {}
        if str(p.get("requestid") or "") == str(requestid):
            return t
    return None


def fetch(requestid, out_pdf, scale=1.0, user_id="1925", wait_ms=9000, timeout=360):
    """打一份 PDF 到 out_pdf，返回 (ok, bytes, err)。"""
    Path(out_pdf).parent.mkdir(parents=True, exist_ok=True)
    Path(out_pdf).unlink(missing_ok=True)
    body = (BODY.replace("__RID__", json.dumps(str(requestid)))
                .replace("__UID__", json.dumps(str(user_id)))
                .replace("__SCALE__", str(float(scale)))
                .replace("__WAIT__", str(int(wait_ms)))
                .replace("__OUT__", json.dumps(str(out_pdf).replace("\\", "/"))))
    res = run_task(body, timeout=timeout)
    ok = Path(out_pdf).exists() and Path(out_pdf).stat().st_size > 5000
    return ok, res.get("bytes") or 0, res.get("err") or ""


SCALES = (1.0, 0.9, 0.85, 0.8, 0.7, 0.6)


def _amount_of(code):
    """从项目卡取预估金额；取不到返回 None。"""
    if not code:
        return None
    root = Path(paths.ARCHIVE)
    if not root.is_dir():
        return None
    for d in root.iterdir():
        if not d.is_dir() or not d.name.startswith(str(code)):
            continue
        card = d / "_项目卡.md"
        if not card.exists():
            return None
        _card_lines = card.read_text(encoding="utf-8").splitlines()
        for key in ("预估金额", "合同额"):          # 预估空时退到合同额（合同类项目常有合同额没预估）
            for line in _card_lines:
                if key in line:
                    m = re.search(r"\|\s*([\d,.]+)\s*\|?\s*$", line)
                    if m:
                        try:
                            return float(m.group(1).replace(",", ""))
                        except Exception:
                            pass
                    break
        # 兜底：项目卡 est 空（手工投料进来的），从 02 事项审批打印件提「金额 X」
        d02 = d / "02_事项审批"
        if d02.is_dir():
            for pdf in sorted(d02.glob("*.pdf")):
                try:
                    import pymupdf
                    doc = pymupdf.open(str(pdf))
                    text = "\n".join(pg.get_text() for pg in doc)
                    doc.close()
                    mm = re.search(r"金额\s*([\d,]+(?:\.\d+)?)", text)
                    if mm:
                        return float(mm.group(1).replace(",", ""))
                except Exception:
                    pass
        return None
    return None


def target_pages_of(code):
    """<2000 只需 1 页（审批人少）；≥2000 允许 2 页（保留 100% 比例）。金额未知按 2 页。"""
    amt = _amount_of(code)
    if amt is None:
        return 2
    return 1 if amt < 2000 else 2


def fetch_best(requestid, dest, user_id="1925", target_pages=2):
    """按缩放档依次试，取第一个能压进 2 页的。

    参考区口径：单页优先（≥85% 能压成 1 页就单页），否则取 ≤2 页的最大档。
    这里简化成「≤2 页即可」，但保证不跌破 0.6——再小字就看不清了，宁可多一页。
    """
    best = None
    for s in SCALES:
        ok, nbytes, err = fetch(requestid, dest, scale=s, user_id=user_id)
        if not ok:
            return False, 0, err, None
        n = pages_of(dest)
        if not n:
            return True, nbytes, "", (s, None)
        if best is None or n < best[1]:
            best = (s, n)
        if n <= target_pages:
            return True, nbytes, "", (s, n)
    return True, Path(dest).stat().st_size, f"最小档仍 {best[1]} 页", best


def pages_of(pdf):
    try:
        import pymupdf
        d = pymupdf.open(str(pdf))
        n = d.page_count
        d.close()
        return n
    except Exception:
        return None


def _proj_by_title(title):
    """从流程标题找项目夹：拿项目夹名里的事项去反查标题。

    已归档的老单**不在队列里**，`_task_of` 查不到，只能靠标题里的事项名匹配。
    项目夹名 → 事项（`20261118001-加药间管材及配件` → `加药间管材及配件`），
    按名称长度从长到短试，避免「加药间」先命中「加药间管材及配件」。
    """
    if not title:
        return None
    root = Path(paths.ARCHIVE)
    if not root.is_dir():
        return None
    cands = [d for d in root.iterdir() if d.is_dir() and "-" in d.name]
    for d in sorted(cands, key=lambda x: -len(x.name)):
        matter = d.name.split("-", 1)[-1]
        if matter and matter in title:
            return d
    return None


def _title_from_cache(rid):
    """队列里查不到时，从全量扫描缓存补标题（老单/手工转工作流的单队列里没有）。"""
    import json as _j
    try:                                   # 库为主
        from oa_common import ledger_db
        for r in ledger_db.load_flows():
            if str(r.get("rid")) == str(rid):
                return r.get("title") or ""
    except Exception:
        pass
    cache = Path(paths.DATA) / "50_记录" / "缓存" / "mine_all.json"
    if not cache.exists():
        return ""
    try:
        for r in _j.loads(cache.read_text(encoding="utf-8")):
            if str(r.get("rid")) == str(rid):
                return r.get("title") or ""
    except Exception:
        pass
    return ""


def landing(requestid, project=None, title=""):
    """按 requestid（优先）或标题找 (项目夹下的目标 pdf, kind, matter)。"""
    if not title:
        title = _title_from_cache(requestid)
    t = _task_of(requestid)
    kind = (t or {}).get("kind") or ""
    code = str((t or {}).get("code") or "") or (project or "")
    matter = (t or {}).get("matter") or ""

    proj = None
    if code:
        for root in (Path(paths.ARCHIVE), Path(paths.ARCHIVE_ROOT)):
            if not root.is_dir():
                continue
            for d in root.rglob(f"{code}-*"):
                if d.is_dir():
                    proj = d
                    break
            if proj:
                break
    if proj is None and title:
        proj = _proj_by_title(title)
        if proj is not None:
            matter = matter or proj.name.split("-", 1)[-1]
            kind = kind or _kind_from_title(title)
    if proj is None:
        return None, kind, matter
    if not kind and title:               # 队列里没有（老单）→ 从标题前缀判类型
        kind = _kind_from_title(title)
    stage, base = KIND_LAND.get(kind, (None, None))
    if not stage:                      # 未映射的流程类型不猜，宁可不打（2026-11-21）
        return None, kind, matter
    if not matter:
        matter = proj.name.split("-", 1)[-1]
    # 命名走归档件规范（2026-11-21）：`02 事项审批（X）金额：9262.pdf`
    # 金额取项目卡里该阶段那一栏；跨阶段变化是正常的（用户 2026-11-21）。
    amt = None
    # 金额优先取流程自己的（多笔付款时每笔不同），取不到再用项目卡
    if title:
        for _pat in (r"审核金额[:：]\s*([\d,\.]+)", r"合同总金额[（(]小写[）)]\s*[:：]\s*([\d,\.]+)",
                     r"金额[:：]\s*([\d,\.]+)"):
            _m = re.search(_pat, title)
            if _m:
                try:
                    amt = float(_m.group(1).replace(",", ""))
                    break
                except ValueError:
                    pass
    try:
        from oa_common import projcard
        _kv = projcard._parse(proj / "_项目卡.md")
        for _k in AMT_KEY.get(kind, ()):
            _v = (_kv.get(_k) or "").replace(",", "").strip()
            if _v and not amt:
                amt = float(_v)
                break
    except Exception:
        pass
    from oa_common import naming_std as _ns
    return proj / stage / _ns.archive_name(base, matter, amt, "pdf"), kind, matter


def _kind_from_title(title):
    """流程标题前缀 → kind：070801 事项审批 / 070302 合同会签 / 071501 付款申请。"""
    if re.search(r"070801|水务事项审批", title or ""):
        return "m02"
    if re.search(r"070302|合同会签", title or ""):
        return "m05"
    if re.search(r"071501|水务付款申请", title or ""):
        return "m06"
    return ""


def _state_of(rid):
    """查流程状态（已办结 / 在途 / 草稿）。查不到返回空串，不拦。

    顺序：流程库 → 扫描缓存 → 空。
    2026-12-01 修：原来只读 `50_记录\\缓存\\mine_all.json`，那份缓存停在 2026-11-20
    没再更新（巡检早已改读库），11-20 之后办结的单在里面查不到 → 状态为空 → 落到
    队列分支判成「草稿」→ 2434033（安全整改物资）被静默拒打。库里（台账.db 流程表）
    每轮巡检都写，才是准的。
    """
    try:
        from oa_common import ledger_db
        for r in ledger_db.load_flows():
            if str(r.get("rid")) == str(rid):
                st = str(r.get("state") or "")
                return {"已办结": "已办结", "在途": "在途", "草稿未提交": "草稿"}.get(st, st)
    except Exception:
        pass
    try:                                   # 老单/库还没写时退到扫描缓存
        import json
        from pathlib import Path as _P
        from oa_common import paths as _pa
        f = _P(_pa.DATA) / "50_记录" / "缓存" / "mine_all.json"
        if not f.exists():
            return ""
        data = json.loads(f.read_text(encoding="utf-8"))
        rows = data if isinstance(data, list) else (data.get("rows") or data.get("items") or [])
        for r in rows:
            if str(r.get("rid")) == str(rid):
                return str(r.get("state") or r.get("status") or "")
    except Exception:
        pass
    return ""


# `_print_one` 的三种结果：打出来了 / 幂等跳过（已有件、类型不映射）/ 该打没打成。
# 2026-12-01 起返回值要能区分，否则调用方只能靠 returncode 判成功——`main()` 原来
# 一律 return 0，巡检就把「被拒绝」记成「已打」，永不重试，也不报警（2434033 就是这么丢的）。
RET_OK, RET_SKIP, RET_FAIL = 1, 0, -1


def _print_one(rid, title="", force=False, dry=False, project=None):
    # 未办结不打（用户 2026-11-23 定）：审批在途时打出来的表单是半成品，
    # 与办结后重打的那份混在一起分不清。确需打印必须显式 --force。
    _st = _state_of(rid)
    # 草稿一律不打（用户 2026-11-26）：草稿表单不完整，--force 也不放行；
    # 等 OA 审批结束、队列转 archived 后由 backfill（oa.py sync 触发）补打。
    # 缓存查不到状态时（新草稿还没同步），退到队列：任务还停在 drafted/queued 就是草稿态
    if not _st:
        try:
            from oa_common import queue_db as _qdb
            for t in _qdb.list_tasks(limit=5000):
                if str((t.get("payload") or {}).get("requestid")) == str(rid):
                    if t.get("status") in ("drafted", "drafting", "queued", "needs_human"):
                        _st = "草稿"
                    break
        except Exception:
            pass
    if _st == "草稿":
        print(f"  [拒绝 {rid}] 流程还是草稿，表单不完整；等办结后跑 oa.py sync 自动补打")
        return RET_FAIL
    if _st and _st != "已办结" and not force:
        print(f"  [拒绝 {rid}] 流程状态「{_st}」未办结；确需打印加 --force")
        return RET_FAIL
    dest, kind, matter = landing(rid, project, title)
    if dest is None:
        if kind and kind not in KIND_LAND:
            print(f"  [跳过 {rid}] 流程类型 {kind} 不打印（未映射阶段夹）")
            return RET_SKIP
        print(f"  [失败 {rid}] 找不到项目夹（编号/标题都对不上）")
        return RET_FAIL
    # 同夹同事项已有同类件就跳过（2026-11-21 改）：原来只比新文件名，
    # 旧名（无序号/无金额/「流程会签」）挡不住，会并列两份。
    # 关键词必须落到「本类件」上（2026-12-07 修）：m06 原来用「付款」，会把同夹的
    # `07 付款单（X-金额：N 已签字）.pdf` 当成同类件——付款单是申请书、付款流程才是
    # OA 表单，两件不同凭证（归档册里并列存在）。结果表单从没打出来，却记成「已打」。
    if dest.parent.exists():
        _KW = {"事项审批": "事项审批", "合同会签": "会签", "付款申请": "付款流程"}
        _kw = _KW.get(KIND_LAND.get(kind, ("", ""))[1], "")
        _matter = dest.stem.split("（")[-1].split("）")[0]
        _matter = re.sub(r"\s*金额.*$", "", _matter).strip()
        _same = [p for p in dest.parent.glob("*.pdf")
                 if _kw and _matter and _kw in p.name and _matter in p.name]
        if _same and not force:
            print(f"  [跳过 {rid}] 已有同类件 {_same[0].name}")
            return RET_SKIP
    if dest.exists() and not force:
        print(f"  [跳过 {rid}] 已有 {dest.name}")
        return RET_SKIP
    if dry:
        print(f"  [干跑 {rid}] → {dest}")
        return RET_OK
    _code = dest.parent.parent.name.split("-", 1)[0]
    _tp = target_pages_of(_code)
    ok, nbytes, err, used = fetch_best(rid, dest, target_pages=_tp)
    if not ok:
        print(f"  [失败 {rid}] {err or '未产出 PDF'}")
        return RET_FAIL
    n = pages_of(dest)
    scale = f"{used[0]:.2f}" if used else "?"
    print(f"  [ok {rid}] {dest.parent.parent.name}/{dest.parent.name}/{dest.name}"
          f"  {nbytes // 1024} KB  页数={n}  scale={scale}")
    # 打印件落位后推进项目卡状态（2026-11-26）：此前打印只落 PDF、不写卡，
    # 导致事项审批已打印、状态仍停在「待申购单签字」（易制爆等）。
    try:
        from oa_common import kit
        kit.refresh(dest.parent.parent)
    except Exception:
        pass
    return RET_OK



def backfill(dry=False, only=None):
    """把「OA 已归档、但项目夹还没打印件」的单补打进阶段夹（P2）。

    只处理队列 status=archived 的任务——审批中的不打，避免半成品入档。
    已有同名文件一律跳过（可能是签字扫描件，不能顶掉）。
    """
    from oa_common import queue_db as qdb

    tasks = [t for t in qdb.list_tasks(limit=5000) if t["status"] == "archived"]
    if only:
        tasks = [t for t in tasks if str((t.get("payload") or {}).get("requestid")) == str(only)]
    n = 0
    for t in tasks:
        rid = str((t.get("payload") or {}).get("requestid") or "")
        if not rid:
            continue
        dest, kind, matter = landing(rid, t.get("code"))
        if not dest:
            continue
        if dest.exists():
            continue
        if dry:
            print(f"[干跑] 将补打 {dest}")
            n += 1
            continue
        ok, nbytes, err, used = fetch_best(rid, dest)
        if ok:
            p = pages_of(dest)
            print(f"[回填] {t.get('code')} {matter} → {dest.parent.name}/{dest.name}"
                  f"  {nbytes // 1024} KB  页数={p}")
            n += 1
            try:                      # 同 _print_one：打印落位后推进状态
                from oa_common import kit
                kit.refresh(dest.parent.parent)
            except Exception:
                pass
        else:
            print(f"[回填失败] {t.get('code')} {matter}：{err}")
    return n


def main():
    ap = argparse.ArgumentParser(description="OA 表单打 PDF 落项目夹（支持批量）")
    ap.add_argument("--requestid", help="单个单号")
    ap.add_argument("--rids", help="多个单号，逗号分隔")
    ap.add_argument("--from-flows", choices=["doing", "create", "over", "mine"],
                    help="从流程列表取单号（配合 --kind/--limit）")
    ap.add_argument("--from-cache", action="store_true",
                    help="从全量扫描缓存 mine_all.json 取单号（只要已办结）")
    ap.add_argument("--only-kinds", default="", help="只补这几类，逗号分隔（事项审批,合同会签,付款申请）")
    ap.add_argument("--only-coded", action="store_true", help="只补挂了项目编号的（本地有项目夹）")
    ap.add_argument("--kind", help="只要某类：m02 / m05 / m06")
    ap.add_argument("--limit", type=int, default=10)
    ap.add_argument("--project", help="项目编号（队列查不到时用）")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    jobs = []                      # [(rid, title)]
    if a.rids:
        jobs = [(x.strip(), "") for x in a.rids.replace("，", ",").split(",") if x.strip()]
    elif a.from_cache:
        import json as _j
        from oa_common import paths as _paths
        data = []
        try:                               # 库为主
            from oa_common import ledger_db
            data = ledger_db.load_flows()
        except Exception:
            data = []
        if not data:
            cache = Path(_paths.DATA) / "50_记录" / "缓存" / "mine_all.json"
            if not cache.exists():
                print(f"库里没有流程、也没有缓存 {cache}，先跑 tools/scan_all_flows.py")
                return 2
            data = _j.loads(cache.read_text(encoding="utf-8"))
        data = [r for r in data if r.get("state") == "已办结"]
        if a.only_coded:
            data = [r for r in data if r.get("code")]
        if a.only_kinds:
            ks = [x.strip() for x in a.only_kinds.replace("，", ",").split(",") if x.strip()]
            data = [r for r in data if r.get("kind") in ks]
        # 同一个项目同一类可能有多张历史单（2020–2026 都叫「维修配件」），只取最新的那张
        # 只认建档日之后的单：20261117002 是 11-17 建的，不该塞 2026-01 的历史「滤布」单
        import datetime as _d
        kept = []
        for r in data:
            code = r.get("code") or ""
            day = (r.get("time") or "")[:10].replace("-", "")
            try:
                if code and len(day) == 8:
                    # 允许单早于建档 30 天内（先有 OA 单、后补建项目夹是常态）；
                    # 超 30 天才当历史同名项目排除（如「滤布」2026-01 的单被挂到 11 月的项目）
                    d_code = _d.date(int(code[:4]), int(code[4:6]), int(code[6:8]))
                    d_row = _d.date(int(day[:4]), int(day[4:6]), int(day[6:8]))
                    if (d_code - d_row).days > 30:
                        continue
            except Exception:
                pass
            kept.append(r)
        _old = len(data) - len(kept)
        data = kept
        if _old:
            print(f"  早于建档日的单：-{_old} 条")

        best = {}
        for r in data:
            key = (r.get("code") or "", r.get("kind") or "")
            cur = best.get(key)
            if cur is None or (r.get("time") or "") > (cur.get("time") or ""):
                best[key] = r
        dedup = len(data) - len(best)
        data = list(best.values())
        jobs = [(r["rid"], r.get("title") or "") for r in data]
        if dedup:
            print(f"  同项目同类去重：-{dedup} 条")
        print(f"从缓存取 {len(jobs)} 条（已办结"
              + (f"，限 {a.only_kinds}" if a.only_kinds else "")
              + ("，仅有项目编号" if a.only_coded else "") + "）")
    elif a.from_flows:
        from oa_common import oaflow
        rows = oaflow.scan(a.from_flows)
        jobs = [(r["rid"], r.get("text") or "") for r in rows]
        if a.kind:
            jobs = [x for x in jobs if _kind_from_title(x[1]) == a.kind]
        jobs = jobs[:a.limit]
    elif a.requestid:
        jobs = [(a.requestid, "")]
    else:
        print("要么 --requestid，要么 --rids，要么 --from-flows")
        return 2

    if not jobs:
        print("没有要打的单")
        return 0
    print(f"待打 {len(jobs)} 张" + ("（干跑）" if a.dry_run else ""))
    n, fails = 0, []
    for rid, title in jobs:
        rc = _print_one(rid, title, force=a.force, dry=a.dry_run, project=a.project)
        if rc == RET_OK:
            n += 1
        elif rc == RET_FAIL:
            fails.append(rid)
    print(f"完成：打出 {n} 张" + ("（干跑，未落盘）" if a.dry_run else ""))
    # 退出码要能表达「该打没打成」（2026-12-01）：巡检靠它判成功，一律 0 会让
    # 拒绝/失败被记成「已打」，既不重试也不报警。
    if fails:
        print(f"失败 {len(fails)} 张：" + "、".join(fails))
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
