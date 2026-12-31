# -*- coding: utf-8 -*-
r"""项目齐套：该有几类件、实际有几类（用户确认 2026-11-18）。

应有类数只看金额，不看项目来路、不看接手类型。接手类型只影响**缺件怎么标**
（中途接手项目缺申购单标`(历史缺)`），不改变应有类数。

  ≥ 2000  应有 9 类（含比质比价、报价资质、合同会签、采购合同）
  <  2000 应有 5 类（申购单、事项审批、付款、验收资料、银行回单）
          小额直采不签合同，那四类本来就不该有，不能算缺件

金额取**预估金额**（主档 est）；没有再用合同额；两者都空按 <2000 处理——
宁可少报，也不要拿“缺 4 类”去骚扰人。

**件只认 PDF**（用户确认 2026-11-24，项目夹只收 PDF）：xlsx/docx 留在
`50_记录\生成版\`，不进项目夹；夹内若出现非 PDF，不算件，但要暴露出来。

**待签**：项目夹还没有签字件、但生成版已有源文件时，该阶段仍算缺件
（齐套不虚高，否则会误判可归档），但标注`(待签)`而不是硬缺——
与 `tools\watch_flows.py` 巡检、`nextstep.py` 的建议口径保持一致。

注意：**齐套 ≠ 可归档**。齐套看件齐不齐，归档只看 `09_银行回单` 有没有。
两者互不引用，别混。
"""
from __future__ import annotations

from pathlib import Path

from oa_common import paths, projcard, projcode

STAGES_9 = ["01_申购单", "02_事项审批", "03_比质比价", "04_报价资质",
            "05_合同会签", "06_采购合同", "07_付款", "08_验收资料", "09_银行回单"]
STAGES_5 = ["01_申购单", "02_事项审批", "07_付款", "08_验收资料", "09_银行回单"]

# 件型校验（2026-11-23 用户定）：有些阶段光"有文件"不算齐，要几种件型都有。
# 07 要「付款单（纸质）+ 付款流程（OA 表单）」；08 要「验收资料 + 发票」。
# 小额不走 OA（用户确认 2026-11-13）：<2000 只有付款单，没有付款流程，
# 那类项目报「缺件型 付款流程」是误报（2026-11-25 实测 4 个 1895/1840/1910/928 的项目全中）
SMALL_SKIP_SUBKIND = {("07_付款", "付款流程")}

SUBKIND = {
    "07_付款": [("付款单", ("付款单",)), ("付款流程", ("付款流程",))],
}

# 08 按类别的应有件型（用户定 2026-11-25，方案 A）：
#   货物       入库单 + 验收单 + 发票（<2000 同样，小额没有服务类）
#   固定资产   固定资产验收单 + 发票（无入库单）
#   服务       服务验收单 + 发票（无入库单）
#   工程       竣工验收单 + 发票（无入库单，样本极少，判到即按此）
# 现场照片全场景可选：不列在这里，缺了不报也不提示。
KIND_08 = {
    "货物":   [("入库单", ("入库单",)), ("验收单", ("验收单", "验收资料")), ("发票", ("发票",))],
    "固定资产": [("固定资产验收单", ("固定资产",)), ("发票", ("发票",))],
    "服务":   [("服务验收单", ("服务验收单", "验收单", "验收资料")), ("发票", ("发票",))],
    "工程":   [("竣工验收单", ("竣工验收", "验收单", "验收资料")), ("发票", ("发票",))],
}


