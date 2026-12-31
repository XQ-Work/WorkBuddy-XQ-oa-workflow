# -*- coding: utf-8 -*-
"""巡检看门狗：流程监控.html 超过 N 小时没更新就发告警邮件（用户 2026-11-23 定，每 4 小时查一次）。

为什么要独立一个脚本：巡检崩了，告警邮件也发不出去——11-23 从 09:00 崩到 10:24
才被人发现，就是因为「提醒的人自己倒了」。看门狗不依赖巡检链路，只读产物时间。

用法：
    python tools/watchdog.py                # 检查并（必要时）发信
    python tools/watchdog.py --dry          # 只判断不发
    python tools/watchdog.py --hours 3      # 改阈值
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]
ROOT = SRC.parent
sys.path.insert(0, str(SRC))
sys.path.insert(0, str(SRC / "tools"))

WATCH = [                                  # (展示名, 路径, 期望更新间隔小时)
    ("流程监控", ROOT / "流程监控.html", 3),
    ("在办台账", ROOT / "在办台账.html", 30),
]


def _age_h(p: Path):
    if not p.exists():
        return None
    return (time.time() - p.stat().st_mtime) / 3600


def main():
    ap = argparse.ArgumentParser(description="巡检看门狗")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--hours", type=float, default=0, help="统一阈值（默认按各产物设）")
    a = ap.parse_args()

    now = datetime.now()
    bad = []
    for name, p, limit in WATCH:
        lim = a.hours or limit
        age = _age_h(p)
        if age is None:
            bad.append((name, "文件不存在", lim))
        elif age > lim:
            bad.append((name, f"{age:.1f} 小时未更新", lim))

    print(f"[{now:%m-%d %H:%M}] 看门狗检查")
    for name, p, lim in WATCH:
        age = _age_h(p)
        print(f"  {name:6s} " + ("缺失" if age is None else f"{age:.1f}h") + f"（阈值 {lim}h）")

    if not bad:
        print("  正常，不发信")
        return 0

    lines = [f"{now:%m-%d %H:%M} 看门狗：以下产物超时未更新", ""]
    for name, why, lim in bad:
        lines.append(f"  {name}：{why}（阈值 {lim} 小时）")
    lines += ["", "多半是巡检脚本本身出错。查日志：",
              r"  50_记录\日志\巡检.log（看最后一段 Traceback）",
              r"", "手动跑一次：cd src && python tools/watch_flows.py"]
    body = "\n".join(lines)
    subject = f"【OA巡检·告警】{bad[0][0]} {bad[0][1]}"

    if a.dry:
        print(f"  [干跑] 应发：{subject}")
        return 1

    import watch_flows as wf                  # 复用绑定与发信
    email, why, smtp = wf.load_binding(wf.ACCOUNT)
    if not email or not smtp:
        print(f"  ⚠ 没有可用收件人/邮箱配置（{why}），告警未发")
        return 2
    try:
        wf.write_notice(subject, body, email, now)
        wf.send_mail(subject, body, email, smtp)
        print(f"  已发告警 → {email}")
        return 1
    except Exception as e:
        print(f"  ⚠ 告警发送失败：{str(e)[:80]}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
