# -*- coding: utf-8 -*-
"""申购需求导入：xlsx / CSV → queue.db 的 demands + demand_items（2026-11-12 · P2.1）。

为什么要它：01 申购单需求台账退役后，需求要进 `demands` 表，但**人仍然用 Excel 填**。
本脚本只做"结构化 + 校验 + 入库"，不生成申购单——生成仍归 m01：

    python oa.py demand 11_待确认/需求/11月申购单.xlsx   # 导入单表
    python oa.py demand --scan                         # 扫 11_待确认\需求 下所有表
    python oa.py demand --dry ...                       # 只看会怎么解析
    python oa.py sg                                     # 生成申购单（m01）

2026-11-17（立项段定型）：
  · 投放区固定为 11_待确认/需求（paths.DEMAND_IN），导入成功即移 50_记录/已用需求/<日期>/
    ——「导入即移走」是防重复投递的第一道机制，不依赖内容比对。
  · 同名事项、明细指纹相同且 ≤14 天 → 只记提醒（先软后硬，不做拦截）。
  · 退回清单落 11_待确认\需求\导入退回_<时间>.csv。

支持的两种真实表：
  ① 一 sheet 一事项，表头在第 1 行（11月申购单.xlsx）
  ② 表头在第 2 行，上方是部门/类别/日期元信息，右侧可能还有一块重复表头
     （20261009-申购单.xlsx）

校验三档（用户 2026-11-12 定）：
  硬性 → **该事项整条跳过**（一条都不写）：缺物资名称/单位/数量、数量非数字
  提醒 → 只保留「疑似重复/改版」；缺规格、类别、日期、说明不再提示（2026-11-17 用户确认）
  结构 → 整表拒：找不到表头、sheet 无法对应事项、同事项跨 sheet 冲突
"""
from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import re
import shutil
import sys
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from oa_common import paths, queue_db as qdb  # noqa: E402

# 表头别名（去空格、去尾部 * 后比对）
ALIASES = {
    "名称": ("物资名称", "名称", "品名", "物品名称", "材料名称"),
    "规格": ("型号规格/技术要求", "规格型号/技术要求", "型号规格", "规格型号",
             "规格", "型号及规格", "型号"),
    "单位": ("单位", "计量单位"),
    "数量": ("数量",),
    "单价": ("单价",),
    "总价": ("总价", "金额", "小计"),
    "序号": ("序号", "序"),
}
GENERIC_SHEETS = {"申购物质单", "申购单", "物资申购单", "申购明细", "汇总", "明细",
                  "sheet1", "sheet", "sheet2", "表1"}
DATE_RE = re.compile(r"(20\d{2})[.\-/年](\d{1,2})[.\-/月]?(\d{1,2})?")
CATS = ("货物类", "服务类", "工程类", "劳务", "咨询", "顾问")


def norm_head(s):
    return re.sub(r"[\s\-_*＊]", "", str(s or ""))


def head_key(cell):
    h = norm_head(cell)
    if not h:
        return None
    for key, names in ALIASES.items():
        for n in names:
            if h == norm_head(n):
                return key
    # 精确别名没命中时按词根兜底（真实表头常带修饰，如「规格型号/技术要求」「物资名称（必填）」）
    if h.startswith("物资名称") or h.endswith("名称"):
        return "名称"
    if "规格" in h or "型号" in h:
        return "规格"
    if h in ("单位", "计量单位"):
        return "单位"
    if "数量" in h:
        return "数量"
    if h == "单价":
        return "单价"
    if "总价" in h or h == "金额":
        return "总价"
    if h.startswith("序号"):
        return "序号"
    return None


def find_header_row(ws, limit=10):
    """前若干行里找「同时含 名称 与 数量」的那一行（兼容旧调用）。"""
    rows = header_rows(ws, limit)
    if not rows:
        return None, []
    hr = rows[0]
    return hr, [head_key(ws.cell(hr, c).value) for c in range(1, ws.max_column + 1)]


def header_rows(ws, limit=200):
    """所有表头行：一份打印表里可能有多个事项块，各自带表头（20261009-申购单 就是三段）。"""
    out = []
    for r in range(1, min(ws.max_row, limit) + 1):
        keys = [head_key(ws.cell(r, c).value) for c in range(1, ws.max_column + 1)]
        if "名称" in keys and "数量" in keys:
            out.append(r)
    return out


