# -*- coding: utf-8 -*-
"""OA 工作流 · 单一入口（2026-11-12）

之前要记一堆脚本名（intake_all.py / fill_contract_ego.py / export_view.py …），
现在统一从 `oa.py` 进，参数原样转发给对应脚本。

用法：
    python oa.py intake                 # 投料 + 解析 + 入队（= intake_all run）
    python oa.py scan                   # 只看会怎么判，不动文件
    python oa.py status                 # 队列状态
    python oa.py flush                  # 把待发任务发成 OA 草稿
    python oa.py flush --only m05,m06   # 只发指定类型
    python oa.py view                   # 导出只读视图（看板/字段卡/两本 xlsx）
    python oa.py board                  # 重建 进度总览.xlsx
    python oa.py archive <编号>          # 归档
    python oa.py retract <编号>          # 取出（--undo）
    python oa.py doctor                 # 换机/环境自检
    python oa.py preflight              # 跑前门禁：锁件/陈旧件/备份
    python oa.py backup                 # 做一份还原点（默认留最近 8 份）
    python oa.py sync                   # 从 OA 回读流程状态（批量，写回队列）
    python oa.py demand <xlsx|csv>      # 导入申购需求（进 demands 表）
    python oa.py sup                    # 列 m04 候选（按需；--apply 入队）
    python oa.py pull <流程号> [--matter 事项]  # 拉 OA 流程附件到项目夹
    python oa.py sg                     # 批量生成申购单（读 demands）
    python oa.py normalize              # 投递名系统校准（出建议清单）
    python oa.py report                 # 生成工作流报告（文件去哪了）
    python oa.py merge-print            # 合并当天同功能交付 PDF（仅供打印）

约定：本文件只做路由，不写业务逻辑；子脚本仍是唯一实现。
"""
import datetime as dt
import os
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

from oa_common.pyexe import py_exe  # noqa: E402

# 2026-12-02（P2-01）：不再用 sys.executable（谁启动用谁，换环境就崩），
# 统一由 oa_common.pyexe 决定：OA_PYTHON → config.json 的 python_exe → 当前解释器。
PY = py_exe()

ROUTES = {
    "intake":  [str(BASE / "intake_all.py"), "run"],
    "scan":    [str(BASE / "intake_all.py"), "scan"],
    "status":  [str(BASE / "intake_all.py"), "status"],
    "flush":   [str(BASE / "intake_all.py"), "flush"],
    "verify":  [str(BASE / "intake_all.py"), "verify"],
    "reflow":  [str(BASE / "intake_all.py"), "reflow"],
    "board":   ["-m", "oa_common.dashboard"],
    "next":    ["-m", "oa_common.nextstep"],          # 推导下一步做什么
    "ledger":  [str(BASE / "tools" / "gen_ledger_html.py")],  # 在办台账页面
    "view":    [str(BASE / "tools" / "export_view.py")],
    "doctor":  [str(BASE / "tools" / "env_doctor.py"), "--fix"],
    "preflight": [str(BASE / "tools" / "preflight.py")],
    "backup":  [str(BASE / "tools" / "backup_snapshot.py")],
    "demand":  [str(BASE / "tools" / "import_demand.py")],
    "sup":     [str(BASE / "tools" / "queue_supplier_drafts.py")],  # m04 候选 → 队列（按需）
    "pull":    [str(BASE / "tools" / "oa_pull_attach.py")],  # 按流程号拉附件到项目夹
    "normalize": [str(BASE / "tools" / "normalize.py")],
    "report":  [str(BASE / "tools" / "work_report.py")],
    "merge-print": [str(BASE / "tools" / "merge_print.py")],
    "sync":    [str(BASE / "tools" / "sync_oa_status.py")],
    "print":   [str(BASE / "tools" / "print_form.py")],       # OA 表单打 PDF 落项目夹
    "flows":   ["-m", "oa_common.oaflow"],                  # OA 流程列表（待办/我创建的/已办/我经手的）
}
def _maybe_report(trigger, since, rest):
    """工作流任务有产出才出报告（用户确认 2026-11-17）。

    只认 intake / sg / flush / archive；干跑、自测、纯 JSON 输出不出；
    OA_NO_REPORT=1 可整轮关掉。产出为 0 时由报告脚本自己判断不写。
    """
    if os.environ.get("OA_NO_REPORT") == "1":
        return
    if any(x in ("--dry-run", "--dry", "--selftest", "--json") for x in rest):
        return
    subprocess.call([PY, str(BASE / "tools" / "work_report.py"),
                     "--since", since, "--trigger", trigger, "--quiet"], cwd=str(BASE))


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, rest = args[0], args[1:]
    since = (dt.datetime.now() - dt.timedelta(seconds=3)).isoformat(timespec="seconds")

    if cmd == "sg":                       # 批量生成申购单（m01）
        rc = subprocess.call([PY, str(BASE / "modules" / "m01_sggen" / "make_sg.py"),
                              "--ledger"] + rest, cwd=str(BASE))
        if rc == 0:
            _maybe_report("sg", since, rest)
        return rc

    if cmd in ("archive", "retract"):
        if not rest:
            print(f"用法：python oa.py {cmd} <项目编号或夹名>")
            return 2
        # intake_all 的 archive 只认 --project，位置参数会报 unrecognized（2026-11-12 修）
        tail = ["--project", rest[0]] + rest[1:]
        if cmd == "retract":
            tail.append("--undo")
        rc = subprocess.call([PY, str(BASE / "intake_all.py"), "archive"] + tail, cwd=str(BASE))
        if rc == 0:
            # 归档是一次大搬动：在办表与归档总览都要重刷（2026-11-19）
            try:
                from oa_common import dashboard
                dashboard.build()
                dashboard.doc_board()
                out, n = dashboard.archived_board()
                print(f"[总览] 进度总览/文档总目录已刷新；归档总览 {out}（归档项目 {n} 个）")
            except Exception as e:
                print(f"[总览] 刷新失败（不影响归档）：{str(e)[:80]}")
        if rc == 0 and cmd == "archive":   # 归档是一次大搬动，也要出报告；取出不算
            _maybe_report("archive", since, rest)
        return rc

    if cmd not in ROUTES:
        print(f"未知命令：{cmd}\n")
        print(__doc__)
        return 2

    rc = subprocess.call([PY] + ROUTES[cmd] + rest, cwd=str(BASE))   # 从任意目录调用都能 import oa_common
    if rc == 0 and cmd in ("intake", "flush"):
        _maybe_report(cmd, since, rest)
    # OA 状态同步完，把「已归档但项目夹还没有打印件」的单补打进来（2026-11-19）
    # 归档前补打：OA 已办结但项目夹还没有打印件的，这时才打（用户 2026-11-26）
    if rc == 0 and cmd == "archive":
        try:
            sys.path.insert(0, str(BASE / "tools"))
            from tools.print_form import backfill
            n = backfill()
            if n:
                print(f"[补打] 归档前补了 {n} 张已办结表单")
        except Exception as e:
            print(f"[补打] 跳过（{str(e)[:70]}）")
    if rc == 0 and cmd == "sync" and "--no-fetch" not in rest:
        try:
            sys.path.insert(0, str(BASE / "tools"))
            from tools.print_form import backfill
            n = backfill()
            if n:
                print(f"[回填] 本次补打 {n} 张表单打印件")
        except Exception as e:
            print(f"[回填] 跳过（{str(e)[:70]}）")
    return rc


if __name__ == "__main__":
    sys.exit(main())
