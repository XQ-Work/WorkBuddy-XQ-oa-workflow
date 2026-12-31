# -*- coding: utf-8 -*-
"""m02 事项审批的纯数据逻辑：读台账、生成标题/概述/内容。

从 fill_oa.py 抽出来，不依赖 Playwright，供 ego 版实现复用。
行为与原实现逐字一致（2026-11-08 抽离，未改逻辑）。
"""
import sys
from pathlib import Path

_sys_root = Path(__file__).resolve().parents[2]
if str(_sys_root) not in sys.path:
    sys.path.insert(0, str(_sys_root))

from oa_common import paths, projcode

COMPANY_SHORT = "荆州荆清"
# 阈值唯一来源：projcode.BIG_THRESHOLD（用户确认 2026-11-17 统一为 ≥2000 为大额）
SMALL_AMOUNT_LIMIT = projcode.BIG_THRESHOLD

# 申购缘由固定三选一（2026-09-12 用户约定，扩充须由用户告知）
REASONS = ("维修需要", "日常生产需要", "化验室日常化验需要")

COLS = {  # 台账列号 -> 键（v3：无项目编号列）
    2: "事由", 3: "事项类型", 4: "金额", 5: "标的", 6: "规格",
    7: "数量", 8: "现状原因", 9: "费用依据", 10: "概述覆盖",
    11: "内容覆盖", 12: "附件", 13: "状态",
}


def ledger_path():
    return paths.LEDGER_OA


def read_row(rownum, ledger=None):
    """按行号读台账；事由为空视为无效行。"""
    from openpyxl import load_workbook

    path = Path(ledger) if ledger else ledger_path()
    wb = load_workbook(path, data_only=True)
    ws = wb["发起台账"]
    rec = {}
    for col, key in COLS.items():
        v = ws.cell(row=rownum, column=col).value
        rec[key] = ("" if v is None else str(v)).strip()
    wb.close()
    if not rec["事由"]:
        raise SystemExit(f"台账第{rownum}行『事由』为空，无法干跑")
    return rec


def normalize_reason(text):
    """把现状原因/申购说明归类到三种缘由；无法归类返回 None"""
    t = (text or "").strip()
    for r in REASONS:
        if r in t:
            return r
    if any(k in t for k in ("化验", "检测", "试剂")):
        return "化验室日常化验需要"
    if any(k in t for k in ("生产", "运行", "加药", "脱水", "排污")):
        return "日常生产需要"
    if any(k in t for k in ("维修", "更换", "坏损", "老化", "故障")):
        return "维修需要"
    return None


def gen_texts(rec):
    """生成 标题/概述/内容（2026-11-12 按 50 条已归档真实样本校准）。

    真实样本口径（OA 已归档实测）：
      概述 = 荆州荆清因{缘由}申购{标的}一批。       （小额，结尾带句号）
      内容 = {概述去句号}，金额{金额}元。
      大额（>2000）= 因{缘由}申购{标的}{数量}。    内容写规格/数量/预计总额骨架
    人工覆盖列（概述覆盖/内容覆盖）非空则原样使用。
    """
    try:
        amt = float(rec["金额"]) if rec["金额"] else None
    except ValueError:
        amt = None
    subject = rec["标的"] or rec["事由"]
    qty = (rec["数量"] or "").strip()
    reason = normalize_reason(rec["现状原因"]) or "维修需要"
    overview = rec["概述覆盖"]
    content = rec["内容覆盖"]
    big = projcode.is_big(amt)          # ≥2000（含 2000 整），与归档分架同判据

    if not overview:
        if big and qty:                    # 大额有数量：…申购潜污泵叶轮2个。
            overview = f"{COMPANY_SHORT}因{reason}申购{subject}{qty}。"
        else:                              # 小额、或大额无数量：…申购{标的}一批。
            tail = "" if subject.endswith("一批") else "一批"
            overview = f"{COMPANY_SHORT}因{reason}申购{subject}{tail}。"

    if not content:
        if big:                            # 大额：规格/数量/预计总额骨架，允许人工覆盖
            parts = [f"{subject}{('，' + rec['规格']) if rec['规格'] else ''}"]
            if qty:
                parts.append(f"数量：{qty}")
            parts.append(f"预计总金额：{amt:.2f}元")
            content = "，".join(parts) + "。"
        elif amt is not None:
            content = f"{overview.rstrip('。')}，金额{amt:.2f}元。"
        else:
            content = overview
    title = f"070801水务事项审批-{COMPANY_SHORT}-肖桥-{rec['事由']}"
    return title, overview, content


