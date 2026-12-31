# -*- coding: utf-8 -*-
r"""只读视图导出（2026-11-12 · S5）

三个产物，全部**只读**，不参与任何写回：

1. `看板.html`   —— 任务流水：一行一条，状态、金额、原件可点开
2. `字段对照卡.html` —— 四张 OA 表单的字段字典（业务名 ↔ field_id ↔ 控件），缺映射标红
3. `交付台账.xlsx` / `归档台账.xlsx` —— 固定口径导出（归档台账保持 13/8 列原样）

为什么 HTML：可点开原件（file:// 链接）、可手机看、可 git diff、可打印成 PDF。
为什么仍导 xlsx：归档台账的列是给 OA/财务核对用的固定口径，保持原格式最省事。

用法：
    python tools/export_view.py                 # 默认输出到 50_记录\视图\
    python tools/export_view.py --out D:\x\视图
"""
import argparse
import datetime as dt
import html
import os
import sqlite3
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from oa_common import paths, queue_db as qdb, form_fields as ff, labels  # noqa: E402


def project_rows():
    """金额链主档 → 项目行（供看板与归档台账导出）。"""
    import sqlite3
    if not paths.DB.exists():
        return []
    c = sqlite3.connect(str(paths.DB))
    c.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in c.execute("SELECT * FROM projects ORDER BY code")]
    except sqlite3.OperationalError:
        rows = []
    c.close()
    return rows

CSS = """
body{font:14px/1.6 -apple-system,"Microsoft YaHei",sans-serif;margin:24px;color:#222;background:#fff}
h1{font-size:20px;margin:0 0 4px} h2{font-size:16px;margin:24px 0 8px;border-left:4px solid #4472C4;padding-left:8px}
.meta{color:#666;font-size:12px;margin-bottom:16px}
table{border-collapse:collapse;width:100%;margin-bottom:16px}
th,td{border:1px solid #ddd;padding:6px 8px;text-align:left;vertical-align:top}
th{background:#f3f6fb;font-weight:600} tr:nth-child(even) td{background:#fafbfc}
.s-queued{color:#9a6700}.s-drafted{color:#1a7f37}.s-archived{color:#57606a}
.s-needs_human,.s-failed{color:#b42318;font-weight:600}
code{background:#f4f4f4;padding:1px 4px;border-radius:3px;font-size:12px}
a{color:#0b57d0;text-decoration:none} a:hover{text-decoration:underline}
.warn{background:#fff4f2;border:1px solid #ffd3cc;padding:8px 10px;border-radius:4px}
.rowwarn td{background:#fff8e6}   /* 需求行有提醒：淡黄底，不刺眼 */
/* 工具条 */
.toolbar{position:sticky;top:0;background:#fff;border:1px solid #e3e6ea;border-radius:6px;
 padding:10px 12px;margin:0 0 12px;display:flex;gap:10px;flex-wrap:wrap;align-items:center;z-index:5}
.toolbar label{font-size:12px;color:#555}
.toolbar select,.toolbar input{font:13px/1.4 inherit;padding:4px 6px;border:1px solid #ccd2da;border-radius:4px}
.toolbar input[type=text]{width:180px}
.count{font-size:12px;color:#666;margin-left:auto}
.hide{display:none}
@media print{.toolbar{display:none}body{margin:8mm} a{color:#222}}
"""


# 状态/类型的中文显示统一走 oa_common.labels（2026-11-12 收口）
# 筛选 value 仍用代码，便于与库对齐
STATUS_CN = labels.STATUS_CN
KIND_CN = labels.KIND_CN
DEMAND_CN = {"draft": "草稿", "imported": "待生成申购单", "generated": "已生成申购单",
             "archived": "已归档"}


def esc(x):
    return html.escape(str(x if x is not None else ""))


def fsize(p):
    try:
        return f"{os.path.getsize(p)/1024:.0f} KB"
    except OSError:
        return ""


