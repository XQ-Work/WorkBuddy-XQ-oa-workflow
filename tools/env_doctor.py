# -*- coding: utf-8 -*-
"""环境自检（迁移第5步跑它；--fix 可重建 junction）。

检查项：Python 依赖 / config 可解析 / 路径常量存在 / 三个功能 junction /
        OA 凭据在凭据管理器 / Edge 浏览器 / Word+Excel COM（交付转换用）。
用法：python tools/env_doctor.py [--fix]
退出码 0=全绿 1=有红项（会逐条给出补救命令）。
"""
import argparse
import json
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
ok_n = red_n = yellow_n = 0
FIXES = []


def report(state, name, hint=""):
    global ok_n, red_n, yellow_n
    {"ok": (setattr, None)}
    mark = {"ok": "[绿]", "red": "[红]", "yellow": "[黄]"}[state]
    if state == "ok":
        ok_n += 1
    elif state == "red":
        red_n += 1
    else:
        yellow_n += 1
    print(f"{mark} {name}" + (f"   → {hint}" if hint and state != "ok" else ""))


def check_imports():
    mods = [("openpyxl", "openpyxl"), ("playwright", "playwright"), ("keyring", "keyring"),
            ("fitz/pymupdf", "pymupdf"), ("docx", "docx"), ("win32com", "win32com.client"),
            ("pdfplumber", "pdfplumber"), ("lxml", "lxml.etree"), ("xlrd", "xlrd"),
            ("xlwt", "xlwt"), ("pandas", "pandas"),
            ("rapidocr-onnxruntime", "rapidocr_onnxruntime")]
    for name, mod in mods:
        try:
            __import__(mod)
            report("ok", f"依赖 {name}")
        except Exception:
            report("red", f"依赖 {name}", f"pip install -r {BASE/'requirements.txt'}")


def check_paths():
    try:
        from oa_common import paths
    except Exception as e:
        report("red", "config.json 解析", f"检查 {BASE/'config.json'}：{e}")
        return
    miss = [k for k in ["DB", "DOCS_DB", "LEDGER_OA", "LEDGER_SG", "LEDGER_SUPPLIER",
                        "LEDGER_CONTRACT", "LEDGER_PAY", "RECEIPT_DIR", "DANJU_BASE",
                        "INBOX", "TPL", "ARCHIVE", "DELIVER", "PROFILE", "BOARD"]
            if not getattr(paths, k, Path("x")).exists()]
    if miss:
        report("yellow", "数据路径齐备", f"缺失(用到会自动建): {miss}")
    else:
        report("ok", "数据路径齐备（data_root=" + str(paths.DATA) + "）")
    return paths


def check_junctions(paths):
    # 2026-12-03：原来检查的是 工作流根\80_工具、\50_模板 两个 junction —— 那是迁移前
    # 的目录结构，迁移后 danju 在 src\danju 下，代码全部走绝对路径
    # （intake_all / payment_pipeline / receipt_parse / gen_bijia 都直接用 src\danju\...），
    # 这两个链接已无人依赖。改为直接校验真实路径是否存在。
    links = {
        paths.ROOT / "danju" / "80_工具": (paths.ROOT / "danju" / "80_工具", "ocr_local.ps1"),
        paths.DATA / "60_系统/模板/03_单据类": (paths.DATA / "60_系统/模板/03_单据类", "付款单模板.xlsx"),
    }
    for link, (target, probe) in links.items():
        if (link / probe).exists():
            report("ok", f"工具/模板目录 {link} → {probe}")
        else:
            report("red", f"工具/模板目录缺失: {link}", "检查迁移是否完整")
            FIXES.append((str(link), str(target)))

    # 40_归档 → 归档真实目录（不自动修：目标路径不在配置里，猜错会覆盖数据）
    import os
    link40 = Path(paths.DATA) / "40_归档"
    if not link40.exists():
        report("red", "40_归档 缺失", "mklink /J \"<项目>\\40_归档\" \"<归档真实目录>\"")
    elif os.path.isjunction(link40):
        tgt = os.readlink(link40)
        tgt_clean = tgt.replace("\\\\?\\", "")
        ok = Path(tgt_clean).is_dir()
        if not ok:
            report("red", f"40_归档 junction → {tgt_clean}", "目标不可达：检查磁盘或重建 junction")
            return
        want = getattr(paths, "ARCHIVE_REAL", None)
        if want:
            same = os.path.normcase(str(want).rstrip("\\/")) == os.path.normcase(tgt_clean.rstrip("\\/"))
            report("ok" if same else "yellow",
                   f"40_归档 → {tgt_clean}",
                   "" if same else f"config.archive_real 写的是 {want}，两处不一致（归档可能写到旧盘）")
        else:
            report("ok", f"40_归档 junction → {tgt_clean}",
                   "config.json 未设 archive_real，无法校验指向")
    else:
        report("red", "40_归档 不是 junction（是普通目录）",
               "归档会写进项目盘、与真实档分叉；确认后 mklink /J 重建")


