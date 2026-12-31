# -*- coding: utf-8 -*-
"""申购单生成器（队列②）
输入 JSON -> 填充对应模板 -> 输出到 20_项目/<编号>-<事项>/01_申购单/

2026-11-17（D2=B）：出单即建档——先生成项目夹并取号，申购单直接落 01_申购单，
不再经 10_投料 中转（原 SG_INBOX 弃用）。这样项目编号从立项起就锚定，
后续签字件、发票、回单按编号补进同一个夹。

用法：python make_sg.py --json req.json
req.json 示例：
{
 "类别": "货物",                // 货物 | 服务
 "事项名": "PE配件",
 "金额": 999.91,                // 预估金额，写入文件名供 OA 事项审批取用
 "申购说明": "PE管及配件",
 "预计使用日期": "2026.10",     // 可选
 "明细": [
   {"名称":"PE管","规格":"200","单位":"米","数量":"12","备注":""},
   {"名称":"PE弯头","规格":"200","单位":"个","数量":"5","备注":""}
 ]
}
"""
import argparse
import datetime
import shutil
import json
import re
import sys
from pathlib import Path
import sys as _sys
_sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2]))
from oa_common import paths
from oa_common import archive
from oa_common import projcode

from openpyxl import load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.utils import column_index_from_string, get_column_letter

BASE = paths.STATE
TPL_DIR = paths.TPL_SG
INBOX = paths.SG_INBOX          # 已弃用（2026-11-17 D2=B）：产物直接落 20_项目\<编号>\01_申购单
# 模板关键词、表头单元格、明细表列布局（1 基）
TPL = {
    "货物": {"kw": "采购", "部门": "C2", "日期": "F2", "预计": "F3", "说明": "C4",
             "cols": (1, 2, 3, 4, 5, 6)},
    "服务": {"kw": "服务", "部门": "C2", "日期": "G2", "预计": "G3", "说明": "C4",
             "cols": (1, 2, 3, 5, 6, 7)},
}


def _fmt_amt(x):
    return str(int(x)) if float(x) == int(float(x)) else str(x)


def _today():
    d = datetime.date.today()
    return f"{d.year}.{d.month}.{d.day}"


def _fmt_dmy(v=None):
    """任意写法 → `2026.11.17`（月日不补零，用户确认 2026-11-17）。

    认得 ISO(2026-11-17)、点分(2026.11.17)、中文(2026年11月17日)、纯日期对象。
    """
    if v in (None, ""):
        return _today()
    if isinstance(v, (datetime.date, datetime.datetime)):
        return f"{v.year}.{v.month}.{v.day}"
    m = re.search(r"(\d{4})[.\-/年](\d{1,2})(?:[.\-/月](\d{1,2}))?", str(v))
    if not m:
        return _today()
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
    return f"{y}.{mo}.{d}"


def _next_month(v=None):
    """今天 + 1 个月，只到年月 → `2026.12`（跨年自动进位，用户确认 2026-11-17）。"""
    base = v or datetime.date.today()
    if isinstance(base, str):
        m = re.search(r"(\d{4})[.\-/年](\d{1,2})(?:[.\-/月](\d{1,2}))?", base)
        base = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)) if m \
            else datetime.date.today()
    if isinstance(base, datetime.datetime):
        base = base.date()
    y, mo = base.year, base.month + 1
    if mo > 12:
        y, mo = y + 1, 1
    return f"{y}.{mo}"


def find_approval_row(ws):
    for r in range(ws.max_row, 5, -1):
        v = ws.cell(row=r, column=1).value
        if v and "审批" in str(v):
            return r
    raise RuntimeError("未找到审批意见行，模板结构异常")