def file_link(p):
    if not p:
        return ""
    name = Path(p).name
    return f'<a href="file:///{esc(Path(p).as_posix())}">{esc(name)}</a> <span class="meta">{fsize(p)}</span>'


def board_html(tasks, projects, demands=None):
    kinds = sorted({t["kind"] for t in tasks})
    statuses = ["queued", "drafting", "drafted", "submitted", "archived",
                "needs_human", "failed", "parsed", "parsing", "new"]
    rows = []
    for t in tasks:
        p = t.get("payload") if isinstance(t.get("payload"), dict) else {}
        amt = t.get("amount") or p.get("amount") or ""
        if isinstance(amt, (int, float)):
            amt = f"{amt:.2f}"
        day = str(t.get("updated_at") or "")[:10]
        txt = " ".join([str(t.get("matter") or ""), str(t.get("origin") or ""),
                        str(p.get("seller") or ""), str(p.get("inv_no") or "")]).lower()
        rows.append(
            f"<tr data-status='{esc(t['status'])}' data-kind='{esc(t['kind'])}' "
            f"data-day='{esc(day)}' data-text='{esc(txt)}'>"
            f"<td class='s-{esc(t['status'])}'>{esc(STATUS_CN.get(t['status'], t['status']))}</td>"
            f"<td>{esc(KIND_CN.get(t['kind'], t['kind']))}</td>"
            f"<td>{esc(t['matter'])}</td><td class='num'>{esc(amt)}</td>"
            f"<td>{file_link(t.get('src'))}</td>"
            f"<td>{esc(p.get('requestid') or '')}</td>"
            f"<td>{esc((t.get('last_err') or '')[:80])}</td>"
            f"<td>{esc(t.get('updated_at') or '')}</td></tr>")
    proj_rows = []
    for r in projects:
        gap = (r.get("contract_amount") or 0) - (r.get("paid_total") or 0)
        proj_rows.append(
            f"<tr><td>{esc(r.get('code'))}</td><td>{esc(r.get('matter'))}</td>"
            f"<td class='num'>{esc(r.get('contract_amount') or '')}</td>"
            f"<td class='num'>{esc(r.get('paid_total') or 0)}</td>"
            f"<td class='num'>{esc(round(gap, 2) if r.get('contract_amount') else '')}</td>"
            f"<td>{esc(r.get('lane') or '')}</td></tr>")
    # 需求（demands 表）：导入还没生成申购单的那批，最该被看见
    demand_rows = []
    for d in (demands or []):
        warn = d.get("warnings") if isinstance(d.get("warnings"), list) else []
        est = d.get("est_amount")
        demand_rows.append(
            f"<tr class='{'rowwarn' if warn else ''}'>"
            f"<td>{esc(DEMAND_CN.get(d.get('status'), d.get('status')))}</td>"
            f"<td>{esc(d.get('matter'))}</td>"
            f"<td class='num'>{esc(d.get('_items') or '')}</td>"
            f"<td class='num'>{esc(f'{est:.2f}' if isinstance(est, (int, float)) else '')}</td>"
            f"<td>{esc(d.get('dept') or '')}</td><td>{esc(d.get('apply_date') or '')}</td>"
            f"<td>{esc(d.get('use_date') or '')}</td>"
            f"<td>{len(warn)}</td></tr>")
    opts_k = "".join(f"<option value='{esc(k)}'>{esc(KIND_CN.get(k, k))}</option>" for k in kinds)
    opts_s = "".join(f"<option value='{esc(k)}'>{esc(STATUS_CN.get(k, k))}</option>" for k in statuses)

    js = """
<script>
const q=(s,r=document)=>r.querySelector(s);
const selStatus=q('#f-status'), selKind=q('#f-kind'), d1=q('#f-from'), d2=q('#f-to'),
      kw=q('#f-kw'), tbody=q('#tbl tbody'), cnt=q('#cnt');
function dayNum(s){return s?Number(s.replace(/-/g,'')):0}
function apply(){
  const st=selStatus.value, kd=selKind.value, a=dayNum(d1.value), b=dayNum(d2.value),
        k=kw.value.trim().toLowerCase();
  let n=0;
  tbody.querySelectorAll('tr').forEach(tr=>{
    const d=dayNum(tr.dataset.day||'');
    const ok = (!st||tr.dataset.status===st) && (!kd||tr.dataset.kind===kd)
      && (!a||d>=a) && (!b||d<=b) && (!k||(tr.dataset.text||'').includes(k));
    tr.classList.toggle('hide', !ok); if(ok) n++;
  });
  cnt.textContent='显示 '+n+' / '+tbody.querySelectorAll('tr').length+' 条';
}
[selStatus,selKind,d1,d2].forEach(e=>e&&e.addEventListener('change',apply));
if(kw) kw.addEventListener('input',apply);
q('#f-reset').addEventListener('click',()=>{selStatus.value='';selKind.value='';
  d1.value='';d2.value='';kw.value='';apply();});
[selStatus,selKind].forEach(s=>{if(s.options.length>1)s.insertAdjacentHTML('afterbegin',
  "<option value=''>全部</option>");else s.insertAdjacentHTML('afterbegin',"<option value=''>全部</option>")});
apply();
</script>"""

    return f"""<!doctype html><meta charset="utf-8"><title>看板</title><style>{CSS}</style>
<h1>任务看板</h1><div class="meta">生成 {dt.datetime.now():%Y-%m-%d %H:%M} ·
队列 <code>{esc(paths.QUEUE_DB)}</code> · 只读，不可编辑</div>
<h2>任务</h2>
<div class="toolbar">
  <label>状态 <select id="f-status">{opts_s}</select></label>
  <label>类型 <select id="f-kind">{opts_k}</select></label>
  <label>从 <input type="date" id="f-from"></label>
  <label>到 <input type="date" id="f-to"></label>
  <label>关键字 <input type="text" id="f-kw" placeholder="事项 / 收款方 / 发票号 / 原文件名"></label>
  <button id="f-reset">重置</button>
  <span class="count" id="cnt"></span>
</div>
<table id="tbl"><thead><tr><th>状态</th><th>类型</th><th>事项</th><th>金额</th><th>原件</th>
<th>草稿号</th><th>最近错误</th><th>更新时间</th></tr></thead>
<tbody>{''.join(rows) or '<tr><td colspan=8>（空）</td></tr>'}</tbody></table>
<h2>申购需求（demands）</h2>
<table><tr><th>状态</th><th>事项</th><th>项数</th><th>预估金额</th><th>申购部门</th>
<th>申购日期</th><th>预计使用</th><th>提醒</th></tr>
{''.join(demand_rows) or '<tr><td colspan=8>（无待生成需求）</td></tr>'}</table>
<h2>项目（金额链）</h2><table><tr><th>编号</th><th>事项</th><th>合同额</th><th>已付</th><th>未付</th><th>分道</th></tr>
{''.join(proj_rows) or '<tr><td colspan=6>（空）</td></tr>'}</table>
<div class="meta">提示：改数据请走 <code>intake</code>/<code>fill_*</code> 命令或 CSV 导入，不要直接改库。</div>
{js}
"""


