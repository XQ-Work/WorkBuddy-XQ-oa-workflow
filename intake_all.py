# -*- coding: utf-8 -*-
"""收件导流器（intake dispatcher）——立即归档、攒批发草稿。

用法：
  python intake_all.py scan            只预报：每个收件文件会被路由到哪，不动文件
  python intake_all.py run             收料：识别→归档进项目夹→需要发草稿的入队（不开浏览器）
  python intake_all.py flush [--only m05,m06]   批量发草稿：按队列依次跑 fill_*（开浏览器）
  python intake_all.py status          队列/收件箱/异常 三态一览

投递约定：{data_root}/输入 是唯一投料口（平铺，不建子文件夹）。
  首选命名 材料名（事项名）.pdf（可选带金额）——按词表精确路由，见 ROUTES；
  未按规范命名的按文件名特征兜底分流（dzfp_/入库单/申购单_→单据类；回单/流水→M07），见 TYPE_ROUTES。
  例：合同（滤布采购）.pdf   申购单（PE配件-金额：999.91）.pdf   dzfp_2642….pdf
两者都认不出的 → 移入 11_待确认\未识别 等人工。run 永不打开浏览器；
发草稿只在 flush 时按队列串行执行，失败项留在队列可重试。
"""
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import pathlib
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
from oa_common import paths, archive, projcode, queue_db as qdb, labels  # noqa: E402
from oa_common.pyexe import py_exe as _py_exe  # noqa: E402  (2026-12-02 P2-01)

REVIEW_DIR = paths.ENTRY                  # 11_待确认（入口段人工区，与投料口物理分开）
EXCEPT_DIR = REVIEW_DIR / "收件异常"
DUP_DIR = REVIEW_DIR / "内容幂等"
PENDING_DIR = REVIEW_DIR / "未识别"        # 2026-11-17 原名「待确认」，改名为避免与上级同名
QDB = paths.QUEUE_DB          # 独立队列库；selftest 时指向临时库
QUEUE_F = paths.STATE / "intake_queue.json"   # 旧 json（仅迁移期兼容读）
DONE_F = paths.STATE / "intake_done.json"
LOG_F = paths.STATE / "intake_log.jsonl"
RECV_DIR = paths.RECEIPT_DIR
DANJU_IN = paths.DANJU_SCAN
SUPPLIER_DIR = paths.SUPPLIER            # 50_记录\供应商档案：证照按供应商归集
IMG_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
OCR_PS = BASE / "danju" / "80_工具" / "ocr_local.ps1"
LEDGER_CONTRACT = paths.LEDGER_CONTRACT
LEDGER_PAY = paths.LEDGER_PAY

# 材料名(别名) -> (规范名, 归档阶段子夹, 后续动作)
# 子夹名 = 03_归档规则 六节「项目夹结构」的新九类（01_申购单 … 09_银行回单）＋ 其他\
# 动作: archive=纯归档 | m02/m05/m06=解析+排队发草稿 | m07=转回单夹 | danju=转单据类
ROUTES = [
    (["申购单", "请购单"],              "申购单",       "01_申购单",       "m02"),
    (["事项审批"],                      "事项审批",     "02_事项审批",     "archive"),
    (["比质比价报告", "比质比价报告单", "比价报告"], "比质比价报告", "03_比质比价", "archive"),
    (["供应商报价单及资质", "报价单及资质", "报价单", "供应商资质"],       "报价单及资质", "04_报价资质", "archive"),
    (["合同会签", "流程会签"],           "合同会签",     "05_合同会签",     "archive"),
    (["合同", "采购合同", "服务合同"],   "合同",         "06_采购合同",     "m05"),
    (["发票", "电子发票"],               "发票",         "07_付款",         "m06"),
    (["付款申请"],                       "付款申请",     "07_付款",         "archive"),
    (["付款单"],                         "付款单",       "07_付款",         "archive"),
    (["付款单、发票", "付款单及发票"],     "付款单",       "07_付款",         "archive"),
    (["其他"],                         "其他",         "其他",           "archive"),
    (["验收资料", "验收单"],             "验收资料",     "08_验收资料",     "accept"),
    (["现场照片"],                       "现场照片",     "08_验收资料",     "archive"),
    (["回单", "转账回单", "银行回单"],   "回单",         None,              "m07"),
    (["入库单", "入库单扫描件"],         "入库单",       None,              "danju"),
]
_ALIAS = {a: (canon, stage, act) for aliases, canon, stage, act in ROUTES for a in aliases}

# ── 锚点（用户确认 2026-11-17）：这三类**打印件**本身就是「该 OA 环节已完成」的证据。
# 见到它，就把同项目的同类排队动作降级为纯归档——避免给已经办完的事再发一份草稿。
# 中途接手的项目尤其需要：申购单、采购合同、发票都可能是历史件，不是待办件。
ANCHOR_DONE = {
    "事项审批": "m02",
    "合同会签": "m05",
    "付款申请": "m06",
}
ACT_ANCHOR = {v: k for k, v in ANCHOR_DONE.items()}      # m02 -> 事项审批
ANCHOR_STAGE = {"事项审批": "02_事项审批",
                "合同会签": "05_合同会签",
                "付款申请": "07_付款"}

# 文件名声明「签字」的标记（用户确认 2026-11-17）：带标记的入库单是已签字的原始凭证，
# 单据线（从入库单生成验收单/付款单）就不用再跑一遍。判文件名、不猜内容。
SIGNED_MARK = re.compile(r"已签字|签字|签章|签批|已签")

# 未按「材料名（事项名）」命名时的类型兜底分流（平铺投料口，按名字特征直达流水线进料口）
TYPE_ROUTES = [
    (re.compile(r"^dzfp_|数电票|电子发票|发票_\d|^增值税.*发票", re.I), "danju", "单据类·发票记账"),
    (re.compile(r"^入库单", re.I), "danju", "单据类·入库(自动分拣)"),
    (re.compile(r"^(申购单|事项审批)_", re.I), "danju", "单据类·配套单据"),
    (re.compile(r"回单|交易流水|银行流水", re.I), "recv", "M07·回单扫描"),
    # 2026-11-17 移除 申购/需求 xlsx → m01in：需求表改走 oa.py demand（11_待确认\需求），
    # 投料口不再接收立项输入。生成件也已在 D2=B 后直落项目夹。
]

NAME_RE = re.compile(r"^(?P<mat>.+?)[（(](?P<inner>[^（）()]+)[)）]\s*$")
# 签字标记排在金额后（2026-11-25 定），解析要允许尾部带「已签字/已用印/已签章」
AMT_RE = re.compile(r"[-_\s]*金额[:：]\s*([\d.]+)(?:\s*(?:已签字|已用印|已签章))?\s*$")
# 入库单号：CGSH + 12 位数字（如 CGSH202611200003）。2026-12-01 用于无项目名单据的认领。
_RECEIPT_NO = re.compile(r"CGSH\d{10,14}")


def _signed_flag(f):
    """签字件判定：文件名带标记，或本身是扫描件（2026-12-01）。

    入口来的扫描件名字常不带「签字」（20261125021/022/023 三份就是这样），
    只按文件名判会把签字件命名成未签字，连带 m02 的发文硬约束也判错。
    判据统一在 `oa_common/pdfscan.looks_signed()`。
    """
    if "签字" in f.stem:
        return True
    if f.suffix.lower() != ".pdf":
        return False
    try:
        from oa_common import pdfscan
        return pdfscan.looks_signed(f)
    except Exception:
        return False


def _signed_sg_in(code):
    """项目 `01_申购单` 里的签字版 PDF（空 = 没收到签字件）。

    m02 发草稿的硬约束（用户确认 2026-12-01）：没有这张就不建草稿。
    判据：文件名带「签字/签章/签批/已签」**或无文字层（扫描件）**——2026-12-01 修：
    只认文件名会把 20261125021/022/023 三份签字扫描件判成未签字（它们名字里没标记）。
    """
    code = str(code or "").strip()
    if not code:
        return []
    from oa_common import pdfscan
    for root in (Path(paths.ARCHIVE), Path(paths.ARCHIVE_ROOT)):
        if not root.is_dir():
            continue
        for p in root.rglob(f"{code}-*"):
            d = p / "01_申购单"
            if not d.is_dir():
                continue
            hits = [f for f in sorted(d.glob("*.pdf")) if pdfscan.looks_signed(f)]
            if hits:
                return hits
    return []


def utf8_console():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if __import__("os").name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        except Exception:
            pass


def now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _pdf_head_text(f, min_chars=40):
    """PDF 首页文本；文字层不足（扫描件）则渲染首页走本地 OCR。

    返回 (文本, 方式)。方式取值「文字层 / OCR / 空」。
    """
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    try:
        with fitz.open(str(f.resolve())) as d:
            t = (d[0].get_text() or "").strip()
            if len(t) >= min_chars:
                return t[:600], "文字层"
            tmp = paths.STATE / "ocr_tmp_intake"
            tmp.mkdir(parents=True, exist_ok=True)
            png = tmp / (re.sub(r"[^\w]", "_", f.stem)[:40] + "_p1.png")
            d[0].get_pixmap(dpi=200).save(str(png))
    except Exception:
        return "", "空"
    body = _ocr_text(png)
    try:
        png.unlink()
    except OSError:
        pass
    return body[:800], ("OCR" if body else "空")


def content_route(f):
    """PDF 内容兜底：先读文字层，扫描件渲染首页 OCR 再判。"""
    if f.suffix.lower() != ".pdf":
        return None
    head, how = _pdf_head_text(f)
    if not head:
        return None
    if "入库单" in head or "采购入库" in head:
        return ("danju", f"单据类·入库({how})")
    if "发票号码" in head or "电子发票" in head or "价税合计" in head:
        return ("danju", f"单据类·发票记账({how})")
    if "回单" in head or "交易流水" in head:
        return ("recv", f"M07·回单扫描({how})")
    if "付款人名称" in head and "收款人名称" in head:
        return ("recv", f"回单·转账要素({how})")
    if "采购合同" in head or "服务合同" in head or "甲乙双方" in head:
        # 认得出是合同，但缺事项名：给明确提示，不猜项目
        return ("?", f"疑似合同({how})，缺「材料名（事项名）」——请改名为 采购合同（事项名）.pdf 再投")
    return None


# 下载/导出常见前缀与副本尾缀（A1 2026-11-10）：投料前先剥掉，再判类型
_PREFIX_RES = [
    re.compile(r"^\d{4}-\d{1,2}-\d{1,2}\s+[\d.]{3,6}\s+"),   # 2026-09-15 09.26 付款单（…）.pdf
    re.compile(r"^\d{8}\s*[-_]\s*"),                          # 20261009-申购单.xlsx
    re.compile(r"^\d{8}(?=[\u4e00-\u9fa5（(])"),              # 20261109发票（…）.pdf（无分隔的导出前缀）
    # 阶段序号前缀：把归档命名（`01 申购单（…）`）直接拿来投料，词表查不到（2026-12-07）
    re.compile(r"^\d{1,2}[_\s.、]+(?=[\u4e00-\u9fa5（(])"),  # 01 申购单 / 01.事项审批（…）
]
_TAIL_COPY_RE = re.compile(r"\s*[（(]\d{1,2}[)）]\s*$")        # 尾部 (1) / （2）

# canon 与规范材料名不一致的，落盘时换成规范名（只影响归档类，不动 danju/recv）
LAND_NAME = {"比质比价报告": "比质比价报告单", "报价单及资质": "供应商报价单及资质"}

# 证照类（用户确认 2026-11-11）：按供应商归集到 50_记录\供应商档案\<公司全称>\，不建项目夹、不进队列
CERT_WORDS = ("营业执照", "法人身份证", "身份证", "信用中国", "企业信用信息公示",
              "政府采购网", "开户许可证", "资质证书")


def clean_stem(stem):
    """剥掉下载时间前缀与副本尾缀。只认这几种固定模式，不碰合同编号之类。"""
    s = (stem or "").strip()
    for rx in _PREFIX_RES:
        s = rx.sub("", s, count=1)
    s = _TAIL_COPY_RE.sub("", s)
    return s.strip()


# 落盘带金额后缀的类型（用户确认 2026-11-18：发票、付款单带；其余不带）
AMT_SUFFIX = ("发票", "付款单")


def dest_name(f, canon, act, amt=None, matter=None):
    """落盘文件名（2026-11-23 统一为归档规范：`01 申购单（X 已签字）金额：1937.pdf`）。

    · 归档类（m02/m05/accept/archive）→ 阶段序号 + 类型 + 事项 + 签字/用印标记 + 金额
    · 单据/回单类（danju/m07）→ 原名，交给下游流水线改名
    · 规范正文见 docs\facts\08_命名规范总表.md 第 363 行「序号按 9 类」
    """
    if act in ("m07", "danju"):
        return f.name
    if f.suffix.lower() in (".doc", ".docx", ".xls", ".xlsx"):
        # Word/Excel 是可编辑原件，不是归档定稿（03_归档规则：进 其他\），不编号
        return clean_stem(f.stem) + f.suffix
    inner = (matter or "").strip()
    if not inner:
        m = re.search(r"[（(]([^（）()]+)[）)]\s*$", clean_stem(f.stem))
        inner = m.group(1) if m else ""
    inner = re.sub(r"\s*(已签字|已用印|签字|盖章)\s*$", "", inner).strip()
    try:
        from oa_common import naming_std as _ns
        return _ns.archive_name(
            canon, inner, amt, f.suffix.lstrip("."),
            signed=_signed_flag(f), stamped=("用印" in f.stem))
    except Exception:
        return f.name


def _try_bijia(proj):
    """报价单到位 + 事项审批已保存 → 自动生成比质比价报告单（用户确认 2026-11-18）。

    事项审批**不必已归档**：表单保存完拿到 requestid 就算，实操中比价往往赶在归档前做。
    03 夹已有件则跳过，不覆盖人改过的。
    """
    d3 = Path(proj) / "03_比质比价"
    if d3.is_dir() and any(d3.iterdir()):
        return
    code = Path(proj).name.split("-")[0]
    has_appr = False
    d2 = Path(proj) / "02_事项审批"
    if d2.is_dir() and any(d2.iterdir()):
        has_appr = True
    if not has_appr:
        from oa_common import queue_db as _qdb
        has_appr = any(
            str(t.get("code") or "") == code and (t.get("payload") or {}).get("requestid")
            for t in _qdb.list_tasks(kind="m02", limit=2000))
    if not has_appr:
        print("    [比价] 事项审批还没保存，等它到位再生成")
        return
    try:
        from tools.gen_bijia import build
        build(code)
    except Exception as e:
        print(f"    [比价] 生成失败（不影响收料）：{str(e)[:90]}")


def classify(stem):
    """文件名 -> (规范材料名, 事项名, 金额或None, 动作, 阶段夹)；认不出返回 None+原因。"""
    s = clean_stem(stem)
    m0 = NAME_RE.match(s)
    if m0 and re.sub(r"\s+", "", m0.group("mat")) in CERT_WORDS:
        inner = re.sub(r"\s+", "", m0.group("inner"))
        if len(inner) >= 2:
            return ("证照", inner, None, "cert", None), None
    m = NAME_RE.match(s)
    if not m:
        return None, "缺「材料名（事项名）」括号命名"
    mat = re.sub(r"\s+", "", m.group("mat"))
    hit = _ALIAS.get(mat)
    if not hit:
        # 导出件常带 8 位日期前缀（如「20261109发票（X）」）：剥掉再查词表（2026-11-18）
        m2 = re.sub(r"^\d{8}", "", mat)
        if m2 and m2 != mat:
            hit = _ALIAS.get(m2)
            if hit:
                mat = m2
    if not hit:
        return None, f"材料名「{mat}」不在词表"
    canon, stage, act = hit
    inner = m.group("inner").strip()
    amt = None
    am = AMT_RE.search(inner)
    if am:
        amt = float(am.group(1))
        inner = inner[:am.start()]
    matter = re.sub(r"\s+", "", inner).rstrip("·-—")
    # 「扫描件/签字/签章」是来源标记，不属于事项名；不剥会把同一事项切成两个项目夹（2026-11-13）
    stripped = re.sub(r"(扫描件|扫描|已签字|签字|签章|已签)$", "", matter)
    if len(stripped) >= 2:
        matter = stripped
    if len(matter) < 2:
        return None, "括号内事项名过短"
    # 采购合同带用印标记 = 付款侧必传的盖章扫描版。按 9 类规范归 06_采购合同
    # （06 的定稿标志就是「用印合同」；2026-11-17 修：原写 07_付款，与注释「归 05 夹」也不一致）
    if canon == "合同" and re.search(r"已用印|已盖章|用印版", matter):
        matter = re.sub(r"(已用印|已盖章|用印版)", "", matter)
        if not matter:
            return None, "用印合同缺事项名"
        return ("用印合同", matter, amt, "archive", "06_采购合同"), None
    return (canon, matter, amt, act, stage), None


