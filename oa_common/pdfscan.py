# -*- coding: utf-8 -*-
"""判一份 PDF 是不是「扫描/签字件」——只看文件本身，不看名字。

背景（2026-12-01）：`20261125021/022/023` 三份申购单明明是签字扫描件，但文件名里没有
「已签字」，于是按文件名判断的地方（归档命名、m02 发草稿的硬约束）全当成未签字。
根因不在命名规范，而在**入口信号缺失**：投料来的扫描件名字本来就不带「签字」。

判据（与 `nextstep._sg_state` 同源）：
  · 文件名为准 —— 出现「签字/签章/签批/已签」直接算签字件；
  · 否则看内容 —— 有文字层的是系统打印件；**无文字层且有图片 = 扫描件**，按签字件处理。

已知不稳：扫描件带 OCR 文字层时会误判成打印件（08 篇「判签没签靠有没有文字层，不稳」）。
所以这里只在「命名缺标记」时兜底用，不替代人工。
"""
from __future__ import annotations

import re
from pathlib import Path

SIGNED_MARK = re.compile(r"已签字|签字|签章|签批|已签")
MIN_TEXT = 30          # 少于这么多字符视为没有文字层（多数扫描件只剩 0–4 个杂字）


def has_text_layer(p, min_chars=MIN_TEXT):
    """PDF 是否有可用文字层。读不了就返回 True（保守：不当扫描件）。"""
    try:
        import pymupdf
        with pymupdf.open(str(p)) as d:
            txt = "".join(pg.get_text() for pg in d)
            return len(txt.strip()) >= min_chars
    except Exception:
        return True


def looks_signed(p):
    """名字带签字标记，或无文字层（扫描件）。"""
    p = Path(p)
    if p.suffix.lower() != ".pdf":
        return bool(SIGNED_MARK.search(p.stem))
    if SIGNED_MARK.search(p.stem):
        return True
    return not has_text_layer(p)
