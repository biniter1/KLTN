"""Job Tầng 2 của dashboard: chạy `tier2_agent.v2.run` rồi nạp kết quả vào DB (cli_tier2_import).

Khoá API (OPENAI_API_KEY, TIER2_PROVIDER, TIER2_MODEL) lấy từ biến môi trường của tiến trình
API Server; không có tham số nào nhận khoá. Chế độ `scan` không gọi LLM (--dry-run).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from .db import open_db
from .tier2_store import import_run_dir

TIER2_DIR = Path(__file__).resolve().parents[2] / "tier2_agent"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--src", required=True)
    ap.add_argument("--namespace", required=True)
    ap.add_argument("--layout", default="flat", choices=("flat", "trial"))
    ap.add_argument("--manifests", nargs="*", default=[])
    ap.add_argument("--trial-dir")
    ap.add_argument("--mode", required=True, choices=("scan", "agent"))
    ap.add_argument("--max-total-input-tokens", type=int)
    ap.add_argument("--repeat", type=int, default=1)
    a = ap.parse_args(argv)
    cmd = [sys.executable, "-m", "tier2_agent.v2.run", "--src", str(Path(a.src).resolve()), "--layout", a.layout,
           "--namespace", a.namespace, "--out", str(a.out.resolve()), "--resume"]
    if a.manifests:
        cmd += ["--manifests", *[str(Path(m).resolve()) for m in a.manifests]]
    if a.trial_dir:
        cmd += ["--trial-dir", str(Path(a.trial_dir).resolve())]
    if a.mode == "scan":
        cmd.append("--dry-run")
    else:
        if not os.environ.get("OPENAI_API_KEY") and not os.environ.get("ANTHROPIC_API_KEY"):
            print("Chưa có khoá API trong biến môi trường của API Server. Đặt OPENAI_API_KEY rồi khởi động lại cli_api.")
            return 2
        cmd += ["--repeat", str(a.repeat), "--max-total-input-tokens", str(a.max_total_input_tokens),
                "--price-in", "2", "--price-out", "8"]
    print(" ".join(cmd), flush=True)
    rc = subprocess.call(cmd, cwd=str(TIER2_DIR))
    if rc != 0:
        print(f"tier2_agent.v2.run kết thúc với mã {rc}; vẫn nạp phần đã có.", flush=True)
    conn = open_db(a.db)
    dirs = sorted(d for d in a.out.iterdir() if d.is_dir()) if a.out.exists() else []
    total = 0
    for d in dirs:
        out = import_run_dir(conn, d, dataset=a.dataset, trial_id=d.name if a.layout == "trial" else None,
                             model=os.environ.get("TIER2_MODEL") if a.mode == "agent" else None, imported_by="job")
        total += len(out.imported)
        for k in out.imported:
            print(f"nạp {k}", flush=True)
    print(f"Đã nạp {total} lần chạy Tầng 2.", flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
