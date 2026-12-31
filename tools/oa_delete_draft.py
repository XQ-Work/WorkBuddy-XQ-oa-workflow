# -*- coding: utf-8 -*-
"""删 OA 草稿（只删指定 requestid，不碰已提交件）。

为什么要单独一个脚本：ego 不接管原生 confirm（默认 dismiss），点 OA 的「删除」
会停在确认框、删不掉。这里先递归覆盖所有窗口的 confirm/alert，再调 OA 自己的
`parent.doDelete()`，删完回读验证（页面出现「该流程已经被删除」即成功）。

用法：
    python tools/oa_delete_draft.py 2428119 2428129 ...
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from oa_common.ego_bridge import run_task  # noqa: E402

DEL = """
const { task, page } = await oa.openSpace("删草稿 __RID__");
await oa.login(page, ACCOUNT, PASSWORD);
await page.goto(oa.viewRequestUrl("__RID__"));
await page.waitForTimeout(7000);
const r = await page.evaluate(() => {
  const patch = (w) => {
    try { w.confirm = () => true; w.alert = () => {}; } catch (e) {}
    for (let i = 0; i < w.frames.length; i++) { try { patch(w.frames[i]); } catch (e) {} }
  };
  patch(window);
  const docs = [];
  const walk = (d) => { docs.push(d); for (const fr of d.querySelectorAll("iframe")) { try { walk(fr.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) {
    for (const b of d.querySelectorAll("button")) {
      const oc = b.getAttribute("onclick") || "";
      if (oc.includes("doDelete")) { b.click(); return "doDelete"; }
    }
  }
  return "none";
});
await page.waitForTimeout(5000);
return { hit: r };
"""

ALIVE = """
const { task, page } = await oa.openSpace("查草稿 __RID__");
await oa.login(page, ACCOUNT, PASSWORD);
await page.goto(oa.viewRequestUrl("__RID__"));
await page.waitForTimeout(6000);
return await page.evaluate(() => {
  const docs = [];
  const walk = (d) => { docs.push(d); for (const fr of d.querySelectorAll("iframe")) { try { walk(fr.contentDocument); } catch (e) {} } };
  walk(document);
  for (const d of docs) {
    const e = d.querySelector('input[name="requestname"]');
    if (e && e.value) return true;
  }
  return false;
});
"""


def delete(rid):
    run_task(DEL.replace("__RID__", rid), timeout=240)
    return not run_task(ALIVE.replace("__RID__", rid), timeout=240)


def unbook(rid):
    """删草稿后撤销本地记账（2026-12-02 全流程验证 P1-10）。

    存草稿时 add_payment 已经把付款行落进 payments 表；只删 OA 草稿不删这行，
    项目卡的 paid_total 仍会显示"已付"，账实不符。
    只删 status='待付款' 的行——回单已到、标了已付款的是真付了钱，绝不能删。
    """
    from oa_common import moneyline
    conn = moneyline.connect()
    try:
        rows = conn.execute(
            "select id, code, amount from payments where requestid=? and status='待付款'",
            (str(rid),)).fetchall()
        hit = [(r[0], r[1], r[2]) for r in rows]
        for pid, _code, _amt in hit:
            conn.execute("delete from payments where id=?", (pid,))
        for c in {c for _, c, _ in hit if c}:
            moneyline._recompute(conn, c)
        conn.commit()
        return hit
    finally:
        conn.close()


def main():
    argv = [a for a in sys.argv[1:]]
    keep = "--keep-ledger" in argv          # 只删草稿、账先留着（少数场景用）
    argv = [a for a in argv if a != "--keep-ledger"]
    if not argv:
        sys.exit("用法：python tools/oa_delete_draft.py [--keep-ledger] <requestid> [更多…]")
    bad = []
    for rid in argv:
        # 2026-12-02：原实现会把 --help 之类当成 requestid 拿去 OA 里执行删除
        if rid.startswith("-"):
            sys.exit(f"参数不像 requestid：{rid}")
        ok = delete(rid)
        if not ok:
            print(f"[ERR] {rid} 仍存在")
            bad.append(rid)
            continue
        if keep:
            print(f"[ok ] {rid} 已删除；账未动（--keep-ledger）")
            continue
        try:
            hit = unbook(rid)
        except Exception as e:
            hit = []
            print(f"[撤账] 失败（草稿已删，请手工核账）：{type(e).__name__}: {str(e)[:80]}")
        if hit:
            detail = "、".join(f"{c} {float(a or 0):.2f}" for _, c, a in hit)
            print(f"[ok ] {rid} 已删除；撤账 {len(hit)} 行（{detail}）")
        else:
            print(f"[ok ] {rid} 已删除；无待付款记账需撤")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
