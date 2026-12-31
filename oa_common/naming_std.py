# -*- coding: utf-8 -*-
"""统一文件命名：`类型（项目简称-金额：X）.扩展名`

用户 2026-11-21 定。之前各模块各写一套（有的带金额有的不带、金额出现两次），
导致文件关联不上项目。这里收口成一个函数，所有生成与收料都调它。

示例：
    申购单（实心轮-金额：1500）.xlsx
    比质比价报告单（化验室药剂及耗材-金额：8762）.docx
    采购合同（池体护栏门-金额：8800）.pdf
    验收单（维修配件-金额：1920）.docx
    付款单（池体护栏门-金额：8800）.xlsx

规则：
    · 括号用全角（），里面先项目简称、再「-金额：X」，金额取整（不写小数）
    · 签字版在括号内末尾加「 已签字」，如 验收单（维修配件-金额：1920 已签字）.pdf
    · 金额未知就不写「-金额：」，不留空括号
"""
from __future__ import annotations

import re
from pathlib import Path

KIND_ALIAS = {
    "申购": "申购单", "申购单": "申购单",
    "审批": "事项审批", "事项审批": "事项审批",
    "比价": "比质比价报告单", "比质比价": "比质比价报告单",
    "报价": "供应商报价及资质", "报价资质": "供应商报价及资质",
    "报价单": "供应商报价单及资质",
    "供应商报价单及资质": "供应商报价及资质",
    "会签": "流程会签", "合同会签": "流程会签",
    "合同": "采购合同", "采购合同": "采购合同",
    "验收": "验收单", "验收单": "验收单",
    "入库": "入库单", "入库单": "入库单",
    "发票": "发票", "发票（": "发票",
    "付款": "付款单", "付款单": "付款单", "付款申请": "付款申请", "付款流程": "付款申请",
    "回单": "银行回单", "银行回单": "银行回单",
    "照片": "现场照片", "现场照片": "现场照片",
}

RE_OLD_AMT = re.compile(r"[-－—_\s]*金额[：:]?\s*([\d,]+(?:\.\d+)?)")
# 括号外的金额：可能是 `8800.00`，也可能带「金额：」前缀且为整数（归档件格式）
RE_TRAIL_AMT = re.compile(r"(?:金额[：:]\s*)?([\d,]+(?:\.\d{1,2})?)\s*$")


def kind_name(kind):
    k = (kind or "").strip()
    return KIND_ALIAS.get(k, k)


def _amt_str(amount):
    if amount in (None, ""):
        return ""
    try:
        v = float(str(amount).replace(",", ""))
    except Exception:
        return str(amount).strip()
    return f"{v:.0f}" if abs(v - int(v)) < 0.01 else f"{v:.2f}"


def is_flow(amount):
    """≥2000 走 OA 付款流程；<2000 直接付，只有付款单没有流程（用户 2026-11-21）。"""
    try:
        return float(str(amount).replace(",", "")) >= 2000
    except Exception:
        return False


def doc_name(kind, project, amount=None, ext="", signed=False, keep_tail=""):
    """生成规范文件名。

    kind     类型（中文，可用简称，内部会归一）
    project  项目简称
    amount   金额（数字或字符串），未知传 None
    ext      扩展名（带不带点都行）
    signed   签字版
    keep_tail 附加尾巴（如批次号），放在括号后
    """
    k = kind_name(kind)
    p = (project or "").strip()
    a = _amt_str(amount)
    inner = p
    if a:
        inner = f"{p}-金额：{a}" if p else f"金额：{a}"
    if signed:
        inner = f"{inner} 已签字" if inner else "已签字"
    name = f"{k}（{inner}）" if inner else k
    if keep_tail:
        name += keep_tail
    e = (ext or "").strip()
    if e and not e.startswith("."):
        e = "." + e
    return name + e


