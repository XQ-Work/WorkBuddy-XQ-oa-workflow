# -*- coding: utf-8 -*-
"""回单自动归位：OCR → 匹配项目 → 转 PDF → 落 09_银行回单（用户 2026-11-21 定）。

链路：
    回单图片 / PDF
      ↓ OCR（复用 m07 scan_receipts 的字段提取）
    收款人 / 金额 / 摘要 / 流水号 / 记账日期
      ↓ 匹配项目（与 match_archive 同口径，三条路）
    ① 收款人 + 金额 → 未配回单的 m06 付款任务
    ② 摘要里含项目事项名 → 项目夹
    ③ 都对不上 → 不猜，交调用方送 11_待确认
      ↓ 图片转 PDF（统一闸门）
    20_项目\\<编号>\\09_银行回单\\09 银行回单（X）金额：N.pdf
      ↓ 记已付（moneyline.mark_paid）

为什么单独一条流水线：回单是唯一「几乎只能是图片」的单据，OCR 是唯一入口；
原来 scan_receipts（OCR→xlsx）与 match_archive（xlsx→项目）两步都没接进投料，
回单落进暂存区就停了。

用法：
    python -m oa_common.recv_pipeline <回单文件> [--dry]
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from oa_common import naming_std, paths


def _ocr_script():
    from danju import paths as dp
    return dp.OCR_SCRIPT


def _text_lines(p: Path):
    """图片走本地 OCR；PDF 直接抽文字层。"""
    if p.suffix.lower() == ".pdf":
        try:
            import pymupdf
            d = pymupdf.open(str(p))
            out = []
            for page in d:
                out.extend(page.get_text().splitlines())
            d.close()
            return [x.strip() for x in out if x.strip()]
        except Exception:
            return []
    from modules.m07_receipt import scan_receipts as sr
    tmp = Path(paths.DATA) / "90_临时" / "recv_tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    return sr.ocr_one(str(p), 1, str(_ocr_script()), str(tmp))


def _company_line(lines):
    """从分行文本里挑一个「像公司名」的值行（标签与值分栏时兜底）。

    回单 OCR 常出现「左栏标签一竖排 + 右栏值一竖排」，labels 与值对不上，
    这里只做低风险兜底：取第一行以公司/经营部/厂/商行等结尾的文本。
    """
    import re
    for s in lines:
        t = s.strip()
        if 4 <= len(t) <= 40 and re.search(r"(公司|经营部|商行|商店|门市部|厂|中心)$", t):
            return t
    return ""


def _amount_from_capital(text):
    """金额 OCR 乱码时用中文大写兜底（回单上大小写并列）。"""
    import re
    from modules.m07_receipt.scan_receipts import cn_upper_to_decimal
    m = re.search(r"人民币[零壹贰叁肆伍陆柒捌玖拾佰仟万亿元圆角分整]{2,}", text)
    if not m:
        return ""
    v = cn_upper_to_decimal(m.group(0))
    return f"{v:.2f}" if v is not None else ""


def intake(path, dry=False):
    """处理一份回单。返回 dict：ok / why / proj / how / dest / fields。"""
    from modules.m07_receipt import scan_receipts as sr
    from modules.m07_receipt import match_archive as ma

    p = Path(path)
    lines = _text_lines(p)
    if not lines:
        return {"ok": False, "why": "OCR/文本抽取为空", "src": str(p)}

    f = sr.extract_fields(lines)
    # 竖排「左栏标签一竖排 + 右栏值一竖排」的版式，正则版 extract_fields 会把标签行
    # 后面的冒号当值（收款人名称 = "："），块位次配对的 receipt_ocr 才认得对（2026-12-07）。
    from oa_common import receipt_ocr as ro
    fx = ro.extract(lines)
    name = (fx.get("收款人") or "").strip()
    if name in ("", "；", ";", "：", ":"):
        name = "" if f.get("收款人名称") == "待人工核对" else (f.get("收款人名称") or "")
    if name in ("", "；", ";", "：", ":"):
        name = _company_line(lines)
    amt = ""
    if fx.get("金额"):
        amt = f"{float(fx['金额']):.2f}"
    if not amt:
        amt = "" if f.get("金额") == "待人工核对" else (f.get("金额") or "")
    try:
        amt_ok = float(amt or 0) >= 0.01
    except ValueError:
        amt_ok = False
    cap = fx.get("大写金额")
    if cap is None:
        cap = _amount_from_capital("\n".join(lines))
    amt_warn = ""
    if not amt_ok:
        amt = cap
    elif cap and abs(float(amt) - float(cap)) > 1.0:
        # 数字能读出来就采信数字：大写 OCR 错字率更高（「壹」常被识成「亻白」）。
        # 不符只记提示，不拦——拦截会把本来能匹配的单子挡在门外。
        amt_warn = f"金额与大写不符（{amt} vs {cap}），采信数字"
    zy = f.get("摘要") or ""
    if not zy:
        _cand = fx.get("项目名候选") or []
        zy = _cand[0] if _cand else ""
    if not name or not amt:
        return {"ok": False, "why": "缺收款人或金额", "fields": f,
                "lines": lines, "src": str(p)}

    qid, matter, code, note, near5 = ma.match_queue(name, amt)
    proj, how = None, ""
    if code:
        proj = ma.find_project_dir(code) or ma.find_project_dir(matter)
        how = f"付款任务 {qid}"
    if proj is None and matter:
        proj = ma.find_project_dir(matter)
        how = how or f"付款事项 {matter}"
    if proj is None:
        lb = ma.lane_b_folders(zy)
        if lb:
            proj, how = lb[0][0], f"摘要命中 {lb[0][1]}"
    if proj is None:
        return {"ok": False, "why": "匹配不到项目", "fields": f,
                "near5": near5, "src": str(p)}

    short = proj.name.split("-", 1)[-1] if "-" in proj.name else proj.name
    dst_dir = proj / "09_银行回单"
    dest = dst_dir / naming_std.archive_name("银行回单", short, amt, "pdf")
    res = {"ok": True, "proj": proj.name, "how": how, "dest": str(dest),
           "fields": f, "src": str(p)}
    if amt_warn:
        res["warn"] = amt_warn
    if dry:
        return res

    dst_dir.mkdir(parents=True, exist_ok=True)
    from oa_common import upload_doc
    up, skipped = upload_doc.to_pdf([str(p)], tag="recv")
    if not up:
        return {"ok": False, "why": f"转 PDF 失败：{skipped}", "fields": f, "src": str(p)}
    if dest.exists():                       # 同名（同金额同项目）不覆盖，加序号
        i = 2
        while dest.exists():
            dest = dst_dir / f"{dest.stem[:-1] if dest.stem.endswith('）') else dest.stem}({i}).pdf"
            i += 1
    shutil.move(up[0], dest)

    if code:
        try:
            from oa_common import moneyline
            moneyline.mark_paid(code, float(amt.replace(",", "")), name,
                                receipt_note=dest.name, receipt_src=(zy,))
        except Exception as e:
            res["warn"] = f"记已付失败：{str(e)[:50]}"
    return res


if __name__ == "__main__":
    import json
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    dry = "--dry" in sys.argv
    for a in args:
        print(json.dumps(intake(a, dry=dry), ensure_ascii=False, indent=1, default=str))
