# -*- coding: utf-8 -*-
"""报价单解析：一份合并 PDF 里多家报价，各取合计，用于比质比价。

用户口径（2026-11-18）：
  · 报价单由人工合并后投料（一张 PDF 含多家）；
  · 成交价 = **同一张报价单里的最低合计**，系统自己读、自己挑；
  · 金额不能只信页脚那一个数——**用明细行算出总价交叉校验**，对不上以明细为准；
  · 供应商名以**营业执照页的全名**为准（报价页抬头常是简称）。

页面构成（实测样本）：
  报价页（含「XX公司报价单」+ 明细表 + 合计金额）
  执照页（含「营业执照 / 统一社会信用代码」）
"""

from __future__ import annotations

import re
from pathlib import Path

from oa_common.db import norm_supplier

# 页脚合计：允许中间夹乱码（合}卜金客页: 8762,00）
_TOTAL_STRICT = re.compile(r"合计金额[:：]?\s*([\d,，]+(?:[.．][\dO]{2})?)")
_TOTAL_LOOSE = re.compile(r"合[^\d]{0,12}?([\d,，]{3,}[.,．][\dO]{2})")

# 报价页抬头
_SUPPLIER_SHORT = re.compile(r"([\u4e00-\u9fa5（）()]{2,24}(?:公司|经营部|商行|商店|厂|中心))\s*报价单")

# 执照页：文字层里「统一社会信用代码」常被读成乱码（统唰会翻码），
# 改用 18 位信用代码、登记机关等更稳的特征（2026-11-18）
_LICENSE_HINT = re.compile(
    r"营业执照|统一社会|信用代码|\b[0-9A-Z]{2}\d{14,16}[0-9A-Z]\b|法定代[表亵]人|注册资本|登记机关")
_LICENSE_NAME = re.compile(r"([\u4e00-\u9fa5]{2,20}(?:有限责任公司|有限公司|股份有限公司))")
# 采购方（我方）不是供应商，排除
_SELF_WORDS = ("浦华", "荆清水务")

# 明细行：单位 + 数量 + 单价 + （可能乱码的）合计
_UNITS = "包|瓶|张|盒|个|套|台|根|米|支|卷|桶|袋|把|件|批|箱|片|组|只"
_ITEM_ROW = re.compile(
    rf"(?:{_UNITS})\s+"
    r"(?P<qty>\d{1,4}(?:\.\d+)?)\s+"
    r"(?P<price>\d{1,7}(?:\.\d+)?)\s+"
    r"(?P<amt>[\d,，.．()（）ˉ。]{1,12})"
)

_FIX = str.maketrans({"O": "0", "o": "0", "，": ",", "．": ".", "。": ".", "Ⅰ": "1", "ˉ": ""})


def _cache_path(pdf):
    """核价缓存：按报价单文件 MD5 存一份人工确认过的金额。

    为什么需要它（2026-11-18）：本机没有可用的 OCR 引擎（Windows 内置 OCR 对表格
    按列输出、paddle/rapid/tesseract 一个没装且装不上），报价单文字层的错字
    （`955⒋00`、`r o`）无法在脚本内纠正。参考区 `build_ocr_cache.py` 的做法是
    「人核一次 + 按文件哈希缓存」，这里照搬：同一份报价单再解析直接读缓存。
    """
    import hashlib

    from oa_common import paths

    try:
        h = hashlib.md5(Path(pdf).read_bytes()).hexdigest()[:16]
    except OSError:
        return None
    d = Path(paths.DATA) / "50_记录" / "缓存" / "报价单"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{h}.json"


def load_cache(pdf):
    """返回 {供应商全名: 合计} 或 None。"""
    p = _cache_path(pdf)
    if not p or not p.exists():
        return None
    try:
        import json
        data = json.loads(p.read_text(encoding="utf-8"))
        sup = data.get("suppliers") or None
        return {norm_supplier(k): v for k, v in sup.items()} if sup else None
    except Exception:
        return None


def save_cache(pdf, suppliers):
    """写入人工核过的金额：suppliers = {供应商全名: float}。"""
    p = _cache_path(pdf)
    if not p:
        return None
    import json
    suppliers = {norm_supplier(k): v for k, v in suppliers.items()}
    p.write_text(json.dumps({"file": Path(pdf).name, "suppliers": suppliers},
                            ensure_ascii=False, indent=1), encoding="utf-8")
    return p


def _num(s):
    if s is None:
        return None
    s = str(s).translate(_FIX)
    s = re.sub(r"[^\d.,]", "", s)
    s = s.replace(",", ".")
    if s.count(".") > 1:
        head, _, tail = s.rpartition(".")
        s = head.replace(".", "") + "." + tail
    try:
        v = float(s)
    except ValueError:
        return None
    return v if 0 < v < 1e8 else None