def block_ranges(keys):
    """按「名称」列切块 → [(起始列, 结束列, {键: 列号})]。"""
    starts = [i for i, k in enumerate(keys, 1) if k == "名称"]
    out = []
    for idx, st in enumerate(starts):
        en = starts[idx + 1] - 1 if idx + 1 < len(starts) else len(keys)
        cols = {k: i for i, k in enumerate(keys, 1) if k and st <= i <= en}
        out.append((st, en, cols))
    return out


def parse_qty(v):
    """`5` / `5把` / `5.0` → (5.0, '把')；认不出 → (None, '')。"""
    s = str(v if v is not None else "").strip().replace("，", "")
    m = re.match(r"^(\d+(?:\.\d+)?)\s*(.*)$", s)
    if not m:
        return None, ""
    return float(m.group(1)), m.group(2).strip()


def parse_date(v):
    s = str(v if v is not None else "").strip()
    m = DATE_RE.search(s)
    if not m:
        return ""
    y, mo, d = m.group(1), int(m.group(2)), m.group(3)
    return f"{y}-{mo:02d}" if not d else f"{y}-{mo:02d}-{int(d):02d}"


def read_meta(ws, hr, c0, c1, look_back=3):
    """找表头正上方的元信息行（部门/类别/日期/事项说明）。

    只在 [c0-1..c1] 列、表头往上 3 行内找，命中「类别或日期」即认。
    不能往上多扫：上一段的物资行也在那里，会把物资名当成事项名（2026-11-12 踩过）。
    """
    meta = {"dept": "", "category": "", "apply_date": "", "use_date": "", "note": ""}
    left = max(1, c0 - 1)
    for r in range(hr - 1, max(0, hr - 1 - look_back), -1):
        cells = [str(ws.cell(r, c).value).strip() if ws.cell(r, c).value is not None else ""
                 for c in range(left, c1 + 1)]
        hit = any(any(k in x for k in CATS) or DATE_RE.search(x) for x in cells if x)
        if not hit:
            continue
        for x in cells:
            if not x:
                continue
            full_date = bool(re.search(r"20\d{2}[.\-/年]\d{1,2}[.\-/月]\d{1,2}", x))
            if not meta["dept"] and any(k in x for k in ("部", "科", "室", "中心", "厂", "车间")) \
                    and len(x) <= 12:
                meta["dept"] = x
            elif not meta["category"] and any(k in x for k in CATS):
                meta["category"] = x
            elif DATE_RE.search(x):
                d = parse_date(x)
                if full_date and not meta["apply_date"]:
                    meta["apply_date"] = d
                elif not meta["use_date"]:
                    meta["use_date"] = d
            elif len(x) >= 3 and not meta["note"]:
                meta["note"] = x
        if meta["category"] or meta["apply_date"]:
            return meta
    return meta


def _meta_like(name, vals):
    """一行像不像新的段头（部门/类别/日期 + 事项名），用于截断上一段。"""
    if re.search(r"20\d{2}[.\-/年]\d{1,2}", name):
        return True
    if any(k in name for k in CATS):
        return True
    if any("合计" in str(v or "") for v in vals):
        return True
    return False


def _meta_hit(ws, r, c0, c1):
    """这一行在这块列里像不像元信息行（有类别/日期，且数量列不是数字）。"""
    left = max(1, c0 - 1)
    vals = [str(ws.cell(r, c).value).strip() if ws.cell(r, c).value is not None else ""
            for c in range(left, c1 + 1)]
    has_meta = any((any(k in x for k in CATS) or DATE_RE.search(x)) for x in vals if x)
    if not has_meta:
        return False
    qty_col = None
    for c in range(c0, c1 + 1):
        if head_key(ws.cell(r, c).value) in ("数量", None):
            qty_col = c
    return True


def _read_meta_row(ws, r, c0, c1):
    """把一行元信息拆成 部门/类别/申购日期/使用月份/事项说明。"""
    meta = {"dept": "", "category": "", "apply_date": "", "use_date": "", "note": ""}
    left = max(1, c0 - 1)
    for c in range(left, c1 + 1):
        v = ws.cell(r, c).value
        x = str(v).strip() if v is not None else ""
        if not x:
            continue
        full_date = bool(re.search(r"20\d{2}[.\-/年]\d{1,2}[.\-/月]\d{1,2}", x))
        if not meta["dept"] and any(k in x for k in ("部", "科", "室", "中心", "厂", "车间")) \
                and len(x) <= 12:
            meta["dept"] = x
        elif not meta["category"] and any(k in x for k in CATS):
            meta["category"] = x
        elif DATE_RE.search(x):
            d = parse_date(x)
            if full_date and not meta["apply_date"]:
                meta["apply_date"] = d
            elif not meta["use_date"]:
                meta["use_date"] = d
        elif len(x) >= 3 and not meta["note"]:
            meta["note"] = x
    return meta


