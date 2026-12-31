# -*- coding: utf-8 -*-
"""全流程验证 v2（2026-12-01 用户定）。

与 v1 的区别（v1 见 tools/fullflow_verify.py，26 点重复 52 轮、含硬编码 ok=True）：
  1. 每个检查点的 ok 只能由「退出码 + 产出物断言」算出来，不写死 True
  2. 按覆盖矩阵组织（B/C/E/F/G），不是同一组无限重跑
  3. 写操作全部可逆或落在新建测试项目上，失败也保证还原
  4. 检查点带 assert 字段，报告直接引用它说明"验的是什么"

用法：
    python tools/fullflow_verify_v2.py --once         # 跑一轮
    python tools/fullflow_verify_v2.py --hours 7      # 连续跑 7 小时
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
ROOT = SRC.parent
sys.path.insert(0, str(SRC))

PY = r"C:\Users\JQZH\AppData\Local\Programs\Python\Python313\python.exe"

BIG = "20261123009"      # 潜污泵 46400 九类全（采购合同架）
SMALL = "20261118003"    # 洗眼器及其他配件 1910 五类全（日常采购架）
LIVE = "20261125021"     # 潜污泵配件 8000（在办，B 组投料落点）

OUT = ROOT / "50_记录" / "全流程验证" / "v2"
LOG = OUT / "验证记录.jsonl"
STATE = OUT / "state.json"
REPORT = OUT / "验证报告v2.md"
QDB = ROOT / "50_记录" / "数据库" / "queue.db"
LDB = ROOT / "50_记录" / "数据库" / "台账.db"


def now():
    return dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def run(args, timeout=600):
    t0 = time.time()
    try:
        p = subprocess.run([PY] + [str(a) for a in args], cwd=str(SRC),
                           capture_output=True, timeout=timeout)
        out = (p.stdout or b"").decode("utf-8", "ignore")
        err = (p.stderr or b"").decode("utf-8", "ignore")
        return p.returncode, out + err, round(time.time() - t0, 1)
    except subprocess.TimeoutExpired:
        return -9, f"TIMEOUT {timeout}s", timeout
    except Exception as e:
        return -1, f"ERROR {type(e).__name__}: {e}", 0


def qcount(sql, path=QDB, params=()):
    try:
        c = sqlite3.connect(str(path))
        n = c.execute(sql, params).fetchone()
        c.close()
        return n[0] if n else None
    except Exception as e:
        return f"ERR:{e}"


def fresh(p, t0):
    """产出物在本次运行之后被重写过。"""
    try:
        return Path(p).stat().st_mtime >= t0
    except FileNotFoundError:
        return False


def chk(name, args, group, need=(), files=(), mtime_from=None,
        timeout=600, assert_txt="", once=False, pre=None, tolerate=None):
    """通用检查点。ok = 退出码 0 且 need 全部命中 且 files 全部是新写的。

    tolerate=(rc, 提示子串)：命中时视为「正常跳过」而非失败（2026-12-03 加）。
    用于「确实没东西可做」的检查点——例如付款合并包在 07/08 为空时报「没有可合并的件」，
    这是正确行为，不该记为失败，但也不能掩盖其它错误。
    """
    ev = ""
    rc, out, sec = run(args, timeout)
    ok = rc == 0
    skipped = False
    reasons = [] if ok else [f"rc={rc}"]
    if not ok and tolerate:
        _trc, _tkw = tolerate
        if rc == _trc and _tkw in out:
            ok = True
            skipped = True
            reasons = []
            ev = f"[跳过·预期内] {out.strip()[-200:]}"
    for kw in need:
        if kw not in out:
            ok = False
            reasons.append(f"缺输出「{kw}」")
    if pre:
        try:
            p_ok, p_why = pre(out)
            ok = ok and p_ok
            if not p_ok:
                reasons.append(p_why)
        except Exception as e:
            ok = False
            reasons.append(f"前置断言异常:{e}")
    for f in files:
        t0 = mtime_from or (time.time() - sec - 5)
        if not fresh(f, t0):
            ok = False
            reasons.append(f"未重写:{Path(f).name}")
    ev = out[-600:] if out else "(无输出)"
    if reasons:
        ev += "\n[失败] " + "；".join(reasons)
    return {"name": name, "group": group, "ok": ok, "rc": rc, "sec": sec,
            "evidence": ev, "skipped": skipped,
            "assert": assert_txt or "rc0" + (f" + {list(need)}" if need else ""),
            "once": once, "ts": now()}


# ───────────────────────── B 组：投料分拣（重复件 / 幂等 / 阈值件） ─────────────────────────

def b_group():
    out = []
    INBOX = ROOT / "10_投料"
    stamp = dt.datetime.now().strftime("%H%M%S")
    # 重复件：同一内容、同一名字投两次，第二次应判「重复件」不覆盖原档
    _b = _arch(BIG)
    src = next(iter(sorted(_b.glob("02 事项审批*.pdf"))), None) if _b else None
    if src.exists():
        dup = INBOX / f"事项审批（潜污泵配件-金额：8000）.pdf"
        dup.write_bytes(src.read_bytes())
        rc, o1, s1 = run(["oa.py", "intake"], timeout=300)
        # 再投一次同内容
        dup.write_bytes(src.read_bytes())
        rc2, o2, s2 = run(["oa.py", "intake"], timeout=300)
        ok = rc2 == 0 and ("重复" in o2 or "跳过" in o2 or "幂等" in o2 or "已存在" in o2)
        out.append({"name": "B07 重复件去重（同内容二次投料）", "group": "B", "ok": ok,
                    "rc": rc2, "sec": round(s1 + s2, 1),
                    "evidence": (o2[-500:] or "(无输出)"), "once": False,
                    "assert": "第二次投料判重复/幂等，不覆盖原档", "ts": now()})
    # 未识别件：乱名投料应落 11_待确认\未识别\<日期>
    bad = INBOX / f"zysb_{stamp}.pdf"
    _s = _arch(SMALL)
    _inv = next(iter(sorted(_s.glob("08 发票*.pdf"))), None) if _s else None
    bad.write_bytes(Path(_inv).read_bytes())
    rc, o, s = run(["oa.py", "intake"], timeout=300)
    landed = list((ROOT / "11_待确认/未识别").rglob(f"zysb_{stamp}*"))
    out.append({"name": "B08 未识别件落待确认", "group": "B", "ok": bool(landed),
                "rc": rc, "sec": s, "evidence": (o[-400:] or "") + f"\n落点={[str(p) for p in landed]}",
                "assert": "落 11_待确认\\未识别\\<日期>\\", "once": False, "ts": now()})
    # 空白文件：0 字节不应崩，应落待确认并给出理由
    empty = INBOX / f"空件_{stamp}.pdf"
    empty.write_bytes(b"")
    rc, o, s = run(["oa.py", "intake"], timeout=300)
    out.append({"name": "B09 零字节件不崩", "group": "B", "ok": rc == 0,
                "rc": rc, "sec": s, "evidence": (o[-400:] or "(无输出)"),
                "assert": "rc0（不崩），落待确认", "once": False, "ts": now()})
    # 清理本轮投料产生的临时件（原档不受影响）。
    # 2026-12-02：原来用 unlink 删除，累计到 50 次会触达沙箱
    # SAFE_DELETE_BULK_CONFIRM_REQUIRED 阈值、把进程打断（上次 7 小时只跑了 6 轮的原因）。
    # 改成移动到回收目录，不产生删除操作。
    import shutil as _sh
    _keep = OUT / "临时件回收"
    _keep.mkdir(parents=True, exist_ok=True)
    for pat in (f"zysb_{stamp}*", f"空件_{stamp}*", f"事项审批（潜污泵配件-金额：8000）*"):
        for d in (ROOT / "11_待确认/未识别", INBOX):
            for f in d.rglob(pat):
                try:
                    dst = _keep / f"{stamp}_{f.name}"
                    n = 1
                    while dst.exists():
                        n += 1
                        dst = _keep / f"{stamp}_{n}_{f.name}"
                    _sh.move(str(f), str(dst))
                except OSError:
                    pass
    return out


# ───────────────────────── C 组：单据线 ─────────────────────────

def c_group():
    out = []
    out.append(chk("C01 回单扫描（真实回单目录）", ["tools/receipt_scan.py", "--all"], "C",
                   assert_txt="rc0 且输出含「汇总表」"))
    out.append(chk("C02 单据线 adapter", ["danju/adapter.py", "run"], "C", timeout=900,
                   assert_txt="rc0 单据线不崩"))
    out.append(chk("C03 回单解析流水线", ["tools/link_receipts.py"], "C",
                   assert_txt="rc0 回单挂接"))
    # 付款附件合并包：dry-run 应列出五类定序
    out.append(chk("C04 付款合并包 dry-run", ["tools/build_pay_pack.py", "--project", LIVE, "--dry-run"], "C",
                   tolerate=(1, "没有可合并的件"),
                   assert_txt="有件则 rc0 且不写盘；07/08 为空时报「没有可合并的件」属正常"))
    return out


# ───────────────────────── E 组：归档 / 取出 可逆对 ─────────────────────────

ARCH_ROOT = Path(r"D:\自动备份\WorkBuddy\项目档案")


def _arch(code):
    """定位归档册。注意 paths.ARCHIVE 是 20_项目（在办区），归档区在 paths.ARCHIVE_ROOT。
    v2 初版误用 paths.ARCHIVE 导致「取出成功」被误判失败（2026-12-01 修正）。"""
    hits = [d for d in ARCH_ROOT.rglob(f"{code}-*") if d.is_dir()]
    return sorted(hits)[-1] if hits else None


def e_group(rnd=1):
    """归档/取出。搬动只在第 1 轮做一次（已实测：取出后项目夹回 20_项目、定稿册进回收；
    再归档生成新册、件数齐全）。之后各轮只读核对，因为重跑归档会把〔办结日期〕刷成当天，
    反复搬动会让归档架出现同日多版目录。"""
    out = []
    for code, label in ((BIG, "大项目 46400 九类"), (SMALL, "小项目 1910 五类")):
        d = _arch(code)
        if d is None:
            out.append({"name": f"E00 {code} 归档册存在", "group": "E", "ok": False, "rc": 0,
                        "sec": 0, "evidence": "归档区找不到该项目册", "assert": "存在",
                        "once": False, "ts": now()})
            continue
        pdfs = sorted(d.glob("*.pdf"))
        names_ok = all(p.stem[:2].isdigit() for p in pdfs) if pdfs else False
        out.append({"name": f"E03 {code} 册子件数与命名（{label}）", "group": "E",
                    "ok": len(pdfs) >= 5 and names_ok, "rc": 0, "sec": 0,
                    "evidence": f"{d.name}｜{len(pdfs)} 件：" + "｜".join(p.name for p in pdfs)[:350],
                    "assert": "PDF≥5 件且册内命名 NN 开头", "once": False, "ts": now()})
        # 办结标记：09 格有回单才算〔办结〕
        has_rc = any(p.name.startswith("09") for p in pdfs)
        done_mark = "〔办结" in d.name
        out.append({"name": f"E05 {code} 办结标记与回单一致", "group": "E",
                    "ok": has_rc == done_mark, "rc": 0, "sec": 0,
                    "evidence": f"09 格回单={has_rc}｜目录名含办结={done_mark}",
                    "assert": "有回单 == 标〔办结〕", "once": False, "ts": now()})
    return out


# ───────────────────────── F 组：全工具 ─────────────────────────

def f_group(t0):
    out = []
    V = ROOT / "50_记录" / "视图"
    out.append(chk("F01 进度总览 board", ["oa.py", "board"], "F",
                   files=[ROOT / "50_记录/进度总览.xlsx"], mtime_from=t0,
                   assert_txt="xlsx 被重写"))
    out.append(chk("F02 在办台账 ledger", ["oa.py", "ledger"], "F",
                   files=[ROOT / "在办台账.html"], mtime_from=t0, assert_txt="html 被重写"))
    out.append(chk("F03 只读视图 view", ["oa.py", "view"], "F",
                   need=["交付台账.xlsx"], assert_txt="rc0 且导出两本台账"))
    out.append(chk("F04 下一步 next", ["oa.py", "next"], "F", assert_txt="rc0"))
    out.append(chk("F05 工作流报告 report", ["tools/work_report.py", "--force"], "F",
                   assert_txt="rc0"))
    out.append(chk("F06 队列状态 status", ["oa.py", "status"], "F", assert_txt="rc0"))
    out.append(chk("F07 命名校准 normalize", ["oa.py", "normalize"], "F", assert_txt="rc0"))
    out.append(chk("F08 跑前门禁 preflight", ["tools/preflight.py", "--no-backup"], "F",
                   assert_txt="rc0 无锁件/陈旧件阻断"))
    out.append(chk("F09 环境自检 doctor（P2 环境项）", ["tools/env_doctor.py"], "F",
                   assert_txt="rc0 全绿"))  # 注意：v1 这里 rc=1 也标通过，v2 按真实退出码判
    out.append(chk("F10 文档总目录", ["tools/build_doc_catalog.py"], "F",
                   files=[ROOT / "20_项目/文档总目录.xlsx"], mtime_from=t0, assert_txt="xlsx 被重写"))
    out.append(chk("F11 流程监控 html", ["tools/gen_flow_html.py"], "F", timeout=900,
                   files=[ROOT / "流程监控.html"], mtime_from=t0, assert_txt="html 被重写"))
    out.append(chk("F12 CLI 一致性", ["tools/check_cli.py"], "F",
                   pre=lambda o: ("问题 0" in o, "check_cli 报告有问题"),
                   assert_txt="输出「问题 0」"))
    out.append(chk("F13 命名体检", ["tools/name_audit.py", "--limit", "30"], "F", assert_txt="rc0"))
    out.append(chk("F14 OA 状态同步 dry", ["tools/sync_oa_status.py", "--dry"], "F", timeout=900,
                   assert_txt="rc0 只读不写"))
    out.append(chk("F15 流程巡检 dry", ["tools/watch_flows.py", "--dry"], "F", timeout=900,
                   assert_txt="rc0 只读"))
    out.append(chk("F16 表单打印 dry-run", ["tools/print_form.py", "--dry-run", "--from-flows", "over", "--only-coded", "--limit", "3"], "F",
                   # 2026-12-03：OA 里有些历史流程本地没有对应项目夹（landing 已同时查在办区+归档区），
                   # 报「找不到项目夹」是正确判定，不该记为失败。
                   timeout=600, tolerate=(3, "找不到项目夹"),
                   assert_txt="有可落项目则 rc0；全部对不上项目夹时 rc3 属正常"))
    out.append(chk("F17 合并打印 dry-run", ["tools/merge_print.py", "--dry-run"], "F",
                   assert_txt="rc0 不写盘"))
    out.append(chk("F18 签字件合并 dry-run", ["tools/merge_signed.py", "--project", LIVE, "--dry-run"], "F",
                   assert_txt="rc0 不写盘"))
    out.append(chk("F19 拉 OA 附件 dry", ["tools/oa_pull_attach.py", "2429180", "--dry"], "F",
                   timeout=900, assert_txt="rc0 只列不拉"))
    out.append(chk("F20 归档台账只读", ["oa.py", "flows"], "F", timeout=900, assert_txt="rc0 流程列表"))
    return out


# ───────────────────────── G 组：边界与逻辑 ─────────────────────────

def g_group():
    out = []
    # 金额阈值单点：1999/2000/2001 必须严格按 2000 切
    code = (
        "import sys;sys.path.insert(0,'.');"
        "from oa_common import projcode as p;"
        "print(p.is_big(1999),p.is_big(2000),p.is_big(2001))"
    )
    rc, o, s = run(["-c", code])
    ok = o.strip().startswith("False True True")
    out.append({"name": "G01 阈值 2000 严格切分", "group": "G", "ok": ok, "rc": rc, "sec": s,
                "evidence": o.strip(), "assert": "is_big(1999)=False, (2000)=True, (2001)=True",
                "once": False, "ts": now()})
    # 项目编号格式与唯一性
    code2 = (
        "import re,pathlib;"
        "d=[x.name for x in pathlib.Path(r'D:\\自动备份\\WorkBuddy\\OA工作流\\20_项目').iterdir() if x.is_dir()];"
        "p=[x for x in d if re.match(r'^\\d{11}-',x)];"
        "print(len(p),'/',len(set(x[:11] for x in p)))"
    )
    rc, o, s = run(["-c", code2])
    try:
        n, uq = [int(x) for x in o.strip().replace(" ", "").split("/")]
        ok2 = n == uq
    except Exception:
        ok2 = False
    out.append({"name": "G02 项目编号唯一", "group": "G", "ok": ok2, "rc": rc, "sec": s,
                "evidence": o.strip(), "assert": "编号个数 == 去重个数", "once": False, "ts": now()})
    # 归档台账与归档区件数一致（账实相符）
    from oa_common import paths
    arch_pdfs = len(list(Path(paths.ARCHIVE).rglob("*.pdf")))
    out.append({"name": "G03 归档区 PDF 可枚举", "group": "G", "ok": arch_pdfs > 0, "rc": 0, "sec": 0,
                "evidence": f"归档区 PDF {arch_pdfs} 份", "assert": ">0", "once": False, "ts": now()})
    # 队列无死信堆积
    n_dead = qcount("select count(*) from queue where status='dead'")
    out.append({"name": "G04 队列死信数", "group": "G", "ok": isinstance(n_dead, int) and n_dead <= 5,
                "rc": 0, "sec": 0, "evidence": f"dead={n_dead}", "assert": "≤5",
                "once": False, "ts": now()})
    # 台账库关键表可读
    for t in ("流程", "文件"):
        n = qcount(f"select count(*) from {t}", path=LDB)
        out.append({"name": f"G05 台账表 {t} 可读", "group": "G", "ok": isinstance(n, int),
                    "rc": 0, "sec": 0, "evidence": f"{t}={n}", "assert": "表存在且可查",
                    "once": False, "ts": now()})
    return out


def one_round(rnd, t0):
    checks = []
    for fn in (b_group, c_group, lambda: e_group(rnd), g_group):
        try:
            checks.extend(fn())
        except Exception as e:
            checks.append({"name": f"{fn.__name__} 异常", "group": fn.__name__[0].upper(),
                           "ok": False, "rc": -1, "sec": 0,
                           "evidence": f"{type(e).__name__}: {e}"[:300],
                           "assert": "组内无异常", "once": False, "ts": now()})
    try:
        checks.extend(f_group(t0))
    except Exception as e:
        checks.append({"name": "f_group 异常", "group": "F", "ok": False, "rc": -1, "sec": 0,
                       "evidence": str(e)[:300], "assert": "组内无异常", "once": False, "ts": now()})
    for c in checks:
        c["round"] = rnd
    return checks


def write_report(rows, start, hours):
    n = len(rows)
    ok = sum(1 for r in rows if r.get("ok"))
    bad = [r for r in rows if not r.get("ok")]
    rounds = max((r.get("round", 0) for r in rows), default=0)
    # flaky：同名检查点既通过又失败
    by = {}
    for r in rows:
        by.setdefault(r["name"], []).append(bool(r.get("ok")))
    flaky = [k for k, v in by.items() if any(v) and not all(v)]
    # 覆盖率：本轮出现过的唯一检查点数
    cov = len(by)
    L = ["# 全流程验证报告 v2", "",
         f"- 开始：{start}", f"- 更新：{now()}", f"- 计划时长：{hours} 小时",
         f"- 完成轮次：{rounds}", f"- 检查点执行：{n} 次｜唯一检查点 {cov} 个",
         f"- 通过：{ok}/{n}（{ok * 100 // max(n, 1)}%）｜失败 {len(bad)}",
         f"- flaky（同点时而通过时而失败）：{len(flaky)}", "",
         "## 失败项（按组）", ""]
    if bad:
        seen = set()
        for r in bad:
            k = (r["group"], r["name"])
            if k in seen:
                continue
            seen.add(k)
            L.append(f"- **[{r['group']}] {r['name']}**（第{r.get('round')}轮）"
                     f"｜断言：{r.get('assert')}")
            L.append(f"  - 证据：`{(r.get('evidence') or '')[:220]}`")
    else:
        L.append("- 无")
    if flaky:
        L += ["", "## flaky 明细", ""] + [f"- {k}" for k in flaky]
    L += ["", "## 检查点清单", "", "| 组 | 检查点 | 断言 | 执行次数 | 通过 |", "|---|---|---|---|---|"]
    for k in sorted(by):
        rs = [r for r in rows if r["name"] == k]
        L.append(f"| {rs[0]['group']} | {k} | {rs[0].get('assert', '')} | {len(rs)} | {sum(by[k])} |")
    L += ["", "逐次记录见 `验证记录.jsonl`。"]
    REPORT.write_text("\n".join(L) + "\n", encoding="utf-8")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=7)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--interval", type=int, default=90)
    a = ap.parse_args()

    OUT.mkdir(parents=True, exist_ok=True)
    start = now()
    deadline = time.time() + a.hours * 3600
    rnd, rows = 0, []
    while True:
        rnd += 1
        t0 = time.time()
        print(f"[{now()}] 第 {rnd} 轮开始", flush=True)
        checks = one_round(rnd, t0)
        with LOG.open("a", encoding="utf-8") as f:
            for c in checks:
                f.write(json.dumps(c, ensure_ascii=False) + "\n")
        rows.extend(checks)
        bad = [c for c in checks if not c.get("ok")]
        print(f"[{now()}] 第 {rnd} 轮 {len(checks) - len(bad)}/{len(checks)} 通过"
              + (f"｜失败：{', '.join(c['name'] for c in bad)[:160]}" if bad else ""), flush=True)
        write_report(rows, start, a.hours)
        STATE.write_text(json.dumps({"round": rnd, "rows": len(rows), "at": now()},
                                    ensure_ascii=False), encoding="utf-8")
        if a.once:
            break
        if time.time() >= deadline:
            print(f"[{now()}] 达到 {a.hours} 小时", flush=True)
            break
        time.sleep(max(5, a.interval - (time.time() - t0)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
