# -*- coding: utf-8 -*-
"""入库单 → 验收单 的自动流水线。

链路（用户 2026-11-21 定）：
    入库单 PDF（仓库系统导出，有文字层）
        ↓ 解析（pdfplumber）
    单号 CGSH… + 明细（含单价/金额）
        ↓ 存库 + 挂项目（金额反查）
    入库单表
        ↓ 生成验收单（带入库单号）
    30_打印\\  ← 待打印
        ↓ 打印、签字、扫描回传
    20_项目\\<编号>\\08_验收资料\\…（已签字）.pdf

为什么在投料口就做：入库单是这条线的起点，早一步出验收单，就能早一步打印签字。
"""
from __future__ import annotations

import sys
from pathlib import Path

from oa_common import ledger_db, paths

TOOLS = Path(paths.DATA) / "src" / "danju" / "80_工具"


def _ensure_tools():
    for p in (str(TOOLS), str(Path(paths.DATA) / "src")):
        if p not in sys.path:
            sys.path.insert(0, p)


def _projects_by_amount(amount):
    """按金额找项目：**读项目卡里全部金额字段**（事项审批/会签/合同/发票/付款）。

    只看一个字段会漏——以前只匹配「预估金额」，而它常为空，导致所有单都匹配不上。
    任一金额落在 1% 容差内即算命中；命中多个由调用方决定（一般进待确认）。
    """
    hits = []
    root = Path(paths.ARCHIVE)
    if not root.is_dir() or not amount:
        return hits
    sys_path_added = False  # noqa: F841
    from oa_common import projcard
    for d in sorted(root.iterdir()):
        if not (d.is_dir() and "-" in d.name):
            continue
        card = d / "_项目卡.md"
        if not card.exists():
            continue
        kv = projcard._parse(card)
        vals = []
        for k in projcard.AMOUNT_KEYS:
            v = (kv.get(k) or "").replace(",", "").strip()
            if not v:
                continue
            try:
                vals.append(float(v))
            except Exception:
                pass
        # 2026-11-27 修：项目卡金额全空时不能 continue——入库单/发票的金额
        # 可能只存在于文件名里（轴承及润滑脂卡上金额全空、文件名有 246）。
        # 继续往下走文件名补漏，只有卡和文件名都没命中才不匹配。
        # 只认精确相等（用户 2026-11-21：1% 容差不要了）
        # 实测教训：CGSH202609220002 是 1844.40，被 1% 容差匹到「变频器 1840」，
        # 而它明细全是机械密封/螺丝/胶垫，属于维修配件——差 4 块看着小，挂错整个项目。
        code = d.name.split("-", 1)[0]
        if any(abs(v - amount) < 0.01 for v in vals):
            hits.append((code, d.name))
            continue
        # 项目夹文件名补漏（2026-11-27，用户建议「用项目夹项目名+金额对比」）：
        # 入库单金额常只出现在发票/回单文件名里、没回填项目卡，发票表也可能没入账
        # （维修配件 1559 就在 08 夹文件名里、发票表无记录）。扫项目夹所有文件名
        # 中的「金额：X」，项目卡没命中才用，避免同金额两处命中造成假多解。
        import re as _re
        _pat = _re.compile(r"金额[：:]\s*([\d,]+(?:\.\d+)?)")
        for f in d.rglob("*"):
            if not f.is_file():
                continue
            for m in _pat.finditer(f.name):
                try:
                    if abs(float(m.group(1).replace(",", "")) - amount) < 0.01:
                        hits.append((code, d.name))
                        break
                except ValueError:
                    pass
            if hits and hits[-1][0] == code:
                break
    return hits