def read_sheet(ws, sheet_name, only_matter=""):
    """解析一个 sheet → (demands[], hard[], struct_err)。

    一份打印表里可能平铺多个事项块，且**同一行对左块是数据、对右块是表头**
    （20261009-申购单 第 6 行就是这种）。所以按「列块 × 逐行」推进：
      遇到该块的「物资名称」单元格 → 这是该块的表头行，跳过
      遇到元信息行（类别/日期）      → 更新该块当前事项
      其余有名称的行                → 记为当前事项的物资
    """
    hrows = header_rows(ws)
    if not hrows:
        return [], [], "找不到表头（没有同时含「物资名称」和「数量」的行）"
    hr0 = hrows[0]
    keys0 = [head_key(ws.cell(hr0, c).value) for c in range(1, ws.max_column + 1)]
    blocks = block_ranges(keys0)
    if not blocks:
        return [], [], "表头里找不到「物资名称」列"

    default_matter = only_matter or sheet_name
    info = {c0: {"matter": default_matter, "category": "", "dept": "",
                 "apply_date": "", "use_date": "", "note": ""} for c0, _, _ in blocks}
    groups, order, hard_all = {}, [], []

    for r in range(1, ws.max_row + 1):   # 从第 1 行起：表头之上的元信息行要先吃掉
        for c0, c1, cols in blocks:
            cur = info[c0]

            def cell(k):
                c = cols.get(k)
                return ws.cell(r, c).value if c else None

            if head_key(cell("名称")) == "名称":       # 该块的表头行
                continue
            if _meta_hit(ws, r, c0, c1):
                m = _read_meta_row(ws, r, c0, c1)
                if m["note"]:
                    cur["matter"] = only_matter or m["note"]
                for k in ("category", "dept", "apply_date", "use_date"):
                    if m[k]:
                        cur[k] = m[k]
                continue

            name = str(cell("名称") or "").strip()
            if not name or "合计" in name:
                continue
            matter = cur["matter"]
            if not only_matter and matter.strip().lower() in GENERIC_SHEETS:
                return [], [], "sheet 名是泛名，且上方没有事项说明，无法确定事项名"

            g = groups.get(matter)
            if not g:
                g = groups[matter] = {"items": [], "warn": [], "hard": [], "total": 0.0,
                                      "meta": dict(cur)}
                order.append(matter)

            qty, suffix = parse_qty(cell("数量"))
            unit = str(cell("单位") or "").strip() or suffix
            spec = str(cell("规格") or "").strip()
            price, _ = parse_qty(cell("单价"))
            line_total, _ = parse_qty(cell("总价"))

            why = []
            if qty is None:
                why.append("数量缺失或非数字")
            elif qty <= 0:
                why.append("数量必须大于 0")
            if not unit:
                why.append("缺单位")
            if why:
                g["hard"].append({"row": r, "name": name, "why": "；".join(why)})
                continue
            if price is None:
                g["warn"].append(f"第{r}行 缺单价")
            g["items"].append({"名称": name, "规格": spec, "单位": unit, "数量": qty,
                               "备注": str(cell("序号") or "").strip()})
            g["total"] += line_total or (price * qty if price else 0)

    demands = []
    for matter in order:
        g = groups[matter]
        if g["hard"]:
            hard_all += g["hard"]
            continue
        if not g["items"]:
            continue
        meta = g["meta"]
        # 2026-11-17（用户确认）：人工放入前会完善表，缺类别/日期/规格不再提示；
        # 日期一律按当天（不取表里写的），避免补录旧表被当成历史日期。
        warns = list(g["warn"])
        demands.append({
            "matter": matter,
            "category": meta["category"] or "货物类",
            "est_amount": round(g["total"], 2) if g["total"] else None,
            "dept": meta["dept"],
            "apply_date": datetime.date.today().isoformat(),
            "use_date": meta["use_date"],
            "note": "" if meta["note"] == matter else meta["note"],
            "items": g["items"],
            "warn": warns,
        })
    return demands, hard_all, ""