def _ocr_text(f):
    """图片 OCR（复用单据线的本地 Windows OCR 脚本）。失败返回空串，不阻断收料。"""
    if not OCR_PS.exists():
        return ""
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
             "-File", str(OCR_PS), str(f)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
    except Exception:
        return ""
    out = p.stdout or ""
    if "[ERROR]" in out:
        return ""
    return re.sub(r"^-{40,}$", "", out, flags=re.M).strip()


def _ocr_items(f, dpi=200):
    """首页 OCR，带坐标：[(中心x, 中心y, 文本, 高度)]。失败返回 []。

    为什么需要坐标：OCR 出的纯文本顺序不等于阅读顺序，
    「申购说明」的右栏内容可能排到十几行之后（2026-11-20 实测：轴承单排到第 20 行）。
    """
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    png = None
    try:
        with fitz.open(str(Path(f).resolve())) as d:
            if (d[0].get_text() or "").strip():
                return []                      # 有文字层，交给文字层路径
            tmp = paths.STATE / "ocr_tmp_intake"
            tmp.mkdir(parents=True, exist_ok=True)
            png = tmp / (re.sub(r"[^\w]", "_", Path(f).stem)[:40] + "_xy.png")
            d[0].get_pixmap(dpi=dpi).save(str(png))
    except Exception:
        return []
    try:
        from rapidocr_onnxruntime import RapidOCR
        res, _ = RapidOCR()(str(png))
    except Exception:
        return []
    items = []
    for box, txt, _score in (res or []):
        try:
            xs = [pt[0] for pt in box]
            ys = [pt[1] for pt in box]
            items.append((sum(xs) / 4, sum(ys) / 4, txt.strip(), max(ys) - min(ys)))
        except Exception:
            continue
    return items


def sg_route(f):
    """申购单内容兜底：文件名缺事项名时，从「申购说明」栏把项目名读出来。

    2026-11-20 用户提出：签字扫描件名字常是「扫描件001」「IMG_2026」，靠文件名认不出，
    但表里「申购说明」一栏写着项目名，OCR 读得到。

    返回 (canon, matter, amt, act, stage) 或 None。
    """
    if f.suffix.lower() != ".pdf":
        return None
    head, how = _pdf_head_text(f)
    if not head:
        return None
    if "采购申请表" not in head and "申购说明" not in head:
        return None

    # 优先按坐标取「申购说明」右侧同一行的文字（文本顺序不可靠）
    items = _ocr_items(f)
    if items:
        lab = next((it for it in items if "申购说明" in it[2]), None)
        if lab:
            lx, ly, _lt, lh = lab
            right = [it for it in items
                     if abs(it[1] - ly) < max(lh, 18) and it[0] > lx + 10
                     and it[2] and "申购说明" not in it[2]]
            right.sort(key=lambda it: it[0])
            if right:
                cand = "".join(it[2] for it in right).strip(" ：:·-—")
                cand = re.sub(r"\s+", "", cand)
                if 2 <= len(cand) <= 30:
                    amt0 = None
                    m0 = re.search(r"金额[:：]\s*([\d,]+(?:\.\d+)?)", head)
                    if m0:
                        try:
                            amt0 = float(m0.group(1).replace(",", ""))
                        except Exception:
                            pass
                    matter0 = cand
                    try:
                        root0 = Path(paths.ARCHIVE)
                        names0 = [d.name.split("-", 1)[1] for d in root0.iterdir()
                                  if d.is_dir() and "-" in d.name]
                        if matter0 not in names0:
                            c0 = [n for n in names0 if matter0 in n or n in matter0]
                            if len(c0) == 1:
                                matter0 = c0[0]
                    except Exception:
                        pass
                    return ("申购单", matter0, amt0, "copy", "01_申购单")

    lines = [x.strip() for x in head.split("\n") if x.strip()]
    HEADER_WORDS = {"物资名称", "规格型号", "规格型号及技术要求", "单位", "数量", "备注",
                    "序号", "申请人", "库管", "公司领导", "审批", "意见", "申购部门",
                    "申购种类", "申购日期", "预计使用日期", "采购申请表", "综合部",
                    "货物类", "工程类", "服务类"}
    matter = ""
    for i, line in enumerate(lines):
        if "申购说明" in line:
            tail = line.split("申购说明", 1)[-1].strip(" ：:")
            if len(tail) >= 2 and tail not in HEADER_WORDS:
                matter = tail
            else:
                # 说明栏空着时，往下找第一条不是表头的内容
                for nxt in lines[i + 1:i + 6]:
                    if nxt not in HEADER_WORDS and not re.fullmatch(r"[\d.\s%]+", nxt):
                        matter = nxt
                        break
            break
    matter = re.sub(r"\s+", "", matter).strip("·-—:：")
    if len(matter) < 2 or len(matter) > 30:
        return None

    # 物资名常是项目名的一部分（如「轴承」⊂「轴承及润滑脂」）：唯一命中就补全
    try:
        root = Path(paths.ARCHIVE)
        names = [d.name.split("-", 1)[1] for d in root.iterdir()
                 if d.is_dir() and "-" in d.name]
        if matter not in names:
            cands = [n for n in names if matter in n or n in matter]
            if len(cands) == 1:
                matter = cands[0]
    except Exception:
        pass

    amt = None
    m = re.search(r"金额[:：]\s*([\d,]+(?:\.\d+)?)", head)
    if m:
        try:
            amt = float(m.group(1).replace(",", ""))
        except Exception:
            pass
    return ("申购单", matter, amt, "copy", "01_申购单")


def image_route(f):
    """图片三级判定：文件名 -> OCR 内容 -> 判不出。返回 (kind, why) 或 None。

    原设计（参考区 danju/一键生成.py 步骤0）有「扩展名 → 扫描件目录」这一层，
    迁移到总投料口后丢失，图片一律掉异常。此处补回，并把「回单 / 单据类」拆开。
    """
    if f.suffix.lower() not in IMG_EXTS:
        return None
    if re.search(r"回单|流水|交易", f.stem):
        return ("recv", "回单·按文件名")
    body = re.sub(r"\s+", "", _ocr_text(f))
    if not body:
        return None
    if any(k in body for k in ("回单", "记账日期", "会计流水号", "交易流水", "电子回单")):
        return ("recv", "回单·按内容")
    # 微信转来的回单常被裁掉下半截（没有记账日期/流水号），但「付款人名称+收款人名称」
    # 这一对是转账回单独有的（2026-12-07 加，此前这类图掉「未识别」）
    if "付款人名称" in body and "收款人名称" in body:
        return ("recv", "回单·转账要素")
    if "入库单" in body or "采购入库" in body:
        return ("danju", "单据类·入库(图片OCR)")
    if "发票号码" in body or "价税合计" in body:
        return ("danju", "单据类·发票(图片OCR)")
    return None


def _proj_name_of(stem):
    """从「材料名（项目名 已签字）」里取项目名，去掉签字/用印标记。

    图片型单据（扫描件）OCR 只能认出单号和供应商，金额/明细常错；但文件名
    往往已经带了项目名，靠它归位比靠 OCR 金额反查稳得多（2026-11-21）。
    """
    m = re.match(r"^[^（(]+[（(]([^（）()]+)[）)]", stem)
    if not m:
        return ""
    name = re.sub(r"\s*(已签字|已用印|签字|盖章)\s*$", "", m.group(1)).strip()
    return name


def _tidy_dirs(root):
    """删掉投料口里空的事项子目录（保留系统投递口）。只删空目录，有残留不动。"""
    keep = {"单据扫描", "发票", "申购单", "事项审批", "待确认"}
    n = 0

    def _clean(d):
        nonlocal n
        try:
            kids = [x for x in d.iterdir() if x.is_dir()]
        except OSError:
            return
        for k in kids:
            if k.name in keep:
                continue
            _clean(k)
            try:
                if not any(k.iterdir()):
                    k.rmdir()
                    n += 1
            except OSError:
                pass

    try:
        for d in [x for x in root.iterdir() if x.is_dir() and x.name not in keep]:
            _clean(d)
            try:
                if not any(d.iterdir()):
                    d.rmdir()
                    n += 1
            except OSError:
                pass
    except Exception:
        pass
    return n


def _proj_exists(matter):
    """项目夹是否已存在（干跑/真跑都给同一答案）。"""
    try:
        from oa_common import archive
        return archive.project_dir(matter, create=False) is not None
    except Exception:
        return False


def _oa_has_flow(matter, kw="合同会签"):
    """该事项在 OA 里是否已有对应流程（看全量清单缓存，不另开浏览器）。

    半路接手的项目，会签往往已在 OA 走完或在途；此时合同件只归档，
    不再排 m05 草稿，否则就是重复单（用户 2026-11-23 定）。
    """
    try:
        import json
        f = Path(paths.DATA) / "50_记录" / "缓存" / "mine_all.json"
        if not f.exists():
            return False
        data = json.loads(f.read_text(encoding="utf-8"))
        rows = data if isinstance(data, list) else (data.get("rows") or data.get("items") or [])
        key = re.sub(r"\s+", "", matter or "")[:6]
        if not key:
            return False
        for r in rows:
            t = re.sub(r"\s+", "", str(r.get("title") or ""))
            if kw in t and key in t:
                return True
    except Exception:
        pass
    return False


def _dated(root):
    """复核区按日分层：<root>\\YYYYMMDD。"""
    return Path(root) / dt.date.today().strftime("%Y%m%d")


def _type_target(kind):
    if kind == "danju":
        return DANJU_IN
    if kind == "recv":
        return RECV_DIR / "输入"
    raise ValueError("未知分流类型：" + str(kind))


def _log(name, bucket, reason, dest):
    """投料复核留痕：jsonl（机器读）+ 投料复核清单.xlsx（人看，追加一行一件）。失败不拦收料。"""
    try:
        LOG_F.parent.mkdir(parents=True, exist_ok=True)
        with LOG_F.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(ts=now(), file=name, bucket=bucket,
                                     reason=reason, dest=str(dest)), ensure_ascii=False) + "\n")
    except Exception:
        pass
    try:
        from openpyxl import Workbook, load_workbook
        xls = REVIEW_DIR / "投料复核清单.xlsx"
        head = ["时间", "文件名", "类别", "原因", "建议去向", "现状位置"]
        if xls.exists():
            wb = load_workbook(xls)
            ws = wb.active
        else:
            wb = Workbook()
            ws = wb.active
            ws.title = "投料复核"
            ws.append(head)
        if ws.max_row == 1 and not ws.cell(1, 1).value:
            ws.append(head)
        ws.append([now(), name, bucket, reason, "人工判定类型后重新投 10_投料", str(dest)])
        wb.save(xls)
    except Exception:
        pass


