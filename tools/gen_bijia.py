# -*- coding: utf-8 -*-
"""生成比质比价报告单 docx（用户口径 2026-11-18）。

触发条件：02 事项审批已保存（有 requestid 或夹内有件）+ 04 报价资质有件 + 03 还没生成。
成交价 = 同一张报价单里的**最低合计**（`oa_common.quote.best`），不填人工价。
写回金额链 `deal`（优先级 deal > contract > est）。

实现说明：环境里没有 lxml（python-docx 用不了），所以直接改 docx 包里的
`word/document.xml` 做文本替换。模板是上一笔业务填好的实例，替换的是它的
三家供应商名、三家总价、事项名、建议采纳那家与总价——都在文本层，不碰格式。

用法：
    python tools/gen_bijia.py --code 20261117005
    python tools/gen_bijia.py --code 20261117005 --dry-run
"""
from __future__ import annotations

import argparse
import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common import moneyline, paths, projcard, quote  # noqa: E402

TPL_DIR = Path(paths.DATA) / "60_系统" / "模板" / "02_比质比价"
TPL = {"货物": "比质比价报告单（批量）.docx", "服务": "比质比价报告单（服务）.docx"}

# 模板里上一笔业务的旧值（用于定位替换位置）
OLD_SUPPLIERS = ["荆州区美廉机电设备经营部", "荆州市润阳商贸有限公司",
                 "沙市区凯胜管道水暖配件经营部"]
OLD_MONEYS = ["13324.00", "13960.00", "11564.00"]
OLD_MATTER = "维修用品"


def _find_project(code):
    for d in Path(paths.ARCHIVE).glob(f"{code}-*"):
        if d.is_dir():
            return d
    return None


def _kind(proj):
    """货物类 / 服务类：看申购单或项目卡，认不出按货物类。"""
    card = projcard._parse(projcard.card_path(proj))
    txt = " ".join(str(v) for v in card.values())
    for f in (proj / "01_申购单").glob("*"):
        if f.suffix.lower() == ".xlsx":
            txt += " " + f.name
    return "服务" if "服务" in txt else "货物"


def _apply(xml, items):
    """按「第 n 次出现」替换。items=[(old,new,nth)]，nth 从大到小执行避免索引位移。

    模板里「沙市区凯胜…」和「11564.00」各出现两次（表格第三行 + 建议采纳），
    必须分开替换：表格那行填第三家，建议那处填最低价那家。
    """
    for old, new, nth in sorted(items, key=lambda x: -x[2]):
        oe = escape(old)
        idx = -1
        for _ in range(nth):
            idx = xml.find(oe, idx + 1)
            if idx < 0:
                break
        if idx >= 0:
            xml = xml[:idx] + escape(new) + xml[idx + len(oe):]
    return xml


def _rewrite_docx(src, dst, items):
    """在 docx 包里替换 document.xml 的文本，其余文件原样复制。"""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/document.xml":
                data = _apply(data.decode("utf-8"), items).encode("utf-8")
            zout.writestr(item, data)


