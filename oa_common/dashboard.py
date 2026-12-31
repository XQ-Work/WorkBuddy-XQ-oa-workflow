# -*- coding: utf-8 -*-
"""进度总览 dashboard（定稿版式 v15）：真实数据聚合生成 记录/进度总览.xlsx。

页1 进度总览：一行一个项目；流程三列 + 附件十列矩阵（列头=应交清单，
       格=已上传/未上传/—，红绿底色）+ 供应商/时间/下一步/灯。
页2 速查：固定手册模板（命名→清单矩阵→范例→灯→口径→口诀）。

判定口径（定稿）：
  流程状态  未完成=无草稿；已完成=草稿已存/已提交未办结；已归档=办结回写
  已上传    项目夹有实物 且 对应流程草稿已存（双确认）；未上传=缺其一
  附件列     仅在该流程已发起后激活（未到=—），水瀑式点亮
  供应商    合同乙方 → 发票销售方(付款台账收款单位) → 回单收款人 逐级
  灯        红=超付/草稿失败/名实存疑；黄=有未上传或队列待发；绿=无事
数据源：记录/项目档案 + 三张发起台账 + moneyline主档 + intake队列 + docindex。
CLI：python -m oa_common.dashboard      （intake run/flush 尾部自动调用）
"""
import datetime as dt
import json
import re
import sys
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.cell.cell import MergedCell

from oa_common import paths, moneyline

OUT = paths.BOARD                                     # 50_记录\进度总览.xlsx（进度视角）
DOC_BOARD = Path(paths.DATA) / "20_项目" / "文档总目录.xlsx"   # 跨项目文件清单（2026-11-19）
F_N = lambda sz=9, b=False, col=None: Font(name="微软雅黑", size=sz, bold=b,
                                           color=col or "000000")
CTR = Alignment(wrap_text=True, vertical="center", horizontal="center")
THIN = Border(*[Side(style="thin", color="DDDDDD")]*4)
BLUE = PatternFill("solid", fgColor="4472C4")
G1 = PatternFill("solid", fgColor="8EA9DB")
G2 = PatternFill("solid", fgColor="A9D08E")
UP_F = PatternFill("solid", fgColor="E7F4E4")
DN_F = PatternFill("solid", fgColor="FDE9E9")
LAMP = {"绿": "C6EFCE", "黄": "FFEB9C", "红": "FFC7CE"}
S1, S2, S3 = "未完成", "已完成", "已归档"
UP, DN, NA = "已上传", "未上传", "—"

HEAD = ["编号", "事项", "类别",
        "预估金额", "成交价", "合同金额", "生效金额", "归档架",   # 2026-11-19 新增 5 列
        "供应商（全称）", "创建时间", "最近办理日期", "齐套",
        "流程｜事项审批", "流程｜合同会签", "流程｜付款流程",
        "附件｜申购单", "附件｜事项审批", "附件｜报告单", "附件｜报价单", "附件｜采购合同",
        "附件｜合同会签", "附件｜用印合同", "附件｜发票", "附件｜付款单", "附件｜回单",
        "下一步该干嘛", "灯"]
ATT_COL = HEAD.index("附件｜申购单")          # 附件列起始位置（供 miss 取名用）
# 附件列：(匹配材料词, 排除词, 激活条件键)
ATTACH = [
    ("申购单", None, "m02"), ("事项审批", None, "m05"),
    ("比质比价报告单|报告单", None, "m05"), ("供应商报价单及资质|报价单", None, "m05"),
    ("采购合同", "已用印|盖章", "m05"),
    ("合同会签|流程会签", None, "m06"), ("采购合同", "已用印|盖章|invert", "m06"),
    ("发票|dzfp", None, "m06"), ("付款单", None, "m06"),
    ("回单", None, "m07"),
]


def norm(s):
    return re.sub(r"[（）()\s\-_·、,，【】]", "", str(s or ""))


def _rows(path, sheet):
    if not Path(path).exists():
        return []
    wb = load_workbook(path, read_only=True, data_only=True)
    ws = wb[sheet]
    out = [[(c if c is not None else "") for c in row]
           for row in ws.iter_rows(min_row=2, values_only=True)]
    wb.close()
    return [r for r in out if any(str(x).strip() for x in r)]


