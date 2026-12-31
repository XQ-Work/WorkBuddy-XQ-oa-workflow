# -*- coding: utf-8 -*-
"""生成付款申请单（xlsx + pdf），从 `danju/一键生成.py` 第 14 步原样抽出。

为什么抽：一键生成.py 是线性脚本（1~1800 行一路跑到底），没法只调付款单那一段；
发票入库后想自动出付款单，就得把这段独立出来。**逻辑一行未改**，只把上游变量换成参数。

⚠ 大写金额那段（si[13] 重建）有历史回退记录，改动前先看原文注释，别"优化"。
  关键口径：宋体12加粗只给数字和 ￥；￥ 占最高有效位左一格；最高位以上留空不写零；
  D3 日期任何情况下留空（由经办人手填）。
"""
from __future__ import annotations

import os
import re
import shutil
import zipfile
from pathlib import Path

from lxml import etree


def _rmb_upper(amount):
    """金额转中文大写（≥十万的降级用）。与一键生成.py 保持一致的算法。"""
    digits = "零壹贰叁肆伍陆柒捌玖"
    units = ["", "拾", "佰", "仟", "万", "拾", "佰", "仟", "亿", "拾", "佰", "仟"]
    n = int(round(amount))
    if n == 0:
        return "零元整"
    s, i = "", 0
    while n > 0:
        s = digits[n % 10] + units[i] + s
        n //= 10
        i += 1
    s = s.replace("零拾", "零").replace("零佰", "零").replace("零仟", "零")
    while "零零" in s:
        s = s.replace("零零", "零")
    s = s.rstrip("零")
    return s + "元整"


def make_usage(project_short, amount, prepay=False):
    """用途栏文案（用户 2026-11-21 定）。

    ≥2000：项目名 + 合同付款      → 池体护栏门合同付款
    <2000：项目名                  → 维修配件
    预付款：项目名 + 预付款        → 池体护栏门预付款

    不再写「购买XX」——那是品名描述，付款单要的是事项。
    """
    a = float(amount or 0)
    base = (project_short or "").strip()
    if prepay:
        return f"{base}预付款"
    if a >= 2000:
        return f"{base}合同付款"
    return base


def lookup_supplier(keyword):
    """从「付款单数据库.xlsx」查供应商信息。返回 dict 或 None。

    列位（与 一键生成.py 一致，0-based）：
      1 供应商名 | 2 联系人 | 3 账号 | 4 开户行 | 5 电话 | 7 汇入地点 | 9 单位名称
    汇入地点是原始值（如「湖北 省 /自治区  荆州 市」），**不要自己简化**——
    付款单上就按这个印。
    """
    import openpyxl
    db = Path(__file__).resolve().parents[2] / "60_系统" / "模板" / "03_单据类" / "付款单数据库.xlsx"
    if not db.exists() or not keyword:
        return None
    wb = openpyxl.load_workbook(db, data_only=True)
    ws = wb[wb.sheetnames[0]]
    SUFFIX = ("公司", "经营部", "厂", "店", "商行", "中心", "个体", "合作社", "部")
    rows = list(ws.iter_rows(min_row=2, values_only=True))
    # 先找名字完全相等的（库里有「荆州区昌顺…」和「荆州市沙市区昌顺…（个体工商户）」两行，
    # 模糊匹配会先命中前者，但发票上是后者，取错了人）
    for row in rows:
        cells = [str(c).strip() if c is not None else "" for c in row]
        for c in cells[:10]:
            if c and c == keyword.strip():
                wb.close()
                return {"供应商": c, "联系人": "", "账号": cells[3],
                        "开户行": cells[4], "电话": cells[5], "汇入地点": cells[7]}

    hit = None
    for row in rows:
        cells = [str(c).strip() if c is not None else "" for c in row]
        if len(cells) < 10:
            continue
        # 供应商名不一定在哪列：模板行在第 10 列，实际行在第 3 列。
        # 按「带机构后缀且最长」那列认。
        cand = ""
        for c in cells[:10]:
            if any(c.endswith(x) for x in SUFFIX) and len(c) >= 4 and len(c) > len(cand):
                cand = c
        if not cand:
            continue
        # 匹配分三级（用户 2026-11-21：发票名与库名常不一致）
        #   ① 互相包含
        #   ② 去掉行政区划与「个体工商户」等后缀后比较核心名
        #   ③ 核心名有 ≥4 字公共子串（昌顺五金 vs 昌顺五金电器经营部）
        def _core(x):
            x = re.sub(r"^[\u4e00-\u9fa5]{2,4}(省|市|自治区)?", "", x)
            x = re.sub(r"^[\u4e00-\u9fa5]{1,4}(区|县|市)", "", x)
            x = re.sub(r"[（(].*?[）)]", "", x)
            x = re.sub(r"(个体工商户|有限责任公司|有限公司|经营部|商行|门市部|厂)$", "", x)
            return x.strip()

        def _hit(a, b):
            if not a or not b:
                return 0
            if a in b or b in a:
                return 3
            ca, cb = _core(a), _core(b)
            if ca and cb and (ca in cb or cb in ca):
                return 2
            # 最长公共子串 ≥4 就算同一家
            best = 0
            for i in range(len(ca)):
                for j in range(i + 4, len(ca) + 1):
                    if ca[i:j] in cb:
                        best = max(best, j - i)
            return 1 if best >= 4 else 0

        joined = "".join(cells[:10])
        score = max(_hit(keyword, cand), _hit(keyword, joined))
        if score:
            hit = {"供应商": cand, "联系人": "", "账号": cells[3],
                   "开户行": cells[4], "电话": cells[5], "汇入地点": cells[7]}
            break
    wb.close()
    return hit


