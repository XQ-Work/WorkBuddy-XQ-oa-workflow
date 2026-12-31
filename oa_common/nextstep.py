# -*- coding: utf-8 -*-
"""推导一个项目「下一步该做什么」。

输入：齐套（kit.evaluate）+ 项目卡金额 + 九类现状
输出：action / kind(system|manual|wait) / why / cmd / later

规则表（2026-11-20 用户确认，含 06 用印边界）：
   ① 缺 01              → 生成申购单        system
   ② 有 01 缺 02        → 发事项审批草稿    system
   ③ 02 在途            → 等待审批          wait（带节点/人）
   ④ ≥2000 缺 03        → 生成比质比价      system（需 04 有 ≥3 家）
   ⑤ ≥2000 缺 04        → 收供应商报价      manual
   ⑥ ≥2000、03+04 齐、缺 05 → 发合同会签    system（需 06 未用印文字版）
   ⑦ 05 办结、缺 06     → 签合同盖章        manual
   ⑧ 缺 07              → 付款（OA/线下）   system/manual
   ⑨ 07 齐缺 08         → 做验收单签字      manual
   ⑩ 08 齐缺 09         → 等银行回单        wait
   ⑪ 齐套               → 可归档            system

**06 的边界**（用户 2026-11-20 指出）：如果 `06_采购合同` 里只有「已用印」那份，
说明会签已经做过了，不能再判「缺 06 待会签」——此时把 06 视为已有。
"""
from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from oa_common import kit, ledger_db, paths

LATER_BIG = "后面还要：比价 → 会签 → 签合同 → 付款 → 验收 → 回单 → 归档"
LATER_SMALL = "后面还要：付款 → 验收 → 回单 → 归档"
STAGE_ORDER = ["01_申购单", "02_事项审批", "03_比质比价", "04_报价资质",
               "05_合同会签", "06_采购合同", "07_付款", "08_验收资料", "09_银行回单"]
SHORT = {"01_申购单": "申购单", "02_事项审批": "事项审批", "03_比质比价": "比价单",
         "04_报价资质": "报价资质", "05_合同会签": "合同会签", "06_采购合同": "采购合同",
         "07_付款": "付款", "08_验收资料": "验收", "09_银行回单": "回单"}


def _eighty_missing(code, tier="small"):
    """08 齐不齐：验收单 + 入库单 + （≥2000 时）现场照片。

    照片算 08 的组成部分（用户 2026-11-20 定，方案 A）：它是"东西确实装上了"的凭证。
    """
    proj = _proj(code)
    if not proj or not (proj / "08_验收资料").is_dir():
        return ["验收单", "入库单"]
    # 只看归档区本层的文件；生成版\ 子目录不参与齐套（用户 2026-11-21 定）
    # 2026-12-14：入库单/验收单在 `其他\`（naming_std._TO_OTHER），也要算进来
    names = "".join(f.name for f in (proj / "08_验收资料").iterdir() if f.is_file())
    _alt = proj / "08_验收资料" / "其他"
    if _alt.is_dir():
        names += "".join(f.name for f in _alt.iterdir() if f.is_file())
    lack = []
    if "验收单" not in names:
        lack.append("验收单")
    if "入库单" not in names:
        lack.append("入库单")
    if tier == "big" and "照片" not in names:
        lack.append("现场照片")
    return lack


def _stage_count(code, stage):
    """该类现有件数与签字件数（来自 齐套 表；表空时回退扫目录）。"""
    try:
        k = ledger_db.kit_of(code) or {}
        v = k.get(stage) or {}
        if v:
            return v.get("files", 0), v.get("signed", 0)
    except Exception:
        pass
    proj = _proj(code)
    if proj and (proj / stage).is_dir():
        fs = [f for f in (proj / stage).iterdir() if f.is_file()]
        return len(fs), 0
    return 0, 0


