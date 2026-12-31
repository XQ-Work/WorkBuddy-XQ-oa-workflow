# -*- coding: utf-8 -*-
"""历史档案导入：把 输入/采购项目档案 里的旧项目按时间重排、双轨入库。
任务轨：旧夹原名复制进 记录/项目档案/<新号>-<名>（过程全量）。
查阅轨：从旧夹阶段子目录映射成 归档/架/<新号>-<名>〔状态+日期〕定稿册。
只复制、不删除任何文件（存在即跳过）。dry 先预演，--run 才写。"""
import argparse, datetime, re, shutil, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common import paths, projcode

ARCHIVE_SRC = paths.DATA / "记录/已用投料/20261009-采购项目档案"
RECEIPT_SRC = paths.DATA / "记录/已用投料/20261009-已完成"
# (旧夹前缀, 合同额, 匹配回单文件名含此串, 付款判定 办结/False待付, 口头办结覆盖)
BATCH = [
 ("2026-002-滤布采购", 9185.4, "滤布采购款", True),      # 合同额按实际合同(回单9185.4)，非预算10035.9→全额办结
 ("2026-004-污水池堵漏", 38000, None, False),
 ("2026-007-细格栅维修", 22000, None, False),
 ("2026-005-发电机排涝采购", 15877, "发电机、排涝用品采购款", True),
 ("2026-003-潜污泵采购", 46400, "潜污泵采购预付款", False),
 ("2026-006-变频器采购", 8390, "变频器采购款", True),
 ("2026-010-机械油及电气配件采购", 8435, "机械油及电气配件采购款", True),
 ("2026-012-车辆保险", 3927.17, "车辆保险费", True),
 ("2026-008-维修用品采购", 11564, "维修用品采购款", False),
 ("2026-009-垃圾清运服务", None, None, False),
 ("2026-017-高效沉淀池遮阳板", 17500, None, False),
 ("2026-011-化验室药剂及器具", 8943, None, False),
 ("2026-016-立式离心泵采购", 12200, "立式离心泵采购预付款", False),
 ("2026-015-空压机采购", 5400, None, False),
 ("维修用品及耗材", 23379, None, False),                 # 散夹：乾顺 23379 9月，无回单→待付→排末位015
]
# 新九类在前，旧名保留：历史档案夹里两种命名都可能有（2026-11-10 统一命名后不追改旧件）
STAGE_MAP = [("01_申购单", "申购单"), ("02_事项审批", "事项审批"),
             ("03_比质比价", "比质比价报告"), ("04_报价资质", "报价及资质"),
             ("05_合同会签", "合同会签"), ("06_采购合同", "采购合同"),
             ("07_付款", "付款"), ("08_验收资料", "验收资料"), ("09_银行回单", "银行回单"),
             # 旧名（历史夹）
             ("01_事项审批", "事项审批"), ("03_比质比价报告单", "比质比价报告"),
             ("02_供应商报价及资质", "报价及资质"), ("04_采购合同", "采购合同"),
             ("05_付款及验收", "付款"), ("06_其他", "其他")]


def find_receipt(sub):
    if not sub:
        return None
    for f in sorted(RECEIPT_SRC.rglob("*.png")):
        if sub in f.name:
            return f
    return None


def stage_files(d, prefix):
    sub = d / prefix
    if not sub.is_dir():
        return []
    return [f for f in sorted(sub.iterdir())
            if f.is_file() and not f.name.startswith(("~", "项目文件目录"))]


def copy(src, dst):
    if not dst.exists():
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(src), str(dst))


CAT_ORDER = ["事项审批", "比质比价报告", "报价单及资质", "采购合同", "合同会签", "发票", "验收资料"]