def build(amount, usage, supplier_full, supplier_short, account="", bank="",
          location="", phone="", tpl=None, out_xlsx_dir=None, out_pdf_dir=None):
    """填一张付款申请单。返回 (xlsx路径, pdf路径或None)。"""
    tpl = Path(tpl or (Path(__file__).resolve().parents[2] / "60_系统" / "模板" / "03_单据类" / "付款单模板.xlsx"))
    data = Path(__file__).resolve().parents[2]
    out_xlsx_dir = Path(out_xlsx_dir or (data / "30_打印"))
    out_pdf_dir = Path(out_pdf_dir or (data / "30_打印"))
    out_xlsx_dir.mkdir(parents=True, exist_ok=True)
    out_pdf_dir.mkdir(parents=True, exist_ok=True)
    unpacked = str(data / "50_记录" / "生成暂存" / "_pay_tpl")
    pdf_path = None
    # 每张发票重新解包模板
    if os.path.exists(unpacked): shutil.rmtree(unpacked)
    with zipfile.ZipFile(tpl, 'r') as zf:
        zf.extractall(unpacked)

    NS_SS = 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'
    ss_path = os.path.join(unpacked, "xl", "sharedStrings.xml")
    tree = etree.parse(ss_path)
    root = tree.getroot()
    ssts = root.findall("{%s}si" % NS_SS)

    cn_digits = ["零","壹","贰","叁","肆","伍","陆","柒","捌","玖"]
    from copy import deepcopy
    _si13 = ssts[13]
    _runs_orig = _si13.findall("{%s}r" % NS_SS)
    _XML_SP = "{http://www.w3.org/XML/1998/namespace}space"

    def _rpr_of(run):
        rpr = run.find("{%s}rPr" % NS_SS) if run is not None else None
        return deepcopy(rpr) if rpr is not None else None

    _rPr_label = _rpr_of(_runs_orig[0]) if len(_runs_orig) > 0 else None
    _rPr_unit = _rpr_of(_runs_orig[2]) if len(_runs_orig) > 2 else None
    _rPr_num = _rpr_of(_runs_orig[15]) if len(_runs_orig) > 15 else None

    def _strong_rpr():
        # 宋体·12号·加粗；元素名/顺序/无命名空间属性须与模板原写法一致，否则 Excel 拒开
        rpr = etree.Element("{%s}rPr" % NS_SS)
        etree.SubElement(rpr, "{%s}b" % NS_SS)
        sz = etree.SubElement(rpr, "{%s}sz" % NS_SS); sz.set("val", "12")
        rf = etree.SubElement(rpr, "{%s}rFont" % NS_SS); rf.set("val", "宋体")
        cs = etree.SubElement(rpr, "{%s}charset" % NS_SS); cs.set("val", "134")
        return rpr

    # ══════════════════════════════════════════════════════════════════
    # ⚠⚠ 反复回退点·付款单“付款金额(大写)”行格式 —— 每次改模板/迁移/重新部署后必须回归验证 ⚠⚠⚠
    # 定稿口径（勿改，2026-10 与用户敲定）：
    #   1) 大写数字 与 结尾小写金额(￥xxx.00) 一律 宋体12·加粗；单位/标签(仟佰拾万元角分/万) 细体。
    #   2) ￥ 单独占“最高有效位左一格”，且每个数字都写在【自己单位标签的左侧】（值在前、单位在后）：
    #      如 600→仟格￥、佰格陆（成品串“拾 万 ￥ 仟 陆 佰”）；仟为最高位的四位数(如8390)时￥占万格，
    #      成品串必须是“拾 ￥ 万 壹 仟”——￥在“万”标签左侧。若写成“拾 万 ￥壹 仟”即为回退（￥挤进仟格、与数字粘连）。
    #   3) 最高位以上的格留空，绝不写“零”占位。
    #   4) ⚠ 付款单“日期”(D3 的“年 月 日”)任何情况下都留空，由经办人手填——生成器绝不写日期。
    # 历史坑：¥ 曾错挤进数字格(￥陆)/或卡在万位、千位误写零、小写漏加粗——已多次返工。
    # 验证：跑完用 pymupdf 提取该行文本比对，或渲染成图肉眼核。
    # ══════════════════════════════════════════════════════════════════
    amount_int = int(round(amount * 100))
    yuan, jiao, fen = amount_int // 100, (amount_int % 100) // 10, amount_int % 10
    num_txt = "%.2f" % amount
    _units = [" 仟 ", " 佰 ", " 拾 ", " 元 ", " 角 ", " 分  "]
    segs = []  # (text, kind)  kind: label | unit | rmb | num
    digits = None
    if yuan < 10000:
        # 整数≤4位：万位空，¥ 紧跟最高有效位（仟/佰/拾/元）前，其上位留空不写零
        segs.append(("付款金额(大写):     仟   佰  拾 ", "label"))
        digits = [yuan // 1000, (yuan % 1000) // 100, (yuan % 100) // 10, yuan % 10, jiao, fen]
        hi = next((k for k in range(4) if digits[k] != 0), 3)   # 最高有效位下标(元位兜底)
        if hi == 0:
            segs.append(("￥", "rmb"))                          # 仟为最高位：￥占万格，必须写在"万"标签左侧
        segs.append((" 万 ", "unit"))
        for k in range(6):
            if k < hi - 1:
                segs.append(("    ", "num"))                    # 更左的高位留空
            elif k == hi - 1:
                segs.append(("￥", "rmb"))                      # ￥占最高位左一格
            else:
                segs.append((cn_digits[digits[k]], "rmb"))      # 最高位及其右逐格填
            segs.append((_units[k], "unit"))
        segs.append(("￥ ", "rmb"))
        digits = None   # 本分支已逐格填好，跳过下方通用填充（避免重复）
    elif yuan < 100000:
        # 有万位(1万~9.99万)：行首￥前移进标签空档，￥后填万位，再仟佰拾元角分
        segs.append(("付款金额(大写):     仟   佰 ", "label"))
        segs.append(("￥", "rmb"))
        segs.append((" 拾 ", "unit"))
        segs.append((cn_digits[yuan//10000], "rmb"))
        segs.append((" 万 ", "unit"))
        digits = [(yuan%10000)//1000, (yuan%1000)//100, (yuan%100)//10, yuan%10, jiao, fen]
    else:
        # 超出模板格位(≥十万)：降级为整串大写，仍走宋体12加粗
        segs.append(("付款金额(大写):     ", "label"))
        segs.append((_rmb_upper(amount), "rmb"))
        segs.append(("  ￥ ", "rmb"))

    if digits is not None:
        for dv, u in zip(digits, _units):
            segs.append((cn_digits[dv], "rmb"))
            segs.append((u, "unit"))
        segs.append(("￥ ", "rmb"))
    segs.append((num_txt, "rmb"))   # 小写金额也加粗（宋体12）

    # 重建 si[13] 的 run 序列（只给“大写数字/￥”套宋体12加粗，其余沿用模板原样式）
    for r in _runs_orig:
        _si13.remove(r)
    _kind_rpr = {"label": _rPr_label, "unit": _rPr_unit, "num": _rPr_num}
    for text, kind in segs:
        r = etree.SubElement(_si13, "{%s}r" % NS_SS)
        if kind == "rmb":
            r.append(_strong_rpr())
        else:
            base = _kind_rpr.get(kind)
            if base is not None:
                r.append(deepcopy(base))
        t = etree.SubElement(r, "{%s}t" % NS_SS)
        t.text = text
        t.set(_XML_SP, "preserve")

    def add_ss(text):
        si = etree.SubElement(root, "{%s}si" % NS_SS)
        r = etree.SubElement(si, "{%s}r" % NS_SS)
        t = etree.SubElement(r, "{%s}t" % NS_SS)
        t.text = text
        t.set("{http://www.w3.org/XML/1998/namespace}space", "preserve")
        return len(root.findall("{%s}si" % NS_SS)) - 1

    idx_usage = add_ss(usage)
    idx_supplier = add_ss(supplier_full)
    idx_account = add_ss(account)
    idx_bank = add_ss(bank)
    idx_location = add_ss(location)
    idx_phone = add_ss(phone)

    tree.write(ss_path, xml_declaration=True, encoding="UTF-8", standalone=True)
    with open(ss_path, "r", encoding="utf-8") as f:
        content = f.read()
    total_ss = len(root.findall("{%s}si" % NS_SS))
    content = re.sub(r'count="\d+"', 'count="%d"' % total_ss, content)
    content = re.sub(r'uniqueCount="\d+"', 'uniqueCount="%d"' % total_ss, content)
    with open(ss_path, "w", encoding="utf-8") as f:
        f.write(content)

    sheet_path = os.path.join(unpacked, "xl", "worksheets", "sheet1.xml")
    tree = etree.parse(sheet_path)
    root = tree.getroot()
    for cell_ref, ss_idx in [("H4", idx_usage), ("G7", idx_supplier), ("G8", idx_account), ("J8", idx_bank), ("G9", idx_location), ("K9", idx_phone)]:
        c = root.find('.//{%s}c[@r="%s"]' % (NS_SS, cell_ref))
        if c is not None:
            c.set("t", "s")
            for ch in list(c): c.remove(ch)
            v = etree.SubElement(c, "{%s}v" % NS_SS)
            v.text = str(ss_idx)
    tree.write(sheet_path, xml_declaration=True, encoding="UTF-8", standalone=True)

    output_name = f"付款单（{supplier_short}-金额：{amount:.0f}）.xlsx"
    output_xlsx = os.path.join(out_xlsx_dir, output_name)
    with zipfile.ZipFile(output_xlsx, 'w', zipfile.ZIP_DEFLATED) as zf:
        for dp, dn, fn in os.walk(unpacked):
            for f in fn:
                fp = os.path.join(dp, f)
                zf.write(fp, os.path.relpath(fp, unpacked))
    print("  付款单xlsx: %s" % output_name)

    try:
        import win32com.client
        xl = win32com.client.DispatchEx("Excel.Application")
        xl.DisplayAlerts = False
        wb = xl.Workbooks.Open(os.path.abspath(output_xlsx))
        pdf_path = os.path.abspath(os.path.join(out_pdf_dir, output_name.replace(".xlsx", ".pdf")))
        # 2026-11-27：Excel COM 不接受相对路径输出，静默报「无法保存该文档」。
        wb.ExportAsFixedFormat(0, pdf_path)
        wb.Close(False)
        xl.Quit()
        print("  付款单PDF: %s" % os.path.basename(pdf_path))
    except Exception as e:
        print("  付款单PDF导出失败(COM): %s，稍后用 80_工具\to_pdf.py 补转" % str(e)[:60])

    # 验证
    print("  --- 验证 ---")
    try:
        import openpyxl
        wb2 = openpyxl.load_workbook(output_xlsx)
        ws2 = wb2["付款申请单"] if "付款申请单" in wb2.sheetnames else wb2.active
        for label, ref, exp in [("H4用途","H4",usage), ("G7收款单位","G7",supplier_full),
                                ("G8账号","G8",account), ("J8开户行","J8",bank),
                                ("G9地点","G9",location), ("K9电话","K9",phone)]:
            act = str(ws2[ref].value or "").strip()
            if act != str(exp).strip():
                print(f"    {label}: 期望[{exp}] 实际[{act}]")
        wb2.close()
    except Exception as e:
        print(f"    校验跳过：{str(e)[:50]}")

    return output_xlsx, (pdf_path if os.path.exists(pdf_path) else None)
