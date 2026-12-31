# -*- coding: utf-8 -*-
"""交付区跨年冷备：把 30_打印\\<年>\\ 整年挪进 50_记录\\交付冷备\\<年>\\。

为什么挪而不是删：交付件可由原件 + manifest 重建，但跨年后不再需要天天翻，
挪出工作区即可；冷备保留 2 年后可人工清理。

用法：python tools/cold_deliver.py --year 2025 [--dry]
"""
import argparse
import shutil
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from oa_common import paths  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--year", required=True, help="要冷备的年份，如 2025")
    ap.add_argument("--dry", action="store_true", help="只打印不移动")
    a = ap.parse_args()

    src = paths.DELIVER / a.year
    if not src.is_dir():
        print(f"没有 {src}，跳过")
        return 0
    dst = paths.COLD_DELIVER / a.year
    if dst.exists():
        print(f"目标已存在：{dst} —— 请先人工确认（不覆盖）")
        return 2

    n = len(list(src.rglob("*.pdf")))
    print(f"{'[dry] ' if a.dry else ''}移 {n} 个 PDF：{src} → {dst}")
    if not a.dry:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(src), str(dst))
        print("完成。manifest 与交付台账未动，可随时重建。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
