# -*- coding: utf-8 -*-
"""m06 付款申请 · 纯数据层（不依赖浏览器）。

从旧 `fill_payment.py` 剥出：读台账、生成费用说明/标题、5 必传附件匹配。
字段编号与明细表结构原样保留。
"""
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from oa_common import paths  # noqa: E402

WF = "486901"
TITLE_PREFIX = "(071501)水务付款申请-荆州荆清-肖桥-"
SHEET = "付款台账"

L = {2: "合同名称", 3: "付款单位", 4: "收款单位", 5: "付款金额",
     6: "采购类事项类型", 7: "发票号码", 8: "开票日期", 9: "费用说明",
     10: "发票路径", 11: "状态", 12: "OA流程编号", 13: "发起时间",
     14: "项目名", 15: "项目编号"}

# OA 字段编号（单一真源：oa_common/form_fields.json，2026-11-12 收口）
from oa_common import form_fields as _ff

F = _ff.F("m06")

# 付款信息明细表(detail0)
PI = _ff.detail("m06", "detail0")
PI_ADDBTN = _ff.add_button("m06", "detail0")

# 电子发票信息明细表(detail4)，行内控件名 = 字段名 + "_" + 行序号
# 2026-11-08 探针（tools/probe_payment_invoice.py）实测 oTable4 表头 8 列：
#   0 勾选(隐藏 dtl_id_4_n) | 1 序号 | 2 报销人 | 3 发票内容 | 4 发票号码
#   5 发票号码对比 | 6 开票日期 | 7 发票金额
# 行内控件名 = 字段名 + "_" + 行序号；字段注释见 form_fields.json 的 detail4
EI = _ff.detail("m06", "detail4")
EI_ADDBTN = _ff.add_button("m06", "detail4")

# 收款单位信息明细表(detail2)，放大镜选完收款单位后 OA 自动带出，行内控件 = 字段_0
BANK = _ff.detail("m06", "detail2")
# 「无数据」的判定：空、纯空白、/、-、无。这几种一律按空处理（用户 2026-11-08 口径）
BANK_EMPTY = ("", "/", "-", "无", "／")

# 5 必传。05 两种叫法都要认：新规范「合同会签」，历史件「流程会签」。
# 命名改版后（NN 类型（事项-金额：N 标记）.pdf）旧模式全匹配不上，改通配；
# 旧写法保留在后面兜底，兼容未改名的历史件（2026-11-26）
PAY_PATTERNS = [
    ("事项审批", ["*事项审批（{}*.pdf", "事项审批（{}）.pdf"]),
    ("合同会签", ["*合同会签（{}*.pdf", "*流程会签（{}*.pdf",
                  "合同会签（{}）.pdf", "流程会签（{}）.pdf"]),
    ("采购合同", ["*采购合同（{}*已用印*.pdf", "*采购合同（{}*.pdf",
                  "采购合同（{} 已用印）.pdf"]),
    ("发票", ["*发票（{}*.pdf", "发票（{}）.pdf"]),
    ("付款单", ["*付款单（{}*.pdf", "付款单*（{}）.pdf"]),
]


# 交付功能目录 → 项目 07 标准材料名（付款装配前，把只在交付区的成品回补进项目夹）
# 键 = 写入项目夹的标准材料名；值 = 交付区里的功能名（新名在前，旧名「流程会签」兼容历史件）
DELIVER_SYNC = {"发票": ["发票"], "付款单": ["付款单"], "采购合同": ["用印合同", "采购合同"],
                "合同会签": ["合同会签", "流程会签"], "事项审批": ["事项审批"]}


def sync_deliver_into_project(项目名, root=None):
    """【已停用 2026-11-25】交付区成品不再复制进项目夹。

    项目夹只收签字扫描件；生成件留在 30_打印\\<年>\\<日>\\ 与 50_记录\\生成版\\。
    m06 不再调用本函数，仅保留定义避免外部脚本 import 时炸。
    """
    return []
    import shutil
    arch = Path(root or paths.ARCHIVE)
    if not arch.is_dir():
        return []
    proj = next((d for d in sorted(arch.iterdir())
                 if d.is_dir() and 项目名 in d.name), None)
    if not proj:
        return []
    have = {lbl for lbl, pats in PAY_PATTERNS
            if any(next(proj.rglob(p.format(项目名)), None) for p in pats)}
    dst = proj / "07_付款"
    copied = []
    for cat, funcs in DELIVER_SYNC.items():
        if cat in have:
            continue
        want = dst / f"{cat}（{项目名}）.pdf"
        if want.exists():
            continue
        for func in funcs:
            from oa_common import deliver as _dv
            hits = _dv.find_delivered(func, 项目名, newest=False)
            if hits:
                dst.mkdir(parents=True, exist_ok=True)
                shutil.copy2(hits[-1], str(want))
                copied.append(want.name)
                break
    return copied


