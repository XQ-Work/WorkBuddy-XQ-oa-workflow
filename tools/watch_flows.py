# -*- coding: utf-8 -*-
"""OA 流程巡检：每小时扫一次，出 HTML，有变化发邮件。

合并了原「巡检 patrol」与「实时监控」两件事，调度由 Windows 计划任务负责
（09:00–17:00 每小时一次，关机不补跑）。

**只认两类变化**（用户 2026-11-20 定）：
  ① 轮到我处理 —— 该单出现在 OA「待办」列表里，且上轮不在
  ② 已归档     —— 列表第 6 列从非「归档」变成「归档」

其它一律不算（节点在别人之间流转、金额变化、标题修改都不通知）。

收件人按**本次登录的 OA 账号**查 `60_系统\\配置\\通知绑定.json`：
查到才发，查不到不发且绝不兜底——避免换机/换人后邮件误发。

用法：
    python tools/watch_flows.py              # 正式跑一轮
    python tools/watch_flows.py --dry        # 只比对不写文件、不发邮件
    python tools/watch_flows.py --force-mail # 无变化也发（测试用）
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
ROOT = SRC.parent
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / "tools"))

from oa_common import ledger_db, oaflow, paths  # noqa: E402

BIND_FILE = ROOT / "60_系统" / "配置" / "通知绑定.json"
SNAP_FILE = ROOT / "50_记录" / "缓存" / "流程快照.json"
NOTICE_DIR = ROOT / "50_记录" / "通知"
HTML_OUT = ROOT / "流程监控.html"
ACCOUNT = "xiaojun"          # 本机登录账号（换机时改这里或改成读配置）


def load_binding(account):
    """返回邮箱；未配置返回 (None, 原因)。一账号一条，重复即拒。"""
    if not BIND_FILE.exists():
        return None, f"缺配置文件 {BIND_FILE.name}", {}
    try:
        data = json.loads(BIND_FILE.read_text(encoding="utf-8"))
    except Exception as e:
        return None, f"配置读取失败：{str(e)[:40]}", {}
    b = (data.get("bindings") or {}).get(account)
    if not b:
        return None, f"账号 {account} 未配置邮箱"
    email = (b.get("email") or "").strip()
    if not email:
        return None, f"账号 {account} 的邮箱为空"
    smtp = data.get("smtp") or {}
    if not (smtp.get("host") and smtp.get("user") and smtp.get("auth_code")):
        return None, "缺 smtp 配置（host/user/auth_code）"
    return email, "", smtp


def load_snapshot():
    if SNAP_FILE.exists():
        try:
            return json.loads(SNAP_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"rows": {}, "doing": [], "at": ""}


def save_snapshot(rows, doing_rids, list_nodes=None):
    SNAP_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "rows": {r["rid"]: {"state": r.get("state"),
                            "node": (list_nodes or {}).get(r["rid"], r.get("node"))} for r in rows},
        "doing": sorted(doing_rids),
    }
    SNAP_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    try:                                   # 库为主，JSON 留一份便于人工查看
        ledger_db.save_snapshot(rows, list_nodes)
    except Exception as e:
        print(f"  [库] 快照写入失败：{str(e)[:60]}")


def diff(prev, rows, doing_rids):
    """返回 (新到我处理, 新归档) 两个列表。"""
    old_rows = prev.get("rows") or {}
    old_doing = set(prev.get("doing") or [])
    first_run = not old_rows and not old_doing

    to_me, archived = [], []
    for r in rows:
        rid = r["rid"]
        o = old_rows.get(rid)
        if r.get("state") == "已办结" and (o is None or o.get("state") != "已办结"):
            if not first_run:
                archived.append(r)
        if rid in doing_rids and rid not in old_doing and not first_run:
            to_me.append(r)
    return to_me, archived, first_run


def enrich(rows, prev_nodes=None):
    """只读「列表节点变了」或「没有缓存」的件（C 方案，用户 2026-11-20 定）。

    没变的用缓存：接收时间/用时按天算，滞后一轮无影响。
    丢失用单件接口补——批量在一个空间里循环 goto，偶发某件全空。
    """
    if not rows:
        return {}
    prev_nodes = prev_nodes or {}
    cache_dir = Path(paths.DATA) / "50_记录" / "缓存" / "详情"

    out, need = {}, []
    for r in rows:
        rid = r["rid"]
        # 在途单一律重抓（用户 2026-11-23 定）：节点名相同 ≠ 流程没动。
        # 同一节点换审批人（如「板块财务领导审批」田同辛→栾云川）时，
        # 旧判据感知不到，页面会一直停在上一份快照。
        if r.get("state") == "在途":
            need.append(rid)
            continue
        same = prev_nodes.get(rid) == r.get("node")
        if same:
            d = ledger_db.load_detail(rid, max_age_hours=24 * 365)
            if d:
                out[rid] = d
                continue
            f = cache_dir / f"{rid}.json"      # 库没有时回退旧 JSON
            if f.exists():
                try:
                    out[rid] = json.loads(f.read_text(encoding="utf-8"))
                    continue
                except Exception:
                    pass
        need.append(rid)

    live = [x for x in need if any(r["rid"] == x and r.get("state") == "在途" for r in rows)]
    done = [x for x in need if x not in live]
    if live:
        out.update(oaflow.detail_many(live, wait_ms=4000, ttl_hours=0, batch=6))
    if done:
        out.update(oaflow.detail_many(done, wait_ms=4000, ttl_hours=8760, batch=6))

    # 丢失的用单件接口补（开新空间，比同空间重试稳）
    miss = [r for r in rows if r["rid"] not in out]
    for r in miss[:5]:
        try:
            out[r["rid"]] = oaflow.detail(r["rid"], wait_ms=5000, timeout=180)
        except Exception:
            pass
    return out


def _amount(code):
    try:
        from print_form import _amount_of
        a = _amount_of(code)
        return f"{a:,.0f}" if a else ""
    except Exception:
        return ""


def _short(t):
    """日志里只要「事项名」：取最后一段横线后的内容，去掉括号尾巴。"""
    t = (t or "").split("（")[0]        # 只切末尾的全角括号，半角「(071501)」是前缀不能切
    parts = [x.strip() for x in t.split("-") if x.strip()]
    return parts[-1][:24] if parts else ""


def _clean_title(t):
    import re
    t = (t or "").split(" ｜ ")[0]
    t = re.sub(r"^\(\d+\)", "", t)
    t = re.sub(r"^0\d{5}", "", t)
    return t.strip(" ｜-")[:40]


def kit_digest(limit=8):
    """在办项目的缺件摘要（用户 2026-11-21 定的 #77）。

    只列「还有人要补」的缺件；只缺 09_银行回单 的不列——那是等外部到账，
    系统自己会等，提醒人也没用。
    """
    try:
        from oa_common import kit, paths
        root = Path(paths.ARCHIVE)
        if not root.is_dir():
            return []
        rows = []
        for d in sorted(root.iterdir()):
            if not (d.is_dir() and "-" in d.name):
                continue
            r = kit.evaluate(d)
            miss = list(r.get("missing") or [])
            if not miss or miss == ["09_银行回单"]:
                continue
            # 生成版里有件 = 已生成待签字，不是“缺”（2026-11-21）
            gen = Path(paths.DATA) / "50_记录" / "生成版" / d.name
            tags = []
            for st in miss:
                g = gen / st
                has_gen = g.is_dir() and any(g.iterdir())
                tags.append(("待签" if has_gen else "缺") + kit.SHORT.get(st, st))
            rows.append((d.name, f'{r["got"]}/{r["total"]}', "、".join(tags)))
        rows.sort(key=lambda x: x[1])
        return rows[:limit]
    except Exception:
        return []


def make_mail(to_me, archived, det, ts, account, email, kits=None):
    lines = [f"{ts} 巡检：待办 {len(to_me)} 件，办结 {len(archived)} 件。", ""]
    if to_me:
        lines.append("─ 待你处理 ────────────────────")
        for r in to_me:
            d = det.get(r["rid"]) or {}
            node = (d.get("node") or r.get("node") or "").split("/")[0]
            who = d.get("who") or ""
            amt = _amount(r.get("code") or "")
            lines.append(f"  {_clean_title(r.get('title')):20} {r['rid']:10} "
                         f"{node:14} {who:6} {amt}")
        lines.append("")
    if archived:
        lines.append("─ 已办结 ──────────────────────")
        for r in archived:
            lines.append(f"  {_clean_title(r.get('title')):20} {r['rid']:10} "
                         f"{(r.get('time') or '')[:16]} 归档")
        lines.append("")
    if kits:
        lines.append("─ 缺件提醒 ────────────────────")
        for name, prog, miss in kits:
            lines.append(f"  {name:26} {prog:5} 缺 {miss}")
        lines.append("")
    lines.append(f"详情：流程监控.html（上次刷新 {ts}）")
    body = "\n".join(lines)
    subject = f"【OA流程】{len(to_me)} 件待办 · {len(archived)} 件办结（{ts}）"
    return subject, body


def send_mail(subject, body, to_addr, smtp):
    """SMTP 发信；失败抛异常，由调用方留底。"""
    import smtplib
    from email.header import Header
    from email.mime.text import MIMEText

    msg = MIMEText(body, "plain", "utf-8")
    msg["Subject"] = Header(subject, "utf-8")
    msg["From"] = smtp["user"]
    msg["To"] = to_addr
    with smtplib.SMTP_SSL(smtp["host"], int(smtp.get("port") or 465), timeout=25) as s:
        s.login(smtp["user"], smtp["auth_code"])
        s.sendmail(smtp["user"], [to_addr], msg.as_string())


def write_notice(subject, body, email, now):
    """邮件正文落盘留底；同时试图交给 agent-mail（失败不影响主流程）。"""
    d = NOTICE_DIR / now.strftime("%Y%m%d")
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{now:%H%M} 流程变化.md"
    f.write_text(f"# {subject}\n\n收件人：{email}\n\n{body}\n", encoding="utf-8")
    return f


def _queue_mark_archived(rid):
    """OA 已归档 → 把队列里同一单号的任务也推到 archived。

    2026-12-01 修：巡检原来只写「打印任务」表，队列任务还停在 drafted。print_form
    查不到状态时退到队列判定，会把已办结的单当成「草稿」拒打（2434033 安全整改
    物资就是这么漏的）；backfill 也只收 archived，等于两道都堵死。
    """
    try:
        from oa_common import queue_db as qdb
        for t in qdb.list_tasks(limit=5000):
            p = t.get("payload") or {}
            if str(p.get("requestid") or "") != str(rid):
                continue
            frm = t.get("status") or ""
            if frm == "archived":
                return frm, "已是归档"
            try:
                qdb.transition(t["id"], "archived", actor="watch", note="OA 巡检：已办结")
                return frm, f"{frm}→archived"
            except Exception as e:
                return frm, f"未推进（{str(e)[:40]}）"
    except Exception as e:
        return "", f"未推进（{str(e)[:40]}）"
    return "", "队列无此单"


def _scan_pages(view, pages, tries=2, pause=20):
    """扫列表，失败重试一次再抛。ego 偶发「导航未提交」超时，单次失败不该毁掉整轮。"""
    import time as _t

    last = ""
    for i in range(tries):
        try:
            return oaflow.scan_pages(view, pages=pages)
        except Exception as e:
            last = str(e)
            print(f"  [扫描重试] {view} 第 {i + 1} 次失败：{last.splitlines()[0][:80]}")
            if i + 1 < tries:
                _t.sleep(pause)
    raise RuntimeError(last)


def run_print_queue(todo, now):
    """执行打印队列，返回失败列表 [(rid, code, msg)]。

    成败只能看 `print_form` 的 returncode（2026-12-01）：它现在把「拒绝」也映射成
    rc=3；此前一律 0，巡检就把「流程还是草稿」记成「已打」，tries 不涨、永不重试。
    单独成函数是为了能脱离「本轮有没有归档」直接测。
    """
    import subprocess as _sp

    fails = []
    for t in todo:
        print(f"  打印 {t['rid']}（第 {t['tries'] + 1} 次）…", end=" ", flush=True)
        try:
            p2 = _sp.run([sys.executable, str(SRC / "tools" / "print_form.py"),
                          "--requestid", str(t["rid"])],
                         capture_output=True, timeout=180)
            _out = (p2.stdout or b"").decode("utf-8", "ignore").strip()
            if p2.returncode == 0:
                ledger_db.mark_printed(t["rid"])
                # 「跳过」也是 rc=0，但没落件——日志写 ok 会让人以为打过了（2026-12-07：
                # 2429323/2433077 两单就是被同类件判据误挡，日志写 ok、项目夹一直是空的）
                _skip = [x.strip() for x in _out.splitlines() if x.strip().startswith("[跳过")]
                if _skip:
                    print(f"跳过（{_skip[0][:60]}）")
                else:
                    print("ok")
            else:
                # 取原因行（`[拒绝]`/`[失败]`/`[跳过]`），拿不到才退最后两行——
                # 尾部是「完成：打出 0 张」这种汇总，记进 err 等于没记原因
                _lines = [x.strip() for x in _out.splitlines() if x.strip()]
                _tail = [x for x in _lines if x.startswith(("[拒绝", "[失败", "[跳过"))] or _lines[-2:]
                msg = " | ".join(_tail) or \
                    (p2.stderr or b"").decode("utf-8", "ignore").strip()[-200:] or \
                    f"rc={p2.returncode}"
                ledger_db.mark_print_fail(t["rid"], msg)
                fails.append((t["rid"], t.get("code"), msg))
                print(f"失败（{t['tries'] + 1}/3）")
                for _ln in _tail:
                    print(f"    {_ln}")
        except Exception as e:
            ledger_db.mark_print_fail(t["rid"], str(e)[:200])
            fails.append((t["rid"], t.get("code"), str(e)[:200]))
            print(f"失败（{t['tries'] + 1}/3）：{str(e)[:40]}")
    # 失败必须留痕（工程规则·交付诚信）：3 次用完就不再入队，只写日志等于没人看得见
    if fails:
        try:
            _fd = NOTICE_DIR / f"{now:%Y%m%d}"
            _fd.mkdir(parents=True, exist_ok=True)
            _ff = _fd / f"{now:%H%M} 打印失败.md"
            _ff.write_text(
                f"# 打印失败 {now:%Y-%m-%d %H:%M}\n\n"
                + "\n".join(f"- {rid}（{code}）{msg}" for rid, code, msg in fails)
                + "\n\n重跑：`python src\\tools\\print_form.py --requestid <rid>`\n",
                encoding="utf-8")
            print(f"  ⚠ 打印失败 {len(fails)} 件，留底：{_ff.relative_to(ROOT)}")
        except Exception as e:
            print(f"  ⚠ 打印失败 {len(fails)} 件，留底失败：{str(e)[:40]}")
    return fails


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--force-mail", action="store_true")
    a = ap.parse_args()

    now = dt.datetime.now()
    ts = now.strftime("%m-%d %H:%M")
    print(f"[{ts}] 巡检开始")

    # 草稿自净（2026-11-26）：每小时巡检是流程监控 HTML 的主生成路径，必须在这里
    # 也跑自净，否则 OA 已删的草稿会从库里反复冒出来（2432696 等清理后又出现）。
    # 放在读库前——本轮拿到的 base 就是干净的。只核验库里现存的草稿态单，
    # OA 已删的清掉、真草稿保留、网络异常跳过不误删。
    try:
        from tools.verify_drafts import main as vd_main
        import sys as _sys
        _argv = _sys.argv
        _sys.argv = ["verify_drafts.py"]
        try:
            vd_main()
        finally:
            _sys.argv = _argv
    except Exception as e:
        print(f"  [草稿自净] 跳过（不影响巡检）：{str(e)[:70]}")

    email, why, smtp = load_binding(ACCOUNT)
    print(f"  通知：{ACCOUNT} → {email}" if email else f"  通知：{why}，本轮不发邮件")

    # ① 只扫 mine 最近 6 页（归档/新启动都排在最前），全量清单用缓存补
    #    不扫 280 页是因为一次翻太多页会让 Node 断开
    #    2026-12-01：加了重试——本轮 17:00 那趟 ego 导航超时直接抛异常，
    #    整轮（HTML/邮件/打印/状态刷新）全没跑，日志里只有 traceback。
    try:
        fresh = _scan_pages("mine", 6)
    except Exception as e:
        print(f"  ⚠ 本轮中止：OA 列表扫描失败（{str(e).splitlines()[0][:100]}）")
        print(f"[{ts}] 巡检结束（本轮未产出，下轮重试）")
        return 2
    fresh = [r for r in fresh if oaflow._kind_of(r.get("cells", [""] * 2)[1] if len(r.get("cells") or []) > 1 else "") in oaflow.KINDS_MONITORED]
    # 人工忽略单号（2026-12-08 用户要求）：工人统计重复的单不再进监控/台账。
    # OA 里流程还在，只是本地不记；文件 `50_记录\配置\忽略单号.json` = {"rid": ["..."]}
    try:
        _ig = Path(paths.DATA) / "50_记录" / "配置" / "忽略单号.json"
        _ignored = {str(x) for x in (json.loads(_ig.read_text(encoding="utf-8")).get("rid") or [])} if _ig.is_file() else set()
        if _ignored:
            fresh = [r for r in fresh if str(r.get("rid")) not in _ignored]
    except Exception as e:
        print(f"  [忽略单号] 读取失败（不影响巡检）：{str(e)[:60]}")
    cache = Path(paths.DATA) / "50_记录" / "缓存" / "mine_all.json"
    base = []
    try:                                   # 库为主
        base = [r for r in ledger_db.load_flows()
                if r.get("kind") in oaflow.KINDS_MONITORED]
    except Exception as e:
        print(f"  [库] 读流程失败，回退 JSON：{str(e)[:50]}")
    if not base and cache.exists():
        base = [r for r in json.loads(cache.read_text(encoding="utf-8"))
                if r.get("kind") in oaflow.KINDS_MONITORED]
    full = {r["rid"]: r for r in base}
    for r in fresh:
        c = r.get("cells") or []
        rid = r["rid"]
        title = c[1] if len(c) > 1 else ""
        node = c[5] if len(c) > 5 else ""
        st = "已办结" if "归档" in node else ("草稿未提交" if ("发起人" in node or "1.发起" in node) else "在途")
        full[rid] = {"rid": rid, "title": title, "time": (c[4] if len(c) > 4 else ""),
                     "node": node, "state": st, "kind": oaflow._kind_of(title),
                     "code": (full.get(rid) or {}).get("code", "")}
    rows = [r for r in full.values() if r.get("kind") in oaflow.KINDS_MONITORED]
    # 项目关联（2026-11-26）：base 从库读来的 code 可能是空的（早期扫描没关联上），
    # 不重新关联就 render 会让在途单一直显示「—」、且下面 save_flows 又把空 code 写回库，
    # 每小时巡检把 gen_flow_html 修好的关联冲掉。这里关联后入库+渲染，code 持久带下去。
    # 项目关联 + 落库统一走公共入口，不再自己拼两步（2026-11-26）。
    try:
        rows = oaflow.link_and_persist(rows)
    except Exception as e:
        print(f"  [关联+入库] 失败：{str(e)[:60]}")
    for r in rows:                      # render 需要 date/submit/who/used 等字段
        d = (r.get("time") or "")[:10]
        r.setdefault("date", d)
        r.setdefault("submit", d)
        r.setdefault("who", "")
        r.setdefault("recv", "")
        r.setdefault("used", "—")
        r.setdefault("wait", "—")
        r.setdefault("days", None)
        r["cls"] = {"已办结": "done", "在途": "live"}.get(r.get("state"), "live")
    print(f"  mine：新扫 {len(fresh)} 条，合并后 {len(rows)} 件（三类）")

    # ② 扫 doing（判「轮到我」）
    doing_rids = set()
    try:
        for r in oaflow.scan_pages("doing", pages=2):
            doing_rids.add(r["rid"])
    except Exception as e:
        print(f"  doing 扫描失败：{str(e)[:50]}")
    print(f"  doing：{len(doing_rids)} 件")

    # ③ 比对
    prev = load_snapshot()
    to_me, archived, first_run = diff(prev, rows, doing_rids)
    print(f"  变化：到我 {len(to_me)}、归档 {len(archived)}" + ("（首轮建快照，不发信）" if first_run else ""))
    for r in to_me:
        print(f"    [待办] {r['rid']} {_short(r.get('title'))}")
    for r in archived:
        print(f"    [归档] {r['rid']} {_short(r.get('title'))}")

    # ④ 详情：变化项 + 所有在途（在途才需要节点/人/滞留；已办结填「归档」即可）
    live = [r for r in rows if r.get("state") == "在途"]
    # 已办结也要总用时/接收时间，只是「用时」不显示（2026-11-20 用户定）
    cutoff = (dt.date.today() - dt.timedelta(days=30)).isoformat()
    done_recent = [r for r in rows
                   if r.get("state") == "已办结" and (r.get("time") or "")[:10] >= cutoff]
    want = {r["rid"]: r for r in (to_me + archived + live + done_recent)}
    list_nodes = {r["rid"]: r.get("node") for r in rows}      # enrich 前的列表节点
    prev_nodes = {rid: (v or {}).get("node") for rid, v in (prev.get("rows") or {}).items()}
    # 2026-12-04：详情读取原先裸调，一次 ego 登录失败就把整轮巡检带崩（09:00 那轮
    # 已识别出 2433014 归档，却在 enrich 处抛错退出，后面的自动打印/项目卡/台账全没跑）。
    # 与 _scan_pages 同口径：重试一次；仍失败则降级为「只用列表数据」，让打印继续。
    det = {}
    for _i in range(2):
        try:
            det = enrich(list(want.values()), prev_nodes)
            break
        except Exception as e:
            print(f"  [详情重试] 第 {_i + 1} 次失败：{str(e).splitlines()[0][:90]}")
            if _i == 0:
                import time as _t
                _t.sleep(20)
            else:
                print("  详情读取放弃：本轮按列表数据继续（打印/项目卡/台账照跑）")
    if det:
        print(f"  详情：{len(det)} 件（变化 {len(to_me) + len(archived)}、在途 {len(live)}、"
              f"近30天办结 {len(done_recent)}）")

    # ⑤ HTML
    if not a.dry:
        try:
            import gen_flow_html as g
            for r in rows:
                d = det.get(r["rid"]) or {}
                # 已办结单不在本轮 want（只抓变化+在途+近30天办结），det 为空。
                # 从库补历史详情，否则 recv 空、total_days 拿不到 → 接收时间与总用时
                # 都显示「—」（2026-11-26 用户指出）。gen_flow_html 早有此兜底，巡检漏了。
                if not d:
                    try:
                        d = ledger_db.load_detail(r["rid"], max_age_hours=24 * 365) or {}
                    except Exception:
                        d = {}
                # 当前节点一律以 OA 列表页为准（2026-11-26）：详情 node 是打印页
                # 「最后一条已发生动作」，实测 14/14 在途单都与列表不同且滞后一节点
                # （2433017 列表 3.项目分管副总、详情 2.项目部门负责人）。详情 node
                # 不再覆盖列表，只作 who/recv/用时的来源。
                # r["node"] 保持列表值，不动
                r["who"] = d.get("who") or r.get("who") or ""
                r["recv"] = d.get("recv") or ""
                # 提交时间取**首次发起**（created），与总用时同源；
                # 中途退回重提会把 submit_time 刷新成最后一次，和总天数对不上
                _st = d.get("created") or d.get("submit_time")
                if _st:
                    r["submit"] = _st[:10]
                    r["date"] = _st[:10]
                pd_ = d.get("pending_days")
                if pd_ is not None:
                    r["wait"] = f"{pd_}天"
                    r["days"] = pd_
                # 总用时统一走公共函数：创建→最后动作（办结）或今天（在途）。
                # 不用库里的 total_days 旧值（now-created，2021 老单会显示 2006 天）。
                _used = oaflow.duration_days(d, r.get("state"))
                if _used is not None:
                    r["used"] = f"{_used}天"
                _pd = d.get("pending_days")
                if (r.get("state") == "在途" and _pd is not None and _pd > 30):
                    r["state"] = "长期挂起"        # 当前节点卡了一个多月，不算在途
                    r["cls"] = "stale"
                if d.get("archived"):
                    r["state"] = "已办结"
                    r["cls"] = "done"
                # 已办结行的「归档 / 待处理人空 / 用时—」统一由 g.render() 归一，
                # 这里不再重复（2026-12-01：两个入口各写一份，手动重建那份漏了）
            out, n = g.render(rows, "")
            print(f"  HTML：{out.name}（{n} 行）")
        except Exception as e:
            print(f"  HTML 写入失败：{str(e)[:60]}")

    # ⑥ 邮件
    if (to_me or archived or a.force_mail) and email and not first_run:
        _kits = kit_digest()
        subject, body = make_mail(to_me, archived, det, ts, ACCOUNT, email, kits=_kits)
        if a.dry:
            print(f"  [干跑] 应发：{subject}"
                  + (f"；缺件 {len(_kits)} 个项目" if _kits else ""))
        else:
            f = write_notice(subject, body, email, now)
            print(f"  邮件留底：{f.relative_to(ROOT)}")
            if _kits:                       # 缺件单独落一份，便于直接照着补（#77）
                _kf = f.parent / f"{now:%H%M} 缺件.md"
                _kf.write_text("# 缺件清单 " + f"{now:%Y-%m-%d %H:%M}" + "\n\n"
                               + "\n".join(f"- {n} {p} 缺 {m}" for n, p, m in _kits) + "\n",
                               encoding="utf-8")
                print(f"  缺件留底：{_kf.relative_to(ROOT)}")
            try:
                send_mail(subject, body, email, smtp)
                print(f"  邮件已发 → {email}")
            except Exception as e:
                print(f"  ⚠ 发送失败：{str(e)[:80]}（已留底，下轮可重发）")
    elif not (to_me or archived):
        print("  无变化，不发邮件")

    # ⑥a 归档 → 自动打表单（只在有归档时；只打挂了项目的）
    if archived and not a.dry:
        # 巡检原来从不给归档件补项目编号，导致 if r["code"] 恒为假、永远不入打印队列
        # （2026-11-24 草市会签就是这么漏打的）
        try:
            archived = oaflow.link_projects(archived)
        except Exception as e:
            print(f"  [关联失败] {str(e)[:60]}")
        n_q = 0
        for r in archived:
            if r.get("code"):
                _frm, _res = _queue_mark_archived(r["rid"])
                if _res.startswith("未推进"):
                    print(f"  [队列未同步] {r['rid']}：{_res}")
                try:
                    ledger_db.queue_print(r["rid"], r["code"])
                    n_q += 1
                except Exception as e:
                    print(f"  [打印入队失败] {r['rid']}：{str(e)[:50]}")
            else:
                # 没有项目编号就不入队——以前完全静默，没人发现这些单从未打印（2026-11-23）
                print(f"  [打印跳过] {r['rid']} {_short(r.get('title') or '')}：未关联项目编号")
        # 核对：归档件数应等于入队数 + 跳过数，差额不为零说明有件悄悄溜掉了（2026-11-24）
        _skip = len(archived) - n_q
        print(f"  [打印核对] 归档 {len(archived)} 件 → 入队 {n_q}，跳过 {_skip}")
        if _skip:
            print(f"  ⚠ 有 {_skip} 件未能打印，请检查上面的跳过原因")
        if n_q:
            print(f"  打印：{n_q} 单进入队列")
        todo = []
        try:
            todo = ledger_db.print_queue(limit=9)
        except Exception:
            pass
        fails = run_print_queue(todo, now)

    # ⑥a-2 归档打印完 → 附件齐的项目自动放行（用户 2026-11-21）
    # 02/05 是归档之后才打印进项目夹的，m05/m06 的附件这时才可能齐。
    # 齐了才发草稿；不齐的由 flush 退回 needs_human 并写明缺哪几件。
    if archived and not a.dry:
        import subprocess as _sp2
        for _code in dict.fromkeys((r.get("code") or "") for r in archived):
            if not _code:
                continue
            print(f"  放行 {_code}：", end=" ", flush=True)
            try:
                _r = _sp2.run([sys.executable, str(SRC / "intake_all.py"), "flush",
                               "--only", "m05,m06", "--code", _code],
                              capture_output=True, timeout=900)
                _o = (_r.stdout or b"").decode("utf-8", "ignore")
                _lines = [x.strip() for x in _o.strip().splitlines() if x.strip()]
                _hit = [x for x in _lines
                        if x.startswith(("[ok]", "[等件]", "[可发]", "[缺件]", "门禁"))]
                print(" / ".join(_hit[-3:]) if _hit else "无事可发")
            except Exception as e:
                print(f"失败：{str(e)[:60]}")

    # ⑥a-2b 每天第一次巡检回填五个金额（2026-12-03 接线）
    # `tools/refresh_amounts.py` 2026-11-21 就写好了，但全库没有任何调用点——写完没接线。
    # `kit.amount_of` 只在「空卡」时兜底一次，合同额/发票额/付款额这些「后面才有的数」
    # 不会自动补。这里每天跑一次（约 1 秒/项目），标记文件防重跑。
    if not a.dry:
        try:
            _mark = paths.STATE / f"金额回填_{dt.date.today():%Y%m%d}"
            if not _mark.exists():
                from tools.refresh_amounts import refresh_all
                _got = refresh_all()
                _mark.write_text(f"{dt.datetime.now():%Y-%m-%d %H:%M} 回填 {len(_got)} 个项目\n",
                                 encoding="utf-8")
                print(f"  金额：回填 {len(_got)} 个项目卡（每日一次）")
        except Exception as e:
            print(f"  金额回填失败（不影响巡检）：{str(e)[:60]}")

    # ⑥a-3 每次巡检刷新全部在办项目的状态（2026-11-26 用户要「状态自动更新」）
    # 触发源不只本地写卡：OA 流程从「审批中」变「已办结」时本地可能没有任何写卡动作，
    # 若不在这里刷，项目卡状态就会停在旧值。kit.refresh 幂等，20 个项目几秒。
    if not a.dry:
        try:
            from oa_common import kit, paths as _paths
            from pathlib import Path as _Path
            _n = 0
            for _d in sorted(_Path(_paths.ARCHIVE).glob("[0-9]*")):
                if _d.is_dir():
                    kit.refresh(_d)
                    _n += 1
            print(f"  状态：已刷新 {_n} 个项目卡")
        except Exception as e:
            print(f"  状态刷新失败（不影响巡检）：{str(e)[:60]}")

    # ⑥b 每次巡检都同步在办台账（2026-11-27 修脱钩）：原来只在 to_me/archived
    # 有变化时才生成，但项目卡状态每次都被刷新（⑥a-3）、OA 流程也在变，
    # 于是台账停在旧快照——用户感觉「与项目和 OA 表单脱钩」。改成跟状态刷新
    # 同一节奏，每次都重生成，台账永远反映当前项目卡/OA 状态。
    if not a.dry:
        try:
            import subprocess as _sp
            _sp.run([sys.executable, str(SRC / "tools" / "gen_ledger_html.py")],
                    capture_output=True, timeout=120)
            print("  台账：在办台账.html 已同步（每轮）")
        except Exception as e:
            print(f"  台账同步失败（不影响巡检）：{str(e)[:50]}")

    # ⑦ 存快照
    if not a.dry:
        save_snapshot(rows, doing_rids, list_nodes)
        print("  快照已更新")
    print(f"[{ts}] 巡检结束")
    return 0


if __name__ == "__main__":
    sys.exit(main())
