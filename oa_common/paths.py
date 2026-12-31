# -*- coding: utf-8 -*-
"""集中路径：仓库只存代码，业务数据全部由 config.json 的 data_root 定位（v2 彻底分层）。

目录约定（data_root 下）：
  common/            共享库与跨模块文件（oa_automation.db、合同分支映射表、附件命名规范）
  mNN_模块名/        各模块专属数据（台账等）
  输入/工作/记录/系统   四层见 README（v4）
  danju/             单据类数据根（paths.py DJ_BASE 钩子同源）
  pilot/             Edge 持久化配置与运行状态截图
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_cfg = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
DATA = Path(_cfg["data_root"])
DOCS = Path(_cfg.get("docs_root", DATA.parent / "docs"))


def _p(*rel):
    return DATA.joinpath(*[r for r in rel if r])


def _abs(p):
    q = Path(p)
    return q if q.is_absolute() else DATA / p


DB = _abs(_cfg["db"])
QUEUE_DB = _abs(_cfg.get("queue_db", "50_记录/数据库/queue.db"))
DOCS_DB = _abs(_cfg["docs_db"])
BRANCH_MAP = _abs(_cfg["branch_map"])
NAMING_DOC = _abs(_cfg["naming_doc"])
LEDGER_OA = _abs(_cfg.get("ledger_oa", "50_记录/台账/02_事项审批发起台账.xlsx"))   # 已退役
LEDGER_SG = _abs(_cfg["ledger_sg"])
LEDGER_SUPPLIER = _abs(_cfg.get("ledger_supplier", "50_记录/台账/03_供应商建档台账.xlsx"))  # 已退役
LEDGER_CONTRACT = _abs(_cfg.get("ledger_contract", "50_记录/台账/04_合同发起台账.xlsx"))  # 已退役
LEDGER_PAY = _abs(_cfg.get("ledger_pay", "50_记录/台账/05_付款发起台账.xlsx"))      # 已退役
RECEIPT_DIR = _abs(_cfg["receipt_dir"])
DANJU_BASE = _abs(_cfg.get("danju_base", "danju"))

# ── 单据线真实落点（2026-11-10）
# danju/paths.py 有一张 _MAP 把自身 BASE 下的目录重映射到主套件里；
# 这里把"重映射后的结果"显式声明出来，供套件侧直接引用。
# 禁止再用 DANJU_BASE / "10_输入" 这类拼法——DANJU_BASE 指向 data_root，拼出来是死目录。
DANJU_SCAN = _p("10_投料", "单据扫描")          # ← danju 10_输入
DANJU_OUT = _p("50_记录", "生成暂存", "单据")    # ← danju 20_输出
DANJU_DB = _p("50_记录", "数据库", "单据.db")    # ← danju 60_数据
DANJU_PRINT = _p("30_打印")                      # ← danju 30_待打印
INBOX = _p(*_cfg["inbox_rel"].split("/"))
SG_INBOX = _p(*_cfg.get("sg_inbox_rel", "工作/发起收件箱").split("/"))
# ↑ 2026-11-17 起弃用：申购单（D2=B）由 make_sg 直接落 20_项目\<编号>-<事项>\01_申购单，
#   不再经过 10_投料。保留变量只为不打断旧调用点。
USED_INBOX = _p(*_cfg.get("used_inbox_rel", "记录/已用投料").split("/"))
TPL = _p(*_cfg["template_rel"].split("/"))
TPL_SG = _abs(_cfg["template_sg"])
TPL_BIZ = _abs(_cfg["template_biz"])
ARCHIVE = _p(*_cfg["archive_rel"].split("/"))
EXCEPT = _p(*_cfg["except_rel"].split("/"))
# 入口段的人工区（2026-11-17 改名：11_投料复核 → 11_待确认）
# 结构：需求\（部门需求表待导入）｜未识别\<日期>\｜内容幂等\<日期>\｜收件异常\<日期>\
ENTRY = _p(*_cfg.get("entry_rel", _cfg.get("review_rel", "11_待确认")).split("/"))
REVIEW = ENTRY                 # 兼容旧名，新代码用 ENTRY
DEMAND_IN = _p(*_cfg.get("demand_rel", "11_待确认/需求").split("/"))
USED_DEMAND = _p(*_cfg.get("used_demand_rel", "50_记录/已用需求").split("/"))
# 供应商档案（用户确认 2026-11-11）：证照类按供应商归集，不属任何项目
SUPPLIER = _p(*_cfg.get("supplier_rel", "50_记录/供应商档案").split("/"))
DELIVER = _p(*_cfg["deliver_rel"].split("/"))
BOARD = _abs(_cfg["board_file"])
# 归档根（40_归档）；具体架按年份现算：projcode.shelf_dir(code, big) → 40_归档\<年>\<采购合同|日常采购>
GEN_SRC = _p("50_记录/生成版")   # 生成源沿用旧目录名（2026-11-24 用户定，不另建）
GEN_LEGACY = _p("50_记录/生成源")   # 已废弃的试验目录，只读兼容


def gen_roots():
    """生成源根目录，去重且去空。

    2026-11-24 起 GEN_SRC 指 生成版、GEN_LEGACY 指废弃的 生成源；两者内容可能重叠
    （同一份申购单两边各一份），调用方必须按目录去重后再遍历，否则会重复计数。
    """
    out = []
    for p in (GEN_SRC, GEN_LEGACY):
        if p and p not in out:
            out.append(p)
    return out
ARCHIVE_ROOT = _p(*_cfg.get("archive_root_rel", "40_归档").split("/"))
# 归档真本目录（40_归档 这个 junction 应指向的地方）。2026-11-19 加：
# 以前只有相对名，env_doctor 只能验「是不是 junction」，验不了「指得对不对」。
ARCHIVE_REAL = _abs(_cfg["archive_real"]) if _cfg.get("archive_real") else None
ARCHIVE_LOGS = [_abs(_cfg["archivelog_ledger"]), _abs(_cfg["archivelog_copy"])]
PROFILE = _p(*_cfg["profile_rel"].split("/"))
STATE = _p(*_cfg["state_rel"].split("/"))
STATE.mkdir(parents=True, exist_ok=True)

# ── 兼容别名（2026-11-08 年度分层后，真正的架路径由 projcode.shelf_dir() 现算）
# 保留只为不让旧调用点 import 崩；新代码一律用 ARCHIVE_ROOT + shelf_dir。
ARCHIVED_SMALL = ARCHIVE_ROOT / "日常采购"
ARCHIVED_LARGE = ARCHIVE_ROOT / "采购合同"

# 交付冷备（跨年后整年挪入）
COLD_DELIVER = _p("50_记录", "交付冷备")
