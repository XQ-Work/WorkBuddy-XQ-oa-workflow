# -*- coding: utf-8 -*-
"""从数据库重建采购台账与验收单 docx。

背景：上一轮跑批存在两处缺陷——台账月份按"第一条记录"归类导致 8 月单据
全部写进 7 月页；验收单漏填"入库单号/供货单位"表头行且漏掉 CGSH202608130006。
本脚本以数据库（已逐张与原图核读一致）为唯一数据源重建全部输出。

用法：python 90_临时\\_rebuild.py
仅生成 台账 xls 与 验收单 docx；PDF 由 80_工具\\to_pdf.py 另行转换。
"""
import os
import shutil
import sys
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import paths
import db
import naming

import xlrd
from xlutils import copy as xcopy
from xlwt import Font, XFStyle
from lxml import etree

NS_W = 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'
XML_NS = 'http://www.w3.org/XML/1998/namespace'


def qn_w(tag):
    if ':' in tag:
        prefix, local = tag.split(':', 1)
        return '{%s}%s' % (NS_W, local)
    return '{%s}%s' % (NS_W, tag)


def set_cell_text(tc, text):
    p = tc.find(qn_w('w:p'))
    if p is None:
        return
    runs = p.findall(qn_w('w:r'))
    t_elems = [r.find(qn_w('w:t')) for r in runs]
    t_elems = [t for t in t_elems if t is not None]
    if t_elems:
        t_elems[0].text = text
        t_elems[0].set('{%s}space' % XML_NS, 'preserve')
        r_elem = t_elems[0].getparent()
        rpr = r_elem.find(qn_w('w:rPr'))
        if rpr is None:
            rpr = etree.SubElement(r_elem, qn_w('w:rPr'))
        rf = rpr.find(qn_w('w:rFonts'))
        if rf is None:
            rf = etree.SubElement(rpr, qn_w('w:rFonts'))
        rf.set(qn_w('ascii'), '宋体')
        rf.set(qn_w('hAnsi'), '宋体')
        rf.set(qn_w('eastAsia'), '宋体')
        for extra_t in t_elems[1:]:
            extra_t.text = ''
    else:
        r = p.find(qn_w('w:r'))
        if r is None:
            r = etree.SubElement(p, qn_w('w:r'))
        t = etree.SubElement(r, qn_w('w:t'))
        t.text = text
        t.set('{%s}space' % XML_NS, 'preserve')
        rpr = r.find(qn_w('w:rPr'))
        if rpr is None:
            rpr = etree.SubElement(r, qn_w('w:rPr'))
        rf = rpr.find(qn_w('w:rFonts'))
        if rf is None:
            rf = etree.SubElement(rpr, qn_w('w:rFonts'))
        rf.set(qn_w('ascii'), '宋体')
        rf.set(qn_w('hAnsi'), '宋体')
        rf.set(qn_w('eastAsia'), '宋体')


def _to_print_pdf(docx_path):
    """生成件转 PDF 进 30_打印\\<年>\\<YYYYMMDD>\\（2026-12-02）。

    统一走 tools/docx2pdf.py（内部 DispatchEx + 只读打开，不接管用户已开的 Word）。
    """
    import datetime
    import subprocess
    try:
        src = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        tool = os.path.join(src, "tools", "docx2pdf.py")
        if not os.path.exists(tool):
            print("    [打印] 缺 docx2pdf.py，跳过 PDF")
            return None
        try:
            sys.path.insert(0, src)
            from oa_common.pyexe import py_exe
            py = py_exe()
        except Exception:
            py = sys.executable
        day = datetime.date.today()
        outdir = os.path.join(paths.PRINT_DIR, "%d" % day.year,
                              "%d%02d%02d" % (day.year, day.month, day.day))
        os.makedirs(outdir, exist_ok=True)
        out = os.path.join(outdir, os.path.splitext(os.path.basename(docx_path))[0] + ".pdf")
        subprocess.run([py, tool, docx_path, out], capture_output=True, timeout=300)
        if os.path.exists(out):
            print("    [打印] %s" % out)
            return out
        print("    [打印] 未产出 PDF（Word 组件可能被拦），可手动跑 tools/docx2pdf.py")
    except Exception as e:
        print("    [打印] 转换异常：%s" % str(e)[:70])
    return None