def gen(req, source="", demand_id="", proj_dir=None):
    """生成一张申购单。

    proj_dir：显式指定落哪个项目夹（用户确认 2026-11-25：允许同名项目，
    靠「编号的日期+序号」区分）。不传才走 project_dir 按简称查找；
    传了就直接用，避免两个同名项目让 project_dir 报多候选而无法出单。
    """
    cat = req.get("类别", "货物")
    if cat not in TPL:
        raise SystemExit(f"类别须为 货物/服务，收到 {cat}")
    name = req["事项名"]
    amt = req.get("金额")
    rows = req.get("明细") or []
    if not name or not amt:
        raise SystemExit("事项名/金额 必填（金额写入文件名，供事项审批取数）")
    if not rows:
        raise SystemExit("明细不能为空")

    cfg = TPL[cat]
    cands = [p for p in TPL_DIR.glob("申购单*.xls*") if cfg["kw"] in p.name]
    if not cands:
        raise SystemExit(f"模板未找到：{TPL_DIR} 中无含“{cfg['kw']}”的申购单模板")
    tpl_file = cands[0]

    wb = load_workbook(tpl_file)
    ws = wb.active
    ap_row = find_approval_row(ws)
    first, last = 6, ap_row - 1  # 明细区：第6行 至 审批块上一行
    if len(rows) > last - first + 1:
        raise SystemExit(f"明细 {len(rows)} 行超出模板容量 {last - first + 1} 行")

    # 表头：申购日期（台账给了就用，否则今天）；申购部门、预计使用日期、申购说明按需覆盖
    # 日期统一口径（用户确认 2026-11-17）：
    #   申购日期 = 生成当天，格式 2026.11.17（不补零）
    #   预计使用日期 = 当天 + 1 个月，只到年月 2026.12；**无条件覆盖**模板残留值
    ws[cfg["日期"]] = _fmt_dmy(req.get("申购日期"))
    if req.get("申购部门"):
        ws[cfg["部门"]] = str(req["申购部门"])
    ws[cfg["预计"]] = _next_month()
    # 申购说明：人填了就用人的；否则生成「实心轮采购申请」（服务类加“服务”）
    desc = str(req.get("申购说明") or "").strip()
    if not desc or desc == name:
        desc = f"{name}{'服务' if cat == '服务' else ''}采购申请"
    # 大额：金额 ≥2000（与归档分架「采购合同」、m02 大额判据同一阈值，见 projcode.BIG_THRESHOLD）。
    # 追加预计金额与明细指引（用户确认 2026-11-17）。
    big = projcode.is_big(amt)
    if big:
        desc = desc.rstrip("。").rstrip("，")
        desc += (f"，此次申购预计金额{_fmt_amt(amt)}元，\n"
                 "采购物资明细详见申购单及明细。")
    ws[cfg["说明"]] = desc

    # 清空旧明细并写入新明细
    c_no, c_name, c_spec, c_unit, c_qty, c_note = cfg["cols"]
    for r in range(first, last + 1):
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(row=r, column=c)
            if not isinstance(cell, MergedCell):
                cell.value = None
    for i, item in enumerate(rows):
        r = first + i
        ws.cell(row=r, column=c_no, value=i + 1)
        ws.cell(row=r, column=c_name, value=item.get("名称", ""))
        ws.cell(row=r, column=c_spec, value=item.get("规格", ""))
        ws.cell(row=r, column=c_unit, value=item.get("单位", ""))
        ws.cell(row=r, column=c_qty, value=item.get("数量", ""))
        ws.cell(row=r, column=c_note, value=item.get("备注", ""))

    # 明细区格式统一：全区间居中+自动换行；每行按自身内容定高（普通行同高，仅折行那行抬高）
    import math
    from openpyxl.styles import Alignment
    _disp = lambda s: sum(1 if ord(ch) > 0x2E80 else 0.55 for ch in str(s))
    _w = {c: (ws.column_dimensions[get_column_letter(c)].width or 8.43) for c in (c_name, c_spec)}
    _cap = {c: max(4, int(_w[c] / 2)) for c in (c_name, c_spec)}   # 每行大约容纳的汉字数
    for r in range(first, last + 1):
        lines = 1
        if r < first + len(rows):
            it = rows[r - first]
            lines = max(math.ceil(_disp(it.get("名称", "")) / _cap[c_name]),
                        math.ceil(_disp(it.get("规格", "")) / _cap[c_spec]), 1)
        ws.row_dimensions[r].height = 15 * lines + 6
        for c in range(1, ws.max_column + 1):
            cell = ws.cell(row=r, column=c)
            if isinstance(cell, MergedCell):
                continue
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

    # 2026-11-17（D2=B）：出单即建档。先取号建夹，申购单直接落 01_申购单，
    # 不再落 10_投料 等下一次收料（避免「生成件回投料口」的循环与双路径）。
    # 2026-12-02（用户确认）：凡从「生成申购单」开始的一律算新项目，永远新取号，
    # 不复用同名夹、不做任何名称匹配（项目名可重复，靠前缀编号区分）——修 P1-02/P1-04。
    proj = Path(proj_dir) if proj_dir else archive.new_project_dir(name)
    if proj is None or not Path(proj).is_dir():
        raise SystemExit(f"无法为「{name}」建项目夹（编号分配失败）")
    outdir = paths.GEN_SRC / proj.name / "01_申购单"   # 生成源只留生成版（2026-11-24）
    outdir.mkdir(parents=True, exist_ok=True)
    out = outdir / f"申购单（{name}-金额：{_fmt_amt(amt)}）.xlsx"
    # 覆盖旧版（2026-11-17 用户确认）：同事项的旧申购单不再留在 01 夹，
    # 但不删除——移到 50_记录\生成暂存\旧版申购单\<项目>\，可回溯。
    for old in sorted(outdir.glob("申购单（*.xlsx")):
        if old.name == out.name:
            continue
        keep = paths.DATA / "50_记录" / "生成暂存" / "旧版申购单" / proj.name
        keep.mkdir(parents=True, exist_ok=True)
        try:
            shutil.move(str(old), str(keep / old.name))
            print(f"     [覆盖] 旧版 {old.name} → 生成暂存\\旧版申购单\\{proj.name}")
        except OSError as e:
            print(f"     [覆盖] 旧版移走失败：{e}")
    wb.save(out)
    print(f"[ok] 生成 {out.name}（{cat}类，{len(rows)}行明细）")
    print(f"     → 50_记录\\生成版\\{proj.name}\\01_申购单")
    p = projcode.parse(proj.name) or {}
    try:                                    # 项目卡：以主档为真相，这里只是投影
        from oa_common import projcard
        projcard.upsert(
            proj, 项目编号=p.get("code", ""), 项目全名=proj.name, 事项=name,
            建档时间=datetime.datetime.now().strftime("%Y-%m-%d %H:%M"),
            来源=(f"需求表：{Path(source).name}" if source else ""),
            预估金额=_fmt_amt(amt),
            归档架=projcode.shelf_name(amt))     # 预判：≥2000 采购合同 / 其余 日常采购
    except Exception as e:
        print(f"  [项目卡] 写入失败（不影响出单）：{str(e)[:60]}")
    try:                                    # 金额链起点：est 入主档（缺了回执/文案都判不出金额）
        from oa_common import moneyline
        moneyline.set_amount(p.get("code", ""), name, "est", amt,
                             source=(Path(source).name if source else out.name))
    except Exception as e:
        print(f"  [主档] est 写入失败（不影响出单）：{str(e)[:60]}")
    try:                                    # 交付区转PDF失败不影响申购单主产物
        from oa_common import deliver
        deliver.stage("申购单", [out], name)
    except Exception as e:
        print(f"  [交付] 申购单转PDF失败(不影响生成): {str(e)[:60]}")
    return out


