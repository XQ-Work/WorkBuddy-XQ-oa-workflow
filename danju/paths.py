# -*- coding: utf-8 -*-
"""统一路径常量（单据类自动化 v4 重构版）。

说明：本模块为"开发沙盒 + 运行时指向单据类"模式。所有路径集中在此，
脚本内不再散写绝对路径。目标采用 10 档分层结构。
"""
import os

# ============ 根目录 ============
# 数据根解析优先级：环境变量 DJ_BASE > 主套件 config.json 的 danju_base
# （相对路径按 data_root 解析）> 本文件所在目录（默认，整体搬家无需改代码）。
# 2026-09 并入 oa-automation 主包：内部逻辑不变，仅新增套件级挂钩。
BASE = os.environ.get("DJ_BASE")
if not BASE:
    try:
        import json
        _suite_cfg = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  os.pardir, "config.json")
        if os.path.exists(_suite_cfg):
            with open(_suite_cfg, encoding="utf-8") as _f:
                _cfg = json.load(_f)
            _b = _cfg.get("danju_base")
            if _b:
                BASE = _b if os.path.isabs(_b) else os.path.join(_cfg.get("data_root", ""), _b)
            else:
                BASE = None
    except Exception:
        BASE = None
BASE = BASE or os.path.dirname(os.path.abspath(__file__))

# ============ 10_输入（待处理单据直接丢根目录，程序自动分拣归位）============
INPUT_DIR     = os.path.join(BASE, "10_输入")
SCAN_DIR      = os.path.join(BASE, "10_输入", "入库单扫描件")
INVOICE_IN_DIR = os.path.join(BASE, "10_输入", "发票")
PURCHASE_IN_DIR = os.path.join(BASE, "10_输入", "申购单")
APPROVAL_IN_DIR = os.path.join(BASE, "10_输入", "事项审批")

# ============ 20_输出（脚本生成成品，待打印）============
OUTPUT_DIR    = os.path.join(BASE, "20_输出")
LEDGER_DIR    = os.path.join(OUTPUT_DIR, "台账")
ACCEPT_DIR    = os.path.join(OUTPUT_DIR, "验收单")   # docx 与 pdf 成品
PAY_DIR       = os.path.join(OUTPUT_DIR, "付款单")   # xlsx 与 pdf 成品
INVOICE_OUT_DIR = os.path.join(OUTPUT_DIR, "发票")   # 发票归档副本

# ============ 30_待打印 / 40_归档 ============
PRINT_DIR    = os.path.join(BASE, "30_待打印")
ARCHIVE_DIR  = os.path.join(BASE, "40_归档")

# ============ 50_模板（只读）============
TEMPLATE_DIR   = os.path.join(BASE, "50_模板")
TEMPLATE_XLS   = os.path.join(TEMPLATE_DIR, "采购物资台帐.xls")
TEMPLATE_DOCX  = os.path.join(TEMPLATE_DIR, "验收单模板.docx")
TEMPLATE_PAY_XLSX = os.path.join(TEMPLATE_DIR, "付款单模板.xlsx")
DATABASE_XLSX  = os.path.join(TEMPLATE_DIR, "付款单数据库.xlsx")

# ============ 60_数据（数据库）============
DATA_DIR = os.path.join(BASE, "60_数据")
DB_PATH  = os.path.join(DATA_DIR, "单据.db")

# ============ 70_日志 ============
LOG_DIR = os.path.join(BASE, "70_日志")

# ============ OCR 等外部依赖 ============
WORK_DIR   = os.path.join(BASE, "90_临时")
# 识别结果缓存：每张扫描件对应 "<图片MD5>.txt"，人工校对后的行式明细优先于自动识别
OCR_CACHE_DIR = os.path.join(WORK_DIR, "ocr_cache")
# 本地 OCR 脚本（Windows 内置 OCR 引擎，zh-Hans-CN）
OCR_SCRIPT = os.path.join(BASE, "80_工具", "ocr_local.ps1")


# ============ 套件适配（2026-11-18）============
# 单据线并入套件后目录改名了：10_输入→10_投料\单据扫描、20_输出→50_记录\生成暂存\单据、
# 30_待打印→30_打印、50_模板→60_系统\模板、60_数据→50_记录\数据库。
# 上方注释一直说"本文件有一张 _MAP 做重映射"，实际从未落地——于是 base_dir 指向工作区根，
# 库和输入目录全指向不存在的路径（表现为 no such table: receipts）。
# 这里按套件的显式落点覆盖，单据线内部逻辑一行不动。
_SUITE = None
try:
    import sys as _sys
    from pathlib import Path as _Path
    _src = str(_Path(__file__).resolve().parents[1])      # src/
    if _src not in _sys.path:
        _sys.path.insert(0, _src)
    from oa_common import paths as _suite                 # noqa: E402
    _SUITE = _suite
