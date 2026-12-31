# -*- coding: utf-8 -*-
"""回填项目卡的各类金额。

项目卡里的五个金额（用户 2026-11-21 定）：
  事项审批额 ← 02_事项审批 的 PDF
  合同会签额 ← 05_合同会签 的 PDF
  合同额     ← 06_采购合同 的 PDF
  发票额     ← 发票表（价税合计）
  付款额     ← 付款台账（按项目名对不上时留空）

正常这五个一致，也可能不一致（审批 9262、合同 8800、发票 8800），都是正常的，
**不要因为有差就报错或自动"纠正"**——只是如实记下来，差异由人看。

取金额的顺序：先文件名里的「金额：X」/「8800.00」，没有再读 PDF 正文的「合计/价税合计」。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import ledger_db, paths, projcard  # noqa: E402

# 阶段目录 -> 项目卡字段
STAGE_KEYS = {
    "02_事项审批": "事项审批额",
    "05_合同会签": "合同额",      # 会签审的就是合同，两者同值
    "06_采购合同": "合同额",
}

RE_FILE_AMT = re.compile(r"(?:金额[：:_\s]*)?([\d,]+\.\d{2})(?=\D*\.pdf$)")
RE_BODY_AMT = re.compile(r"(?:价税合计|合\s*计|总计|金额合计)[^\d]{0,12}([\d,]+\.\d{2})")


def _amt_from_name(p):
    m = RE_FILE_AMT.search(p.name)
    if m:
        try:
            return float(m.group(1).replace(",", ""))
        except Exception:
            return None
    return None


def _amt_from_docx(p):
    """从 docx 生成版读金额。合同模板里是「含税总价为：【8800.00】元」这种写法。

    **生成版优先**：生成版和签字版金额必然一致，而生成版有文字层，比 OCR 稳得多。
    """
    try:
        import zipfile
        import xml.etree.ElementTree as ET
        NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
        with zipfile.ZipFile(str(p)) as z:
            xml = z.read("word/document.xml")
        txt = "".join(e.text or "" for e in ET.fromstring(xml).iter(NS + "t"))
    except Exception:
        return None
    # 「不含税总价为」里含「含税总价为」子串，必须排除，否则会取到不含税额
    m = re.search(r"(?<!不)含税总价为[：:]?\s*[【\[]?\s*([\d,]+\.\d{2})", txt)
    if not m:
        m = re.search(r"(?:价税合计|合同总价|总金额)[^\d]{0,12}([\d,]+\.\d{2})", txt)
    if m:
        try:
            return float(m.group(1).replace(",", ""))
        except Exception:
            return None
    return None


def _amt_from_body(p):
    try:
        import pymupdf
        with pymupdf.open(str(p)) as d:
            txt = "\n".join((pg.get_text() or "") for pg in d)
    except Exception:
        return None
    if len(txt.strip()) < 20:            # 扫描件读不到字，别瞎猜
        return None
    m = RE_BODY_AMT.search(txt)
    if m:
        try:
            return float(m.group(1).replace(",", ""))
        except Exception:
            return None
    return None


GEN_ROOT = Path(paths.DATA) / "50_记录" / "生成版"


def _stage_amount(proj, stage):
    r"""阶段金额：从统一生成版目录 50_记录\生成版\<项目>\<阶段>\ 读。

    用户 2026-11-21 定：生成版集中存放，项目里只留签字版，避免两处维护。
    """
    d = GEN_ROOT / Path(proj).name / stage
    if not d.is_dir():
        d = Path(proj) / stage          # 兼容未迁移的老项目
    if not d.is_dir():
        return None
    files = sorted([f for f in d.rglob("*") if f.is_file() and f.suffix.lower() in (".pdf", ".docx")])
    # ① 文件名带金额（如 付款单（X 已签字）1895.00.pdf）
    for f in files:
        v = _amt_from_name(f)
        if v:
            return v
    # ② docx 生成版（有文字层，最准）
    for f in files:
        if f.suffix.lower() == ".docx":
            v = _amt_from_docx(f)
            if v:
                return v
    # ③ PDF 正文（文字层，扫描件会返回 None）
    for f in files:
        v = _amt_from_body(f)
        if v:
            return v
    return None


RE_PAID = re.compile(r"(?:实付金额|审核金额|填报金额)[^\d]{0,6}([\d,]+\.\d{2})")


def _paid_amount(proj):
    """付款额：读 07_付款 里的「付款申请」PDF（有文字层）。

    取「实付金额」优先，没有退「审核金额」再退「填报金额」。
    这三者在正常付款时相同；预付款/尾款会分多张申请，**合计才是付款额**。
    """
    d = Path(proj) / "07_付款"
    if not d.is_dir():
        return None
    total = 0.0
    hit = False
    for f in sorted(d.glob("付款申请*.pdf")):
        try:
            import pymupdf
            with pymupdf.open(str(f)) as doc:
                txt = "\n".join((pg.get_text() or "") for pg in doc)
        except Exception:
            continue
        if not txt.strip():
            continue
        for key in ("实付金额", "审核金额", "填报金额"):
            m = re.search(key + r"[^\d]{0,6}([\d,]+\.\d{2})", txt)
            if m:
                try:
                    total += float(m.group(1).replace(",", ""))
                    hit = True
                except Exception:
                    pass
                break          # 一张申请只取一个金额，别把三个都加上
    return round(total, 2) if hit else None


RE_XS_AMT = re.compile(r"金额[：:]\s*(\d+(?:\.\d+)?)")


def _apply_amount(proj):
    """预估金额/事项审批额：读申购单。

    申购单文件名本身就带金额（`申购单（实心轮-金额：1500）.xlsx`），直接取名字即可，
    不必打开文件——这是当初生成时特意留下的信息。
    """
    d = GEN_ROOT / Path(proj).name / "01_申购单"
    if not d.is_dir():
        d = Path(proj) / "01_申购单"
    if not d.is_dir():
        return None
    for f in sorted(d.iterdir()):
        if not f.is_file():
            continue
        m = RE_XS_AMT.search(f.stem)
        if m:
            try:
                return float(m.group(1))
            except Exception:
                pass
    return None


def refresh(code):
    """回填一个项目的金额。返回 {字段: 值}（只含有值的）。"""
    root = Path(paths.ARCHIVE)
    proj = None
    for d in root.iterdir() if root.is_dir() else []:
        if d.is_dir() and d.name.startswith(str(code) + "-"):
            proj = d
            break
    if proj is None:
        return {}

    got = {}
    # 申购单：预估金额与事项审批额同源（申购时报的数就是批的数，除非中途改过）
    _a = _apply_amount(proj)
    if _a:
        got["预估金额"] = f"{_a:.2f}"
        got["事项审批额"] = f"{_a:.2f}"

    for stage, key in STAGE_KEYS.items():
        v = _stage_amount(proj, stage)
        if v:
            got[key] = f"{v:.2f}"

    # 付款额：读付款申请（预付款/尾款会有多张，合计）
    _p = _paid_amount(proj)
    if _p:
        got["付款额"] = f"{_p:.2f}"

    # 发票额：发票表里该项目所有发票合计
    invs = ledger_db.invoices(str(code))
    if invs:
        s = sum(float(x.get("价税合计") or 0) for x in invs)
        if s:
            got["发票额"] = f"{s:.2f}"

    if got:
        projcard.upsert(proj, **got)
    return got


def refresh_all():
    root = Path(paths.ARCHIVE)
    out = {}
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.is_dir() and "-" in d.name:
            code = d.name.split("-", 1)[0]
            g = refresh(code)
            if g:
                out[code] = g
    return out


def amounts_of(proj):
    """读项目卡里所有金额字段，返回 [float]。"""
    d = projcard._parse(projcard.card_path(proj))
    out = []
    for k in projcard.AMOUNT_KEYS:
        v = (d.get(k) or "").replace(",", "").strip()
        if not v:
            continue
        try:
            out.append(float(v))
        except Exception:
            pass
    return out


if __name__ == "__main__":
    if len(sys.argv) > 1:
        print(refresh(sys.argv[1]))
    else:
        for k, v in refresh_all().items():
            print(k, v)
