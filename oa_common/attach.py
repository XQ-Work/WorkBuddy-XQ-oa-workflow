# -*- coding: utf-8 -*-
"""附件取件：只在本项目夹里找（用户确认 2026-11-13）。

为什么只认一个根：多根搜索（归档→项目→打印→投料）本质是猜，猜错版本、跨项目借件
都发生过。项目夹 `20_项目\\<编号-事项>\\` 里有全量过程件，找不到就是没有，不往外扩。

三条口径：
1. 根固定 `20_项目`，不扫 `40_归档`、`30_打印`、参考区；
2. 按材料名匹配，容忍「（签字）/（扫描件）」这类来源标记；
3. 同名多版本按「已用印/签字 > 普通件 > 最新修改」挑一份，挑了哪份记进 detail。

用法（自检）：
    python -m oa_common.attach --project 20261113001
    python -m oa_common.attach --matter 机械油及电气配件
"""
import argparse
import fnmatch
import re
import sys
import unicodedata
from pathlib import Path

from oa_common import paths

SIGN_WORDS = ("已用印", "盖章", "签字", "签章")
MARK_RE = re.compile(r"[（(]\s*(?:签字|签章|扫描件?|已签)\s*[)）]|签字|签章|扫描件")


def norm(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(s or ""))).lower()


def strip_sign(name):
    """去掉来源标记并归一空白，用于签字件与生成件同形比对。

    `付款单（X 签字）.pdf` → `付款单（X）.pdf`；标记写在括号里、外面都认。
    """
    s = MARK_RE.sub("", name)
    s = re.sub(r"[（(]\s*[)）]", "", s)
    return re.sub(r"\s+", "", s)


def find_project(code="", matter="", root=None):
    """按项目编号优先、其次事项名，在 20_项目 下定位项目夹；找不到返回 None。"""
    root = Path(root or paths.ARCHIVE)
    if not root.is_dir():
        return None
    dirs = [d for d in sorted(root.iterdir(), reverse=True) if d.is_dir()]
    if code:
        for d in dirs:
            if d.name.startswith(f"{code}-"):
                return d
    if matter:
        nm = norm(matter)
        for d in dirs:
            if nm and len(nm) >= 2 and nm in norm(d.name):
                return d
    return None


def project_of(contract_path=None, matter="", code="", root=None):
    """先沿合同/发票路径向上找项目标识目录，再退回按编号/事项名找。"""
    if contract_path:
        for anc in [Path(contract_path).parent, *Path(contract_path).parent.parents]:
            if re.match(r"^(\d{8}\d{3}|\d{4}-\d{3})-", anc.name):
                return anc
    return find_project(code=code, matter=matter, root=root)


_NO_SEQ = re.compile(r"^\d{2}\s+")                 # 归档件前缀序号：`02 事项审批…`
_NO_AMT = re.compile(r"\s*金额[：:]\s*[\d,.]+")     # 归档件金额尾巴：`…金额：8800`


def _plain(name):
    """去掉归档序号与金额尾巴，还原成 specs 里那套「类型（事项）」的写法。

    2026-11-21 归档件统一带 `02 ` 序号和 `金额：N` 后，`事项审批*.pdf`
    这类前缀 glob 全失配——m05/m06 取件会整体判缺。这里做一次归一化再比。
    只在主干上替换，扩展名的点不能被当成金额小数处理。
    """
    _p = Path(name)
    stem = _NO_AMT.sub("", _NO_SEQ.sub("", _p.stem))
    return stem + _p.suffix


def _candidates(project_dir, globs):
    out = []
    if not project_dir or not Path(project_dir).is_dir():
        return out
    for p in Path(project_dir).rglob("*"):
        if not p.is_file():
            continue
        _pn = _plain(p.name)
        _ps = _plain(strip_sign(p.name))
        for g in globs:
            if (fnmatch.fnmatch(p.name, g)
                    or fnmatch.fnmatch(_pn, g)
                    or fnmatch.fnmatch(_ps, strip_sign(g))):
                out.append(p)
                break
    return sorted(set(out))


def _rank(p, prefer="any"):
    signed = any(w in p.name for w in SIGN_WORDS)
    score = 2 if (prefer == "signed" and signed) else 0
    if prefer == "unsigned":
        score = 0 if signed else 2
    try:
        mt = p.stat().st_mtime
    except OSError:
        mt = 0
    return (score, mt)


def resolve(project_dir, specs, prefer_default="any"):
    """specs = [(label, [glob…], prefer), …]；返回 (files, missing, detail)。

    detail: [(label, 选中路径或 None, 候选数)]，供回执/终端打印「挑了哪份、还有几份」。
    """
    files, missing, detail = [], [], []
    for spec in specs:
        label, globs = spec[0], spec[1]
        prefer = spec[2] if len(spec) > 2 else prefer_default
        cands = _candidates(project_dir, globs)
        if not cands:
            missing.append(label)
            detail.append((label, None, 0))
            continue
        best = sorted(cands, key=lambda p: _rank(p, prefer), reverse=True)[0]
        files.append(best)
        detail.append((label, best, len(cands)))
    return files, missing, detail


def check(project_dir, specs):
    """只做有无自检，返回 [(label, 有无, 候选数, 选中文件名)]。"""
    _, _, detail = resolve(project_dir, specs)
    return detail


def main():
    ap = argparse.ArgumentParser(description="附件取件自检：只看本项目夹")
    ap.add_argument("--project", help="项目编号，如 20261113001")
    ap.add_argument("--matter", help="事项名（编号未知时用）")
    ap.add_argument("--spec", default="事项审批,合同会签,采购合同,发票,付款单",
                    help="要查的材料名，逗号分隔")
    args = ap.parse_args()
    proj = find_project(code=args.project or "", matter=args.matter or "")
    if not proj:
        sys.exit("找不到项目夹（只查 20_项目）")
    specs = [(s.strip(), [f"{s.strip()}*"]) for s in args.spec.split(",") if s.strip()]
    print(f"项目夹：{proj}")
    files, missing, detail = resolve(proj, specs)
    for label, path, n in detail:
        print(f"  {label:14} {'有' if path else '缺'}  {path.name if path else ''}"
              + (f"   （候选 {n} 份，已按签字/时间挑一份）" if n > 1 else ""))
    print(f"合计 {len(files)} 件，缺 {len(missing)} 类")


if __name__ == "__main__":
    main()
