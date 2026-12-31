# -*- coding: utf-8 -*-
"""DOCX → PDF 统一入口。

为什么要有这层：原先 accept_doc 直接调 LibreOffice（soffice），本机没装就崩；
而本机有 Word，用 Word COM 转复杂模板（合并单元格、固定行数、签字栏）保真度最高。
调用方只说「转 PDF」，不关心底层用谁。

顺序：Word COM → LibreOffice → 报错（不静默返回空）。
用户 2026-11-21 定：工具失败先解决工具，别绕过去自己实现。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

WD_FORMAT_PDF = 17


def _word_com_available():
    if sys.platform != "win32":
        return False
    try:
        import win32com.client  # noqa: F401
        return True
    except ImportError:
        return False


def _convert_word(src, dst):
    """用 Word COM 转。启停 Word 约 3~5 秒，但格式最保真。"""
    import win32com.client as win32
    word = None
    try:
        word = win32.DispatchEx("Word.Application")
        word.Visible = False
        word.DisplayAlerts = 0
        doc = word.Documents.Open(str(src), False, True)
        doc.SaveAs(str(dst), WD_FORMAT_PDF)
        doc.Close(False)
        return True
    finally:
        if word is not None:
            try:
                word.Quit()
            except Exception:
                pass


def _soffice_path():
    for c in ("soffice", "soffice.exe"):
        p = shutil.which(c)
        if p:
            return p
    for p in (r"C:\Program Files\LibreOffice\program\soffice.exe",
              r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
              "/usr/bin/soffice", "/Applications/LibreOffice.app/Contents/MacOS/soffice"):
        if os.path.exists(p):
            return p
    return None


def _convert_soffice(src, dst):
    exe = _soffice_path()
    if not exe:
        return False
    outdir = str(Path(dst).parent)
    r = subprocess.run([exe, "--headless", "--convert-to", "pdf", "--outdir", outdir, str(src)],
                       capture_output=True, timeout=180)
    if r.returncode != 0:
        return False
    # soffice 输出名 = 源文件名换后缀
    produced = Path(outdir) / (Path(src).stem + ".pdf")
    if produced.exists() and produced.resolve() != Path(dst).resolve():
        os.replace(produced, dst)
    return Path(dst).exists()


def convert(src, dst=None):
    """转 PDF。dst 省略时同目录同名 .pdf。返回输出路径；失败抛 RuntimeError。"""
    src = Path(src)
    if not src.exists():
        raise FileNotFoundError(src)
    dst = Path(dst) if dst else src.with_suffix(".pdf")
    dst.parent.mkdir(parents=True, exist_ok=True)

    errors = []
    if _word_com_available():
        try:
            if _convert_word(src, dst):
                return dst
        except Exception as e:
            errors.append(f"Word COM: {str(e)[:80]}")
    else:
        errors.append("Word COM 不可用（未装 pywin32 或非 Windows）")

    try:
        if _convert_soffice(src, dst):
            return dst
    except Exception as e:
        errors.append(f"LibreOffice: {str(e)[:80]}")
    else:
        if not _soffice_path():
            errors.append("LibreOffice 未安装")

    raise RuntimeError("转 PDF 失败｜" + "；".join(errors))


def available():
    """当前能用的转换器清单（给 env_doctor 用）。"""
    out = []
    if _word_com_available():
        out.append("Word COM")
    if _soffice_path():
        out.append("LibreOffice")
    return out


if __name__ == "__main__":
    if any(a in ("-h", "--help") for a in sys.argv[1:]):   # 2026-12-02：避免把 --help 当文件名
        print(__doc__ or "用法: python tools/docx2pdf.py <file.docx> [out.pdf]")
        print("可用转换器:", available() or "无")
        sys.exit(0)
    if len(sys.argv) < 2:
        print("用法: python tools/docx2pdf.py <file.docx> [out.pdf]")
        print("可用转换器:", available() or "无")
        sys.exit(1)
    print(convert(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