def read_xlsx(path, only_matter=""):
    from openpyxl import load_workbook
    wb = load_workbook(path, data_only=True)
    out, hards, structs, seen = [], [], [], {}
    for ws in wb.worksheets:
        ds, hd, err = read_sheet(ws, ws.title, only_matter)
        if err:
            structs.append(f"「{ws.title}」{err}")
            continue
        for d in ds:
            d["sheet"] = ws.title          # 退回清单里要能指回是哪个 sheet
            if d["matter"] in seen:
                structs.append(f"事项「{d['matter']}」同时出现在「{seen[d['matter']]}」和「{ws.title}」")
            seen[d["matter"]] = ws.title
        out += ds
        hards += [dict(h, sheet=ws.title) for h in hd]
    wb.close()
    return out, hards, structs


def read_csv(path, matter):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.reader(fh))
    if len(rows) < 2:
        return [], [], ["CSV 为空或只有表头"]
    keys = [head_key(x) for x in rows[0]]
    if "名称" not in keys or "数量" not in keys:
        return [], [], ["CSV 表头缺「物资名称」或「数量」"]
    items, warns, hards = [], [], []

    def cell(row, k):
        try:
            c = keys.index(k)
            return row[c] if c < len(row) else ""
        except ValueError:
            return ""

    for i, row in enumerate(rows[1:], 2):
        name = str(cell(row, "名称")).strip()
        if not name:
            continue
        qty, suffix = parse_qty(cell(row, "数量"))
        unit = str(cell(row, "单位")).strip() or suffix
        why = []
        if qty is None or qty <= 0:
            why.append("数量缺失或非数字")
        if not unit:
            why.append("缺单位")
        if why:
            hards.append({"row": i, "name": name, "why": "；".join(why), "sheet": path.name})
            continue
        spec = str(cell(row, "规格")).strip()
        items.append({"名称": name, "规格": spec, "单位": unit, "数量": qty, "备注": ""})

    if hards or not items:
        return [], hards, []
    d = {"matter": matter, "category": "货物类", "est_amount": None, "dept": "",
         "apply_date": datetime.date.today().isoformat(), "use_date": "", "note": "",
         "items": items, "warn": warns}
    return [d], [], []


def dedupe_key(d):
    raw = d["matter"] + "|" + "|".join(
        f"{i['名称']}~{i['规格']}~{i['数量']}~{i['单位']}" for i in d["items"])
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _dup_exists(key, dbp):
    """干跑也要能判重（2026-12-02，修 P1-01）。

    原来 dry 分支直接 continue，绕过了 add_demand——而重复判定就发生在 add_demand 里，
    于是预演永远报「可导入 3 项」，实跑却是「重复跳过 3」，预演与实跑结论相反。
    """
    if not key:
        return False
    import sqlite3
    try:
        if dbp is None:
            from oa_common import paths
            dbp = Path(paths.DATA) / "50_记录" / "数据库" / "queue.db"
        c = sqlite3.connect(str(dbp))
        n = c.execute("select count(*) from demands where dedupe_key=?",
                      (key,)).fetchone()[0]
        c.close()
        return (n or 0) > 0
    except Exception:
        return False


def write_report(rows, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["sheet", "行号", "物资名称", "问题", "级别"])
        for r in rows:
            w.writerow([r.get("sheet", ""), r.get("row", ""), r.get("name", ""),
                        r.get("why", ""), r.get("level", "")])
    return path


def _fp_pairs(items):
    """统一指纹素材：解析结果的（名称/规格/数量/单位）或库里行（name/spec/qty/unit）。"""
    out = []
    for i in items:
        name = i.get("名称") or i.get("name") or ""
        spec = i.get("规格") or i.get("spec") or ""
        qty = i.get("数量") if i.get("数量") is not None else i.get("qty")
        unit = i.get("单位") or i.get("unit") or ""
        out.append(f"{name}~{spec}~{qty}~{unit}")
    return out


def _fp(items):
    return hashlib.sha1("|".join(_fp_pairs(items)).encode("utf-8")).hexdigest()[:16]