SG_LEDGER = paths.LEDGER_SG


def _colmap(ws):
    """表头名(去掉尾部*) -> 列号。台账挪列/加列/改名(除关键字)都不用动代码。"""
    m = {}
    for c in range(1, ws.max_column + 1):
        h = str(ws.cell(1, c).value or '').strip().rstrip('*')
        if h:
            m.setdefault(h, c)
    return m


def read_ledger_groups():
    """读申购单需求台账 -> [(事项名, 组信息)]；状态为空且非示例的行才处理。"""
    wb = load_workbook(SG_LEDGER, data_only=True)
    ws = wb["需求台账"]
    m = _colmap(ws)

    def val(r, key):
        c = m.get(key)
        v = ws.cell(row=r, column=c).value if c else None
        return str(v).strip() if v is not None else ""

    groups, order = {}, []
    for r in range(2, ws.max_row + 1):
        name = val(r, "事项名")
        if not name or val(r, "状态") in ("示例", "已生成"):
            continue
        g = groups.setdefault(name, {"rows": [], "类别": "", "金额": "", "申购说明": "",
                                     "预计使用日期": "", "申购部门": "", "申购日期": ""})
        g["rows"].append({"row": r, "名称": val(r, "物资名称"),
                          "规格": val(r, "规格型号及技术要求"), "单位": val(r, "单位"),
                          "数量": val(r, "数量"), "备注": val(r, "备注")})
        if len(g["rows"]) == 1:
            order.append(name)
            cat = val(r, "类别")
            g["类别"] = "服务" if "服务" in cat else "货物"
            g["金额"] = val(r, "预估金额（元）") or val(r, "预估金额")
            g["申购说明"] = val(r, "申购说明")
            g["预计使用日期"] = val(r, "预计使用日期")
            g["申购部门"] = val(r, "申购部门")
            g["申购日期"] = val(r, "申购日期")
    wb.close()
    return [(name, groups[name]) for name in order]