def load_data():
    """项目档案目录 + 三台账 + 队列 + 主档，按项目编号归组。
    双轨后：任务轨(记录/项目档案)是结构与附件识别基准；归档架上只是定稿册，
    仅用于把同编号标记为已归档，绝不覆盖 dir/files。"""
    projs = {}
    if paths.ARCHIVE.is_dir():
        for d in sorted(paths.ARCHIVE.iterdir()):
            if d.is_dir() and __import__("oa_common.projcode", fromlist=["x"]).is_code(d.name):
                code, matter = moneyline.code_from_path(d.name)
                projs[code] = dict(code=code, matter=matter, dir=d, files={},
                                   m02=[], m05=[], m06=[], archived=False)
                for sub in d.rglob("*"):
                    if sub.is_file():
                        projs[code]["files"].setdefault(sub.parent.name[:2], []).append(sub)
    # 归档架：〔办结〕册才算已归档(灰、不催)；〔归档·待付〕册=已入档但钱未清，保持在途催回单
    for root in (paths.ARCHIVED_SMALL, paths.ARCHIVED_LARGE):
        if not root.is_dir():
            continue
        # 2026-11-23 起结构为 <架>\<年>\<项目夹>；老结构 <年>\<架>\<项目夹> 也兼容
        _cands = []
        for x in sorted(root.iterdir()):
            if not x.is_dir():
                continue
            if x.name.isdigit():
                _cands.extend(sorted(x.iterdir()))
            else:
                _cands.append(x)
        for d in _cands:
            _is_code = __import__("oa_common.projcode", fromlist=["x"]).is_code
            if d.is_dir() and _is_code(d.name):
                code, matter = moneyline.code_from_path(d.name)
                done = "办结" in d.name
                if code in projs:
                    projs[code]["archived"] = done
                    projs[code]["filed_pending"] = not done
                else:   # 架上有、任务轨已不在（异常/历史）：以架上册兜底登记
                    projs[code] = dict(code=code, matter=matter, dir=d, files={},
                                       m02=[], m05=[], m06=[], archived=done,
                                       filed_pending=not done)
                    for sub in d.rglob("*"):
                        if sub.is_file():
                            projs[code]["files"].setdefault(sub.parent.name[:2], []).append(sub)
    def link(rows, key, proj_col, name_cols):
        for r in rows:
            code = str(r[proj_col - 1] if len(r) >= proj_col else "").strip()
            if code in projs:
                projs[code][key].append(r)
                continue
            # 无编号列的行按名称回退匹配
            for c in name_cols:
                nm = norm(r[c - 1] if len(r) >= c else "")
                if len(nm) >= 3:
                    for p in projs.values():
                        if nm in norm(p["matter"]) or norm(p["matter"]) in nm:
                            p[key].append(r)
                            break
                    else:
                        continue
                    break
    # 2026-11-12 切队列库：三张发起台账不再读，改由 queue.db 合成同形行
    from oa_common import queue_db as qdb
    link(_q_rows("m02", 17, 12, 1), "m02", 17, [2, 5])
    link(_q_rows("m05", 15, 10, 2, 6), "m05", 15, [3, 7])
    link(_q_rows("m06", 15, 10, 1), "m06", 15, [2])
    q = {}
    for t in qdb.list_tasks(limit=2000):
        if t["status"] in ("queued", "failed", "needs_human", "parsing"):
            q.setdefault(t["matter"], []).append({
                "status": t["status"], "matter": t["matter"], "type": t["kind"]})
    return projs, q


def has_file(files, words, neg=None, matter=""):
    for f in files:
        n = norm(f.name)
        if any(norm(w) in n for w in words) and \
           not (neg and any(norm(x) in n for x in neg)):
            return True
    return False


DONE_WORDS = ("已存草稿", "已保存草稿", "已提交")
# 中文名单一真源：oa_common/labels.py（2026-11-12）
from oa_common import labels as _labels  # noqa: E402

Q_WORD = {          # 仅覆盖「台账用语」与通用译名不同的状态
    "archived": "已付款",     # 付款流程办结
    # 2026-11-13：原来 queued/parsed/new 也叫「待确认」，与 needs_human 撞词，
    # 看板上一列分不清「等发草稿」和「等人处理」。改回各自本名。
    "queued": "待发草稿",
    "parsed": "待发草稿",
    "parsing": "解析中",
    "new": "新建",
}


def _status_word(kind, status):
    """队列状态 → 台账用语。

    「已付款」只对付款流程成立；事项审批/合同会签办结说「已办结」更贴切，
    而 flow_state 的 arch_words 两者都认（2026-11-12）。
    """
    if status == "archived" and kind in ("m02", "m05"):
        return "已办结"
    return Q_WORD.get(status) or _labels.status_cn(status)