def classify(name):
    """按文件名归类（不认死文件夹，修历史里流程会签混在01夹的错标）。返回(槽名, 是否生成物料)。

    2026-11-10：新件写「合同会签」，历史件「流程会签」仍认，统一归到同一个槽。
    """
    n = name
    if "合同会签" in n or "流程会签" in n:
        return "合同会签", False
    if "比质比价" in n:
        return "比质比价报告", False
    if "报价" in n or "资质" in n:
        return "报价单及资质", False
    if "合同" in n:
        return "采购合同", False          # best() 里优先已用印
    if "发票" in n:
        return "发票", False
    if "验收资料" in n:
        return "验收资料", False
    if "验收单" in n:
        return "验收单", True
    if "付款单" in n or "预付款单" in n:
        return "付款单", True
    if "事项审批" in n or "申购单" in n or "采购申请" in n:
        return "事项审批", False
    return None, False


def build(run=False):
    today = datetime.date.today().strftime("%Y%m%d")
    out = []
    for i, (old, amt, rs, paid) in enumerate(BATCH, 1):
        src = ARCHIVE_SRC / old
        if not src.is_dir():
            out.append(f"[{i:2}] {old} → 缺夹,跳过"); continue
        _p = projcode.parse(old)
        matter = _p["short"] if _p else re.sub(r"^[\d-]+-", "", old)
        new = f"2026-{i:03d}"
        state = "办结" if paid else "归档·待付"
        newname = f"{new}-{matter}"
        browse = paths.ARCHIVED_LARGE / f"{newname}〔{state}{today}〕"
        rec = find_receipt(rs)
        out.append(f"[{i:2}] {new} {newname} → {state}·采购合同架  回单={'√' if rec else '待补'}  合同额={amt}")
        if not run:
            continue
        dst = paths.ARCHIVE / newname                 # 任务轨：整夹复制（存在即跳过）
        if not dst.exists():
            shutil.copytree(src, dst)
        # 收集全部过程件（不限文件夹），按文件名归类；每类挑一份主件，其余进 其他/
        allf = [f for f in sorted(src.rglob("*")) if f.is_file()
                and not f.name.startswith(("~", "项目文件目录"))]
        buckets = {}
        gen = []
        extras = [f for f in src.glob("项目文件目录*")]      # 目录清单归其他
        for f in allf:
            cat, is_gen = classify(f.name)
            if is_gen:
                gen.append((cat, f))
            elif cat:
                buckets.setdefault(cat, []).append(f)
            else:
                extras.append(f)

        def best(files, cat):
            # 主件优先级：合同取已用印；其余优先 PDF、再取名字最短(最干净)
            if cat == "采购合同":
                seal = [f for f in files if "已用印" in f.name]
                files = seal or files
            return sorted(files, key=lambda f: (0 if f.suffix.lower() == ".pdf" else 1, len(f.name)))[0]

        n = 0
        for cat in CAT_ORDER:
            fs = buckets.get(cat, [])
            if not fs:
                continue
            n += 1
            main = best(fs, cat)
            copy(main, browse / f"{n:02d} {cat}（{matter}）{main.suffix}")
            extras += [f for f in fs if f != main]
        n += 1
        if rec:
            copy(rec, browse / f"{n:02d} 银行回单（{matter}）{rec.suffix}")
        else:
            pth = browse / f"{n:02d} 银行回单（待补·回单到即补入并升办结）.txt"
            if not pth.exists():
                pth.parent.mkdir(parents=True, exist_ok=True)
                pth.write_text(f"{matter}：交付文档已归档，银行回单未收，付款未确认。回单到后跑 archive {new} 补入并升〔办结〕。", encoding="utf-8")
        # 生成物料：验收单/付款单各取一份主件，其余进其他
        gseen = {}
        for cat, f in gen:
            if cat not in gseen:
                gseen[cat] = f
                copy(f, browse / "生成物料（非真实凭证）" / f"0{len(gseen)} {cat}（{matter}）{f.suffix}")
            else:
                extras.append(f)
        # 其他/：同类多余件 + 杂项
        for f in extras:
            copy(f, browse / "其他" / f.name)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run", action="store_true", help="实际写盘（默认真 dry 预演）")
    a = ap.parse_args()
    for line in build(run=a.run):
        print(line)
    print("\n== 已写入 ==" if a.run else "\n（dry 预演；--run 执行）")


main()
