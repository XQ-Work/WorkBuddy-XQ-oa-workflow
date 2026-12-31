# -*- coding: utf-8 -*-
"""回单批量解析 → 匹配 OA 流程 → 判定（用户 2026-11-25 定）。

用法：
    python tools/receipt_scan.py --limit 12          # 只解析前 12 张（试跑）
    python tools/receipt_scan.py --all               # 全部
    python tools/receipt_scan.py --limit 2 --detail  # 附带逐字段明细

只读投料口原件，不移动、不建项目夹。产出：
    50_记录\\回单解析\\<YYYYMMDD>\\raw\\<sha16>.json   单张 OCR 全文 + 字段（永久存档）
    50_记录\\回单解析\\<YYYYMMDD>\\index.xlsx          汇总判定表

判定三闸（任一不过 → 待确认，不入库）：
    ① 金额：回单金额 = OA 表单金额，0 容差
    ② 名称：回单项目名候选 ≈ OA 事项名
    ③ 唯一：该金额+名称只对应 1 张 OA 单
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import sys
from difflib import SequenceMatcher
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SRC))

from oa_common import paths, receipt_ocr                      # noqa: E402

INBOX = paths.DATA / "10_投料" / "回单"
OUTROOT = paths.DATA / "50_记录" / "回单解析"


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()[:16]


def norm(s: str) -> str:
    """名称归一：去公司后缀/采购词/标点，统一大小写。"""
    t = str(s or "")
    t = re.sub(r"(有限责任公司|有限公司|公司|经营部|商行|商店|门市部)$", "", t)
    t = re.sub(r"(采购款|采购合同预付款|采购合同付款|采购合同|预付款|预付|采购|货款|付款|款项|尾款|款)$", "", t)
    t = t.replace("（", "").replace("）", "").replace("(", "").replace(")", "")
    t = re.sub(r"[，,。.、:：；;\s]", "", t)
    return t.lower().replace("ｋｗ", "kw")


def sim(a: str, b: str) -> float:
    return SequenceMatcher(None, norm(a), norm(b)).ratio()


def load_flows():
    """台账.db 的 流程 表：取 rid / 事项名 / 金额 / 类型 / 状态。"""
    import sqlite3
    db = Path(paths.DATA) / "50_记录" / "数据库" / "台账.db"
    if not db.is_file():
        return []
    c = sqlite3.connect(str(db))
    c.row_factory = sqlite3.Row
    out = []
    for r in c.execute('SELECT * FROM "流程"'):
        title = r["title"] or ""
        m = re.search(r"金额[:：]\s*([0-9][0-9,]*(?:\.[0-9]+)?)", title)
        head = title.split("（")[0]
        matter = head.split("-")[-1].strip() if "-" in head else head.strip()
        out.append({
            "rid": r["rid"], "code": r["code"] or "", "kind": r["kind"] or "",
            "state": r["state"] or "", "matter": matter, "时间": r["时间"] or "",
            "amount": float(m.group(1).replace(",", "")) if m else None,
        })
    c.close()
    return out


def load_projects():
    """已在册项目：在办区 + 归档架，带「已知金额集合」。

    金额集合 = 项目卡五个金额字段 + 台账发票价税合计 + 台账流程标题里的金额。
    回单只能精确等于其中某个值才算这个项目的（用户确认 2026-11-25：
    **金额必须精确匹配**，不再有「少一点算扣减」「预付款按比例」这类容差）。
    """
    from oa_common import projcard
    import sqlite3
    inv, fly = {}, {}
    db = Path(paths.DATA) / "50_记录" / "数据库" / "台账.db"
    if db.is_file():
        c = sqlite3.connect(str(db))
        c.row_factory = sqlite3.Row
        for r in c.execute('SELECT 项目编号, 价税合计 FROM 发票'):
            if r["项目编号"]:
                try:
                    inv.setdefault(r["项目编号"], set()).add(float(r["价税合计"] or 0))
                except (TypeError, ValueError):
                    pass
        for r in c.execute('SELECT code, title FROM 流程'):
            m = re.search(r"金额[:：]\s*([0-9][0-9,]*)", r["title"] or "")
            if r["code"] and m:
                fly.setdefault(r["code"], set()).add(float(m.group(1).replace(",", "")))
        c.close()

    out, seen = [], set()
    for root in (Path(paths.ARCHIVE), Path(paths.DATA) / "40_归档"):
        if not root.is_dir():
            continue
        for d in root.rglob("[0-9]*-*"):
            if not d.is_dir():
                continue
            code, _, short = d.name.partition("-")
            key = (code, str(d))
            if key in seen:
                continue
            seen.add(key)
            card = projcard._parse(projcard.card_path(d))
            amts = set(inv.get(code, set())) | set(fly.get(code, set()))
            for k in projcard.AMOUNT_KEYS:
                v = str(card.get(k) or "").replace(",", "").strip()
                if v:
                    try:
                        amts.add(float(v))
                    except ValueError:
                        pass
            # 项目夹里文件名上的金额也是「这个项目应付过的钱」：
            # 预付款没有发票、卡里也没填付款额时，07 付款单（潜污泵 预付款）金额：13920.pdf 是唯一凭据
            for f in d.rglob("*.pdf"):
                m = re.search(r"金额[:：]\s*([0-9][0-9,]*(?:\.[0-9]+)?)", f.name)
                if m:
                    try:
                        amts.add(float(m.group(1).replace(",", "")))
                    except ValueError:
                        pass
            out.append({"code": code, "short": short.split("〔")[0],
                        "path": str(d), "amts": amts})
    return out


def spec_tokens(s: str):
    """型号/规格里的数字串，如「7.5kw变频器」→ {'7.5'}。

    两个名称都带数字且无交集，说明是不同规格的同类采购，不能算同一个项目。
    实测 2026-11-25：1820 元那张回单是 7.5kw 变频器，项目库里只有 2.2kw（1840 元），
    单看名称相似度会把回单错塞进 2.2kw 的项目。
    """
    return set(re.findall(r"\d+(?:\.\d+)?", str(s or "")))


def _spec_conflict(a: str, b: str) -> bool:
    ta, tb = spec_tokens(a), spec_tokens(b)
    return bool(ta and tb and not (ta & tb))


def receipt_date(name: str):
    """从微信图片文件名取日期（微信图片_20260428103216_xx.png → 2026-04-28）。

    回单上没有可靠的记账日期（OCR 把「记账日期」读成一串乱码），
    文件名里的时间是图片落地时间，作代理足够用来卡「付款不应早于审批」。
    """
    m = re.search(r"(20\d{2})(\d{2})(\d{2})\d{6}", name or "")
    if not m:
        return None
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def _flow_date(f):
    t = str(f.get("时间") or "")
    try:
        return dt.date.fromisoformat(t[:10])
    except Exception:
        return None


def judge(rec, flows, projects):
    """判定，返回 (结论, 理由, 命中流程, 命中项目, 动作)。"""
    amt = rec.get("金额")
    cands_name = rec.get("项目名候选") or []
    if not amt:
        return "待确认", "金额未解析出", None, None, "解析后重试"
    # 闸①：金额 0 容差
    amt_hits = [f for f in flows if f["amount"] is not None and abs(f["amount"] - amt) < 0.005]
    if not amt_hits:
        return "无匹配", f"OA 流程里没有金额 {amt:g} 的单", None, None, "不入库"
    # 闸①b：时间——付款不可能早于审批。回单日期取文件名，审批日期取流程时间。
    # 实测 2026-04-28 的回单会按金额 1900 撞上 2026-07-08 的「减速机申购」，
    # 只靠金额+名称必然串到不该配的单上。
    rd = receipt_date(rec.get("文件", ""))
    if rd:
        in_time = [f for f in amt_hits
                   if (fd := _flow_date(f)) and rd - dt.timedelta(days=400) <= fd <= rd + dt.timedelta(days=30)]
        if not in_time:
            dates = "、".join(sorted({str(_flow_date(f)) for f in amt_hits})[:3])
            return ("待确认", f"金额 {amt:g} 命中但时间对不上（回单 {rd}，OA 单 {dates}）",
                    None, None, "人工核对日期")
        amt_hits = in_time
    # 闸②：名称相似度（规格数字冲突直接判不相关）
    scored = []
    for f in amt_hits:
        best = 0.0
        for c in cands_name:
            if _spec_conflict(c, f["matter"]):
                continue
            best = max(best, sim(c, f["matter"]))
        scored.append((best, f))
    scored.sort(key=lambda x: -x[0])
    top_ratio, top = scored[0]
    if top_ratio < 0.5:
        names = "、".join(c for c in cands_name[:2])
        return ("待确认",
                f"金额 {amt:g} 命中但名称对不上（回单「{names}」vs OA「{top['matter']}」，相似度{top_ratio:.2f}）",
                None, None, "人工核对名称")
    # 闸③：唯一
    same = [f for r, f in scored if r >= 0.5 and abs(r - top_ratio) < 0.001]
    if len(amt_hits) > 1 and len(same) > 1:
        return ("待确认", f"金额 {amt:g} 命中 {len(amt_hits)} 张单，名称无法区分",
                None, None, "人工指定 OA 单")
    # 闸④ 项目归属：金额必须**精确等于**该项目某个已知金额，否则新建
    # （2026-11-25 用户指出：1932 的回单被「少 5 元算扣减」错配进 1937 的项目）
    proj, act = None, "新建项目夹"
    cand = [p for p in projects
            if sim(p["short"], top["matter"]) >= 0.6 and not _spec_conflict(p["short"], top["matter"])]
    exact = [p for p in cand if any(abs(a - amt) < 0.005 for a in p["amts"])]
    if len(exact) == 1:
        proj, act = exact[0], "补进已有项目"
    elif len(exact) > 1:
        return ("待确认", f"金额 {amt:g} 同时等于 {len(exact)} 个项目的已知金额，无法确定归属",
                top, None, "人工指定项目")

    if proj and ("办结" in Path(proj["path"]).name or "40_归档" in proj["path"]):
        act += "（已归档，需重开归档册）"
    # 闸⑤：目标项目里已有同金额回单 → 重复件，不再入库
    # 同一项目可能在 20_项目\已完成 与 40_归档 各有一份（一份 png、一份 PDF），
    # 所以按项目编号把同名项目的所有副本都查一遍，且不限定扩展名。
    if proj:
        _amt_s = f"{amt:g}"
        for same_code in [p for p in projects if p["code"] == proj["code"]]:
            for f2 in Path(same_code["path"]).rglob("*"):
                if (f2.is_file() and "回单" in f2.name
                        and _amt_s in f2.name.replace(",", "")):
                    return ("重复件", f"项目 {proj['code']} 已有同额回单：{f2.name}",
                            top, proj, "不入库")
    why = f"金额 {amt:g} 唯一；名称相似度 {top_ratio:.2f}（OA：{top['matter']}）；{act}"
    if proj:
        why += f" {proj['code']}"
    return "可入库", why, top, proj, act

    why = f"金额 {amt:g} 唯一；名称相似度 {top_ratio:.2f}（OA：{top['matter']}）"
    why += f"；{act}" + (f" {proj['code']}" if proj else "")
    return "可入库", why, top, proj


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--start", type=int, default=0, help="从第几张开始（分批跑用）")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--detail", action="store_true")
    ap.add_argument("--grep", default="", help="只处理文件名含该串的（逗号分隔多个）")
    ap.add_argument("--inbox", default=str(INBOX))
    args = ap.parse_args()

    inbox = Path(args.inbox)
    files = sorted([f for f in inbox.rglob("*") if f.is_file() and f.suffix.lower() in
                    (".png", ".jpg", ".jpeg", ".bmp", ".webp", ".pdf")])
    if args.grep:
        keys = [k.strip() for k in args.grep.split(",") if k.strip()]
        files = [f for f in files if any(k in f.name for k in keys)]
    if args.start:
        files = files[args.start:]
    if args.limit:
        files = files[:args.limit]
    day = dt.date.today().strftime("%Y%m%d")
    outdir = OUTROOT / day
    raw = outdir / "raw"
    raw.mkdir(parents=True, exist_ok=True)

    flows = load_flows()
    projects = load_projects()
    print(f"回单 {len(files)} 张｜OA 流程 {len(flows)} 条（其中有金额 {sum(1 for f in flows if f['amount'])}）"
          f"｜在册项目 {len(projects)}")

    rows, seen = [], {}
    for i, f in enumerate(files, 1):
        sha = _sha(f)
        if sha in seen:
            rows.append({"文件": f.name, "sha": sha, "金额": "", "项目名": "",
                         "收款人": "", "结论": "重复件", "理由": f"与 {seen[sha]} 内容相同"})
            print(f"[{i}/{len(files)}] {f.name} → 重复件")
            continue
        seen[sha] = f.name
        jf = raw / f"{sha}.json"
        if jf.is_file():
            rec = json.loads(jf.read_text(encoding="utf-8"))
            rec["_cached"] = True
        else:
            from oa_common import recv_pipeline as rp
            lines = rp._text_lines(f)
            rec = receipt_ocr.extract(lines)
            rec.update({"文件": f.name, "sha": sha, "原件": str(f),
                        "解析时间": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
            rec["ocr_lines"] = lines
            jf.write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
        verdict, why, flow, proj, act = judge(rec, flows, projects)
        rows.append({"文件": f.name, "sha": sha, "金额": rec.get("金额") or "",
                     "项目名": "／".join((rec.get("项目名候选") or [])[:2]),
                     "收款人": rec.get("收款人", ""), "结论": verdict, "动作": act,
                     "理由": why,
                     "OA单号": (flow or {}).get("rid", ""), "OA事项": (flow or {}).get("matter", ""),
                     "OA类型": (flow or {}).get("kind", ""), "OA状态": (flow or {}).get("state", ""),
                     "项目": (proj or {}).get("code", "")})
        mark = {"可入库": "✔", "待确认": "?", "无匹配": "－", "重复件": "＝"}.get(verdict, " ")
        print(f"[{i}/{len(files)}] {mark} {f.name}  {rec.get('金额') or '?':>10}  "
              f"{(rec.get('项目名候选') or [''])[0]:<16} {verdict}｜{why}")

    # 汇总：按文件名累积（分批跑时后一批不能把前一批结果冲掉）
    jf_all = outdir / "index.jsonl"
    prev = {}
    if jf_all.is_file():
        for line in jf_all.read_text(encoding="utf-8").splitlines():
            if line.strip():
                try:
                    d = json.loads(line)
                    prev[d.get("文件", "")] = d
                except json.JSONDecodeError:
                    pass
    for r in rows:
        prev[r["文件"]] = r
    allrows = [prev[k] for k in sorted(prev)]
    rows = allrows
    # 同一张 OA 单被多张回单命中 → 只留最早一张，其余转待确认
    # （实测两条 1553 回单都命中 OA 单 2403724「电气配件申购」，一单不可能付两次同额）
    from collections import defaultdict as _dd
    _byrid = _dd(list)
    for r in rows:
        if r.get("结论") == "可入库" and r.get("OA单号"):
            _byrid[r["OA单号"]].append(r)
    for rid, rs in _byrid.items():
        if len(rs) > 1:
            rs.sort(key=lambda x: x.get("文件", ""))
            for r in rs[1:]:
                r["结论"] = "待确认"
                r["动作"] = "人工核对"
                r["理由"] = f"与 {rs[0]['文件']} 命中同一 OA 单 {rid}，疑似重复回单"
    jf_all.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows),
                      encoding="utf-8")
    print(f"\n累计判定 {len(rows)} 行（本次 {len(files)} 张）")
    try:
        from openpyxl import Workbook
        wb = Workbook()
        ws = wb.active
        ws.title = "回单判定"
        cols = ["文件", "sha", "金额", "项目名", "收款人", "结论", "动作", "理由",
                "OA单号", "OA事项", "OA类型", "OA状态", "项目"]
        ws.append(cols)
        for r in rows:
            ws.append([r.get(c, "") for c in cols])
        ws.freeze_panes = "A2"
        for c, w in zip("ABCDEFGHIJKLM", (34, 18, 10, 26, 30, 10, 30, 52, 12, 30, 10, 10, 14)):
            ws.column_dimensions[c].width = w
        xls = outdir / "index.xlsx"
        wb.save(xls)
        print(f"\n汇总表 → {xls}")
    except Exception as e:
        print("写 xlsx 失败：", e)

    from collections import Counter
    print("判定分布:", dict(Counter(r["结论"] for r in rows)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