def fields_html():
    secs = []
    for f in ff.summary():
        form = f["form"]
        head = (f"<h2>{esc(form)} · {esc(f['label'])} <span class='meta'>workflow "
                f"{esc(f['workflow'])}｜主表 {f['fields']} 项｜复选 {f['checkbox']}｜"
                f"固定值 {f['fixed']}｜明细 {esc(f['details'])}</span></h2>")
        rows = []
        for k in ff.F(form):
            kind = ff.kind_of(form, k)
            note = "明细行" if kind == "detail_row" else ""
            rows.append(f"<tr><td>{esc(k)}</td><td><code>{esc(ff.F(form)[k])}</code></td>"
                        f"<td>{esc(kind)}</td><td>{esc(note)}</td></tr>")
        for label, fid in ff.checkbox(form).items():
            rows.append(f"<tr><td>{esc(label)}</td><td><code>{esc(fid)}</code></td><td>checkbox</td><td></td></tr>")
        for fid, val in ff.fixed(form).items():
            rows.append(f"<tr><td>（固定）</td><td><code>{esc(fid)}</code></td><td>fixed</td><td>{esc(val)}</td></tr>")
        for dname in ff.details(form):
            for k, fid in ff.detail(form, dname).items():
                rows.append(f"<tr><td>{esc(k)}</td><td><code>{esc(fid)}</code></td>"
                            f"<td>{esc(dname)}</td><td>行内控件名={esc(k)}_{{行号}}</td></tr>")
        secs.append(head + "<table><tr><th>业务名</th><th>field_id</th><th>类型</th><th>备注</th></tr>"
                    + "".join(rows) + "</table>")
    return f"""<!doctype html><meta charset="utf-8"><title>表单字段对照卡</title><style>{CSS}</style>
<h1>OA 表单字段对照卡</h1><div class="meta">唯一真源 <code>oa_common\\form_fields.json</code> ·
改字段先改 json 再重导，不要在各模块里另写一份</div>{''.join(secs)}"""