def read_demand_groups():
    """从 queue.db 的 demands 表读待生成需求（2026-11-12 起为主通道）。

    2026-11-17：同一事项可能因为「改一版重导」留下多条 imported。
    这里只取 created_at 最新的一条，其余转 superseded（不删，可查）。

    返回 [(事项名, 组信息)]，组信息与 read_ledger_groups 同形，
    额外带 demand_id / source_file 供生成后置状态与项目卡。
    """
    from oa_common import queue_db as qdb
    rows_all = qdb.list_demands(status="imported")
    newest = {}
    for d in rows_all:
        cur = newest.get(d["matter"])
        # created_at 只到秒，同秒内靠 rowid（插入顺序）分先后
        key = (str(d.get("created_at") or ""), int(d.get("_rid") or 0))
        if cur is None or key > (str(cur.get("created_at") or ""), int(cur.get("_rid") or 0)):
            newest[d["matter"]] = d
    for d in rows_all:                       # 旧版作废（保留可查）
        if newest.get(d["matter"], {}).get("id") != d["id"]:
            qdb.set_demand_status(d["id"], "superseded")
            print(f"[demands] 「{d['matter']}」旧版转 superseded：{d['id']}")

    out = []
    for matter, d in newest.items():
        items = qdb.demand_items(d["id"])
        rows = [{"名称": i.get("name") or "", "规格": i.get("spec") or "",
                 "单位": i.get("unit") or "", "数量": i.get("qty"),
                 "备注": i.get("note") or ""} for i in items]
        g = {"rows": rows,
             "类别": "服务" if "服务" in (d.get("category") or "") else "货物",
             "金额": "" if d.get("est_amount") in (None, "") else d["est_amount"],
             "申购说明": d.get("note") or d["matter"],
             "预计使用日期": d.get("use_date") or "",
             "申购部门": d.get("dept") or "",
             "申购日期": d.get("apply_date") or "",
             "demand_id": d["id"],
             "source_file": d.get("source_file") or ""}
        out.append((matter, g))
    return out


def write_back(rows, status="已生成"):
    wb = load_workbook(SG_LEDGER)
    ws = wb["需求台账"]
    m = _colmap(ws)
    c_st, c_tm = m.get("状态"), m.get("生成时间")
    now = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    for r in rows:
        if c_st:
            ws.cell(row=r, column=c_st, value=status)
        if c_tm:
            ws.cell(row=r, column=c_tm, value=now)
    wb.save(SG_LEDGER)


def run_ledger(source="auto"):
    """批量生成申购单。来源优先 queue.db 的 demands，其次 01 需求台账 xlsx。"""
    from oa_common import queue_db as qdb

    groups, label = [], ""
    if source in ("auto", "db"):
        groups = read_demand_groups()
        label = "demands 表"
    if not groups and source in ("auto", "xlsx"):
        try:
            groups = read_ledger_groups()
            label = "01 需求台账 xlsx"
        except FileNotFoundError:
            groups, label = [], ""
    if not groups:
        print("[ledger] 没有待生成的申购单（demands 里无 imported 需求，台账也没有待处理行）")
        return 0

    print(f"[ledger] 来源：{label}｜待生成 {len(groups)} 单")
    ok, fail = 0, 0
    for name, g in groups:
        try:
            req = {"类别": g["类别"] or "货物", "事项名": name, "金额": g["金额"],
                   "申购说明": g["申购说明"] or name,
                   "预计使用日期": g["预计使用日期"],
                   "申购部门": g["申购部门"], "申购日期": g["申购日期"],
                   "明细": [{k: it[k] for k in ("名称", "规格", "单位", "数量", "备注")}
                            for it in g["rows"]]}
            gen(req, source=g.get("source_file", ""), demand_id=g.get("demand_id", ""))
            if g.get("demand_id"):
                qdb.set_demand_status(g["demand_id"], "generated")
            else:
                write_back([it["row"] for it in g["rows"]])
            ok += 1
        except (SystemExit, Exception) as e:
            # 单组失败不中断整批（2026-12-01 全流程验证 P0）：AmbiguousProject 等业务
            # 异常不是 SystemExit，此前会冒泡终止后面所有单；类型名一并打印便于定位。
            print(f"[ledger] 组『{name}』生成失败：{type(e).__name__}: {e}")
            fail += 1
    print(f"[ledger] 完成：成功{ok}单，失败{fail}单")
    return 0 if fail == 0 else 2


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", help="单条需求 JSON 文件路径")
    ap.add_argument("--ledger", action="store_true",
                    help="批量模式：优先读 demands 表，其次读 01 需求台账")
    ap.add_argument("--from", dest="source", default="auto",
                    choices=["auto", "db", "xlsx"],
                    help="批量来源：auto（默认）/ db（demands）/ xlsx（旧台账）")
    args = ap.parse_args()
    if args.ledger:
        raise SystemExit(run_ledger(args.source))
    if not args.json:
        ap.error("需指定 --json 或 --ledger")
    req = json.loads(Path(args.json).read_text(encoding="utf-8"))
    gen(req)


if __name__ == "__main__":
    main()
