# -*- coding: utf-8 -*-
"""m05 合同会签 · 纯数据层（不依赖浏览器）。

从旧 `fill_contract.py` 里剥出「读台账 / 读分支映射 / 生成文案 / 找附件」四件事，
字段编号与级联顺序原样保留，供 ego 版与 Playwright 版共用。

旧实现在 2026-11-08 起标为遗留，退路用；新逻辑一律引用本模块。
"""
import json
import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[2]
if str(BASE) not in sys.path:
    sys.path.insert(0, str(BASE))

from oa_common import paths  # noqa: E402

# ─────────────────────────── 台账与映射表
LEDGER = paths.LEDGER_CONTRACT
BRANCH = paths.BRANCH_MAP
SHEET_LEDGER = "合同台账"
SHEET_BRANCH = "分支映射"

L = {  # 合同台账列
    2: "场景", 3: "合同名称", 4: "金额", 5: "甲方", 6: "乙方", 7: "关联关键词",
    8: "拟签日期", 9: "摘要覆盖", 10: "合同路径", 11: "状态", 12: "OA流程编号",
    13: "发起时间",
}
M = {  # 分支映射表列
    2: "事项类型", 3: "板块事项审批", 4: "项目状态W", 5: "项目种类",
    6: "项目状态", 7: "项目类型", 8: "合同内容", 9: "合同所属类型",
    10: "合同类型", 11: "采购类", 12: "人员所属",
}

# OA 字段编号（单一真源：oa_common/form_fields.json，2026-11-12 收口）
from oa_common import form_fields as _ff

F = _ff.F("m05")

WF = "476402"
TITLE_PREFIX = "070302水务板块-非投资并购类合同会签-荆州荆清-肖桥-"

COMPANY = "荆州浦华荆清水务有限公司"
COMPANY_SUPPLIER_ID = {COMPANY: "18404"}
MONITOR = "唐蓉蓉"          # 监印人（样本口径）
FIXED_FIELD_IDS = _ff.fixed("m05")

# 4 个必传件（材料名），文件名规则 = 材料名（事项）.pdf
REQUIRED_DOCS = ["事项审批", "比质比价报告单", "供应商报价单及资质", "采购合同"]


def read_row(r, ledger=None):
    """读合同台账第 r 行，返回中文键字典。"""
    from openpyxl import load_workbook

    wb = load_workbook(ledger or LEDGER, data_only=True)
    ws = wb[SHEET_LEDGER]
    rec = {}
    for c, k in L.items():
        v = ws.cell(row=r, column=c).value
        rec[k] = "" if v is None else str(v).strip()
    wb.close()
    if not rec["合同名称"]:
        raise SystemExit(f"合同台账第{r}行合同名称为空")
    return rec


SERVICE_WORDS = ("维修", "服务", "清运", "外包", "检测", "保养", "租赁", "运输", "维保")


def scene_names(branch=None):
    """映射表第 1 列的所有场景名（含空行过滤）。"""
    from openpyxl import load_workbook
    try:
        wb = load_workbook(branch or BRANCH, data_only=True)
        ws = wb[SHEET_BRANCH]
        out = []
        for r in range(2, ws.max_row + 1):
            v = str(ws.cell(row=r, column=1).value or "").strip()
            if v:
                out.append(v)
        wb.close()
        return out
    except Exception:
        return []


def infer_scene(matter="", branch=None):
    """按事项名推断合同场景（2026-12-02，修 P1-11 的 m05 卡点）。

    映射表第 1 列的场景名是「类别-细分类」（如「货物-生产物资/设备」「服务-维修/外包」）。
    事项名含服务类关键词的走服务，其余走货物；同一类别在表里只有一个场景时用它，
    多个则返回空（不猜，交给人工），推不出也返回空。
    """
    names = scene_names(branch)
    if not names:
        return ""
    want = "服务" if any(w in (matter or "") for w in SERVICE_WORDS) else "货物"
    hit = [s for s in names if s.startswith(want)]
    return hit[0] if len(hit) == 1 else ""