def category_of(proj):
    """08 件型用的类别：固定资产 / 服务 / 工程 / 货物。

    先看 08 里有没有「固定资产」件（人工命名或历史件），再看主档 category；
    都没有按货物处理（多数是耗材备件）。
    """
    d = Path(proj) / "08_验收资料"
    if d.is_dir():
        for f in d.rglob("*.pdf"):
            if "固定资产" in f.name:
                return "固定资产"
    code = Path(proj).name.split("-")[0]
    matter = Path(proj).name.split("-", 1)[-1].split("〔")[0]
    try:
        import sqlite3
        c = sqlite3.connect(str(paths.DB))
        row = c.execute("select category from projects where code=?", (code,)).fetchone()
        if row and row[0]:
            v = str(row[0])
            if "服务" in v:
                return "服务"
            if "工程" in v:
                return "工程"
        c.close()
        # 主档 category 多为空（2026-11-25 实测 56 个项目全空），退到 OA 流程标题里的
        # 「事项类型:服务类采购事项 / 货物类采购事项」（流程表在 台账.db，不在 oa_automation.db）
        import sqlite3 as _sq
        c2 = _sq.connect(str(Path(paths.DATA) / "50_记录" / "数据库" / "台账.db"))
        for (t,) in c2.execute("select title from 流程 where title like ? limit 20",
                               (f"%{matter}%",)):
            if not t:
                continue
            if "服务类" in t:
                return "服务"
            if "工程类" in t:
                return "工程"
        c2.close()
    except Exception:
        pass
    return "货物"

SHORT = {"01_申购单": "申购单", "02_事项审批": "事项审批", "03_比质比价": "比质比价",
         "04_报价资质": "报价资质", "05_合同会签": "合同会签", "06_采购合同": "采购合同",
         "07_付款": "付款", "08_验收资料": "验收", "09_银行回单": "回单"}