def _q_rows(kind, width, status_idx, matter_idx, name_idx2=None):
    """把队列任务合成为台账同形行（列位保持旧布局，下游逻辑不用改）。

    列位对照（旧台账列号 → 索引）：
      02 发起台账 17 列：2 事由(1)、4 金额(3)、13 状态(12)、17 项目编号(16)
      04 合同台账 15 列：3 合同名称(2)、4 金额(3)、11 状态(10)、15 项目编号(14)
      05 付款台账 15 列：2 合同名称(1)、4 收款单位(3)、5 付款金额(4)、11 状态(10)
    """
    from oa_common import queue_db as qdb
    out = []
    for t in qdb.list_tasks(kind=kind, limit=5000):
        p = t.get("payload") if isinstance(t.get("payload"), dict) else {}
        r = [""] * width
        r[status_idx] = _status_word(kind, t["status"])
        r[matter_idx] = t["matter"]
        if name_idx2 is not None and name_idx2 < width:
            r[name_idx2] = t["matter"]
        # 金额：先队列列（收料时文件名「金额：」），空了再取 payload 里抽到的
        # 合同金额/发票价税合计（2026-11-12 修：原来只看队列列，抽取成功也显示空）
        amt = t.get("amount")
        if amt in (None, ""):
            amt = p.get("amount")
        if kind == "m06":                       # 05 台账：收款单位(3)、付款金额(4)
            if width > 3:
                r[3] = p.get("seller", "")
            if width > 4 and amt not in (None, ""):
                r[4] = amt
        elif amt not in (None, ""):             # 02/04 台账：金额都在第 4 列
            r[3] = amt
        if kind == "m05" and width > 5:         # 04 台账：乙方在第 6 列（供应商列直接取它）
            r[5] = p.get("party_b", "")
        # 项目编号固定在最后一列：02 是第 17 列、04/05 是第 15 列
        if width >= 15:
            r[width - 1] = t.get("code") or ""
        if kind in ("m05", "m06") and width > 11:
            r[11] = p.get("requestid", "")       # 草稿编号列
        out.append(r)
    return out


def flow_state(rows, col_status, done_words=DONE_WORDS, arch_words=("已付款", "已办结")):
    if not rows:
        return S1
    st = [str(r[col_status]) for r in rows]
    if any(any(w in s for w in arch_words) for s in st) and \
       all(any(w in s for w in arch_words + ("已办结",)) for s in st):
        return S3
    if any(any(w in s for w in done_words) for s in st):
        return S2
    return S1


