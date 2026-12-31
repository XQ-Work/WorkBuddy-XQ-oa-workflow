# -*- coding: utf-8 -*-
"""m04 供应商建档的纯数据逻辑：读台账、生成填报计划。

从 fill_supplier.py 抽离，不依赖 Playwright。填值顺序与原实现一致
（父级下拉在前、子级在后，用于对抗级联刷新）。
"""
import sys
from pathlib import Path

_src = Path(__file__).resolve().parents[2]
if str(_src) not in sys.path:
    sys.path.insert(0, str(_src))

from oa_common import paths

# 建档台账列 -> 键
COLS = {2: "名称", 3: "分类", 4: "所属类型", 5: "法人", 6: "注册资本", 7: "经营范围",
        8: "电话", 9: "联系人", 10: "开户行", 11: "开户行地址", 12: "账号",
        13: "行号", 14: "确定方式", 15: "情况说明", 16: "状态"}

# OA 字段编号（单一真源：oa_common/form_fields.json，2026-11-12 收口）
from oa_common import form_fields as _ff

F = _ff.F("m04")
CATEGORY_CHECKBOX = _ff.checkbox("m04")

WORKFLOW_ID = 444401
READY_FIELD = F["名称"]

# 6 件套：材料关键词（顺序即上传顺序）
ANNEX_KINDS = ["营业执照", "身份证", "信用中国", "公示", "政府采购", "事项审批"]
ANNEX_EXTS = (".pdf", ".png", ".jpg", ".jpeg", ".doc", ".docx")


def ledger_path():
    return paths.LEDGER_SUPPLIER


def read_row(r, ledger=None):
    from openpyxl import load_workbook

    path = Path(ledger) if ledger else ledger_path()
    wb = load_workbook(path, data_only=True)
    ws = wb["建档台账"]
    rec = {k: str(ws.cell(row=r, column=c).value or "").strip() for c, k in COLS.items()}
    wb.close()
    if not rec["名称"]:
        raise SystemExit(f"台账第{r}行供应商名称为空")
    return rec


def build_plan(rec, amount_scale=False):
    """返回 [(kind, 字段名, 期望值, 描述)]；父级下拉在前，子级在后"""
    situation = rec.get("情况说明") or f"{rec.get('名称', '')[:6]}供应商"
    cb = CATEGORY_CHECKBOX.get(rec.get("分类", ""))
    if not cb:
        raise SystemExit(
            f"分类『{rec.get('分类')}』不识别（货物类/服务类/工程类/劳务咨询顾问类）"
        )
    return [
        ("select", F["公司类型"], "供应商（我方为甲方）", "公司类型"),
        ("select", F["操作状态"], "新增", "操作状态"),
        ("select", F["板块"], "水务板块", "所属板块"),
        ("select", F["是否内部公司"], "否", "是否内部公司"),
        ("select", F["确定方式"], rec.get("确定方式") or "比价", "确定方式"),
        ("select", F["所属类型"], rec.get("所属类型") or "私企", "所属类型"),
        ("check", cb, "1", f"分类={rec.get('分类')}"),
        ("text", F["名称"], rec["名称"], "供应商名称"),
        ("text", F["法人"], rec.get("法人", ""), "法定代表人"),
        ("text", F["注册资本"], rec.get("注册资本", ""), "注册资本"),
        ("area", F["经营范围"], rec.get("经营范围", ""), "经营范围"),
        ("text", F["电话"], rec.get("电话", ""), "电话"),
        ("text", F["联系人"], rec.get("联系人", ""), "联系人"),
        ("area", F["情况说明"], situation, "情况说明"),
        ("text", F["开户行"], rec.get("开户行", ""), "开户行"),
        ("text", F["开户行地址"], rec.get("开户行地址") or rec.get("开户行", ""), "开户行地址"),
        ("text", F["账号"], rec.get("账号", ""), "银行账号"),
        ("text", F["行号"], rec.get("行号") or "\\", "行号"),
    ]


def as_js_items(plan):
    """转成 ego 公共层 applyFields 需要的结构"""
    kind_map = {"text": "text", "area": "area", "select": "select", "check": "check"}
    return [{"kind": kind_map[k], "name": n, "value": v, "desc": d} for k, n, v, d in plan]


# ─────────────────────────── 附件匹配（原 fill_supplier.py 的纯文件逻辑）

def norm(s):
    import re
    return re.sub(r"[（）()【】\[\]\s\-_·、,，/]", "", s or "")


def _iter_candidates(sources):
    """按搜索面优先级逐个产出 (来源标签, 路径)。"""
    for label, d, recursive in sources:
        if not d.is_dir():
            continue
        it = d.rglob("*") if recursive else d.glob("*")
        for p in sorted(it):
            if p.is_file() and p.suffix.lower() in ANNEX_EXTS:
                yield label, p


def annex_sources(supplier, search_dir=None, search_dirs=None):
    """六件套的搜索面，按优先级：项目夹 > 供应商档案 > 指定目录 > 收件箱。

    为什么要多处：证照投料后落到 `50_记录\\供应商档案\\<公司全称>\\`，
    而「事项审批」是按项目命名的（`事项审批（空压机）.pdf`），只存在于项目夹；
    还没投料的才留在收件箱。只扫收件箱会导致建档时一件都找不到（2026-11-12 修）。
    """
    srcs = []
    if paths.ARCHIVE.is_dir():
        for proj in sorted(paths.ARCHIVE.iterdir()):
            d = proj / "02_事项审批"
            if d.is_dir():
                srcs.append((f"项目夹/{proj.name}", d, False))
    sup = paths.SUPPLIER / supplier
    if sup.is_dir():
        srcs.append(("供应商档案", sup, True))
    for x in (search_dirs or []):
        q = Path(x)
        if q.is_dir():
            srcs.append((f"指定/{q.name}", q, True))
    root = Path(search_dir) if search_dir else paths.INBOX
    if root.is_dir():
        srcs.append(("收件箱", root, False))
    return srcs


def match_annex_files(supplier, search_dir=None, search_dirs=None):
    """在多个搜索面里找该供应商的 6 件套。

    返回 (found{材料: 路径}, missing[材料], sources{材料: 来源标签})。
    同一材料多处存在时，取搜索面顺序里的第一个（项目夹优先）。
    规则与原实现一致：文件名含材料关键词，且括号里的归属方与供应商名互相包含；
    「事项审批」特殊——按项目命名，只认关键词不认括号。
    """
    import re

    ns = norm(supplier)
    found, sources, missing = {}, {}, []
    cands = list(_iter_candidates(annex_sources(supplier, search_dir, search_dirs)))
    for kind in ANNEX_KINDS:
        hit = label = None
        for src, p in cands:
            if kind not in p.stem:
                continue
            parens = re.findall(r"[（(]([^（）()]+)[）)]", p.stem)
            no = norm("".join(parens))
            owner_ok = bool(no) and (no in ns or ns in no or ns.startswith(no))
            if owner_ok or kind == "事项审批":
                hit, label = str(p), src
                break
        if hit:
            found[kind] = hit
            sources[kind] = label
        else:
            missing.append(kind)
    return found, missing, sources
