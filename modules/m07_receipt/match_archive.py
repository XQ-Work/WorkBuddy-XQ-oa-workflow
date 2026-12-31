# -*- coding: utf-8 -*-
"""M07 转账回单 → 匹配台账 → 归档到项目档案 → 回写。

流程：读《付款回单台账》回单记录（收款人/金额/摘要/流水号）
  → 找回单图片(已完成\\{收款人}\\…_{金额}_…)
  → 依次匹配：付款发起台账(收款单位+金额) → 合同发起台账(乙方+金额)
  → 命中则把回单图复制到 采购项目档案\\{项目编号}-{事项}\\09_银行回单\\
  → 命中付款台账行则回写 状态=已付款 + 备注(回单文件)
匹配不上的留待人工。幂等：已处理过的会计流水号记录在 项目归档记录.json。

用法：
  python match_archive.py            # 匹配+归档+回写
  python match_archive.py --dry-run  # 只预览匹配结果，不复制不回写
"""
import argparse
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "modules" / "m06_payment"))
from oa_common import paths, projcode  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

回单目录 = paths.RECEIPT_DIR
回单台账 = 回单目录 / "付款回单台账.xlsx"
档案根 = paths.ARCHIVE
LOG = 回单目录 / "项目归档记录.json"


def line0(rec):
    return f"[{rec['日期']}] {rec['收款人']} {rec['金额']}元 «{rec['摘要']}»"


def _rel(p):
    """尽量显示相对路径；沙箱/临时目录不在 DATA 下时退回绝对路径。"""
    try:
        return str(Path(p).relative_to(paths.DATA))
    except ValueError:
        return str(p)


def _f(v):
    try:
        return round(float(v), 2)
    except (TypeError, ValueError):
        return None


def _proj(合同名称):
    """合同名称 → 项目名（去尾部 采购合同/服务合同/合同）。"""
    cn = str(合同名称 or "").strip()
    for suf in ("采购合同", "服务合同", "合同"):
        if cn.endswith(suf) and len(cn) > len(suf):
            return cn[:-len(suf)]
    return cn


def load_receipts():
    if not 回单台账.exists():
        print("回单台账不存在（尚未扫描过银行回单？）:", 回单台账)
        return []
    wb = load_workbook(回单台账, data_only=True)
    ws = wb["付款回单台账"]
    out = []
    for r in range(2, ws.max_row + 1):
        name = ws.cell(r, 3).value
        amt = _f(ws.cell(r, 5).value)
        if not name or amt is None:
            continue
        out.append({"row": r, "日期": str(ws.cell(r, 2).value or ""),
                    "收款人": str(name).strip(), "金额": f"{amt:.2f}",
                    "摘要": str(ws.cell(r, 7).value or ""),
                    "流水号": str(ws.cell(r, 8).value or "")})
    wb.close()
    return out


def receipt_image(收款人, 金额):
    d = 回单目录 / "已完成" / 收款人
    if not d.exists():
        return None
    for f in sorted(list(d.glob("*.png")) + list(d.glob("*.jpg"))):
        if f"_{金额}_" in f.name:
            return f
    return None


def find_project_dir(项目名):
    """按项目简称找项目夹（2026-11-17 收紧，与 `archive.project_dir` 同口径）。

    简称精确命中才认；精确没有时允许「包含」但**只允许唯一命中**，
    多候选返回 None 交人工——同名项目（如两个「维修用品」）不能靠名字猜。
    """
    if not 项目名:
        return None
    nm = _nk(项目名)
    exact, loose = [], []
    for d in sorted(档案根.iterdir()):
        if not d.is_dir():
            continue
        p = projcode.parse(d.name) or {}
        short = _nk(p.get("short", ""))
        if short and short == nm:
            exact.append(d)
        elif nm and nm in _nk(d.name):
            loose.append(d)
    if len(exact) == 1:
        return exact[0]
    if len(exact) > 1:
        return None
    return loose[0] if len(loose) == 1 else None


def _is_sample(ws, r):
    """示例行跳过（序号/首列/场景名 含“示例”）。"""
    for c in (1, 2):
        if "示例" in str(ws.cell(r, c).value or ""):
            return True
    return False


def lane_b_folders(摘要):
    """Lane B(<2000 无合同)：回单摘要里含哪个项目文件夹的事项名，就归哪个项目夹。
    要求转账时把事项名写进摘要（今后约定）。返回 [(文件夹, 事项名)]。"""
    if not 摘要:
        return []
    hits = []
    for d in sorted(档案根.iterdir()):
        if not d.is_dir():
            continue
        _p = projcode.parse(d.name)
        if _p and len(_p["short"]) >= 2 and _p["short"] in 摘要:
            hits.append((d, _p["short"]))
    return hits


def _nk(s):
    """名称归一：去公司后缀与标点，便于「荆州区乾顺五金电器经营部」≈「乾顺五金」。"""
    x = re.sub(r"[（）()\s\-—_、,，。.:：]", "", str(s or ""))
    for suf in ("有限责任公司", "有限公司", "经营部", "商行", "商店", "门市部", "公司", "厂"):
        x = x.replace(suf, "")
    return x


