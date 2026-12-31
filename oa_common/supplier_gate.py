# -*- coding: utf-8 -*-
"""收款方闸门（2026-12-02）：合同会签（乙方）与付款申请（收款单位）发草稿前，
必须与本项目真实供应商一致。**空值也拦**，并登记到「缺供应商清单」。

背景（两次真实事故）：
  · 2026-11-26：草市/厌氧两个项目的付款 seller 都填成「南京诺然」，草市实为「南京飞力」
  · 2026-12-01 全流程验证复现：项目卡供应商栏为空时，原实现 `if _truth and ...` 直接短路，
    填任意公司都能过闸、草稿照发

真相源优先级（都不依赖项目夹在哪个区）：
  1. 台账.db「发票.销售方」      —— 付款依据，最可靠
  2. 台账.db「入库单.供应商」    —— 发票未录入时兜底
  3. 项目卡「供应商」栏          —— 比质比价出单时写入（2026-12-02 起）

清单落点：50_记录\\视图\\缺供应商清单.md（jsonl 支撑，按 编号+表单 去重取最新）
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

from oa_common import paths, projcard
from oa_common import supplier_of as so

VIEW = Path(paths.DATA) / "50_记录" / "视图"
MD = VIEW / "缺供应商清单.md"
JL = VIEW / "缺供应商清单.jsonl"


def truth_of(code, proj=None):
    """本项目真实供应商；取不到返回空串。

    2026-12-04：调用方（m05 合同会签）只传了 code、没传 proj，项目卡这一档等于没生效，
    凯泉这种「比价定标写进项目卡、但还没开发票」的项目会被判成「未登记」而拦死。
    这里补一步：没给 proj 时按编号找唯一项目夹（多候选不猜，宁可按未登记处理）。
    """
    t = so.of_code(code)
    if t:
        return t
    if proj is None and code:
        try:
            hits = [d for d in Path(paths.ARCHIVE).glob(f"{code}-*") if d.is_dir()]
            proj = hits[0] if len(hits) == 1 else None
        except Exception:
            proj = None
    if proj:
        try:
            return str(projcard._parse(projcard.card_path(proj)).get("供应商") or "").strip()
        except Exception:
            return ""
    return ""


def _log(code, matter, form, seller, why, truth=""):
    """登记一条（jsonl 追加，同 编号+表单 保留最新）。"""
    try:
        VIEW.mkdir(parents=True, exist_ok=True)
        rec = {"ts": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"), "code": code or "",
               "matter": matter or "", "form": form, "seller": seller or "",
               "truth": truth or "", "why": why}
        with JL.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        _render()
    except Exception:
        pass          # 清单写不进去不能反过来阻断业务


def _render():
    """jsonl → md，按 编号+表单 去重（后写覆盖先写）。"""
    if not JL.exists():
        return
    latest = {}
    for line in JL.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
        except Exception:
            continue
        latest[(r.get("code"), r.get("form"))] = r
    rows = sorted(latest.values(), key=lambda r: (r.get("code") or "", r.get("form") or ""))
    L = ["# 缺供应商 / 供应商不符 清单", "",
         f"> 由闸门自动登记，最近更新 {dt.datetime.now().strftime('%Y-%m-%d %H:%M')}。"
         "共 **%d** 条。" % len(rows), "",
         "> 处理办法：在项目卡「供应商」栏填真实供应商（或在台账录入该项目的发票/入库单），"
         "然后重发；重发成功后此条不会自动消失，可手工删掉对应行。", "",
         "| 时间 | 项目编号 | 事项 | 表单 | 队列填的 | 实际应为 | 原因 |",
         "|---|---|---|---|---|---|---|"]
    for r in rows:
        L.append(f"| {r.get('ts')} | {r.get('code') or '—'} | {r.get('matter')} | {r.get('form')} "
                 f"| {r.get('seller') or '—'} | {r.get('truth') or '（未登记）'} | {r.get('why')} |")
    MD.write_text("\n".join(L) + "\n", encoding="utf-8")


def check(form, code, matter, seller, proj=None, log=True):
    """核对收款方。返回 (ok, truth, why)。

    ok=False 时 why 说明是「不符」还是「未登记」（后者 truth 为空）。
    """
    truth = truth_of(code, proj)
    if not seller:
        why = "队列没有收款单位，无法发草稿"
        if log:
            _log(code, matter, form, seller, why, truth)
        return False, truth, why
    if not truth:
        why = "项目未登记供应商（项目卡空、台账无发票/入库单）"
        if log:
            _log(code, matter, form, seller, why, truth)
        return False, truth, why
    if not so.match(seller, truth):
        why = "收款单位与项目供应商不符"
        if log:
            _log(code, matter, form, seller, why, truth)
        return False, truth, why
    return True, truth, ""