def _proj(code):
    root = Path(paths.ARCHIVE)
    if not root.is_dir():
        return None
    for d in root.iterdir():
        if d.is_dir() and d.name.startswith(str(code)):
            return d
    return None


def _need_accept(proj):
    """项目卡「验收」为空 = 货/服务还没验收（预付款最常见），不能算办结。

    用户 2026-12-07 指出：厌氧区推流器桨叶是预付款，只付了款、还没验收，
    回单到就被判「可归档」是错的——入库单、验收单后到，册子已经封了。
    只拦自动归档（本函数供 nextstep 用），人工 `archive` 仍可强制。
    """
    try:
        from oa_common import projcard as _pc
        kv = _pc._parse(_pc.card_path(Path(proj)))
        return not str(kv.get("验收") or "").strip()
    except Exception:
        return False


def _in_window(row_time, code, slack_days=30):
    """单日期不能比项目建档早 30 天以上——否则是历史同名项目被误挂。"""
    import datetime as _d
    day = (row_time or "")[:10].replace("-", "")
    if not (len(day) == 8 and str(code)[:8].isdigit()):
        return True
    try:
        d_row = _d.date(int(day[:4]), int(day[4:6]), int(day[6:8]))
        c = str(code)
        d_code = _d.date(int(c[:4]), int(c[4:6]), int(c[6:8]))
        return (d_code - d_row).days <= slack_days
    except Exception:
        return True


def _flows(code):
    """该项目的所有 OA 单（库为主，JSON 兜底）。"""
    import json
    try:
        rows = [r for r in ledger_db.load_flows() if str(r.get("code")) == str(code)]
        if rows:
            return rows
    except Exception:
        pass
    cache = Path(paths.DATA) / "50_记录" / "缓存" / "mine_all.json"
    if not cache.exists():
        return []
    try:
        return [r for r in json.loads(cache.read_text(encoding="utf-8"))
                if str(r.get("code")) == str(code)]
    except Exception:
        return []


def _oa_live(code):
    """该项目在 OA 里还没办结的单（kind -> row）。"""
    rows = _flows(code)
    if not rows:
        return {}
    out = {}
    for r in rows:
        if r.get("state") == "在途" and _in_window(r.get("time"), code):
            out.setdefault(r.get("kind"), r)
    return out


def _oa_done(code, kind):
    """该项目某类流程已办结的单（取最近一条）。"""
    rows = _flows(code)
    if not rows:
        return None
    hits = [r for r in rows if r.get("kind") == kind and r.get("state") == "已办结"
            and _in_window(r.get("time"), code)]
    return max(hits, key=lambda x: x.get("time") or "") if hits else None


def _sg_state(proj, code=None):
    r"""申购单走到哪：none(没生成打印件) / printed(有打印件未签字) / signed(有签字扫描件)。

    落点区别（2026-11-20 用户指出）：
      - 生成的打印件在 `30_打印\<年>\<日>\申购单（事项·金额：N）.pdf`
      - 项目夹 `01_申购单` 只放 Excel 底稿与**签字扫描件**
    """
    d = proj / "01_申购单"
    files = [f for f in d.iterdir() if f.is_file() and not f.name.startswith("~$")] if d.is_dir() else []
    names = [f.name for f in files]

    # 签字扫描件：PDF 且没有文字层（扫描件），或文件名带签字标记
    signed = []
    for f in files:
        if f.suffix.lower() != ".pdf":
            continue
        if any(k in f.name for k in ("签字", "签章", "扫描", "已签")):
            signed.append(f)
            continue
        try:
            import pymupdf
            doc = pymupdf.open(str(f))
            txt = "".join(pg.get_text() for pg in doc)
            doc.close()
            if len(txt.strip()) < 20:          # 无文字层 = 扫描件
                signed.append(f)
        except Exception:
            pass

    if signed:
        return "signed", "申购单已签字"

    # 打印件：30_打印 下按事项名找
    matter = proj.name.split("-", 1)[-1] if "-" in proj.name else proj.name
    printed = list((Path(paths.PRINTED) if hasattr(paths, "PRINTED") else Path(paths.DATA) / "30_打印").rglob(f"*申购单*{matter}*.pdf"))
    if printed:
        return "printed", "打印件已生成，但还没签字扫描回来"
    return "none", "还没生成申购单打印件"


