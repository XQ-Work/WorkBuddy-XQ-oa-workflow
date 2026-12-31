# -*- coding: utf-8 -*-
"""付款单识别：判断这笔钱是"预付款"还是"验收后付款"（2026-11-12）

依据（用户 2026-11-12 定）：付款单上写着为什么付这笔钱，最靠前的事由行最准；
备注栏常被扫描排版打散，只能作辅助。

判定优先级：
  1. 命中"尾款类"词（尾款/余款/结清/验收/入库/到货/质保金）→ final
  2. 命中"预付类"词（预付款/预付/首付/定金）→ prepay
  3. 都没有 → final（用户定："判不出来走规范"）

只认 PDF 文字层；文字层不足 150 字按扫描件处理，渲染首页走本地 OCR。

用法：
    python -m modules.m06_payment.parse_note <付款单.pdf>     # 看判定结果
"""
import re
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
OCR_PS = BASE / "danju" / "80_工具" / "ocr_local.ps1"

FINAL_WORDS = ("尾款", "余款", "结清", "验收", "入库", "到货", "质保金")
PREPAY_WORDS = ("预付款", "预付", "首付", "定金")
# 事由行常见的干扰词（这些行不是事由）
NOISE = ("付款申请单", "公司", "年月日", "董事长", "总裁", "副总裁", "财务总监",
         "业务板块", "申请部门", "付款金额", "支票", "汇票", "收款单位", "开户行",
         "审核会计", "出纳", "经办人", "电话", "账号", "汇入地点", "付款方式")


def read_text(pdf, ocr_min=150):
    """文字层优先；不足则渲染首页 OCR。返回 (文本, 来源)。"""
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    pdf = Path(pdf)
    try:
        with fitz.open(str(pdf)) as d:
            t = "\n".join(pg.get_text() for pg in d).strip()
            if len(t) >= ocr_min:
                return t, "文字层"
            tmp = BASE / "60_系统" / "运行" / "state" / "note_tmp"
            tmp.mkdir(parents=True, exist_ok=True)
            png = tmp / (re.sub(r"[^\w]", "_", pdf.stem)[:40] + ".png")
            d[0].get_pixmap(dpi=200).save(str(png))
    except Exception as e:
        return "", f"读取失败：{type(e).__name__}"
    body = _ocr(png)
    try:
        png.unlink()
    except OSError:
        pass
    return body, ("OCR" if body else "空")


def _ocr(img):
    if not OCR_PS.exists():
        return ""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                            "-File", str(OCR_PS), str(img)],
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=120)
    except Exception:
        return ""
    out = r.stdout or ""
    if "[ERROR]" in out:
        return ""
    return re.sub(r"^-{40,}$", "", out, flags=re.M).strip()


def _clean(ln):
    if len(ln) < 4 or len(ln) > 40:
        return False
    if any(k in ln for k in NOISE):
        return False
    if re.search(r"[\d%¥￥]", ln):
        return False
    if "／" in ln or "囗" in ln:
        return False
    if sum(ln.count(c) for c in "年月日") >= 2:   # 纯日期行才排除，避免误伤"日常"
        return False
    return sum(1 for c in ln if "一" <= c <= "龥") >= 3


def subject_line(text):
    """取"为什么付这笔钱"那一行：优先含「合同/采购/服务」的短行，其次第一个干净短行。"""
    lines = [x.strip() for x in text.splitlines() if x.strip()][:14]
    cands = [ln for ln in lines if _clean(ln)]
    for ln in cands:
        if any(k in ln for k in ("合同", "采购", "服务", "维修")):
            return ln
    return cands[0] if cands else ""


def classify(text):
    """返回 (阶段, 命中词)。阶段只有 prepay / final 两种。"""
    hit_final = next((w for w in FINAL_WORDS if w in text), "")
    if hit_final:
        return "final", hit_final
    hit_pre = next((w for w in PREPAY_WORDS if w in text), "")
    if hit_pre:
        return "prepay", hit_pre
    return "final", ""


def parse(pdf):
    """返回 {stage, word, subject, source, chars}。"""
    text, src = read_text(pdf)
    stage, word = classify(text)
    return {"stage": stage, "word": word, "subject": subject_line(text),
            "source": src, "chars": len(text), "text": text[:600]}


def main():
    if len(sys.argv) < 2:
        sys.exit("用法：python -m modules.m06_payment.parse_note <付款单.pdf>")
    r = parse(sys.argv[1])
    print(f"阶段：{r['stage']}（命中：{r['word'] or '无'}）｜来源：{r['source']}｜字数：{r['chars']}")
    print(f"事由：{r['subject']}")


if __name__ == "__main__":
    main()
