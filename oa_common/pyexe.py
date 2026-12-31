# -*- coding: utf-8 -*-
"""工作流统一解释器（2026-12-02，修 P2-01）。

为什么需要：本机有两套 Python——
  · WorkBuddy 内置 3.13.12：缺 docx（连带 typing_extensions）、缺 pandas
  · 业务解释器 AppData\\Local\\Programs\\Python\\Python313：依赖齐全
脚本原来用 `sys.executable` 调子进程，谁启动就用谁的，换个人启动结果完全不同。

取值优先级：环境变量 OA_PYTHON → config.json 的 python_exe → 当前解释器。
选定后可选自检：缺 docx/pandas 时明确报错，不带着缺库跑到一半才崩。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

_CACHE = {}


def py_exe():
    """返回本工作流应当使用的 Python 绝对路径。"""
    if "v" in _CACHE:
        return _CACHE["v"]
    cand = os.environ.get("OA_PYTHON") or ""
    if not cand:
        try:
            from oa_common import paths
            cand = str((getattr(paths, "_cfg", None) or {}).get("python_exe") or "")
        except Exception:
            cand = ""
    if not cand or not Path(cand).exists():
        cand = sys.executable
    _CACHE["v"] = cand
    return cand


def check(required=("docx", "pandas"), strict=False):
    """自检关键依赖。strict=True 时缺失直接退出（启动阶段用）。"""
    missing = []
    for m in required:
        try:
            __import__(m)
        except Exception:
            missing.append(m)
    if missing and strict:
        print(f"[环境] 当前解释器 {py_exe()} 缺依赖：{'、'.join(missing)}\n"
              f"       请改用业务解释器（config.json 的 python_exe）或 pip install -r requirements.txt")
        raise SystemExit(3)
    return missing
