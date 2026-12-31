# -*- coding: utf-8 -*-
"""生成「在办台账.html」：14 个在办项目 + 各自下一步。

与三份总览的区别：
  - 进度总览.xlsx   还有什么事没办完（表格式）
  - 文档总目录.xlsx  一共收了哪些文件（表格式）
  - **在办台账.html** 每个项目下一步该干什么（卡片式，给人看）

数据全部来自 nextstep.next_step()，不重复算齐套。

用法：
    python tools/gen_ledger_html.py
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

from oa_common import nextstep, paths  # noqa: E402

OUT = ROOT / "在办台账.html"

KIND_CN = {"system": "可执行", "manual": "要人做", "wait": "等外部", "unknown": "判不出"}
KIND_TAG = {"system": "▶", "manual": "✎", "wait": "⏳", "unknown": "?"}

TPL = """<!DOCTYPE html><html lang="zh"><head><meta charset="utf-8">
<title>在办台账</title>
<style>
:root{--bg:#f5f6f8;--card:#fff;--line:#e3e6ea;--tx:#1f2328;--tx2:#57606a;
      --sys:#0b7a3b;--man:#9a6700;--wai:#6639ba;--bad:#cf222e}
*{box-sizing:border-box}
body{margin:0;padding:18px;background:var(--bg);color:var(--tx);
     font:14px/1.55 -apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
h1{font-size:19px;margin:0 0 4px}
.sub{color:var(--tx2);font-size:12.5px;margin-bottom:12px}
.sum{display:flex;gap:20px;flex-wrap:wrap;background:var(--card);border:1px solid var(--line);
     border-radius:8px;padding:11px 16px;margin-bottom:12px;font-size:13px}
.sum b{font-size:17px}
.filters{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}
button{border:1px solid var(--line);background:var(--card);color:var(--tx);padding:5px 13px;
       border-radius:15px;cursor:pointer;font-size:12.5px}
button.on{background:#2f6fed;color:#fff;border-color:#2f6fed}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(390px,1fr));gap:12px}
.card{background:var(--card);border:1px solid var(--line);border-radius:9px;padding:13px 15px;
      border-left:4px solid var(--line)}
.card.system{border-left-color:var(--sys)}
.card.manual{border-left-color:var(--man)}
.card.wait{border-left-color:var(--wai)}
.hd{display:flex;justify-content:space-between;align-items:baseline;gap:8px}
.nm{font-weight:600;font-size:14.5px}
.cd{color:var(--tx2);font-size:11.5px;font-variant-numeric:tabular-nums}
.amt{font-variant-numeric:tabular-nums;font-weight:600;font-size:13px}
.bar{height:6px;background:#eef0f3;border-radius:3px;margin:8px 0 6px;overflow:hidden}
.bar i{display:block;height:100%;background:linear-gradient(90deg,#2f6fed,#4aa3ff)}
.kit{font-size:12px;color:var(--tx2);display:flex;justify-content:space-between;gap:8px}
.miss{color:var(--bad)}
.act{margin-top:9px;padding-top:9px;border-top:1px dashed var(--line);font-size:13px}
.act .k{font-weight:600}
.act.system .k{color:var(--sys)}.act.manual .k{color:var(--man)}.act.wait .k{color:var(--wai)}
.why{color:var(--tx2);font-size:12px;margin-top:2px}
.later{color:#8b949e;font-size:11.5px;margin-top:5px}
a{color:#2f6fed;text-decoration:none;font-size:12px}
a:hover{text-decoration:underline}
</style></head><body>
<h1>在办台账（__N__ 个项目）</h1>
<div class="sub">上次生成：__TS__　·　下一步由「齐套 + 金额 + OA 状态」推导，不代执行</div>
<div class="sum">
  <span>可执行 <b style="color:var(--sys)">__SYS__</b></span>
  <span>要人做 <b style="color:var(--man)">__MAN__</b></span>
  <span>等外部 <b style="color:var(--wai)">__WAI__</b></span>
  <span>合计金额 <b>__AMT__</b></span>
</div>
<div class="filters">
  <button class="on" data-k="all">全部</button>
  <button data-k="system">▶ 可执行</button>
  <button data-k="manual">✎ 要人做</button>
  <button data-k="wait">⏳ 等外部</button>
  <button data-k="big">≥2000</button>
  <button data-k="small">&lt;2000</button>
</div>
<div class="grid">__CARDS__</div>
<script>
document.querySelectorAll('.filters button').forEach(function(b){
  b.onclick=function(){
    document.querySelectorAll('.filters button').forEach(function(x){x.classList.remove('on')});
    b.classList.add('on');
    var k=b.dataset.k;
    document.querySelectorAll('.card').forEach(function(c){
      var ok = k==='all' || c.dataset.kind===k || c.dataset.tier===k;
      c.style.display = ok ? '' : 'none';
    });
  };
});
</script>
</body></html>"""


def card(r):
    kind = r.get("kind") or "unknown"
    tier = r.get("tier") or "small"
    pct = int(100 * r["got"] / max(r["total"], 1))
    miss = "、".join(nextstep.SHORT.get(s, s) for s in r["missing"]) or "无"
    amt = r.get("amount") or 0
    # 台账只给人看：不展示命令行，只留「缺什么 + 计划干什么」
    later = f'<div class="later">{r["later"]}</div>' if r.get("later") else ""
    # 金额差异提示：五个金额正常一致，不一致也属正常，但值得看一眼
    amt_line = ""
    try:
        from oa_common import projcard as _pc
        _card = Path(r["dir"]) / "_项目卡.md" if r.get("dir") else None
        if _card and _card.exists():
            _d = _pc._parse(_card)
            _vals = {}
            for _k in _pc.AMOUNT_KEYS:
                _v = (_d.get(_k) or "").replace(",", "").strip()
                if _v:
                    try:
                        _vals[_k] = float(_v)
                    except Exception:
                        pass
            if len(set(_vals.values())) > 1:
                parts = "、".join(f"{k.replace('额','')} {v:,.0f}" for k, v in _vals.items())
                amt_line = f'<div class="later" style="color:#c60">金额不一致：{parts}</div>'
    except Exception:
        pass

    # 供应商资料是辅助信息（用户 2026-11-21）：不做建档状态跟踪，也不在台账上催。
    # 付款要的收款账号/开户行，发票上有就用发票的（payment_pipeline 已兜底）。
    sup_line = ""

    # 发票：已收显示金额与张数，让"能不能付款"一眼可见（用户 2026-11-21 定）
    inv_line = ""
    try:
        from oa_common import ledger_db as _ldb
        _ivs = _ldb.invoices(r["code"])
        if _ivs:
            _sum = sum(float(x.get("价税合计") or 0) for x in _ivs)
            inv_line = (f'<div class="later" style="color:#0a7">发票：已收 {len(_ivs)} 张 / '
                        f'{_sum:,.2f} 元</div>')
    except Exception:
        pass
    folder = Path(r["dir"]).as_uri() if r.get("dir") else ""
    return f'''<div class="card {kind}" data-kind="{kind}" data-tier="{tier}">
  <div class="hd">
    <span class="nm">{r["name"]}</span>
    <span class="amt">{amt:,.0f}</span>
  </div>
  <div class="cd">{r["code"]}　<a href="{folder}">打开项目夹</a></div>
  <div class="bar"><i style="width:{pct}%"></i></div>
  <div class="kit"><span>{r["got"]}/{r["total"]}</span><span class="miss">缺 {miss}</span></div>
  <div class="act {kind}">
    <div class="k">{KIND_TAG.get(kind, "·")} {r["action"]}</div>
    <div class="why">{r["why"]}</div>
    {later}
    {inv_line}
    {sup_line}
    {amt_line}
  </div>
</div>'''


def main():
    # 先刷齐套再出卡片（2026-11-21）：refresh_kit 一直没调用方，表停在 11-20 22:49，
    # 导致生成的台账是旧快照。126 行、14 个项目，开销可忽略。
    try:
        from oa_common import ledger_db
        ledger_db.refresh_kit()
    except Exception as e:
        print(f"  [齐套] 刷新失败（用旧数据继续）：{str(e)[:60]}")
    rows = [r for r in nextstep.all_projects() if r.get("ok")]
    rows.sort(key=lambda r: ({"system": 0, "manual": 1, "wait": 2}.get(r["kind"], 3),
                             -(r.get("amount") or 0)))
    cnt = {"system": 0, "manual": 0, "wait": 0}
    for r in rows:
        cnt[r["kind"]] = cnt.get(r["kind"], 0) + 1
    total_amt = sum(r.get("amount") or 0 for r in rows)

    html = (TPL.replace("__N__", str(len(rows)))
               .replace("__TS__", dt.datetime.now().strftime("%Y-%m-%d %H:%M"))
               .replace("__SYS__", str(cnt["system"]))
               .replace("__MAN__", str(cnt["manual"]))
               .replace("__WAI__", str(cnt["wait"]))
               .replace("__AMT__", f"{total_amt:,.0f}")
               .replace("__CARDS__", "\n".join(card(r) for r in rows)))
    OUT.write_text(html, encoding="utf-8")
    print(f"[ok] {OUT}（{len(rows)} 个项目）")
    for k in ("system", "manual", "wait"):
        print(f"  {KIND_CN[k]}：{cnt[k]}")
    return 0


if __name__ == "__main__":
    # 2026-12-02：原来传 --help 会直接执行并重写产出文件（没有 argparse），先短路
    if any(a in ("-h", "--help") for a in sys.argv[1:]):
        print(__doc__ or "用法：python %s" % __file__)
        sys.exit(0)
    sys.exit(main())