def rec_from_task(task):
    """队列任务 → m02 台账行结构（台账退役后由 demand + 主档构造，2026-11-17）。

    键与台账 v3 的 `COLS` 一致：事由 / 事项类型 / 金额 / 标的 / 规格 / 数量 /
    现状原因 / 费用依据 / 概述覆盖 / 内容覆盖。

    口径：
      · 事由 = 事项名；标的 = 事项名（不拿单行明细冒充整个事项）
      · 规格 = 明细规格去重拼接（取前 3 个，多的写「等」）
      · 数量留空 → 大额走「申购X一批」句式，避免「申购化验室药剂及耗材8」这种病句
      · 金额 = 任务金额 → 主档 est → 需求 est
      · 现状原因按事项名归类（化验类自动落到「化验室日常化验需要」）
    """
    from oa_common import moneyline, queue_db as qdb

    matter = (task.get("matter") or "").strip()
    code = task.get("code") or ""
    rec = {k: "" for k in ("事由", "事项类型", "金额", "标的", "规格", "数量",
                           "现状原因", "费用依据", "概述覆盖", "内容覆盖")}
    rec["事由"] = matter
    rec["标的"] = matter

    demand = None
    for d in qdb.list_demands():
        if d.get("matter") == matter and d.get("status") != "superseded":
            demand = d
    items = qdb.demand_items(demand["id"]) if demand else []

    cat = (demand or {}).get("category") or ""
    rec["事项类型"] = "服务类采购事项" if "服务" in cat else "货物类采购事项"

    amt = task.get("amount")
    if not amt and code:
        amt = (moneyline.get(code) or {}).get("est_amount")
    if not amt and demand:
        amt = demand.get("est_amount")
    rec["金额"] = f"{float(amt):.2f}" if amt else ""

    specs = [str(i.get("spec") or "").strip() for i in items]
    specs = list(dict.fromkeys([s for s in specs if s]))
    if specs:
        rec["规格"] = "、".join(specs[:3]) + ("等" if len(specs) > 3 else "")

    rec["现状原因"] = normalize_reason(matter) or "维修需要"
    return rec


# ─────────────────────────── 附件解析（原 fill_oa.py 的纯文件逻辑，无 Playwright）

import re as _re

ANNEX_EXTS = {".pdf", ".doc", ".docx", ".xls", ".xlsx",
              ".jpg", ".jpeg", ".png", ".zip", ".rar"}
INBOX = paths.INBOX
ARCHIVE_DIR = paths.ARCHIVE
_STRIP_SUFFIXES = ("申购单", "申购", "申请", "采购", "服务", "事项", "整改")


def _norm(s):
    return _re.sub(r"[（）()【】\[\]\s\-_·]", "", s or "")


def subject_keys(subject):
    """事由 -> 关键词集合：原词 + 逐层剥离业务后缀的核心词"""
    ks = {subject}
    changed = True
    while changed:
        changed = False
        for suf in _STRIP_SUFFIXES:
            for k in list(ks):
                if k.endswith(suf) and len(k) - len(suf) >= 2:
                    core = k[:-len(suf)]
                    if core not in ks:
                        ks.add(core)
                        changed = True
    return {k for k in ks if len(_norm(k)) >= 2}


def _files_in(d):
    return sorted(str(x) for x in d.iterdir()
                  if x.is_file() and x.suffix.lower() in ANNEX_EXTS)


def inbox_match(subject):
    """扫收件箱：文件名或括号内项目名与事由关键词双向包含即命中"""
    if not INBOX.is_dir():
        return []
    keys = [_norm(k) for k in subject_keys(subject)]
    out = []
    for x in sorted(INBOX.iterdir()):
        if not (x.is_file() and x.suffix.lower() in ANNEX_EXTS):
            continue
        stem = _norm(x.stem)
        parens = [_norm(p) for p in _re.findall(r"[（(]([^（）()]+)[）)]", x.stem)]
        cands = [stem] + [p for p in parens if p]
        if any((k in c) or (len(c) >= 2 and c in k) for k in keys for c in cands if c):
            out.append(str(x))
    return out


