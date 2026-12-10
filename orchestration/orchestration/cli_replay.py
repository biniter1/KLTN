"""Nạp kết quả THẬT vào DB từ file trial đã export (không cần cụm) — xem replay.py.

    python -m orchestration.cli_replay --db ../kltn.sqlite3 ../infra/trial_data/trial-*.json
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .replay import replay_trial_file


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", required=True, type=Path)
    p.add_argument("files", nargs="+", type=Path)
    args = p.parse_args(argv)
    failed = 0
    for f in args.files:
        out = replay_trial_file(args.db, f)
        print(f"{out.run_id} {out.attempt_id} {out.status} {out.tier1_status_counts or out.error_message}")
        failed += out.status != "SUCCESS"
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
