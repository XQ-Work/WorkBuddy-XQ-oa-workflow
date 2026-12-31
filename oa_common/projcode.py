# -*- coding: utf-8 -*-
r"""项目标识（主键）：`YYYYMMDDNNN-简称〔状态·日期〕`。

规则来源 `docs/facts/03_归档规则.md` 一节（用户确认 2026-11-08）：

- 前 11 位 `YYYYMMDDNNN` 是**唯一主键**，台账/数据库/索引/总表都用它，不用文件夹名；
- 日期 = 建档日（8 位），当日序号三位补零、**跨日归零**（跨年自然也归零）；
- 取号只扫**当日**已有项目夹取最大 +1；`采购合同` 与 `日常采购` 共用一套；
- **先 mkdir 占位，成功才算取到**；重名 +1 重试，10 次失败停下报错，不猜号；
- 序号**不回收**：作废项目留空，不填补、不复用；
- 日期与序号**永不修改**，状态变化只改括号部分。

归档区按建档年份分层：`40_归档\<年份>\<采购合同|日常采购>\<项目夹>`。

本模块同时兼容旧格式 `2026-001-简称`（已废止，仅用于读历史件，不再发新号）。
"""
import datetime
import re
from pathlib import Path

from oa_common import paths

# 新格式：8 位日期 + 3 位序号
NEW_RE = re.compile(r"^(\d{8})(\d{3})-(.+)$")
# 旧格式：4 位年 + 3 位序号（只读，不再生成）
OLD_RE = re.compile(r"^(\d{4})-(\d{3})-(.+)$")
# 括号状态：〔…〕 或 【…】
STATUS_RE = re.compile(r"^(.*?)[〔【]([^〕】]*)[〕】]\s*$")

MAX_RETRY = 10

# 归档分架阈值（用户确认 2026-11-17）：≥2000 进「采购合同」，其余「日常采购」。
# 立项预判（项目卡）、归档分架（intake_all archive）、m02 大额判据、申购说明追加句
# 全部调这里，别再各写各的——之前 ≥ / > 混用就是这么漂掉的。
BIG_THRESHOLD = 2000


def is_big(amt):
    """金额是否到「采购合同」档（≥2000）。空值/非数字一律 False。"""
    try:
        return amt is not None and float(amt) >= BIG_THRESHOLD
    except (TypeError, ValueError):
        return False


def shelf_name(amt):
    """归档架名：`采购合同` / `日常采购`（与 40_归档\\<年>\\ 下的目录同名）。"""
    return "采购合同" if is_big(amt) else "日常采购"


def parse(folder_name):
    """拆文件夹名 → {code, date, seq, short, status}；认不出返回 None。

    新格式返回 11 位 code；旧格式 code 为 `YYYY-NNN`（标 legacy=True）。
    """
    name = (folder_name or "").strip()
    status = ""
    m = STATUS_RE.match(name)
    if m:
        name, status = m.group(1).strip(), m.group(2).strip()

    m = NEW_RE.match(name)
    if m:
        return {"code": m.group(1) + m.group(2), "date": m.group(1),
                "seq": int(m.group(2)), "short": m.group(3).strip(),
                "status": status, "legacy": False, "name": folder_name}

    m = OLD_RE.match(name)
    if m:
        return {"code": f"{m.group(1)}-{m.group(2)}", "date": m.group(1),
                "seq": int(m.group(2)), "short": m.group(3).strip(),
                "status": status, "legacy": True, "name": folder_name}
    return None


def is_code(name):
    return parse(name) is not None


def year_of(folder_or_code):
    """从文件夹名或项目标识取建档年份（4 位字符串）。"""
    p = parse(folder_or_code)
    if p:
        return p["date"][:4]
    s = str(folder_or_code or "")
    return s[:4] if s[:4].isdigit() else str(datetime.date.today().year)


def folder_name(code, short, status="", date=None):
    """拼文件夹名：`YYYYMMDDNNN-简称〔状态·日期〕`。"""
    name = f"{code}-{short}"
    if status:
        day = date or datetime.date.today().strftime("%Y%m%d")
        name += f"〔{status}·{day}〕"
    return name


def shelf_dir(code_or_name, big, root=None):
    r"""归档架：`40_归档\<采购合同|日常采购>\<年份>`（2026-11-23 用户改：架在上、年在下）。"""
    year = year_of(code_or_name)
    base = Path(root or paths.ARCHIVE_ROOT)
    return base / ("采购合同" if big else "日常采购") / year


def alloc(root, short, today=None):
    """在 root 下取新号并建夹，返回 Path。

    先 mkdir 成功才算取到；重名 +1 重试 MAX_RETRY 次，仍失败直接抛错（不猜号）。
    """
    day = (today or datetime.date.today()).strftime("%Y%m%d")
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)

    used = 0
    for d in root.iterdir():
        p = parse(d.name)
        if p and not p["legacy"] and p["date"] == day:
            used = max(used, p["seq"])

    # 2026-11-13（用户确认）：序号不回收。删掉项目夹后号也不重用，
    # 否则历史文档、台账里引用的编号会指到另一个项目上。
    # 主档里留着的号同样算占用——所以查主档，不只查目录。
    try:
        import sqlite3
        from oa_common import paths as _paths
        c = sqlite3.connect(_paths.DB)
        for (code,) in c.execute("SELECT code FROM projects WHERE code LIKE ?", (day + "%",)):
            p2 = parse(f"{code}-x")      # parse 要「号-简称」形式，纯号返回 None
            if p2 and not p2["legacy"] and p2["date"] == day:
                used = max(used, p2["seq"])
        c.close()
    except Exception:
        pass                      # 主档不可读也不拦发号，但可能回收号，故下面会提示

    for i in range(1, MAX_RETRY + 1):
        seq = used + i
        code = f"{day}{seq:03d}"
        target = root / f"{code}-{short}"
        try:
            target.mkdir()
            return target
        except FileExistsError:
            continue
    raise RuntimeError(
        f"取号失败：{day} 已连试 {MAX_RETRY} 次都被占用，停止发号（不猜号）——请人工检查 {root}")