def _proj_amount(proj):
    """项目金额（预估优先、再合同额），用于同名项目消歧。"""
    import sqlite3
    code = Path(proj).name.split("-")[0]
    try:
        c = sqlite3.connect(str(paths.DB))
        r = c.execute("select est_amount, contract_amount from projects where code=?",
                      (code,)).fetchone()
        c.close()
        for v in (r or ()):
            if v not in (None, "", 0):
                return float(v)
    except Exception:
        pass
    return None


def match_annexes(subject, amount=None):
    """项目档案兜底：采购项目档案\\*\\{事由关键词}*\\01_申购单\\ 内文件"""
    if ARCHIVE_DIR.is_dir():
        from oa_common import projcode as _pc
        keys = [_norm(k) for k in subject_keys(subject)]
        for proj in sorted(ARCHIVE_DIR.iterdir()):
            if not proj.is_dir():
                continue
            pn = _norm(proj.name)
            short = _norm(((_pc.parse(proj.name) or {}).get("short") or ""))
            # 「滤布」这种两字事项原来被 len>=3 卡掉，永远找不到申购单（2026-11-24）
            hit = (short and short in keys) or any(k in pn for k in keys if len(k) >= 3)
            if hit:
                stage = proj / "01_申购单"
                if stage.is_dir():
                    fs = _files_in(stage)
                    if not fs:
                        continue
                    if amount is not None:
                        pa = _proj_amount(proj)
                        if pa is None or abs(pa - float(amount)) >= 0.01:
                            continue          # 金额对不上，换下一个候选
                    return fs
    return []


def prepare_annexes(raw):
    """手填路径：不存在的用同名占位 PDF 替代（干跑不碰真实资料）"""
    lst = [p.strip() for p in raw.replace("；", ";").split(";") if p.strip()]
    out = []
    dummy_dir = paths.STATE / "dryrun"
    dummy_dir.mkdir(parents=True, exist_ok=True)
    for p in lst:
        if Path(p).exists():
            out.append(p)
        else:
            d = dummy_dir / Path(p).name
            if not d.exists():
                d.write_bytes(
                    b"%PDF-1.4\n1 0 obj<</Type/Catalog>>endobj\ntrailer<</Root 1 0 R>>\n%%EOF")
            out.append(str(d))
    return out


def resolve_annexes(rec):
    """返回 (文件列表, 来源说明)：手填 > 收件箱 > 项目档案兜底"""
    if rec.get("附件"):
        return prepare_annexes(rec["附件"]), "手填路径"
    files = inbox_match(rec["事由"])
    if files:
        return files, f"收件箱({INBOX})"
    files = match_annexes(rec["事由"], rec.get("金额"))
    if files:
        return files, "项目档案兜底"
    return [], "无匹配"


def sanitize_upload_names(files, project=None):
    """上传副本改名：去掉文件名里的「金额：X」段（本地留痕原名，OA 显示干净名）"""
    import shutil

    up = paths.STATE / "upload_tmp"
    up.mkdir(parents=True, exist_ok=True)
    outs = []
    for f in files:
        p = Path(f)
        clean = _re.sub(r"[\s\-－]*金额[:：][\d.]+(?:\s*(?:已签字|已用印|已签章))?", "", p.stem)
        # OA 附件名只留「材料名（事项名）」：签字标识、金额都不该出现在上传名里（2026-11-24）
        # 上传名统一「步骤名（项目名）」，序号不带（用户 2026-11-24）
        clean = _re.sub(r"^\d{2}\s+", "", clean)
        clean = _re.sub(r"\s*已签字\s*", "", clean)
        clean = _re.sub(r"[（(]\s*([^（）()]*?)\s*[)）]", r"（\1）", clean)
        clean = _re.sub(r"[（(]\s*[)）]", "", clean).strip()
        # 按项目分子目录：不同项目的同名件（都叫「申购单（维修配件）」）会互相覆盖，
        # 实测拿错过别家的申购单（用户 2026-11-26）
        import re as _r2
        mproj = _r2.search(r"(\d{8,}\d{3})[-—]([^\\/]+)", str(p))
        sub = up / (project or (mproj.group(0) if mproj else "_common"))
        sub.mkdir(parents=True, exist_ok=True)
        dst = sub / (clean or p.stem)
        dst = Path(str(dst) + p.suffix)
        shutil.copy2(f, dst)
        outs.append(str(dst))
    return outs
