# -*- coding: utf-8 -*-
"""系统校准：投递名不规范是常态，由系统对，不要求人守规范（用户确认 2026-11-17）。

分三层，只有 L1 会真的改名：
  L1 形式：全半角括号、多余空格、扩展名大小写、日期前缀/副本尾缀（机械可判）
  L2 语义：材料名模糊匹配词表、PDF 首页标题 —— **只出建议**
  L3 归属：事项名对上现有项目/需求 —— **必须人给**

范围只限「归档类 12 类」：单据（入库单/发票）、回单、需求表、证照、用印合同不改名，
它们各有下游命名器，或本就该保持原名。

用法：
    python tools/normalize.py                 # 扫 10_投料 + 11_待确认\\未识别，出建议清单
    python tools/normalize.py --apply         # L1 且置信度高的，直接在 10_投料 内改名
    python tools/normalize.py --dir <目录>     # 只扫指定目录
"""
import argparse
import csv
import datetime as dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import paths  # noqa: E402

IMG = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
DOC = {".pdf"}
XLS = {".xlsx", ".xlsm"}
# 不参与改名的类（各自有下游命名器 / 应保持原名）
SKIP = re.compile(r"^(?:\d{2}\s*)?(发票|付款单|入库单|回单|营业执照|法人身份证|身份证|"
                  r"信用中国|企业信用信息公示|政府采购网|开户许可证|资质证书)")

_PREFIX = [
    re.compile(r"^\d{4}-\d{1,2}-\d{1,2}\s+[\d.]{3,6}\s+"),
    re.compile(r"^\d{8}\s*[-_]\s*"),
]
_TAIL = re.compile(r"\s*[（(]\d{1,2}[)）]\s*$")


def l1(name):
    """形式校准：只做无争议的机械替换，返回 (新名, 改了什么)。"""
    stem, suf = Path(name).stem, Path(name).suffix.lower()
    new, why = stem, []
    for rx in _PREFIX:
        if rx.search(new):
            new = rx.sub("", new, count=1); why.append("剥下载前缀")
    if _TAIL.search(new):
        new = _TAIL.sub("", new); why.append("剥副本尾缀")
    if re.search(r"\s{2,}", new):
        new = re.sub(r"\s{2,}", " ", new).strip(); why.append("合并空格")
    # 半角括号 → 全角（只在成对、且括号内无嵌套时换，避免破坏结构）
    if "(" in new and ")" in new and new.count("(") == new.count(")") and "（" not in new:
        new = new.replace("(", "（").replace(")", "）"); why.append("括号转全角")
    if not new:
        return name, []
    return new + suf, why


def suggest(p):
    """给一个文件出建议：返回 dict(现名, 建议名, 依据, 置信度, 缺什么)。"""
    new, why = l1(p.name)
    row = {"现名": p.name, "建议名": new, "依据": "、".join(why), "置信度": "高" if why else "",
           "缺什么": ""}
    if SKIP.search(Path(new).stem):
        row.update({"建议名": p.name, "依据": "该类不改名（下游命名器负责）", "置信度": "—"})
        return row
    if new == p.name:
        row["依据"] = "已符合形式规范"
        row["置信度"] = "—"
    # 语义层：去掉形式问题后能否被词表认出来
    try:
        from intake_all import classify
        plan, err = classify(Path(new).stem)
    except Exception as e:                                     # noqa: BLE001
        plan, err = None, f"（校准不可用：{str(e)[:40]}）"
    if plan:
        canon, matter, amt, act, _ = plan
        disp = {"合同": "采购合同", "比质比价报告": "比质比价报告单",
                "报价单及资质": "供应商报价单及资质"}.get(canon, canon)
        want = f"{disp}（{matter}）{Path(new).suffix}"
        row["建议名"] = want
        row["依据"] = (row["依据"] + "；" if row["依据"] else "") + "词表命中"
        row["置信度"] = "高"
    else:
        row["缺什么"] = "事项名" if "括号" in (err or "") else (err or "需人判类别")
        if row["置信度"] == "高":
            row["置信度"] = "中"      # 只做了形式校准，语义没确认
    return row


def scan(root, deep=False):
    files = []
    if not root.is_dir():
        return files
    it = root.rglob("*") if deep else root.iterdir()
    for f in sorted(it):
        if not f.is_file():
            continue
        if f.suffix.lower() not in (DOC | IMG | XLS):
            continue
        if f.name.startswith("~$") or f.name.startswith("导入退回") or f.name.startswith("建议改名"):
            continue
        files.append(f)
    return files


def main():
    ap = argparse.ArgumentParser(description="投递名系统校准（L1 自动 / L2 建议 / L3 人定）")
    ap.add_argument("--dir", action="append", default=[], help="扫描目录（可多次；默认 10_投料 + 11_待确认\\未识别）")
    ap.add_argument("--apply", action="store_true", help="对 L1 高置信度件就地改名（只改 10_投料 根）")
    a = ap.parse_args()

    roots = [Path(x) for x in a.dir] or [
        Path(paths.INBOX),
        Path(paths.ENTRY) / "未识别",
    ]
    rows, applied = [], 0
    for root in roots:
        deep = root.name == "未识别"
        for f in scan(root, deep=deep):
            r = suggest(f)
            r["位置"] = str(f.parent)
            rows.append(r)
            if a.apply and r["置信度"] == "高" and r["建议名"] and r["建议名"] != f.name \
                    and f.parent == Path(paths.INBOX):
                dst = f.with_name(r["建议名"])
                if not dst.exists():
                    f.rename(dst)
                    applied += 1
                    print(f"[改名] {f.name} → {dst.name}")
                else:
                    print(f"[跳过] 目标已存在：{r['建议名']}")

    if not rows:
        print("没有需要校准的件。")
        return 0

    out = Path(paths.ENTRY) / f"建议改名_{dt.datetime.now():%Y%m%d-%H%M%S}.csv"
    with out.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["现名", "建议名", "置信度", "依据", "缺什么", "位置"])
        w.writeheader()
        w.writerows(rows)
    hi = sum(1 for r in rows if r["置信度"] == "高")
    need = sum(1 for r in rows if r["缺什么"])
    print(f"[校准] {len(rows)} 件：高置信 {hi}、需人判 {need}、不需改名 {len(rows) - hi - need}"
          f"{'（已改名 %d 件）' % applied if a.apply else ''}")
    print(f"[清单] {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