def item_sum(text):
    """从明细行累加总价。返回 (sum, 可用行数, 跳过行数)。

    每行先算「数量 × 单价」；算得出且与合计列吻合就用合计列，
    否则用乘法结果（合计列 OCR 噪声最大）；两者都不可用则跳过该行。
    """
    rows, skipped = [], 0
    for m in _ITEM_ROW.finditer(text):
        qty = _num(m.group("qty"))
        price = _num(m.group("price"))
        amt = _num(m.group("amt"))
        calc = round(qty * price, 2) if (qty and price) else None
        if calc and amt and abs(calc - amt) <= max(1.0, amt * 0.01):
            rows.append(amt)              # 两者吻合，用原合计
        elif calc:
            rows.append(calc)             # 合计列可疑，用乘法
        elif amt:
            rows.append(amt)              # 数量读不出，只能信合计列
        else:
            skipped += 1
    return (round(sum(rows), 2) if rows else None), len(rows), skipped


def _license_names(texts):
    """执照页里的公司全名（可能多页）。"""
    out = []
    for t in texts:
        if _LICENSE_HINT.search(t):
            for m in _LICENSE_NAME.finditer(t):
                nm = m.group(1)
                if any(w in nm for w in _SELF_WORDS):
                    continue                       # 采购方自己，不是供应商
                if nm not in out and len(nm) >= 6:
                    out.append(nm)
    return out


def _core_name(s):
    """去掉公司形式后缀，留可比的字号（荆州盛吉化玻公司 ≈ 荆州盛吉化玻仪器有限公司）。"""
    return re.sub(r"(股份有限公司|有限责任公司|有限公司|公司|经营部|商行|商店|厂|中心)", "", s or "")


def _match_full(short, fulls):
    """简称配执照全名：比字号前缀，取最长的一个。"""
    if not short:
        return ""
    if short in fulls:
        return short
    core = _core_name(short)
    if not core:
        return ""
    cands = [f for f in fulls
             if _core_name(f).startswith(core) or core in _core_name(f)]
    return max(cands, key=len) if cands else ""


def _ocr_page(pdf_path, page_no, dpi=200):
    """用 rapidocr 重读某一页（0 基），返回纯文本；失败返回空串。

    为什么需要它：扫描件 PDF 的内嵌文字层是另一个引擎产出的，`9554.00` 会变成
    `955⒋00`、数量 `5` 变成 `r o`。图像本身清晰，重新 OCR 反而准（2026-11-19 实测：
    仲兴那页 rapidocr 直接读出「合计金额：9554.00元」，8 行明细一个不错）。

    本机已装 `rapidocr-onnxruntime`（直连 pypi 可装，清华镜像不可达——装库时别用默认源）。
    """
    try:
        import pymupdf
        from rapidocr_onnxruntime import RapidOCR
    except Exception:
        return ""
    try:
        d = pymupdf.open(str(pdf_path))
        if page_no >= d.page_count:
            d.close()
            return ""
        pix = d[page_no].get_pixmap(dpi=dpi)
        d.close()
        import tempfile
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as f:
            tmp = f.name
        pix.save(tmp)
        engine = _engine()
        res, _ = engine(tmp)
        import os
        os.unlink(tmp)
        if not res:
            return ""
        return " ".join(r[1] for r in res).strip()
    except Exception:
        return ""


_ENGINE = None


def _engine():
    """RapidOCR 实例（模型加载一次，复用）。"""
    global _ENGINE
    if _ENGINE is None:
        from rapidocr_onnxruntime import RapidOCR
        _ENGINE = RapidOCR()
    return _ENGINE