def _has_stamped_only(proj):
    """06 里只有「已用印」的 → 会签已过。"""
    d = proj / "06_采购合同"
    if not d.is_dir():
        return False
    files = [f.name for f in d.iterdir() if f.is_file() and not f.name.startswith("~$")]
    if not files:
        return False
    stamped = [n for n in files if "用印" in n or "签章" in n or "盖章" in n]
    return bool(stamped) and len(stamped) == len(files)


def _quote_count(proj):
    """04 里能算几家报价。

    原来是按文件名粗算，一份合并 PDF 里三家只算 1 家（2026-12-08 实测
    「出水自行监测视频监控及安装」明明有 3 家，项目卡却写「还差 2 家」）。
    有人工核价缓存的按缓存里的供应商数算，没缓存的仍按文件名兜底。
    """
    from oa_common import quote
    d = proj / "04_报价资质"
    if not d.is_dir():
        return 0
    names = set()
    for f in d.iterdir():
        if not f.is_file() or f.name.startswith("~$"):
            continue
        try:
            cached = quote.load_cache(f)
        except Exception:
            cached = None
        if cached:
            names.update(str(k) for k in cached)
            continue
        stem = f.stem
        for sep in ("（", "("):
            if sep in stem:
                stem = stem.split(sep)[0]
        names.add(stem)
    return len(names)


