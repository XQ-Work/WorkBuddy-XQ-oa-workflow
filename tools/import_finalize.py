# -*- coding: utf-8 -*-
"""历史导入收尾：金额链 13 条 + 归档台账卡片 + 台账快照 + 进度总览。
供应商/日期取旧《采购项目台账》；已付取匹配到的银行回单额；办结=已付≥合同额。"""
import datetime, re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import paths, moneyline
import openpyxl
from openpyxl.styles import Font, Alignment

TODAY = datetime.date.today().strftime("%Y%m%d")
SRC_LEDGER = paths.DATA / "50_记录/已用投料/20261009-采购项目档案"
RECEIPT_SRC = paths.DATA / "记录/已用投料/20261009-已完成"
# (旧夹前缀, 合同额, 回单文件名含此串)  —— 与 import_archive 的新序一致(2026-001..014)
BATCH = [
 ("2026-002-滤布采购", 9185.4, "滤布采购款"),        # 实际合同=回单9185.4(非预算10035.9)→全额办结
 ("2026-004-污水池堵漏", 38000, None),
 ("2026-007-细格栅维修", 22000, None),
 ("2026-005-发电机排涝采购", 15877, "发电机、排涝用品采购款"),
 ("2026-003-潜污泵采购", 46400, "潜污泵采购预付款"),
 ("2026-006-变频器采购", 8390, "变频器采购款"),
 ("2026-010-机械油及电气配件采购", 8435, "机械油及电气配件采购款"),
 ("2026-012-车辆保险", 3927.17, "车辆保险费"),
 ("2026-008-维修用品采购", 11564, "维修用品采购款"),
 ("2026-009-垃圾清运服务", None, None),
 ("2026-017-高效沉淀池遮阳板", 17500, None),
 ("2026-011-化验室药剂及器具", 8943, None),
 ("2026-016-立式离心泵采购", 12200, "立式离心泵采购预付款"),
 ("2026-015-空压机采购", 5400, None),
 ("维修用品及耗材", 23379, None),                    # 散夹：乾顺 23379 9月 无回单→待付
]
# 散夹不在旧台账，手工补元数据
EXTRA_META = {"维修用品及耗材": dict(sup="荆州区乾顺五金电器经营部", cat="货物类采购",
                                     li="2026-09-15", ap="2026-09-18")}
HDR = ["编号","创建时间","事项名称","事项类别","供应商","合同金额","税率",
       "签订时间","应付金额","已付金额","未付金额","付款时间","其他"]


def ledger_meta():
    # 2026-12-02：数据源已不存在时给明确提示，不再抛 openpyxl 的底层异常
    _p = SRC_LEDGER / "采购项目台账.xlsx"
    if not _p.exists():
        raise SystemExit(
            f"数据源不存在：{_p}\n"
            "这是 2026-09 批量导入的一次性脚本，现行立项流程请用 `oa.py demand` + `oa.py sg`。")
    ws = openpyxl.load_workbook(_p, data_only=True).active
    h = {c.value: i for i, c in enumerate(ws[1])}
    m = {}
    for r in ws.iter_rows(min_row=2, values_only=True):
        code = r[h['项目编号']]
        if code:
            m[str(code)] = dict(sup=r[h['中标供应商']] or "", cat=r[h['采购类别']] or "",
                                li=r[h['立项日期']] or "", ap=r[h['审批日期']] or "")
    return m


def receipt(sub):
    if not sub:
        return None, None, None
    for f in sorted(RECEIPT_SRC.rglob("*.png")):
        if sub in f.name:
            amt = re.search(r"_(\d+(?:\.\d+)?)_", f.name)
            dt = re.search(r"(\d{4}-\d{2}-\d{2})", f.name)
            return f, (float(amt.group(1)) if amt else None), (dt.group(1) if dt else "")
    return None, None, None


def main():
    meta = ledger_meta()
    rows = []
    for i, (old, amt, rs) in enumerate(BATCH, 1):
        code = f"2026-{i:03d}"   # 历史导入专用：按旧编号重建 2026-NNN，不跟随新格式; matter = re.sub(r"^\d{4}-\d{3}-", "", old)
        oldcode = old[:8]
        mm = EXTRA_META.get(matter) or meta.get(oldcode, {})
        _, rec_amt, rec_date = receipt(rs)
        paid = rec_amt or 0
        done = bool(amt) and paid >= float(amt) - 1
        # 金额链：upsert 建/更项目，contract_amount 需直接回写（upsert 不认此列）
        moneyline.upsert_project(code, matter=matter,
                                 category=mm.get("cat") or ("服务类" if "服务" in matter else "货物类"),
                                 lane="合同")
        import sqlite3
        con = sqlite3.connect(str(paths.DB))
        con.execute("UPDATE projects SET contract_amount=?, paid_total=?, gap=? WHERE code=?",
                    (amt, paid, round((amt or 0) - paid, 2), code))
        con.commit(); con.close()
        rows.append([code, str(mm.get("ap") or mm.get("li") or "")[:10], matter,
                     "服务类" if "服务" in (mm.get("cat") or "") + matter else "采购类",
                     mm.get("sup") or "", amt if amt else "", "", str(rec_date or ""),
                     amt if amt else "", paid if paid else "", (round(float(amt) - paid, 2) if amt else ""),
                     rec_date or "", "历史归档导入"])
    # 归档台账采购合同 sheet（两分身）
    from openpyxl import load_workbook
    for led in [paths.DATA / "记录/台账/07_归档台账.xlsx", paths.DATA / "归档/归档台账.xlsx"]:
        wb = load_workbook(led) if led.exists() else openpyxl.Workbook()
        if "Sheet" in wb.sheetnames and wb["Sheet"].max_row == 1:
            wb.remove(wb["Sheet"])
        ws = wb["采购合同"] if "采购合同" in wb.sheetnames else wb.create_sheet("采购合同")
        if ws.max_row == 0 or ws.cell(1, 1).value != "编号":
            ws.append(HDR)
        for rr in range(ws.max_row, 1, -1):        # 幂等：先删同编号旧行(仅本次导入号)
            if str(ws.cell(rr, 1).value or "") in {r[0] for r in rows}:
                ws.delete_rows(rr)
        for r in rows:
            ws.append(r)
        led.parent.mkdir(parents=True, exist_ok=True)
        wb.save(led)
    from oa_common import archive as arc
    snap = arc.refresh_snapshots()
    from oa_common import dashboard
    dashboard.build()
    print("金额链+卡片写入 13 条；快照", len(snap), "项；进度总览重建完成")
    for r in rows:
        print(f"  {r[0]} {r[2]:<12} 合同{r[5]:<9} 已付{r[9]:<9} {'办结' if r[9] and r[5] and float(r[9])>=float(r[5])-1 else '待付'}")


main()