def split_name(filename):
    """拆出 (类型, 项目简称, 金额, 是否签字)。解析不了的部分返回空。

    用于收料时把手工命名的文件规范化的**前置判断**：已经规范的不动。
    """
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    signed = "已签字" in stem
    m = re.match(r"^([^（(]+)[（(](.+?)[）)]", stem)
    if not m:
        return (stem.strip(), "", None, signed)
    kind, inner = m.group(1).strip(), m.group(2)
    # 归档名前面带阶段序号（`07 付款申请（…）`），解析时剥掉，否则映射表对不上
    kind = re.sub(r"^\d{2}\s+", "", kind)
    inner = inner.replace("已签字", "").strip()
    amt = None
    ma = RE_OLD_AMT.search(inner)
    if ma:
        try:
            amt = float(ma.group(1).replace(",", ""))
        except Exception:
            pass
        inner = inner[:ma.start()].strip(" -－—_")
    if amt is None:
        # 老命名把金额写在括号外：付款单（乾顺五金）8800.00.pdf
        mt = RE_TRAIL_AMT.search(stem[m.end():])
        if mt:
            try:
                amt = float(mt.group(1).replace(",", ""))
            except Exception:
                pass
    return (kind_name(kind), inner, amt, signed)


def is_canonical(filename):
    """是否已符合定稿（[NN ]类型（项目[-金额：X][ 已签字|已用印|已签章]）.ext）。"""
    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    return bool(re.match(
        r"^(?:\d{2} )?[^（(]+（.+?(?:-金额：[\d.]+)?(?: (?:已签字|已用印|已签章))?）$", stem))

# ── A 套（归档件）：NN 类型（简称 状态）金额.ext ─────────────
STAGE_NO = {
    "申购单": "01", "事项审批": "02", "比质比价报告单": "03",
    "供应商报价及资质": "04", "供应商报价单及资质": "04",
    "供应商报价及资质": "04", "流程会签": "05", "采购合同": "06",
    "付款单": "07", "付款申请": "07",
    "发票": "08",            # 发票算 08 验收资料的组成
    # 08 分件一律带 08 编号（用户 2026-11-25 方案 A：项目夹分件、册内合并）
    "入库单": "08", "现场照片": "08",
    "固定资产验收单": "08", "服务验收单": "08", "竣工验收单": "08",
    "银行回单": "09",
    # 2026-11-23 补：投料侧 canon 的实际取值
    "报价单及资质": "04", "用印合同": "06", "验收资料": "08", "验收单": "08",
}


# 材料类型 → 阶段夹（唯一映射，投料/归档/补件都查这张表）
STAGE_DIR = {
    "申购单": "01_申购单", "事项审批": "02_事项审批", "比质比价报告单": "03_比质比价",
    "供应商报价及资质": "04_报价资质", "供应商报价单及资质": "04_报价资质",
    "合同会签": "05_合同会签", "流程会签": "05_合同会签",
    "采购合同": "06_采购合同", "用印合同": "06_采购合同",
    "付款单": "07_付款", "付款申请": "07_付款", "付款流程": "07_付款",
    "发票": "08_验收资料", "验收资料": "08_验收资料", "验收单": "08_验收资料",
    "入库单": "08_验收资料", "现场照片": "08_验收资料", "银行回单": "09_银行回单",
}
# 08 只留两份（合并件 + 发票），其余进 其他\（03_归档规则）
_TO_OTHER = {"入库单", "验收单", "现场照片"}
_EDITABLE = (".doc", ".docx", ".xls", ".xlsx")


def stage_dir(kind, ext=""):
    """材料类型 + 扩展名 → 相对阶段子路径（含「其他」子夹特判）。

    Word/Excel 是可编辑原件，一律进阶段夹的「其他」子夹（03_归档规则第 53 行）。
    """
    k = kind_name(kind)
    stage = STAGE_DIR.get(k, "")
    name = k if k in STAGE_DIR else STAGE_DIR.get(kind, "")
    if (ext or "").lower() in _EDITABLE or k in _TO_OTHER:
        base = stage or ""
        return f"{base}/其他".lstrip("/") if base else "其他"
    return stage