def sha256(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def same_content_in(f, root, h16=None, same_name=True):
    """目标夹内找「同内容」的件，返回命中 Path 或 None（2026-11-13，2026-11-17 收紧判据）。

    为什么要这一步：队列键只认进过 queue 的件。历史补录、换机迁移那些从没进过队列的件，
    同内容重投时判不出来，会直接触发 m05/m06 抽取链（复盘 W7/P4 差点给已归档合同再发会签草稿）。

    判据（2026-11-17 用户确认）：**材料名（去括号）+ 内容 SHA** 相同即重复，
    不再要求完整文件名一致——「付款单（X）.pdf」和「付款单（X） - 副本.pdf」算同一件。
    用印版 vs 未盖章材料名相同但 SHA 不同，仍按两件保留（用户确认保留两份）。
    """
    root = Path(root) if root else None
    if not root or not root.is_dir():
        return None
    try:
        size = f.stat().st_size
    except OSError:
        return None
    h = h16 or sha256(f)[:16]
    base = _mat_base(f.name)
    for p in root.rglob("*"):
        if not p.is_file() or p == Path(f):
            continue
        if same_name and _mat_base(p.name) != base:
            continue
        try:
            if p.stat().st_size != size:
                continue
        except OSError:
            continue
        if sha256(p)[:16] == h:
            return p
    return None


def _mat_base(name):
    """材料名（去掉括号里的归属与“- 副本/（1）”这类拷贝痕迹），判重用。"""
    stem = Path(name).stem
    stem = re.sub(r"[（(][^（）()]*[)）]", "", stem)
    stem = re.sub(r"[\s\-_]*(\d+|[一二三四五六七八九十]+)$", "", stem.strip())
    return stem.strip()


def _anchor_done(proj, matter, need, batch_anchors):
    """该项目是否已有「need」这类打印件（本批已见 / 项目夹里已落）。"""
    if (matter, need) in batch_anchors:
        return True
    if proj is None:
        return False
    stage = ANCHOR_STAGE.get(need)
    if not stage:
        return False
    d = Path(proj) / stage
    if not d.is_dir():
        return False
    return any(need in p.stem for p in d.iterdir() if p.is_file())


def load_json(p, default):
    return json.loads(Path(p).read_text(encoding="utf-8")) if Path(p).exists() else default


def save_json(p, obj):
    Path(p).parent.mkdir(parents=True, exist_ok=True)
    Path(p).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")




def _signed_target(f):
    """签字版单据（文件名含「已签字」）直接归到项目 08_验收资料。

    用户 2026-11-21 定：签字版落归档区，生成版留 30_打印；
    归档区只看必须件，生成版有没有都不影响齐套。
    返回 (目标路径, 项目名) 或 None（认不出项目就退回原分流）。
    """
    if "已签字" not in f.stem:
        return None
    root = Path(paths.ARCHIVE)
    if not root.is_dir():
        return None
    # 括号里的项目简称，如 入库单（池体护栏门 已签字）.pdf → 池体护栏门
    m = re.search(r"[（(]([^）)]+?)(?:\s*已签字)?[）)]", f.stem)
    hint = (m.group(1) if m else "").strip()
    for d in sorted(root.iterdir()):
        if not (d.is_dir() and "-" in d.name):
            continue
        short = d.name.split("-", 1)[-1]
        if hint and (hint in short or short in hint):
            tgt = d / "08_验收资料"
            tgt.mkdir(parents=True, exist_ok=True)
            return tgt, short
    return None

def place(src, dst_dir, dst_name):
    """移动+改名（幂等：同哈希目标已存在则只清收件箱原件）。返回最终路径。"""
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / dst_name
    if dst.exists():
        if sha256(src) == sha256(dst):
            src.unlink()
            return dst
        # 同名不同内容：体积大的占主名，小的进「其他」标「生成_」（2026-11-24 用户定）。
        # 以前一律加 _2，结果扫描件成了「_2」、空模板反占主名，谁也分不清哪个是真的。
        other = dst_dir / "其他"
        other.mkdir(exist_ok=True)
        try:
            _new_bigger = src.stat().st_size > dst.stat().st_size
        except OSError:
            _new_bigger = False
        if _new_bigger:
            _old = other / f"生成_{dst.stem}{dst.suffix}"
            _i = 2
            while _old.exists():
                _old = other / f"生成_{dst.stem}_{_i}{dst.suffix}"
                _i += 1
            shutil.move(str(dst), str(_old))
        else:
            _small = other / f"生成_{pathlib.Path(dst_name).stem}{dst.suffix}"
            _i = 2
            while _small.exists():
                _small = other / f"生成_{pathlib.Path(dst_name).stem}_{_i}{dst.suffix}"
                _i += 1
            shutil.move(str(src), str(_small))
            return _small
    shutil.move(str(src), str(dst))
    return dst


def find_ledger_row(ledger, sheet, col, needle):
    from openpyxl import load_workbook
    if not Path(ledger).exists():      # 台账还没建：返回 None，按 parse_failed 处理，不崩
        return None
    try:
        wb = load_workbook(ledger, read_only=True)
    except Exception:
        return None
    ws = wb[sheet]
    for r, row in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
        v = row[col - 1] if len(row) >= col else None
        if v and needle in str(v):
            wb.close()
            return r
    wb.close()
    return None


def run_sub(cmd, cwd=None):
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    out = (p.stdout or "") + (p.stderr or "")
    return p.returncode, out


# ---------------- 各动作的解析链（run 阶段，不开浏览器） ----------------

def _recover_contract(dst):
    """扫描件抽不到要素时，找同项目里的文字版 PDF / Word 原件再抽一次。

    用户确认 2026-11-13：金额**只认文字层或 Word 里的数**，绝不用 OCR 结果——
    OCR 认错一位就是错账，宁可留空等人核。
    返回 (data, 来源文件名) 或 (None, "")。
    """
    p = Path(dst)
    proj = p.parent if re.match(r"^0\d_", p.parent.name) else p.parent
    root = proj.parent if re.match(r"^0\d_", proj.name) else proj
    if not root.is_dir():
        return None, ""
    for f in sorted(root.rglob("采购合同*")):
        if not f.is_file() or f == p or f.suffix.lower() not in (".pdf", ".docx"):
            continue
        if any(k in f.name for k in ("已用印", "盖章")):
            continue                       # 用印版多半就是那张扫描件，跳过
        code, out = run_sub([_py_exe(),
                             str(BASE / "modules/m05_contract/extract_contract.py"),
                             str(f), "--json"])
        for line in out.splitlines():
            if not line.startswith("__JSON__"):
                continue
            try:
                d = json.loads(line[len("__JSON__"):])
            except ValueError:
                continue
            if str(d.get("amount") or "").strip():
                return d, f.name
    return None, ""


def chain_m05(item, dst):
    """合同：抽取要素入 payload（不再写合同台账，2026-11-12 切队列）。"""
    code, out = run_sub([_py_exe(), str(BASE / "modules/m05_contract/extract_contract.py"),
                         str(dst), "--json"])
    data = None
    for line in out.splitlines():
        if line.startswith("__JSON__"):
            try:
                data = json.loads(line[len("__JSON__"):])
            except ValueError:
                data = None
            break
    rec_from = ""
    if not data:
        data, rec_from = _recover_contract(dst)
        if not data:
            item["status"] = "needs_human"
            item["last_err"] = "合同要素未抽取（疑似扫描件，且同项目无文字版/Word 可依）"
            item["extract_log"] = (out.strip().splitlines()[-1] if out.strip() else "")[:120]
            return item
        print(f"    [金额] 扫描件无文字层，改用同项目 {rec_from} 抽取")
    item["payload"] = data
    if rec_from:
        data["recovered_from"] = rec_from
    # 2026-12-02（修 P1-11 的 m05 卡点）：合同抽取器不产出「场景」，而 m05 必须有它
    # 才能查分支映射，原来一律报「场景为空」。这里按事项名推断一次写进 payload；
    # 推不出就留空，由 m05 给出明确的缺项提示（不再指向已退役的合同台账）。
    if not data.get("scene"):
        try:
            from modules.m05_contract import contract_data as _cd
            _sc = _cd.infer_scene(item.get("matter") or "")
            if _sc:
                data["scene"] = _sc
                print(f"    [场景] 按事项名推断 → {_sc}")
        except Exception as e:
            print(f"    [场景] 推断失败（留空，交人工）：{str(e)[:60]}")
    # 抽到的合同金额回填队列列（2026-11-12）：原来只进 payload，
    # queue.amount 仍是文件名里的「金额：」，导致看板「合同金额」空着。
    got = str(data.get("amount") or "").strip()
    if got:
        try:
            item["amount"] = float(got.replace(",", ""))
        except ValueError:
            pass
    item["extract_log"] = (f"乙方 {data.get('party_b') or '?'} 金额 {data.get('amount') or '?'} "
                           f"场景 {data.get('scene') or '?'}"
                           + (f"（金额取自 {rec_from}）" if rec_from else ""))
    if not (data.get("party_b") and data.get("amount")):
        # 有要素没金额：同样先找文字版/Word，别急着交人工
        alt, alt_from = _recover_contract(dst)
        if alt and alt.get("amount"):
            data["amount"] = alt["amount"]
            data["party_b"] = data.get("party_b") or alt.get("party_b") or ""
            data["recovered_from"] = alt_from
            rec_from = alt_from
            try:
                item["amount"] = float(str(alt["amount"]).replace(",", ""))
            except ValueError:
                pass
            item["payload"] = data
            print(f"    [金额] 本合同缺金额，改用同项目 {alt_from} 的金额 {alt['amount']}")
    if not (data.get("party_b") and data.get("amount")):
        item["status"] = "needs_human"
        item["last_err"] = "合同缺乙方或金额"
    else:
        item["status"] = "queued"
    return item


def _pay_lane(proj, amt):
    """付款车道（用户确认 2026-11-18：改按金额，不再看合同件）。

    ≥2000 → A（走 OA 付款申请）；
    <2000 → B（纸质签字、线下付款，不提 OA 流程）；
    金额未知 → A（交给附件预检提示，不擅自降级）。

    为什么不看合同：同一批投料里「采购合同」可能排在发票之后落位，按合同判会把
    ≥2000 的单子误判成 B，`lane_why` 还会写「无合同」（待办 #32、#70）。
    合同件只用于齐套检查，不参与车道判定。
    """
    try:
        v = float(str(amt).replace(",", "")) if amt not in (None, "") else None
    except ValueError:
        v = None
    if v is None:
        return "A", "金额未知，按 A 处理"
    if v >= projcode.BIG_THRESHOLD:
        return "A", f"金额 {v:.2f} ≥ {projcode.BIG_THRESHOLD}"
    return "B", f"金额 {v:.2f} < {projcode.BIG_THRESHOLD}（线下付款）"


def chain_m06(item, dst):
    """发票 + 付款单 → payload（不写台账，2026-11-12 切队列）。

    付款阶段判定（用户 2026-11-12 定）：
      同目录付款单的事由命中「预付款」→ prepay，其余一律 final。
      判不出、扫描件、没有付款单，都走 final，不拦路。
    """
    mdir = BASE / "modules/m06_payment"
    if str(mdir) not in sys.path:
        sys.path.insert(0, str(mdir))
    import parse_invoice as pi
    import parse_note as pn

    inv = pi.parse(dst)
    amt = inv.get("价税合计")
    seller = inv.get("销售方")

    stage, note_subject, note_file = "final", "", ""
    proj = Path(dst).parent
    cands = sorted(proj.glob(f"付款单（{item['matter']}）.pdf")) or sorted(proj.glob("付款单*.pdf"))
    if cands:
        note_file = cands[0].name
        try:
            r = pn.parse(cands[0])
            stage, note_subject = r["stage"], r["subject"]
        except Exception:
            pass                      # 识别失败一律按规范句

    cname = f"{item['matter']}合同"
    if stage == "prepay":
        desc = f"{cname}预付款，按照合同约定支付预付款{amt}元"
    else:
        desc = f"{cname}，已完成入库验收，按照合同约定付款{amt}元"

    item["pay_stage"] = stage
    item["pay_note_subject"] = note_subject
    lane, lane_why = _pay_lane(proj, amt)
    item["payload"] = {
        "invoice_pdf": str(dst),
        "inv_no": inv.get("发票号码") or "",
        "inv_date": inv.get("开票日期") or "",
        "amount": amt,
        "seller": seller or "",
        "desc": desc,
        "pay_stage": stage,
        "pay_note_subject": note_subject,
        "pay_note_file": note_file,
        "lane": lane,
        "lane_why": lane_why,
    }
    parts = [f"发票 {inv.get('发票号码') or '?'} 金额 {amt or '?'} 收款方 {seller or '?'}"]
    parts.append(f"付款单 {note_file or '无'} → {stage}" + (f"（事由 {note_subject}）" if note_subject else ""))
    parts.append(f"{lane} 车道：{lane_why}" + ("（线下付款，不发 OA 草稿）" if lane == "B" else ""))
    item["extract_log"] = "｜".join(parts)
    if not (seller and amt):
        item["status"] = "needs_human"
        item["last_err"] = "发票要素未解析（可能扫描件，需视觉兜底）"
    elif lane == "B":
        item["status"] = "offline"          # 线下付款：留着当回单匹配的锚点，flush 不发
    else:
        item["status"] = "queued"
    return item


def chain_m02(item, dst):
    item["status"] = "needs_agent"   # 申购单要素需视觉识别：intake.py scan -> add -> fill_oa
    item["extract_log"] = "待智能体：python modules/m02_shxiang/intake.py scan"
    try:                             # 文件名带金额则预估金额入主档（金额链起点）
        from oa_common import moneyline
        code, matter = moneyline.code_from_path(dst)
        if code and not item.get("amount"):
            # 签字件按归档规范命名（`申购单（事项）.jpg`）不带金额，回退取主档 est。
            # 否则回执金额空、m02 大额文案也判不出来（2026-11-17）。
            try:
                est = (moneyline.get(code) or {}).get("est_amount")
            except Exception:
                est = None
            if est:
                item["amount"] = float(est)
                item["extract_log"] += f"；金额取主档 est={est}"
        if code and item.get("amount"):
            moneyline.set_amount(code, matter, "est", item["amount"], source=dst.name)
            item["extract_log"] += f"；est={item['amount']} 已入主档 {code}"
    except Exception as e:
        item["extract_log"] += f"；[moneyline] {e}"
    return item


# ---------------- 顶层命令 ----------------

def _index(path, material="", proj=None):
    """投料即建档：正文入全文索引+错投检测（失败不拦收料）；selftest 沙箱不触真索引。"""
    if _SELFTEST:
        return
    try:
        from oa_common import docindex
        code = matter = ""
        if proj is not None:
            _p = projcode.parse(proj.name)
            code, matter = (_p["code"], _p["short"]) if _p else ("", "")
        r = docindex.ingest(path, material=material, code=code, matter=matter)
        if r["status"] == "待视觉":
            print("    [索引] 扫描件已登记元数据，待第二阶段OCR")
        elif r["warn"]:
            print(f"    ⚠ [索引] {r['warn']}")
    except Exception as e:
        print(f"    [索引] 失败(不影响收料): {str(e)[:80]}")


_SELFTEST = False


def _proj_code(proj):
    """项目夹 → 项目编号（供队列记录，dashboard 靠它精确挂靠）。"""
    if proj is None:
        return ""
    p = projcode.parse(proj.name)
    return (p or {}).get("code", "")


def _rel(p):
    try:
        return str(Path(p).relative_to(paths.DATA))
    except Exception:
        return str(p)


def _auto_accept_merge(proj):
    """签字版 入库单/验收单 落位后，重生成 08 验收资料 合并件（用户确认 2026-12-24）。"""
    if proj is None or _SELFTEST:
        return
    try:
        from oa_common import accept_merge
        out = accept_merge.rebuild(proj)
        if out:
            print(f"    [验收资料] 已生成/更新 {out.name}")
    except Exception as e:
        print(f"    [验收资料] 生成失败（不影响收料）：{type(e).__name__}: {str(e)[:80]}")


def write_receipt(rows, moved, bad, batch=""):
    """投料回执（用户确认 2026-11-13）：落 11_待确认\\投料回执_YYYYMMDD-HHMMSS.md。

    一件一行，记「源文件 / 判定 / 事项 / 金额 / 去向或原因」；另起两节：
    需人工处理、配对提醒（有发票无入库单、有入库单无发票）。返回落盘路径。
    """
    ts = dt.datetime.now()
    # 2026-11-20 起落 50_记录\投料回执\<日期>\：回执是记录，不该和「待确认」混在一起
    _rd = Path(paths.DATA) / "50_记录" / "投料回执" / f"{ts:%Y%m%d}"
    _rd.mkdir(parents=True, exist_ok=True)
    out = _rd / f"{ts:%H%M%S}.md"   # 带秒：同分钟两批不互相覆盖
    out.parent.mkdir(parents=True, exist_ok=True)
    dup = [r for r in rows if r["verdict"] == "重复投递"]
    pend = [r for r in rows if r["verdict"] == "未识别"]
    need = [r for r in rows if ("待人工" in r["note"]) or ("失败" in r["note"])]
    n_in = sum(1 for r in rows if r["mat"].startswith("入库单"))
    n_inv = sum(1 for r in rows if r["mat"] == "发票")
    lines = [f"# 投料回执 {ts:%Y-%m-%d %H:%M}" + (f"（批次 {batch}）" if batch else ""), "",
             f"本批 {len(rows)} 件：归位 {moved}、重复 {len(dup)}、未识别 {len(pend)}", "",
             "| 源文件 | 判定 | 事项 | 金额 | 项目 | 去向 / 原因 |", "|---|---|---|---|---|---|"]
    for r in rows:
        where = "｜".join(x for x in (r["dest"], r["note"]) if x)
        lines.append(f"| {r['src']} | {r['verdict']} | {r['matter']} | {r['amount']} | "
                     f"{r.get('proj', '')} | {where} |")
    if need:
        lines += ["", "## 需人工处理"] + [f"- {r['src']}：{r['note']}" for r in need]
    pair = []
    if n_inv and not n_in:
        pair.append(f"本批有发票 {n_inv} 张、无入库单 —— 发票缺配对入库单")
    if n_in and not n_inv:
        pair.append(f"本批有入库单 {n_in} 张、无发票 —— 入库单缺配对发票")
    if pair:
        lines += ["", "## 配对提醒"] + [f"- {x}" for x in pair]
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out


def cmd_scan(inbox, live=False, ledger_mode="real"):
    global _SELFTEST
    _SELFTEST = (ledger_mode == "copy")
    qdb.init(QDB)
    moved, bad = 0, 0
    rows = []          # 本批回执（用户确认 2026-11-13）：一件一行，收尾落 11_待确认
    batch = dt.datetime.now().strftime("B%Y%m%d-%H%M%S")   # 批次号：flush 默认只发本批（复盘 W10）

    # 锚点预扫：整批先看一遍。同批里出现的「事项审批/合同会签/付款申请」打印件，
    # 直接证明对应 OA 环节已完成——中途接手的项目往往整批历史件一起投进来（2026-11-17）。
    batch_anchors = set()
    for f0 in sorted(inbox.iterdir()):
        if f0.is_file() and not f0.name.startswith("~"):
            p0, _ = classify(f0.stem)
            if p0 and p0[0] in ANCHOR_DONE:
                batch_anchors.add((p0[1], p0[0]))
    if batch_anchors:
        print("[锚点] 本批含已完成环节：" +
              "、".join(f"{m}/{n}" for m, n in sorted(batch_anchors)))

    def _row(src, verdict, matter="", amount="", dest="", note="", mat="", proj=""):
        rows.append(dict(src=src, verdict=verdict, matter=matter,
                         amount="" if amount in (None, "") else str(amount),
                         dest=dest, note=note, mat=mat, proj=proj))
    def _handle_recv(f, live):
        """回单当场归位：OCR → 匹配项目 → 转 PDF → 落 09_银行回单（2026-11-21 用户定）。

        两条分流路径（tr 兜底判成 recv / classify 判成 m07）都要走这里。
        """
        try:
            from oa_common import recv_pipeline as _rp
            rr = _rp.intake(f, dry=not live)
        except Exception as e:
            rr = {"ok": False, "why": f"回单处理异常：{str(e)[:60]}"}
        if rr.get("ok"):
            print(f"[回单归位] {f.name}  ->  {rr['proj']}｜{rr['how']}"
                  + ("（干跑，未落盘）" if not live else ""))
            if live:
                nonlocal moved
                moved += 1
                _row(f.name, "银行回单", matter=rr["proj"],
                     amount=(rr.get("fields") or {}).get("金额", ""),
                     dest=_rel(Path(rr["dest"])),
                     note=rr.get("warn") or rr.get("how", ""),
                     mat="银行回单", proj="复用")
                # 回单只产出项目夹里的 PDF，原图没人管会一直躺在投料口（2026-12-07 修）：
                # 投料口是收件箱，跑完必须为空，用过的一律进 已用投料
                if f.exists():
                    place(f, _dated(Path(paths.DATA) / "50_记录" / "已用投料"), f.name)
            return True
        print(f"[回单待确认] {f.name}：{rr.get('why')}")
        if live:
            place(f, _dated(PENDING_DIR), f.name)
            _row(f.name, "未识别", note=rr.get("why", ""), mat="银行回单")
        return True

    def _place_danju(f, _pj2, _kind, live, note="文件名带项目，直归项目夹"):
        """单据件落项目夹：发票→07_付款，入库单/验收单→08_验收资料\\其他\\。"""
        # 08 只留两份（合并件 + 发票），入库单/验收单进 其他\（03_归档规则）
        _stage = Path("07_付款") if _kind == "发票" else (Path("08_验收资料") / "其他")
        _signed = ("签字" in f.stem) or ("用印" in f.stem)
        _short = _pj2.name.split("-", 1)[-1]
        # 目标夹（含 其他\）已有同类件就不再打一份——回收站那批原件多数已归档过
        _exist = [q for q in (_pj2 / _stage).rglob("*.pdf")
                  if _kind in q.name and _short in q.name]
        if _exist:
            print(f"[单据直归·已有] {f.name}  ->  {_pj2.name}/{_stage}/{_exist[0].name}")
            if live:
                place(f, _dated(Path(paths.DATA) / "50_记录" / "生成暂存" / "图片原件"), f.name)
            return True
        print(f"[单据直归] {f.name}  ->  {_pj2.name}/{_stage}"
              + ("（干跑，未落盘）" if not live else ""))
        if live:
            nonlocal moved
            moved += 1
            from oa_common import upload_doc as _ud, naming_std as _ns2
            _up, _skip = _ud.to_pdf([str(f)], tag="danju")
            _src = Path(_up[0]) if _up else f
            _nm = _ns2.archive_name(_kind, _pj2.name.split("-", 1)[-1], None, "pdf",
                                    signed=_signed)
            _dst = place(_src, _pj2 / _stage, _nm)
            _row(f.name, labels.kind(_kind), matter=_pj2.name, amount="",
                 dest=_rel(_dst), note=note, mat=_kind, proj="复用")
            _index(_dst, material=_kind)
            if _kind in ("入库单", "验收单"):
                _auto_accept_merge(_pj2)
            _arc = _dated(Path(paths.DATA) / "50_记录" / "生成暂存" / "图片原件")
            place(f, _arc, f.name)
        return True

    def _try_by_receipt_no(f, live):
        """文件名没项目名时，靠单号认领（用户确认 2026-12-01）。

        单号（CGSH…）在「入库单」表里唯一对上一个项目才归位；
        认不出、查不到、命中多个，一律返回 False，调用方照旧送 待确认。
        宁可留人工，也不把错单塞进别人夹子——错挂比待确认难发现得多。
        """
        if "入库" not in f.stem and "验收" not in f.stem:
            return False
        text = ""
        try:
            import pymupdf as _fitz
            with _fitz.open(str(f)) as d:
                text = "\n".join(pg.get_text() for pg in d)
        except Exception:
            text = ""
        if "CGSH" not in text.upper():          # 无文字层（照片/扫描）才走 OCR
            text += " " + " ".join(it[2] for it in (_ocr_items(f) or []))
        nos = set(_RECEIPT_NO.findall(text.upper()))
        if len(nos) != 1:
            if nos:
                print(f"[单据单号] {f.name}：认出多个单号 {sorted(nos)}，不自动归位")
            return False
        no = nos.pop()
        from oa_common import ledger_db as _ldb
        codes = _ldb.receipt_projects(no)
        if len(codes) != 1:
            print(f"[单据单号] {f.name}：单号 {no} 命中 {len(codes)} 个项目，不自动归位")
            return False
        _pj2 = None
        for _root in (Path(paths.ARCHIVE), Path(paths.ARCHIVE_ROOT)):
            if not _root.is_dir():
                continue
            _hit = [p for p in _root.rglob(f"{codes[0]}-*") if p.is_dir()]
            if _hit:
                _pj2 = _hit[0]
                break
        if _pj2 is None:
            print(f"[单据单号] {f.name}：单号 {no} 对到项目 {codes[0]}，但项目夹不存在")
            return False
        print(f"[单据单号] {f.name}：单号 {no} → {_pj2.name}")
        return _place_danju(f, _pj2, "入库单", live, note=f"按单号 {no} 归位")

    def _try_direct(f, live):
        """文件名带项目名的单据件 → 转 PDF 直归项目夹（2026-11-21）。

        图片扫描件 OCR 只认得单号和供应商，金额/明细常错；靠文件名归位更稳。
        返回 True 表示已处理（调用方 continue）。
        """
        _pn = _proj_name_of(f.stem)
        if not _pn:
            return False
        try:
            _pj2 = archive.project_dir(_pn, create=False)
        except Exception:
            _pj2 = None
        if _pj2 is None:
            return False
        _kind = "发票" if "发票" in f.stem else ("入库单" if "入库" in f.stem else "验收单")
        return _place_danju(f, _pj2, _kind, live)

    if not inbox.is_dir():
        print("收件箱不存在:", inbox)
        return []
    # 一层子目录也收（用户 2026-11-23）：按事项分夹投料更自然，子目录名当事项名兜底。
    _RESERVED = {"单据扫描", "发票", "申购单", "事项审批", "待确认"}
    _IGNORE_FILE = {"项目文件目录.xlsx", "文档总目录.xlsx", "进度总览.xlsx", "交付台账.xlsx"}
    _items = []
    for x in sorted(inbox.iterdir()):
        if x.is_file() and not x.name.startswith("~") and x.name not in _IGNORE_FILE:
            _items.append((x, ""))
        elif x.is_dir() and x.name not in _RESERVED:
            # 事项夹名去掉旧编号前缀（2026-003-细格栅维修 → 细格栅维修）
            _sub_name = re.sub(r"^\d{4}-\d{2,4}-", "", x.name) or x.name
            for y in sorted(x.iterdir()):
                if y.is_file() and not y.name.startswith("~") and y.name not in _IGNORE_FILE:
                    _items.append((y, _sub_name))
                elif y.is_dir() and y.name not in _RESERVED:
                    for z in sorted(y.iterdir()):          # 第二层是阶段夹
                        if z.is_file() and not z.name.startswith("~") and z.name not in _IGNORE_FILE:
                            _items.append((z, _sub_name))
    if not _items:
        print(f"{inbox.name} 无文件可收（根目录与事项子目录都空）")
        if live:
            _n0 = _tidy_dirs(inbox)
            if _n0:
                print(f"[清理] 删掉空事项夹 {_n0} 个")
        return []
    _pre_all = ({d.name for d in paths.ARCHIVE.iterdir() if d.is_dir()}
               if paths.ARCHIVE.is_dir() else set())
    for f, _sub in _items:
        plan, err = classify(f.stem)
        if not plan and _sub:
            # 文件名没写事项 → 用子目录名补一个再判一次
            _mk = f.stem.split("（")[0].split("(")[0].strip()
            if _mk:
                plan, err = classify(f"{_mk}（{_sub}）{f.suffix}")
        if not plan:
            # 2026-11-20：签字扫描件常无事项名，先读「申购说明」补出来
            try:
                _sg = sg_route(f)
            except Exception:
                _sg = None
            if _sg:
                plan, err = _sg, None
                print(f"[内容识别] {f.name}  ->  申购单｜{_sg[1]}")
        if not plan:
            # 类型兜底：文件名特征 -> PDF 内容 -> 图片 OCR（三段，逐级降）
            # 特征匹配用剥过前缀的名字：2026-08-28 08.50 入库单.pdf 否则匹配不上 ^入库单
            nm0 = clean_stem(f.stem) + f.suffix
            tr = next(((k, w) for rx, k, w in TYPE_ROUTES if rx.search(nm0)), None)
            if not tr:
                tr = content_route(f)
            if not tr:
                tr = image_route(f)
            if tr and tr[0] != "?":
                kind, why = tr
                # 签字版先试归到项目 08（不走 danju 队列）
                # 手工做的文件（合同等）按统一规范改名：类型（项目简称-金额：X）
                # 用户 2026-11-21：所有文件一种命名才好关联
                try:
                    from oa_common import naming_std as _ns
                    if not _ns.is_canonical(f.name):
                        _k, _p, _a, _s = _ns.split_name(f.name)
                        if _p:                      # 认得出类型和项目才改
                            _new = _ns.doc_name(_k, _p, _a, f.suffix, _s)
                            if _new and _new != f.name:
                                print(f"  [规范化] {f.name}  ->  {_new}")
                                f = f.rename(f.with_name(_new))
                except Exception as e:
                    print(f"  [规范化] 跳过：{str(e)[:50]}")

                _sg = _signed_target(f)
                if _sg:
                    _tgt, _short = _sg
                    print(f"[签字版归档] {f.name}  ->  {_short}/08_验收资料")
                    if live:
                        moved += 1
                        dst = place(f, _tgt, f.name)
                        _row(f.name, "验收资料", dest=_rel(dst), note="签字版直归项目", proj="复用")
                        _index(dst, material="验收")
                        if any(k in dst.name for k in ("入库单", "验收单")):
                            _auto_accept_merge(Path(_tgt).parent)
                    continue
                tgt = _type_target(kind)
                h = sha256(f)
                key = f"{f.name}|{h[:16]}"
                hit = qdb.by_dedupe(key, path=QDB)
                if hit:
                    print(f"[重复投递] {f.name}  （原件已在 {hit['src']}，移入 投料复核/内容幂等）")
                    _row(f.name, "重复投递", dest=_rel(hit["src"]), note="同名同内容，原件已在队列")
                    if live:
                        place(f, _dated(DUP_DIR), f.name)
                    continue
                dup2 = same_content_in(f, tgt, h[:16])
                if dup2:
                    print(f"[重复投递·同内容] {f.name}  （已在 {_rel(dup2)}，移入 投料复核/内容幂等）")
                    _row(f.name, "重复投递", dest=_rel(dup2), note="同内容历史件，未触发抽取链")
                    if live:
                        place(f, _dated(DUP_DIR), f.name)
                    continue
                print(f"[类型分流] {f.name}  ->  {labels.kind(kind)}｜{why}")
                if kind == "recv":
                    _handle_recv(f, live)
                    continue
                if kind == "danju":
                    act = "danju"
                    if _try_direct(f, live):
                        continue
                    # 文件名没项目名：先试单号认领（唯一命中才归），不成再进待确认
                    if _try_by_receipt_no(f, live):
                        continue
                    if f.suffix.lower() == ".pdf":
                        # 无项目名的 PDF 发票：不进归档链（没有阶段可落），直接待确认
                        print(f"[单据待确认] {f.name}：文件名未带项目，未归位")
                        if live:
                            place(f, _dated(PENDING_DIR), f.name)
                            _row(f.name, labels.kind(kind), note="未带项目名", mat=kind)
                        continue
                    if f.suffix.lower() != ".pdf":
                        # 2026-11-21 用户定：图片入库单/发票这条线取消——不再 OCR 解析，
                        # 文件名又没带项目就无处可归，直接待确认。
                        print(f"[单据待确认] {f.name}：图片且文件名未带项目，不解析")
                        if live:
                            place(f, _dated(PENDING_DIR), f.name)
                            _row(f.name, labels.kind(kind), note="图片未带项目名，未解析", mat=kind)
                        continue
                if live:
                    moved += 1
                    # 单据/回单类保原名（下游流水线改名）；归档类按规范加阶段序号
                    _nm = f.name
                    if act in ("archive", "m02", "m05", "accept") and proj is not None:
                        try:
                            from oa_common import naming_std as _ns
                            _short = proj.name.split("-", 1)[-1]
                            _nm = _ns.archive_name(
                                canon, _short, amt, f.suffix.lstrip("."),
                                signed=_signed_flag(f), stamped=("用印" in f.stem))
                        except Exception:
                            _nm = f.name
                    dst = place(f, tgt, _nm)
                    qdb.enqueue(kind, dst, origin=f.name, dedupe_key=key,
                                status="queued", path=QDB, batch=batch)

                    # 入库单（仓库系统导出的文字版）当场解析 → 存库 → 出验收单
                    # 用户 2026-11-21 定：投进投料口就该出待打印的验收单
                    # 发票：解析入账 → 供应商登记 → 项目反查（不自动出付款单）
                    # 2026-11-27：原注释写「若项目资料齐则出付款单」但代码从未实现，
                    # 发票齐了也不出单、用户以为系统漏了。付款单走 payment_pipeline.build，
                    # 它要校验付款单数据库（账号/开户行/汇入地点/电话全必填），
                    # 且一项目多供应商须分单出——这些条件这里判断不了，由人工按项目触发。
                    if kind == "danju" and "发票" in why and dst.suffix.lower() == ".pdf":
                        try:
                            from oa_common import invoice_parse as _ip, ledger_db as _ldb
                            _iv = _ip.parse(dst)
                            if _iv:
                                _ldb.save_invoice(_iv)
                                _ldb.save_supplier(_iv.get("销售方", ""))
                                # 按金额反查项目（与入库单同一套逻辑）
                                from oa_common import receipt_pipeline as _rp2
                                _hits = _rp2._projects_by_amount(_iv.get("价税合计") or 0)
                                if len(_hits) == 1:
                                    _ldb.bind_invoice(_iv["号码"], _hits[0][0])
                                    _iv["项目"] = _hits[0][0]
                                _tag = f" → {_iv.get('项目')}" if _iv.get("项目") else "（未匹配项目）"
                                print(f"  [发票] {_iv['号码'][-8:]} {_iv['价税合计']:,.2f} "
                                      f"{_iv['销售方'][:14]}{_tag}")
                        except Exception as e:
                            print(f"  [发票] 导入跳过：{str(e)[:60]}")

                    if kind == "danju" and "入库" in why and dst.suffix.lower() == ".pdf":
                        try:
                            from oa_common import receipt_pipeline as _rpl
                            r = _rpl.intake_receipt(dst)
                            print(f"  [入库单] {r['说明']}")
                            for x in r.get("验收单") or []:
                                print(f"  [验收单] {Path(x).name}")
                        except Exception as e:
                            print(f"  [入库单] 解析跳过：{str(e)[:60]}")
                    _row(f.name, labels.kind(kind), dest=_rel(dst), note=why)
                    _index(dst, material=kind)
                continue
            if tr:                      # "?"：只提供提示，仍进待确认
                err = tr[1]
            bad += 1
            print(f"[未识别] {f.name}  ->  {err}")
            _row(f.name, "未识别", note=err)
            if live:
                d = _dated(PENDING_DIR)
                d.mkdir(parents=True, exist_ok=True)
                dst = place(f, d, f.name)          # 同名同内容只留一份，不同内容加 _2，不覆盖
                _log(f.name, "未识别", err, dst)
                print(f"    -> {d}")
            continue

        canon, matter, amt, act, stage = plan
        _pj = ""                                # 项目夹来源：复用 / 新建（观测用，2026-11-21）
        if act == "cert":                       # 证照：按供应商归集，不建项目夹
            proj = None
            tgt = SUPPLIER_DIR / matter
        else:
            # 干跑（scan）不建项目夹、不写主档——2026-11-15：之前 create=True 会在
            # 预览时凭空建出夹子和主档行，看着没动文件，实际已经落了目录。
            _pre = _pre_all
            try:
                proj = archive.project_dir(matter, create=live, amount=amt)
                if proj is not None:            # 观测：投料件落进已有项目，还是自己开了新号
                    _pj = "复用" if proj.name in _pre else "新建"
                elif not live:
                    _pj = "新建"                # 干跑定位不到 = 真跑会新建，预览要与实际一致
            except archive.AmbiguousProject as e:   # 同名多候选：不猜，落未识别
                bad += 1
                print(f"[未识别·重名] {f.name}  ->  {e}")
                _row(f.name, "未识别", matter=matter, note=str(e), proj=_pj)
                if live:
                    d = _dated(PENDING_DIR)
                    d.mkdir(parents=True, exist_ok=True)
                    place(f, d, f.name)
                    _log(f.name, "未识别", str(e), d / f.name)
                continue
            # 半路接手（用户 2026-11-23）：项目夹是本批新建的，却直接收到合同件——
            # 说明中途接手，会签要么已线下/OA 走过、要么还在途 → 只归档，不排 m05。
            if act == "m05" and _pj == "新建":
                print(f"[只归档] {f.name}：新项目 + 合同件，按半路接手只归档")
                if live:
                    moved += 1
                    from oa_common import naming_std as _ns4
                    _nm4 = dest_name(f, canon, act, amt, matter)
                    _st4 = _ns4.stage_dir(canon, f.suffix)
                    dst = place(f, Path(proj) / (_st4 or stage), _nm4)
                    _row(f.name, labels.kind(canon), matter=matter, dest=_rel(dst),
                         note="半路接手，合同件只归档", mat=canon, proj="新建")
                    _index(dst, material=canon)
                continue
            if act == "m07":
                _handle_recv(f, live)
                continue
            elif act == "danju":
                if _try_direct(f, live):
                    continue
                if f.suffix.lower() != ".pdf":
                    print(f"[单据待确认] {f.name}：图片且文件名未带项目，不解析")
                    if live:
                        moved += 1
                        place(f, _dated(PENDING_DIR), f.name)
                        _row(f.name, labels.kind(canon), note="图片未带项目名，未解析", mat=canon)
                    continue
                tgt = DANJU_IN
            elif proj is None:
                tgt = None                       # 干跑 + 新项目：只报不落
            else:
                tgt = proj / stage
        # 锚点抑制（用户确认 2026-11-17）：该 OA 环节已有打印件 → 本件只归档，不再排草稿
        anchored = ""
        if act in ACT_ANCHOR:
            need = ACT_ANCHOR[act]
            if _anchor_done(proj, matter, need, batch_anchors):
                anchored, act = act, "archive"
                print(f"    [锚点] 已有「{need}」→ 该环节已完成，本件只归档（不排 {anchored}）")
        # 入库单带签字标记 → 已签的原始凭证，单据线不必再生成验收单/付款单。
        # 同时直接归 08_验收资料（而不是单据扫描），否则归档册永远看不到这张入库单。
        if act == "danju" and SIGNED_MARK.search(f.stem):
            anchored, act = "danju", "archive"
            if proj is not None:
                tgt = proj / "08_验收资料"
                stage = "08_验收资料"
            print("    [签字件] 文件名已声明签字 → 入库单归 08_验收资料，跳过单据线生成")

        h = sha256(f)
        # 判重键：材料名（去括号）+ 内容 SHA（2026-11-17 用户确认）。
        # 旧键「完整文件名|SHA」保留双查，兼容历史队列。
        key = f"{_mat_base(f.name)}|{h[:16]}"
        hit = qdb.by_dedupe(key, path=QDB) or qdb.by_dedupe(f"{f.name}|{h[:16]}", path=QDB)
        if hit:
            print(f"[重复投递] {f.name}  （原件已在 {hit['src']}，移入 投料复核/内容幂等）")
            _row(f.name, "重复投递", matter=matter, dest=_rel(hit["src"]), note="同名同内容，原件已在队列", proj=_pj)
            if live:
                d = _dated(DUP_DIR)
                d.mkdir(parents=True, exist_ok=True)
                place(f, d, f.name)
                _log(f.name, "内容幂等", "同名同内容重复投递", d / f.name)
            continue
        dup2 = same_content_in(f, proj if proj is not None else tgt, h[:16])
        if dup2:
            print(f"[重复投递·同内容] {f.name}  （已在 {_rel(dup2)}，移入 投料复核/内容幂等）")
            _row(f.name, "重复投递", matter=matter, dest=_rel(dup2),
                 note="同内容历史件，未触发抽取链", proj=_pj)
            if live:
                d = _dated(DUP_DIR)
                d.mkdir(parents=True, exist_ok=True)
                place(f, d, f.name)
                _log(f.name, "内容幂等", f"与已有件字节相同：{_rel(dup2)}", d / f.name)
            continue
        if act in ("m07", "danju", "cert"):
            try:
                show = str(tgt.relative_to(paths.DATA))
            except ValueError:          # 沙箱根在业务区之外
                show = str(tgt)
        elif proj is None:
            show = f"（将新建）{matter}/{stage}"
        else:
            show = f"{proj.name}/{stage}"
        print(f"[{labels.kind(act)}] {f.name}  ->  {show}"
              f"{'  金额=' + str(amt) if amt else ''}")
        if not live:
            continue
        moved += 1
        nm = dest_name(f, canon, act, amt, matter)
        if nm != f.name:
            print(f"    改名 {f.name}  ->  {nm}")
        # 阶段夹也由同一张映射表决定（含「其他」子夹特判），图片/非图片两条路径共用
        _tgt = tgt
        if act in ("archive", "m02", "m05", "accept") and proj is not None:
            try:
                from oa_common import naming_std as _ns3
                _rel_stage = _ns3.stage_dir(canon, f.suffix)
                if _rel:
                    _tgt = Path(proj) / _rel
                    Path(_tgt).mkdir(parents=True, exist_ok=True)
            except Exception:
                _tgt = tgt
        # 图片一律转 PDF 再进项目夹（用户确认 2026-11-18）：归档册与 OA 附件都只认 PDF。
        # 2026-11-24：回单(m07)/单据(danju)也不再豁免，一律转 PDF 入项目夹
        # 2026-12-03：补 m02——申购单签字件也是手机扫描的图片，此前漏在 PDF 化之外，
        # 项目夹 01 里留下 jpg，归档册只认 PDF 会判缺件。
        if f.suffix.lower() in IMG_EXTS and proj is not None and act in ("archive", "accept", "m07", "danju", "m02"):
            from oa_common import upload_doc
            pdfs, _skipped = upload_doc.to_pdf([str(f)], tag="intake")
            if pdfs:
                nm = str(Path(nm).with_suffix(".pdf"))
                print(f"    图片转 PDF  {f.name}  ->  {nm}")
                dst = place(pdfs[0], _tgt, nm)
                f.unlink(missing_ok=True)
            else:
                dst = place(f, _tgt, nm)
        else:
            dst = place(f, _tgt, nm)
        _index(dst, material=canon, proj=proj)
        if proj is not None and any(k in dst.name for k in ("入库单", "验收单")):
            _auto_accept_merge(proj)
        if canon == "报价单及资质" and proj is not None:   # 报价到位 → 试生成比质比价
            _try_bijia(proj)
        if proj is not None:                    # 项目卡：缺什么补什么，已有值不覆盖
            try:
                from oa_common import projcard, projcode
                _card = projcard._parse(projcard.card_path(proj))
                _kw = {"来源": f"投料：{f.name}"}
                if not _card.get("项目编号"):
                    _c, _, _sh = proj.name.partition("-")
                    _kw.update(项目编号=_c, 事项=_sh,
                               建档时间=dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
                               业务月份=dt.date.today().strftime("%Y-%m"))
                    # 第一件就是申购单 = 这个项目从头走，不是中途接手（2026-12-07）。
                    # 标成「中途接手」会让 nextstep 跳过申购单之后的环节判断。
                    if canon != "申购单":
                        _kw["接手类型"] = "中途接手（补历史件）"
                if not _card.get("归档架"):
                    try:
                        _a = float(str(amt or 0).replace(",", ""))
                    except ValueError:
                        _a = 0
                    if _a:
                        _kw["归档架"] = projcode.shelf_name(_a)
                projcard.upsert(proj, **_kw)
            except Exception as e:
                print(f"    [项目卡] 跳过：{str(e)[:50]}")
        if canon == "事项审批" and not _SELFTEST:   # 交付区同步出册：事项审批导出PDF
            try:
                from oa_common import deliver
                deliver.stage("事项审批", [dst], matter)
            except Exception as e:
                print("    [交付] 失败(不影响收料): " + str(e)[:60])
        if act in ("archive", "cert", "accept"):   # 归档/证照/验收：直接结案，不排队
            # 事项审批/合同会签的打印件本身就是 OA 已办结的产物：
            # 记成对应流程的已办结任务，看板才能显示"该流程已完成"（2026-11-12）
            kind_done = {"事项审批": "m02", "合同会签": "m05",
                         "验收资料": "accept"}.get(canon, act)
            if anchored:                       # 被锚点抑制的件，仍记成该环节已办结
                kind_done = anchored
            if canon == "验收资料" and proj is not None:
                # 验收单作状态锚点（用户确认 2026-11-17）：证明货已验收，写项目卡供看板直读
                try:
                    from oa_common import projcard
                    projcard.upsert(proj, 验收=f"已到（{dt.date.today():%Y-%m-%d}）")
                except Exception as e:
                    print(f"    [项目卡] 验收标记失败：{str(e)[:50]}")
            qdb.enqueue(kind_done, dst, matter=matter, amount=amt, origin=f.name,
                        code=_proj_code(proj), dedupe_key=key, status="archived", path=QDB,
                        batch=batch)
            _row(f.name, f"{labels.kind(kind_done)}（已办结）", matter=matter,
                 amount=amt, dest=show, note="归档件，不排队", mat=canon, proj=_pj)
            continue
        qid, _ = qdb.enqueue(act, dst, matter=matter, amount=amt, origin=f.name,
                             code=_proj_code(proj), dedupe_key=key, status="parsed", path=QDB,
                             batch=batch)
        item = dict(id=qid, ts=now(), type=act, matter=matter, file=str(dst),
                    amount=amt, row=None, status="queued", attempts=0, last_err="")
        if act in ("m05", "m06", "m02"):
            if ledger_mode == "copy" and act != "m06":   # m06 已不写台账，自测也解析
                item["extract_log"] = "(自测跳过解析)"
            else:
                try:
                    item = {"m05": chain_m05, "m06": chain_m06, "m02": chain_m02}[act](item, dst)
                except Exception as e:      # 台账缺失/损坏/解析崩溃：文件已归档，标失败不中断收料
                    item["status"] = "needs_human"
                    item["last_err"] = f"{type(e).__name__}: {e}"[:200]
                    print(f"    [!] 解析链失败（文件已归档）：{item['last_err']}")
        # 2026-11-13 修：原来只认 parse_failed/needs_agent/needs_review，
        # 把 chain 里判出的 needs_human 又转回 queued —— 扫描件会静默进待发草稿。
        st = item.get("status")
        to = st if st in ("needs_human", "failed", "offline") else (
            "needs_human" if st in ("parse_failed", "needs_agent", "needs_review") else "queued")
        payload = dict(item.get("payload") or {})
        payload.update({k: item[k] for k in ("row", "extract_log") if item.get(k) not in (None, "")})
        qdb.transition(qid, to, actor="intake", note=item.get("last_err", "") or "",
                       payload=payload or {"type": act},
                       last_err=(item.get("last_err") or "")[:500],
                       amount=item.get("amount") if item.get("amount") is not None else amt,
                       path=QDB)
        _row(f.name, labels.kind(act), matter=matter,
             amount=item.get("amount") or (item.get("payload") or {}).get("amount") or amt,
             dest=show, mat=canon, proj=_pj,
             note=(f"{labels.status_cn(to)}" +
                   (f"｜{item['last_err']}" if item.get("last_err") else "")))
    if live:
        # 08 件型自动识别（用户 2026-11-25）：固定资产/服务/入库/竣工靠 OCR 认，
        # 人工投料统一叫「验收单」即可。只处理本次改动过的件，不扫全库。
        try:
            from tools.classify_08 import auto_classify
            _n = auto_classify()
            if _n:
                print(f"[08 件型] OCR 识别后改名 {_n} 件")
        except Exception as e:
            print(f"[08 件型] 跳过：{str(e)[:60]}")
        n_q = qdb.stats(path=QDB)["status"].get("queued", 0)
        print(f"完成：本次收料 {moved} 个，待复核 {bad} 个；队列待发草稿 {n_q} 项（flush 执行）")
        try:
            rp = write_receipt(rows, moved, bad, batch)
            print(f"[回执] {_rel(rp)}")
        except Exception as e:            # 回执写不出不影响收料
            print(f"[回执] 写入失败（不影响收料）：{e}")
        if ledger_mode != "copy":
            _board()
        _n_tidy = _tidy_dirs(inbox)          # 投完的事项夹顺手清掉（用户 2026-11-23）
        if _n_tidy:
            print(f"[清理] 删掉空事项夹 {_n_tidy} 个")

        # 落位后自动推导「下一步」（用户 2026-11-20 定 B 方案）
        try:
            codes = set()
            for _r in rows:
                _d = str(_r.get("dest") or "")
                if "20_项目" in _d:
                    part = _d.split("20_项目")[-1].lstrip("\\/").split("\\")[0].split("/")[0]
                    if "-" in part:
                        codes.add(part.split("-", 1)[0])
            if codes:
                from oa_common import nextstep
                print("\n下一步（齐套 + 金额 + OA 状态推导）")
                for c in sorted(codes):
                    print("  " + nextstep.brief(c))
        except Exception as e:            # 推导失败不拦收料
            print(f"[下一步] 推导失败（不影响收料）：{str(e)[:60]}")
        if not ledger_mode == "copy" and moved:
            try:    # 投料即建档收尾：本次新登记的扫描件顺手OCR（有缓存，秒级）
                from oa_common import docindex
                import io, contextlib
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    docindex.ocr_backfill()
                line = buf.getvalue().strip().splitlines()[-1] if buf.getvalue().strip() else ""
                if line and "成功 0，未成功 0" not in line:
                    print("[索引OCR] " + line)
            except Exception as e:
                print("[索引OCR] 失败(不影响收料): " + str(e)[:80])
    return qdb.list_tasks(limit=500, path=QDB)


def _board():
    """收料/发草稿后自动重建三份视图（失败不拦主流程）。

    2026-11-19：原来只刷 进度总览，文档总目录与项目文件目录不更新，导致
    `20_项目\\文档总目录.xlsx` 停在旧数据。现在一次刷齐：
    dashboard.build()（在办 + 速查 + 每项目 项目文件目录）
    + dashboard.doc_board()（20_项目\\文档总目录.xlsx）
    """
    try:
        from oa_common import dashboard
        out, n = dashboard.build()
        print(f"[总览] 已刷新 {out.name}（在办 {n} 个）")
        d, m = dashboard.doc_board()
        print(f"[总览] 已刷新 {d.name}（{m} 条文件记录）")
    except Exception as e:
        print("[总览] 刷新失败(不影响本次操作): " + str(e)[:100])


def _merge_payload(qid, extra):
    cur = qdb.get(qid, path=QDB) or {}
    p = cur.get("payload") if isinstance(cur.get("payload"), dict) else {}
    p.update(extra)
    return p


def cmd_flush(only=None, batch=None, gate=True, code="", check=False):
    """把 queued/failed 的任务发成 OA 草稿（永远只到草稿）。"""
    qdb.init(QDB)
    if gate:                       # 跑前门禁：锁件/陈旧件/备份（2026-11-15）
        rc, out = run_sub([_py_exe(), str(BASE / "tools" / "preflight.py")])
        if rc:
            print(out.strip())
            print("门禁未通过，已中止。确需强发加 --no-gate。")
            return 1
    MAX_TRY = 3

    def _runnable(q):
        if q["status"] == "queued":
            return True
        # failed 会无限重试：轴承及润滑脂连发 6 次、每次浏览器都崩，白占时间（2026-11-24）
        if q["status"] == "failed" and int(q.get("attempts") or 0) < MAX_TRY:
            return True
        # m02：收料时标 needs_human（等视觉识别要素），现在能从 demand+主档构造 rec，
        # 所以允许直接发；发成功转 drafted（系统已填、等人提交，用户确认 2026-11-17）
        # m05/m06：2026-11-21 起「附件齐才发」，缺件时停在 needs_human，
        # 附件补齐后要能被重新捡起；不齐会在判件处再转回 needs_human。
        return q["kind"] in ("m02", "m05", "m06") and q["status"] == "needs_human"

    todo = [q for q in qdb.list_tasks(limit=1000, path=QDB)
            if _runnable(q) and (not only or q["kind"] in only)
            and (not batch or (q.get("batch") or "") == batch)
            and (not code or (q.get("code") or "") == code)]
    if not todo:
        print("队列里没有可发的草稿（scan 看预报 / run 收料）"
              + (f"；批次 {batch} 内无任务" if batch else "") + "。")
        return
    by_type = {}
    for q in todo:
        by_type.setdefault(q["kind"], []).append(q)
    # copy（扫描件申购单只归档）在 flush 里没有处理分支，会永远挂队；
    # 申购单签字件的正解是发起事项审批 → 按 m02 处理（2026-11-24）
    if "copy" in by_type:
        by_type.setdefault("m02", []).extend(dict(q, kind="m02") for q in by_type.pop("copy"))
    ran_danju = False
    for t, items in by_type.items():
        print(f"\n### {t}: {len(items)} 项")
        if t in ("danju", "m07") and items:
            cmd = ([_py_exe(), str(BASE / "danju/adapter.py"), "run"] if t == "danju"
                   else [_py_exe(), str(BASE / "modules/m07_receipt/match_archive.py")])
            code, out = run_sub(cmd)
            tail = out.strip().splitlines()[-1] if out.strip() else ""
            for q in items:
                if code == 0:
                    qdb.transition(q["id"], "archived", actor="flush", note=tail[:120], path=QDB)
                else:
                    qdb.fail(q["id"], tail[:200], retry=False, actor="flush", path=QDB)
            print(f"  [{'ok ' if code == 0 else 'ERR'}] {t} 组批 x{len(items)} 一次执行  {tail[:70]}")
            continue
        for q in items:
            # 签字版申购单是 m02 的硬约束（用户确认 2026-12-01）：
            # 没有签字件就不建草稿。此前是「缺件先建草稿拿单号」（2026-11-17），
            # 结果缺件草稿长期躺在 OA 里没人管（滤布/硫酸就是这么挂着的）。
            if t == "m02":
                _sg = _signed_sg_in(q.get("code") or "")
                if not _sg:
                    if not check:
                        qdb.transition(q["id"], "needs_human", actor="flush",
                                       note="缺签字版申购单（01_申购单 内无带「签字/签章」的 PDF），未建草稿",
                                       path=QDB)
                    print(f"  [等件] {q['matter']}：缺签字版申购单"
                          + ("（检查模式，未改状态）" if check else ""))
                    continue
                if check:
                    print(f"  [可发] {q['matter']}：签字版申购单已在（{_sg[0].name}）")
                    continue
            # 附件齐了才发（用户 2026-11-21 定，取代 #61「缺件先建草稿」）。
            # m05 四件套、m06 的 3 件 + 合并包，任缺一件就不发，写清缺什么等补齐。
            if t in ("m05", "m06"):
                _miss = []
                try:
                    if t == "m05":
                        from modules.m05_contract import contract_data as _cd
                        _got, _miss = _cd.resolve_attachments(q["matter"])
                    else:
                        from modules.m06_payment import payment_data as _pd
                        _files, _miss = _pd.resolve_pay_attachments(q["matter"])
                except Exception as e:
                    _miss = [f"取件失败：{str(e)[:40]}"]
                if _miss:
                    if not check:
                        qdb.transition(q["id"], "needs_human", actor="flush",
                                       note=f"附件未齐，暂不发（缺 {len(_miss)} 件）：{'、'.join(_miss)}",
                                       path=QDB)
                    print(f"  [等件] {q['matter']}：缺 {'、'.join(_miss)}"
                          + ("（检查模式，未改状态）" if check else ""))
                    continue
                if check:
                    print(f"  [可发] {q['matter']}：附件齐")
                    continue
            p = q.get("payload") if isinstance(q.get("payload"), dict) else {}
            row = p.get("row") or q.get("row")
            # 2026-11-13：台账退役后不再要求 row（fill 已改读 --qid）；
            # 真正拦的是「payload 里连金额/对方都没有」——那说明解析没成。
            if t in ("m05", "m06") and not row and not (
                    p.get("amount") or p.get("party_b") or p.get("seller")):
                qdb.transition(q["id"], "needs_human", actor="flush",
                               note="payload 无金额与对方信息（解析失败/扫描件），人工核对后再发", path=QDB)
                print(f"  [跳过] {q['matter']}：payload 为空")
                continue
            try:
                if t == "m02":
                    code, out = run_sub([_py_exe(), str(BASE / "modules" / "m02_shxiang" / "fill_oa_ego.py"),
                                         "--qid", q["id"], "--save"])
                elif t == "m05":
                    code, out = run_sub([_py_exe(), str(BASE / "modules/m05_contract/fill_contract_ego.py"),
                                         "--qid", q["id"], "--save", "--attach"])
                elif t == "m06":
                    acc = [x for x in qdb.list_tasks(kind="accept", path=QDB)
                           if (x.get("code") or "") == (q.get("code") or "")
                           and (x.get("code") or "")]
                    if q.get("code") and not acc:
                        print("  [提示] 未投验收资料（不拦，照常发草稿）")
                    code, out = run_sub([_py_exe(), str(BASE / "modules/m06_payment/fill_payment_ego.py"),
                                         "--qid", q["id"], "--save", "--attach"])
                elif t == "m04":
                    # 供应商建档：队列里只有供应商名，画像由 supplier_profile 提供
                    # （入队前由 tools/queue_supplier_drafts.py 检查过画像存在）
                    _sn = (q.get("matter") or p.get("名称") or "").strip()
                    if not _sn:
                        qdb.transition(q["id"], "needs_human", actor="flush",
                                       note="m04 缺供应商全称", path=QDB)
                        print("  [跳过] m04：缺供应商全称")
                        continue
                    # 强制六件套（用户确认 2026-12-01，取代 2026-11-21 的「按需收」）：
                    # 六件齐才发草稿；缺一件就转人工，**不建草稿**，避免半成品躺在 OA 里。
                    # 六件 = 营业执照/身份证/信用中国/公示/政府采购/事项审批，见
                    # modules\m04_supplier\supplier_data.py 的 ANNEX_KINDS。
                    try:
                        from modules.m04_supplier import supplier_data as _sd
                        _found, _missing, _where = _sd.match_annex_files(_sn)
                    except Exception as e:
                        _missing = []
                        print(f"  [提示] 六件套预检失败（{str(e)[:40]}），跳过预检直接发")
                    if _missing:
                        qdb.transition(q["id"], "needs_human", actor="flush",
                                       note=f"六件套缺 {len(_missing)} 件：{'、'.join(_missing)}",
                                       payload=_merge_payload(
                                           q["id"], {"missing_attach": "、".join(_missing)}),
                                       path=QDB)
                        print(f"  [缺件] m04 {_sn}：六件套缺 {'、'.join(_missing)}"
                              " -> 转人工，未建草稿")
                        continue
                    code, out = run_sub([_py_exe(),
                                         str(BASE / "modules/m04_supplier/fill_supplier_ego.py"),
                                         "--name", _sn, "--save"])
                else:
                    continue
                tail = out.strip().splitlines()[-1] if out.strip() else ""
                m = re.search(r"requestid[=:]\s*(\d+)", out)
                reqid = m.group(1) if m else ""
                # 填单脚本保存成功后会自己把队列转成 drafted；它仍可能因为
                # 「读回字段不一致」返回非 0。这时草稿其实已经在 OA 里了，
                # 不能再标 failed——那会把已存在的草稿从队列里丢掉（2026-11-17 实跑踩到）。
                st_now = (qdb.get(q["id"], path=QDB) or {}).get("status")
                # 缺附件（用户确认 2026-11-17）：草稿先建、单号先出，状态记 needs_human，
                # 补齐后重发只补附件（不重填文案）。fill 脚本以退出码 4 +「[缺附件] …」表达。
                mm = re.search(r"\[缺附件\]\s*(.+)", out)
                attach_missing = mm.group(1).strip() if mm else ""
                if code == 3 and t == "m02":   # 缺签字版申购单（2026-12-01 硬约束）
                    qdb.transition(q["id"], "needs_human", actor="flush",
                                   note="缺签字版申购单，未建草稿", path=QDB)
                    print(f"  [等件] {q['matter']} -> 缺签字版申购单，未建草稿")
                    continue
                if code == 5:  # 收款单位与项目供应商不符（2026-11-26）——不建草稿，转人工核对
                    qdb.transition(q["id"], "needs_human", actor="flush",
                                   note=f"收款单位校对失败：{tail[:160]}", path=QDB)
                    print(f"  [收款单位不符] {q['matter']} -> 转人工，未建草稿")
                    continue
                if code == 4 or (attach_missing and st_now == "needs_human"):
                    qdb.transition(q["id"], "needs_human", actor="flush",
                                   note=f"草稿 {reqid or '∅'} 已建，缺附件：{attach_missing}",
                                   payload=_merge_payload(q["id"], {"requestid": reqid,
                                                                    "missing_attach": attach_missing}),
                                   path=QDB)
                    print(f"  [缺件] {q['matter']} -> 草稿 {reqid or '∅'}，待补：{attach_missing}")
                    continue
                if code == 0 or st_now == "drafted":
                    qdb.transition(q["id"], "drafted", actor="flush",
                                   note=f"requestid={reqid}" if reqid else tail[:120],
                                   payload=_merge_payload(q["id"], {"requestid": reqid}), path=QDB)
                    print(f"  [ok] {q['matter']} -> 草稿 {reqid or tail[:60]}"
                          + ("" if code == 0 else "（读回有不一致字段，草稿已生成）"))
                    if t == "m04":          # 只记 OA 编号，不维护建档状态（用户 2026-11-21）
                        try:
                            from oa_common import ledger_db as _ldb
                            _ldb.save_supplier(_sn, OA编号=reqid or "",
                                               建档时间=dt.datetime.now().strftime("%Y-%m-%d %H:%M"))
                            print(f"    [供应商] 记 OA 编号 {reqid or '∅'}")
                        except Exception as e:
                            print(f"    [供应商] 编号回写失败：{str(e)[:50]}")
                else:
                    # 只留一行会把根因吞掉（ego 崩溃时真正原因在 stderr 末几行）
                    _detail = "\n".join([x for x in out.strip().splitlines() if x.strip()][-6:])[:600]
                    qdb.fail(q["id"], _detail or tail[:200], retry=False, actor="flush", path=QDB)
                    print(f"  [ERR] {q['matter']}: {(m.group(0) if m else tail)[:80]}")
                    if _detail:
                        print("        末段：" + " ｜ ".join(_detail.splitlines()[-3:])[:200])
            except Exception as e:
                qdb.fail(q["id"], str(e)[:200], retry=False, actor="flush", path=QDB)
                print(f"  [EXC] {q['matter']}: {e}")
    left = qdb.stats(path=QDB)["status"].get("queued", 0)
    print(f"\n剩余待发 {left} 项。")
    # 核对：本批任务要么成了、要么明确失败，挂在中间状态就是没处理（2026-11-24）
    if todo:
        _st = qdb.stats(path=QDB)["status"]
        _idle = sum(_st.get(k, 0) for k in ("queued", "failed", "new"))
        _batch = len(todo)
        print(f"  [flush 核对] 本批 {_batch} 项，仍在待发/失败 {_idle} 项")
        if _idle >= _batch:
            print("  ⚠ 本批一件都没发出，检查上面的 [ERR]/[跳过] 原因")
    if ran_danju:
        print("\n— 单据类产出回流 —")
        cmd_reflow()
    # 2026-12-02（P3-02）：收尾统一删除重发遗留的旧草稿（m02 只登记，不嵌套 ego）
    _purge_stale_drafts()


def _purge_stale_drafts():
    """删除「重发后旧草稿」清单里的单（2026-12-02，P3-02）。

    m02 重发时把旧 rid 写进 50_记录\\视图\\待删草稿.jsonl；这里在 flush 末尾一次性删。
    走 oa_delete_draft.py（删完回读确认），已提交的单删不掉、也不会误删。
    """
    f = Path(paths.DATA) / "50_记录" / "视图" / "待删草稿.jsonl"
    if not f.exists():
        return
    rids = []
    for line in f.read_text(encoding="utf-8").splitlines():
        try:
            rid = str(json.loads(line).get("rid") or "").strip()
        except Exception:
            continue
        if rid and rid not in rids:
            rids.append(rid)
    if not rids:
        return
    print(f"\n[清理] 重发遗留旧草稿 {len(rids)} 张：{'、'.join(rids)}")
    code, out = run_sub([_py_exe(), str(BASE / "tools" / "oa_delete_draft.py")] + rids)
    for ln in (out or "").strip().splitlines()[-len(rids) - 2:]:
        print("  " + ln)
    if code == 0:
        try:
            f.unlink()
        except OSError:
            pass
        print("[清理] 已全部删除，清单清空")
    else:
        print("[清理] 有未删成功项，清单保留待下次重试")


DANJU_OUT = paths.DANJU_OUT
REFLOW_LOG = paths.STATE / "danju_reflow.json"


def cmd_verify(code=None):
    """项目对账：附件齐备 + 队列流程状态 + 金额链主档（不开浏览器）。

    台账退役后（2026-11-12）不再读 xlsx，流程状态取自 queue.db：
    填过单的看 OA 回读状态（payload.oa_status），没回读的看队列状态并标注。
    """
    from oa_common import moneyline, queue_db as qdb

    root = paths.ARCHIVE
    if not root.is_dir():
        print("档案根不存在:", root)
        return
    dirs = [d for d in sorted(root.iterdir()) if d.is_dir() and "示例" not in d.name]
    if code:
        dirs = [d for d in dirs if d.name.startswith(code)]
    if not dirs:
        print("没有可核对的项目夹")
        return

    def stage_files(d, stage, *pats):
        import fnmatch
        p = d / stage
        if not p.is_dir():
            return []
        return [f for f in p.iterdir()
                if f.is_file() and any(fnmatch.fnmatch(f.name, pt) for pt in pats)]

    qdb.init()
    tasks = qdb.list_tasks(limit=5000)

    def pick(cd, matter, kind):
        """本项目该类型的任务（编号优先，没编号按事项名包含）。"""
        nm = re.sub(r"[\s（）()]", "", str(matter or ""))
        out = []
        for t in tasks:
            if t["kind"] != kind:
                continue
            tc = str(t.get("code") or "")
            if cd and tc:
                if tc == cd:
                    out.append(t)
            else:
                tm = re.sub(r"[\s（）()]", "", str(t.get("matter") or ""))
                if nm and tm and (nm in tm or tm in nm):
                    out.append(t)
        return out

    def word(ts):
        if not ts:
            return "—"
        t = sorted(ts, key=lambda x: x.get("updated_at") or "")[-1]
        p = t.get("payload") if isinstance(t.get("payload"), dict) else {}
        return str(p.get("oa_status") or labels.status_cn(t["status"]))

    for d in dirs:
        cd, matter = moneyline.code_from_path(d.name)
        if not cd or (code and cd != code and d.name != code):
            continue
        from oa_common import kit
        r = kit.evaluate(d)
        small = r["tier"] == "small"      # <2000：小额直采，不签合同，03/04/05/06 不该有
        miss = []
        if not stage_files(d, "02_事项审批", "*"):
            miss.append("缺02事项审批")
        if not small:
            if not stage_files(d, "04_报价资质", "*"):
                miss.append("缺04报价资质")
            if not stage_files(d, "03_比质比价", "*"):
                miss.append("缺03比质比价")
            if not stage_files(d, "06_采购合同", "*") and not stage_files(d, "07_付款", "*采购合同*"):
                miss.append("缺采购合同")
            elif not (stage_files(d, "06_采购合同", "*已用印*")
                      or stage_files(d, "07_付款", "*已用印*")):
                miss.append("合同未用印")
        if not stage_files(d, "07_付款", "付款单*"):
            miss.append("缺付款单")
        if not stage_files(d, "07_付款", "发票*", "*发票（*）*"):
            miss.append("缺发票")

        m02, m05, m06 = pick(cd, matter, "m02"), pick(cd, matter, "m05"), pick(cd, matter, "m06")
        paid = sum(float(t.get("amount") or 0) for t in m06 if t["status"] == "archived")
        accept = bool(stage_files(d, "08_验收资料", "*"))
        recv = bool(stage_files(d, "09_银行回单", "*")) or any(
            a.get("role") == "receipt" for t in m06 for a in qdb.artifacts(t["id"]))

        pinfo = moneyline.get(cd) or {}
        line = (f"{d.name}  齐套[{r['got']}/{r['total']}] "
                f"事项审批[{word(m02)}] 合同[{word(m05)}] "
                f"付款[{len(m06)}笔/已付{paid:.2f}] 验收[{'有' if accept else '无'}] "
                f"回单[{'有' if recv else '无'}] "
                f"主档:合同{pinfo.get('contract_amount') or '—'}/已付{pinfo.get('paid_total') or 0}")
        print(line + ("  ⚠ " + "；".join(miss) if miss else "  ✓齐备"))


def _norm_sup(s):
    return re.sub(r"(有限公司|经营部|商行|商店|店|厂|（个体工商户）|科|技)", "", str(s or ""))


def _match_payee_rows(sup, amt):
    """在队列的付款任务里按 收款方≈ + 金额±1.5 找事项 → [(qid, matter)]。

    台账退役后（2026-11-12）改为查 queue.db 的 m06 任务，用途同前：
    单据类回流时判断"这张发票/付款单属于哪个事项"。
    """
    from oa_common import queue_db as qdb
    try:
        a = float(str(amt).replace(",", ""))
    except (TypeError, ValueError):
        return []
    ns = _norm_sup(sup)
    out = []
    for t in qdb.list_tasks(kind="m06", limit=2000):
        p = t.get("payload") if isinstance(t.get("payload"), dict) else {}
        seller = _norm_sup(p.get("seller") or "")
        if not (ns and seller and (ns in seller or seller in ns)):
            continue
        try:
            ta = float(t.get("amount") or p.get("amount") or 0)
        except (TypeError, ValueError):
            continue
        if abs(ta - a) <= 1.5:
            out.append((t["id"], t["matter"]))
    return out


def _danju_usage(sup, amt):
    """兜底：从单据类库里按 供应商+金额 找发票用途（Lane B 无付款台账行时当事项名）。"""
    try:
        import sqlite3
        try:
            dj = Path(paths.DANJU_DB)
        except Exception:
            dj = None
        dbp = dj or (BASE / "danju" / "60_数据" / "单据.db")
        if not dbp.exists():
            return None
        conn = sqlite3.connect("file:" + str(dbp).replace(chr(92), "/") + "?mode=ro", uri=True)
        rows = conn.execute("SELECT usage, seller FROM invoices WHERE ROUND(amount)=ROUND(?)",
                            (float(amt),)).fetchall()
        conn.close()
        for usage, seller in rows:
            s1, s2 = _norm_sup(sup), _norm_sup(seller)
            if usage and s1 and (s1 in s2 or s2 in s1):
                return str(usage).strip()
    except Exception:
        pass
    return None


REFLOW_MIN_BYTES = 2048   # ~$ 锁件只有一两百字节；真实单据最小也有几 KB（2026-11-13）


def cmd_reflow(dry=False):
    """单据类产出回流：把 danju/20_输出 新产生的 付款单/验收单 按台账匹配改名投收件箱。
    匹配次序：付款台账(收款+金额) → 单据类发票用途兜底 → 人工。
    首次运行只登记存量（历史件不回流），此后仅新增文件参与。"""
    first_run = not REFLOW_LOG.exists() and not dry
    log = load_json(REFLOW_LOG, {})
    manual = []
    n_seed = 0
    for sub, mat in [("付款单", "付款单"), ("验收单", "验收资料"), ("发票", "发票")]:
        d = DANJU_OUT / sub
        if not d.is_dir():
            continue
        for f in sorted(d.iterdir()):
            if not f.is_file() or f.name.startswith("~$"):
                continue                     # Word/Excel 锁件：不是产物，绝不能当正式件
            if f.suffix.lower() not in (".pdf", ".xlsx", ".docx"):
                continue
            try:
                if f.stat().st_size < REFLOW_MIN_BYTES:
                    manual.append((f, f"疑似锁件/空文件（{f.stat().st_size} 字节）"))
                    continue
            except OSError:
                continue
            key = f"{sub}|{f.name}|{f.stat().st_size}"
            if key in log:
                continue
            import datetime as _d
            today = _d.date.today()
            if first_run and _d.date.fromtimestamp(f.stat().st_mtime) < today:
                log[key] = "seed存量"
                n_seed += 1
                continue
            m = re.search(r"_([1-9]\d{1,8})$", f.stem)     # 末尾金额段
            parts = f.stem.split("_")
            sup = ""
            if m and len(parts) >= 2:
                # 去掉大类前缀词，取真正的供应商段
                parts = [x for x in parts if x not in ("发票", "付款单", "验收单", "入库单扫描件", "申购单", "事项审批")]
                amt = m.group(1)
                for j in range(len(parts) - 1, 0, -1):
                    if parts[j] == "_" + amt or parts[j] == amt:
                        sup = parts[j - 1]
                        break
            else:
                amt = None
            if not (amt and sup and not sup.isdigit()):
                manual.append((f, "文件名解析不出供应商/金额"))
                continue
            src = f                                  # PDF优先：同目录或生成暂存里的同名PDF
            for cand in (f.parent / (f.stem + ".pdf"), paths.DANJU_PRINT / (f.stem + ".pdf")):
                if cand.exists():
                    src = cand
                    break
            hits = _match_payee_rows(sup, amt)
            uniq = sorted({mt for _, mt in hits})
            if not uniq:
                usage = _danju_usage(sup, amt)
                if usage:
                    uniq = [usage]
            try:                           # 交付区：转PDF+按事项合并（在用途兜底之后，口径一致）
                if dry:                    # 预览不落盘（2026-11-13 修：原来 dry 也写交付册）
                    print(f"  [交付] (dry-run) 将合并 {src.name} → "
                          f"{uniq[0] if len(uniq) == 1 else sup}")
                elif not _SELFTEST:        # 自测不写真实交付区与交付台账
                    from oa_common import deliver
                    deliver.stage(sub, [src], uniq[0] if len(uniq) == 1 else sup)
            except Exception as e:
                print("  [交付] 失败(不影响回流):", str(e)[:60])
            dst = None
            if len(uniq) == 1:
                tag = "" if hits else "（按发票用途）"
                dst = paths.INBOX / f"{mat}（{uniq[0]}）{src.suffix}"
                print(f"[回流] {f.name} -> {dst.name}{tag}")
                if not dry:
                    paths.INBOX.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(src), str(dst))
            else:
                manual.append((f, f"事项不唯一{uniq or '无命中'}"))
            if not dry and dst:
                log[key] = str(dst)
                save_json(REFLOW_LOG, log)
    if first_run:
        if not dry:
            save_json(REFLOW_LOG, log)
        print(f"首次初始化：登记存量 {n_seed} 件不回流（只登记基线），此后仅新增文件参与。"
              " 需要把某个存量件回流时，删除 state/danju_reflow.json 中对应行即可。")
    if manual and not first_run:
        print("— 以下需人工按「材料名（事项名）」命名后投收件箱 —")
        for f, why in manual:
            print(f"  {f.name}  ({why})")