def near_dup_warns(d, dbp):
    """同名事项的历史需求比对：完全相同 → 疑似重复投递；重叠高 → 疑似改版。

    只出提醒，不拦（用户确认 2026-11-17：先软后硬，跑一个月再定阈值）。
    """
    warns, new_fp = [], _fp(d["items"])
    new_pairs = set(_fp_pairs(d["items"]))
    today = datetime.date.today()
    for old in qdb.list_demands(path=dbp):
        if old.get("matter") != d["matter"] or old.get("status") not in ("imported", "generated"):
            continue
        try:
            days = (today - datetime.date.fromisoformat(str(old.get("created_at"))[:10])).days
        except Exception:
            continue
        if days > 90:
            continue
        old_items = qdb.demand_items(old["id"], path=dbp)
        old_pairs = set(_fp_pairs(old_items))
        if not old_pairs:
            continue
        if _fp(old_items) == new_fp and days <= 14:
            warns.append(f"疑似重复投递：与 {old.get('created_at', '')[:10]} 的同一事项明细完全相同（相隔 {days} 天）")
            continue
        overlap = len(old_pairs & new_pairs) / max(len(new_pairs), 1)
        if overlap >= 0.8 and days <= 30:
            warns.append(f"疑似改版：与 {old.get('created_at', '')[:10]} 的同一事项明细重叠 {overlap:.0%}")
    return warns


def move_used(p):
    """导入成功即移走：投放区只留“还没导入的表”。"""
    day = datetime.date.today().strftime("%Y%m%d")
    dst_dir = paths.USED_DEMAND / day
    dst_dir.mkdir(parents=True, exist_ok=True)
    dst = dst_dir / p.name
    i = 2
    while dst.exists():
        dst = dst_dir / f"{p.stem}（{i}）{p.suffix}"
        i += 1
    shutil.move(str(p), str(dst))
    return dst


def import_one(p, a, dbp):
    """导入单个表，返回 (ok, dup, hards, structs)。"""
    if p.suffix.lower() in (".xlsx", ".xlsm"):
        demands, hards, structs = read_xlsx(p, a.matter)
    elif p.suffix.lower() == ".csv":
        if not a.matter:
            raise SystemExit("CSV 必须给 --matter（一个文件一个事项）")
        demands, hards, structs = read_csv(p, a.matter)
    else:
        raise SystemExit(f"只支持 .xlsx / .csv：{p.name}")

    print(f"[导入] {p.name}")
    for s in structs:
        print(f"  [结构] {s}")

    ok = dup = 0
    for d in demands:
        for w in near_dup_warns(d, dbp):        # 同名近似 → 只提醒
            if w not in d["warn"]:
                d["warn"].append(w)
        head = f"{d['matter']}（{len(d['items'])} 项"
        head += f"｜合计 {d['est_amount']:.2f}" if d["est_amount"] else ""
        head += "）"
        if a.dry:
            _k = None if a.force else dedupe_key(d)
            if _dup_exists(_k, dbp):
                dup += 1
                print(f"  [预演·重复] {head}（同内容已导入，实跑会跳过；--force 可强制写入）")
            else:
                print(f"  [预演] {head}" + (f"　提醒 {len(d['warn'])}" if d["warn"] else ""))
                ok += 1
            continue
        did, created = qdb.add_demand(
            d["matter"], d["items"], category=d["category"], est_amount=d["est_amount"],
            dept=d["dept"], apply_date=d["apply_date"], use_date=d["use_date"],
            note=d["note"], source_file=str(p), warnings=d["warn"] or None,
            dedupe_key=None if a.force else dedupe_key(d), path=dbp)
        if created:
            ok += 1
            print(f"  [入库] {head}  id={did}" + (f"　提醒 {len(d['warn'])}" if d["warn"] else ""))
        else:
            dup += 1
            print(f"  [跳过·重复] {head}（同内容已导入，--force 可强制写入）")

    # 同事项只留最新（2026-11-17）：本次导入到的每个事项，旧版（含已出单的）转 superseded，
    # 避免看板里同名需求并列、也避免 sg 选错版本。干跑不动库。
    for d in ([] if a.dry else demands):
        same = [x for x in qdb.list_demands(path=dbp)
                if x.get("matter") == d["matter"] and x.get("status") != "superseded"]
        if len(same) > 1:
            same.sort(key=lambda x: (str(x.get("created_at") or ""), int(x.get("_rid") or 0)))
            for old in same[:-1]:
                qdb.set_demand_status(old["id"], "superseded", path=dbp)
                print(f"  [顶替] 「{d['matter']}」旧版 {old['id'][:8]} → superseded")

    warn_rows = []
    for d in demands:
        for w in d["warn"]:
            row = re.match(r"第(\d+)行 (.*)", w)
            warn_rows.append({"sheet": d.get("sheet", ""), "row": row.group(1) if row else "",
                              "name": d["matter"], "why": row.group(2) if row else w})
    if hards or warn_rows:
        rep = Path(a.report) if a.report else (
            paths.DEMAND_IN / f"导入退回_{datetime.datetime.now():%Y%m%d-%H%M}.csv")
        for h in hards:
            h["level"] = "退回"
        for w in warn_rows:
            w["level"] = "提醒"
        write_report(hards + warn_rows, rep)
        print(f"[清单] 硬性退回 {len(hards)} 行 / 提醒 {len(warn_rows)} 条 → {rep}")

    if ok and not a.dry:                     # 历史 m01in 任务结案（兼容旧库）
        for t in qdb.list_tasks(kind="m01in", limit=500, path=dbp):
            if Path(t["src"]).name == p.name and t["status"] != "archived":
                qdb.transition(t["id"], "archived", actor="import_demand",
                               note=f"已导入 {ok} 项需求", path=dbp)
                print(f"[队列] 投料任务已结案：{Path(t['src']).name}")

    if (ok or dup) and not a.dry:        # 全是重复也算「已处理过」，别留在投放区
        try:
            used = move_used(p)
            try:
                shown = used.relative_to(paths.DATA)
            except ValueError:
                shown = used
            print(f"[移走] 已导入 → {shown}")
        except Exception as e:
            print(f"[移走] 失败（不影响入库）：{e}")
    return ok, dup, hards, structs