def read_branch(scenario, branch=None):
    """按「场景」查分支映射。场景为空直接中止——空场景会静默漏填 10 个下拉。"""
    if not scenario:
        raise SystemExit(
            "队列 payload 缺「场景」（合同细分类）——intake 应在排任务时按事项名推断写入；"
            "推断不出时，用 fill_contract_ego.py --scene <场景名> 指定，"
            f"可选值见 {BRANCH.name} 第 1 列"
        )
    from openpyxl import load_workbook

    wb = load_workbook(branch or BRANCH, data_only=True)
    ws = wb[SHEET_BRANCH]
    for r in range(2, ws.max_row + 1):
        if str(ws.cell(row=r, column=1).value or "").strip() == scenario:
            out = {}
            for c, k in M.items():
                v = ws.cell(row=r, column=c).value
                out[k] = "" if v is None else str(v).strip()
            wb.close()
            return out
    wb.close()
    raise SystemExit(f"映射表中无场景『{scenario}』")


# ─────────────────────────── 文案
def contract_name(rec):
    """合同名称 = 关联关键词 + 后缀；场景含「服务」→ 服务合同，否则采购合同。"""
    subj = (rec.get("关联关键词") or rec.get("合同名称") or rec.get("事由") or "").strip()
    if not subj:
        return ""
    suffix = "服务合同" if "服务" in (rec.get("场景") or "") else "采购合同"
    return subj + suffix


def title_of(rec):
    return TITLE_PREFIX + contract_name(rec)


def summary_of(rec):
    """合同会签摘要（按参考区已归档样本 2026-11-24 校准）。

    样本口径（空压机会签）：
      根据事项审批及比质比价报告与{乙方}签订{合同名}，详情如下：
      1.此次采购{标的}{规格} 单价：X元 数量：N 共计：X元。
      2.货款支付：乙方开具合同金额100%的增值税专用发票（税率13%），
        甲方支付合同总额的【100】%，乙方收到款项后按照合同约定交付产品。
    """
    if rec.get("摘要覆盖"):
        return rec["摘要覆盖"]
    cname = contract_name(rec)
    seller = rec.get("乙方") or ""
    try:
        amt = f"{float(rec['金额']):.2f}" if rec.get("金额") else ""
    except (TypeError, ValueError):
        amt = ""
    goods = rec.get("标的") or cname
    spec = rec.get("规格") or ""
    qty = (rec.get("数量") or "").strip()

    item = f"1.此次采购{goods}"
    if spec:
        item += f" {spec}"
    if amt:
        item += f" 单价：{amt}元"
    if qty:
        item += f" 数量：{qty}"
    if amt:
        item += f" 共计：{amt}元"

    head = f"根据事项审批及比质比价报告与{seller}签订{cname}，详情如下：" if seller else \
        f"根据事项审批及比质比价报告签订{cname}，详情如下："
    pay = ("2.货款支付：乙方开具合同金额100%的增值税专用发票（税率13%），"
           "甲方支付合同总额的【100】%，乙方收到款项后按照合同约定交付产品。")
    return "\n".join([head, item + "。", pay])


def amount_text(rec):
    return f"{float(rec['金额']):.2f}" if rec["金额"] else ""