def export_ledgers(out):
    """交付台账 + 归档台账（固定口径，13/8 列原样）。"""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "交付台账"
    ws.append(["生成时间", "功能", "事项", "交付文件", "成员数", "页数", "成员清单", "备注"])
    c = sqlite3.connect(str(paths.QUEUE_DB))
    c.row_factory = sqlite3.Row
    for r in c.execute("SELECT qid,role,path,ts FROM artifacts ORDER BY ts"):
        ws.append([r["ts"], r["role"], "", r["path"], 1, "", Path(r["path"]).name, "队列产物"])
    wb.save(out / "交付台账.xlsx")

    wb2 = Workbook()
    big = wb2.active
    big.title = "采购合同"
    big.append(["编号", "创建时间", "事项名称", "事项类别", "供应商", "合同金额", "税率",
                "签订时间", "应付金额", "已付金额", "未付金额", "付款时间", "其他"])
    small = wb2.create_sheet("日常采购")
    small.append(["编号", "创建时间", "审批状态", "审批日期", "入库单单号", "付款", "供应商", "其他"])
    try:
        from oa_common import moneyline
        for p in project_rows():
            amt = p.get("contract_amount") or 0
            row = [p.get("code"), "", p.get("matter"), p.get("category") or "",
                   "", amt, "", "", amt, p.get("paid_total") or 0,
                   round(amt - (p.get("paid_total") or 0), 2), "", "由金额链导出"]
            (big if amt >= 2000 else small).append(row)
    except Exception as e:
        print("[归档台账] 金额链读取失败（先导空表）:", e)
    wb2.save(out / "归档台账.xlsx")
    c.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    out = Path(a.out) if a.out else (paths.DATA / "50_记录" / "视图")
    out.mkdir(parents=True, exist_ok=True)
    qdb.init()
    tasks = qdb.list_tasks(limit=5000)
    demands = []
    try:
        for d in qdb.list_demands():
            if d.get("status") == "archived":
                continue
            d["_items"] = len(qdb.demand_items(d["id"]))
            demands.append(d)
    except Exception as e:
        print("[看板] 需求读取失败:", e)
    projects = []
    try:
        from oa_common import moneyline
        projects = project_rows()
    except Exception as e:
        print("[看板] 金额链读取失败:", e)
    (out / "看板.html").write_text(board_html(tasks, projects, demands), encoding="utf-8")
    (out / "字段对照卡.html").write_text(fields_html(), encoding="utf-8")
    export_ledgers(out)
    print(f"[ok] 已导出到 {out}")
    for f in ("看板.html", "字段对照卡.html", "交付台账.xlsx", "归档台账.xlsx"):
        p = out / f
        print(f"   {f:18s} {p.stat().st_size/1024:.0f} KB" if p.exists() else f"   {f} 缺")


if __name__ == "__main__":
    main()