def _split_code(code_or_folder):
    """把 '20261110001' / '20261110001-事项名' / 旧 '2026-005-事项名〔办结…〕' 归一成项目编号。

    2026-11-10：统一走 projcode.parse，新旧两种编号都认。
    """
    p = projcode.parse(code_or_folder.strip())
    return p["code"] if p else code_or_folder.strip()


def _sync_before_archive(code):
    """归档前把本项目在办任务的 OA 状态刷新一次（失败不影响归档）。"""
    try:
        tp = str(BASE / "tools")
        if tp not in sys.path:
            sys.path.insert(0, tp)
        import sync_oa_status as _sync
        todo = [t for t in _sync.stale_tasks() if (t.get("code") or "") == code]
        if not todo:
            return
        print(f"[sync] 归档前刷新 {len(todo)} 条 OA 状态…")
        _sync.sync(tasks=todo)
    except Exception as e:
        print(f"[sync] 跳过（不影响归档）：{type(e).__name__}: {e}")


def merge_signed_in_project(src, matter):
    """归档前把 07_付款 里的签字扫描件合成一份（用户确认 2026-11-13）。

    只合并带「签字/签章/扫描」标记的件；已有同名合并件则跳过（不覆盖）。
    合并成功才删分张——失败就当没发生，不影响归档。
    """
    src = Path(src)
    d = src / "07_付款"
    if not d.is_dir():
        return 0
    try:
        sys.path.insert(0, str(BASE / "tools"))
        import merge_signed as ms
    except Exception as e:
        print(f"    [签字件] 合并工具不可用：{str(e)[:60]}")
        return 0
    out = d / f"签字件（{matter}）.pdf"
    files = ms.collect(d, out.name)
    if not files:
        return 0
    if out.exists():
        print(f"    [签字件] 已有 {out.name}，本次跳过（分张 {len(files)} 件未动）")
        return 0
    try:
        pages = ms.merge(files, out)
    except Exception as e:
        print(f"    [签字件] 合并失败（不影响归档）：{str(e)[:80]}")
        return 0
    for f in files:
        try:
            f.unlink()
        except OSError:
            pass
    print(f"    [签字件] {len(files)} 件合成 {out.name}（{pages} 页），分张已删")
    return pages