def next_step(code, amount=None):
    """返回 dict；判不出返回 kind='unknown'。"""
    proj = _proj(code)
    if proj is None:
        return {"ok": False, "why": f"找不到项目夹 {code}"}

    r = kit.evaluate(proj, amount)
    if not r["amount"]:
        try:
            from tools.print_form import _amount_of
            alt = _amount_of(code)
            if alt:
                r = kit.evaluate(proj, alt)
        except Exception:
            pass
    missing = list(r["missing"])
    amt = r["amount"]
    tier = r["tier"]
    stamped_only = _has_stamped_only(proj)

    # 06 有已用印件 → 视为已有（会签必然已经做过）
    if stamped_only and "06_采购合同" in missing:
        missing.remove("06_采购合同")
        r["have"].append("06_采购合同")

    def out(action, kind, why, cmd=None, later=""):
        return {"ok": True, "code": code, "name": proj.name, "amount": amt,
                "tier": tier, "got": r["got"], "total": r["total"],
                "missing": r["missing"], "action": action, "kind": kind,
                "why": why, "cmd": cmd, "later": later,
                "dir": str(proj)}

    # ① 缺 01：生成版里有 xlsx = 已生成待签字，不是“起点缺失”（2026-11-21 修）
    # 中途接手（2026-12-29 修）：01 豁免、不算缺，继续判后续环节（此前直接返回「历史件缺失」，
    # 把已经出好比价单的中途项目也压在这，状态永远不往前走）。
    if "01_申购单" in missing:
        try:
            from oa_common import projcard as _pc
            _kv = _pc._parse(_pc.card_path(proj))
            if "中途" in str(_kv.get("接手类型") or ""):
                missing.remove("01_申购单")
                r["missing"] = [x for x in r["missing"] if x != "01_申购单"]
                if "01_申购单" not in r["have"]:
                    r["have"].append("01_申购单")
        except Exception:
            pass

    if "01_申购单" in missing:
        # 生成源 = 50_记录/生成版（2026-11-24 用户定，沿用旧目录名）；废弃的 生成源 只读兼容。
        # 两边可能有同名副本，按文件名去重后再算份数，否则会虚报「已生成 N 份」。
        _seen, _gf = set(), []
        for _root in paths.gen_roots():
            _gen = Path(_root) / proj.name / "01_申购单"
            if not _gen.is_dir():
                continue
            for f in sorted(_gen.iterdir()):
                if f.is_file() and f.suffix.lower() == ".xlsx" and f.name not in _seen:
                    _seen.add(f.name)
                    _gf.append(f)
        if _gf:
            return out("打印签字", "manual",
                       f"已生成 {len(_gf)} 份申购单，项目夹里还没有签字件",
                       f"打印 生成版\\{proj.name}\\01_申购单\\{_gf[-1].name} → 签字 → 扫描投 10_投料",
                       "签字件回来后齐套自动推进")
        return out("生成申购单", "system",
                   "没有申购单，流程起点缺失",
                   f"python oa.py sg {code}",
                   "→ 事项审批 → 比价 → 会签 → 合同 → 付款 → 验收 → 归档")

    # ②b 该环节的 OA 单已在途 → 等审批，不再建议重发
    live = _oa_live(code)
    _WAIT = {"事项审批": ("02_事项审批", "等事项审批"),
             "合同会签": ("05_合同会签", "等合同会签"),
             "付款申请": ("07_付款", "等付款审批")}
    for k, (stage, label) in _WAIT.items():
        if stage in r["missing"] and k in live:
            row = live[k]
            node = row.get("node") or ""
            # 并行提示：等审批时可以先把后面能做的做掉（用户 2026-11-20 指出）
            extra = []
            for _st, _nm in (("03_比质比价", "比价"), ("04_报价资质", "报价"),
                             ("06_采购合同", "合同")):
                if _st == stage:
                    continue
                _f, _sg = _stage_count(code, _st)
                if _f and not _sg:
                    extra.append(f"{_nm} {_f} 件")
            if extra:
                later2 = f"顺便可做：补签字（{'、'.join(extra)}都已备好，缺签字件）"
            else:
                later2 = "办结后自动进入下一步"
            return out(f"{label}（{node}）", "wait",
                       f"{row.get('time','')[:10]} 已提交，{node} 待处理",
                       None, later2)


    # ② 缺 02：先看 OA 是否已办结（办结了就只是没打打印件）
    if "02_事项审批" in missing:
        done = _oa_done(code, "事项审批")
        if done:
            return out("补打事项审批打印件", "manual",
                       f"OA 已批完（单号 {done['rid']}），本地还没存打印件",
                       f"python tools/print_form.py --requestid {done['rid']} --force",
                       LATER_BIG if tier == "big" else LATER_SMALL)
        st, desc = _sg_state(proj)
        if st == "none":
            return out("生成申购单打印件", "system",
                       f"{desc}；生成后打印签字，再发起事项审批",
                       f"python oa.py sg {code}",
                       LATER_BIG if tier == "big" else LATER_SMALL)
        if st == "printed":
            return out("申购单补签字", "manual",
                       f"{desc}；签好扫描后再发 OA 审批", None,
                       LATER_BIG if tier == "big" else LATER_SMALL)
        return out("发事项审批 OA 草稿", "system",
                   "申购单已签字，可以发起审批了",
                   "python oa.py flush   # 补 m02 后重跑",
                   LATER_BIG if tier == "big" else LATER_SMALL)

    # 小额链路：<2000 只需 01/02/07/08/09
    # 2026-11-29 修顺序：08 验收（验收单/入库单签字）必须在 07 付款之前——
    # 原来先判 07，导致 08 完全空的项目也显示「线下付款（纸质签字）」，
    # 跳过验收签字这一步（实心轮/土方建材/硫酸/易制爆四个项目即此）。
    if tier == "small":
        if "08_验收资料" in missing:
            lack = _eighty_missing(code, tier)
            if lack:
                return out(f"补{'、'.join(lack)}", "manual",
                           f"08 里缺{'、'.join(lack)}；验收单与入库单都要有才算齐",
                           None, "后面还要：线下付款（纸质签字）→ 等回单 → 归档")
            return out("做验收单并签字", "manual",
                       "验收件已齐，待签字", None, "后面还要：线下付款（纸质签字）→ 等回单 → 归档")
        if "07_付款" in missing:
            return out("线下付款（纸质签字）", "manual",
                       f"金额 {amt:.0f} < 2000，不走 OA 付款申请",
                       None, "后面还要：等回单 → 归档")
        if "09_银行回单" in missing:
            # 2026-11-29：07 有件≠付款走完，OA 付款申请可能仍在审批——
            # 此时显示「等回单」会跳过审批环节（池体护栏门/厌氧区桨叶）。
            _pay = _oa_live(code).get("付款申请")
            if _pay:
                return out(f"等付款申请办结（{_pay.get('node') or '审批中'}）", "wait",
                           f"OA 付款申请 {_pay['rid']} 仍在途，等审批完才会付款", None, "")
            return out("等银行回单", "wait",
                       "万事俱备，只差回单到账", None, "")
        if _need_accept(proj):
            return out("等验收", "manual",
                       "已付款但还没验收（预付款/货未到），先别封册",
                       "收到 08 验收资料（验收单/入库单）后再归档",
                       "回单与验收齐了再进档")
        return out("可归档", "system", "五类齐套", f"python oa.py archive {code}", "")

    # ③ ≥2000：比价
    if "03_比质比价" in missing:
        n_f, n_s = _stage_count(code, "03_比质比价")
        if n_f and not n_s:
            return out("比价单补签字", "manual",
                       f"比价材料已有 {n_f} 件，缺签字扫描件；签好扫描回来即可",
                       None, LATER_BIG if tier == "big" else LATER_SMALL)
        # 生成件按 2026-12-02 口径只在生成版、项目夹只收签字件：生成版有 docx 也算
        # 「待签」，别再叫人「生成比质比价报告单」（2026-12-08）
        _gen3 = paths.GEN_SRC / proj.name / "03_比质比价"
        if _gen3.is_dir() and any(_gen3.glob("*.docx")):
            return out("比价单补签字", "manual",
                       "比价单已生成（生成版），缺签字扫描件；签好扫描回来即可",
                       None, LATER_BIG if tier == "big" else LATER_SMALL)
        nq = _quote_count(proj)
        if nq < 3:
            return out("收供应商报价（还差 %d 家）" % (3 - nq), "manual",
                       f"比价需要 ≥3 家，现有 {nq} 家", None,
                       "→ 生成比价单 → 会签 → 合同 → 付款 → 验收 → 归档")
        return out("生成比质比价报告单", "system",
                   f"04 已有 {nq} 家报价，缺比价单",
                   f"python tools/gen_bijia.py --code {code}",
                   "后面还要：会签 → 签合同 → 付款 → 验收 → 回单 → 归档")

    # ④ 会签：三份前件都要**签字版**才让往下走（用户 2026-11-20 指出）
    if "05_合同会签" in missing:
        lack = []
        # 只卡 03：会签审的是合同文本本身，合同签字在盖章环节（06 不查）
        # 04 不卡签字（2026-12-04 用户定）：报价资质的定稿判据是「收到原件即定稿」，
        # 命名也不加「已签字」标注，此前按签字卡会让项目永远停在「报价资质补签字」。
        for st, nm in (("03_比质比价", "比质比价报告单"),):
            f_n, s_n = _stage_count(code, st)
            if f_n and not s_n:
                lack.append(nm)
        if lack:
            return out(f"{'、'.join(lack)}补签字", "manual",
                       f"{'、'.join(lack)}已有文件，但缺签字扫描件；签好回传后才能发会签",
                       None, "→ 发会签 → 盖章 → 付款 → 验收 → 归档")
        if "06_采购合同" in r["missing"]:
            return out("先起草合同文本（未用印）", "manual",
                       "会签要审合同条款，缺未用印文字版", None,
                       "→ 发会签 → 盖章 → 付款 → 验收 → 归档")
        return out("发合同会签 OA 草稿", "system",
                   "03/04/06 齐，缺会签",
                   "python oa.py flush   # 补 m05 后重跑",
                   "→ 盖章 → 付款 → 验收 → 归档")

    # ⑤ 合同（走到这里说明 05 已有、06 缺）
    if "06_采购合同" in r["missing"]:
        return out("盖章并用印扫描归档", "manual",
                   "会签已过，缺用印版合同", None,
                   "→ 付款 → 验收 → 归档")

    # ⑥ 付款
    if "07_付款" in missing:
        return out("发付款申请 OA 草稿", "system",
                   f"金额 {amt:.0f} ≥ 2000，走 OA 付款",
                   "python oa.py flush   # 补 m06 后重跑",
                   "→ 验收 → 回单 → 归档")

    # ⑦ 验收：验收单 + 入库单都要有（照片不算齐套条件）
    if "08_验收资料" in missing:
        lack = _eighty_missing(code, tier)
        if lack:
            return out(f"补{'、'.join(lack)}", "manual",
                       f"08 里缺{'、'.join(lack)}；验收单与入库单都要有才算齐",
                       None, "后面还要：等回单 → 归档")
        return out("做验收单并签字", "manual",
                   "付款件已齐，缺验收单", None, "后面还要：等回单 → 归档")

    # ⑧ 回单
    if "09_银行回单" in missing:
        # 2026-11-29：同小额分支——OA 付款申请在途时不能显示「等回单」，
        # 否则掩盖审批未完成、误以为可以归档。
        _pay = _oa_live(code).get("付款申请")
        if _pay:
            return out(f"等付款申请办结（{_pay.get('node') or '审批中'}）", "wait",
                       f"OA 付款申请 {_pay['rid']} 仍在途，等审批完才会付款", None, "")
        return out("等银行回单", "wait",
                   "只差回单到账", None, "")

    if _need_accept(proj):
        return out("等验收", "manual",
                   "已付款但还没验收（预付款/货未到），先别封册",
                   "收到 08 验收资料（验收单/入库单）后再归档",
                   "回单与验收齐了再进档")
    return out("可归档", "system", "九类齐套", f"python oa.py archive {code}", "")


