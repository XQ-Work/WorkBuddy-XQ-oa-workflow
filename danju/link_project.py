# -*- coding: utf-8 -*-
"""入库单 → 项目 关联（用户 2026-11-08 定的两步法）。

第一步 金额法（首选，最快最稳）：
    入库单总额 == 某个项目的金额 → 唯一命中即关联。
    多个项目同额 → 视为"金额匹配不了"，进入第二步（不猜）。

第二步 明细法（金额匹配不了时）：
    入库单明细（名称/规格/数量）与各项目的申购明细逐项比对，
    按「名称命中 + 规格命中 + 数量一致」打分，取最高且唯一者。

两法都不中 → 返回 None，落 `10_投料\\待确认`，**不猜项目**。

候选来源由调用方给（见 docstring 末尾的 candidates_from_ledger）。
"""
import re


def _norm(s):
    return re.sub(r"[\s（）()【】\[\]\-_·、,，:：]", "", str(s or ""))


def _amt(x):
    try:
        return round(float(str(x).replace(",", "")), 2)
    except (TypeError, ValueError):
        return None


def match_by_amount(total, candidates):
    """金额法：唯一同额才算命中。返回 (cand, reason) 或 (None, 原因)。"""
    a = _amt(total)
    if a is None:
        return None, "入库单无金额"
    hits = [c for c in candidates if _amt(c.get("amount")) == a]
    if len(hits) == 1:
        return hits[0], f"金额 {a} 唯一命中"
    if not hits:
        return None, f"金额 {a} 无同额项目"
    return None, f"金额 {a} 命中 {len(hits)} 个项目，需看明细"


def score_by_items(receipt_items, cand_items):
    """明细法打分：名称命中 +2，规格命中 +1，数量一致 +1。"""
    pool = [(_norm(i.get("name")), _norm(i.get("spec")), _amt(i.get("qty"))) for i in cand_items]
    score = 0
    for it in receipt_items:
        n, s, q = _norm(it.get("name")), _norm(it.get("spec")), _amt(it.get("qty"))
        best = 0
        for cn, cs, cq in pool:
            v = 0
            if n and cn and (n == cn or n in cn or cn in n):
                v += 2
            if s and cs and (s == cs or s in cs or cs in s):
                v += 1
            if q is not None and cq is not None and abs(q - cq) < 1e-6:
                v += 1
            best = max(best, v)
        score += best
    return score


def match_by_items(receipt_items, candidates, min_score=2, margin=2):
    """明细法：取最高分且领先第二名 ≥margin 的唯一候选。"""
    scored = sorted(((score_by_items(receipt_items, c.get("items") or []), c) for c in candidates),
                    key=lambda x: -x[0])
    if not scored or scored[0][0] < min_score:
        return None, "明细比对无足够相似项目"
    if len(scored) > 1 and scored[0][0] - scored[1][0] < margin:
        return None, f"明细比对并列（{scored[0][0]}/{scored[1][0]}），不猜"
    return scored[0][1], f"明细比对得分 {scored[0][0]}"


def link(receipt, candidates, by_items=True):
    """两步法定项目：先金额，再明细。返回 (cand|None, 说明)。"""
    cand, why = match_by_amount(receipt.get("total"), candidates)
    if cand:
        return cand, why
    if by_items and receipt.get("items"):
        cand2, why2 = match_by_items(receipt["items"], candidates)
        if cand2:
            return cand2, f"{why}；改用明细：{why2}"
        return None, f"{why}；{why2}"
    return None, why


def candidates_from_ledger(ledger_path):
    """从申购单台账取候选：按表头自动认列（金额 / 事由·项目·标的 / 编号），不猜列位。

    明细留空 —— 只启用「金额法」；明细法要等申购明细有稳定来源再接。
    """
    from openpyxl import load_workbook
    wb = load_workbook(ledger_path, data_only=True)
    ws = wb.active
    rows = list(ws.iter_rows(values_only=True))
    wb.close()
    if not rows:
        return []

    head = [str(c or "").strip() for c in rows[0]]
    def pick(*keys):
        for k in keys:
            for idx, h in enumerate(head):
                if k in h:
                    return idx
        return None

    c_amt = pick("金额", "价税", "合计")
    c_name = pick("事由", "项目", "标的", "事项", "名称")
    c_code = pick("编号", "项目标识", "序号")

    out = []
    for r in rows[1:]:
        cells = ["" if v is None else str(v).strip() for v in r]
        if not any(cells):
            continue
        out.append({
            "code": cells[c_code] if c_code is not None and c_code < len(cells) else "",
            "name": cells[c_name] if c_name is not None and c_name < len(cells) else "",
            "amount": cells[c_amt] if c_amt is not None and c_amt < len(cells) else "",
            "items": [],
        })
    return out