def _done_dirs(year=None):
    """已完成区的项目夹列表。

    结构（用户确认 2026-11-25）：`20_项目\\已完成\\<年>\\<采购合同|日常采购>\\<项目>`，
    与 40_归档 的两个架同名；同时兼容未分架的旧结构 `已完成\\<年>\\<项目>`。
    """
    root = Path(paths.ARCHIVE) / "已完成"
    if not root.is_dir():
        return []
    out = []
    years = [root / year] if year else [y for y in sorted(root.iterdir()) if y.is_dir()]
    for y in years:
        if not y.is_dir():
            continue
        for sub in sorted(y.iterdir()):
            if not sub.is_dir():
                continue
            if sub.name in ("采购合同", "日常采购"):
                out.extend(d for d in sorted(sub.iterdir()) if d.is_dir())
            elif "-" in sub.name:
                out.append(sub)
    return out


def _find_done(code):
    """在已完成区按编号找项目夹（不分架层级）。"""
    for d in _done_dirs():
        if d.name == code or d.name.startswith(code + "-"):
            return d
    return None


def cmd_archive(code, reason="", undo=False, mark_paid=False, note=""):
    """双轨归档 / 取出。归档=记录/项目档案原地不动，从交付区组装定稿册进归档架 + 记台账卡片 +
    刷台账快照；取出=把定稿册移入 运行/state/归档取出回收 并删台账卡片行。全系统零删除。
    code 支持 2026-NNN 前缀或完整夹名。

    `mark_paid=True`：回单确实取不到时的人工出口——在项目夹 `09_银行回单\\` 写一份
    `人工确认已付.txt`，归档即按〔办结〕处理（用户确认 2026-11-17：看到银行回单即办结）。"""
    from oa_common import archive as arc
    code = _split_code(code)

    def locate(root, want):
        if not Path(root).is_dir():
            return None
        for d in sorted(Path(root).iterdir()):
            if d.is_dir() and (d.name == want or d.name.startswith(want + "-")):
                return d
        return None

    src = locate(paths.ARCHIVE, code)                       # 任务轨源夹（过程全量）
    old = next((x for x in (locate(r, code)
                            for r in (paths.ARCHIVED_SMALL, paths.ARCHIVED_LARGE)) if x), None)

    if undo:
        moved = arc.remove_browse_folder(code)
        if not moved:
            print("归档架里没有:", code)
            return 1
        # 项目夹从「已完成」区移回根部（2026-11-23 加，否则取出后夹子留在已完成里）
        try:
            _d = _find_done(code)
            if _d is not None:
                shutil.move(str(_d), str(Path(paths.ARCHIVE) / _d.name))
                print(f"  项目夹已移回 20_项目/{_d.name}")
        except Exception as e:
            print(f"  移回项目夹失败：{str(e)[:60]}")
        _archive_del_row(code)
        arc.refresh_snapshots()
        try:
            from oa_common import dashboard
            dashboard.build()
        except Exception:
            pass
        print(f"[取出] {code} 定稿册已移入 运行/state/归档取出回收（记录/项目档案未受影响），台账卡片行已删")
        return 0

    if not src and not old:
        print("项目档案里没有:", code)
        return 1
    folder = (src or old).name
    code2, matter = arc._code_matter(folder)
    if src:
        merge_signed_in_project(src, matter)     # 归档前先合并签字件（2026-11-13）
    if mark_paid:
        if not src:
            print("归档取出/无源夹，--paid 不适用")
            return 1
        stage = Path(src) / arc.RECEIPT_STAGE
        stage.mkdir(parents=True, exist_ok=True)
        mark = stage / arc.PAID_MARK
        mark.write_text(
            "人工确认已付\n"
            f"时间：{dt.datetime.now():%Y-%m-%d %H:%M}\n"
            f"说明：{note or '回单未能取到，人工确认款项已付'}\n",
            encoding="utf-8")
        print(f"[办结] 已写人工确认标记 → {arc.RECEIPT_STAGE}\\{arc.PAID_MARK}")
    amt = _shelf_amount(folder)
    big = projcode.is_big(amt)                # 阈值单点，与立项/归档架/m02 同一个
    shelf = paths.ARCHIVED_LARGE if big else paths.ARCHIVED_SMALL
    if old:                                                   # 换架/重归：先回收旧册
        arc.remove_browse_folder(code)
    # 2026-12-02（P1-06）：沿用上次归档的〔办结日期〕，避免「取出→再归档」把它刷成当天
    dest, files = arc.build_browse_folder(code, matter, amt, big,
                                          done_date=arc.last_done_date(code))
    _archive_write_row(shelf, f"{code}-{matter}", reason)
    snap = arc.refresh_snapshots()
    try:
        from oa_common import dashboard
        dashboard.build()
    except Exception:
        pass
    paid_ok = arc.is_paid(code, matter)
    print(f"[归档] {code} {matter} → {dest.parent.name}/{dest.name}（金额{amt if amt is not None else '未知,归日常'}）")
    print(f"  {'✓ 09_银行回单已有回单 → 办结' if paid_ok else '… 09_银行回单为空 → 归档·待付（末格已留回单待补占位）'}")
    print(f"  定稿册 {len(files)} 份（取自交付区）；台账快照刷新 {len(snap)} 项")
    if not paid_ok:
        print("  回单到后重跑 `archive " + code + "` 即自动补入回单并把本册升级为〔办结〕")
        print("  确实取不到回单：`archive " + code + " --paid --note \"原因\"` 写人工确认后按办结归档")

    # 已完成区（用户确认 2026-11-23、2026-11-25 改分架）：
    # 归档成功后把项目夹移到 `20_项目\已完成\<年>\<采购合同|日常采购>\`，
    # 与 40_归档 两个架同名、判据同为 2000 阈值；原件一份不动。
    try:
        if src:
            _yr = folder[:4]
            _shelf_name = "采购合同" if big else "日常采购"
            _done = Path(paths.ARCHIVE) / "已完成" / _yr / _shelf_name
            _done.mkdir(parents=True, exist_ok=True)
            _tgt = _done / folder
            if _tgt.exists():
                print(f"  已完成区已有同名夹，未移动：{_tgt}")
            else:
                shutil.move(str(src), str(_tgt))
                print(f"  项目夹已移入 已完成/{_yr}/{_shelf_name}/{folder}")
    except Exception as e:
        print(f"  移入已完成区失败（原件仍在 20_项目）：{str(e)[:80]}")
    return 0