def archive_name(kind, project, amount=None, ext="", signed=False, stamped=False,
                 with_no=True):
    """归档件命名：`08 验收资料（维修配件-金额：1920 已签字）.pdf`

    定稿格式（用户 2026-11-21 定、2026-11-25 纠偏）：
      · 前面带阶段序号（01/02/06/08…）
      · **金额在括号内**，写作 `-金额：X`，只取整、只出现一次
      · 签字/用印标记跟在金额后面，同在括号内，空格分隔
    改前这里把金额写在括号外（`（维修配件）金额：1920`），与定稿相反，
    导致全库 379 件命名不合规（2026-11-25 体检发现）。
    """
    k = kind_name(kind)
    # 归档用的类型名（比生成版更概括）
    ARCHIVE_KIND = {
        "申购单": "申购单", "事项审批": "事项审批", "比质比价报告单": "比质比价",
        "供应商报价及资质": "供应商报价单及资质",
        "报价单": "供应商报价单及资质",
        "流程会签": "合同会签", "采购合同": "采购合同", "合同": "采购合同",
        "付款单": "付款单", "付款申请": "付款流程",
        # 08 只保留「验收资料」（合并件）和「发票」
        "验收单": "验收单", "入库单": "入库单", "现场照片": "现场照片",
        "发票": "发票",
        "银行回单": "银行回单",
        "用印合同": "采购合同", "报价单及资质": "供应商报价单及资质",
    }
    ak = ARCHIVE_KIND.get(k, k)
    # 小额不走 OA 流程，归档时统一叫付款单
    if k in ("付款申请", "付款流程") and not is_flow(amount):
        ak = "付款单"
    no = STAGE_NO.get(k, "")
    head = f"{no} {ak}" if (with_no and no) else ak

    p = (project or "").strip()
    tags = []
    if signed:
        tags.append("已签字")
    if stamped:
        tags.append("已用印")
    if signed and stamped:
        tags = ["已签章"]

    a = _amt_str(amount)
    # 括号内容：简称[-金额：X][ 已签字]
    inner = p + (f"-金额：{a}" if a else "")
    if tags:
        inner = f"{inner} {' '.join(tags)}"
    name = f"{head}（{inner}）" if inner else head
    e = (ext or "").strip()
    if e and not e.startswith("."):
        e = "." + e
    return name + e

# ── 上传 OA 用名：剥掉内部标记（用户 2026-11-21）──────────────
def upload_name(filename):
    """上传 OA 时的文件名：去序号、去「已签字/已用印」、去金额。

    例：
      08 验收资料（池体护栏门 已签字）金额：8800.pdf  →  验收资料（池体护栏门）.pdf
      06 采购合同（池体护栏门 已用印）金额：8800.pdf  →  采购合同（池体护栏门）.pdf

    理由：这些是内部管理标记，给 OA 审核人看没必要，也容易被误读成合同金额条款。
    """
    ext = ""
    stem = filename
    if "." in filename:
        stem, ext = filename.rsplit(".", 1)
        ext = "." + ext
    stem = re.sub(r"^\d{2}\s+", "", stem)                  # 序号
    stem = re.sub(r"\s*已签字", "", stem)
    stem = re.sub(r"\s*已用印", "", stem)
    stem = re.sub(r"\s*(?:金额[：:]\s*)?[\d,]+\.?\d*\s*$", "", stem)   # 金额
    stem = re.sub(r"\s+", " ", stem).strip()
    return stem + ext


def upload_copy(path, dst_dir):
    """生成一份上传用的临时副本（改名后拷到 dst_dir），返回新路径。"""
    import shutil
    src = Path(path)
    dst = Path(dst_dir) / upload_name(src.name)
    dst.parent.mkdir(parents=True, exist_ok=True)
    # 2026-12-31 修：upload_doc.to_pdf 已把副本放进 upload_tmp/<tag> 并清过名，
    # 这里若 upload_name 无需再改名，src == dst，copy2 同名自拷在 Windows 报
    # WinError 32（付款单及验收资料合并包必中）——原地即目标，直接返回。
    try:
        if dst.resolve() == src.resolve():
            return dst
    except OSError:
        pass
    shutil.copy2(src, dst)
    return dst
