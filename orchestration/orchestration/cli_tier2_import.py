"""Nạp kết quả Tầng 2 v2 vào DB để dashboard hiển thị.

    # D1: mỗi trial một thư mục
    python -m orchestration.cli_tier2_import --db orch.db --dataset D1 --per-trial results/dot2/tier2_dry
    # D2: một thư mục, có câu trả lời của tác nhân
    python -m orchestration.cli_tier2_import --db orch.db --dataset D2 --model gpt-4.1-2025-04-14 results/tier2_v2/d2_full/all
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .db import open_db
from .tier2_store import import_run_dir


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("--db", required=True, type=Path)
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--trial", help="trial của thư mục này (D1)")
    ap.add_argument("--per-trial", action="store_true", help="run_dir chứa các thư mục trial-XX")
    ap.add_argument("--model")
    ap.add_argument("--configs", help="ví dụ B1,B4 (mặc định: mọi cấu hình có trong thư mục)")
    ap.add_argument("--by", default="cli")
    a = ap.parse_args(argv)
    conn = open_db(a.db)
    configs = set(a.configs.split(",")) if a.configs else None
    dirs = sorted(d for d in a.run_dir.iterdir() if d.is_dir()) if a.per_trial else [a.run_dir]
    total_new = 0
    for d in dirs:
        out = import_run_dir(conn, d, dataset=a.dataset, trial_id=d.name if a.per_trial else a.trial,
                             model=a.model, imported_by=a.by, configs=configs)
        total_new += len(out.imported)
        for k in out.imported:
            print(f"nạp   {k}")
        for k in out.skipped:
            print(f"bỏ qua {k} (đã có)")
    print(f"Xong: {total_new} lần chạy mới.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