def build():
    projs, queue = load_data()
    wb = Workbook()
    ws = wb.active
    ws.title = "在办"
    for c, h in enumerate(HEAD, 1):
        cell = ws.cell(1, c, h)
        cell.font = F_N(9, True, "FFFFFF")
        cell.fill = G1 if h.startswith("流程") else (G2 if h.startswith("附件") else BLUE)
        cell.alignment = CTR
    ws.row_dimensions[1].height = 26
    widths = [9, 12, 5, 9, 9, 9, 9, 8, 16, 9, 9, 8,
              7, 7, 7, 8, 8, 8, 8, 8, 8, 8, 8, 8, 7, 16, 5]
    for i, w in enumerate(widths):
        ws.column_dimensions[get_column_letter(i + 1)].width = w
    ws.freeze_panes = "B2"

    r = 2
    # 「在办」只放未归档项目；已归档的进 40_归档\_归档总览.xlsx（2026-11-19）
    order = [p for p in sorted(projs.values(), key=lambda x: x["code"])
             if not p.get("archived")]
    for p in order:
        files = p["files"]
        st01 = flow_state(p["m02"], 12)
        st05 = flow_state(p["m05"], 10)
        st06 = flow_state(p["m06"], 10)
        # B 车道（<2000 免 OA）：付款全走线下，别显示成「未完成」去催草稿
        if st06 == S1 and p["m06"] and all(str(x[10]) == "线下付款" for x in p["m06"]):
            st06 = "线下付款"
        # B 车道：有审批但没合同且金额 <2000；或队列里已是「线下付款」（发票先到也算）
        lane_b = (bool(p["m02"]) and not p["m05"] and _amount(p) < 2000) or \
                 (bool(p["m06"]) and st06 == "线下付款" and not p["m05"])
        active = {"m02": bool(p["m02"]),
                  "m05": (not lane_b) and p["m05"] and st05 != S1,
                  "m06": (not lane_b) and p["m06"] and st06 != S1,
                  "m07": any("已付款" in str(x[10]) for x in p["m06"])}
        # 附件按文件名匹配，扫全项目九类子夹即可；
        # 原来按 (m02:01,04 / m05:01-04 / m06:05 / m07:05) 分池，
        # 漏了 06_采购合同、07_付款、09_银行回单 —— 真实项目里 发票/付款单 永远显示"未上传"（2026-11-12 修）
        ALL_DIRS = tuple(f"0{i}" for i in range(1, 10))
        dirs = {k: ALL_DIRS for k in ("m02", "m05", "m06", "m07")}
        cells = []
        pay_started = bool(p["m06"])
        for words, neg, key in ATTACH:
            words = words.split("|")
            negs = [x for x in (neg or "").split("|") if x and x != "invert"] or None
            if not active.get(key):
                cells.append(NA)
                continue
            pool = [f for d in dirs[key] for f in files.get(d, [])]
            if key == "m05" and words == ["采购合同"]:
                ok = has_file(pool, ["采购合同"], ["已用印", "盖章"])
            elif key == "m06" and words == ["采购合同"]:      # 用印合同列
                ok = has_file(pool, ["已用印", "盖章"])
            elif key == "m07":
                ok = any(f.suffix.lower() in (".png", ".jpg") for f in pool) or active["m07"]
            else:
                ok = has_file(pool, words, negs)
            if key == "m06" and not pay_started:
                cells.append(NA)     # 付款流程未建台账行：附件列先不逼问
            else:
                cells.append(UP if ok else DN)   # 已上传=档案有实物；流程进度列管草稿
        supplier = _supplier(p)
        amount = _amount(p)
        created = _cdate(p)
        last = _lastdate(p)
        flags = moneyline.flags(p["code"])
        miss = [HEAD[ATT_COL + i].split("｜")[1] for i, v in enumerate(cells) if v == DN]
        qk = queue.get(p["matter"], [])
        if flags or any(i["status"] == "failed" for i in qk):
            lamp, nxt = "红", "；".join(flags + ["有草稿发送失败，人工核对后重试 flush"])
        elif miss or qk or st01 == S1 or (st05 == S1 and not lane_b and p["m02"]):
            lamp = "黄"
            parts = []
            if qk:
                parts.append("跑 flush 发草稿")
            if miss:
                parts.append("补投：" + "、".join(miss) + "（事项名）投 输入/")
            if st01 == S1 and p["m02"]:
                parts.append("事项审批台账待确认/待发")
            nxt = "；".join(parts)
        else:
            lamp, nxt = "绿", "无（正常/已闭环）"
        info = moneyline.get(p["code"]) or {}
        est = _f(info.get("est_amount"))
        deal = _f(info.get("deal_amount"))
        contract = _f(info.get("contract_amount")) or amount
        eff = deal or contract or est
        shelf = "采购合同" if (eff or 0) >= moneyline.SMALL_LIMIT else "日常采购"
        try:
            from oa_common import kit
            kt = kit.label(kit.evaluate(p["dir"]))
        except Exception:
            kt = ""
        vals = [p["code"], p["matter"], _cat(p),
                f"{est:.2f}" if est else NA, f"{deal:.2f}" if deal else NA,
                f"{contract:.2f}" if contract else NA, f"{eff:.2f}" if eff else NA,
                shelf, supplier, created, last, kt,
                st01, (NA if lane_b else st05), st06] + cells + [nxt, lamp]
        for c, v in enumerate(vals, 1):
            cell = ws.cell(r, c, v)
            cell.font = F_N()
            cell.alignment = CTR
            cell.border = THIN
            if v in (S2, S3):
                cell.font = F_N(col="2E7D32", b=(v == S3))
            elif v == S1:
                cell.font = F_N(col="B45309")
            elif v == UP:
                cell.font = F_N(col="2E7D32")
                cell.fill = UP_F
            elif v == DN:
                cell.font = F_N(col="C62828", b=True)
                cell.fill = DN_F
            if c == len(HEAD):
                cell.fill = PatternFill("solid", fgColor=LAMP[v])
        if p.get("archived"):
            ws.cell(r - 0 if False else r, 1).value = str(ws.cell(r, 1).value) + "（已归档）"
            for c in range(1, len(HEAD) + 1):
                cell = ws.cell(r, c)
                cell.font = F_N(col="999999")
                cell.fill = PatternFill(fill_type=None)
            ws.cell(r, len(HEAD) - 0).value = "—"   # 归档行不再催办
        r += 1
    if r == 2:
        ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=len(HEAD))
        cell = ws.cell(2, 1, "（暂无项目——把第一批材料投进 输入/ 并跑 intake_all.py run）")
        cell.font = F_N(col="808080")
        cell.alignment = CTR
    _guide(wb)
    for p in projs.values():          # 每项目一份项目文件目录（2026-11-19）
        try:
            write_project_index(p)
        except Exception as e:
            print(f"  [目录] {p['code']} 生成失败：{str(e)[:60]}")
    OUT.parent.mkdir(parents=True, exist_ok=True)
    wb.save(OUT)
    return OUT, r - 2