def intake_receipt(pdf):
    """解析一份入库单 PDF，存库并返（入库单列表, 生成结果）。

    返回 dict：
      {receipts: [...], matched: {单号: 项目编号}, 验收单: [路径…], 说明: str}
    """
    _ensure_tools()
    from oa_common import receipt_parse as rp
    import accept_doc as ad

    rs = rp.parse_many(pdf)
    if not rs:
        return {"receipts": [], "matched": {}, "验收单": [], "说明": "解析不出入库单（可能无文字层）"}

    matched = {}
    for r in rs:
        hits = _projects_by_amount(r["金额"])
        if len(hits) == 1:
            code, name = hits[0]
            r["项目编号"], r["项目名称"] = code, name
            matched[r["单号"]] = code
            ledger_db.bind_receipt(r["单号"], code, name)
        elif hits:
            r["待确认"] = [h[0] for h in hits]     # 多个项目同金额
        ledger_db.save_receipt(r)

    # 只对已挂上项目的生成验收单
    recs = []
    for r in rs:
        if not r.get("项目编号"):
            continue
        items = [{"name": it.get("name", ""), "spec": it.get("spec", ""),
                  "unit": it.get("unit", ""), "qty": it.get("qty", 0),
                  "amount": it.get("amount", 0)} for it in (r.get("明细") or [])]
        recs.append({"id": r["单号"], "date": r["入库日"], "supplier": r["供应商"],
                     "supplier_short": r["供应商"], "total": r["金额"], "items": items})

    out_pdf = []
    out_projs = []
    if recs:
        import shutil as _sh
        # 打印区按 年/日期 分层（2026-11-27 修）：原来直接落 30_打印 根目录，
        # 与其它生成器的 30_打印\2026\<日期>\ 惯例不一致，用户按日期找不到。
        import datetime as _dt
        _today = _dt.date.today()
        print_dir = Path(paths.DATA) / "30_打印" / str(_today.year) / _today.strftime("%Y%m%d")
        print_dir.mkdir(parents=True, exist_ok=True)
        tpl = Path(paths.DATA) / "60_系统" / "模板" / "03_单据类" / "验收单模板.docx"

        # 一张入库单出一份验收单（2026-11-27 用户明确）：同一项目两张入库单
        # （如维修配件 1559 乾顺 / 378 凯胜，两个供应商）生成件必须分开，不能按项目
        # 合并成一份——否则一张验收单里混两个供应商，签字/付款都对不上。
        # 归位仍按项目（两份都进 20261117003 的 08 生成版），只是生成件各一份。
        groups = []
        for r in rs:
            if r.get("项目编号") and r.get("项目名称"):
                groups.append((r["项目编号"], r["项目名称"], [r]))

        for code, pname, group in groups:
            r0 = group[0]
            items = [{"name": it.get("name", ""), "spec": it.get("spec", ""),
                      "unit": it.get("unit", ""), "qty": it.get("qty", 0),
                      "amount": it.get("amount", 0)} for it in (r0.get("明细") or [])]
            items_recs = [{"id": r0["单号"], "date": r0["入库日"], "supplier": r0["供应商"],
                           "supplier_short": r0["供应商"], "total": r0["金额"],
                           "items": items}]
            d, _p, failed = ad.render_acceptance(items_recs, str(tpl), str(print_dir), None)
            if failed:
                print(f"  [验收单] {len(failed)} 张校验未过：{failed}")
            if not d:
                continue
            short = pname.split("-", 1)[-1] if "-" in pname else pname
            # 命名统一：类型（项目简称-金额：X）（用户 2026-11-21）
            # 同项目多单金额不同，天然区分；金额相同则加单号后缀防覆盖。
            from oa_common import naming_std as _ns
            base = _ns.doc_name("验收单", short, r0.get("金额"), "docx")[:-5]
            if len([g for g in groups if g[0] == code and g[2][0].get("金额") == r0.get("金额")]) > 1:
                base = f"{base}_{r0['单号']}"

            # Word 版进统一生成版目录（用户 2026-11-21：生成版集中存放，项目里只留签字版）
            gen_dir = Path(paths.DATA) / "50_记录" / "生成版" / pname / "08_验收资料"
            docx_final = None
            try:
                gen_dir.mkdir(parents=True, exist_ok=True)
                docx_final = gen_dir / f"{base}.docx"
                _sh.move(d, str(docx_final))
            except Exception as e:
                print(f"  [验收单] Word 版落位失败：{str(e)[:50]}")
                docx_final = Path(d)

            # PDF 进 30_打印：只用于打印
            pdf_final = print_dir / f"{base}.pdf"
            try:
                from tools import docx2pdf
                docx2pdf.convert(docx_final, pdf_final)
                out_pdf.append(str(pdf_final))
            except Exception as e:
                print(f"  [验收单] 转 PDF 失败：{str(e)[:70]}")
                out_pdf.append(str(docx_final))
            if pname not in out_projs:
                out_projs.append(pname)

    # 用户确认 2026-12-29：验收单生成后 → 采购台账填明细；有发票则同时生成付款单（并备打印附件）
    if out_pdf:
        try:
            from oa_common import accept_hooks
            accept_hooks.after_acceptance(out_projs)
        except Exception as e:
            print(f"  [收尾] 台账/付款单处理异常（不影响验收单）：{type(e).__name__}: {str(e)[:80]}")

    return {"receipts": rs, "matched": matched, "验收单": out_pdf,
            "说明": f"解析 {len(rs)} 张，挂上项目 {len(matched)} 张，生成验收单 {len(out_pdf)} 份"}


if __name__ == "__main__":
    import json
    for arg in sys.argv[1:]:
        print(json.dumps(intake_receipt(arg), ensure_ascii=False, indent=1, default=str))