# ─────────────────────────── 填报计划（纯数据）
def build_steps(rec, br):
    """严格级联顺序，返回 [(kind, field, value)]。

    kind:
      sel    按可见文本选下拉
      wait   等待秒数
      auto_invest  投资类型单选项自动选
      jsid   直填浏览器字段 (id, 显示名)
      browser      行内联想选择
      txt / area   文本 / 文本域
    """
    cname = contract_name(rec)
    steps = [
        ("sel", F["所属板块"], "水务板块"),
        ("sel", F["水务板块"], "水务项目公司合同审批"),
        ("wait", 3, None),
        ("sel", F["项目状态W"], br.get("项目状态W", "")),
        ("sel", F["项目种类"], br.get("项目种类", "")),
        ("sel", F["板块事项审批"], br.get("板块事项审批", "")),
        ("wait", 3, None),
        ("sel", F["投资类型"], "其他"),
        ("sel", F["采购类"], br.get("采购类", "")),
        ("sel", F["人员所属"], br.get("人员所属", "")),
        ("wait", 2, None),
        ("sel", F["项目状态"], br.get("项目状态", "")),
        ("wait", 2, None),
        ("sel", F["项目类型"], br.get("项目类型", "")),
        ("sel", F["合同内容"], br.get("合同内容", "")),
        ("sel", F["合同所属类型"], br.get("合同所属类型", "")),
        ("sel", F["合同类型"], br.get("合同类型", "")),
        ("txt", F["新合同名称"], cname),
        ("txt", F["合同总金额"], amount_text(rec)),
        ("sel", F["母合同"], "否"),
    ]

    _party_a = (rec.get("甲方") or COMPANY).strip()
    jid = COMPANY_SUPPLIER_ID.get(_party_a)
    if jid:
        steps.append(("jsid", F["甲方"], (jid, _party_a)))
    else:
        steps.append(("browser", F["甲方"], _party_a))
    if rec.get("乙方"):
        steps.append(("browser", F["乙方"], rec["乙方"]))
    steps.append(("sel", F["债权类"], "否"))
    steps.append(("sel", F["报装"], "否"))
    steps.append(("area", F["摘要"], summary_of(rec)))

    for key, nm in (
        ("印章类型", _party_a + "合同专用章"),
        ("印章分部", _party_a),
        ("合同关联分部甲", _party_a),
    ):
        fid = F[key]
        if jid and fid in FIXED_FIELD_IDS:
            steps.append(("jsid", fid, (FIXED_FIELD_IDS[fid], nm)))
        else:
            steps.append(("browser", fid, nm))

    steps.append(("txt", F["监印人"], MONITOR))    # 之前完全没填（2026-11-24）
    steps.append(("txt", F["文档名称"], cname))
    steps.append(("sel", F["法人章"], "否"))
    # 标题放最后：OA 的 changeKeyword 会随字段变更重算标题，最后设才不被覆盖
    steps.append(("txt", "requestname", title_of(rec)))
    return steps


# ─────────────────────────── 附件
PROJECT_DIR_RE = re.compile(r"^(\d{8}\d{3}|\d{4}-\d{3})-")


def cascade_steps(rec, br):
    """附件上传会触发 OA 重建字段区，把级联值冲空；上传完再落定一遍（2026-11-13）。

    只在存草稿前执行，顺序必须自上而下：改上游会清下游。
    """
    return [
        ("wait", 2, None),
        ("sel", F["水务板块"], "水务项目公司合同审批"),
        ("wait", 2, None),
        ("sel", F["项目状态W"], br.get("项目状态W", "")),
        ("sel", F["项目种类"], br.get("项目种类", "")),
        ("sel", F["板块事项审批"], br.get("板块事项审批", "")),
        ("wait", 2, None),
        ("sel", F["投资类型"], "其他"),
        ("sel", F["采购类"], br.get("采购类", "")),
        ("sel", F["人员所属"], br.get("人员所属", "")),
        ("wait", 2, None),
        ("sel", F["项目状态"], br.get("项目状态", "")),
        ("wait", 2, None),
        ("sel", F["项目类型"], br.get("项目类型", "")),
        ("sel", F["合同内容"], br.get("合同内容", "")),
        ("sel", F["合同所属类型"], br.get("合同所属类型", "")),
        ("sel", F["合同类型"], br.get("合同类型", "")),
        ("wait", 2, None),
    ]