def doc_board(projs=None):
    """`20_项目\\文档总目录.xlsx`：跨项目文件清单（不含进度信息）。

    2026-11-19 改为按参考区样例生成（两个 sheet：总目录 + 全部文件详情），
    生成器在 `tools/build_doc_catalog.py`；这里只做转发，避免两处格式各写各的。
    """
    import sys as _sys
    _tools = str(Path(__file__).resolve().parents[1] / "tools")
    if _tools not in _sys.path:
        _sys.path.insert(0, _tools)
    from build_doc_catalog import build as _build
    out, _n_proj, n_file = _build()
    # 已完成区按年各刷一份（2026-11-23）：格式与在办总目录同一套生成器
    try:
        _done = Path(paths.ARCHIVE) / "已完成"
        if _done.is_dir():
            for _y in sorted(_done.iterdir()):
                if _y.is_dir():
                    _build(root=_y, out=_y / f"{_y.name}_文档总目录.xlsx",
                           title=f"{_y.name} 已完成项目档案总目录")
    except Exception:
        pass
    return out, n_file


def _f(v):
    """宽松转 float：None/'' 返回 None。"""
    if v in (None, ""):
        return None
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _amount(p):
    for x in p["m05"]:
        try:
            return float(str(x[3]).replace(",", ""))
        except (ValueError, IndexError):
            pass
    for x in reversed(p["m02"]):
        try:
            return float(str(x[3]).replace(",", ""))
        except (ValueError, IndexError):
            pass
    return 0


def _supplier(p):
    for x in p["m05"]:
        if str(x[5]).strip():
            return str(x[5]).strip()
    for x in p["m06"]:
        if str(x[3]).strip():
            return str(x[3]).strip()
    return ""


def _cat(p):
    for x in p["m02"]:
        t = str(x[2])
        return "货物" if "货物" in t else ("服务" if "服务" in t else "")
    return ""


def _cdate(p):
    try:
        return dt.datetime.fromtimestamp(p["dir"].stat().st_ctime).strftime("%Y-%m-%d")
    except OSError:
        return ""


def _lastdate(p):
    ds = []
    for d in p["files"].values():
        for f in d:
            ds.append(dt.datetime.fromtimestamp(f.stat().st_mtime).strftime("%Y-%m-%d"))
    for rows, col in ((p["m02"], 14), (p["m05"], 12), (p["m06"], 12)):
        for x in rows:
            v = re.search(r"\d{4}-\d{2}-\d{2}", str(x[col]))
            if v:
                ds.append(v.group())
    return max(ds)[:10] if ds else ""


# ── 页2：文档清单（2026-11-19）──────────────────────────────
DOC_HEAD = ["项目编号", "事项", "架", "环节", "文件名", "页数", "日期"]


def _pages(f):
    """PDF 页数；非 PDF 或读不出留空。"""
    if f.suffix.lower() != ".pdf":
        return ""
    try:
        import pymupdf
        d = pymupdf.open(str(f))
        n = d.page_count
        d.close()
        return n
    except Exception:
        return ""


def _doclist(wb, projs, shelf="在办"):
    """一行一个文件，按「项目编号 + 环节」排序。"""
    ws = wb.create_sheet("文档清单")
    for c, h in enumerate(DOC_HEAD, 1):
        cell = ws.cell(1, c, h)
        cell.font = F_N(9, True, "FFFFFF")
        cell.fill = BLUE
        cell.alignment = CTR
    for i, w in enumerate([12, 20, 9, 14, 46, 6, 10]):
        ws.column_dimensions[get_column_letter(i + 1)].width = w
    ws.freeze_panes = "A2"

    rows = []
    for p in sorted(projs.values(), key=lambda x: x["code"]):
        if shelf == "在办" and p.get("archived"):
            continue
        seen = set()
        for files in (p.get("files") or {}).values():
            for f in files:
                if f.name.startswith(("_", "~$")) or f.name.startswith("项目文件目录"):
                    continue                       # 项目卡/临时件/目录清单不算档案
                k = (str(f), f.name)
                if k in seen:
                    continue
                seen.add(k)
                stage = f.parent.name                  # 01_申购单 这种完整夹名
                rows.append((p["code"], p["matter"], shelf, stage, f.name, _pages(f),
                             __import__("datetime").date.fromtimestamp(f.stat().st_mtime).isoformat()))
    rows.sort(key=lambda x: (x[0], x[3], x[4]))
    for r, vals in enumerate(rows, 2):
        for c, v in enumerate(vals, 1):
            cell = ws.cell(r, c, v)
            cell.font = F_N()
            cell.border = THIN
            cell.alignment = CTR if c in (1, 3, 6, 7) else Alignment(horizontal="left", vertical="center")
    return len(rows)


