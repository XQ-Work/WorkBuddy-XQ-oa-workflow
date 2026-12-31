# -*- coding: utf-8 -*-
"""电子发票解析（pdfplumber，读文字层，不 OCR）。

实测样本（2026-11-21）：
    电子发票（普通发票）
    发票号码：26422000003967793161
    开票日期：2026年11月06日
    购 名称：荆州浦华荆清水务有限公司    销 名称：荆州区乾顺五金电器经营部
    ...
    *金属制品*不锈钢架子 980*800 套 22 396.039603960396 8712.87 1% 87.13
    合  计 ¥8712.87 ¥87.13
    价税合计（大写）捌仟捌佰圆整 （小写）¥8800.00
    销方开户银行:中国工商银行…; 银行账号:1813091109200018387
    开票人：张佳

开户行和账号在票面上，付款单直接要用，一并提出。
"""
from __future__ import annotations

import re
from pathlib import Path

RE_NO = re.compile(r"发票号码[：:]\s*(\d{8,24})")
RE_DATE = re.compile(r"开票日期[：:]\s*(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
RE_TOTAL = re.compile(r"[（(]小写[）)]\s*[¥￥]?\s*([\d,]+\.?\d*)")
RE_AMT = re.compile(r"合\s*计\s*[¥￥]\s*([\d,]+\.?\d*)\s*[¥￥]\s*([\d,]+\.?\d*)")
RE_SELLER = re.compile(r"销\s*名称[：:]\s*([^\s]+)")
RE_BUYER = re.compile(r"购\s*名称[：:]\s*([^\s]+)")
RE_BANK = re.compile(r"销方开户银行[：:]\s*([^;；]+)[;；]\s*银行账号[：:]\s*([0-9A-Za-z]+)")


def _text(f):
    try:
        import pdfplumber
    except ImportError:
        raise RuntimeError("缺 pdfplumber：pip install pdfplumber --index-url https://mirrors.aliyun.com/pypi/simple/")
    with pdfplumber.open(str(Path(f))) as pdf:
        return "\n".join((pg.extract_text() or "") for pg in pdf.pages)


def parse(f):
    """返回 {号码,日期,销售方,购买方,金额,税额,价税合计,开户行,账号,明细,源文件}。

    缺发票号码或缺价税合计 → None（没有这两个没法入账，不进库）。
    """
    txt = _text(f)

    m_no = RE_NO.search(txt)
    if not m_no:
        return None
    no = m_no.group(1).strip()

    m_total = RE_TOTAL.search(txt)
    if not m_total:
        return None
    total = float(m_total.group(1).replace(",", ""))

    day = ""
    m_d = RE_DATE.search(txt)
    if m_d:
        y, mo, dd = m_d.groups()
        day = f"{y}-{int(mo):02d}-{int(dd):02d}"

    amount = tax = 0.0
    m_a = RE_AMT.search(txt)
    if m_a:
        amount = float(m_a.group(1).replace(",", ""))
        tax = float(m_a.group(2).replace(",", ""))

    seller = (RE_SELLER.search(txt).group(1).strip() if RE_SELLER.search(txt) else "")
    buyer = (RE_BUYER.search(txt).group(1).strip() if RE_BUYER.search(txt) else "")

    bank = acct = ""
    m_b = RE_BANK.search(txt)
    if m_b:
        bank, acct = m_b.group(1).strip(), m_b.group(2).strip()

    # 明细行：以 * 开头的商品名（*类别*品名）
    items = []
    for line in txt.split("\n"):
        if not line.strip().startswith("*"):
            continue
        parts = line.split()
        # 末尾两个通常是 税率、税额；前面依次 名称 [规格] 单位 数量 单价 金额
        if len(parts) < 5:
            continue
        items.append({"原文": line.strip()})
    return {"号码": no, "日期": day, "销售方": seller, "购买方": buyer,
            "金额": amount, "税额": tax, "价税合计": total,
            "开户行": bank, "账号": acct, "明细": items, "源文件": str(f)}


if __name__ == "__main__":
    import json
    import sys
    for arg in sys.argv[1:]:
        r = parse(arg)
        print(json.dumps(r, ensure_ascii=False, indent=1) if r else f"解析失败：{arg}")