def main():
    receipt_ids = sorted(db.receipt_ids(),
                         key=lambda rid: (db.get_receipt(rid)["date"], rid))
    print("数据库入库单 %d 单: %s" % (len(receipt_ids), ", ".join(receipt_ids)))

    all_records = []
    all_receipts = []
    for rid in receipt_ids:
        data = db.get_receipt(rid)
        for it in data["items"]:
            all_records.append({
                "code": it.get("code", ""), "name": it["name"],
                "spec": it.get("spec", ""), "unit": it["unit"],
                "qty": it["qty"], "price": it.get("price", 0),
                "amount": it.get("amount", 0), "date": data["date"],
                "receipt": rid, "supplier": data["supplier"], "reason": ""})
        all_receipts.append({
            "id": rid, "date": data["date"],
            "supplier_short": data["supplier_short"],
            "items": data["items"], "total": data["total"],
            # 2026-12-02：原来漏了这两个字段，导致下面「能定项目就归位」的判断永远为假、
            # place() 一次都没执行过（验收单生成后一直躺在暂存目录）。
            "project": data.get("project") or "",
            "project_code": data.get("project_code") or ""})

    # ---------------- 台账 ----------------
    out_xls = os.path.join(paths.LEDGER_DIR, "采购台账_2026.xls")
    rb = xlrd.open_workbook(paths.TEMPLATE_XLS, formatting_info=True)
    wb = xcopy.copy(rb)
    sheet_names = rb.sheet_names()

    style_song = XFStyle()
    style_song.font = Font()
    style_song.font.name = 'SimSun'
    style_song.font.height = 200
    style_bold = XFStyle()
    style_bold.font = Font()
    style_bold.font.name = 'SimSun'
    style_bold.font.bold = True
    style_bold.font.height = 200

    by_month = {}
    for rec in all_records:
        m = int(rec["date"][5:7])
        by_month.setdefault(m, []).append(rec)

    for m in sorted(by_month):
        label = "%d月" % m
        if label not in sheet_names:
            print("  [WARNING] 模板无工作表 %s，跳过 %d 条" % (label, len(by_month[m])))
            continue
        idx = sheet_names.index(label)
        sheet = rb.sheet_by_index(idx)
        ws = wb.get_sheet(idx)
        recs = by_month[m]
        for i, rec in enumerate(recs):
            vals = [rec["code"], rec["name"], rec["spec"], rec["unit"],
                    rec["qty"], rec["price"], rec["amount"], rec["date"],
                    rec["receipt"], rec["supplier"], rec["reason"]]
            for col, val in enumerate(vals):
                ws.write(1 + i, col, val, style_song)
        total = sum(r["amount"] for r in recs)
        ws.write(1 + len(recs), 6, total, style_bold)
        print("  台账 %s: %d 条, 合计 %.2f" % (label, len(recs), total))

    wb.save(out_xls)
    print("台账已重建: %s" % out_xls)

    # ---------------- 验收单 ----------------
    unpacked = os.path.join(paths.WORK_DIR, "unpacked_tpl")
    if os.path.exists(unpacked):
        shutil.rmtree(unpacked)
    with zipfile.ZipFile(paths.TEMPLATE_DOCX, 'r') as zf:
        zf.extractall(unpacked)

    doc_xml_src = os.path.join(unpacked, 'word', 'document.xml')
    n_docx = 0
    import accept_pages
    for r in all_receipts:
        fname = naming.acceptance_name(r['id'], r['date'], r['supplier_short'], r['total'])
        out_docx = os.path.join(paths.ACCEPT_DIR, fname)
        n_pages = accept_pages.fill_acceptance_docx(unpacked, r, out_docx)
        # 归位（2026-12-02 用户定 A 方案）：生成件落 50_记录\生成版\<项目>\08_验收资料\，
        # 项目夹只收签字扫描件。原来调 place() 往项目夹搬，且 all_receipts 没带 project，
        # 这段从来没执行过。定不了项目就留在暂存（不报错、不丢件）。
        _proj = str(r.get("project") or "").strip()
        if _proj:
            try:
                _matter = _proj.split("-", 1)[1] if "-" in _proj else _proj
                _amt = r["total"]
                _amt = int(_amt) if float(_amt).is_integer() else round(float(_amt), 2)
                # danju/paths.py 没有 DATA（那是 oa_common.paths 的），按文件位置推导工作流根
                _src = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
                _base = os.path.dirname(_src)
                gen_dir = os.path.join(_base, "50_记录", "生成版", _proj, "08_验收资料")
                os.makedirs(gen_dir, exist_ok=True)
                tgt = os.path.join(gen_dir, "验收单（%s-金额：%s）.docx" % (_matter, _amt))
                shutil.move(out_docx, tgt)
                out_docx = tgt
                print("  归位: 生成版\\%s\\08_验收资料" % _proj)
                _to_print_pdf(tgt)
            except Exception as _e:
                print("  [归位失败，留在暂存] %s: %s" % (fname, _e))
        if n_pages > 1:
            print("  续页: %s 共 %d 项物料，分 %d 页打印" % (r['id'], len(r['items']), n_pages))
        n_docx += 1
        print("  验收单: %s" % fname)
    print("验收单 docx 已重建 %d 个" % n_docx)


if __name__ == "__main__":
    main()
