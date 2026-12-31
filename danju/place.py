# -*- coding: utf-8 -*-
"""单据线产物归位：生成即定位，不再经 `20_输出` 中转。

用户确认（2026-11-08）的落点规则：

| 情况 | 落点 |
|---|---|
| 能定项目 | `20_项目\\<项目标识-简称>\\<九类子夹>\\` |
| 程序生成的空白单/模板件 | 同项目夹下 `生成物料（非真实凭证）\\` |
| 定不了项目 | `10_投料\\待确认\\<日期>\\` |

撞名处理（03 七节）：
- md5 相同 → 跳过，不重复写（幂等）
- 内容不同 → 旧件挪 `其他\\<日期>_旧版_原名`，新件占本位，**不覆盖**
"""
import datetime
import hashlib
import shutil
from pathlib import Path

from oa_common import paths, projcode

# 产物类型 → 项目夹里的九类子夹（08 命名总表）
KIND_DIR = {
    "申购单": "01_申购单",
    "事项审批": "02_事项审批",
    "比质比价报告单": "03_比质比价",
    "报价单": "04_报价资质",
    "资质": "04_报价资质",
    "合同会签": "05_合同会签",
    "采购合同": "06_采购合同",
    "用印合同": "07_付款",
    "发票": "07_付款",
    "付款单": "07_付款",
    "验收单": "08_验收资料",
    "银行回单": "09_银行回单",
}
GENERATED = "生成物料（非真实凭证）"


def _sha(p, chunk=1 << 20):
    h = hashlib.md5()
    with open(p, "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def find_project(matter, create=True):
    """按简称找项目夹：先精确含简称，没有再取新号建夹。"""
    root = paths.ARCHIVE
    key = (matter or "").strip()
    if root.is_dir() and key:
        for d in sorted(root.iterdir()):
            if d.is_dir() and projcode.is_code(d.name) and key in d.name:
                return d
    if not create or not key:
        return None
    return projcode.alloc(root, key)


def target_dir(kind, matter, generated=False, create=True):
    """算出该类型该有的目录；定不了项目就返回 待确认\\<日期>\\。"""
    if generated:
        proj = find_project(matter, create=create)
        if not proj:
            return None
        d = proj / GENERATED
    else:
        sub = KIND_DIR.get(kind)
        if not sub:
            raise ValueError(f"未知类型：{kind}（在 KIND_DIR 里补一条）")
        proj = find_project(matter, create=create)
        if not proj:
            d = paths.INBOX / "待确认" / datetime.date.today().strftime("%Y%m%d")
        else:
            d = proj / sub
    if create:
        d.mkdir(parents=True, exist_ok=True)
    return d


def place(src, kind, matter, generated=False):
    """把刚生成的 src 归位，返回最终路径（幂等：同内容不重复写）。"""
    src = Path(src)
    if not src.is_file():
        raise FileNotFoundError(src)
    dst_dir = target_dir(kind, matter, generated=generated)

    # 内容相同即视为同一份（文件名不同也一样）→ 留一份，不再写第二份
    h = _sha(src)
    for cand in dst_dir.glob("*"):
        if cand.is_file() and cand.suffix.lower() == src.suffix.lower() and _sha(cand) == h:
            src.unlink(missing_ok=True)
            return cand

    dst = dst_dir / src.name

    if dst.exists():
        if _sha(dst) == _sha(src):
            return dst                      # 内容一致，跳过
        old = dst_dir / "其他"
        old.mkdir(parents=True, exist_ok=True)
        stamp = datetime.date.today().strftime("%Y%m%d")
        backup = old / f"{stamp}_旧版_{dst.name}"
        i = 2
        while backup.exists():
            backup = old / f"{stamp}_旧版_{dst.stem}_{i}{dst.suffix}"
            i += 1
        shutil.move(str(dst), str(backup))   # 旧版挪位，不删

    shutil.move(str(src), str(dst))
    return dst
