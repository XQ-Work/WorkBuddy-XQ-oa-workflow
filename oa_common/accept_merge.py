# -*- coding: utf-8 -*-
"""验收资料合并件：签字版 入库单 + 验收单 → `08 验收资料（事项-金额：N）.pdf`。

用户口径（2026-12-24）：
  · 签字版的入库单、验收单落进项目 `08_验收资料` 后，直接生成验收资料合并件；
  · 后续再补进签字版（数量增加）时重新生成（覆盖）。
  · 来源只认签字版（文件名带 签字/签章 或是无文字层扫描件），单据线出的未签版不收。
  · 预付款项目没有验收资料，不生成（没有签字源件自然跳过）。

落点：`20_项目\\<编号>-<事项>\\08_验收资料\\08 验收资料（<事项>-金额：<N>）.pdf`
金额：项目卡 合同额 → 预估金额 → 事项审批额 → 发票额 → 付款额（与归档命名同源）。
页序：入库单在前、验收单在后；同类按金额升序。

用法：
    python -m oa_common.accept_merge --project 20261117002
    python -m oa_common.accept_merge --all
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from oa_common import naming_std, paths, pdfscan, projcard

KINDS = ("入库单", "验收单")
AMT_KEYS = ("合同额", "预估金额", "事项审批额", "发票额", "付款额")
_AMT_RE = re.compile(r"金额[：:]\s*([\d,]+(?:\.\d+)?)")


def _proj_amount(proj):
    card = projcard.card_path(proj)
    kv = projcard._parse(card) if card.exists() else {}
    for k in AMT_KEYS:
        v = str(kv.get(k) or "").replace(",", "").strip()
        if v:
            try:
                return float(v)
            except ValueError:
                continue
    return None


def _kind_of(name):
    if "验收资料" in name:
        return None
    for k in KINDS:
        if k in name:
            return k
    return None


def signed_sources(proj):
    """项目 08_验收资料 下的签字版 入库单/验收单 列表（递归，含 其他\\）。"""
    d = Path(proj) / "08_验收资料"
    if not d.is_dir():
        return []
    out = []
    for f in d.rglob("*.pdf"):
        k = _kind_of(f.name)
        if not k:
            continue
        if not pdfscan.looks_signed(f):
            continue
        m = _AMT_RE.search(f.name)
        amt = float(m.group(1).replace(",", "")) if m else 0.0
        out.append((KINDS.index(k), amt, f.name, f))
    out.sort(key=lambda x: (x[0], x[1], x[2]))
    return [x[3] for x in out]


def target_path(proj):
    proj = Path(proj)
    short = proj.name.split("-", 1)[-1]
    amt = _proj_amount(proj)
    return proj / "08_验收资料" / naming_std.archive_name("验收资料", short, amt, "pdf")


def rebuild(proj, dry=False):
    """有签字版入库单+验收单就生成/重生成合并件；返回输出 Path 或 None。"""
    import pymupdf

    proj = Path(proj)
    srcs = signed_sources(proj)
    kinds = {_kind_of(f.name) for f in srcs}
    if not srcs or not all(k in kinds for k in KINDS):
        return None
    dst = target_path(proj)
    if dry:
        return dst
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.stem + ".tmp.pdf")
    doc = pymupdf.open()
    try:
        for f in srcs:
            with pymupdf.open(str(f)) as s:
                doc.insert_pdf(s)
        doc.save(str(tmp))
    finally:
        doc.close()
    tmp.replace(dst)
    # 验收单签字件到了 = 已验收：项目卡「验收」为空时补上（否则 nextstep 仍判等验收）
    try:
        import datetime as _dt
        card = projcard.card_path(proj)
        kv = projcard._parse(card) if card.exists() else {}
        if not str(kv.get("验收") or "").strip():
            projcard.upsert(proj, 验收=f"已到（{_dt.date.today():%Y-%m-%d}）")
    except Exception as e:
        print(f"[验收资料] 项目卡验收标记失败（不影响合并件）：{e}")
    return dst


def backfill(root=None, dry=False):
    root = Path(root or paths.ARCHIVE)
    done = []
    for d in sorted(root.iterdir()):
        if not d.is_dir() or "-" not in d.name:
            continue
        try:
            out = rebuild(d, dry=dry)
        except Exception as e:
            print(f"[验收资料] {d.name} 生成失败：{type(e).__name__}: {e}")
            continue
        if out:
            print(f"[验收资料] {d.name} → {out.name}（{len(signed_sources(d))} 件）")
            done.append(out)
    return done


def main():
    ap = argparse.ArgumentParser(description="生成/重生成 08 验收资料 合并件")
    ap.add_argument("--project", help="项目编号或项目夹名")
    ap.add_argument("--all", action="store_true", help="扫 20_项目 全部项目")
    ap.add_argument("--dry", action="store_true")
    a = ap.parse_args()
    if a.all:
        backfill(dry=a.dry)
        return 0
    if not a.project:
        ap.error("给 --project 或 --all")
    hits = [d for d in Path(paths.ARCHIVE).iterdir()
            if d.is_dir() and d.name.startswith(str(a.project))]
    if len(hits) != 1:
        print(f"项目定位失败：{a.project}（命中 {len(hits)} 个）")
        return 2
    out = rebuild(hits[0], dry=a.dry)
    if out:
        print(f"[验收资料] {hits[0].name} → {out.name}")
    else:
        print(f"[验收资料] {hits[0].name}：签字版入库单/验收单不齐，未生成")
    return 0


if __name__ == "__main__":
    sys.exit(main())