def main():
    ap = argparse.ArgumentParser(description="申购需求导入（xlsx / CSV → demands）")
    ap.add_argument("src", nargs="?", default="", help="xlsx 或 csv 路径；--scan 时可省")
    ap.add_argument("--scan", action="store_true", help="扫 11_待确认\\需求 下所有表逐个导入")
    ap.add_argument("--dir", default="", help="--scan 的目录（默认 11_待确认\\需求）")
    ap.add_argument("--matter", default="", help="CSV 必填；xlsx 用于覆盖事项名")
    ap.add_argument("--dry", action="store_true", help="只解析不写库")
    ap.add_argument("--force", action="store_true", help="同内容重复也写入")
    ap.add_argument("--report", default="", help="退回清单路径（默认落 11_待确认\\需求）")
    ap.add_argument("--qdb", default="", help="队列库路径（测试用，默认 config 的 queue.db）")
    a = ap.parse_args()

    dbp = a.qdb or None
    qdb.init(dbp)

    if a.scan:
        root = Path(a.dir) if a.dir else paths.DEMAND_IN
        if not root.is_dir():
            raise SystemExit(f"投放区不存在：{root}")
        # 只扫表；跳过 ~$ 锁件与自家退回清单（否则下一轮会把 CSV 当需求表）
        files = [f for f in sorted(root.iterdir())
                 if f.is_file() and f.suffix.lower() in (".xlsx", ".xlsm")
                 and not f.name.startswith("~$") and not f.name.startswith("导入退回")]
        skip_csv = [f.name for f in sorted(root.iterdir())
                    if f.suffix.lower() == ".csv" and not f.name.startswith("导入退回")]
        if skip_csv:
            print(f"[扫描] 跳过 CSV（需 --matter 指定事项）：{'、'.join(skip_csv)}")
        if not files:
            print(f"[扫描] {root} 里没有待导入的表。")
            return 0
        print(f"[扫描] {root.name}：{len(files)} 个表")
    else:
        if not a.src:
            raise SystemExit("给一个文件路径，或用 --scan 扫投放区")
        files = [Path(a.src)]
        if not files[0].exists():
            raise SystemExit(f"文件不存在：{files[0]}")

    total = {"ok": 0, "dup": 0, "hard": 0, "struct": 0}
    for p in files:
        ok, dup, hards, structs = import_one(p, a, dbp)
        total["ok"] += ok
        total["dup"] += dup
        total["hard"] += len(hards)
        total["struct"] += len(structs)

    print(f"汇总：{'预演' if a.dry else '写入'} {total['ok']} 项｜重复跳过 {total['dup']}｜"
          f"硬性退回 {total['hard']} 行｜结构问题 {total['struct']} 条")
    return 0 if not total["struct"] and not total["hard"] else 2


if __name__ == "__main__":
    sys.exit(main())
