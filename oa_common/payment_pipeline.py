# -*- coding: utf-8 -*-
"""付款流水线：发票 + 入库单 → 付款单 → 付款台账。

链路（用户 2026-11-21 定）：
    项目下已有入库单（含物料明细与金额）
    发票已入账（含销售方、账号、开户行）
        ↓
    ① 出付款单（Word/Excel 贴「付款申请单」模板）→ 30_打印
        ↓
    ② 写付款台账（按物料拆行，带关联入库单号）
       → 40_归档\\台账快照（随档留一份）\\付款台账_YYYY.xls

为什么不自动触发：付款是外部动作，出门前要人看一眼（金额、账号、用途）。
本模块做成"给个项目编号就出单"，由人决定何时调。
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import ledger_db, paths  # noqa: E402

TOOLS = Path(paths.DATA) / "src" / "danju" / "80_工具"
LEDGER_DIR = Path(paths.DATA) / "40_归档" / "台账快照（随档留一份）"


def _ensure_paths():
    for p in (str(TOOLS), str(Path(paths.DATA) / "src")):
        if p not in sys.path:
            sys.path.insert(0, p)


def prepare(code):
    """收集一个项目做付款单所需的全部信息。返回 dict（缺什么就写空）。"""
    code = str(code)
    # 项目的入库单
    rows = [dict(r) for r in ledger_db.conn().execute(
        "SELECT * FROM 入库单 WHERE 项目编号=?", (code,))]
    # 项目的发票（取最新一张）
    invs = ledger_db.invoices(code)
    inv = invs[0] if invs else {}

    amount = float(inv.get("价税合计") or 0)
    if not amount:
        amount = sum(float(r.get("金额") or 0) for r in rows)

    supplier = inv.get("销售方") or (rows[0].get("供应商") if rows else "")

    # 项目简称：从 项目卡 目录名取（YYYYMMDDNNN-简称）
    short = ""
    root = Path(paths.ARCHIVE)
    if root.is_dir():
        for d in root.iterdir():
            if d.is_dir() and d.name.startswith(code + "-"):
                short = d.name.split("-", 1)[-1].split("〔")[0]
                break

    return {"code": code, "short": short, "amount": amount, "supplier": supplier,
            "invoice": inv, "receipts": rows}


def _materials(rows):
    """付款台账的行。

    用户 2026-11-21 定：**不必拆到物料级**，付款单与入库单号能对上就够。
    所以：
      · 有入库单 → 一张单一行，只带「关联入库单号」，物料列留空
      · 服务类没入库单 → 也写一行，入库单号留空（发票就是凭证）
    以前按物料拆行会把一张付款单铺成十几行，反而看不清一笔付了多少。
    """
    if not rows:
        return [{"receipt": ""}]
    return [{"receipt": r.get("单号", "")} for r in rows]



def copy_print_refs(proj, print_dir):
    """把付款单所需纸质附件复制到打印区（用户确认 2026-12-29）。

    复制四类：02 事项审批、05 合同会签、06 采购合同（只取带「已用印」的版本）、发票（07_付款/08_验收资料）。
    目标名去掉阶段序号（`02 ` / `05 ` / `06 `），其余原样保留；已存在同内容则跳过。
    """
    proj = Path(proj)
    print_dir = Path(print_dir)
    print_dir.mkdir(parents=True, exist_ok=True)
    rules = [
        ("02_事项审批", lambda f: True),
        ("05_合同会签", lambda f: True),
        ("06_采购合同", lambda f: "已用印" in f.name),
    ]
    copied = []
    seen = set()
    for sub, keep in rules:
        d = proj / sub
        if not d.is_dir():
            continue
        for f in sorted(d.glob("*.pdf")):
            if not keep(f):
                continue
            dst = print_dir / re.sub(r"^\d{2}\s+", "", f.name)
            try:
                if not (dst.exists() and dst.read_bytes() == f.read_bytes()):
                    shutil.copy2(f, dst)
                copied.append(dst); seen.add(f.name)
            except Exception as e:
                print(f"  [打印附件] {f.name} 复制失败：{str(e)[:60]}")
    # 发票也要（用户补充 2026-12-29）：项目夹 07_付款 或 08_验收资料 里的发票 PDF
    for sub in ("07_付款", "08_验收资料"):
        d = (proj / sub).resolve()
        if not d.is_dir():
            continue
        for f in sorted(d.rglob("*.pdf")):
            if "发票" not in f.name:
                continue
            dst = print_dir / re.sub(r"^\d{2}\s+", "", f.name)
            if dst.exists() and dst.name in {x.name for x in copied}:
                continue
            try:
                if not (dst.exists() and dst.read_bytes() == f.read_bytes()):
                    shutil.copy2(f, dst)
                if dst not in copied:
                    copied.append(dst)
            except Exception as e:
                print(f"  [打印附件] {f.name} 复制失败：{str(e)[:60]}")
    return copied


def build(code, date=None, usage=None, dry=False):
    """生成付款单 + 写付款台账。返回 (xlsx, pdf, 台账路径)。"""
    _ensure_paths()
    from tools import gen_payment as gp
    import payment_ledger as pl

    info = prepare(code)
    if not info["amount"]:
        raise RuntimeError(f"{code} 既没有发票也没有入库单金额，做不了付款单")
    if not info["supplier"]:
        raise RuntimeError(f"{code} 查不到收款单位")

    # 银行信息只认「付款单数据库.xlsx」（用户确认 2026-11-25）：
    # 匹配不到就提示并停止——不再拿发票的账号/开户行兜底，也不再按开户行城市猜汇入地点。
    # 理由：付款单要打出来签字，账号/电话填错比留空危险；库是按供应商建档维护的唯一权威。
    sup = gp.lookup_supplier(info["supplier"]) or {}
    if not sup:
        raise RuntimeError(
            f"付款单数据库.xlsx 里匹配不到供应商「{info['supplier'] or '（发票上无销售方）'}」"
            "——请先在 60_系统\\模板\\03_单据类\\付款单数据库.xlsx 补录该供应商后再生成")
    # 电话不拦单（2026-12-29 自检发现）：付款单数据库里 4 家供应商没登记电话，
    # 会挡住"验收单+发票自动出付款单"；付款单 K9 电话栏留空即可（与 12-08 先例一致）。
    miss = [k for k in ("账号", "开户行", "汇入地点")
            if not str(sup.get(k) or "").strip()]
    if miss:
        raise RuntimeError(
            f"付款单数据库.xlsx 里「{sup.get('供应商')}」缺 {'、'.join(miss)}"
            "——请先把这几位补齐再生成，不要用发票信息顶替")
    if not str(sup.get("电话") or "").strip():
        print(f"  [提示] 付款单数据库里「{sup.get('供应商')}」未登记电话，付款单电话栏留空")
    supplier_full = sup.get("供应商") or info["supplier"]
    usage = usage or gp.make_usage(info["short"] or code, info["amount"])

    if dry:
        print(f"[试算] {code} {info['short']} | {info['amount']:,.2f} | {supplier_full}")
        print(f"       用途={usage}")
        print(f"       账号={sup.get('账号','')} 开户行={sup.get('开户行','')}")
        print(f"       汇入地点={sup.get('汇入地点','')} 电话={sup.get('电话','')}")
        return (None, None, None)

    # 生成版统一到 50_记录\生成版\<项目>\07_付款\，文件名带金额（用户 2026-11-21）
    gen_dir = Path(paths.DATA) / "50_记录" / "生成版" / \
        (f"{code}-{info['short']}" if info["short"] else code) / "07_付款"
    gen_dir.mkdir(parents=True, exist_ok=True)
    # PDF 按 年/日期 进打印区（2026-12-29）；付款单同时把事项审批/合同会签/用印合同放一份到同目录
    import datetime as _dt
    _day = date or _dt.date.today().isoformat()
    print_dir = Path(paths.DATA) / "30_打印" / _day[:4] / _day.replace("-", "")
    xlsx, pdf = gp.build(
        amount=info["amount"], usage=usage,
        supplier_full=supplier_full,
        supplier_short=info["short"] or supplier_full[:6],
        account=sup.get("账号", ""), bank=sup.get("开户行", ""),
        location=sup.get("汇入地点", ""), phone=sup.get("电话", ""),
        out_xlsx_dir=str(gen_dir), out_pdf_dir=str(print_dir))
    _proj_for_refs = Path(paths.ARCHIVE) / (f"{code}-{info['short']}" if info["short"] else code)
    if _proj_for_refs.is_dir():
        copy_print_refs(_proj_for_refs, print_dir)

    # 付款台账：按物料拆行，已写过同单号则幂等跳过
    LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    year = (date or _dt.date.today().isoformat())[:4]
    lp = LEDGER_DIR / f"付款台账_{year}.xls"
    pay = {"sign": Path(xlsx).stem, "date": date or _dt.date.today().isoformat(),
           "seller": supplier_full, "amount": info["amount"], "usage": usage,
           "account": sup.get("账号", ""), "bank": sup.get("开户行", "")}
    pl.append_payment(str(lp), pay, _materials(info["receipts"]))

    # 金额当场写进项目卡——不留给人去"回填"（用户 2026-11-21 指出）
    try:
        from oa_common import projcard as _pc
        _proj = Path(paths.ARCHIVE) / (f"{code}-{info['short']}" if info["short"] else "")
        if _proj.is_dir():
            _pc.upsert(_proj, 付款额=f"{info['amount']:.2f}")
    except Exception as e:
        print(f"  [项目卡] 写入失败：{str(e)[:50]}")
    print(f"[ok] 付款单 {Path(xlsx).name}")
    print(f"[ok] 付款台账 {lp.name}")
    return (xlsx, pdf, lp)


if __name__ == "__main__":
    code = sys.argv[1] if len(sys.argv) > 1 else ""
    if not code:
        print("用法: python -m oa_common.payment_pipeline <项目编号> [--dry]")
        sys.exit(1)
    build(code, dry="--dry" in sys.argv)