def match_queue(name, amt):
    """在新账本（queue.db）里找这笔回单对应的付款任务（2026-11-12 台账退役后）。

    口径（用户 2026-11-12 定）：收款方名称一致 + 金额差 ≤1 元即认定；
    不做「同一天同一家同金额」的多笔区分（业务上不会出现）。
    返回 (qid, matter, code, note, near5)；near5 = [(qid, matter, 差额)]。
    """
    from oa_common import queue_db as qdb

    amt_f = _f(amt)
    if amt_f is None:
        return (None, "", "", "", [])
    nk = _nk(name)
    cands = []
    for t in qdb.list_tasks(kind="m06", limit=2000):
        if t["status"] == "archived" and any(a.get("role") == "receipt"
                                             for a in qdb.artifacts(t["id"])):
            continue                                  # 已归档且已配回单
        p = t.get("payload") if isinstance(t.get("payload"), dict) else {}
        seller = _nk(p.get("seller") or "")
        if not seller or not nk or (nk not in seller and seller not in nk):
            continue
        a = _f(t.get("amount") or p.get("amount"))
        if a is None:
            continue
        cands.append((round(abs(a - amt_f), 2), t))
    if not cands:
        return (None, "", "", "", [])
    auto = [c for c in cands if c[0] <= 1.0]
    near5 = [(c[1]["id"], c[1]["matter"], c[0]) for c in cands if 1.0 < c[0] <= max(amt_f * 0.05, 1.01)]
    if not auto:
        return (None, "", "", "", near5)
    auto.sort(key=lambda c: (c[0], c[1].get("updated_at") or ""))
    best = auto[0]
    note = "" if best[0] <= 0.005 else f"尾差{best[0]}元"
    return (best[1]["id"], best[1]["matter"], best[1].get("code") or "", note, near5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="只预览匹配，不复制不回写")
    args = ap.parse_args()

    log = json.loads(LOG.read_text(encoding="utf-8")) if LOG.exists() else {}
    # 幂等键：会计流水号为空时用内容指纹，避免多条空流水号互相挤掉
    def key_of(rec):
        return rec["流水号"] or f"{rec['收款人']}|{rec['金额']}|{rec['摘要']}|{rec['日期']}"
    receipts = load_receipts()
    print(f"回单记录 {len(receipts)} 条，已归档 {len(log)} 条")
    n_ok = n_manual = 0
    for rec in receipts:
        k = key_of(rec)
        if k in log:
            continue
        img = receipt_image(rec["收款人"], rec["金额"])
        qid, proj, code, note, near5 = match_queue(rec["收款人"], rec["金额"])
        pdir = None
        line = line0(rec)
        # Lane A：队列里的付款任务命中
        if qid:
            line += f" → 队列#{qid} 项目名={proj}" + (f" ({note})" if note else "")
            pdir = find_project_dir(proj)
        else:
            # Lane B：<2000 无合同，按摘要里的事项名归项目夹（转账时须写明事项名）
            lb = lane_b_folders(rec["摘要"])
            if len(lb) == 1:
                pdir, proj = lb[0]
                qid = "LaneB"          # 摘要命中项目夹：无付款任务可推进，只归档
                line = line0(rec) + f" → LaneB 项目名={proj}"
            elif len(lb) > 1:
                n_manual += 1
                print(line0(rec) + f"  [Lane B歧义]{[p.name for p, _ in lb]}")
                continue
            elif near5:
                n_manual += 1
                tips = "；".join(f"#{q} {m} 差{d}元" for q, m, d in near5[:4])
                print(line0(rec) + f"  [±5%尾差待人工] {tips}")
                continue
        if not qid or not img:
            if not qid and not near5:
                line += "  [归属判不出：转账摘要未含事项名，且无对应付款任务]"
            n_manual += 1
            print(line + ("" if img else "  [缺回单图]"))
            continue
        if not pdir:
            n_manual += 1
            print(line + "  [未找到项目文件夹]")
            continue
        dest = pdir / "09_银行回单" / img.name
        print(line + f"  → 归档 {_rel(dest)}")
        if not args.dry_run:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil_copy(img, dest)
            try:    # 金额链主档：累计已付+差额重算（Lane B 也会补记已付款行）
                from oa_common import moneyline
                code, matter = moneyline.code_from_path(pdir.name)
                if code:
                    moneyline.mark_paid(code, rec["金额"], rec["收款人"],
                                        receipt_note=img.name, receipt_src=(rec["摘要"],))
            except Exception as e:
                print("  [moneyline] 主档更新失败(不影响归档): " + str(e)[:80])
            if qid and qid != "LaneB":      # 队列任务推进：回单到 = 已付款
                try:
                    from oa_common import queue_db as qdb
                    t0 = qdb.get(qid) or {}
                    p2 = dict(t0.get("payload") or {})
                    p2["receipt"] = img.name
                    qdb.transition(qid, "archived", actor="m07",
                                   note=f"回单到：{img.name}", payload=p2)
                    qdb.attach(qid, "receipt", dest)
                except Exception as e:
                    print(f"  [队列] 状态推进失败（文件已归档）：{type(e).__name__}: {e}")
            log[k] = {"归档": _rel(dest),
                      "匹配": f"queue#{qid}" + (f"({note})" if note else ""),
                      "日期": rec["日期"]}
            LOG.write_text(json.dumps(log, ensure_ascii=False, indent=1), encoding="utf-8")
        n_ok += 1
    print(f"完成：匹配归档 {n_ok} 条，待人工 {n_manual} 条"
          + ("（dry-run 未写盘）" if args.dry_run else ""))


def shutil_copy(src, dest):
    import shutil
    shutil.copy2(src, dest)


if __name__ == "__main__":
    main()