def _shelf_amount(folder_name):
    """分架依据：主档合同金额 → 事项审批台账金额 → 申购需求台账，取到即用。"""
    try:
        from oa_common import moneyline
        code, matter = moneyline.code_from_path(folder_name)
        p = moneyline.get(code)
        if p and p.get("contract_amount"):
            return float(p["contract_amount"])
        # 项目卡兜底（2026-11-23）：主档/台账没登记时，卡上的合同额最准
        try:
            from oa_common import projcard as _pc
            _cands = [Path(paths.ARCHIVE) / folder_name]
            _d = _find_done(folder_name.split("-")[0])      # 已完成区可能已分架
            if _d is not None:
                _cands.append(_d)
            for _cand in _cands:
                if not _cand.is_dir():
                    continue
                _kv = _pc._parse(_pc.card_path(_cand))
                for _k in ("合同额", "预估金额", "事项审批额"):
                    _v = str(_kv.get(_k) or "").replace(",", "").strip()
                    if _v:
                        return float(_v)
        except Exception:
            pass
        from openpyxl import load_workbook
        for led, sheet, kcol, acol in (
                (paths.LEDGER_OA, "发起台账", 2, 4),
                (paths.LEDGER_SG, None, 1, None)):
            try:
                wb = load_workbook(led, read_only=True, data_only=True)
                ws = wb[sheet] if sheet else wb.active
                for row in ws.iter_rows(min_row=2, values_only=True):
                    kv = str(row[kcol - 1] or "")
                    if kv and (matter in kv or kv.startswith(matter)):
                        if acol:
                            v = row[acol - 1]
                            if v not in (None, ""):
                                wb.close()
                                return float(str(v).replace(",", ""))
                wb.close()
            except Exception:
                pass
    except Exception:
        pass
    return None