def project_scope(contract_path=None, root=None):
    """定位项目文件夹：优先沿合同路径向上找「项目标识-简称」目录。

    兼容两套编号：新 `YYYYMMDDNNN-`、旧 `YYYY-NNN-`。
    """
    if contract_path:
        cp = Path(contract_path)
        for anc in [cp.parent, *cp.parents]:
            if PROJECT_DIR_RE.match(anc.name):
                return anc
    return Path(root or paths.ARCHIVE.parent)


def resolve_attachments(kw, root=None, contract_path=None):
    """找 4 件套，每类一份。返回 ({材料: [Path]}, [缺失描述])。

    2026-11-13 收敛取件范围：只在本项目夹内找（`20_项目\\<编号-事项>`），
    不再从工作区根 rglob（那会扫进参考区）。采购合同要**未盖章**原件，其余不限。
    """
    from oa_common import attach
    scope = project_scope(contract_path, root=None)
    if not (scope and scope.is_dir() and PROJECT_DIR_RE.match(scope.name)):
        scope = attach.find_project(matter=kw)
    got, missing = {}, []
    if not scope:
        return {}, [f"{b}（{kw}）" for b in REQUIRED_DOCS]
    # 归档件里这类叫「比质比价」，spec 写的是「比质比价报告单」，两个都要认
    _ALIAS = {"比质比价报告单": ["比质比价报告单*.pdf", "比质比价*.pdf"]}
    specs = [(b, _ALIAS.get(b, [f"{b}*.pdf"]), "unsigned" if b == "采购合同" else "any")
             for b in REQUIRED_DOCS]
    files, miss, detail = attach.resolve(scope, specs)
    for label, path, _n in detail:
        if path:
            got[label] = [path]
    if contract_path and Path(contract_path).exists() and "采购合同" not in got:
        got["采购合同"] = [Path(contract_path)]
    return got, [m for m in miss if m.split("（")[0] not in got]


def upload_name(path, short):
    """上传副本名：材料名（项目简称）.pdf —— 与参考区样本一致（2026-11-24）。

    样本：事项审批（空压机）.pdf / 比质比价报告单（空压机）.pdf /
          供应商报价单及资质（空压机）.pdf / 采购合同（空压机）.pdf
    """
    import re as _re
    import shutil
    from pathlib import Path as _P
    src = _P(path)
    stem = _re.sub(r"^\d{2}\s+", "", src.stem)
    stem = _re.sub(r"[\s\-－]*金额[:：][\d.]+(?:\s*(?:已签字|已用印|已签章))?", "", stem)
    stem = _re.sub(r"\s*已?[签用]字?\s*", "", stem)
    stem = _re.sub(r"[（(][^（）()]*[)）]", f"（{short}）", stem)
    stem = _re.sub(r"[（(]\s*[)）]", "", stem).strip()
    if "（" not in stem:                      # 没括号的补一个
        stem = f"{stem}（{short}）"
    up = _P(paths.STATE) / "upload_tmp"
    up.mkdir(parents=True, exist_ok=True)
    dst = up / f"{stem}{src.suffix}"
    shutil.copy2(src, dst)
    return str(dst)


def attach_plan(rec, got):
    """附件明细表 3 行：(文件列表, 文档名称)。"""
    kw = rec.get("关联关键词") or rec.get("合同名称") or rec.get("事由") or ""
    short = kw
    kind = "服务合同" if "服务" in (rec.get("场景") or "") else "采购合同"
    rows = [
        (["事项审批"], "事项审批"),
        (["比质比价报告单", "供应商报价单及资质"], "比质比价报告单、供应商报价单及资质"),
        (["采购合同"], rec.get("合同名称") or f"{kw}{kind}"),
    ]
    out = []
    for keys, dname in rows:
        files = [upload_name(str(f), short) for k in keys for f in got.get(k, [])]
        out.append({"files": files, "name": dname})
    return out


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--row", type=int, default=6)
    a = ap.parse_args()
    r = read_row(a.row)
    b = read_branch(r["场景"])
    print(json.dumps({"rec": r, "branch": b, "title": title_of(r),
                      "steps": len(build_steps(r, b))}, ensure_ascii=False, indent=2))
