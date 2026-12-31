# -*- coding: utf-8 -*-
"""把老工作区的报价数据灌进报价库（A5 · 2026-11-10）。

来源：`D:\\自动备份\\trae work\\比质比价报告单\\auto_process.py` 的 `PDF_DATA_CONFIG`。
那是老技能里"智能体读完 OCR 之后手工填进去"的三家报价，共 9 个事项。

用途：m03 的回归基线——灌完后 `bizhijie.py list --事项 X` 应能看到 3 家，
`gen --事项 X` 可重出报告单，与历史成品逐字段对比。

用法：
  python tools/seed_quotes.py --dry      只看会灌什么
  python tools/seed_quotes.py            写入报价库（幂等：同事項同供应商覆盖）
  python tools/seed_quotes.py --verify   跑完顺带打印各事項报价条数
"""
import argparse
import ast
import re
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))
from oa_common import db  # noqa: E402

TRAE_PY = Path(r"D:\自动备份\trae work\比质比价报告单\auto_process.py")


def load_cfg():
    """只解析字面量，不执行脚本（auto_process.py 顶层 import win32com）。"""
    tree = ast.parse(TRAE_PY.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for t in node.targets:
                if getattr(t, "id", "") == "PDF_DATA_CONFIG":
                    return ast.literal_eval(node.value)
    raise SystemExit("未找到 PDF_DATA_CONFIG：" + str(TRAE_PY))


def num(s):
    m = re.search(r"[\d.]+", str(s or "").replace(",", ""))
    return float(m.group()) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只打印，不写库")
    ap.add_argument("--verify", action="store_true", help="写完后打印各事項条数")
    a = ap.parse_args()

    cfg = load_cfg()
    conn = db.connect()
    total = 0
    for pdf, c in cfg.items():
        matter = c.get("product_name") or pdf
        sups = c.get("suppliers") or []
        print(f"\n[{matter}]  来源 {pdf}  {len(sups)} 家")
        for s in sups:
            name, unit, qty, price = s.get("name", ""), s.get("unit", "批"), s.get("qty", "1"), s.get("price", "")
            print(f"   - {name:32s} {unit}/{qty}  {price}")
            total += 1
            if not a.dry:
                db.add_quote(conn, matter, name, unit, qty, price, num(price), pdf)
    if not a.dry:
        conn.commit()
    print(f"\n共 {len(cfg)} 个事项、{total} 条报价{'（dry，未写库）' if a.dry else ' 已写入报价库'}")
    conn.close()

    if a.verify and not a.dry:
        print("\n=== 复核（bizhijie list）===")
        for matter in [c.get("product_name") or k for k, c in cfg.items()]:
            out = subprocess.run([sys.executable, str(BASE / "modules/m03_bizhijie/bizhijie.py"),
                                  "list", "--事项", matter],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace")
            body = (out.stdout or "").strip()
            print(f"[{matter}] {body if body else '(无)'}")


if __name__ == "__main__":
    main()