HDR_LARGE = ["编号", "创建时间", "事项名称", "事项类别", "供应商", "合同金额", "税率",
             "签订时间", "应付金额", "已付金额", "未付金额", "付款时间", "其他"]
HDR_SMALL = ["编号", "创建时间", "审批状态", "审批日期", "入库单单号", "付款", "供应商", "其他"]


def _danju_receipts(supplier, amounts):
    """从单据库按 供应商≈ + 金额≈ 找入库单号，返回 '单号、单号'；找不到返回 ''（不猜）。

    2026-11-12：归档卡片的「入库单单号」原来是空的。单据线（danju）把入库单
    解析进 `50_记录\数据库\单据.db` 的 receipts 表，这里按供应商 + 金额去对。
    金额必须对上一个（合同额或任一笔付款额），只对上供应商不算——宁可空着。
    """
    try:
        import sqlite3
        dbp = Path(paths.DANJU_DB)
        if not dbp.exists():
            return ""
        refs = []
        for x in amounts:
            try:
                refs.append(round(float(x), 2))
            except (TypeError, ValueError):
                continue
        if not refs:
            return ""
        ns = _norm_sup(supplier)
        if not ns:
            return ""
        conn = sqlite3.connect("file:" + str(dbp).replace(chr(92), "/") + "?mode=ro", uri=True)
        rows = conn.execute("SELECT receipt_id, supplier, total FROM receipts").fetchall()
        conn.close()
        hits = []
        for rid, sup, total in rows:
            s2 = _norm_sup(sup)
            if not (s2 and (ns in s2 or s2 in ns)):
                continue
            try:
                t = round(float(total), 2)
            except (TypeError, ValueError):
                continue
            if any(abs(t - r) <= 1.0 for r in refs):
                hits.append(str(rid).strip())
        return "、".join(sorted(set(h for h in hits if h))[:5])
    except Exception:
        return ""