def _set_unit(docx_path, unit):
    """把模板三行报价的「单位」由默认「批」改为报价库登记的单位（用户 2026-12-29 定）。"""
    import shutil as _sh
    if not unit or unit == "批":
        return
    tmp = docx_path.with_suffix(".tmp.docx")
    with zipfile.ZipFile(docx_path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/document.xml":
                data = data.decode("utf-8").replace(
                    "<w:t>批</w:t>", "<w:t>" + escape(unit) + "</w:t>").encode("utf-8")
            zout.writestr(item, data)
    _sh.move(str(tmp), str(docx_path))




def _set_qty(docx_path, qty):
    """把模板三行报价的「数量」由默认 1 改为报价库登记的数量（用户 2026-12-29 定）。"""
    import shutil as _sh
    if not qty or qty == "1":
        return
    tmp = docx_path.with_suffix(".tmp.docx")
    with zipfile.ZipFile(docx_path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/document.xml":
                data = data.decode("utf-8").replace(
                    "<w:t>1</w:t>", "<w:t>" + escape(qty) + "</w:t>").encode("utf-8")
            zout.writestr(item, data)
    _sh.move(str(tmp), str(docx_path))



def _clear_unused_rows(docx_path, kept):
    """不足 3 家时，把空着的报价行整行清空（否则模板的单位/数量残留在空行）。"""
    import re as _re
    import shutil as _sh
    if kept >= 3:
        return
    tmp = docx_path.with_suffix(".tmp.docx")
    rows_re = _re.compile(r"<w:tr\b.*?</w:tr>", _re.S)
    def _blank(m):
        return _re.sub(r"<w:t(?:\s[^>]*)?>[^<]*</w:t>", "<w:t></w:t>", m.group(0))
    with zipfile.ZipFile(docx_path) as zin, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == "word/document.xml":
                xml = data.decode("utf-8")
                rows = list(rows_re.finditer(xml))
                # 表头 1 行 + 3 行报价；kept 之后的行清空
                for i in range(1 + kept, min(4, len(rows))):
                    r = rows[i]
                    xml = xml[:r.start()] + _blank(r) + xml[r.end():]
                    rows = list(rows_re.finditer(xml))
                data = xml.encode("utf-8")
            zout.writestr(item, data)
    _sh.move(str(tmp), str(docx_path))


def _print_pdf(docx_path):
    """docx → PDF，并在打印区留一份（用户确认 2026-11-18）。

    打印区结构：30_打印\\<年>\\<YYYYMMDD>\\，按生成日分。
    用参考区的 to_pdf.py（本机 Word 组件）；失败只提示，不影响 docx 已生成。
    """
    import datetime as dt
    import shutil
    import subprocess

    tool = Path(BASE) / "danju" / "80_工具" / "to_pdf.py"
    if not tool.exists():
        print("    [打印] 缺 to_pdf.py，跳过 PDF")
        return None
    try:
        subprocess.run([sys.executable, str(tool), str(docx_path)],
                       check=False, capture_output=True, timeout=240)
    except Exception as e:
        print(f"    [打印] 转换异常：{str(e)[:70]}")
        return None
    pdf = Path(docx_path).with_suffix(".pdf")
    if not pdf.exists():
        print("    [打印] 未产出 PDF（Word 组件可能被拦），可手动跑 to_pdf.py")
        return None
    day = dt.date.today()
    dest = Path(paths.DATA) / "30_打印" / f"{day:%Y}" / f"{day:%Y%m%d}"
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / pdf.name
    shutil.copy2(pdf, out)
    # 2026-12-02：原地那份是转换中间产物——生成版只留 docx，PDF 归 30_打印
    try:
        if pdf.resolve().parent != dest.resolve():
            pdf.unlink()
    except OSError:
        pass
    print(f"    [打印] {out}")
    return out


def build(code, dry=False):
    proj = _find_project(code)
    if not proj:
        print("找不到项目夹:", code)
        return 1
    matter = proj.name.split("-", 1)[-1]
    quotes = list((proj / "04_报价资质").glob("*.pdf"))
    if not quotes:
        print("[跳过] 04_报价资质 没有件")
        return 1

    qfile = quotes[0]
    deal, sup, note, rows = quote.best(qfile)
    print(f"报价单：{qfile.name}")
    for r in rows:
        print(f"   第{r['page']}页 {r['supplier'][:20]:22} "
              f"{('%.2f' % r['total']) if r['total'] else '（未读出）'}")
    print(f"成交价：{deal}  供应商：{sup}")
    print(f"依据：{note}")

    if deal is None or not sup:
        # 扫描件报价单解析不出供应商/金额，生成出来是空模板——不如不生成（2026-11-24）
        print("[跳过] 报价单解析不出供应商或金额（多为扫描件），不生成空报告单")
        return 1

    kind = _kind(proj)
    tpl = TPL_DIR / TPL[kind]
    if not tpl.exists():
        print("模板不存在:", tpl)
        return 1
    # 2026-12-02（用户定）：生成件统一落生成版，项目夹只收签字件——
    # 原来直接写 proj/03_比质比价，与申购单落 50_记录\生成版 不一致。
    # 2026-12-02：命名与归档套对齐，带金额（bizhijie 生成的同款也是这个格式）
    _amt = int(deal) if float(deal).is_integer() else round(float(deal), 2)
    out = paths.GEN_SRC / proj.name / "03_比质比价" / f"比质比价报告单（{matter}-金额：{_amt}）.docx"
    out.parent.mkdir(parents=True, exist_ok=True)

    # 按有效报价金额升序填模板三行（疑读错的、读不出的都不进报告单）
    quoted = [r for r in rows if r.get("valid", True) and r["total"]]
    quoted.sort(key=lambda r: r["total"])
    pick = quoted[:3]
    items = []
    for i in range(3):
        s_new = pick[i]["supplier"] if i < len(pick) else ""
        m_new = f"{pick[i]['total']:.2f}" if i < len(pick) else ""
        items.append((OLD_SUPPLIERS[i], s_new, 1))
        items.append((OLD_MONEYS[i], m_new, 1))
    # 模板里「沙市区凯胜」出现 3 次：表格第三行、综合建议采纳、采购建议；后两处填最低价那家
    if pick:
        items.append((OLD_SUPPLIERS[2], sup or "", 3))
        items.append((OLD_SUPPLIERS[2], sup or "", 2))
        items.append((OLD_MONEYS[2], f"{deal:.2f}" if deal else "", 2))
    items.append((OLD_MATTER, matter, 1))
    # 品名及规格型号栏（用户 2026-12-08 定）：不写「详见清单」，直接写事项名。
    # 批量模板里出现 3 次（三行报价），按第 3/2/1 次倒序替换；服务模板无此串，自动跳过。
    for _n in (3, 2, 1):
        items.append(("详见清单", matter if _n <= len(pick) else "", _n))
    items.append(("上述三家供应商",
                  f"上述{len(quoted)}家供应商" if quoted else "上述供应商", 1))

    if dry:
        print(f"[干跑] 将生成 {out}")
        return 0

    _rewrite_docx(tpl, out, items)
    # 单位：取报价库该事项登记的单位（默认「批」不动）
    _unit = "批"
    _qty = "1"
    try:
        from oa_common import db as _db
        _c = _db.connect()
        _row = _c.execute(
            "SELECT q.unit, q.qty FROM quotation q JOIN matter m ON m.id=q.matter_id "
            "WHERE m.name=? ORDER BY q.id LIMIT 1", (matter,)).fetchone()
        _c.close()
        if _row:
            if (_row[0] or "").strip():
                _unit = _row[0].strip()
            if (_row[1] or "").strip():
                _qty = _row[1].strip()
    except Exception:
        pass
    _set_unit(out, _unit)
    _set_qty(out, _qty)
    _clear_unused_rows(out, len(pick))
    print(f"[ok] {out}")
    _print_pdf(out)

    if deal:
        moneyline.set_amount(code, matter, "deal", deal, source=f"比质比价：{note}"[:190])
        print(f"[金额链] deal={deal:.2f}（优先级 deal > contract > est）")
    # 2026-12-02（用户定）：比价定标即写项目卡「供应商」，作为 m05 乙方 / m06 收款单位的
    # 真相源。此前只在发票解析后回填，而发票多为扫描件——导致大批项目卡供应商栏长期为空，
    # 收款单位校对随之失效（2026-12-01 全流程验证 P1-08 的根因之一）。
    projcard.upsert(proj,
                    供应商=sup,
                    状态=(f"待签比质比价（成交价 {deal:.2f}）" if deal else "待填比质比价（成交价待核）"))
    print(f"[项目卡] 供应商 = {sup}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="生成比质比价报告单 docx")
    ap.add_argument("--code", required=True)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()
    sys.exit(build(a.code, dry=a.dry_run))