STAGES = [("01", "申购单", "01_申购单"), ("02", "事项审批", "02_事项审批"),
          ("03", "比质比价", "03_比质比价"), ("04", "报价资质", "04_报价资质"),
          ("05", "合同会签", "05_合同会签"), ("06", "采购合同", "06_采购合同"),
          ("07", "付款", "07_付款"), ("08", "验收资料", "08_验收资料"),
          ("09", "银行回单", "09_银行回单")]


def write_project_index(p):
    """每个项目夹根下写 `项目文件目录.xlsx`（参考区结构，2026-11-19）。

    归档后随项目夹走、留在归档夹根；归档册取件时按文件名排除它。
    缺的环节也占一行标「（待补）」，翻开就知道差什么。
    """
    import datetime as dt

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    root = Path(p["dir"])
    if not root.is_dir():
        return None
    info = moneyline.get(p["code"]) or {}
    deal = _f(info.get("deal_amount"))
    contract = _f(info.get("contract_amount"))
    est = _f(info.get("est_amount"))
    # 取证顺序：成交价 > 合同额 > 台账合同金额 > 申购预估 > 已付合计
    eff = (deal or contract or _amount(p) or est
           or _f(info.get("paid_total")) or 0)
    if not eff:            # 台账/流程都还没金额的新项目，退到项目卡（2026-12-01）
        try:
            from oa_common import projcard
            _kv = projcard._parse(Path(p["dir"]) / "_项目卡.md")
            for _k in ("预估金额", "合同额", "发票额", "付款额", "事项审批额"):
                _v = (_kv.get(_k) or "").replace(",", "").strip()
                if _v:
                    eff = float(_v)
                    break
        except Exception:
            pass
    if not eff:            # 项目卡也空（中途接手、只投了申购单的项目），从入档件名里的「金额：X」取
        for _folder in ("01_申购单", "02_事项审批", "07_付款", "08_验收资料"):
            _d = Path(p["dir"]) / _folder
            if not _d.is_dir():
                continue
            for _pf in sorted(_d.iterdir()):
                _m = re.search(r"金额[：:]\s*([\d,]+(?:\.\d+)?)", _pf.name)
                if _m:
                    try:
                        eff = float(_m.group(1).replace(",", ""))
                    except ValueError:
                        eff = 0
                    break
            if eff:
                break
    shelf = "采购合同" if eff >= moneyline.SMALL_LIMIT else "日常采购"

    wb = Workbook()
    ws = wb.active
    ws.title = "目录"
    ws["A1"] = "项目文件目录"
    ws["A1"].font = Font(size=14, bold=True)
    r = 2
    for k, v in (("项目编号", p["code"]), ("事项", p["matter"]),
                 ("生效金额", f"{eff:.2f}" if eff else "—"), ("归档架", shelf),
                 ("更新时间", dt.datetime.now().strftime("%Y-%m-%d %H:%M"))):
        ws.cell(r, 1, k).font = Font(bold=True)
        ws.cell(r, 2, v)
        r += 1
    r += 1
    for c, h in enumerate(["序号", "环节", "文件名", "页数", "日期"], 1):
        cell = ws.cell(r, c, h)
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="4472C4")
        cell.alignment = Alignment(horizontal="center")
    r += 1
    # <2000 的日常采购没有比质比价/报价资质/合同会签/采购合同这几个环节，
    # 空着不是「缺件」。原来一律标「（待补）」，用户 2026-12-01 指出这是误报。
    small = bool(eff) and eff < moneyline.SMALL_LIMIT
    for code, name, folder in STAGES:
        d = root / folder
        files = ([f for f in d.iterdir()
                  if f.is_file() and not f.name.startswith(("~$", "_"))
                  and f.suffix.lower() not in (".xlsx", ".xls", ".docx", ".doc")]
                 if d.is_dir() else [])
        if not files:
            ws.cell(r, 1, code)
            ws.cell(r, 2, name)
            ws.cell(r, 3, "不适用（<2000，无此环节）"
                    if (small and code in ("03", "04", "05", "06")) else "（待补）")
            r += 1
            continue
        for f in sorted(files):
            ws.cell(r, 1, code)
            ws.cell(r, 2, name)
            ws.cell(r, 3, f.name)
            ws.cell(r, 4, _pages(f))
            ws.cell(r, 5, dt.date.fromtimestamp(f.stat().st_mtime).isoformat())
            r += 1
    for i, w in enumerate([6, 14, 48, 6, 11]):
        ws.column_dimensions[get_column_letter(i + 1)].width = w
    out = root / "项目文件目录.xlsx"
    wb.save(out)
    return out