def read_ledger(r, ledger=None):
    from openpyxl import load_workbook

    wb = load_workbook(ledger or paths.LEDGER_PAY, data_only=True)
    ws = wb[SHEET]
    rec = {}
    for c, k in L.items():
        v = ws.cell(row=r, column=c).value
        rec[k] = "" if v is None else str(v).strip()
    wb.close()
    return rec


def project_name(contract_name):
    """事项简称：合同名去掉「采购合同 / 服务合同 / 合同」后缀。"""
    cn = contract_name or ""
    for suf in ("采购合同", "服务合同", "合同"):
        if cn.endswith(suf) and len(cn) > len(suf):
            return cn[: -len(suf)]
    return cn


def title_of(contract_name):
    return TITLE_PREFIX + (contract_name or "") + "付款"


def desc_of(contract_name, amount):
    return f"{contract_name or ''}，已完成入库验收，按照合同约定付款{amount}元"


INV_PATTERNS = ["发票（{}）.pdf", "发票*{}*.pdf", "*{}*发票*.pdf"]


def resolve_invoice_files(rec, root=None):
    """找本笔付款的发票 PDF。

    顺序：台账「发票路径」单件 → 项目夹里按事项简称匹配的 `发票（简称）.pdf`。
    多张发票（分次开票）时返回多件，detail4 一行一张。
    """
    p = (rec.get("发票路径") or "").strip()
    if p and Path(p).is_file():
        return [Path(p)]

    root = Path(root or paths.ARCHIVE)
    proj = project_name(rec.get("合同名称") or "")
    if not proj:
        return []
    hits = []
    for pat in INV_PATTERNS:
        hits += [h for h in sorted(root.rglob(pat.format(proj)))]
    # 去重 + 排除扫描件/已用印副本
    uniq = [h for h in dict.fromkeys(hits)
            if "扫描" not in h.name and "已用印" not in h.name]
    return uniq


def inv_content_of(rec):
    """发票内容：合同名去后缀（「无缝钢管及截止阀采购合同」→「无缝钢管及截止阀」）
    → 台账费用说明 → 空。发票 PDF 的品名列会被换行切断（`*类别*无` / `缝钢管`），不可靠。
    """
    cn = (rec.get("合同名称") or "").strip()
    for suf in ("采购合同", "服务合同", "合同"):
        if cn.endswith(suf) and len(cn) > len(suf):
            return cn[: -len(suf)]
    return (rec.get("费用说明") or "").strip()


def build_invoices(rec, pdfs=None, *, no="", date="", amount="", content=""):
    """拼 detail4 的行列表（纯数据）。

    取值优先级：命令行 > 台账列 > 发票 PDF > 空。
    发票金额按**发票价税合计**填（分期付款时它不等于本次付款金额），解析不到才退回付款金额。
    """
    from modules.m06_payment import parse_invoice as pi

    pdfs = [Path(p) for p in (pdfs or [])]
    items = []

    if pdfs:
        for i, p in enumerate(pdfs):
            try:
                d = pi.parse(p)
            except Exception as e:
                print(f"[发票] 解析失败，跳过 {p.name}：{e}")
                continue
            # 2026-12-02（全流程验证 P1-09）：扫描件常常"能打开、不报错，但字段全空"，
            # 原实现会把空号码写进明细，且因为 items 非空、永远不回退到队列/台账值。
            # 这里对首张做逐字段兜底（多张时兜底同一发票号反而是错的，故只认 i==0）。
            _fb = (i == 0)
            no_v = d.get("发票号码") or ((no or rec.get("发票号码") or "") if _fb else "")
            date_v = d.get("开票日期") or ((date or rec.get("开票日期") or "") if _fb else "")
            if _fb and not d.get("发票号码") and no_v:
                print(f"[发票] {p.name} 未解析出号码，回退用队列/台账值 {no_v}")
            if _fb and not d.get("开票日期") and date_v:
                print(f"[发票] {p.name} 未解析出开票日期，回退用队列/台账值 {date_v}")
            items.append({
                "no": no_v,
                "date": date_v,
                "amount": d.get("价税合计") or rec.get("付款金额") or "",
                "content": content or "",       # 2026-12-01 用户定：发票内容一列不填（原为台账费用说明整句）
                "file": str(p),
                "payee": d.get("销售方") or "",
            })

    if not items:
        # 没 PDF：台账有号码或日期就按台账补一行，否则整步跳过
        if not (rec.get("发票号码") or rec.get("开票日期")):
            if not (no or date):
                return []
        items.append({
            "no": rec.get("发票号码") or "",
            "date": rec.get("开票日期") or "",
            "amount": rec.get("付款金额") or "",
            "content": "",                    # 同上：不填
            "file": "",
            "payee": "",
        })

    # 命令行覆盖（单张时才有意义；多张只覆盖第一张并提示）
    if no or date or amount or content:
        if len(items) > 1:
            print("[发票] 给了单张覆盖参数，但解析到多张发票——只覆盖第一张")
        it = items[0]
        it["no"] = no or it["no"]
        it["date"] = date or it["date"]
        it["amount"] = amount or it["amount"]
        it["content"] = content or it["content"]

    return items


