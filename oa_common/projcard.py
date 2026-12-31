# -*- coding: utf-8 -*-
r"""项目卡 `_项目卡.md`：项目夹里的“身份证”（用户确认 2026-11-16）。

定位：**主档（oa_automation.db 的 projects）是唯一真相，卡只是它的只读投影。**
所以本模块只做「读旧值 → 合并新值 → 重写」，不做任何业务判断；手改会在下次刷新时丢失。

字段固定这几项：项目编号 / 项目全名 / 事项 / 建档时间 / 来源 / 预估金额 / 归档架 / 状态 / 齐套 / 更新时间。
没有的留空，不猜。

`归档架` 取值与 `40_归档\<年>\` 下的两个架同名：`采购合同`（金额 ≥2000）/ `日常采购`（<2000），
与 `intake_all.py` 归档时的判据同一个阈值——立项写预判值，归档后以实际架为准。

用法（代码内）：
    from oa_common import projcard
    projcard.upsert(proj, 来源="需求表：11月申购单.xlsx", 预估金额="1724.00")
    projcard.touch(proj, 来源="投料：申购单（X）.pdf")   # 卡不存在才写，已存在只补空字段
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

CARD = "_项目卡.md"
# 金额字段（用户 2026-11-21 定）：正常四者一致，但不排除有差
#   · 事项审批额：02_事项审批 批下来的
#   · 合同会签额：05_合同会签 走会签的
#   · 合同额：06_采购合同 用印后的
#   · 发票额：供应商开票金额
#   · 付款额：实际付出去的钱
# 反查项目时任一金额命中即可，不要只看一个 —— 只看「预估金额」会因它常为空而全落空。
# 金额字段（用户 2026-11-21 精简）：会签与合同同值，合并成「合同额」，
# 不再单列「合同会签额」——五个字段已经够用，少一个少一处对不上的可能。
AMOUNT_KEYS = ["预估金额", "事项审批额", "合同额", "发票额", "付款额"]
# 供应商（2026-11-26 用户定）：付款申请收款单位的核对基准，从发票销售方/入库单供应商回填
ORDER = ["项目编号", "项目全名", "事项", "建档时间", "来源"] + AMOUNT_KEYS + \
        ["供应商", "接手类型", "业务月份", "归档架", "验收", "入库单号", "状态", "齐套", "更新时间"]
HEAD = "# 项目卡\n\n> 本文件由程序生成，手改会在下次刷新时丢失。金额与状态以主档为准。\n"


def card_path(proj):
    return Path(proj) / CARD


def _parse(path):
    """从既有卡里取键值，返回 dict（只认固定字段）。

    卡是 Markdown 表格 `| 键 | 值 |`（2026-11-17 起）；同时兼容早期的 `- 键：值`。
    注意：读与写必须是同一种格式——之前 `_render` 写表格、`_parse` 只认短横线，
    导致 upsert 每次都从空白重建，把没传的字段全冲掉（2026-11-17 修）。
    """
    out = {}
    if not path.exists():
        return out
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if s.startswith("|"):                       # 表格行
                cells = [c.strip() for c in s.strip("|").split("|")]
                if len(cells) >= 2 and cells[0] in ORDER:
                    out[cells[0]] = cells[1]
                continue
            if not s.startswith("- ") or "：" not in s:  # 早期格式
                continue
            k, v = s[2:].split("：", 1)
            if k.strip() in ORDER:
                out[k.strip()] = v.strip()
    except OSError:
        return {}
    return out


def _render(d):
    lines = [HEAD, "| 项 | 值 |", "|---|---|"]
    for k in ORDER:
        lines.append(f"| {k} | {d.get(k, '')} |")
    return "\n".join(lines) + "\n"


def upsert(proj, **kw):
    """合并写：只覆盖传进来的非空字段，其余保留。返回卡的 Path。"""
    p = card_path(proj)
    cur = _parse(p)
    for k, v in kw.items():
        if k not in ORDER or v is None or str(v).strip() == "":
            continue
        cur[k] = str(v).strip()
    cur.setdefault("项目全名", Path(proj).name)
    cur["更新时间"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(_render(cur), encoding="utf-8")
    # 齐套随件自动刷新（2026-11-26）：签字件落位后项目卡必须同步，否则卡停在旧快照
    # （三个项目回传签字版申购单后卡仍报「缺 申购单(待签)」即此因）。所有写卡路径
    # （收料/金额/付款/回单/比价）统一在这里兜底，不再逐个调用点加钩子。
    # kit.refresh 内部再写卡时会显式带「齐套」参数，据此跳过、避免递归。
    if "齐套" not in kw:
        try:
            from oa_common import kit
            kit.refresh(Path(proj))
        except Exception:
            pass
    return p


def touch(proj, **kw):
    """卡已存在就只补空字段，不覆盖已有值（收料时用，避免每次重写）。"""
    p = card_path(proj)
    if not p.exists():
        return upsert(proj, **kw)
    cur = _parse(p)
    add = {k: v for k, v in kw.items() if k in ORDER and not cur.get(k) and v}
    return upsert(proj, **add) if add else p