# ── 页3：归档总览（40_归档\_归档总览.xlsx，2026-11-19）──────────
def archived_board(projs=None):
    """已归档项目按架分表：采购合同 / 日常采购 + 文档清单。"""
    projs = projs or load_data()[0]
    filed = {k: v for k, v in projs.items() if v.get("archived")}
    wb = Workbook()
    first = True
    for shelf, key in (("采购合同", "large"), ("日常采购", "small")):
        ws = wb.active if first else wb.create_sheet()
        ws.title = shelf
        first = False
        head = ["编号", "事项", "类别", "成交价", "合同金额", "供应商（全称）",
                "创建时间", "归档日", "齐套"]
        for c, h in enumerate(head, 1):
            cell = ws.cell(1, c, h)
            cell.font = F_N(9, True, "FFFFFF")
            cell.fill = BLUE
            cell.alignment = CTR
        for i, w in enumerate([12, 20, 10, 10, 10, 18, 11, 11, 8]):
            ws.column_dimensions[get_column_letter(i + 1)].width = w
        r = 2
        for p in filed.values():
            try:
                write_project_index(p)      # 归档夹里的目录也按定稿名重写
            except Exception:
                pass
            info = moneyline.get(p["code"]) or {}
            deal = _f(info.get("deal_amount"))
            contract = _f(info.get("contract_amount"))
            eff = deal or contract or _f(info.get("est_amount")) or 0
            if not eff:      # 台账没金额 → 从「已完成」区项目卡兜底（2026-11-23）
                try:
                    from oa_common import projcard as _pc
                    for _d in (paths.ARCHIVE / "已完成").rglob(f"{p['code']}-*"):
                        _kv = _pc._parse(_pc.card_path(_d))
                        for _k in ("合同额", "预估金额", "事项审批额"):
                            _v = str(_kv.get(_k) or "").replace(",", "").strip()
                            if _v:
                                eff = float(_v)
                                break
                        break
                except Exception:
                    pass
            if (eff >= moneyline.SMALL_LIMIT) != (shelf == "采购合同"):
                continue
            try:
                from oa_common import kit
                # 2026-12-02（P1-05）：归档册是扁平 PDF，必须用 evaluate_folder 按 NN 前缀算，
                # 且要把金额带进去——否则取不到金额会按 5 类判，采购合同项目全报缺件。
                kt = kit.label(kit.evaluate_folder(p["dir"], eff))
            except Exception:
                kt = ""
            vals = [p["code"], p["matter"], _cat(p),
                    f"{deal:.2f}" if deal else NA, f"{contract:.2f}" if contract else NA,
                    _supplier(p), _cdate(p), _lastdate(p), kt]
            for c, v in enumerate(vals, 1):
                cell = ws.cell(r, c, v)
                cell.font = F_N()
                cell.border = THIN
                cell.alignment = CTR
            r += 1
    _doclist(wb, filed, shelf="归档")
    out = Path(paths.ARCHIVE_ROOT) / "_归档总览.xlsx"
    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    return out, len(filed)