def resolve_pay_attachments(项目名, root=None, prepay=False):
    """按项目名找付款附件，返回 (files, missing)。

    2026-11-17 改（用户确认）：附件 = **3 件 + 1 合并包**
      02 事项审批、05 合同会签、06 采购合同（已用印）
      + 付款单及验收资料（事项）.pdf（付款单→发票→入库单→验收单→现场照片，上传时临时合成）
    四类归档件已改「不合并」，所以不再逐件上传发票/付款单。

    2026-11-13 收敛：取件只在本项目夹（`20_项目\\<编号-事项>`）内，不扫归档/打印/参考区；
    签字件与生成件等价，同名多版本按「已用印/签字 > 普通件 > 最新修改」挑一份。
    """
    from oa_common import attach
    proj = attach.find_project(matter=项目名, root=root or paths.ARCHIVE)
    if prepay:
        # 预付款阶段还没有验收资料（用户 2026-11-26）：02/05/06 + 付款单 + 发票照传，
        # 只是不出「付款单及验收资料」合并包（合并包里含入库单/验收单）
        keep_pre = ("事项审批", "合同会签", "采购合同", "付款单", "发票")
        specs = [(label, [p.format(项目名) for p in pats],
                  "signed" if label == "采购合同" else "any")
                 for label, pats in PAY_PATTERNS if label in keep_pre]
        files, missing, _ = attach.resolve(proj, specs)
        return list(files), list(missing)
    keep = ("事项审批", "合同会签", "采购合同")
    specs = [(label, [p.format(项目名) for p in pats],
              "signed" if label == "采购合同" else "any")
             for label, pats in PAY_PATTERNS if label in keep]
    files, missing, _ = attach.resolve(proj, specs)

    pack = None
    if proj is not None:
        try:
            from tools.build_pay_pack import build as build_pack
            pack = build_pack(proj)
        except Exception as e:                 # 合成失败只提示，不拦发草稿
            print(f"    [附件] 合并包生成失败：{str(e)[:80]}")
    if pack:
        files = list(files) + [pack]
    else:
        missing = list(missing) + ["付款单及验收资料"]
    return files, missing


def build_plan(rec):
    """把台账行变成填报计划（纯数据，供 ego 版逐项执行）。"""
    amount = rec.get("付款金额") or ""
    cname = rec.get("合同名称") or ""
    return {
        "purchase_type": "是",
        "company_type": "运营项目",
        "qidi": "否",
        "item_type": rec.get("采购类事项类型") or "货物类采购事项",
        "currency": "RMB",
        "amount": amount,
        "payer": rec.get("付款单位") or "荆州浦华荆清水务有限公司",
        "payee": rec.get("收款单位") or "",
        "desc": desc_of(cname, amount),
        "invoices": 1,
        "inv_no": rec.get("发票号码") or "",
        "inv_date": rec.get("开票日期") or "",
        "inv_amount": amount,
        "inv_content": "",               # 同上：不填（表单侧也未使用该键）
        "inv_list": [],      # 由 fill_payment_ego 填：detail4 每行一项
        "title": title_of(cname),
        "项目名": project_name(cname),
    }


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--row", type=int, default=12)
    a = ap.parse_args()
    r = read_ledger(a.row)
    print(json.dumps({"rec": r, "plan": build_plan(r)}, ensure_ascii=False, indent=2))
