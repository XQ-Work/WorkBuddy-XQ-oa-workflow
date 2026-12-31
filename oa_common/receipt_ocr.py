# -*- coding: utf-8 -*-
"""回单字段抽取：从 OCR 文本行里取付款人/收款人/金额/摘要（用户 2026-11-25 定）。

为什么单独一个模块：`recv_pipeline` 原来靠 `_company_line()` 兜底取「第一个像公司名
的行」，而回单的排版是**左栏一竖排标签、右栏一竖排值**，OCR 按行读出后标签与值错位，
兜底取到的第一行公司名其实是**付款人（本公司）**，于是回单永远匹配不到项目。
实测 2026-11-24：`微信图片_20261124091322_371_104.png` 收款人被读成本公司。

本模块用**块位次配对**替代猜名字：先把开头连续的标签行（以：/；结尾）收集成块，
再把紧随其后的同数量行按位次当值。5 个标签的模板固定是
    付款人名称 / 开户行名称 / 收款人账号 / 收款人名称 / 开户行名称

金额侧三件事：
  ① 清洗数字尾巴（`2295.的` → 2295），OCR 的 I/l/O 还原成 1/0；
  ② 与大写交叉校验，差 10 倍/100 倍判「数字丢位」，取大写；
  ③ 其余不一致判冲突，**不出金额**——错值比空值危险。
"""
from __future__ import annotations

import re

_COLON = "：:；;∶﹕"
_INLINE_LBL = re.compile(r"^\s*[^：:；\s]{1,10}[：:；].+")


def _strip_colon(s: str) -> str:
    return s.strip().rstrip(_COLON).strip()


def _is_label(s: str) -> bool:
    """以冒号结尾且冒号后没内容 = 标签行（值在下一块）。"""
    t = s.strip()
    return bool(t) and t[-1] in _COLON


def _is_inline_label(s: str) -> bool:
    """带内联值的标签行，如「币种：0立」——它既不是标签也不是值。"""
    return bool(_INLINE_LBL.match(s.strip())) and not _is_label(s)


def parse_pairs(lines):
    """按块位次配对，返回 (labels, values)。"""
    labels, i, n = [], 0, len(lines)
    while i < n:
        s = lines[i]
        if _is_label(s):
            labels.append(s)
            i += 1
        elif _is_inline_label(s):
            i += 1          # 内联行跳过，不占值位
        else:
            break
    k = len(labels)
    values = lines[i:i + k] if k else []
    return labels, values


def clean_amount(s: str):
    """清洗金额串，返回 float 或 None。"""
    if not s:
        return None
    t = str(s)
    t = re.sub(r"[￥¥元圆整正]", "", t)
    t = re.sub(r"[的幣币]", "", t)          # OCR 常把「.00」读成「.的」
    t = t.replace(" ", "").replace(",", "").replace("，", "")   # 全角逗号也要去
    t = t.replace("I", "1").replace("l", "1").replace("O", "0").replace("o", "0")
    m = re.search(r"\d+(?:\.\d+)?", t)
    if not m:
        return None
    try:
        v = float(m.group(0))
    except ValueError:
        return None
    return v if v > 0 else None


def _is_subseq(short: str, long_: str) -> bool:
    """short 是否为 long_ 的子序列（删掉若干字符可得）。"""
    it = iter(long_)
    return all(c in it for c in short)


def _find_line(lines, *keys):
    for s in lines:
        if any(k in s for k in keys):
            return s
    return ""


def _after_colon(s: str) -> str:
    m = re.search(r"[：:；;∶﹕]", s)
    if m:
        return s[m.end():].strip()
    # 冒号被 OCR 吃掉时：剥掉已知标签词再取剩余
    t = re.sub(r"^(摘要|附加信息|附\s*加|川信息|用途|币种|金额|金人写|大写)", "", s.strip())
    return t.strip(" ，,、:：")


def amounts(lines):
    """取金额：返回 (金额或 None, 大写或 None, [提示])。"""
    from modules.m07_receipt.scan_receipts import cn_upper_to_decimal

    warns: list[str] = []
    num = None
    for s in lines:
        if "金额" in s or "金 额" in s:
            body = _after_colon(s)
            if re.search(r"\d", body.replace("I", "1").replace("O", "0")):
                num = clean_amount(body)
                if num:
                    break
    cap_line = _find_line(lines, "大写", "金人写", "人写", "万写")
    cap = None
    if cap_line:
        _c = cn_upper_to_decimal(_after_colon(cap_line))
        cap = float(_c) if _c is not None else None
    if num and cap:
        if abs(num - cap) < 0.01:
            return num, cap, warns
        # 丢位判据：OCR 常把「20,295」读成「2295」（中间少一个 0），不是 10 倍整，
        # 也不是前缀/后缀关系。用「子序列」判：删掉若干字符能得到短的那个，即认为截断。
        ni, ci = str(int(round(num))), str(int(round(cap)))
        short, long_ = (ni, ci) if len(ni) < len(ci) else (ci, ni)
        if (len(short) >= 3 and _is_subseq(short, long_)) or _is_subseq(long_, short):
            warns.append(f"数字疑似丢位（数字{num:g} / 大写{cap:g}），取大写")
            return cap, cap, warns
        r = max(num, cap) / min(num, cap)
        if 9.5 <= r <= 10.5 or 95 <= r <= 105:
            warns.append(f"数字疑似丢位（数字{num:g} / 大写{cap:g}），取大写")
            return cap, cap, warns
        warns.append(f"大小写不符（数字{num:g} / 大写{cap:g}）")
        return None, cap, warns
    if num and not cap:
        warns.append("无大写校验")
        return num, None, warns
    if cap and not num:
        warns.append("数字未识出，取大写")
        return cap, cap, warns
    return None, None, warns


def _matter_candidates(lines):
    """摘要/附加信息里的项目名候选（去掉「采购款」等尾巴）。"""
    out = []
    for s in lines:
        for k in ("摘要", "附加信息", "附 加", "川信息", "用途"):
            if k in s:
                body = _after_colon(s)
                if body:
                    out.append(body)
    # 兜底：任何以「款」结尾的短句，多半就是摘要被读丢了标签
    for s in lines:
        t = _after_colon(s).strip()
        if 4 <= len(t) <= 30 and t.endswith("款") and t not in out:
            out.append(t)
    clean = []
    for t in out:
        t = re.sub(r"(采购款|货款|付款|款项|采购)$", "", t.strip())
        t = t.strip("，,。.、:：")
        if len(t) >= 2 and t not in clean:
            clean.append(t)
    return clean


def extract(lines):
    """主入口：OCR 行 → 字段字典。"""
    labels, values = parse_pairs(lines)
    payer = payee = ""
    if len(values) >= 5:
        payer, payee = values[0].strip(), values[3].strip()
    elif len(values) >= 4:
        payer, payee = values[0].strip(), values[3].strip()
    amt, cap, warns = amounts(lines)
    return {
        "付款人": payer,
        "收款人": payee,
        "金额": amt,
        "大写金额": cap,
        "项目名候选": _matter_candidates(lines),
        "labels": labels,
        "values": values,
        "warn": warns,
        "行数": len(lines),
    }