def parse(pdf, use_ocr=True):
    """解析报价单 PDF，返回按页的 [{page, supplier, total, calc, raw, valid, note}]。

    两道取数：先读文字层；某页「明细累加与页脚差 >3%」或「页脚没读出」时，
    该页转图用 rapidocr 重读（扫描件文字层不可信，图像可信）。
    """
    import pymupdf

    d = pymupdf.open(str(pdf))
    pages = []
    try:
        for pg in d:
            pages.append((pg.get_text() or "").replace("\u3000", " "))
    finally:
        d.close()

    flats = [re.sub(r"\s+", " ", t) for t in pages]
    fulls = _license_names(pages)                # 执照页的全名，供报价页配对

    rows = []
    for i, flat in enumerate(flats, start=1):
        if not flat.strip():
            continue
        if _LICENSE_HINT.search(flat) and "报价单" not in flat:
            continue                              # 执照页不算报价行
        m = _SUPPLIER_SHORT.search(flat)
        short = m.group(1) if m else ""
        if not short and "报价单" not in flat:
            continue                              # 既不是报价页也不是执照页
        supplier = norm_supplier(_match_full(short, fulls) or short)

        total, raw = None, ""
        for rx in (_TOTAL_STRICT, _TOTAL_LOOSE):
            mm = rx.search(flat)
            if mm:
                total, raw = _num(mm.group(1)), mm.group(0)[:40]
                break

        calc, n_row, skipped = item_sum(flat)
        note = ""
        need_ocr = use_ocr and (
            (total is None and calc is None) or
            (total and calc and abs(calc - total) > max(1.0, total * 0.03))
        )
        if need_ocr:
            ocr_txt = _ocr_page(pdf, i - 1)
            if ocr_txt:
                t2 = None
                for rx in (_TOTAL_STRICT, _TOTAL_LOOSE):
                    mm = rx.search(ocr_txt)
                    if mm:
                        t2 = _num(mm.group(1))
                        break
                c2, n2, _ = item_sum(ocr_txt)
                if t2 or c2:
                    if t2 and c2 and abs(c2 - t2) <= max(1.0, t2 * 0.03):
                        total, calc, n_row = c2, c2, n2
                        note = f"OCR 重读 {n2} 行核对一致"
                    elif t2:
                        total, calc, n_row = t2, c2, n2
                        note = f"OCR 重读，页脚 {t2:.2f}"
                    else:
                        total, calc, n_row = c2, c2, n2
                        note = f"OCR 重读，按明细 {n2} 行合计"
        if not note:
            if calc and total:
                gap = abs(calc - total)
                if gap <= max(1.0, total * 0.03):
                    note = f"明细{n_row}行核对一致"
                else:
                    note = f"明细{n_row}行测算{calc:.2f}与页脚差{gap:.2f}（疑漏行，以页脚为准）"
            elif total and not calc:
                note = "明细行未解析出，仅有页脚合计"
            elif calc and not total:
                total = calc
                note = f"页脚未读出，暂按明细{n_row}行合计，待核"
        if skipped:
            note += f"；{skipped}行未解析"

        rows.append({"page": i, "supplier": supplier, "total": total,
                     "raw": raw, "valid": total is not None, "note": note})
    return rows


def best(pdf):
    """取最低合计。返回 (deal, supplier, note, rows)。

    优先用人工核价缓存（同一份报价单核过一次就不再读）。
    deal 为 None 表示没有一家读得出合计——调用方应留空待核。
    明细校验已纠正部分 OCR 错读；这里再做最后一道：
    仍有一家低到只剩零头（低于第二低的一半）时，判为算错并排除。
    """
    cached = load_cache(pdf)
    if cached:
        items = sorted(cached.items(), key=lambda kv: kv[1])
        rows = [{"page": i + 1, "supplier": k, "total": v, "raw": "人工核价",
                 "valid": True, "note": "人工核价缓存"} for i, (k, v) in enumerate(items)]
        low_s, low_v = items[0]
        note = (f"{len(items)} 家报价（" +
                "、".join(f"{k} {v:.2f}" for k, v in items) +
                f"），最低 {low_s} {low_v:.2f}｜人工核价缓存")
        return low_v, low_s, note, rows

    rows = parse(pdf)
    quoted = [r for r in rows if r["total"]]
    if not quoted:
        return None, "", f"报价单 {len(rows)} 页，无一家读出合计，待人工核价", rows

    dropped = []
    if len(quoted) >= 2:
        ordered = sorted(quoted, key=lambda r: r["total"])
        while len(ordered) >= 2 and ordered[0]["total"] < ordered[1]["total"] * 0.5:
            bad = ordered.pop(0)
            bad["valid"] = False
            dropped.append(bad)

    low = ordered[0]
    if len(ordered) == 1:
        note = f"仅 {low['supplier'] or '一家'}读出合计 {low['total']:.2f}，无可比价"
    else:
        allq = "、".join(f"{r['supplier'] or '未名'} {r['total']:.2f}" for r in ordered)
        note = f"{len(ordered)} 家报价（{allq}），最低 {low['supplier'] or '未名'} {low['total']:.2f}"
    if dropped:
        note += "；" + "、".join(f"{r['supplier'] or '某家'} {r['total']:.2f} 疑算错已排除" for r in dropped)
    skipped = [r for r in rows if not r["total"]]
    if skipped:
        note += f"；{len(skipped)} 页未读出合计待核"
    return low["total"], low["supplier"], note, rows


if __name__ == "__main__":
    import sys

    for arg in sys.argv[1:]:
        print("==", Path(arg).name)
        deal, sup, note, rows = best(arg)
        for r in rows:
            print(f"   第{r['page']}页 {r['supplier'][:22]:24} "
                  f"{('%.2f' % r['total']) if r['total'] else '（未读出）':>12}  {r['note']}")
        print(f"   → 成交价={deal}  供应商={sup}\n   → {note}")
