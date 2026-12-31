# -*- coding: utf-8 -*-
"""报价单 OCR 提数（E8 · 半自动，2026-11-11）

背景：老技能 `TRAE-XQ-bizhijie-report` 的流程是
    报价单 PDF → 渲染 → OCR → 【智能体读文本，提数】→ 写 PDF_DATA_CONFIG → 出报告
其中"提数"从来不是脚本做的（SKILL.md:126 明写"脚本不会自动提取"）。
本脚本把 OCR 与候选行摆出来，**不自动写库**：确认后再 `--apply` 落库。

用法：
  # 1) 提数：出 OCR 正文 + 候选行 + 建议的 add-quote 命令（只读）
  python tools/quote_extract.py "供应商报价单及资质（X）.pdf" --out state/quote_report.md

  # 2) 人工确认后落库：写一个 suppliers.json
  #    {"matter": "空压机", "source_pdf": "…pdf",
  #     "suppliers": [{"name": "...", "unit": "批", "qty": "1", "price": "8100.00"}, …]}
  python tools/quote_extract.py --apply suppliers.json
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from oa_common import db, paths  # noqa: E402

OCR_PS = BASE / "danju" / "80_工具" / "ocr_local.ps1"
TMP = paths.STATE / "quote_ocr"
ORG_RE = re.compile(r"(有限公司|有限责任公司|经营部|商行|商店|厂|中心|合作社|门市部)")
MONEY_RE = re.compile(r"(?<![\d.])(\d{1,3}(?:,\d{3})*|\d+)(?:\.(\d{1,2}))?(?![\d.])")


def render(pdf, dpi=200):
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    TMP.mkdir(parents=True, exist_ok=True)
    out = []
    with fitz.open(str(pdf)) as d:
        for i, pg in enumerate(d):
            p = TMP / f"{re.sub(r'[^0-9A-Za-z]', '_', pdf.stem)[:30]}_p{i + 1}.png"
            pg.get_pixmap(dpi=dpi).save(str(p))
            out.append(p)
    return out


def ocr(img):
    if not OCR_PS.exists():
        return ""
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                        "-File", str(OCR_PS), str(img)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
    body = re.sub(r"^-{40,}$", "", r.stdout or "", flags=re.M).strip()
    return "" if "[ERROR]" in body else body


def parse_candidates(pages):
    """找「含公司名的行」，并把该行之后 8 行内的金额都列出来（不猜哪一个是对总额）。

    表格类扫描件的 OCR 不保证行内对齐，硬猜单个金额会错；这里只给候选，由人/智能体判定。
    """
    SKIP = ("客户", "买方", "甲方", "中华人民共和国", "工商行政管理", "监制", "报价单位")
    out = []
    for pno, text in pages:
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        for i, ln in enumerate(lines):
            if not ORG_RE.search(ln) or len(ln) > 40 or any(k in ln for k in SKIP):
                continue
            nums, seen = [], set()
            for cand in lines[i:i + 9]:
                for v in MONEY_RE.findall(cand):
                    num = float((v[0] + ("." + v[1] if v[1] else "")).replace(",", ""))
                    if num >= 100 and num not in seen:
                        seen.add(num)
                        nums.append(num)
            out.append({"page": pno, "name": ln, "amounts": nums[:6]})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pdf", nargs="?", help="报价单 PDF")
    ap.add_argument("--out", default="", help="报告写到哪个 md")
    ap.add_argument("--matter", default="", help="事项名（用于生成 add-quote 建议）")
    ap.add_argument("--apply", default="", help="确认后的 suppliers.json，写入报价库")
    a = ap.parse_args()

    if a.apply:
        data = json.loads(Path(a.apply).read_text(encoding="utf-8"))
        matter = data["matter"]
        conn = db.connect()
        n = 0
        for s in data.get("suppliers", []):
            num = None
            m = re.search(r"[\d.]+", str(s.get("price", "")).replace(",", ""))
            if m:
                num = float(m.group())
            db.add_quote(conn, matter, s["name"], s.get("unit", "批"),
                         s.get("qty", "1"), str(s.get("price", "")), num,
                         data.get("source_pdf", ""))
            n += 1
        conn.commit()
        conn.close()
        print(f"[ok] {matter}：写入 {n} 家报价")
        return

    if not a.pdf:
        raise SystemExit("需要报价单 PDF，或用 --apply 提供 suppliers.json")
    pdf = Path(a.pdf)
    imgs = render(pdf)
    pages = [(i + 1, ocr(p)) for i, p in enumerate(imgs)]
    cands = parse_candidates(pages)
    matter = a.matter
    if not matter:
        m = re.findall(r"[（(]([^（）()]+)[）)]", pdf.stem)
        matter = m[0] if m else ""

    L = [f"# 报价单提数报告：{pdf.name}", "",
         f"- 页数：{len(pages)}｜候选行：{len(cands)}｜事项名（推测）：{matter or '未识别'}", ""]
    for pno, text in pages:
        L += [f"## 第 {pno} 页 OCR", "```", text[:1500], "```", ""]
    L += ["## 候选供应商（金额为候选，需人工认定）", "",
          "| 页 | 名称 | 金额候选 |", "|---|---|---|"]
    for c in cands:
        amts = "、".join(f"{x:.2f}" for x in c["amounts"]) or "—"
        L.append(f"| {c['page']} | {c['name']} | {amts} |")
    L += ["", "> 表格类扫描件的 OCR 不保证行内对齐，金额只能作候选；确认后写 suppliers.json 用 --apply 落库。"]
    report = "\n".join(L)

    if a.out:
        op = Path(a.out)
        if not op.is_absolute():
            op = paths.STATE / op
        op.parent.mkdir(parents=True, exist_ok=True)
        op.write_text(report, encoding="utf-8")
        print(f"[ok] 报告：{op}")
    else:
        print(report)
    print(f"候选 {len(cands)} 行（金额仅候选，需人工认定）")


if __name__ == "__main__":
    main()