def _num(v):
    try:
        return float(str(v).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0.0


def amount_of(proj):
    """项目的判定金额：预估金额 > 合同额 > 0。

    2026-12-03 修 #86：卡上金额全空时，先从项目夹的件回填一次再取。
    出单路径（`make_sg.py:215`）建夹即写预估金额，**投料建夹**（中途接手、只投扫描件）
    不写，齐套于是按小额 5 类算——`20261118006` 就是这样。回填只对空卡做，正常项目不碰。
    """
    proj = Path(proj)
    card = projcard._parse(projcard.card_path(proj))
    for k in ("预估金额", "合同额"):
        v = _num(card.get(k))
        if v > 0:
            return v
    try:
        from tools.refresh_amounts import refresh as _fill
        code = proj.name.split("-", 1)[0]
        if code.isdigit() and _fill(code):
            card = projcard._parse(projcard.card_path(proj))
            for k in ("预估金额", "合同额"):
                v = _num(card.get(k))
                if v > 0:
                    return v
    except Exception:
        pass
    return 0.0


def handover_of(proj):
    """项目卡的「接手类型」，非中途接手返回空串。"""
    card = projcard._parse(projcard.card_path(Path(proj)))
    v = str(card.get("接手类型") or "")
    return v if "中途" in v else ""


def expected(amount):
    """按金额给应有阶段夹列表。"""
    return STAGES_9 if _num(amount) >= projcode.BIG_THRESHOLD else STAGES_5


def stage_pdfs(proj, stage):
    """阶段夹里的件与非 PDF 残留分开返回。

    项目夹只收 PDF（用户确认 2026-11-24）：只有 PDF 算件；夹内的 xlsx/docx
    不算件，但要暴露出来——静默忽略会变成「明明有文件却报缺件」。
    """
    d = Path(proj) / stage
    if not d.is_dir():
        return [], []
    pdfs, others = [], []
    for f in d.iterdir():
        if not f.is_file() or f.name.startswith("~$"):
            continue
        (pdfs if f.suffix.lower() == ".pdf" else others).append(f)
    # 2026-12-14：入库单/验收单按规范落阶段夹的 `其他\`（naming_std._TO_OTHER），
    # 只扫本层会把它们当缺件——20261130001 实测 4/5 仍报「缺件型 入库单、验收单」。
    # 只补 PDF，不把 `其他\` 里的 Office 原件算成「非 PDF 残留」。
    alt = d / "其他"
    if alt.is_dir():
        for f in alt.iterdir():
            if f.is_file() and not f.name.startswith("~$") and f.suffix.lower() == ".pdf":
                pdfs.append(f)
    return pdfs, others


def has_generated(proj, stage):
    """生成版里有没有这个阶段的源文件（= 已生成待签字）。"""
    for root in paths.gen_roots():
        g = Path(root) / Path(proj).name / stage
        if g.is_dir() and any(f.is_file() for f in g.iterdir()):
            return True
    return False


def evaluate(proj, amount=None):
    """算一个项目的齐套。

    返回 {got, total, have, missing, pending, exempt, nonpdf, subs, amount, tier}；
    tier = "big" / "small"；pending = 缺但生成版已有源文件（待签）；
    exempt = 缺但属历史豁免（中途接手项目，申购单原件未留存）；
    nonpdf = 夹内非 PDF 残留 {阶段: [文件名]}。
    """
    proj = Path(proj)
    amt = _num(amount) if amount is not None else amount_of(proj)
    exp = expected(amt)
    # 中途接手项目：申购单原件本来就没留存，报「缺」会让人一直去补一张不存在的单（2026-11-24）
    handover = handover_of(proj)
    have, pend, exempt, nonpdf = [], [], [], {}
    for s in exp:
        pdfs, others = stage_pdfs(proj, s)
        if pdfs:
            have.append(s)
            continue
        if others:
            nonpdf[s] = [f.name for f in others]
        if has_generated(proj, s):
            pend.append(s)
        elif handover and s == "01_申购单":
            exempt.append(s)
    missing = [s for s in exp if s not in have]
    subs = []
    _small = not (amt is not None and amt >= projcode.BIG_THRESHOLD)
    _cat = category_of(proj)
    for st in have:
        for k in sub_missing(proj, st, small=_small, category=_cat):
            subs.append((st, k))
    return {
        "got": len(have), "total": len(exp), "have": have, "missing": missing,
        "pending": pend, "exempt": exempt, "nonpdf": nonpdf, "subs": subs,
        "amount": amt, "tier": "big" if amt >= projcode.BIG_THRESHOLD else "small",
        "category": _cat,
    }


def sub_missing(proj, stage, small=False, category=None):
    """该阶段缺哪些件型（阶段本身为空则不报，避免重复计数）。"""
    pdfs, _others = stage_pdfs(proj, stage)
    names = [f.name for f in pdfs]
    if not names:
        return []
    if stage == "08_验收资料":
        cat = category or category_of(proj)
        spec = KIND_08.get(cat) or KIND_08["货物"]
        # 中途接手项目只有合并好的「08 验收资料」，它本身就是入库单+验收单合出来的：
        # 有合并件就不再分别要求这两件，否则历史项目会被误报缺件
        if any("验收资料" in n for n in names):
            spec = [(lb, kw) for lb, kw in spec if lb not in ("入库单", "验收单")]
    else:
        spec = SUBKIND.get(stage, [])
    out = []
    for label_, kws in spec:
        if small and (stage, label_) in SMALL_SKIP_SUBKIND:
            continue
        if not any(any(k in n for k in kws) for n in names):
            out.append(label_)
    return out


def evaluate_folder(dir_, amount=None):
    """按归档册扁平 PDF 的 NN 前缀算齐套（2026-12-02，修 P1-05）。

    归档册不是项目夹：它没有 01_申购单 这类子目录，PDF 全平铺在册根、靠文件名前缀
    01–09 区分。拿 evaluate() 去评，stage_pdfs 找不到子目录 → 每类都判缺，
    实测把 12 件齐全的册子报成「0/5 缺 申购单、事项审批、付款、验收、回单」。

    amount 必须由调用方传入：归档册里没有项目卡，取不到金额就会按 5 类算，
    ≥2000 的采购合同项目会被误报缺 4 类。
    """
    d = Path(dir_)
    amt = _num(amount) if amount is not None else None
    exp = expected(amt if amt is not None else 0)
    got = {f.name[:2] for f in d.glob("*.pdf") if f.name[:2].isdigit()}
    have = [s for s in exp if s[:2] in got]
    missing = [s for s in exp if s not in have]
    return {"got": len(have), "total": len(exp), "have": have, "missing": missing,
            "pending": [], "exempt": [], "nonpdf": {}, "subs": [],
            "amount": amt,
            "tier": "big" if (amt or 0) >= projcode.BIG_THRESHOLD else "small",
            "category": ""}


def label(r):
    """一行展示：8/9｜缺 回单 之类；待签标 (待签)，历史豁免标 (历史缺)，非 PDF 单列。"""
    pend = set(r.get("pending") or [])
    exempt = set(r.get("exempt") or [])

    def _tag(s):
        if s in pend:
            return SHORT.get(s, s) + "(待签)"
        if s in exempt:
            return SHORT.get(s, s) + "(历史缺)"
        return SHORT.get(s, s)

    miss = "、".join(_tag(s) for s in r["missing"]) or "无"
    sub = "、".join(k for _st, k in r.get("subs") or [])
    txt = f"{r['got']}/{r['total']}｜缺 {miss}"
    if sub:
        txt += f"｜缺件型 {sub}"
    nonpdf = r.get("nonpdf") or {}
    if nonpdf:
        txt += "｜非PDF " + "、".join(
            f"{SHORT.get(k, k)}×{len(v)}" for k, v in nonpdf.items())
    return txt


# 可被系统自动推导覆盖的「系统状态词」（2026-11-26）。凡 nextstep 会产出的词
# （含历史手工快照和动态后缀词如「等事项审批（节点）」）都在此列，件/流程一变就
# 自动推进；不在表里的（质保中/履约中/据实结算等待办#88 特效词）是人工判定，保留。
# 初版只列了 4 个历史旧词，漏了「等银行回单」等 → 回单到账后状态卡住，已补齐全集。
AUTO_STATUS_PREFIX = (
    "待申购单签字", "OA审批中", "待签比质比价", "待填比质比价",
    "历史件缺失", "打印签字", "生成申购单", "申购单补签字",
    "补打事项审批打印件", "生成申购单打印件", "发事项审批 OA 草稿", "等事项审批",
    "线下付款（纸质签字）", "做验收单并签字", "补", "等银行回单", "可归档", "等验收",
    "比价单补签字", "收供应商报价", "生成比质比价报告单",
    "先起草合同文本（未用印）", "发合同会签 OA 草稿", "等合同会签",
    "盖章并用印扫描归档", "发付款申请 OA 草稿", "等付款",
)


def _auto_status(proj):
    """按当前齐套+OA状态推导项目卡「状态」词；异常返回空串不覆盖。"""
    try:
        from oa_common import nextstep
        code = Path(proj).name.split("-", 1)[0]
        r = nextstep.next_step(code)
        return str(r.get("action") or "").strip() if r.get("ok") else ""
    except Exception:
        return ""


def refresh(proj, amount=None):
    """算完写回项目卡的「齐套」「供应商」「状态」字段（卡不存在会建）。"""
    r = evaluate(proj, amount)
    try:
        # 供应商（2026-11-26）：发票销售方→入库单供应商，付款校对基准。
        # 只在取到值时写，且 upsert 会保留已有值，不会用空串冲掉。
        from oa_common import supplier_of
        sup = supplier_of.of_project(proj)
        kw = {"齐套": label(r)}
        if sup:
            kw["供应商"] = sup
        # 入库单号（2026-12-01）：只作展示/追溯，归档后脱离库也能看出对应哪几张入库单。
        # **不参与任何匹配判断**——匹配一律读 入库单 表的「单号→项目编号」，避免两个真源打架。
        try:
            from oa_common import ledger_db
            _ids = ledger_db.receipt_ids(Path(proj).name.split("-", 1)[0])
            if _ids:
                kw["入库单号"] = "、".join(_ids)
        except Exception:
            pass
        # 状态随件自动推进（2026-11-26）：复用 nextstep 的下一步推导，件/流程一变
        # 状态就更新，不再停在手工快照。只覆盖已知的系统旧词和空值，人工特效状态保留。
        # 2026-12-04：nextstep 会拼出「报价资质补签字」「比质比价报告单补签字」这类
        # 动态词，不在白名单里，导致件补齐后状态卡在旧词不更新。补一条后缀判据。
        cur = projcard._parse(projcard.card_path(Path(proj))).get("状态", "")
        new = _auto_status(proj)
        if new and (not cur or cur.startswith(AUTO_STATUS_PREFIX) or cur.endswith("补签字")):
            kw["状态"] = new
        projcard.upsert(Path(proj), **kw)
    except Exception:
        pass
    return r


if __name__ == "__main__":
    from oa_common import paths
    for p in sorted(Path(paths.ARCHIVE).glob("[0-9]*")):
        r = evaluate(p)
        print(f"{p.name:38} {r['tier']:5} {label(r)}")