except Exception:                                          # 独立跑（无套件）时退回原逻辑
    _SUITE = None

if _SUITE is not None:
    from pathlib import Path as _P

    INPUT_DIR = str(_SUITE.INBOX)                          # 10_投料
    SCAN_DIR = str(_SUITE.DANJU_SCAN)                      # 10_投料\单据扫描
    INVOICE_IN_DIR = str(_P(_SUITE.DANJU_SCAN).parent / "发票")
    OUTPUT_DIR = str(_SUITE.DANJU_OUT)                     # 50_记录\生成暂存\单据
    ACCEPT_DIR = str(_P(_SUITE.DANJU_OUT) / "验收单")
    PAY_DIR = str(_P(_SUITE.DANJU_OUT) / "付款单")
    INVOICE_OUT_DIR = str(_P(_SUITE.DANJU_OUT) / "发票")
    PRINT_DIR = str(_SUITE.DANJU_PRINT)                    # 30_打印
    ARCHIVE_DIR = str(_SUITE.ARCHIVE_ROOT)                 # 40_归档
    DATA_DIR = str(_P(_SUITE.DANJU_DB).parent)             # 50_记录\数据库
    DB_PATH = str(_SUITE.DANJU_DB)
    TEMPLATE_DIR = str(_P(getattr(_SUITE, "DATA", _P(_SUITE.ROOT))) / "60_系统" / "模板" / "03_单据类")
    # 模板文件名常量在上面已按旧目录算好，这里一并重算，否则仍指向 工作区根\50_模板
    TEMPLATE_XLS = str(_P(TEMPLATE_DIR) / "采购物资台帐.xls")
    TEMPLATE_DOCX = str(_P(TEMPLATE_DIR) / "验收单模板.docx")
    TEMPLATE_PAY_XLSX = str(_P(TEMPLATE_DIR) / "付款单模板.xlsx")
    DATABASE_XLSX = str(_P(TEMPLATE_DIR) / "付款单数据库.xlsx")
    LOG_DIR = str(_P(getattr(_SUITE, "STATE", _P(_SUITE.ROOT))) / "logs")
    # OCR 脚本一直留在 src\danju\80_工具\，不在工作区根的 80_工具。
    # 漏了这条，PowerShell 找不到脚本、以异常码退出，表现为「OCR 未能提取有效数据」
    # （2026-11-21 实测：raw rc=4294770688，脚本从未被执行）。
    OCR_SCRIPT = str(_P(__file__).resolve().parent / "80_工具" / "ocr_local.ps1")


def ensure_dirs():
    """创建所有需要存在的目录（幂等）。"""
    for d in [SCAN_DIR, INVOICE_IN_DIR, PURCHASE_IN_DIR, APPROVAL_IN_DIR,
              LEDGER_DIR, ACCEPT_DIR, PAY_DIR, INVOICE_OUT_DIR,
              PRINT_DIR, ARCHIVE_DIR, TEMPLATE_DIR, DATA_DIR, LOG_DIR]:
        os.makedirs(d, exist_ok=True)


def ledger_path(year=2026):
    """采购台账（按年）。"""
    return os.path.join(LEDGER_DIR, "采购台账_%d.xls" % year)


def payment_ledger_path(year=2026):
    """付款台账（按年）。"""
    return os.path.join(LEDGER_DIR, "付款台账_%d.xls" % year)
# ── 归位（2026-11-08，用户确认）：单据线不再独立一套目录，全部落到统一骨架下
# 只重定向指针，生成逻辑一行不动；第 2 步再把"生成即定位"做实。
import json as _json2
import os as _os2

_SUITE = None
try:
    with open(_os2.path.join(_os2.path.dirname(_os2.path.abspath(__file__)),
                             "..", "config.json"), encoding="utf-8") as _f2:
        _SUITE = _json2.load(_f2).get("data_root")
except Exception:
    _SUITE = None

if _SUITE:
    _MAP = {
        _os2.path.join(BASE, "10_输入"): _os2.path.join(_SUITE, "10_投料", "单据扫描"),
        _os2.path.join(BASE, "20_输出"): _os2.path.join(_SUITE, "50_记录", "生成暂存", "单据"),
        _os2.path.join(BASE, "30_待打印"): _os2.path.join(_SUITE, "30_打印"),
        _os2.path.join(BASE, "40_归档"): _os2.path.join(_SUITE, "50_记录", "生成暂存", "单据", "_历史"),
        _os2.path.join(BASE, "60_数据"): _os2.path.join(_SUITE, "50_记录", "数据库"),
        _os2.path.join(BASE, "记录"): _os2.path.join(_SUITE, "50_记录"),
    }
    for _k, _v in list(globals().items()):
        if not isinstance(_v, str):
            continue
        for _old, _new in _MAP.items():
            if _v.startswith(_old):
                globals()[_k] = _v.replace(_old, _new, 1)
                break
