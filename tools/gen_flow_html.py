# -*- coding: utf-8 -*-
"""按参考区范例生成 `流程监控.html`（根目录）。

范例（`参考区\\OA工作流参考文件\\OA工作台\\流程工作台\\流程监控.html`）的形态：
  · 标题带件数；摘要四类：已退回待处理 / 在途 / 草稿未提交 / 已办结
  · 胶囊筛选：状态 + 年份 + 月份 + 类型
  · 12 列：序号 OA链接 打印 流程 提交时间 总用时 当前节点 待处理人 用时 接收时间 状态 附件
  · 行按 back(退回) / live(在途) / done(办结) 配色

数据来自三个源（本项目的实际结构）：
  1. OA 已办（缓存 JSON）        -> 已办结
  2. OA 待办列表 + 逐件详情       -> 在途 / 已退回
  3. 队列里 submitted / drafted  -> 在途 / 草稿未提交

用法：
    python tools/gen_flow_html.py --year 2026          # 复用缓存，只补待办
    python tools/gen_flow_html.py --year 2026 --refresh # 连已办也重扫
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common import oaflow, paths  # noqa: E402

KIND_BY_PREFIX = [("070801", "事项审批"), ("070302", "合同会签"),
                  ("071501", "付款申请"), ("070507", "印章证照使用")]
KIND_CN = {"m02": "事项审批", "m05": "合同会签", "m06": "付款申请"}


def _kind(title):
    for pre, lab in KIND_BY_PREFIX:
        if pre in title:
            return lab
    for _, lab in KIND_BY_PREFIX:
        if lab in title:
            return lab
    return "其他"


def _date(text):
    m = re.search(r"(20\d{2}-\d{2}-\d{2})", text or "")
    return m.group(1) if m else ""


def _clean(text):
    """列表文本 -> 流程名（去状态列、去掉"申请单位"这类尾巴）。"""
    t = (text or "").split(" ｜ ")[0]
    t = re.sub(r"（申请单位.*$", "", t)
    t = re.sub(r"（合同总金额.*$", "", t)
    return t.strip()[:60]


def build_rows(pages=200):
    """OA 是唯一真相：扫「我经手的」全部，列表判状态，只对在途开详情补人/时间。"""
    # 优先用全量扫描的缓存（scan_all_flows.py 产出）；没有才现扫
    from oa_common import ledger_db, paths as _paths
    cache = Path(_paths.DATA) / "50_记录" / "缓存" / "mine_all.json"
    rows_db = []
    try:                                   # 库为主
        rows_db = ledger_db.load_flows()
    except Exception:
        pass
    if len(rows_db) >= 50:
        rows = rows_db
        print(f"  读库 流程表：{len(rows)} 件")
        rows = [r for r in rows if r.get("kind") in oaflow.KINDS_MONITORED]
        print(f"  只留三类：{len(rows)} 件")
        rows = oaflow.link_projects(rows)
    elif cache.exists() and pages >= 200:
        import json as _j
        rows = _j.loads(cache.read_text(encoding="utf-8"))
        print(f"  读缓存 {cache.name}：{len(rows)} 件")
        rows = [r for r in rows if r.get("kind") in oaflow.KINDS_MONITORED]
        print(f"  只留三类：{len(rows)} 件")
        rows = oaflow.link_projects(rows)
    else:
        print(f"  扫 mine（最多 {pages} 页）…")
        rows = oaflow.monitor(max_pages=pages)
        print(f"  收到 {len(rows)} 件")

    live = [r["rid"] for r in rows if r["state"] == "在途"]
    det = {}
    if live:
        print(f"  在途 {len(live)} 件，开详情补待处理人/时间…")
        det = oaflow.detail_many(live, wait_ms=4000, ttl_hours=24, batch=6)

    CLS = {"已办结": "done", "在途": "live", "已退回待处理": "back", "草稿未提交": "draft"}
    out = []
    for r in rows:
        d = det.get(r["rid"]) or {}
        if not d:                      # 已办结的没现抓详情，先从库里补（2026-11-23）
            try:
                d = ledger_db.load_detail(r["rid"], max_age_hours=24 * 365) or {}
            except Exception:
                d = {}
        node = r.get("node") or ""
        # 当前节点一律以 OA 列表页为准（2026-11-26）：详情 node 是打印页最后动作，
        # 实测 14/14 在途单都滞后一节点（2433017 列表 3.项目分管副总、详情 2.项目部门负责人）。
        # 详情只提供 who/recv/用时，不再覆盖节点。
        # 提交时间以 OA 列表页为准（列表的创建时间最稳）；detail 的 submit_time
        # 有时取到最后一条流转，会把归档日当成提交日（2026-11-23 踩到）
        ts = (r.get("time") or d.get("submit_time") or "")[:10]
        age = d.get("pending_days")
        # 总用时统一口径（2026-11-26）：创建→最后动作（办结）或今天（在途），
        # 不再用 pending_days（那是当前节点停留，是「用时」列）。不信任库里的
        # total_days 旧值（now-created，老单显示 2006 天）。
        used = oaflow.duration_days(d, r["state"])
        out.append({
            "rid": r["rid"],
            "title": _clean(r.get("title") or ""),
            "kind": r.get("kind") or "其他",
            "code": r.get("code") or "",
            "date": ts, "submit": ts,
            "node": node or "—",
            "who": d.get("who") or r.get("who") or "",
            "recv": d.get("recv") or "",
            "used": f"{used}天" if used is not None else "—",
            "wait": f"{age}天" if age is not None else "—",
            "state": r["state"],
            "cls": CLS.get(r["state"], "live"),
            "days": age,
        })
    return out



def render(rows, year):
    from collections import Counter
    # 已办结的单不再显示「待处理人」与停留天数（2026-12-01 收敛到这里）。
    # 这条归一化原来只写在 watch_flows 入口，手动重建（build_rows → 本函数）漏了：
    # 19:53 手动生成的页面把上一个接收人（陈伟维/裴爱军）显示成已归档单的待处理人，
    # 20:00 巡检一跑又「自己好了」。放进共用渲染，两个入口才不会再分叉。
    for r in rows:
        if r.get("state") == "已办结":
            r["node"] = "归档"
            r["who"] = ""
            r["wait"] = "—"
    cnt = Counter(r["state"] for r in rows)
    n_live = cnt.get("在途", 0)
    n_done = cnt.get("已办结", 0)

    years = Counter(r["date"][:4] for r in rows if r["date"])
    months = Counter(r["date"][:7] for r in rows if r["date"])
    kinds = Counter(r["kind"] for r in rows)

    def opts(counter, all_label):
        s = f'<option value="all">{all_label}</option>'
        for k, v in sorted(counter.items(), reverse=True):
            s += f'<option value="{k}">{k}({v})</option>'
        return s

    body = []
    for i, r in enumerate(sorted(rows, key=lambda x: (x["date"], x["rid"]), reverse=True), 1):
        link = (f'<a href="http://oa.tus-sound.com/workflow/request/ViewRequest.jsp?requestid={r["rid"]}" '
                f'target="_blank">打开OA</a>')
        body.append(
            f'<tr class="{r["cls"]}" data-date="{r["date"][:7]}" data-year="{r["date"][:4]}" '
            f'data-type="{r["kind"]}" data-state="{r["state"]}">'
            f'<td class="num">{i}</td><td>{link}</td><td class="c-print"></td>'
            f'<td class="num" style="color:#888">{r.get("code") or "—"}</td>'
            f'<td>{r["title"]}</td><td class="num">{r["submit"] or "—"}</td>'
            f'<td class="num">{r["used"]}</td><td>{r["node"] or "—"}</td>'
            f'<td>{r["who"] or "—"}</td><td class="num">{r["wait"]}</td>'
            f'<td class="num">{r["recv"] or "—"}</td>'
            f'<td><span class="st">{r["state"]}</span></td><td>—</td></tr>')

    html = TPL
    for k, v in {
        "__TITLE__": f"OA 流程监控（{len(rows)} 件）",
        "__NOW__": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "__N_LIVE__": str(n_live), "__N_DONE__": str(n_done),
        "__YEAR_OPTS__": opts(years, "全部年份"),
        "__MONTH_OPTS__": opts(months, "全部月份"),
        "__KIND_OPTS__": opts(kinds, "全部类型"),
        "__ROWS__": "\n".join(body),
    }.items():
        html = html.replace(k, v)
    out = Path(paths.DATA) / "流程监控.html"
    out.write_text(html, encoding="utf-8")
    return out, len(rows)


TPL = """<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<title>OA 流程监控</title><style>
body{font-family:'Microsoft YaHei',sans-serif;margin:20px;background:#f7f8fa;color:#222}
h1{font-size:19px} .meta{color:#888;font-size:12px;margin-bottom:12px}
.summary{background:#fff;border:1px solid #e3e6ea;border-radius:8px;padding:10px 14px;margin-bottom:12px;font-size:13px}
.summary b{font-size:15px}
.summary .s{margin-right:18px;white-space:nowrap}
.filters{margin-bottom:10px} .filters button,.filters select{margin:2px 6px 2px 0;padding:4px 12px;
border:1px solid #c9d2de;background:#fff;border-radius:14px;cursor:pointer;font-size:13px}
.filters button.on{background:#2f6fbf;color:#fff;border-color:#2f6fbf}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid #e3e6ea;border-radius:8px;overflow:hidden;font-size:13px}
th,td{padding:7px 9px;border-bottom:1px solid #eef1f5;text-align:left;vertical-align:top}
th{background:#f2f5f9;font-weight:600;color:#33415c;white-space:nowrap;position:sticky;top:0;cursor:pointer}
tr.done td{color:#6b7280}
tr.live td{background:#f4f9ff}
tr.back td{background:#fff3f3}
tr.draft td{background:#fffdf2}
.st{display:inline-block;padding:1px 8px;border-radius:10px;background:#eef2f7;font-size:12px;white-space:nowrap}
tr.live .st{background:#dbeafe;color:#1e40af}
tr.back .st{background:#fee2e2;color:#991b1b}
tr.done .st{background:#e8f5e9;color:#2e7d32}
.num{font-variant-numeric:tabular-nums;white-space:nowrap}
a{color:#2f6fbf;text-decoration:none} a:hover{text-decoration:underline}
.tw{max-height:72vh;overflow:auto;border-radius:8px}
@media print{.filters{display:none}.tw{max-height:none;overflow:visible}tr.done{display:none}}
</style></head><body>
<h1>__TITLE__</h1>
<div class="meta">生成于 __NOW__　·　数据：OA 已办 + 待办 + 本地队列</div>
<div class="summary">
  <span class="s">在途 <b>__N_LIVE__</b></span>
  <span class="s">已办结 <b>__N_DONE__</b></span>
</div>
<div class="filters">
  <button class="on" data-state="all">全部</button>
  <button data-state="在途">在途</button>
  <button data-state="已办结">已办结</button>
  <select id="fYear">__YEAR_OPTS__</select>
  <select id="fMonth">__MONTH_OPTS__</select>
  <select id="fKind">__KIND_OPTS__</select>
  <span class="meta" id="cnt"></span>
</div>
<div class="tw"><table id="t">
<thead><tr>
  <th>序号</th><th>OA链接</th><th class="c-print">打印</th><th>项目</th><th>流程</th><th data-sort="5">提交时间</th>
  <th>总用时</th><th>当前节点</th><th>待处理人</th><th>用时</th><th data-sort="10">接收时间</th><th>状态</th><th>附件</th>
</tr></thead>
<tbody>
__ROWS__
</tbody></table></div>
<script>
let state = "all";
const rows = [...document.querySelectorAll("#t tbody tr")];
const y = document.querySelector("#fYear"), m = document.querySelector("#fMonth"),
      k = document.querySelector("#fKind"), cnt = document.querySelector("#cnt");
function apply() {
  let n = 0;
  rows.forEach(tr => {
    const ok = (state === "all" || tr.dataset.state === state)
      && (y.value === "all" || tr.dataset.year === y.value)
      && (m.value === "all" || tr.dataset.date === m.value)
      && (k.value === "all" || tr.dataset.type === k.value);
    tr.style.display = ok ? "" : "none";
    if (ok) n++;
  });
  cnt.textContent = `显示 ${n} / ${rows.length}`;
}
document.querySelectorAll(".filters button").forEach(b => b.onclick = () => {
  document.querySelectorAll(".filters button").forEach(x => x.classList.remove("on"));
  b.classList.add("on"); state = b.dataset.state; apply();
});
[y, m, k].forEach(s => s.onchange = apply);
apply();

// 表头点击排序（2026-11-23）：提交时间 / 接收时间可自由选
const ths = [...document.querySelectorAll("#t thead th[data-sort]")];
ths.forEach(th => {
  th.style.cursor = "pointer";
  th.title = "点击切换升序 / 降序";
  th.onclick = () => {
    const tb = document.querySelector("#t tbody");
    const asc = th.dataset.dir !== "asc";
    ths.forEach(o => { delete o.dataset.dir; o.textContent = o.textContent.replace(/[ ↑↓]+$/, ""); });
    th.dataset.dir = asc ? "asc" : "desc";
    th.textContent = th.textContent.replace(/[ ↑↓]+$/, "") + (asc ? " ↑" : " ↓");
    const arr = [...tb.rows];
    const idx = +th.dataset.sort;
    arr.sort((a, b) => {
      const x = (a.cells[idx].innerText || "").trim();
      const z = (b.cells[idx].innerText || "").trim();
      const blank = v => (!v || v === "—") ? 1 : 0;
      if (blank(x) !== blank(z)) return blank(x) - blank(z);
      return (x > z ? 1 : x < z ? -1 : 0) * (asc ? 1 : -1);
    });
    arr.forEach(r => tb.appendChild(r));
    arr.forEach((r, i) => { r.cells[0].innerText = i + 1; });
  };
});
</script></body></html>
"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", default="", help="仅用于文件名/标题，可不填")
    ap.add_argument("--pages", type=int, default=200, help="最多扫多少页（每页 10 行）")
    a = ap.parse_args()
    # 生成前先自净草稿（2026-11-26）：库里「草稿未提交」是早期从 create 视图混进的，
    # monitor() 跳过发起人节点、全量扫不会清，OA 删掉后会一直残留（2432696 潜污泵叶轮等）。
    # 每次生成都核验一次，已删的从库清掉——保证监控跟着 OA 更新，不靠人工记着清。
    # 全量核验（历史老草稿也查，一次清干净）；异常跳过不误删。约 6s/单。
    try:
        from tools.verify_drafts import main as vd_main
        import sys as _sys
        _argv = _sys.argv
        _sys.argv = ["verify_drafts.py"]
        try:
            vd_main()
        finally:
            _sys.argv = _argv
    except Exception as e:
        print(f"  [草稿自净] 跳过（不影响生成）：{str(e)[:70]}")
    rows = build_rows(a.pages)
    out, n = render(rows, a.year)
    print(f"[ok] {out}（{n} 行）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