def _guide(wb):
    """速查手册（2026-11-19 按当前工作流重写，旧体系的「必传」口径已废弃）。"""
    g = wb.create_sheet("速查")
    N = 6
    BD = Border(*[Side(style="thin", color="BFBFBF")] * 4)
    LB = PatternFill("solid", fgColor="D6E4F0")

    def band(r, text):
        g.merge_cells(start_row=r, start_column=1, end_row=r, end_column=N)
        for c in range(1, N + 1):
            g.cell(r, c).border = BD
            g.cell(r, c).fill = BLUE
        a = g.cell(r, 1, text)
        a.font = F_N(10, True, "FFFFFF")
        a.alignment = CTR
        g.row_dimensions[r].height = 24

    def row(r, cells, header=False):
        for i in range(1, N + 1):
            cell = g.cell(r, i)
            v = cells[i - 1] if i - 1 < len(cells) else None
            if not isinstance(cell, MergedCell) and v not in (None, ""):
                cell.value = v
            cell.alignment = CTR
            cell.border = BD
            cell.font = F_N(10, True, "1F3864") if header else F_N(10)
            if header:
                cell.fill = LB
        g.row_dimensions[r].height = 22

    def kv(r, k, v):
        row(r, [k, v])
        g.merge_cells(start_row=r, start_column=2, end_row=r, end_column=N)

    g.merge_cells("A1:F1")
    t = g.cell(1, 1, "速查手册")
    t.font = F_N(14, True, "1F3864")
    t.alignment = CTR
    g.row_dimensions[1].height = 32

    r = 3
    band(r, "一、命名规范"); r += 1
    for k, v in [("通用", "材料名（事项名）.pdf"),
                 ("发票", "发票（事项名）8800.00.pdf —— 必带金额"),
                 ("付款单", "付款单（事项名 已签字）8800.00.pdf —— 必带金额"),
                 ("其余", "申购单 / 事项审批 / 比质比价报告单 / 报价资质 / 合同会签 / 采购合同 / 验收 / 入库 / 回单 —— 不带金额")]:
        kv(r, k, v); r += 1

    r += 1
    band(r, "二、材料与落点（9 类）"); r += 1
    row(r, ["材料", "落点", "说明"], header=True); r += 1
    for a, b, c in [("申购单", "01_申购单", "起点"),
                    ("事项审批", "02_事项审批", "OA 打印件"),
                    ("比质比价报告单", "03_比质比价", "系统生成 + 签字回投"),
                    ("供应商报价单及资质", "04_报价资质", "人工合并后投料"),
                    ("合同会签", "05_合同会签", "OA 打印件"),
                    ("采购合同", "06_采购合同", "未用印 / 已用印"),
                    ("付款", "07_付款", "付款单 + 发票"),
                    ("验收资料", "08_验收资料", "验收单 / 入库单 / 现场照片"),
                    ("银行回单", "09_银行回单", "办结凭据")]:
        row(r, [a, b, c]); r += 1

    r += 1
    band(r, "三、金额分档（唯一阈值 2000）"); r += 1
    row(r, ["用途", "≥2000", "<2000"], header=True); r += 1
    for a, b, c in [("付款车道", "A（走 OA 付款申请）", "B（线下付款）"),
                    ("归档架", "采购合同", "日常采购"),
                    ("齐套应有", "9 类", "5 类：01/02/07/08/09")]:
        row(r, [a, b, c]); r += 1

    r += 1
    band(r, "四、金额级别与优先级"); r += 1
    row(r, ["级别", "含义", "取值顺序"], header=True); r += 1
    for a, b, c in [("deal", "比质比价的成交价", "deal"),
                    ("contract", "合同额", "> contract"),
                    ("est", "申购预估金额", "> est")]:
        row(r, [a, b, c]); r += 1

    r += 1
    band(r, "五、状态字典"); r += 1
    row(r, ["代码", "中文", "含义"], header=True); r += 1
    for a, b, c in [("queued", "待发草稿", "队列里等 flush"),
                    ("drafted", "已存草稿", "系统已填，等人提交"),
                    ("submitted", "已提交", "OA 审批中"),
                    ("archived", "已归档", "OA 流程走完"),
                    ("needs_human", "待确认", "缺件或需人核"),
                    ("failed", "异常", "发送失败，人工核对后重试")]:
        row(r, [a, b, c]); r += 1

    r += 1
    band(r, "六、两个判据（别混）"); r += 1
    row(r, ["判断", "依据"], header=True); r += 1
    kv(r, "齐套", "按金额分 9/5 类，看该有的件有没有"); r += 1
    kv(r, "可归档", "只看 09_银行回单 有没有（或人工确认口），与齐套分数无关"); r += 1

    r += 1
    band(r, "七、常用命令"); r += 1
    for a, b in [("oa.py intake", "收料"),
                 ("oa.py flush --only m02", "发事项审批草稿"),
                 ("oa.py sync --only-stale", "刷新 OA 状态"),
                 ("oa.py archive", "归档"),
                 ("oa.py verify", "项目对账"),
                 ("tools\\attach_to_draft.py", "给已有草稿补附件"),
                 ("tools\\gen_bijia.py --code X", "生成比质比价报告单")]:
        kv(r, a, b); r += 1
    return g


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    try:
        out, n = build()
    except PermissionError:
        print("进度总览.xlsx 被占用（多半是 Excel 开着）——关掉后重跑：python oa.py board")
        sys.exit(2)
    print(f"进度总览：{out}（在办 {n} 个）")
    try:
        d, m = doc_board()
        print(f"文档总目录：{d}（{m} 条文件记录）")
    except PermissionError:
        print("文档总目录.xlsx 被占用——关掉后重跑")
    except Exception as e:
        print(f"文档总目录生成失败：{str(e)[:80]}")
    try:
        aout, k = archived_board()
        print(f"归档总览：{aout}（已归档 {k} 个）")
    except PermissionError:
        print("_归档总览.xlsx 被占用——关掉后重跑")
    except Exception as e:
        print(f"归档总览生成失败（不影响在办表）：{str(e)[:80]}")
