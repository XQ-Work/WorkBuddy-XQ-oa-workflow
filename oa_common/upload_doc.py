# -*- coding: utf-8 -*-
"""OA 附件统一闸门：上传件一律 PDF（用户确认 2026-11-17）。

规则：
  · PDF        原样上传（只去掉文件名里的「金额：X」段，OA 显示干净名）
  · 图片       jpg / png / bmp / webp / tif → 转 PDF（每图一页、A4 铺版、等比缩放）
  · Office 等  xlsx / xls / docx / doc / csv / txt / zip / rar → **不上传**，
               返回 skipped 交调用方点名提示（不静默丢件）
  · 附件不全   调用方拿到空 upload 时按「缺签字件」处理，不硬发草稿（方案 B）

用法：
    from oa_common import upload_doc
    up, skipped = upload_doc.to_pdf(files)
    if not up:
        print("[附件不全] 没有可上传的 PDF（缺签字件）")
"""
from __future__ import annotations

import re
import shutil
from pathlib import Path

from oa_common import paths

UPLOAD_EXTS = {".pdf"}
IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".tif", ".tiff"}
DROP_EXTS = {".xlsx", ".xls", ".xlsm", ".docx", ".doc", ".csv", ".txt", ".zip", ".rar"}

_AMT = re.compile(r"[\s\-－]*金额[:：][\d.]+")


def tmp_dir():
    d = paths.STATE / "upload_tmp"
    d.mkdir(parents=True, exist_ok=True)
    return d


def clean_stem(stem):
    """去掉文件名里的「金额：X」段与空括号（上传副本用，本地原件不动）。"""
    s = _AMT.sub("", stem)
    s = re.sub(r"[（(]\s*[)）]", "", s).strip()
    return s or stem


def img_to_pdf(imgs, out):
    """多张图 → 一个多页 PDF（每图一页，A4 铺版，等比缩放不裁切）。"""
    import pymupdf as fitz

    A4_W, A4_H = 595, 842
    doc = fitz.open()
    try:
        for p in imgs:
            pix = fitz.Pixmap(str(p))
            portrait = pix.height >= pix.width
            pix = None
            w, h = (A4_W, A4_H) if portrait else (A4_H, A4_W)
            page = doc.new_page(width=w, height=h)
            page.insert_image(page.rect, filename=str(p), keep_proportion=True)
        if doc.page_count == 0:
            raise RuntimeError("没有可写入的页")
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out))
        return Path(out)
    finally:
        doc.close()


def to_pdf(files, tag=""):
    """把待上传件统一成 PDF。返回 (upload: [str], skipped: [str])。

    tag 用于临时目录分组，避免不同模块的同名上传件互相覆盖。
    """
    up_dir = tmp_dir() / (tag or "default")
    up_dir.mkdir(parents=True, exist_ok=True)
    upload, skipped = [], []
    used = set()
    for f in files:
        p = Path(f)
        if not p.exists():
            skipped.append(str(p))
            continue
        ext = p.suffix.lower()
        if ext not in UPLOAD_EXTS and ext not in IMG_EXTS:
            skipped.append(str(p))
            continue
        base = clean_stem(p.stem)
        name = f"{base}.pdf"
        i = 2
        while name in used:                      # 同名不同件不互相覆盖
            name = f"{base}_{i}.pdf"
            i += 1
        used.add(name)
        dst = up_dir / name
        if ext in UPLOAD_EXTS:
            shutil.copy2(str(p), str(dst))
        else:
            img_to_pdf([p], dst)
        upload.append(str(dst))
    return upload, skipped


def describe_skipped(skipped):
    """给日志用的一句话；没有跳过返回空串。"""
    if not skipped:
        return ""
    names = "、".join(Path(s).name for s in skipped[:4])
    more = f" 等 {len(skipped)} 件" if len(skipped) > 4 else ""
    return f"{names}{more}（非 PDF/图片，未上传；如需附上请打印成 PDF 再投）"
