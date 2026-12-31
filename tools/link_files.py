# -*- coding: utf-8 -*-
"""扫描全部文件，把每个文件挂到项目编号上——形成链条（用户 2026-11-21）。

为什么必须做：文件散在 20_项目（签字版）、50_记录\\生成版（生成版）、30_打印（待打印）、
40_归档（归档架），如果不统一记一份"文件 → 项目编号"，出了问题只能靠人翻目录。

关联方式（优先左→右）：
  ① 路径里含 `YYYYMMDDNNN-`（项目夹名或生成版目录）→ 直接取编号
  ② 文件名含项目简称 → 查项目列表匹配
  ③ 文件名含入库单号 CGSH… → 查 入库单 表反查项目
  ④ 都没有 → 记为未关联，列出来给人看

不做全文检索、不做模糊猜测——**宁可不挂，也不挂错**。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import ledger_db, paths  # noqa: E402

RE_CODE = re.compile(r"(20\d{6}\d{3})-")
RE_RID = re.compile(r"(CGSH\d{12})")

# 阶段目录 -> 类型名
KIND_OF = {
    "01_申购单": "申购单", "02_事项审批": "事项审批", "03_比质比价": "比质比价",
    "04_报价资质": "报价资质", "05_合同会签": "合同会签", "06_采购合同": "采购合同",
    "07_付款": "付款", "08_验收资料": "验收资料", "09_银行回单": "银行回单",
}

SCAN_ROOTS = [
    (Path(paths.DATA) / "20_项目", False),
    (Path(paths.DATA) / "50_记录" / "生成版", True),
    (Path(paths.DATA) / "30_打印", True),
    (Path(paths.DATA) / "40_归档", False),
]

SKIP_SUFFIX = {".tmp", ".log", ".pyc"}
SKIP_NAME = {"项目文件目录.xlsx", "_项目卡.md", "_归档总览.xlsx",
             "文档总目录.xlsx", "交付台账.xlsx"}
# 测试/示例目录不参与（示例_20261108 是当初的样例数据）
SKIP_DIR_PARTS = {"示例_20261108", "_旧样本", "台账快照（随档留一份）"}


def _projects():
    """[{code, name, short}]"""
    out = []
    root = Path(paths.ARCHIVE)
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.is_dir() and "-" in d.name:
            code, name = d.name.split("-", 1)
            short = name.split("〔")[0]
            out.append({"code": code, "name": d.name, "short": short})
    return out


def _kind_of(p, root):
    for part in p.parts:
        if part in KIND_OF:
            return KIND_OF[part]
    return root.name if root.name else ""


def scan(dry=False):
    projs = _projects()
    by_rid = {}
    try:
        for r in (dict(x) for x in ledger_db.conn().execute("SELECT 单号,项目编号 FROM 入库单")):
            if r.get("项目编号"):
                by_rid[r["单号"]] = r["项目编号"]
    except Exception:
        pass

    stats = {"总": 0, "按路径": 0, "按简称": 0, "按单号": 0, "未关联": 0}
    unlinked = []

    for root, is_gen in SCAN_ROOTS:
        if not root.is_dir():
            continue
        for f in root.rglob("*"):
            if not f.is_file() or f.suffix.lower() in SKIP_SUFFIX or f.name in SKIP_NAME:
                continue
            if any(part in SKIP_DIR_PARTS for part in f.parts):
                continue
            stats["总"] += 1
            code, name, how = "", "", ""

            m = RE_CODE.search(str(f))
            if m:
                code = m.group(1)
                how = "路径含项目编号"
                stats["按路径"] += 1
            else:
                for pj in projs:
                    if pj["short"] and pj["short"] in f.stem:
                        code, name, how = pj["code"], pj["name"], "文件名含项目简称"
                        stats["按简称"] += 1
                        break
                if not code:
                    mr = RE_RID.search(f.stem)
                    if mr and by_rid.get(mr.group(1)):
                        code = by_rid[mr.group(1)]
                        how = "按入库单号反查"
                        stats["按单号"] += 1

            if code and not name:
                name = next((p["name"] for p in projs if p["code"] == code), "")

            if not code:
                stats["未关联"] += 1
                unlinked.append(str(f))
            if not dry:
                ledger_db.save_file(f, code, name, _kind_of(f, root), is_gen, how)

    return stats, unlinked


if __name__ == "__main__":
    dry = "--dry" in sys.argv
    st, un = scan(dry)
    print(("试算" if dry else "扫描") + "：", st)
    if un:
        print(f"\n未关联 {len(un)} 个：")
        for x in un[:15]:
            print("  ", Path(x).name)