def brief(code, amount=None):
    """一行展示，给台账/终端用。"""
    r = next_step(code, amount)
    if not r.get("ok"):
        return f"{code}｜{r.get('why')}"
    tag = {"system": "▶", "manual": "✎", "wait": "⏳"}.get(r["kind"], "·")
    return (f"{r['name']}｜{r['got']}/{r['total']}｜{tag} {r['action']}"
            + (f"  ({r['why']})" if r.get("why") else ""))


def all_projects():
    root = Path(paths.ARCHIVE)
    out = []
    if not root.is_dir():
        return out
    for d in sorted(root.iterdir()):
        if d.is_dir() and "-" in d.name:
            out.append(next_step(d.name.split("-", 1)[0]))
    return out


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1:
        r = next_step(sys.argv[1])
        if not r.get("ok"):
            print(r.get("why"))
        else:
            print(f"\n{r['name']}  金额 {r['amount']:.0f}  齐套 {r['got']}/{r['total']}")
            print(f"  缺：{'、'.join(SHORT.get(s, s) for s in r['missing']) or '无'}")
            print(f"  ▶ 下一步：{r['action']}")
            print(f"    为什么：{r['why']}")
            if r.get("cmd"):
                print(f"    怎么做：{r['cmd']}")
            if r.get("later"):
                print(f"    往后：{r['later']}")
    else:
        for r in all_projects():
            print(brief(r["code"]) if r.get("ok") else r.get("why"))