def _collect_info(folder_name):
    """按用户口径汇集归档行：创建时间=事项审批发起；类别仅 采购类/服务类。

    2026-11-12 起数据源改为 queue.db（台账已退役）：
      审批状态/日期 ← m02 任务（优先 payload.oa_status，即从 OA 回读的状态）
      合同金额/供应商 ← m05 任务
      已付/付款时间 ← m06 里已归档（回单到）的任务
    """
    from oa_common import moneyline, queue_db as qdb
    code, matter = moneyline.code_from_path(folder_name)
    info = dict(code=code, matter=matter, created="", category="采购类",
                supplier="", contract_amt="", tax="", pay_amt="", paid="", unpaid="",
                pay_times="", appr_status="", appr_date="", receipts="")
    nrm = lambda s: re.sub(r"[\s（）()]", "", str(s or ""))
    nm = nrm(matter)

    def payload(t):
        return t.get("payload") if isinstance(t.get("payload"), dict) else {}

    def mine(t):
        """这条任务属于本项目：编号一致，或没编号时按事项名包含。"""
        tc = str(t.get("code") or "")
        if code and tc:
            return tc == code
        tm = nrm(t.get("matter"))
        return bool(nm and tm and (nm in tm or tm in nm))

    tasks = [t for t in qdb.list_tasks(limit=5000) if mine(t)]
    groups = {}
    for t in tasks:
        groups.setdefault(t["kind"], []).append(t)

    m02 = sorted(groups.get("m02", []), key=lambda x: x.get("created_at") or "")
    if m02:
        t = m02[0]
        p = payload(t)
        info["created"] = str(t.get("created_at") or "")[:10]
        oa = str(p.get("oa_status") or "").strip()
        info["appr_status"] = oa or (labels.status_cn(t["status"]) + "（未回读）")
        info["appr_date"] = str(p.get("oa_status_at") or t.get("updated_at") or "")[:10]
        cat = str(p.get("事项类型") or p.get("category") or "")
        info["category"] = "服务类" if "服务" in cat else "采购类"
        if t.get("amount"):
            info["pay_amt"] = str(t["amount"])

    m05 = sorted(groups.get("m05", []), key=lambda x: x.get("created_at") or "")
    if m05:
        t = m05[0]
        p = payload(t)
        info["contract_amt"] = str(t.get("amount") or p.get("amount") or "")
        info["supplier"] = str(p.get("party_b") or "")
        if "服务" in str(p.get("scene") or ""):
            info["category"] = "服务类"

    m06 = groups.get("m06", [])
    if m06:
        info["supplier"] = info["supplier"] or str(payload(m06[0]).get("seller") or "")
        done = [t for t in m06 if t["status"] == "archived"]
        if done:
            try:
                info["paid"] = round(sum(float(t.get("amount") or 0) for t in done), 2)
            except (TypeError, ValueError):
                pass
            info["pay_times"] = "、".join(sorted({str(t.get("updated_at") or "")[:10]
                                                 for t in done if t.get("updated_at")}))
        if not info["contract_amt"]:
            amts = [t.get("amount") for t in m06 if t.get("amount")]
            if amts:
                info["contract_amt"] = str(amts[0])

    try:                                    # 金额链主档兜底（税率、差额、服务类判定）
        p = moneyline.get(code)
        if p:
            info["contract_amt"] = info["contract_amt"] or str(p.get("contract_amount") or "")
            if info["paid"] == "":
                info["paid"] = str(p.get("paid_total") or "")
            if p.get("gap") is not None and info["contract_amt"]:
                info["unpaid"] = p["gap"]
            if p.get("category") and "服务" in str(p["category"]):
                info["category"] = "服务类"
            info["tax"] = p.get("tax") or ""
            if not info["pay_amt"]:
                info["pay_amt"] = str(p.get("appr_amount") or p.get("contract_amount")
                                      or p.get("est_amount") or "")
    except Exception:
        pass

    if not info["receipts"]:            # 入库单号：供应商 + 金额 去单据库对（对不上就空着）
        info["receipts"] = _danju_receipts(
            info["supplier"],
            [info["contract_amt"], info["pay_amt"]] + [t.get("amount") for t in m06])
    return info


def _archive_write_row(shelf_dir, folder_name, reason):
    """写两张分身（归档/ + 记录/台账/），同编号换架自动迁行。"""
    from openpyxl import Workbook, load_workbook
    large = str(shelf_dir).startswith(str(paths.ARCHIVED_LARGE))
    hdr = HDR_LARGE if large else HDR_SMALL
    sheet = "采购合同" if large else "日常采购"
    info = _collect_info(folder_name)
    vals = dict(编号=info["code"], 创建时间=info["created"], 事项名称=info["matter"],
                事项类别=info["category"], 供应商=info["supplier"],
                合同金额=info["contract_amt"], 税率=info["tax"], 签订时间=now()[:10],
                应付金额=info["contract_amt"] or info["pay_amt"], 已付金额=info["paid"],
                未付金额=info["unpaid"], 付款时间=info["pay_times"],
                其他=reason or "办结归档", 审批状态=info["appr_status"],
                审批日期=info["appr_date"], 入库单单号=info["receipts"],
                付款=info["pay_amt"])
    for led in paths.ARCHIVE_LOGS:
        wb = load_workbook(led) if led.exists() else Workbook()
        if "Sheet" in wb.sheetnames:
            wb.remove(wb["Sheet"])
        ws = wb[sheet] if sheet in wb.sheetnames else wb.create_sheet(sheet)
        if ws.max_row == 0 or ws.cell(1, 1).value != "编号":
            ws.append(hdr)
        key = str(info["code"])
        tgt_r = None
        for rr in range(2, ws.max_row + 1):
            if str(ws.cell(rr, 1).value or "").strip() == key:
                tgt_r = rr
                break
        r = tgt_r or ws.max_row + 1
        for i, h in enumerate(hdr, 1):
            ws.cell(r, i, vals.get(h, ""))
        other = "日常采购" if large else "采购合同"
        if other in wb.sheetnames:
            w2 = wb[other]
            for rr in range(w2.max_row, 1, -1):
                if str(w2.cell(rr, 1).value or "").strip() == key:
                    w2.delete_rows(rr)
        led.parent.mkdir(parents=True, exist_ok=True)
        wb.save(led)
    print(f"[归档台账] {sheet}/{info['code']} {info['matter']} 已记行")


def _archive_del_row(folder_name):
    from openpyxl import load_workbook
    code = "-".join(folder_name.split("-")[:2])
    for led in paths.ARCHIVE_LOGS:
        if not led.exists():
            continue
        wb = load_workbook(led)
        for sheet in wb.sheetnames:
            ws = wb[sheet]
            for rr in range(ws.max_row, 1, -1):
                if str(ws.cell(rr, 1).value or "").strip() == code:
                    ws.delete_rows(rr)
        wb.save(led)


def cmd_status():
    qdb.init(QDB)
    print("== 队列（queue.db）==")
    st = qdb.stats(path=QDB)["status"]
    for k, v in sorted(st.items()):
        print(f"  {labels.status(k)}: {v}")
    for q in qdb.list_tasks(limit=200, path=QDB):
        if q["status"] in ("queued", "failed", "needs_human"):
            p = q.get("payload") if isinstance(q.get("payload"), dict) else {}
            print(f"  [{labels.status(q['status'])}] {labels.kind(q['kind'])} {q['matter']}"
                  f" row={p.get('row')} {(q.get('last_err') or '')[:60]}")
    try:                                    # OA 状态陈旧提醒（2026-11-12）
        tp = str(BASE / "tools")
        if tp not in sys.path:
            sys.path.insert(0, tp)
        import sync_oa_status as _sync
        n_stale = len(_sync.stale_tasks())
        if n_stale:
            print(f"OA 状态待刷新: {n_stale} 条（python oa.py sync --only-stale）")
    except Exception:
        pass
    try:                                    # 待生成申购单的需求（2026-11-12）
        pend = qdb.list_demands(status="imported", path=QDB)
        if pend:
            print(f"待生成申购单: {len(pend)} 单（python oa.py sg）")
    except Exception:
        pass
    # 用集合去重：新架构里 INBOX 与 SG_INBOX 是同一个 10_投料（否则数量算两遍）
    n_box = sum(len([f for f in d.iterdir() if f.is_file()])
                for d in {paths.INBOX, paths.SG_INBOX} if d.is_dir())
    def _n(d):
        return sum(1 for f in d.rglob("*") if f.is_file()) if d.is_dir() else 0
    print(f"收件箱待收料: {n_box} 个文件")
    print(f"投料复核区: 未识别 {_n(PENDING_DIR)} / 内容幂等 {_n(DUP_DIR)} / 收件异常 {_n(EXCEPT_DIR)}"
          f"　（{REVIEW_DIR}）")


def main():
    utf8_console()
    ap = argparse.ArgumentParser(description="收件导流器：立即归档、攒批发草稿")
    ap.add_argument("cmd", choices=["scan", "run", "flush", "status", "verify", "reflow", "deliver", "archive"])
    ap.add_argument("--inbox", default=str(paths.INBOX))
    ap.add_argument("--archive-root", default=None, help="覆盖项目档案根（自测用）")
    ap.add_argument("--only", default="", help="flush 只跑这些类型，逗号分隔，如 m05,m06")
    ap.add_argument("--batch", default="", help="flush 只发这一批（收料回执/status 里有批次号）")
    ap.add_argument("--no-gate", action="store_true", help="跳过跑前门禁（默认先查锁件/陈旧件/备份）")
    ap.add_argument("--code", default="", help="只发这个项目编号（巡检按项目放行用）")
    ap.add_argument("--check", action="store_true", help="只判附件齐不齐，不发草稿、不改状态")
    ap.add_argument("--project", default="", help="verify 只看某个项目编号")
    ap.add_argument("--dry-run", action="store_true", help="reflow 只预览不投递")
    ap.add_argument("--selftest", action="store_true", help="run 时不写正式台账")
    ap.add_argument("--reason", default="", help="归档原因")
    ap.add_argument("--undo", action="store_true", help="归档取出")
    ap.add_argument("--paid", action="store_true",
                    help="archive：回单取不到时人工确认已付，写 09_银行回单\\人工确认已付.txt")
    ap.add_argument("--note", default="", help="archive --paid 的说明（写进确认文件）")
    a = ap.parse_args()
    if a.selftest:   # 自测：队列/复核/回单/danju入口全部指到临时区，绝不碰真实数据
        global EXCEPT_DIR, DUP_DIR, PENDING_DIR, REVIEW_DIR, QDB, LOG_F, RECV_DIR, DANJU_IN, SUPPLIER_DIR
        troot = Path(a.archive_root or (paths.STATE / "intake_selftest"))
        troot.mkdir(parents=True, exist_ok=True)
        REVIEW_DIR = troot
        SUPPLIER_DIR = troot / "供应商档案"
        EXCEPT_DIR = troot / "收件异常"
        DUP_DIR = troot / "内容幂等"
        PENDING_DIR = troot / "未识别"
        QDB = troot / "queue.db"
        LOG_F = troot / "intake_log.jsonl"
        RECV_DIR = troot / "转账回单"
        DANJU_IN = troot / "danju_10_输入"
        a.archive_root = str(troot / "采购项目档案")
    if a.archive_root:
        paths.ARCHIVE = Path(a.archive_root)
    only = [x.strip() for x in a.only.split(",") if x.strip()] or None
    # 扫描目录：投料口(输入) + 发起收件箱，去重；自测只扫传入的临时口
    scan_dirs = [Path(a.inbox)]
    if not a.selftest and Path(paths.SG_INBOX).resolve() != Path(a.inbox).resolve():
        scan_dirs.append(Path(paths.SG_INBOX))
    if a.cmd == "scan":
        for d in scan_dirs:
            cmd_scan(d)
    elif a.cmd == "run":
        for d in scan_dirs:
            cmd_scan(d, live=True, ledger_mode="copy" if a.selftest else "real")
    elif a.cmd == "flush":
        cmd_flush(only, batch=(a.batch or None), gate=not a.no_gate, code=a.code, check=a.check)
    elif a.cmd == "verify":
        cmd_verify(a.project or None)
    elif a.cmd == "reflow":
        cmd_reflow(dry=a.dry_run)
    elif a.cmd == "deliver":
        cmd_reflow(dry=a.dry_run)          # 复用扫描：新文件即交付+回流
    elif a.cmd == "archive":
        sys.exit(cmd_archive(a.project.strip().rstrip("/\\").split("\\")[-1],
                             a.reason, a.undo, a.paid, a.note))
    else:
        cmd_status()


if __name__ == "__main__":
    main()