def check_auth():
    try:
        import keyring
        from oa_common import auth
        acc = auth._load_cfg().get("account")
        if not acc:
            report("yellow", "OA 凭据(凭据管理器)",
                   "无已存账号：首次发草稿(fill_*)会弹窗要求输入一次账号密码，之后自动保存")
        elif keyring.get_password(auth.SERVICE, acc):
            report("ok", f"OA 凭据已存（账号 {acc}）")
        else:
            report("yellow", "OA 凭据(有账号无密码)", "下次运行 fill_* 弹窗补一次密码即可")
    except Exception as e:
        report("red", "OA 凭据读取", str(e)[:60])


def check_office_edge():
    try:
        import win32com.client  # noqa
        win32com.client.Dispatch("Word.Application").Quit()
        win32com.client.Dispatch("Excel.Application").Quit()
        report("ok", "Word/Excel COM（交付PDF转换）")
    except Exception as e:
        report("red", "Word/Excel COM", "需装桌面版 Office：" + str(e)[:60])
    edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    edge2 = Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")
    report("ok" if (edge.exists() or edge2.exists()) else "red", "Edge 浏览器", "安装 Microsoft Edge")


def check_ocr():
    """OCR 引擎：rapidocr 为主（表格能按行输出），系统 OCR 兜底（按列输出，表格还原不了）。

    2026-11-19 换主线：报价单/入库单这类表格件，系统 OCR 按列吐字，没法按行配对；
    rapidocr 直接给出「合计金额：9554.00元」这种整行，才是能用的。
    """
    ok = False
    try:
        __import__("rapidocr_onnxruntime")
        report("ok", "OCR rapidocr（表格按行输出）")
        ok = True
    except Exception:
        report("yellow", "OCR rapidocr",
               "pip install --index-url https://pypi.org/simple rapidocr-onnxruntime")
    ps = ("[void][Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]; "
          "[void][Windows.Media.Ocr.OcrEngine,Windows.Media,ContentType=WindowsRuntime]; "
          "$l=[Windows.Globalization.Language]::new('zh-Hans-CN'); "
          "[bool]([Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($l))")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=30,
                           encoding="utf-8", errors="replace")
        has = "True" in (r.stdout or "")
    except Exception:
        has = False
    if has:
        report("ok", "系统 OCR（兜底，按列输出）")
    elif not ok:
        report("red", "OCR 全无", "扫描件将无法取数：先装 rapidocr")


def check_convert():
    """DOCX→PDF 的转换器：至少有一个才算出得了打印件。"""
    try:
        from tools import docx2pdf
        a = docx2pdf.available()
    except Exception as e:
        report("red", "转换器 检测失败", str(e)[:60])
        return
    if a:
        report("ok", f"转换器 {'/'.join(a)}")
    else:
        report("red", "转换器 无",
               "装 Office（Word）或 LibreOffice，二选一即可；验收单/付款单都靠它出 PDF")


def do_fix():
    for link, target in FIXES:
        subprocess.run(["powershell", "-NoProfile", "-Command",
                        f"if(Test-Path '{link}'){{ }}else{{New-Item -ItemType Junction -Path '{link}' -Target '{target}' | Out-Null}}"])
        print("重建 junction:", link, "->", target)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fix", action="store_true")
    a = ap.parse_args()
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print("=== OA 自动化环境自检 ===")
    check_imports()
    paths = check_paths()
    if paths:
        check_junctions(paths)
    check_auth()
    check_office_edge()
    check_ocr()
    check_convert()
    print(f"\n绿 {ok_n} ｜ 黄 {yellow_n} ｜ 红 {red_n}")
    if a.fix and FIXES:
        do_fix()
    sys.exit(1 if red_n else 0)


if __name__ == "__main__":
    main()
